# -*- coding: utf-8 -*-
"""涨停事件「上涨概率」模型 v2：加入市场情绪与相对强弱因子。

评估框架：
  - 时序切分：训练 2016-2021，测试 2022-2026；分年滚动验证
  - 概率校准（分档预测 vs 实际胜率）
  - 特征重要性与单因子分析
  - 组合绩效：按概率分档的实际收益、Top 分位
  - 与朴素基准（全买）对比，检验增量
"""
import json
import numpy as np
import pandas as pd
from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score, log_loss, brier_score_loss
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline

PANEL = '/Users/whyszsy/hikyuu/tools/hk_pattern/_zt_features_v2.csv'
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_model_result_v2.json'
HOLD = 3
TRAIN_END = '2021-12-31'
TEST_START = '2022-01-01'

FEATURES = [
    # 形态
    'chg', 'amp', 'seal', 'one_word', 'opened', 'up_shadow', 'cpos', 'zt10', 'zt20',
    # 量能
    'vr5', 'vr10', 'vr20', 'turnover_proxy',
    # 位置
    'dev20', 'dev60', 'dev20_d1', 'pos20', 'pos20_d1', 'pos60',
    'pre5', 'pre10', 'pre20', 'pre60',
    # 均线
    'ma_bull', 'ma20_slope', 'above_ma5', 'above_ma20',
    # 波动
    'vol20',
    # 大盘
    'mkt_ret', 'mkt_dev20', 'mkt_mom5', 'mkt_mom20',
    # v2：相对强弱 + 市场情绪 + 规模
    'rel5', 'rel20',
    'mkt_zt_count', 'mkt_zt_height', 'mkt_seal_rate',
    'mkt_prev_zt_ret', 'money_effect',
    'amt_log', 'list_years',
]


def load():
    df = pd.read_csv(PANEL, encoding='utf-8-sig')
    df['date'] = pd.to_datetime(df['date'])
    df['ret'] = df['ret%d' % HOLD]
    df = df.dropna(subset=['ret'])
    df['y'] = (df['ret'] > 0).astype(int)
    df = df.replace([np.inf, -np.inf], np.nan)
    df = df.dropna(subset=FEATURES + ['ret', 'y'])
    return df


def evaluate(model, Xtr, ytr, Xte, yte, te_ret, name, buckets=5):
    model.fit(Xtr, ytr)
    p = model.predict_proba(Xte)[:, 1]
    res = dict(model=name, n_train=int(len(ytr)), n_test=int(len(yte)),
               auc=round(float(roc_auc_score(yte, p)), 4),
               logloss=round(float(log_loss(yte, p)), 4),
               brier=round(float(brier_score_loss(yte, p)), 4),
               base_win=round(float(yte.mean()), 4))
    order = np.argsort(p)
    res['buckets'] = []
    for i, g in enumerate(np.array_split(order, buckets)):
        res['buckets'].append(dict(
            bucket=i + 1, n=int(len(g)), pred=round(float(p[g].mean()), 4),
            actual=round(float(yte[g].mean()), 4),
            ret=round(float(te_ret[g].mean()), 3),
            ret_med=round(float(np.median(te_ret[g])), 3)))
    k = max(1, len(p) // 10)
    top, bot = order[-k:], order[:k]
    res['top_decile'] = dict(n=int(k), win=round(float(yte[top].mean()), 4),
                             ret=round(float(te_ret[top].mean()), 3),
                             ret_med=round(float(np.median(te_ret[top])), 3))
    res['bottom_decile'] = dict(n=int(k), win=round(float(yte[bot].mean()), 4),
                                ret=round(float(te_ret[bot].mean()), 3),
                                ret_med=round(float(np.median(te_ret[bot])), 3))
    return res, p, model


def main():
    df = load()
    print('样本 %d，正例率 %.4f' % (len(df), df['y'].mean()))
    tr = df[df['date'] <= TRAIN_END]
    te = df[df['date'] >= TEST_START]
    print('训练 %d，测试 %d' % (len(tr), len(te)))

    Xtr, ytr = tr[FEATURES].values, tr['y'].values
    Xte, yte, te_ret = te[FEATURES].values, te['y'].values, te['ret'].values

    models = [
        ('Logistic', make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, C=0.3))),
        ('RandomForest', RandomForestClassifier(n_estimators=400, max_depth=8,
                                                min_samples_leaf=100, max_features='sqrt',
                                                random_state=42, n_jobs=-1)),
        ('GBDT', GradientBoostingClassifier(n_estimators=400, max_depth=4,
                                            learning_rate=0.05, subsample=0.8, random_state=42)),
    ]
    results, best = [], None
    for name, m in models:
        r, p, fitted = evaluate(m, Xtr, ytr, Xte, yte, te_ret, name)
        results.append(r)
        print('\n== %s: AUC %.4f logloss %.4f Brier %.4f (基准胜率 %.4f)' % (
            name, r['auc'], r['logloss'], r['brier'], r['base_win']))
        for b in r['buckets']:
            print('   分档%d n=%-6d 预测%.3f 实际%.3f 均值%+.2f%% 中位%+.2f%%' % (
                b['bucket'], b['n'], b['pred'], b['actual'], b['ret'], b['ret_med']))
        print('  TOP10%% 胜率%.3f 收益%+.2f%% | BOTTOM10%% 胜率%.3f 收益%+.2f%%' % (
            r['top_decile']['win'], r['top_decile']['ret'],
            r['bottom_decile']['win'], r['bottom_decile']['ret']))
        if best is None or r['auc'] > best[1]['auc']:
            best = (name, r, p, fitted)

    name, r, p, fitted = best
    imp = (fitted.feature_importances_ if name in ('GBDT', 'RandomForest')
           else np.abs(fitted.named_steps['logisticregression'].coef_[0]))
    fi = sorted(zip(FEATURES, imp), key=lambda x: -x[1])
    print('\n== 特征重要性（%s）' % name)
    for k, v in fi:
        print('  %-16s %.4f' % (k, v))

    # ---- 单因子分析：每个特征在训练集内的分位收益
    print('\n== 单因子分位收益（训练集，D1开盘买持3日）')
    t2 = tr.copy()
    single = []
    for f in FEATURES:
        try:
            q = pd.qcut(t2[f].rank(method='first'), 5, labels=False)
        except Exception:
            continue
        g = t2.groupby(q)['ret'].agg(['mean', 'count'])
        spread = float(g['mean'].iloc[-1] - g['mean'].iloc[0])
        single.append(dict(feature=f, spread=round(spread, 3),
                           q1=round(float(g['mean'].iloc[0]), 3),
                           q5=round(float(g['mean'].iloc[-1]), 3)))
    single.sort(key=lambda x: -abs(x['spread']))
    for s in single[:15]:
        print('  %-16s Q1%+.2f%% → Q5%+.2f%%  差 %+.2f%%' % (
            s['feature'], s['q1'], s['q5'], s['spread']))

    # ---- 分年滚动验证
    print('\n== 分年 AUC（%s，用当年之前全部数据训练）' % name)
    yearly = []
    for y in sorted(te['date'].dt.year.unique()):
        sub = df[df['date'].dt.year == y]
        prev = df[df['date'] < sub['date'].min()]
        if len(prev) < 5000 or len(sub) < 200:
            continue
        m = dict(models)[name]
        m.fit(prev[FEATURES].values, prev['y'].values)
        pp = m.predict_proba(sub[FEATURES].values)[:, 1]
        o = np.argsort(pp)
        k = max(1, len(pp) // 10)
        ret = sub['ret'].values
        yy = sub['y'].values
        yearly.append(dict(year=int(y), n=int(len(sub)), auc=round(float(roc_auc_score(yy, pp)), 4),
                           win=round(float(yy.mean()), 4),
                           top_win=round(float(yy[o[-k:]].mean()), 4),
                           top_ret=round(float(ret[o[-k:]].mean()), 3),
                           base_ret=round(float(ret.mean()), 3),
                           bottom_ret=round(float(ret[o[:k]].mean()), 3)))
        print('  %d n=%-6d AUC %.4f 基准胜率%.3f  TOP10%%: 胜率%.3f 收益%+.2f%%  BOTTOM10%%收益%+.2f%%  全样本%+.2f%%' % (
            y, len(sub), yearly[-1]['auc'], yy.mean(), yearly[-1]['top_win'],
            yearly[-1]['top_ret'], yearly[-1]['bottom_ret'], yearly[-1]['base_ret']))

    # ---- 概率校准
    print('\n== 概率校准（测试集）')
    calib = []
    for lo, hi in [(0, .3), (.3, .4), (.4, .45), (.45, .5), (.5, .55),
                   (.55, .6), (.6, .7), (.7, 1.01)]:
        m = (p >= lo) & (p < hi)
        if m.sum() < 30:
            continue
        calib.append(dict(range='%.2f-%.2f' % (lo, hi), n=int(m.sum()),
                          pred=round(float(p[m].mean()), 4),
                          actual=round(float(yte[m].mean()), 4)))
        print('  预测 %.2f-%.2f n=%-6d 实际胜率 %.4f' % (lo, hi, m.sum(), yte[m].mean()))

    # ---- 与基准对比
    print('\n== 与朴素基准对比（测试集）')
    print('  朴素：全部买入 胜率 %.4f 收益 %+.3f%%' % (yte.mean(), te_ret.mean()))
    print('  模型 TOP10%%：胜率 %.4f 收益 %+.3f%%（超额 %+.3f%%）' % (
        r['top_decile']['win'], r['top_decile']['ret'], r['top_decile']['ret'] - te_ret.mean()))
    print('  模型 BOTTOM10%%：胜率 %.4f 收益 %+.3f%%（规避 %+.3f%%）' % (
        r['bottom_decile']['win'], r['bottom_decile']['ret'], te_ret.mean() - r['bottom_decile']['ret']))

    out = dict(hold=HOLD, features=FEATURES, n=int(len(df)),
               train_end=TRAIN_END, test_start=TEST_START,
               models=results, best_model=name,
               feature_importance=[dict(f=k, v=round(float(v), 5)) for k, v in fi],
               single_factor=single, yearly=yearly, calibration=calib,
               base_test=dict(win=round(float(yte.mean()), 4),
                              ret=round(float(te_ret.mean()), 3)))
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
