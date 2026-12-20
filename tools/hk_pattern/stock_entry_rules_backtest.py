#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""个股买入条件回测：在指定股票的历史上验证买卖规则。

<b>与 stock_probability_backtest.py 的分工</b>
  · 前者回答「当前形态的上涨概率是多少」
  · 本脚本回答「按某个买入条件，历史上的实际收益是多少」

<b>交易模型</b>
  买入：信号日次日开盘（涨停板上买不到）
  卖出：
    · 'hold'  持有 N 日
    · 'break' 盘中跌破信号日收盘价即卖（破板止损）
    · 'stop'  收盘跌破信号日收盘价×(1+X%)
  成本：佣金双边万 2.5（最低 5 元）+ 印花税千 1（卖出）+ 过户费十万 1（双边）

用法：
    python3 stock_entry_rules_backtest.py sz300608
    python3 stock_entry_rules_backtest.py sz300608 --pattern limitup
"""
import argparse
import sqlite3
import sys

import h5py

BASE = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
PRICE_SCALE = 1000.0
DAY_DIV = 10000

COMMISSION_RATE = 0.00025
STAMP_TAX = 0.001
TRANSFER_FEE = 0.00001
MIN_COMMISSION = 5.0
CAPITAL = 100000.0


def load_day(code, market):
    path = '%s/%s_day.h5' % (BASE, market)
    pure = code[2:] if code[:2].lower() == market.lower() else code
    with h5py.File(path, 'r') as f:
        node = f['data'].get(market.upper() + pure)
        if node is None:
            return []
        a = node[:]
    n = len(a)
    return [(int(a['datetime'][i]) // DAY_DIV,
             float(a['openPrice'][i]) / PRICE_SCALE,
             float(a['highPrice'][i]) / PRICE_SCALE,
             float(a['lowPrice'][i]) / PRICE_SCALE,
             float(a['closePrice'][i]) / PRICE_SCALE,
             float(a['transCount'][i])) for i in range(n)]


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


def cost_buy(a):
    return max(a * COMMISSION_RATE, MIN_COMMISSION) + a * TRANSFER_FEE


def cost_sell(a):
    return max(a * COMMISSION_RATE, MIN_COMMISSION) + a * STAMP_TAX + a * TRANSFER_FEE


def boards_of(rows, limit_pct=0.197, tol=0.3):
    """每根 bar 的连板数。"""
    n = len(rows)
    b = [0] * n
    for i in range(1, n):
        if rows[i][4] / rows[i - 1][4] - 1 >= limit_pct - tol / 100:
            b[i] = b[i - 1] + 1
    return b


def is_one_word(rows, i):
    h, l, c = rows[i][2], rows[i][3], rows[i][4]
    return abs(h - l) < 1e-9 and abs(c - h) < 1e-9


def simulate(rows, i, rule='hold', hold_days=3, stop_pct=-5.0):
    """信号日 i → 次日开盘买入。返回交易 dict 或 None。"""
    n = len(rows)
    if i + 1 >= n:
        return None
    if is_one_word(rows, i + 1):
        return None
    sig_close = rows[i][4]
    entry = rows[i + 1][1]
    if entry <= 0:
        return None

    last = min(i + 1 + hold_days, n) - 1
    exit_price, exit_idx, reason = None, None, ''
    if rule == 'hold':
        exit_idx, exit_price, reason = last, rows[last][4], '持有到期'
    elif rule == 'break':
        for j in range(i + 1, last + 1):
            if rows[j][3] < sig_close:
                exit_idx, exit_price, reason = j, rows[j][4], 'T+{}破板'.format(j - i)
                break
        if exit_idx is None:
            exit_idx, exit_price, reason = last, rows[last][4], '持有到期'
    elif rule == 'stop':
        stop = sig_close * (1 + stop_pct / 100)
        for j in range(i + 1, last + 1):
            if rows[j][4] < stop:
                exit_idx, exit_price, reason = j, rows[j][4], 'T+{}止损'.format(j - i)
                break
        if exit_idx is None:
            exit_idx, exit_price, reason = last, rows[last][4], '持有到期'
    else:
        return None

    if exit_price <= 0:
        return None
    shares = CAPITAL / entry
    fee = cost_buy(shares * entry) + cost_sell(shares * exit_price)
    net = shares * (exit_price - entry) - fee
    return dict(entry=entry, exit=exit_price, ret=net / CAPITAL * 100,
                reason=reason, date=rows[i][0], exit_date=rows[exit_idx][0],
                hold=exit_idx - i - 1,
                gap=(entry / sig_close - 1) * 100)


def summarize(trades, title):
    print('\n  {}'.format(title))
    if not trades:
        print('    无交易')
        return
    v = sorted(t['ret'] for t in trades)
    wins = len([x for x in v if x > 0])
    print('    {:<8}{:>8}{:>10}{:>10}{:>10}{:>10}{:>10}'.format(
        '持有', '交易数', '均值%', '中位%', '胜率%', '最佳%', '最差%'))
    for hd in sorted(set(t['hold'] for t in trades)):
        g = sorted(t['ret'] for t in trades if t['hold'] == hd)
        print('    {:<8}{:>8}{:>10.2f}{:>10.2f}{:>10.1f}{:>10.2f}{:>10.2f}'.format(
            '{}日'.format(hd), len(g), sum(g) / len(g), g[len(g) // 2],
            len([x for x in g if x > 0]) * 100.0 / len(g), g[-1], g[0]))
    print('    {:<8}{:>8}{:>10.2f}{:>10.2f}{:>10.1f}{:>10.2f}{:>10.2f}'.format(
        '合计', len(v), sum(v) / len(v), v[len(v) // 2],
        wins * 100.0 / len(v), v[-1], v[0]))


def main():
    ap = argparse.ArgumentParser(description='个股买入条件回测')
    ap.add_argument('code')
    ap.add_argument('--market', default='')
    ap.add_argument('--hold-days', type=int, default=3)
    ap.add_argument('--stop-pct', type=float, default=-5.0)
    args = ap.parse_args()

    code = args.code
    market = args.market or ('sh' if code.startswith(('60', '68')) else
                             ('bj' if code.startswith(('4', '8', '92')) else 'sz'))
    if code[:2].lower() in ('sh', 'sz', 'bj'):
        code = code[2:]
    names = load_names()
    rows = load_day(code, market)
    if not rows:
        print('no data')
        return 1

    n = len(rows)
    boards = boards_of(rows)
    print('=' * 100)
    print('{} ({})   {} ~ {}   {} 根日K'.format(
        names.get(code, ''), code, rows[0][0], rows[-1][0], n))
    print('=' * 100)

    # 信号样本：涨停日
    zt = [i for i in range(n - 1) if boards[i] >= 1]
    print('\n涨停样本: {} 次'.format(len(zt)))

    # ── 规则组合 ──
    print('\n【一】买入条件 × 卖出规则的收益（T+1 开盘买入，含成本）')
    rules = []
    for label, filt in (
            ('无条件', lambda i: True),
            ('次日守住T0收盘', lambda i: rows[i + 1][3] >= rows[i][4]),
            ('次日破板', lambda i: rows[i + 1][3] < rows[i][4]),
            ('次日高开>3%', lambda i: rows[i + 1][1] / rows[i][4] - 1 > 0.03),
            ('次日守住+高开>3%', lambda i: (rows[i + 1][3] >= rows[i][4]
                                      and rows[i + 1][1] / rows[i][4] - 1 > 0.03)),
            ('次日守住+高开0~3%', lambda i: (rows[i + 1][3] >= rows[i][4]
                                       and 0 <= rows[i + 1][1] / rows[i][4] - 1 <= 0.03)),
    ):
        for srule, slabel, hd in (
                ('hold', '持有{}日'.format(args.hold_days), args.hold_days),
                ('break', '破板止损', args.hold_days),
                ('stop', '破-5%收盘止损', args.hold_days),
                ('hold', '持有5日', 5),
        ):
            trades = []
            for i in zt:
                if not filt(i):
                    continue
                t = simulate(rows, i, srule, hd, args.stop_pct)
                if t:
                    trades.append(t)
            rules.append((label, slabel, trades))

    print('  {:<20}{:<14}{:>8}{:>10}{:>10}{:>10}'.format(
        '买入条件', '卖出规则', '交易数', '均值%', '中位%', '胜率%'))
    for label, slabel, trades in rules:
        if not trades:
            print('  {:<20}{:<14}{:>8}'.format(label, slabel, 0))
            continue
        v = sorted(t['ret'] for t in trades)
        win = len([x for x in v if x > 0]) * 100.0 / len(v)
        print('  {:<20}{:<14}{:>8}{:>10.2f}{:>10.2f}{:>10.1f}'.format(
            label, slabel, len(v), sum(v) / len(v), v[len(v) // 2], win))

    # ── 持有期对比（次日守住）──
    print('\n【二】持有期对比（买入条件：次日守住T0收盘）')
    print('  {:<12}{:>8}{:>10}{:>10}{:>10}'.format(
        '持有日', '交易数', '均值%', '中位%', '胜率%'))
    for hd in (1, 2, 3, 5, 10, 20):
        trades = []
        for i in zt:
            if rows[i + 1][3] < rows[i][4]:
                continue
            t = simulate(rows, i, 'hold', hd, args.stop_pct)
            if t:
                trades.append(t)
        if not trades:
            continue
        v = sorted(t['ret'] for t in trades)
        win = len([x for x in v if x > 0]) * 100.0 / len(v)
        print('  {:<12}{:>8}{:>10.2f}{:>10.2f}{:>10.1f}'.format(
            '{}日'.format(hd), len(v), sum(v) / len(v), v[len(v) // 2], win))

    # ── 详细交易记录 ──
    print('\n【三】次日守住条件下的全部交易明细')
    print('  {:<10}{:>9}{:>9}{:>9}{:>9}{:>9}  {}'.format(
        '信号日', 'T0收盘', 'T+1开盘', '高开%', '卖出价', '收益%', '原因'))
    for i in zt:
        if rows[i + 1][3] < rows[i][4]:
            continue
        t = simulate(rows, i, 'break', args.hold_days, args.stop_pct)
        if not t:
            continue
        print('  {:<10}{:>9.2f}{:>9.2f}{:>9.1f}{:>9.2f}{:>9.2f}  {}'.format(
            t['date'], rows[i][4], t['entry'], t['gap'], t['exit'], t['ret'],
            t['reason']))

    return 0


if __name__ == '__main__':
    sys.exit(main())
