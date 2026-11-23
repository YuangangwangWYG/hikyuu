# -*- coding: utf-8 -*-
"""全历史数据集的因子筛选：训练期(2015-2021) 选规则，测试期(2022-2026) 验证。

只用 D0 收盘时已知的信息做过滤（无前视偏差）。
"""
import json
from collections import defaultdict

import numpy as np

DS = '/Users/whyszsy/hikyuu/tools/hk_pattern/_hist_dataset.json'
TRAIN_END = '2021-12-31'
HOLDS = (1, 2, 3, 5, 8, 10)


def agg(vals):
    v = np.array([x for x in vals if x is not None], dtype=float)
    if len(v) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(v), avg=v.mean(), med=float(np.median(v)),
                win=float((v > 0).mean() * 100))


def search(rows, label):
    """在给定样本集上搜索单因子与双因子组合，返回按均值排序的结果"""
    factors = {
        '倍数5~6': lambda r: 5 <= r['vr'] < 6,
        '倍数6~8': lambda r: 6 <= r['vr'] < 8,
        '倍数8~12': lambda r: 8 <= r['vr'] < 12,
        '倍数>=12': lambda r: r['vr'] >= 12,
        '倍数<8': lambda r: r['vr'] < 8,
        '倍数>=8': lambda r: r['vr'] >= 8,
        '信号跌': lambda r: r['chg'] < 0,
        '信号涨0~3': lambda r: 0 <= r['chg'] < 3,
        '信号涨3~7': lambda r: 3 <= r['chg'] < 7,
        '信号涨7~9.5': lambda r: 7 <= r['chg'] < 9.5,
        '信号涨停': lambda r: r['chg'] >= 9.5,
        '信号涨<5': lambda r: r['chg'] < 5,
        '信号涨>=5': lambda r: r['chg'] >= 5,
        '振幅<5': lambda r: r['amp'] < 5,
        '振幅5~8': lambda r: 5 <= r['amp'] < 8,
        '振幅8~12': lambda r: 8 <= r['amp'] < 12,
        '振幅>=12': lambda r: r['amp'] >= 12,
        '振幅<8': lambda r: r['amp'] < 8,
        '振幅>=8': lambda r: r['amp'] >= 8,
        '收盘位<0.5': lambda r: r['cpos'] < 0.5,
        '收盘位>=0.5': lambda r: r['cpos'] >= 0.5,
        '收盘位>=0.8': lambda r: r['cpos'] >= 0.8,
        '20日位<0.5': lambda r: r['pos20'] < 0.5,
        '20日位>=0.5': lambda r: r['pos20'] >= 0.5,
        '20日位<0.3': lambda r: r['pos20'] < 0.3,
        '前20日跌>10': lambda r: r['pre20'] < -10,
        '前20日涨>15': lambda r: r['pre20'] > 15,
        '前20日平': lambda r: -10 <= r['pre20'] <= 15,
        '非一字板': lambda r: not r['one_word'],
        '非涨停开盘': lambda r: not r['limit_open'],
    }
    names = list(factors.keys())
    results = []
    # 单因子
    for nm, fn in factors.items():
        sub = [r for r in rows if fn(r)]
        if len(sub) < 80:
            continue
        for H in HOLDS:
            a = agg([r.get('h%d' % H) for r in sub])
            if a['avg'] is None:
                continue
            results.append((a['avg'], nm, H, a['n'], a['win'], a['med']))
    # 双因子
    for i1 in range(len(names)):
        for i2 in range(i1 + 1, len(names)):
            f1, f2 = factors[names[i1]], factors[names[i2]]
            sub = [r for r in rows if f1(r) and f2(r)]
            if len(sub) < 80:
                continue
            for H in HOLDS:
                a = agg([r.get('h%d' % H) for r in sub])
                if a['avg'] is None:
                    continue
                results.append((a['avg'], names[i1] + ' + ' + names[i2], H, a['n'], a['win'], a['med']))
    print('\n=== %s (n=%d) 按均值 Top 15 ===' % (label, len(rows)))
    for x in sorted(results, key=lambda z: -z[0])[:15]:
        print('  %-32s 持%d日 n=%-6d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
              % (x[1], x[2], x[3], x[0], x[5], x[4]))
    return results


def main():
    rows = json.load(open(DS))
    print('全历史事件', len(rows))
    train = [r for r in rows if r['date'] <= TRAIN_END]
    test = [r for r in rows if r['date'] > TRAIN_END]
    print('训练期(2015-2021)', len(train), ' 测试期(2022-2026)', len(test))

    # 基准（全历史）
    print('\n=== 裸信号 vs 全市场基准（2015-2026）===')
    bench = {1: (0.20, 48.8), 2: (0.25, 48.9), 3: (0.31, 49.0),
             5: (0.43, 49.0), 8: (0.59, 49.1), 10: (0.70, 49.0)}
    for H in HOLDS:
        a = agg([r.get('h%d' % H) for r in rows])
        print('  持%2d日  事件组 均值%+6.2f%% 胜率%5.1f%%  |  基准 均值%+6.2f%% 胜率%5.1f%%'
              % (H, a['avg'], a['win'], bench[H][0], bench[H][1]))

    tr = search(train, '训练期 2015-2021')
    te = search(test, '测试期 2022-2026')

    # 训练期最优规则在测试期的表现
    print('\n=== 训练期 Top 15 规则在测试期的表现 ===')
    print('%-32s %-5s %-22s %-22s' % ('规则', '持有', '训练期', '测试期'))
    for x in sorted(tr, key=lambda z: -z[0])[:15]:
        nm, H = x[1], x[2]
        # 在测试集上重建同一规则
        fmap = {
            '倍数5~6': lambda r: 5 <= r['vr'] < 6, '倍数6~8': lambda r: 6 <= r['vr'] < 8,
            '倍数8~12': lambda r: 8 <= r['vr'] < 12, '倍数>=12': lambda r: r['vr'] >= 12,
            '倍数<8': lambda r: r['vr'] < 8, '倍数>=8': lambda r: r['vr'] >= 8,
            '信号跌': lambda r: r['chg'] < 0, '信号涨0~3': lambda r: 0 <= r['chg'] < 3,
            '信号涨3~7': lambda r: 3 <= r['chg'] < 7, '信号涨7~9.5': lambda r: 7 <= r['chg'] < 9.5,
            '信号涨停': lambda r: r['chg'] >= 9.5, '信号涨<5': lambda r: r['chg'] < 5,
            '信号涨>=5': lambda r: r['chg'] >= 5, '振幅<5': lambda r: r['amp'] < 5,
            '振幅5~8': lambda r: 5 <= r['amp'] < 8, '振幅8~12': lambda r: 8 <= r['amp'] < 12,
            '振幅>=12': lambda r: r['amp'] >= 12, '振幅<8': lambda r: r['amp'] < 8,
            '振幅>=8': lambda r: r['amp'] >= 8, '收盘位<0.5': lambda r: r['cpos'] < 0.5,
            '收盘位>=0.5': lambda r: r['cpos'] >= 0.5, '收盘位>=0.8': lambda r: r['cpos'] >= 0.8,
            '20日位<0.5': lambda r: r['pos20'] < 0.5, '20日位>=0.5': lambda r: r['pos20'] >= 0.5,
            '20日位<0.3': lambda r: r['pos20'] < 0.3, '前20日跌>10': lambda r: r['pre20'] < -10,
            '前20日涨>15': lambda r: r['pre20'] > 15, '前20日平': lambda r: -10 <= r['pre20'] <= 15,
            '非一字板': lambda r: not r['one_word'], '非涨停开盘': lambda r: not r['limit_open'],
        }
        parts = nm.split(' + ')
        fns = [fmap[p.strip()] for p in parts if p.strip() in fmap]
        if len(fns) != len(parts):
            continue
        sub = [r for r in test if all(f(r) for f in fns)]
        a = agg([r.get('h%d' % H) for r in sub])
        if a['avg'] is None:
            continue
        cls1 = 'up' if x[0] > 0 else 'down'
        cls2 = 'up' if a['avg'] > 0 else 'down'
        print('%-32s %-5d  %+6.2f%%/%5.1f%% (n=%d)  %+6.2f%%/%5.1f%% (n=%d)'
              % (nm, H, x[0], x[4], x[3], a['avg'], a['win'], a['n']))

    json.dump({'train_top': [list(x) for x in sorted(tr, key=lambda z: -z[0])[:30]],
               'test_top': [list(x) for x in sorted(te, key=lambda z: -z[0])[:30]]},
              open('/Users/whyszsy/hikyuu/tools/hk_pattern/_train_test.json', 'w'))


if __name__ == '__main__':
    main()
