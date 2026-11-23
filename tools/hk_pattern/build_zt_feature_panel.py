# -*- coding: utf-8 -*-
"""构建「涨停事件」特征面板（用于上涨概率模型）。

样本定义：D0 = 收盘涨停日（主板10%、创业板/科创板20%）。
特征全部只用 D0 收盘时已知的信息（严格无前视），另含 D-1 的快照特征与大盘环境。

输出: /Users/whyszsy/hikyuu/tools/hk_pattern/_zt_features.csv
标签：D1 开盘买入持有 H 日的收益 > 0（默认 H=3）
"""
import csv
import numpy as np
import hikyuu as hku

START = hku.Datetime(20160101)
END = hku.Datetime(20261118)
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_zt_features.csv'
HOLDS = (1, 2, 3, 5, 10)


def limit_pct(code, name):
    if 'ST' in name.upper():
        return 5.0
    if code.startswith(('30', '68')):
        return 20.0
    return 10.0


def main():
    hku.load_hikyuu()
    sm = hku.StockManager.instance()

    # ---- 市场等权指数（用于大盘环境）
    stocks = []
    for st in sm.get_stock_list():
        mc = st.market_code
        # A 股类全市场：主板(1) + 创业板(8) + 科创板(9)
        if st.type not in (1, 8, 9) or mc[:2].lower() not in ('sh', 'sz'):
            continue
        if 'ST' in st.name or '退' in st.name:
            continue
        stocks.append(st)
    print('候选股票', len(stocks))

    # 市场等权：先算每只的日收益序列，再按日取均值
    daily_ret = {}     # date -> list of ret
    bars = {}          # (market_code) -> dict of arrays
    for st in stocks:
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
        amt = a['amount'].astype(float)
        dt = [str(x)[:10] for x in a['datetime']]
        bars[st.market_code] = dict(o=o, c=c, h=h, lo=lo, v=v, amt=amt, dt=dt,
                                    name=st.name, code=st.market_code[2:])
        pc = np.roll(c, 1)
        pc[0] = c[0]
        ret = c / pc - 1.0
        for i, d in enumerate(dt):
            daily_ret.setdefault(d, []).append(ret[i])
    print('有数据的股票', len(bars))
    mkt = {}
    mkt_ma20 = {}
    for d, rs in daily_ret.items():
        mkt[d] = float(np.mean(rs))
    mdates = sorted(mkt.keys())
    mret = np.array([mkt[d] for d in mdates])
    for i, d in enumerate(mdates):
        w = mret[max(0, i - 19):i + 1]
        mkt_ma20[d] = float(w.mean())
    print('市场等权序列', len(mdates))

    # ---- 逐股构造事件特征
    rows = []
    for mc, b in bars.items():
        o, c, h, lo, v, amt, dt = b['o'], b['c'], b['h'], b['lo'], b['v'], b['amt'], b['dt']
        n = len(c)
        name = b['name']
        code = b['code']
        lp = limit_pct(code, name)
        pc = np.roll(c, 1)
        pc[0] = c[0]
        ret = c / pc - 1.0
        limit = np.round(pc * (1 + lp / 100) + 1e-9, 2)
        for i in range(65, n - 11):
            if c[i] < limit[i] - 0.005:
                continue
            if c[i] / pc[i] - 1 < lp / 100 - 0.005:
                continue
            j = i + 1
            d0 = dt[i]
            d1 = dt[j]

            def ma(k, off=0):
                idx = i + off
                return float(c[idx - k + 1:idx + 1].mean())

            ma5, ma10, ma20, ma60 = ma(5), ma(10), ma(20), ma(60)
            hi20 = float(h[i - 19:i + 1].max())
            lo20 = float(lo[i - 19:i + 1].min())
            hi60 = float(h[i - 59:i + 1].max())
            lo60 = float(lo[i - 59:i + 1].min())
            v5 = float(v[i - 4:i + 1].mean())
            v10 = float(v[i - 9:i + 1].mean())
            v20 = float(v[i - 19:i + 1].mean())
            # 前期涨幅
            pre5 = float((c[i] / c[i - 5] - 1) * 100)
            pre10 = float((c[i] / c[i - 10] - 1) * 100)
            pre20 = float((c[i] / c[i - 20] - 1) * 100)
            pre60 = float((c[i] / c[i - 60] - 1) * 100)
            # D-1 特征
            ma20_d1 = float(c[i - 20:i].mean())
            dev20_d1 = float((c[i - 1] / ma20_d1 - 1) * 100)
            hi20_d1 = float(h[i - 20:i].max())
            lo20_d1 = float(lo[i - 20:i].min())
            pos20_d1 = float((c[i - 1] - lo20_d1) / (hi20_d1 - lo20_d1) * 100) if hi20_d1 > lo20_d1 else 50.0
            # 连板
            zt10 = int(sum(1 for x in range(i - 9, i + 1) if c[x] >= limit[x] - 0.005))
            zt20 = int(sum(1 for x in range(max(1, i - 19), i + 1) if c[x] >= limit[x] - 0.005))
            # 涨停封单质量：能否封住（收盘=涨停价），是否曾开板
            seal = bool(c[i] >= limit[i] - 0.005)
            one_word = bool(o[i] >= limit[i] - 0.005 and lo[i] >= limit[i] - 0.005)
            opened = bool(lo[i] < limit[i] - 0.005)
            up_shadow = float((h[i] - c[i]) / pc[i] * 100)
            cpos = float((c[i] - lo[i]) / (h[i] - lo[i]) * 100) if h[i] > lo[i] else 100.0
            # 大盘环境
            mret0 = mkt.get(d0, 0.0)
            mdev = float((mkt[d0] / mkt_ma20[d0] - 1) * 100) if d0 in mkt_ma20 else 0.0
            m5 = float(np.mean([mkt[x] for x in mdates[max(0, mdates.index(d0) - 4):mdates.index(d0) + 1]])) \
                if d0 in mdates else 0.0
            m20 = float(np.mean([mkt[x] for x in mdates[max(0, mdates.index(d0) - 19):mdates.index(d0) + 1]])) \
                if d0 in mdates else 0.0

            row = dict(
                code=mc, date=d0, next_date=d1, name=name, board=lp,
                # —— 形态
                chg=round(float(ret[i] * 100), 3),
                amp=round(float((h[i] - lo[i]) / pc[i] * 100), 3),
                seal=int(seal), one_word=int(one_word), opened=int(opened),
                up_shadow=round(up_shadow, 3), cpos=round(cpos, 2),
                zt10=zt10, zt20=zt20,
                # —— 量能
                vr5=round(v[i] / v5, 3) if v5 > 0 else 0.0,
                vr10=round(v[i] / v10, 3) if v10 > 0 else 0.0,
                vr20=round(v[i] / v20, 3) if v20 > 0 else 0.0,
                turnover_proxy=round(v[i] / v20 * 100, 3),
                # —— 位置
                dev20=round((c[i] / ma20 - 1) * 100, 3),
                dev60=round((c[i] / ma60 - 1) * 100, 3),
                dev20_d1=round(dev20_d1, 3),
                pos20=round((c[i] - lo20) / (hi20 - lo20) * 100, 2) if hi20 > lo20 else 50.0,
                pos20_d1=round(pos20_d1, 2),
                pos60=round((c[i] - lo60) / (hi60 - lo60) * 100, 2) if hi60 > lo60 else 50.0,
                pre5=round(pre5, 3), pre10=round(pre10, 3),
                pre20=round(pre20, 3), pre60=round(pre60, 3),
                # —— 均线多头
                ma_bull=round((ma5 - ma10) / ma10 * 100, 3),
                ma20_slope=round((ma20 - float(c[i - 40:i - 20].mean())) / ma20 * 100, 3),
                above_ma5=int(c[i] > ma5), above_ma20=int(c[i] > ma20),
                # —— 波动
                vol20=round(float(np.std(np.diff(np.log(c[i - 20:i + 1]))) * 10000), 3),
                # —— 大盘
                mkt_ret=round(mret0 * 100, 4),
                mkt_dev20=round(mdev, 3),
                mkt_mom5=round(m5 * 100, 4),
                mkt_mom20=round(m20 * 100, 4),
            )
            for H in HOLDS:
                k2 = j + H
                row['ret%d' % H] = round(float((c[k2] / o[j] - 1) * 100), 4) if k2 < n else ''
            rows.append(row)
    print('涨停事件', len(rows))

    fields = list(rows[0].keys())
    with open(OUT, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    print('written', OUT)


if __name__ == '__main__':
    main()
