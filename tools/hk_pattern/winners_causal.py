# -*- coding: utf-8 -*-
"""关键检验：把「事后共振」替换为「事前可知的共振代理变量」。

背景：发现「同日正收益占比」与 10 日收益相关系数 +0.398，但它是事后信息（要等 10 天）。
需要找出它的「事前代理」——即信号日收盘时就能知道的横截面特征：
  - 当日信号股票数量（共振广度）
  - 当日信号的板块集中度 / 集中于哪些概念
  - 当日信号股票的涨跌分布（如多数上涨 = 情绪健康）
  - 当日这些股票自身的形态一致性（如都收阳、都在低位）
"""
import json
from collections import Counter, defaultdict

import numpy as np

BASE = '/Users/whyszsy/hikyuu'
SRC = '/tmp/hk_2026.json'
EV = BASE + '/tools/hk_pattern/_hist_dataset_clean.json'
META = '/tmp/em_stock_meta.json'
OUT = BASE + '/tools/hk_pattern/_winners_causal.json'


def norm(c):
    c = c.upper()
    return c[2:] if c[:2] in ('SH', 'SZ', 'BJ') else c


def agg(v):
    a = np.array([x for x in v if x is not None], dtype=float)
    if len(a) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(a), avg=a.mean(), med=float(np.median(v)) if False else float(np.median(a)),
                win=float((a > 0).mean() * 100))


def main():
    data = json.load(open(SRC))
    meta = json.load(open(META))
    bars_map = {norm(c): r for c, r in data.items()}
    rows = [r for r in json.load(open(EV)) if r['date'] < '2026-11-18' and r['date'] >= '2026-01-01']

    recs = []
    for r in rows:
        rec = bars_map.get(norm(r['code']))
        if not rec or r['h10'] is None:
            continue
        m = meta.get(norm(r['code']), {})
        recs.append(dict(r, name=m.get('name', ''), industry=m.get('industry', ''),
                         concepts=m.get('concepts', '')))
    print('样本', len(recs))

    by_day = defaultdict(list)
    for r in recs:
        by_day[r['date']].append(r)

    # ---- 事后共振（仅作参照，不可用）----
    for d, sub in by_day.items():
        n_pos = sum(1 for r in sub if r['h10'] > 0)
        for r in sub:
            r['POST_pos_ratio'] = n_pos / len(sub)

    # ---- 事前横截面特征（信号日收盘可知）----
    for d, sub in by_day.items():
        n = len(sub)
        ind_c = Counter(r['industry'] for r in sub)
        concept_c = Counter()
        for r in sub:
            for c in (r['concepts'] or '').split(','):
                if c:
                    concept_c[c] += 1
        top_ind, top_ind_n = ind_c.most_common(1)[0]
        top_con, top_con_n = concept_c.most_common(1)[0] if concept_c else ('', 0)
        # 该股是否属于当日最大行业 / 属于当日最大概念
        for r in sub:
            r['PRE_n'] = n
            r['PRE_hhi'] = sum((v / n) ** 2 for v in ind_c.values())
            r['PRE_top_ind_ratio'] = top_ind_n / n
            r['PRE_in_top_ind'] = 1 if r['industry'] == top_ind else 0
            r['PRE_in_top_concept'] = 1 if top_con and top_con in (r['concepts'] or '').split(',') else 0
            r['PRE_top_concept_ratio'] = top_con_n / n
            r['PRE_up_ratio'] = sum(1 for x in sub if x['chg'] > 0) / n
            r['PRE_mean_chg'] = float(np.mean([x['chg'] for x in sub]))
            r['PRE_mean_amp'] = float(np.mean([x['amp'] for x in sub]))
            r['PRE_mean_vr'] = float(np.mean([x['vr'] for x in sub]))
            r['PRE_median_pre20'] = float(np.median([x['pre20'] for x in sub]))
            r['PRE_median_pos20'] = float(np.median([x['pos20'] for x in sub]))

    # ---- 相关性对比 ----
    print('\n=== 各特征与 10 日收益的相关性 ===')
    h10 = np.array([r['h10'] for r in recs])
    feats = [('POST 同日正收益占比(事后,不可用)', 'POST_pos_ratio'),
             ('PRE 当日信号数量', 'PRE_n'),
             ('PRE 行业集中度HHI', 'PRE_hhi'),
             ('PRE 最大行业占比', 'PRE_top_ind_ratio'),
             ('PRE 属当日最大行业', 'PRE_in_top_ind'),
             ('PRE 属当日最大概念', 'PRE_in_top_concept'),
             ('PRE 最大概念占比', 'PRE_top_concept_ratio'),
             ('PRE 当日上涨股票占比', 'PRE_up_ratio'),
             ('PRE 当日平均涨跌', 'PRE_mean_chg'),
             ('PRE 当日平均振幅', 'PRE_mean_amp'),
             ('PRE 当日平均倍数', 'PRE_mean_vr'),
             ('PRE 当日median前20日涨幅', 'PRE_median_pre20'),
             ('PRE 当日median20日位置', 'PRE_median_pos20'),
             ('个股: 换手倍数', 'vr'), ('个股: 信号日涨跌', 'chg'),
             ('个股: 信号日振幅', 'amp'), ('个股: 前20日涨幅', 'pre20'),
             ('个股: 20日位置', 'pos20'), ('个股: 收盘位置', 'cpos'),
             ('个股: 次日开盘跳空', 'open_gap')]
    corr = {}
    for nm, key in feats:
        v = np.array([r[key] if r.get(key) is not None else np.nan for r in recs], dtype=float)
        m = ~np.isnan(v)
        c = float(np.corrcoef(v[m], h10[m])[0, 1]) if m.sum() > 30 else 0.0
        corr[nm] = round(c, 3)
        flag = '  ← 事后变量' if nm.startswith('POST') else ''
        print('  %-34s corr = %+.3f%s' % (nm, c, flag))

    # ---- 用事前变量做分档检验 ----
    print('\n=== 事前变量的分档效果 ===')
    for nm, key, cuts in [('当日信号数量', 'PRE_n', [0, 5, 10, 15, 20, 999]),
                          ('当日上涨股票占比', 'PRE_up_ratio', [-1, 0.3, 0.5, 0.7, 2]),
                          ('最大概念占比', 'PRE_top_concept_ratio', [-1, 0.15, 0.3, 0.5, 2]),
                          ('当日平均涨跌', 'PRE_mean_chg', [-99, 0, 2, 5, 99])]:
        print('--- %s ---' % nm)
        for a, b in zip(cuts[:-1], cuts[1:]):
            sub = [r for r in recs if a <= r[key] < b]
            if len(sub) < 25:
                continue
            ag = agg([r['h10'] for r in sub])
            n_pos = sum(1 for r in sub if r['h10'] > 0)
            print('  [%6.1f,%6.1f) n=%-5d 均值%+6.2f%% 胜率%5.1f%% 正收益占比%5.1f%%'
                  % (a, b, len(sub), ag['avg'], ag['win'], n_pos / len(sub) * 100))

    # ---- 属/不属于当日最大概念的对比 ----
    print('\n=== 「属于当日最大概念」对比 ===')
    for lab, fn in (('属于当日最大概念', lambda r: r['PRE_in_top_concept'] == 1),
                    ('不属于', lambda r: r['PRE_in_top_concept'] == 0),
                    ('属于当日最大行业', lambda r: r['PRE_in_top_ind'] == 1),
                    ('不属于当日最大行业', lambda r: r['PRE_in_top_ind'] == 0)):
        sub = [r for r in recs if fn(r)]
        ag = agg([r['h10'] for r in sub])
        n_pos = sum(1 for r in sub if r['h10'] > 0)
        print('  %-16s n=%-5d 均值%+6.2f%% 胜率%5.1f%% 正收益占比%5.1f%%'
              % (lab, len(sub), ag['avg'], ag['win'], n_pos / len(sub) * 100))

    # ---- 样本外检验：事前打分器 ----
    print('\n=== 事前打分器（只用信号日收盘可知信息）+ 样本外检验 ===')

    def pre_score(r):
        s = 0.0
        s += r['PRE_up_ratio'] * 40          # 当天同板块多数上涨 = 情绪健康
        s += r['PRE_in_top_concept'] * 12    # 属于当日最大概念
        s += min(0, r['PRE_mean_chg']) * 4   # 当日整体偏弱时更好
        s -= max(0, r['PRE_top_concept_ratio'] - 0.3) * 20  # 过度拥挤扣分
        return s
    for r in recs:
        r['_p'] = pre_score(r)
    h1 = [r for r in recs if r['date'] < '2026-07-01']
    h2 = [r for r in recs if r['date'] >= '2026-07-01']
    for lab, sub in (('上半年(训练)', h1), ('下半年(测试)', h2)):
        o = sorted(sub, key=lambda x: -x['_p'])
        k = max(20, len(o) // 5)
        at = agg([r['h10'] for r in o[:k]])
        ar = agg([r['h10'] for r in o[k:]])
        print('  %-14s Top20%% n=%-5d 均值%+6.2f%% 胜率%5.1f%%  |  其余 n=%-5d 均值%+6.2f%%'
              % (lab, at['n'], at['avg'], at['win'], ar['n'], ar['avg']))
    # 每日 Top N
    print('\n=== 事前打分器：每日 Top N ===')
    for N in (1, 2, 3):
        sel = []
        for d, sub in by_day.items():
            sel += sorted(sub, key=lambda x: -x['_p'])[:N]
        a = agg([r['h10'] for r in sel])
        n_pos = sum(1 for r in sel if r['h10'] > 0)
        print('  每日 Top%d n=%-5d 均值%+6.2f%% 胜率%5.1f%% 正收益占比%5.1f%%'
              % (N, a['n'], a['avg'], a['win'], n_pos / len(a and [1]) * 100 if False else n_pos / a['n'] * 100))

    json.dump(dict(corr=corr), open(OUT, 'w'), ensure_ascii=False)
    print('\n完成')


if __name__ == '__main__':
    main()
