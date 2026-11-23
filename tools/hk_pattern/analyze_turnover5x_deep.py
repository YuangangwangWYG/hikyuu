# -*- coding: utf-8 -*-
"""换手 5 倍突增信号的深度分析：基准对比、退出指标 × 介入时点、正向子集筛选。"""
import json
from collections import defaultdict

import numpy as np

SRC = '/tmp/hk_2026.json'
EV = '/Users/whyszsy/hikyuu/tools/hk_pattern/_turnover5x_events.json'
ENTRY_OFFSETS = [1, 2, 3, 4, 5]
HOLD_DAYS = list(range(1, 13))
ENTRY_LABEL = {1: '信号次日', 2: '信号后第2日', 3: '信号后第3日',
               4: '信号后第4日', 5: '信号后第5日'}


def agg(vals):
    v = np.array([x for x in vals if x is not None], dtype=float)
    if len(v) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(v), avg=v.mean(), med=float(np.median(v)),
                win=float((v > 0).mean() * 100))


def market_benchmark():
    """全市场等权基准：信号次日买入，持有 H 日的平均收益"""
    data = json.load(open(SRC))
    day_close = {}
    for rec in data.values():
        bars = rec['bars']
        for k, b in enumerate(bars):
            day_close.setdefault(b['date'], {})[rec['code']] = (b['open'], b['close'])
    dates = sorted(day_close.keys())
    print('基准计算中...', len(dates), '个交易日')
    out = {}
    for hold in HOLD_DAYS:
        rets = []
        for k in range(1, len(dates) - hold):
            d0, d1 = dates[k], dates[k + hold]
            a = day_close.get(d0, {})
            b = day_close.get(d1, {})
            for code, (o, c0) in a.items():
                if code in b:
                    rets.append(b[code][1] / c0 - 1)
        r = np.array(rets) * 100
        out[hold] = dict(n=len(r), avg=r.mean(), win=(r > 0).mean() * 100)
    return out


def main():
    ev = json.load(open(EV))
    print('事件数', len(ev))

    bench = market_benchmark()

    # 1) 基准
    print('\n=== 全市场等权基准（任意日买入，持有 H 日）===')
    for hold in HOLD_DAYS:
        b = bench[hold]
        print('  持有%2d日  n=%-9d 均值%+6.2f%%  胜率%5.1f%%' % (hold, b['n'], b['avg'], b['win']))

    # 2) 收盘价买入 vs 开盘价买入的矩阵对比
    print('\n=== 信号后各时点买入 × 持有期：收盘买入口径 vs 开盘买入口径（均值%）===')
    print('%-10s %-22s %-22s' % ('持有', '收盘买入', '开盘买入'))
    for hold in HOLD_DAYS:
        line = '%-10s' % ('%d日' % hold)
        for pre in ('e', 'eo'):
            vals = []
            for off in ENTRY_OFFSETS:
                a = agg([r.get('%s%d_h%d' % (pre, off, hold)) for r in ev])
                vals.append('%s:%+.2f/%.0f%%' % (ENTRY_LABEL[off][-2:] if pre == 'e' else ENTRY_LABEL[off][-2:],
                                                 a['avg'], a['win']))
            line += '%-22s' % ' '.join(vals[:3]) if pre == 'e' else ''
        print(line)

    print('\n--- 开盘买入口径明细 ---')
    print('%-10s' % '持有', ''.join('%16s' % ENTRY_LABEL[o] for o in ENTRY_OFFSETS))
    for hold in HOLD_DAYS:
        line = '%-10s' % ('%d日' % hold)
        for off in ENTRY_OFFSETS:
            a = agg([r.get('eo%d_h%d' % (off, hold)) for r in ev])
            line += '%16s' % ('%+.2f / %.0f%%' % (a['avg'], a['win']))
        print(line)

    # 3) 与基准对比（信号次日收盘买入）
    print('\n=== 信号次日买入 vs 基准（超额收益）===')
    for hold in HOLD_DAYS:
        a = agg([r.get('e1_h%d' % hold) for r in ev])
        b = bench[hold]
        print('  持有%2d日  信号组 均值%+6.2f%% 胜率%5.1f%%  |  基准 均值%+6.2f%% 胜率%5.1f%%  |  超额%+6.2f%% 胜率差%+5.1fpp'
              % (hold, a['avg'], a['win'], b['avg'], b['win'], a['avg'] - b['avg'], a['win'] - b['win']))

    # 4) 正向子集搜索：多条件组合
    print('\n=== 正向子集搜索（信号次日买入，持有 1~3 日）===')
    day_mkt = {}
    for r in ev:
        day_mkt.setdefault(r['signal_date'], []).append(r['signal_chg'])
    mkt = {d: float(np.mean(v)) for d, v in day_mkt.items()}
    for r in ev:
        r['mkt'] = mkt[r['signal_date']]

    conds = {
        '倍数5~8': lambda r: 5 <= r['vol_ratio'] < 8,
        '倍数8~15': lambda r: 8 <= r['vol_ratio'] < 15,
        '倍数>=15': lambda r: r['vol_ratio'] >= 15,
        '信号日跌': lambda r: r['signal_chg'] < 0,
        '信号日涨>5': lambda r: r['signal_chg'] > 5,
        '信号日涨停': lambda r: r['signal_chg'] >= 9.5,
        '振幅<8%': lambda r: r['signal_amp'] < 8,
        '振幅>12%': lambda r: r['signal_amp'] > 12,
        '大盘跌': lambda r: r['mkt'] < 0,
        '大盘涨': lambda r: r['mkt'] > 0,
        '信号日量能放大<8x': lambda r: r['vol_ratio'] < 8,
    }
    print('%-20s %-6s %-9s %-9s %-8s' % ('条件', 'n', '均值%', '中位%', '胜率%'))
    for name, fn in conds.items():
        sub = [r for r in ev if fn(r)]
        if len(sub) < 50:
            continue
        a = agg([r.get('e1_h2') for r in sub])
        if a['avg'] is None:
            continue
        print('%-20s %-6d %+9.2f %+9.2f %8.1f' % (name, a['n'], a['avg'], a['med'], a['win']))

    # 5) 退出指标在不同介入时点的表现（用 exit_rules 在 offset=1 上算过，这里补算 offset=5）
    print('\n=== 退出规则 × 介入时点（10 日窗口，均值%）===')
    # 重新算：基于原始 bars 计算各 offset 的退出规则
    data = json.load(open(SRC))
    bars_map = {code: rec['bars'] for code, rec in data.items()}
    exit_names = {'fixed': '固定持有10日', 'tp8': '止盈+8%', 'sl5': '止损-5%',
                  'trail5': '移动止盈(回撤5%)', 'ma5': '跌破5日均线',
                  'volshrink': '量能萎缩', 'tp_sl': '止盈8/止损5组合'}
    res = {}
    for off in ENTRY_OFFSETS:
        acc = defaultdict(list)
        for r in ev:
            bars = bars_map.get(r['code'])
            if not bars:
                continue
            dd = {b['date']: k for k, b in enumerate(bars)}
            i = dd.get(r['signal_date'])
            if i is None:
                continue
            j = i + off
            n = len(bars)
            if j + 1 >= n:
                continue
            c = np.array([b['close'] for b in bars])
            h = np.array([b['high'] for b in bars])
            lo = np.array([b['low'] for b in bars])
            v = np.array([b['volume'] for b in bars])
            entry = c[j]
            end = min(j + 10, n - 1)
            acc['fixed'].append((c[end] / entry - 1) * 100)
            tp = sl = trail = ma = vs = comb = None
            peak = entry
            for k in range(j + 1, end + 1):
                if tp is None and c[k] / entry - 1 >= 0.08:
                    tp = k
                if sl is None and c[k] / entry - 1 <= -0.05:
                    sl = k
                peak = max(peak, h[k])
                if trail is None and c[k] / peak - 1 <= -0.05:
                    trail = k
                if ma is None and k >= 4 and c[k] < c[k - 4:k + 1].mean():
                    ma = k
                if vs is None and k >= 4 and v[k] < v[k - 4:k + 1].mean() * 0.6:
                    vs = k
                if comb is None and (c[k] / entry - 1 >= 0.08 or c[k] / entry - 1 <= -0.05):
                    comb = k
            for key, kk in (('tp8', tp), ('sl5', sl), ('trail5', trail), ('ma5', ma),
                            ('volshrink', vs), ('tp_sl', comb)):
                acc[key].append((c[kk] / entry - 1) * 100 if kk is not None else (c[end] / entry - 1) * 100)
        res[off] = {k: agg(v) for k, v in acc.items()}
    print('%-16s' % '规则', ''.join('%14s' % ENTRY_LABEL[o] for o in ENTRY_OFFSETS))
    for key in exit_names:
        line = '%-16s' % exit_names[key]
        for off in ENTRY_OFFSETS:
            a = res[off][key]
            line += '%14s' % ('%+.2f/%.0f%%' % (a['avg'], a['win']))
        print(line)

    # 6) 移动止盈 + 早入场的组合：信号次日买入，移动止盈回撤 3%/5%/8%
    print('\n=== 移动止盈参数敏感性（信号次日买入）===')
    for thr in (0.03, 0.05, 0.08, 0.10):
        acc = []
        for r in ev:
            bars = bars_map.get(r['code'])
            if not bars:
                continue
            dd = {b['date']: k for k, b in enumerate(bars)}
            i = dd.get(r['signal_date'])
            if i is None:
                continue
            j = i + 1
            n = len(bars)
            if j + 1 >= n:
                continue
            c = np.array([b['close'] for b in bars])
            h = np.array([b['high'] for b in bars])
            entry = c[j]
            end = min(j + 10, n - 1)
            peak = entry
            exit_k = None
            for k in range(j + 1, end + 1):
                peak = max(peak, h[k])
                if c[k] / peak - 1 <= -thr:
                    exit_k = k
                    break
            acc.append((c[exit_k] / entry - 1) * 100 if exit_k is not None else (c[end] / entry - 1) * 100)
        a = agg(acc)
        print('  回撤阈值%4.0f%%  n=%-5d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
              % (thr * 100, a['n'], a['avg'], a['med'], a['win']))

    # 7) 最优持有期扫描（用移动止盈）
    print('\n=== 移动止盈(5%) × 持有窗口长度 ===')
    for hold_max in (3, 5, 8, 10, 12):
        acc = []
        for r in ev:
            bars = bars_map.get(r['code'])
            if not bars:
                continue
            dd = {b['date']: k for k, b in enumerate(bars)}
            i = dd.get(r['signal_date'])
            if i is None:
                continue
            j = i + 1
            n = len(bars)
            if j + 1 >= n:
                continue
            c = np.array([b['close'] for b in bars])
            h = np.array([b['high'] for b in bars])
            entry = c[j]
            end = min(j + hold_max, n - 1)
            peak = entry
            exit_k = None
            for k in range(j + 1, end + 1):
                peak = max(peak, h[k])
                if c[k] / peak - 1 <= -0.05:
                    exit_k = k
                    break
            acc.append((c[exit_k] / entry - 1) * 100 if exit_k is not None else (c[end] / entry - 1) * 100)
        a = agg(acc)
        print('  窗口%2d日  n=%-5d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
              % (hold_max, a['n'], a['avg'], a['med'], a['win']))

    json.dump({str(k): {kk: (vv if not isinstance(vv, dict) else vv) for kk, vv in v.items()}
               for k, v in res.items()},
              open('/Users/whyszsy/hikyuu/tools/hk_pattern/_exit_by_offset.json', 'w'))
    json.dump({str(k): v for k, v in bench.items()},
              open('/Users/whyszsy/hikyuu/tools/hk_pattern/_benchmark.json', 'w'))


if __name__ == '__main__':
    main()
