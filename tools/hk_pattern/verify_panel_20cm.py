# -*- coding: utf-8 -*-
"""校验重建后的特征面板：20cm 事件的板块分布、涨停价判定、收益标签合理性。"""
import csv
import os
from collections import Counter, defaultdict

PANEL = '/Users/whyszsy/hikyuu/tools/hk_pattern/_zt_features_v2.csv'

rows = []
with open(PANEL, encoding='utf-8-sig') as f:
    for r in csv.DictReader(f):
        rows.append(r)
print('面板总事件', len(rows))
print('字段', list(rows[0].keys())[:20], '...')


def board(r):
    """面板的 board 字段存的是涨停幅度（10.0 / 20.0），按代码前缀细分板块。"""
    c = str(r.get('code') or '')[2:]  # 去掉 SH/SZ 前缀
    if c.startswith(('30', '301')):
        return '创业板'
    if c.startswith('68'):
        return '科创板'
    return '主板'


cnt = Counter(r.get('board') for r in rows)
print('涨停幅度分布:', cnt.most_common())
cnt2 = Counter(board(r) for r in rows)
print('板块分布:', cnt2.most_common())

# 20cm 的涨停幅度检查
for b, pct in (('创业板', 19.0), ('科创板', 19.0), ('主板', 9.0)):
    sub = [r for r in rows if board(r) == b]
    if not sub:
        continue
    bad = 0
    wrong_board = 0
    for r in sub:
        try:
            chg = float(r.get('chg') or 0)
        except Exception:
            chg = 0
        if chg and chg < pct - 1.0:
            bad += 1
        if float(r.get('board') or 0) != pct + 1.0:
            wrong_board += 1
    print('%s: %d 事件 | 涨幅低于 %s%% 的 %d 个 | board 标记不符的 %d 个'
          % (b, len(sub), pct, bad, wrong_board))

# 收益标签统计
for b in ('主板', '创业板', '科创板'):
    sub = [r for r in rows if board(r) == b]
    if not sub:
        continue
    for H in (1, 5, 10):
        vals = []
        for r in sub:
            v = r.get('ret%d' % H)
            if v not in (None, ''):
                vals.append(float(v))
        if not vals:
            continue
        win = sum(1 for v in vals if v > 0) / len(vals)
        print('%s ret%-2d: n=%d 均值 %+.3f%% 中位 %+.3f%% 胜率 %.1f%%'
              % (b, H, len(vals), sum(vals) / len(vals), sorted(vals)[len(vals) // 2], win * 100))
    print()
