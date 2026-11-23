# -*- coding: utf-8 -*-
"""正收益股票的量化排序：找出最可能转正的组合并做样本外检验。

思路：既然信号日形态无法区分正负，就看能否用「连续多日信号 + 同日多只共振」
构造横截面选股方法，并在 2026 上半年/下半年做样本外检验。
"""
import json
from collections import Counter, defaultdict

import numpy as np

BASE = '/Users/whyszsy/hikyuu'
SRC = '/tmp/hk_2026.json'
EV = BASE + '/tools/hk_pattern/_hist_dataset_clean.json'
META = '/tmp/em_stock_meta.json'
OUT = BASE + '/tools/hk_pattern/_winners_quant.json'


def norm(c):
    c = c.upper()
    return c[2:] if c[:2] in ('SH', 'SZ', 'BJ') else c


def agg(v):
    a = np.array([x for x in v if x is not None], dtype=float)
    if len(a) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(a), avg=a.mean(), med=float(np.median(a)), win=float((a > 0).mean() * 100))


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
        bars = rec['bars']
        dd = {b['date']: k for k, b in enumerate(bars)}
        i = dd.get(r['date'])
        if i is None or i + 11 >= len(bars):
            continue
        m = meta.get(norm(r['code']), {})
        fs = rec.get('float_shares')
        rec2 = dict(r)
        rec2.update(dict(name=m.get('name', ''), industry=m.get('industry', ''),
                         concepts=m.get('concepts', ''),
                         turnover_pct=bars[i]['amount'] / fs * 100 if fs else None,
                         float_mv_yi=fs * bars[i]['close'] / 1e8 if fs else None))
        recs.append(rec2)
    print('样本', len(recs))

    # ---- 按信号日聚合，给每个事件打上「当日横截面」标签 ----
    by_day = defaultdict(list)
    for r in recs:
        by_day[r['date']].append(r)
    for d, sub in by_day.items():
        n_pos = sum(1 for r in sub if r['h10'] > 0)
        pr = n_pos / len(sub)
        mkt = float(np.mean([r['chg'] for r in sub]))
        ind_c = Counter(r['industry'] for r in sub)
        hhi = sum((v / len(sub)) ** 2 for v in ind_c.values())
        for r in sub:
            r['day_pos_ratio'] = pr
            r['day_n'] = len(sub)
            r['day_mkt'] = mkt
            r['day_hhi'] = hhi
            r['day_npos'] = n_pos

    # ---- 构造候选打分器（全部只用信号日收盘可知信息）----
    def score_rule(r, kind):
        if kind == 'A_共振':
            return r['day_pos_ratio'] * 100
        if kind == 'B_共振+板块':
            return r['day_pos_ratio'] * 100 - r['day_hhi'] * 50
        if kind == 'C_大盘跌':
            return -r['day_mkt'] * 10
        if kind == 'D_小市值':
            return -(r['float_mv_yi'] or 100)
        if kind == 'E_低换手绝对值':
            return -(r['turnover_pct'] or 50)
        return 0

    kinds = ['A_共振', 'B_共振+板块', 'C_大盘跌', 'D_小市值', 'E_低换手绝对值']
    print('\n=== 单因子打分的分档效果（按打分分 5 档）===')
    print('%-16s %-6s %-24s %-24s' % ('打分器', '档位', 'Top20% 档', 'Bottom20% 档'))
    for kind in kinds:
        for r in recs:
            r['_s'] = score_rule(r, kind)
        ordered = sorted(recs, key=lambda x: -x['_s'])
        k = len(ordered) // 5
        top = ordered[:k]
        bot = ordered[-k:]
        at = agg([r['h10'] for r in top])
        ab = agg([r['h10'] for r in bot])
        print('%-16s %-6s %+.2f%%/%.0f%%(n=%-5d)  %+.2f%%/%.0f%%(n=%-5d)'
              % (kind, '全部', at['avg'], at['win'], at['n'], ab['avg'], ab['win'], ab['n']))

    # ---- 组合打分器 ----
    print('\n=== 组合打分器 ===')

    def combo(r):
        s = 0.0
        s += r['day_pos_ratio'] * 60          # 同日共振强
        s -= r['day_hhi'] * 40                # 分散在多个行业
        s += max(0, -r['day_mkt']) * 8        # 大盘弱时更好
        s -= max(0, (r['float_mv_yi'] or 100) / 100) * 15   # 小市值
        s -= max(0, (r['turnover_pct'] or 30) / 30) * 8     # 绝对换手别太夸张
        return s
    for r in recs:
        r['_c'] = combo(r)
    ordered = sorted(recs, key=lambda x: -x['_c'])
    k = len(ordered) // 5
    for i, (lab, grp) in enumerate([('档1(最好)', ordered[:k]), ('档2', ordered[k:2 * k]),
                                    ('档3', ordered[2 * k:3 * k]), ('档4', ordered[3 * k:4 * k]),
                                    ('档5(最差)', ordered[4 * k:])]):
        a = agg([r['h10'] for r in grp])
        n_pos = sum(1 for r in grp if r['h10'] > 0)
        print('  %-10s n=%-5d 均值%+6.2f%% 中位%+6.2f%% 胜率%5.1f%% 正收益占比%5.1f%%'
              % (lab, a['n'], a['avg'], a['med'], a['win'], n_pos / a['n'] * 100))

    # ---- 样本外检验：上半年训练，下半年测试 ----
    print('\n=== 样本外检验：上半年选股规则 → 下半年表现 ===')
    h1 = [r for r in recs if r['date'] < '2026-07-01']
    h2 = [r for r in recs if r['date'] >= '2026-07-01']
    for lab, sub in (('上半年(训练)', h1), ('下半年(测试)', h2)):
        o = sorted(sub, key=lambda x: -x['_c'])
        k = max(20, len(o) // 5)
        top = o[:k]
        rest = o[k:]
        at = agg([r['h10'] for r in top])
        ar = agg([r['h10'] for r in rest])
        n_pos = sum(1 for r in top if r['h10'] > 0)
        print('  %-14s Top20%%档 n=%-5d 均值%+6.2f%% 胜率%5.1f%%  |  其余 n=%-5d 均值%+6.2f%%'
              % (lab, at['n'], at['avg'], at['win'], ar['n'], ar['avg']))

    # ---- 同日横截面：按打分取当日 Top N ----
    print('\n=== 同日横截面：每日取打分 Top N（更贴近实盘）===')
    for N in (1, 2, 3, 5):
        sel = []
        for d, sub in by_day.items():
            o = sorted(sub, key=lambda x: -x['_c'])[:N]
            sel += o
        a = agg([r['h10'] for r in sel])
        n_pos = sum(1 for r in sel if r['h10'] > 0)
        print('  每日 Top%d  n=%-5d 均值%+6.2f%% 中位%+6.2f%% 胜率%5.1f%%'
              % (N, a['n'], a['avg'], a['med'], a['win']))

    # ---- 组合打分器的因子拆解（相关系数）----
    print('\n=== 组合打分器各因子与 10 日收益的相关系数 ===')
    h10 = np.array([r['h10'] for r in recs])
    for nm, key in (('同日正收益占比', 'day_pos_ratio'), ('当日大盘涨跌', 'day_mkt'),
                    ('行业集中度HHI', 'day_hhi'), ('流通市值(亿)', 'float_mv_yi'),
                    ('绝对换手率%', 'turnover_pct'), ('换手倍数', 'vr'),
                    ('信号日涨跌%', 'chg'), ('信号日振幅%', 'amp'),
                    ('前20日涨幅%', 'pre20')):
        v = np.array([r[key] if r.get(key) is not None else np.nan for r in recs], dtype=float)
        mask = ~np.isnan(v)
        c = np.corrcoef(v[mask], h10[mask])[0, 1]
        print('  %-14s  corr = %+.3f' % (nm, c))

    json.dump(dict(
        quintile=[[lab, agg([r['h10'] for r in grp])['n'], agg([r['h10'] for r in grp])['avg'],
                   agg([r['h10'] for r in grp])['med'], agg([r['h10'] for r in grp])['win']]
                  for lab, grp in [('档1', ordered[:k]), ('档2', ordered[k:2 * k]),
                                   ('档3', ordered[2 * k:3 * k]), ('档4', ordered[3 * k:4 * k]),
                                   ('档5', ordered[4 * k:])]],
        oos={lab: dict(top_n=len(sorted(sub, key=lambda x: -x['_c'])[:max(20, len(sub) // 5)]),
                       top=agg([r['h10'] for r in sorted(sub, key=lambda x: -x['_c'])[:max(20, len(sub) // 5)]]))
              for lab, sub in (('h1', h1), ('h2', h2))},
    ), open(OUT, 'w'), default=float)
    print('\n完成')


if __name__ == '__main__':
    main()
