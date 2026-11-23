# -*- coding: utf-8 -*-
"""常铝股份式形态（4 连阳 + 放量长上影 + 缩量回调）全历史回测。

形态定义（与最近筛选一致）:
  D1..D4 连阳, 5 日累计 +4%~+14%, 振幅峰值 >=7%, 量能放大 >=2x,
  D5 缩量回调(-4%~+1.5%), 起点位于 20 日区间下 45%, 前 10 日涨幅 <=12%,
  振幅峰值出现在 D4/D5 且上影 >=3%。
"""
import json
import numpy as np
import hikyuu as hku

START = hku.Datetime(20150101)
END = hku.Datetime(20261118)
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_backtest_full.json'
HORIZONS = (1, 2, 3, 5, 10)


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

    idx = []
    look = 40
    for i in range(look, n):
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
        max_amp = amp[s:i + 1].max()
        if max_amp < 0.07:
            continue
        max_vr = vr[s + 1:i + 1].max()
        if max_vr < 2.0:
            continue
        shrink = v[i] / v[i - 1] if v[i - 1] > 0 else 9
        if shrink > 0.90:
            continue
        lb = max(0, s - 20)
        wlo = lo[lb:s + 1].min()
        whi = h[lb:s + 1].max()
        pos20 = (c[s] - wlo) / (whi - wlo) if whi > wlo else 0.5
        if pos20 > 0.45:
            continue
        pre10 = c[s - 1] / c[s - 11] - 1.0 if s >= 11 else 0
        if pre10 > 0.12:
            continue
        ci = s + int(np.argmax(amp[s:i + 1]))
        if ci - s not in (3, 4):
            continue
        us = (h[ci] - max(o[ci], c[ci])) / c[ci - 1]
        if us < 0.03:
            continue
        idx.append((i, float(max_vr), float(cum), float(pos20)))
    return idx


def main():
    hku.load_hikyuu()
    sm = hku.StockManager.instance()
    stks = sm.get_stock_list()
    print('stocks', len(stks), flush=True)
    ev = []
    base_n = {k: 0 for k in HORIZONS}
    base_s = {k: 0.0 for k in HORIZONS}
    base_w = {k: 0 for k in HORIZONS}
    done = 0
    for st in stks:
        code = st.market_code
        if code[:2].lower() not in ('sh', 'sz', 'bj'):
            continue
        if st.type not in (1, 8, 9):   # A股(1) + 创业板(8) + 科创板(9)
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
        for hz in HORIZONS:
            if len(c) > hz:
                r = c[hz:] / c[:-hz] - 1.0
                base_n[hz] += len(r)
                base_s[hz] += float(r.sum())
                base_w[hz] += int((r > 0).sum())
        for (i, mvr, cum, pos) in detect(a):
            row = dict(code=code, i=i, mvr=mvr, cum=cum, pos=pos)
            for hz in HORIZONS:
                j = i + hz
                row['f%d' % hz] = float(c[j] / c[i] - 1.0) if j < len(c) else None
            ev.append(row)
        done += 1
        if done % 800 == 0:
            print('done', done, 'events', len(ev), flush=True)
    print('total events', len(ev))
    json.dump(ev, open(OUT, 'w'), ensure_ascii=False)

    print('\n%-6s %-6s %-9s %-9s %-8s | %-10s %-8s' % ('持有', '样本', '均值', '中位数', '胜率', '基准均值', '基准胜率'))
    for hz in HORIZONS:
        vals = np.array([r['f%d' % hz] for r in ev if r['f%d' % hz] is not None])
        bm = base_s[hz] / base_n[hz]
        bw = base_w[hz] / base_n[hz]
        print('T+%-4d %-6d %+8.2f%% %+8.2f%% %7.1f%% | %+9.2f%% %7.1f%%'
              % (hz, len(vals), vals.mean() * 100, np.median(vals) * 100,
                 (vals > 0).mean() * 100, bm * 100, bw * 100))
    # 分层：量能峰值
    print('\n按量能峰值分层 (T+5):')
    for lo_, hi_ in [(2.0, 3.0), (3.0, 5.0), (5.0, 99)]:
        vals = np.array([r['f5'] for r in ev if r['f5'] is not None and lo_ <= r['mvr'] < hi_])
        if len(vals):
            print('量比 %.1f~%.1f  n=%d  avg=%+.2f%%  胜率=%.1f%%'
                  % (lo_, hi_, len(vals), vals.mean() * 100, (vals > 0).mean() * 100))
    return ev


if __name__ == '__main__':
    main()
