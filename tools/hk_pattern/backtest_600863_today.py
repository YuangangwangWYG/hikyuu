# -*- coding: utf-8 -*-
"""回测「放量突破 + 触及涨停」形态：D0 信号日收盘已知信息，D1 开盘买入。

600863 今日(2026-11-19)形态：涨幅 6.85%、盘中触及涨停 5.94 后炸板、
成交额 15.89 亿（半日量已 2.4 倍于昨日全天）、收盘 5.77 突破近 60 日高点 5.50。

由于今日尚未收盘，形态用「盘中特征」近似，并在全市场历史中寻找同类样本，
统计 D1 开盘买入后 1/2/3/5/10 日收益。
"""
import json
import numpy as np
import hikyuu as hku

START = hku.Datetime(20150101)
END = hku.Datetime(20261118)
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_today_pattern.json'
HOLDS = (1, 2, 3, 5, 10)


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
        if st.type != 1 or st.market_code[:2].lower() not in ('sh', 'sz'):
            continue
        # 仅主板（10% 涨跌停），排除创业板/科创板
        mc = st.market_code
        if not ((mc.startswith('SH60')) or (mc.startswith('SZ00'))):
            continue
        if 'ST' in st.name or '退' in st.name:
            continue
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
        ret = c / prev_c - 1.0
        # 主板 10% 涨停价（四舍五入到分）
        limit = np.round(prev_c * 1.1 + 1e-9, 2)
        for i in range(65, n - 11):
            if ret[i] < 0.05:
                continue
            v5 = v[i - 5:i].mean()
            if v5 <= 0 or v[i] / v5 < 2.0:
                continue
            hi20 = h[i - 20:i].max()
            hi60 = h[i - 60:i].max()
            if not (c[i] >= hi20 and c[i] >= hi60):
                continue
            touch = h[i] >= limit[i] * 0.995
            seal = c[i] >= limit[i] * 0.999
            if not touch:
                continue
            j = i + 1
            row = dict(
                code=st.market_code, date=dt[i],
                chg=round(float(ret[i] * 100), 2),
                vr=round(float(v[i] / v5), 2),
                upsh=round(float((h[i] - c[i]) / prev_c[i] * 100), 2),
                cpos=round(float((c[i] - lo[i]) / (h[i] - lo[i]) * 100), 1) if h[i] > lo[i] else 50.0,
                seal=bool(seal),
                d1_gap=round(float((o[j] / c[i] - 1) * 100), 2),
                d1_oc=round(float((c[j] / o[j] - 1) * 100), 2),
            )
            for H in HOLDS:
                k2 = j + H
                row['h%d' % H] = round(float((c[k2] / o[j] - 1) * 100), 2) if k2 < n else None
            recs.append(row)

    print('样本数', len(recs))
    groups = {
        '全部(放量突破+触板)': recs,
        '炸板(收盘未封板)': [r for r in recs if not r['seal']],
        '封板收盘': [r for r in recs if r['seal']],
        '炸板+上影>=2%': [r for r in recs if not r['seal'] and r['upsh'] >= 2],
        '炸板+收盘涨幅5-7%': [r for r in recs if not r['seal'] and 5 <= r['chg'] < 7],
        '炸板+收盘涨幅7-9.5%': [r for r in recs if not r['seal'] and 7 <= r['chg'] < 9.5],
        '炸板+上影>=2%+收盘位置>=60%': [r for r in recs if not r['seal'] and r['upsh'] >= 2 and r['cpos'] >= 60],
        '炸板+上影>=2%+收盘位置<60%': [r for r in recs if not r['seal'] and r['upsh'] >= 2 and r['cpos'] < 60],
        '炸板(2024年后)': [r for r in recs if not r['seal'] and r['date'] >= '2024-01-01'],
        '炸板(2025-2026)': [r for r in recs if not r['seal'] and r['date'] >= '2025-01-01'],
        '封板(2025-2026)': [r for r in recs if r['seal'] and r['date'] >= '2025-01-01'],
        '炸板+收涨<5%(2025-2026)': [r for r in recs if not r['seal'] and r['date'] >= '2025-01-01' and r['chg'] < 5],
        '炸板+收涨5-7%(2025-2026)': [r for r in recs if not r['seal'] and r['date'] >= '2025-01-01' and 5 <= r['chg'] < 7],
        '炸板+收涨7-9.5%(2025-2026)': [r for r in recs if not r['seal'] and r['date'] >= '2025-01-01' and 7 <= r['chg'] < 9.5],
        '炸板+上影>=2%(2025-2026)': [r for r in recs if not r['seal'] and r['date'] >= '2025-01-01' and r['upsh'] >= 2],
        '炸板+量比>=4(2025-2026)': [r for r in recs if not r['seal'] and r['date'] >= '2025-01-01' and r['vr'] >= 4],
    }
    out = {}
    for name, g in groups.items():
        out[name] = {('h%d' % H): stats([r['h%d' % H] for r in g]) for H in HOLDS}
        out[name]['d1_oc'] = stats([r['d1_oc'] for r in g])
        out[name]['d1_gap'] = stats([r['d1_gap'] for r in g])
        print('\n==', name, 'n=', len(g))
        for H in HOLDS:
            s = out[name]['h%d' % H]
            if s:
                print('  持%2d日 %s' % (H, s))
        print('  D1开盘买-收盘', out[name]['d1_oc'], '| D1跳空', out[name]['d1_gap'])

    # 同股历史：600863 单日涨幅>=5% 后
    st = sm.get_stock('sh600863')
    k = st.get_kdata(hku.Query(hku.Datetime(20050101), END, 'DAY', hku.Query.NO_RECOVER)).to_np()
    o = k['open'].astype(float)
    c = k['close'].astype(float)
    h = k['high'].astype(float)
    lo = k['low'].astype(float)
    dt = [str(x)[:10] for x in k['datetime']]
    own = []
    for i in range(1, len(c) - 11):
        if c[i] / c[i - 1] - 1 < 0.05:
            continue
        j = i + 1
        row = dict(date=dt[i], chg=round(float((c[i] / c[i - 1] - 1) * 100), 2))
        for H in HOLDS:
            k2 = j + H
            row['h%d' % H] = round(float((c[k2] / o[j] - 1) * 100), 2) if k2 < len(c) else None
        own.append(row)
    out['same_stock'] = own
    print('\n== 600863 自身 涨幅>=5% 历史（{} 次）'.format(len(own)))
    for H in HOLDS:
        s = stats([r['h%d' % H] for r in own])
        print('  持%2d日 %s' % (H, s))

    # 炸板样本按年份拆分
    print('\n== 炸板样本分年（持1日 / 持5日 / 持10日）')
    years = sorted({r['date'][:4] for r in recs if not r['seal']})
    for y in years:
        g = [r for r in recs if not r['seal'] and r['date'][:4] == y]
        s1 = stats([r['h1'] for r in g])
        s5 = stats([r['h5'] for r in g])
        s10 = stats([r['h10'] for r in g])
        print('  %s n=%5d  1日 %s  5日 %s  10日 %s' % (
            y, len(g), s1['mean'] if s1 else '-', s5['mean'] if s5 else '-',
            s10['mean'] if s10 else '-'),
            '| 胜率', s1['win'] if s1 else '-', '/', s10['win'] if s10 else '-')

    # 600863 自身触板（含炸板/封板）历史
    lim = np.round(np.roll(c, 1) * 1.1 + 1e-9, 2)
    touch_rows = []
    for i in range(1, len(c) - 11):
        if h[i] < lim[i] * 0.995:
            continue
        j = i + 1
        row = dict(date=dt[i], chg=round(float((c[i] / c[i - 1] - 1) * 100), 2),
                   seal=bool(c[i] >= lim[i] * 0.999))
        for H in HOLDS:
            k2 = j + H
            row['h%d' % H] = round(float((c[k2] / o[j] - 1) * 100), 2) if k2 < len(c) else None
        touch_rows.append(row)
    out['same_stock_touch'] = touch_rows
    print('\n== 600863 触板历史（{} 次），封板 {} 次'.format(
        len(touch_rows), sum(1 for r in touch_rows if r['seal'])))
    for H in HOLDS:
        s = stats([r['h%d' % H] for r in touch_rows])
        print('  持%2d日 %s' % (H, s))
    print('  触板明细:', [(r['date'], r['chg'], r['seal']) for r in touch_rows][-12:])
    with open(OUT, 'w') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
