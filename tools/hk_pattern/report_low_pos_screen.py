# -*- coding: utf-8 -*-
"""生成低位因子筛选报告（HTML + CSV）。

数据：_low_pos_final.json（11-20 已收盘候选、11-23 盘中候选）
统计：_prelow_stats.json（D-1 口径的历史回测，含样本外检验）
"""
import json
import csv
import time
import requests

SCREEN = '/Users/whyszsy/hikyuu/tools/hk_pattern/_low_pos_final.json'
STATS = '/Users/whyszsy/hikyuu/tools/hk_pattern/_prelow_stats.json'
TPL = '/Users/whyszsy/hikyuu/tools/hk_pattern/tpl_low_pos.html'
HTML_OUT = '/Users/whyszsy/hikyuu/low_pos_screen_20261123.html'
CSV_OUT = '/Users/whyszsy/hikyuu/low_pos_screen_20261123.csv'
HT = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}
HS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}


def s(v):
    return '' if v is None else '%+.2f%%' % v


def pct2(v):
    """把 '+1.20%' 转为 1.20"""
    try:
        return float(str(v).replace('%', '').replace('+', ''))
    except Exception:
        return 0.0


def sina_kline(code, n=30):
    sym = ('sh' if code.startswith(('60', '68')) else 'sz') + code
    u = ('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.'
         'getKLineData?symbol=%s&scale=240&ma=no&datalen=%d' % (sym, n))
    for i in range(4):
        try:
            d = requests.get(u, timeout=12, headers=HS).json()
            return {x['day']: float(x['close']) for x in d}
        except Exception:
            time.sleep(1 + i)
    return {}


def main():
    screen = json.load(open(SCREEN, encoding='utf-8'))
    stats = json.load(open(STATS, encoding='utf-8'))
    rows = []
    for date in ('20261123', '20261120'):
        for e in screen.get(date, []):
            g = e['groups'].get('同型(2025后)') or e['groups']['基准(2025后)']
            b26 = e['groups'].get('基准(2026年)')
            rows.append(dict(
                日期=date, 代码=e['code'], 名称=e['name'], 连板=e['zt_days'] or '',
                板型='一字板' if e['one_word'] else '换手板',
                D1基准日=e['d1_date'], D1收盘=round(e['d0_close'], 2),
                MA20=e['ma20'], 偏离MA20=e['dev20'], 位置20日=e['pos20'],
                MA5=e['ma5'], MA10=e['ma10'],
                近10日涨停数=e['n_zt10_prev'],
                换手率=e['turnover'], 量比=e['liangbi'],
                流通市值亿=e['float_mv'], 成交额亿=e['amount_yi'],
                现价=e['price'], 今日涨幅=e['pct'],
                同型样本数=g['h1']['n'],
                同型次日跳空=s(g['d1_gap']['mean']),
                同型持1日=s(g['h1']['mean']), 同型1日胜率=g['h1']['win'],
                同型持3日=s(g['h3']['mean']),
                同型持5日=s(g['h5']['mean']),
                同型持10日=s(g['h10']['mean']), 同型10日胜率=g['h10']['win'],
                基准持10日2026=s(b26['h10']['mean']) if b26 else '',
                题材=e['reason'] or '',
            ))

    with open(CSV_OUT, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        for r in rows:
            w.writerow(r)

    # 表格
    def mk_table(items):
        trs = []
        for r in items:
            cls = 'ow' if r['板型'] == '一字板' else ''
            trs.append(
                '<tr><td class="mono">%s</td><td><b>%s</b></td><td>%s</td><td class="%s">%s</td>'
                '<td class="num">%s</td><td class="num">%.1f%%</td><td class="num">%.1f</td>'
                '<td class="num">%s</td><td class="num">%s</td><td class="num">%s</td>'
                '<td class="num %s">%s</td><td class="num %s">%s</td><td class="num">%s</td></tr>' % (
                    r['代码'], r['名称'], r['连板'], cls, r['板型'],
                    r['D1收盘'], r['偏离MA20'], r['位置20日'], r['近10日涨停数'],
                    r['现价'] if r['现价'] else '-',
                    r['今日涨幅'] if r['今日涨幅'] else '-',
                    'neg' if pct2(r['同型持10日']) < 0 else 'pos', r['同型持10日'],
                    'neg' if pct2(r['基准持10日2026']) < 0 else 'pos', r['基准持10日2026'],
                    r['同型10日胜率']))
        return ''.join(trs)

    t23 = mk_table([r for r in rows if r['日期'] == '20261123'])
    t20 = mk_table([r for r in rows if r['日期'] == '20261120'])

    # 稳健性表
    def mk_robust(name):
        d = stats.get(name, {})
        cells = []
        for pk in ('训练2016-2021', '测试2022-2026', '2024后', '2025后', '2026年'):
            v = d.get(pk)
            if not v:
                cells.append('<td class="num">-</td>')
                continue
            c = v['cells'][3]
            mean = float(c.split('%')[0].replace('+', ''))
            cells.append('<td class="num %s">%s</td>' % ('neg' if mean < 0 else 'pos', c))
        return '<tr><td>%s</td>%s</tr>' % (name, ''.join(cells))

    robust_rows = ''.join(mk_robust(x) for x in
                          ('基准(全部涨停)', 'D-1破MA20', 'D-1破MA20+首板',
                           'D-1破MA20+20日位置<50%', 'D-1破MA20+位置<50%+首板',
                           'D-1高位(>MA20 +15%)'))

    base = stats['基准(全部涨停)']
    low = stats['D-1破MA20']
    rep = {
        'N23': str(len([r for r in rows if r['日期'] == '20261123'])),
        'N23TOT': str(len(screen.get('20261123', []))),
        'N20': str(len([r for r in rows if r['日期'] == '20261120'])),
        'N20TOT': str(len(screen.get('20261120', []))),
        'T23': t23, 'T20': t20, 'ROBUST': robust_rows,
        'BASE_10': base['全历史']['cells'][3],
        'BASE_WIN': base['全历史']['cells'][3].split('(')[1],
        'LOW_10': low['全历史']['cells'][3],
        'LOW25_10': low['2025后']['cells'][3],
        'LOW26_10': low['2026年']['cells'][3],
        'BASE26_10': base['2026年']['cells'][3],
        'LOW_N': str(low['全历史']['n']),
        'BASE_N': str(base['全历史']['n']),
        'PATH_LOW': ' → '.join('%+.1f%%' % x for x in low['全历史']['path']),
        'PATH_BASE': ' → '.join('%+.1f%%' % x for x in base['全历史']['path']),
    }
    html = open(TPL, encoding='utf-8').read()
    for k, v in rep.items():
        html = html.replace('{{' + k + '}}', v)
    open(HTML_OUT, 'w', encoding='utf-8').write(html)
    print('written', HTML_OUT, CSV_OUT)


if __name__ == '__main__':
    main()
