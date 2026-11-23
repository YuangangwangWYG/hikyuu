# -*- coding: utf-8 -*-
"""汇总今日涨停池的历史同类形态表现，输出 CSV 与分组统计。"""
import json
import csv

MATCH = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_today_match.json'
GROUPS = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_groups.json'
CSV_OUT = '/Users/whyszsy/hikyuu/hikyuu_limitup_20261119.csv'
CSV2_OUT = '/Users/whyszsy/hikyuu/hikyuu_limitup_20261119_groups.csv'


def pct(v):
    return '' if v is None else '%+.2f' % v


def main():
    data = json.load(open(MATCH, encoding='utf-8'))
    grp = json.load(open(GROUPS, encoding='utf-8'))

    rows = []
    for e in data:
        b = e['base']
        g = e['groups']['精确同型(同板数+同板型+同高低位)']
        n2000 = e['groups']['近邻2000(距离加权)']
        base = e['groups']['基准(2025-2026全部)']
        rows.append(dict(
            代码=b['code'], 名称=b['name'],
            连板=b['high_days'] or '', 板型='一字板' if b['one_word'] else '换手板',
            换手率=b['turnover'], 量比=b['liangbi'], 流通市值亿=b['float_mv'],
            成交额亿=b['amount_yi'],
            收盘=b['close'], 涨停价=b['limit'],
            量比5日=b['vr5'], MA20偏离=b['days_from_ma20'], 位置20日=b['pos20'],
            近10日涨停数=b['n_zt10'],
            题材=b['reason_type'],
            同型样本数=g['h1']['n'] if g.get('h1') else 0,
            同型次日跳空=pct(g['d1_gap']['mean']) if g.get('d1_gap') else '',
            同型持1日=pct(g['h1']['mean']) if g.get('h1') else '',
            同型持1日胜率=g['h1']['win'] if g.get('h1') else '',
            同型持3日=pct(g['h3']['mean']) if g.get('h3') else '',
            同型持5日=pct(g['h5']['mean']) if g.get('h5') else '',
            同型持10日=pct(g['h10']['mean']) if g.get('h10') else '',
            同型持10日胜率=g['h10']['win'] if g.get('h10') else '',
            近邻持3日=pct(n2000['h3']['mean']),
            近邻持5日=pct(n2000['h5']['mean']),
            近邻持10日=pct(n2000['h10']['mean']),
            近邻持10日胜率=n2000['h10']['win'],
            基准持3日=pct(base['h3']['mean']),
            基准持5日=pct(base['h5']['mean']),
            基准持10日=pct(base['h10']['mean']),
        ))

    with open(CSV_OUT, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        for r in rows:
            w.writerow(r)

    # 分组汇总表
    gr = []
    for name, v in grp.items():
        a = v['all']
        gr.append(dict(分组=name, 样本数=a['h1']['n'],
                       次日跳空均值=pct(a['d1_gap']['mean']), 次日高开占比=a['d1_gap']['win'],
                       次日开收=pct(a['d1_oc']['mean']),
                       持1日=pct(a['h1']['mean']), 持1日胜率=a['h1']['win'],
                       持2日=pct(a['h2']['mean']),
                       持3日=pct(a['h3']['mean']), 持3日胜率=a['h3']['win'],
                       持5日=pct(a['h5']['mean']), 持5日胜率=a['h5']['win'],
                       持10日=pct(a['h10']['mean']), 持10日胜率=a['h10']['win'],
                       持10日涨超5=a['h10']['gt5'], 持10日跌超5=a['h10']['lt5'],
                       路径1日=pct(a['path1']['mean']), 路径3日=pct(a['path3']['mean']),
                       路径5日=pct(a['path5']['mean']), 路径10日=pct(a['path10']['mean'])))
    with open(CSV2_OUT, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=list(gr[0].keys()))
        w.writeheader()
        for r in gr:
            w.writerow(r)

    for r in rows:
        print('%s %-6s %-6s %-5s 同型n=%-5s 次日跳空%-7s 1日%-7s 3日%-7s 5日%-7s 10日%-7s(胜%s%%)' % (
            r['代码'], r['名称'], r['连板'], r['板型'], r['同型样本数'], r['同型次日跳空'],
            r['同型持1日'], r['同型持3日'], r['同型持5日'], r['同型持10日'], r['同型持10日胜率']))
    print('\nwritten', CSV_OUT, CSV2_OUT)


if __name__ == '__main__':
    main()
