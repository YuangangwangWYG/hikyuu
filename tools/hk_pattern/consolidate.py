# -*- coding: utf-8 -*-
"""最终整合：修正单位重复换算，统一输出 2026 年内 / 全历史 / 训练测试分离三套口径。"""
import json
from collections import defaultdict

import numpy as np

DS = '/Users/whyszsy/hikyuu/tools/hk_pattern/_hist_dataset_clean.json'
OUT = '/Users/whyszsy/hikyuu'
BENCH = {1: (0.20, 48.8), 2: (0.25, 48.9), 3: (0.31, 49.0),
         5: (0.43, 49.0), 8: (0.59, 49.1), 10: (0.70, 49.0)}
HOLDS = (1, 2, 3, 5, 8, 10)


def agg(vals):
    """输入已是百分数"""
    v = np.array([x for x in vals if x is not None], dtype=float)
    if len(v) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(v), avg=v.mean(), med=float(np.median(v)),
                win=float((v > 0).mean() * 100))


RULES = {
    'R1 前20日跌>10%': lambda r: r['pre20'] < -10,
    'R2 振幅>=12% + 前20日跌>10%': lambda r: r['amp'] >= 12 and r['pre20'] < -10,
    'R3 收盘位>=0.8 + 前20日跌>10%': lambda r: r['cpos'] >= 0.8 and r['pre20'] < -10,
    'R4 信号日涨0~3% + 前20日跌>10%': lambda r: 0 <= r['chg'] < 3 and r['pre20'] < -10,
    'R5 倍数>=8 + 前20日跌>10%': lambda r: r['vr'] >= 8 and r['pre20'] < -10,
}


def main():
    rows = json.load(open(DS))
    rows = [r for r in rows if r['date'] < '2026-11-18']
    y26 = [r for r in rows if r['date'] >= '2026-01-01']
    train = [r for r in rows if r['date'] <= '2021-12-31']
    test = [r for r in rows if r['date'] > '2021-12-31']
    print('全历史 %d | 2026年内 %d | 训练期 %d | 测试期 %d'
          % (len(rows), len(y26), len(train), len(test)))

    print('\n=== 裸信号：全历史 vs 2026年内 vs 基准 ===')
    for H in HOLDS:
        a_all = agg([r.get('h%d' % H) for r in rows])
        a_26 = agg([r.get('h%d' % H) for r in y26])
        print('  持%2d日  全历史 %+6.2f%%/%5.1f%% (n=%-6d)  2026 %+6.2f%%/%5.1f%% (n=%-5d)  基准 %+6.2f%%/%5.1f%%'
              % (H, a_all['avg'], a_all['win'], a_all['n'],
                 a_26['avg'], a_26['win'], a_26['n'], BENCH[H][0], BENCH[H][1]))

    print('\n=== 各规则：2026年内 / 全历史 / 训练期 / 测试期 ===')
    print('%-30s %-5s %-20s %-20s %-20s %-20s'
          % ('规则', '持有', '2026年内', '全历史', '训练期15-21', '测试期22-26'))
    table = {}
    for nm, fn in RULES.items():
        for H in (1, 3, 5, 10):
            cells = []
            for sub in (y26, rows, train, test):
                a = agg([r.get('h%d' % H) for r in sub if fn(r)])
                cells.append(a)
            print('%-30s %-5d %+6.2f%%/%5.1f%%(%-5d) %+6.2f%%/%5.1f%%(%-6d) %+6.2f%%/%5.1f%%(%-6d) %+6.2f%%/%5.1f%%(%-6d)'
                  % (nm, H, cells[0]['avg'], cells[0]['win'], cells[0]['n'],
                     cells[1]['avg'], cells[1]['win'], cells[1]['n'],
                     cells[2]['avg'], cells[2]['win'], cells[2]['n'],
                     cells[3]['avg'], cells[3]['win'], cells[3]['n']))
            table['%s|%d' % (nm, H)] = dict(
                y26=cells[0], all=cells[1], train=cells[2], test=cells[3])

    # 裸信号的跨年度
    print('\n=== 裸信号跨年度（D1 开盘买入）===')
    yr = defaultdict(list)
    for r in rows:
        yr[r['date'][:4]].append(r)
    year_rows = []
    for y in sorted(yr):
        s = yr[y]
        a3 = agg([r.get('h3') for r in s])
        a10 = agg([r.get('h10') for r in s])
        print('  %s n=%-6d 持3日 %+6.2f%%/%5.1f%%   持10日 %+6.2f%%/%5.1f%%'
              % (y, len(s), a3['avg'], a3['win'], a10['avg'], a10['win']))
        year_rows.append(dict(year=y, n=len(s), h3_avg=a3['avg'], h3_win=a3['win'],
                              h10_avg=a10['avg'], h10_win=a10['win']))

    # 规则的跨年度
    rule_year = {}
    for nm in ('R1 前20日跌>10%', 'R2 振幅>=12% + 前20日跌>10%'):
        fn = RULES[nm]
        yr2 = defaultdict(list)
        for r in rows:
            if fn(r):
                yr2[r['date'][:4]].append(r)
        print('\n=== %s 跨年度（持10日）===' % nm)
        lst = []
        for y in sorted(yr2):
            s = yr2[y]
            a = agg([r.get('h10') for r in s])
            print('  %s n=%-6d 均值%+6.2f%%  胜率%5.1f%%' % (y, len(s), a['avg'], a['win']))
            lst.append(dict(year=y, n=len(s), avg=a['avg'], win=a['win']))
        rule_year[nm] = lst

    json.dump(dict(table=table, years=year_rows, rule_year=rule_year,
                   bench={str(k): v for k, v in BENCH.items()}),
              open(OUT + '/tools/hk_pattern/_consolidated.json', 'w'), default=float)
    print('\n完成')


if __name__ == '__main__':
    main()
