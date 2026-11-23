# -*- coding: utf-8 -*-
"""形态 + 第 6 日放量突破确认 的历史验证。

确认规则：形态第 5 日之后 1~2 个交易日内，出现
  最高价 > 第 4 日最高价  且  成交量 > 第 5 日成交量 × 1.2
以确认日收盘价买入，统计 T+1/2/3/5/10 收益。
"""
import json
import numpy as np
import hikyuu as hku

START = hku.Datetime(20150101)
END = hku.Datetime(20261118)
HZ = (1, 2, 3, 5, 10)


def detect(a):
    o = a['open'].astype(float)
    c = a['close'].astype(float)
    h = a['high'].astype(float)
    lo = a['low'].astype(float)
    v = a['volume'].astype(float)
    n = len(c)
    prev = np.roll(c, 1)
    prev[0] = c[0]
    ret = c / prev - 1.0
    amp = (h - lo) / prev
    vprev = np.roll(v, 1)
    vprev[0] = v[0]
    vr = np.where(vprev > 0, v / vprev, 0.0)

    out = []
    for i in range(40, n):
        s = i - 4
        w = ret[s:i + 1]
        cum = c[i] / c[s - 1] - 1.0
        if not (0.04 <= cum <= 0.14):
            continue
        if not (w[:4] > 0).all():
            continue
        if not (-0.04 <= w[4] <= 0.015):
            continue
        if (w > 0).sum() < 4:
            continue
        if amp[s:i + 1].max() < 0.07:
            continue
        if vr[s + 1:i + 1].max() < 2.0:
            continue
        shrink = v[i] / v[i - 1] if v[i - 1] > 0 else 9.0
        if shrink > 0.90:
            continue
        lb = max(0, s - 20)
        wlo = lo[lb:s + 1].min()
        whi = h[lb:s + 1].max()
        pos20 = (c[s] - wlo) / (whi - wlo) if whi > wlo else 0.5
        if pos20 > 0.45:
            continue
        if s >= 11 and c[s - 1] / c[s - 11] - 1.0 > 0.12:
            continue
        ci = s + int(np.argmax(amp[s:i + 1]))
        if ci - s not in (3, 4):
            continue
        if (h[ci] - max(o[ci], c[ci])) / c[ci - 1] < 0.03:
            continue
        out.append((i, h[s + 3], v[i]))
    return out


def main():
    hku.load_hikyuu()
    sm = hku.StockManager.instance()
    ev = []
    base_n = {k: 0 for k in HZ}
    base_s = {k: 0.0 for k in HZ}
    base_w = {k: 0 for k in HZ}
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
        if len(k) < 60:
            continue
        a = k.to_np()
        c = a['close'].astype(float)
        v = a['volume'].astype(float)
        h = a['high'].astype(float)
        for hz in HZ:
            if len(c) > hz:
                r = c[hz:] / c[:-hz] - 1.0
                base_n[hz] += len(r)
                base_s[hz] += float(r.sum())
                base_w[hz] += int((r > 0).sum())
        for (i, d4h, d5v) in detect(a):
            j = None
            for cand in (i + 1, i + 2):
                if cand >= len(c):
                    break
                if h[cand] > d4h and v[cand] > d5v * 1.2:
                    j = cand
                    break
            if j is None:
                continue
            row = dict(code=st.market_code, j=j)
            for hz in HZ:
                row['f%d' % hz] = float(c[j + hz] / c[j] - 1.0) if j + hz < len(c) else None
            ev.append(row)
        done += 1
        if done % 800 == 0:
            print('done', done, 'events', len(ev), flush=True)
    json.dump(ev, open('/Users/whyszsy/hikyuu/tools/hk_pattern/_backtest_confirm.json', 'w'))
    print('\n确认样本', len(ev))
    print('%-5s %-6s %-9s %-9s %-8s' % ('持有', '样本', '均值', '中位数', '胜率'))
    for hz in HZ:
        vals = np.array([e['f%d' % hz] for e in ev if e['f%d' % hz] is not None])
        print('T+%-3d %-6d %+8.2f%% %+8.2f%% %7.1f%%' % (
            hz, len(vals), vals.mean() * 100, np.median(vals) * 100, (vals > 0).mean() * 100))


if __name__ == '__main__':
    main()
