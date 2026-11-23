# -*- coding: utf-8 -*-
"""换手率 5 倍突增事件的分析：介入时点、持有期、退出指标、稳健性检验。"""
import csv
import json
from collections import defaultdict

import numpy as np

EVENTS = '/Users/whyszsy/hikyuu/tools/hk_pattern/_turnover5x_events.json'
OUT_CSV = '/Users/whyszsy/hikyuu/turnover5x_matrix_2026.csv'
EXIT_CSV = '/Users/whyszsy/hikyuu/turnover5x_exit_rules_2026.csv'
ENTRY_OFFSETS = [1, 2, 3, 4, 5]
HOLD_DAYS = list(range(1, 13))
ENTRY_LABEL = {1: '信号次日', 2: '信号后第2日', 3: '信号后第3日',
               4: '信号后第4日', 5: '信号后第5日'}


def agg(vals):
    v = np.array([x for x in vals if x is not None], dtype=float)
    if len(v) == 0:
        return dict(n=0, avg=None, med=None, win=None, std=None)
    return dict(n=len(v), avg=v.mean(), med=float(np.median(v)),
                win=float((v > 0).mean() * 100), std=float(v.std()))


def main():
    ev = json.load(open(EVENTS))
    print('事件总数', len(ev))
    # 信号日分布
    by_day = defaultdict(int)
    for r in ev:
        by_day[r['signal_date']] += 1
    print('\n信号日分布（Top 15）:')
    for d, n in sorted(by_day.items(), key=lambda x: -x[1])[:15]:
        print('  %s  %d' % (d, n))
    print('  有信号交易日数:', len(by_day))

    # 1) 介入时点 × 持有期 矩阵
    matrix = []
    for off in ENTRY_OFFSETS:
        for hold in HOLD_DAYS:
            a = agg([r.get('e%d_h%d' % (off, hold)) for r in ev])
            matrix.append(dict(entry_offset=off, entry_label=ENTRY_LABEL[off],
                               hold_days=hold, n=a['n'], avg_ret=round(a['avg'], 3) if a['avg'] is not None else None,
                               median_ret=round(a['med'], 3) if a['med'] is not None else None,
                               win_rate=round(a['win'], 2) if a['win'] is not None else None,
                               std=round(a['std'], 3) if a['std'] is not None else None))
    with open(OUT_CSV, 'w', newline='', encoding='utf-8-sig') as fh:
        w = csv.DictWriter(fh, fieldnames=list(matrix[0].keys()))
        w.writeheader()
        w.writerows(matrix)
    print('\n=== 介入时点 × 持有期（均值% / 胜率%）===')
    print('%-12s' % '持有\\介入', ''.join('%16s' % ENTRY_LABEL[o] for o in ENTRY_OFFSETS))
    for hold in HOLD_DAYS:
        line = '%-12s' % ('%d日' % hold)
        for off in ENTRY_OFFSETS:
            m = [x for x in matrix if x['entry_offset'] == off and x['hold_days'] == hold][0]
            line += '%16s' % ('%+.2f / %.0f%%' % (m['avg_ret'], m['win_rate']))
        print(line)

    # 最佳组合
    print('\n=== 均值最高的 10 个组合 ===')
    for m in sorted(matrix, key=lambda x: -(x['avg_ret'] or -999))[:10]:
        print('  %s 持有%d日  n=%d  均值%+.2f%%  中位%+.2f%%  胜率%.1f%%'
              % (m['entry_label'], m['hold_days'], m['n'], m['avg_ret'], m['median_ret'], m['win_rate']))

    # 2) 退出指标对比（offset=1 买入，10 日内）
    exit_keys = ['fixed', 'tp8', 'sl5', 'trail5', 'ma5', 'volshrink', 'tp_sl']
    exit_rows = []
    for k in exit_keys:
        a = agg([r.get('x_' + k) for r in ev])
        hit = [r.get('x_' + k + '_hit') for r in ev if r.get('x_' + k + '_hit') is not None]
        exit_rows.append(dict(rule=k, n=a['n'],
                              avg_ret=round(a['avg'], 3) if a['avg'] is not None else '',
                              median_ret=round(a['med'], 3) if a['med'] is not None else '',
                              win_rate=round(a['win'], 2) if a['win'] is not None else '',
                              hit_rate=round(100 * np.mean(hit), 2) if hit else ''))
    with open(EXIT_CSV, 'w', newline='', encoding='utf-8-sig') as fh:
        w = csv.DictWriter(fh, fieldnames=list(exit_rows[0].keys()))
        w.writeheader()
        w.writerows(exit_rows)
    print('\n=== 退出规则对比（信号次日买入，10 日窗口）===')
    names = {'fixed': '固定持有10日', 'tp8': '止盈+8%', 'sl5': '止损-5%',
             'trail5': '移动止盈(高点回撤5%)', 'ma5': '跌破5日均线',
             'volshrink': '量能萎缩(<60%均量)', 'tp_sl': '止盈8%/止损5%组合'}
    for r in exit_rows:
        if r['avg_ret'] == '':
            continue
        hr = r['hit_rate'] if r['hit_rate'] != '' else 0.0
        print('  %-16s n=%d 均值%+6.2f%% 中位%+6.2f%% 胜率%5.1f%% 触发率%.1f%%'
              % (names[r['rule']], r['n'], r['avg_ret'], r['median_ret'], r['win_rate'], hr))

    # 3) 稳健性：留一日交叉验证
    print('\n=== 留一日交叉验证（按信号日分组，奇数日训练/偶数日测试）===')
    days = sorted(by_day.keys())
    tr = [r for r in ev if int(r['signal_date'][-2:]) % 2 == 1]
    te = [r for r in ev if int(r['signal_date'][-2:]) % 2 == 0]
    for name, sub in [('训练(奇数日)', tr), ('测试(偶数日)', te)]:
        best = None
        for off in ENTRY_OFFSETS:
            for hold in HOLD_DAYS:
                a = agg([r.get('e%d_h%d' % (off, hold)) for r in sub])
                if a['avg'] is None:
                    continue
                if best is None or a['avg'] > best[0]:
                    best = (a['avg'], off, hold, a['n'], a['win'], a['med'])
        print('  %-14s 最优: %s 持有%d日  n=%d  均值%+.2f%%  中位%+.2f%%  胜率%.1f%%'
              % (name, ENTRY_LABEL[best[1]], best[2], best[3], best[0] * 1, best[5], best[4]))
    # 训练集最优组合在测试集的表现
    tr_best = None
    for off in ENTRY_OFFSETS:
        for hold in HOLD_DAYS:
            a = agg([r.get('e%d_h%d' % (off, hold)) for r in tr])
            if a['avg'] is None:
                continue
            if tr_best is None or a['avg'] > tr_best[0]:
                tr_best = (a['avg'], off, hold)
    a = agg([r.get('e%d_h%d' % (tr_best[1], tr_best[2])) for r in te])
    print('  训练集最优(%s/持有%d日,均值%+.2f%%) 在测试集: n=%d 均值%+.2f%% 中位%+.2f%% 胜率%.1f%%'
          % (ENTRY_LABEL[tr_best[1]], tr_best[2], tr_best[0], a['n'], a['avg'], a['med'], a['win']))

    # 4) 按倍数分层
    print('\n=== 按换手倍数分层（信号次日买入，持有5日）===')
    for lo_, hi_ in [(5, 6), (6, 8), (8, 12), (12, 99)]:
        sub = [r for r in ev if lo_ <= r['vol_ratio'] < hi_]
        a = agg([r.get('e1_h5') for r in sub])
        if a['n']:
            print('  %2.0f~%2.0f倍  n=%-5d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
                  % (lo_, hi_, a['n'], a['avg'], a['med'], a['win']))
    # 5) 信号日涨跌幅分层
    print('\n=== 按信号日涨跌幅分层（信号次日买入，持有5日）===')
    for lo_, hi_ in [(-99, 0), (0, 5), (5, 9.5), (9.5, 99)]:
        sub = [r for r in ev if lo_ <= r['signal_chg'] < hi_]
        a = agg([r.get('e1_h5') for r in sub])
        if a['n']:
            lab = {-99: '下跌', 0: '0~5%', 5: '5~9.5%', 9.5: '涨停附近'}
            print('  %-8s n=%-5d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
                  % (lab[lo_], a['n'], a['avg'], a['med'], a['win']))
    # 6) 信号日振幅分层
    print('\n=== 按信号日振幅分层（信号次日买入，持有5日）===')
    for lo_, hi_ in [(-1, 6), (6, 10), (10, 15), (15, 999)]:
        sub = [r for r in ev if lo_ <= r['signal_amp'] < hi_]
        a = agg([r.get('e1_h5') for r in sub])
        if a['n']:
            lab = {-1: '<6%', 6: '6~10%', 10: '10~15%', 15: '>15%'}
            print('  %-8s n=%-5d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
                  % (lab[lo_], a['n'], a['avg'], a['med'], a['win']))
    # 7) 大盘环境分层（用信号日等权市场涨跌）
    print('\n=== 按信号日大盘涨跌分层（信号次日买入，持有5日）===')
    day_mkt = {}
    for r in ev:
        day_mkt.setdefault(r['signal_date'], []).append(r['signal_chg'])
    mkt = {d: float(np.mean(v)) for d, v in day_mkt.items()}
    for lo_, hi_ in [(-99, -1), (-1, 0.5), (0.5, 99)]:
        sub = [r for r in ev if lo_ <= mkt[r['signal_date']] < hi_]
        a = agg([r.get('e1_h5') for r in sub])
        if a['n']:
            lab = {-99: '大盘跌>1%', -1: '大盘-1~0.5%', 0.5: '大盘涨>0.5%'}
            print('  %-14s n=%-5d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
                  % (lab[lo_], a['n'], a['avg'], a['med'], a['win']))
    return matrix, exit_rows


if __name__ == '__main__':
    main()
