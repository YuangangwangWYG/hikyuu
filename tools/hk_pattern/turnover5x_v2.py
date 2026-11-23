# -*- coding: utf-8 -*-
"""换手 5 倍突增信号 v2：严格区分「可观测时点」与「买入时点」，消除前视偏差。

三种可执行方案：
  A. 次日开盘买入 + 次日开盘跳空过滤（open_gap = 次日开盘/信号日收盘-1）
     —— 过滤条件与买入时点同一时刻，9:30 即可观测 ✓
  B. 次日收盘买入 + 次日收盘涨幅过滤（cc_gain = 次日收盘/信号日收盘-1）
     —— 过滤条件在收盘才知���，收盘买入 ✓
  C. 次日开盘买入 + 次日收盘涨幅过滤（前视偏差，用于量化虚高幅度）✗

全部严格 T+1：买入日 +1 以后才能卖出。
"""
import csv
import json
from collections import defaultdict

import numpy as np

SRC = '/tmp/hk_2026.json'
OUT = '/Users/whyszsy/hikyuu'
HOLDS = [1, 2, 3, 4, 5, 6, 8, 10]
OFFSETS = [1, 2, 3, 4, 5]


def agg(vals):
    v = np.array([x for x in vals if x is not None], dtype=float)
    if len(v) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(v), avg=v.mean(), med=float(np.median(v)),
                win=float((v > 0).mean() * 100))


def build_events():
    data = json.load(open(SRC))
    bars_map = {c: r['bars'] for c, r in data.items()}
    ev = []
    for code, rec in data.items():
        bars = rec['bars']
        if len(bars) < 25:
            continue
        name = rec.get('name', '')
        if 'ST' in name or '退' in name:
            continue
        o = np.array([b['open'] for b in bars])
        c = np.array([b['close'] for b in bars])
        h = np.array([b['high'] for b in bars])
        lo = np.array([b['low'] for b in bars])
        v = np.array([b['volume'] for b in bars])
        n = len(c)
        for i in range(1, n):
            if v[i - 1] <= 0 or v[i] / v[i - 1] < 5.0:
                continue
            j = i + 1
            if j + 1 >= n:
                continue
            row = dict(code=code, name=name, industry=rec.get('industry', ''),
                       signal_date=bars[i]['date'], prev_date=bars[i - 1]['date'],
                       vol_ratio=v[i] / v[i - 1], signal_chg=(c[i] / c[i - 1] - 1) * 100,
                       signal_amp=(h[i] - lo[i]) / c[i - 1] * 100,
                       signal_close=c[i],
                       open_gap=(o[j] / c[i] - 1) * 100,
                       cc_gain=(c[j] / c[i] - 1) * 100,
                       limit_open=(o[j] / c[i] - 1) * 100 >= 9.5,
                       one_word=bool(o[j] == h[j] == lo[j] == c[j]))
            # 方案 A：次日开盘买入（j 日开盘），持有 H 日 → 第 j+H 日收盘卖出
            for H in HOLDS:
                k = j + H
                row['A_h%d' % H] = float((c[k] / o[j] - 1) * 100) if k < n else None
            # 方案 B：次日收盘买入（j 日收盘），持有 H 日 → 第 j+H 日收盘卖出
            for H in HOLDS:
                k = j + H
                row['B_h%d' % H] = float((c[k] / c[j] - 1) * 100) if k < n else None
            # 方案 C：次日开盘买入 + 次日收盘涨幅过滤（前视，仅用于量化虚高）
            for H in HOLDS:
                k = j + H
                row['C_h%d' % H] = float((c[k] / o[j] - 1) * 100) if k < n else None
            # 裸信号：次日开盘买入，无过滤（= 方案 A 的全集）
            # 各介入时点（无过滤），次日开盘买入
            for off in OFFSETS:
                jj = i + off
                if jj >= n:
                    continue
                for H in HOLDS:
                    k = jj + H
                    if k < n:
                        row['off%d_h%d' % (off, H)] = float((c[k] / o[jj] - 1) * 100)
            ev.append(row)
    return ev


def main():
    ev = build_events()
    ev = [r for r in ev if r['signal_date'] < '2026-11-18']
    print('事件数（剔除 11-18）', len(ev))

    # ---------- 基准 ----------
    data = json.load(open(SRC))
    day = defaultdict(dict)
    for rec in data.values():
        for b in rec['bars']:
            day[b['date']][rec['code']] = (b['open'], b['close'])
    dates = sorted(day.keys())
    bench = {}
    for H in HOLDS:
        rets = []
        for k in range(1, len(dates) - H):
            d0, d1 = dates[k], dates[k + hold_shift(H)]
            a, b = day.get(d0, {}), day.get(d1, {})
            for code, (o, c0) in a.items():
                if code in b:
                    rets.append(b[code][1] / o - 1)
        r = np.array(rets) * 100
        bench[H] = dict(n=len(r), avg=r.mean(), win=(r > 0).mean() * 100)
    print('\n=== 全市场等权基准（任意日开盘买入 / 持有 H 日）===')
    for H in HOLDS:
        print('  持有%2d日  均值%+6.2f%%  胜率%5.1f%% (n=%d)' % (H, bench[H]['avg'], bench[H]['win'], bench[H]['n']))

    # ---------- 裸信号：介入时点 × 持有期 ----------
    print('\n=== 裸信号（无过滤）：介入时点 × 持有期（开盘买入，T+1）===')
    print('%-9s' % '持有\\介入', ''.join('%14s' % ('后第%d日' % o) for o in OFFSETS))
    for H in HOLDS:
        line = '%-9s' % ('%d日' % H)
        for off in OFFSETS:
            a = agg([r.get('off%d_h%d' % (off, H)) for r in ev])
            line += '%14s' % ('%+.2f/%.0f%%' % (a['avg'], a['win'])) if a['avg'] is not None else '%14s' % '—'
        print(line)

    # ---------- 三方案对比：过滤阈值扫描 ----------
    print('\n=== 三方案对比：过滤阈值扫描（持有 1~6 日）===')
    for label, key, field in [('A 次日开盘买入 + 开盘跳空过滤', 'A', 'open_gap'),
                              ('B 次日收盘买入 + 收盘涨幅过滤', 'B', 'cc_gain'),
                              ('C 次日开盘买入 + 收盘涨幅过滤(前视)', 'C', 'cc_gain')]:
        print('\n--- %s ---' % label)
        print('%-8s' % '阈值', ''.join('%14s' % ('%d日' % H) for H in (1, 2, 3, 5, 8, 10)))
        for thr in (0, 2, 3, 5, 8):
            sub = [r for r in ev if r[field] > thr]
            line = '%-8s' % ('>%d%%' % thr)
            for H in (1, 2, 3, 5, 8, 10):
                a = agg([r.get('%s_h%d' % (key, H)) for r in sub])
                line += '%14s' % ('%+.2f/%.0f%%' % (a['avg'], a['win'])) if a['avg'] is not None else '%14s' % '—'
            print(line + '  (n=%d)' % len(sub))

    # ---------- 开/收盘涨幅两个维度的联合分层（方案 A）----------
    print('\n=== 方案 A：按次日开盘跳空分层（次日开盘买入）===')
    print('%-9s' % '开盘跳空', ''.join('%14s' % ('%d日' % H) for H in (1, 2, 3, 5, 10)))
    for lo_, hi_, lab in [(-99, -5, '<-5%'), (-5, -3, '-5~-3%'), (-3, 0, '-3~0%'),
                          (0, 2, '0~2%'), (2, 4, '2~4%'), (4, 9, '4~9%'), (9, 99, '>9%')]:
        sub = [r for r in ev if lo_ <= r['open_gap'] < hi_]
        line = '%-9s' % lab
        for H in (1, 2, 3, 5, 10):
            a = agg([r.get('A_h%d' % H) for r in sub])
            line += '%14s' % ('%+.2f/%.0f%%' % (a['avg'], a['win'])) if a['avg'] is not None else '%14s' % '—'
        print(line + '  (n=%d)' % len(sub))

    # ---------- 前视偏差量化 ----------
    print('\n=== 前视偏差量化：同一批样本，三个方案 3 日收益对比 ===')
    for thr in (0, 2, 3, 5):
        sub = [r for r in ev if r['cc_gain'] > thr]
        aA = agg([r.get('A_h3') for r in sub])
        aB = agg([r.get('B_h3') for r in sub])
        aC = agg([r.get('C_h3') for r in sub])
        print('  收盘涨幅>%d%% (n=%d):  A开盘买%+.2f%%/%.0f%%   B收盘买%+.2f%%/%.0f%%   C前视%+.2f%%/%.0f%%'
              % (thr, len(sub), aA['avg'], aA['win'], aB['avg'], aB['win'], aC['avg'], aC['win']))

    # ---------- 导出 ----------
    cols = ['code', 'name', 'industry', 'signal_date', 'prev_date', 'vol_ratio',
            'signal_chg', 'signal_amp', 'signal_close', 'open_gap', 'cc_gain',
            'limit_open', 'one_word']
    for k in sorted(ev[0].keys()):
        if k not in cols and (k.startswith(('A_', 'B_', 'C_', 'off'))):
            cols.append(k)
    with open(OUT + '/turnover5x_events_v2_2026.csv', 'w', newline='', encoding='utf-8-sig') as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction='ignore')
        w.writeheader()
        w.writerows(ev)
    print('\n已写出 turnover5x_events_v2_2026.csv', len(ev))
    json.dump(dict(bench={str(k): v for k, v in bench.items()}),
              open(OUT + '/tools/hk_pattern/_v2_bench.json', 'w'))


def hold_shift(H):
    return H


if __name__ == '__main__':
    main()
