#!/usr/bin/python
# -*- coding: utf-8 -*-
# cp936

# ===============================================================================
# Market-wide forward-return test of the candidate buy signals.
#
# For each stock in the pool, find the signal bars and compute the forward
# return at each holding period. Then compare against the unconditional
# baseline (the average forward return of all bars of the same stock).
#
# Usage:
#   python signal_market_test.py [pool] [start] [end]
#     pool  : hs300 (default) | top | all
# ===============================================================================

import os
import sys

from hikyuu import *

HOLD_DAYS = [1, 3, 5, 10, 20]


def load_pool(pool, sm):
    if pool == 'hs300':
        tsv = os.path.expanduser('~') + '/CodeBuddy/hikyuu-project/data/hs300_cons.tsv'
        codes = []
        with open(tsv) as f:
            for line in f:
                p = line.strip().split('\t')
                if len(p) >= 3 and p[0]:
                    codes.append(p[2] + p[0])
        return [get_stock(c) for c in codes]
    if pool == 'top':
        stocks = [s for s in sm if s.type == 1]
        stocks.sort(key=lambda s: len(s.get_kdata(Query(0, 0))), reverse=True)
        return stocks[:100]
    return [s for s in sm if s.type == 1]


def build_signals(k):
    """Return [(name, indicator, kind)]

    The AND of two conditions must use the boolean comparison (vr10 > 1.5), not the
    difference (vr10 - 1.5): the difference is non-zero on almost every bar, so the
    product would fire whenever the first condition fires.
    """
    c = CLOSE(k)
    v = VOL(k)
    kdj_k, kdj_d, kdj_j = KDJ(k, 9, 3, 3)
    vr10 = v / MA(v, 10)
    vol_expand = vr10 > 1.5

    morning_star = TA_CDLMORNINGSTAR(k)
    kdj_cross = CROSS(kdj_k, kdj_d)
    cc = CROSS(TA_CCI(k, 14), -100.0)
    ma20_cross = CROSS(c, MA(c, 20))
    rsi_cross = CROSS(RSI(c, 6), RSI(c, 14))

    return [
        ('早晨之星', morning_star, 'bool'),
        ('早晨之星+放量', morning_star * vol_expand, 'bool'),
        ('KDJ金叉', kdj_cross, 'bool'),
        ('KDJ金叉+放量', kdj_cross * vol_expand, 'bool'),
        ('CCI上穿-100', cc, 'bool'),
        ('CROSS(CLOSE,MA20)', ma20_cross, 'bool'),
        ('RSI6上穿RSI14', rsi_cross, 'bool'),
        ('三信号共振(星+KDJ+CCI)', morning_star * kdj_cross * cc, 'bool'),
        ('四信号共振(星+KDJ+CCI+放量)', morning_star * kdj_cross * cc * vol_expand, 'bool'),
    ]


def main():
    pool = sys.argv[1] if len(sys.argv) > 1 else 'hs300'
    start = Datetime(sys.argv[2]) if len(sys.argv) > 2 else Datetime('2018-01-01')
    end = Datetime(sys.argv[3]) if len(sys.argv) > 3 else Datetime('2026-12-18')

    hikyuu_init(os.path.expanduser('~') + "/.hikyuu/hikyuu.ini")
    sm = StockManager.instance()
    stocks = load_pool(pool, sm)

    print('=' * 100)
    print('市场级信号检验 | pool={} | {} 只 | {} ~ {}'.format(pool, len(stocks), start, end))
    print('=' * 100)

    # accumulate: name -> hold -> list of forward returns
    names = ['早晨之星', '早晨之星+放量', 'KDJ金叉', 'KDJ金叉+放量',
             'CCI上穿-100', 'CROSS(CLOSE,MA20)', 'RSI6上穿RSI14',
             '三信号共振(星+KDJ+CCI)', '四信号共振(星+KDJ+CCI+放量)']
    sig_returns = {}
    base_returns = {}
    for nm in names:
        sig_returns[nm] = {hd: [] for hd in HOLD_DAYS}
        base_returns[nm] = {hd: [] for hd in HOLD_DAYS}

    n_stock = 0
    for idx, stk in enumerate(stocks):
        if stk.is_null():
            continue
        k = stk.get_kdata(Query(start, end, ktype=Query.DAY))
        n = len(k)
        if n < 30:
            continue
        n_stock += 1

        signals = build_signals(k)

        # the unconditional baseline: the forward return of every bar
        for i in range(n):
            base = k[i].close
            if not base:
                continue
            for hd in HOLD_DAYS:
                j = i + hd
                if j < n and k[j].close:
                    r = (k[j].close / base - 1) * 100
                    for nm in names:
                        base_returns[nm][hd].append(r)

        for nm, ind, kind in signals:
            for i in range(ind.discard, n):
                try:
                    val = ind.get(i)
                except Exception:
                    continue
                if val is None or not isinstance(val, float) or val != val:
                    continue
                fired = (val != 0.0) if kind == 'bool' else (val > 0)
                if not fired:
                    continue
                base = k[i].close
                if not base:
                    continue
                for hd in HOLD_DAYS:
                    j = i + hd
                    if j < n and k[j].close:
                        sig_returns[nm][hd].append((k[j].close / base - 1) * 100)

        if (idx + 1) % 50 == 0:
            print('  ... {}/{}'.format(idx + 1, len(stocks)))

    print('\n处理完成: {} 只股票\n'.format(n_stock))
    print('=' * 100)
    print('信号有效性对比（信号样本 vs 无条件基准）')
    print('=' * 100)
    print('{:<26}{:>8}{:>10}{:>10}{:>10}{:>12}{:>12}'.format(
        '信号', '持有', '样本数', '信号均值%', '基准均值%', '超额%', '信号胜率%'))
    for nm in names:
        for hd in HOLD_DAYS:
            sv = sig_returns[nm][hd]
            bv = base_returns[nm][hd]
            if len(sv) < 20:
                continue
            smean = sum(sv) / len(sv)
            bmean = sum(bv) / len(bv) if bv else 0.0
            win = len([x for x in sv if x > 0]) * 100.0 / len(sv)
            print('{:<26}{:>8}{:>10}{:>10.2f}{:>10.2f}{:>12.2f}{:>12.1f}'.format(
                nm, '{}日'.format(hd), len(sv), smean, bmean, smean - bmean, win))


if __name__ == '__main__':
    main()
