# -*- coding: utf-8 -*-
"""涨停股形态回测：本地 hikyuu 日线自建「涨停事件」，统计信号日次日/多日表现。

信号日 D0 = 收盘涨停日（按各板块涨跌停幅度判定：主板10%、创业板/科创板20%、ST 5%）。
D1 = 次日开盘买入（最早可买），持有到 D1+H 收盘（T+1）。
所有过滤条件仅使用 D0 收盘时已知的信息。
"""
import json
import numpy as np
import hikyuu as hku

START = hku.Datetime(20160101)
END = hku.Datetime(20261118)
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_bt.json'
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
        for i in range(21, n - 11):
            # 收盘封涨停（允许四舍五入误差）
            if c[i] < limit[i] - 0.005:
                continue
            if c[i] / prev_c[i] - 1 < lp / 100 - 0.005:
                continue
            j = i + 1
            v5 = v[i - 5:i].mean()
            v10 = v[i - 10:i].mean()
            if v5 <= 0:
                continue
            # 封板结构
            one_word = (o[i] >= limit[i] - 0.005)   # 一字板
            to_seal = (lo[i] < limit[i] - 0.005)     # 曾开板(下影未到板)
            hi20 = h[i - 20:i].max()
            row = dict(
                code=mc, date=dt[i],
                chg=round(float((c[i] / prev_c[i] - 1) * 100), 2),
                vr5=round(float(v[i] / v5), 2),
                vr10=round(float(v[i] / v10), 2) if v10 > 0 else None,
                turnover_proxy=round(float(v[i] / (v[i - 20:i].mean() * 20) * 100), 2),
                one_word=bool(one_word),
                open_board=bool(to_seal),
                seal_ratio=round(float((c[i] - lo[i]) / (h[i] - lo[i]) * 100), 1) if h[i] > lo[i] else 100.0,
                pos20=round(float((c[i] - lo[i - 20:i].min()) / (hi20 - lo[i - 20:i].min()) * 100), 1)
                if hi20 > lo[i - 20:i].min() else 50.0,
                m5=round(float(c[i - 5:i].mean()), 3),
                m10=round(float(c[i - 10:i].mean()), 3),
                m20=round(float(c[i - 20:i].mean()), 3),
                above_ma5=bool(c[i] > c[i - 5:i].mean()),
                above_ma20=bool(c[i] > c[i - 20:i].mean()),
                days_from_ma20=round(float((c[i] / c[i - 20:i].mean() - 1) * 100), 2),
                # 连板数（近10日内涨停次数）
                n_zt10=int(sum(1 for x in range(i - 9, i + 1) if c[x] >= limit[x] - 0.005)),
                d1_gap=round(float((o[j] / c[i] - 1) * 100), 2),
                d1_oc=round(float((c[j] / o[j] - 1) * 100), 2),
            )
            for H in HOLDS:
                k2 = j + H
                row['h%d' % H] = round(float((c[k2] / o[j] - 1) * 100), 2) if k2 < n else None
            # 涨停后路径（相对涨停日收盘）
            path = []
            for t in range(1, 11):
                k2 = j + t - 1
                path.append(round(float((c[k2] / c[i] - 1) * 100), 2) if k2 < n else None)
            row['path'] = path
            recs.append(row)
    print('总涨停事件', len(recs))
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(recs, f, ensure_ascii=False)
    print('written', OUT)


if __name__ == '__main__':
    main()
