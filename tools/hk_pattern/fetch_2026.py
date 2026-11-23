# -*- coding: utf-8 -*-
"""抓取 2026 年全市场日线（东财，不复权），带重试与并发，结果缓存到 /tmp/em_klines_2026.json。"""
import json
import os
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

H = {
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/122.0 Safari/537.36',
    'Referer': 'https://quote.eastmoney.com/',
}
URL = 'https://push2his.eastmoney.com/api/qt/stock/kline/get'
FIELDS2 = 'f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61'
BEG, END = '20251201', '20500101'
CACHE = '/tmp/em_klines_2026.json'


def parse(data):
    klines = data.get('data') or {}
    ks = klines.get('klines') or []
    out = []
    for k in ks:
        p = k.split(',')
        try:
            out.append(dict(
                date=p[0], open=float(p[1]), close=float(p[2]), high=float(p[3]),
                low=float(p[4]), volume=float(p[5]), amount=float(p[6]),
                amplitude=float(p[7]), chg_pct=float(p[8]), chg=float(p[9]),
                turnover=float(p[10])))
        except (ValueError, IndexError):
            continue
    return out


def fetch(code, prefix, tries=4):
    secid = '%d.%s' % (prefix, code)
    params = {'secid': secid, 'klt': 101, 'fqt': 0, 'beg': BEG, 'end': END,
              'fields1': 'f1,f2,f3', 'fields2': FIELDS2}
    for t in range(tries):
        try:
            r = requests.get(URL, params=params, timeout=12, headers=H)
            j = r.json()
            return parse(j)
        except Exception:
            time.sleep(0.6 * (t + 1) + random.random() * 0.5)
    return None


def main():
    meta = json.load(open('/tmp/em_stock_meta.json'))
    codes = list(meta.keys())
    cache = {}
    if os.path.exists(CACHE):
        cache = json.load(open(CACHE))
        print('已有缓存', len(cache))
    todo = [c for c in codes if c not in cache]
    print('待抓取', len(todo), flush=True)
    done = [0]

    def work(c):
        m = meta[c]
        r = fetch(c, m.get('prefix', 0))
        done[0] += 1
        if done[0] % 500 == 0:
            print('  fetched', done[0], '/', len(todo), flush=True)
        return c, r

    with ThreadPoolExecutor(max_workers=8) as ex:
        for c, r in ex.map(work, todo):
            if r:
                cache[c] = r
                if len(cache) % 200 == 0:
                    json.dump(cache, open(CACHE, 'w'))
                    print('  saved', len(cache), flush=True)
    json.dump(cache, open(CACHE, 'w'))
    print('完成，总计', len(cache))
    lens = {}
    for v in cache.values():
        lens[len(v)] = lens.get(len(v), 0) + 1
    print('长度分布', sorted(lens.items())[:5], '...', sorted(lens.items())[-3:])


if __name__ == '__main__':
    main()
