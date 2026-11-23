# -*- coding: utf-8 -*-
"""生成 20cm（创业板+科创板）涨停回测与概率评估报告。"""
import json
import os

BASE = os.path.dirname(os.path.abspath(__file__))
M = json.load(open(os.path.join(BASE, '_20cm_model.json'), encoding='utf-8'))
R = json.load(open(os.path.join(BASE, '_20cm_rules.json'), encoding='utf-8'))
SC = json.load(open(os.path.join(BASE, '_20cm_score.json'), encoding='utf-8'))
TPL = os.path.join(BASE, 'tpl_20cm.html')
HTML_OUT = '/Users/whyszsy/hikyuu/limitup_20cm_report.html'


def pct(v):
    return '%+.2f%%' % v


def sgn(v):
    return 'pos' if v > 0 else 'neg'


def row(cells):
    """cells: [(值, 是否数值类)] -> <tr> 行"""
    out = []
    for i, c in enumerate(cells):
        if isinstance(c, tuple):
            val, kind = c
        else:
            val, kind = c, 'num' if i > 0 else ''
        if kind == 'num':
            out.append('<td class="num">%s</td>' % val)
        else:
            out.append('<td class="%s">%s</td>' % (kind, val))
    return '<tr>' + ''.join(out) + '</tr>'


def main():
    best = [m for m in M['models'] if m['model'] == M['best_model']][0]

    mrows = ''.join(row([
        m['model'], '%.4f' % m['auc'], '%.4f' % m['logloss'], '%.4f' % m['brier'],
        '%.4f' % m['base_win'],
        (pct(m['top_decile']['ret']), sgn(m['top_decile']['ret'])),
        (pct(m['bottom_decile']['ret']), sgn(m['bottom_decile']['ret'])),
    ]) for m in M['models'])

    brows = ''.join(row([
        '分档%d' % b['bucket'], b['n'], '%.3f' % b['pred'], '%.3f' % b['actual'],
        (pct(b['ret']), sgn(b['ret'])), (pct(b['ret_med']), sgn(b['ret_med'])),
    ]) for b in best['buckets'])

    fi = M['feature_importance']
    fimax = fi[0]['v'] if fi else 1
    GROUPS = [
        ('位置与涨幅', ['dev20', 'dev60', 'dev20_d1', 'pos20', 'pos20_d1', 'pos60',
                   'pre3', 'pre5', 'pre10', 'pre20', 'pre60']),
        ('量能', ['vr5', 'vr10', 'vr20', 'turnover_proxy']),
        ('市场环境', ['mkt_mom5', 'mkt_mom20', 'mkt_dev20', 'mkt_ret', 'mkt_zt_count',
                  'mkt_zt_height', 'mkt_seal_rate', 'mkt_prev_zt_ret', 'money_effect']),
        ('相对强弱', ['rel5', 'rel20']),
        ('均线与波动', ['ma_bull', 'ma20_slope', 'above_ma5', 'above_ma20', 'vol20', 'list_years']),
        ('涨停形态', ['chg', 'amp', 'one_word', 'opened', 'up_shadow', 'cpos']),
    ]
    fmap = {x['f']: x['v'] for x in fi}
    firows = ''
    for gname, feats in GROUPS:
        for f, v in sorted([(f, fmap.get(f, 0)) for f in feats], key=lambda x: -x[1]):
            firows += ('<tr><td>%s</td><td class="mono">%s</td>'
                       '<td class="num" style="width:40%%"><div class="bar">'
                       '<span style="width:%.1f%%"></span></div></td>'
                       '<td class="num">%.4f</td></tr>' % (gname, f, v / fimax * 100, v))

    sfs = sorted(M['single_factor'], key=lambda x: -abs(x['spread']))
    sfrows = ''.join(row([
        s['feature'], pct(s['q1']), pct(s['q5']), (pct(s['spread']), sgn(s['spread'])),
    ]) for s in sfs[:12])

    yrows = ''.join(row([
        y['year'], y['n'], '%.4f' % y['auc'], '%.3f' % y['win'],
        (pct(y['top_ret']), sgn(y['top_ret'])),
        (pct(y['bottom_ret']), sgn(y['bottom_ret'])),
        pct(y['base_ret']),
    ]) for y in M['yearly'])

    rule_order = ['A 20cm封板(全部)', 'B + D-1低位(破MA20)', 'C + 低位+20日位置<20%',
                  'D + 低位+位置<20%+前5日跌>5%', 'E + 低位+位置<20%+前5日跌>8%',
                  'G + 一字板', 'H + D-1高位(>MA20+15%)', 'L + 低位+缩量',
                  'M + 市场赚钱效应>0', 'N + 市场赚钱效应<0', 'Q + 创业板', 'R + 科创板']

    rrows = ''
    for k in rule_order:
        g = R.get(k)
        if not g:
            continue
        rrows += row([k.replace('+ ', ''), g['h1']['n'],
                      (pct(g['h1']['mean']), sgn(g['h1']['mean'])),
                      (pct(g['h3']['mean']), sgn(g['h3']['mean'])),
                      (pct(g['h5']['mean']), sgn(g['h5']['mean'])),
                      (pct(g['h10']['mean']), sgn(g['h10']['mean']))])

    trows = ''
    for k in rule_order:
        g = R.get('test_2024', {}).get(k)
        if not g:
            continue
        trows += row([k.replace('+ ', ''), g['h1']['n'],
                      (pct(g['h1']['mean']), sgn(g['h1']['mean'])),
                      (pct(g['h3']['mean']), sgn(g['h3']['mean'])),
                      (pct(g['h5']['mean']), sgn(g['h5']['mean'])),
                      (pct(g['h10']['mean']), sgn(g['h10']['mean'])),
                      '%.0f%%' % g['h5']['win']])

    dyr = ''.join(row([
        y['year'], y['n'],
        (pct(y['h1']), sgn(y['h1'])), '%.0f%%' % y['h1w'],
        (pct(y['h5']), sgn(y['h5'])), '%.0f%%' % y['h5w'],
        (pct(y['h10']), sgn(y['h10'])),
    ]) for y in R['yearly_D'])

    byr = ''.join(row([
        y['year'], y['n'],
        (pct(y['h1']), sgn(y['h1'])),
        (pct(y['h5']), sgn(y['h5'])),
        (pct(y['h10']), sgn(y['h10'])),
    ]) for y in R['yearly_base'])

    hrows = ''.join(row([
        '%d 日' % h['hold'], h['n'], '%.3f' % h['win'],
        (pct(h['ret']), sgn(h['ret'])), pct(h['med']),
        (pct(h['base_ret']), sgn(h['base_ret'])),
        '[%.2f, %.2f]' % (h['ci'][0], h['ci'][1]),
    ]) for h in M['hold_periods'])

    crows = ''.join(row([
        '%.2f%%' % c['cost'], (pct(c['net']), sgn(c['net'])),
        '[%.2f, %.2f]' % (c['ci'][0], c['ci'][1]), '%.3f' % c['win'],
    ]) for c in M['cost'])

    bdrows = ''.join(row([
        b['board'], b['n'], '%.4f' % b['auc'], '%.3f' % b['win'],
        (pct(b['ret']), sgn(b['ret'])), pct(b['base_ret']),
    ]) for b in M['board'])

    abrows = ''.join(row([
        a['name'], '%.4f' % a['auc'], '%.3f' % a['top_win'],
        (pct(a['top_ret']), sgn(a['top_ret'])),
    ]) for a in M['ablation'])

    calrows = ''.join(row([
        c['range'], c['n'], '%.3f' % c['pred'], '%.3f' % c['actual'],
    ]) for c in M['calibration'])

    srows = ''
    for r in SC:
        cls = 'p-hi' if r['上涨概率'] >= 0.65 else ('p-mid' if r['上涨概率'] >= 0.58 else 'p-lo')
        srows += row([
            r['代码'], r['名称'], r['板块'], r['连板'],
            ('%.3f' % r['上涨概率'], cls), r['历史分位'],
            r['偏离MA20'], r['D1位置20日'], r['量比5日'],
            (r['同型5日'], sgn(r['同型5日'])), r['同型5日胜率'], r['同型10日'],
            (r['题材'] or '')[:24], '',
        ])

    rep = {
        'NSAMPLE': '9,449', 'NTRAIN': '3,467', 'NTEST': '5,982',
        'NSTOCK': '1,785', 'NEVENT_DAYS': '1,430',
        'AUC': '%.4f' % best['auc'],
        'BASE_WIN': '%.1f%%' % (best['base_win'] * 100),
        'BASE_RET': pct(best['base_ret']),
        'TOP_RET': pct(best['top_decile']['ret']),
        'TOP_WIN': '%.1f%%' % (best['top_decile']['win'] * 100),
        'BOT_RET': pct(best['bottom_decile']['ret']),
        'BOT_WIN': '%.1f%%' % (best['bottom_decile']['win'] * 100),
        'MROWS': mrows, 'BROWS': brows, 'FIROWS': firows, 'SFROWS': sfrows,
        'YROWS': yrows, 'RROWS': rrows, 'TROWS': trows, 'DYR': dyr, 'BYR': byr,
        'HROWS': hrows, 'COROWS': crows, 'BDROWS': bdrows, 'ABROWS': abrows,
        'CALROWS': calrows, 'SROWS': srows,
        'BEST': M['best_model'],
        'NSCORE': str(len(SC)),
        'N_LOW': str(sum(1 for r in SC if r['D1偏离MA20'] < 0)),
        'N_LOWPOS': str(sum(1 for r in SC if r['D1位置20日'] < 20)),
        'N_DEEP': str(sum(1 for r in SC if r['D1偏离MA20'] < 0 and r['D1位置20日'] < 20)),
        'N_SHRINK': str(sum(1 for r in SC if r['量比5日'] < 1.5)),
    }
    html = open(TPL, encoding='utf-8').read()
    for k, v in rep.items():
        html = html.replace('{{' + k + '}}', v)
    open(HTML_OUT, 'w', encoding='utf-8').write(html)
    print('written', HTML_OUT)


if __name__ == '__main__':
    main()
