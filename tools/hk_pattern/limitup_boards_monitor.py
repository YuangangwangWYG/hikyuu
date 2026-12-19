#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""连板高度实时监控：当前市场有哪些高连板股票可以介入。

<b>信号分级</b>（依据 limitup_boards_robustness.py 的检验结论）
  · <b>A 级</b>：连板高度 >= 8 且 T+1 未破板 → 高连板的溢价最集中
  · <b>B 级</b>：连板高度 >= 6 且 T+1 未破板
  · <b>C 级</b>：其它两连板信号（参考）

<b>结论要点</b>（2020-2026 全样本）
  · 介入 1~5 板：胜率 39~43%，含成本后均值全为负 → 无优势
  · 介入 8 板以上：胜率 46.8%，置换检验 p=0.025（5% 水平显著）
  · 但逐年差异极大（2022 达 63%，2023 仅 39%）→ 依赖市场情绪周期

用法：
    python3 limitup_boards_monitor.py --date 20261218
    python3 limitup_boards_monitor.py --min-boards 6 --notify
"""
import argparse
import csv
import os
import sqlite3
import subprocess
import sys
from collections import Counter

import h5py

BASE = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
PRICE_SCALE = 1000.0
DAY_DIV = 10000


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
    except Exception as e:
        print('[warn] 读取 stock.db 失败：{}'.format(e))
    return out


def load_market(market, end_dt=None):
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
                if end_dt and dt > end_dt:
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


def scan(markets, end_dt=None, min_boards=2):
    names = load_names()
    out = []
    for mkt in markets:
        md = load_market(mkt, end_dt)
        for code, rows in md.items():
            name = names.get(code, '')
            n = len(rows)
            # 从最后一个有 T+1 数据的 bar 往前找
            for i in range(n - 2, max(1, n - 12), -1):
                dt = rows[i][0]
                lp = limit_pct(code, name, dt)
                if not is_limit(rows, i, lp):
                    continue
                boards = 1
                j = i - 1
                while j >= 1 and is_limit(rows, j, lp):
                    boards += 1
                    j -= 1
                if boards < min_boards:
                    continue
                t0_close = rows[i][4]
                nxt = rows[i + 1]
                gap = (nxt[1] / t0_close - 1) * 100
                broke = nxt[3] < t0_close
                one_word = is_one_word(rows, i + 1)
                if boards >= 8 and not broke and not one_word:
                    level, advice = 'A', '{}板高连板且 T+1 守住 → 可在 T+1 开盘介入'.format(boards)
                elif boards >= 6 and not broke and not one_word:
                    level, advice = 'B', '{}板且 T+1 守住 → 小仓位'.format(boards)
                elif one_word:
                    level, advice = 'C', '一字板 → 买不到'
                elif broke:
                    level, advice = 'C', '破板 → 回避'
                else:
                    level, advice = 'C', '{}板 → 一般'.format(boards)
                out.append(dict(
                    code=code, name=name, market=mkt, level=level, advice=advice,
                    boards=boards, limit=lp, signal_date=dt, d1_date=nxt[0],
                    t0_close=t0_close, d1_open=nxt[1], d1_high=nxt[2],
                    d1_low=nxt[3], d1_close=nxt[4], gap=gap, broke=broke,
                    one_word=one_word))
                break
    return out


def main():
    ap = argparse.ArgumentParser(description='连板高度实时监控')
    ap.add_argument('--date', default='', help='截止交易日 YYYYMMDD')
    ap.add_argument('--markets', default='sh,sz')
    ap.add_argument('--min-boards', type=int, default=2)
    ap.add_argument('--out', default='')
    ap.add_argument('--notify', action='store_true')
    args = ap.parse_args()

    rows = scan(args.markets.split(','), int(args.date) if args.date else None,
                args.min_boards)
    rows.sort(key=lambda r: (-r['boards'], -r['gap']))

    print('=' * 108)
    print('连板高度监控  {}{}'.format(
        args.date or '最新', '  (最低 {} 板)'.format(args.min_boards)))
    print('=' * 108)
    print('{:<4}{:<8}{:<10}{:<5}{:>9}{:>9}{:>9}{:>9}{:>8}  {}'.format(
        '级', '代码', '名称', '连板', 'T0收盘', 'T+1开盘', 'T+1最低', 'T+1收盘',
        '高开%', '建议'))
    for r in rows:
        print('{:<4}{:<8}{:<10}{:<5}{:>9.2f}{:>9.2f}{:>9.2f}{:>9.2f}{:>8.1f}  {}'.format(
            r['level'], r['code'], (r['name'] or '')[:8], r['boards'],
            r['t0_close'], r['d1_open'], r['d1_low'], r['d1_close'],
            r['gap'], r['advice']))

    lv = Counter(r['level'] for r in rows)
    print()
    for k in ('A', 'B', 'C'):
        print('  {} 级: {} 只'.format(k, lv.get(k, 0)))
    if rows:
        print('  最高连板: {}板 ({})'.format(
            max(r['boards'] for r in rows),
            next(r['name'] for r in rows if r['boards'] == max(x['boards'] for x in rows))))

    if args.out:
        with open(args.out, 'w', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            w.writerow(['level', 'code', 'name', 'market', 'boards', 'signal_date',
                        'd1_date', 't0_close', 'd1_open', 'd1_high', 'd1_low',
                        'd1_close', 'gap%', 'advice'])
            for r in rows:
                w.writerow([r['level'], r['code'], r['name'], r['market'],
                            r['boards'], r['signal_date'], r['d1_date'],
                            '%.3f' % r['t0_close'], '%.3f' % r['d1_open'],
                            '%.3f' % r['d1_high'], '%.3f' % r['d1_low'],
                            '%.3f' % r['d1_close'], '%.2f' % r['gap'], r['advice']])
        print('\n已写入: %s' % args.out)

    if args.notify and lv.get('A'):
        msg = ' ｜ '.join('{} {} {}板'.format(r['code'], (r['name'] or '')[:4], r['boards'])
                         for r in rows if r['level'] == 'A')[:350]
        try:
            subprocess.run(['osascript', '-e',
                            'display notification "{}" with title "连板A级 {} 只"'.format(
                                msg.replace('"', "'"), lv['A'])],
                           check=False, timeout=10)
        except Exception:
            pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
