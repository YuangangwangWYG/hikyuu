#!/usr/bin/python
# -*- coding: utf-8 -*-
# cp936

# ===============================================================================
# Scan a stock for indicator signals on a given date.
#
# Usage:
#   python scan_buy_signals.py <code> <date> [lookback_days]
#     code       : e.g. sh600868
#     date       : e.g. 2026-12-17
#     lookback   : how many bars before the date to show (default 10)
# ===============================================================================

import os
import sys
from datetime import timedelta

from hikyuu import *


def scan(stk, target, lookback):
    # the end date is exclusive, so extend it by one day to include the target bar
    q = Query(target - timedelta(days=lookback * 4), target + timedelta(days=1), ktype=Query.DAY)
    k = stk.get_kdata(q)
    if len(k) == 0:
        print('no kdata')
        return

    pos = None
    for i in range(len(k) - 1, -1, -1):
        if k[i].datetime <= target:
            pos = i
            break
    if pos is None:
        print('target date not found')
        return

    print('=' * 104)
    print('{} ({})  target={}  pos={}/{}  last bar={}'.format(
        stk.name, stk.market_code, target, pos, len(k), k[-1].datetime))
    print('=' * 104)

    results = []

    def check(label, ind, num=0, kind='bool'):
        """Check the indicator at the target position"""
        try:
            if ind is None or len(ind) == 0:
                return
            v = ind.get(pos, num)
            if v is None or not isinstance(v, float) or v != v:
                return
            prev = ind.get(pos - 1, num) if pos > 0 else None
            if kind == 'bool':
                if v != 0.0:
                    results.append((label, v, prev))
            elif kind == 'cross_up':
                if prev is not None and prev <= 0 < v:
                    results.append((label, v, prev))
            elif kind == 'value':
                results.append((label, v, prev))
        except Exception:
            pass

    c = CLOSE(k)
    o = OPEN(k)
    h = HIGH(k)
    v = VOL(k)
    amo = AMO(k)
    hs = HSL(k)

    # ---- price / trend ----
    check('阳线 (CLOSE>OPEN)', c - o, 0, 'bool')
    check('CLOSE > MA5', c - MA(c, 5), 0, 'bool')
    check('CLOSE > MA10', c - MA(c, 10), 0, 'bool')
    check('CLOSE > MA20', c - MA(c, 20), 0, 'bool')
    check('CLOSE > MA60', c - MA(c, 60), 0, 'bool')
    check('CROSS(CLOSE, MA20) 上穿', CROSS(c, MA(c, 20)), 0, 'bool')
    check('CLOSE 创20日新高', c - HHV(h, 20), 0, 'bool')
    check('MA5 上穿 MA10', CROSS(MA(c, 5), MA(c, 10)), 0, 'bool')
    check('MA10 上穿 MA20', CROSS(MA(c, 10), MA(c, 20)), 0, 'bool')

    # ---- MACD ----
    macd = MACD(c, 12, 26, 9)
    check('MACD 金叉 (DIFF上穿DEA)', CROSS(macd.get_result(1), macd.get_result(2)), 0, 'bool')
    check('MACD 红柱 (BAR>0)', macd.get_result(0), 0, 'bool')
    check('MACD DIFF>DEA', macd.get_result(1) - macd.get_result(2), 0, 'bool')

    # ---- KDJ / RSI ----
    kdj_k, kdj_d, kdj_j = KDJ(k, 9, 3, 3)
    check('KDJ 金叉 (K上穿D)', CROSS(kdj_k, kdj_d), 0, 'bool')
    check('KDJ K值', kdj_k, 0, 'value')
    check('KDJ J值', kdj_j, 0, 'value')
    check('RSI6', RSI(c, 6), 0, 'value')
    check('RSI14', RSI(c, 14), 0, 'value')
    check('RSI6 上穿 RSI14', CROSS(RSI(c, 6), RSI(c, 14)), 0, 'bool')

    # ---- momentum / oscillator ----
    check('ROC12 上穿 0', CROSS(ROC(c, 12), 0.0), 0, 'bool')
    check('TA_MOM 动量转正', CROSS(TA_MOM(c, 10), 0.0), 0, 'bool')
    check('TA_CCI', TA_CCI(k, 14), 0, 'value')
    check('TA_CCI 上穿 -100', CROSS(TA_CCI(k, 14), -100.0), 0, 'bool')
    check('TA_WILLR', TA_WILLR(k, 14), 0, 'value')
    check('TA_CMO', TA_CMO(c, 14), 0, 'value')
    check('TA_MFI (资金流)', TA_MFI(k, 14), 0, 'value')
    check('ZSCORE', ZSCORE(c, 20), 0, 'value')
    check('AD (能量)', AD(k), 0, 'value')
    check('ADX (趋势强度)', ADX(k, 14), 0, 'value')
    check('LIUTONGPAN 量价', LIUTONGPAN(k), 0, 'value')

    # ---- volume ----
    vr10 = v / MA(v, 10)
    check('量比 > 1.5 (放量)', vr10 - 1.5, 0, 'bool')
    check('VOL > MA(VOL,10)', v - MA(v, 10), 0, 'bool')
    check('量能 / 10日均量 倍数', vr10, 0, 'value')
    check('换手率 HSL', hs, 0, 'value')
    check('成交额 AMO', amo, 0, 'value')

    # ---- candlestick patterns (talib, take KData) ----
    for name, fn in [('锤子线 TA_CDLHAMMER', TA_CDLHAMMER),
                     ('吞没 TA_CDLENGULFING', TA_CDLENGULFING),
                     ('早晨之星 TA_CDLMORNINGSTAR', TA_CDLMORNINGSTAR),
                     ('早晨十字星 TA_CDLMORNINGDOJISTAR', TA_CDLMORNINGDOJISTAR),
                     ('piercing TA_CDLPIERCING', TA_CDLPIERCING),
                     ('光头阳线 TA_CDLMARUBOZU', TA_CDLMARUBOZU),
                     ('长下影 TA_CDLLONGLINE', TA_CDLLONGLINE),
                     ('孕线 TA_CDLHARAMI', TA_CDLHARAMI),
                     ('下跌三只乌鸦 TA_CDL3BLACKCROWS', TA_CDL3BLACKCROWS)]:
        check(name, fn(k), 0, 'bool')

    # ---- weekly MACD ----
    wk = k.get_kdata(Query.WEEK)
    if len(wk) > 0:
        wmacd = MACD(CLOSE(wk), 12, 26, 9)
        wdiff = wmacd.get_result(1)
        wdea = wmacd.get_result(2)
        print('\n--- 周线 MACD 最近 8 周 ---')
        for i in range(max(0, len(wk) - 8), len(wk)):
            tag = ''
            if i > 0 and wdiff[i - 1] <= wdea[i - 1] and wdiff[i] > wdea[i]:
                tag = '  <== GOLDEN CROSS'
            print('  {}  close={:.3f}  diff={:>9.3f}  dea={:>9.3f}  bar={:>9.3f}{}'.format(
                wk[i].datetime, wk[i].close, wdiff[i], wdea[i], wmacd.get_result(0)[i], tag))

    # ---- output ----
    print('\n' + '=' * 104)
    print('在 {} 触发的指标（共 {} 个）'.format(target, len(results)))
    print('=' * 104)
    for label, val, prev in results:
        print('  {:<38} value={:>12.4f}   prev={:>12.4f}'.format(
            label, val, prev if prev is not None else float('nan')))

    print('\n--- 关键指标当日数值 ---')
    for label, ind in [('MA5', MA(c, 5)), ('MA10', MA(c, 10)), ('MA20', MA(c, 20)), ('MA60', MA(c, 60)),
                       ('MACD_DIFF', macd.get_result(1)), ('MACD_DEA', macd.get_result(2)),
                       ('MACD_BAR', macd.get_result(0)),
                       ('KDJ_K', kdj_k), ('KDJ_D', kdj_d), ('KDJ_J', kdj_j),
                       ('RSI6', RSI(c, 6)), ('RSI14', RSI(c, 14)),
                       ('ATR14', ATR(k, 14)), ('VOL/MA10', vr10), ('HSL', hs)]:
        try:
            print('  {:<14} today={:>12.4f}   prev={:>12.4f}'.format(
                label, ind.get(pos), ind.get(pos - 1) if pos > 0 else float('nan')))
        except Exception:
            pass

    # ---- the recent bars ----
    print('\n--- 最近 {} 根K线 ---'.format(lookback))
    print('  {:<12}{:>8}{:>8}{:>8}{:>8}{:>12}{:>10}'.format(
        'date', 'open', 'high', 'low', 'close', 'volume', 'chg%'))
    for i in range(max(0, pos - lookback), len(k)):
        rec = k[i]
        prev_close = k[i - 1].close if i > 0 else rec.open
        chg = (rec.close / prev_close - 1) * 100 if prev_close else 0
        mark = '  <== TARGET' if i == pos else ''
        print('  {:<12}{:>8.3f}{:>8.3f}{:>8.3f}{:>8.3f}{:>12.0f}{:>10.2f}{}'.format(
            str(rec.datetime)[:10], rec.open, rec.high, rec.low, rec.close, rec.volume, chg, mark))


if __name__ == "__main__":
    code = sys.argv[1] if len(sys.argv) > 1 else 'sh600868'
    target = Datetime(sys.argv[2]) if len(sys.argv) > 2 else Datetime('2026-12-17')
    lookback = int(sys.argv[3]) if len(sys.argv) > 3 else 10

    hikyuu_init(os.path.expanduser('~') + "/.hikyuu/hikyuu.ini")
    stk = get_stock(code)
    if stk.is_null():
        print('stock not found: {}'.format(code))
        sys.exit(1)
    scan(stk, target, lookback)
