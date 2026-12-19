#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""连板高度的策略矩阵：介入第几板 + 什么买卖规则最优。

<b>要回答的问题</b>
  1. 介入第 N 连板（T+1 开盘买入）的收益与胜率，按 N 分层
  2. 最优的卖出规则（固定持有 / 破板止损 / 破板止损+持有兜底）
  3. 最优的持有期
  4. 结论的跨年度稳健性

<b>口径说明</b>
  · 收益基准是<b>实际买入价</b>（T+1 开盘），不是 T0 收盘价 ——
    高连板的 T+1 往往大幅高开，若用 T0 收盘作基准会高估收益
  · 交易成本：佣金双边万 2.5（最低 5 元）+ 印花税千 1（卖出）+ 过户费十万 1（双边）
  · 一字板买不到，剔除

用法：
    python3 limitup_boards_matrix.py --start 20200101 --end 20261218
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


def limit_pct(code, name, dt=0):
    """涨停幅度。创业板 2020-08-24 注册制后才是 20cm。"""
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
    """所有连板事件。boards = T0 收盘时的连续涨停天数。"""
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


def simulate(sig, rule, hold_days):
    """模拟一笔交易（买入 = T+1 开盘）。

    rule: 'hold'      固定持有 hold_days 日
          'break'     破板即卖（盘中跌破 T0 收盘价），否则持有到期
          'break1'    只在 T+1 破板则卖，否则持有到期（不追后续破板）
    """
    rows = sig['bars']
    i = sig['idx']
    if i + 1 >= len(rows):
        return None
    if is_one_word(rows, i + 1):
        return None
    t0_close = rows[i][4]
    entry = rows[i + 1][1]
    if entry <= 0:
        return None

    # T+1 是否破板（这是最有区分度的分组变量，单独记录）
    broke_d1 = rows[i + 1][3] < t0_close

    last = min(i + 1 + hold_days, len(rows)) - 1
    exit_price, exit_idx, reason = None, None, ''
    for j in range(i + 1, last + 1):
        broke = rows[j][3] < t0_close
        if rule == 'break' and broke:
            exit_price, exit_idx, reason = rows[j][4], j, 'T+{}破板'.format(j - i)
            break
        if rule == 'break1' and j == i + 1 and broke:
            exit_price, exit_idx, reason = rows[j][4], j, 'T+1破板'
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
                hold=exit_idx - i - 1, broke_d1=broke_d1,
                gap=(entry / t0_close - 1) * 100)


def print_matrix(title, groups, min_n=30):
    print()
    print('=' * 112)
    print(title)
    print('=' * 112)
    print('  {:<10}{:>8}{:>11}{:>11}{:>11}{:>11}{:>12}'.format(
        '连板高度', '交易数', '均值%', '中位%', '胜率%', '高开均值%', '最差%'))
    for b in sorted(groups):
        g = groups[b]
        if len(g) < min_n:
            continue
        v = sorted(x['ret_pct'] for x in g)
        win = len([x for x in v if x > 0]) * 100.0 / len(v)
        gaps = [x['gap'] for x in g]
        print('  {:<10}{:>8}{:>11.2f}{:>11.2f}{:>11.1f}{:>11.2f}{:>12.1f}'.format(
            '{}板'.format(b), len(g), sum(v) / len(v), v[len(v) // 2], win,
            sum(gaps) / len(gaps), v[0]))


def main():
    ap = argparse.ArgumentParser(description='连板高度的策略矩阵')
    ap.add_argument('--start', default='20200101')
    ap.add_argument('--end', default='20261218')
    ap.add_argument('--markets', default='sh,sz')
    ap.add_argument('--min-n', type=int, default=30)
    ap.add_argument('--out', default='')
    args = ap.parse_args()

    names = load_names()
    print('=' * 112)
    print('连板高度策略矩阵   {} ~ {}   (T+1 开盘买入，含交易成本)'.format(
        args.start, args.end))
    print('=' * 112)

    all_sig = []
    for mkt in args.markets.split(','):
        md = load_market(mkt, int(args.start), int(args.end))
        sigs = find_signals(md, names)
        print('{}: {} 只, 连板事件 {} 条'.format(mkt, len(md), len(sigs)))
        all_sig.extend(sigs)
    all_sig = [s for s in all_sig if s['idx'] + 1 < len(s['bars'])]
    print('有效样本: {} 条'.format(len(all_sig)))

    # ── 一、持有期 × 卖出规则的矩阵 ──
    for rule in ('hold', 'break1', 'break'):
        for hd in (1, 2, 3, 5, 10):
            groups = defaultdict(list)
            for s in all_sig:
                t = simulate(s, rule, hd)
                if t:
                    groups[t['boards']].append(t)
            rname = {'hold': '固定持有', 'break1': 'T+1破板即卖',
                     'break': '任意日破板即卖'}[rule]
            print_matrix('规则「{}」+ 持有{}日'.format(rname, hd), groups, args.min_n)

    # ── 二、最优规则下各高度的汇总 ──
    print()
    print('=' * 112)
    print('汇总：不同持有期下，各连板高度的最优表现')
    print('=' * 112)
    for hd in (2, 3, 5, 10):
        groups = defaultdict(list)
        for s in all_sig:
            t = simulate(s, 'hold', hd)
            if t:
                groups[t['boards']].append(t)
        line = '  持有{}日(纯持有): '.format(hd)
        for b in sorted(groups):
            if len(groups[b]) < args.min_n:
                continue
            v = [x['ret_pct'] for x in groups[b]]
            win = len([x for x in v if x > 0]) * 100.0 / len(v)
            line += '{}板 {:.1f}%/{:.2f}%  '.format(b, win, sum(v) / len(v))
        print(line)

    # ── 三、跨年度稳健性（最优规则）──
    print()
    print('=' * 112)
    print('跨年度稳健性：固定持有3日，各高度的分年度胜率')
    print('=' * 112)
    trades = []
    for s in all_sig:
        t = simulate(s, 'hold', 3)
        if t:
            trades.append(t)
    years = sorted(set(t['date'] // 10000 for t in trades))
    heights = sorted(set(t['boards'] for t in trades))
    show_heights = [b for b in heights
                    if len([t for t in trades if t['boards'] == b]) >= args.min_n]
    print('  {:<8}'.format('年份'), end='')
    for b in show_heights:
        print('{:>10}'.format('{}板'.format(b)), end='')
    print()
    for y in years:
        yt = [t for t in trades if t['date'] // 10000 == y]
        print('  {:<8}'.format(y), end='')
        for b in show_heights:
            v = [x['ret_pct'] for x in yt if x['boards'] == b]
            if len(v) < 5:
                print('{:>10}'.format('-'), end='')
            else:
                win = len([x for x in v if x > 0]) * 100.0 / len(v)
                print('{:>10}'.format('{:.0f}%'.format(win)), end='')
        print()

    # ── 四、结论 ──
    print()
    print('=' * 112)
    print('结论')
    print('=' * 112)
    groups = defaultdict(list)
    for s in all_sig:
        t = simulate(s, 'hold', 3)
        if t:
            groups[t['boards']].append(t)
    solid = [(b, g) for b, g in groups.items() if len(g) >= args.min_n]
    if solid:
        best_win = max(solid, key=lambda x: len(
            [y for y in x[1] if y['ret_pct'] > 0]) / len(x[1]))
        best_mean = max(solid, key=lambda x: sum(y['ret_pct'] for y in x[1]) / len(x[1]))
        for label, (b, g) in (('胜率最高', best_win), ('均值最高', best_mean)):
            v = sorted(y['ret_pct'] for y in g)
            win = len([x for x in v if x > 0]) * 100.0 / len(v)
            print('  {}: {}板  胜率 {:.1f}%  均值 {:.2f}%  样本 {}'.format(
                label, b, win, sum(v) / len(v), len(g)))
        print()
        print('  各高度（持有3日）:')
        for b, g in sorted(solid):
            v = sorted(y['ret_pct'] for y in g)
            win = len([x for x in v if x > 0]) * 100.0 / len(v)
            gaps = [y['gap'] for y in g]
            brk = len([y for y in g if y['broke_d1']]) * 100.0 / len(g)
            # 样本集中度：最大的一只股票占多少样本
            from collections import Counter
            top = Counter(y['code'] for y in g).most_common(1)
            print('    {}板: {:5d} 笔  胜率 {:5.1f}%  均值 {:6.2f}%  '
                  'T+1高开 {:5.2f}%  T+1破板率 {:4.1f}%  最大单票占比 {:4.1f}% ({})'.format(
                      b, len(g), win, sum(v) / len(v), sum(gaps) / len(gaps), brk,
                      top[0][1] * 100.0 / len(g) if top else 0, top[0][0] if top else '-'))

        # ── 五、样本集中度检查 ──
        print()
        print('=' * 112)
        print('样本集中度检查（高连板信号往往由少数妖股贡献）')
        print('=' * 112)
        for b, g in sorted(solid):
            if b < 8:
                continue
            cnt = Counter(y['code'] for y in g)
            top5 = cnt.most_common(5)
            tot5 = sum(c for _, c in top5)
            print('  {}板 ({} 笔): 前5大个股贡献 {:.1f}%'.format(
                b, len(g), tot5 * 100.0 / len(g)))
            for code, n in top5:
                nm = next((y['name'] for y in g if y['code'] == code), '')
                sub = [y['ret_pct'] for y in g if y['code'] == code]
                print('      {} {:<8} {:4d} 笔  均值 {:6.2f}%'.format(
                    code, nm, n, sum(sub) / len(sub)))

    if args.out:
        import csv
        with open(args.out, 'w', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            w.writerow(['code', 'name', 'date', 'boards', 'entry', 'exit',
                        'hold', 'gap%', 'ret_pct', 'reason'])
            for t in trades:
                w.writerow([t['code'], t['name'], t['date'], t['boards'],
                            '%.3f' % t['entry'], '%.3f' % t['exit'], t['hold'],
                            '%.2f' % t['gap'], '%.2f' % t['ret_pct'], t['reason']])
        print('\n明细已写入: {}（{} 笔）'.format(args.out, len(trades)))

    return 0


if __name__ == '__main__':
    sys.exit(main())
