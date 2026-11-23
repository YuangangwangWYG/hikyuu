# -*- coding: utf-8 -*-
"""精细化回测：曼卡龙今日形态的精确匹配与参数敏感性。

曼卡龙 2026-11-23 形态：
  D0: 涨幅 +16.09%，20cm 触及涨停 10.14（收盘 9.81 炸板），振幅 22.96%，
      换手 10.32%，量比 6.23，前3日累计 −13.6%（9.45→8.20），20日位置约 0
  D1: 开盘买入（最早可买）

精确匹配条件（全部只用 D0 收盘已知信息）：
  涨幅>=10% + 触及涨停 + 收盘未封板 + 前3日跌幅>8% + 偏离MA20<0
"""
import json
import numpy as np
import hikyuu as hku

START = hku.Datetime(20160101)
END = hku.Datetime(20261118)
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_300945_fine.json'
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
        for i in range(65, n - 21):
            if c[i] / pc[i] - 1 < 0.10:
                continue
            if h[i] < limit[i] - 0.005:
                continue
            if c[i] >= limit[i] - 0.005:
                continue                       # 收盘封板，排除
            v5 = v[i - 4:i + 1].mean()
            if v5 <= 0:
                continue
            j = i + 1
            pre3 = (c[i] / c[i - 3] - 1) * 100
            ma20 = float(c[i - 20:i + 1].mean())
            dev20 = (c[i] / ma20 - 1) * 100
            hi20 = float(h[i - 20:i + 1].max())
            lo20 = float(lo[i - 20:i + 1].min())
            row = dict(
                code=mc, date=dt[i], is20=is20,
                chg=round(float((c[i] / pc[i] - 1) * 100), 2),
                vr5=round(float(v[i] / v5), 2),
                amp=round(float((h[i] - lo[i]) / pc[i] * 100), 2),
                up_shadow=round(float((h[i] - c[i]) / pc[i] * 100), 2),
                low_pre3=round(float(pre3), 2),
                dev20=round(float(dev20), 2),
                pos20=round(float((c[i] - lo20) / (hi20 - lo20) * 100), 1) if hi20 > lo20 else 50.0,
                d1_gap=round(float((o[j] / c[i] - 1) * 100), 2),
                d1_oc=round(float((c[j] / o[j] - 1) * 100), 2),
            )
            for H in HOLDS:
                k2 = j + H
                row['h%d' % H] = round(float((c[k2] / o[j] - 1) * 100), 2) if k2 < n else None
            row['path'] = [round(float((c[j + t - 1] / c[i] - 1) * 100), 2) if j + t - 1 < n else None
                           for t in range(1, 21)]
            recs.append(row)
    print('炸板样本', len(recs))

    groups = {
        'A 精确(涨>=10%+炸板+连跌>8%+低位)':
            [r for r in recs if r['low_pre3'] < -8 and r['dev20'] < 0],
        'B 炸板+连跌>8%': [r for r in recs if r['low_pre3'] < -8],
        'C 炸板+连跌>5%': [r for r in recs if r['low_pre3'] < -5],
        'D 炸板+低位': [r for r in recs if r['dev20'] < 0],
        'E 炸板+连跌>8%+低位+量比>=3':
            [r for r in recs if r['low_pre3'] < -8 and r['dev20'] < 0 and r['vr5'] >= 3],
        'F 炸板+连跌>8%+低位+20cm':
            [r for r in recs if r['low_pre3'] < -8 and r['dev20'] < 0 and r['is20']],
        'G 炸板(全样本)': recs,
    }
    out = {}
    for name, g in groups.items():
        if not g:
            continue
        out[name] = dict(
            n=len(g),
            holds={('h%d' % H): stats([r['h%d' % H] for r in g]) for H in HOLDS},
            d1_gap=stats([r['d1_gap'] for r in g]),
            d1_oc=stats([r['d1_oc'] for r in g]),
            path=[stats([r['path'][t] for r in g])['mean'] for t in range(20)],
        )
        a = out[name]
        print('\n== %s n=%d' % (name, a['n']))
        print('  次日跳空%+.2f%%(高开%.0f%%) 次日开-收%+.2f%%' % (
            a['d1_gap']['mean'], a['d1_gap']['win'], a['d1_oc']['mean']))
        print('  ' + ' | '.join('持%d日 %+.2f%%(胜%.0f%%)' % (
            H, a['holds']['h%d' % H]['mean'], a['holds']['h%d' % H]['win']) for H in HOLDS))
        print('  路径: ' + ' '.join('%d:%+.1f' % (t + 1, a['path'][t]) for t in range(20)))

    # ---- 参数敏感性：A 组
    print('\n== A 组参数敏感性（连跌阈值 × 低位阈值）')
    sens = []
    for p3 in (-3, -5, -8, -10):
        for dv in (0, 10):
            g = [r for r in recs if r['low_pre3'] < p3 and r['dev20'] < dv]
            if not g:
                continue
            h5 = stats([r['h5'] for r in g])
            h10 = stats([r['h10'] for r in g])
            sens.append(dict(pre3=p3, dev20=dv, n=len(g),
                             h5=h5['mean'], h5w=h5['win'], h10=h10['mean'], h10w=h10['win']))
            print('  连跌<%d%% 且 偏离MA20<%d%%: n=%-5d 持5日%+.2f%%(胜%.0f%%) 持10日%+.2f%%(胜%.0f%%)' % (
                p3, dv, len(g), h5['mean'], h5['win'], h10['mean'], h10['win']))
    out['sens'] = sens

    # ---- 分年
    print('\n== A 组分年')
    for y in sorted({r['date'][:4] for r in groups['A 精确(涨>=10%+炸板+连跌>8%+低位)']}):
        g = [r for r in groups['A 精确(涨>=10%+炸板+连跌>8%+低位)'] if r['date'][:4] == y]
        h5 = stats([r['h5'] for r in g])
        h10 = stats([r['h10'] for r in g])
        print('  %s n=%-4d 持5日 %+.2f%%(胜%.0f%%) 持10日 %+.2f%%(胜%.0f%%)' % (
            y, len(g), h5['mean'], h5['win'], h10['mean'], h10['win']))

    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
