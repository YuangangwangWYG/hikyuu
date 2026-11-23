# -*- coding: utf-8 -*-
"""涨停事件分组统计：不同形态下的次日/多日表现。"""
import json
import numpy as np

IN = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_bt.json'
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_groups.json'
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
    # 路径均值（相对涨停日收盘）
    for t in range(10):
        g['all']['path%d' % (t + 1)] = stats([r['path'][t] for r in recs])
    return g


def main():
    recs = json.load(open(IN, encoding='utf-8'))
    print('样本', len(recs))
    groups = {}
    groups['全部涨停'] = recs
    groups['一字板'] = [r for r in recs if r['one_word']]
    groups['非一字板'] = [r for r in recs if not r['one_word']]
    groups['首板(近10日仅1次涨停)'] = [r for r in recs if r['n_zt10'] == 1]
    groups['2板及以上'] = [r for r in recs if r['n_zt10'] >= 2]
    groups['3板及以上'] = [r for r in recs if r['n_zt10'] >= 3]
    groups['换手放量(vr5>=3)'] = [r for r in recs if r['vr5'] >= 3]
    groups['缩量一字/低换手(vr5<1.5)'] = [r for r in recs if r['vr5'] < 1.5]
    groups['高位(偏离MA20>15%)'] = [r for r in recs if r['days_from_ma20'] > 15]
    groups['低位(偏离MA20<0%)'] = [r for r in recs if r['days_from_ma20'] < 0]
    groups['破MA20后首板'] = [r for r in recs if r['days_from_ma20'] < 0 and r['n_zt10'] == 1]
    groups['20日新高'] = [r for r in recs if r['pos20'] >= 99]
    groups['20日位置<50%'] = [r for r in recs if r['pos20'] < 50]
    groups['2024年后'] = [r for r in recs if r['date'] >= '2024-01-01']
    groups['2025年后'] = [r for r in recs if r['date'] >= '2025-01-01']
    groups['2026年'] = [r for r in recs if r['date'] >= '2026-01-01']
    groups['2025-2026 首板'] = [r for r in recs if r['date'] >= '2025-01-01' and r['n_zt10'] == 1]
    groups['2025-2026 2板+'] = [r for r in recs if r['date'] >= '2025-01-01' and r['n_zt10'] >= 2]

    out = {}
    for name, g in groups.items():
        if not g:
            continue
        out[name] = group(g, name)
        a = out[name]['all']
        print('\n== %s  n=%d' % (name, len(g)))
        print('  次日跳空 %.2f%% (高开占比 %.1f%%) | 次日开-收 %.2f%%'
              % (a['d1_gap']['mean'], a['d1_gap']['win'], a['d1_oc']['mean']))
        print('  ' + ' | '.join('持%d日 %.2f%%(胜%.0f%%)' % (H, a['h%d' % H]['mean'], a['h%d' % H]['win']) for H in HOLDS))
        print('  路径(相对涨停收盘): ' + ' '.join('%d:%.1f' % (t + 1, a['path%d' % (t + 1)]['mean']) for t in range(10)))

    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
