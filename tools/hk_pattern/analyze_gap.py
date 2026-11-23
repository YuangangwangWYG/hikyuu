# -*- coding: utf-8 -*-
"""核心因子专项验证：信号次日「开盘跳空幅度」。

跳空幅度 = (次日开盘价 / 信号日收盘价 - 1) × 100%
该指标在次日开盘瞬间即可观测，属于事前可识别（非事后）。
"""
import json
from collections import defaultdict

import numpy as np

EV = '/Users/whyszsy/hikyuu/tools/hk_pattern/_turnover5x_events_enriched.json'
SRC = '/tmp/hk_2026.json'
ENTRY_OFFSETS = [1, 2, 3, 4, 5, 6, 7, 8, 10]


def agg(vals):
    v = np.array([x for x in vals if x is not None], dtype=float)
    if len(v) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(v), avg=v.mean(), med=float(np.median(v)),
                win=float((v > 0).mean() * 100))


def main():
    ev = json.load(open(EV))
    print('事件', len(ev))

    # 1) 跳空分层 × 持有期矩阵
    print('\n=== 跳空分层 × 持有期（次日开盘买入，T+1 可执行）===')
    buckets = [(-99, -5), (-5, -3), (-3, -1), (-1, 0), (0, 2), (2, 4),
               (4, 6), (6, 9), (9, 99)]
    lab = {(-99, -5): '<-5%', (-5, -3): '-5~-3%', (-3, -1): '-3~-1%', (-1, 0): '-1~0%',
           (0, 2): '0~2%', (2, 4): '2~4%', (4, 6): '4~6%', (6, 9): '6~9%', (9, 99): '>9%'}
    holds = [1, 2, 3, 5, 8, 10]
    print('%-10s' % '跳空\\持有', ''.join('%14s' % ('%d日' % h) for h in holds))
    for lo_, hi_ in buckets:
        sub = [r for r in ev if r.get('gap') is not None and lo_ <= r['gap'] < hi_]
        line = '%-10s' % lab[(lo_, hi_)]
        for h in holds:
            a = agg([r.get('eo1_h%d' % (h + 1)) for r in sub])
            line += '%14s' % ('%+.2f/%.0f%%' % (a['avg'], a['win'])) if a['avg'] is not None else '%14s' % '—'
        print(line + '   (n=%d)' % len(sub))

    # 2) 阈值扫描：跳空 > X 才买
    print('\n=== 阈值扫描（跳空 > X，次日开盘买入，持有 H 日）===')
    print('%-8s' % '阈值', ''.join('%14s' % ('%d日' % h) for h in holds))
    for thr in (0, 1, 2, 3, 4, 5, 6, 8):
        sub = [r for r in ev if r.get('gap') is not None and r['gap'] > thr]
        line = '%-8s' % ('>%d%%' % thr)
        for h in holds:
            a = agg([r.get('eo1_h%d' % (h + 1)) for r in sub])
            line += '%14s' % ('%+.2f/%.0f%%' % (a['avg'], a['win'])) if a['avg'] is not None else '%14s' % '—'
        print(line + '   (n=%d)' % len(sub))

    # 3) 稳健性：按信号日分组做 5 折交叉验证
    print('\n=== 5 折交叉验证（按信号日分折，策略 = 跳空>3% / 持有3日）===')
    days = sorted(set(r['signal_date'] for r in ev))
    folds = [days[i::5] for i in range(5)]
    for i, fold in enumerate(folds):
        sub = [r for r in ev if r['signal_date'] in set(fold)]
        a = agg([r.get('eo1_h4') for r in sub if r.get('gap') is not None and r['gap'] > 3])
        base = agg([r.get('eo1_h4') for r in sub])
        print('  折%d (%d 个信号日, n=%d) 策略 均值%+.2f%% 胜率%.1f%%  |  全样本 均值%+.2f%% 胜率%.1f%%'
              % (i + 1, len(fold), a['n'], a['avg'], a['win'], base['avg'], base['win']))

    # 4) 分月份稳定性
    print('\n=== 月度稳定性（跳空>3% / 持有3日）===')
    mo = defaultdict(list)
    for r in ev:
        if r.get('gap') is not None and r['gap'] > 3:
            mo[r['signal_date'][:7]].append(r.get('eo1_h4'))
    for m in sorted(mo):
        a = agg(mo[m])
        print('  %s  n=%-5d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
              % (m, a['n'], a['avg'], a['med'], a['win']))

    # 5) 加入其他过滤条件的边际影响（跳空>3% 基础上）
    print('\n=== 跳空>3% 基础上的额外过滤（持有3日）===')
    base = [r for r in ev if r.get('gap') is not None and r['gap'] > 3]
    day_mkt = {}
    for r in ev:
        day_mkt.setdefault(r['signal_date'], []).append(r['signal_chg'])
    mkt = {d: float(np.mean(v)) for d, v in day_mkt.items()}
    filters = {
        '无额外过滤': lambda r: True,
        '信号日跌': lambda r: r['signal_chg'] < 0,
        '信号日涨>5%': lambda r: r['signal_chg'] > 5,
        '振幅>10%': lambda r: r['signal_amp'] > 10,
        '振幅<10%': lambda r: r['signal_amp'] < 10,
        '倍数>8': lambda r: r['vol_ratio'] > 8,
        '倍数<8': lambda r: r['vol_ratio'] < 8,
        '大盘跌': lambda r: mkt.get(r['signal_date'], 0) < 0,
        '大盘涨': lambda r: mkt.get(r['signal_date'], 0) >= 0,
        '低点位(pos20<0.5)': lambda r: r['pos20'] < 0.5,
        '非涨停': lambda r: r['signal_chg'] < 9.5,
        '信号日涨<5%': lambda r: r['signal_chg'] < 5,
    }
    for name, fn in filters.items():
        sub = [r for r in base if fn(r)]
        if len(sub) < 40:
            continue
        a = agg([r.get('eo1_h4') for r in sub])
        print('  %-18s n=%-5d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
              % (name, a['n'], a['avg'], a['med'], a['win']))

    # 6) 退出指标（跳空>3% 子集）
    print('\n=== 退出指标对比（跳空>3% 子集，次日开盘买入，10 日窗口）===')
    data = json.load(open(SRC))
    bars_map = {code: rec['bars'] for code, rec in data.items()}
    rules = defaultdict(list)
    for r in base:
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
        lo = np.array([b['low'] for b in bars])
        v = np.array([b['volume'] for b in bars])
        entry = o = bars[j]['open']
        end = min(j + 10, n - 1)
        rules['fixed10'].append((c[end] / entry - 1) * 100)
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
            rules[key].append((c[kk] / entry - 1) * 100 if kk is not None else (c[end] / entry - 1) * 100)
    names = {'fixed10': '固定持有10日', 'tp8': '止盈+8%', 'sl5': '止损-5%',
             'trail5': '移动止盈(回撤5%)', 'ma5': '跌破5日均线',
             'volshrink': '量能萎缩', 'tp_sl': '止盈8/止损5组合'}
    for key in ['fixed10', 'tp8', 'sl5', 'trail5', 'ma5', 'volshrink', 'tp_sl']:
        a = agg(rules[key])
        print('  %-18s n=%-5d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
              % (names[key], a['n'], a['avg'], a['med'], a['win']))

    # 7) 移动止盈参数
    print('\n=== 移动止盈参数（跳空>3% 子集）===')
    for thr in (0.03, 0.05, 0.08, 0.12):
        for hold_max in (5, 10):
            acc = []
            for r in base:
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
                entry = bars[j]['open']
                end = min(j + hold_max, n - 1)
                peak = entry
                ek = None
                for k in range(j + 1, end + 1):
                    peak = max(peak, h[k])
                    if c[k] / peak - 1 <= -thr:
                        ek = k
                        break
                acc.append((c[ek] / entry - 1) * 100 if ek is not None else (c[end] / entry - 1) * 100)
            a = agg(acc)
            print('  回撤%2.0f%% / 窗口%2d日  n=%-5d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
                  % (thr * 100, hold_max, a['n'], a['avg'], a['med'], a['win']))


if __name__ == '__main__':
    main()
