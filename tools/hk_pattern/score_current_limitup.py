# -*- coding: utf-8 -*-
"""用训练好的模型给「当前涨停池」打分。

流程：
  1. 用全历史（2016-2026）重训模型（部署用全样本）
  2. 为当前涨停池的每只股票计算 D0 特征（基准日 = 前一交易日收盘）
  3. 输出上涨概率、期望收益、分位评分

输出: /Users/whyszsy/hikyuu/limitup_model_score_20261123.csv
"""
import csv
import json
import os
import time
import requests
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier

PANEL = '/Users/whyszsy/hikyuu/tools/hk_pattern/_zt_features_v2.csv'
MODEL_OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_model_final.pkl'
SCORE_OUT = '/Users/whyszsy/hikyuu/limitup_model_score_20261123.csv'
HOLD = 3

H = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://data.10jqka.com.cn/datacenterph/limitup/limtupInfo.html'}
HT = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}
HS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}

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


def pool(date):
    u = ('https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool?page=1&limit=200'
         '&field=199112,10,9001,330329,330325,9002,133971,133970,1968584,3475914'
         '&filter=HS,GEM2STAR&order_field=330329&order_type=0&date=%s' % date)
    for i in range(8):
        try:
            d = requests.get(u, timeout=15, headers=H).json()
            info = (d.get('data') or {}).get('info') or []
            if info:
                return info
        except Exception:
            pass
        time.sleep(3 + i * 2)
    return []


def sina_kline(code, n=90):
    sym = ('sh' if code.startswith(('60', '68')) else 'sz') + code
    u = ('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.'
         'getKLineData?symbol=%s&scale=240&ma=no&datalen=%d' % (sym, n))
    for i in range(5):
        try:
            d = requests.get(u, timeout=12, headers=HS).json()
            return [dict(date=x['day'], open=float(x['open']), close=float(x['close']),
                         high=float(x['high']), low=float(x['low']),
                         vol=float(x['volume']) / 100.0) for x in d]
        except Exception:
            time.sleep(1.2 + i)
    return []


def main():
    # ---------- 1. 全历史重训 ----------
    df = pd.read_csv(PANEL, encoding='utf-8-sig')
    df['date'] = pd.to_datetime(df['date'])
    df['ret'] = df['ret%d' % HOLD]
    df = df.replace([np.inf, -np.inf], np.nan)
    df = df.dropna(subset=['ret'] + FEATURES)
    df['y'] = (df['ret'] > 0).astype(int)
    print('训练样本 %d，正例率 %.4f' % (len(df), df['y'].mean()))
    model = RandomForestClassifier(n_estimators=600, max_depth=8, min_samples_leaf=100,
                                   max_features='sqrt', random_state=42, n_jobs=-1)
    model.fit(df[FEATURES].values, df['y'].values)
    import pickle
    with open(MODEL_OUT, 'wb') as f:
        pickle.dump({'model': model, 'features': FEATURES, 'hold': HOLD}, f)
    print('模型已保存', MODEL_OUT)

    # ---------- 2. 当前涨停池 ----------
    DATES = [('20261123', '2026-11-20'), ('20261120', '2026-11-19')]
    # 市场情绪逐日表（覆盖全部交易日，含最新）
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           '_mkt_sentiment.json'), encoding='utf-8') as f:
        senti = json.load(f)

    def sv(date, key, default=0.0):
        return senti.get(date, {}).get(key, default)

    out_rows = []
    for date, prev_date in DATES:
        info = pool(date)
        print('\n%s 涨停池 %d 只' % (date, len(info)))
        for p in info:
            code = p['code']
            kl = sina_kline(code)
            if not kl:
                continue
            idx = {x['date']: i for i, x in enumerate(kl)}
            if prev_date not in idx:
                continue
            i = idx[prev_date]
            c = [x['close'] for x in kl]
            o = [x['open'] for x in kl]
            h = [x['high'] for x in kl]
            lo = [x['low'] for x in kl]
            v = [x['vol'] for x in kl]
            if i < 65:
                continue

            def ma(kk):
                return float(np.mean(c[i - kk + 1:i + 1]))
            ma5, ma10, ma20, ma60 = ma(5), ma(10), ma(20), ma(60)
            hi20 = max(h[i - 19:i + 1])
            lo20 = min(lo[i - 19:i + 1])
            hi60 = max(h[i - 59:i + 1])
            lo60 = min(lo[i - 59:i + 1])
            v5 = float(np.mean(v[i - 4:i + 1]))
            v10 = float(np.mean(v[i - 9:i + 1]))
            v20 = float(np.mean(v[i - 19:i + 1]))
            prev_c = c[i - 1]
            lp = 20.0 if code.startswith(('30', '68')) else 10.0
            limit = round(prev_c * (1 + lp / 100) + 1e-9, 2)
            ma20_d1 = float(np.mean(c[i - 20:i]))
            dev20_d1 = (c[i - 1] / ma20_d1 - 1) * 100
            hi20_d1 = max(h[i - 20:i])
            lo20_d1 = min(lo[i - 20:i])
            pos20_d1 = (c[i - 1] - lo20_d1) / (hi20_d1 - lo20_d1) * 100 if hi20_d1 > lo20_d1 else 50.0
            ret_ser = [0.0] + [(c[k] / c[k - 1] - 1) for k in range(1, len(c))]
            stock5 = float(np.mean(ret_ser[i - 4:i + 1])) * 100
            stock20 = float(np.mean(ret_ser[i - 19:i + 1])) * 100
            m5 = sv(prev_date, 'mkt_mom5')
            m20 = sv(prev_date, 'mkt_mom20')
            # 连板数（用 D-1 之前的历史涨停判定）
            zt10 = 0
            for x in range(max(1, i - 9), i + 1):
                lim_x = round(c[x - 1] * (1 + lp / 100) + 1e-9, 2)
                if c[x] >= lim_x - 0.005:
                    zt10 += 1
            zt20 = 0
            for x in range(max(1, i - 19), i + 1):
                lim_x = round(c[x - 1] * (1 + lp / 100) + 1e-9, 2)
                if c[x] >= lim_x - 0.005:
                    zt20 += 1
            row = {
                'date': prev_date, 'chg': (c[i] / prev_c - 1) * 100,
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
                'mkt_ret': sv(prev_date, 'mkt_ret'),
                'mkt_dev20': sv(prev_date, 'mkt_dev20'),
                'mkt_mom5': m5, 'mkt_mom20': m20,
                'rel5': stock5 - m5, 'rel20': stock20 - m20,
                'mkt_zt_count': float(sv(prev_date, 'zt_count')),
                'mkt_zt_height': float(sv(prev_date, 'zt_height')),
                'mkt_seal_rate': sv(prev_date, 'seal_rate'),
                'mkt_prev_zt_ret': sv(prev_date, 'prev_zt_ret'),
                'money_effect': sv(prev_date, 'money_effect'),
                'amt_log': float(np.log10(v[i] * c[i] + 1)),
                'list_years': 2026 - 2026,
            }
            try:
                X = np.array([[float(row[f]) for f in FEATURES]])
                prob = float(model.predict_proba(X)[0, 1])
            except Exception as e:
                prob = None
                print('  预测失败', code, e)
            out_rows.append(dict(
                信号日=prev_date, 代码=code, 名称=p.get('name'), 连板=p.get('high_days') or '首板',
                板型=p.get('limit_up_type'), 题材=p.get('reason_type'),
                上涨概率=round(prob, 4) if prob is not None else '',
                偏离MA20=round(row['dev20'], 2), 位置20日=round(row['pos20'], 1),
                前期20日涨幅=round(row['pre20'], 2),
                量比20日=round(row['vr20'], 2),
                市场涨停家数=row['mkt_zt_count'],
                赚钱效应=round(row['money_effect'], 3),
                涨停日收盘=round(c[i], 2),
            ))
            time.sleep(0.15)

    # ---------- 3. 分位评分（用训练集概率分布做分位） ----------
    p_all = model.predict_proba(df[FEATURES].values)[:, 1]
    qs = np.percentile(p_all, [10, 20, 30, 40, 50, 60, 70, 80, 90])
    for r in out_rows:
        if r['上涨概率'] == '':
            continue
        r['历史分位'] = int((p_all < r['上涨概率']).mean() * 100)
    out_rows.sort(key=lambda x: -(x['上涨概率'] if x['上涨概率'] != '' else 0))
    with open(SCORE_OUT, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=list(out_rows[0].keys()))
        w.writeheader()
        for r in out_rows:
            w.writerow(r)
    print('\nwritten', SCORE_OUT, len(out_rows))
    print('\n%-8s %-8s %-6s %-8s %-8s %-6s' % ('代码', '名称', '概率', '分位', '偏离MA20', '位置20'))
    for r in out_rows[:25]:
        print('%-8s %-8s %-6s %-8s %-8s %-6s' % (
            r['代码'], r['名称'], r['上涨概率'], r['历史分位'], r['偏离MA20'], r['位置20日']))


if __name__ == '__main__':
    main()
