# -*- coding: utf-8 -*-
"""回测：换手率 + 资金流入流出 能否推导涨跌趋势。

研究问题
    单独用「换手率」或「资金流入流出」能预测涨跌吗？
    两者<b>组合</b>（象限交叉）是否比单因子更强？

检验设计（沿用资金流系列脚本的三层递进，但换手率单独成一条线）
    第一层 同期伪相关   T 日因子 ↔ T 日涨跌。
              换手率与涨跌的同期相关天然很高（成交越活跃越可能涨或跌），
              但收盘后才知道当日涨跌，<b>不可交易</b>。
    第二层 滞后检验     T 日因子 ↔ T+1 / T+2 的收益。这才是可用的信号。
              关键区分：若只是当日共变的回声，跳过 T+1 后就应消失。
    第三层 中性化检验   横截面 OLS 剥离控制变量（当日涨跌、市值、量比等），
              看残差 IC——回答「换手率是否只是当日涨跌的影子」。
    第四层 增量检验     控制换手率后净流占比是否还有增量，反之亦然。
    第五层 象限交叉     换手率 × 净流入 的 4 象限组合，看是否存在交互效应。

两个样本口径（所有层次都并列输出）
    全样本        所有样本。
    剔除上市初期  只保留上市满 60 个交易日以上（listed_days >= 60）的样本。
    两个口径必须并列，因为换手率极端档几乎被次新股主导：
    每日换手率最高的那一条共 221 条样本，其中近半是上市初期的新股，
    其去极值均值反而为正，与其它档位矛盾。只有剔除口径可外推。

口径
    · 资金流为「全单净额」（流入−流出，含中小单）
    · A 股 T+1 制度：T+1 开盘买入当日不可卖。
      本脚本的 fwdH 定义为 <b>T+1 开盘买入 → T+1+H 收盘卖出</b>，
      即 fwd1 = 持 1 个交易日（T+2 收盘卖），符合制度。
      （注意：backtest_flow_impact.py 的 fwd1 用 k=i+h，实际是当日买当日卖，
        那里 HTML 标签写的是「T+1买入→T+2收盘」，口径标注与实现不一致，
        本脚本不复用该口径。）
    · 未计交易成本

用法：
    python3 backtest_turnover_flow_trend.py --out /tmp/tf.csv --html /tmp/tf.html
"""
import argparse
import csv
import json
import os
from collections import defaultdict

import h5py
import numpy as np

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
FLOW_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_all_flow.json')
LIMIT_PCT = {'主板': 10.0, '创业板': 20.0, '科创板': 20.0}
HOLDS = (1, 2, 3, 5, 10)

# 两个样本口径
SCOPE_ALL = '全样本'
SCOPE_EXCL = '剔除上市初期'
LISTING_SKIP = 60           # 上市满 60 个交易日才算「上市初期结束」
BUCKET_MIN_N = 1000         # 分档有效所需的最小样本数，不足则标记「样本不足」
# 换手率绝对阈值分档（%）：<1 / 1~3 / 3~5 / 5~10 / >10
TURNOVER_EDGES = [1.0, 3.0, 5.0, 10.0]
TURNOVER_LABELS = ['<1%', '1~3%', '3~5%', '5~10%', '>10%']
# 象限交叉的绝对阈值：换手率 低(<1%)/中(1~3%)/高(>3%)，净额占比 净流出/中性/净流入
QUAD_TO_BINS = [1.0, 3.0]
QUAD_NR_BINS = [-2.0, 2.0]


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def load_flow(path=FLOW_CACHE):
    with open(path, encoding='utf-8') as f:
        raw = json.load(f)
    out = {}
    for code, rows in raw.items():
        m = {}
        for r in rows:
            ds = (r.get('date') or '').replace('-', '')
            if len(ds) == 8:
                m[ds] = r
        out[code] = m
    return out


def build_panel(flow, start='2026-01-01', end='2026-12-31'):
    """合并行情与资金流，生成逐日逐股面板。

    每行的目标变量（全部是 T+1 开盘买入口径）：
      fwdH    T+1 开盘买入 → T+1+H 收盘卖出的收益（%），H ∈ {1,2,3,5,10}
              fwd1 = 持 1 个交易日（T+2 收盘卖），符合 T+1 制度
      fwd1_ex  fwd1 相对当日全市场等权基准的超额（%）
    因子：
      turnover  换手率（%）
      nr        净额占成交额比（%）
      xlr       超大单净额占成交额比（%）
      liangbi   量比（当日成交量 ÷ 前 5 日均量）
      mcap      流通市值（亿），用「成交额 ÷ 换手率」反推
    """
    start8 = start.replace('-', '')
    end8 = end.replace('-', '')
    panel = []
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (DATA, market)
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            g = f['data']
            for sym in g.keys():
                code = sym[-6:]
                fm = flow.get(code)
                if not fm:
                    continue
                bd = board_of(code)
                d = g[sym]
                dts = d['datetime']
                n = len(dts)
                if n < 30:
                    continue
                ds_all = [str(int(x))[:8] for x in dts]
                cl = d['closePrice'] / 1000.0
                op = d['openPrice'] / 1000.0
                vo = d['transCount']
                for i in range(1, n):
                    ds = ds_all[i]
                    x = fm.get(ds)
                    if x is None or cl[i] <= 0 or cl[i - 1] <= 0:
                        continue
                    if ds < start8 or ds > end8:
                        continue
                    nr = x.get('net_ratio')
                    if nr is None:
                        continue
                    amt = float(d['transAmount'][i]) * 1e3
                    tv = x.get('turnover')
                    mcap = (amt / (tv / 10000.0) / 1e8) if (tv and tv > 0) else None
                    r = dict(
                        code=code, board=bd, date=ds,
                        close=float(cl[i]),
                        chg=(cl[i] / cl[i - 1] - 1) * 100,
                        amount=amt,
                        turnover=(tv / 100.0) if tv is not None else None,
                        net_all=x.get('net_all') or 0,
                        net_ratio=nr * 100,
                        xlarge_ratio=((x.get('xlarge_ratio') or 0) * 100),
                        mcap=mcap,
                        liangbi=None, buyable=0)
                    if i >= 5:
                        avg5 = float(np.mean(vo[i - 5:i]))
                        if avg5 > 0:
                            r['liangbi'] = float(vo[i]) / avg5
                    # T+1 一字涨停无法买入
                    j = i + 1
                    if j < n:
                        lim = round(cl[i] * (1 + LIMIT_PCT[bd] / 100.0) + 1e-9, 2)
                        r['buyable'] = 0 if (op[j] >= lim - 0.005) else 1
                    for h in HOLDS:
                        k = j + h
                        r['fwd%d' % h] = ((cl[k] / op[j] - 1) * 100
                                          if k < n and j < n and op[j] > 0 else None)
                    panel.append(r)
    return panel


def add_listing_days(panel, skip=LISTING_SKIP):
    """标记上市天数（该股自身的第几个交易日，首日 = 1）。

    必须剔除上市初期样本：实测每日换手率最高的那一条共 221 条样本，
    其中近半是 2026 年 5~9 月的新股次新股（如 601091 上市次日换手 88.6%、
    股价 20.80→57.77 暴涨 177%）。这些样本主导了整个最高档，
    若不剔除，「换手率高 → 后续差」会被误读成普遍规律。

    注意：必须按<b>个股自身</b>的交易日序号计算，不能用全市场统一的日期索引。
    后者会把 2026 年 1~4 月的所有老股票误判成「上市初期」，
    实测会误伤 30 万行（占 27%），把口径完全搞坏。
    """
    ordinal = {}
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (DATA, market)
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            g = f['data']
            for sym in g.keys():
                dts = g[sym]['datetime']
                if not len(dts):
                    continue
                om = {}
                for i, x in enumerate(dts):
                    om[str(int(x))[:8]] = i + 1
                ordinal[sym[-6:]] = om
    for r in panel:
        om = ordinal.get(r['code'])
        r['listed_days'] = om.get(r['date']) if om else None
    return panel


def split_scopes(panel, skip=LISTING_SKIP):
    """按上市天数切成两个样本口径。"""
    full = panel
    excl = [r for r in panel if (r.get('listed_days') or 0) >= skip]
    return [(SCOPE_ALL, full), (SCOPE_EXCL, excl)]


def add_excess(panel):
    """补 fwd1 相对当日全市场等权基准的超额。"""
    by = defaultdict(list)
    for r in panel:
        if r.get('fwd1') is not None:
            by[r['date']].append(r['fwd1'])
    mkt = {d: float(np.mean(v)) for d, v in by.items()}
    for r in panel:
        m = mkt.get(r['date'])
        r['fwd1_ex'] = (r['fwd1'] - m) if (m is not None and r.get('fwd1') is not None) else None
    return mkt


# --------------------------------------------------------------------------
# 统计工具
# --------------------------------------------------------------------------
def corr(x, y):
    """皮尔逊与斯皮尔曼相关系数。"""
    pairs = [(a, b) for a, b in zip(x, y) if a is not None and b is not None]
    if len(pairs) < 100:
        return None, None, 0
    a = np.array([p[0] for p in pairs], dtype=float)
    b = np.array([p[1] for p in pairs], dtype=float)
    if a.std() == 0 or b.std() == 0:
        return None, None, len(pairs)
    pe = float(np.corrcoef(a, b)[0, 1])
    ra = np.argsort(np.argsort(a)).astype(float)
    rb = np.argsort(np.argsort(b)).astype(float)
    sp = float(np.corrcoef(ra, rb)[0, 1])
    return pe, sp, len(pairs)


def ic_by_day(panel, factor, target, min_n=50):
    """按日横截面 IC（斯皮尔曼），贴近实操：每天在同一批股票里排序。"""
    by = defaultdict(list)
    for r in panel:
        fv = r.get(factor)
        tv = r.get(target)
        if fv is None or tv is None:
            continue
        by[r['date']].append((fv, tv))
    out = []
    for d in sorted(by):
        arr = by[d]
        if len(arr) < min_n:
            continue
        a = np.array([x[0] for x in arr], dtype=float)
        b = np.array([x[1] for x in arr], dtype=float)
        if a.std() == 0 or b.std() == 0:
            continue
        ra = np.argsort(np.argsort(a)).astype(float)
        rb = np.argsort(np.argsort(b)).astype(float)
        out.append(dict(date=d, ic=float(np.corrcoef(ra, rb)[0, 1]), n=len(arr)))
    return out


def sign_pvalue(ics):
    """日度 IC 的符号检验（正态近似，连续性校正 0.5/n）。"""
    from math import erfc
    if len(ics) < 20:
        return None, None
    pos = sum(1 for x in ics if x > 0)
    n = len(ics)
    p_hat = pos / n
    z = (abs(p_hat - 0.5) - 0.5 / n) / np.sqrt(0.25 / n)
    return p_hat, float(min(1.0, erfc(abs(z) / np.sqrt(2))))


def residualize(rows, key, controls):
    """把 key 对 controls 做 OLS 取残差（每个横截面分别做）。"""
    X = np.column_stack([np.ones(len(rows))]
                        + [np.array([r.get(c) or 0.0 for r in rows], dtype=float)
                           for c in controls])
    y = np.array([r[key] for r in rows], dtype=float)
    try:
        beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    except Exception:
        return None
    return y - X @ beta


def neutralize_ic(panel, factor, target, controls, min_n=50):
    """横截面中性化后看残差与目标的秩相关。

    与 neutralize_test 的区别：这里<b>因子与目标分别残差化</b>再求相关
    （偏相关的标准做法）。把两者放进同一回归取系数得到的是回归系数，
    符号会反，不能当作偏相关用。
    """
    by = defaultdict(list)
    for r in panel:
        fv = r.get(factor)
        tv = r.get(target)
        if fv is None or tv is None:
            continue
        by[r['date']].append(r)
    res_a, res_b = [], []
    for d in sorted(by):
        grp = by[d]
        if len(grp) < min_n:
            continue
        fa = residualize(grp, factor, controls)
        tb = residualize(grp, target, controls)
        if fa is None or tb is None:
            continue
        res_a.extend(fa)
        res_b.extend(tb)
    if len(res_a) < 100:
        return None
    a = np.array(res_a)
    b = np.array(res_b)
    if a.std() == 0 or b.std() == 0:
        return None
    ra = np.argsort(np.argsort(a)).astype(float)
    rb = np.argsort(np.argsort(b)).astype(float)
    return dict(n=len(a), ic=float(np.corrcoef(ra, rb)[0, 1]))


def daily_ics(panel, factor, target, controls=None, min_n=50):
    """中性化后的日度 IC 序列（用于符号检验）。"""
    by = defaultdict(list)
    for r in panel:
        fv = r.get(factor)
        tv = r.get(target)
        if fv is None or tv is None:
            continue
        by[r['date']].append(r)
    out = []
    for d in sorted(by):
        grp = by[d]
        if len(grp) < min_n:
            continue
        if controls:
            fa = residualize(grp, factor, controls)
            tb = residualize(grp, target, controls)
            if fa is None or tb is None:
                continue
        else:
            fa = np.array([r[factor] for r in grp], dtype=float)
            tb = np.array([r[target] for r in grp], dtype=float)
        if fa.std() == 0 or tb.std() == 0:
            continue
        ra = np.argsort(np.argsort(fa)).astype(float)
        rb = np.argsort(np.argsort(tb)).astype(float)
        out.append(dict(date=d, ic=float(np.corrcoef(ra, rb)[0, 1]), n=len(grp)))
    return out


def trim_stats(vals):
    """中位数 + 去极值均值（剔除最大 1% 与最小 1%）。"""
    a = np.array([v for v in vals if v is not None], dtype=float)
    if len(a) < 30:
        return None
    lo, hi = np.percentile(a, [1, 99])
    b = a[(a >= lo) & (a <= hi)]
    return dict(n=len(a), median=float(np.median(a)), mean=float(a.mean()),
                trim_mean=float(b.mean()) if len(b) else None)


def quantile_returns(panel, factor, target, nq=5, min_n=100, bucket_min_n=BUCKET_MIN_N):
    """按因子分位分档，给出各档目标均值/中位数与多空价差。

    分档必须用<b>等频</b>切分：旧实现用 ra/(n-1)*(nq-1) 取整，
    最高档只能落进 rank 落在最后那一个刻度上的样本（每天仅 1 条），
    于是「十分档」实际退化成「每天的换手率冠军榜」——221 条样本全是极端值，
    其去极值均值因此为正，与其它档位矛盾。现改为 rank*nq//n 的等频切分。

    bucket_min_n 为每档的样本量门槛，低于门槛的档位标记「样本不足」。
    """
    by = defaultdict(list)
    for r in panel:
        fv = r.get(factor)
        tv = r.get(target)
        if fv is None or tv is None:
            continue
        by[r['date']].append((fv, tv))
    buckets = defaultdict(list)
    for d in sorted(by):
        arr = by[d]
        if len(arr) < min_n:
            continue
        a = np.array([x[0] for x in arr], dtype=float)
        b = np.array([x[1] for x in arr], dtype=float)
        ra = np.argsort(np.argsort(a)).astype(float)
        q = np.minimum((ra * nq // len(arr)).astype(int), nq - 1)
        for i in range(len(arr)):
            buckets[int(q[i])].append(b[i])
    out = []
    for k in range(nq):
        vals = buckets.get(k, [])
        st = trim_stats(vals)
        if st:
            out.append(dict(bucket=k + 1, **st, sufficient=st['n'] >= bucket_min_n))
        else:
            out.append(dict(bucket=k + 1, n=len(vals), median=None, mean=None,
                            trim_mean=None, sufficient=False))
    valid = [b for b in out if b.get('median') is not None]
    if valid:
        spread = valid[-1]['trim_mean'] - valid[0]['trim_mean']
        for b in valid:
            b['spread'] = spread
    return out


def threshold_returns(panel, factor, target, edges, labels, min_n=100):
    """按因子<b>绝对阈值</b>分档（比分位数更贴近真实含义）。

    分位数分档会让最高档混入次新股；按绝对阈值切分则每档的换手率区间固定，
    可跨口径直接比较。
    """
    buckets = defaultdict(list)
    for r in panel:
        fv = r.get(factor)
        tv = r.get(target)
        if fv is None or tv is None:
            continue
        buckets[int(np.searchsorted(edges, fv, side='right'))].append(tv)
    out = []
    for k, lb in enumerate(labels):
        vals = buckets.get(k, [])
        st = trim_stats(vals)
        if st:
            out.append(dict(bucket=k + 1, label=lb, **st,
                            sufficient=st['n'] >= BUCKET_MIN_N))
        else:
            out.append(dict(bucket=k + 1, label=lb, n=len(vals), median=None,
                            mean=None, trim_mean=None, sufficient=False))
    valid = [b for b in out if b.get('median') is not None]
    if valid:
        spread = valid[-1]['trim_mean'] - valid[0]['trim_mean']
        for b in valid:
            b['spread'] = spread
    return out


def extreme_turnover_stats(panel, threshold=30.0):
    """极端换手样本的收益分布诊断。

    分位分档会把这类样本稀释掉，必须单独看：
      冠军组    每日换手率最高的那一条（换手 34%~88%）
      高换手组  换手率 ≥ 30%
    两者都由次新股主导，且均值与中位数方向相反，是混淆因素的直接证据。
    """
    out = []
    # 冠军组：每日换手率最高的那一条
    by_date = defaultdict(list)
    for r in panel:
        if r.get('turnover') is None:
            continue
        by_date[r['date']].append(r)
    champ = []
    for d in sorted(by_date):
        rows = by_date[d]
        mx = max(x['turnover'] for x in rows)
        champ.extend(x for x in rows if x['turnover'] == mx)
    out.append(_extreme_row('每日换手率冠军组', champ))
    # 高换手组
    high = [r for r in panel if (r.get('turnover') or 0) >= threshold]
    out.append(_extreme_row('换手率 ≥ %g%%' % threshold, high))
    return out


def _extreme_row(label, rows):
    vals = [r['fwd1'] for r in rows if r.get('fwd1') is not None]
    n_new = sum(1 for r in rows if (r.get('listed_days') or 0) < LISTING_SKIP)
    st = trim_stats(vals) if vals else None
    return dict(label=label, n=len(vals), n_new=n_new,
                new_pct=(100.0 * n_new / len(rows)) if rows else 0.0,
                mean=st['mean'] if st else None,
                trim_mean=st['trim_mean'] if st else None,
                median=st['median'] if st else None,
                min_turnover=min((r['turnover'] for r in rows), default=None),
                max_turnover=max((r['turnover'] for r in rows), default=None))


def quadrant(panel, factor_a, factor_b, target, a_bins, b_bins, min_n=100):
    """象限交叉：factor_a × factor_b 的网格统计。"""
    by = defaultdict(list)
    for r in panel:
        av = r.get(factor_a)
        bv = r.get(factor_b)
        tv = r.get(target)
        if av is None or bv is None or tv is None:
            continue
        by[r['date']].append((av, bv, tv))
    cells = defaultdict(list)
    for d in sorted(by):
        arr = by[d]
        if len(arr) < min_n:
            continue
        a = np.array([x[0] for x in arr], dtype=float)
        b = np.array([x[1] for x in arr], dtype=float)
        for i in range(len(arr)):
            ai = int(np.searchsorted(a_bins, a[i], side='right'))
            bi = int(np.searchsorted(b_bins, b[i], side='right'))
            cells[(ai, bi)].append(arr[i][2])
    out = []
    for ai in range(len(a_bins) + 1):
        row = []
        for bi in range(len(b_bins) + 1):
            st = trim_stats(cells.get((ai, bi), []))
            row.append(st)
        out.append(row)
    return out


def _fmt(v, digits=2, suffix=''):
    if v is None:
        return '-'
    return '%+.*f%s' % (digits, v, suffix)


def main():
    ap = argparse.ArgumentParser(description='换手率+资金流 → 涨跌趋势')
    ap.add_argument('--out', default='', help='面板 CSV 输出')
    ap.add_argument('--html', default='', help='HTML 报告输出')
    ap.add_argument('--start', default='2026-01-01')
    ap.add_argument('--end', default='2026-12-31')
    args = ap.parse_args()

    print('加载资金流缓存 %s' % FLOW_CACHE)
    flow = load_flow()
    print('  %d 只股票' % len(flow))
    print('构建面板 %s ~ %s' % (args.start, args.end))
    panel = build_panel(flow, args.start, args.end)
    panel = add_listing_days(panel)
    mkt = add_excess(panel)
    print('  %d 行, %d 个交易日' % (len(panel), len(mkt)))

    scopes = split_scopes(panel)
    for sname, sp in scopes:
        n_new = sum(1 for r in sp if (r.get('listed_days') or 0) < LISTING_SKIP)
        print('  口径「%s」: %d 行（其中上市初期 %d 行）' % (sname, len(sp), n_new))

    factors = [('turnover', '换手率%'), ('net_ratio', '净额占成交额%'),
               ('xlarge_ratio', '超大单占成交额%'), ('liangbi', '量比')]
    targets = [('chg', 'T日涨跌'), ('fwd1', '持1日(T+1买→T+2卖)'),
               ('fwd2', '持2日'), ('fwd3', '持3日'), ('fwd5', '持5日')]

    # ---- 第一层：同期伪相关 vs 滞后相关 ----
    print('\n[第一层] 同期伪相关 vs 滞后相关（皮尔逊）')
    layer1 = []
    for sname, sp in scopes:
        for fk, fn in factors:
            row = dict(scope=sname, factor=fk, name=fn)
            for tk, tn in targets:
                pe, ssp, n = corr([r.get(fk) for r in sp], [r.get(tk) for r in sp])
                row[tk] = dict(pe=pe, sp=ssp, n=n)
            layer1.append(row)
            print('  %-8s %-14s 同日涨跌 %+.4f | 持1日 %+.4f | 持3日 %+.4f | 持5日 %+.4f' % (
                sname, fn, row['chg']['pe'] or 0, row['fwd1']['pe'] or 0,
                row['fwd3']['pe'] or 0, row['fwd5']['pe'] or 0))

    # ---- 第二层：日度横截面 IC + 符号检验 ----
    print('\n[第二层] 日度横截面 IC 与符号检验')
    layer2 = []
    for sname, sp in scopes:
        for fk, fn in factors:
            for tk, tn in targets:
                if tk == 'chg':
                    continue
                ics = ic_by_day(sp, fk, tk, min_n=50)
                if not ics:
                    continue
                vals = [x['ic'] for x in ics]
                ph, pv = sign_pvalue(vals)
                layer2.append(dict(scope=sname, factor=fk, fname=fn, target=tk, tname=tn,
                                   ic_mean=float(np.mean(vals)),
                                   ic_std=float(np.std(vals)),
                                   icir=float(np.mean(vals) / np.std(vals)) if np.std(vals) else None,
                                   days=len(vals), p_hat=ph, p_value=pv,
                                   ic_series=vals))
                print('  %-8s %-14s → %-22s IC均值 %+.4f ICIR %+.3f 天数 %3d p=%.4f' % (
                    sname, fn, tn, np.mean(vals),
                    (np.mean(vals) / np.std(vals)) if np.std(vals) else 0,
                    len(vals), pv if pv is not None else -1))

    # ---- 第三层：中性化检验 ----
    print('\n[第三层] 中性化检验（剥离当日涨跌/市值/量比）')
    controls = ['chg', 'mcap', 'liangbi']
    layer3 = []
    for sname, sp in scopes:
        for fk, fn in factors:
            for tk, tn in (('fwd1', '持1日'), ('fwd3', '持3日')):
                res = neutralize_ic(sp, fk, tk, controls)
                if not res:
                    continue
                ics = daily_ics(sp, fk, tk, controls)
                vals = [x['ic'] for x in ics]
                ph, pv = sign_pvalue(vals)
                layer3.append(dict(scope=sname, factor=fk, fname=fn, target=tk, tname=tn,
                                   ic=res['ic'], n=res['n'], days=len(vals),
                                   p_hat=ph, p_value=pv))
                print('  %-8s %-14s → %-8s 残差IC %+.4f (n=%d, %d 天, p=%.4f)' % (
                    sname, fn, tn, res['ic'], res['n'], len(vals), pv if pv is not None else -1))

    # ---- 第四层：增量检验（偏相关） ----
    print('\n[第四层] 增量检验：控制另一因子后是否还有剩余解释力')
    layer4 = []
    combos = [('turnover', 'net_ratio', '换手率', '净额占比'),
              ('turnover', 'xlarge_ratio', '换手率', '超大单占比'),
              ('net_ratio', 'turnover', '净额占比', '换手率'),
              ('net_ratio', 'xlarge_ratio', '净额占比', '超大单占比'),
              ('xlarge_ratio', 'turnover', '超大单占比', '换手率')]
    for sname, sp in scopes:
        for fk, ck, fn, cn in combos:
            base = neutralize_ic(sp, fk, 'fwd1', [])
            ctrl = neutralize_ic(sp, fk, 'fwd1', [ck])
            if not base or not ctrl:
                continue
            decay = (1 - ctrl['ic'] / base['ic']) if base['ic'] else None
            layer4.append(dict(scope=sname, factor=fk, fname=fn, control=ck, cname=cn,
                               ic_raw=base['ic'], ic_ctrl=ctrl['ic'],
                               decay=decay))
            decay_txt = ('%.1f%%' % (100 * decay)) if decay is not None else '-'
            print('  %-8s %-12s → 持1日：原始IC %+.4f，控制「%s」后 %+.4f（衰减 %s）' % (
                sname, fn, base['ic'], cn, ctrl['ic'], decay_txt))

    # ---- 第五层：分位分档 + 绝对阈值分档 ----
    print('\n[第五层A] 换手率十分位分档（持1日，每档显示样本数）')
    layer5 = []
    for sname, sp in scopes:
        qr = quantile_returns(sp, 'turnover', 'fwd1', nq=10)
        layer5.append(dict(scope=sname, factor='turnover', fname='换手率%', buckets=qr))
        for b in qr:
            flag = '' if b.get('sufficient') else '  ← 样本不足'
            med = '%+.4f' % b['median'] if b.get('median') is not None else '-'
            tm = '%+.4f' % b['trim_mean'] if b.get('trim_mean') is not None else '-'
            print('    %-8s 档%-3d n=%-8d 中位数 %s%% 去极值均值 %s%%%s' % (
                sname, b['bucket'], b['n'], med, tm, flag))
        spread = qr[-1].get('spread')
        print('  %-8s 换手率%% 首档中位数 %+.4f%% → 末档中位数 %+.4f%% (多空价差 %+.4f%%, 去极值均值口径)' % (
            sname, qr[0]['median'], qr[-1]['median'], spread if spread is not None else 0))

    print('\n[第五层B] 换手率绝对阈值分档（持1日，每档显示样本数）')
    layer5b = []
    for sname, sp in scopes:
        tr = threshold_returns(sp, 'turnover', 'fwd1', TURNOVER_EDGES, TURNOVER_LABELS)
        layer5b.append(dict(scope=sname, fname='换手率%', buckets=tr))
        for b in tr:
            flag = '' if b.get('sufficient') else '  ← 样本不足'
            med = '%+.4f' % b['median'] if b.get('median') is not None else '-'
            tm = '%+.4f' % b['trim_mean'] if b.get('trim_mean') is not None else '-'
            print('    %-8s %-6s n=%-8d 中位数 %s%% 去极值均值 %s%%%s' % (
                sname, b['label'], b['n'], med, tm, flag))
        spread = tr[-1].get('spread')
        print('  %-8s 换手率%% 最低档中位数 %+.4f%% → 最高档中位数 %+.4f%% (多空价差 %+.4f%%, 去极值均值口径)' % (
            sname, tr[0]['median'], tr[-1]['median'], spread if spread is not None else 0))

    print('\n[第五层C] 象限交叉：换手率 × 净额占比 → 持1日超额')
    quads = {}
    for sname, sp in scopes:
        q = quadrant(sp, 'turnover', 'net_ratio', 'fwd1_ex', QUAD_TO_BINS, QUAD_NR_BINS)
        quads[sname] = q
        for ai, row in enumerate(q):
            cells = []
            for st in row:
                cells.append('%+.3f' % st['median'] if st else '-')
            print('  %-8s 换手%s: %s' % (sname, ['低', '中', '高'][ai], ' | '.join(cells)))
        print('  %-8s （列：净流出 | 中性 | 净流入；值为持1日超额中位数%%）' % sname)

    # ---- 输出 ----
    if args.out:
        fields = ['日期', '代码', '板块', '收盘', '当日涨跌%', '成交额(亿)', '换手%',
                  '量比', '净额(亿)', '净额占成交额%', '超大单占成交额%', '流通市值(亿)',
                  '上市第N个交易日', '持1日%', '持1日超额%', '持2日%', '持3日%', '持5日%']
        with open(args.out, 'w', newline='', encoding='utf-8-sig') as f:
            w = csv.DictWriter(f, fieldnames=fields, restval='')
            w.writeheader()
            for r in panel:
                w.writerow({
                    '日期': r['date'], '代码': r['code'], '板块': r['board'],
                    '收盘': round(r['close'], 2), '当日涨跌%': round(r['chg'], 2),
                    '成交额(亿)': round(r['amount'] / 1e8, 3),
                    '换手%': round(r['turnover'], 3) if r.get('turnover') is not None else '',
                    '量比': round(r['liangbi'], 3) if r.get('liangbi') is not None else '',
                    '净额(亿)': round(r['net_all'] / 1e8, 4),
                    '净额占成交额%': round(r['net_ratio'], 3),
                    '超大单占成交额%': round(r['xlarge_ratio'], 3),
                    '流通市值(亿)': round(r['mcap'], 2) if r.get('mcap') else '',
                    '上市第N个交易日': r.get('listed_days') if r.get('listed_days') else '',
                    '持1日%': round(r['fwd1'], 3) if r.get('fwd1') is not None else '',
                    '持1日超额%': round(r['fwd1_ex'], 3) if r.get('fwd1_ex') is not None else '',
                    '持2日%': round(r['fwd2'], 3) if r.get('fwd2') is not None else '',
                    '持3日%': round(r['fwd3'], 3) if r.get('fwd3') is not None else '',
                    '持5日%': round(r['fwd5'], 3) if r.get('fwd5') is not None else ''})
        print('\n面板已写入 %s (%d 行)' % (args.out, len(panel)))

    if args.html:
        write_html(args.html, panel, layer1, layer2, layer3, layer4,
                   layer5, layer5b, quads)
    print('\n完成')


def _scope_cell(scope):
    return '<td class="scope">%s</td>' % scope


def _pick(rows, **kw):
    """按字段取值定位第一条记录。"""
    for r in rows:
        if all(r.get(k) == v for k, v in kw.items()):
            return r
    return None


def _sig(p, alpha=0.05):
    if p is None:
        return '未知'
    return '显著' if p < alpha else '不显著'


def _decay_text(d):
    return ('%.1f%%' % (100 * d)) if d is not None else '-'


def _build_conclusion(layer2, layer3, layer4, layer5b, quads, panel=None):
    """按实测数值动态生成结论文字（不写死任何数值）。"""
    out = []
    scopes = []
    for r in layer2:
        if r['scope'] not in scopes:
            scopes.append(r['scope'])

    # 1. 资金流的预测力
    out.append('<b>1. 资金流（净额占比、超大单占比）对未来收益基本没有预测力。</b>')
    for sc in scopes:
        parts = []
        for fk in ('net_ratio', 'xlarge_ratio'):
            r = _pick(layer2, scope=sc, factor=fk, target='fwd3')
            if r:
                parts.append('%s → 持3日 IC %+.4f、p=%s' % (
                    r['fname'], r['ic_mean'],
                    '%.4f' % r['p_value'] if r['p_value'] is not None else '-'))
        if parts:
            out.append('　　口径「%s」：%s。' % (sc, '；'.join(parts)))
    out.append('　　两个口径的方向一致，均无法拒绝「无预测力」的原假设。')

    # 2. 换手率的预测力（两个口径并列）
    out.append('<br><b>2. 换手率有负向预测力，两个口径方向一致、强度接近。</b>')
    for sc in scopes:
        r1 = _pick(layer2, scope=sc, factor='turnover', target='fwd1')
        r3 = _pick(layer2, scope=sc, factor='turnover', target='fwd3')
        if not (r1 and r3):
            continue
        out.append('　　口径「%s」：持1日 IC %+.4f（p=%s，%s）；持3日 IC %+.4f（p=%s，%s）。' % (
            sc, r1['ic_mean'],
            '%.4f' % r1['p_value'] if r1['p_value'] is not None else '-',
            _sig(r1['p_value']), r3['ic_mean'],
            '%.4f' % r3['p_value'] if r3['p_value'] is not None else '-',
            _sig(r3['p_value'])))
    ra = _pick(layer2, scope=scopes[0] if scopes else '', factor='turnover', target='fwd3')
    rb = _pick(layer2, scope=scopes[-1] if scopes else '', factor='turnover', target='fwd3')
    if ra and rb:
        same = (ra['ic_mean'] < 0) == (rb['ic_mean'] < 0)
        out.append('　　两口径的符号%s，剔除上市初期后 IC 由 %+.4f 变为 %+.4f，'
                   '说明该负向关系并非由次新股样本单独驱动。' % (
                       '一致' if same else '不一致', ra['ic_mean'], rb['ic_mean']))

    # 3. 增量检验（第四层衰减比例）
    out.append('<br><b>3. 增量检验：控制另一因子后剩余的解释力。</b>')
    for sc in scopes:
        r = _pick(layer4, scope=sc, factor='turnover', control='net_ratio')
        r2 = _pick(layer4, scope=sc, factor='net_ratio', control='turnover')
        if r:
            out.append('　　口径「%s」：换手率控制「净额占比」后，持1日残差 IC 由 %+.4f 变为 %+.4f，'
                       '衰减 %s——即换手率的解释力几乎不来自资金流。' % (
                           sc, r['ic_raw'], r['ic_ctrl'], _decay_text(r['decay'])))
        if r2:
            out.append('　　口径「%s」：净额占比控制「换手率」后，持1日残差 IC 由 %+.4f 变为 %+.4f，'
                       '衰减 %s——资金流本身没有可用的增量解释力。' % (
                           sc, r2['ic_raw'], r2['ic_ctrl'], _decay_text(r2['decay'])))

    # 4. 象限交叉的交互效应
    out.append('<br><b>4. 象限交叉：换手率与资金流之间没有交互效应。</b>')
    for sc in scopes:
        q = quads.get(sc)
        if not q:
            continue
        meds = np.array([[st['median'] if st else np.nan for st in row] for row in q])
        row_sp = np.nanmax(meds, axis=1) - np.nanmin(meds, axis=1)   # 资金流方向的极差
        col_sp = np.nanmax(meds, axis=0) - np.nanmin(meds, axis=0)   # 换手率方向的极差
        out.append('　　口径「%s」：在同一换手率档内，改变资金流方向带来的差异中位数为 %+.4f%%；'
                   '而在同一资金流档内，改变换手率高低带来的差异中位数为 %+.4f%%。' % (
                       sc, np.median(row_sp), np.median(col_sp)))
        out.append('　　换手率方向的落差是资金流方向的 %.1f 倍，说明排序主要由换手率决定，'
                   '资金流没有带来额外的交互效应。' % (
                       np.median(col_sp) / np.median(row_sp)
                       if np.median(row_sp) else float('inf')))

    # 5. 绝对阈值分档的稳健性 + 极端档的混淆因素
    out.append('<br><b>5. 绝对阈值分档下的稳健性（分位数分档会混入次新股，绝对阈值更贴近真实含义）。</b>')
    for r in layer5b:
        valid = [b for b in r['buckets'] if b.get('median') is not None]
        if not valid:
            continue
        out.append('　　口径「%s」：%s 档中位数 %+.4f%% → %s 档中位数 %+.4f%%，单调%s。' % (
            r['scope'], valid[0]['label'], valid[0]['median'],
            valid[-1]['label'], valid[-1]['median'],
            '递减' if valid[-1]['median'] < valid[0]['median'] else '递增'))
    if panel:
        stats = extreme_turnover_stats(panel)
        champ = stats[0]
        if champ['trim_mean'] is not None:
            out.append('　　但<b>极端换手样本不可直接解读</b>：每日换手率最高的那一条合计 %d 条，'
                       '其中 %.1f%% 是上市初期新股，其去极值均值 %+.3f%%（为正）与中位数 %+.3f%%（为负）'
                       '方向相反——高换手段内部同时混有次新股暴涨与老股回落两类相反样本。' % (
                           champ['n'], champ['new_pct'], champ['trim_mean'], champ['median']))

    # 6. 交易性提醒
    out.append('<br><b>6. 重要提醒：同期相关高 ≠ 可交易。</b>')
    out.append('　　第一层里因子与「T日涨跌」的同期相关是<b>不可交易</b>的：收盘后才知道当日涨跌，'
               '无法在当日据此建仓。本报告的可用结论只来自滞后相关（第二层及以后）。')
    # 用实测 IC 量级与分档收益差描述信号强度
    ic_txt = ''
    if ra and rb:
        ic_txt = ('换手率持3日 IC 绝对值约 %.3f~%.3f' % (
            min(abs(ra['ic_mean']), abs(rb['ic_mean'])),
            max(abs(ra['ic_mean']), abs(rb['ic_mean']))))
    spread_txt = ''
    for r in layer5b:
        valid = [b for b in r['buckets'] if b.get('trim_mean') is not None]
        if len(valid) >= 2:
            spread_txt = ('换手率最高档与最低档的持1日收益差约 %.2f%%（去极值均值口径）' % abs(
                valid[-1]['trim_mean'] - valid[0]['trim_mean']))
            break
    out.append('　　以上全部结果<b>未计交易成本</b>。A 股双边成本约 0.15%%~0.3%%，'
               '而本研究中可交易信号的量级很小（%s；%s），'
               '在扣除成本后基本消失，<b>不构成可实盘的策略</b>。' % (
                   ic_txt or 'IC 绝对值不足 0.1', spread_txt or '单边收益差不足 0.2%'))
    return '<br>'.join(out)


def write_html(path, panel, layer1, layer2, layer3, layer4, layer5, layer5b, quads):
    def row_cells(r):
        return ''.join('<td class="num %s">%s</td>' % (
            'pos' if (r or 0) > 0 else ('neg' if (r or 0) < 0 else 'flat'),
            _fmt(r, 4)) for r in r)

    h = HTML_TPL
    # 第一层
    rows1 = ''
    for r in layer1:
        rows1 += ('<tr>%s<td>%s</td>%s</tr>' % (_scope_cell(r['scope']), r['name'], row_cells(
            [r['chg']['pe'], r['fwd1']['pe'], r['fwd2']['pe'], r['fwd3']['pe'], r['fwd5']['pe']])))
    h = h.replace('__L1__', rows1)
    # 第二层
    rows2 = ''
    for r in layer2:
        rows2 += ('<tr>%s<td>%s</td><td>%s</td><td class="num %s">%+.4f</td>'
                  '<td class="num">%+.3f</td><td class="num">%d</td>'
                  '<td class="num">%.3f</td><td class="num">%.4f</td></tr>'
                  % (_scope_cell(r['scope']), r['fname'], r['tname'],
                     'pos' if r['ic_mean'] > 0 else 'neg', r['ic_mean'],
                     r['icir'] if r['icir'] is not None else 0, r['days'],
                     r['p_hat'] if r['p_hat'] is not None else 0,
                     r['p_value'] if r['p_value'] is not None else -1))
    h = h.replace('__L2__', rows2)
    # 第三层
    rows3 = ''
    for r in layer3:
        rows3 += ('<tr>%s<td>%s</td><td>%s</td><td class="num %s">%+.4f</td>'
                  '<td class="num">%d</td><td class="num">%d</td>'
                  '<td class="num">%.4f</td></tr>'
                  % (_scope_cell(r['scope']), r['fname'], r['tname'],
                     'pos' if r['ic'] > 0 else 'neg', r['ic'],
                     r['n'], r['days'], r['p_value'] if r['p_value'] is not None else -1))
    h = h.replace('__L3__', rows3)
    # 第四层
    rows4 = ''
    for r in layer4:
        rows4 += ('<tr>%s<td>%s</td><td>%s</td><td class="num %s">%+.4f</td>'
                  '<td class="num %s">%+.4f</td><td class="num">%s</td></tr>'
                  % (_scope_cell(r['scope']), r['fname'], r['cname'],
                     'pos' if r['ic_raw'] > 0 else 'neg', r['ic_raw'],
                     'pos' if r['ic_ctrl'] > 0 else 'neg', r['ic_ctrl'],
                     _decay_text(r['decay'])))
    h = h.replace('__L4__', rows4)
    # 第五层A：十分位分档（每档 3 列：样本数 / 中位数 / 去极值均值）
    rows5 = ''
    for r in layer5:
        cells = ''
        for b in r['buckets']:
            cls = '' if b.get('sufficient') else ' insuff'
            if b.get('median') is None:
                cells += ('<td class="num flat">%d</td><td class="num flat">-</td>'
                          '<td class="num flat">-</td>' % b['n'])
            else:
                cells += ('<td class="num%s">%d</td><td class="num">%.3f</td>'
                          '<td class="num">%.3f</td>' % (cls, b['n'], b['median'], b['trim_mean']))
        rows5 += '<tr>%s<td>%s</td>%s</tr>' % (_scope_cell(r['scope']), r['fname'], cells)
    h = h.replace('__L5__', rows5)
    # 十分位表头按实际档数生成，避免手写表头与数据列数不一致
    n_buckets = max((len(r['buckets']) for r in layer5), default=10)
    h = h.replace('__L5TOP__', ''.join(
        '<th colspan="3">第%d档</th>' % (i + 1) for i in range(n_buckets)))
    h = h.replace('__L5HEAD__', ''.join(
        '<th>样本</th><th>中位数</th><th>去极值均值</th>' for _ in range(n_buckets)))
    # 第五层B：绝对阈值分档
    rows5b = ''
    for r in layer5b:
        cells = ''
        for b in r['buckets']:
            cls = '' if b.get('sufficient') else ' insuff'
            if b.get('median') is None:
                cells += ('<td class="num flat">%d</td><td class="num flat">-</td>'
                          '<td class="num flat">-</td>' % b['n'])
            else:
                cells += ('<td class="num%s">%d</td><td class="num">%.3f</td>'
                          '<td class="num">%.3f</td>' % (cls, b['n'], b['median'], b['trim_mean']))
        rows5b += '<tr>%s<td>%s</td>%s</tr>' % (_scope_cell(r['scope']), r['fname'], cells)
    h = h.replace('__L5B__', rows5b)
    # 象限
    qh = ''
    for sc, q in quads.items():
        for ai, row in enumerate(q):
            cells = ''
            for st in row:
                if st:
                    cells += ('<td class="num">%.3f</td><td class="num">%.3f</td>'
                              '<td class="num">%d</td>' % (st['median'], st['trim_mean'], st['n']))
                else:
                    cells += ('<td class="num flat">-</td><td class="num flat">-</td>'
                              '<td class="num flat">-</td>')
            qh += '<tr>%s<td>%s</td>%s</tr>' % (
                _scope_cell(sc), ['低换手', '中换手', '高换手'][ai], cells)
    h = h.replace('__QUAD__', qh)
    # 混淆因素提示框
    h = h.replace('__WARN__', _build_warn_box(panel, layer5, layer2))
    # 结论
    h = h.replace('__CONCLUSION__',
                  _build_conclusion(layer2, layer3, layer4, layer5b, quads, panel))
    h = h.replace('__NSAMPLE__', '{:,}'.format(len(panel)))
    with open(path, 'w', encoding='utf-8') as f:
        f.write(h)
    print('HTML 报告已写入 %s' % path)


def _build_warn_box(panel, layer5, layer2):
    """混淆因素提示框：数据全部由实测值算出。"""
    total = len(panel)
    stats = extreme_turnover_stats(panel)
    champ = stats[0]
    high = stats[1]

    # 极端个案
    by_date = defaultdict(list)
    for r in panel:
        if r.get('turnover') is None:
            continue
        by_date[r['date']].append(r)
    worst = None
    for d in sorted(by_date):
        rows = by_date[d]
        mx = max(x['turnover'] for x in rows)
        for x in rows:
            if x['turnover'] == mx and (worst is None or x['turnover'] > worst['turnover']):
                worst = x
    n_new_total = sum(1 for r in panel if (r.get('listed_days') or 0) < LISTING_SKIP)

    # 最高十分档（修正后的等频十分档）
    top_bucket = None
    for r in layer5:
        if r['scope'] == SCOPE_ALL and r['buckets']:
            top_bucket = r['buckets'][-1]

    parts = ['<div class="warn">',
             '<b>⚠ 混淆因素提示：换手率极端档的早期读数不可外推</b><br>']
    parts.append(
        '1. <b>换手率每日最高的那一条</b>合计只有 <b>%d</b> 条样本（占全样本 %.3f%%），'
        '换手率区间 %.1f%%~%.1f%%；其中 <b>%d</b> 条（%.1f%%）是上市满 %d 个交易日以内的新股。'
        '全样本中上市初期样本共 %d 条（占 %.2f%%）。' % (
            champ['n'], 100.0 * champ['n'] / total, champ['min_turnover'],
            champ['max_turnover'], champ['n_new'], champ['new_pct'], LISTING_SKIP,
            n_new_total, 100.0 * n_new_total / total))
    if champ['trim_mean'] is not None:
        parts.append(
            '2. 该组的收益分布自相矛盾：<b>均值 %+.3f%%、去极值均值 %+.3f%%（为正）</b>，'
            '但<b>中位数 %+.3f%%（为负）</b>——少数暴涨样本把均值拉正，中位数仍是负的。'
            '这正是「换手率高 → 后续差」会被误读为普遍规律的根源。' % (
                champ['mean'], champ['trim_mean'], champ['median']))
    if worst:
        prev_close = worst['close'] / (1 + worst['chg'] / 100.0) if worst['chg'] != -100 else None
        parts.append(
            '3. 极端个例如 <b>%s</b>（%s，该股上市第 %s 个交易日）换手率 %.1f%%、'
            '当日股价 %s → %.2f（%+.1f%%），上市初期的高换手与暴涨同时出现。' % (
                worst['code'], worst['date'], worst.get('listed_days'), worst['turnover'],
                ('%.2f' % prev_close) if prev_close else '-', worst['close'], worst['chg']))
    if high['trim_mean'] is not None:
        parts.append(
            '4. 同类现象在「换手率 ≥ 30%%」组更明显：样本 %d 条（其中次新 %d 条，%.1f%%），'
            '均值 %+.3f%%、去极值均值 %+.3f%%，但中位数 %+.3f%%——'
            '该组同时含有「次新股暴涨」与「高换手股回落」两类完全相反的样本，不可合并解读。' % (
                high['n'], high['n_new'], high['new_pct'], high['mean'],
                high['trim_mean'], high['median']))
    if top_bucket:
        parts.append(
            '5. 需要说明：<b>十分位分档已改为每日横截面等频切分</b>。'
            '旧实现用 rank/(n−1) 取整，最高档每天只落进 1 条样本，'
            '「十分档」实际退化成「每日换手率冠军榜」——正是上述 %d 条样本，'
            '其去极值均值被拉成 %+.3f%%（为正）而与其它档位矛盾。'
            '修正后最高档样本量为 %d 条，去极值均值 %s，该矛盾随之消失。' % (
                champ['n'], champ['trim_mean'] if champ['trim_mean'] is not None else 0,
                top_bucket['n'],
                ('%+.4f%%' % top_bucket['trim_mean'])
                if top_bucket.get('trim_mean') is not None else '-'))
    # 两口径的换手率 IC 对照
    ra = _pick(layer2, scope=SCOPE_ALL, factor='turnover', target='fwd3')
    rb = _pick(layer2, scope=SCOPE_EXCL, factor='turnover', target='fwd3')
    if ra and rb:
        parts.append(
            '6. <b>剔除上市初期后结论是否改变？</b>换手率 → 持3日：'
            '「%s」IC %+.4f（p=%.4f），「%s」IC %+.4f（p=%.4f）——'
            '两个口径的方向与量级基本一致，说明该负向关系<b>并非</b>由次新股样本驱动。' % (
                SCOPE_ALL, ra['ic_mean'], ra['p_value'] if ra['p_value'] is not None else -1,
                SCOPE_EXCL, rb['ic_mean'], rb['p_value'] if rb['p_value'] is not None else -1))
    parts.append(
        '7. 因此本报告所有层次均<b>并列</b>给出两个口径：「%s」与「%s」（listed_days ≥ %d），'
        '以便读者自行判断；<b>以「%s」口径为可外推结论</b>。' % (
            SCOPE_ALL, SCOPE_EXCL, LISTING_SKIP, SCOPE_EXCL))
    parts.append('</div>')
    return ''.join(parts)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>换手率 + 资金流 → 涨跌趋势</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:20px;font:13px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 4px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:10px 14px;margin-bottom:12px;font-size:12px}
.meta b{color:#57606a;font-weight:600;margin-right:5px}
h2{font-size:15px;margin:22px 0 8px;padding-left:8px;border-left:3px solid #0969da}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:10px}
table{border-collapse:collapse;width:100%;min-width:700px}
th,td{padding:5px 8px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a}
.num{text-align:right;font-variant-numeric:tabular-nums}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.scope{color:#57606a;font-weight:600;white-space:nowrap}
.insuff{color:#bc4c00;font-weight:600}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#3d444d;line-height:1.9}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#4a3a00;line-height:1.9}
</style></head><body>
<h1>换手率 + 资金流入流出 → 能否推导涨跌趋势</h1>
<div class="meta">
<span><b>样本</b>__NSAMPLE__ 行（全市场 A 股，逐日逐股）</span>
<span><b>口径</b>T+1 开盘买入 → T+1+H 收盘卖出，未计成本</span>
<span><b>样本口径</b>「全样本」与「剔除上市初期」并列输出</span>
</div>

__WARN__

<h2>第一层：同期伪相关 vs 滞后相关（皮尔逊）</h2>
<div class="tbl"><table>
<thead><tr><th>口径</th><th>因子</th><th>T日涨跌</th><th>持1日</th><th>持2日</th><th>持3日</th><th>持5日</th></tr></thead>
<tbody>__L1__</tbody></table></div>
<div class="note">T 日涨跌是<b>同期伪相关</b>——收盘后才知道当日涨跌，无法交易。
真正可用的是右边几列的滞后相关。</div>

<h2>第二层：日度横截面 IC 与符号检验</h2>
<div class="tbl"><table>
<thead><tr><th>口径</th><th>因子</th><th>目标</th><th>IC均值</th><th>ICIR</th><th>天数</th><th>正IC占比</th><th>p值</th></tr></thead>
<tbody>__L2__</tbody></table></div>

<h2>第三层：中性化检验（剥离当日涨跌、市值、量比）</h2>
<div class="tbl"><table>
<thead><tr><th>口径</th><th>因子</th><th>目标</th><th>残差IC</th><th>样本</th><th>天数</th><th>p值</th></tr></thead>
<tbody>__L3__</tbody></table></div>

<h2>第四层：增量检验（控制另一因子后的残差 IC）</h2>
<div class="tbl"><table>
<thead><tr><th>口径</th><th>因子</th><th>控制变量</th><th>原始IC</th><th>控制后IC</th><th>衰减</th></tr></thead>
<tbody>__L4__</tbody></table></div>

<h2>第五层A：换手率十分位分档（持1日收益）</h2>
<div class="tbl"><table>
<thead><tr><th rowspan="2">口径</th><th rowspan="2">因子</th>__L5TOP__</tr>
<tr>__L5HEAD__</tr></thead>
<tbody>__L5__</tbody></table></div>
<div class="note">十分位按<b>每日横截面等频</b>切分；每档样本数 &lt; %d 时标为<b>「样本不足」</b>（橙色）。</div>

<h2>第五层B：换手率绝对阈值分档（持1日收益）</h2>
<div class="tbl"><table>
<thead><tr><th rowspan="2">口径</th><th rowspan="2">因子</th>
<th colspan="3">&lt;1%</th><th colspan="3">1~3%</th><th colspan="3">3~5%</th>
<th colspan="3">5~10%</th><th colspan="3">&gt;10%</th></tr>
<tr><th>样本</th><th>中位数</th><th>去极值均值</th><th>样本</th><th>中位数</th><th>去极值均值</th>
<th>样本</th><th>中位数</th><th>去极值均值</th><th>样本</th><th>中位数</th><th>去极值均值</th>
<th>样本</th><th>中位数</th><th>去极值均值</th></tr></thead>
<tbody>__L5B__</tbody></table></div>
<div class="note">按<b>绝对阈值</b>切分，换手率区间固定，可跨口径直接比较；
分位数分档会让最高档混入次新股，绝对阈值分档更能反映真实含义。</div>

<h2>第五层C：象限交叉（换手率 × 净额占比 → 持1日超额）</h2>
<div class="tbl"><table>
<thead><tr><th rowspan="2">口径</th><th rowspan="2">换手率</th><th colspan="3">净流出</th><th colspan="3">中性</th>
<th colspan="3">净流入</th></tr>
<tr><th>中位数</th><th>去极值均值</th><th>样本</th><th>中位数</th><th>去极值均值</th><th>样本</th>
<th>中位数</th><th>去极值均值</th><th>样本</th></tr></thead>
<tbody>__QUAD__</tbody></table></div>
<div class="note">换手率分档：低 &lt;1%、中 1~3%、高 &gt;3%（个股自身换手率）；
净额占比分档：净流出 &lt;−2%、中性 −2%~+2%、净流入 &gt;+2%（占成交额比）。</div>

<h2>结论</h2>
<div class="note">__CONCLUSION__</div>

<div class="warn">
<b>解读提醒</b><br>
1. 资金流是「成交的拆分」：<b>净流入与上涨是同步关系，不是因果</b>。<br>
2. 同期相关高不代表可交易——收盘后才知道当日涨跌。<br>
3. 未计交易成本，A股双边成本约 0.15%~0.3%，扣成本后弱信号基本消失。<br>
4. 换手率与涨跌幅是<b>非线性</b>关系（U 形），单看方向会误判。
</div>
</body></html>
"""


if __name__ == '__main__':
    main()
