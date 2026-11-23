# -*- coding: utf-8 -*-
"""20cm 本地库全链路验证：hikyuu API 读取 → 数值一致性 → 覆盖统计。"""
import h5py
from collections import Counter
import os

import numpy as np

import hikyuu as hku

hku.load_hikyuu()
sm = hku.StockManager.instance()

gem = [st for st in sm if st.type == 8]
star = [st for st in sm if st.type == 9]
print('StockManager: 创业板 %d 只, 科创板 %d 只, 合计 %d 只'
      % (len(gem), len(star), len(gem) + len(star)))

# 1) 覆盖与最新日期
lasts = {}
for st in gem + star:
    k = st.get_kdata(hku.Query(-3, None, 'DAY', hku.Query.NO_RECOVER))
    if len(k):
        lasts[st.market_code] = str(k[-1].datetime)[:10]
cnt = Counter(lasts.values())
print('最新日期分布 TOP5:', cnt.most_common(5))
print('读取到数据的标的: %d / %d' % (len(lasts), len(gem) + len(star)))

# 2) 抽样数值一致性：与 HDF5 原始值比对
D = '/Users/whyszsy/CodeBuddy/hikyuu-project/data/'
files = {'SZ': 'sz_day.h5', 'SH': 'sh_day.h5'}
bad = 0
checked = 0
for st in (gem + star)[:40] + (gem + star)[-40:]:
    mkt = st.market_code[:2]
    fn = files.get(mkt)
    if not fn:
        continue
    with h5py.File(D + fn, 'r') as f:
        node = f['data'][st.market_code]
        raw = [(str(int(r['datetime']))[:8], r['openPrice'] / 1000, r['highPrice'] / 1000,
                r['lowPrice'] / 1000, r['closePrice'] / 1000, r['transAmount'] * 0.1,
                r['transCount']) for r in node[-5:]]
    k = st.get_kdata(hku.Query(-5, None, 'DAY', hku.Query.NO_RECOVER))
    for i, r in enumerate(k):
        d = str(r.datetime)[:10].replace('-', '')
        if d != raw[i][0]:
            print('   [日期不符] %s: %s vs %s' % (st.market_code, d, raw[i][0]))
            bad += 1
            continue
        exp = raw[i]
        got = (r.open, r.high, r.low, r.close, r.amount, r.volume)
        for j, (g, e) in enumerate(zip(got, exp[1:])):
            if abs(float(g) - float(e)) > max(0.001, abs(float(e)) * 1e-4):
                print('   [数值不符] %s %s 字段%d: %s vs %s' % (st.market_code, d, j, g, e))
                bad += 1
                break
        checked += 1
print('数值一致性: 比对 %d 行, 不符 %d 处' % (checked, bad))

# 3) 衍生周期可用性
ok = 0
err = 0
for st in (gem + star)[::40]:
    try:
        w = st.get_kdata(hku.Query(-20, None, 'WEEK', hku.Query.NO_RECOVER))
        m = st.get_kdata(hku.Query(-12, None, 'MONTH', hku.Query.NO_RECOVER))
        if len(w) and len(m):
            ok += 1
    except Exception as e:
        err += 1
        print('   [衍生周期异常] %s: %s' % (st.market_code, e))
print('衍生周期 (周/月) 可用: %d 只, 异常 %d 只' % (ok, err))

# 4) 5 分钟线可用性
ok5 = 0
for st in (gem + star)[::40]:
    try:
        k5 = st.get_kdata(hku.Query(-20, None, 'MIN5', hku.Query.NO_RECOVER))
        if len(k5):
            ok5 += 1
    except Exception as e:
        print('   [5分钟异常] %s: %s' % (st.market_code, e))
print('5 分钟线可用: %d 只' % ok5)
