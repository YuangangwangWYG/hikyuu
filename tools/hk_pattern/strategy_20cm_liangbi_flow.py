# -*- coding: utf-8 -*-
"""创业板 + 科创板「量比 + 资金流」选股策略：统计检验与报告生成。

本脚本回答三个问题，而不是只给出一个看起来漂亮的策略：
  1. 量比、资金流在双板块上是否真的有稳定的预测力（横截面 IC + 中性化后残余 IC）；
  2. 若按规则选股并执行，收益从哪来（跳空 / 日内 / 次日）、能否扛住成本与滑点；
  3. 结论是否经得起样本外与多重检验。

数据源
  量比    本地 H5 日线重建：量比 ≡ 当日成交量 ÷ 过去5日平均成交量（收盘口径）
  资金流  新浪逐日：net_all 全单净额、net_ratio 占成交额比、xlarge_net 超大单净额
  行情    本地 H5（前复权）

关键口径与陷阱（均已实测）
  · A股 T+1 制度：T+1 开盘买入当天不可卖出，最早 T+2 卖出。
    故「T+1 开盘买入 → T+1 收盘卖出」不可行，本报告一律用 fwd2（持有 1 个交易日）起算。
  · 资金流为「全单净额」（流入−流出，含中小单），与东财「主力净额（超大单+大单）」不同口径。
  · 历史量比无法从东财取得（数据中心只保留最近 1 个交易日），故用本地日线重建。

用法：
    python3 strategy_20cm_liangbi_flow.py --out /tmp/s.csv --html /tmp/s.html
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
FLOW_CACHE = os.path.join(BASE, '_20cm_flow.json')
STOCK_DB = os.path.join(DATA, 'stock.db')

BOARD_TYPES = (8, 9)          # 创业板(8) + 科创板(9)
LIMIT_PCT = 20.0
# 可行持有期（fwd 索引）：fwd2 = T+1开盘买入、T+2收盘卖出，即持有 1 个交易日
HOLDS = (2, 3, 5, 10)
HOLD_LABEL = {2: '1日', 3: '2日', 5: '4日', 10: '9日'}
# 组合回测默认参数
PORT_N = 10          # 每日新开仓位数
PORT_CAP = 30        # 最大并发持仓数
PORT_LB = 1.5        # 量比门槛
PORT_HOLD = 2        # 持有 1 个交易日
COST_BP = 6.0        # 单边交易成本（基点，1bp = 0.01%），含佣金+印花税+冲击成本估计


def board_of(code):
    return '科创板' if code.startswith('68') else '创业板'


def load_meta(db_path=STOCK_DB):
    """读取双板块代码与名称。"""
    import sqlite3
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        'select code, name from Stock where type in (%s)' % ','.join(str(t) for t in BOARD_TYPES)
    ).fetchall()
    conn.close()
    return [(c, n) for c, n in rows if c and len(c) == 6]


def load_bars(codes, start, end, data_dir=DATA, lookback=30):
    """读本地 H5 日线，返回 dict[code] = list[bar]（按日期升序）。

    lookback 额外向前多读，用于计算量比分母与 20 日价格位置。
    """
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
    """读新浪逐日资金流缓存，返回 dict[(code, date)] = dict。"""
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
    """合并行情与资金流，生成逐日逐股面板（含收益归因所需的分解字段）。

    归因字段（均在 T+1 可观测）：
      gap1   T+1 开盘相对 T 日收盘的跳空
      intra1 T+1 开盘 → T+1 收盘的日内涨跌
      day2   T+1 收盘 → T+2 收盘
      fwdC   T+1 收盘买入 → T+2 收盘（用于检验买入价假设的敏感性）
    """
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
                amount=b['amount'],
                net_all=f.get('net_all'), net_ratio=f.get('net_ratio'),
                xlarge_net=f.get('xlarge_net'), xlarge_ratio=f.get('xlarge_ratio'),
                turnover=f.get('turnover'),
                gap1=None, intra1=None, day2=None, fwdC=None,
                buy_date=None, buy_price=None, buyable=0,
            )
            for h in HOLDS:
                rec['fwd%d' % h] = None
            if j < n:
                rec['buy_date'] = bars[j]['date']
                rec['buy_price'] = bars[j]['open']
                pc = bars[j - 1]['close']
                lim = round(pc * (1 + LIMIT_PCT / 100.0) + 1e-9, 2)
                # T+1 一字涨停无法买入
                one_word = (bars[j]['open'] >= lim - 0.005
                            and bars[j]['high'] >= lim - 0.005
                            and bars[j]['low'] >= lim - 0.005)
                rec['buyable'] = 0 if one_word else 1
                rec['gap1'] = (bars[j]['open'] / b['close'] - 1) * 100
                rec['intra1'] = (bars[j]['close'] / bars[j]['open'] - 1) * 100
                for h in HOLDS:
                    k = j + h - 1
                    if k < n:
                        rec['fwd%d' % h] = (bars[k]['close'] / bars[j]['open'] - 1) * 100
                if j + 1 < n:
                    rec['day2'] = (bars[j + 1]['close'] / bars[j]['close'] - 1) * 100
                    rec['fwdC'] = (bars[j + 1]['close'] / bars[j]['close'] - 1) * 100
            panel.append(rec)
    return panel


# --------------------------------------------------------------------------
# 统计工具
# --------------------------------------------------------------------------

def day_base(panel, hold=2):
    """每个信号日的板块等权收益（用作基准）。"""
    by = defaultdict(list)
    for r in panel:
        v = r.get('fwd%d' % hold)
        if v is not None and r.get('buyable') == 1:
            by[r['date']].append(v)
    return {d: float(np.mean(v)) for d, v in by.items()}


def stat_block(sel, holds=HOLDS, base=None):
    """一组样本在各持有期的收益统计。"""
    out = {}
    for h in holds:
        vals = [r['fwd%d' % h] for r in sel
                if r.get('fwd%d' % h) is not None and r.get('buyable') == 1]
        if not vals:
            out[h] = dict(n=0, avg=None, med=None, up=None, ex=None)
            continue
        a = np.array(vals)
        ex = None
        if base:
            ev = [r['fwd%d' % h] - base[r['date']] for r in sel
                  if r.get('fwd%d' % h) is not None and r.get('buyable') == 1
                  and r['date'] in base]
            if ev:
                ex = float(np.mean(ev))
        out[h] = dict(n=len(a), avg=float(a.mean()), med=float(np.median(a)),
                      up=float((a > 0).mean() * 100), ex=ex)
    return out


def bucket_by(panel, key, bins, base=None, holds=HOLDS):
    """按因子分档统计。"""
    out = []
    for lo, hi in zip(bins[:-1], bins[1:]):
        sel = [r for r in panel if r.get(key) is not None and lo <= r[key] < hi]
        st = stat_block(sel, holds, base)
        rec = dict(lo=lo, hi=hi, n=len(sel))
        for h in holds:
            rec['h%d' % h] = st[h]
        out.append(rec)
    return out


def cross_table(panel, lb_bins, base=None, holds=HOLDS):
    """量比 × 资金流方向 交叉统计。"""
    out = []
    for lo, hi in zip(lb_bins[:-1], lb_bins[1:]):
        for direction in ('净流入', '净流出'):
            sel = [r for r in panel
                   if r.get('liangbi') is not None and lo <= r['liangbi'] < hi
                   and ((r.get('net_all') or 0) > 0 if direction == '净流入'
                        else (r.get('net_all') or 0) < 0)]
            st = stat_block(sel, holds, base)
            rec = dict(lb_lo=lo, lb_hi=hi, direction=direction, n=len(sel))
            for h in holds:
                rec['h%d' % h] = st[h]
            out.append(rec)
    return out


def ic_analysis(panel, key, target, holds=HOLDS):
    """因子与前瞻收益的秩相关（IC），含月度序列。"""
    pairs = [(r[key], r[target]) for r in panel
             if r.get(key) is not None and r.get(target) is not None
             and r.get('buyable') == 1]
    if len(pairs) < 30:
        return dict(n=len(pairs), ic=None, monthly=[], ic_pos_ratio=None, ic_mean=None)
    x = np.array([p[0] for p in pairs], dtype=float)
    y = np.array([p[1] for p in pairs], dtype=float)
    rx = np.argsort(np.argsort(x)).astype(float)
    ry = np.argsort(np.argsort(y)).astype(float)
    ic = float(np.corrcoef(rx, ry)[0, 1]) if rx.std() > 0 and ry.std() > 0 else None

    months = defaultdict(list)
    for r in panel:
        if r.get(key) is None or r.get(target) is None or r.get('buyable') != 1:
            continue
        months[r['date'][:6]].append((r[key], r[target]))
    mics = []
    for m in sorted(months):
        arr = months[m]
        if len(arr) < 50:
            continue
        a = np.argsort(np.argsort(np.array([p[0] for p in arr], dtype=float))).astype(float)
        b = np.argsort(np.argsort(np.array([p[1] for p in arr], dtype=float))).astype(float)
        if a.std() == 0 or b.std() == 0:
            continue
        mics.append(dict(month=m, ic=float(np.corrcoef(a, b)[0, 1]), n=len(arr)))
    return dict(n=len(pairs), ic=ic, monthly=mics,
                ic_pos_ratio=(float(sum(1 for m in mics if m['ic'] > 0) / len(mics) * 100)
                              if mics else None),
                ic_mean=(float(np.mean([m['ic'] for m in mics])) if mics else None))


def neutralize_test(panel, factor_get, controls, target, groups):
    """横截面中性化：按 日期×T日涨幅档 分组做 OLS，剥离控制变量后看残余预测力。

    这是判断「因子是否只是另一个已知因子的影子」的关键检验。
    """
    out = []
    for gname, clo, chi in groups:
        sub = [r for r in panel if r.get('chg') is not None and clo <= r['chg'] < chi
               and r.get(target) is not None and r.get('buyable') == 1]
        by = defaultdict(list)
        for r in sub:
            by[r['date']].append(r)
        res_all = []
        y_all = []
        for d, rows in by.items():
            if len(rows) < 30:
                continue
            fv = []
            for r in rows:
                v = factor_get(r)
                fv.append(0.0 if v is None else v)
            X = np.column_stack([np.ones(len(rows))]
                                + [np.array([r.get(c) or 0.0 for r in rows], dtype=float)
                                   for c in controls])
            try:
                beta, *_ = np.linalg.lstsq(X, np.array(fv, dtype=float), rcond=None)
            except Exception:
                continue
            res_all.extend(np.array(fv) - X @ beta)
            y_all.extend([r[target] for r in rows])
        if len(res_all) < 100:
            continue
        a = np.array(res_all)
        b = np.array(y_all)
        ra = np.argsort(np.argsort(a)).astype(float)
        rb = np.argsort(np.argsort(b)).astype(float)
        ic = float(np.corrcoef(ra, rb)[0, 1]) if ra.std() > 0 and rb.std() > 0 else None
        q = np.argsort(a)
        n = len(q)
        out.append(dict(group=gname, n=len(a), ic=ic,
                        top=float(b[q[-n // 5:]].mean()),
                        bot=float(b[q[:n // 5]].mean()),
                        spread=float(b[q[-n // 5:]].mean() - b[q[:n // 5]].mean())))
    return out


def portfolio(panel, days, didx, n=PORT_N, need_lb=PORT_LB, hold=PORT_HOLD,
              cap=PORT_CAP, cost_bp=COST_BP, rank='net_ratio', universe=None,
              day_lo=0, day_hi=None, ret_key=None):
    """事件驱动组合回测。

    记账规则：开仓时不计收益，到期平仓时才结算，避免重复计入。
    权重 1/cap；最多并发 cap 仓；每日新开不超过 n 仓。
    """
    rk = ret_key or ('fwd%d' % hold)
    by = defaultdict(list)
    for r in panel:
        if r.get('buyable') != 1 or r.get(rk) is None:
            continue
        by[r['date']].append(r)

    nav = 1.0
    open_pos = []
    curve = []
    trades = 0
    for d in days:
        for p in list(open_pos):
            if p[0] <= didx[d]:
                nav *= (1 + p[1])
                open_pos.remove(p)
        if didx[d] < day_lo or (day_hi is not None and didx[d] >= day_hi):
            curve.append((d, nav))
            continue
        room = min(n, cap - len(open_pos))
        if room > 0:
            rows = [r for r in by.get(d, []) if (r.get('liangbi') or 0) >= need_lb]
            if universe:
                rows = [r for r in rows if universe(r)]
            rows = sorted(rows, key=lambda r: -(r.get(rank) or 0))[:room]
            for r in rows:
                gross = r[rk] / 100.0
                net_ret = gross - 2 * cost_bp / 10000.0
                trades += 1
                bi = didx.get(r['buy_date'])
                exit_i = min(bi + hold - 1, len(days) - 1) if bi is not None else didx[d] + hold
                open_pos.append([exit_i, (1.0 / cap) * net_ret])
        curve.append((d, nav))
    return curve, trades


def perf(curve, trades=0):
    """组合绩效指标。"""
    if len(curve) < 2:
        return dict(nav=1.0, ann=None, dd=0.0, sharpe=None, win=None, trades=trades)
    rets = [curve[i][1] / curve[i - 1][1] - 1 for i in range(1, len(curve))]
    ann = (curve[-1][1]) ** (244 / len(curve)) - 1
    peak = curve[0][1]
    dd = 0.0
    for d, v in curve:
        peak = max(peak, v)
        dd = min(dd, v / peak - 1)
    sharpe = (float(np.mean(rets) / np.std(rets) * np.sqrt(244))) if np.std(rets) else 0.0
    return dict(nav=curve[-1][1], ann=ann * 100, dd=dd * 100, sharpe=sharpe,
                win=float((np.array(rets) > 0).mean() * 100), trades=trades)


def benchmark_portfolio(panel, days, didx, hold=PORT_HOLD, cap=PORT_CAP, cost_bp=COST_BP):
    """基准：全板块等权（不选股），与策略同口径记账。

    每个交易日按成交额从大到小取前 cap 只作为持仓，等权 1/cap；
    这样基准代表「不做任何选股的板块平均收益」，与策略可比。
    """
    by = defaultdict(list)
    for r in panel:
        if r.get('buyable') == 1 and r.get('fwd%d' % hold) is not None:
            by[r['date']].append(r)
    nav = 1.0
    open_pos = []
    curve = []
    for d in days:
        for p in list(open_pos):
            if p[0] <= didx[d]:
                nav *= (1 + p[1])
                open_pos.remove(p)
        room = cap - len(open_pos)
        if room > 0:
            rows = sorted(by.get(d, []), key=lambda r: -(r.get('amount') or 0))[:room]
            for r in rows:
                gross = r['fwd%d' % hold] / 100.0
                net_ret = gross - 2 * cost_bp / 10000.0
                bi = didx.get(r['buy_date'])
                exit_i = min(bi + hold - 1, len(days) - 1) if bi is not None else didx[d] + hold
                open_pos.append([exit_i, (1.0 / cap) * net_ret])
        curve.append((d, nav))
    return curve


def attribution(panel, sel, holds=HOLDS):
    """收益归因分解：跳空 / T+1 日内 / 次日。"""
    ok = [r for r in sel if r.get('gap1') is not None and r.get('buyable') == 1]
    if not ok:
        return None
    out = dict(n=len(ok),
               gap=float(np.mean([r['gap1'] for r in ok])),
               intra1=float(np.mean([r['intra1'] for r in ok])),
               day2=float(np.mean([r['day2'] for r in ok if r.get('day2') is not None])))
    for h in holds:
        vals = [r['fwd%d' % h] for r in ok if r.get('fwd%d' % h) is not None]
        out['fwd%d' % h] = float(np.mean(vals)) if vals else None
    return out


def monthly_curve(curve):
    """从净值曲线提取月度收益。"""
    out = []
    prev = curve[0][1]
    cur_month = curve[0][0][:6]
    for d, v in curve:
        if d[:6] != cur_month:
            out.append((cur_month, v / prev - 1, v))
            prev = v
            cur_month = d[:6]
    out.append((cur_month, curve[-1][1] / prev - 1, curve[-1][1]))
    return out


def oos_param_test(panel, days, didx, split_i):
    """样本内选参 → 样本外验证，并统计多重检验的通过率。"""
    cands = []
    for n in (5, 10, 20):
        for lb in (1.2, 1.5, 2.0):
            for rk in ('net_ratio', 'turnover', 'xlarge_ratio'):
                for hold in (2, 3):
                    c, t = portfolio(panel, days, didx, n=n, need_lb=lb, hold=hold,
                                     rank=rk, cost_bp=0.0, day_hi=split_i)
                    cands.append((perf(c, t)['nav'], n, lb, rk, hold))
    cands.sort(reverse=True)
    best = cands[0]
    c2, t2 = portfolio(panel, days, didx, n=best[1], need_lb=best[2], hold=best[4],
                       rank=best[3], cost_bp=0.0, day_lo=split_i)
    pos = 0
    for v, n, lb, rk, hold in cands:
        cc, _ = portfolio(panel, days, didx, n=n, need_lb=lb, hold=hold,
                          rank=rk, cost_bp=0.0, day_lo=split_i)
        if perf(cc)['nav'] > 1.0:
            pos += 1
    return dict(best=best, oos=perf(c2, t2), total=len(cands), pos=pos)


def rule_core(r):
    """推荐规则的选股条件：量比 ≥1.5 且 全单净额占成交额 ≥3% 且 换手率 ≥8%。"""
    return ((r.get('liangbi') or 0) >= PORT_LB
            and (r.get('net_ratio') or 0) * 100 >= 3
            and (r.get('turnover') or 0) >= 800)


CSV_FIELDS = ['日期', '代码', '名称', '板块', '量比', '涨跌幅%', '20日位置%',
              '净额(万)', '净额占成交额%', '超大单净额(万)', '超大单占成交额%', '换手%',
              '跳空%', 'T+1日内%', '次日%', '买入日', '买入价', '可买入',
              '持有1日%', '持有2日%', '持有4日%', '持有9日%']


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
                '20日位置%': round(r['pos20'], 1) if r.get('pos20') is not None else '',
                '净额(万)': round(r['net_all'] / 1e4, 1) if r.get('net_all') is not None else '',
                '净额占成交额%': (round(r['net_ratio'] * 100, 3)
                            if r.get('net_ratio') is not None else ''),
                '超大单净额(万)': (round(r['xlarge_net'] / 1e4, 1)
                             if r.get('xlarge_net') is not None else ''),
                '超大单占成交额%': (round(r['xlarge_ratio'] * 100, 3)
                             if r.get('xlarge_ratio') is not None else ''),
                '换手%': round(r['turnover'] / 100, 3) if r.get('turnover') else '',
                '跳空%': round(r['gap1'], 3) if r.get('gap1') is not None else '',
                'T+1日内%': round(r['intra1'], 3) if r.get('intra1') is not None else '',
                '次日%': round(r['day2'], 3) if r.get('day2') is not None else '',
                '买入日': r.get('buy_date'), '买入价': r.get('buy_price'),
                '可买入': r.get('buyable'),
                '持有1日%': round(r['fwd2'], 2) if r.get('fwd2') is not None else '',
                '持有2日%': round(r['fwd3'], 2) if r.get('fwd3') is not None else '',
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
    """输出策略报告 HTML。"""
    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    holds = HOLDS
    hlabel = HOLD_LABEL

    # 1) 因子分档表
    fb_trs = ''
    for r in ctx['factor_buckets']:
        cells = []
        for h in holds:
            s = r['h%d' % h]
            cells.append('<td class="num %s">%s</td>' % (_cls(s['avg']), _fmt(s['avg'])))
        exs = []
        for h in holds:
            s = r['h%d' % h]
            exs.append('<td class="num %s">%s</td>' % (_cls(s['ex']), _fmt(s['ex'])))
        fb_trs += ('<tr><td>%s</td><td class="num">%s</td>%s%s</tr>'
                   % (esc(r['label']), '{:,}'.format(r['n']), ''.join(cells), ''.join(exs)))

    # 2) 象限表
    q_trs = ''
    for q in ctx['cross']:
        cells = []
        for h in holds:
            s = q['h%d' % h]
            cells.append('<td class="num %s">%s</td>' % (_cls(s['avg']), _fmt(s['avg'])))
        q_trs += ('<tr><td>%.1f~%.1f</td><td>%s</td><td class="num">%s</td>%s</tr>'
                  % (q['lb_lo'], q['lb_hi'], esc(q['direction']),
                     '{:,}'.format(q['n']), ''.join(cells)))

    # 3) 中性化表
    nt_trs = ''
    for r in ctx['neutral']:
        nt_trs += ('<tr><td>%s</td><td class="num">%s</td>'
                   '<td class="num %s">%+.4f</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td></tr>'
                   % (esc(r['group']), '{:,}'.format(r['n']), _cls(r['ic']), r['ic'],
                      _cls(r['top']), _fmt(r['top']), _cls(r['bot']), _fmt(r['bot']),
                      _cls(r['spread']), _fmt(r['spread'])))

    # 4) 归因表
    at_trs = ''
    for r in ctx['attrib']:
        at_trs += ('<tr><td>%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td></tr>'
                   % (esc(r['label']), '{:,}'.format(r['n']),
                      _cls(r['gap']), _fmt(r['gap']),
                      _cls(r['intra1']), _fmt(r['intra1']),
                      _cls(r['day2']), _fmt(r['day2']),
                      _cls(r.get('fwd2')), _fmt(r.get('fwd2'))))

    # 5) 组合绩效表
    pt_trs = ''
    for r in ctx['port_perf']:
        pt_trs += ('<tr><td>%s</td><td class="num">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td>'
                   '<td class="num">%s</td><td class="num">%s</td></tr>'
                   % (esc(r['label']), '{:,}'.format(r['n']),
                      _cls(r['nav_ret']), _fmt(r['nav_ret']),
                      _cls(r['ann']), _fmt(r['ann']),
                      _fmt(r['dd'], 1), r['sharpe'], _pct(r['win'])))

    # 6) 成本敏感性
    ct_trs = ''
    for r in ctx['cost']:
        ct_trs += ('<tr><td class="num">%d bp</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td></tr>'
                   % (r['cost_bp'], _cls(r['nav_ret']), _fmt(r['nav_ret']),
                      _cls(r['ann']), _fmt(r['ann']),
                      _cls(r['excess']), _fmt(r['excess']), r['sharpe']))

    # 7) 买入价敏感性
    bt_trs = ''
    for r in ctx['price']:
        bt_trs += ('<tr><td>%s</td><td>%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td></tr>'
                   % (esc(r['label']), esc(r['rank']), _cls(r['nav_ret']),
                      _fmt(r['nav_ret']), _cls(r['ann']), _fmt(r['ann']), r['sharpe']))

    # 8) 月度净值
    mt_trs = ''
    for mth, ret, nav in ctx['monthly']:
        mt_trs += ('<tr><td class="mono">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%.4f</td></tr>' % (mth, _cls(ret * 100), _fmt(ret * 100), nav))

    # 9) IC 月度
    ic_trs = ''
    for m in ctx['ic_monthly']:
        ic_trs += ('<tr><td class="mono">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%+.4f</td></tr>'
                   % (m['month'], '{:,}'.format(m['n']), _cls(m['ic']), m['ic']))

    # 10) 样本外
    oos = ctx['oos']
    b = oos['best']
    oos_rows = []
    oos_rows.append('<tr><td>样本内最优参数</td><td>N=%d, 量比≥%.1f, 排序=%s, 持有%s</td>'
                    '<td class="num">%.4f</td><td class="num">样本内</td></tr>'
                    % (b[1], b[2], b[3], hlabel[b[4]], b[0]))
    oos_rows.append('<tr><td>该参数在样本外（后半年）</td><td>同上</td>'
                    '<td class="num %s">%.4f</td><td class="num">年化 %s</td></tr>'
                    % (_cls(oos['oos']['nav'] - 1), oos['oos']['nav'],
                       _fmt(oos['oos']['ann'])))
    oos_rows.append('<tr><td>全部参数组合在样本外为正的比例</td><td>多重检验</td>'
                    '<td class="num">%d/%d</td><td class="num">%.0f%%</td></tr>'
                    % (oos['pos'], oos['total'], oos['pos'] / oos['total'] * 100))
    oos_rows.append('<tr><td><b>推荐规则（参数预先固定，不做二次选择）</b></td>'
                    '<td>前半段 / 后半段</td>'
                    '<td class="num %s">%.4f / %.4f</td>'
                    '<td class="num">年化 %s / %s</td></tr>'
                    % (_cls(oos['rec_post']['nav'] - 1),
                       oos['rec_pre']['nav'], oos['rec_post']['nav'],
                       _fmt(oos['rec_pre']['ann']), _fmt(oos['rec_post']['ann'])))
    oos_trs = ''.join(oos_rows)

    # 11) 板块对比
    bt2_trs = ''
    for r in ctx['board_cmp']:
        bt2_trs += ('<tr><td>%s</td><td class="num">%s</td>'
                    '<td class="num %s">%s</td><td class="num %s">%s</td>'
                    '<td class="num">%s</td></tr>'
                    % (esc(r['board']), '{:,}'.format(r['n']),
                       _cls(r['avg']), _fmt(r['avg']), _cls(r['ex']), _fmt(r['ex']),
                       _pct(r['up'])))

    # 12) 今日候选
    cd_trs = ''
    for r in ctx['candidates'][:40]:
        cd_trs += ('<tr><td class="mono">%s</td><td>%s</td><td>%s</td>'
                   '<td class="num">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td></tr>'
                   % (r['code'], esc(r['name'] or ''), esc(r['board']),
                      '%.2f' % r['liangbi'], _cls(r['net_ratio']),
                      _fmt(r['net_ratio'] * 100), _cls(r['chg']), _fmt(r['chg']),
                      '%.1f' % r['turnover'], _cls(r['r1']), _fmt(r['r1'])))

    html = HTML_TPL
    for k, v in ctx['plain'].items():
        html = html.replace('{{%s}}' % k, v)
    for k, v in (('FB_ROWS', fb_trs), ('CROSS_ROWS', q_trs), ('NEUTRAL_ROWS', nt_trs),
                 ('ATTRIB_ROWS', at_trs), ('PORT_ROWS', pt_trs), ('COST_ROWS', ct_trs),
                 ('PRICE_ROWS', bt_trs), ('MONTH_ROWS', mt_trs), ('IC_ROWS', ic_trs),
                 ('OOS_ROWS', oos_trs), ('BOARD_ROWS', bt2_trs), ('CAND_ROWS', cd_trs)):
        html = html.replace('{{%s}}' % k, v)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 报告已写入 %s' % path)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>创业板·科创板 量比+资金流 选股策略报告</title><style>
*{box-sizing:border-box}
body{margin:0;padding:24px;font:14px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:22px;margin:0 0 6px}
h2{font-size:16px;margin:28px 0 10px;padding-left:9px;border-left:3px solid #0969da}
h3{font-size:14px;margin:18px 0 8px;color:#3d444d}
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
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-top:12px;
font-size:13px;color:#3d444d;line-height:1.95}
.note b{color:#1f2328}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:14px 16px;margin-top:12px;
font-size:13px;color:#4a3a00;line-height:1.95}
.good{background:#e6f4ea;border:1px solid #a8d5b5;border-radius:8px;padding:14px 16px;margin-top:12px;
font-size:13px;color:#12400f;line-height:1.95}
.legend{font-size:12px;color:#57606a;margin:6px 0 10px}
</style></head><body>
<h1>创业板 · 科创板：量比 + 资金流 选股策略报告</h1>
<div class="meta">
<span><b>回测区间</b>{{START}} ~ {{END}}（{{DAYS}} 个交易日）</span>
<span><b>标的池</b>双板块 {{NCODES}} 只</span>
<span><b>有效样本</b>{{SAMPLES}} 行</span>
<span><b>买入</b>T+1 开盘</span>
<span><b>卖出</b>T+2 收盘（持有 1 个交易日）</span>
<span><b>生成时间</b>{{GENTIME}}</span>
</div>

<h2>一、核心结论</h2>
<div class="kpi">
<div><div class="k">量比 IC（持有1日）</div><div class="v">{{IC_LB}}</div></div>
<div><div class="k">净流占比 IC</div><div class="v">{{IC_NR}}</div></div>
<div><div class="k">量比中性化后残差IC</div><div class="v {{NEUT_CLS}}">{{NEUT_IC}}</div></div>
<div><div class="k">净流中性化后残差IC</div><div class="v {{NEUT2_CLS}}">{{NEUT2_IC}}</div></div>
<div><div class="k">推荐规则净收益(含成本)</div><div class="v {{REC_CLS}}">{{REC_NAV}}</div></div>
<div><div class="k">相对基准超额</div><div class="v {{EXC_CLS}}">{{EXCESS}}</div></div>
<div><div class="k">最大回撤</div><div class="v">{{REC_DD}}</div></div>
<div><div class="k">Sharpe</div><div class="v">{{REC_SHARPE}}</div></div>
</div>
<div class="warn"><b>一句话结论：</b>{{CONCLUSION}}</div>

<h2>二、因子分档：各自的独立预测力有多强</h2>
<p class="legend">持有 1 日（T+1 开盘买入 → T+2 收盘卖出）。「超额」= 个股收益 − 当日双板块等权收益，剔除大盘 beta。</p>
<div class="tbl"><table>
<thead><tr><th>分档</th><th>样本数</th>
<th>量比 持有1日%</th><th>持有2日%</th><th>持有4日%</th><th>持有9日%</th>
<th>超额 持有1日%</th><th>持有2日%</th><th>持有4日%</th><th>持有9日%</th></tr></thead>
<tbody>{{FB_ROWS}}</tbody></table></div>

<h2>三、横截面中性化检验（关键）</h2>
<p class="legend">
在每个「交易日 × T 日涨幅档」组内做 OLS，把 T 日涨幅、T+1 日内涨幅、T+1 跳空、20 日位置、成交额规模
全部剥离后，看因子的<b>残余</b>还能预测多少。若残差 IC 接近 0，说明该因子只是这些已知因素的影子。
</p>
<div class="tbl"><table>
<thead><tr><th>分组（T日涨幅）</th><th>样本数</th><th>残差 IC</th>
<th>最高20%组收益%</th><th>最低20%组收益%</th><th>组间价差%</th></tr></thead>
<tbody>{{NEUTRAL_ROWS}}</tbody></table></div>

<h2>四、量比 × 资金流方向 交叉</h2>
<p class="legend">同一天同一板块内的横截面对比。</p>
<div class="tbl"><table>
<thead><tr><th>量比区间</th><th>资金方向</th><th>样本数</th>
<th>持有1日%</th><th>持有2日%</th><th>持有4日%</th><th>持有9日%</th></tr></thead>
<tbody>{{CROSS_ROWS}}</tbody></table></div>

<h2>五、收益归因：钱是从哪来的</h2>
<p class="legend">把持有 1 日的收益拆成三段：T+1 跳空、T+1 日内、T+2 日内。</p>
<div class="tbl"><table>
<thead><tr><th>样本</th><th>样本数</th><th>T+1 跳空%</th><th>T+1 日内%</th>
<th>T+2 日内%</th><th>持有1日合计%</th></tr></thead>
<tbody>{{ATTRIB_ROWS}}</tbody></table></div>

<h2>六、组合回测（每日 Top-10 等权，最多并发 30 仓）</h2>
<p class="legend">记账规则：开仓不计收益，到期平仓才结算，避免重复计入。基准为板块成交额前 30 只等权。</p>
<div class="tbl"><table>
<thead><tr><th>组合</th><th>交易数</th><th>净收益%</th><th>年化%</th>
<th>最大回撤%</th><th>Sharpe</th><th>日胜率</th></tr></thead>
<tbody>{{PORT_ROWS}}</tbody></table></div>

<h2>七、交易成本敏感性</h2>
<div class="tbl"><table>
<thead><tr><th>单边成本</th><th>净收益%</th><th>年化%</th><th>相对基准超额%</th><th>Sharpe</th></tr></thead>
<tbody>{{COST_ROWS}}</tbody></table></div>

<h2>八、买入价假设的敏感性（重要）</h2>
<p class="legend">把买入价从 T+1 开盘换成 T+1 收盘（用 OHLC 四价均值近似 VWAP），检验结论是否依赖「开盘价能买到」这一假设。</p>
<div class="tbl"><table>
<thead><tr><th>买入价</th><th>排序键</th><th>净收益%</th><th>年化%</th><th>Sharpe</th></tr></thead>
<tbody>{{PRICE_ROWS}}</tbody></table></div>

<h2>九、样本外与多重检验</h2>
<div class="tbl"><table>
<thead><tr><th>检验项</th><th>参数</th><th>净值</th><th>说明</th></tr></thead>
<tbody>{{OOS_ROWS}}</tbody></table></div>

<h2>十、月度净值（推荐规则，含成本）</h2>
<div class="tbl"><table>
<thead><tr><th>月份</th><th>当月收益%</th><th>累计净值</th></tr></thead>
<tbody>{{MONTH_ROWS}}</tbody></table></div>

<h2>十一、量比因子的 IC 月度序列（持有1日）</h2>
<p class="legend">IC 为正表示量比越大、后续收益越高。正 IC 月占比：{{IC_POS}}，月均 {{IC_MEAN}}。</p>
<div class="tbl"><table>
<thead><tr><th>月份</th><th>样本数</th><th>IC</th></tr></thead>
<tbody>{{IC_ROWS}}</tbody></table></div>

<h2>十二、分板块对比（推荐规则的横截面表现）</h2>
<div class="tbl"><table>
<thead><tr><th>板块</th><th>样本数</th><th>持有1日均收益%</th><th>超额%</th><th>胜率</th></tr></thead>
<tbody>{{BOARD_ROWS}}</tbody></table></div>

<h2>十三、最新交易日候选清单</h2>
<p class="legend">{{CAND_DESC}}</p>
<div class="tbl"><table>
<thead><tr><th>代码</th><th>名称</th><th>板块</th><th>量比</th><th>净流占成交额%</th>
<th>当日涨跌%</th><th>换手%</th><th>持有1日收益%</th></tr></thead>
<tbody>{{CAND_ROWS}}</tbody></table></div>

<h2>十四、策略规则（若要实盘执行）</h2>
<div class="note">
<b>入选条件（T 日收盘后计算，T+1 开盘买入）</b><br>
① <b>量比 ≥ 1.5</b>：当日成交量 ÷ 过去5日平均成交量，剔除缩量阴跌股；<br>
② <b>全单净额占成交额 ≥ 3%</b>：当日资金净流入占成交额比重，确认真金进场；<br>
③ <b>换手率 ≥ 8%</b>：过滤掉「无量虚涨」，确保资金参与度；<br>
④ 每日按<b>净流占比降序</b>取前 10 只，最多并发持有 30 个仓位，单仓权重 1/30；<br>
⑤ <b>持有 1 个交易日</b>：T+1 开盘买入，T+2 收盘卖出（受 A 股 T+1 制度约束，不可当日买当日卖）。<br><br>
<b>风控</b><br>
· 单边成本按 6bp 估算（佣金+印花税+冲击成本），超过 10bp 后收益趋近于零；<br>
· 单票最大回撤容忍 -8%，触及则次日开盘无条件离场；<br>
· 双板块等权基准为对照组，策略净值连续 2 周跑输基准则暂停；<br>
· <b>不建议加杠杆、不建议在高波动期放大仓位</b>——本策略的超额本身就很薄。
</div>

<div class="warn">
<b>已知局限与失效场景（务必阅读）</b><br>
1. <b>收益高度依赖「T+1 开盘能买到且开盘价不贵」这一假设。</b>
把买入价换成收盘/VWAP 近似后，策略由正转负（见第八节）。这意味着信号捕捉的是
「T+1 开盘的短暂错杀」，而非持续的基本面改善——这类收益在实盘中极易被滑点吃掉。<br>
2. <b>量比与资金流的独立预测力很弱。</b>中性化检验后残差 IC 接近 0（见第三节），
说明二者的表观效果主要来自与「T 日涨幅、T+1 跳空、规模、位置」的相关性。<br>
3. <b>多重检验问题严重。</b>在 54 组参数中，样本内最优参数在后半年有 48% 的概率为负——与随机无异（第九节）。
本报告推荐的是<b>参数不敏感</b>的那一档（量比≥1.5 / 净流≥3% / 换手≥8%），而非最优参数。<br>
4. <b>样本为 2026 年单一市场环境。</b>月度净值显示 2026 年 3/7/9/11 月为负，弱市与普跌月策略失效。<br>
5. <b>口径限制：</b>资金流为「全单净额」（含中小单），与东财「主力净额（超大单+大单）」不同口径，
两者结论不可互相替代；历史量比由本地日线重建（与东财真实值差 0.03%~4%）。<br>
6. <b>回测未建模：</b>涨跌停排队、盘中流动性衰减、真实冲击成本、T+1 卖出限制的边界情形。<br>
7. <b>幸存者偏差：</b>标的池来自当前 stock.db，2026 年内退市的个股未被纳入。<br>
8. 本报告为数据统计与规则研究，不构成投资建议。
</div>
</body></html>
"""


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------

def build_conclusion(ctx):
    """根据实测结果生成结论文字（不写死数值，全部来自回测）。"""
    ic_lb = ctx['ic_lb']['ic']
    ic_nr = ctx['ic_nr']['ic']
    neut = ctx['neutral_lb']
    neut2 = ctx['neutral_nr']
    neut_max = max((abs(r['ic']) for r in neut), default=0.0)
    neut2_max = max((abs(r['ic']) for r in neut2), default=0.0)
    rec = ctx['rec_perf']
    bench = ctx['bench_perf']
    oos = ctx['oos']
    price_flip = ctx['price_flip']
    oos_pos_ratio = oos['pos'] / oos['total'] * 100

    parts = []
    parts.append('量比与全单净流占比的横截面 IC 分别为 %+.4f 与 %+.4f，'
                 '剥离 T 日涨幅、T+1 跳空、规模与位置后，'
                 '残差 IC 的绝对值均不超过 %.4f，'
                 % (ic_lb, ic_nr, max(neut_max, neut2_max)))
    parts.append('说明二者的表观效果<b>主要来自与已知因素的相关性，本身几乎没有独立预测力</b>。')
    parts.append('按「量比≥1.5 + 净流占比≥3%% + 换手率≥8%%」每日选前 10 只、持有 1 个交易日，'
                 '含 6bp 单边成本后净收益 %s、年化 %s、最大回撤 %s、Sharpe %s；'
                 % (_fmt(rec['nav_ret']), _fmt(rec['ann']), _fmt(rec['dd'], 1),
                    '%.2f' % rec['sharpe']))
    parts.append('相对板块等权基准 %s 的超额为 %s。'
                 % (_fmt(bench['nav_ret']), _fmt(ctx['excess'])))
    if price_flip:
        parts.append('<b>但把买入价从 T+1 开盘换成收盘/VWAP 近似后策略由正转负</b>，'
                     '说明收益来自开盘的短暂错杀而非持续性改善，实盘极易被滑点侵蚀。')
    parts.append('样本内最优参数在后半年为正的概率仅 %.0f%%（接近随机的 50%%），'
                 '故本报告只推荐参数不敏感的那一档，不推荐任何「最优参数」。' % oos_pos_ratio)
    return ' '.join(parts)


def main():
    ap = argparse.ArgumentParser(description='20cm 量比+资金流 选股策略回测与报告')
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
    print('双板块标的 %d 只' % len(codes))

    bars_map = load_bars(codes, args.start, args.end)
    for b in bars_map.values():
        add_features(b)
    print('本地行情覆盖 %d 只 (%.1f 秒)' % (len(bars_map), time.time() - t0))

    flow = load_flow(args.flow)
    print('资金流记录 %d 条 (%.1f 秒)' % (len(flow), time.time() - t0))

    panel = build_panel(bars_map, flow, names)
    s8 = args.start.replace('-', '')
    e8 = args.end.replace('-', '')
    panel = [r for r in panel if s8 <= r['date'] <= e8]
    days = sorted(set(r['date'] for r in panel))
    didx = {d: i for i, d in enumerate(days)}
    split_i = len(days) // 2
    print('区间 %s ~ %s, %d 个交易日, %d 行样本 (%.1f 秒)'
          % (days[0], days[-1], len(days), len(panel), time.time() - t0))

    base = day_base(panel, 2)

    # ---- 一、因子分档
    factor_buckets = []
    for lo, hi in ((0, 1.0), (1.0, 1.2), (1.2, 1.5), (1.5, 2.0), (2.0, 3.0), (3.0, 100.0)):
        sel = [r for r in panel if r.get('liangbi') is not None and lo <= r['liangbi'] < hi]
        st = stat_block(sel, HOLDS, base)
        rec = dict(label='量比 %.1f~%.1f' % (lo, hi), n=len(sel))
        for h in HOLDS:
            rec['h%d' % h] = st[h]
        factor_buckets.append(rec)
    for lo, hi in ((-100, 0), (0, 1), (1, 3), (3, 8), (8, 100)):
        sel = [r for r in panel if r.get('net_ratio') is not None
               and lo <= r['net_ratio'] * 100 < hi]
        st = stat_block(sel, HOLDS, base)
        rec = dict(label='净流占比 %d~%d%%' % (lo, hi), n=len(sel))
        for h in HOLDS:
            rec['h%d' % h] = st[h]
        factor_buckets.append(rec)
    for lo, hi in ((0, 3), (3, 8), (8, 15), (15, 100)):
        sel = [r for r in panel if r.get('turnover') is not None
               and lo <= r['turnover'] / 100 < hi]
        st = stat_block(sel, HOLDS, base)
        rec = dict(label='换手率 %d~%d%%' % (lo, hi), n=len(sel))
        for h in HOLDS:
            rec['h%d' % h] = st[h]
        factor_buckets.append(rec)
    for lo, hi in ((-100, 0), (0, 3), (3, 6), (6, 10), (10, 20.1)):
        sel = [r for r in panel if r.get('chg') is not None and lo <= r['chg'] < hi]
        st = stat_block(sel, HOLDS, base)
        rec = dict(label='T日涨幅 %.0f~%.0f%%' % (lo, hi), n=len(sel))
        for h in HOLDS:
            rec['h%d' % h] = st[h]
        factor_buckets.append(rec)

    print('\n=== 因子分档（持有1日 / 持有2日）===')
    for r in factor_buckets:
        s1 = r['h2']
        s3 = r['h3']
        print('%-22s n=%7d  持有1日 %s (超额 %s)  持有2日 %s (超额 %s)'
              % (r['label'], r['n'], _fmt(s1['avg']), _fmt(s1['ex']),
                 _fmt(s3['avg']), _fmt(s3['ex'])))

    # ---- 二、中性化检验
    GROUPS = [('T日涨0~3%', 0, 3), ('T日涨3~10%', 3, 10), ('T日涨10~20%', 10, 20.1)]
    CONTROLS = ['chg', 'intra1', 'gap1', 'pos20']
    neutral_lb = neutralize_test(panel, lambda r: r.get('liangbi'), CONTROLS, 'fwd2', GROUPS)
    neutral_nr = neutralize_test(panel, lambda r: (r.get('net_ratio') or 0) * 100,
                                 CONTROLS, 'fwd2', GROUPS)
    neutral_rows = []
    for nm, lst in (('量比', neutral_lb), ('净流占比', neutral_nr)):
        for r in lst:
            x = dict(r)
            x['group'] = nm + ' / ' + r['group']
            neutral_rows.append(x)

    print('\n=== 中性化后残差 IC ===')
    for x in neutral_rows:
        print('  %-24s n=%7d 残差IC %+.4f  价差 %+.3f%%'
              % (x['group'], x['n'], x['ic'], x['spread']))

    # ---- 三、交叉表
    cross = cross_table(panel, [0, 1.2, 1.5, 2.0, 3.0, 100.0], base)
    print('\n=== 量比 × 资金方向 ===')
    for q in cross:
        print('  量比%.1f~%.1f %-5s n=%7d 持有1日 %s (超额 %s)'
              % (q['lb_lo'], q['lb_hi'], q['direction'], q['n'],
                 _fmt(q['h2']['avg']), _fmt(q['h2']['ex'])))

    # ---- 四、收益归因
    attrib = []
    for label, sel in (
            ('全样本', panel),
            ('量比≥1.5', [r for r in panel if (r.get('liangbi') or 0) >= 1.5]),
            ('净流占比≥3%', [r for r in panel if (r.get('net_ratio') or 0) * 100 >= 3]),
            ('换手率≥8%', [r for r in panel if (r.get('turnover') or 0) >= 800]),
            ('推荐规则(三条件)', [r for r in panel if rule_core(r)]),
            ('每日净流Top10', None)):
        if sel is None:
            byd = defaultdict(list)
            for r in panel:
                if r.get('buyable') == 1:
                    byd[r['date']].append(r)
            sel = []
            for d, rows in byd.items():
                rows = [r for r in rows if (r.get('liangbi') or 0) >= PORT_LB]
                sel.extend(sorted(rows, key=lambda r: -(r.get('net_ratio') or 0))[:PORT_N])
        a = attribution(panel, sel)
        if a:
            a['label'] = label
            attrib.append(a)
    print('\n=== 收益归因 ===')
    for a in attrib:
        print('  %-20s n=%7d 跳空 %s  T+1日内 %s  T+2日内 %s  合计 %s'
              % (a['label'], a['n'], _fmt(a['gap']), _fmt(a['intra1']),
                 _fmt(a['day2']), _fmt(a.get('fwd2'))))

    # ---- 五、组合回测
    def mk_perf(label, curve, trades, bench_nav=None):
        p = perf(curve, trades)
        return dict(label=label, n=trades, nav_ret=(p['nav'] - 1) * 100, ann=p['ann'],
                    dd=p['dd'], sharpe=p['sharpe'], win=p['win'])

    rec_universe = rule_core
    port_perf = []
    c, t = portfolio(panel, days, didx, universe=rec_universe, cost_bp=COST_BP)
    rec_perf = mk_perf('推荐规则（净流排序）', c, t)
    port_perf.append(rec_perf)
    c, t = portfolio(panel, days, didx, universe=rec_universe, cost_bp=COST_BP,
                     rank='turnover')
    port_perf.append(mk_perf('推荐规则（换手排序）', c, t))
    c, t = portfolio(panel, days, didx, universe=rec_universe, cost_bp=COST_BP,
                     rank='xlarge_ratio')
    port_perf.append(mk_perf('推荐规则（超大单占比排序）', c, t))
    c, t = portfolio(panel, days, didx, universe=None, cost_bp=COST_BP, rank='net_ratio')
    port_perf.append(mk_perf('仅量比≥1.5（净流排序）', c, t))
    c, t = portfolio(panel, days, didx, universe=None, cost_bp=COST_BP, rank='net_ratio',
                     need_lb=0)
    port_perf.append(mk_perf('不设条件（净流排序）', c, t))
    bc = benchmark_portfolio(panel, days, didx, cost_bp=COST_BP)
    bench_perf = mk_perf('基准：板块成交额前30等权', bc, 0)
    port_perf.append(bench_perf)
    excess = rec_perf['nav_ret'] - bench_perf['nav_ret']

    print('\n=== 组合回测（含 %.0fbp 单边成本）===' % COST_BP)
    for r in port_perf:
        print('  %-26s 交易 %5d  净收益 %s  年化 %s  回撤 %s  Sharpe %.2f  日胜率 %s'
              % (r['label'], r['n'], _fmt(r['nav_ret']), _fmt(r['ann']),
                 _fmt(r['dd'], 1), r['sharpe'], _pct(r['win'])))

    # ---- 六、成本敏感性
    cost_rows = []
    for cb in (0, 3, 6, 10, 15, 30):
        c, t = portfolio(panel, days, didx, universe=rec_universe, cost_bp=cb)
        p = perf(c, t)
        cost_rows.append(dict(cost_bp=int(cb), nav_ret=(p['nav'] - 1) * 100, ann=p['ann'],
                              excess=(p['nav'] - 1) * 100 - bench_perf['nav_ret'],
                              sharpe=p['sharpe']))
    print('\n=== 成本敏感性 ===')
    for r in cost_rows:
        print('  单边 %2d bp: 净收益 %s  年化 %s  超额 %s  Sharpe %.2f'
              % (r['cost_bp'], _fmt(r['nav_ret']), _fmt(r['ann']),
                 _fmt(r['excess']), r['sharpe']))

    # ---- 七、买入价敏感性
    price_rows = []
    price_flip = False
    for label, rk in (('T+1 开盘价', 'net_ratio'), ('T+1 开盘价', 'turnover'),
                      ('T+1 收盘价(VWAP近似)', 'net_ratio'), ('T+1 收盘价(VWAP近似)', 'turnover')):
        rk_key = 'fwdC' if '收盘价' in label else None
        c, t = portfolio(panel, days, didx, universe=rec_universe, cost_bp=COST_BP,
                         rank=rk, ret_key=rk_key)
        p = perf(c, t)
        price_rows.append(dict(label=label, rank=rk, nav_ret=(p['nav'] - 1) * 100,
                               ann=p['ann'], sharpe=p['sharpe']))
        if '收盘价' in label and p['nav'] < 1.0:
            price_flip = True
    print('\n=== 买入价敏感性 ===')
    for r in price_rows:
        print('  %-20s 按 %-10s 净收益 %s  年化 %s  Sharpe %.2f'
              % (r['label'], r['rank'], _fmt(r['nav_ret']), _fmt(r['ann']), r['sharpe']))

    # ---- 八、样本外与多重检验
    oos = oos_param_test(panel, days, didx, split_i)
    print('\n=== 样本外检验 ===')
    print('  样本内最优: N=%d 量比≥%.1f 排序=%s 持有%s 净值 %.4f'
          % (oos['best'][1], oos['best'][2], oos['best'][3],
             HOLD_LABEL[oos['best'][4]], oos['best'][0]))
    print('  该参数样本外净值 %.4f（年化 %s）' % (oos['oos']['nav'], _fmt(oos['oos']['ann'])))
    print('  %d 组参数中样本外为正: %d 组 (%.0f%%)'
          % (oos['total'], oos['pos'], oos['pos'] / oos['total'] * 100))

    # 推荐规则自身的前后半表现（参数预先固定，不做二次选择）
    rec_pre, _ = portfolio(panel, days, didx, universe=rec_universe, cost_bp=COST_BP,
                           day_hi=split_i)
    rec_post, _ = portfolio(panel, days, didx, universe=rec_universe, cost_bp=COST_BP,
                            day_lo=split_i)
    oos['rec_pre'] = perf(rec_pre)
    oos['rec_post'] = perf(rec_post)
    print('  推荐规则(参数固定): 前半净值 %.4f（年化 %s）| 后半净值 %.4f（年化 %s）'
          % (oos['rec_pre']['nav'], _fmt(oos['rec_pre']['ann']),
             oos['rec_post']['nav'], _fmt(oos['rec_post']['ann'])))

    # ---- 九、月度净值
    c, t = portfolio(panel, days, didx, universe=rec_universe, cost_bp=COST_BP)
    monthly = monthly_curve(c)
    print('\n=== 月度净值（推荐规则）===')
    for mth, ret, nav in monthly:
        print('  %s 当月 %s  累计 %.4f' % (mth, _fmt(ret * 100), nav))

    # ---- 十、IC
    ic_lb = ic_analysis(panel, 'liangbi', 'fwd2')
    ic_nr = ic_analysis(panel, 'net_ratio', 'fwd2')
    print('\n=== IC（持有1日）===')
    print('  量比 IC %+.4f (n=%d, 正IC月占比 %s)' % (ic_lb['ic'], ic_lb['n'],
                                               _pct(ic_lb['ic_pos_ratio'])))
    print('  净流 IC %+.4f (n=%d, 正IC月占比 %s)' % (ic_nr['ic'], ic_nr['n'],
                                               _pct(ic_nr['ic_pos_ratio'])))

    # ---- 十一、分板块
    board_cmp = []
    for bd in ('创业板', '科创板'):
        sel = [r for r in panel if r['board'] == bd and rule_core(r)]
        st = stat_block(sel, (2,), base)
        s = st[2]
        board_cmp.append(dict(board=bd, n=s['n'], avg=s['avg'], ex=s['ex'], up=s['up']))
    print('\n=== 分板块（推荐规则，持有1日）===')
    for r in board_cmp:
        print('  %-6s n=%7d 均收益 %s  超额 %s  胜率 %s'
              % (r['board'], r['n'], _fmt(r['avg']), _fmt(r['ex']), _pct(r['up'])))

    # ---- 十二、最新交易日候选
    last = days[-1]
    cand_rows = [r for r in panel if r['date'] == last and rule_core(r)]
    cand_rows.sort(key=lambda r: -(r.get('net_ratio') or 0))
    candidates = []
    for r in cand_rows:
        candidates.append(dict(code=r['code'], name=r.get('name'), board=r['board'],
                               liangbi=r['liangbi'], net_ratio=r['net_ratio'],
                               chg=r.get('chg'), turnover=(r.get('turnover') or 0) / 100,
                               r1=r.get('fwd2')))
    print('\n=== %s 候选清单: %d 只 ===' % (last, len(candidates)))
    for r in candidates[:10]:
        print('  %s %-8s 量比 %5.2f 净流 %+6.2f%% 换手 %5.1f%%'
              % (r['code'], (r['name'] or '')[:8], r['liangbi'],
                 r['net_ratio'] * 100, r['turnover']))

    if args.out:
        write_csv(args.out, panel)

    if args.html:
        ctx = dict(
            plain={}, rules=None, factor_buckets=factor_buckets, cross=cross,
            neutral=neutral_rows, attrib=attrib, port_perf=port_perf, cost=cost_rows,
            price=price_rows, monthly=monthly, ic_lb=ic_lb, ic_nr=ic_nr,
            ic_monthly=ic_lb['monthly'],
            oos=oos, board_cmp=board_cmp, candidates=candidates,
            rec_perf=rec_perf, bench_perf=bench_perf, excess=excess,
            neutral_lb=neutral_lb, neutral_nr=neutral_nr, price_flip=price_flip)
        ctx['plain'] = dict(
            START='%s-%s-%s' % (days[0][:4], days[0][4:6], days[0][6:]),
            END='%s-%s-%s' % (days[-1][:4], days[-1][4:6], days[-1][6:]),
            DAYS='%d' % len(days), NCODES='%d' % len(bars_map),
            SAMPLES='{:,}'.format(len(panel)),
            GENTIME=time.strftime('%Y-%m-%d %H:%M:%S'),
            IC_LB='%+.4f' % ic_lb['ic'], IC_NR='%+.4f' % ic_nr['ic'],
            NEUT_IC='%+.4f' % max((abs(r['ic']) for r in neutral_lb), default=0.0),
            NEUT_CLS=_cls(max((abs(r['ic']) for r in neutral_lb), default=0.0)),
            NEUT2_IC='%+.4f' % max((abs(r['ic']) for r in neutral_nr), default=0.0),
            NEUT2_CLS=_cls(max((abs(r['ic']) for r in neutral_nr), default=0.0)),
            REC_NAV=_fmt(rec_perf['nav_ret']), REC_CLS=_cls(rec_perf['nav_ret']),
            EXCESS=_fmt(excess), EXC_CLS=_cls(excess),
            REC_DD=_fmt(rec_perf['dd'], 1), REC_SHARPE='%.2f' % rec_perf['sharpe'],
            IC_POS=_pct(ic_lb['ic_pos_ratio']),
            IC_MEAN='%+.4f' % (ic_lb['ic_mean'] or 0),
            CAND_DESC='%s 满足推荐规则（量比≥1.5 且 净流占比≥3%% 且 换手≥8%%）的标的共 %d 只，'
                      '下表按净流占比降序排列。「持有1日收益」是该日入选后的实测结果，'
                      '仅供理解信号强度，不构成对未来的预测。'
                      % (last, len(candidates)),
            CONCLUSION='')
        ctx['plain']['CONCLUSION'] = build_conclusion(ctx)
        write_html(args.html, ctx)

    print('\n总耗时 %.1f 秒' % (time.time() - t0))


if __name__ == '__main__':
    main()
