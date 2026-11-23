# -*- coding: utf-8 -*-
"""生成维海德(301318) 2026-11-23 走势回测与概率评估报告。"""
import json
import os

BASE = os.path.dirname(os.path.abspath(__file__))
SCORE = os.path.join(BASE, '_score_301318.json')
OWN = os.path.join(BASE, '_301318_own.json')
G20 = os.path.join(BASE, '_20cm_groups.json')
TPL = os.path.join(BASE, 'tpl_301318.html')
HTML_OUT = '/Users/whyszsy/hikyuu/whd_301318_20261123.html'


def pct(v):
    return '%+.2f%%' % v


def main():
    sc = json.load(open(SCORE, encoding='utf-8'))
    own = json.load(open(OWN, encoding='utf-8'))
    g20 = json.load(open(G20, encoding='utf-8'))
    f = sc['features']
    d0 = sc['d0']
    rt = sc['realtime']
    m20 = sc['mkt_20261120']
    m23 = sc['mkt_20261123']

    recs = own['records']

    def stat(rows, key):
        v = sorted(r[key] for r in rows if r.get(key) is not None)
        if not v:
            return None
        n = len(v)
        return dict(n=n, mean=sum(v) / n, med=v[n // 2],
                    win=100 * sum(1 for x in v if x > 0) / n)

    own_rows = []
    for r in recs:
        own_rows.append(
            '<tr><td>%s</td><td class="num %s">%s</td><td>%s</td>'
            '<td class="num %s">%s</td><td class="num">%s</td><td class="num">%s</td>'
            '<td class="num %s">%s</td><td class="num %s">%s</td></tr>' % (
                r['date'], 'pos' if r['chg'] > 0 else 'neg', pct(r['chg']),
                '封板' if r['seal'] else '炸板',
                'neg' if r['dev20_d1'] < 0 else 'pos', pct(r['dev20_d1']),
                '%.1f%%' % r['pos20_d1'], pct(r['pre5']),
                'pos' if r['h3'] > 0 else 'neg', pct(r['h3']),
                'pos' if r['h5'] > 0 else 'neg', pct(r['h5'])))

    def g_rows(key, label):
        g = g20.get(key)
        if not g:
            return ''
        tr = '<tr><td>%s</td><td class="num">%d</td><td class="num %s">%s</td><td class="num">%s</td>' % (
            label, g['h1']['n'],
            'neg' if g['d1_gap']['mean'] < 0 else 'pos', pct(g['d1_gap']['mean']),
            '%.0f%%' % g['d1_gap']['win'])
        for H in (1, 3, 5, 10):
            s = g['h%d' % H]
            tr += '<td class="num %s">%s</td><td class="num">%.0f%%</td>' % (
                'pos' if s['mean'] > 0 else 'neg', pct(s['mean']), s['win'])
        return tr + '</tr>'

    mkt_rows = ''.join([
        g_rows('A 20cm封板(全部)', '20cm 封板（全部）'),
        g_rows('B 封板+D-1低位(破MA20)', '封板 + D-1 低位（破 MA20）'),
        g_rows('C 封板+低位+20日位置<20%', '封板 + 低位 + D-1位置<20%'),
        g_rows('D 封板+低位+位置<20%+前5日跌>5%', '封板 + 低位 + 位置<20% + 前5日跌>5%'),
        g_rows('E 封板+低位+位置<20%+前5日跌>8%', '封板 + 低位 + 位置<20% + 前5日跌>8%'),
        g_rows('H 封板+开过板', '封板 + 开过板（今日形态）'),
        g_rows('I 封板+一字', '封板 + 一字板'),
        g_rows('J 封板+高位(D-1>MA20+15%)', '封板 + D-1 高位（>MA20+15%）'),
        g_rows('O 2026年', '2026 年全部'),
    ])

    sens_rows = ''
    for s in g20.get('sens', []):
        sens_rows += ('<tr><td>位置&lt;%d%% 且 前5日&lt;%d%%</td><td class="num">%d</td>'
                      '<td class="num %s">%s</td><td class="num">%.0f%%</td>'
                      '<td class="num %s">%s</td><td class="num">%.0f%%</td>'
                      '<td class="num %s">%s</td><td class="num">%.0f%%</td></tr>' % (
                          s['pos'], s['pre5'], s['n'],
                          'pos' if s['h3'] > 0 else 'neg', pct(s['h3']), s['h3w'],
                          'pos' if s['h5'] > 0 else 'neg', pct(s['h5']), s['h5w'],
                          'pos' if s['h10'] > 0 else 'neg', pct(s['h10']), s['h10w']))

    recent_rows = ''
    for r in sc['recent']:
        recent_rows += '<tr><td>%s</td><td class="num">%.2f</td><td class="num %s">%s</td></tr>' % (
            r['date'], r['close'], 'pos' if r['chg'] > 0 else 'neg', pct(r['chg']))

    all_ = stat(recs, 'h1')
    a3 = stat(recs, 'h3')
    a5 = stat(recs, 'h5')
    a10 = stat(recs, 'h10')
    seal = [r for r in recs if r['seal']]
    zb = [r for r in recs if not r['seal']]
    s1 = stat(seal, 'h1')
    s3 = stat(seal, 'h3')
    s5 = stat(seal, 'h5')
    s10 = stat(seal, 'h10')
    z1 = stat(zb, 'h1')
    z5 = stat(zb, 'h5')
    low = [r for r in recs if r['dev20_d1'] < 0]
    l1 = stat(low, 'h1')
    l3 = stat(low, 'h3')
    l5 = stat(low, 'h5')
    l10 = stat(low, 'h10')

    rep = {
        'PROB': '%.2f%%' % (sc['prob'] * 100), 'PROB_RAW': '%.4f' % sc['prob'],
        'PCT': '%.0f' % sc['percentile'],
        'CLOSE': '%.2f' % d0['close'], 'OPEN': '%.2f' % d0['open'],
        'HIGH': '%.2f' % d0['high'], 'LOW': '%.2f' % d0['low'],
        'PREV': '%.2f' % d0['prev_c'], 'LIMIT': '%.2f' % d0['limit'],
        'CHG': pct(f['chg']), 'AMP': '%.2f%%' % f['amp'],
        'TURNOVER': '%.2f%%' % rt['turnover'], 'LIANGBI': '%.2f' % (rt['liangbi'] or 0),
        'AMOUNT': '%.2f 亿' % (rt['amount_wan'] / 1e4),
        'FLOATMV': '%.2f 亿' % rt['float_mv'],
        'CPOS': '%.1f%%' % f['cpos'], 'UP_SHADOW': '%.2f%%' % f['up_shadow'],
        'ZT10': str(int(f['zt10'])),
        'VR5': '%.2f' % f['vr5'], 'VR20': '%.2f' % f['vr20'],
        'DEV20': pct(f['dev20']), 'DEV20_D1': pct(f['dev20_d1']),
        'POS20': '%.1f%%' % f['pos20'], 'POS20_D1': '%.1f%%' % f['pos20_d1'],
        'DEV60': pct(f['dev60']),
        'PRE3': pct(sc['pre3']), 'PRE5': pct(f['pre5']), 'PRE10': pct(f['pre10']),
        'PRE20': pct(f['pre20']), 'PRE60': pct(f['pre60']),
        'M20_ZT': str(int(m20['zt_count'])), 'M20_ME': pct(m20['money_effect']),
        'M20_RET': pct(m20['mkt_ret']), 'M20_DEV': pct(m20['mkt_dev20']),
        'M23_ZT': str(int(m23['zt_count'])), 'M23_ME': pct(m23['money_effect']),
        'M23_RET': pct(m23['mkt_ret']), 'M23_H': str(int(m23['zt_height'])),
        'RECENT_ROWS': recent_rows,
        'MKT_ROWS': mkt_rows, 'SENS_ROWS': sens_rows,
        'OWN_ROWS': ''.join(own_rows),
        'OWN_N': str(len(recs)), 'SEAL_N': str(len(seal)), 'ZB_N': str(len(zb)),
        'LOW_N': str(len(low)),
        'ALL_1': pct(all_['mean']), 'ALL_3': pct(a3['mean']), 'ALL_5': pct(a5['mean']),
        'ALL_10': pct(a10['mean']), 'ALL_10W': '%.0f%%' % a10['win'],
        'SEAL_1': pct(s1['mean']), 'SEAL_3': pct(s3['mean']), 'SEAL_5': pct(s5['mean']),
        'SEAL_10': pct(s10['mean']), 'SEAL_5W': '%.0f%%' % s5['win'],
        'ZB_1': pct(z1['mean']), 'ZB_5': pct(z5['mean']),
        'LOW_1': pct(l1['mean']), 'LOW_3': pct(l3['mean']),
        'LOW_5': pct(l5['mean']), 'LOW_10': pct(l10['mean']),
        'LOW_5W': '%.0f%%' % l5['win'], 'LOW_10W': '%.0f%%' % l10['win'],
        'NEAR_1': '+2.26%', 'NEAR_1W': '63.6%', 'NEAR_2': '+3.45%', 'NEAR_2W': '61.9%',
        'NEAR_3': '+4.00%', 'NEAR_3W': '62.7%', 'NEAR_5': '+3.97%', 'NEAR_5W': '56.4%',
        'NEAR_10': '+3.70%', 'NEAR_10W': '51.0%', 'NEAR_N': '4,669',
        'FF_TODAY': '+9,375 万', 'FF_TODAY_P': '+63.78%', 'FF_XL': '+3,481 万',
        'D5': '+9.33%', 'D5W': '62%', 'D10': '+9.08%', 'D10W': '63%',
        'E5': '+11.05%', 'E5W': '63%', 'E10': '+11.21%', 'E10W': '66%',
        'Y26_1': '−1.00%', 'Y26_1W': '41%', 'Y26_3': '+1.72%', 'Y26_5': '−0.49%',
        'Y26_10': '−0.70%', 'Y26_N': '44',
        'Y24_5': '+19.32%', 'Y24_5W': '84%', 'Y24_10': '+17.02%', 'Y24_10W': '86%', 'Y24_N': '74',
        'Y25_5': '+0.41%', 'Y25_5W': '31%', 'Y25_10': '+4.92%', 'Y25_10W': '62%', 'Y25_N': '16',
    }
    html = open(TPL, encoding='utf-8').read()
    for k, v in rep.items():
        html = html.replace('{{' + k + '}}', v)
    open(HTML_OUT, 'w', encoding='utf-8').write(html)
    print('written', HTML_OUT)


if __name__ == '__main__':
    main()
