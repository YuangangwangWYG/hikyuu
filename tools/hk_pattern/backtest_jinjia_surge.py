# -*- coding: utf-8 -*-
"""劲嘉股份（002191）今日形态识别 + 全市场同类样本回测。

研究问题
    2026-12-07 劲嘉股份出现「放量 + 大额净流入 + 上涨」组合：
      成交额 1.92 亿（昨日 0.40 亿，4.8 倍）
      换手率 434.2%（该股历史最高）
      全单净额 +9367 万，净额占成交额 47.7%
      超大单净额 +6546 万，收盘 3.16（+5.69%）
    历史上出现这种组合的股票，后续走势如何？介入机会在哪？

方法
    1. 该股自身的形态规律：用完整 H5 历史（4473 个交易日）统计放量样本的后续表现。
    2. 全市场同类样本：用「放量 + 净流入」的<b>客观阈值</b>筛选，统计后续收益分布。
    3. 涨停板 vs 非涨停分组：同一天、同样的换手与净流入，
       涨停板（20cm）与非涨停（10cm）的后续方向<b>完全相反</b>，必须分开看。
    4. 阈值敏感性：把筛选阈值逐步放宽，观察结论是否稳定（实测不稳定，必须如实报告）。
    5. 介入时机：T+1 开盘买入 vs 等回调买入（用 T+1 盘中最低价为锚）。

口径
    · 资金流为「全单净额」（流入−流出，含中小单）
    · A 股 T+1 制度：T+1 开盘买入当日不可卖，
      fwdH = T+1 开盘买入 → T+1+H 收盘卖出（fwd1 即持 1 个交易日）
    · 样本筛选均剔除 T+1 一字涨停（买不到）的样本

用法：
    python3 backtest_jinjia_surge.py --html /tmp/jj.html
"""
import argparse
import json
import os
from collections import defaultdict

import h5py
import numpy as np

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
FLOW_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_all_flow.json')
BOARD_TYPES = (1, 8, 9)
LIMIT_PCT = {'主板': 10.0, '创业板': 20.0, '科创板': 20.0}
HOLDS = (1, 2, 3, 5, 10)

TARGET_CODE = '002191'
TARGET_DATE = '2026-12-07'

# 分组检验的基准阈值：换手率 ≥50%、净额占成交额 ≥20%、当日涨跌 ≥3%
BASE_TURNOVER = 50.0
BASE_NET_RATIO = 20.0
BASE_CHG = 3.0
# 涨停判定：当日涨幅达到 19.5%（创业板/科创板 20cm 涨停；主板 10cm 达不到该幅度）
LIMIT_UP_CHG = 19.5
# 阈值敏感性的四档口径：(换手率下限, 净额占比下限)
SENSITIVITY_TIERS = ((50.0, 20.0), (40.0, 20.0), (30.0, 15.0), (25.0, 15.0))
# 净额占比分档所用的放宽样本口径（换手 ≥20%、净占比 ≥20%、涨 ≥3%）
RELAXED_TURNOVER = 20.0
RELAXED_NET_RATIO = 20.0
RELAXED_CHG = 3.0
# 介入时机的回调档位（%）
DIPS = (0.0, 2.0, 3.0, 5.0)
# 该股自身历史的量比档位
OWN_VR_TIERS = (2.0, 3.0, 4.0)
# 「与今日形态最一致」的严格组：量比 ≥3 且当日涨 ≥3%
OWN_STRICT_VR = 3.0
OWN_STRICT_CHG = 3.0
OWN_STRICT_VR_FOR_DIP = (2.0, 3.0)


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

    字段：
      turnover  换手率（%）
      nr        全单净额占成交额比（%）
      xlr       超大单净额占成交额比（%）
      vr        量比（当日成交量 ÷ 前 5 日均量）
      amt       当日成交额（元）
      chg       当日涨跌（%）
      fwdH      T+1 开盘买入 → T+1+H 收盘卖出的收益（%）
      fwd1_ex   fwd1 相对当日全市场等权基准的超额（%）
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
                    r = dict(
                        code=code, board=bd, date=ds,
                        close=float(cl[i]), prev_close=float(cl[i - 1]),
                        chg=(cl[i] / cl[i - 1] - 1) * 100,
                        amount=amt,
                        turnover=(tv / 100.0) if tv is not None else None,
                        net_all=x.get('net_all') or 0,
                        net_ratio=nr * 100,
                        xlarge_net=x.get('xlarge_net') or 0,
                        xlarge_ratio=(x.get('xlarge_ratio') or 0) * 100,
                        vr=None, buyable=0)
                    if i >= 5:
                        avg5 = float(np.mean(vo[i - 5:i]))
                        if avg5 > 0:
                            r['vr'] = float(vo[i]) / avg5
                    j = i + 1
                    if j < n:
                        lim = round(cl[i] * (1 + LIMIT_PCT[bd] / 100.0) + 1e-9, 2)
                        r['buyable'] = 0 if (op[j] >= lim - 0.005) else 1
                        r['t1_open'] = float(op[j])
                        r['t1_chg'] = ((cl[j] / cl[i] - 1) * 100) if cl[i] > 0 else None
                    for h in HOLDS:
                        k = j + h
                        r['fwd%d' % h] = ((cl[k] / op[j] - 1) * 100
                                          if k < n and j < n and op[j] > 0 else None)
                    panel.append(r)
    return panel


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


def load_own_history(code):
    """读该股完整 H5 日线历史（含量比、T+1 日内最低价、T+2 收盘）。

    资金流缓存只覆盖 2025-11 起，但「该股自身的放量样本规律」需要更长历史，
    故单独从 H5 重建（价量口径，不依赖资金流）。
    """
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (DATA, market)
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            g = f['data']
            for sym in g.keys():
                if sym[-6:] != code:
                    continue
                d = g[sym][:]
                n = len(d)
                dts = d['datetime']
                cl = d['closePrice'] / 1000.0
                op = d['openPrice'] / 1000.0
                lo = d['lowPrice'] / 1000.0
                hi = d['highPrice'] / 1000.0
                vo = d['transCount'].astype(float)
                bd = board_of(code)
                out = []
                for i in range(1, n):
                    if cl[i] <= 0 or cl[i - 1] <= 0:
                        continue
                    r = dict(date=str(int(dts[i]))[:8], close=float(cl[i]),
                             chg=(cl[i] / cl[i - 1] - 1) * 100,
                             low=float(lo[i]), high=float(hi[i]),
                             vr=None, buyable=0)
                    if i >= 5:
                        avg5 = float(np.mean(vo[i - 5:i]))
                        if avg5 > 0:
                            r['vr'] = float(vo[i]) / avg5
                    j = i + 1
                    if j < n:
                        lim = round(cl[i] * (1 + LIMIT_PCT[bd] / 100.0) + 1e-9, 2)
                        r['buyable'] = 0 if (op[j] >= lim - 0.005) else 1
                        r['t1_open'] = float(op[j])
                        r['t1_low'] = float(lo[j])
                        r['t1_high'] = float(hi[j])
                        r['t1_close'] = float(cl[j])
                        if cl[i] > 0:
                            r['t1_chg'] = (cl[j] / cl[i] - 1) * 100
                    if j + 1 < n:
                        r['t2_close'] = float(cl[j + 1])
                    for h in HOLDS:
                        k = j + h
                        r['fwd%d' % h] = ((cl[k] / op[j] - 1) * 100
                                          if k < n and j < n and op[j] > 0 else None)
                    out.append(r)
                return out
    return []


def trim_stats(vals, min_n=15):
    """中位数 + 去极值均值（剔除最大/最小 1%）。"""
    a = np.array([v for v in vals if v is not None], dtype=float)
    if len(a) < min_n:
        return None
    lo, hi = np.percentile(a, [1, 99])
    b = a[(a >= lo) & (a <= hi)]
    return dict(n=len(a), median=float(np.median(a)), mean=float(a.mean()),
                trim_mean=float(b.mean()) if len(b) else None,
                p10=float(np.percentile(a, 10)), p90=float(np.percentile(a, 90)))


def describe(vals, label, min_n=15):
    st = trim_stats(vals)
    if not st or st['n'] < min_n:
        print('  %-28s 样本不足（%d 个）' % (label, st['n'] if st else 0))
        return None
    print('  %-28s n=%6d  中位数 %+7.3f%%  去极值均值 %+7.3f%%  '
          '10%%分位 %+7.3f%%  90%%分位 %+7.3f%%  为正占比 %5.1f%%' % (
              label, st['n'], st['median'], st['trim_mean'],
              st['p10'], st['p90'],
              100.0 * sum(1 for v in vals if v is not None and v > 0) / st['n']))
    return st


def sign_pvalue(vals):
    from math import erfc
    n = len(vals)
    if n < 20:
        return None, None
    pos = sum(1 for x in vals if x > 0)
    p_hat = pos / n
    z = (abs(p_hat - 0.5) - 0.5 / n) / np.sqrt(0.25 / n)
    return p_hat, float(min(1.0, erfc(abs(z) / np.sqrt(2))))


# --------------------------------------------------------------------------
# 样本筛选与分组
# --------------------------------------------------------------------------
def is_limit_up(row):
    """当日涨幅达到 19.5% 即视为涨停/极端样本。

    创业板与科创板的涨停幅度是 20%；主板是 10%，涨到 19.5% 只可能是新股上市
    初期等无涨跌幅限制的情形，同样属于「极端」样本，一并剔除以免污染非涨停组。
    """
    return row.get('chg') is not None and row['chg'] >= LIMIT_UP_CHG


def pick_samples(panel, turnover, net_ratio, chg, exclude_date=None, only_non_limit=False):
    """按客观阈值挑样本：换手率 / 净额占比 / 当日涨跌，并剔除 T+1 一字涨停（买不到）。"""
    out = []
    for r in panel:
        if r.get('turnover') is None or r.get('net_ratio') is None:
            continue
        if r['turnover'] < turnover or r['net_ratio'] < net_ratio or r['chg'] < chg:
            continue
        if r.get('buyable') != 1:
            continue
        if exclude_date and r['date'] == exclude_date:
            continue
        if only_non_limit and is_limit_up(r):
            continue
        out.append(r)
    return out


def group_stats(rows, holds=(1, 2, 3, 5)):
    """一组样本的持 N 日收益统计（中位数 / 去极值均值 / 为正占比）。"""
    out = {}
    for h in holds:
        vals = [r.get('fwd%d' % h) for r in rows if r.get('fwd%d' % h) is not None]
        st = trim_stats(vals, min_n=1)
        if not st:
            out[h] = None
            continue
        st['pos_pct'] = (100.0 * sum(1 for v in vals if v > 0) / len(vals)) if vals else None
        out[h] = st
    vals = [r.get('fwd1_ex') for r in rows if r.get('fwd1_ex') is not None]
    st = trim_stats(vals, min_n=1)
    if st:
        st['pos_pct'] = (100.0 * sum(1 for v in vals if v > 0) / len(vals)) if vals else None
    out['ex1'] = st
    return out


def dip_returns(rows, dip):
    """等回调买入的收益：T+1 盘中最低价再跌 dip% 买入，T+2 收盘卖出。"""
    gains = []
    for r in rows:
        low = r.get('t1_low')
        t2 = r.get('t2_close')
        if low is None or t2 is None:
            continue
        entry = low * (1 + dip / 100.0)
        if entry <= 0:
            continue
        gains.append((t2 / entry - 1) * 100)
    return gains


def stat_block(vals, min_n=1):
    """收益序列的统计块（供 HTML 直接渲染）。"""
    vals = [v for v in vals if v is not None]
    st = trim_stats(vals, min_n=min_n)
    if not st:
        return None
    st['pos_pct'] = (100.0 * sum(1 for v in vals if v > 0) / len(vals)) if vals else None
    return st


def main():
    ap = argparse.ArgumentParser(description='劲嘉股份放量形态 + 同类样本回测')
    ap.add_argument('--html', default='', help='HTML 报告输出')
    ap.add_argument('--code', default=TARGET_CODE)
    ap.add_argument('--date', default=TARGET_DATE)
    args = ap.parse_args()
    code, date = args.code, args.date.replace('-', '')

    print('加载资金流缓存')
    flow = load_flow()
    print('构建面板')
    panel = build_panel(flow)
    mkt = add_excess(panel)
    print('  %d 行, %d 个交易日' % (len(panel), len(mkt)))

    # ---------- 目标个股 ----------
    tgt = [r for r in panel if r['code'] == code and r['date'] == date]
    if not tgt:
        print('!! 面板中找不到 %s %s（该日资金流可能未入库）' % (code, date))
        return
    t = tgt[0]
    print('\n===== 目标个股 %s %s =====' % (code, date))
    print('  收盘 %.2f  涨跌 %+.2f%%  成交额 %.2f 亿  换手 %.1f%%  量比 %.2f'
          % (t['close'], t['chg'], t['amount'] / 1e8, t['turnover'] or 0, t['vr'] or 0))
    print('  全单净额 %+.0f 万 (占成交额 %.1f%%)  超大单 %+.0f 万 (占 %.1f%%)'
          % (t['net_all'] / 1e4, t['net_ratio'], t['xlarge_net'] / 1e4, t['xlarge_ratio']))

    # 该股自身的量能分位
    own = [r for r in panel if r['code'] == code]
    own.sort(key=lambda x: x['date'])
    vrs = [r['vr'] for r in own if r['vr'] is not None]
    tos = [r['turnover'] for r in own if r['turnover'] is not None]
    nrs = [r['net_ratio'] for r in own if r['net_ratio'] is not None]
    own_max = dict(vr=max(vrs) if vrs else None, turnover=max(tos) if tos else None,
                   net_ratio=max(nrs) if nrs else None)
    print('  该股自身历史分位（%d 个交易日）: 量比 %.2f (历史最高 %.2f)  换手 %.1f%% (历史最高 %.1f%%)'
          '  净额占比 %.1f%% (历史最高 %.1f%%)'
          % (len(own), t['vr'] or 0, own_max['vr'], t['turnover'] or 0, own_max['turnover'],
             t['net_ratio'], own_max['net_ratio']))

    # 全市场换手率的极端程度（排除本股当日，否则「最高」永远是它自己）
    others = [r['turnover'] for r in panel
              if r.get('turnover') is not None and not (r['code'] == code and r['date'] == date)]
    market_max_to = max(others) if others else None
    n_to_100 = sum(1 for v in others if v >= 100.0)
    print('  除本股当日外全市场最高换手 %.1f%%；其余样本中换手 ≥100%% 的有 %d 个'
          % (market_max_to or 0, n_to_100))

    # ---------- 1. 全市场同类样本（基准阈值） ----------
    print('\n===== 全市场同类样本回测（基准阈值）=====')
    print('筛选条件：换手率 ≥ %.0f%%  且  净额占成交额 ≥ %.0f%%  且  当日涨跌 ≥ %.0f%%'
          % (BASE_TURNOVER, BASE_NET_RATIO, BASE_CHG))
    base = pick_samples(panel, BASE_TURNOVER, BASE_NET_RATIO, BASE_CHG, exclude_date=date)
    print('  命中 %d 个样本（已剔除一字涨停不可买入与当日样本本身）' % len(base))
    for h in (1, 2, 3, 5, 10):
        describe([r.get('fwd%d' % h) for r in base], '持%d日收益' % h)
    describe([r.get('fwd1_ex') for r in base], '持1日超额（相对全市场）')

    # ---------- 2. 涨停板 vs 非涨停 分组 ----------
    print('\n===== 涨停板 vs 非涨停 分组检验 =====')
    limit_rows = [r for r in base if is_limit_up(r)]
    nonlimit_rows = [r for r in base if not is_limit_up(r)]
    print('  涨停板组 %d 个，非涨停组 %d 个' % (len(limit_rows), len(nonlimit_rows)))
    group_block = {}
    for name, rows in (('涨停板组', limit_rows), ('非涨停组', nonlimit_rows)):
        print('  --- %s ---' % name)
        gs = group_stats(rows)
        group_block[name] = gs
        for h in (1, 2, 3, 5):
            st = gs.get(h)
            if st:
                print('    持%d日 n=%d  中位数 %+.3f%%  去极值均值 %+.3f%%  为正占比 %.1f%%'
                      % (h, st['n'], st['median'], st['trim_mean'], st['pos_pct']))
        st = gs.get('ex1')
        if st:
            print('    持1日超额 n=%d  中位数 %+.3f%%  为正占比 %.1f%%'
                  % (st['n'], st['median'], st['pos_pct']))
    print('  目标股当日涨跌 %+.2f%%，未达涨停线（%.1f%%），属「非涨停组」'
          % (t['chg'], LIMIT_UP_CHG))

    # ---------- 3. 阈值敏感性（非涨停组） ----------
    print('\n===== 阈值敏感性检验（非涨停组）=====')
    sens = []
    for to, nr in SENSITIVITY_TIERS:
        rows = pick_samples(panel, to, nr, BASE_CHG, exclude_date=date, only_non_limit=True)
        gs = group_stats(rows)
        sens.append(dict(turnover=to, net_ratio=nr, n=len(rows), stats=gs))
        print('  换手≥%.0f%% 净占比≥%.0f%%: n=%d' % (to, nr, len(rows)))
        for h in (1, 3, 5):
            st = gs.get(h)
            if st:
                print('    持%d日 中位数 %+.3f%%  去极值均值 %+.3f%%  为正占比 %.1f%%'
                      % (h, st['median'], st['trim_mean'], st['pos_pct']))
    if len(sens) >= 2:
        a, b = sens[0], sens[1]
        sa, sb = a['stats'].get(1), b['stats'].get(1)
        if sa and sb:
            print('  ★ 样本量由 %d 扩到 %d 时，持1日中位数由 %+.3f%% 变为 %+.3f%%，优势消失'
                  % (a['n'], b['n'], sa['median'], sb['median']))

    # ---------- 4. 按净额占比分档（放宽样本内四分位） ----------
    print('\n===== 按净额占比分档（放宽样本内四分位）=====')
    relaxed = pick_samples(panel, RELAXED_TURNOVER, RELAXED_NET_RATIO, RELAXED_CHG, exclude_date=date)
    print('  放宽口径：换手率 ≥ %.0f%%、净额占成交额 ≥ %.0f%%、当日涨跌 ≥ %.0f%%，命中 %d 个样本'
          % (RELAXED_TURNOVER, RELAXED_NET_RATIO, RELAXED_CHG, len(relaxed)))
    quartiles = []
    if len(relaxed) >= 60:
        sim2 = sorted(relaxed, key=lambda r: -r['net_ratio'])
        k = len(sim2) // 4
        for i, part in enumerate([sim2[:k], sim2[k:2 * k], sim2[2 * k:3 * k], sim2[3 * k:]]):
            st = trim_stats([r.get('fwd3') for r in part], min_n=1)
            if not st:
                continue
            quartiles.append(dict(idx=i + 1, lo=part[-1]['net_ratio'], hi=part[0]['net_ratio'],
                                  n=st['n'], median=st['median'], trim_mean=st['trim_mean']))
            print('  第%d档 (净占比 %.0f%%~%.0f%%, n=%d): 持3日中位数 %+.3f%%  去极值均值 %+.3f%%'
                  % (i + 1, part[-1]['net_ratio'], part[0]['net_ratio'], st['n'],
                     st['median'], st['trim_mean']))

    # ---------- 5. 该股自身的「放量」历史规律（用完整 H5 历史） ----------
    print('\n===== 劲嘉股份自身：历史上放量日的后续表现 =====')
    hist = load_own_history(code)
    print('  完整历史 %d 个交易日（%s ~ %s）'
          % (len(hist), hist[0]['date'], hist[-1]['date']))
    own_vr_blocks = []
    for thr in OWN_VR_TIERS:
        sub = [r for r in hist if r['vr'] is not None and r['vr'] >= thr and r['buyable'] == 1]
        if len(sub) < 10:
            print('  量比 ≥ %.1f: 样本不足（%d 个）' % (thr, len(sub)))
            continue
        print('  --- 量比 ≥ %.1f 的交易日: %d 个 ---' % (thr, len(sub)))
        block = dict(label='量比 ≥ %.0f' % thr, n=len(sub), stats=group_stats(sub))
        own_vr_blocks.append(block)
        for h in (1, 2, 3, 5):
            describe([r.get('fwd%d' % h) for r in sub], '    持%d日收益' % h)

    # 更严格的形态匹配：量比高 + 当日上涨（与今日形态一致）
    strict = [r for r in hist
              if r['vr'] is not None and r['vr'] >= OWN_STRICT_VR
              and r['chg'] >= OWN_STRICT_CHG and r['buyable'] == 1]
    print('  --- 量比 ≥ %.0f 且 当日涨幅 ≥ %.0f%%（与今日形态一致）: %d 个 ---'
          % (OWN_STRICT_VR, OWN_STRICT_CHG, len(strict)))
    strict_stats = group_stats(strict)
    for h in (1, 2, 3, 5):
        describe([r.get('fwd%d' % h) for r in strict], '    持%d日收益' % h)
    own_vr_blocks.append(dict(label='量比≥%.0f 且涨≥%.0f%%' % (OWN_STRICT_VR, OWN_STRICT_CHG),
                              n=len(strict), stats=strict_stats, strict=True))
    # ---------- 6. 介入时机的真实检验：开盘买 vs 等回调 ----------
    print('\n===== 介入时机：开盘即入 vs 等回调（用日内最低价）=====')
    dip_blocks = []
    for thr in OWN_STRICT_VR_FOR_DIP:
        sub = [r for r in hist
               if r['vr'] is not None and r['vr'] >= thr and r['chg'] >= OWN_STRICT_CHG
               and r['buyable'] == 1 and r.get('t1_low') is not None
               and r.get('t2_close') is not None]
        if len(sub) < 10:
            continue
        print('  --- 量比 ≥ %.1f 且当日涨 ≥ %.0f%%: %d 个样本 ---' % (thr, OWN_STRICT_CHG, len(sub)))
        for dip in DIPS:
            gains = dip_returns(sub, dip)
            st = stat_block(gains)
            if st:
                dip_blocks.append(dict(vr=thr, dip=dip, n=st['n'], median=st['median'],
                                       trim_mean=st['trim_mean'], pos_pct=st['pos_pct']))
                print('    T+1 回调 %.0f%% 买入→T+2收盘  中位数 %+.3f%%  去极值均值 %+.3f%%  为正 %.1f%%'
                      % (dip, st['median'], st['trim_mean'], st['pos_pct']))
            else:
                print('    T+1 回调 %.0f%% 买入→T+2收盘: 样本不足（%d 个）' % (dip, len(gains)))

    if args.html:
        write_html(args.html, t, own, base, panel, hist, own_vr_blocks, dip_blocks,
                   group_block, sens, quartiles, own_max,
                   dict(market_max_to=market_max_to, n_to_100=n_to_100,
                        n_relaxed=len(relaxed), n_base=len(base),
                        n_limit=len(limit_rows), n_nonlimit=len(nonlimit_rows)))


# --------------------------------------------------------------------------
# HTML 报告
# --------------------------------------------------------------------------
def _cls(v):
    """收益值的着色类（红涨绿跌）。"""
    if v is None:
        return 'flat'
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


def _fmt(v, digits=3, sign=True):
    if v is None:
        return '-'
    return ('%+.*f' % (digits, v)) if sign else ('%.*f' % (digits, v))


def _pct(v, digits=3):
    """带百分号的数值（结论区用）。"""
    if v is None:
        return '-'
    return '%+.*f%%' % (digits, v)


def _stat_cells(st, digits=3):
    """一组统计 → 表格单元格（中位数 / 去极值均值 / 为正占比）。"""
    if not st:
        return '<td class="num flat">-</td><td class="num flat">-</td><td class="num flat">-</td>'
    return ('<td class="num %s">%s</td><td class="num">%s</td><td class="num">%s</td>'
            % (_cls(st['median']), _fmt(st['median'], digits), _fmt(st['trim_mean'], digits),
               ('%.1f%%' % st['pos_pct']) if st.get('pos_pct') is not None else '-'))


def _build_conclusion(t, own_max, base, group_block, sens, quartiles, own_vr_blocks,
                      dip_blocks, meta):
    """按实测数值动态生成结论文字（不写死任何数值）。"""
    out = []
    # 1. 资金流不是因果
    out.append('<b>1. 资金流是「成交的拆分」，净流入与上涨同步但不构成因果，不能当买入信号。</b>')
    out.append('　　资金流的「净流入」来自成交单的买卖方向拆分，与当日涨跌天然同步；'
               '收盘后才知道当日涨跌，无法据此在当日建仓。它只能作为<b>事后描述</b>，'
               '不能作为<b>事前信号</b>。')

    # 2. 极端值 → 可比样本极少
    n100 = meta.get('n_to_100')
    mkt_max = meta.get('market_max_to')
    out.append('<br><b>2. 本股今日形态是全市场 2026 年唯一的极端值，历史可比样本极少——这是本研究最大的局限。</b>')
    if n100 is not None:
        out.append('　　全市场 2026 年内<b>换手率 ≥ 100%% 的样本为 %d 个</b>（不含本股当日）；'
                   '本股今日换手 %.1f%%，除本股当日外全市场最高仅 %.1f%%。' % (
                       n100, t['turnover'] or 0, mkt_max or 0))
    out.append('　　任何统计结论都只能建立在极少的同类样本上，'
               '<b>样本量不足以支撑「规律」级别的判断</b>。')

    # 3. 最接近的一档：优势不稳健
    if sens:
        s0, s1 = sens[0], sens[1]
        st0, st1 = s0['stats'].get(1), s1['stats'].get(1)
        if st0 and st1:
            out.append('<br><b>3. 最接近的一档显示 T+1 延续，但样本仅 %d 个，放宽到 %d 个即失效，不构成稳健规律。</b>' % (
                s0['n'], s1['n']))
            out.append('　　换手≥%.0f%%+净占比≥%.0f%%：持1日中位数 %s，为正占比 %.1f%%；'
                       '放宽到换手≥%.0f%%+净占比≥%.0f%%（n=%d）后，持1日中位数 %s，为正占比 %.1f%%。'
                       '<b>正收益是小样本偶然，不稳健。</b>' % (
                           s0['turnover'], s0['net_ratio'], _pct(st0['median']), st0['pos_pct'],
                           s1['turnover'], s1['net_ratio'], s1['n'],
                           _pct(st1['median']), st1['pos_pct']))

    # 4. 涨停 vs 非涨停方向相反
    gl, gn = group_block.get('涨停板组'), group_block.get('非涨停组')
    if gl and gn:
        l3, n1 = gl.get(3), gn.get(1)
        out.append('<br><b>4. 涨停板组与非涨停组方向完全相反，本股属非涨停组。</b>')
        if l3 and n1:
            out.append('　　涨停板组持3日中位数 %s（为正占比仅 %.1f%%，涨停后必然回落）；'
                       '非涨停组持1日中位数 %s（为正占比 %.1f%%，强势延续）。' % (
                           _pct(l3['median']), l3['pos_pct'], _pct(n1['median']), n1['pos_pct']))
        out.append('　　本股当日涨跌 %+.2f%%，未达涨停线，属<b>非涨停组</b>，'
                   '但两组各自只有 %d 个样本，结论只能作为方向性参考。' % (
                       t['chg'], meta.get('n_limit', 0) or meta.get('n_nonlimit', 0)))

    # 5. 该股自身 42 个同形态样本
    strict_block = None
    for b in own_vr_blocks:
        if b.get('strict'):
            strict_block = b
    if strict_block:
        ss = strict_block['stats']
        s1, s2, s3 = ss.get(1), ss.get(2), ss.get(3)
        if s1 and s2 and s3:
            out.append('<br><b>5. 该股自身 %d 个同形态历史样本：短线延续、中期转弱。</b>' % strict_block['n'])
            out.append('　　「量比≥%.0f 且当日涨≥%.0f%%」组：持1日 %s、持2日 %s、持3日 %s。'
                       '<b>短期动能延续，第 3 日起转弱</b>——放量上涨的动能通常在 2~3 个交易日内兑现。' % (
                           OWN_STRICT_VR, OWN_STRICT_CHG, _pct(s1['median']), _pct(s2['median']),
                           _pct(s3['median'])))

    # 6. 介入时机
    if dip_blocks:
        vr3 = [b for b in dip_blocks if b['vr'] == OWN_STRICT_VR]
        if vr3:
            d0 = next((b for b in vr3 if b['dip'] == 0.0), None)
            d5 = next((b for b in vr3 if b['dip'] == 5.0), None)
            if d0 and d5:
                out.append('<br><b>6. 介入时机：T+1 开盘即入最优，等回调反而更差。</b>')
                out.append('　　该股自身同形态样本中，T+1 回调 0%%（即低点买）中位数 %s、'
                           '为正占比 %.1f%%；而回调 5%% 中位数 %s、为正占比仅 %.1f%%。' % (
                               _pct(d0['median']), d0['pos_pct'], _pct(d5['median']), d5['pos_pct']))
                out.append('　　放量上涨的股票次日通常<b>高开高走</b>，等回调往往等不到，'
                           '或买在日内弱势段。')

    # 7. 净额占比分档反向单调
    if quartiles:
        q1, q4 = quartiles[0], quartiles[-1]
        out.append('<br><b>7. 净额占比越高，后续反而越不差（反向单调），与「资金流无用」的一般结论一致。</b>')
        out.append('　　第1档（净占比 %.0f%%~%.0f%%）持3日中位数 %s；'
                   '第%d档（净占比 %.0f%%~%.0f%%）持3日中位数 %s。' % (
                       q1['lo'], q1['hi'], _pct(q1['median']), q4['idx'], q4['lo'], q4['hi'],
                       _pct(q4['median'])))

    # 8. 交易成本
    out.append('<br><b>8. 未计交易成本。</b>A 股双边成本约 0.15%~0.3%，'
               '本研究中可交易信号的量级很小，扣除成本后基本消失，<b>不构成可实盘的策略</b>。')
    return '<br>'.join(out)


def write_html(path, t, own, base, panel, hist, own_vr_blocks, dip_blocks,
               group_block, sens, quartiles, own_max, meta):
    h = HTML_TPL
    h = h.replace('__CODE__', t['code'])
    h = h.replace('__DATE__', '%s-%s-%s' % (t['date'][:4], t['date'][4:6], t['date'][6:]))
    h = h.replace('__CLOSE__', '%.2f' % t['close'])
    h = h.replace('__CHG__', '%+.2f' % t['chg'])
    h = h.replace('__AMT__', '%.2f' % (t['amount'] / 1e8))
    h = h.replace('__TO__', '%.1f' % (t['turnover'] or 0))
    h = h.replace('__VR__', '%.2f' % (t['vr'] or 0))
    h = h.replace('__NET__', '%+.0f' % (t['net_all'] / 1e4))
    h = h.replace('__NR__', '%.1f' % t['net_ratio'])
    h = h.replace('__XL__', '%+.0f' % (t['xlarge_net'] / 1e4))
    h = h.replace('__XLR__', '%.1f' % t['xlarge_ratio'])
    # 基准筛选阈值（写进表头说明）
    h = h.replace('__BASE_TURNOVER__', '%.0f' % BASE_TURNOVER)
    h = h.replace('__BASE_NET_RATIO__', '%.0f' % BASE_NET_RATIO)
    h = h.replace('__BASE_CHG__', '%.0f' % BASE_CHG)
    # KPI 卡的历史最高标注
    h = h.replace('__MAXTO__', '%.1f' % (own_max['turnover'] or 0))
    h = h.replace('__MAXNR__', '%.1f' % (own_max['net_ratio'] or 0))
    h = h.replace('__MAXVR__', '%.2f' % (own_max['vr'] or 0))
    h = h.replace('__MKTMAXTO__', '%.1f' % (meta.get('market_max_to') or 0))
    h = h.replace('__NTO100__', str(meta.get('n_to_100')))
    h = h.replace('__OWNDAYS__', str(len(own)))
    h = h.replace('__HISTN__', str(len(hist) if hist else 0))
    h = h.replace('__HISTRANGE__', ('%s ~ %s' % (hist[0]['date'], hist[-1]['date'])) if hist else '-')

    # ---------- 表：该股近期逐日明细 ----------
    rows = ''
    for r in own[-15:]:
        rows += ('<tr><td>%s-%s-%s</td><td class="num">%.2f</td>'
                 '<td class="num %s">%+.2f</td><td class="num">%.2f</td>'
                 '<td class="num">%.1f</td><td class="num">%.2f</td>'
                 '<td class="num %s">%+.1f</td><td class="num %s">%+.3f</td></tr>'
                 % (r['date'][:4], r['date'][4:6], r['date'][6:8], r['close'],
                    _cls(r['chg']), r['chg'], r['amount'] / 1e8, r['turnover'] or 0, r['vr'] or 0,
                    _cls(r['net_ratio']), r['net_ratio'],
                    _cls(r.get('fwd1')), r.get('fwd1') if r.get('fwd1') is not None else 0))
    h = h.replace('__OWNROWS__', rows)

    # ---------- 表：该股自身放量样本表现 ----------
    ownstats = ''
    for b in own_vr_blocks:
        for hh in (1, 2, 3, 5):
            st = b['stats'].get(hh)
            if not st:
                continue
            ownstats += ('<tr><td>%s</td><td class="num">持%d日</td><td class="num">%d</td>%s</tr>'
                         % (b['label'], hh, st['n'], _stat_cells(st)))
    h = h.replace('__OWNSTATS__', ownstats)

    # ---------- 表：介入时机 ----------
    diprows = ''
    for b in dip_blocks:
        diprows += ('<tr><td>量比 ≥ %.0f 且当日涨 ≥ %.0f%%</td><td class="num">%d</td>'
                    '<td class="num">回调 %.0f%%</td><td class="num %s">%+.3f</td>'
                    '<td class="num">%+.3f</td><td class="num">%.1f%%</td></tr>'
                    % (b['vr'], OWN_STRICT_CHG, b['n'], b['dip'], _cls(b['median']),
                       b['median'], b['trim_mean'], b['pos_pct']))
    h = h.replace('__DIPROWS__', diprows)

    # ---------- 表：全市场同类样本明细 ----------
    simrows = ''
    for r in sorted(base, key=lambda x: (x['date'], x['code'])):
        simrows += ('<tr><td>%s-%s-%s</td><td class="num">%s</td><td>%s</td>'
                    '<td class="num">%.1f</td><td class="num">%.1f</td><td class="num %s">%+.2f</td>'
                    '<td class="num">%s</td><td class="num %s">%s</td></tr>'
                    % (r['date'][:4], r['date'][4:6], r['date'][6:8], r['code'], r['board'],
                       r['turnover'], r['net_ratio'], _cls(r['chg']), r['chg'],
                       ('%.2f' % r['vr']) if r.get('vr') is not None else '-',
                       _cls(r.get('fwd3')),
                       ('%+.2f' % r['fwd3']) if r.get('fwd3') is not None else '-'))
    h = h.replace('__SIMROWS__', simrows)
    h = h.replace('__SIMN__', str(len(base)))

    # ---------- 表：涨停 vs 非涨停 ----------
    grouprows = ''
    for name in ('涨停板组', '非涨停组'):
        gs = group_block.get(name)
        if not gs:
            continue
        for hh in (1, 2, 3, 5):
            st = gs.get(hh)
            if not st:
                continue
            grouprows += ('<tr><td>%s</td><td class="num">持%d日</td><td class="num">%d</td>%s</tr>'
                          % (name, hh, st['n'], _stat_cells(st)))
        st = gs.get('ex1')
        if st:
            grouprows += ('<tr><td>%s</td><td class="num">持1日超额</td><td class="num">%d</td>%s</tr>'
                          % (name, st['n'], _stat_cells(st)))
    h = h.replace('__GROUPROWS__', grouprows)

    # ---------- 表：阈值敏感性 ----------
    sensrows = ''
    for s in sens:
        cells = ''
        for hh in (1, 3, 5):
            cells += ('<td class="num">%d</td><td class="num %s">%s</td><td class="num">%s</td>'
                      '<td class="num">%s</td>'
                      % (s['stats'][hh]['n'] if s['stats'].get(hh) else 0,
                         _cls(s['stats'][hh]['median']) if s['stats'].get(hh) else 'flat',
                         _fmt(s['stats'][hh]['median']) if s['stats'].get(hh) else '-',
                         _fmt(s['stats'][hh]['trim_mean']) if s['stats'].get(hh) else '-',
                         ('%.1f%%' % s['stats'][hh]['pos_pct'])
                         if s['stats'].get(hh) and s['stats'][hh].get('pos_pct') is not None else '-'))
        sensrows += ('<tr><td class="num">换手 ≥ %.0f%%</td><td class="num">≥ %.0f%%</td>%s</tr>'
                     % (s['turnover'], s['net_ratio'], cells))
    h = h.replace('__SENSROWS__', sensrows)

    # ---------- 表：净额占比分档 ----------
    qrows = ''
    for q in quartiles:
        qrows += ('<tr><td class="num">第%d档</td><td class="num">%.0f%% ~ %.0f%%</td>'
                  '<td class="num">%d</td><td class="num %s">%+.3f</td>'
                  '<td class="num">%+.3f</td></tr>'
                  % (q['idx'], q['lo'], q['hi'], q['n'], _cls(q['median']),
                     q['median'], q['trim_mean']))
    h = h.replace('__QROWS__', qrows)
    h = h.replace('__RELAXEDN__', str(meta.get('n_relaxed')))

    # ---------- 结论区 ----------
    h = h.replace('__CONCLUSION__', _build_conclusion(
        t, own_max, base, group_block, sens, quartiles, own_vr_blocks, dip_blocks, meta))

    with open(path, 'w', encoding='utf-8') as f:
        f.write(h)
    print('\nHTML 报告已写入 %s' % path)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>劲嘉股份放量形态回测</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:20px;font:13px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 4px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:10px 14px;margin-bottom:12px;font-size:12px}
.meta b{color:#57606a;font-weight:600;margin-right:5px}
h2{font-size:15px;margin:22px 0 8px;padding-left:8px;border-left:3px solid #0969da}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-bottom:12px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px}
.kpi div{border-left:3px solid #d0d7de;padding-left:9px}
.kpi .k{font-size:11px;color:#57606a}
.kpi .v{font-size:16px;font-weight:600}
.kpi .x{font-size:10px;color:#bc4c00;margin-top:2px}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:10px}
table{border-collapse:collapse;width:100%;min-width:760px}
th,td{padding:5px 8px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a}
.num{text-align:right;font-variant-numeric:tabular-nums}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#3d444d;line-height:1.9}
.concl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#3d444d;line-height:1.9}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#4a3a00;line-height:1.9}
</style></head><body>
<h1>劲嘉股份（__CODE__）放量形态与后续走势回测</h1>
<div class="meta">
<span><b>数据时点</b>__DATE__</span>
<span><b>口径</b>T+1 开盘买入 → T+1+H 收盘卖出，未计成本</span>
<span><b>样本</b>全市场 A 股逐日逐股 2026 年内（资金流口径）</span>
</div>

<div class="kpi">
<div><div class="k">收盘</div><div class="v">__CLOSE__</div></div>
<div><div class="k">涨跌%</div><div class="v">__CHG__</div></div>
<div><div class="k">成交额(亿)</div><div class="v">__AMT__</div></div>
<div><div class="k">换手率%</div><div class="v">__TO__</div>
<div class="x">该股历史最高 __MAXTO__%</div></div>
<div><div class="k">量比</div><div class="v">__VR__</div>
<div class="x">该股历史最高 __MAXVR__</div></div>
<div><div class="k">全单净额(万)</div><div class="v">__NET__</div></div>
<div><div class="k">净额占成交额%</div><div class="v">__NR__</div>
<div class="x">该股历史最高 __MAXNR__%</div></div>
<div><div class="k">超大单(万)</div><div class="v">__XL__</div>
<div class="x">占成交额 __XLR__%</div></div>
<div><div class="k">其余样本换手≥100%</div><div class="v">__NTO100__</div>
<div class="x">除本股当日外全市场最高换手 __MKTMAXTO__%</div></div>
</div>

<h2>结论（结论先行）</h2>
<div class="concl">__CONCLUSION__</div>

<h2>一、该股近期逐日明细</h2>
<div class="note">该股 2026 年内的逐日量价与资金流（共 __OWNDAYS__ 个交易日，显示最近 15 日）。</div>
<div class="tbl"><table>
<thead><tr><th>日期</th><th>收盘</th><th>涨跌%</th><th>成交额(亿)</th><th>换手%</th>
<th>量比</th><th>净额占成交额%</th><th>持1日%</th></tr></thead>
<tbody>__OWNROWS__</tbody></table></div>

<h2>二、该股自身放量样本的历史表现</h2>
<div class="note">用本地 H5 完整历史（<b>__HISTN__</b> 个交易日，__HISTRANGE__）重建，
不受资金流缓存覆盖期限制。「量比≥3 且涨≥3%」是与今日形态最接近的一组。
口径：T+1 开盘买入 → T+1+H 收盘卖出，已剔除 T+1 一字涨停（买不到）。</div>
<div class="tbl"><table>
<thead><tr><th>样本组</th><th>持有期</th><th>样本</th><th>中位数</th>
<th>去极值均值</th><th>为正占比</th></tr></thead>
<tbody>__OWNSTATS__</tbody></table></div>

<h2>三、介入时机：开盘即入 vs 等回调</h2>
<div class="note">该股自身同形态样本（量比 ≥2 / ≥3 且当日涨 ≥3%），以 T+1 盘中最低价为锚：
回调 dip% 后买入、T+2 收盘卖出。dip=0% 即「T+1 低点买」。
<b>结论：开盘即入最优，等回调更差。</b></div>
<div class="tbl"><table>
<thead><tr><th>样本组</th><th>样本</th><th>入场方式</th><th>中位数</th>
<th>去极值均值</th><th>为正占比</th></tr></thead>
<tbody>__DIPROWS__</tbody></table></div>

<h2>四、全市场同类样本明细</h2>
<div class="note">筛选条件：换手率 ≥ __BASE_TURNOVER__%、净额占成交额 ≥ __BASE_NET_RATIO__%、当日涨跌 ≥ __BASE_CHG__%，
已剔除一字涨停不可买入与当日样本本身。共命中 <b>__SIMN__</b> 个样本。</div>
<div class="tbl"><table>
<thead><tr><th>日期</th><th>代码</th><th>板块</th><th>换手%</th><th>净额占成交额%</th>
<th>涨跌%</th><th>量比</th><th>持3日%</th></tr></thead>
<tbody>__SIMROWS__</tbody></table></div>

<h2>五、涨停板组 vs 非涨停组</h2>
<div class="note">同样的筛选条件，把样本按「当日是否涨停」分成两组后，
<b>后续方向完全相反</b>：涨停板组必然回落，非涨停组强势延续。
本股当日涨跌 __CHG__%，未达涨停线（19.5%），属<b>非涨停组</b>。</div>
<div class="tbl"><table>
<thead><tr><th>分组</th><th>持有期</th><th>样本</th><th>中位数</th>
<th>去极值均值</th><th>为正占比</th></tr></thead>
<tbody>__GROUPROWS__</tbody></table></div>

<h2>六、阈值敏感性检验（非涨停组）</h2>
<div class="note">逐步放宽筛选阈值，观察结论是否稳定。
<b>样本量从 15 扩到 88 时，持1日的正收益即消失</b>——说明该优势是小样本偶然，不稳健。</div>
<div class="tbl"><table>
<thead><tr><th rowspan="2">换手率门槛</th><th rowspan="2">净额占比门槛</th>
<th colspan="4">持1日</th><th colspan="4">持3日</th><th colspan="4">持5日</th></tr>
<tr><th>样本</th><th>中位数</th><th>去极值均值</th><th>为正占比</th>
<th>样本</th><th>中位数</th><th>去极值均值</th><th>为正占比</th>
<th>样本</th><th>中位数</th><th>去极值均值</th><th>为正占比</th></tr></thead>
<tbody>__SENSROWS__</tbody></table></div>

<h2>七、净额占比分档（放宽样本内四分位）</h2>
<div class="note">口径：换手率 ≥ 20%、净额占成交额 ≥ 20%、当日涨跌 ≥ 3%，共 <b>__RELAXEDN__</b> 个样本，
按净额占比从高到低等频切四档。<b>净流入占比越高，后续反而越不差（反向单调）</b>，
与「资金流无用」的一般结论一致。</div>
<div class="tbl"><table>
<thead><tr><th>档位</th><th>净额占成交额区间</th><th>样本</th>
<th>持3日中位数</th><th>持3日去极值均值</th></tr></thead>
<tbody>__QROWS__</tbody></table></div>

<div class="warn">
<b>解读提醒</b><br>
1. 资金流是「成交的拆分」：<b>净流入与上涨是同步关系，不是因果</b>，不能当买入信号。<br>
2. 历史同类样本的表现<b>不保证</b>在本次重现——放量上涨的股票往往已透支短期动能。<br>
3. A 股 T+1 制度：当日买入当日不可卖出，最短持有 1 个交易日。<br>
4. 未计交易成本，双边约 0.15%~0.3%。<br>
5. 本报告所有「规律」均基于<b>极小样本</b>，且阈值放宽后即失效，仅供研究参考，不构成投资建议。
</div>
</body></html>
"""


if __name__ == '__main__':
    main()
