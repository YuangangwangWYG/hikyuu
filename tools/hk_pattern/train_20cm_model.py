# -*- coding: utf-8 -*-
"""20cm（创业板+科创板）涨停「上涨概率」模型：训练 / 样本外检验 / 特征重要性。

设计：
  · 严格时序切分：训练 2020-08 ~ 2023-12，测试 2024-01 ~ 2026-10
  · 特征只用 D0 收盘已知信息
  · 评估：AUC / 概率校准 / 分档实际收益 / 分年滚动验证 / 稳健性 / 特征消融
  · 与主板模型对照（说明 20cm 是否需要专用模型）

输出: /Users/whyszsy/hikyuu/tools/hk_pattern/_20cm_model.json
      /Users/whyszsy/hikyuu/tools/hk_pattern/_20cm_model.pkl
"""
import json
import os
import pickle
import numpy as np
import pandas as pd
from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score, log_loss, brier_score_loss
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline

BASE = os.path.dirname(os.path.abspath(__file__))
PANEL = os.path.join(BASE, '_20cm_panel_v2.csv')
OUT = os.path.join(BASE, '_20cm_model.json')
PKL = os.path.join(BASE, '_20cm_model.pkl')
TRAIN_END = '2023-12-31'
TEST_START = '2024-01-01'
HOLD = 3

FEATURES = [
    # 形态
    'chg', 'amp', 'one_word', 'opened', 'up_shadow', 'cpos',
    # 量能
    'vr5', 'vr10', 'vr20', 'turnover_proxy',
    # 位置
    'dev20', 'dev60', 'dev20_d1', 'pos20', 'pos20_d1', 'pos60',
    'pre3', 'pre5', 'pre10', 'pre20', 'pre60',
    # 均线与波动
    'ma_bull', 'ma20_slope', 'above_ma5', 'above_ma20', 'vol20',
    # 相对强弱
    'rel5', 'rel20',
    # 市场环境（20cm 板块内）
    'mkt_ret', 'mkt_dev20', 'mkt_mom5', 'mkt_mom20',
    'mkt_zt_count', 'mkt_zt_height', 'mkt_seal_rate',
    'mkt_prev_zt_ret', 'money_effect',
    # 其他
    'list_years',
]


def stats(vals):
    a = np.array([x for x in vals if x is not None], dtype=float)
    if len(a) == 0:
        return None
    return dict(n=int(len(a)), mean=round(float(a.mean()), 2),
                med=round(float(np.median(a)), 2),
                win=round(float((a > 0).mean() * 100), 1),
                gt5=round(float((a > 5).mean() * 100), 1),
                lt5=round(float((a < -5).mean() * 100), 1),
                p25=round(float(np.percentile(a, 25)), 2),
                p75=round(float(np.percentile(a, 75)), 2))


def boot_ci(arr, n=2000, seed=42):
    rng = np.random.default_rng(seed)
    a = np.asarray(arr, dtype=float)
    means = np.array([rng.choice(a, size=len(a), replace=True).mean() for _ in range(n)])
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def mk_model():
    return RandomForestClassifier(n_estimators=500, max_depth=8, min_samples_leaf=40,
                                  max_features='sqrt', random_state=42, n_jobs=-1)


def evaluate(model, Xtr, ytr, Xte, yte, te_ret, name):
    model.fit(Xtr, ytr)
    p = model.predict_proba(Xte)[:, 1]
    res = dict(model=name, n_train=int(len(ytr)), n_test=int(len(yte)),
               auc=round(float(roc_auc_score(yte, p)), 4),
               logloss=round(float(log_loss(yte, p)), 4),
               brier=round(float(brier_score_loss(yte, p)), 4),
               base_win=round(float(yte.mean()), 4),
               base_ret=round(float(te_ret.mean()), 3))
    order = np.argsort(p)
    res['buckets'] = []
    for i, g in enumerate(np.array_split(order, 5)):
        res['buckets'].append(dict(
            bucket=i + 1, n=int(len(g)), pred=round(float(p[g].mean()), 4),
            actual=round(float(yte[g].mean()), 4),
            ret=round(float(te_ret[g].mean()), 3),
            ret_med=round(float(np.median(te_ret[g])), 3)))
    for q, tag in ((10, 'top_decile'), (30, 'top30'), (50, 'mid50')):
        k = max(1, len(p) * q // 100)
        res[tag] = dict(n=int(k), win=round(float(yte[order[-k:]].mean()), 4),
                        ret=round(float(te_ret[order[-k:]].mean()), 3),
                        ret_med=round(float(np.median(te_ret[order[-k:]])), 3))
    k = max(1, len(p) // 10)
    res['bottom_decile'] = dict(n=int(k), win=round(float(yte[order[:k]].mean()), 4),
                                ret=round(float(te_ret[order[:k]].mean()), 3),
                                ret_med=round(float(np.median(te_ret[order[:k]])), 3))
    return res, p, model


def main():
    df = pd.read_csv(PANEL, encoding='utf-8-sig')
    df['date'] = pd.to_datetime(df['date'])
    df['ret'] = df['ret%d' % HOLD]
    df = df.replace([np.inf, -np.inf], np.nan)
    df = df.dropna(subset=['ret'] + FEATURES)
    df['y'] = (df['ret'] > 0).astype(int)
    print('样本 %d，正例率 %.4f，%s ~ %s' % (
        len(df), df['y'].mean(), df['date'].min().date(), df['date'].max().date()))

    tr = df[df['date'] <= TRAIN_END]
    te = df[df['date'] >= TEST_START]
    print('训练 %d（%s~%s），测试 %d（%s~%s）' % (
        len(tr), tr['date'].min().date(), tr['date'].max().date(),
        len(te), te['date'].min().date(), te['date'].max().date()))

    Xtr, ytr = tr[FEATURES].values, tr['y'].values
    Xte, yte, te_ret = te[FEATURES].values, te['y'].values, te['ret'].values

    models = [
        ('Logistic', make_pipeline(StandardScaler(), LogisticRegression(max_iter=3000, C=0.3))),
        ('RandomForest', mk_model()),
        ('GBDT', GradientBoostingClassifier(n_estimators=400, max_depth=4,
                                            learning_rate=0.05, subsample=0.8, random_state=42)),
    ]
    results, best = [], None
    for name, m in models:
        r, p, fitted = evaluate(m, Xtr, ytr, Xte, yte, te_ret, name)
        results.append(r)
        print('\n== %s: AUC %.4f logloss %.4f Brier %.4f（基准胜率 %.4f，基准收益 %+.2f%%）' % (
            name, r['auc'], r['logloss'], r['brier'], r['base_win'], r['base_ret']))
        for b in r['buckets']:
            print('   分档%d n=%-6d 预测%.3f 实际%.3f 均值%+.2f%% 中位%+.2f%%' % (
                b['bucket'], b['n'], b['pred'], b['actual'], b['ret'], b['ret_med']))
        print('  TOP10%% 胜率%.3f 收益%+.2f%% | TOP30%% 胜率%.3f 收益%+.2f%% | BOTTOM10%% 胜率%.3f 收益%+.2f%%' % (
            r['top_decile']['win'], r['top_decile']['ret'], r['top30']['win'], r['top30']['ret'],
            r['bottom_decile']['win'], r['bottom_decile']['ret']))
        if best is None or r['auc'] > best[1]['auc']:
            best = (name, r, p, fitted)

    name, r, p, fitted = best
    imp = (fitted.feature_importances_ if name in ('GBDT', 'RandomForest')
           else np.abs(fitted.named_steps['logisticregression'].coef_[0]))
    fi = sorted(zip(FEATURES, imp), key=lambda x: -x[1])
    print('\n== 特征重要性（%s）==' % name)
    for k, v in fi:
        print('  %-16s %.4f' % (k, v))

    # ---- 单因子分位收益
    print('\n== 单因子分位收益（训练集，持3日）==')
    single = []
    for f in FEATURES:
        try:
            q = pd.qcut(tr[f].rank(method='first'), 5, labels=False)
        except Exception:
            continue
        g = tr.groupby(q)['ret'].agg(['mean', 'count'])
        spread = float(g['mean'].iloc[-1] - g['mean'].iloc[0])
        single.append(dict(feature=f, spread=round(spread, 3),
                           q1=round(float(g['mean'].iloc[0]), 3),
                           q5=round(float(g['mean'].iloc[-1]), 3)))
    single.sort(key=lambda x: -abs(x['spread']))
    for s in single[:12]:
        print('  %-16s Q1%+.2f%% → Q5%+.2f%%  差 %+.2f%%' % (s['feature'], s['q1'], s['q5'], s['spread']))

    # ---- 分年滚动验证
    print('\n== 分年滚动验证（%s，用当年之前全部数据训练）==' % name)
    yearly = []
    for y in sorted(te['date'].dt.year.unique()):
        sub = df[df['date'].dt.year == y]
        prev = df[df['date'] < sub['date'].min()]
        if len(prev) < 3000 or len(sub) < 150:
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
        print('  %d n=%-6d AUC %.4f 基准胜率%.3f | TOP10%% 胜率%.3f 收益%+.2f%% | BOTTOM10%% %+.2f%% | 全样本%+.2f%%' % (
            y, len(sub), yearly[-1]['auc'], yy.mean(), yearly[-1]['top_win'],
            yearly[-1]['top_ret'], yearly[-1]['bottom_ret'], yearly[-1]['base_ret']))

    # ---- 持有期与成本
    print('\n== 不同持有期（TOP30% 组合）==')
    hold_res = []
    for H in (1, 2, 3, 5, 10, 15, 20):
        d2 = df.copy()
        d2['r'] = d2['ret%d' % H]
        d2 = d2.dropna(subset=['r'] + FEATURES)
        t2 = d2[d2['date'] <= TRAIN_END]
        s2 = d2[d2['date'] >= TEST_START]
        m = mk_model()
        m.fit(t2[FEATURES].values, t2['y'].values)
        pp = m.predict_proba(s2[FEATURES].values)[:, 1]
        o = np.argsort(pp)
        k = max(1, len(pp) * 30 // 100)
        rr = s2['r'].values[o[-k:]]
        lo, hi = boot_ci(rr)
        base = s2['r'].mean()
        hold_res.append(dict(hold=H, n=int(k), win=round(float((rr > 0).mean()), 4),
                             ret=round(float(rr.mean()), 3), med=round(float(np.median(rr)), 3),
                             base_ret=round(float(base), 3), ci=[round(lo, 3), round(hi, 3)]))
        print('  持%2d日 n=%-6d 胜率%.3f 收益%+.2f%% [%.2f, %.2f] 中位%+.2f%% (基准%+.2f%%)' % (
            H, k, (rr > 0).mean(), rr.mean(), lo, hi, np.median(rr), base))

    print('\n== 交易成本（持3日，TOP30%）==')
    cost_res = []
    k = max(1, len(p) * 30 // 100)
    order = np.argsort(p)
    top_ret = te_ret[order[-k:]]
    for cost in (0.0, 0.06, 0.16, 0.26, 0.46):
        net = top_ret - cost
        lo, hi = boot_ci(net)
        cost_res.append(dict(cost=cost, net=round(float(net.mean()), 3),
                             ci=[round(lo, 3), round(hi, 3)],
                             win=round(float((net > 0).mean()), 4)))
        print('  成本 %.2f%% → 净收益 %+.3f%% [%.2f, %.2f] 胜率 %.3f' % (
            cost, net.mean(), lo, hi, (net > 0).mean()))

    # ---- 稳健性：分板块
    print('\n== 分板块（测试集）==')
    board_res = []
    for b, nm in (('创业板', '创业板'), ('科创板', '科创板')):
        sub = df[(df['board20'] == b) & (df['date'] >= TEST_START)]
        if len(sub) < 200:
            continue
        m = mk_model()
        m.fit(tr[FEATURES].values, tr['y'].values)
        pp = m.predict_proba(sub[FEATURES].values)[:, 1]
        o = np.argsort(pp)
        k = max(1, len(pp) * 30 // 100)
        rr = sub['ret'].values[o[-k:]]
        board_res.append(dict(board=nm, n=int(len(sub)),
                              auc=round(float(roc_auc_score(sub['y'].values, pp)), 4),
                              win=round(float((rr > 0).mean()), 4),
                              ret=round(float(rr.mean()), 3),
                              base_ret=round(float(sub['ret'].mean()), 3)))
        print('  %s n=%-6d AUC %.4f | TOP30%% 胜率%.3f 收益%+.2f%% (基准%+.2f%%)' % (
            nm, len(sub), board_res[-1]['auc'], board_res[-1]['win'],
            board_res[-1]['ret'], board_res[-1]['base_ret']))

    # ---- 特征消融
    print('\n== 特征消融 ==')
    sets = [
        ('全部特征', FEATURES),
        ('仅形态+量能', [f for f in FEATURES if f in
                    ('chg', 'amp', 'one_word', 'opened', 'up_shadow', 'cpos',
                     'vr5', 'vr10', 'vr20', 'turnover_proxy')]),
        ('仅位置+均线', [f for f in FEATURES if f in
                    ('dev20', 'dev60', 'dev20_d1', 'pos20', 'pos20_d1', 'pos60',
                     'pre3', 'pre5', 'pre10', 'pre20', 'pre60', 'ma_bull',
                     'ma20_slope', 'above_ma5', 'above_ma20')]),
        ('仅市场环境', [f for f in FEATURES if f.startswith('mkt_') or f == 'money_effect']),
        ('仅相对强弱', ['rel5', 'rel20']),
        ('去掉市场环境', [f for f in FEATURES if not f.startswith('mkt_') and f != 'money_effect']),
        ('去掉形态', [f for f in FEATURES if f not in
                  ('chg', 'amp', 'one_word', 'opened', 'up_shadow', 'cpos')]),
    ]
    abl = []
    for nm, fs in sets:
        m = mk_model()
        m.fit(tr[fs].values, tr['y'].values)
        pp = m.predict_proba(te[fs].values)[:, 1]
        o = np.argsort(pp)
        k = max(1, len(pp) * 30 // 100)
        rr = te_ret[o[-k:]]
        abl.append(dict(name=nm, auc=round(float(roc_auc_score(yte, pp)), 4),
                        top_win=round(float(yte[o[-k:]].mean()), 4),
                        top_ret=round(float(rr.mean()), 3)))
        print('  %-14s AUC %.4f | TOP30%% 胜率%.3f 收益%+.2f%%' % (
            nm, abl[-1]['auc'], abl[-1]['top_win'], abl[-1]['top_ret']))

    # ---- 概率校准
    print('\n== 概率校准（测试集）==')
    calib = []
    for lo_, hi_ in [(0, .3), (.3, .4), (.4, .45), (.45, .5), (.5, .55),
                     (.55, .6), (.6, .7), (.7, 1.01)]:
        msk = (p >= lo_) & (p < hi_)
        if msk.sum() < 30:
            continue
        calib.append(dict(range='%.2f-%.2f' % (lo_, hi_), n=int(msk.sum()),
                          pred=round(float(p[msk].mean()), 4),
                          actual=round(float(yte[msk].mean()), 4)))
        print('  预测 %.2f-%.2f n=%-6d 实际胜率 %.4f' % (lo_, hi_, msk.sum(), yte[msk].mean()))

    # 保存最终模型（全历史重训，供实盘打分）
    final = mk_model()
    final.fit(df[FEATURES].values, df['y'].values)
    with open(PKL, 'wb') as f:
        pickle.dump({'model': final, 'features': FEATURES, 'hold': HOLD}, f)
    print('\n模型已保存', PKL)

    out = dict(hold=HOLD, n=int(len(df)), features=FEATURES,
               train_end=TRAIN_END, test_start=TEST_START,
               models=results, best_model=name,
               feature_importance=[dict(f=k, v=round(float(v), 5)) for k, v in fi],
               single_factor=single, yearly=yearly, hold_periods=hold_res,
               cost=cost_res, board=board_res, ablation=abl, calibration=calib,
               base_test=dict(win=round(float(yte.mean()), 4),
                              ret=round(float(te_ret.mean()), 3)))
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('written', OUT)


if __name__ == '__main__':
    main()
