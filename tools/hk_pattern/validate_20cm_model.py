# -*- coding: utf-8 -*-
"""20cm 模型的补充检验：形态分组统计（不依赖模型，纯规则）。

目的：回答「什么样的 20cm 涨停更可能继续涨」，并给出当前标的的规则化筛选。
输出: /Users/whyszsy/hikyuu/tools/hk_pattern/_20cm_rules.json
"""
import json
import os
import numpy as np
import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
PANEL = os.path.join(BASE, '_20cm_panel_v2.csv')
OUT = os.path.join(BASE, '_20cm_rules.json')
HOLDS = (1, 2, 3, 5, 10, 20)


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
    TEST = df['date'] >= '2024-01-01'
    ALL = df

    defs = {
        'A 20cm封板(全部)': df,
        'B + D-1低位(破MA20)': df[df['dev20_d1'] < 0],
        'C + 低位+20日位置<20%': df[(df['dev20_d1'] < 0) & (df['pos20_d1'] < 20)],
        'D + 低位+位置<20%+前5日跌>5%': df[(df['dev20_d1'] < 0) & (df['pos20_d1'] < 20) & (df['pre5'] < -5)],
        'E + 低位+位置<20%+前5日跌>8%': df[(df['dev20_d1'] < 0) & (df['pos20_d1'] < 20) & (df['pre5'] < -8)],
        'F + 开过板(非一字)': df[df['opened'] == 1],
        'G + 一字板': df[df['one_word'] == 1],
        'H + D-1高位(>MA20+15%)': df[df['dev20_d1'] > 15],
        'I + 缩量(vr5<1.5)': df[df['vr5'] < 1.5],
        'J + 放量(vr5>=2)': df[df['vr5'] >= 2],
        'K + 低位+放量': df[(df['dev20_d1'] < 0) & (df['vr5'] >= 2)],
        'L + 低位+缩量': df[(df['dev20_d1'] < 0) & (df['vr5'] < 1.5)],
        'M + 市场赚钱效应>0': df[df['money_effect'] > 0],
        'N + 市场赚钱效应<0': df[df['money_effect'] < 0],
        'O + 低位+赚钱效应>0': df[(df['dev20_d1'] < 0) & (df['money_effect'] > 0)],
        'P + 低位+赚钱效应<0': df[(df['dev20_d1'] < 0) & (df['money_effect'] < 0)],
        'Q + 创业板': df[df['board20'] == '创业板'],
        'R + 科创板': df[df['board20'] == '科创板'],
    }
    out = {}
    print('%-34s %6s %9s %9s %9s %9s' % ('分组', '样本', '1日', '3日', '5日', '10日'))
    for name, g in defs.items():
        if not len(g):
            continue
        out[name] = group(g)
        a = out[name]
        print('%-34s %6d %+8.2f%% %+8.2f%% %+8.2f%% %+8.2f%%' % (
            name, len(g), a['h1']['mean'], a['h3']['mean'], a['h5']['mean'], a['h10']['mean']))

    # 样本外（2024后）
    print('\n== 样本外(2024-01 起) ==')
    out_test = {}
    for name, g in defs.items():
        gg = g[g['date'] >= '2024-01-01']
        if len(gg) < 30:
            continue
        out_test[name] = group(gg)
        a = out_test[name]
        print('%-34s %6d %+8.2f%% %+8.2f%% %+8.2f%% %+8.2f%%  (胜率5日%.0f%%)' % (
            name, len(gg), a['h1']['mean'], a['h3']['mean'], a['h5']['mean'],
            a['h10']['mean'], a['h5']['win']))

    # D 组分年
    print('\n== D组(低位+位置<20%+前5日跌>5%) 分年 ==')
    dd = defs['D + 低位+位置<20%+前5日跌>5%']
    yearly = []
    for y in sorted(dd['date'].dt.year.unique()):
        sub = dd[dd['date'].dt.year == y]
        h1 = stats(sub['ret1'].tolist())
        h3 = stats(sub['ret3'].tolist())
        h5 = stats(sub['ret5'].tolist())
        h10 = stats(sub['ret10'].tolist())
        yearly.append(dict(year=int(y), n=len(sub),
                           h1=h1['mean'], h1w=h1['win'], h3=h3['mean'], h3w=h3['win'],
                           h5=h5['mean'], h5w=h5['win'], h10=h10['mean'], h10w=h10['win']))
        print('  %d n=%-4d 1日%+.2f%%(%.0f%%) 3日%+.2f%%(%.0f%%) 5日%+.2f%%(%.0f%%) 10日%+.2f%%(%.0f%%)' % (
            y, len(sub), h1['mean'], h1['win'], h3['mean'], h3['win'],
            h5['mean'], h5['win'], h10['mean'], h10['win']))

    # 全市场分年基准
    print('\n== 全样本分年基准 ==')
    base_y = []
    for y in sorted(df['date'].dt.year.unique()):
        sub = df[df['date'].dt.year == y]
        h1 = stats(sub['ret1'].tolist())
        h5 = stats(sub['ret5'].tolist())
        h10 = stats(sub['ret10'].tolist())
        base_y.append(dict(year=int(y), n=len(sub), h1=h1['mean'], h1w=h1['win'],
                           h5=h5['mean'], h5w=h5['win'], h10=h10['mean'], h10w=h10['win']))
        print('  %d n=%-5d 1日%+.2f%%(%.0f%%) 5日%+.2f%%(%.0f%%) 10日%+.2f%%(%.0f%%)' % (
            y, len(sub), h1['mean'], h1['win'], h5['mean'], h5['win'], h10['mean'], h10['win']))

    out['test_2024'] = out_test
    out['yearly_D'] = yearly
    out['yearly_base'] = base_y
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
