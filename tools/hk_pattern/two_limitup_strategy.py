#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""两连板的买卖点策略回测（贴近真实交易）。

<b>交易的现实约束</b>
  1. T0（第二个涨停日）收盘才能确认两连板，且涨停板上<b>买不到</b>
     → 最早的买入点是 <b>T+1 开盘</b>
  2. T+1 若一字涨停（开=高=低=涨停价），同样<b>买不到</b>，必须剔除
  3. 涨停股的卖出需要在<b>盘中</b>决策，故规则要能盘中执行

<b>候选规则</b>
  买：T+1 开盘买入
  卖（盘中可执行）：
    · 破板止损：T+1 盘中跌破 T0 收盘价（涨停板价）→ 立即卖出
    · 收盘确认：T+1 收盘价 < T0 收盘价 → T+1 尾盘卖出
    · 固定持有：持有 N 个交易日
    · 止损线：收盘价跌破 T0 收盘价 × (1+X%) → 卖出

用法：
    python3 two_limitup_strategy.py --start 20260101 --end 20261218
"""
import argparse
import os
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


def limit_pct(code, name):
    if name and 'ST' in name.upper():
        return 5.0
    if code.startswith(('30', '301', '688')):
        return 20.0
    return 10.0


def load_names():
    import sqlite3
    out = {}
    try:
        conn = sqlite3.connect('file:%s/stock.db?mode=ro' % BASE, uri=True)
        for row in conn.execute('select code, name from stock'):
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
            if n == 0:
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
            if rows:
                out[code[2:]] = rows
    return out


def is_limit(rows, i, lp):
    return i >= 1 and rows[i][4] / rows[i - 1][4] - 1 >= (lp - 0.3) / 100.0


def find_signals(market_data, names):
    out = []
    for code, rows in market_data.items():
        name = names.get(code, '')
        lp = limit_pct(code, name)
        for i in range(2, len(rows)):
            if not is_limit(rows, i, lp) or not is_limit(rows, i - 1, lp):
                continue
            boards = 2
            j = i - 2
            while j >= 1 and is_limit(rows, j, lp):
                boards += 1
                j -= 1
            out.append(dict(code=code, name=name, boards=boards, limit=lp,
                            bars=rows, idx=i))
    return out


def features(sig):
    rows = sig['bars']
    i = sig['idx']
    d0 = rows[i]
    prev = rows[i - 1]

    vol_ratio = None
    if i >= 5:
        avg5 = sum(r[5] for r in rows[i - 5:i]) / 5.0
        if avg5 > 0:
            vol_ratio = d0[5] / avg5

    rng = d0[2] - d0[3]
    seal_pos = (d0[4] - d0[3]) / rng if rng > 0 else None

    return dict(
        vol_ratio=vol_ratio, seal_pos=seal_pos,
        t0_close=d0[4], t0_high=d0[2], t0_low=d0[3], t0_open=d0[1],
        boards=sig['boards'],
        new_high=d0[4] > prev[2],
        # T0 相对前一日的涨幅（T0 是加速还是减速）
        d1_chg=(prev[4] / rows[i - 2][4] - 1) * 100 if i >= 2 else None)


def cost_buy(amount):
    return max(amount * COMMISSION_RATE, MIN_COMMISSION) + amount * TRANSFER_FEE


def cost_sell(amount):
    return (max(amount * COMMISSION_RATE, MIN_COMMISSION)
            + amount * STAMP_TAX + amount * TRANSFER_FEE)


def is_one_word(rows, i, lp):
    """T+1 是否一字板（开=高=低=收，买不到）。"""
    h, l, c = rows[i][2], rows[i][3], rows[i][4]
    # 一字：最高=最低，且收盘=最高
    return abs(h - l) < 1e-9 and abs(c - h) < 1e-9


def simulate(sig, sell_rule, hold_days=3, stop_pct=-5.0, entry='open'):
    """模拟一笔交易，返回 None（不可交易）或结果 dict。

    sell_rule: 'close1'    T+1 收盘卖出
               'break'     盘中跌破 T0 收盘价即卖（按收盘价成交，避免用最低价的
                           极端假设；真实盘中可在破板瞬间成交）
               'hold'      持有 hold_days 日
               'stop'      收盘跌破 T0 收盘价×(1+stop_pct) 即卖
               'break_hold' 盘中破板卖出，否则持有 hold_days 日
    entry: 'open'（T+1 开盘）/ 'close1'（T+1 收盘确认后买）
    """
    rows = sig['bars']
    i = sig['idx']
    if i + 1 >= len(rows):
        return None

    feat = features(sig)
    t0_close = feat['t0_close']
    nxt = rows[i + 1]

    # 一字板买不到
    if is_one_word(rows, i + 1, sig['limit']):
        return None

    if entry == 'open':
        entry_price = nxt[1]
        entry_idx = i + 1
    elif entry == 'close1':
        entry_price = nxt[4]
        entry_idx = i + 1
    else:
        return None
    if entry_price <= 0:
        return None

    exit_price = None
    exit_idx = None
    exit_reason = ''

    if sell_rule == 'close1':
        exit_price = nxt[4]
        exit_idx = i + 1
        exit_reason = 'T+1收盘'
    elif sell_rule == 'break':
        # 盘中跌破 T0 收盘价 → 按当日收盘价成交（保守但真实）
        if nxt[3] < t0_close:
            exit_price = nxt[4]
            exit_idx = i + 1
            exit_reason = 'T+1破板'
        else:
            exit_price = nxt[4]
            exit_idx = i + 1
            exit_reason = 'T+1收盘(未破板)'
    elif sell_rule in ('hold', 'stop', 'break_hold'):
        stop = t0_close * (1 + stop_pct / 100.0)
        last = min(i + 1 + hold_days, len(rows)) - 1
        for j in range(i + 1, last + 1):
            if sell_rule == 'break_hold' and rows[j][3] < t0_close:
                exit_price = rows[j][4]
                exit_idx = j
                exit_reason = 'T+{}破板'.format(j - i)
                break
            if sell_rule == 'stop' and rows[j][4] < stop:
                exit_price = rows[j][4]
                exit_idx = j
                exit_reason = 'T+{}止损'.format(j - i)
                break
        if exit_idx is None:
            exit_idx = last
            exit_price = rows[last][4]
            exit_reason = '持有到期'
    else:
        return None

    if exit_price is None or exit_price <= 0:
        return None

    shares = CAPITAL / entry_price
    fee = cost_buy(shares * entry_price) + cost_sell(shares * exit_price)
    net = shares * (exit_price - entry_price) - fee
    return dict(
        code=sig['code'], name=sig['name'], boards=sig['boards'],
        entry=entry_price, exit=exit_price,
        hold=exit_idx - entry_idx,
        ret_pct=net / CAPITAL * 100,
        net=net, reason=exit_reason, exit_date=rows[exit_idx][0],
        d1_low=nxt[3], d1_close=nxt[4], t0_close=t0_close)


def summarize(results, title):
    print('\n' + '=' * 92)
    print(title)
    print('=' * 92)
    if not results:
        print('  无交易')
        return
    rets = sorted(r['ret_pct'] for r in results)
    wins = [r for r in results if r['net'] > 0]
    print('  交易数 {}   胜率 {:.1f}% ({}胜/{}负)   均值 {:.2f}%   中位 {:.2f}%   最佳/最差 {:.1f}%/{:.1f}%'.format(
        len(results), len(wins) * 100.0 / len(results), len(wins),
        len(results) - len(wins), sum(rets) / len(rets), rets[len(rets) // 2],
        rets[-1], rets[0]))
    # 按卖出原因分层
    reasons = {}
    for r in results:
        reasons.setdefault(r['reason'], []).append(r['ret_pct'])
    for k in sorted(reasons, key=lambda x: -len(reasons[x])):
        v = reasons[k]
        print('    {:<14} {:4d} 笔  均值 {:6.2f}%  胜率 {:5.1f}%'.format(
            k, len(v), sum(v) / len(v),
            len([x for x in v if x > 0]) * 100.0 / len(v)))


def main():
    ap = argparse.ArgumentParser(description='两连板买卖点策略回测')
    ap.add_argument('--start', default='20260101')
    ap.add_argument('--end', default='20261218')
    ap.add_argument('--markets', default='sh,sz')
    ap.add_argument('--hold-days', type=int, default=3)
    ap.add_argument('--stop-pct', type=float, default=-5.0)
    args = ap.parse_args()

    names = load_names()
    print('=' * 92)
    print('两连板买卖点策略回测   %s ~ %s   (单笔本金 %d)' % (
        args.start, args.end, CAPITAL))
    print('=' * 92)

    all_sig = []
    for mkt in args.markets.split(','):
        md = load_market(mkt, int(args.start), int(args.end))
        sigs = find_signals(md, names)
        print('%s: %d 只, 两连板样本 %d 条' % (mkt, len(md), len(sigs)))
        all_sig.extend(sigs)
    all_sig = [s for s in all_sig if s['idx'] + 1 < len(s['bars'])]
    print('有效样本: %d 条' % len(all_sig))

    # ── 卖出规则对比（无筛选）──
    print('\n' + '#' * 92)
    print('# 一、卖出规则对比（买入 = T+1 开盘，无前置筛选）')
    print('#' * 92)
    rules = [
        ('close1', 'T+1收盘即卖（纯打板隔日）', 1),
        ('break', 'T+1盘中破板即卖，否则收盘卖', 1),
        ('stop', 'T+1开盘买，破-5%收盘止损，持有{}日'.format(args.hold_days), args.hold_days),
        ('break_hold', 'T+1开盘买，破板止损，持有{}日'.format(args.hold_days), args.hold_days),
        ('hold', 'T+1开盘买，无止损，持有{}日'.format(args.hold_days), args.hold_days),
    ]
    for rule, title, hd in rules:
        res = [x for x in (simulate(s, rule, hold_days=hd,
                                    stop_pct=args.stop_pct) for s in all_sig) if x]
        summarize(res, title)

    # ── 事前筛选 ──
    print('\n' + '#' * 92)
    print('# 二、前置筛选（在 T0 收盘即可确认的条件）')
    print('#' * 92)
    filters = [
        ('无筛选', lambda f: True),
        ('T0放量<1.3倍', lambda f: f['vol_ratio'] is not None and f['vol_ratio'] < 1.3),
        ('T0放量<2倍', lambda f: f['vol_ratio'] is None or f['vol_ratio'] < 2.0),
        ('T0强封板(收在最高)', lambda f: f['seal_pos'] is not None and f['seal_pos'] > 0.9),
        ('T0创两板新高', lambda f: f['new_high']),
        ('三连板及以上', lambda f: f['boards'] >= 3),
        ('放量<2倍+强封板', lambda f: (f['vol_ratio'] is None or f['vol_ratio'] < 2.0)
         and (f['seal_pos'] is None or f['seal_pos'] > 0.9)),
        ('三连板+放量<2倍', lambda f: f['boards'] >= 3
         and (f['vol_ratio'] is None or f['vol_ratio'] < 2.0)),
    ]
    for label, fn in filters:
        res = []
        for s in all_sig:
            if not fn(features(s)):
                continue
            r = simulate(s, 'break_hold', hold_days=args.hold_days,
                         stop_pct=args.stop_pct)
            if r:
                res.append(r)
        summarize(res, '筛选「{}」+ 破板止损持有{}日'.format(label, args.hold_days))

    # ── 入场方式对比 ──
    print('\n' + '#' * 92)
    print('# 三、入场方式对比（T+1 开盘 vs T+1 收盘确认）')
    print('#' * 92)
    for entry, elabel in (('open', 'T+1开盘买'), ('close1', 'T+1收盘确认后买')):
        for rule, rlabel, hd in (
                ('close1', 'T+1收盘卖', 1),
                ('break_hold', '破板止损持有{}日'.format(args.hold_days), args.hold_days),
                ('hold', '持有{}日'.format(args.hold_days), args.hold_days)):
            res = [x for x in (simulate(s, rule, hold_days=hd,
                                        stop_pct=args.stop_pct, entry=entry)
                               for s in all_sig) if x]
            summarize(res, '{} + {}'.format(elabel, rlabel))

    # ── 持有期 / 止损对比 ──
    print('\n' + '#' * 92)
    print('# 四、持有期与止损线对比（基准样本，破板止损）')
    print('#' * 92)
    print('  {:<8}{:>8}{:>12}{:>12}{:>12}'.format('持有日', '交易数', '均值%', '中位%', '胜率%'))
    for hd in (2, 3, 5, 8, 10):
        res = [x for x in (simulate(s, 'break_hold', hold_days=hd,
                                    stop_pct=args.stop_pct) for s in all_sig) if x]
        if not res:
            continue
        rets = sorted(x['ret_pct'] for x in res)
        print('  {:<8}{:>8}{:>12.2f}{:>12.2f}{:>12.1f}'.format(
            '{}日'.format(hd), len(res), sum(rets) / len(rets), rets[len(rets) // 2],
            len([x for x in rets if x > 0]) * 100.0 / len(res)))

    print('\n  {:<8}{:>8}{:>12}{:>12}{:>12}'.format('止损线', '交易数', '均值%', '中位%', '胜率%'))
    for sp in (-3.0, -5.0, -7.0, -10.0):
        res = [x for x in (simulate(s, 'break_hold', hold_days=args.hold_days,
                                    stop_pct=sp) for s in all_sig) if x]
        if not res:
            continue
        rets = sorted(x['ret_pct'] for x in res)
        print('  {:<8}{:>8}{:>12.2f}{:>12.2f}{:>12.1f}'.format(
            '{}%'.format(sp), len(res), sum(rets) / len(rets), rets[len(rets) // 2],
            len([x for x in rets if x > 0]) * 100.0 / len(res)))

    # ── 理论上限（T+1 最高价卖出）──
    print('\n' + '#' * 92)
    print('# 五、理论对照（不可实盘，仅作参考）')
    print('#' * 92)
    up = []
    for s in all_sig:
        rows = s['bars']
        i = s['idx']
        if i + 1 >= len(rows) or rows[i + 1][2] <= 0:
            continue
        if is_one_word(rows, i + 1, s['limit']):
            continue
        e = rows[i + 1][1]
        if e <= 0:
            continue
        up.append((rows[i + 1][2] / e - 1) * 100)
    if up:
        print('  T+1 最高价卖出（完美止盈）: 均值 {:.2f}%  中位 {:.2f}%  胜率 {:.1f}%  样本 {}'.format(
            sum(up) / len(up), sorted(up)[len(up) // 2],
            len([x for x in up if x > 0]) * 100.0 / len(up), len(up)))

    return 0


if __name__ == '__main__':
    sys.exit(main())
