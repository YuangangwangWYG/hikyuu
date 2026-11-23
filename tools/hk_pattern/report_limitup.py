# -*- coding: utf-8 -*-
"""生成 2026-11-19 涨停池清单 + 形态回测预测报告（HTML）。"""
import json
import csv

MATCH = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_today_match.json'
GROUPS = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_groups.json'
ROBUST = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_robust.json'
THEME = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_theme.json'
TPL = '/Users/whyszsy/hikyuu/tools/hk_pattern/tpl_limitup.html'
HTML_OUT = '/Users/whyszsy/hikyuu/limitup_pool_20261119.html'
CSV_OUT = '/Users/whyszsy/hikyuu/limitup_pool_20261119.csv'


def s(v):
    return '%+.2f%%' % v


def main():
    data = json.load(open(MATCH, encoding='utf-8'))
    grp = json.load(open(GROUPS, encoding='utf-8'))
    rob = json.load(open(ROBUST, encoding='utf-8'))
    theme = json.load(open(THEME, encoding='utf-8'))

    # ---- 个股表
    rows_html = []
    csv_rows = []
    for e in data:
        b = e['base']
        st = e['groups'].get('结构同型(2025后)') or e['groups']['基准(2025-2026全部)']
        base = e['groups']['基准(2025-2026全部)']
        nb = e['groups'].get('同板数组(2025后)')
        tag = '一字' if b['one_word'] else '换手'
        cls = 'ow' if b['one_word'] else ''
        rows_html.append(
            '<tr><td class="mono">%s</td><td><b>%s</b></td><td>%s</td><td class="%s">%s</td>'
            '<td class="num">%s</td><td class="num">%s</td><td class="num">%s</td><td class="num">%s</td>'
            '<td class="num">%s</td><td class="num">%s</td><td class="num %s">%s</td>'
            '<td class="num %s">%s</td><td class="num">%s</td><td class="pos">%s</td></tr>' % (
                b['code'], b['name'], b['high_days'] or '首板', cls, tag,
                '%.2f' % b['close'], '%.1f%%' % (b['turnover'] or 0),
                '%.1f' % b['vr5'], '%.1f%%' % b['days_from_ma20'], '%.0f' % b['pos20'],
                b['n_zt10'],
                'neg' if st['d1_gap']['mean'] < 0 else 'pos', s(st['d1_gap']['mean']),
                'neg' if st['h10']['mean'] < 0 else 'pos', s(st['h10']['mean']),
                '%.0f%%' % st['h10']['win'],
                b['reason_type']))
        csv_rows.append([b['code'], b['name'], b['high_days'] or '首板', tag,
                         b['close'], b['turnover'], b['vr5'], b['liangbi'],
                         b['days_from_ma20'], b['pos20'], b['n_zt10'],
                         st['h1']['n'], s(st['d1_gap']['mean']), s(st['h1']['mean']),
                         s(st['h3']['mean']), s(st['h5']['mean']), s(st['h10']['mean']),
                         '%.0f%%' % st['h10']['win'], base['h10']['mean'],
                         nb['h10']['mean'] if nb else '', b['reason_type']])

    with open(CSV_OUT, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['代码', '名称', '连板', '板型', '收盘', '换手率%', '量比5日', '量比',
                    'MA20偏离%', '20日位置', '近10日涨停数', '同型样本数', '同型次日跳空',
                    '同型持1日', '同型持3日', '同型持5日', '同型持10日', '同型10日胜率',
                    '基准持10日', '同板数组持10日', '题材'])
        for r in csv_rows:
            w.writerow(r)

    # ---- 分组统计表
    g_order = ['全部涨停', '一字板', '非一字板', '首板(近10日仅1次涨停)', '2板及以上', '3板及以上',
               '换手放量(vr5>=3)', '缩量一字/低换手(vr5<1.5)', '高位(偏离MA20>15%)',
               '低位(偏离MA20<0%)', '破MA20后首板', '20日新高', '20日位置<50%',
               '2025年后', '2026年', '2025-2026 首板', '2025-2026 2板+']
    g_rows = []
    for name in g_order:
        v = grp.get(name)
        if not v:
            continue
        a = v['all']
        g_rows.append(
            '<tr><td>%s</td><td class="num">%d</td><td class="num %s">%s</td><td class="num">%s</td>'
            '<td class="num %s">%s</td><td class="num">%s</td>'
            '<td class="num %s">%s</td><td class="num">%s</td></tr>' % (
                name, a['h1']['n'],
                'neg' if a['d1_gap']['mean'] < 0 else 'pos', s(a['d1_gap']['mean']),
                '%.0f%%' % a['d1_gap']['win'],
                'neg' if a['h1']['mean'] < 0 else 'pos', s(a['h1']['mean']),
                '%.0f%%' % a['h1']['win'],
                'neg' if a['h10']['mean'] < 0 else 'pos', s(a['h10']['mean']),
                '%.0f%%' % a['h10']['win']))

    # ---- 稳健性表
    r_order = ['基准(全部涨停)', '低位(破MA20)', '破MA20+首板', '20日位置<50%',
               '20日位置<50%+破MA20', '高位(偏离MA20>15%)']
    periods = [('训练2016-2021', '训练2016-2021'), ('测试2022-2026', '测试2022-2026'),
               ('2024后', '2024后'), ('2025后', '2025后'), ('2026年', '2026年')]
    r_rows = []
    for name in r_order:
        d = rob.get(name)
        if not d:
            continue
        cells = []
        for _, pk in periods:
            v = d.get(pk)
            if not v:
                cells.append('<td class="num">-</td>')
                continue
            h10 = v['cells'][3]
            mean = float(h10.split('%')[0].replace('+', ''))
            cls = 'neg' if mean < 0 else 'pos'
            cells.append('<td class="num %s">%s</td>' % (cls, h10))
        r_rows.append('<tr><td>%s</td><td class="num">%d</td>%s</tr>'
                      % (name, d.get('训练2016-2021', {}).get('n', 0), ''.join(cells)))

    # ---- 题材
    th_rows = []
    for t, n in list(theme['themes'].items()):
        if n < 2:
            continue
        names = []
        for c in theme['theme_stocks'][t]:
            for e in data:
                if e['base']['code'] == c:
                    names.append(e['base']['name'])
        th_rows.append('<tr><td>%s</td><td class="num">%d</td><td>%s</td></tr>' % (t, n, '/'.join(names)))

    html = open(TPL, encoding='utf-8').read()
    rep = {
        'N_STOCK': str(len(data)),
        'N_BOARD1': str(sum(1 for e in data if (e['base']['high_days'] or '首板') == '首板')),
        'N_BOARD2': str(sum(1 for e in data if (e['base']['high_days'] or '首板') == '2天2板')),
        'N_BOARD3': str(sum(1 for e in data if (e['base']['high_days'] or '') == '3天3板')),
        'N_ZT2': str(sum(1 for e in data if (e['base']['high_days'] or '首板') != '首板')),
        'N_ONEWORD': str(sum(1 for e in data if e['base']['one_word'])),
        'N_LOWPOS': str(sum(1 for e in data if e['base']['days_from_ma20'] < 0)),
        'N_HIGHPOS': str(sum(1 for e in data if e['base']['days_from_ma20'] > 15)),
        'ROWS': ''.join(rows_html),
        'GROWS': ''.join(g_rows),
        'RROWS': ''.join(r_rows),
        'THROWS': ''.join(th_rows),
        'BT_ALL': s(grp['全部涨停']['all']['h10']['mean']),
        'BT_WIN': '%.0f%%' % grp['全部涨停']['all']['h10']['win'],
        'BT_GAP': s(grp['全部涨停']['all']['d1_gap']['mean']),
        'BT_GAPWIN': '%.0f%%' % grp['全部涨停']['all']['d1_gap']['win'],
        'LOW_H10': s(grp['低位(偏离MA20<0%)']['all']['h10']['mean']),
        'LOW_WIN': '%.0f%%' % grp['低位(偏离MA20<0%)']['all']['h10']['win'],
        'HIGH_H10': s(grp['高位(偏离MA20>15%)']['all']['h10']['mean']),
        'HIGH_WIN': '%.0f%%' % grp['高位(偏离MA20>15%)']['all']['h10']['win'],
        'LOW_N': str(grp['低位(偏离MA20<0%)']['all']['h1']['n']),
        'HIGH_N': str(grp['高位(偏离MA20>15%)']['all']['h1']['n']),
        'SAMPLE': str(grp['全部涨停']['all']['h1']['n']),
    }
    for k, v in rep.items():
        html = html.replace('{{' + k + '}}', v)
    open(HTML_OUT, 'w', encoding='utf-8').write(html)
    print('written', HTML_OUT, CSV_OUT)


if __name__ == '__main__':
    main()
