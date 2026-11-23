# -*- coding: utf-8 -*-
"""补齐本地 hikyuu 之后的日线（腾讯/新浪），输出到本地缓存。

本地 hikyuu 日线止于 2026-11-18，之后用新浪日线补齐。
输出: /Users/whyszsy/hikyuu/tools/hk_pattern/_tail_daily.json
      {market_code: [{date, open, close, high, low, vol}, ...]}   仅 date > 2026-11-18
"""
import json
import os
import time
import concurrent.futures as cf
import requests

OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_tail_daily.json'
AFTER = '2026-11-16'      # 本地数据在 11-17/11-18/11-19 有断档，从 11-16 起补
HS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}


def fetch(sym):
    u = ('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.'
         'getKLineData?symbol=%s&scale=240&ma=no&datalen=12' % sym)
    for i in range(4):
        try:
            d = requests.get(u, timeout=12, headers=HS).json()
            rows = [dict(date=x['day'], open=float(x['open']), close=float(x['close']),
                         high=float(x['high']), low=float(x['low']),
                         vol=float(x['volume']) / 100.0)
                    for x in d if x['day'] > AFTER]
            # 去重（同一日期只保留一条）
            seen = {}
            for x in rows:
                seen[x['date']] = x
            rows = [seen[k] for k in sorted(seen)]
            return sym, rows
        except Exception:
            time.sleep(1.0 + i)
    return sym, []


def main():
    import hikyuu as hku
    hku.load_hikyuu()
    sm = hku.StockManager.instance()
    syms = []
    for st in sm.get_stock_list():
        mc = st.market_code
        # A 股类全市场：主板(1) + 创业板(8) + 科创板(9)
        if st.type not in (1, 8, 9) or mc[:2].lower() not in ('sh', 'sz'):
            continue
        if 'ST' in st.name or '退' in st.name:
            continue
        syms.append(mc.lower())
    print('股票数', len(syms))

    out = {}
    t0 = time.time()
    with cf.ThreadPoolExecutor(8) as ex:
        for i, (sym, rows) in enumerate(ex.map(fetch, syms)):
            if rows:
                out[sym] = rows
            if (i + 1) % 500 == 0:
                print('  %d/%d 用时 %.0fs' % (i + 1, len(syms), time.time() - t0))
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False)
    print('written', OUT, len(out), '只, 用时 %.0fs' % (time.time() - t0))


if __name__ == '__main__':
    main()
