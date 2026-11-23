# -*- coding: utf-8 -*-
"""生成华能蒙电(600863) 2026-11-19 走势解剖与后续推演报告。"""
import json
import csv
import requests

JSON_PATH = '/Users/whyszsy/hikyuu/tools/hk_pattern/_today_pattern.json'
HTML_OUT = '/Users/whyszsy/hikyuu/huaneng_600863_20261119.html'
CSV_OUT = '/Users/whyszsy/hikyuu/huaneng_600863_20261119_stats.csv'

PREV = 5.40
H = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}


def get_intraday():
    d = requests.get('https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=sh600863',
                     timeout=10, headers=H).json()['data']['sh600863']['data']
    rows = []
    for line in d['data']:
        p = line.split()
        rows.append(dict(t=p[0], price=float(p[1]), vol=int(p[2]), amt=float(p[3])))
    return rows


def svg_chart(rows):
    w, h, pad = 860, 300, 46
    pw, ph = w - pad * 2, h - pad * 2
    prices = [r['price'] for r in rows]
    lo, hi = min(prices), max(prices)
    lo, hi = min(lo, PREV * 0.995), max(hi, PREV * 1.005)
    n = len(rows)

    def x(i):
        return pad + pw * i / (n - 1)

    def y(p):
        return pad + ph * (hi - p) / (hi - lo)

    path = ' '.join(('M' if i == 0 else 'L') + '%.1f,%.1f' % (x(i), y(r['price'])) for i, r in enumerate(rows))
    parts = ['<svg viewBox="0 0 %d %d" xmlns="http://www.w3.org/2000/svg">' % (w, h)]
    parts.append('<rect x="0" y="0" width="%d" height="%d" fill="#ffffff"/>' % (w, h))
    # 网格与价格刻度
    for k in range(5):
        p = lo + (hi - lo) * k / 4
        yy = y(p)
        parts.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#eceff3" stroke-width="1"/>' %
                     (pad, yy, w - pad, yy))
        parts.append('<text x="%d" y="%.1f" font-size="11" fill="#8a94a6" text-anchor="end">%.2f</text>'
                     % (pad - 6, yy + 4, p))
    # 昨收线
    yp = y(PREV)
    parts.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#c3cad6" stroke-dasharray="4,4"/>'
                 % (pad, yp, w - pad, yp))
    # 涨停线
    if hi >= PREV * 1.095:
        yl = y(PREV * 1.1)
        parts.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#e5484d" stroke-dasharray="4,4" opacity="0.5"/>'
                     % (pad, yl, w - pad, yl))
        parts.append('<text x="%d" y="%.1f" font-size="11" fill="#e5484d">涨停 5.94</text>' % (w - pad - 62, yl - 5))
    parts.append('<path d="%s" fill="none" stroke="#1f6feb" stroke-width="2"/>' % path)
    # 时间刻度
    for idx in (0, n // 4, n // 2, n * 3 // 4, n - 1):
        parts.append('<text x="%.1f" y="%d" font-size="11" fill="#8a94a6" text-anchor="middle">%s</text>'
                     % (x(idx), h - 14, rows[idx]['t'][:2] + ':' + rows[idx]['t'][2:]))
    parts.append('</svg>')
    return ''.join(parts)


def pct(v):
    return '—' if v is None else ('%+.2f%%' % v)


def main():
    data = json.load(open(JSON_PATH))
    rows = get_intraday()
    last = rows[-1]
    chg = (last['price'] / PREV - 1) * 100
    vwap = last['amt'] / (last['vol'] * 100)
    lim_rows = [r for r in rows if r['price'] >= 5.93]
    first_lim, last_lim = lim_rows[0]['t'], lim_rows[-1]['t']
    after = rows[[i for i, r in enumerate(rows) if r['price'] >= 5.93][-1] + 1:]
    low_after = min(after, key=lambda r: r['price'])

    order = ['炸板+收涨5-7%(2025-2026)', '炸板+收涨7-9.5%(2025-2026)', '炸板+上影>=2%(2025-2026)',
             '炸板+量比>=4(2025-2026)', '炸板(2025-2026)', '封板(2025-2026)', '全部(放量突破+触板)']
    labels = {
        '炸板+收涨5-7%(2025-2026)': '炸板，收盘涨 5–7%（今日最接近）',
        '炸板+收涨7-9.5%(2025-2026)': '炸板，收盘涨 7–9.5%',
        '炸板+上影>=2%(2025-2026)': '炸板 + 上影线 ≥2%',
        '炸板+量比>=4(2025-2026)': '炸板 + 量比 ≥4（今日约 6.5）',
        '炸板(2025-2026)': '炸板（2025–2026 全部）',
        '封板(2025-2026)': '收盘封住涨停',
        '全部(放量突破+触板)': '全部样本（2015–2026）',
    }
    csv_rows = []
    trs = []
    for key in order:
        g = data.get(key)
        if not g:
            continue
        s1, s3, s5, s10 = g['h1'], g['h3'], g['h5'], g['h10']
        gap = g['d1_gap']
        csv_rows.append([labels[key], s1['n'], pct(gap['mean']), '%.1f%%' % gap['win'],
                         pct(s1['mean']), '%.1f%%' % s1['win'], pct(s3['mean']),
                         pct(s5['mean']), pct(s10['mean']), '%.1f%%' % s10['win'],
                         '%.1f%%' % s10['gt5'], '%.1f%%' % s10['lt5']])
        trs.append('<tr><td>%s</td><td>%d</td><td>%s</td><td>%.1f%%</td><td class="%s">%s</td><td>%.1f%%</td>'
                   '<td class="%s">%s</td><td class="%s">%s</td><td class="%s">%s</td><td>%s</td><td>%s</td></tr>'
                   % (labels[key], s1['n'], pct(gap['mean']), gap['win'],
                      'neg' if gap['mean'] < 0 else 'pos', pct(s1['mean']), s1['win'],
                      'neg' if s3['mean'] < 0 else 'pos', pct(s3['mean']),
                      'neg' if s5['mean'] < 0 else 'pos', pct(s5['mean']),
                      'neg' if s10['mean'] < 0 else 'pos', pct(s10['mean']),
                      '%.1f%%' % s10['win'], '%.1f%% / %.1f%%' % (s10['gt5'], s10['lt5'])))

    with open(CSV_OUT, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['场景', '样本数', 'D1跳空均值', 'D1跳空>0占比', 'D1开盘买持1日均值', '1日胜率',
                    '持3日均值', '持5日均值', '持10日均值', '10日胜率', '10日涨超5%占比', '10日跌超5%占比'])
        w.writerows(csv_rows)

    own5 = data['same_stock']
    own_t = data['same_stock_touch']

    html = open('/Users/whyszsy/hikyuu/tools/hk_pattern/tpl_600863.html', encoding='utf-8').read()
    rep = {
        'CHART': svg_chart(rows),
        'CHG': '%+.2f%%' % chg,
        'PRICE': '%.2f' % last['price'],
        'VWAP': '%.2f' % vwap,
        'VOL': '%.1f' % (last['vol'] / 1e4),
        'AMT': '%.2f' % (last['amt'] / 1e8),
        'FIRST_LIM': first_lim[:2] + ':' + first_lim[2:],
        'LAST_LIM': last_lim[:2] + ':' + last_lim[2:],
        'LOW_AFTER': '%.2f' % low_after['price'],
        'LOW_AFTER_T': low_after['t'][:2] + ':' + low_after['t'][2:],
        'LOW_AFTER_PCT': '%+.2f%%' % ((low_after['price'] / PREV - 1) * 100),
        'ROWS': ''.join(trs),
    }
    for k, v in rep.items():
        html = html.replace('{{' + k + '}}', v)
    open(HTML_OUT, 'w', encoding='utf-8').write(html)
    print('written', HTML_OUT, CSV_OUT)


if __name__ == '__main__':
    main()
