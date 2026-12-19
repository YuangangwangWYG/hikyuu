#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""连板高度分析：介入第几板胜率最高。

<b>问题</b>：打板时介入「第 N 连板」哪个位置的胜率最高？

<b>口径</b>
  · <b>连板高度</b>：T0 收盘时已连续涨停的天数（含 T0）。2 = 两连板。
  · <b>介入方式</b>：T+1 开盘买入（T0 收盘确认连板高度后，最早可成交的时点）
  · <b>卖出规则</b>：
      - 破板止损：T+1 盘中跌破 T0 收盘价（涨停板价）即卖
      - 持有 N 日：未破板则持有 N 个交易日
  · <b>交易成本</b>：佣金双边万 2.5（最低 5 元）+ 印花税千 1（卖出）+ 过户费十万 1（双边）

<b>输出</b>
  1. 各连板高度（T0 时的 boards）在不同持有期下的前瞻收益与胜率
  2. 「按连板高度介入」的胜率排名
  3. 分年度的对比（检验结论的跨周期稳健性）

用法：
    python3 limitup_boards_analysis.py --start 20200101 --end 20261218
    python3 limitup_boards_analysis.py --start 20200101 --top 5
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

HOLDS = [1, 2, 3, 5, 10, 20]


def limit_pct(code, name, dt=0):
    """涨停幅度。2020-08-24 起创业板/科创板才实行 20cm，之前都是 10%。"""
    if name and 'ST' in name.upper():
        return 5.0
    if code.startswith(('30', '301', '688')):
        # 创业板 2020-08-24 注册制生效；科创板 2019-07-22 开市即 20%
        if code.startswith('688'):
            return 20.0
        return 20.0 if dt >= 20200824 else 10.0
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


def cost_buy(amount):
    return max(amount * COMMISSION_RATE, MIN_COMMISSION) + amount * TRANSFER_FEE


def cost_sell(amount):
    return (max(amount * COMMISSION_RATE, MIN_COMMISSION)
            + amount * STAMP_TAX + amount * TRANSFER_FEE)


def find_signals(market_data, names):
    """找出所有连板事件。boards = T0 收盘时的连续涨停天数。"""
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
            out.append(dict(code=code, name=name, boards=boards, limit=lp,
                            date=dt, bars=rows, idx=i))
    return out


def forward(sig, holds=HOLDS):
    """T0 收盘价基准的前瞻收益（纯统计，不含成本）。"""
    rows = sig['bars']
    i = sig['idx']
    base = rows[i][4]
    out = {}
    for hd in holds:
        j = i + hd
        out[hd] = (rows[j][4] / base - 1) * 100 if (j < len(rows) and base) else None
    if i + 1 < len(rows):
        out['d1_open'] = (rows[i + 1][1] / base - 1) * 100
        out['d1_high'] = (rows[i + 1][2] / base - 1) * 100
        out['d1_low'] = (rows[i + 1][3] / base - 1) * 100
        out['d1_close'] = (rows[i + 1][4] / base - 1) * 100
        out['broke'] = rows[i + 1][3] < base
    else:
        out['d1_open'] = out['d1_high'] = out['d1_low'] = out['d1_close'] = None
        out['broke'] = None
    return out


def trade(sig, hold_days=3, use_break=True):
    """模拟一笔真实交易：T+1 开盘买，破板止损，否则持有 N 日。"""
    rows = sig['bars']
    i = sig['idx']
    if i + 1 >= len(rows):
        return None
    t0_close = rows[i][4]
    if is_one_word(rows, i + 1):
        return None   # 一字板买不到
    entry = rows[i + 1][1]
    if entry <= 0:
        return None

    last = min(i + 1 + hold_days, len(rows)) - 1
    exit_price, exit_idx, reason = None, None, ''
    for j in range(i + 1, last + 1):
        if use_break and rows[j][3] < t0_close:
            exit_price, exit_idx, reason = rows[j][4], j, 'T+{}破板'.format(j - i)
            break
    if exit_idx is None:
        exit_idx = last
        exit_price = rows[last][4]
        reason = '持有到期'

    shares = CAPITAL / entry
    fee = cost_buy(shares * entry) + cost_sell(shares * exit_price)
    net = shares * (exit_price - entry) - fee
    return dict(code=sig['code'], name=sig['name'], boards=sig['boards'],
                date=sig['date'], entry=entry, exit=exit_price,
                ret_pct=net / CAPITAL * 100, net=net, reason=reason,
                hold=exit_idx - i - 1)


def print_row(label, vals, holds=HOLDS):
    print('  {:<16}{:>8}'.format(label, len(vals)), end='')
    for hd in holds:
        v = sorted(x[hd] for x in vals if x.get(hd) is not None)
        if not v:
            print('{:>12}'.format('-'), end='')
        else:
            win = len([x for x in v if x > 0]) * 100.0 / len(v)
            print('{:>7.2f}/{:.0f}'.format(sum(v) / len(v), win), end='')
    print()


def print_table(title, groups, holds=HOLDS):
    print()
    print('=' * 110)
    print(title)
    print('=' * 110)
    print('  {:<16}{:>8}'.format('分组', '样本'), end='')
    for hd in holds:
        print('{:>12}'.format('{}日 均值/胜率'.format(hd)), end='')
    print()
    for label in sorted(groups, key=lambda x: (len(groups[x]), x), reverse=True):
        print_row(label, groups[label], holds)


def main():
    ap = argparse.ArgumentParser(description='连板高度与介入时机的胜率分析')
    ap.add_argument('--start', default='20200101')
    ap.add_argument('--end', default='20261218')
    ap.add_argument('--markets', default='sh,sz')
    ap.add_argument('--hold-days', type=int, default=3)
    ap.add_argument('--top', type=int, default=0, help='只输出胜率最高的前 N 个高度')
    ap.add_argument('--out', default='')
    args = ap.parse_args()

    names = load_names()
    print('=' * 110)
    print('连板高度分析（介入时点 = T+1 开盘）   {} ~ {}'.format(args.start, args.end))
    print('=' * 110)

    all_sig = []
    for mkt in args.markets.split(','):
        md = load_market(mkt, int(args.start), int(args.end))
        sigs = find_signals(md, names)
        print('{}: {} 只, 连板事件 {} 条'.format(mkt, len(md), len(sigs)))
        all_sig.extend(sigs)

    # 只保留还有 T+1 数据的
    all_sig = [s for s in all_sig if s['idx'] + 1 < len(s['bars'])]
    fwd = [forward(s) for s in all_sig]
    print('有效样本: {} 条'.format(len(all_sig)))

    # ── 一、按连板高度分层的纯前瞻收益 ──
    groups = defaultdict(list)
    for s, f in zip(all_sig, fwd):
        groups[s['boards']].append(f)
    print_table('一、按连板高度分层的 T+1 开盘买入后的前瞻收益（不含成本）',
                groups)

    # ── 二、含成本的策略回测（破板止损 + 持有 N 日）──
    print()
    print('=' * 110)
    print('二、含交易成本的策略回测（T+1 开盘买，破板止损，持有{}日）'.format(args.hold_days))
    print('=' * 110)
    trades = []
    for s in all_sig:
        t = trade(s, hold_days=args.hold_days)
        if t:
            trades.append(t)
    tg = defaultdict(list)
    for t in trades:
        tg[t['boards']].append(t)

    print('  {:<12}{:>8}{:>12}{:>12}{:>12}{:>12}{:>12}'.format(
        '连板高度', '交易数', '均值%', '中位%', '胜率%', '最佳%', '最差%'))
    rank = []
    for b in sorted(tg):
        v = sorted(x['ret_pct'] for x in tg[b])
        win = len([x for x in v if x > 0]) * 100.0 / len(v)
        print('  {:<12}{:>8}{:>12.2f}{:>12.2f}{:>12.1f}{:>12.1f}{:>12.1f}'.format(
            '{}板'.format(b), len(v), sum(v) / len(v), v[len(v) // 2], win, v[-1], v[0]))
        rank.append((b, len(v), sum(v) / len(v), win))
    print()
    print('  按胜率排名:')
    for b, n, mean, win in sorted(rank, key=lambda x: -x[3]):
        print('    {}板  胜率 {:5.1f}%  均值 {:6.2f}%  样本 {}'.format(b, win, mean, n))

    # ── 三、破板 vs 未破板 ──
    print()
    print('=' * 110)
    print('三、破板与否的分布（按连板高度）')
    print('=' * 110)
    for b in sorted(groups):
        if b < 2:
            continue
        g = groups[b]
        brk = [f for f in g if f.get('broke')]
        hold = [f for f in g if f.get('broke') is False]
        s = '  {}板: '.format(b)
        s += '破板 {} 只({:.0f}%), '.format(len(brk), len(brk) * 100.0 / len(g)) if g else ''
        if brk:
            v = sorted(x[3] for x in brk if x.get(3) is not None)
            s += '破板组3日均值 {:.2f}%  '.format(sum(v) / len(v))
        if hold:
            v = sorted(x[3] for x in hold if x.get(3) is not None)
            s += '守住组3日均值 {:.2f}%'.format(sum(v) / len(v))
        print(s)

    # ── 四、分年度对比 ──
    print()
    print('=' * 110)
    print('四、分年度的连板高度胜率（检验跨周期稳健性）')
    print('=' * 110)
    years = sorted(set(s['date'] // 10000 for s in all_sig))
    for y in years:
        yt = [t for t in trades if t['date'] // 10000 == y]
        if len(yt) < 30:
            continue
        yg = defaultdict(list)
        for t in yt:
            yg[t['boards']].append(t)
        print('  {} 年 ({} 笔):'.format(y, len(yt)))
        for b in sorted(yg):
            v = sorted(x['ret_pct'] for x in yg[b])
            win = len([x for x in v if x > 0]) * 100.0 / len(v)
            print('    {}板: {:4d} 笔  均值 {:6.2f}%  胜率 {:5.1f}%'.format(
                b, len(v), sum(v) / len(v), win))

    # ── 五、最优介入高度 ──
    print()
    print('=' * 110)
    print('五、结论：介入第几板胜率最高')
    print('=' * 110)
    if rank:
        best_win = max(rank, key=lambda x: x[3])
        best_mean = max(rank, key=lambda x: x[2])
        print('  胜率最高: {}板  胜率 {:.1f}%  均值 {:.2f}%  样本 {}'.format(
            best_win[0], best_win[3], best_win[2], best_win[1]))
        print('  均值最高: {}板  胜率 {:.1f}%  均值 {:.2f}%  样本 {}'.format(
            best_mean[0], best_mean[3], best_mean[2], best_mean[1]))
        # 只看样本量足够的
        solid = [r for r in rank if r[1] >= 100]
        if solid:
            bw = max(solid, key=lambda x: x[3])
            bm = max(solid, key=lambda x: x[2])
            print('  (样本≥100) 胜率最高: {}板 {:.1f}%   均值最高: {}板 {:.2f}%'.format(
                bw[0], bw[3], bm[0], bm[2]))

    # ── 导出明细 ──
    if args.out:
        import csv
        with open(args.out, 'w', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            w.writerow(['code', 'name', 'date', 'boards', 'entry', 'exit',
                        'hold', 'ret_pct', 'reason'])
            for t in trades:
                w.writerow([t['code'], t['name'], t['date'], t['boards'],
                            '%.3f' % t['entry'], '%.3f' % t['exit'], t['hold'],
                            '%.2f' % t['ret_pct'], t['reason']])
        print('\n明细已写入: {}（{} 笔）'.format(args.out, len(trades)))

    return 0


if __name__ == '__main__':
    sys.exit(main())
