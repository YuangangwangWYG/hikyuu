# -*- coding: utf-8 -*-
"""20cm 涨停事件分组统计（用于维海德形态回测）。

维海德 2026-11-23 形态：20cm 封板收盘 + D-1 破 MA20 + D-1 20日位置≈0 + 前5日连跌
输出: /Users/whyszsy/hikyuu/tools/hk_pattern/_20cm_groups.json
"""
import json
import numpy as np
import pandas as pd

PANEL = '/Users/whyszsy/hikyuu/tools/hk_pattern/_20cm_panel.csv'
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_20cm_groups.json'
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


def group(df):
    g = {}
    for H in HOLDS:
        g['h%d' % H] = stats(df['ret%d' % H].tolist())
    g['d1_gap'] = stats(df['d1_gap'].tolist())
    g['d1_oc'] = stats(df['d1_oc'].tolist())
    return g


def main():
    df = pd.read_csv(PANEL, encoding='utf-8-sig')
    df['date'] = pd.to_datetime(df['date'])
    print('20cm 涨停事件', len(df), df['date'].min().date(), '~', df['date'].max().date())

    groups = {
        'A 20cm封板(全部)': df,
        'B 封板+D-1低位(破MA20)': df[df['dev20_d1'] < 0],
        'C 封板+低位+20日位置<20%': df[(df['dev20_d1'] < 0) & (df['pos20_d1'] < 20)],
        'D 封板+低位+位置<20%+前5日跌>5%':
            df[(df['dev20_d1'] < 0) & (df['pos20_d1'] < 20) & (df['pre5'] < -5)],
        'E 封板+低位+位置<20%+前5日跌>8%':
            df[(df['dev20_d1'] < 0) & (df['pos20_d1'] < 20) & (df['pre5'] < -8)],
        'F 封板+低位+前5日跌>5%': df[(df['dev20_d1'] < 0) & (df['pre5'] < -5)],
        'G 封板+低位+前3日跌>5%': df[(df['dev20_d1'] < 0) & (df['pre3'] < -5)],
        'H 封板+开过板': df[df['opened'] == 1],
        'I 封板+一字': df[df['one_word'] == 1],
        'J 封板+高位(D-1>MA20+15%)': df[df['dev20_d1'] > 15],
        'K 封板+量比>=2': df[df['vr5'] >= 2],
        'L 封板+低位+量比>=2': df[(df['dev20_d1'] < 0) & (df['vr5'] >= 2)],
        'M 2024年后': df[df['date'] >= '2024-01-01'],
        'N 2025年后': df[df['date'] >= '2025-01-01'],
        'O 2026年': df[df['date'] >= '2026-01-01'],
    }
    out = {}
    for name, g in groups.items():
        if not len(g):
            continue
        out[name] = group(g)
        a = out[name]
        print('\n== %s n=%d' % (name, len(g)))
        print('  次日跳空%+.2f%%(高开%.0f%%) 次日开-收%+.2f%%' % (
            a['d1_gap']['mean'], a['d1_gap']['win'], a['d1_oc']['mean']))
        print('  ' + ' | '.join('持%d日 %+.2f%%(胜%.0f%%,中位%+.2f%%)' % (
            H, a['h%d' % H]['mean'], a['h%d' % H]['win'], a['h%d' % H]['med']) for H in HOLDS))

    # D 组逐年
    print('\n== D组(低位+位置<20%+前5日跌>5%) 逐年 ==')
    dd = groups['D 封板+低位+位置<20%+前5日跌>5%']
    for y in sorted(dd['date'].dt.year.unique()):
        sub = dd[dd['date'].dt.year == y]
        print('  %d n=%-4d 1日 %+.2f%%(胜%.0f%%) 3日 %+.2f%%(胜%.0f%%) 5日 %+.2f%%(胜%.0f%%) 10日 %+.2f%%(胜%.0f%%)' % (
            y, len(sub),
            stats(sub['ret1'].tolist())['mean'], stats(sub['ret1'].tolist())['win'],
            stats(sub['ret3'].tolist())['mean'], stats(sub['ret3'].tolist())['win'],
            stats(sub['ret5'].tolist())['mean'], stats(sub['ret5'].tolist())['win'],
            stats(sub['ret10'].tolist())['mean'], stats(sub['ret10'].tolist())['win']))

    # 参数敏感性
    print('\n== 参数敏感性（D-1 位置阈值 × 前5日跌幅） ==')
    sens = []
    for pos in (10, 20, 30, 50):
        for p5 in (-3, -5, -8):
            g = df[(df['dev20_d1'] < 0) & (df['pos20_d1'] < pos) & (df['pre5'] < p5)]
            if not len(g):
                continue
            s1 = stats(g['ret1'].tolist())
            s3 = stats(g['ret3'].tolist())
            s5 = stats(g['ret5'].tolist())
            s10 = stats(g['ret10'].tolist())
            sens.append(dict(pos=pos, pre5=p5, n=len(g), h1=s1['mean'], h1w=s1['win'],
                             h3=s3['mean'], h3w=s3['win'], h5=s5['mean'], h5w=s5['win'],
                             h10=s10['mean'], h10w=s10['win']))
            print('  位置<%d%% 且 前5日<%d%%: n=%-5d 1日%+.2f%%(%.0f%%) 3日%+.2f%%(%.0f%%) '
                  '5日%+.2f%%(%.0f%%) 10日%+.2f%%(%.0f%%)' % (
                      pos, p5, len(g), s1['mean'], s1['win'], s3['mean'], s3['win'],
                      s5['mean'], s5['win'], s10['mean'], s10['win']))
    out['sens'] = sens

    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
