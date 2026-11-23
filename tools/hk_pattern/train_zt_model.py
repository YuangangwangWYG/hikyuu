# -*- coding: utf-8 -*-
"""涨停事件「上涨概率」模型：训练 / 样本外检验 / 特征重要性。

设计要点（防前视偏差 + 防过拟合）：
  1. 时序切分：训练 2016-2021，测试 2022-2026；另做滚动验证。
  2. 特征只用 D0 收盘已知信息（D0 形态、量能、位置、均线、大盘环境）。
  3. 同时评估「概率校准」与「排序能力」(AUC)，以及按概率分档的实际收益。
  4. 与朴素基准（全样本胜率）对比，检验模型是否真的有增量。

用法：/tmp/hkvenv/bin/python tools/hk_pattern/train_zt_model.py
"""
import json
import numpy as np
import pandas as pd
from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import TimeSeriesSplit
from sklearn.metrics import roc_auc_score, log_loss, brier_score_loss
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline

PANEL = '/Users/whyszsy/hikyuu/tools/hk_pattern/_zt_features.csv'
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_model_result.json'
HOLD = 3          # 目标：持有 3 日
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
    res = dict(
        model=name, n_train=int(len(ytr)), n_test=int(len(yte)),
        auc=round(float(roc_auc_score(yte, p)), 4),
        logloss=round(float(log_loss(yte, p)), 4),
        brier=round(float(brier_score_loss(yte, p)), 4),
        base_win=round(float(yte.mean()), 4),
    )
    # 按预测概率分档
    order = np.argsort(p)
    groups = np.array_split(order, buckets)
    res['buckets'] = []
    for i, g in enumerate(groups):
        res['buckets'].append(dict(
            bucket=i + 1, n=int(len(g)),
            pred=round(float(p[g].mean()), 4),
            actual=round(float(yte[g].mean()), 4),
            ret=round(float(te_ret[g].mean()), 3),
            ret_med=round(float(np.median(te_ret[g])), 3),
        ))
    # Top 分位组合
    k = max(1, len(p) // 10)
    top = order[-k:]
    bot = order[:k]
    res['top_decile'] = dict(
        n=int(k), win=round(float(yte[top].mean()), 4),
        ret=round(float(te_ret[top].mean()), 3),
        ret_med=round(float(np.median(te_ret[top])), 3))
    res['bottom_decile'] = dict(
        n=int(k), win=round(float(yte[bot].mean()), 4),
        ret=round(float(te_ret[bot].mean()), 3),
        ret_med=round(float(np.median(te_ret[bot])), 3))
    return res, p, model


def main():
    df = load()
    print('样本 %d，正例率 %.4f' % (len(df), df['y'].mean()))
    tr = df[df['date'] <= TRAIN_END]
    te = df[df['date'] >= TEST_START]
    print('训练 %d (%s~%s)，测试 %d (%s~%s)' % (
        len(tr), tr['date'].min().date(), tr['date'].max().date(),
        len(te), te['date'].min().date(), te['date'].max().date()))

    Xtr, ytr = tr[FEATURES].values, tr['y'].values
    Xte, yte, te_ret = te[FEATURES].values, te['y'].values, te['ret'].values

    models = [
        ('Logistic', make_pipeline(StandardScaler(), LogisticRegression(
            max_iter=2000, C=0.3))),
        ('RandomForest', RandomForestClassifier(
            n_estimators=300, max_depth=8, min_samples_leaf=100,
            max_features='sqrt', random_state=42, n_jobs=-1)),
        ('GBDT', GradientBoostingClassifier(
            n_estimators=300, max_depth=4, learning_rate=0.05,
            subsample=0.8, random_state=42)),
    ]
    results = []
    best = None
    for name, m in models:
        r, p, fitted = evaluate(m, Xtr, ytr, Xte, yte, te_ret, name)
        results.append(r)
        print('\n== %s' % name)
        print('  AUC %.4f  logloss %.4f  Brier %.4f  (基准胜率 %.4f)' % (
            r['auc'], r['logloss'], r['brier'], r['base_win']))
        for b in r['buckets']:
            print('   分档%d n=%-6d 预测%.3f 实际%.3f 均值收益%+.2f%% 中位%+.2f%%' % (
                b['bucket'], b['n'], b['pred'], b['actual'], b['ret'], b['ret_med']))
        print('  TOP10%%: 胜率%.3f 均值%+.2f%% | BOTTOM10%%: 胜率%.3f 均值%+.2f%%' % (
            r['top_decile']['win'], r['top_decile']['ret'],
            r['bottom_decile']['win'], r['bottom_decile']['ret']))
        if best is None or r['auc'] > best[1]['auc']:
            best = (name, r, p, fitted)

    # ---- 特征重要性（用 GBDT 的排列重要性）
    name, r, p, fitted = best
    if name == 'GBDT':
        imp = fitted.feature_importances_
    elif name == 'RandomForest':
        imp = fitted.feature_importances_
    else:
        imp = np.abs(fitted.named_steps['logisticregression'].coef_[0])
    fi = sorted(zip(FEATURES, imp), key=lambda x: -x[1])
    print('\n== 特征重要性（%s）' % name)
    for k, v in fi:
        print('  %-16s %.4f' % (k, v))

    # ---- 滚动验证（每年 AUC）
    print('\n== 分年 AUC（%s 模型，用当年之前的全部数据训练）' % name)
    yearly = []
    years = sorted(te['date'].dt.year.unique())
    for y in years:
        sub = df[df['date'].dt.year == y]
        prev = df[df['date'] < sub['date'].min()]
        if len(prev) < 5000 or len(sub) < 200:
            continue
        m = dict(models)[name]
        m.fit(prev[FEATURES].values, prev['y'].values)
        pp = m.predict_proba(sub[FEATURES].values)[:, 1]
        auc = roc_auc_score(sub['y'].values, pp)
        ret = sub['ret'].values
        o = np.argsort(pp)
        k = max(1, len(pp) // 10)
        yearly.append(dict(year=int(y), n=int(len(sub)), auc=round(float(auc), 4),
                           win=round(float(sub['y'].mean()), 4),
                           top_win=round(float(sub['y'].values[o[-k:]].mean()), 4),
                           top_ret=round(float(ret[o[-k:]].mean()), 3),
                           base_ret=round(float(ret.mean()), 3)))
        print('  %d n=%-6d AUC %.4f (基准胜率 %.3f)  TOP10%%胜率 %.3f 收益%+.2f%% (全样本%+.2f%%)' % (
            y, len(sub), auc, sub['y'].mean(), yearly[-1]['top_win'],
            yearly[-1]['top_ret'], yearly[-1]['base_ret']))

    # ---- 概率校准
    print('\n== 概率校准（测试集）')
    p_best = best[2]
    yte_b = best[0] and yte
    calib = []
    for lo, hi in [(0, .3), (.3, .4), (.4, .45), (.45, .5), (.5, .55),
                   (.55, .6), (.6, .7), (.7, 1.01)]:
        m = (p_best >= lo) & (p_best < hi)
        if m.sum() < 30:
            continue
        calib.append(dict(range='%.2f-%.2f' % (lo, hi), n=int(m.sum()),
                          pred=round(float(p_best[m].mean()), 4),
                          actual=round(float(yte_b[m].mean()), 4)))
        print('  预测 %.2f-%.2f n=%-6d 实际胜率 %.4f' % (
            lo, hi, m.sum(), yte_b[m].mean()))

    # ---- 与朴素基准对比
    print('\n== 与朴素基准对比（测试集）')
    base_win = float(yte.mean())
    print('  朴素基准：全部买入，胜率 %.4f，均值收益 %+.3f%%' % (base_win, te_ret.mean()))
    print('  模型 TOP10%%：胜率 %.4f，均值收益 %+.3f%%（超额 %+.3f%%）' % (
        r['top_decile']['win'], r['top_decile']['ret'],
        r['top_decile']['ret'] - te_ret.mean()))

    out = dict(hold=HOLD, n=int(len(df)), features=FEATURES,
               train_end=TRAIN_END, test_start=TEST_START,
               models=results, best_model=name,
               feature_importance=[dict(f=k, v=round(float(v), 5)) for k, v in fi],
               yearly=yearly, calibration=calib,
               base_test=dict(win=round(base_win, 4),
                              ret=round(float(te_ret.mean()), 3)))
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
