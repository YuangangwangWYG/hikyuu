#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全市场缠论底背驰共振扫描（15分钟 / 30分钟 / 60分钟）。

<b>与 chanlun_monitor.py 的差异</b>：
  · 只找<b>底背驰</b>（bottom_divergence），且只看 15m/30m/m60 三个周期；
  · 要求<b>三个周期同时</b>出现底背驰（即 3 周期全共振），
    可用 <code>--threshold</code> 放宽为 2 周期；
  · 支持<b>动态背驰</b>（未完成笔）作为参考输出（不计入共振判定，
    因为 pending 随时会消失）。

<b>数据源</b>：本地 H5 的 5 分钟 bar（15/30/60 分钟由其合成）。

用法：
    # 全市场扫（5224 只，约 2~3 分钟）
    python3 chanlun_resonance_scan.py

    # 只看已确认的 3 周期共振
    python3 chanlun_resonance_scan.py --threshold 3

    # 指定日期（用已落库的历史快照，不重新计算）
    python3 chanlun_resonance_scan.py --date 20261217
"""
import argparse
import os
import sys
import time
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from chanlun_core import analyze, resample, self_check  # noqa: E402

BASE = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
PRICE_SCALE = 1000.0
DAY_DIV = 10000
MIN_DIV = 1000000
MIN_HM_DIV = 100

PERIODS = ('15m', 'm30', 'm60')
PERIOD_STEP = {'15m': 15, 'm30': 30, 'm60': 60}


def market_of(code):
    """代码 → 市场。920 开头为北交所。"""
    if code.startswith(('60', '68')):
        return 'sh'
    if code.startswith(('4', '8', '92')):
        return 'bj'
    return 'sz'


def load_min5(code, market, count=4000):
    """读本地 H5 的 5 分钟 bar，转成缠论用的 dict 列表。

    <b>坑</b>：H5 的 <code>datetime</code> 是整数（5 分钟 14 位
    <code>YYYYMMDDHHMMSS</code>），且 5 分钟 bar 的时间戳是<b>结束时间</b>
    （09:35 那根 = 09:30~09:35）。
    """
    import h5py
    path = '%s/%s_5min.h5' % (BASE, market)
    with h5py.File(path, 'r') as f:
        node = f['data'].get(market.upper() + code)
        if node is None:
            return []
        a = node[:]
    n = len(a)
    out = []
    for i in range(max(0, n - count), n):
        t = int(a['datetime'][i])
        out.append(dict(
            key=str(t), date=str(t // MIN_DIV),
            open=float(a['openPrice'][i]) / PRICE_SCALE,
            high=float(a['highPrice'][i]) / PRICE_SCALE,
            low=float(a['lowPrice'][i]) / PRICE_SCALE,
            close=float(a['closePrice'][i]) / PRICE_SCALE,
            vol=float(a['transCount'][i]),
            hm=(t % MIN_DIV) // MIN_HM_DIV))
    return out


def load_all_codes():
    """全市场代码表（本地 stock.db 白名单 + H5 里实际有的表）。"""
    import h5py
    codes = []
    for market in ('sh', 'sz', 'bj'):
        path = '%s/%s_5min.h5' % (BASE, market)
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            for c in f['data'].keys():
                codes.append((c[2:], market))
    return sorted(codes)


def scan_stock(code, market, min5, periods=PERIODS, min_bi_gap=4,
               min_bi_pct=0.5, min_bars=40, count=500):
    """对单只票的多个周期做缠论分析。

    <b>性能</b>：同一只票的多个周期都源自同一份 5 分钟 bar，
    故<b>只读一次 H5</b>，再分别合成。
    """
    out = []
    for period in periods:
        step = PERIOD_STEP[period]
        bars = resample(min5, step) if step > 5 else min5
        if len(bars) > count:
            bars = bars[-count:]
        if len(bars) < min_bars:
            continue
        r = analyze(bars, min_bi_gap=min_bi_gap, min_bi_pct=min_bi_pct,
                    min_bars=min_bars)
        if not r:
            continue
        r.update(code=code, market=market, period=period)
        out.append(r)
    return out


def main():
    ap = argparse.ArgumentParser(description='缠论底背驰多周期共振扫描')
    ap.add_argument('--threshold', type=int, default=3,
                    help='共振所需的最小周期数（3=15m+30m+60m 全共振）')
    ap.add_argument('--periods', default=','.join(PERIODS))
    ap.add_argument('--min-bi-gap', type=int, default=4)
    ap.add_argument('--min-bi-pct', type=float, default=0.5)
    ap.add_argument('--min-ratio', type=float, default=0.0,
                    help='底背驰力度比的上限（0=不限，0.8=明显衰竭）')
    ap.add_argument('--limit', type=int, default=0, help='只扫前 N 只（调试用）')
    ap.add_argument('--out', default='', help='结果 CSV 输出路径')
    args = ap.parse_args()

    ok, fails = self_check()
    if not ok:
        print('核心算法自检失败：%s' % fails)
        return 1

    periods = tuple(p for p in args.periods.split(',') if p)
    codes = load_all_codes()
    if args.limit:
        codes = codes[:args.limit]
    print('全市场 %d 只，周期 %s，共振阈值 %d' % (len(codes), ','.join(periods),
                                      args.threshold))

    t0 = time.time()
    by_code = defaultdict(list)
    n_div = 0
    n_rows = 0
    for i, (code, market) in enumerate(codes):
        try:
            min5 = load_min5(code, market, count=4000)
            if len(min5) < 40:
                continue
            rows = scan_stock(code, market, min5, periods=periods,
                              min_bi_gap=args.min_bi_gap, min_bi_pct=args.min_bi_pct)
        except Exception:
            continue
        n_rows += len(rows)
        for r in rows:
            if r['completed_divergence'].startswith('bottom_divergence'):
                n_div += 1
                by_code[code].append(r)
        if (i + 1) % 500 == 0:
            print('  ... %d/%d  (%.0fs)' % (i + 1, len(codes), time.time() - t0),
                  flush=True)

    el = time.time() - t0
    print('扫描完成: %d 行, 底背驰 %d 条, 耗时 %.1f 秒' % (n_rows, n_div, el))

    # ── 共振筛选 ──
    resonance = []
    for code, lst in by_code.items():
        hits = list(lst)
        if args.min_ratio > 0:
            hits = [r for r in hits
                    if float(r['completed_divergence'].split('@')[1]) <= args.min_ratio]
        if len(hits) < args.threshold:
            continue
        periods_hit = sorted(r['period'] for r in hits)
        ratios = [round(float(r['completed_divergence'].split('@')[1]), 2)
                  for r in hits]
        last = max(hits, key=lambda r: r['last_date'])
        resonance.append(dict(
            code=code, market=last['market'], periods=periods_hit, ratios=ratios,
            close=last['close'], last_date=last['last_date'],
            bi_dir=last['bi_dir'], bi_pct=last['bi_pct'],
            n_zs=last['n_zs'], max_ratio=max(ratios), min_ratio_v=min(ratios)))

    # 力度比越小 = 衰竭越明显 = 信号越强
    resonance.sort(key=lambda x: (x['max_ratio'], -x['close']))

    print('\n' + '=' * 108)
    print('底背驰多周期共振（%d 分钟 / %d 分钟 / %d 分钟，同向底背驰）' % (15, 30, 60))
    print('=' * 108)
    print('阈值 %d 个周期，共 %d 只股票命中' % (args.threshold, len(resonance)))
    print()
    print('{:<8}{:<6}{:<10}{:>18}{:>10}{:>10}{:>9}{:>8}'.format(
        '代码', '市场', '周期', '力度比', '收盘', '笔涨跌%', '中枢数', '末日'))
    for r in resonance:
        print('{:<8}{:<6}{:<10}{:>18}{:>10.3f}{:>10.2f}{:>9}{:>8}'.format(
            r['code'], r['market'], ','.join(r['periods']),
            ','.join('%.2f' % x for x in r['ratios']),
            r['close'], r['bi_pct'] or 0, r['n_zs'], r['last_date']))

    if args.out:
        import csv
        with open(args.out, 'w', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            w.writerow(['code', 'market', 'periods', 'ratios', 'close',
                        'last_date', 'bi_dir', 'bi_pct', 'n_zs',
                        'max_ratio', 'min_ratio'])
            for r in resonance:
                w.writerow([r['code'], r['market'], ','.join(r['periods']),
                            ','.join('%.2f' % x for x in r['ratios']),
                            '%.3f' % r['close'], r['last_date'], r['bi_dir'],
                            r['bi_pct'], r['n_zs'],
                            '%.2f' % r['max_ratio'], '%.2f' % r['min_ratio_v']])
        print('\n结果已写入: %s' % args.out)

    return 0


if __name__ == '__main__':
    sys.exit(main())
