#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""连板高度信号的稳健性检验。

<b>要检验的问题</b>
  高连板（8 板以上）的胜率优势是真实的规律，还是特定年份的偶然？

<b>检验方法</b>
  1. <b>逐年留一（walk-forward）</b>：用样本量足够的年份训练，挑出胜率最高的
     高度，再在<b>未参与训练的年份</b>上验证
  2. <b>置换检验</b>：打乱「连板高度」与「收益」的配对，看真实胜率曲线是否
     显著偏离随机分布
  3. <b>Bootstrap 置信区间</b>：对最优高度给胜率的 95% 置信区间
  4. <b>剔除 ST</b>：ST 的 5% 涨停幅度与主板不同，单列

用法：
    python3 limitup_boards_robustness.py --start 20200101 --end 20261218
"""
import argparse
import os
import random
import sqlite3
import sys
from collections import defaultdict

import h5py

BASE = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
PRICE_SCALE = 1000.0
DAY_DIV = 10000

COMMISSION_RATE = 0.00025
STAMP_TAX = 0.001
TRANSFER_FEE = 0.00001
MIN_COMMISSION = 5.0
CAPITAL = 100000.0


def limit_pct(code, name, dt=0):
    if name and 'ST' in name.upper():
        return 5.0
    if code.startswith(('30', '301')):
        return 20.0 if dt >= 20200824 else 10.0
    if code.startswith('688'):
        return 20.0
    return 10.0


def load_names():
    out = {}
    try:
        conn = sqlite3.connect('file:%s/stock.db?mode=ro' % BASE, uri=True)
        for row in conn.execute('select code, name from Stock'):
            out[str(row[0])] = row[1] or ''
        conn.close()
    except Exception:
        pass
    return out


def load_market(market, start_dt, end_dt):
    path = '%s/%s_day.h5' % (BASE, market)
    out = {}
    if not os.path.exists(path):
        return out
    with h5py.File(path, 'r') as f:
        for code in f['data'].keys():
            a = f['data'][code][:]
            n = len(a)
            if n < 3:
                continue
            rows = []
            for i in range(n):
                dt = int(a['datetime'][i]) // DAY_DIV
                if dt < start_dt:
                    continue
                if dt > end_dt:
                    break
                rows.append((dt,
                             float(a['openPrice'][i]) / PRICE_SCALE,
                             float(a['highPrice'][i]) / PRICE_SCALE,
                             float(a['lowPrice'][i]) / PRICE_SCALE,
                             float(a['closePrice'][i]) / PRICE_SCALE,
                             float(a['transCount'][i])))
            if len(rows) >= 3:
                out[code[2:]] = rows
    return out


def is_limit(rows, i, lp):
    return i >= 1 and rows[i][4] / rows[i - 1][4] - 1 >= (lp - 0.3) / 100.0


def is_one_word(rows, i):
    h, l, c = rows[i][2], rows[i][3], rows[i][4]
    return abs(h - l) < 1e-9 and abs(c - h) < 1e-9


def cost_buy(a):
    return max(a * COMMISSION_RATE, MIN_COMMISSION) + a * TRANSFER_FEE


def cost_sell(a):
    return max(a * COMMISSION_RATE, MIN_COMMISSION) + a * STAMP_TAX + a * TRANSFER_FEE


def find_signals(market_data, names):
    out = []
    for code, rows in market_data.items():
        name = names.get(code, '')
        for i in range(2, len(rows)):
            dt = rows[i][0]
            lp = limit_pct(code, name, dt)
            if not is_limit(rows, i, lp):
                continue
            boards = 1
            j = i - 1
            while j >= 1 and is_limit(rows, j, lp):
                boards += 1
                j -= 1
            out.append(dict(code=code, name=name, boards=boards,
                            date=dt, bars=rows, idx=i))
    return out


def simulate(sig, hold_days=3):
    rows = sig['bars']
    i = sig['idx']
    if i + 1 >= len(rows) or is_one_word(rows, i + 1):
        return None
    entry = rows[i + 1][1]
    if entry <= 0:
        return None
    last = min(i + 1 + hold_days, len(rows)) - 1
    exit_price = rows[last][4]
    shares = CAPITAL / entry
    fee = cost_buy(shares * entry) + cost_sell(shares * exit_price)
    net = shares * (exit_price - entry) - fee
    return dict(code=sig['code'], name=sig['name'], boards=sig['boards'],
                date=sig['date'], ret_pct=net / CAPITAL * 100,
                is_st='ST' in (sig['name'] or '').upper())


def win_rate(vals):
    return len([x for x in vals if x > 0]) * 100.0 / len(vals) if vals else 0.0


def bootstrap_ci(vals, n=2000, seed=42):
    """胜率的 bootstrap 95% 置信区间。"""
    if len(vals) < 5:
        return (0.0, 0.0, 0.0)
    rnd = random.Random(seed)
    wins = [1 if x > 0 else 0 for x in vals]
    n_ = len(wins)
    rates = []
    for _ in range(n):
        s = sum(wins[rnd.randrange(n_)] for _ in range(n_))
        rates.append(s * 100.0 / n_)
    rates.sort()
    return (rates[int(0.025 * n)], rates[int(0.975 * n)], win_rate(vals))


def main():
    ap = argparse.ArgumentParser(description='连板高度信号的稳健性检验')
    ap.add_argument('--start', default='20200101')
    ap.add_argument('--end', default='20261218')
    ap.add_argument('--markets', default='sh,sz')
    ap.add_argument('--hold-days', type=int, default=3)
    ap.add_argument('--min-n', type=int, default=30)
    args = ap.parse_args()

    names = load_names()
    all_sig = []
    for mkt in args.markets.split(','):
        md = load_market(mkt, int(args.start), int(args.end))
        all_sig.extend(find_signals(md, names))
    all_sig = [s for s in all_sig if s['idx'] + 1 < len(s['bars'])]

    trades = []
    for s in all_sig:
        t = simulate(s, args.hold_days)
        if t:
            trades.append(t)
    print('=' * 104)
    print('连板高度稳健性检验   {} ~ {}   持有{}日   样本 {} 笔'.format(
        args.start, args.end, args.hold_days, len(trades)))
    print('=' * 104)

    # ── 一、逐年胜率曲线 ──
    years = sorted(set(t['date'] // 10000 for t in trades))
    heights = sorted(set(t['boards'] for t in trades))
    print()
    print('一、各高度的逐年胜率（%）')
    print('  {:<6}{:>8}'.format('高度', '样本'), end='')
    for y in years:
        print('{:>8}'.format(y), end='')
    print('  {:>10}'.format('全期'))
    for b in heights:
        g = [t for t in trades if t['boards'] == b]
        if len(g) < args.min_n:
            continue
        print('  {:<6}{:>8}'.format('{}板'.format(b), len(g)), end='')
        for y in years:
            v = [t['ret_pct'] for t in g if t['date'] // 10000 == y]
            print('{:>8}'.format('{:.0f}'.format(win_rate(v)) if len(v) >= 5 else '-'),
                  end='')
        print('  {:>10}'.format('{:.1f}'.format(win_rate([t['ret_pct'] for t in g]))))

    # ── 二、逐年留一（walk-forward）──
    print()
    print('=' * 104)
    print('二、逐年留一：用其它年份选出最佳高度，再在留出的年份上验证')
    print('=' * 104)
    print('  {:<10}{:>12}{:>14}{:>14}{:>12}'.format(
        '留出年', '训练选出的高度', '训练年胜率%', '留出年胜率%', '留出样本'))
    wf_results = []
    for y in years:
        train = [t for t in trades if t['date'] // 10000 != y]
        test = [t for t in trades if t['date'] // 10000 == y]
        if len(test) < 30:
            continue
        by_b = defaultdict(list)
        for t in train:
            by_b[t['boards']].append(t['ret_pct'])
        solid = [(b, v) for b, v in by_b.items() if len(v) >= args.min_n]
        if not solid:
            continue
        best_b, best_v = max(solid, key=lambda x: win_rate(x[1]))
        test_v = [t['ret_pct'] for t in test if t['boards'] == best_b]
        if not test_v:
            continue
        wf_results.append((y, best_b, win_rate(best_v), win_rate(test_v), len(test_v)))
        print('  {:<10}{:>12}{:>14.1f}{:>14.1f}{:>12}'.format(
            y, '{}板'.format(best_b), win_rate(best_v), win_rate(test_v), len(test_v)))
    if wf_results:
        avg = sum(r[3] for r in wf_results) / len(wf_results)
        beat = sum(1 for r in wf_results if r[3] > 50)
        print()
        print('  留出年平均胜率: {:.1f}%   高于50%的年份: {}/{}'.format(
            avg, beat, len(wf_results)))

    # ── 三、置换检验 ──
    print()
    print('=' * 104)
    print('三、置换检验：打乱高度与收益的配对，看真实胜率是否显著')
    print('=' * 104)
    high = [t for t in trades if t['boards'] >= 8]
    if len(high) >= 20:
        observed = win_rate([t['ret_pct'] for t in high])
        allret = [t['ret_pct'] for t in trades]
        rnd = random.Random(1234)
        cnt = 0
        N = 2000
        for _ in range(N):
            sample = rnd.sample(allret, len(high))
            if win_rate(sample) >= observed:
                cnt += 1
        p = cnt / N
        print('  8板以上: {} 笔, 实测胜率 {:.1f}%'.format(len(high), observed))
        print('  置换检验 p 值 = {:.4f}  ({}/{} 次随机抽样达到或超过实测值)'.format(
            p, cnt, N))
        print('  结论: {}'.format(
            '在 5% 水平上显著' if p < 0.05 else
            ('在 10% 水平上显著' if p < 0.10 else '不显著')))

    # ── 四、Bootstrap 置信区间 ──
    print()
    print('=' * 104)
    print('四、Bootstrap 95% 置信区间（各高度的胜率）')
    print('=' * 104)
    print('  {:<10}{:>10}{:>16}{:>16}{:>12}'.format(
        '高度', '样本', '胜率%', '95% CI', '显著>50%'))
    for b in heights:
        g = [t['ret_pct'] for t in trades if t['boards'] == b]
        if len(g) < args.min_n:
            continue
        lo, hi, w = bootstrap_ci(g)
        sig = '是' if lo > 50 else ('否' if hi < 50 else '不确定')
        print('  {:<10}{:>10}{:>16.1f}{:>16}{:>12}'.format(
            '{}板'.format(b), len(g), w, '[{:.1f}, {:.1f}]'.format(lo, hi), sig))

    # ── 五、剔除 ST ──
    print()
    print('=' * 104)
    print('五、剔除 ST 股后的结果（ST 的 5% 涨停幅度与主板不同）')
    print('=' * 104)
    nonst = [t for t in trades if not t['is_st']]
    print('  {:<10}{:>10}{:>12}{:>12}{:>12}'.format(
        '高度', '样本', '胜率%', '均值%', '中位%'))
    for b in heights:
        g = [t['ret_pct'] for t in nonst if t['boards'] == b]
        if len(g) < args.min_n:
            continue
        v = sorted(g)
        print('  {:<10}{:>10}{:>12.1f}{:>12.2f}{:>12.2f}'.format(
            '{}板'.format(b), len(g), win_rate(g), sum(v) / len(v), v[len(v) // 2]))

    # ── 六、按持有期看高连板 ──
    print()
    print('=' * 104)
    print('六、高连板（>=8板）在不同持有期下的表现')
    print('=' * 104)
    print('  {:<10}{:>10}{:>12}{:>12}{:>12}'.format('持有日', '样本', '胜率%', '均值%', '中位%'))
    for hd in (1, 2, 3, 5, 10, 20):
        hs = []
        for s in all_sig:
            if s['boards'] < 8:
                continue
            t = simulate(s, hd)
            if t:
                hs.append(t['ret_pct'])
        if len(hs) < args.min_n:
            continue
        v = sorted(hs)
        print('  {:<10}{:>10}{:>12.1f}{:>12.2f}{:>12.2f}'.format(
            '{}日'.format(hd), len(hs), win_rate(hs), sum(v) / len(v), v[len(v) // 2]))

    return 0


if __name__ == '__main__':
    sys.exit(main())
