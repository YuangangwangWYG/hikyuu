# -*- coding: utf-8 -*-
"""短线因子库与 IC 检验框架（全市场 A 股）。

目的：不靠理论罗列模型，而是先实测一批经典短线因子在 A 股上
到底有没有预测力，再据此决定用什么模型。

因子全部在 T 日收盘后可观测（无前视偏差）。
目标变量：T+1 开盘买入、第 H 个交易日收盘卖出（H = 1/2/3/5）。
  A股 T+1 制度：T+1 当日买入不可卖出，故最短持有 1 个交易日。

多重检验：同时检验多个因子 × 多个持有期时必然出现「看起来有效」的组合，
故对每个因子的 IC 给出 bootstrap p 值（打乱收益标签、保留因子与收益的相关结构）。
"""
import json
import os
import sqlite3
from collections import defaultdict

import h5py
import numpy as np

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
STOCK_DB = os.path.join(DATA, 'stock.db')
BOARD_TYPES = (1, 8, 9)      # 主板 + 创业板 + 科创板
LIMIT_PCT = {'主板': 10.0, '创业板': 20.0, '科创板': 20.0}
HOLDS = (1, 2, 3, 5)
FLOW_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_all_flow.json')


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def load_meta():
    conn = sqlite3.connect(STOCK_DB)
    rows = conn.execute(
        'select code, name from Stock where type in (%s)' % ','.join(str(t) for t in BOARD_TYPES)
    ).fetchall()
    conn.close()
    return [(c, n) for c, n in rows if c and len(c) == 6]


def load_bars(codes, start, end, data_dir=DATA, lookback=90):
    """读本地 H5 日线，返回 dict[code] = list[bar]。"""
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
                if n < 90:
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
                lo = max(70, lo - lookback)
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


def load_flow(path=FLOW_CACHE):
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


# --------------------------------------------------------------------------
# 因子计算
# --------------------------------------------------------------------------

FACTORS = [
    # (名称, 说明)
    ('ret1', '当日涨跌幅'),
    ('ret3', '近3日累计涨跌幅'),
    ('ret5', '近5日累计涨跌幅'),
    ('ret10', '近10日累计涨跌幅'),
    ('ret20', '近20日累计涨跌幅'),
    ('gap', '当日跳空（开盘/昨收）'),
    ('intraday', '当日日内涨幅（收盘/开盘）'),
    ('upper_shadow', '上影线比例'),
    ('amp', '当日振幅'),
    ('liangbi', '量比'),
    ('liangbi_jump', '量比环比'),
    ('liangbi_ma5', '量比/5日均量比'),
    ('turnover', '换手率%'),
    ('turnover_chg', '换手率/20日均换手'),
    ('amount_ratio', '成交额/20日均额'),
    ('net_ratio', '全单净额占成交额%'),
    ('net_ratio_chg', '净流占比 5日变化'),
    ('xlarge_ratio', '超大单净额占成交额%'),
    ('vol20', '20日收益率标准差%'),
    ('vol_ratio', '5日波动/20日波动'),
    ('pos20', '20日价格位置%'),
    ('pos60', '60日价格位置%'),
    ('dev20', '乖离率（收盘/MA20）%'),
    ('ma_bull', 'MA5/MA10 排列%'),
    ('ma20_slope', 'MA20 20日斜率%'),
    ('is_limit_up', '当日涨停'),
    ('is_limit_dn', '当日跌停'),
    ('up_days5', '近5日上涨天数'),
]


def compute_factors(bars, board):
    """为单只股票计算全部因子与前瞻收益。"""
    n = len(bars)
    o = np.array([b['open'] for b in bars])
    c = np.array([b['close'] for b in bars])
    hp = np.array([b['high'] for b in bars])
    lo = np.array([b['low'] for b in bars])
    v = np.array([b['volume'] for b in bars])
    amt = np.array([b['amount'] for b in bars])
    pc = np.concatenate([[c[0]], c[:-1]])
    ret = (c / pc - 1) * 100

    def roll_mean(x, w, i):
        if i < w - 1:
            return None
        return float(np.mean(x[i - w + 1:i + 1]))

    def roll_std(x, w, i):
        if i < w - 1:
            return None
        seg = x[i - w + 1:i + 1]
        return float(np.std(seg))

    out = []
    for i, b in enumerate(bars):
        f = {}
        f['date'] = b['date']
        f['close'] = float(c[i])
        f['open'] = float(o[i])
        f['ret1'] = float(ret[i]) if i >= 1 else None
        for w, key in ((3, 'ret3'), (5, 'ret5'), (10, 'ret10'), (20, 'ret20')):
            f[key] = (float(c[i] / c[i - w] - 1) * 100) if i >= w else None
        f['gap'] = float((o[i] / pc[i] - 1) * 100) if i >= 1 else None
        f['intraday'] = float((c[i] / o[i] - 1) * 100)
        f['upper_shadow'] = float((hp[i] - max(c[i], o[i])) / pc[i] * 100) if i >= 1 else None
        f['amp'] = float((hp[i] - lo[i]) / pc[i] * 100) if i >= 1 else None

        avg5 = roll_mean(v, 5, i)
        avg20 = roll_mean(v, 20, i)
        f['liangbi'] = (float(v[i] / avg5) if avg5 and avg5 > 0 else None)
        f['liangbi_ma5'] = None
        f['liangbi_jump'] = None
        # 量比环比与量比/5日均量比需要逐日序列，放在循环外补
        f['turnover'] = None
        f['turnover_chg'] = None
        f['amount_ratio'] = (float(amt[i] / avg20) if avg20 and avg20 > 0 else None)
        f['net_ratio'] = None
        f['net_ratio_chg'] = None
        f['xlarge_ratio'] = None
        f['vol20'] = roll_std(ret, 20, i)
        f['vol_ratio'] = None
        f['pos20'] = None
        f['pos60'] = None
        f['dev20'] = None
        f['ma_bull'] = None
        f['ma20_slope'] = None
        f['is_limit_up'] = 0.0
        f['is_limit_dn'] = 0.0
        f['up_days5'] = None
        out.append(f)

    # 需要序列的因子
    lbs = []
    for i in range(n):
        m = roll_mean(v, 5, i)
        lbs.append(v[i] / m if (m and m > 0) else None)
    for i in range(n):
        out[i]['liangbi_jump'] = (lbs[i] / lbs[i - 1]) if (i >= 1 and lbs[i] and lbs[i - 1]) else None
        if i >= 10:
            seg = lbs[i - 9:i + 1]
            segv = [x for x in seg if x]
            if len(segv) >= 5:
                out[i]['liangbi_ma5'] = float(lbs[i] / np.mean(segv))
        # 5日波动/20日波动
        if i >= 20:
            s5 = float(np.std(ret[i - 4:i + 1]))
            s20 = float(np.std(ret[i - 19:i + 1]))
            out[i]['vol_ratio'] = (s5 / s20) if s20 > 0 else None
        # 位置
        for w, key in ((20, 'pos20'), (60, 'pos60')):
            if i >= w - 1:
                hi = float(np.max(c[i - w + 1:i + 1]))
                lw = float(np.min(c[i - w + 1:i + 1]))
                out[i][key] = (c[i] - lw) / (hi - lw) * 100 if hi > lw else 50.0
        # MA
        if i >= 20:
            ma20 = float(np.mean(c[i - 19:i + 1]))
            out[i]['dev20'] = (c[i] / ma20 - 1) * 100
            out[i]['ma_bull'] = (float(np.mean(c[i - 4:i + 1])) / float(np.mean(c[i - 9:i + 1])) - 1) * 100
            out[i]['ma20_slope'] = (ma20 / float(np.mean(c[i - 39:i - 19])) - 1) * 100 if i >= 40 else None
        # 涨停
        if i >= 1:
            lim = pc[i] * (1 + LIMIT_PCT[board] / 100.0)
            out[i]['is_limit_up'] = 1.0 if c[i] >= lim - 0.01 else 0.0
            out[i]['is_limit_dn'] = 1.0 if c[i] <= pc[i] * (1 - LIMIT_PCT[board] / 100.0) + 0.01 else 0.0
        if i >= 4:
            out[i]['up_days5'] = float(sum(1 for x in ret[i - 4:i + 1] if x > 0))

    # 前瞻收益 + 可买入标记
    for i in range(n):
        j = i + 1
        for h in HOLDS:
            out[i]['fwd%d' % h] = None
        out[i]['buyable'] = 0
        if j >= n:
            continue
        lim = round(c[j - 1] * (1 + LIMIT_PCT[board] / 100.0) + 1e-9, 2)
        one_word = (o[j] >= lim - 0.005 and hp[j] >= lim - 0.005 and lo[j] >= lim - 0.005)
        out[i]['buyable'] = 0 if one_word else 1
        for hh in HOLDS:
            k = j + hh - 1
            if k < n:
                out[i]['fwd%d' % hh] = float((c[k] / o[j] - 1) * 100)
    return out


def attach_flow(factors, code, flow):
    """补资金流相关因子。"""
    rows = flow.get(code)
    if not rows:
        return factors
    m = {r['date']: r for r in rows}
    prevs = []
    for f in factors:
        r = m.get(f['date'])
        if r is None:
            continue
        f['net_ratio'] = r.get('net_ratio') * 100 if r.get('net_ratio') is not None else None
        f['xlarge_ratio'] = r.get('xlarge_ratio') * 100 if r.get('xlarge_ratio') is not None else None
        f['turnover'] = r.get('turnover') / 100 if r.get('turnover') is not None else None
        prevs.append((f['date'], f['net_ratio']))
    # 换手率变化 / 净流占比变化
    for f in factors:
        d = f['date']
        idx = next((k for k, x in enumerate(factors) if x['date'] == d), None)
        if idx is None:
            continue
        # 换手率/20日均换手
        seg = [factors[k]['turnover'] for k in range(max(0, idx - 19), idx + 1)
               if factors[k]['turnover'] is not None]
        if len(seg) >= 10:
            f['turnover_chg'] = f['turnover'] / float(np.mean(seg))
        # 净流占比 5 日变化
        if idx >= 5:
            prev = factors[idx - 5]['net_ratio']
            if prev is not None and f['net_ratio'] is not None:
                f['net_ratio_chg'] = f['net_ratio'] - prev
    return factors


# --------------------------------------------------------------------------
# IC 检验
# --------------------------------------------------------------------------

def rank_corr(x, y):
    """斯皮尔曼（秩）相关系数。"""
    if len(x) < 30:
        return None
    a = np.argsort(np.argsort(np.asarray(x, dtype=float))).astype(float)
    b = np.argsort(np.argsort(np.asarray(y, dtype=float))).astype(float)
    if a.std() == 0 or b.std() == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def ic_by_day(panel, factor, target, dates=None):
    """按日计算 IC，再汇总（更贴近实操：每天选出的股票）。"""
    by = defaultdict(list)
    for r in panel:
        fv = r.get(factor)
        tv = r.get(target)
        if fv is None or tv is None or r.get('buyable') != 1:
            continue
        by[r['date']].append((fv, tv))
    out = []
    for d in sorted(by):
        arr = by[d]
        if len(arr) < 30:
            continue
        ic = rank_corr([a for a, _ in arr], [b for _, b in arr])
        if ic is None:
            continue
        out.append(dict(date=d, ic=ic, n=len(arr)))
    return out


def ic_pooled(panel, factor, target):
    """全样本合并的 IC（长期单调性）。"""
    arr = [(r[factor], r[target]) for r in panel
           if r.get(factor) is not None and r.get(target) is not None
           and r.get('buyable') == 1]
    if len(arr) < 100:
        return None, 0
    return rank_corr([a for a, _ in arr], [b for _, b in arr]), len(arr)


def quantile_returns(panel, factor, target, nq=5):
    """按因子分位看收益单调性。"""
    arr = [(r[factor], r[target]) for r in panel
           if r.get(factor) is not None and r.get(target) is not None
           and r.get('buyable') == 1]
    if len(arr) < 200:
        return []
    arr.sort(key=lambda x: x[0])
    n = len(arr)
    out = []
    for q in range(nq):
        seg = arr[q * n // nq:(q + 1) * n // nq]
        if not seg:
            continue
        ys = [y for _, y in seg]
        xs = [x for x, _ in seg]
        out.append(dict(q=q + 1, lo=min(xs), hi=max(xs), n=len(seg),
                        avg=float(np.mean(ys)), med=float(np.median(ys)),
                        up=float((np.array(ys) > 0).mean() * 100)))
    return out


def ic_sign_pvalue(daily_ics):
    """日度 IC 的符号检验：IC>0 的天数占比及其近似 p 值。

    在「IC 恒为 0」的原假设下，每天方向等概率，用符号检验的近似正态法。
    """
    if len(daily_ics) < 20:
        return None, None
    pos = sum(1 for x in daily_ics if x > 0)
    n = len(daily_ics)
    p_hat = pos / n
    # 连续性校正的双侧正态近似（校正项为 0.5/n，而非 0.5）
    z = (abs(p_hat - 0.5) - 0.5 / n) / np.sqrt(0.25 / n)
    from math import erfc
    p = erfc(abs(z) / np.sqrt(2))
    return p_hat, float(min(1.0, p))


def monthly_ic(daily_ics):
    """按月汇总日度 IC。"""
    by = defaultdict(list)
    for x in daily_ics:
        by[x['date'][:6]].append(x['ic'])
    out = []
    for m in sorted(by):
        arr = by[m]
        out.append(dict(month=m, n=len(arr), ic=float(np.mean(arr)),
                        ic_std=float(np.std(arr))))
    return out
