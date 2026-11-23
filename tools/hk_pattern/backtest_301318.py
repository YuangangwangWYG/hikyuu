# -*- coding: utf-8 -*-
"""维海德(301318) 形态回测。

今日形态（2026-11-23）：
  · 20cm 创业板，涨幅 +20.01%，收盘=最高=21.53（封板收盘）
  · 低开 -1.17%（17.73），9:37 触及涨停，10:00 后开板，11:30 回封，收盘一直封住
  · 振幅 24.25%，换手 7.54%，量比(5日) 2.83、实时量比 5.37
  · D-1(11-20) 收盘 17.94，偏离 MA20 -13.61%，20 日位置 1.47%（深跌后的坑底）

回测口径：20cm 封板收盘 + D-1 破 MA20（低位反包）→ 后续表现
输出: /Users/whyszsy/hikyuu/tools/hk_pattern/_301318_bt.json
"""
import json
import numpy as np
import hikyuu as hku

START = hku.Datetime(20160101)
END = hku.Datetime(20261118)
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_301318_bt.json'
HOLDS = (1, 2, 3, 5, 10, 15, 20)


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


def group(recs):
    g = {}
    g['all'] = {('h%d' % H): stats([r['h%d' % H] for r in recs]) for H in HOLDS}
    g['all']['d1_gap'] = stats([r['d1_gap'] for r in recs])
    g['all']['d1_oc'] = stats([r['d1_oc'] for r in recs])
    g['all']['path'] = [stats([r['path'][t] for r in recs])['mean'] for t in range(20)]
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
        if not code.startswith(('30', '68')):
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
        pc = np.roll(c, 1)
        pc[0] = c[0]
        limit = np.round(pc * 1.2 + 1e-9, 2)
        for i in range(65, n - 21):
            if c[i] < limit[i] - 0.005:          # 必须收盘封涨停
                continue
            if c[i] / pc[i] - 1 < 0.15:          # 涨幅 >= 15%
                continue
            j = i + 1
            v5 = v[i - 4:i + 1].mean()
            if v5 <= 0:
                continue
            d1 = i - 1
            ma20_d1 = float(c[d1 - 19:d1 + 1].mean())
            dev20_d1 = (c[d1] / ma20_d1 - 1) * 100
            hi20_d1 = float(h[d1 - 19:d1 + 1].max())
            lo20_d1 = float(lo[d1 - 19:d1 + 1].min())
            pos20_d1 = (c[d1] - lo20_d1) / (hi20_d1 - lo20_d1) * 100 if hi20_d1 > lo20_d1 else 50.0
            ma20 = float(c[i - 19:i + 1].mean())
            dev20 = (c[i] / ma20 - 1) * 100
            hi20 = float(h[i - 19:i + 1].max())
            lo20 = float(lo[i - 19:i + 1].min())
            row = dict(
                code=mc, date=dt[i],
                chg=round(float((c[i] / pc[i] - 1) * 100), 2),
                vr5=round(float(v[i] / v5), 2),
                amp=round(float((h[i] - lo[i]) / pc[i] * 100), 2),
                opened=int(lo[i] < limit[i] - 0.005),
                one_word=int(o[i] >= limit[i] - 0.005 and lo[i] >= limit[i] - 0.005),
                dev20_d1=round(float(dev20_d1), 2),
                pos20_d1=round(float(pos20_d1), 2),
                dev20=round(float(dev20), 2),
                pos20=round(float((c[i] - lo20) / (hi20 - lo20) * 100), 1) if hi20 > lo20 else 50.0,
                pre3=round(float((c[i] / c[i - 3] - 1) * 100), 2),
                pre5=round(float((c[i] / c[i - 5] - 1) * 100), 2),
                d1_gap=round(float((o[j] / c[i] - 1) * 100), 2),
                d1_oc=round(float((c[j] / o[j] - 1) * 100), 2),
            )
            for H in HOLDS:
                k2 = j + H
                row['h%d' % H] = round(float((c[k2] / o[j] - 1) * 100), 2) if k2 < n else None
            row['path'] = [round(float((c[j + t - 1] / c[i] - 1) * 100), 2) if j + t - 1 < n else None
                           for t in range(1, 21)]
            recs.append(row)
    print('20cm 封板样本', len(recs))

    groups = {
        'A 封板(20cm涨>=15%)': recs,
        'B 封板+D-1低位(破MA20)': [r for r in recs if r['dev20_d1'] < 0],
        'C 封板+D-1低位+20日位置<50%': [r for r in recs if r['dev20_d1'] < 0 and r['pos20_d1'] < 50],
        'D 封板+D-1低位+前3日跌>5%': [r for r in recs if r['dev20_d1'] < 0 and r['pre3'] < -5],
        'E 封板+D-1低位+前3日跌>8%': [r for r in recs if r['dev20_d1'] < 0 and r['pre3'] < -8],
        'F 封板+一字板': [r for r in recs if r['one_word']],
        'G 封板+开过板': [r for r in recs if r['opened']],
        'H 封板+D-1高位(>MA20+15%)': [r for r in recs if r['dev20_d1'] > 15],
        'I 2024年后': [r for r in recs if r['date'] >= '2024-01-01'],
        'J 2025年后': [r for r in recs if r['date'] >= '2025-01-01'],
        'K 2026年': [r for r in recs if r['date'] >= '2026-01-01'],
    }
    out = {}
    for name, g in groups.items():
        if not g:
            continue
        out[name] = group(g)
        a = out[name]['all']
        print('\n== %s n=%d' % (name, a['h1']['n']))
        print('  次日跳空%+.2f%%(高开%.0f%%) 次日开-收%+.2f%%' % (
            a['d1_gap']['mean'], a['d1_gap']['win'], a['d1_oc']['mean']))
        print('  ' + ' | '.join('持%d日 %+.2f%%(胜%.0f%%)' % (
            H, a['h%d' % H]['mean'], a['h%d' % H]['win']) for H in HOLDS))
        print('  路径: ' + ' '.join('%d:%+.1f' % (t + 1, a['path'][t]) for t in range(12)))

    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
