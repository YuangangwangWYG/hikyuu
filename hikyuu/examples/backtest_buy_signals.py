#!/usr/bin/python
# -*- coding: utf-8 -*-
# cp936

# ===============================================================================
# Backtest the buy signals detected on a given date:
#   1. the forward-return statistics of each signal over the full history
#   2. a full system backtest (SG + MM) built from the signals
#
# Usage:
#   python backtest_buy_signals.py <code> [start] [end]
#     code  : e.g. sh600868
#     start : e.g. 2020-01-01 (default = the earliest available)
#     end   : e.g. 2026-12-18 (default = the latest available)
# ===============================================================================

import os
import sys

from hikyuu import *

HOLD_DAYS = [1, 3, 5, 10, 20]


# ===============================================================================
# the signal definitions: name -> (indicator, kind)
# ===============================================================================
def build_signals(k):
    """Build the candidate buy signals on the daily KData"""
    c = CLOSE(k)
    v = VOL(k)
    macd = MACD(c, 12, 26, 9)
    kdj_k, kdj_d, kdj_j = KDJ(k, 9, 3, 3)
    vr10 = v / MA(v, 10)

    return [
        ('早晨之星', TA_CDLMORNINGSTAR(k), 'bool'),
        ('KDJ金叉', CROSS(kdj_k, kdj_d), 'bool'),
        ('CROSS(CLOSE,MA20)', CROSS(c, MA(c, 20)), 'bool'),
        ('RSI6上穿RSI14', CROSS(RSI(c, 6), RSI(c, 14)), 'bool'),
        ('CCI上穿-100', CROSS(TA_CCI(k, 14), -100.0), 'bool'),
        ('放量(>1.5倍MA10)', vr10 - 1.5, 'gt'),
        ('MACD红柱', macd.get_result(0), 'gt'),
        ('组合:早晨之星+放量', TA_CDLMORNINGSTAR(k) * (vr10 - 1.5), 'bool'),
        ('组合:KDJ金叉+放量', CROSS(kdj_k, kdj_d) * (vr10 - 1.5), 'bool'),
    ]


def forward_stats(k, ind, kind, holds=HOLD_DAYS):
    """The forward return statistics of the signal"""
    hits = []
    n = len(k)
    for i in range(n):
        if i < ind.discard:
            continue
        try:
            val = ind.get(i)
        except Exception:
            continue
        if val is None or not isinstance(val, float) or val != val:
            continue
        # 'bool': the indicator is a 0/1 signal, any non-zero means it fired
        # 'gt'  : the indicator is a continuous value, it fires when > 0
        fired = (val != 0.0) if kind == 'bool' else (val > 0)
        if not fired:
            continue
        base = k[i].close
        if not base:
            continue
        row = {'date': k[i].datetime, 'close': base}
        for hd in holds:
            j = i + hd
            row[hd] = (k[j].close / base - 1) * 100 if j < n and k[j].close else None
        hits.append(row)
    return hits


def print_stats(name, hits, holds=HOLD_DAYS):
    print('\n' + '-' * 92)
    print('{}  —— 触发 {} 次'.format(name, len(hits)))
    print('-' * 92)
    if not hits:
        print('  无触发')
        return
    print('  {:<6}{:>10}{:>10}{:>10}{:>10}{:>10}{:>10}'.format(
        '持有', '样本', '均值%', '中位%', '胜率%', '最大%', '最小%'))
    for hd in holds:
        vals = [h[hd] for h in hits if h[hd] is not None]
        if not vals:
            continue
        sv = sorted(vals)
        mean = sum(sv) / len(sv)
        med = sv[len(sv) // 2]
        win = len([x for x in sv if x > 0]) * 100.0 / len(sv)
        print('  {:<6}{:>10}{:>10.2f}{:>10.2f}{:>10.1f}{:>10.2f}{:>10.2f}'.format(
            '{}日'.format(hd), len(sv), mean, med, win, sv[-1], sv[0]))


# ===============================================================================
# the system backtest
# ===============================================================================
class SIGNAL_SG(SignalBase):
    """Buy on the morning star / KDJ golden cross with volume expansion;
    sell when the close falls below the MA20"""

    def __init__(self):
        super(SIGNAL_SG, self).__init__("SIGNAL_SG")

    def _reset(self):
        pass

    def _clone(self):
        return SIGNAL_SG()

    def _calculate(self, k):
        c = CLOSE(k)
        v = VOL(k)
        macd = MACD(c, 12, 26, 9)
        kdj_k, kdj_d, kdj_j = KDJ(k, 9, 3, 3)
        vr10 = v / MA(v, 10)
        ma20 = MA(c, 20)

        morning_star = TA_CDLMORNINGSTAR(k)
        kdj_cross = CROSS(kdj_k, kdj_d)
        macd_red = macd.get_result(0)

        n = len(k)
        for i in range(n):
            try:
                ms = morning_star.get(i)
                kc = kdj_cross.get(i)
                mr = macd_red.get(i)
                vr = vr10.get(i)
                below_ma = c.get(i) - ma20.get(i)
            except Exception:
                continue
            if None in (ms, kc, mr, vr, below_ma):
                continue
            if below_ma < 0:
                self._add_sell_signal(k[i].datetime)
                continue
            # the morning star, or a KDJ golden cross with an expanding MACD bar
            if (ms != 0.0) or (kc != 0.0 and mr > 0 and vr > 1.2):
                self._add_buy_signal(k[i].datetime)


class SIGNAL_MM(MoneyManagerBase):
    """Buy: 90% of the cash; Sell: the whole position"""

    def __init__(self):
        super(SIGNAL_MM, self).__init__("SIGNAL_MM")

    def _reset(self):
        pass

    def _clone(self):
        return SIGNAL_MM()

    def _get_buy_num(self, datetime, stk, price, risk, part_from):
        return self.tm.current_cash * 0.9 / price

    def _get_sell_num(self, datetime, stk, price, risk, part_from):
        total = self.tm.get_position(datetime, stk).number
        return total if total >= 100 else 0


def run_system(stk, start, end, init_cash=100000):
    tm = crtTM(date=Datetime('1990-1-1'), init_cash=init_cash, cost_func=TC_FixedA())
    sys = SYS_Simple()
    sys.tm = tm
    sys.sg = SIGNAL_SG()
    sys.mm = SIGNAL_MM()

    q = Query(start, end, ktype=Query.DAY)
    sys.run(stk, q)

    per = tm.get_performance()
    per.statistics(tm, Datetime.now())
    return per, tm


if __name__ == "__main__":
    code = sys.argv[1] if len(sys.argv) > 1 else 'sh600868'
    start = Datetime(sys.argv[2]) if len(sys.argv) > 2 else Datetime('2015-01-01')
    end = Datetime(sys.argv[3]) if len(sys.argv) > 3 else Datetime('2026-12-18')

    hikyuu_init(os.path.expanduser('~') + "/.hikyuu/hikyuu.ini")
    stk = get_stock(code)
    if stk.is_null():
        print('stock not found')
        sys.exit(1)

    k = stk.get_kdata(Query(start, end, ktype=Query.DAY))
    print('=' * 92)
    print('{} ({})  {} ~ {}  共 {} 根日K'.format(stk.name, stk.market_code, start, end, len(k)))
    print('=' * 92)

    # ---- the forward-return statistics of each signal ----
    signals = build_signals(k)
    all_hits = {}
    for name, ind, kind in signals:
        hits = forward_stats(k, ind, kind)
        all_hits[name] = hits
        print_stats(name, hits)

    # ---- the buy-and-hold benchmark ----
    print('\n' + '=' * 92)
    print('买入持有基准')
    print('=' * 92)
    if len(k) > 0:
        base = k[0].close
        for hd in HOLD_DAYS:
            j = min(len(k) - 1, hd)
            print('  买入后第 {} 个交易日累计收益: {:.2f}%'.format(hd, (k[j].close / base - 1) * 100))
        print('  全区间: {:.2f}%  ({:.2f} -> {:.2f})'.format(
            (k[-1].close / base - 1) * 100, base, k[-1].close))

    # ---- the system backtest ----
    per, tm = run_system(stk, start, end)
    print('\n' + '=' * 92)
    print('策略回测（早晨之星 / KDJ金叉+放量+MACD红柱 买入，破MA20卖出）')
    print('=' * 92)
    print(per.report())

    trades = tm.get_trade_list()
    print('\n--- 交易记录（共 {} 笔）---'.format(len(trades)))
    for tr in trades:
        print('  {} {:<8} {} num={:<9} price={:<7.3f}'.format(
            tr.datetime, str(tr.business).replace('BUSINESS.', ''),
            tr.stock.market_code, tr.number, tr.real_price))
