# -*- coding: utf-8 -*-
"""生成「涨停上涨概率模型」评估报告（HTML）。"""
import json
import csv
import os

BASE = os.path.dirname(os.path.abspath(__file__))
R2 = os.path.join(BASE, '_model_result_v2.json')
VAL = os.path.join(BASE, '_model_validation.json')
SCORE = '/Users/whyszsy/hikyuu/limitup_model_score_20261123.csv'
TPL = os.path.join(BASE, 'tpl_zt_model.html')
HTML_OUT = '/Users/whyszsy/hikyuu/limitup_model_report.html'


def pct(v):
    return '%+.2f%%' % v


def main():
    r2 = json.load(open(R2, encoding='utf-8'))
    val = json.load(open(VAL, encoding='utf-8'))
    rows = list(csv.DictReader(open(SCORE, encoding='utf-8-sig')))

    # 模型对比表
    mrows = []
    for m in r2['models']:
        mrows.append(
            '<tr><td>%s</td><td class="num">%.4f</td><td class="num">%.4f</td><td class="num">%.4f</td>'
            '<td class="num">%.4f</td><td class="num %s">%s</td></tr>' % (
                m['model'], m['auc'], m['logloss'], m['brier'], m['base_win'],
                'pos' if m['top_decile']['ret'] > 0 else 'neg', pct(m['top_decile']['ret'])))

    # 分档表（最佳模型）
    best = [m for m in r2['models'] if m['model'] == r2['best_model']][0]
    brows = []
    for b in best['buckets']:
        brows.append(
            '<tr><td>分档%d</td><td class="num">%d</td><td class="num">%.3f</td>'
            '<td class="num">%.3f</td><td class="num %s">%s</td><td class="num %s">%s</td></tr>' % (
                b['bucket'], b['n'], b['pred'], b['actual'],
                'pos' if b['ret'] > 0 else 'neg', pct(b['ret']),
                'pos' if b['ret_med'] > 0 else 'neg', pct(b['ret_med'])))

    # 特征重要性
    fi = r2['feature_importance']
    fimax = fi[0]['v'] if fi else 1
    firows = []
    GROUPS = [
        ('大盘与情绪', ['mkt_mom5', 'mkt_mom20', 'mkt_dev20', 'mkt_ret', 'mkt_zt_count',
                   'mkt_zt_height', 'mkt_seal_rate', 'mkt_prev_zt_ret', 'money_effect',
                   'rel5', 'rel20']),
        ('量能', ['vr5', 'vr10', 'vr20', 'turnover_proxy', 'amt_log']),
        ('位置与涨幅', ['dev20', 'dev60', 'dev20_d1', 'pos20', 'pos20_d1', 'pos60',
                   'pre5', 'pre10', 'pre20', 'pre60']),
        ('均线与波动', ['ma_bull', 'ma20_slope', 'above_ma5', 'above_ma20', 'vol20', 'list_years']),
        ('涨停形态', ['chg', 'amp', 'seal', 'one_word', 'opened', 'up_shadow', 'cpos',
                  'zt10', 'zt20']),
    ]
    fmap = {x['f']: x['v'] for x in fi}
    for gname, feats in GROUPS:
        items = [(f, fmap.get(f, 0)) for f in feats]
        items.sort(key=lambda x: -x[1])
        for f, v in items:
            firows.append(
                '<tr><td>%s</td><td>%s</td><td class="num" style="width:45%%">'
                '<div class="bar"><span style="width:%.1f%%"></span></div></td>'
                '<td class="num">%.4f</td></tr>' % (gname, f, v / fimax * 100, v))

    # 单因子
    sfs = sorted(r2['single_factor'], key=lambda x: -abs(x['spread']))
    sfrows = []
    for s in sfs[:12]:
        sfrows.append('<tr><td>%s</td><td class="num">%s</td><td class="num">%s</td>'
                      '<td class="num %s">%s</td></tr>' % (
                          s['feature'], pct(s['q1']), pct(s['q5']),
                          'pos' if s['spread'] > 0 else 'neg', pct(s['spread'])))

    # 分年
    yrows = []
    for y in r2['yearly']:
        yrows.append('<tr><td>%d</td><td class="num">%d</td><td class="num">%.4f</td>'
                     '<td class="num">%.3f</td><td class="num %s">%s</td>'
                     '<td class="num %s">%s</td><td class="num">%s</td></tr>' % (
                         y['year'], y['n'], y['auc'], y['win'],
                         'pos' if y['top_ret'] > 0 else 'neg', pct(y['top_ret']),
                         'neg' if y['bottom_ret'] < 0 else 'pos', pct(y['bottom_ret']),
                         pct(y['base_ret'])))

    # 校准
    crows = []
    for c in r2['calibration']:
        crows.append('<tr><td>%s</td><td class="num">%d</td><td class="num">%.3f</td>'
                     '<td class="num">%.3f</td></tr>' % (
                         c['range'], c['n'], c['pred'], c['actual']))

    # 持有期
    hrows = []
    for h in val['hold']:
        hrows.append('<tr><td>%d 日</td><td class="num">%.4f</td><td class="num">%.3f</td>'
                     '<td class="num %s">%s</td><td class="num %s">%s</td>'
                     '<td class="num %s">%s</td></tr>' % (
                         h['hold'], h['auc'], h['base_win'],
                         'neg' if h['base_ret'] < 0 else 'pos', pct(h['base_ret']),
                         'pos' if h['top_ret'] > 0 else 'neg', pct(h['top_ret']),
                         'neg' if h['bot_ret'] < 0 else 'pos', pct(h['bot_ret'])))

    # 成本
    corows = []
    for c in val['cost']:
        corows.append('<tr><td class="num">%.2f%%</td><td class="num">%s</td>'
                      '<td class="num %s">%s</td><td class="num">[%.2f, %.2f]</td>'
                      '<td class="num">%.3f</td></tr>' % (
                          c['cost'], pct(c['gross']),
                          'pos' if c['net'] > 0 else 'neg', pct(c['net']),
                          c['ci'][0], c['ci'][1], c['win']))

    # 稳健性
    robrows = []
    for x in val['robustness']:
        robrows.append('<tr><td>%s</td><td class="num">%d</td><td class="num">%.4f</td>'
                       '<td class="num">%.3f</td><td class="num %s">%s</td></tr>' % (
                           x['kind'], x['n'], x.get('auc', 0), x['win'],
                           'pos' if x['ret'] > 0 else 'neg', pct(x['ret'])))

    # 消融
    abrows = []
    for a in val['ablation']:
        abrows.append('<tr><td>%s</td><td class="num">%d</td><td class="num">%.4f</td>'
                      '<td class="num">%s</td><td class="num %s">%s</td></tr>' % (
                          a['name'], a['n'], a['auc'], pct(a['base_ret']),
                          'pos' if a['top_ret'] > 0 else 'neg', pct(a['top_ret'])))

    # 当前评分
    top = rows[:30]
    srows = []
    for r in top:
        prob = float(r['上涨概率']) if r['上涨概率'] else 0
        cls = 'p-hi' if prob >= 0.46 else ('p-mid' if prob >= 0.44 else 'p-lo')
        srows.append('<tr><td class="mono">%s</td><td><b>%s</b></td><td>%s</td>'
                     '<td class="num %s">%.3f</td><td class="num">%s</td>'
                     '<td class="num">%s</td><td class="num">%s</td><td class="num">%s</td>'
                     '<td>%s</td></tr>' % (
                         r['代码'], r['名称'], r['连板'], cls, prob, r['历史分位'],
                         r['偏离MA20'], r['位置20日'], r['前期20日涨幅'],
                         (r['题材'] or '')[:26]))

    sig = val['significance']
    rep = {
        'SAMPLE': '93,150', 'FEATN': str(len(r2['features'])),
        'BEST': r2['best_model'],
        'AUC': '%.4f' % best['auc'], 'BASEWIN': '%.4f' % best['base_win'],
        'MROWS': ''.join(mrows), 'BROWS': ''.join(brows),
        'FIROWS': ''.join(firows), 'SFROWS': ''.join(sfrows),
        'YROWS': ''.join(yrows), 'CROWS': ''.join(crows),
        'HROWS': ''.join(hrows), 'COROWS': ''.join(corows),
        'ROBROWS': ''.join(robrows), 'ABROWS': ''.join(abrows),
        'SROWS': ''.join(srows),
        'TOP_RET': pct(best['top_decile']['ret']), 'TOP_WIN': '%.3f' % best['top_decile']['win'],
        'BOT_RET': pct(best['bottom_decile']['ret']),
        'BASE_RET': pct(best['base_ret'] if 'base_ret' in best else r2['base_test']['ret']),
        'EXCESS': pct(sig['diff']), 'T_VAL': '%.1f' % sig['t'],
        'CI_LO': '%.2f' % sig['ci'][0], 'CI_HI': '%.2f' % sig['ci'][1],
        'NET_016': pct([c for c in val['cost'] if c['cost'] == 0.16][0]['net']),
        'NET_026': pct([c for c in val['cost'] if c['cost'] == 0.26][0]['net']),
        'SCOREN': str(len(rows)),
    }
    html = open(TPL, encoding='utf-8').read()
    for k, v in rep.items():
        html = html.replace('{{' + k + '}}', v)
    open(HTML_OUT, 'w', encoding='utf-8').write(html)
    print('written', HTML_OUT)


if __name__ == '__main__':
    main()
