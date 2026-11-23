# -*- coding: utf-8 -*-
"""补充回测：「涨停前一交易日(D-1)收盘仍在 MA20 下方」的涨停事件后续表现。

与 11-19 报告的口径差异：
  原口径  = 涨停当日(D0)收盘破 MA20 → 需等收盘才知道，属事后视角
  本口径  = D-1 收盘破 MA20（盘中已知，无前视）→ D0 涨停 → D1 开盘买入
后者才是「低位因子筛选」实际可用的一手。
"""
import json
import numpy as np
import hikyuu as hku

START = hku.Datetime(20160101)
END = hku.Datetime(20261118)
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_prelow_bt.json'
HOLDS = (1, 2, 3, 5, 10)


def limit_pct(code, name):
    if 'ST' in name.upper():
        return 5.0
    if code.startswith(('30', '68')):
        return 20.0
    return 10.0


def stats(vals):
    a = np.array([x for x in vals if x is not None], dtype=float)
    if len(a) == 0:
        return None
    return dict(n=int(len(a)), mean=round(float(a.mean()), 2),
                med=round(float(np.median(a)), 2),
                win=round(float((a > 0).mean() * 100), 1),
                gt5=round(float((a > 5).mean() * 100), 1),
                lt5=round(float((a < -5).mean() * 100), 1),
                p25=round(float(np.percentile(a, 25)), 2),
                p75=round(float(np.percentile(a, 75)), 2))


def main():
    hku.load_hikyuu()
    sm = hku.StockManager.instance()
    recs = []
    for st in sm.get_stock_list():
        mc = st.market_code
        # A 股类全市场：主板(1) + 创业板(8) + 科创板(9)
        if st.type not in (1, 8, 9) or mc[:2].lower() not in ('sh', 'sz'):
            continue
        if 'ST' in st.name or '退' in st.name:
            continue
        code = mc[2:]
        try:
            k = st.get_kdata(hku.Query(START, END, 'DAY', hku.Query.NO_RECOVER))
        except Exception:
            continue
        if len(k) < 120:
            continue
        a = k.to_np()
        o = a['open'].astype(float)
        c = a['close'].astype(float)
        h = a['high'].astype(float)
        lo = a['low'].astype(float)
        v = a['volume'].astype(float)
        dt = [str(x)[:10] for x in a['datetime']]
        n = len(c)
        prev_c = np.roll(c, 1)
        prev_c[0] = c[0]
        lp = limit_pct(code, st.name)
        limit = np.round(prev_c * (1 + lp / 100) + 1e-9, 2)
        for i in range(22, n - 11):
            if c[i] < limit[i] - 0.005:
                continue
            if c[i] / prev_c[i] - 1 < lp / 100 - 0.005:
                continue
            j = i + 1
            # D-1 收盘的因子（盘中已知）
            d1 = i - 1
            ma20_d1 = c[d1 - 19:d1 + 1].mean()
            ma10_d1 = c[d1 - 9:d1 + 1].mean()
            hi20 = h[d1 - 19:d1 + 1].max()
            lo20 = lo[d1 - 19:d1 + 1].min()
            v5 = v[d1 - 4:d1 + 1].mean()
            one_word = (o[i] >= limit[i] - 0.005) and (lo[i] >= limit[i] - 0.005)
            zt10 = int(sum(1 for x in range(i - 9, i + 1) if c[x] >= limit[x] - 0.005))
            row = dict(
                code=mc, date=dt[i], prev_date=dt[d1],
                dev20_pre=round(float((c[d1] / ma20_d1 - 1) * 100), 2),
                pos20_pre=round(float((c[d1] - lo20) / (hi20 - lo20) * 100), 1) if hi20 > lo20 else 50.0,
                vr5_pre=round(float(v[d1] / v5), 2) if v5 > 0 else None,
                one_word=bool(one_word), n_zt10=zt10,
                d1_gap=round(float((o[j] / c[i] - 1) * 100), 2),
                d1_oc=round(float((c[j] / o[j] - 1) * 100), 2),
            )
            for H in HOLDS:
                k2 = j + H
                row['h%d' % H] = round(float((c[k2] / o[j] - 1) * 100), 2) if k2 < n else None
            row['path'] = [round(float((c[j + t - 1] / c[i] - 1) * 100), 2) if j + t - 1 < n else None
                           for t in range(1, 11)]
            recs.append(row)
    print('涨停事件', len(recs))
    json.dump(recs, open(OUT, 'w', encoding='utf-8'), ensure_ascii=False)
    print('written', OUT)


if __name__ == '__main__':
    main()
