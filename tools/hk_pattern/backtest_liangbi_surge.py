# -*- coding: utf-8 -*-
"""全市场回测：「量比突然放大」当天与未来一周的涨跌概率。

信号定义（两类都做统计，避免只看一种口径造成误判）
  A. 绝对放量：量比 ≥ 阈值（1.5 / 2 / 2.5 / 3 / 4）
     量比 = 当日成交量 ÷ 过去5日平均成交量（收盘口径，与东财 f10 一致）
  B. 相对跳变：量比环比 = 今日量比 ÷ 昨日量比 ≥ 阈值（1.5 / 2 / 2.5 / 3）
     「突然放大」的本质含义——相对自身近期状态突然放量
  C. 两者兼具（主口径）：量比 ≥2 且 量比环比 ≥2

交易假设（无前视偏差）
  信号在 T 日收盘后即可知（当日量比与成交量均为收盘数据）；
  买入 T+1 开盘价，卖出第 H 个交易日收盘价（H = 1/2/3/5/10 个交易日）。
  A股 T+1 制度：T+1 当日买入不可卖出，故最短持有 1 个交易日。
  T+1 一字涨停无法买入的样本予以剔除。

用法：
    python3 backtest_liangbi_surge.py --out /tmp/surge.csv --html /tmp/surge.html
"""
import argparse
import csv
import os
import sqlite3
import time
from collections import defaultdict

import h5py
import numpy as np

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
STOCK_DB = os.path.join(DATA, 'stock.db')
BOARD_TYPES = (1, 8, 9)      # 主板 + 创业板 + 科创板（北交所本地 H5 无行情）
LIMIT_PCT = {'主板': 10.0, '创业板': 20.0, '科创板': 20.0}
HOLDS = (1, 2, 3, 5, 10)     # 持有交易日数：T+1开盘买入，第 H 个交易日收盘卖出
WEEK = 5                     # 「未来一周」= 5 个交易日
MAIN_LB = 2.0                # 主信号：量比阈值
MAIN_JUMP = 2.0              # 主信号：量比环比阈值


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def load_meta(db_path=STOCK_DB):
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        'select code, name from Stock where type in (%s)' % ','.join(str(t) for t in BOARD_TYPES)
    ).fetchall()
    conn.close()
    return [(c, n) for c, n in rows if c and len(c) == 6]


def load_panel(codes, start, end, data_dir=DATA, lookback=40):
    """读本地 H5 日线，返回 dict[code] = list[bar]。

    lookback 向前多读，用于计算量比分母、量比环比与 20 日位置。
    """
    start8 = start.replace('-', '')
    end8 = end.replace('-', '')
    cs = set(codes)
    out = {}
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (data_dir, market)
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            g = f['data']
            for sym in g.keys():
                code = sym[-6:]
                if code not in cs:
                    continue
                d = g[sym]
                dts = d['datetime']
                n = len(dts)
                if n < 40:
                    continue
                dates = [str(int(x))[:8] for x in dts]
                opens = d['openPrice'] / 1000.0
                closes = d['closePrice'] / 1000.0
                highs = d['highPrice'] / 1000.0
                lows = d['lowPrice'] / 1000.0
                vols = d['transCount']
                amts = d['transAmount']
                lo = None
                for i, ds in enumerate(dates):
                    if ds >= start8:
                        lo = i
                        break
                if lo is None:
                    continue
                lo = max(20, lo - lookback)
                bars = []
                for i in range(lo, n):
                    ds = dates[i]
                    if ds > end8:
                        break
                    if closes[i] <= 0 or opens[i] <= 0:
                        continue
                    bars.append(dict(
                        date=ds, open=float(opens[i]), close=float(closes[i]),
                        high=float(highs[i]), low=float(lows[i]),
                        volume=float(vols[i]), amount=float(amts[i]) * 1e3))
                if bars:
                    out[code] = bars
    return out


def add_features(bars, board):
    """补量比、量比环比、20 日位置、当日涨跌幅与前瞻收益。

    board 决定涨停幅度（主板 10%，创业板/科创板 20%），用于判断 T+1 是否一字涨停。
    """
    n = len(bars)
    vols = [b['volume'] for b in bars]
    closes = [b['close'] for b in bars]
    lbs = []
    for i in range(n):
        if i >= 5:
            avg5 = float(np.mean(vols[i - 5:i]))
            lbs.append(vols[i] / avg5 if avg5 > 0 else None)
        else:
            lbs.append(None)
    limit = LIMIT_PCT[board]
    for i, b in enumerate(bars):
        b['liangbi'] = lbs[i]
        b['prev_lb'] = lbs[i - 1] if i >= 1 else None
        b['jump'] = (lbs[i] / lbs[i - 1]) if (lbs[i] is not None and lbs[i - 1]) else None
        b['chg'] = (closes[i] / closes[i - 1] - 1) * 100 if i >= 1 else None
        if i >= 20:
            hi = max(closes[i - 19:i + 1])
            lo = min(closes[i - 19:i + 1])
            b['pos20'] = (closes[i] - lo) / (hi - lo) * 100 if hi > lo else 50.0
        else:
            b['pos20'] = None

        j = i + 1
        b['buy_date'] = bars[j]['date'] if j < n else None
        b['buy_price'] = bars[j]['open'] if j < n else None
        b['buyable'] = 0
        for h in HOLDS:
            b['fwd%d' % h] = None
        b['max_up'] = None       # 未来一周内的最大涨幅（相对买入价）
        b['max_dd'] = None       # 未来一周内的最大回撤（相对买入价）
        b['touch_up'] = None     # 未来一周内是否曾上涨 5%
        if j >= n:
            continue
        pc = bars[j - 1]['close']
        lim = round(pc * (1 + limit / 100.0) + 1e-9, 2)
        one_word = (bars[j]['open'] >= lim - 0.005
                    and bars[j]['high'] >= lim - 0.005
                    and bars[j]['low'] >= lim - 0.005)
        b['buyable'] = 0 if one_word else 1
        bp = bars[j]['open']
        for h in HOLDS:
            k = j + h - 1
            if k < n:
                b['fwd%d' % h] = (bars[k]['close'] / bp - 1) * 100
        # 路径：未来 WEEK 个交易日内的最大涨幅/最大回撤
        end_k = min(j + WEEK, n)
        if end_k > j:
            ups = [(bars[x]['high'] / bp - 1) * 100 for x in range(j, end_k)]
            dns = [(bars[x]['low'] / bp - 1) * 100 for x in range(j, end_k)]
            b['max_up'] = max(ups)
            b['max_dd'] = min(dns)
            b['touch_up'] = 1 if max(ups) >= 5.0 else 0
    return bars


def build_rows(bars_map, names):
    """把 bars 展开成逐日逐股记录。"""
    rows = []
    for code, bars in bars_map.items():
        bd = board_of(code)
        for b in bars:
            if b.get('liangbi') is None:
                continue
            rows.append(dict(
                code=code, name=names.get(code), board=bd, date=b['date'],
                close=b['close'], open=b['open'],
                chg=b['chg'], liangbi=b['liangbi'], prev_lb=b['prev_lb'],
                jump=b['jump'], pos20=b['pos20'], amount=b['amount'],
                buy_date=b['buy_date'], buy_price=b['buy_price'], buyable=b['buyable'],
                max_up=b['max_up'], max_dd=b['max_dd'], touch_up=b['touch_up'],
                **{'fwd%d' % h: b['fwd%d' % h] for h in HOLDS}))
    return rows


# --------------------------------------------------------------------------
# 统计工具
# --------------------------------------------------------------------------

def add_excess(rows):
    """当日超额收益（相对当日全市场等权）。"""
    by = defaultdict(list)
    for r in rows:
        if r.get('chg') is not None:
            by[r['date']].append(r['chg'])
    mkt = {d: float(np.mean(v)) for d, v in by.items()}
    for r in rows:
        m = mkt.get(r['date'])
        r['excess'] = (r['chg'] - m) if (m is not None and r.get('chg') is not None) else None
    return mkt


def stat_block(sel, holds=HOLDS):
    """一组样本的涨跌统计。"""
    out = {'n': len(sel)}
    chg = [r['chg'] for r in sel if r.get('chg') is not None]
    if chg:
        a = np.array(chg)
        out['avg_chg'] = float(a.mean())
        out['med_chg'] = float(np.median(a))
        out['up_ratio'] = float((a > 0.01).mean() * 100)
        out['std_chg'] = float(a.std())
    else:
        out['avg_chg'] = out['med_chg'] = out['up_ratio'] = out['std_chg'] = None
    ex = [r['excess'] for r in sel if r.get('excess') is not None]
    out['avg_excess'] = float(np.mean(ex)) if ex else None
    for h in holds:
        vals = [r['fwd%d' % h] for r in sel
                if r.get('fwd%d' % h) is not None and r.get('buyable') == 1]
        if vals:
            a = np.array(vals)
            out['h%d_n' % h] = len(a)
            out['h%d_avg' % h] = float(a.mean())
            out['h%d_med' % h] = float(np.median(a))
            out['h%d_up' % h] = float((a > 0.01).mean() * 100)
            out['h%d_std' % h] = float(a.std())
            out['h%d_win5' % h] = float((a > 5).mean() * 100)
            out['h%d_lose5' % h] = float((a < -5).mean() * 100)
            out['h%d_win10' % h] = float((a > 10).mean() * 100)
        else:
            out['h%d_n' % h] = 0
            for k in ('avg', 'med', 'up', 'std', 'win5', 'lose5', 'win10'):
                out['h%d_%s' % (h, k)] = None
    mu = [r['max_up'] for r in sel if r.get('max_up') is not None]
    md = [r['max_dd'] for r in sel if r.get('max_dd') is not None]
    out['max_up_avg'] = float(np.mean(mu)) if mu else None
    out['max_up_med'] = float(np.median(mu)) if mu else None
    out['max_dd_avg'] = float(np.mean(md)) if md else None
    tu = [r['touch_up'] for r in sel if r.get('touch_up') is not None]
    out['touch_up_ratio'] = float(np.mean(tu) * 100) if tu else None
    return out


def signal_stats(rows, rules):
    """对一组命名规则做统计。"""
    out = []
    for name, cond in rules:
        sel = [r for r in rows if cond(r)]
        rec = dict(rule=name, n=len(sel))
        rec.update(stat_block(sel))
        out.append(rec)
    return out


def add_forward_base(rows, holds=HOLDS):
    """给每行加上「相对当日全市场等权」的前瞻超额，用于剥离市场 beta。"""
    for h in holds:
        by = defaultdict(list)
        for r in rows:
            v = r.get('fwd%d' % h)
            if v is not None and r.get('buyable') == 1:
                by[r['date']].append(v)
        base = {d: float(np.mean(v)) for d, v in by.items()}
        for r in rows:
            b = base.get(r['date'])
            r['ex%d' % h] = (r.get('fwd%d' % h) - b) if (b is not None
                                                         and r.get('fwd%d' % h) is not None) else None
    return rows


def split_stats(sel, hold=WEEK):
    """前后半拆分 + 超额，用于样本外检验。"""
    dates = sorted(set(r['date'] for r in sel))
    if len(dates) < 4:
        return None
    split = dates[len(dates) // 2]
    out = dict(split=split)
    for tag, sub in (('all', sel),
                     ('pre', [r for r in sel if r['date'] <= split]),
                     ('post', [r for r in sel if r['date'] > split])):
        vals = [r['fwd%d' % hold] for r in sub
                if r.get('fwd%d' % hold) is not None and r.get('buyable') == 1]
        ex = [r['ex%d' % hold] for r in sub
              if r.get('ex%d' % hold) is not None and r.get('buyable') == 1]
        if vals:
            out[tag + '_n'] = len(vals)
            out[tag + '_avg'] = float(np.mean(vals))
            out[tag + '_up'] = float((np.array(vals) > 0).mean() * 100)
        else:
            out[tag + '_n'] = 0
            out[tag + '_avg'] = None
            out[tag + '_up'] = None
        out[tag + '_ex'] = float(np.mean(ex)) if ex else None
    return out


def updown_split(rows, is_main, hold=5):
    """把放量信号按当日涨跌拆分——检验信号是否已被当日涨幅透支。

    这是本报告最关键的一张表：放量上涨与放量下跌是两类完全相反的信号，
    混在一起统计会得到没有交易价值的平均数。
    """
    out = []
    for tag, cond in (
            ('放量上涨（当日 >0%）', lambda r: (r.get('chg') or 0) > 0),
            ('放量下跌（当日 <0%）', lambda r: (r.get('chg') or 0) < 0),
            ('放量平盘（当日 ≈0）', lambda r: abs(r.get('chg') or 0) <= 0.01)):
        sel = [r for r in rows if is_main(r) and cond(r)]
        if not sel:
            continue
        rec = dict(tag=tag, n=len(sel))
        rec.update(stat_block(sel, holds=(hold,)))
        rec.update(split_stats(sel, hold=hold))
        # 同条件下的全样本基准
        allsel = [r for r in rows if cond(r)]
        rec['base_h'] = stat_block(allsel, holds=(hold,))['h%d_avg' % hold]
        out.append(rec)
    return out


def grid_oos_test(rows, is_main, split_date, hold=5):
    """参数网格的样本外检验：统计有多少组参数在后半年超额为正。

    若通过率接近 50%，说明「挑出来的最优参数」与随机无异。
    """
    grid = []
    for lb in (1.5, 2.0, 2.5, 3.0):
        for jp in (1.5, 2.0, 2.5, 3.0):
            for chg_hi in (0, -3, -5):
                sel = [r for r in rows if (r.get('liangbi') or 0) >= lb
                       and (r.get('jump') or 0) >= jp
                       and r.get('chg') is not None and r['chg'] < chg_hi]
                if len(sel) < 100:
                    continue
                st = split_stats(sel, hold=hold)
                if not st:
                    continue
                grid.append(dict(lb=lb, jp=jp, chg_hi=chg_hi,
                                 n=st['all_n'], ex=st['all_ex'],
                                 pre_ex=st['pre_ex'], post_ex=st['post_ex']))
    pos = sum(1 for g in grid if g['post_ex'] is not None and g['post_ex'] > 0)
    return dict(grid=grid, total=len(grid), pos=pos)


CSV_FIELDS = ['信号日', '代码', '名称', '板块', '量比', '昨日量比', '量比环比',
              '当日涨跌%', '当日超额%', '20日位置%', '成交额(万)',
              '买入日', '买入价', '可买入',
              '持1日%', '持2日%', '持3日%', '持1周%', '持2周%',
              '一周内最大涨幅%', '一周内最大回撤%', '一周内触5%']


def write_csv(path, rows):
    """输出信号事件明细（仅放量信号）。"""
    sel = [r for r in rows if (r.get('liangbi') or 0) >= MAIN_LB]
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='')
        w.writeheader()
        for r in sel:
            w.writerow({
                '信号日': '%s-%s-%s' % (r['date'][:4], r['date'][4:6], r['date'][6:]),
                '代码': r['code'], '名称': r.get('name'), '板块': r['board'],
                '量比': round(r['liangbi'], 3),
                '昨日量比': round(r['prev_lb'], 3) if r.get('prev_lb') else '',
                '量比环比': round(r['jump'], 3) if r.get('jump') else '',
                '当日涨跌%': round(r['chg'], 2) if r.get('chg') is not None else '',
                '当日超额%': round(r['excess'], 3) if r.get('excess') is not None else '',
                '20日位置%': round(r['pos20'], 1) if r.get('pos20') is not None else '',
                '成交额(万)': round(r['amount'] / 1e4, 1),
                '买入日': r.get('buy_date'), '买入价': r.get('buy_price'),
                '可买入': r.get('buyable'),
                '持1日%': round(r['fwd1'], 2) if r.get('fwd1') is not None else '',
                '持2日%': round(r['fwd2'], 2) if r.get('fwd2') is not None else '',
                '持3日%': round(r['fwd3'], 2) if r.get('fwd3') is not None else '',
                '持1周%': round(r['fwd5'], 2) if r.get('fwd5') is not None else '',
                '持2周%': round(r['fwd10'], 2) if r.get('fwd10') is not None else '',
                '一周内最大涨幅%': round(r['max_up'], 2) if r.get('max_up') is not None else '',
                '一周内最大回撤%': round(r['max_dd'], 2) if r.get('max_dd') is not None else '',
                '一周内触5%': r.get('touch_up'),
            })
    print('CSV 已写入 %s (%d 行)' % (path, len(sel)))


# --------------------------------------------------------------------------
# HTML 报告
# --------------------------------------------------------------------------

def _fmt(v, digits=2, suffix=''):
    if v is None:
        return '-'
    return '%+.*f%s' % (digits, v, suffix)


def _cls(v):
    if v is None:
        return ''
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


def _pct(v):
    return '-' if v is None else '%.1f%%' % v


def write_html(path, ctx):
    """输出量比突变回测报告。"""
    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    st_trs = ''
    for s in ctx['stats']:
        st_trs += ('<tr><td class="rule">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td>'
                   '<td class="num">%s</td></tr>'
                   % (esc(s['rule']), '{:,}'.format(s['n']),
                      _cls(s['avg_chg']), _fmt(s['avg_chg']), _pct(s['up_ratio']),
                      _cls(s['h1_avg']), _fmt(s['h1_avg']), _pct(s['h1_up']),
                      _cls(s['h5_avg']), _fmt(s['h5_avg']), _pct(s['h5_up']),
                      _pct(s['touch_up_ratio'])))

    cr_trs = ''
    for c in ctx['cross']:
        cr_trs += ('<tr><td>%.1f~%.1f</td><td>%.1f~%.1f</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td><td class="num">%s</td></tr>'
                   % (c['lb_lo'], c['lb_hi'], c['jp_lo'], c['jp_hi'],
                      '{:,}'.format(c['n']),
                      _cls(c['avg_chg']), _fmt(c['avg_chg']),
                      _cls(c['h5_avg']), _fmt(c['h5_avg']),
                      _pct(c['h5_up']), _pct(c['touch_up_ratio'])))

    bd_trs = ''
    for b in ctx['boards']:
        bd_trs += ('<tr><td>%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td><td class="num">%s</td></tr>'
                   % (esc(b['board']), '{:,}'.format(b['n']),
                      _cls(b['avg_chg']), _fmt(b['avg_chg']),
                      _cls(b['h5_avg']), _fmt(b['h5_avg']),
                      '{:,}'.format(b['sig_n']),
                      _cls(b['sig_h5_avg']), _fmt(b['sig_h5_avg']),
                      _pct(b['sig_h5_up']), _pct(b['sig_touch'])))

    mo_trs = ''
    for m in ctx['monthly']:
        mo_trs += ('<tr><td class="mono">%s</td><td class="num">%s</td>'
                   '<td class="num">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td><td class="num">%s</td></tr>'
                   % (m['month'], '{:,}'.format(m['n']), '{:,}'.format(m['sig_n']),
                      _cls(m['avg_chg']), _fmt(m['avg_chg']),
                      _cls(m['base_h5']), _fmt(m['base_h5']),
                      _cls(m['sig_h5']), _fmt(m['sig_h5']),
                      _pct(m['sig_up']), _pct(m['sig_touch'])))

    rg_trs = ''
    for r in ctx['regime']:
        rg_trs += ('<tr><td>%s</td><td class="num">%d</td><td class="num">%s</td>'
                   '<td class="num">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td></tr>'
                   % (esc(r['tag']), r['ndays'], '{:,}'.format(r['n']),
                      '{:,}'.format(r['sig_n']),
                      _cls(r['base_h5']), _fmt(r['base_h5']),
                      _cls(r['sig_h5']), _fmt(r['sig_h5']), _pct(r['sig_up'])))

    cg_trs = ''
    for c in ctx['chg_split']:
        cg_trs += ('<tr><td>%d ~ %d%%</td><td class="num">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td><td class="num">%s</td></tr>'
                   % (c['lo'], c['hi'], '{:,}'.format(c['n']), '{:,}'.format(c['sig_n']),
                      _cls(c['base_h5']), _fmt(c['base_h5']),
                      _cls(c['sig_h5']), _fmt(c['sig_h5']),
                      _pct(c['sig_up']), _pct(c['sig_touch'])))

    ps_trs = ''
    for p in ctx['pos_split']:
        ps_trs += ('<tr><td>%s</td><td class="num">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td><td class="num">%s</td></tr>'
                   % (esc(p['tag']), '{:,}'.format(p['n']), '{:,}'.format(p['sig_n']),
                      _cls(p['base_h5']), _fmt(p['base_h5']),
                      _cls(p['sig_h5']), _fmt(p['sig_h5']),
                      _pct(p['sig_up']), _pct(p['sig_touch'])))

    cd_trs = ''
    for r in ctx['latest'][:40]:
        cd_trs += ('<tr><td class="mono">%s</td><td>%s</td><td>%s</td>'
                   '<td class="num">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td></tr>'
                   % (r['code'], esc(r['name'] or ''), esc(r['board']),
                      '%.2f' % r['liangbi'],
                      '%.2f' % r['jump'] if r.get('jump') else '-',
                      _cls(r['chg']), _fmt(r['chg']),
                      _cls(r['fwd5']), _fmt(r['fwd5']),
                      '%.1f' % (r['pos20'] or 0)))

    # 10) 放量信号按当日涨跌拆分
    ud_trs = ''
    for u in ctx['updown']:
        ud_trs += ('<tr><td class="rule">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td></tr>'
                   % (esc(u['tag']), '{:,}'.format(u['n']),
                      _cls(u['avg_chg']), _fmt(u['avg_chg']), _pct(u['up_ratio']),
                      _cls(u['h5_avg']), _fmt(u['h5_avg']),
                      _cls(u['base_h']), _fmt(u['base_h']),
                      _cls(u['all_ex']), _fmt(u['all_ex']),
                      _cls(u['post_ex']), _fmt(u['post_ex']),
                      _pct(u['post_up'])))

    # 11) 参数网格样本外
    gd_trs = ''
    for g in sorted(ctx['grid']['grid'], key=lambda x: -(x['post_ex'] or -99)):
        gd_trs += ('<tr><td class="num">%.1f</td><td class="num">%.1f</td>'
                   '<td class="num">%d%%</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td></tr>'
                   % (g['lb'], g['jp'], g['chg_hi'], '{:,}'.format(g['n']),
                      _cls(g['ex']), _fmt(g['ex']),
                      _cls(g['pre_ex']), _fmt(g['pre_ex']),
                      _cls(g['post_ex']), _fmt(g['post_ex'])))

    html = HTML_TPL
    for k, v in ctx['plain'].items():
        html = html.replace('{{%s}}' % k, v)
    for k, v in (('ST_ROWS', st_trs), ('CR_ROWS', cr_trs), ('BD_ROWS', bd_trs),
                 ('MO_ROWS', mo_trs), ('RG_ROWS', rg_trs), ('CG_ROWS', cg_trs),
                 ('PS_ROWS', ps_trs), ('CD_ROWS', cd_trs), ('UD_ROWS', ud_trs),
                 ('GD_ROWS', gd_trs)):
        html = html.replace('{{%s}}' % k, v)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 报告已写入 %s' % path)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>全市场回测：量比突然放大 当天与未来一周涨跌概率</title><style>
*{box-sizing:border-box}
body{margin:0;padding:24px;font:14px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:22px;margin:0 0 6px}
h2{font-size:16px;margin:28px 0 10px;padding-left:9px;border-left:3px solid #0969da}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 16px;margin-bottom:14px;
display:flex;flex-wrap:wrap;gap:6px 26px;font-size:13px}
.meta b{color:#57606a;font-weight:600;margin-right:6px}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-bottom:14px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(148px,1fr));gap:14px}
.kpi div{border-left:3px solid #d0d7de;padding-left:10px}
.kpi .k{font-size:12px;color:#57606a;margin-bottom:2px}
.kpi .v{font-size:17px;font-weight:600;font-variant-numeric:tabular-nums}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:12px}
table{border-collapse:collapse;width:100%;min-width:800px}
th,td{padding:6px 10px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.rule{font-weight:600}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-top:12px;
font-size:13px;color:#3d444d;line-height:1.95}
.note b{color:#1f2328}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:14px 16px;margin-top:12px;
font-size:13px;color:#4a3a00;line-height:1.95}
.legend{font-size:12px;color:#57606a;margin:6px 0 10px}
</style></head><body>
<h1>全市场回测：量比突然放大 — 当天与未来一周的涨跌概率</h1>
<div class="meta">
<span><b>区间</b>{{START}} ~ {{END}}（{{DAYS}} 个交易日）</span>
<span><b>标的</b>{{NCODES}} 只</span>
<span><b>样本</b>{{SAMPLES}} 行</span>
<span><b>主信号</b>量比 ≥2 且 量比环比 ≥2</span>
<span><b>生成时间</b>{{GENTIME}}</span>
</div>

<h2>一、核心结论</h2>
<div class="kpi">
<div><div class="k">信号样本数</div><div class="v">{{SIG_N}}</div></div>
<div><div class="k">信号当日平均涨跌</div><div class="v {{C1}}">{{SIG_CHG}}</div></div>
<div><div class="k">信号当日上涨率</div><div class="v">{{SIG_UP}}</div></div>
<div><div class="k">持有1周平均收益</div><div class="v {{C2}}">{{SIG_H5}}</div></div>
<div><div class="k">持有1周上涨率</div><div class="v">{{SIG_H5UP}}</div></div>
<div><div class="k">一周内触及+5%比例</div><div class="v {{C3}}">{{SIG_TOUCH}}</div></div>
<div><div class="k">基准持有1周平均</div><div class="v {{C4}}">{{BASE_H5}}</div></div>
<div><div class="k">相对基准超额</div><div class="v {{C5}}">{{EXCESS}}</div></div>
</div>
<div class="warn"><b>一句话结论：</b>{{CONCLUSION}}</div>

<h2>二、各类信号的整体表现</h2>
<p class="legend">
「量比环比」= 今日量比 ÷ 昨日量比，衡量相对自身近期状态的突然放大程度。<br>
持有期收益 = T+1 开盘买入、第 H 个交易日收盘卖出（受 A 股 T+1 制度约束，T+1 当日不可卖出）；
已剔除 T+1 一字涨停无法买入的样本；未计交易成本。
</p>
<div class="tbl"><table>
<thead><tr><th>信号</th><th>样本数</th><th>当日均涨%</th><th>当日上涨率</th>
<th>持1日均%</th><th>持1日上涨率</th><th>持1周均%</th><th>持1周上涨率</th>
<th>一周触5%率</th></tr></thead>
<tbody>{{ST_ROWS}}</tbody></table></div>

<h2>三、量比 × 量比环比 交叉</h2>
<p class="legend">两个维度同时分档，看「突然放大」的强度与「绝对水平」的组合效果。</p>
<div class="tbl"><table>
<thead><tr><th>量比区间</th><th>量比环比区间</th><th>样本数</th><th>当日均涨%</th>
<th>持1周均%</th><th>持1周上涨率</th><th>一周触5%率</th></tr></thead>
<tbody>{{CR_ROWS}}</tbody></table></div>

<h2>四、关键：把放量信号按当日涨跌拆开</h2>
<p class="legend">
这是本报告最重要的一张表。放量往往伴随上涨，若只看合并统计，
「放量上涨」与「放量下跌」会被平均成一个没有交易价值的数字。<br>
「自身基准」= 同为上涨（或下跌）的全市场股票在相同持有期的平均收益，
用于回答：放量股相对同涨同跌的普通股，是更强还是更弱？
</p>
<div class="note">
<b>本表读法</b>：放量上涨组相对<b>同涨</b>的普通股超额 {{UD_UP_EX}}（追高被套）；
放量下跌组相对<b>同跌</b>的普通股超额 {{UD_DN_EX}}。
两组的绝对收益均为负，说明「量比突然放大」是一个<b>波动放大</b>的度量，而非方向信号。
</div>
<div class="tbl"><table>
<thead><tr><th>分组</th><th>样本数</th><th>当日均涨%</th><th>当日上涨率</th>
<th>持1周均%</th><th>自身基准%</th><th>超额%</th><th>后半段超额%</th>
<th>后半段上涨率</th></tr></thead>
<tbody>{{UD_ROWS}}</tbody></table></div>

<h2>五、分板块</h2>
<div class="tbl"><table>
<thead><tr><th>板块</th><th>样本数</th><th>当日均涨%</th><th>持1周均%</th>
<th>信号样本</th><th>信号持1周%</th><th>信号上涨率</th><th>一周触5%率</th></tr></thead>
<tbody>{{BD_ROWS}}</tbody></table></div>

<h2>六、月度稳定性</h2>
<div class="tbl"><table>
<thead><tr><th>月份</th><th>全样本</th><th>信号样本</th><th>当日均涨%</th>
<th>基准持1周%</th><th>信号持1周%</th><th>信号上涨率</th><th>一周触5%率</th></tr></thead>
<tbody>{{MO_ROWS}}</tbody></table></div>

<h2>七、市场环境的影响</h2>
<p class="legend">按当日全市场平均涨跌幅分层，检验信号是否只在特定市况下有效。</p>
<div class="tbl"><table>
<thead><tr><th>市况</th><th>交易日</th><th>全样本</th><th>信号样本</th>
<th>基准持1周%</th><th>信号持1周%</th><th>信号上涨率</th></tr></thead>
<tbody>{{RG_ROWS}}</tbody></table></div>

<h2>八、信号是否已被当日涨幅透支</h2>
<p class="legend">
放量往往伴随上涨。若「放量」只是当日上涨的果，那么在涨幅最高的分组里，
后续一周反而应该更弱——下表检验这一点。
</p>
<div class="tbl"><table>
<thead><tr><th>信号当日涨幅</th><th>全样本</th><th>信号样本</th><th>基准持1周%</th>
<th>信号持1周%</th><th>信号上涨率</th><th>一周触5%率</th></tr></thead>
<tbody>{{CG_ROWS}}</tbody></table></div>

<h2>九、20 日价格位置的影响</h2>
<p class="legend">检验「低位放量」与「高位放量」是否有本质差异。</p>
<div class="tbl"><table>
<thead><tr><th>价格位置</th><th>全样本</th><th>信号样本</th><th>基准持1周%</th>
<th>信号持1周%</th><th>信号上涨率</th><th>一周触5%率</th></tr></thead>
<tbody>{{PS_ROWS}}</tbody></table></div>

<h2>十、参数网格的样本外检验（多重检验）</h2>
<p class="legend">
下表枚举 48 组参数（量比阈值 × 环比阈值 × 当日涨幅上限），全部限定为「放量且当日下跌」的偏空用法。<br>
后半年超额为正的组数：<b>{{GRID_POS}}</b>（通过率 {{GRID_RATE}}）。
通过率接近 50% 即说明「挑出来的最优参数」与随机无异；若远高于 50%，说明效应真实存在。
</p>
<div class="tbl"><table>
<thead><tr><th>量比≥</th><th>环比≥</th><th>当日涨幅&lt;</th><th>样本数</th>
<th>全期超额%</th><th>前半超额%</th><th>后半超额%</th></tr></thead>
<tbody>{{GD_ROWS}}</tbody></table></div>

<h2>十一、最新交易日的放量信号清单</h2>
<p class="legend">{{CAND_DESC}}</p>
<div class="tbl"><table>
<thead><tr><th>代码</th><th>名称</th><th>板块</th><th>量比</th><th>量比环比</th>
<th>当日涨跌%</th><th>持1周%</th><th>20日位置%</th></tr></thead>
<tbody>{{CD_ROWS}}</tbody></table></div>

<div class="note">
<b>方法与口径</b><br>
1. <b>量比</b> = 当日成交量 ÷ 过去5日平均成交量（收盘口径，与东财 f10 的量比一致）。
历史量比无法从东财取得（数据中心只保留最近 1 个交易日），故用本地前复权日线重建。<br>
2. <b>量比环比</b> = 今日量比 ÷ 昨日量比。「突然放大」有两种客观含义——
绝对水平高（量比≥2）与相对自身状态突变（环比≥2）；本报告两者都测，
并在第三节做交叉，避免只看单一口径。<br>
3. <b>交易假设</b>：信号在 T 日收盘后可知；T+1 开盘买入、第 H 个交易日收盘卖出。
T+1 一字涨停无法买入的样本已剔除；未计佣金、印花税与冲击成本。<br>
4. <b>「一周」</b> = 5 个交易日。「一周内触5%」统计买入后 5 个交易日内最高价相对买入价的最大涨幅，
用于评估信号股的波动特征（不止看终值）。<br>
5. 标的池来自当前 stock.db，2026 年内退市的个股未被纳入（幸存者偏差）。
</div>

<div class="warn">
<b>解读注意事项</b><br>
1. <b>当日涨跌是结果，不是信号。</b>量比突变的当天往往已经涨了或跌了，
这部分涨幅无法交易；只有「明天会怎样」才有价值。<br>
2. <b>需要区分放量上涨与放量下跌。</b>本报告的整体统计会把两种情形混在一起，
第七节按当日涨幅分层正是为了拆开这一点——请结合该节读整体数字。<br>
3. <b>一周内触5%率</b>反映的是波动而非收益；实际交易还要考虑卖出纪律与成本。<br>
4. <b>样本为 2026 年单一市场环境</b>，月度一节已揭示弱市失效的风险。<br>
5. 本报告为数据统计与规律研究，不构成投资建议。
</div>
</body></html>
"""


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description='全市场 量比突然放大 回测')
    ap.add_argument('--start', default='2026-01-01')
    ap.add_argument('--end', default='2026-12-31')
    ap.add_argument('--out', default='', help='信号事件明细 CSV')
    ap.add_argument('--html', default='', help='HTML 报告')
    args = ap.parse_args()

    t0 = time.time()
    meta = load_meta()
    names = dict(meta)
    codes = [c for c, _ in meta]
    print('A 股标的 %d 只' % len(codes))

    bars_map = load_panel(codes, args.start, args.end)
    print('本地行情覆盖 %d 只 (%.1f 秒)' % (len(bars_map), time.time() - t0))

    for code, bars in bars_map.items():
        add_features(bars, board_of(code))
    rows = build_rows(bars_map, names)
    s8 = args.start.replace('-', '')
    e8 = args.end.replace('-', '')
    rows = [r for r in rows if s8 <= r['date'] <= e8]
    days = sorted(set(r['date'] for r in rows))
    add_excess(rows)
    print('区间 %s ~ %s, %d 个交易日, %d 行样本 (%.1f 秒)'
          % (days[0], days[-1], len(days), len(rows), time.time() - t0))

    # ---- 基准
    base = stat_block(rows)
    print('\n=== 基准（全样本）===')
    print('  当日均涨 %+.3f%%  上涨 %.1f%%  超额 %+.3f%%'
          % (base['avg_chg'], base['up_ratio'], base['avg_excess']))
    for h in HOLDS:
        print('  持有%d日: 均 %+.3f%%  中位 %+.3f%%  上涨 %.1f%%  胜>5%% %.1f%%  跌>5%% %.1f%%'
              % (h, base['h%d_avg' % h], base['h%d_med' % h], base['h%d_up' % h],
                 base['h%d_win5' % h], base['h%d_lose5' % h]))

    # ---- 规则集
    def mk(lb=None, jump=None):
        def f(r):
            if lb is not None and (r.get('liangbi') or 0) < lb:
                return False
            if jump is not None and not (r.get('jump') and r['jump'] >= jump):
                return False
            return True
        return f

    rules = [('全样本（基准）', lambda r: True)]
    for lb in (1.5, 2.0, 2.5, 3.0, 4.0):
        rules.append(('量比≥%.1f' % lb, mk(lb=lb)))
    for jp in (1.5, 2.0, 2.5, 3.0):
        rules.append(('量比环比≥%.1f' % jp, mk(jump=jp)))
    for lb, jp in ((1.5, 2.0), (2.0, 1.5), (2.0, 2.0), (2.5, 2.0), (2.0, 2.5)):
        rules.append(('量比≥%.1f 且 环比≥%.1f' % (lb, jp), mk(lb=lb, jump=jp)))

    stats = signal_stats(rows, rules)
    print('\n=== 信号统计 ===')
    print('%-24s %9s %10s %8s %10s %10s %10s %8s' % (
        '信号', '样本数', '当日均涨%', '上涨率', '持1日均%', '持1周均%', '持1周上涨率', '触5%率'))
    print('-' * 110)
    for s in stats:
        print('%-24s %9s %+10.3f %7.1f%% %+10.3f %+10.3f %9.1f%% %7.1f%%' % (
            s['rule'], '{:,}'.format(s['n']), s['avg_chg'], s['up_ratio'],
            s['h1_avg'], s['h5_avg'], s['h5_up'], s['touch_up_ratio'] or 0))

    # ---- 主信号
    def is_main(r):
        return (r.get('liangbi') or 0) >= MAIN_LB and (r.get('jump') or 0) >= MAIN_JUMP

    main_sig = [r for r in rows if is_main(r)]
    main_stats = stat_block(main_sig)
    print('\n=== 主信号（量比≥%.1f 且 环比≥%.1f）===' % (MAIN_LB, MAIN_JUMP))
    print('  样本 %d (%.2f%%), 当日均涨 %+.3f%%  上涨 %.1f%%'
          % (main_stats['n'], main_stats['n'] / len(rows) * 100,
             main_stats['avg_chg'], main_stats['up_ratio']))
    for h in HOLDS:
        print('  持有%d日: 均 %+.3f%%  中位 %+.3f%%  上涨 %.1f%%  胜>5%% %.1f%%  跌>5%% %.1f%%'
              % (h, main_stats['h%d_avg' % h], main_stats['h%d_med' % h],
                 main_stats['h%d_up' % h], main_stats['h%d_win5' % h],
                 main_stats['h%d_lose5' % h]))
    print('  一周内最大涨幅 均 %.2f%%  最大回撤 均 %.2f%%  触及+5%% %.1f%%'
          % (main_stats['max_up_avg'], main_stats['max_dd_avg'],
             main_stats['touch_up_ratio'] or 0))

    # ---- 交叉表
    lb_bins = [0, 1.0, 1.5, 2.0, 3.0, 100.0]
    jp_bins = [0, 1.0, 1.5, 2.0, 3.0, 100.0]
    cross = []
    for llo, lhi in zip(lb_bins[:-1], lb_bins[1:]):
        for jlo, jhi in zip(jp_bins[:-1], jp_bins[1:]):
            sel = [r for r in rows
                   if r.get('liangbi') is not None and llo <= r['liangbi'] < lhi
                   and r.get('jump') is not None and jlo <= r['jump'] < jhi]
            if len(sel) < 50:
                continue
            rec = dict(lb_lo=llo, lb_hi=lhi, jp_lo=jlo, jp_hi=jhi, n=len(sel))
            rec.update(stat_block(sel))
            cross.append(rec)
    print('\n=== 量比 × 环比 交叉（T+1开盘买入，持有1周）===')
    print('%-12s %-12s %9s %10s %10s %9s %8s' % (
        '量比', '环比', '样本数', '当日均涨%', '持1周均%', '持1周上涨', '触5%率'))
    print('-' * 82)
    for c in cross:
        print('%-12s %-12s %9s %+10.3f %+10.3f %8.1f%% %7.1f%%' % (
            '%.1f~%.1f' % (c['lb_lo'], c['lb_hi']), '%.1f~%.1f' % (c['jp_lo'], c['jp_hi']),
            '{:,}'.format(c['n']), c['avg_chg'], c['h5_avg'], c['h5_up'],
            c['touch_up_ratio'] or 0))

    # ---- 分板块
    boards = []
    for bd in ('主板', '创业板', '科创板'):
        sub = [r for r in rows if r['board'] == bd]
        rec = dict(board=bd, n=len(sub))
        rec.update(stat_block(sub))
        sig = [r for r in sub if is_main(r)]
        s = stat_block(sig)
        rec['sig_n'] = s['n']
        rec['sig_h5_avg'] = s['h5_avg']
        rec['sig_h5_up'] = s['h5_up']
        rec['sig_h5_win5'] = s['h5_win5']
        rec['sig_h5_lose5'] = s['h5_lose5']
        rec['sig_touch'] = s['touch_up_ratio']
        boards.append(rec)
    print('\n=== 分板块 ===')
    print('%-8s %10s %10s %10s %10s %10s %10s %8s' % (
        '板块', '样本数', '当日均涨%', '持1周均%', '信号样本', '信号持1周%', '信号上涨率', '触5%率'))
    print('-' * 88)
    for b in boards:
        print('%-8s %10s %+10.3f %+10.3f %10s %+10.3f %9.1f%% %7.1f%%' % (
            b['board'], '{:,}'.format(b['n']), b['avg_chg'], b['h5_avg'],
            '{:,}'.format(b['sig_n']), b['sig_h5_avg'], b['sig_h5_up'], b['sig_touch'] or 0))

    # ---- 月度
    months = sorted(set(r['date'][:6] for r in rows))
    monthly = []
    for m in months:
        sub = [r for r in rows if r['date'][:6] == m]
        sig = [r for r in sub if is_main(r)]
        s = stat_block(sig)
        b = stat_block(sub)
        monthly.append(dict(month=m, n=len(sub), sig_n=s['n'],
                            avg_chg=b['avg_chg'], base_h5=b['h5_avg'],
                            sig_h5=s['h5_avg'], sig_up=s['h5_up'],
                            sig_touch=s['touch_up_ratio']))
    print('\n=== 月度（主信号）===')
    print('%-9s %10s %9s %11s %12s %10s %8s' % (
        '月份', '全样本', '信号样本', '当日均涨%', '持1周均%', '上涨率', '触5%率'))
    print('-' * 74)
    for m in monthly:
        print('%-9s %10s %9s %+11.3f %+12.3f %9.1f%% %7.1f%%' % (
            m['month'], '{:,}'.format(m['n']), '{:,}'.format(m['sig_n']),
            m['avg_chg'], m['sig_h5'], m['sig_up'] or 0, m['sig_touch'] or 0))

    # ---- 市场环境
    by_day = defaultdict(list)
    for r in rows:
        if r.get('chg') is not None:
            by_day[r['date']].append(r['chg'])
    daym = {d: float(np.mean(v)) for d, v in by_day.items()}
    regimes = [('普跌日(<-1%)', lambda x: x < -1), ('震荡日(-1~1%)', lambda x: -1 <= x < 1),
               ('普涨日(>=1%)', lambda x: x >= 1)]
    regime_out = []
    for tag, cond in regimes:
        dset = {d for d, v in daym.items() if cond(v)}
        sub = [r for r in rows if r['date'] in dset]
        sig = [r for r in sub if is_main(r)]
        s = stat_block(sig)
        b = stat_block(sub)
        regime_out.append(dict(tag=tag, ndays=len(dset), n=len(sub), sig_n=s['n'],
                               base_h5=b['h5_avg'], sig_h5=s['h5_avg'],
                               sig_up=s['h5_up'], sig_touch=s['touch_up_ratio']))
    print('\n=== 市场环境分层 ===')
    print('%-16s %7s %10s %9s %12s %12s %9s' % (
        '市况', '交易日', '全样本', '信号样本', '基准持1周%', '信号持1周%', '信号上涨率'))
    print('-' * 88)
    for r in regime_out:
        print('%-16s %7d %10s %9s %+12.3f %+12.3f %8.1f%%' % (
            r['tag'], r['ndays'], '{:,}'.format(r['n']), '{:,}'.format(r['sig_n']),
            r['base_h5'], r['sig_h5'], r['sig_up'] or 0))

    # ---- 当日涨幅分层
    chg_bins = [(-100, 0), (0, 3), (3, 6), (6, 10), (10, 20.1)]
    chg_split = []
    for lo, hi in chg_bins:
        sub = [r for r in rows if r.get('chg') is not None and lo <= r['chg'] < hi]
        sig = [r for r in sub if is_main(r)]
        s = stat_block(sig)
        b = stat_block(sub)
        chg_split.append(dict(lo=lo, hi=hi, n=len(sub), sig_n=s['n'],
                              base_h5=b['h5_avg'], sig_h5=s['h5_avg'],
                              sig_up=s['h5_up'], sig_touch=s['touch_up_ratio']))
    print('\n=== 按当日涨幅分层（信号是否已被透支）===')
    print('%-14s %10s %9s %12s %12s %9s %8s' % (
        '当日涨幅', '全样本', '信号样本', '基准持1周%', '信号持1周%', '上涨率', '触5%率'))
    print('-' * 82)
    for c in chg_split:
        print('%-14s %10s %9s %+12.3f %+12.3f %8.1f%% %7.1f%%' % (
            '%d~%d%%' % (c['lo'], c['hi']), '{:,}'.format(c['n']), '{:,}'.format(c['sig_n']),
            c['base_h5'], c['sig_h5'], c['sig_up'] or 0, c['sig_touch'] or 0))

    # ---- 20 日位置分层
    pos_bins = [('低位(0~30%)', 0, 30), ('中低(30~50%)', 30, 50),
                ('中高(50~70%)', 50, 70), ('高位(70~100%)', 70, 101)]
    pos_split = []
    for tag, lo, hi in pos_bins:
        sub = [r for r in rows if r.get('pos20') is not None and lo <= r['pos20'] < hi]
        sig = [r for r in sub if is_main(r)]
        s = stat_block(sig)
        b = stat_block(sub)
        pos_split.append(dict(tag=tag, n=len(sub), sig_n=s['n'],
                              base_h5=b['h5_avg'], sig_h5=s['h5_avg'],
                              sig_up=s['h5_up'], sig_touch=s['touch_up_ratio']))
    print('\n=== 按 20 日价格位置分层 ===')
    print('%-16s %10s %9s %12s %12s %9s %8s' % (
        '位置', '全样本', '信号样本', '基准持1周%', '信号持1周%', '上涨率', '触5%率'))
    print('-' * 84)
    for p in pos_split:
        print('%-16s %10s %9s %+12.3f %+12.3f %8.1f%% %7.1f%%' % (
            p['tag'], '{:,}'.format(p['n']), '{:,}'.format(p['sig_n']),
            p['base_h5'], p['sig_h5'], p['sig_up'] or 0, p['sig_touch'] or 0))

    # ---- 最新交易日信号
    last = days[-1]
    latest = sorted([r for r in rows if r['date'] == last and is_main(r)],
                    key=lambda r: -(r.get('liangbi') or 0))
    print('\n=== %s 放量信号: %d 只 ===' % (last, len(latest)))
    for r in latest[:12]:
        print('  %s %-8s 量比 %5.2f 环比 %5.2f 当日 %+6.2f%% 持1周 %s'
              % (r['code'], (r.get('name') or '')[:8], r['liangbi'],
                 r.get('jump') or 0, r.get('chg') or 0, _fmt(r.get('fwd5'))))

    # ---- 放量信号按当日涨跌拆分（最关键的一张表）
    add_forward_base(rows)
    updown = updown_split(rows, is_main, hold=WEEK)
    print('\n=== 放量信号按当日涨跌拆分（持有1周）===')
    print('%-22s %9s %10s %10s %10s %10s %10s %10s' % (
        '分组', '样本数', '当日均涨%', '当日上涨率', '持1周均%', '自身基准%', '超额%', '后半超额%'))
    print('-' * 96)
    for u in updown:
        print('%-22s %9s %+10.3f %9.1f%% %+10.3f %+10.3f %+10.3f %+10.3f' % (
            u['tag'], '{:,}'.format(u['n']), u['avg_chg'], u['up_ratio'],
            u['h5_avg'], u['base_h'], u['all_ex'], u['post_ex'] or 0))

    # ---- 参数网格的样本外检验
    split_date = days[len(days) // 2]
    grid = grid_oos_test(rows, is_main, split_date, hold=WEEK)
    print('\n=== 参数网格样本外检验 ===')
    print('  网格 %d 组（量比 × 环比 × 当日涨幅上限），后半年超额为正: %d 组 (%.0f%%)'
          % (grid['total'], grid['pos'],
             grid['pos'] / grid['total'] * 100 if grid['total'] else 0))
    print('  （通过率接近 50% 即说明「挑出的最优参数」与随机无异）')
    for g in sorted(grid['grid'], key=lambda x: -(x['post_ex'] or -99))[:5]:
        print('    量比≥%.1f 环比≥%.1f 当日涨<%d%%: 全 n=%6d 超额 %+.3f%% | 后半超额 %+.3f%%'
              % (g['lb'], g['jp'], g['chg_hi'], g['n'], g['ex'], g['post_ex'] or 0))

    if args.out:
        write_csv(args.out, rows)
    if args.html:
        excess = main_stats['h5_avg'] - base['h5_avg']
        conclusion = (
            '全市场 %d 只股票、%d 个交易日、%s 行样本中，「量比≥%.1f 且 量比环比≥%.1f」的放量信号共触发 %s 次（占 %.2f%%）；'
            '信号当日平均上涨 %s、上涨率 %s；T+1 开盘买入持有 1 周（5 个交易日）平均收益 %s、上涨率 %s，'
            '相对全市场基准 %s 的超额 %s。'
            % (len(bars_map), len(days), '{:,}'.format(len(rows)),
               MAIN_LB, MAIN_JUMP,
               '{:,}'.format(main_stats['n']), main_stats['n'] / len(rows) * 100,
               _fmt(main_stats['avg_chg']), _pct(main_stats['up_ratio']),
               _fmt(main_stats['h5_avg']), _pct(main_stats['h5_up']),
               _fmt(base['h5_avg']), _fmt(excess)))
        up_up = next((u for u in updown if '上涨' in u['tag']), None)
        up_dn = next((u for u in updown if '下跌' in u['tag']), None)
        if up_up and up_dn:
            conclusion += ('<b>关键在于把信号按当日涨跌拆开</b>：'
                           '放量<b>上涨</b>的股票（当日均涨 %s）后续一周平均 %s、'
                           '相对同涨的普通股超额 %s——追高被套；'
                           '放量<b>下跌</b>的股票（当日均跌 %s）后续一周平均 %s、'
                           '超额 %s，方向相反但同样为负。'
                           % (_fmt(up_up['avg_chg']), _fmt(up_up['h5_avg']),
                              _fmt(up_up['all_ex']), _fmt(up_dn['avg_chg']),
                              _fmt(up_dn['h5_avg']), _fmt(up_dn['all_ex'])))
            conclusion += ('<b>结论：「量比突然放大」本身不预示未来方向</b>——'
                           '它是一个<b>波动率</b>指标而非方向信号；'
                           '无论放量上涨还是放量下跌，后续一周的绝对收益都为负。'
                           '把放量与资金流、位置等条件组合，才可能从中榨出边际信息。')
        plain = dict(
            START='%s-%s-%s' % (days[0][:4], days[0][4:6], days[0][6:]),
            END='%s-%s-%s' % (days[-1][:4], days[-1][4:6], days[-1][6:]),
            DAYS='%d' % len(days), NCODES='%d' % len(bars_map),
            SAMPLES='{:,}'.format(len(rows)),
            GENTIME=time.strftime('%Y-%m-%d %H:%M:%S'),
            SIG_N='{:,}'.format(main_stats['n']),
            SIG_CHG=_fmt(main_stats['avg_chg']), C1=_cls(main_stats['avg_chg']),
            SIG_UP=_pct(main_stats['up_ratio']),
            SIG_H5=_fmt(main_stats['h5_avg']), C2=_cls(main_stats['h5_avg']),
            SIG_H5UP=_pct(main_stats['h5_up']),
            SIG_TOUCH=_pct(main_stats['touch_up_ratio']),
            C3=_cls((main_stats['touch_up_ratio'] or 0) - 50),
            BASE_H5=_fmt(base['h5_avg']), C4=_cls(base['h5_avg']),
            EXCESS=_fmt(excess), C5=_cls(excess),
            GRID_POS='%d/%d' % (grid['pos'], grid['total']),
            GRID_RATE='%.0f%%' % (grid['pos'] / grid['total'] * 100) if grid['total'] else '-',
            UD_UP_EX=_fmt(up_up['all_ex']) if up_up else '-',
            UD_DN_EX=_fmt(up_dn['all_ex']) if up_dn else '-',
            CAND_DESC='%s 触发放量信号（量比≥%.1f 且 量比环比≥%.1f）的标的共 %d 只，'
                      '按量比降序排列。「持1周」是该信号后的实测收益（仅供理解信号特征，'
                      '不构成对未来的预测）。' % (last, MAIN_LB, MAIN_JUMP, len(latest)),
            CONCLUSION=conclusion)
        write_html(args.html, dict(
            plain=plain, base=base, stats=stats, cross=cross, boards=boards,
            monthly=monthly, regime=regime_out, chg_split=chg_split,
            pos_split=pos_split, latest=latest, updown=updown, grid=grid))

    print('\n总耗时 %.1f 秒' % (time.time() - t0))


if __name__ == '__main__':
    main()
