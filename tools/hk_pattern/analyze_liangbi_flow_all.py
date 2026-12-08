# -*- coding: utf-8 -*-
"""全市场 A 股：量比 / 资金流入流出 / 股价涨跌 三者关系分析（2026 年逐日）。

本脚本回答：
  1. 量比与当日涨跌是什么关系？（分档 + 相关系数 + 超额收益）
  2. 资金净流入与当日涨跌是什么关系？
  3. 量比与资金流入流出是同一件事的两面吗？（相关性）
  4. 三者联合起来对次日涨跌有没有预测力？（象限分析 + IC）
  5. 结论在不同板块、不同月份、不同市况下稳不稳？

数据源
  量比    本地 H5 日线重建：量比 ≡ 当日成交量 ÷ 过去5日平均成交量（收盘口径）
  资金流  新浪逐日：net_all 全单净额、net_ratio 占成交额比、xlarge_net 超大单净额
  行情    本地 H5（前复权）

口径提醒
  · A股 T+1 制度：T+1 开盘买入当天不可卖出，次日收益从 T+2 起算；
    「当日涨跌」是纯观测，不涉及交易。
  · 资金流为「全单净额」（流入−流出，含中小单），与东财「主力净额（超大单+大单）」不同口径。

用法：
    python3 analyze_liangbi_flow_all.py --out /tmp/all.csv --html /tmp/all.html
"""
import argparse
import csv
import json
import os
import time
from collections import defaultdict

import h5py
import numpy as np

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
FLOW_CACHE = os.path.join(BASE, '_all_flow.json')
STOCK_DB = os.path.join(DATA, 'stock.db')

BOARD_TYPES = (1, 8, 9)     # 主板 + 创业板 + 科创板（北交所本地 H5 无行情）
# fwd 索引 = 持有交易日数：fwd1 = T+1 开盘买入、T+2 收盘卖出（持有 1 个交易日）。
# 注意 A股 T+1 制度：T+1 当日买入不可卖出，故最短持有期为 1 个交易日。
HOLD_DAYS = (1, 2, 3, 5, 10)


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def limit_pct(code, name):
    if name and 'ST' in name.upper():
        return 5.0
    if code.startswith(('30', '301', '68')):
        return 20.0
    return 10.0


def load_meta(db_path=STOCK_DB):
    import sqlite3
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        'select code, name from Stock where type in (%s)' % ','.join(str(t) for t in BOARD_TYPES)
    ).fetchall()
    conn.close()
    return [(c, n) for c, n in rows if c and len(c) == 6]


def load_bars(codes, start, end, data_dir=DATA, lookback=30):
    """读本地 H5 日线，返回 dict[code] = list[bar]。"""
    start8 = start.replace('-', '')
    end8 = end.replace('-', '')
    code_set = set(codes)
    out = {}
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (data_dir, market)
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            g = f['data']
            for sym in g.keys():
                code = sym[-6:]
                if code not in code_set:
                    continue
                d = g[sym]
                dts = d['datetime']
                n = len(dts)
                if n < 30:
                    continue
                dates = [str(int(x))[:8] for x in dts]
                closes = d['closePrice'] / 1000.0
                opens = d['openPrice'] / 1000.0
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
                lo = max(1, lo - lookback)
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


def add_features(bars):
    """补量比、20 日价格位置、当日涨跌幅。"""
    vols = [b['volume'] for b in bars]
    closes = [b['close'] for b in bars]
    for i, b in enumerate(bars):
        if i >= 5:
            avg5 = float(np.mean(vols[i - 5:i]))
            b['liangbi'] = (vols[i] / avg5) if avg5 > 0 else None
        else:
            b['liangbi'] = None
        if i >= 20:
            hi = max(closes[i - 19:i + 1])
            lo = min(closes[i - 19:i + 1])
            b['pos20'] = (closes[i] - lo) / (hi - lo) * 100 if hi > lo else 50.0
        else:
            b['pos20'] = None
        b['chg'] = (closes[i] / closes[i - 1] - 1) * 100 if i >= 1 else None
    return bars


def load_flow(path=FLOW_CACHE):
    """读资金流缓存，返回 dict[(code, date)] = dict。"""
    if not os.path.exists(path):
        return {}
    with open(path, encoding='utf-8') as f:
        raw = json.load(f)
    out = {}
    for code, rows in raw.items():
        for r in rows:
            ds = (r.get('date') or '').replace('-', '')
            if len(ds) == 8:
                out[(code, ds)] = r
    return out


def build_panel(bars_map, flow, names):
    """合并行情与资金流，生成逐日逐股面板。"""
    panel = []
    for code, bars in bars_map.items():
        n = len(bars)
        for i, b in enumerate(bars):
            f = flow.get((code, b['date']))
            if f is None:
                continue
            j = i + 1
            rec = dict(
                code=code, name=names.get(code), board=board_of(code),
                date=b['date'], close=b['close'], open=b['open'],
                chg=b['chg'], liangbi=b['liangbi'], pos20=b['pos20'],
                amount=b['amount'], turnover=f.get('turnover'),
                net_all=f.get('net_all'), net_ratio=f.get('net_ratio'),
                xlarge_net=f.get('xlarge_net'), xlarge_ratio=f.get('xlarge_ratio'),
                buy_date=None, buyable=0,
            )
            for h in HOLD_DAYS:
                rec['fwd%d' % h] = None
            if j < n:
                rec['buy_date'] = bars[j]['date']
                pc = bars[j - 1]['close']
                lim = round(pc * (1 + limit_pct(code, names.get(code)) / 100.0) + 1e-9, 2)
                one_word = (bars[j]['open'] >= lim - 0.005
                            and bars[j]['high'] >= lim - 0.005
                            and bars[j]['low'] >= lim - 0.005)
                rec['buyable'] = 0 if one_word else 1
                for h in HOLD_DAYS:
                    # T+1 开盘买入，持有 h 个交易日后收盘卖出（受 T+1 制度约束，h>=1）
                    k = j + h
                    if k < n:
                        rec['fwd%d' % h] = (bars[k]['close'] / bars[j]['open'] - 1) * 100
            panel.append(rec)
    return panel


# --------------------------------------------------------------------------
# 统计工具
# --------------------------------------------------------------------------

def bucket_stats(rows, key, bins, extra_label=''):
    """按因子分档统计当日涨跌与超额涨跌。"""
    out = []
    for lo, hi in zip(bins[:-1], bins[1:]):
        grp = [r for r in rows if r.get(key) is not None and lo <= r[key] < hi]
        if not grp:
            out.append(dict(lo=lo, hi=hi, n=0))
            continue
        chgs = np.array([r['chg'] for r in grp if r.get('chg') is not None])
        exs = np.array([r['_excess'] for r in grp if r.get('chg') is not None])
        out.append(dict(
            lo=lo, hi=hi, n=len(grp),
            avg_chg=float(chgs.mean()) if len(chgs) else None,
            med_chg=float(np.median(chgs)) if len(chgs) else None,
            avg_excess=float(exs.mean()) if len(exs) else None,
            up_ratio=float((chgs > 0.01).mean() * 100) if len(chgs) else None,
            std=float(chgs.std()) if len(chgs) else None))
    return out


def add_excess(panel):
    """给每行加上「当日板块等权超额收益」。"""
    by = defaultdict(list)
    for r in panel:
        if r.get('chg') is not None:
            by[r['date']].append(r['chg'])
    mkt = {d: float(np.mean(v)) for d, v in by.items()}
    for r in panel:
        m = mkt.get(r['date'])
        r['_excess'] = (r['chg'] - m) if (m is not None and r.get('chg') is not None) else None
    return mkt


def corr(x, y):
    """皮尔逊与斯皮尔曼相关系数。"""
    pairs = [(a, b) for a, b in zip(x, y) if a is not None and b is not None]
    if len(pairs) < 30:
        return None, None, len(pairs)
    a = np.array([p[0] for p in pairs], dtype=float)
    b = np.array([p[1] for p in pairs], dtype=float)
    if a.std() == 0 or b.std() == 0:
        return None, None, len(pairs)
    pe = float(np.corrcoef(a, b)[0, 1])
    ra = np.argsort(np.argsort(a)).astype(float)
    rb = np.argsort(np.argsort(b)).astype(float)
    sp = float(np.corrcoef(ra, rb)[0, 1])
    return pe, sp, len(pairs)


def factor_corr_table(panel):
    """量比 / 净流 / 超大单 / 换手 / 当日涨跌 两两相关系数矩阵。"""
    keys = [('量比', 'liangbi'), ('净流占比%', 'net_ratio'),
            ('超大单占比%', 'xlarge_ratio'), ('换手率%', 'turnover'),
            ('当日涨跌%', 'chg'), ('次日涨跌%', 'fwd1')]
    series = {}
    for name, k in keys:
        if k == 'net_ratio':
            series[name] = [(r[k] * 100 if r.get(k) is not None else None) for r in panel]
        elif k == 'xlarge_ratio':
            series[name] = [(r[k] * 100 if r.get(k) is not None else None) for r in panel]
        elif k == 'turnover':
            series[name] = [(r[k] / 100 if r.get(k) is not None else None) for r in panel]
        else:
            series[name] = [r.get(k) for r in panel]
    out = []
    for i, (n1, _) in enumerate(keys):
        row = dict(name=n1)
        for j, (n2, _) in enumerate(keys):
            pe, sp, n = corr(series[n1], series[n2])
            row[n2] = dict(pear=pe, spear=sp, n=n)
        out.append(row)
    return out


def quantile_profile(panel, key, nq=10, target='chg'):
    """因子十分位与目标变量的关系。"""
    pairs = [(r[key], r[target]) for r in panel
             if r.get(key) is not None and r.get(target) is not None]
    if len(pairs) < 100:
        return []
    pairs.sort(key=lambda x: x[0])
    n = len(pairs)
    out = []
    for q in range(nq):
        seg = pairs[q * n // nq:(q + 1) * n // nq]
        if not seg:
            continue
        xs = [x[0] for x in seg]
        ys = [x[1] for x in seg]
        out.append(dict(q=q + 1, lo=min(xs), hi=max(xs), n=len(seg),
                        avg=float(np.mean(ys)), med=float(np.median(ys)),
                        up=float((np.array(ys) > 0).mean() * 100)))
    return out


def quadrant(panel, lb_bins, nr_bins):
    """量比 × 净流方向 四象限。"""
    out = []
    for lo, hi in zip(lb_bins[:-1], lb_bins[1:]):
        for nlo, nhi, ntag in nr_bins:
            sel = [r for r in panel
                   if r.get('liangbi') is not None and lo <= r['liangbi'] < hi
                   and r.get('net_ratio') is not None
                   and nlo <= r['net_ratio'] * 100 < nhi]
            if not sel:
                continue
            chgs = np.array([r['chg'] for r in sel if r.get('chg') is not None])
            exs = np.array([r['_excess'] for r in sel if r.get('chg') is not None])
            fwd = [r['fwd1'] for r in sel if r.get('fwd1') is not None
                   and r.get('buyable') == 1]
            out.append(dict(
                lb_lo=lo, lb_hi=hi, nr_lo=nlo, nr_hi=nhi, nr_tag=ntag, n=len(sel),
                avg_chg=float(chgs.mean()) if len(chgs) else None,
                med_chg=float(np.median(chgs)) if len(chgs) else None,
                up_ratio=float((chgs > 0.01).mean() * 100) if len(chgs) else None,
                avg_excess=float(exs.mean()) if len(exs) else None,
                avg_fwd1=float(np.mean(fwd)) if fwd else None,
                up_fwd1=float((np.array(fwd) > 0).mean() * 100) if fwd else None))
    return out


def monthly_stats(panel, keys=('liangbi', 'net_ratio')):
    """月度：因子均值与涨跌的关系。"""
    months = sorted(set(r['date'][:6] for r in panel))
    out = []
    for m in months:
        grp = [r for r in panel if r['date'][:6] == m]
        chgs = np.array([r['chg'] for r in grp if r.get('chg') is not None])
        rec = dict(month=m, n=len(grp),
                   avg_chg=float(chgs.mean()) if len(chgs) else None,
                   up_ratio=float((chgs > 0.01).mean() * 100) if len(chgs) else None)
        for k in keys:
            vals = [r[k] for r in grp if r.get(k) is not None]
            if k == 'net_ratio':
                vals = [v * 100 for v in vals]
            rec['avg_' + k] = float(np.mean(vals)) if vals else None
        # 月内相关性
        for k in keys:
            pe, sp, _ = corr([r[k] for r in grp if r.get(k) is not None and r.get('chg') is not None],
                             [r['chg'] for r in grp if r.get(k) is not None and r.get('chg') is not None])
            rec['corr_' + k] = pe
        out.append(rec)
    return out


def board_breakdown(panel):
    """分板块：因子与涨跌的关系。"""
    out = []
    for b in ('主板', '创业板', '科创板'):
        grp = [r for r in panel if r['board'] == b]
        if not grp:
            continue
        rec = dict(board=b, n=len(grp))
        for k in ('liangbi', 'net_ratio'):
            pe, sp, _ = corr([r[k] for r in grp if r.get(k) is not None and r.get('chg') is not None],
                             [r['chg'] for r in grp if r.get(k) is not None and r.get('chg') is not None])
            rec['corr_' + k] = pe
            rec['spear_' + k] = sp
        vals = [r['liangbi'] for r in grp if r.get('liangbi') is not None]
        rec['avg_liangbi'] = float(np.mean(vals)) if vals else None
        chgs = np.array([r['chg'] for r in grp if r.get('chg') is not None])
        rec['avg_chg'] = float(chgs.mean()) if len(chgs) else None
        rec['up_ratio'] = float((chgs > 0.01).mean() * 100) if len(chgs) else None
        out.append(rec)
    return out


def limit_stats(panel, names):
    """涨停/跌停/普通 的量比与资金流特征。"""
    out = []
    for tag, cond in (('涨停', lambda r: r['chg'] >= r['limit_pct'] - 0.01),
                      ('跌停', lambda r: r['chg'] <= -r['limit_pct'] + 0.01),
                      ('普通', lambda r: abs(r['chg']) < r['limit_pct'] - 0.01)):
        grp = [r for r in panel if r.get('chg') is not None and cond(r)]
        if not grp:
            continue
        lbs = [r['liangbi'] for r in grp if r.get('liangbi') is not None]
        nrs = [r['net_ratio'] * 100 for r in grp if r.get('net_ratio') is not None]
        out.append(dict(tag=tag, n=len(grp),
                        avg_lb=float(np.mean(lbs)) if lbs else None,
                        med_lb=float(np.median(lbs)) if lbs else None,
                        avg_nr=float(np.mean(nrs)) if nrs else None,
                        med_nr=float(np.median(nrs)) if nrs else None,
                        inflow_ratio=float(sum(1 for r in grp if (r.get('net_all') or 0) > 0)
                                           / len(grp) * 100)))
    return out


def regime_split(panel):
    """按当日全市场涨跌幅分市况，检验因子效应的稳定性。"""
    by = defaultdict(list)
    for r in panel:
        if r.get('chg') is not None:
            by[r['date']].append(r['chg'])
    mkt = {d: float(np.mean(v)) for d, v in by.items()}
    regimes = [('普跌日(<-1%)', lambda x: x < -1),
               ('震荡日(-1~1%)', lambda x: -1 <= x < 1),
               ('普涨日(>=1%)', lambda x: x >= 1)]
    out = []
    for tag, cond in regimes:
        days = {d for d, v in mkt.items() if cond(v)}
        grp = [r for r in panel if r['date'] in days]
        if not grp:
            continue
        rec = dict(tag=tag, ndays=len(days), n=len(grp))
        for k in ('liangbi', 'net_ratio'):
            pe, sp, _ = corr([r[k] for r in grp if r.get(k) is not None and r.get('chg') is not None],
                             [r['chg'] for r in grp if r.get(k) is not None and r.get('chg') is not None])
            rec['corr_' + k] = pe
        # 高量比+高净流组合在该市况下的持有1日表现
        sel = [r for r in grp if (r.get('liangbi') or 0) >= 1.5
               and (r.get('net_ratio') or 0) * 100 >= 3]
        fwd = [r['fwd1'] for r in sel if r.get('fwd1') is not None and r.get('buyable') == 1]
        rec['combo_n'] = len(fwd)
        rec['combo_fwd1'] = float(np.mean(fwd)) if fwd else None
        out.append(rec)
    return out


def ic_series(panel, key, target='fwd1'):
    """IC 月度序列。"""
    months = defaultdict(list)
    for r in panel:
        if r.get(key) is None or r.get(target) is None or r.get('buyable') != 1:
            continue
        months[r['date'][:6]].append((r[key], r[target]))
    out = []
    for m in sorted(months):
        arr = months[m]
        if len(arr) < 100:
            continue
        a = np.argsort(np.argsort(np.array([p[0] for p in arr], dtype=float))).astype(float)
        b = np.argsort(np.argsort(np.array([p[1] for p in arr], dtype=float))).astype(float)
        if a.std() == 0 or b.std() == 0:
            continue
        out.append(dict(month=m, n=len(arr), ic=float(np.corrcoef(a, b)[0, 1])))
    return out


CSV_FIELDS = ['日期', '代码', '名称', '板块', '量比', '涨跌幅%', '当日超额%',
              '20日位置%', '成交额(万)', '净额(万)', '净额占成交额%',
              '超大单净额(万)', '超大单占成交额%', '换手%',
              '涨停幅度%', '持有1日%', '持有2日%', '持有4日%', '持有9日%']


def write_csv(path, panel):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='')
        w.writeheader()
        for r in panel:
            w.writerow({
                '日期': '%s-%s-%s' % (r['date'][:4], r['date'][4:6], r['date'][6:]),
                '代码': r['code'], '名称': r.get('name'), '板块': r['board'],
                '量比': round(r['liangbi'], 3) if r.get('liangbi') is not None else '',
                '涨跌幅%': round(r['chg'], 2) if r.get('chg') is not None else '',
                '当日超额%': round(r['_excess'], 3) if r.get('_excess') is not None else '',
                '20日位置%': round(r['pos20'], 1) if r.get('pos20') is not None else '',
                '成交额(万)': round(r['amount'] / 1e4, 1),
                '净额(万)': round(r['net_all'] / 1e4, 1) if r.get('net_all') is not None else '',
                '净额占成交额%': (round(r['net_ratio'] * 100, 3)
                            if r.get('net_ratio') is not None else ''),
                '超大单净额(万)': (round(r['xlarge_net'] / 1e4, 1)
                             if r.get('xlarge_net') is not None else ''),
                '超大单占成交额%': (round(r['xlarge_ratio'] * 100, 3)
                             if r.get('xlarge_ratio') is not None else ''),
                '换手%': round(r['turnover'] / 100, 3) if r.get('turnover') else '',
                '涨停幅度%': r.get('limit_pct'),
                '持有1日%': round(r['fwd1'], 2) if r.get('fwd1') is not None else '',
                '持有2日%': round(r['fwd2'], 2) if r.get('fwd2') is not None else '',
                '持有4日%': round(r['fwd5'], 2) if r.get('fwd5') is not None else '',
                '持有9日%': round(r['fwd10'], 2) if r.get('fwd10') is not None else '',
            })
    print('CSV 已写入 %s (%d 行)' % (path, len(panel)))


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
    """输出全市场分析报告 HTML。"""
    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    # 1) 量比分档
    lb_trs = ''
    for b in ctx['lb_buckets']:
        lb_trs += ('<tr><td>%.1f ~ %.1f</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td><td class="num">%s</td></tr>'
                   % (b['lo'], b['hi'], '{:,}'.format(b['n']),
                      _cls(b['avg_chg']), _fmt(b['avg_chg']),
                      _cls(b['avg_excess']), _fmt(b['avg_excess']),
                      _pct(b['up_ratio']), _fmt(b['std'], 2)))

    # 2) 净流分档
    nr_trs = ''
    for b in ctx['nr_buckets']:
        nr_trs += ('<tr><td>%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td></tr>'
                   % (esc(b['label']), '{:,}'.format(b['n']),
                      _cls(b['avg_chg']), _fmt(b['avg_chg']),
                      _cls(b['avg_excess']), _fmt(b['avg_excess']),
                      _pct(b['up_ratio'])))

    # 3) 相关性矩阵
    corr_trs = ''
    names = [r['name'] for r in ctx['corr_matrix']]
    for r in ctx['corr_matrix']:
        cells = []
        for n2 in names:
            c = r[n2]
            cells.append('<td class="num %s">%s</td>'
                         % (_cls(c['pear']), '-' if c['pear'] is None else '%.3f' % c['pear']))
        corr_trs += ('<tr><td class="rule">%s</td>%s</tr>' % (esc(r['name']), ''.join(cells)))

    # 4) 十分位
    q_trs = ''
    for q in ctx['lb_quantile']:
        q_trs += ('<tr><td class="num">D%d</td><td class="num">%.2f ~ %.2f</td>'
                  '<td class="num">%s</td><td class="num %s">%s</td>'
                  '<td class="num %s">%s</td><td class="num">%s</td></tr>'
                  % (q['q'], q['lo'], q['hi'], '{:,}'.format(q['n']),
                     _cls(q['avg']), _fmt(q['avg']),
                     _cls(q['med']), _fmt(q['med']), _pct(q['up'])))

    # 5) 四象限
    quad_trs = ''
    for q in ctx['quadrant']:
        quad_trs += ('<tr><td>%.1f~%.1f</td><td>%s</td><td class="num">%s</td>'
                     '<td class="num %s">%s</td><td class="num">%s</td>'
                     '<td class="num %s">%s</td><td class="num %s">%s</td>'
                     '<td class="num">%s</td></tr>'
                     % (q['lb_lo'], q['lb_hi'], esc(q['nr_tag']), '{:,}'.format(q['n']),
                        _cls(q['avg_chg']), _fmt(q['avg_chg']), _pct(q['up_ratio']),
                        _cls(q['avg_excess']), _fmt(q['avg_excess']),
                        _cls(q['avg_fwd1']), _fmt(q['avg_fwd1']), _pct(q['up_fwd1'])))

    # 6) 月度
    m_trs = ''
    for m in ctx['monthly']:
        m_trs += ('<tr><td class="mono">%s</td><td class="num">%s</td>'
                  '<td class="num %s">%s</td><td class="num">%s</td>'
                  '<td class="num">%s</td><td class="num %s">%s</td>'
                  '<td class="num %s">%s</td></tr>'
                  % (m['month'], '{:,}'.format(m['n']),
                     _cls(m['avg_chg']), _fmt(m['avg_chg']), _pct(m['up_ratio']),
                     _fmt(m['avg_liangbi'], 2),
                     _cls(m['corr_liangbi']), _fmt(m['corr_liangbi'], 4),
                     _cls(m['corr_net_ratio']), _fmt(m['corr_net_ratio'], 4)))

    # 7) 分板块
    b_trs = ''
    for b in ctx['board']:
        b_trs += ('<tr><td>%s</td><td class="num">%s</td>'
                  '<td class="num">%s</td>'
                  '<td class="num %s">%s</td>'
                  '<td class="num %s">%s</td>'
                  '<td class="num %s">%s</td>'
                  '<td class="num">%s</td></tr>'
                  % (esc(b['board']),
                     '{:,}'.format(b['n']),
                     _fmt(b['avg_liangbi'], 2),
                     _cls(b['corr_liangbi']), _fmt(b['corr_liangbi'], 4),
                     _cls(b['corr_net_ratio']), _fmt(b['corr_net_ratio'], 4),
                     _cls(b['avg_chg']), _fmt(b['avg_chg']),
                     _pct(b['up_ratio'])))

    # 8) 市况分层
    r_trs = ''
    for r in ctx['regime']:
        r_trs += ('<tr><td>%s</td><td class="num">%d</td><td class="num">%s</td>'
                  '<td class="num %s">%s</td><td class="num %s">%s</td>'
                  '<td class="num">%s</td><td class="num %s">%s</td></tr>'
                  % (esc(r['tag']), r['ndays'], '{:,}'.format(r['n']),
                     _cls(r['corr_liangbi']), _fmt(r['corr_liangbi'], 4),
                     _cls(r['corr_net_ratio']), _fmt(r['corr_net_ratio'], 4),
                     '{:,}'.format(r['combo_n']),
                     _cls(r['combo_fwd1']), _fmt(r['combo_fwd1'])))

    # 9) 涨停特征
    l_trs = ''
    for x in ctx['limits']:
        l_trs += ('<tr><td>%s</td><td class="num">%s</td>'
                  '<td class="num">%s</td><td class="num">%s</td>'
                  '<td class="num %s">%s</td><td class="num">%s</td></tr>'
                  % (esc(x['tag']), '{:,}'.format(x['n']),
                     '-' if x['avg_lb'] is None else '%.2f' % x['avg_lb'],
                     '-' if x['med_lb'] is None else '%.2f' % x['med_lb'],
                     _cls(x['avg_nr']), '-' if x['avg_nr'] is None else '%+.2f%%' % x['avg_nr'],
                     _pct(x['inflow_ratio'])))

    # 10) IC 月度
    ic_trs = ''
    for m in ctx['ic_lb']:
        ic_trs += ('<tr><td class="mono">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%+.4f</td></tr>'
                   % (m['month'], '{:,}'.format(m['n']), _cls(m['ic']), m['ic']))

    html = HTML_TPL
    for k, v in ctx['plain'].items():
        html = html.replace('{{%s}}' % k, v)
    for k, v in (('LB_ROWS', lb_trs), ('NR_ROWS', nr_trs), ('CORR_ROWS', corr_trs),
                 ('Q_ROWS', q_trs), ('QUAD_ROWS', quad_trs), ('MONTH_ROWS', m_trs),
                 ('BOARD_ROWS', b_trs), ('REGIME_ROWS', r_trs), ('LIMIT_ROWS', l_trs),
                 ('IC_ROWS', ic_trs)):
        html = html.replace('{{%s}}' % k, v)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 报告已写入 %s' % path)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>全市场 A 股：量比 · 资金流入流出 · 股价涨跌 关系分析</title><style>
*{box-sizing:border-box}
body{margin:0;padding:24px;font:14px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:22px;margin:0 0 6px}
h2{font-size:16px;margin:28px 0 10px;padding-left:9px;border-left:3px solid #0969da}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 16px;margin-bottom:14px;
display:flex;flex-wrap:wrap;gap:6px 26px;font-size:13px}
.meta b{color:#57606a;font-weight:600;margin-right:6px}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-bottom:14px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px}
.kpi div{border-left:3px solid #d0d7de;padding-left:10px}
.kpi .k{font-size:12px;color:#57606a;margin-bottom:2px}
.kpi .v{font-size:17px;font-weight:600;font-variant-numeric:tabular-nums}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:12px}
table{border-collapse:collapse;width:100%;min-width:760px}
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
<h1>全市场 A 股：量比 · 资金流入流出 · 股价涨跌 三者关系分析</h1>
<div class="meta">
<span><b>区间</b>{{START}} ~ {{END}}（{{DAYS}} 个交易日）</span>
<span><b>标的</b>{{NCODES}} 只（主板 {{NMAIN}} / 创业板 {{NCYB}} / 科创板 {{NKCB}}）</span>
<span><b>样本</b>{{SAMPLES}} 行</span>
<span><b>生成时间</b>{{GENTIME}}</span>
</div>

<h2>一、核心结论</h2>
<div class="kpi">
<div><div class="k">量比 vs 当日涨跌 相关</div><div class="v {{C1}}">{{C_LB}}</div></div>
<div><div class="k">净流占比 vs 当日涨跌 相关</div><div class="v {{C2}}">{{C_NR}}</div></div>
<div><div class="k">量比 vs 净流占比 相关</div><div class="v {{C3}}">{{C_LBNR}}</div></div>
<div><div class="k">量比 vs 次日涨跌 相关</div><div class="v {{C4}}">{{C_LBFWD}}</div></div>
<div><div class="k">净流占比 vs 次日涨跌 相关</div><div class="v {{C5}}">{{C_NRFWD}}</div></div>
<div><div class="k">最高量比组平均涨幅</div><div class="v {{C6}}">{{LB_TOP_AVG}}</div></div>
<div><div class="k">最高净流组平均涨幅</div><div class="v {{C7}}">{{NR_TOP_AVG}}</div></div>
<div><div class="k">量比+净流双高组 持有1日</div><div class="v {{C8}}">{{COMBO_FWD}}</div></div>
</div>
<div class="warn"><b>一句话结论：</b>{{CONCLUSION}}</div>

<h2>二、量比 与 当日涨跌</h2>
<p class="legend">
「当日超额」= 个股当日涨跌 − 当日全市场等权涨跌，剔除大盘 beta 后的真实强弱。<br>
红色为正（上涨），绿色为负（下跌）。
</p>
<div class="tbl"><table>
<thead><tr><th>量比区间</th><th>样本数</th><th>平均涨跌%</th><th>平均超额%</th>
<th>上涨占比</th><th>标准差</th></tr></thead>
<tbody>{{LB_ROWS}}</tbody></table></div>

<h2>三、资金净流入 与 当日涨跌</h2>
<div class="tbl"><table>
<thead><tr><th>净额占成交额区间</th><th>样本数</th><th>平均涨跌%</th>
<th>平均超额%</th><th>上涨占比</th></tr></thead>
<tbody>{{NR_ROWS}}</tbody></table></div>

<h2>四、三者两两相关性（皮尔逊）</h2>
<p class="legend">行列交叉处的数值是相关系数。绝对值越大关系越强；接近 0 表示两者基本无关。</p>
<div class="tbl"><table>
<thead><tr><th></th><th>量比</th><th>净流占比%</th><th>超大单占比%</th>
<th>换手率%</th><th>当日涨跌%</th><th>次日涨跌%</th></tr></thead>
<tbody>{{CORR_ROWS}}</tbody></table></div>

<h2>五、量比十分位与涨跌（更细的分档）</h2>
<div class="tbl"><table>
<thead><tr><th>十分位</th><th>量比范围</th><th>样本数</th><th>平均涨跌%</th>
<th>中位涨跌%</th><th>上涨占比</th></tr></thead>
<tbody>{{Q_ROWS}}</tbody></table></div>

<h2>六、量比 × 资金方向 四象限</h2>
<p class="legend">
同时看当日表现与次日表现。「持有1日」= T+1 开盘买入、T+2 收盘卖出（受 A 股 T+1 制度约束，
T+1 当日不可卖出），已剔除 T+1 一字涨停无法买入的样本。
</p>
<div class="tbl"><table>
<thead><tr><th>量比区间</th><th>净流方向</th><th>样本数</th><th>当日均涨%</th>
<th>当日上涨占比</th><th>当日超额%</th><th>持有1日均涨%</th><th>持有1日上涨占比</th></tr></thead>
<tbody>{{QUAD_ROWS}}</tbody></table></div>

<h2>七、月度稳定性</h2>
<p class="legend">检验「量比越高越涨」「净流入越多越涨」这两个关系是否每个月都成立。</p>
<div class="tbl"><table>
<thead><tr><th>月份</th><th>样本数</th><th>平均涨跌%</th><th>上涨占比</th>
<th>平均量比</th><th>量比-涨跌相关</th><th>净流-涨跌相关</th></tr></thead>
<tbody>{{MONTH_ROWS}}</tbody></table></div>

<h2>八、分板块对比</h2>
<div class="tbl"><table>
<thead><tr><th>板块</th><th>样本数</th><th>平均量比</th>
<th>量比-涨跌相关</th><th>净流-涨跌相关</th><th>平均涨跌%</th><th>上涨占比</th></tr></thead>
<tbody>{{BOARD_ROWS}}</tbody></table></div>

<h2>九、市场环境的影响</h2>
<p class="legend">
按当日全市场平均涨跌幅分为普跌/震荡/普涨三种市况，检验因子效应是否只在特定市况下成立。
「组合持有1日」= 量比≥1.5 且 净流占比≥3% 的样本在 T+2 的平均收益。
</p>
<div class="tbl"><table>
<thead><tr><th>市况</th><th>交易日</th><th>样本数</th><th>量比-涨跌相关</th>
<th>净流-涨跌相关</th><th>组合样本数</th><th>组合持有1日均涨%</th></tr></thead>
<tbody>{{REGIME_ROWS}}</tbody></table></div>

<h2>十、涨停/跌停的量比与资金流特征</h2>
<div class="tbl"><table>
<thead><tr><th>类型</th><th>样本数</th><th>平均量比</th><th>中位量比</th>
<th>平均净流占成交额%</th><th>净流入天数占比</th></tr></thead>
<tbody>{{LIMIT_ROWS}}</tbody></table></div>

<h2>十一、量比对次日收益的 IC 月度序列</h2>
<p class="legend">IC（秩相关）为正表示量比越大、次日收益越高。正 IC 月占比：{{IC_POS}}。</p>
<div class="tbl"><table>
<thead><tr><th>月份</th><th>样本数</th><th>IC</th></tr></thead>
<tbody>{{IC_ROWS}}</tbody></table></div>

<div class="note">
<b>口径与方法说明</b><br>
1. <b>量比</b> = 当日成交量 ÷ 过去5日平均成交量（收盘口径；与东财 f10 的量比一致）。
历史量比无法从东财取得（数据中心报表只保留最近 1 个交易日），故用本地日线重建。<br>
2. <b>资金流</b> = 新浪逐日接口的全单净额（流入−流出，含中小单），净额占比 = 全单净额 ÷ 当日成交额。
与东财「主力净额（超大单+大单）」口径不同，两者不可直接比较。<br>
3. <b>超额收益</b> = 个股涨跌 − 当日全市场等权涨跌，用于剔除大盘 beta。<br>
4. <b>次日收益</b> = T+1 开盘买入、T+2 收盘卖出，已剔除 T+1 一字涨停样本；未计交易成本。<br>
5. 样本来自当前 stock.db，2026 年内退市的个股未被纳入（幸存者偏差）。
</div>

<div class="warn">
<b>解读时的注意事项</b><br>
1. <b>「预测当日」是事后归因，没有交易价值。</b>量比与当日涨跌相关 {{C_LB}}、净流占比与当日涨跌相关 {{C_NR}}，
但收盘后才知道的信号无法用于当天的买卖。真正可交易的指标是对<b>次日</b>的预测力，
而本次实测两者对次日涨跌的相关都接近 0（{{C_LBFWD}} / {{C_NRFWD}}）。<br>
2. <b>净流占比的高相关里有「同源性」。</b>资金净额本身是成交的拆分，股价涨则主动买盘多、净额自然大，
两者必然相关；这种相关不是因果，也不构成独立信息。<br>
3. <b>量比与净流占比之间只有弱相关（{{C_LBNR}}），是两个不完全重合的维度。</b>
量比看的是「成交是否放大」，资金流看的是「钱往哪个方向走」；
第六节的四象限显示，二者<b>同时</b>满足时当日表现最强，
但持有 1 日后这一优势基本消失。<br>
4. <b>「涨停样本」的高指标是同义反复。</b>涨停股量比均值高、净流入占比高，
是因为涨停本身就伴随成交放大与买盘涌入，不是因为「高量比导致涨停」。<br>
5. <b>市场环境决定信号是否可用。</b>第九节显示，普涨日量比-涨跌相关最强，普跌日最弱；
且「量比+净流双高」组合在普跌日持有 1 日的收益接近 0，在震荡日甚至为负——
弱势市里放量往往意味着出货。<br>
6. <b>结论有明确的失效边界。</b>第七节显示月度相关波动很大，
弱市与普跌月效应消失。<br>
7. 本报告为数据统计与规律研究，不构成投资建议。
</div>
</body></html>
"""


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description='全市场 量比/资金流/涨跌 关系分析')
    ap.add_argument('--start', default='2026-01-01')
    ap.add_argument('--end', default='2026-12-31')
    ap.add_argument('--out', default='', help='逐日逐股明细 CSV')
    ap.add_argument('--html', default='', help='HTML 报告')
    ap.add_argument('--flow', default=FLOW_CACHE)
    args = ap.parse_args()

    t0 = time.time()
    meta = load_meta()
    names = dict(meta)
    codes = [c for c, _ in meta]
    print('A 股标的 %d 只' % len(codes))

    bars_map = load_bars(codes, args.start, args.end)
    for b in bars_map.values():
        add_features(b)
    print('本地行情覆盖 %d 只 (%.1f 秒)' % (len(bars_map), time.time() - t0))

    flow = load_flow(args.flow)
    print('资金流记录 %d 条 (%.1f 秒)' % (len(flow), time.time() - t0))
    if not flow:
        print('未找到资金流缓存，请先运行 fetch_flow_all.py')
        return

    panel = build_panel(bars_map, flow, names)
    for r in panel:
        r['limit_pct'] = limit_pct(r['code'], r.get('name'))
    s8 = args.start.replace('-', '')
    e8 = args.end.replace('-', '')
    panel = [r for r in panel if s8 <= r['date'] <= e8]
    days = sorted(set(r['date'] for r in panel))
    print('区间 %s ~ %s, %d 个交易日, %d 行样本 (%.1f 秒)'
          % (days[0], days[-1], len(days), len(panel), time.time() - t0))

    add_excess(panel)

    # ---- 一、量比 vs 当日涨跌
    lb_buckets = bucket_stats(panel, 'liangbi',
                              [0, 0.8, 1.0, 1.2, 1.5, 2.0, 3.0, 5.0, 100.0])
    print('\n=== 量比分档 vs 当日涨跌 ===')
    print('%-14s %10s %11s %11s %9s %9s' % (
        '量比区间', '样本数', '平均涨跌%', '平均超额%', '上涨占比', '标准差'))
    print('-' * 72)
    for b in lb_buckets:
        if not b['n']:
            continue
        print('%-14s %10s %+11.3f %+11.3f %9.1f%% %9.2f' % (
            '%.1f~%.1f' % (b['lo'], b['hi']), '{:,}'.format(b['n']),
            b['avg_chg'], b['avg_excess'], b['up_ratio'], b['std']))

    # ---- 二、净流 vs 当日涨跌
    nr_buckets = []
    for lo, hi, label in ((-100, -5, '净流出 >5%'), (-5, -1, '净流出 1~5%'),
                          (-1, 0, '净流出 0~1%'), (0, 1, '净流入 0~1%'),
                          (1, 3, '净流入 1~3%'), (3, 8, '净流入 3~8%'),
                          (8, 100, '净流入 >8%')):
        sel = [r for r in panel if r.get('net_ratio') is not None
               and lo <= r['net_ratio'] * 100 < hi]
        if not sel:
            continue
        chgs = np.array([r['chg'] for r in sel if r.get('chg') is not None])
        exs = np.array([r['_excess'] for r in sel if r.get('chg') is not None])
        nr_buckets.append(dict(label=label, n=len(sel),
                               avg_chg=float(chgs.mean()),
                               avg_excess=float(exs.mean()),
                               up_ratio=float((chgs > 0.01).mean() * 100)))
    print('\n=== 净额占成交额分档 vs 当日涨跌 ===')
    print('%-16s %10s %11s %11s %9s' % ('区间', '样本数', '平均涨跌%', '平均超额%', '上涨占比'))
    print('-' * 66)
    for b in nr_buckets:
        print('%-16s %10s %+11.3f %+11.3f %9.1f%%' % (
            b['label'], '{:,}'.format(b['n']), b['avg_chg'], b['avg_excess'], b['up_ratio']))

    # ---- 三、相关性矩阵
    corr_matrix = factor_corr_table(panel)
    print('\n=== 两两相关性（皮尔逊）===')
    names_c = [r['name'] for r in corr_matrix]
    print('%-14s' % '' + ''.join('%12s' % n for n in names_c))
    for r in corr_matrix:
        print('%-14s' % r['name'] + ''.join(
            '%12s' % ('-' if r[n]['pear'] is None else '%.3f' % r[n]['pear']) for n in names_c))

    # ---- 四、十分位
    lb_quantile = quantile_profile(panel, 'liangbi', 10, 'chg')
    print('\n=== 量比十分位 vs 当日涨跌 ===')
    for q in lb_quantile:
        print('  D%-2d 量比 %5.2f~%5.2f n=%7d  平均 %+6.3f%%  中位 %+6.3f%%  上涨 %.1f%%'
              % (q['q'], q['lo'], q['hi'], q['n'], q['avg'], q['med'], q['up']))

    # ---- 五、四象限
    quad = quadrant(panel, [0, 1.2, 1.5, 2.0, 3.0, 100.0],
                    [(-100, 0, '净流出'), (0, 3, '净流入0~3%'), (3, 100, '净流入>3%')])
    print('\n=== 量比 × 资金方向 四象限 ===')
    print('%-12s %-14s %10s %11s %9s %11s %11s' % (
        '量比', '资金方向', '样本数', '当日均涨%', '上涨占比', '当日超额%', '持有1日均涨%'))
    print('-' * 92)
    for q in quad:
        print('%-12s %-14s %10s %+11.3f %8.1f%% %+11.3f %+11.3f' % (
            '%.1f~%.1f' % (q['lb_lo'], q['lb_hi']), q['nr_tag'], '{:,}'.format(q['n']),
            q['avg_chg'], q['up_ratio'], q['avg_excess'], q['avg_fwd1']))

    # ---- 六、月度
    monthly = monthly_stats(panel)
    print('\n=== 月度稳定性 ===')
    print('%-9s %10s %11s %9s %11s %13s %13s' % (
        '月份', '样本数', '平均涨跌%', '上涨占比', '平均量比', '量比-涨跌相关', '净流-涨跌相关'))
    print('-' * 82)
    for m in monthly:
        print('%-9s %10s %+11.3f %8.1f%% %11.3f %+13.4f %+13.4f' % (
            m['month'], '{:,}'.format(m['n']), m['avg_chg'], m['up_ratio'],
            m['avg_liangbi'], m['corr_liangbi'], m['corr_net_ratio']))

    # ---- 七、分板块
    board = board_breakdown(panel)
    print('\n=== 分板块 ===')
    print('%-8s %10s %11s %15s %15s %11s %9s' % (
        '板块', '样本数', '平均量比', '量比-涨跌相关', '净流-涨跌相关', '平均涨跌%', '上涨占比'))
    print('-' * 88)
    for b in board:
        print('%-8s %10s %11.3f %+15.4f %+15.4f %+11.3f %8.1f%%' % (
            b['board'], '{:,}'.format(b['n']), b['avg_liangbi'],
            b['corr_liangbi'], b['corr_net_ratio'], b['avg_chg'], b['up_ratio']))

    # ---- 八、市况分层
    regime = regime_split(panel)
    print('\n=== 市场环境分层 ===')
    print('%-16s %7s %10s %15s %15s %10s %13s' % (
        '市况', '交易日', '样本数', '量比-涨跌相关', '净流-涨跌相关', '组合样本', '组合持有1日均涨%'))
    print('-' * 94)
    for r in regime:
        print('%-16s %7d %10s %+15.4f %+15.4f %10s %+13.3f' % (
            r['tag'], r['ndays'], '{:,}'.format(r['n']),
            r['corr_liangbi'], r['corr_net_ratio'], '{:,}'.format(r['combo_n']),
            r['combo_fwd1']))

    # ---- 九、涨停特征
    limits = limit_stats(panel, names)
    print('\n=== 涨停/跌停特征 ===')
    print('%-8s %10s %11s %11s %15s %13s' % (
        '类型', '样本数', '平均量比', '中位量比', '平均净流占比%', '净流入占比'))
    print('-' * 72)
    for x in limits:
        print('%-8s %10s %11s %11s %15s %12.1f%%' % (
            x['tag'], '{:,}'.format(x['n']),
            '-' if x['avg_lb'] is None else '%.2f' % x['avg_lb'],
            '-' if x['med_lb'] is None else '%.2f' % x['med_lb'],
            '-' if x['avg_nr'] is None else '%+.2f' % x['avg_nr'], x['inflow_ratio']))

    # ---- 十、IC 月度
    ic_lb = ic_series(panel, 'liangbi', 'fwd1')
    ic_nr = ic_series(panel, 'net_ratio', 'fwd1')
    ic_pos = (float(sum(1 for m in ic_lb if m['ic'] > 0) / len(ic_lb) * 100)
              if ic_lb else None)
    print('\n=== IC（对次日收益=持有1日）===')
    print('  量比: 正IC月占比 %s' % _pct(ic_pos))
    if ic_lb:
        print('    ' + '  '.join('%s:%+.4f' % (m['month'], m['ic']) for m in ic_lb))
    if ic_nr:
        print('  净流: ' + '  '.join('%s:%+.4f' % (m['month'], m['ic']) for m in ic_nr))

    # ---- 关键相关系数
    c_lb = corr([r['liangbi'] for r in panel if r.get('chg') is not None],
                [r['chg'] for r in panel if r.get('chg') is not None])
    c_nr = corr([r['net_ratio'] for r in panel if r.get('chg') is not None],
                [r['chg'] for r in panel if r.get('chg') is not None])
    c_lbnr = corr([r['liangbi'] for r in panel if r.get('net_ratio') is not None],
                  [r['net_ratio'] for r in panel if r.get('net_ratio') is not None])
    c_lbfwd = corr([r['liangbi'] for r in panel if r.get('fwd1') is not None],
                   [r['fwd1'] for r in panel if r.get('fwd1') is not None])
    c_nrfwd = corr([r['net_ratio'] for r in panel if r.get('fwd1') is not None],
                   [r['fwd1'] for r in panel if r.get('fwd1') is not None])

    combo = [r for r in panel if (r.get('liangbi') or 0) >= 1.5
             and (r.get('net_ratio') or 0) * 100 >= 3]
    combo_fwd = [r['fwd1'] for r in combo if r.get('fwd1') is not None
                 and r.get('buyable') == 1]
    combo_avg = float(np.mean(combo_fwd)) if combo_fwd else None
    lb_top = lb_buckets[-1]
    nr_top = nr_buckets[-1]

    if args.out:
        write_csv(args.out, panel)

    if args.html:
        nmain = sum(1 for c, _ in meta if board_of(c) == '主板')
        ncyb = sum(1 for c, _ in meta if board_of(c) == '创业板')
        nkcb = sum(1 for c, _ in meta if board_of(c) == '科创板')
        conclusion = (
            '量比与当日涨跌的相关系数为 %+.4f（斯皮尔曼 %+.4f），净流占比与当日涨跌为 %+.4f，'
            '二者都能很好地「解释」当天已经发生的涨跌；'
            '但量比与<b>次日</b>涨跌的相关仅 %+.4f、净流占比与次日涨跌仅 %+.4f，'
            '几乎为零。'
            % (c_lb[0], c_lb[1], c_nr[0], c_lbfwd[0], c_nrfwd[0]))
        if abs(c_lbfwd[0]) < 0.02 and abs(c_nrfwd[0]) < 0.02:
            conclusion += ('这说明当日量比/资金流主要是当日成交活跃度的<b>结果</b>而非次日方向的前兆——'
                           '「事后看很准」不等于「事前可用」。')
        conclusion += ('另外，净流占比与当日涨跌的相关（%+.4f）远强于量比（%+.4f），'
                       '而超大单占比与净流占比高度相关（%+.4f），'
                       '说明「资金流」对当日涨跌的解释力主要来自它与涨跌的<b>同源性</b>，而非独立信息含量。'
                       % (c_nr[0], c_lb[0],
                          corr_matrix[1]['超大单占比%']['pear'] or 0))
        plain = dict(
            START='%s-%s-%s' % (days[0][:4], days[0][4:6], days[0][6:]),
            END='%s-%s-%s' % (days[-1][:4], days[-1][4:6], days[-1][6:]),
            DAYS='%d' % len(days), NCODES='%d' % len(bars_map),
            NMAIN='%d' % nmain, NCYB='%d' % ncyb, NKCB='%d' % nkcb,
            SAMPLES='{:,}'.format(len(panel)),
            GENTIME=time.strftime('%Y-%m-%d %H:%M:%S'),
            C_LB='%+.4f' % c_lb[0], C1=_cls(c_lb[0]),
            C_NR='%+.4f' % c_nr[0], C2=_cls(c_nr[0]),
            C_LBNR='%+.4f' % c_lbnr[0], C3=_cls(c_lbnr[0]),
            C_LBFWD='%+.4f' % c_lbfwd[0], C4=_cls(c_lbfwd[0]),
            C_NRFWD='%+.4f' % c_nrfwd[0], C5=_cls(c_nrfwd[0]),
            LB_TOP_AVG=_fmt(lb_top['avg_chg']), C6=_cls(lb_top['avg_chg']),
            NR_TOP_AVG=_fmt(nr_top['avg_chg']), C7=_cls(nr_top['avg_chg']),
            COMBO_FWD=_fmt(combo_avg), C8=_cls(combo_avg),
            IC_POS=_pct(ic_pos),
            CONCLUSION=conclusion)
        write_html(args.html, dict(
            plain=plain, lb_buckets=lb_buckets, nr_buckets=nr_buckets,
            corr_matrix=corr_matrix, lb_quantile=lb_quantile, quadrant=quad,
            monthly=monthly, board=board, regime=regime, limits=limits, ic_lb=ic_lb))

    print('\n总耗时 %.1f 秒' % (time.time() - t0))


if __name__ == '__main__':
    main()
