# -*- coding: utf-8 -*-
"""验证：换手率的负 IC 是真信号，还是 U 形关系/样本偏差造成的假象。

待验证的四个替代解释：
  H1 U 形关系     换手率与后续收益是 U 形（低换手好、高换手差、中间最好），
                  则单变量的 IC 会被非线性掩盖，但分档曲线会呈现 U 形。
  H2 涨跌幅混杂  换手率与当日涨跌幅相关，高换手股多为当日大涨，
                  若不控制当日涨跌，负 IC 可能只是「涨多了会跌」的回声。
  H3 小盘暴露    换手率与流通市值负相关（大盘股换手低），
                  若小盘股长期跑赢，则负 IC 可能是市值暴露。
  H4 子期不稳    2026 年内某几段行情（如 9·24 行情）主导了结果。

检验手段：
  1. 十分档剂量-反应曲线（看是否单调 / U 形）
  2. 只在「当日涨跌 ≈ 0」的子样本上重算 IC（剥离 H2）
  3. 加入流通市值做控制变量（剥离 H3）
  4. 分季度 / 分月拆解（剥离 H4）
  5. 用未来数据不可得的纯「换手率」构造组合，检查扣成本后收益

用法：
    python3 verify_turnover_ic.py --panel /tmp/tf_panel.csv
"""
import argparse
import csv
from collections import defaultdict

import numpy as np


def sign_pvalue(ics):
    from math import erfc
    if len(ics) < 20:
        return None, None
    pos = sum(1 for x in ics if x > 0)
    n = len(ics)
    p_hat = pos / n
    z = (abs(p_hat - 0.5) - 0.5 / n) / np.sqrt(0.25 / n)
    return p_hat, float(min(1.0, erfc(abs(z) / np.sqrt(2))))


def load_panel(path):
    rows = []
    with open(path, encoding='utf-8-sig') as f:
        for r in csv.DictReader(f):
            try:
                d = dict(
                    date=r['日期'], code=r['代码'], board=r['板块'],
                    chg=float(r['当日涨跌%']),
                    turnover=(float(r['换手%']) if r['换手%'] else None),
                    nr=float(r['净额占成交额%']),
                    mcap=(float(r['流通市值(亿)']) if r['流通市值(亿)'] else None),
                    fwd1=(float(r['持1日%']) if r['持1日%'] else None),
                    fwd3=(float(r['持3日%']) if r['持3日%'] else None),
                    fwd5=(float(r['持5日%']) if r['持5日%'] else None),
                    ld=(int(r['上市第N个交易日'])
                        if r.get('上市第N个交易日') else None))
            except (TypeError, ValueError):
                continue
            rows.append(d)
    return rows


def by_day(rows, pred=None):
    """按日分组。pred 为额外的样本过滤条件。"""
    out = defaultdict(list)
    for r in rows:
        if pred and not pred(r):
            continue
        out[r['date']].append(r)
    return out


def daily_ic(days, factor, target, controls=None, min_n=50):
    """日度横截面斯皮尔曼 IC。controls 非空时做逐日横截面中性化。"""
    out = []
    for d in sorted(days):
        grp = [r for r in days[d]
               if r.get(factor) is not None and r.get(target) is not None]
        if len(grp) < min_n:
            continue
        fa = np.array([r[factor] for r in grp], dtype=float)
        tb = np.array([r[target] for r in grp], dtype=float)
        if controls:
            X = np.column_stack([np.ones(len(grp))]
                                + [np.array([r.get(c) or 0.0 for r in grp], dtype=float)
                                   for c in controls])
            try:
                ba, *_ = np.linalg.lstsq(X, fa, rcond=None)
                bb, *_ = np.linalg.lstsq(X, tb, rcond=None)
            except Exception:
                continue
            fa = fa - X @ ba
            tb = tb - X @ bb
        if fa.std() == 0 or tb.std() == 0:
            continue
        ra = np.argsort(np.argsort(fa)).astype(float)
        rb = np.argsort(np.argsort(tb)).astype(float)
        out.append(dict(date=d, ic=float(np.corrcoef(ra, rb)[0, 1]), n=len(grp)))
    return out


def deciles(days, factor, target, nq=10):
    """按日横截面分位分档（十分位），返回每档的中位数/去极值均值/样本数。

    分档必须<b>等频</b>切分：旧式 ra/(n-1)*(nq-1) 取整会让最高档只落进
    rank 位于最后那一个刻度的样本（每天仅 1 条），「十分档」实际退化成
    「每日因子冠军榜」，最高档样本极少且由极端值主导。
    改为 rank*nq//n 的等频切分。
    """
    buckets = defaultdict(list)
    for d in sorted(days):
        grp = [r for r in days[d]
               if r.get(factor) is not None and r.get(target) is not None]
        if len(grp) < 50:
            continue
        a = np.array([r[factor] for r in grp], dtype=float)
        b = np.array([r[target] for r in grp], dtype=float)
        ra = np.argsort(np.argsort(a)).astype(float)
        q = np.minimum((ra * nq // len(grp)).astype(int), nq - 1)
        for i in range(len(grp)):
            buckets[int(q[i])].append(b[i])
    out = []
    for k in range(nq):
        a = np.array(buckets.get(k, []), dtype=float)
        if len(a) < 30:
            out.append(None)
            continue
        lo, hi = np.percentile(a, [1, 99])
        t = a[(a >= lo) & (a <= hi)]
        out.append(dict(n=len(a), median=float(np.median(a)),
                        trim_mean=float(t.mean()) if len(t) else None,
                        mean=float(a.mean())))
    return out


def main():
    ap = argparse.ArgumentParser(description='验证换手率负 IC 的稳健性')
    ap.add_argument('--panel', default='/tmp/tf_panel.csv')
    args = ap.parse_args()

    rows = load_panel(args.panel)
    print('面板 %d 行, %d 个交易日' % (len(rows), len(set(r['date'] for r in rows))))
    scopes = [('全样本', rows)]
    if any(r.get('ld') for r in rows):
        scopes.append(('剔除上市初期', [r for r in rows if (r.get('ld') or 0) >= 60]))

    for sname, scope in scopes:
        days = by_day(scope)
        n_excl = sum(1 for r in scope if (r.get('ld') or 0) < 60)
        print('\n' + '=' * 78)
        print('样本口径：%s（%d 行，上市初期样本 %d 条）' % (sname, len(scope), n_excl))
        print('=' * 78)

        # ---------- 检验 1：十分档剂量-反应 ----------
        print('\n[检验1] 换手率十分档 → 持1日 / 持3日 / 持5日')
        print('  档位     样本      持1日中位数  持1日去极值  持3日中位数  持5日中位数')
        for factor, label in (('turnover', '换手率'), ('nr', '净额占比')):
            print('  --- %s ---' % label)
            d1 = deciles(days, factor, 'fwd1')
            d3 = deciles(days, factor, 'fwd3')
            d5 = deciles(days, factor, 'fwd5')
            for i in range(10):
                a, b, c = d1[i], d3[i], d5[i]
                if a is None:
                    print('   %2d      -' % (i + 1))
                    continue
                print('   %2d %8d %13.3f %12.3f %13.3f %13.3f' % (
                    i + 1, a['n'], a['median'], a['trim_mean'],
                    b['median'] if b else 0, c['median'] if c else 0))

    # ---------- 检验 2：剥离当日涨跌 ----------
    print('\n[检验2] 剥离当日涨跌（只在 |当日涨跌| < 1% 的子样本上重算）')
    for thr in (None, 1.0, 2.0):
        if thr is None:
            sub, label = days, '全样本'
        else:
            sub = by_day(scope, pred=lambda r, t=thr: abs(r['chg']) < t)
            label = '|涨跌|<%.0f%%' % thr
        for factor, fname in (('turnover', '换手率'), ('nr', '净额占比')):
            ics = daily_ic(sub, factor, 'fwd3')
            if not ics:
                continue
            vals = [x['ic'] for x in ics]
            ph, pv = sign_pvalue(vals)
            print('  %-12s %-10s 持3日 IC %+.4f (ICIR %+.3f, %d 天, p=%.4f)' % (
                label, fname, np.mean(vals),
                np.mean(vals) / np.std(vals) if np.std(vals) else 0, len(vals), pv))

    # ---------- 检验 3：控制流通市值 ----------
    print('\n[检验3] 控制流通市值（剥离小盘暴露）')
    for factor, fname in (('turnover', '换手率'), ('nr', '净额占比')):
        for ctrl in ([], ['mcap'], ['mcap', 'chg']):
            ics = daily_ic(days, factor, 'fwd3', controls=ctrl)
            if not ics:
                continue
            vals = [x['ic'] for x in ics]
            ph, pv = sign_pvalue(vals)
            print('  %-8s 控制 %-18s IC %+.4f (ICIR %+.3f, %d 天, p=%.4f)' % (
                fname, ','.join(ctrl) or '无', np.mean(vals),
                np.mean(vals) / np.std(vals) if np.std(vals) else 0, len(vals), pv))

    # ---------- 检验 4：分季度 / 分月 ----------
    print('\n[检验4] 分季度拆解（换手率 → 持3日 IC）')
    qmap = defaultdict(list)
    for r in scope:
        if r['fwd3'] is None:
            continue
        y, m = r['date'][:4], int(r['date'][4:6])
        qmap['%sQ%d' % (y, (m - 1) // 3 + 1)].append(r)
    for q in sorted(qmap):
        sub = by_day(qmap[q])
        ics = daily_ic(sub, 'turnover', 'fwd3')
        if not ics:
            continue
        vals = [x['ic'] for x in ics]
        ph, pv = sign_pvalue(vals)
        print('  %-8s IC %+.4f (ICIR %+.3f, %2d 天, p=%.4f)  样本 %d' % (
            q, np.mean(vals), np.mean(vals) / np.std(vals) if np.std(vals) else 0,
            len(vals), pv, len(qmap[q])))

    print('\n[检验4b] 分月拆解（换手率 → 持3日 IC）')
    mmap = defaultdict(list)
    for r in scope:
        if r['fwd3'] is None:
            continue
        mmap[r['date'][:6]].append(r)
    line = []
    for m in sorted(mmap):
        sub = by_day(mmap[m])
        ics = daily_ic(sub, 'turnover', 'fwd3')
        if not ics:
            continue
        vals = [x['ic'] for x in ics]
        line.append('%s:%+.3f(%d天)' % (m[4:], np.mean(vals), len(vals)))
    for i in range(0, len(line), 4):
        print('  ' + '  '.join(line[i:i + 4]))

    # ---------- 检验 5：多空组合的实际收益（扣成本） ----------
    print('\n[检验5] 换手率最高档 vs 最低档的多空组合（持 N 日，含成本）')
    print('  方向：<b>做多低换手档、做空高换手档</b>（换手率高 → 后续收益低）')
    print('  成本假设：双边 0.2%（佣金+印花税+滑点）')
    for target, tname in (('fwd1', '持1日'), ('fwd3', '持3日'), ('fwd5', '持5日')):
        d = deciles(days, 'turnover', target)
        if not d or d[0] is None or d[9] is None:
            continue
        for cost in (0.0, 0.2):
            # 多头=低换手档，空头=高换手档
            spread = (d[0]['median'] - d[9]['median']) - 2 * cost
            print('  %-8s 成本%.1f%%: 多空中位数差 %+.3f%% → 扣成本后 %+.3f%%' % (
                tname, cost, d[0]['median'] - d[9]['median'], spread))

    # ---------- 检验 6：与已知「涨多了跌」效应的分离 ----------
    print('\n[检验6] 换手率 IC 是否只是「当日涨跌幅」的代理')
    # 在「当日涨跌」中性化后，换手率仍能预测吗
    for factor, fname in (('turnover', '换手率'), ('nr', '净额占比')):
        ics = daily_ic(days, factor, 'fwd3', controls=['chg'])
        if not ics:
            continue
        vals = [x['ic'] for x in ics]
        ph, pv = sign_pvalue(vals)
        print('  %-8s 控制当日涨跌后 持3日 IC %+.4f (p=%.4f)' % (
            fname, np.mean(vals), pv))
    # 反向：控制换手率后，当日涨跌还有没有预测力
    ics = daily_ic(days, 'chg', 'fwd3', controls=['turnover'])
    if ics:
        vals = [x['ic'] for x in ics]
        ph, pv = sign_pvalue(vals)
        print('  %-8s 控制换手率后 持3日 IC %+.4f (p=%.4f)' % (
            '当日涨跌', np.mean(vals), pv))


if __name__ == '__main__':
    main()
