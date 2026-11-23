# -*- coding: utf-8 -*-
"""20cm（创业板/科创板）涨停事件面板 —— 基于新浪日线全市场抓取。

本地 hikyuu 库不含 30/68 开头的股票，因此 20cm 板块的形态回测需单独构建。
样本口径：D0 = 收盘封涨停（20cm）日，D1 开盘买入。

输出: /Users/whiszsy/hikyuu/tools/hk_pattern/_20cm_panel.csv
"""
import csv
import json
import os
import time
import concurrent.futures as cf
import requests

HS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
OUT_CSV = '/Users/whyszsy/hikyuu/tools/hk_pattern/_20cm_panel.csv'
CACHE = '/tmp/hk_20cm_kline.json'
HOLDS = (1, 2, 3, 5, 10)


def fetch(code):
    u = ('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.'
         'getKLineData?symbol=%s&scale=240&ma=no&datalen=1600' % code)
    for i in range(5):
        try:
            d = requests.get(u, timeout=15, headers=HS).json()
            if d:
                return code, [dict(date=x['day'], open=float(x['open']), close=float(x['close']),
                                   high=float(x['high']), low=float(x['low']),
                                   vol=float(x['volume']) / 100.0) for x in d]
        except Exception:
            time.sleep(1.0 + i)
    return code, []


def main():
    codes = []
    for node, pre in (('sz_a', 'sz30'), ('sh_a', 'sh688')):
        page = 1
        while True:
            u = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                 'Market_Center.getHQNodeData?page=%d&num=100&sort=symbol&asc=1&node=%s'
                 % (page, node))
            try:
                d = requests.get(u, timeout=20, headers=HS).json()
            except Exception as e:
                print('列表接口失败:', node, page, e)
                break
            if not isinstance(d, list) or not d:
                break
            for x in d:
                s = x.get('code')
                if not s:
                    continue
                if pre == 'sz30' and s.startswith('30'):
                    codes.append('sz' + s)
                elif pre == 'sh688' and s.startswith('688'):
                    codes.append('sh' + s)
            if len(d) < 100:
                break
            page += 1
            if page > 60:
                break
    codes = sorted(set(codes))
    print('20cm 标的数', len(codes))

    cache = {}
    if os.path.exists(CACHE):
        cache = json.load(open(CACHE, encoding='utf-8'))
    need = [c for c in codes if c not in cache]
    print('待抓取', len(need))
    t0 = time.time()
    with cf.ThreadPoolExecutor(8) as ex:
        for i, (c, rows) in enumerate(ex.map(fetch, need)):
            if rows:
                cache[c] = rows
            if (i + 1) % 300 == 0:
                print('  %d/%d %.0fs' % (i + 1, len(need), time.time() - t0))
    json.dump(cache, open(CACHE, 'w', encoding='utf-8'))
    print('K线缓存完成', len(cache), '%.0fs' % (time.time() - t0))

    rows_out = []
    for c, kl in cache.items():
        if len(kl) < 120:
            continue
        o = [x['open'] for x in kl]
        cl = [x['close'] for x in kl]
        h = [x['high'] for x in kl]
        lo = [x['low'] for x in kl]
        v = [x['vol'] for x in kl]
        dt = [x['date'] for x in kl]
        n = len(cl)
        pc = cl[:]
        for i in range(1, n):
            pc[i] = cl[i - 1]
        limit = [round(pc[i] * 1.2 + 1e-9, 2) for i in range(n)]
        for i in range(65, n - 11):
            if cl[i] < limit[i] - 0.005:
                continue
            chg = (cl[i] / pc[i] - 1) * 100
            if chg < 10:
                continue
            j = i + 1
            v5 = sum(v[i - 4:i + 1]) / 5
            d1 = i - 1
            ma20_d1 = sum(cl[d1 - 19:d1 + 1]) / 20
            dev20_d1 = (cl[d1] / ma20_d1 - 1) * 100
            hi20_d1 = max(h[d1 - 19:d1 + 1])
            lo20_d1 = min(lo[d1 - 19:d1 + 1])
            pos20_d1 = (cl[d1] - lo20_d1) / (hi20_d1 - lo20_d1) * 100 if hi20_d1 > lo20_d1 else 50.0
            ma20 = sum(cl[i - 19:i + 1]) / 20
            dev20 = (cl[i] / ma20 - 1) * 100
            hi20 = max(h[i - 19:i + 1])
            lo20 = min(lo[i - 19:i + 1])
            row = dict(code=c, date=dt[i], chg=round(chg, 3),
                       amp=round((h[i] - lo[i]) / pc[i] * 100, 2),
                       seal=1,
                       one_word=int(o[i] >= limit[i] - 0.005 and lo[i] >= limit[i] - 0.005),
                       opened=int(lo[i] < limit[i] - 0.005),
                       up_shadow=round((h[i] - cl[i]) / pc[i] * 100, 2),
                       cpos=round((cl[i] - lo[i]) / (h[i] - lo[i]) * 100, 1) if h[i] > lo[i] else 100.0,
                       vr5=round(v[i] / v5, 2) if v5 else 0,
                       dev20=round(dev20, 2), dev20_d1=round(dev20_d1, 2),
                       pos20=round((cl[i] - lo20) / (hi20 - lo20) * 100, 1) if hi20 > lo20 else 50.0,
                       pos20_d1=round(pos20_d1, 2),
                       pre3=round((cl[i] / cl[i - 3] - 1) * 100, 2),
                       pre5=round((cl[i] / cl[i - 5] - 1) * 100, 2),
                       pre10=round((cl[i] / cl[i - 10] - 1) * 100, 2),
                       d1_gap=round((o[j] / cl[i] - 1) * 100, 2),
                       d1_oc=round((cl[j] / o[j] - 1) * 100, 2))
            for H in HOLDS:
                k2 = j + H
                row['ret%d' % H] = round((cl[k2] / o[j] - 1) * 100, 4) if k2 < n else ''
            rows_out.append(row)
    print('20cm 涨停事件', len(rows_out))
    if rows_out:
        with open(OUT_CSV, 'w', newline='', encoding='utf-8-sig') as f:
            w = csv.DictWriter(f, fieldnames=list(rows_out[0].keys()))
            w.writeheader()
            for r in rows_out:
                w.writerow(r)
        print('written', OUT_CSV)
    else:
        print('无事件样本')


if __name__ == '__main__':
    main()
