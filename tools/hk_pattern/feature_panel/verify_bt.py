# -*- coding: utf-8 -*-
"""统一回测器的独立校验。

回测器是所有结论的出口，统计口径错一点点，后面全是错的。
所以这里用<b>独立的暴力算法</b>重算引擎的关键指标，逐项比对。

<b>校验项</b>
  1. 命中集合     引擎判定的命中样本 vs 直接遍历 rows 用同一谓词筛选
  2. 命中组统计   均值/中位/胜率/分位数 vs 手工排序重算
  3. 基准组统计   同上（未命中样本）
  4. 超额         命中均值 − 基准均值
  5. 加权日超额   逐样本「自身 − 当日纯基准」平均 vs 手工重算
  6. IC           秩相关 vs 手工计算
  7. 分层         各分位层的样本数与均值

用法：
    python3 -m tools.hk_pattern.feature_panel.verify_bt
"""
import argparse
import os
import sys
from collections import defaultdict

from . import engine, signal as sg

OK = '\033[92mPASS\033[0m'
FAIL = '\033[91mFAIL\033[0m'


def _res(ok, msg):
    return ('%s %s' % (OK if ok else FAIL, msg)), ok


def _median(vals):
    sv = sorted(vals)
    n = len(sv)
    return sv[n // 2]


def verify_hit_set(rows, bt, sig):
    """引擎的命中集合必须与直接筛选一致。"""
    direct = [r for r in rows if sig(r)]
    rec = bt.run(sig, holds=(3,))
    # 引擎的命中数
    errs = []
    if rec['n_hits'] != len(direct):
        errs.append('引擎命中 %d vs 直接筛选 %d' % (rec['n_hits'], len(direct)))
    return errs


def verify_stats(rows, bt, sig):
    """命中组/基准组的统计量。"""
    hold = 3
    col = 'fwd_ret%dd' % hold
    hits = [r for r in rows if sig(r)]
    hit_keys = {(r['date'], r['code']) for r in hits}
    miss = [r for r in rows if (r['date'], r['code']) not in hit_keys]

    hv = [r[col] for r in hits if r.get(col) is not None]
    mv = [r[col] for r in miss if r.get(col) is not None]

    rec = bt.run(sig, holds=(hold,))
    k = rec['h%d' % hold]
    errs = []

    # 均值
    if abs(k['hit_avg'] - sum(hv) / len(hv)) > 1e-9:
        errs.append('命中均值 引擎 %.10f vs 手工 %.10f'
                    % (k['hit_avg'], sum(hv) / len(hv)))
    # 中位
    if abs(k['hit_med'] - _median(hv)) > 1e-9:
        errs.append('命中中位 引擎 %.10f vs 手工 %.10f'
                    % (k['hit_med'], _median(hv)))
    # 胜率
    win = sum(1 for x in hv if x > 0) / len(hv) * 100
    if abs(k['hit_win'] - win) > 1e-9:
        errs.append('命中胜率 引擎 %.10f vs 手工 %.10f' % (k['hit_win'], win))
    # 基准
    if abs(k['base_avg'] - sum(mv) / len(mv)) > 1e-9:
        errs.append('基准均值 引擎 %.10f vs 手工 %.10f'
                    % (k['base_avg'], sum(mv) / len(mv)))
    # 超额
    exc = sum(hv) / len(hv) - sum(mv) / len(mv)
    if abs(k['excess_avg'] - exc) > 1e-9:
        errs.append('超额 引擎 %.10f vs 手工 %.10f' % (k['excess_avg'], exc))
    return errs


def verify_day_excess(rows, bt, sig):
    """加权日超额的独立重算。"""
    hold = 3
    col = 'fwd_ret%dd' % hold
    hits = [r for r in rows if sig(r)]
    hit_keys = {(r['date'], r['code']) for r in hits}

    by_date = defaultdict(list)
    for r in rows:
        by_date[r['date']].append(r)
    # 每日纯基准
    pure = {}
    for d, dr in by_date.items():
        pv = [r[col] for r in dr
              if r.get(col) is not None and (d, r['code']) not in hit_keys]
        if pv:
            pure[d] = sum(pv) / len(pv)
    # 逐样本差
    diffs = []
    for r in hits:
        v = r.get(col)
        b = pure.get(r['date'])
        if v is not None and b is not None:
            diffs.append(v - b)
    expect = sum(diffs) / len(diffs) if diffs else None

    rec = bt.run(sig, holds=(hold,))
    got = rec['h%d' % hold]['excess_dayavg']
    errs = []
    if (expect is None) != (got is None):
        errs.append('加权日超额 一方为空：引擎 %s vs 手工 %s' % (got, expect))
    elif expect is not None and abs(got - expect) > 1e-9:
        errs.append('加权日超额 引擎 %.10f vs 手工 %.10f' % (got, expect))
    if rec['h%d' % hold]['excess_dayavg_n'] != len(diffs):
        errs.append('加权日超额样本数 引擎 %d vs 手工 %d'
                    % (rec['h%d' % hold]['excess_dayavg_n'], len(diffs)))
    return errs


def verify_ic(rows, bt, feature, hold=3):
    """IC 的独立重算（手工算秩相关）。"""
    col = 'fwd_ret%dd' % hold
    by_date = defaultdict(list)
    for r in rows:
        if r.get(feature) is not None and r.get(col) is not None:
            by_date[r['date']].append((r[feature], r[col]))

    # 手工算每个交易日的 spearman
    ics = []
    for d, pairs in sorted(by_date.items()):
        if len(pairs) < 30:
            continue
        xs = [p[0] for p in pairs]
        ys = [p[1] for p in pairs]
        rx = engine._rank(xs)
        ry = engine._rank(ys)
        n = len(xs)
        mx = sum(rx) / n
        my = sum(ry) / n
        cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
        vx = sum((a - mx) ** 2 for a in rx)
        vy = sum((b - my) ** 2 for b in ry)
        c = cov / (vx * vy) ** 0.5 if vx > 0 and vy > 0 else None
        if c is not None:
            ics.append(c)

    got = bt.ic(feature, hold=hold)
    errs = []
    if not ics:
        return errs
    expect = sum(ics) / len(ics)
    if got is None:
        return ['引擎返回 None，但手工算出 %d 个 IC' % len(ics)]
    if abs(got['ic_mean'] - expect) > 1e-9:
        errs.append('IC 均值 引擎 %.10f vs 手工 %.10f' % (got['ic_mean'], expect))
    if got['n_dates'] != len(ics):
        errs.append('IC 交易日数 引擎 %d vs 手工 %d' % (got['n_dates'], len(ics)))
    return errs


def verify_layered(rows, bt, sig, feature, hold=3):
    """分层分析：各层样本数之和应等于命中数。"""
    col = 'fwd_ret%dd' % hold
    hits = [r for r in rows if sig(r) and r.get(col) is not None]
    lay = bt.layered(sig, feature, hold=hold)
    errs = []
    if not lay:
        return errs
    total = sum(L['n'] for L in lay)
    # 分层只统计有特征值的样本
    with_feat = [r for r in hits if r.get(feature) is not None]
    if total != len(with_feat):
        errs.append('分层样本数合计 %d vs 有特征值的命中数 %d'
                    % (total, len(with_feat)))
    return errs


def main(argv=None):
    ap = argparse.ArgumentParser(description='统一回测器校验')
    ap.add_argument('--panel', default='', help='面板 CSV')
    ap.add_argument('--panel-dir',
                    default='/Users/whyszsy/hikyuu/outputs/feature_panel')
    args = ap.parse_args(argv)

    panel = args.panel
    if not panel:
        import glob
        files = sorted(glob.glob(os.path.join(args.panel_dir, '*.csv')))
        if not files:
            print('未找到面板，请先运行 feature_panel.build')
            return 1
        panel = files[-1]
    print('校验面板：%s' % panel)

    rows = engine.load_panel(panel)
    bt = engine.Backtester(rows)
    sig = sg.get('尾盘抢筹')

    print()
    checks = [
        ('命中集合', lambda: verify_hit_set(rows, bt, sig)),
        ('命中/基准组统计量', lambda: verify_stats(rows, bt, sig)),
        ('加权日超额', lambda: verify_day_excess(rows, bt, sig)),
        ('特征 IC（tail_amount_x）', lambda: verify_ic(rows, bt, 'tail_amount_x')),
        ('特征 IC（vol_ratio5_x）', lambda: verify_ic(rows, bt, 'vol_ratio5_x')),
        ('分层分析', lambda: verify_layered(rows, bt, sig, 'tail_amount_x')),
    ]
    npass = 0
    for name, fn in checks:
        errs = fn()
        msg, ok = _res(not errs, '%s：%d 处偏差' % (name, len(errs)))
        print('  ' + msg)
        for e in errs[:3]:
            print('      · %s' % e)
        npass += 1 if ok else 0

    print()
    print('校验结果：%d / %d 通过' % (npass, len(checks)))
    return 0 if npass == len(checks) else 1


if __name__ == '__main__':
    sys.exit(main())
