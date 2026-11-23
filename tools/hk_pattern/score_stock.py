# -*- coding: utf-8 -*-
"""通用「涨停个股」特征计算 + 模型打分脚本。

用法：
    /tmp/hkvenv/bin/python tools/hk_pattern/score_stock.py 301318
"""
import json
import os
import pickle
import sys
import numpy as np
import pandas as pd
import requests

BASE = os.path.dirname(os.path.abspath(__file__))
HS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
HT = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}

FEATURES = [
    'chg', 'amp', 'seal', 'one_word', 'opened', 'up_shadow', 'cpos', 'zt10', 'zt20',
    'vr5', 'vr10', 'vr20', 'turnover_proxy',
    'dev20', 'dev60', 'dev20_d1', 'pos20', 'pos20_d1', 'pos60',
    'pre5', 'pre10', 'pre20', 'pre60',
    'ma_bull', 'ma20_slope', 'above_ma5', 'above_ma20', 'vol20',
    'mkt_ret', 'mkt_dev20', 'mkt_mom5', 'mkt_mom20',
    'rel5', 'rel20',
    'mkt_zt_count', 'mkt_zt_height', 'mkt_seal_rate',
    'mkt_prev_zt_ret', 'money_effect',
    'amt_log', 'list_years',
]


def pfx(code):
    return 'sh' if code.startswith(('60', '68')) else 'sz'


def limit_pct(code):
    return 20.0 if code.startswith(('30', '68')) else 10.0


def get_kline(code, n=200):
    sym = pfx(code) + code
    u = ('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.'
         'getKLineData?symbol=%s&scale=240&ma=no&datalen=%d' % (sym, n))
    for i in range(5):
        try:
            d = requests.get(u, timeout=15, headers=HS).json()
            return [dict(date=x['day'], open=float(x['open']), close=float(x['close']),
                         high=float(x['high']), low=float(x['low']),
                         vol=float(x['volume']) / 100.0) for x in d]
        except Exception:
            import time
            time.sleep(1.2 + i)
    return []


def get_realtime(code):
    t = requests.get('https://qt.gtimg.cn/q=' + pfx(code) + code, timeout=10, headers=HT).text
    p = t.split('"')[1].split('~')
    return dict(name=p[1], price=float(p[3]), prev_c=float(p[4]), open=float(p[5]),
                vol=int(p[6]), time=p[30], chg=float(p[32]), high=float(p[33]), low=float(p[34]),
                amount_wan=float(p[37]), turnover=float(p[38]),
                liangbi=float(p[49]) if len(p) > 49 and p[49] else None,
                float_mv=float(p[44]) if len(p) > 44 and p[44] else None)


def get_minutes(code):
    sym = pfx(code) + code
    u = 'https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=%s' % sym
    for i in range(4):
        try:
            d = requests.get(u, timeout=12, headers=HT).json()['data'][sym]['data']
            out = []
            for line in d['data']:
                q = line.split()
                out.append((q[0], float(q[1]), int(q[2]), float(q[3])))
            return out, d.get('date')
        except Exception:
            import time
            time.sleep(1.0 + i)
    return [], None


def main():
    code = sys.argv[1]
    out_path = sys.argv[2] if len(sys.argv) > 2 else os.path.join(BASE, '_score_%s.json' % code)

    rows = get_kline(code)
    rt = get_realtime(code)
    print('== %s %s ==' % (code, rt['name']))
    idx = {r['date']: i for i, r in enumerate(rows)}
    i = idx['2026-11-23']
    c = [r['close'] for r in rows]
    o = [r['open'] for r in rows]
    h = [r['high'] for r in rows]
    lo = [r['low'] for r in rows]
    v = [r['vol'] for r in rows]

    def ma(k, off=0):
        j = i + off
        return float(np.mean(c[j - k + 1:j + 1]))

    ma5, ma10, ma20, ma60 = ma(5), ma(10), ma(20), ma(60)
    hi20 = max(h[i - 19:i + 1])
    lo20 = min(lo[i - 19:i + 1])
    hi60 = max(h[i - 59:i + 1])
    lo60 = min(lo[i - 59:i + 1])
    v5 = float(np.mean(v[i - 4:i + 1]))
    v10 = float(np.mean(v[i - 9:i + 1]))
    v20 = float(np.mean(v[i - 19:i + 1]))
    prev_c = c[i - 1]
    lp = limit_pct(code)
    limit = round(prev_c * (1 + lp / 100) + 1e-9, 2)
    ma20_d1 = float(np.mean(c[i - 20:i]))
    dev20_d1 = (c[i - 1] / ma20_d1 - 1) * 100
    hi20_d1 = max(h[i - 20:i])
    lo20_d1 = min(lo[i - 20:i])
    pos20_d1 = (c[i - 1] - lo20_d1) / (hi20_d1 - lo20_d1) * 100 if hi20_d1 > lo20_d1 else 50.0
    ret_ser = [0.0] + [(c[k] / c[k - 1] - 1) for k in range(1, len(c))]
    zt10 = sum(1 for x in range(max(1, i - 9), i + 1)
               if c[x] >= round(c[x - 1] * (1 + lp / 100) + 1e-9, 2) - 0.005)
    zt20 = sum(1 for x in range(max(1, i - 19), i + 1)
               if c[x] >= round(c[x - 1] * (1 + lp / 100) + 1e-9, 2) - 0.005)

    with open(os.path.join(BASE, '_mkt_sentiment.json'), encoding='utf-8') as f:
        senti = json.load(f)

    def sv(date, key, default=0.0):
        return senti.get(date, {}).get(key, default)

    d1 = '2026-11-20'
    m5 = sv(d1, 'mkt_mom5')
    m20 = sv(d1, 'mkt_mom20')
    stock5 = float(np.mean(ret_ser[i - 4:i + 1])) * 100
    stock20 = float(np.mean(ret_ser[i - 19:i + 1])) * 100

    feat = {
        'chg': (c[i] / prev_c - 1) * 100,
        'amp': (h[i] - lo[i]) / prev_c * 100,
        'seal': int(c[i] >= limit - 0.005),
        'one_word': int(o[i] >= limit - 0.005 and lo[i] >= limit - 0.005),
        'opened': int(lo[i] < limit - 0.005),
        'up_shadow': (h[i] - c[i]) / prev_c * 100,
        'cpos': (c[i] - lo[i]) / (h[i] - lo[i]) * 100 if h[i] > lo[i] else 100.0,
        'zt10': zt10, 'zt20': zt20,
        'vr5': v[i] / v5 if v5 else 0, 'vr10': v[i] / v10 if v10 else 0,
        'vr20': v[i] / v20 if v20 else 0,
        'turnover_proxy': v[i] / v20 * 100 if v20 else 0,
        'dev20': (c[i] / ma20 - 1) * 100, 'dev60': (c[i] / ma60 - 1) * 100,
        'dev20_d1': dev20_d1,
        'pos20': (c[i] - lo20) / (hi20 - lo20) * 100 if hi20 > lo20 else 50.0,
        'pos20_d1': pos20_d1,
        'pos60': (c[i] - lo60) / (hi60 - lo60) * 100 if hi60 > lo60 else 50.0,
        'pre5': (c[i] / c[i - 5] - 1) * 100, 'pre10': (c[i] / c[i - 10] - 1) * 100,
        'pre20': (c[i] / c[i - 20] - 1) * 100, 'pre60': (c[i] / c[i - 60] - 1) * 100,
        'ma_bull': (ma5 - ma10) / ma10 * 100,
        'ma20_slope': (ma20 - float(np.mean(c[i - 40:i - 20]))) / ma20 * 100,
        'above_ma5': int(c[i] > ma5), 'above_ma20': int(c[i] > ma20),
        'vol20': float(np.std(np.diff(np.log(c[i - 20:i + 1]))) * 10000),
        'mkt_ret': sv(d1, 'mkt_ret'), 'mkt_dev20': sv(d1, 'mkt_dev20'),
        'mkt_mom5': m5, 'mkt_mom20': m20,
        'rel5': stock5 - m5, 'rel20': stock20 - m20,
        'mkt_zt_count': float(sv(d1, 'zt_count')), 'mkt_zt_height': float(sv(d1, 'zt_height')),
        'mkt_seal_rate': sv(d1, 'seal_rate'),
        'mkt_prev_zt_ret': sv(d1, 'prev_zt_ret'), 'money_effect': sv(d1, 'money_effect'),
        'amt_log': float(np.log10(v[i] * c[i] + 1)),
        'list_years': 2026 - int(rows[i]['date'][:4]) if False else
        2026 - (2022 if code == '301318' else 2015),
    }
    # 上市年数修正
    feat['list_years'] = 2026 - 2022 if code == '301318' else 4

    print('== 特征 ==')
    for k in FEATURES:
        print('  %-16s %s' % (k, round(feat[k], 4) if isinstance(feat[k], float) else feat[k]))

    with open(os.path.join(BASE, '_model_final.pkl'), 'rb') as f:
        mdl = pickle.load(f)
    model = mdl['model']
    panel = pd.read_csv(os.path.join(BASE, '_zt_features_v2.csv'), encoding='utf-8-sig')
    panel['date'] = pd.to_datetime(panel['date'])
    panel = panel.replace([np.inf, -np.inf], np.nan)
    panel = panel.dropna(subset=['ret3'] + FEATURES)
    panel['y'] = (panel['ret3'] > 0).astype(int)
    p_all = model.predict_proba(panel[FEATURES].values)[:, 1]
    X = np.array([[float(feat[f]) for f in FEATURES]])
    prob = float(model.predict_proba(X)[0, 1])
    pctl = float((p_all < prob).mean() * 100)

    print('\n== 模型输出 ==')
    print('  上涨概率 %.4f，历史分位 %.0f%%' % (prob, pctl))
    for H in (1, 2, 3, 5, 10):
        sub = panel.dropna(subset=['ret%d' % H])
        pp = model.predict_proba(sub[FEATURES].values)[:, 1]
        o = np.argsort(np.abs(pp - prob))
        nn = o[:int(len(pp) * 0.05)]
        r = sub['ret%d' % H].values[nn]
        print('  持%2d日 同型(n=%d): 胜率 %.3f 收益均值 %+.2f%% 中位 %+.2f%%' % (
            H, len(nn), (r > 0).mean(), r.mean(), np.median(r)))

    # 分时
    mins, mdate = get_minutes(code)
    print('\n== 今日分时（%s）==' % mdate)
    if mins:
        print('  首 %.2f 最高 %.2f 最低 %.2f 末 %.2f VWAP %.3f' % (
            mins[0][1], max(m[1] for m in mins), min(m[1] for m in mins), mins[-1][1],
            mins[-1][3] / (mins[-1][2] * 100)))
        lim_min = [m for m in mins if m[1] >= limit - 1e-9]
        print('  触及涨停(%s)分钟数 %d，首触 %s 末触 %s' % (
            limit, len(lim_min), lim_min[0][0] if lim_min else '-',
            lim_min[-1][0] if lim_min else '-'))
        for kx in range(0, len(mins), 30):
            m = mins[kx]
            print('   %s 价%.2f 涨幅%+.2f%% 累计量%.0f万手' % (
                m[0], m[1], (m[1] / prev_c - 1) * 100, m[2] / 1e4))

    out = dict(code=code, name=rt['name'], realtime=rt,
               features={k: (round(v, 4) if isinstance(v, float) else v) for k, v in feat.items()},
               prob=round(prob, 4), percentile=round(pctl, 1),
               d0=dict(date='2026-11-23', open=rows[i]['open'], close=rows[i]['close'],
                       high=rows[i]['high'], low=rows[i]['low'],
                       prev_c=prev_c, limit=limit, vol=rows[i]['vol']),
               pre3=round((c[i] / c[i - 3] - 1) * 100, 2),
               pre7=round((c[i] / c[i - 7] - 1) * 100, 2),
               mkt_20261120=senti.get(d1), mkt_20261123=senti.get('2026-11-23'),
               recent=[dict(date=rows[k]['date'], close=rows[k]['close'],
                            chg=round((rows[k]['close'] / rows[k - 1]['close'] - 1) * 100, 2),
                            vol=rows[k]['vol']) for k in range(i - 9, i + 1)])
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('\nwritten', out_path)


if __name__ == '__main__':
    main()
