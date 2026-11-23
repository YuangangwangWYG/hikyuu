# -*- coding: utf-8 -*-
"""汇总常铝式形态匹配结果，输出最终 CSV 与统计。"""
import statistics
import csv
import json

SRC = '/Users/whyszsy/hikyuu/tools/hk_pattern/_match_full.json'
BT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_backtest_full.json'
OUT = '/Users/whyszsy/hikyuu/changlv_pattern_20261118.csv'
TPL_CONCEPTS = set('生物疫苗,长江三角,特斯拉概念,医疗器械概念,央国企改革,新能源车,刀片电池,储能概念,'
                   '汽车热管理,电池技术,金属回收'.split(','))

rows = json.load(open(SRC))
# 同股只保留最优窗口
best = {}
for r in rows:
    k = r['code']
    if k not in best or r['score'] < best[k]['score']:
        best[k] = r
rows = list(best.values())

for r in rows:
    r['status'] = '进行中' if r['win_end'] >= '2026-11-16' else '已完成'
    cs = set(x for x in (r['concepts'] or '').split(',') if x)
    r['theme'] = len(cs & TPL_CONCEPTS)
    r['float_mv_yi'] = round(r['float_mv'] / 1e8, 1) if r['float_mv'] else ''

rows.sort(key=lambda r: (r['status'] != '进行中', r['level'], r['score']))

cols = ['status', 'level', 'score', 'code', 'name', 'industry', 'region', 'theme',
        'float_mv_yi', 'win_start', 'win_end', 'cum', 'up_days', 'r1', 'r2', 'r3', 'r4', 'r5',
        'max_amp', 'max_vr', 'climax_off', 'upper_shadow', 'close_pos', 'd5_shrink',
        'pos20', 'pre10', 'peak_to', 'close', 'fwd1', 'fwd2', 'fwd3', 'fwd5', 'fwd7', 'concepts']
with open(OUT, 'w', newline='', encoding='utf-8-sig') as fh:
    w = csv.DictWriter(fh, fieldnames=cols, extrasaction='ignore')
    w.writeheader()
    for r in rows:
        w.writerow(r)

print('股票数', len(rows))
print('进行中', sum(1 for r in rows if r['status'] == '进行中'),
      '已完成', sum(1 for r in rows if r['status'] == '已完成'))
print('A', sum(1 for r in rows if r['level'] == 'A'), 'B', sum(1 for r in rows if r['level'] == 'B'))

print('\n=== 进行中（11-16~11-18 窗口），最像的前 20 ===')
cur = [r for r in rows if r['status'] == '进行中']
for r in cur[:20]:
    print('%s %-6s %-8s %s~%s cum%+5.1f 阳%d 振幅%5.1f 量%4.1fx 上影%5.1f 缩%.2f 位%.2f 收%7.2f 市值%5.1f亿 题材%d' % (
        r['level'], r['name'], r['industry'][:8], r['win_start'][5:], r['win_end'][5:],
        r['cum'], r['up_days'], r['max_amp'], r['max_vr'], r['upper_shadow'],
        r['d5_shrink'], r['pos20'], r['close'], r['float_mv_yi'], r['theme']))

print('\n=== 已完成的 A 级 ===')
for r in rows:
    if r['level'] == 'A':
        print('%s %-6s %s~%s cum%+5.1f 量%4.1fx 上影%5.1f 后续 %s' % (
            r['name'], r['industry'][:8], r['win_start'][5:], r['win_end'][5:], r['cum'],
            r['max_vr'], r['upper_shadow'],
            '/'.join('-' if r['fwd%d' % k] is None else '%+.1f' % r['fwd%d' % k] for k in (1, 2, 3, 5))))

# 已完成样本的后续表现
done = [r for r in rows if r['status'] == '已完成']
print('\n=== 已完成样本后续表现 ===')
for k in (1, 2, 3, 5):
    vals = [r['fwd%d' % k] for r in done if r['fwd%d' % k] is not None]
    if vals:
        print('T+%d n=%d 均值%+.2f%% 胜率%.0f%%' % (
            k, len(vals), sum(vals) / len(vals), 100 * sum(1 for x in vals if x > 0) / len(vals)))
