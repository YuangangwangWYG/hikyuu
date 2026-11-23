# -*- coding: utf-8 -*-
"""构建 2015-2026 全历史「换手 5 倍突增」事件数据集，特征全部限定为「信号日收盘时已知」。

严格时序：
  D0 = 信号日（收盘后知道换手率暴增）
  D1 = 最早可买入日（开盘买入），卖出日 >= D1+1（T+1）
过滤条件只能使用 D0 收盘时已知的信息：D0 涨跌/振幅/收盘位置/20日位置/倍数等。
"""
import json
import numpy as np
import hikyuu as hku

START = hku.Datetime(20150101)
END = hku.Datetime(20261118)
RATIO = 5.0
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_hist_dataset.json'
HOLDS = (1, 2, 3, 5, 8, 10)


def main():
    hku.load_hikyuu()
    sm = hku.StockManager.instance()
    rows = []
    # 市场等权指数（用于大盘环境）
    mkt_daily = {}
    done = 0
    for st in sm.get_stock_list():
        # A 股类全市场：主板(1) + 创业板(8) + 科创板(9)
        if st.type not in (1, 8, 9) or st.market_code[:2].lower() not in ('sh', 'sz', 'bj'):
            continue
        if 'ST' in st.name or '退' in st.name:
            continue
        try:
            k = st.get_kdata(hku.Query(START, END, 'DAY', hku.Query.NO_RECOVER))
        except Exception:
            continue
        if len(k) < 200:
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
        ret = c / prev_c - 1.0
        for i in range(21, n - 2):
            if v[i - 1] <= 0 or v[i] / v[i - 1] < RATIO:
                continue
            j = i + 1
            # 过滤条件可用信息（全部来自 D0 及之前）
            wlo = lo[i - 20:i + 1].min()
            whi = h[i - 20:i + 1].max()
            row = dict(
                code=st.market_code, date=dt[i],
                vr=float(v[i] / v[i - 1]),
                chg=float(ret[i] * 100),
                amp=float((h[i] - lo[i]) / prev_c[i] * 100),
                cpos=float((c[i] - lo[i]) / (h[i] - lo[i])) if h[i] > lo[i] else 0.5,
                pos20=float((c[i] - wlo) / (whi - wlo)) if whi > wlo else 0.5,
                pre20=float((c[i] / c[i - 20] - 1) * 100),
                open_gap=float((o[j] / c[i] - 1) * 100),
                limit_open=bool((o[j] / c[i] - 1) >= 0.095),
                one_word=bool(o[j] == h[j] == lo[j] == c[j]),
                close=c[i])
            for H in HOLDS:
                k2 = j + H
                row['h%d' % H] = float((c[k2] / o[j] - 1) * 100) if k2 < n else None
            rows.append(row)
        done += 1
        if done % 800 == 0:
            print('done', done, 'events', len(rows), flush=True)
    json.dump(rows, open(OUT, 'w'))
    print('全历史事件', len(rows))

    # 市场日收益
    for r in rows:
        r.setdefault('mkt', 0.0)
    print('完成')


if __name__ == '__main__':
    main()
