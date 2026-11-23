# -*- coding: utf-8 -*-
"""生成曼卡龙(300945) 2026-11-23 走势回测与概率评估报告。"""
import json
import os

BASE = os.path.dirname(os.path.abspath(__file__))
SCORE = os.path.join(BASE, '_300945_score.json')
OWN = os.path.join(BASE, '_300945_own.json')
BT = os.path.join(BASE, '_300945_bt.json')
TPL = os.path.join(BASE, 'tpl_300945.html')
HTML_OUT = '/Users/whyszsy/hikyuu/mkl_300945_20261123.html'


def pct(v):
    return '%+.2f%%' % v


def main():
    sc = json.load(open(SCORE, encoding='utf-8'))
    own = json.load(open(OWN, encoding='utf-8'))
    bt = json.load(open(BT, encoding='utf-8'))
    f = sc['features']
    d0 = sc['d0']
    m20 = sc['mkt_20261120']
    m23 = sc['mkt_20261123']

    recs = own['records']
    own_all = [r for r in recs]
    own_炸 = [r for r in recs if not r['seal']]
    own_24 = [r for r in recs if r['date'] >= '2024-01-01']

    def stat(rows, key):
        v = sorted(r[key] for r in rows if r.get(key) is not None)
        if not v:
            return None
        n = len(v)
        return dict(n=n, mean=sum(v) / n, med=v[n // 2],
                    win=100 * sum(1 for x in v if x > 0) / n,
                    p25=v[n // 4], p75=v[n * 3 // 4])

    def own_rows(rows, tag):
        trs = []
        for r in rows:
            s1 = stat([r], 'h1')
            s3 = stat([r], 'h3')
            s5 = stat([r], 'h5')
            s10 = stat([r], 'h10')
            trs.append(
                '<tr><td>%s</td><td class="num %s">%s</td><td>%s</td><td class="num">%s</td>'
                '<td class="num">%s</td><td class="num">%s</td><td class="num %s">%s</td>'
                '<td class="num %s">%s</td></tr>' % (
                    r['date'],
                    'pos' if r['chg'] > 0 else 'neg', pct(r['chg']),
                    '封板' if r['seal'] else '炸板',
                    pct(r['pre3']), pct(r['dev20']),
                    pct(r['h3']), 'pos' if r['h5'] > 0 else 'neg', pct(r['h5']),
                    'pos' if r['h10'] > 0 else 'neg', pct(r['h10'])))
        return ''.join(trs)

    # 市场同类形态
    def bt_rows(key, label):
        g = bt.get(key)
        if not g:
            return ''
        a = g['all']
        trs = '<tr><td>%s</td><td class="num">%d</td><td class="num %s">%s</td><td class="num">%s</td>' % (
            label, a['h1']['n'],
            'neg' if a['d1_gap']['mean'] < 0 else 'pos', pct(a['d1_gap']['mean']),
            '%.0f%%' % a['d1_gap']['win'])
        for H in (1, 3, 5, 10):
            s = a['h%d' % H]
            trs += '<td class="num %s">%s</td><td class="num">%.0f%%</td>' % (
                'pos' if s['mean'] > 0 else 'neg', pct(s['mean']), s['win'])
        trs += '</tr>'
        return trs

    mkt_bt = ''.join([
        bt_rows('炸板(收盘未封)', '炸板（收盘未封住）'),
        bt_rows('炸板+前期连跌>5%', '炸板 + 前3日连跌>5%'),
        bt_rows('炸板+连跌>5%+低位', '炸板 + 连跌>5% + 低位(偏离MA20<0)'),
        bt_rows('炸板+低位(偏离MA20<0)', '炸板 + 低位(偏离MA20<0)'),
        bt_rows('封板收盘', '封板收盘'),
        bt_rows('高位(偏离MA20>15%)', '高位(偏离MA20>15%)'),
        bt_rows('2026年', '2026 年（全部触板）'),
    ])

    # 特征表
    feat_rows = []
    for k in ['chg', 'amp', 'seal', 'one_word', 'opened', 'up_shadow', 'cpos', 'zt10', 'zt20',
              'vr5', 'vr10', 'vr20', 'dev20', 'dev60', 'dev20_d1', 'pos20', 'pos20_d1', 'pos60',
              'pre5', 'pre10', 'pre20', 'pre60', 'ma_bull', 'ma20_slope', 'vol20',
              'rel5', 'rel20', 'mkt_zt_count', 'mkt_zt_height', 'money_effect',
              'mkt_ret', 'mkt_dev20', 'mkt_mom5', 'mkt_mom20']:
        v = f.get(k)
        feat_rows.append('<tr><td class="mono">%s</td><td class="num">%s</td></tr>' % (
            k, ('%.2f' % v) if isinstance(v, float) else v))

    s1 = stat(own_all, 'h1')
    s3 = stat(own_all, 'h3')
    s5 = stat(own_all, 'h5')
    s10 = stat(own_all, 'h10')
    z1 = stat(own_炸, 'h1')
    z3 = stat(own_炸, 'h3')
    z5 = stat(own_炸, 'h5')
    z10 = stat(own_炸, 'h10')
    o1 = stat(own_24, 'h1')
    o3 = stat(own_24, 'h3')
    o5 = stat(own_24, 'h5')
    o10 = stat(own_24, 'h10')

    rep = {
        'PROB': '%.2f%%' % (sc['prob'] * 100),
        'PROB_RAW': '%.4f' % sc['prob'],
        'PCT': '%.0f' % sc['percentile'],
        'CLOSE': '%.2f' % d0['close'], 'OPEN': '%.2f' % d0['open'],
        'HIGH': '%.2f' % d0['high'], 'LOW': '%.2f' % d0['low'],
        'PREV': '%.2f' % d0['prev_c'], 'LIMIT': '%.2f' % d0['limit'],
        'CHG': pct(f['chg']), 'AMP': '%.2f%%' % f['amp'],
        'UP_SHADOW': '%.2f%%' % f['up_shadow'],
        'CPOS': '%.1f%%' % f['cpos'],
        'VR5': '%.2f' % f['vr5'], 'VR20': '%.2f' % f['vr20'],
        'DEV20': pct(f['dev20']), 'DEV20_D1': pct(f['dev20_d1']),
        'POS20': '%.1f%%' % f['pos20'], 'POS20_D1': '%.1f%%' % f['pos20_d1'],
        'PRE3': pct(f['pre3'] if 'pre3' in f else (d0['close'] / 9.45 - 1) * 100),
        'PRE20': pct(f['pre20']), 'PRE60': pct(f['pre60']),
        'DEV60': pct(f['dev60']),
        'M20_ZT': str(int(m20['zt_count'])), 'M20_ME': pct(m20['money_effect']),
        'M20_RET': pct(m20['mkt_ret']), 'M20_DEV': pct(m20['mkt_dev20']),
        'M23_ZT': str(int(m23['zt_count'])), 'M23_ME': pct(m23['money_effect']),
        'M23_RET': pct(m23['mkt_ret']), 'M23_H': str(int(m23['zt_height'])),
        'FEATROWS': ''.join(feat_rows),
        'MKT_BT': mkt_bt,
        'OWN_ROWS': own_rows(own_all, 'all'),
        'OWN_N': str(len(own_all)), 'OWN_ZN': str(len(own_炸)), 'OWN_24N': str(len(own_24)),
        'OWN_1': pct(s1['mean']), 'OWN_1W': '%.0f%%' % s1['win'],
        'OWN_3': pct(s3['mean']), 'OWN_3W': '%.0f%%' % s3['win'],
        'OWN_5': pct(s5['mean']), 'OWN_5W': '%.0f%%' % s5['win'],
        'OWN_10': pct(s10['mean']), 'OWN_10W': '%.0f%%' % s10['win'],
        'Z_1': pct(z1['mean']), 'Z_1W': '%.0f%%' % z1['win'],
        'Z_3': pct(z3['mean']), 'Z_3W': '%.0f%%' % z3['win'],
        'Z_5': pct(z5['mean']), 'Z_5W': '%.0f%%' % z5['win'],
        'Z_10': pct(z10['mean']), 'Z_10W': '%.0f%%' % z10['win'],
        'O24_1': pct(o1['mean']), 'O24_1W': '%.0f%%' % o1['win'],
        'O24_3': pct(o3['mean']), 'O24_3W': '%.0f%%' % o3['win'],
        'O24_5': pct(o5['mean']), 'O24_5W': '%.0f%%' % o5['win'],
        'O24_10': pct(o10['mean']), 'O24_10W': '%.0f%%' % o10['win'],
        'NEAR_N': '4,669',
        'NEAR_WIN': '62.1%', 'NEAR_1': '+2.21%', 'NEAR_3': '+3.83%',
        'NEAR_5': '+3.76%', 'NEAR_10': '+3.42%',
        'NEAR_1W': '63.2%', 'NEAR_3W': '62.1%', 'NEAR_5W': '55.8%', 'NEAR_10W': '50.4%',
        'FF_TODAY': '+1.03 亿', 'FF_TODAY_P': '+44.08%',
        'FF_XL': '+6,852 万',
    }
    html = open(TPL, encoding='utf-8').read()
    for k, v in rep.items():
        html = html.replace('{{' + k + '}}', v)
    open(HTML_OUT, 'w', encoding='utf-8').write(html)
    print('written', HTML_OUT)


if __name__ == '__main__':
    main()
