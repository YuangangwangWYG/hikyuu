# -*- coding: utf-8 -*-
"""曼卡龙(300945) 2026-11-23 走势回测与上涨概率评估。

今日形态：低开8.60 → 最低8.20 → 冲高触及20cm涨停10.14 → 收9.81（未封板，+16.09%）
  · 振幅22.96%，换手10.32%，量比6.23
  · 前一日(11-20) 大跌-6.11%，短期连续回调后放量反包

回测口径：
  A. 全市场同类形态：20cm创业板/科创板 涨幅>=10% + 放量 + 触及涨停 + 炸板 → 后续表现
  B. 该股自身历史：涨幅>=10% 后的后续表现
输出: /Users/whyszsy/hikyuu/tools/hk_pattern/_300945_bt.json
"""
import json
import numpy as np
import hikyuu as hku

START = hku.Datetime(20160101)
END = hku.Datetime(20261118)
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_300945_bt.json'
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


def group(recs, name):
    g = {}
    g['all'] = {('h%d' % H): stats([r['h%d' % H] for r in recs]) for H in HOLDS}
    g['all']['d1_gap'] = stats([r['d1_gap'] for r in recs])
    g['all']['d1_oc'] = stats([r['d1_oc'] for r in recs])
    g['all']['path'] = [stats([r['path'][t] for r in recs])['mean'] for t in range(10)]
    return g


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
        is20 = code.startswith(('30', '68'))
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
        pc = np.roll(c, 1)
        pc[0] = c[0]
        lp = 20.0 if is20 else 10.0
        limit = np.round(pc * (1 + lp / 100) + 1e-9, 2)
        for i in range(65, n - 11):
            # 今日形态：涨幅 >= 7%、触及涨停（主板10cm与20cm都统计，分组时区分）
            if c[i] / pc[i] - 1 < 0.07:
                continue
            if h[i] < limit[i] - 0.005:
                continue
            v5 = v[i - 4:i + 1].mean()
            if v5 <= 0:
                continue
            j = i + 1
            # 前期连续下跌（近3日累计跌幅>5%）
            pre3 = (c[i] / c[i - 3] - 1) * 100
            row = dict(
                code=mc, date=dt[i], is20=is20, lp=lp,
                chg=round(float((c[i] / pc[i] - 1) * 100), 2),
                vr5=round(float(v[i] / v5), 2),
                seal=bool(c[i] >= limit[i] - 0.005),
                up_shadow=round(float((h[i] - c[i]) / pc[i] * 100), 2),
                seal_ratio=round(float((c[i] - lo[i]) / (h[i] - lo[i]) * 100), 1) if h[i] > lo[i] else 100.0,
                amp=round(float((h[i] - lo[i]) / pc[i] * 100), 2),
                low_pre3=round(float(pre3), 2),
                dev20=round(float((c[i] / c[i - 20:i].mean() - 1) * 100), 2),
                pos20=round(float((c[i] - lo[i - 20:i].min()) / (h[i - 20:i].max() - lo[i - 20:i].min()) * 100), 1)
                if h[i - 20:i].max() > lo[i - 20:i].min() else 50.0,
                d1_gap=round(float((o[j] / c[i] - 1) * 100), 2),
                d1_oc=round(float((c[j] / o[j] - 1) * 100), 2),
            )
            for H in HOLDS:
                k2 = j + H
                row['h%d' % H] = round(float((c[k2] / o[j] - 1) * 100), 2) if k2 < n else None
            row['path'] = [round(float((c[j + t - 1] / c[i] - 1) * 100), 2) if j + t - 1 < n else None
                           for t in range(1, 11)]
            recs.append(row)
    print('触板样本', len(recs), '其中 20cm', sum(1 for r in recs if r['is20']))

    groups = {
        '全部(触板)': recs,
        '20cm触板': [r for r in recs if r['is20']],
        '20cm炸板': [r for r in recs if r['is20'] and not r['seal']],
        '10cm炸板': [r for r in recs if not r['is20'] and not r['seal']],
        '炸板(收盘未封)': [r for r in recs if not r['seal']],
        '炸板+前期连跌>5%': [r for r in recs if not r['seal'] and r['low_pre3'] < -5],
        '炸板+放量(vr5>=2)': [r for r in recs if not r['seal'] and r['vr5'] >= 2],
        '炸板+连跌>5%+放量': [r for r in recs if not r['seal'] and r['low_pre3'] < -5 and r['vr5'] >= 2],
        '炸板+连跌>5%+低位': [r for r in recs if not r['seal'] and r['low_pre3'] < -5 and r['dev20'] < 0],
        '炸板+低位(偏离MA20<0)': [r for r in recs if not r['seal'] and r['dev20'] < 0],
        '封板收盘': [r for r in recs if r['seal']],
        '高位(偏离MA20>15%)': [r for r in recs if r['dev20'] > 15],
        '2024年后': [r for r in recs if r['date'] >= '2024-01-01'],
        '2025年后': [r for r in recs if r['date'] >= '2025-01-01'],
        '2026年': [r for r in recs if r['date'] >= '2026-01-01'],
    }
    out = {}
    for name, g in groups.items():
        if not g:
            continue
        out[name] = group(g, name)
        a = out[name]['all']
        print('\n== %s n=%d' % (name, len(g)))
        print('  次日跳空%+.2f%%(高开%.0f%%) | 次日开-收%+.2f%%' % (
            a['d1_gap']['mean'], a['d1_gap']['win'], a['d1_oc']['mean']))
        print('  ' + ' | '.join('持%d日 %+.2f%%(胜%.0f%%)' % (H, a['h%d' % H]['mean'], a['h%d' % H]['win'])
                                for H in HOLDS))
        print('  路径: ' + ' '.join('%d:%+.1f' % (t + 1, a['path'][t]) for t in range(10)))

    # ---- 该股自身历史
    st = sm.get_stock('sz300945')
    k = st.get_kdata(hku.Query(hku.Datetime(20210210), END, 'DAY', hku.Query.NO_RECOVER)).to_np()
    o = k['open'].astype(float)
    c = k['close'].astype(float)
    h = k['high'].astype(float)
    v = k['volume'].astype(float)
    dt = [str(x)[:10] for x in k['datetime']]
    own = []
    for i in range(1, len(c) - 11):
        if c[i] / c[i - 1] - 1 < 0.10:
            continue
        j = i + 1
        row = dict(date=dt[i], chg=round(float((c[i] / c[i - 1] - 1) * 100), 2),
                   vr5=round(float(v[i] / v[i - 5:i].mean()), 2))
        for H in HOLDS:
            k2 = j + H
            row['h%d' % H] = round(float((c[k2] / o[j] - 1) * 100), 2) if k2 < len(c) else None
        own.append(row)
    out['own_10pct'] = own
    print('\n== 300945 自身涨幅>=10%% 历史（%d 次）' % len(own))
    for H in HOLDS:
        s = stats([r['h%d' % H] for r in own])
        print('  持%2d日 %s' % (H, s))
    print('  明细:', [(r['date'], r['chg'], r['h5']) for r in own][-12:])

    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
