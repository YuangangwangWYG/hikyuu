# -*- coding: utf-8 -*-
"""在严格可执行口径下做因子搜索。

约束：
  - 信号：当日换手率 ≥ 前一日 5 倍（收盘后才知道）
  - 买入：次日开盘（最早可执行）
  - 卖出：买入日 +1 以后（A股 T+1），持有 H 日的收盘
  - 目标：找出真实有效的过滤条件
"""
import json
from collections import defaultdict

import numpy as np

SRC = '/tmp/hk_2026.json'
FULL = '/Users/whyszsy/hikyuu/tools/hk_pattern/_gap_full_history.json'
OUT = '/Users/whyszsy/hikyuu'


def agg(vals):
    v = np.array([x for x in vals if x is not None], dtype=float)
    if len(v) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(v), avg=v.mean(), med=float(np.median(v)),
                win=float((v > 0).mean() * 100))


def build():
    data = json.load(open(SRC))
    ev = []
    for code, rec in data.items():
        bars = rec['bars']
        if len(bars) < 40:
            continue
        name = rec.get('name', '')
        if 'ST' in name or '退' in name:
            continue
        o = np.array([b['open'] for b in bars])
        c = np.array([b['close'] for b in bars])
        h = np.array([b['high'] for b in bars])
        lo = np.array([b['low'] for b in bars])
        v = np.array([b['volume'] for b in bars])
        amt = np.array([b['amount'] for b in bars])
        n = len(c)
        fs = rec.get('float_shares')
        for i in range(1, n - 2):
            if v[i - 1] <= 0 or v[i] / v[i - 1] < 5.0:
                continue
            j = i + 1
            if j + 1 >= n:
                continue
            row = dict(code=code, date=bars[i]['date'],
                       vol_ratio=v[i] / v[i - 1],
                       sig_chg=(c[i] / c[i - 1] - 1) * 100,
                       sig_amp=(h[i] - lo[i]) / c[i - 1] * 100,
                       open_gap=(o[j] / c[i] - 1) * 100,
                       cc_gain=(c[j] / c[i] - 1) * 100,
                       amount_ratio=amt[i] / amt[i - 1] if amt[i - 1] > 0 else 0,
                       sig_close_pos=(c[i] - lo[i]) / (h[i] - lo[i]) if h[i] > lo[i] else 0.5,
                       turnover_pct=(amt[i] / fs * 100) if fs else None,
                       float_mv=fs * c[i] if fs else None)
            # 前 20 日位置与涨幅
            if i >= 20:
                w_lo = lo[i - 20:i + 1].min()
                w_hi = h[i - 20:i + 1].max()
                row['pos20'] = (c[i] - w_lo) / (w_hi - w_lo) if w_hi > w_lo else 0.5
                row['pre20'] = (c[i] / c[i - 20] - 1) * 100
            else:
                row['pos20'] = 0.5
                row['pre20'] = 0.0
            # 持有 H 日（次日开盘买入，第 j+H 日收盘卖）
            for H in (1, 2, 3, 5, 10):
                k = j + H
                row['h%d' % H] = float((c[k] / o[j] - 1) * 100) if k < n else None
            # 收盘买入版本
            for H in (1, 2, 3, 5, 10):
                k = j + H
                row['b_h%d' % H] = float((c[k] / c[j] - 1) * 100) if k < n else None
            ev.append(row)
    ev = [r for r in ev if r['date'] < '2026-11-18']
    return ev


def main():
    ev = build()
    print('事件数', len(ev))

    # 大盘环境
    day_mkt = defaultdict(list)
    for r in ev:
        day_mkt[r['date']].append(r['sig_chg'])
    mkt = {d: float(np.mean(v)) for d, v in day_mkt.items()}
    for r in ev:
        r['mkt'] = mkt[r['date']]

    print('\n=== 全部事件（次日开盘买入）vs 基准 ===')
    for H in (1, 2, 3, 5, 10):
        a = agg([r['h%d' % H] for r in ev])
        print('  持有%2d日  均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%% (n=%d)'
              % (H, a['avg'], a['med'], a['win'], a['n']))

    # ---------- 单因子分层（持有1日与3日）----------
    factors = {
        '换手倍数': ('vol_ratio', [(5, 6), (6, 8), (8, 12), (12, 999)]),
        '信号日涨跌': ('sig_chg', [(-99, 0), (0, 3), (3, 7), (7, 9.5), (9.5, 999)]),
        '信号日振幅': ('sig_amp', [(0, 5), (5, 8), (8, 12), (12, 999)]),
        '开盘跳空': ('open_gap', [(-99, -3), (-3, 0), (0, 2), (2, 5), (5, 999)]),
        '收盘涨幅': ('cc_gain', [(-99, 0), (0, 3), (3, 6), (6, 999)]),
        '起点20日位置': ('pos20', [(0, 0.3), (0.3, 0.5), (0.5, 0.7), (0.7, 1.01)]),
        '前20日涨幅': ('pre20', [(-999, -10), (-10, 0), (0, 15), (15, 999)]),
        '信号日收盘位置': ('sig_close_pos', [(0, 0.5), (0.5, 0.8), (0.8, 1.01)]),
    }
    print('\n=== 单因子分层（次日开盘买入）===')
    for fname, (key, buckets) in factors.items():
        print('--- %s ---' % fname)
        for lo_, hi_ in buckets:
            sub = [r for r in ev if lo_ <= r[key] < hi_]
            if len(sub) < 30:
                continue
            a1 = agg([r['h1'] for r in sub])
            a3 = agg([r['h3'] for r in sub])
            print('  [%6.1f, %6.1f)  n=%-5d  持1日 %+6.2f%%/%.0f%%   持3日 %+6.2f%%/%.0f%%'
                  % (lo_, hi_, len(sub), a1['avg'], a1['win'], a3['avg'], a3['win']))

    # ---------- 大盘环境分层 ----------
    print('\n=== 大盘环境分层 ===')
    for lo_, hi_, lab in [(-99, -1, '大盘跌>1%'), (-1, 0, '大盘-1~0%'),
                          (0, 1, '大盘0~1%'), (1, 999, '大盘涨>1%')]:
        sub = [r for r in ev if lo_ <= r['mkt'] < hi_]
        if len(sub) < 30:
            continue
        a1 = agg([r['h1'] for r in sub])
        a3 = agg([r['h3'] for r in sub])
        print('  %-12s n=%-5d 持1日 %+6.2f%%/%.0f%%  持3日 %+6.2f%%/%.0f%%'
              % (lab, len(sub), a1['avg'], a1['win'], a3['avg'], a3['win']))

    # ---------- 二维搜索（以持1日与持3日为目标）----------
    print('\n=== 二维组合搜索（次日开盘买入）===')
    f2 = {
        '倍数<8': lambda r: r['vol_ratio'] < 8,
        '倍数>=8': lambda r: r['vol_ratio'] >= 8,
        '信号跌': lambda r: r['sig_chg'] < 0,
        '信号涨': lambda r: r['sig_chg'] >= 0,
        '信号涨>5': lambda r: r['sig_chg'] > 5,
        '振幅<8': lambda r: r['sig_amp'] < 8,
        '振幅>=8': lambda r: r['sig_amp'] >= 8,
        '低开': lambda r: r['open_gap'] < 0,
        '高开': lambda r: r['open_gap'] >= 0,
        '低开>3': lambda r: r['open_gap'] < -3,
        '大盘跌': lambda r: r['mkt'] < 0,
        '大盘涨': lambda r: r['mkt'] >= 0,
        '低位': lambda r: r['pos20'] < 0.5,
        '高位': lambda r: r['pos20'] >= 0.5,
        '收盘涨': lambda r: r['cc_gain'] > 0,
        '收盘跌': lambda r: r['cc_gain'] <= 0,
    }
    names = list(f2.keys())
    res = []
    for i1 in range(len(names)):
        for i2 in range(i1 + 1, len(names)):
            f1, f2f = f2[names[i1]], f2[names[i2]]
            sub = [r for r in ev if f1(r) and f2f(r)]
            if len(sub) < 50:
                continue
            for H in (1, 2, 3, 5):
                a = agg([r['h%d' % H] for r in sub])
                res.append((a['avg'], names[i1] + '&' + names[i2], H, a['n'], a['win'], a['med']))
    for target, lbl in [(1, '持1日'), (3, '持3日')]:
        print('--- 目标 %s（按均值排序 Top 12）---' % lbl)
        sel = [x for x in res if x[2] == target]
        for x in sorted(sel, key=lambda z: -z[0])[:12]:
            print('  %-26s n=%-5d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
                  % (x[1], x[3], x[0], x[5], x[4]))

    # ---------- 全历史对照 ----------
    full = json.load(open(FULL))
    print('\n=== 全历史（2015-2026）对照：开盘跳空>3% / 持有3日 ===')
    for label, sub in [('全部', full),
                       ('跳空>3%', [r for r in full if r['gap'] > 3]),
                       ('跳空>3%剔除一字板', [r for r in full if r['gap'] > 3 and not r['one_word']])]:
        a = agg([r['h3'] for r in sub])
        print('  %-20s n=%-6d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
              % (label, a['n'], a['avg'], a['med'], a['win']))

    json.dump(ev, open(OUT + '/tools/hk_pattern/_v2_events_full.json', 'w'))


if __name__ == '__main__':
    main()
