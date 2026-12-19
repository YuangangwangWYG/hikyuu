#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""两连板实时监控信号。

<b>监控口径</b>
  在每个交易日收盘后扫描全市场，找出当日（或近期）出现<b>两连板</b>的股票，
  并给出可执行的操作建议。

<b>信号分级</b>（依据 backtest_two_limitup.py 的回测结论）
  · <b>A 级（可买）</b>：T+1 高开 > 3% 且盘中回撤守住 T0 收盘价
    → 次日仍有 5.73%（高开组）/ 9.53%（守价组）的超额
  · <b>B 级（观察）</b>：T+1 平开或小高开（0~3%），且盘中守住 T0 收盘价
  · <b>C 级（回避）</b>：T+1 低开，或盘中跌破 T0 收盘价（破板）
    → 破板组的 10 日均值为 -9.22%，是最差的分组

<b>输出</b>：CSV + 终端表格 + 可选的 macOS 通知

用法：
    # 扫描今日（用本地日线的最后一个交易日）
    python3 two_limitup_monitor.py

    # 指定日期
    python3 two_limitup_monitor.py --date 20261218

    # 推送通知
    python3 two_limitup_monitor.py --notify
"""
import argparse
import csv
import os
import sqlite3
import subprocess
import sys

import h5py

BASE = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
PRICE_SCALE = 1000.0
DAY_DIV = 10000


def limit_pct(code, name):
    if name and 'ST' in name.upper():
        return 5.0
    if code.startswith(('30', '301', '688')):
        return 20.0
    return 10.0


def load_names():
    out = {}
    try:
        conn = sqlite3.connect('file:%s/stock.db?mode=ro' % BASE, uri=True)
        # 表名是 Stock（首字母大写），SQLite 的表名不区分大小写但要用真实名字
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
    return l > 0 and abs(h - l) < 1e-9 and abs(c - h) < 1e-9


def classify(rows, i, name, lp):
    """给两连板信号分级。返回 None（无法分级）或 dict。"""
    if i + 1 >= len(rows):
        return None
    t0_close = rows[i][4]
    nxt = rows[i + 1]
    boards = 2
    j = i - 2
    while j >= 1 and is_limit(rows, j, lp):
        boards += 1
        j -= 1

    gap = (nxt[1] / t0_close - 1) * 100
    broke = nxt[3] < t0_close

    if broke:
        level = 'C'
        advice = '破板（T+1 最低 {} 跌破 T0 收盘 {:.2f}）→ 回避'.format(
            nxt[3], t0_close)
    elif gap > 3:
        level = 'A'
        advice = '高开 {:.1f}% 且守住 T0 收盘 → 可在 T+1 开盘买入'.format(gap)
    elif gap > 0:
        level = 'B'
        advice = '小幅高开 {:.1f}% 且守住 T0 收盘 → 观察/小仓位'.format(gap)
    else:
        level = 'C'
        advice = '低开 {:.1f}% → 回避'.format(gap)

    return dict(
        level=level, advice=advice,
        boards=boards, t0_close=t0_close, gap=gap, broke=broke,
        d1_open=nxt[1], d1_high=nxt[2], d1_low=nxt[3], d1_close=nxt[4])


def scan(markets, end_dt=None):
    names = load_names()
    out = []
    for mkt in markets:
        md = load_market(mkt, end_dt)
        for code, rows in md.items():
            name = names.get(code, '')
            lp = limit_pct(code, name)
            n = len(rows)
            # T0 是最后一个有 T+1 数据的涨停对（n-2, n-1）
            for i in range(n - 1, max(1, n - 4), -1):
                if not is_limit(rows, i, lp) or not is_limit(rows, i - 1, lp):
                    continue
                r = classify(rows, i, name, lp)
                if r is None:
                    continue
                r.update(code=code, name=name, market=mkt, limit=lp,
                         signal_date=rows[i][0], d1_date=rows[i + 1][0],
                         last_date=rows[-1][0])
                out.append(r)
                break
    return out


def main():
    ap = argparse.ArgumentParser(description='两连板监控信号')
    ap.add_argument('--date', default='', help='截止交易日 YYYYMMDD（默认最新）')
    ap.add_argument('--markets', default='sh,sz')
    ap.add_argument('--out', default='')
    ap.add_argument('--notify', action='store_true')
    args = ap.parse_args()

    end_dt = int(args.date) if args.date else None
    rows = scan(args.markets.split(','), end_dt)

    print('=' * 104)
    print('两连板监控信号  {}'.format(args.date or '最新'))
    print('=' * 104)
    print('{:<6}{:<8}{:<10}{:<4}{:>9}{:>9}{:>9}{:>9}{:>7}  {}'.format(
        '代码', '名称', '信号日', '连板', 'T0收盘', 'T+1开盘', 'T+1最低',
        'T+1收盘', '高开%', '建议'))
    for r in sorted(rows, key=lambda x: (x['level'], -(x['gap']))):
        print('{:<6}{:<8}{:<10}{:<4}{:>9.2f}{:>9.2f}{:>9.2f}{:>9.2f}{:>7.1f}  [{}] {}'.format(
            r['code'], (r['name'] or '')[:8], str(r['signal_date']),
            r['boards'], r['t0_close'], r['d1_open'], r['d1_low'], r['d1_close'],
            r['gap'], r['level'], r['advice']))

    by_level = {}
    for r in rows:
        by_level.setdefault(r['level'], []).append(r)
    print()
    for lv in ('A', 'B', 'C'):
        g = by_level.get(lv, [])
        print('  {} 级: {} 只'.format(lv, len(g)))

    if args.out:
        with open(args.out, 'w', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            w.writerow(['code', 'name', 'market', 'level', 'advice', 'boards',
                        'signal_date', 'd1_date', 't0_close', 'd1_open',
                        'd1_high', 'd1_low', 'd1_close', 'gap%'])
            for r in rows:
                w.writerow([r['code'], r['name'], r['market'], r['level'],
                            r['advice'], r['boards'], r['signal_date'],
                            r['d1_date'], '%.3f' % r['t0_close'],
                            '%.3f' % r['d1_open'], '%.3f' % r['d1_high'],
                            '%.3f' % r['d1_low'], '%.3f' % r['d1_close'],
                            '%.2f' % r['gap']])
        print('\n已写入: %s' % args.out)

    if args.notify and by_level.get('A'):
        msg = ' ｜ '.join('{} {} 高开{:.1f}%'.format(
            r['code'], (r['name'] or '')[:4], r['gap'])
            for r in by_level['A'][:8])
        try:
            subprocess.run(['osascript', '-e',
                            'display notification "{}" with title "两连板A级信号 {} 只"'.format(
                                msg.replace('"', "'"), len(by_level['A']))],
                           check=False, timeout=10)
        except Exception:
            pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
