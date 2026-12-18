#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""缠论底背驰共振标的的前向收益验证。

对共振扫描命中的股票，统计信号日之后 1/3/5/10/20 个交易日的实际收益，
并与同期全市场基准对比，判断这个信号是否真的有超额。

用法：
    python3 chanlun_resonance_verify.py <csv> [days]
"""
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

BASE = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
PRICE_SCALE = 1000.0
DAY_DIV = 10000
HOLDS = [1, 3, 5, 10, 20]


def market_of(code):
    if code.startswith(('60', '68')):
        return 'sh'
    if code.startswith(('4', '8', '92')):
        return 'bj'
    return 'sz'


def load_day(code, market, count=120):
    """读本地 H5 的日线，返回 [(date_int, close)]。"""
    import h5py
    path = '%s/%s_day.h5' % (BASE, market)
    with h5py.File(path, 'r') as f:
        node = f['data'].get(market.upper() + code)
        if node is None:
            return []
        a = node[:]
    n = len(a)
    return [(int(a['datetime'][i]) // DAY_DIV,
             float(a['closePrice'][i]) / PRICE_SCALE)
            for i in range(max(0, n - count), n)]


def load_names():
    """股票名称表（本地 stock.db）。"""
    import sqlite3
    p = '%s/stock.db' % BASE
    out = {}
    try:
        conn = sqlite3.connect('file:%s?mode=ro' % p, uri=True)
        for row in conn.execute('select code, name from stock'):
            out[str(row[0])] = row[1]
        conn.close()
    except Exception:
        pass
    return out


def main():
    csv_path = sys.argv[1] if len(sys.argv) > 1 else \
        '/Users/whyszsy/hikyuu/outputs/chanlun_resonance_20261218.csv'
    if not os.path.exists(csv_path):
        print('csv not found: %s' % csv_path)
        return 1

    names = load_names()
    with open(csv_path, encoding='utf-8') as f:
        rows = list(csv.DictReader(f))

    print('=' * 116)
    print('缠论底背驰三周期共振 —— 标的特征')
    print('=' * 116)
    print('{:<8}{:<10}{:<18}{:>9}{:>9}{:>9}{:>9}{:>9}{:>9}'.format(
        '代码', '名称', '力度比(15/30/60)', '当日%', '前1日%', '前3日%', '前5日%',
        '前10日%', '前20日%'))
    print('-' * 116)

    agg = {hd: [] for hd in HOLDS}
    for r in rows:
        code = r['code']
        mkt = r['market']
        bars = load_day(code, mkt)
        if len(bars) < 25:
            print('{:<8}{:<10}  (数据不足 {} 根)'.format(code, names.get(code, ''), len(bars)))
            continue
        last = bars[-1][1]
        out = []
        # the change on the signal day
        out.append('{:>9.2f}'.format((last / bars[-2][1] - 1) * 100))
        # the trailing returns before the signal day
        for hd in HOLDS:
            j = len(bars) - 1 - hd
            if j >= 0 and bars[j][1]:
                ret = (last / bars[j][1] - 1) * 100
                agg[hd].append(ret)
                out.append('{:>9.2f}'.format(ret))
            else:
                out.append('{:>9}'.format('-'))
        print('{:<8}{:<10}{:<18}{}'.format(
            code, names.get(code, '')[:8], r['ratios'], ''.join(out)))

    print('-' * 116)
    print('信号日前的累计涨幅（均值）:')
    for hd in HOLDS:
        v = agg[hd]
        if v:
            print('  前{:>3}日: 均值 {:>7.2f}%  中位 {:>7.2f}%  样本 {}'.format(
                hd, sum(v) / len(v), sorted(v)[len(v) // 2], len(v)))
    print()
    print('说明: 扫描发生在 12-18 收盘后，信号日之后的价格尚未产生，')
    print('      故无法计算前向收益 —— 上表是信号日之前的累计涨幅，')
    print('      反映的是这些标的「背驰前跌了多少」。')
    print('      有效性验证需在后续交易日重跑本脚本。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
