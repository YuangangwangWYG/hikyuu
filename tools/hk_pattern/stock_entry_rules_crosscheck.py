#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""买入条件的全市场交叉验证。

<b>目的</b>：单个股票的样本量太小（思特奇只有 13 次涨停），无法判断某个买入
条件是真的有效还是巧合。本脚本在<b>全市场</b>（或指定股票池）上验证同一条件。

<b>方法</b>：对每只股票的涨停事件，用同一个买入/卖出规则模拟，然后汇总。

用法：
    python3 stock_entry_rules_crosscheck.py --pool hs300 --start 20200101
    python3 stock_entry_rules_crosscheck.py --pool all --start 20200101 --limit 800
"""
import argparse
import os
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


def simulate(rows, i, hold_days=3):
    n = len(rows)
    if i + 1 >= n or is_one_word(rows, i + 1):
        return None
    entry = rows[i + 1][1]
    if entry <= 0:
        return None
    last = min(i + 1 + hold_days, n) - 1
    exit_price = rows[last][4]
    shares = CAPITAL / entry
    fee = cost_buy(shares * entry) + cost_sell(shares * exit_price)
    return (shares * (exit_price - entry) - fee) / CAPITAL * 100


def main():
    ap = argparse.ArgumentParser(description='买入条件的全市场交叉验证')
    ap.add_argument('--pool', default='hs300')
    ap.add_argument('--start', default='20200101')
    ap.add_argument('--end', default='20261218')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--hold-days', type=int, default=3)
    ap.add_argument('--out', default='')
    args = ap.parse_args()

    names = load_names()
    if args.pool == 'hs300':
        tsv = os.path.expanduser('~') + '/CodeBuddy/hikyuu-project/data/hs300_cons.tsv'
        codes = []
        with open(tsv) as f:
            for line in f:
                p = line.strip().split('\t')
                if len(p) >= 3 and p[0]:
                    codes.append(p[2] + p[0])
    else:
        codes = []
        for mkt in ('sh', 'sz', 'bj'):
            md = load_market(mkt, int(args.start), int(args.end))
            codes.extend([mkt + c for c in md])
    if args.limit:
        codes = codes[:args.limit]

    print('=' * 100)
    print('买入条件交叉验证   pool={}  {} 只  {} ~ {}  持有{}日'.format(
        args.pool, len(codes), args.start, args.end, args.hold_days))
    print('=' * 100)

    groups = defaultdict(list)
    by_year = defaultdict(list)
    n_stock = 0
    # 每个市场只读一次 H5（否则 300 只股票要开 300 次文件）
    # pool 的代码带市场前缀（sh600000），而 H5 的 key 是不带前缀的（600000）
    wanted = defaultdict(set)
    for c in codes:
        wanted[c[:2]].add(c[2:])
    for mkt in ('sh', 'sz', 'bj'):
        md = load_market(mkt, int(args.start), int(args.end))
        if not md:
            continue
        pool = [c for c in md if c in wanted.get(mkt, ())]
        if args.pool != 'hs300':
            pool = list(md.keys())
        for code in pool:
            rows = md.get(code)
            if not rows or len(rows) < 30:
                continue
            n_stock += 1
            lp = 20.0 if code.startswith(('30', '301', '688')) else 10.0
            if 'ST' in (names.get(code, '') or '').upper():
                lp = 5.0
            n = len(rows)
            for i in range(n - 2):
                if not is_limit(rows, i, lp):
                    continue
                r = simulate(rows, i, args.hold_days)
                if r is None:
                    continue
                broke = rows[i + 1][3] < rows[i][4]
                gap = (rows[i + 1][1] / rows[i][4] - 1) * 100
                groups['全部涨停'].append(r)
                groups['守住' if not broke else '破板'].append(r)
                if gap > 3:
                    gname = '高开>3%'
                elif gap > 0:
                    gname = '高开0~3%'
                else:
                    gname = '低开'
                groups[('守住+' if not broke else '破板+') + gname].append(r)
                if not broke:
                    by_year[rows[i][0] // 10000].append(r)
        print('  {} 完成，累计 {} 只有数据'.format(mkt, n_stock), flush=True)

    print('\n处理完成: {} 只有效数据'.format(n_stock))
    print('\n' + '=' * 100)
    print('结果对比（次日开盘买入，持有{}日，含成本）'.format(args.hold_days))
    print('=' * 100)
    print('  {:<20}{:>10}{:>10}{:>10}{:>10}{:>10}'.format(
        '买入条件', '交易数', '均值%', '中位%', '胜率%', '最差%'))
    for label in ('全部涨停', '守住', '破板', '守住+高开>3%', '守住+高开0~3%',
                  '守住+低开', '破板+高开>3%', '破板+高开0~3%', '破板+低开'):
        g = groups.get(label)
        if not g:
            continue
        v = sorted(g)
        win = len([x for x in v if x > 0]) * 100.0 / len(v)
        print('  {:<20}{:>10}{:>10.2f}{:>10.2f}{:>10.1f}{:>10.2f}'.format(
            label, len(v), sum(v) / len(v), v[len(v) // 2], win, v[0]))

    # 按年份看「守住」组
    print('\n  「次日守住」组的逐年表现（跨周期稳健性）')
    print('  {:<10}{:>10}{:>10}{:>10}{:>10}'.format(
        '年份', '交易数', '均值%', '中位%', '胜率%'))
    for y in sorted(by_year):
        v = sorted(by_year[y])
        win = len([x for x in v if x > 0]) * 100.0 / len(v)
        print('  {:<10}{:>10}{:>10.2f}{:>10.2f}{:>10.1f}'.format(
            y, len(v), sum(v) / len(v), v[len(v) // 2], win))

    if args.out:
        import csv
        with open(args.out, 'w', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            w.writerow(['group', 'trade_count', 'mean%', 'median%', 'win%', 'worst%'])
            for label in ('全部涨停', '守住', '破板', '守住+高开>3%',
                          '守住+高开0~3%', '守住+低开', '破板+高开>3%',
                          '破板+高开0~3%', '破板+低开'):
                g = groups.get(label)
                if not g:
                    continue
                v = sorted(g)
                w.writerow([label, len(v), '{:.2f}'.format(sum(v) / len(v)),
                            '{:.2f}'.format(v[len(v) // 2]),
                            '{:.1f}'.format(len([x for x in v if x > 0]) * 100.0 / len(v)),
                            '{:.2f}'.format(v[0])])
        print('\n已写入: %s' % args.out)

    return 0


if __name__ == '__main__':
    sys.exit(main())
