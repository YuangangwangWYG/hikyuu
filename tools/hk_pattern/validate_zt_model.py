# -*- coding: utf-8 -*-
"""模型严格检验：
  1. 交易成本敏感性（手续费 0.03% 双边 + 滑点 0.1%~0.3%）
  2. 不同持有期（1/2/3/5/10 日）下的模型表现
  3. 统计显著性：Top 分位收益 vs 基准的 t 检验与自助法置信区间
  4. 稳健性：不同阈值、剔除极端年份、仅主板/仅创业板
  5. 特征消融：去掉市场情绪因子后模型还剩多少（验证因子是否真有用）
"""
import json
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import KFold

PANEL = '/Users/whyszsy/hikyuu/tools/hk_pattern/_zt_features_v2.csv'
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_model_validation.json'
TRAIN_END = '2021-12-31'
TEST_START = '2022-01-01'

BASE_FEATURES = [
    'chg', 'amp', 'seal', 'one_word', 'opened', 'up_shadow', 'cpos', 'zt10', 'zt20',
    'vr5', 'vr10', 'vr20', 'turnover_proxy',
    'dev20', 'dev60', 'dev20_d1', 'pos20', 'pos20_d1', 'pos60',
    'pre5', 'pre10', 'pre20', 'pre60',
    'ma_bull', 'ma20_slope', 'above_ma5', 'above_ma20', 'vol20',
    'mkt_ret', 'mkt_dev20', 'mkt_mom5', 'mkt_mom20',
]
SENTIMENT = ['rel5', 'rel20', 'mkt_zt_count', 'mkt_zt_height', 'mkt_seal_rate',
             'mkt_prev_zt_ret', 'money_effect', 'amt_log', 'list_years']
FEATURES = BASE_FEATURES + SENTIMENT


def load():
    df = pd.read_csv(PANEL, encoding='utf-8-sig')
    df['date'] = pd.to_datetime(df['date'])
    df = df.replace([np.inf, -np.inf], np.nan)
    return df


def mk_model():
    return RandomForestClassifier(n_estimators=400, max_depth=8, min_samples_leaf=100,
                                  max_features='sqrt', random_state=42, n_jobs=-1)


def fit_eval(df, hold, feats, train_end=TRAIN_END, test_start=TEST_START):
    d = df.copy()
    d['ret'] = d['ret%d' % hold]
    d = d.dropna(subset=['ret'] + feats)
    d['y'] = (d['ret'] > 0).astype(int)
    tr = d[d['date'] <= train_end]
    te = d[d['date'] >= test_start]
    if len(tr) < 5000 or len(te) < 500:
        return None
    m = mk_model()
    m.fit(tr[feats].values, tr['y'].values)
    p = m.predict_proba(te[feats].values)[:, 1]
    y = te['y'].values
    ret = te['ret'].values
    o = np.argsort(p)
    k = max(1, len(p) // 10)
    return dict(
        hold=hold, n=len(te), auc=round(float(roc_auc_score(y, p)), 4),
        base_win=round(float(y.mean()), 4), base_ret=round(float(ret.mean()), 3),
        top_win=round(float(y[o[-k:]].mean()), 4), top_ret=round(float(ret[o[-k:]].mean()), 3),
        bot_win=round(float(y[o[:k]].mean()), 4), bot_ret=round(float(ret[o[:k]].mean()), 3),
        top_ret_arr=ret[o[-k:]], p=p, y=y, ret=ret)


def boot_ci(arr, n=2000, seed=42):
    rng = np.random.default_rng(seed)
    a = np.asarray(arr, dtype=float)
    means = np.array([rng.choice(a, size=len(a), replace=True).mean() for _ in range(n)])
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def main():
    df = load()
    results = {}

    # ---------- 1. 不同持有期 ----------
    print('== 1. 不同持有期（测试集 2022-2026，TOP10% 组合）')
    hold_res = []
    for H in (1, 2, 3, 5, 10):
        r = fit_eval(df, H, FEATURES)
        if not r:
            continue
        lo, hi = boot_ci(r['top_ret_arr'])
        r.pop('top_ret_arr')
        r.pop('p')
        r.pop('y')
        r.pop('ret')
        r['top_ci'] = [round(lo, 3), round(hi, 3)]
        hold_res.append(r)
        print('  持%2d日 n=%-6d AUC %.4f | 基准 胜率%.3f 收益%+.2f%% | TOP10%% 胜率%.3f '
              '收益%+.2f%% [%.2f, %.2f] | BOTTOM10%% 收益%+.2f%%' % (
                  H, r['n'], r['auc'], r['base_win'], r['base_ret'],
                  r['top_win'], r['top_ret'], lo, hi, r['bot_ret']))
    results['hold'] = hold_res

    # ---------- 2. 交易成本敏感性 ----------
    print('\n== 2. 交易成本敏感性（持3日，TOP10%）')
    r3 = fit_eval(df, 3, FEATURES)
    cost_res = []
    for cost in (0.0, 0.06, 0.16, 0.26, 0.46):
        net = r3['top_ret_arr'] - cost
        lo, hi = boot_ci(net)
        cost_res.append(dict(cost=cost, gross=round(float(r3['top_ret_arr'].mean()), 3),
                             net=round(float(net.mean()), 3),
                             ci=[round(lo, 3), round(hi, 3)],
                             win=round(float((net > 0).mean()), 4)))
        print('  成本 %.2f%% → 净收益 %+.3f%% [%.2f, %.2f] 胜率 %.3f' % (
            cost, net.mean(), lo, hi, (net > 0).mean()))
    results['cost'] = cost_res
    print('  （0.06% = 双边万3手续费；0.16%/0.26% = 加 0.1%/0.2% 滑点）')

    # ---------- 3. 显著性检验 ----------
    print('\n== 3. 统计显著性（持3日，TOP10% vs 全样本基准）')
    a = r3['top_ret_arr']
    b = r3['ret']
    diff = a.mean() - b.mean()
    se = np.sqrt(a.var(ddof=1) / len(a) + b.var(ddof=1) / len(b))
    t = diff / se
    lo, hi = boot_ci(a - b.mean())
    print('  TOP10%% 均值 %+.3f%%，基准 %+.3f%%，差 %+.3f%%' % (a.mean(), b.mean(), diff))
    print('  t 值 %.2f（|t|>1.96 视为显著）' % t)
    print('  自助法 95%% CI of 超额: [%.3f, %.3f]' % (lo, hi))
    results['significance'] = dict(top_mean=round(float(a.mean()), 3),
                                   base_mean=round(float(b.mean()), 3),
                                   diff=round(float(diff), 3), t=round(float(t), 2),
                                   ci=[round(lo, 3), round(hi, 3)])

    # ---------- 4. 稳健性 ----------
    print('\n== 4. 稳健性检验（持3日）')
    rob = []
    # 4a 阈值敏感性
    d = df.copy()
    d['ret'] = d['ret3']
    d = d.dropna(subset=['ret'] + FEATURES)
    d['y'] = (d['ret'] > 0).astype(int)
    tr = d[d['date'] <= TRAIN_END]
    te = d[d['date'] >= TEST_START]
    m = mk_model()
    m.fit(tr[FEATURES].values, tr['y'].values)
    p = m.predict_proba(te[FEATURES].values)[:, 1]
    ret = te['ret'].values
    o = np.argsort(p)
    for q in (0.05, 0.10, 0.20, 0.30):
        k = int(len(p) * q)
        rob.append(dict(kind='分位%.0f%%' % (q * 100), n=k,
                        win=round(float(d['y'].values[o[-k:]].mean()), 4),
                        ret=round(float(ret[o[-k:]].mean()), 3),
                        ret_med=round(float(np.median(ret[o[-k:]])), 3)))
    # 4b 剔除极端年份
    for drop in ('2024', '2020', '2016'):
        sub = df[df['date'].dt.year != int(drop)]
        rr = fit_eval(sub, 3, FEATURES)
        if rr:
            rob.append(dict(kind='剔除%s年' % drop, n=rr['n'], auc=rr['auc'],
                            win=rr['top_win'], ret=rr['top_ret']))
    # 4c 分板块
    for bd, nm in ((10, '主板10cm'), (20, '创业板/科创20cm')):
        rr = fit_eval(df[df['board'] == bd], 3, FEATURES)
        if rr:
            rob.append(dict(kind=nm, n=rr['n'], auc=rr['auc'],
                            win=rr['top_win'], ret=rr['top_ret']))
    # 4d 排除极端涨跌停（次新股/妖股）
    for cap in (30, 20):
        sub = df[df['pre20'].abs() < cap]
        rr = fit_eval(sub, 3, FEATURES)
        if rr:
            rob.append(dict(kind='剔除20日涨幅>±%d%%' % cap, n=rr['n'], auc=rr['auc'],
                            win=rr['top_win'], ret=rr['top_ret']))
    for x in rob:
        if 'auc' in x:
            print('  %-22s n=%-6d AUC %.4f 胜率%.3f 收益%+.2f%%' % (
                x['kind'], x['n'], x['auc'], x['win'], x['ret']))
        else:
            print('  %-22s n=%-6d 胜率%.3f 收益%+.2f%% (中位%+.2f%%)' % (
                x['kind'], x['n'], x['win'], x['ret'], x['ret_med']))
    results['robustness'] = rob

    # ---------- 5. 特征消融 ----------
    print('\n== 5. 特征消融（测试集 AUC / TOP10% 收益）')
    abl = []
    sets = [
        ('全部特征', FEATURES),
        ('仅形态+量能', [f for f in FEATURES if f in
                    ('chg', 'amp', 'seal', 'one_word', 'opened', 'up_shadow', 'cpos',
                     'zt10', 'zt20', 'vr5', 'vr10', 'vr20', 'turnover_proxy')]),
        ('仅位置+均线', [f for f in FEATURES if f in
                    ('dev20', 'dev60', 'dev20_d1', 'pos20', 'pos20_d1', 'pos60',
                     'pre5', 'pre10', 'pre20', 'pre60', 'ma_bull', 'ma20_slope',
                     'above_ma5', 'above_ma20')]),
        ('仅大盘', [f for f in FEATURES if f in
                 ('mkt_ret', 'mkt_dev20', 'mkt_mom5', 'mkt_mom20')]),
        ('仅市场情绪', SENTIMENT),
        ('去掉情绪因子', BASE_FEATURES),
        ('去掉大盘因子', [f for f in FEATURES if not f.startswith('mkt_') and f != 'money_effect']),
    ]
    for nm, fs in sets:
        rr = fit_eval(df, 3, fs)
        if not rr:
            continue
        rr.pop('top_ret_arr')
        rr.pop('p')
        rr.pop('y')
        rr.pop('ret')
        rr['name'] = nm
        abl.append(rr)
        print('  %-14s n=%-6d AUC %.4f | 基准收益%+.2f%% | TOP10%% 胜率%.3f 收益%+.2f%%' % (
            nm, rr['n'], rr['auc'], rr['base_ret'], rr['top_win'], rr['top_ret']))
    results['ablation'] = abl

    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
