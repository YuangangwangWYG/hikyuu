# -*- coding: utf-8 -*-
"""维海德形态回测（基于全市场涨停事件面板）。

面板 _zt_features_v2.csv 含 93,392 个全市场涨停事件，每个事件带：
  · board  = 涨跌幅上限（10 主板 / 20 创业板科创板）
  · seal   = 是否收盘封住涨停
  · opened = 是否开过板
  · dev20_d1 / pos20_d1 = D-1 收盘的偏离 MA20 与 20 日位置（低位判定）
  · pre3 / pre5        = D0 之前的累计涨幅
  · ret1..ret10        = D1 开盘买入持有 H 日的收益

维海德 2026-11-23 形态对应：board=20, seal=1, chg=20.01, opened=1,
                            dev20_d1=-13.61, pos20_d1=1.47, pre3<-5
输出: /Users/whyszsy/hikyuu/tools/hk_pattern/_301318_bt.json
"""
import json
import numpy as np
import pandas as pd

PANEL = '/Users/whyszsy/hikyuu/tools/hk_pattern/_zt_features_v2.csv'
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_301318_bt.json'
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
    g['d1_gap_proxy'] = stats(df['d1_gap'].tolist()) if 'd1_gap' in df.columns else None
    return g


def main():
    df = pd.read_csv(PANEL, encoding='utf-8-sig')
    df['date'] = pd.to_datetime(df['date'])
    print('面板样本', len(df))

    c20 = df[df['board'] == 20]
    c10 = df[df['board'] == 10]
    print('20cm 事件 %d，10cm 事件 %d' % (len(c20), len(c10)))

    groups = {
        'A 20cm封板(涨>=15%)': c20[(c20['seal'] == 1) & (c20['chg'] >= 15)],
        'B 20cm封板+D-1低位(破MA20)': c20[(c20['seal'] == 1) & (c20['chg'] >= 15) & (c20['dev20_d1'] < 0)],
        'C 20cm封板+低位+20日位置<50%':
            c20[(c20['seal'] == 1) & (c20['chg'] >= 15) & (c20['dev20_d1'] < 0) & (c20['pos20_d1'] < 50)],
        'D 20cm封板+低位+前5日跌>5%':
            c20[(c20['seal'] == 1) & (c20['chg'] >= 15) & (c20['dev20_d1'] < 0) & (c20['pre5'] < -5)],
        'E 20cm封板+低位+前5日跌>8%':
            c20[(c20['seal'] == 1) & (c20['chg'] >= 15) & (c20['dev20_d1'] < 0) & (c20['pre5'] < -8)],
        'F 20cm封板+开过板': c20[(c20['seal'] == 1) & (c20['chg'] >= 15) & (c20['opened'] == 1)],
        'G 20cm封板+一字': c20[(c20['seal'] == 1) & (c20['chg'] >= 15) & (c20['one_word'] == 1)],
        'H 20cm炸板': c20[(c20['seal'] == 0) & (c20['chg'] >= 15)],
        'I 20cm炸板+低位': c20[(c20['seal'] == 0) & (c20['chg'] >= 15) & (c20['dev20_d1'] < 0)],
        'J 20cm全部事件': c20,
        'K 10cm封板+D-1低位': c10[(c10['seal'] == 1) & (c10['dev20_d1'] < 0)],
        'L 全部封板': df[df['seal'] == 1],
        'M 全部事件(基准)': df,
    }
    # 分年份
    for y in (2024, 2025, 2026):
        groups['N 20cm封板+低位 %d年' % y] = c20[
            (c20['seal'] == 1) & (c20['chg'] >= 15) & (c20['dev20_d1'] < 0)
            & (c20['date'].dt.year == y)]

    out = {}
    for name, g in groups.items():
        if not len(g):
            continue
        out[name] = group(g)
        a = out[name]
        print('\n== %s n=%d' % (name, len(g)))
        print('  ' + ' | '.join('持%d日 %+.2f%%(胜%.0f%%,中位%+.2f%%)' % (
            H, a['h%d' % H]['mean'], a['h%d' % H]['win'], a['h%d' % H]['med']) for H in HOLDS))

    # D 组逐年
    print('\n== D组(20cm封板+低位+前5日跌>5%) 逐年 ==')
    dd = groups['D 20cm封板+低位+前5日跌>5%']
    for y in sorted(dd['date'].dt.year.unique()):
        sub = dd[dd['date'].dt.year == y]
        print('  %d n=%-4d 1日 %+.2f%%(胜%.0f%%) 3日 %+.2f%%(胜%.0f%%) 5日 %+.2f%%(胜%.0f%%) 10日 %+.2f%%(胜%.0f%%)' % (
            y, len(sub),
            stats(sub['ret1'].tolist())['mean'], stats(sub['ret1'].tolist())['win'],
            stats(sub['ret3'].tolist())['mean'], stats(sub['ret3'].tolist())['win'],
            stats(sub['ret5'].tolist())['mean'], stats(sub['ret5'].tolist())['win'],
            stats(sub['ret10'].tolist())['mean'], stats(sub['ret10'].tolist())['win']))

    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
