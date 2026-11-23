# -*- coding: utf-8 -*-
"""今日涨停池的题材聚集度统计 + 同题材个股的历史表现。"""
import json
import collections
import numpy as np

POOL = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_20261119.json'
MATCH = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_today_match.json'
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_theme.json'


def main():
    pool = json.load(open(POOL, encoding='utf-8'))
    match = {e['base']['code']: e for e in json.load(open(MATCH, encoding='utf-8'))}
    themes = collections.Counter()
    theme_stocks = collections.defaultdict(list)
    for p in pool:
        for t in (p.get('reason_type') or '').split('+'):
            t = t.strip()
            if not t:
                continue
            themes[t] += 1
            theme_stocks[t].append(p['code'])
    print('今日涨停池共 %d 只，题材标签 %d 个' % (len(pool), len(themes)))
    print('\n-- 出现 >=2 次的题材')
    for t, n in themes.most_common():
        if n < 2:
            break
        stocks = theme_stocks[t]
        rows = []
        for c in stocks:
            e = match.get(c)
            if not e:
                continue
            g = e['groups'].get('结构同型(2025后)') or e['groups'].get('基准(2025-2026全部)')
            rows.append((e['base']['name'], g['h10']['mean'] if g and g.get('h10') else None,
                         g['h10']['win'] if g and g.get('h10') else None))
        avg10 = np.mean([r[1] for r in rows if r[1] is not None]) if rows else None
        print('  %-16s %d只  %s | 同型10日均值 %s' % (
            t, n, '/'.join(r[0] for r in rows),
            '%+.2f%%' % avg10 if avg10 is not None else '-'))

    # 板型分布
    print('\n-- 板型')
    c1 = collections.Counter(p.get('limit_up_type') for p in pool)
    print(' ', dict(c1))
    c2 = collections.Counter(p.get('high_days') for p in pool)
    print('  连板数:', dict(c2))
    c3 = collections.Counter(p.get('change_tag') for p in pool)
    print('  封板类型:', dict(c3))

    # 换手率分布
    tr = np.array([p.get('turnover_rate') or 0 for p in pool])
    print('\n-- 换手率: 中位 %.2f%% 区间 %.2f%%~%.2f%%' % (
        np.median(tr), tr.min(), tr.max()))
    out = dict(themes={t: n for t, n in themes.most_common()},
               theme_stocks={t: theme_stocks[t] for t in themes},
               board_type=dict(c1), high_days=dict(c2), change_tag=dict(c3))
    json.dump(out, open(OUT, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('written', OUT)


if __name__ == '__main__':
    main()
