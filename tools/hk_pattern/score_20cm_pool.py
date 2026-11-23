# -*- coding: utf-8 -*-
"""用 20cm 专用模型给涨停池中的创业板/科创板股票打分。

特征全部用新浪日线（与训练面板同源），D0 = 涨停日，基准环境因子取 D-1。
输出: /Users/whyszsy/hikyuu/limitup_20cm_score_20261123.csv
      /Users/whyszsy/hikyuu/tools/hk_pattern/_20cm_score.json
"""
import csv
import json
import os
import pickle
import numpy as np
import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
CACHE = '/tmp/hk_20cm_kline.json'
PANEL = os.path.join(BASE, '_20cm_panel_v2.csv')
SENTI = os.path.join(BASE, '_20cm_sentiment.json')
PKL = os.path.join(BASE, '_20cm_model.pkl')
POOL = '/tmp/pool_20261123.json'
CSV_OUT = '/Users/whyszsy/hikyuu/limitup_20cm_score_20261123.csv'
JSON_OUT = os.path.join(BASE, '_20cm_score.json')
D0 = '2026-11-23'
D1 = '2026-11-20'

FEATURES = [
    'chg', 'amp', 'one_word', 'opened', 'up_shadow', 'cpos',
    'vr5', 'vr10', 'vr20', 'turnover_proxy',
    'dev20', 'dev60', 'dev20_d1', 'pos20', 'pos20_d1', 'pos60',
    'pre3', 'pre5', 'pre10', 'pre20', 'pre60',
    'ma_bull', 'ma20_slope', 'above_ma5', 'above_ma20', 'vol20',
    'rel5', 'rel20',
    'mkt_ret', 'mkt_dev20', 'mkt_mom5', 'mkt_mom20',
    'mkt_zt_count', 'mkt_zt_height', 'mkt_seal_rate',
    'mkt_prev_zt_ret', 'money_effect',
    'list_years',
]


def sym_of(code):
    if code.startswith(('30', '00')):
        return 'sz' + code
    return 'sh' + code


def build_features(kl, senti):
    """kl 为新浪日线列表（已按日期升序），返回 D0 特征与基本信息。"""
    dt = [x['date'] for x in kl]
    idx = {d: i for i, d in enumerate(dt)}
    if D0 not in idx or D1 not in idx:
        return None
    i = idx[D0]
    d1 = idx[D1]
    o = [x['open'] for x in kl]
    cl = [x['close'] for x in kl]
    h = [x['high'] for x in kl]
    lo = [x['low'] for x in kl]
    v = [x['vol'] for x in kl]
    pc = [cl[0]] + cl[:-1]
    lim = round(pc[i] * 1.2 + 1e-9, 2)
    s = senti.get(D1, {})
    v5 = sum(v[i - 4:i + 1]) / 5
    v10 = sum(v[i - 9:i + 1]) / 10
    v20 = sum(v[i - 19:i + 1]) / 20
    ma5 = sum(cl[i - 4:i + 1]) / 5
    ma10 = sum(cl[i - 9:i + 1]) / 10
    ma20 = sum(cl[i - 19:i + 1]) / 20
    ma60 = sum(cl[i - 59:i + 1]) / 60
    ma20_d1 = sum(cl[d1 - 19:d1 + 1]) / 20
    hi20 = max(h[i - 19:i + 1])
    lo20 = min(lo[i - 19:i + 1])
    hi60 = max(h[i - 59:i + 1])
    lo60 = min(lo[i - 59:i + 1])
    hi20_d1 = max(h[d1 - 19:d1 + 1])
    lo20_d1 = min(lo[d1 - 19:d1 + 1])
    ret_ser = [0.0] + [(cl[k] / cl[k - 1] - 1) for k in range(1, len(cl))]
    stock5 = sum(ret_ser[i - 4:i + 1]) / 5 * 100
    stock20 = sum(ret_ser[i - 19:i + 1]) / 20 * 100
    feat = {
        'chg': round((cl[i] / pc[i] - 1) * 100, 3),
        'amp': round((h[i] - lo[i]) / pc[i] * 100, 2),
        'one_word': int(o[i] >= lim - 0.005 and lo[i] >= lim - 0.005),
        'opened': int(lo[i] < lim - 0.005),
        'up_shadow': round((h[i] - cl[i]) / pc[i] * 100, 2),
        'cpos': round((cl[i] - lo[i]) / (h[i] - lo[i]) * 100, 1) if h[i] > lo[i] else 100.0,
        'vr5': round(v[i] / v5, 2) if v5 else 0,
        'vr10': round(v[i] / v10, 2) if v10 else 0,
        'vr20': round(v[i] / v20, 2) if v20 else 0,
        'turnover_proxy': round(v[i] / v20 * 100, 2) if v20 else 0,
        'dev20': round((cl[i] / ma20 - 1) * 100, 2),
        'dev60': round((cl[i] / ma60 - 1) * 100, 2),
        'dev20_d1': round((cl[d1] / ma20_d1 - 1) * 100, 2),
        'pos20': round((cl[i] - lo20) / (hi20 - lo20) * 100, 1) if hi20 > lo20 else 50.0,
        'pos20_d1': round((cl[d1] - lo20_d1) / (hi20_d1 - lo20_d1) * 100, 1) if hi20_d1 > lo20_d1 else 50.0,
        'pos60': round((cl[i] - lo60) / (hi60 - lo60) * 100, 1) if hi60 > lo60 else 50.0,
        'pre3': round((cl[i] / cl[i - 3] - 1) * 100, 2),
        'pre5': round((cl[i] / cl[i - 5] - 1) * 100, 2),
        'pre10': round((cl[i] / cl[i - 10] - 1) * 100, 2),
        'pre20': round((cl[i] / cl[i - 20] - 1) * 100, 2),
        'pre60': round((cl[i] / cl[i - 60] - 1) * 100, 2),
        'ma_bull': round((ma5 - ma10) / ma10 * 100, 3),
        'ma20_slope': round((ma20 - sum(cl[i - 40:i - 20]) / 20) / ma20 * 100, 3),
        'above_ma5': int(cl[i] > ma5), 'above_ma20': int(cl[i] > ma20),
        'vol20': round(float((sum((cl[k] - cl[k - 1]) ** 2 for k in range(i - 19, i + 1)) / 20) ** 0.5)
                       / cl[i] * 100, 3),
        'rel5': round(stock5 - s.get('mkt_mom5', 0.0), 3),
        'rel20': round(stock20 - s.get('mkt_mom20', 0.0), 3),
        'mkt_ret': s.get('mkt_ret', 0.0),
        'mkt_dev20': s.get('mkt_dev20', 0.0),
        'mkt_mom5': s.get('mkt_mom5', 0.0),
        'mkt_mom20': s.get('mkt_mom20', 0.0),
        'mkt_zt_count': s.get('zt_count', 0),
        'mkt_zt_height': s.get('zt_height', 0),
        'mkt_seal_rate': s.get('seal_rate', 0.0),
        'mkt_prev_zt_ret': s.get('prev_zt_ret', 0.0),
        'money_effect': s.get('money_effect', 0.0),
        'list_years': round(int(D0[:4]) - int(dt[0][:4]), 2),
    }
    return dict(feat=feat, close=cl[i], open=o[i], high=h[i], low=lo[i],
                prev_c=pc[i], limit=lim, vol=v[i],
                d1_close=cl[d1], d1_ma20=ma20_d1, d1_dev20=feat['dev20_d1'])


def main():
    cache = json.load(open(CACHE, encoding='utf-8'))
    senti = json.load(open(SENTI, encoding='utf-8'))
    panel = pd.read_csv(PANEL, encoding='utf-8-sig')
    panel['date'] = pd.to_datetime(panel['date'])
    panel = panel.replace([np.inf, -np.inf], np.nan)
    panel = panel.dropna(subset=['ret3'] + FEATURES)
    panel['y'] = (panel['ret3'] > 0).astype(int)

    with open(PKL, 'rb') as f:
        mdl = pickle.load(f)
    model = mdl['model']
    p_all = model.predict_proba(panel[FEATURES].values)[:, 1]

    pool = json.load(open(POOL, encoding='utf-8'))
    c20 = [x for x in pool if x['code'].startswith(('30', '68'))]
    print('20cm 涨停 %d 只' % len(c20))

    rows = []
    for p in c20:
        code = p['code']
        sym = sym_of(code)
        kl = cache.get(sym)
        if not kl:
            print('  缺K线', sym)
            continue
        r = build_features(kl, senti)
        if not r:
            print('  缺日期', sym)
            continue
        f = r['feat']
        X = np.array([[float(f[k]) for k in FEATURES]])
        prob = float(model.predict_proba(X)[0, 1])
        pctl = float((p_all < prob).mean() * 100)
        # 同型样本（概率最接近的 5%）
        sub = {}
        for H in (1, 2, 3, 5, 10):
            ss = panel.dropna(subset=['ret%d' % H])
            pp = model.predict_proba(ss[FEATURES].values)[:, 1]
            o = np.argsort(np.abs(pp - prob))
            nn = o[:int(len(pp) * 0.05)]
            rr = ss['ret%d' % H].values[nn]
            sub['h%d' % H] = dict(win=round(float((rr > 0).mean()), 4),
                                  ret=round(float(rr.mean()), 3),
                                  med=round(float(np.median(rr)), 3))
        rows.append(dict(
            代码=code, 名称=p.get('name'), 板块='科创板' if code.startswith('68') else '创业板',
            连板=p.get('high_days') or '首板', 板型=p.get('limit_up_type'),
            收盘=round(r['close'], 2), 涨停价=r['limit'],
            偏离MA20=f['dev20'], D1偏离MA20=f['dev20_d1'],
            位置20日=f['pos20'], D1位置20日=f['pos20_d1'],
            量比5日=f['vr5'], 前期5日=f['pre5'], 前期20日=f['pre20'],
            上涨概率=round(prob, 4), 历史分位=round(pctl, 1),
            同型1日胜率=sub['h1']['win'], 同型1日=sub['h1']['ret'],
            同型3日胜率=sub['h3']['win'], 同型3日=sub['h3']['ret'],
            同型5日胜率=sub['h5']['win'], 同型5日=sub['h5']['ret'],
            同型10日胜率=sub['h10']['win'], 同型10日=sub['h10']['ret'],
            题材=p.get('reason_type') or ''))
    rows.sort(key=lambda x: -x['上涨概率'])
    with open(CSV_OUT, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        for r in rows:
            w.writerow(r)
    json.dump(rows, open(JSON_OUT, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('written', CSV_OUT, JSON_OUT)
    print('\n%-8s %-8s %-6s %-8s %-8s %-8s %-8s' % ('代码', '名称', '概率', '分位', '偏离MA20', 'D1位置', '同型5日'))
    for r in rows:
        print('%-8s %-8s %-6s %-8s %-8s %-8s %-8s' % (
            r['代码'], r['名称'], r['上涨概率'], r['历史分位'], r['偏离MA20'],
            r['D1位置20日'], r['同型5日']))


if __name__ == '__main__':
    main()
