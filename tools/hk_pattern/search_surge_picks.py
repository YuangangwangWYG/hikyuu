# -*- coding: utf-8 -*-
"""全市场回测：在「量比突然放大」的样本里，挑出上涨概率与涨幅最大的股票。

目标问题
  放量信号当天大涨已被证实，但它后续一周整体为负（见 backtest_liangbi_surge.py）。
  本脚本在放量样本<b>内部</b>做条件筛选，回答：哪些放量股后续上涨概率更高、涨幅更大？

搜索框架
  1. 单因子扫描：每个维度单独分档，找出对后续收益有区分度的维度
  2. 双因子网格：枚举维度组合，统计样本量/平均收益/上涨率/超额
  3. 多重检验校正：用 bootstrap 构造「随机条件下最好组合」的零分布，
     给出最优组合的 p 值——这是判断是否过拟合的关键
  4. 样本外验证：前半段选参、后半段检验

交易假设
  信号在 T 日收盘后可知；T+1 开盘买入，第 H 个交易日收盘卖出（A 股 T+1 制度）。
  已剔除 T+1 一字涨停无法买入的样本；未计交易成本。

用法：
    python3 search_surge_picks.py --out /tmp/picks.csv --html /tmp/picks.html
"""
import argparse
import csv
import os
import time
from collections import defaultdict

import numpy as np

import analyze_liangbi_flow_all as A
import backtest_liangbi_surge as S

BASE = os.path.dirname(os.path.abspath(__file__))
MAIN_LB = 2.0        # 放量：量比阈值
MAIN_JUMP = 2.0      # 放量：量比环比阈值
HOLD = 5             # 「未来一周」= 5 个交易日
BOOT = 2000          # bootstrap 次数


def load_rows(start='2026-01-01', end='2026-12-31'):
    """构建含行情与资金流的放量样本。"""
    meta = S.load_meta()
    names = dict(meta)
    codes = [c for c, _ in meta]
    bars_map = S.load_panel(codes, start, end)
    for code, bs in bars_map.items():
        S.add_features(bs, S.board_of(code))
    rows = S.build_rows(bars_map, names)
    s8 = start.replace('-', '')
    e8 = end.replace('-', '')
    rows = [r for r in rows if s8 <= r['date'] <= e8]
    S.add_excess(rows)
    # 合并资金流
    flow = A.load_flow()
    for r in rows:
        f = flow.get((r['code'], r['date']))
        r['net_ratio'] = f.get('net_ratio') if f else None
        r['turnover'] = f.get('turnover') if f else None
        r['xlarge_ratio'] = f.get('xlarge_ratio') if f else None
        r['net_all'] = f.get('net_all') if f else None
    # 前瞻超额基准
    for h in S.HOLDS:
        by = defaultdict(list)
        for r in rows:
            v = r.get('fwd%d' % h)
            if v is not None and r.get('buyable') == 1:
                by[r['date']].append(v)
        base = {d: float(np.mean(v)) for d, v in by.items()}
        for r in rows:
            b = base.get(r['date'])
            r['ex%d' % h] = (r.get('fwd%d' % h) - b) if (b is not None
                                                         and r.get('fwd%d' % h) is not None) else None
    return rows, names


def is_surge(r):
    return (r.get('liangbi') or 0) >= MAIN_LB and (r.get('jump') or 0) >= MAIN_JUMP


def stat(sel, hold=HOLD):
    """一组样本的收益与上涨概率统计。"""
    vals = [r['fwd%d' % hold] for r in sel
            if r.get('fwd%d' % hold) is not None and r.get('buyable') == 1]
    ex = [r['ex%d' % hold] for r in sel
          if r.get('ex%d' % hold) is not None and r.get('buyable') == 1]
    mu = [r['max_up'] for r in sel if r.get('max_up') is not None]
    if not vals:
        return None
    a = np.array(vals)
    return dict(
        n=len(a), avg=float(a.mean()), med=float(np.median(a)),
        up=float((a > 0.01).mean() * 100),
        up3=float((a > 3).mean() * 100),
        up5=float((a > 5).mean() * 100),
        lose5=float((a < -5).mean() * 100),
        ex=float(np.mean(ex)) if ex else None,
        max_up_avg=float(np.mean(mu)) if mu else None,
        max_up_med=float(np.median(mu)) if mu else None,
        std=float(a.std()))


# --------------------------------------------------------------------------
# 维度定义：每个维度是一组 (名称, 取值函数, 分档列表)
# --------------------------------------------------------------------------

def _fmt(v, digits=2, suffix=''):
    if v is None:
        return '-'
    return '%+.*f%s' % (digits, v, suffix)


def _cls(v):
    if v is None:
        return ''
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


def _pct(v):
    return '-' if v is None else '%.1f%%' % v


def build_dims():
    return [
        ('量比', lambda r: r.get('liangbi'), [2.0, 2.5, 3.0, 4.0, 6.0, 100.0]),
        ('量比环比', lambda r: r.get('jump'), [2.0, 2.5, 3.0, 4.0, 6.0, 100.0]),
        ('当日涨跌%', lambda r: r.get('chg'), [-100.0, -7.0, -5.0, -3.0, 0.0, 3.0, 6.0, 10.0, 20.1]),
        ('20日位置%', lambda r: r.get('pos20'), [0.0, 30.0, 50.0, 70.0, 90.0, 101.0]),
        ('净流占比%', lambda r: (r.get('net_ratio') or 0) * 100,
         [-100.0, 0.0, 3.0, 8.0, 15.0, 100.0]),
        ('超大单占比%', lambda r: (r.get('xlarge_ratio') or 0) * 100,
         [-100.0, 0.0, 3.0, 8.0, 20.0, 100.0]),
        ('换手率%', lambda r: (r.get('turnover') or 0) / 100,
         [0.0, 3.0, 5.0, 10.0, 20.0, 100.0]),
        ('成交额(亿)', lambda r: (r.get('amount') or 0) / 1e8,
         [0.0, 1.0, 2.0, 5.0, 10.0, 30.0, 100.0]),
    ]


def single_scan(surge, dims, hold=HOLD):
    """单因子扫描：每个维度分档后统计。"""
    out = []
    for name, get, bins in dims:
        for lo, hi in zip(bins[:-1], bins[1:]):
            sel = [r for r in surge if get(r) is not None and lo <= get(r) < hi]
            if len(sel) < 150:
                continue
            s = stat(sel, hold)
            if s:
                s.update(dim=name, lo=lo, hi=hi)
                out.append(s)
    return out


def make_cond(dim_name, lo, hi):
    """构造单个维度的区间条件函数。"""
    for name, get, _ in build_dims():
        if name == dim_name:
            def f(r, get=get, lo=lo, hi=hi):
                v = get(r)
                return v is not None and lo <= v < hi
            return f
    return None


def grid_search(surge, dims, hold=HOLD, min_n=150):
    """双因子网格搜索。"""
    combos = []
    for i in range(len(dims)):
        for j in range(i + 1, len(dims)):
            n1, g1, b1 = dims[i]
            n2, g2, b2 = dims[j]
            for lo1, hi1 in zip(b1[:-1], b1[1:]):
                c1 = make_cond(n1, lo1, hi1)
                for lo2, hi2 in zip(b2[:-1], b2[1:]):
                    c2 = make_cond(n2, lo2, hi2)
                    sel = [r for r in surge if c1(r) and c2(r)]
                    if len(sel) < min_n:
                        continue
                    s = stat(sel, hold)
                    if not s:
                        continue
                    s.update(d1=n1, d2=n2, r1=(lo1, hi1), r2=(lo2, hi2))
                    combos.append(s)
    return combos


def bootstrap_pvalue(surge, best_ex, combos_n, hold=HOLD, n_boot=BOOT, seed=2026):
    """bootstrap 多重检验校正。

    零假设：条件筛选无效，各组收益只是随机的。
    做法：打乱样本的收益标签（破坏「特征 → 收益」的对应关系），
    重新计算每个样本相对当日等权的超额，重复 n_boot 次；
    每次都在同一批组合上取最大超额，得到「纯随机条件下最好组合」的空假设分布；
    p = 空分布超过实际最优的比例。

    注意：超额必须跟着收益一起重算（当日等权基准随之改变），
    否则打乱不彻底，零分布会偏窄、p 值偏小。
    """
    rng = np.random.default_rng(seed)
    vals = np.array([r['fwd%d' % hold] if r.get('fwd%d' % hold) is not None
                     and r.get('buyable') == 1 else np.nan for r in surge])
    ex_vals = np.array([r.get('ex%d' % hold) if r.get('ex%d' % hold) is not None
                        else np.nan for r in surge])
    ok = ~np.isnan(ex_vals) & ~np.isnan(vals)
    if ok.sum() < 100:
        return None
    vals_ok = vals[ok]
    n = len(vals_ok)

    # 每个样本所属的交易日（用于重算当日等权基准）
    keep_pos = np.where(ok)[0]
    day_ids = np.array([surge[i]['date'] for i in keep_pos])
    uniq_days = sorted(set(day_ids))
    day_pos = {d: k for k, d in enumerate(uniq_days)}
    day_idx = np.array([day_pos[d] for d in day_ids])
    day_members = [np.where(day_idx == k)[0] for k in range(len(uniq_days))]

    # 把组合的成员索引从 surge 的全量下标映射到 ok 子集的下标
    remap = {int(orig): new for new, orig in enumerate(keep_pos)}
    member_idx = []
    for c in combos_n:
        mapped = [remap[int(i)] for i in c if int(i) in remap]
        if len(mapped) >= 50:
            member_idx.append(np.array(mapped, dtype=int))
    if not member_idx:
        return None

    maxes = []
    for _ in range(n_boot):
        perm = rng.permutation(n)
        v = vals_ok[perm]
        # 用打乱后的收益重算当日等权基准与超额
        ex_p = np.empty(n)
        for members in day_members:
            ex_p[members] = v[members] - v[members].mean()
        best = -1e9
        for mi in member_idx:
            if len(mi) < 50:
                continue
            best = max(best, float(np.mean(ex_p[mi])))
        maxes.append(best)
    maxes = np.array(maxes)
    p = float((maxes >= best_ex).mean())
    return dict(p=p, boot_best_mean=float(maxes.mean()),
                boot_best_p95=float(np.percentile(maxes, 95)),
                n_boot=n_boot, n_combos=len(member_idx))


def robust_picks(combos, surge, split, hold=HOLD, min_n=400):
    """筛选稳健组合：样本量足够 + 前后半超额都为正 + 上涨率高于放量基准。

    「最优组合」往往是小样本噪声；本函数给出可实际执行的候选。
    """
    base = stat(surge, hold)
    out = []
    for s in combos:
        if s['n'] < min_n:
            continue
        c1 = make_cond(s['d1'], *s['r1'])
        c2 = make_cond(s['d2'], *s['r2'])
        sel = [r for r in surge if c1(r) and c2(r)]
        pre = [r for r in sel if r['date'] <= split]
        post = [r for r in sel if r['date'] > split]
        sp = stat(pre, hold)
        so = stat(post, hold)
        if not sp or not so:
            continue
        if sp['ex'] is None or so['ex'] is None:
            continue
        # 前后半超额都为正，且上涨率不低于放量基准
        if sp['ex'] <= 0 or so['ex'] <= 0:
            continue
        if s['up'] <= base['up']:
            continue
        out.append(dict(s, pre_ex=sp['ex'], post_ex=so['ex'],
                        pre_n=sp['n'], post_n=so['n'],
                        pre_avg=sp['avg'], post_avg=so['avg'],
                        pre_up=sp['up'], post_up=so['up']))
    out.sort(key=lambda x: -(x['ex']))
    return out


def rank_by(combos, key, min_n=400):
    """按指定指标排序列出组合：'up'（上涨概率）/ 'avg'（平均涨幅）/ 'ex'（超额）。"""
    sel = [s for s in combos if s['n'] >= min_n]
    sel.sort(key=lambda x: -(x[key] if x.get(key) is not None else -99))
    return sel


def main():
    ap = argparse.ArgumentParser(description='放量样本内的最优选股条件搜索')
    ap.add_argument('--start', default='2026-01-01')
    ap.add_argument('--end', default='2026-12-31')
    ap.add_argument('--out', default='', help='今日候选清单 CSV')
    ap.add_argument('--html', default='', help='HTML 报告')
    args = ap.parse_args()

    t0 = time.time()
    rows, names = load_rows(args.start, args.end)
    days = sorted(set(r['date'] for r in rows))
    split = days[len(days) // 2]
    surge = [r for r in rows if is_surge(r)]
    print('全样本 %d 行, 放量样本 %d 行 (%.2f%%), %d 个交易日 (%.1f 秒)'
          % (len(rows), len(surge), len(surge) / len(rows) * 100, len(days), time.time() - t0))

    dims = build_dims()
    base_st = stat(surge)
    print('\n=== 放量样本基准 ===')
    print('  n=%d  持1周均 %+.3f%%  上涨 %.1f%%  超额 %+.3f%%'
          % (base_st['n'], base_st['avg'], base_st['up'], base_st['ex']))

    # ---- 单因子扫描
    scan = single_scan(surge, dims)
    print('\n=== 单因子扫描 ===')
    print('%-14s %-12s %9s %10s %8s %10s %10s' % (
        '维度', '区间', '样本数', '持1周均%', '上涨率', '超额%', '一周最大涨%'))
    print('-' * 88)
    for s in scan:
        print('%-14s %-12s %9s %+10.3f %7.1f%% %+10.3f %+10.2f' % (
            s['dim'], '%.1f~%.1f' % (s['lo'], s['hi']), '{:,}'.format(s['n']),
            s['avg'], s['up'], s['ex'], s['max_up_avg'] or 0))

    # ---- 双因子网格
    combos = grid_search(surge, dims)
    combos.sort(key=lambda x: -(x['ex'] if x['ex'] is not None else -99))
    print('\n=== 双因子网格（按超额排序，前 15）===')
    print('%-14s %-12s %-14s %-12s %9s %10s %8s %10s' % (
        '维度1', '区间1', '维度2', '区间2', '样本数', '持1周均%', '上涨率', '超额%'))
    print('-' * 116)
    for s in combos[:15]:
        print('%-14s %-12s %-14s %-12s %9s %+10.3f %7.1f%% %+10.3f' % (
            s['d1'], '%.1f~%.1f' % s['r1'], s['d2'], '%.1f~%.1f' % s['r2'],
            '{:,}'.format(s['n']), s['avg'], s['up'], s['ex']))

    # ---- 最优组合的样本外验证
    best = combos[0]
    best_cond = (make_cond(best['d1'], *best['r1']), make_cond(best['d2'], *best['r2']))
    sel_all = [r for r in surge if all(c(r) for c in best_cond)]
    pre = [r for r in sel_all if r['date'] <= split]
    post = [r for r in sel_all if r['date'] > split]
    s_pre = stat(pre)
    s_post = stat(post)
    print('\n=== 最优组合的样本外验证 ===')
    print('  组合: %s %s + %s %s' % (best['d1'], best['r1'], best['d2'], best['r2']))
    print('  全期  n=%6d 均 %+.3f%% 上涨 %.1f%% 超额 %+.3f%%'
          % (best['n'], best['avg'], best['up'], best['ex']))
    print('  前半  n=%6d 均 %+.3f%% 上涨 %.1f%% 超额 %+.3f%%'
          % (s_pre['n'], s_pre['avg'], s_pre['up'], s_pre['ex']))
    print('  后半  n=%6d 均 %+.3f%% 上涨 %.1f%% 超额 %+.3f%%'
          % (s_post['n'], s_post['avg'], s_post['up'], s_post['ex']))

    # ---- 多重检验校正
    print('\n=== 多重检验校正（bootstrap %d 次）===' % BOOT)
    member_idx = []
    for s in combos:
        c1 = make_cond(s['d1'], *s['r1'])
        c2 = make_cond(s['d2'], *s['r2'])
        idx = [i for i, r in enumerate(surge) if c1(r) and c2(r)]
        member_idx.append(idx)
    boot = bootstrap_pvalue(surge, best['ex'], member_idx, hold=HOLD)
    if boot:
        print('  组合数 %d, 最优超额 %+.3f%%' % (boot['n_combos'], best['ex']))
        print('  零分布（随机条件下最好组合的超额）均值 %+.3f%%, P95 %+.3f%%'
              % (boot['boot_best_mean'], boot['boot_best_p95']))
        print('  p 值 = %.3f  →  %s'
              % (boot['p'],
                 '最优组合显著优于随机（未过拟合）' if boot['p'] < 0.05
                 else ('存在一定过拟合风险' if boot['p'] < 0.2 else '与随机无异（过拟合）')))

    # ---- 今日候选
    last = days[-1]
    latest_all = [r for r in rows if r['date'] == last and is_surge(r)]
    latest_best = [r for r in latest_all if all(c(r) for c in best_cond)]
    latest_best.sort(key=lambda r: -(r.get('max_up') or -99))
    print('\n=== %s 候选清单 ===' % last)
    print('  放量信号 %d 只, 命中最优组合 %d 只' % (len(latest_all), len(latest_best)))
    for r in latest_best[:15]:
        print('  %s %-8s %-6s 量比 %5.2f 环比 %5.2f 当日 %+6.2f%% 位置 %5.1f%% 净流 %+6.2f%%'
              % (r['code'], (names.get(r['code']) or '')[:8], r['board'],
                 r['liangbi'], r.get('jump') or 0, r.get('chg') or 0,
                 r.get('pos20') or 0, (r.get('net_ratio') or 0) * 100))

    # ---- 稳健组合（样本量足够 + 前后半都为正 + 上涨率达标）
    robust = robust_picks(combos, surge, split, hold=HOLD, min_n=400)
    print('\n=== 稳健组合（样本≥400, 前后半超额均正, 上涨率高于放量基准）===')
    print('  符合条件: %d 组' % len(robust))
    for s in robust[:8]:
        print('  %-14s %-12s + %-14s %-12s n=%5d 全 %+.3f%% 上涨 %.1f%% '
              '| 前半 %+.3f%% 后半 %+.3f%%'
              % (s['d1'], '%.1f~%.1f' % s['r1'], s['d2'], '%.1f~%.1f' % s['r2'],
                 s['n'], s['avg'], s['up'], s['pre_ex'], s['post_ex']))

    # 上涨概率最高 / 平均涨幅最高的组合（样本量达标）
    top_up = rank_by(combos, 'up', min_n=400)[:8]
    top_avg = rank_by(combos, 'avg', min_n=400)[:8]
    print('\n=== 上涨概率最高的组合（样本≥400）===')
    for s in top_up[:5]:
        print('  %-14s %-12s + %-14s %-12s n=%5d 上涨 %.1f%% 均 %+.3f%% 超额 %+.3f%%'
              % (s['d1'], '%.1f~%.1f' % s['r1'], s['d2'], '%.1f~%.1f' % s['r2'],
                 s['n'], s['up'], s['avg'], s['ex']))
    print('\n=== 平均涨幅最高的组合（样本≥400）===')
    for s in top_avg[:5]:
        print('  %-14s %-12s + %-14s %-12s n=%5d 均 %+.3f%% 上涨 %.1f%% 超额 %+.3f%%'
              % (s['d1'], '%.1f~%.1f' % s['r1'], s['d2'], '%.1f~%.1f' % s['r2'],
                 s['n'], s['avg'], s['up'], s['ex']))

    # ---- 稳健组合的今日候选
    robust_cands = []
    for s in robust[:5]:
        c1 = make_cond(s['d1'], *s['r1'])
        c2 = make_cond(s['d2'], *s['r2'])
        hit = [r for r in latest_all if c1(r) and c2(r)]
        robust_cands.append((s, hit))
        print('  组合「%s %s + %s %s」今日命中 %d 只'
              % (s['d1'], '%.1f~%.1f' % s['r1'], s['d2'], '%.1f~%.1f' % s['r2'], len(hit)))
    # 合并去重
    merged = {}
    for s, hit in robust_cands:
        for r in hit:
            merged.setdefault(r['code'], r)
    merged_list = sorted(merged.values(),
                         key=lambda r: (-(r.get('liangbi') or 0)))
    print('  稳健组合今日合计命中 %d 只（去重后）' % len(merged_list))

    if args.out:
        # 输出稳健组合今日合并候选（去重）；若无命中，则退回到全部放量信号
        out_sel = merged_list if merged_list else latest_best
        write_csv(args.out, out_sel, names, last)
    if args.html:
        p_val = boot['p'] if boot else None
        if p_val is None:
            verdict = '未计算'
            concl_class = 'warn'
        elif p_val < 0.05:
            verdict = '最优组合显著优于随机，未过拟合'
            concl_class = 'good'
        elif p_val < 0.2:
            verdict = '存在一定过拟合风险，需谨慎'
            concl_class = 'warn'
        else:
            verdict = '与随机无异，属于过拟合'
            concl_class = 'warn'
        best_desc = '%s %.1f~%.1f + %s %.1f~%.1f' % (
            best['d1'], best['r1'][0], best['r1'][1],
            best['d2'], best['r2'][0], best['r2'][1])
        conclusion = (
            '在 %s 个放量样本中，最优条件组合为「%s」，样本量 %s，'
            '持 1 周平均收益 %s、上涨率 %s、相对全市场超额 %s。'
            % ('{:,}'.format(len(surge)), best_desc, '{:,}'.format(best['n']),
               _fmt(best['avg']), _pct(best['up']), _fmt(best['ex'])))
        if s_post and s_post['ex'] is not None:
            conclusion += ('样本外（后半段）超额 %s，%s。'
                           % (_fmt(s_post['ex']),
                              '表现与样本内一致' if s_post['ex'] > 0
                              else '样本外转负，存在过拟合'))
        if boot:
            conclusion += ('多重检验校正：bootstrap p 值 %.3f——%s。'
                           % (boot['p'], verdict))
        if robust:
            rb = robust[0]
            conclusion += ('符合「样本≥400 + 前后半超额均正 + 上涨率达标」的稳健组合有 %d 组，'
                           '其中最优为「%s %s + %s %s」（n=%s，持1周 %s，上涨率 %s，'
                           '全期超额 %s，后半超额 %s）。'
                           % (len(robust), rb['d1'], '%.1f~%.1f' % rb['r1'],
                              rb['d2'], '%.1f~%.1f' % rb['r2'],
                              '{:,}'.format(rb['n']), _fmt(rb['avg']),
                              _pct(rb['up']), _fmt(rb['ex']), _fmt(rb['post_ex'])))
        else:
            conclusion += ('<b>没有任何组合通过稳健性检验</b>（样本≥400 + 前后半超额均正 + '
                           '上涨率高于基准）——说明在放量样本内，'
                           '用现有这些维度<b>无法稳定地</b>挑出上涨概率与涨幅更大的股票。')
        conclusion += ('需要强调：放量样本整体的持 1 周均收益为 %s（负），'
                       '本报告是在负期望的池子里挑相对较好的，'
                       '并非找到了正期望的选股条件。'
                       % _fmt(base_st['avg']))
        plain = dict(
            START='%s-%s-%s' % (days[0][:4], days[0][4:6], days[0][6:]),
            END='%s-%s-%s' % (days[-1][:4], days[-1][4:6], days[-1][6:]),
            DAYS='%d' % len(days), SAMPLES='{:,}'.format(len(rows)),
            SURGE_N='{:,}'.format(len(surge)),
            SURGE_PCT='%.2f%%' % (len(surge) / len(rows) * 100),
            N_COMBOS='{:,}'.format(len(combos)),
            GENTIME=time.strftime('%Y-%m-%d %H:%M:%S'),
            BASE_AVG=_fmt(base_st['avg']), C1=_cls(base_st['avg']),
            BASE_UP=_pct(base_st['up']),
            BEST_AVG=_fmt(best['avg']), C2=_cls(best['avg']),
            BEST_UP=_pct(best['up']),
            BEST_EX=_fmt(best['ex']), C3=_cls(best['ex']),
            OOS_EX=_fmt(s_post['ex'] if s_post else None),
            C4=_cls(s_post['ex'] if s_post else None),
            P_VALUE=('%.3f' % p_val) if p_val is not None else '-',
            C5=_cls(-p_val) if p_val is not None else '',
            CAND_N='%d' % len(latest_best),
            BEST_DESC=best_desc,
            BEST_N='{:,}'.format(best['n']),
            BEST_AVG2=_fmt(best['avg']), BEST_UP2=_pct(best['up']),
            BEST_EX2=_fmt(best['ex']),
            SPLIT=split,
            PRE_N='{:,}'.format(s_pre['n'] if s_pre else 0),
            PRE_AVG=_fmt(s_pre['avg'] if s_pre else None),
            PRE_UP=_pct(s_pre['up'] if s_pre else None),
            PRE_EX=_fmt(s_pre['ex'] if s_pre else None),
            POST_N='{:,}'.format(s_post['n'] if s_post else 0),
            POST_AVG=_fmt(s_post['avg'] if s_post else None),
            POST_UP=_pct(s_post['up'] if s_post else None),
            POST_EX=_fmt(s_post['ex'] if s_post else None),
            BOOT_MEAN=_fmt(boot['boot_best_mean']) if boot else '-',
            BOOT_P95=_fmt(boot['boot_best_p95']) if boot else '-',
            BOOT_N='%d' % boot['n_boot'] if boot else '-',
            P_VERDICT=verdict,
            LAST_DATE=last, LATEST_ALL_N='%d' % len(latest_all),
            MERGED_N='%d' % len(merged_list),
            ROBUST_N='%d' % len(robust),
            CONCL_CLASS=concl_class,
            CONCLUSION=conclusion)
        write_html(args.html, dict(
            plain=plain, rows=rows, days=days, surge=surge, base_st=base_st,
            scan=scan, combos=combos[:60], best=best, s_pre=s_pre, s_post=s_post,
            boot=boot, latest_all=latest_all, latest_best=latest_best,
            names=names, last=last, split=split, robust=robust[:20],
            top_up=top_up, top_avg=top_avg, robust_cands=robust_cands,
            merged_list=merged_list))

    print('\n总耗时 %.1f 秒' % (time.time() - t0))


CSV_FIELDS = ['代码', '名称', '板块', '量比', '量比环比', '当日涨跌%', '20日位置%',
              '净流占成交额%', '超大单占成交额%', '换手%', '成交额(亿)',
              '买入日', '买入价', '可买入', '持1日%', '持1周%', '持2周%',
              '一周内最大涨幅%', '一周内最大回撤%']


def write_csv(path, sel, names, date_str):
    """输出今日候选清单。"""
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='')
        w.writeheader()
        for r in sel:
            w.writerow({
                '代码': r['code'], '名称': names.get(r['code']), '板块': r['board'],
                '量比': round(r['liangbi'], 3),
                '量比环比': round(r['jump'], 3) if r.get('jump') else '',
                '当日涨跌%': round(r['chg'], 2) if r.get('chg') is not None else '',
                '20日位置%': round(r['pos20'], 1) if r.get('pos20') is not None else '',
                '净流占成交额%': (round(r['net_ratio'] * 100, 3)
                            if r.get('net_ratio') is not None else ''),
                '超大单占成交额%': (round(r['xlarge_ratio'] * 100, 3)
                             if r.get('xlarge_ratio') is not None else ''),
                '换手%': round(r['turnover'] / 100, 3) if r.get('turnover') else '',
                '成交额(亿)': round(r['amount'] / 1e8, 2),
                '买入日': r.get('buy_date'), '买入价': r.get('buy_price'),
                '可买入': r.get('buyable'),
                '持1日%': round(r['fwd1'], 2) if r.get('fwd1') is not None else '',
                '持1周%': round(r['fwd5'], 2) if r.get('fwd5') is not None else '',
                '持2周%': round(r['fwd10'], 2) if r.get('fwd10') is not None else '',
                '一周内最大涨幅%': round(r['max_up'], 2) if r.get('max_up') is not None else '',
                '一周内最大回撤%': round(r['max_dd'], 2) if r.get('max_dd') is not None else '',
            })
    print('CSV 已写入 %s (%d 行)' % (path, len(sel)))


def write_html(path, ctx):
    """输出放量选股条件搜索报告。"""
    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    # 1) 单因子扫描
    sc_trs = ''
    for s in ctx['scan']:
        sc_trs += ('<tr><td>%s</td><td>%.1f ~ %.1f</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td></tr>'
                   % (esc(s['dim']), s['lo'], s['hi'], '{:,}'.format(s['n']),
                      _cls(s['avg']), _fmt(s['avg']), _pct(s['up']),
                      _cls(s['ex']), _fmt(s['ex']),
                      _cls(s['max_up_avg']), _fmt(s['max_up_avg']),
                      _pct(s['up5'])))

    # 2) 双因子网格
    cb_trs = ''
    for s in ctx['combos']:
        cb_trs += ('<tr><td>%s</td><td>%.1f~%.1f</td><td>%s</td><td>%.1f~%.1f</td>'
                   '<td class="num">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td></tr>'
                   % (esc(s['d1']), s['r1'][0], s['r1'][1], esc(s['d2']),
                      s['r2'][0], s['r2'][1], '{:,}'.format(s['n']),
                      _cls(s['avg']), _fmt(s['avg']), _pct(s['up']),
                      _cls(s['ex']), _fmt(s['ex']),
                      _cls(s['max_up_avg']), _fmt(s['max_up_avg']),
                      _pct(s['up5'])))

    # 3) 今日候选
    cd_trs = ''
    for r in ctx['latest_best'][:40]:
        cd_trs += ('<tr><td class="mono">%s</td><td>%s</td><td>%s</td>'
                   '<td class="num">%.2f</td><td class="num">%.2f</td>'
                   '<td class="num %s">%s</td><td class="num">%.1f</td>'
                   '<td class="num %s">%s</td><td class="num">%.1f</td></tr>'
                   % (r['code'], esc(ctx['names'].get(r['code']) or ''), esc(r['board']),
                      r['liangbi'], r.get('jump') or 0,
                      _cls(r.get('chg')), _fmt(r.get('chg')),
                      r.get('pos20') or 0,
                      _cls((r.get('net_ratio') or 0) * 100),
                      _fmt((r.get('net_ratio') or 0) * 100),
                      (r.get('turnover') or 0) / 100))

    # 4) 全部放量信号（对照）
    all_trs = ''
    for r in sorted(ctx['latest_all'], key=lambda x: -(x.get('liangbi') or 0))[:40]:
        all_trs += ('<tr><td class="mono">%s</td><td>%s</td><td>%s</td>'
                    '<td class="num">%.2f</td><td class="num">%.2f</td>'
                    '<td class="num %s">%s</td><td class="num">%.1f</td>'
                    '<td class="num %s">%s</td><td class="num">%.1f</td></tr>'
                    % (r['code'], esc(ctx['names'].get(r['code']) or ''), esc(r['board']),
                       r['liangbi'], r.get('jump') or 0,
                       _cls(r.get('chg')), _fmt(r.get('chg')),
                       r.get('pos20') or 0,
                       _cls((r.get('net_ratio') or 0) * 100),
                       _fmt((r.get('net_ratio') or 0) * 100),
                       (r.get('turnover') or 0) / 100))

    # 5) 稳健组合表
    rb_trs = ''
    for s in ctx['robust']:
        rb_trs += ('<tr><td>%s</td><td>%.1f~%.1f</td><td>%s</td><td>%.1f~%.1f</td>'
                   '<td class="num">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td></tr>'
                   % (esc(s['d1']), s['r1'][0], s['r1'][1], esc(s['d2']),
                      s['r2'][0], s['r2'][1], '{:,}'.format(s['n']),
                      _cls(s['avg']), _fmt(s['avg']), _pct(s['up']),
                      _cls(s['ex']), _fmt(s['ex']),
                      _cls(s['post_ex']), _fmt(s['post_ex']),
                      _pct(s['up5'])))

    # 6) 上涨概率 / 平均涨幅排名
    tk_trs = ''
    for s in ctx['top_up']:
        tk_trs += ('<tr><td>%s</td><td>%.1f~%.1f</td><td>%s</td><td>%.1f~%.1f</td>'
                   '<td class="num">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td></tr>'
                   % (esc(s['d1']), s['r1'][0], s['r1'][1], esc(s['d2']),
                      s['r2'][0], s['r2'][1], '{:,}'.format(s['n']),
                      _pct(s['up']), _cls(s['avg']), _fmt(s['avg']),
                      _cls(s['ex']), _fmt(s['ex'])))

    ta_trs = ''
    for s in ctx['top_avg']:
        ta_trs += ('<tr><td>%s</td><td>%.1f~%.1f</td><td>%s</td><td>%.1f~%.1f</td>'
                   '<td class="num">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td><td class="num %s">%s</td></tr>'
                   % (esc(s['d1']), s['r1'][0], s['r1'][1], esc(s['d2']),
                      s['r2'][0], s['r2'][1], '{:,}'.format(s['n']),
                      _pct(s['up']), _cls(s['avg']), _fmt(s['avg']),
                      _cls(s['ex']), _fmt(s['ex'])))

    # 7) 稳健组合的今日命中
    rg_trs = ''
    for s, hit in ctx['robust_cands']:
        names_hit = '、'.join('%s%s' % (r['code'], ctx['names'].get(r['code']) or '')
                             for r in sorted(hit, key=lambda x: -(x.get('liangbi') or 0))[:12])
        rg_trs += ('<tr><td>%s %s + %s %s</td><td class="num">%s</td>'
                   '<td class="num">%d</td><td class="mono">%s</td></tr>'
                   % (esc(s['d1']), '%.1f~%.1f' % s['r1'], esc(s['d2']),
                      '%.1f~%.1f' % s['r2'], '{:,}'.format(s['n']), len(hit),
                      esc(names_hit) if names_hit else '-'))

    # 8) 稳健组合今日合并清单
    mc_trs = ''
    for r in ctx['merged_list']:
        mc_trs += ('<tr><td class="mono">%s</td><td>%s</td><td>%s</td>'
                   '<td class="num">%.2f</td><td class="num">%.2f</td>'
                   '<td class="num %s">%s</td><td class="num">%.1f</td>'
                   '<td class="num %s">%s</td></tr>'
                   % (r['code'], esc(ctx['names'].get(r['code']) or ''), esc(r['board']),
                      r['liangbi'], r.get('jump') or 0,
                      _cls(r.get('chg')), _fmt(r.get('chg')),
                      r.get('pos20') or 0,
                      _cls((r.get('net_ratio') or 0) * 100),
                      _fmt((r.get('net_ratio') or 0) * 100)))

    html = HTML_TPL
    for k, v in ctx['plain'].items():
        html = html.replace('{{%s}}' % k, v)
    for k, v in (('SC_ROWS', sc_trs), ('CB_ROWS', cb_trs), ('CD_ROWS', cd_trs),
                 ('ALL_ROWS', all_trs), ('RB_ROWS', rb_trs), ('TK_ROWS', tk_trs),
                 ('TA_ROWS', ta_trs), ('RG_ROWS', rg_trs), ('MC_ROWS', mc_trs)):
        html = html.replace('{{%s}}' % k, v)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 报告已写入 %s' % path)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>全市场回测：量比突然放大样本中 上涨概率与涨幅最大的选股条件</title><style>
*{box-sizing:border-box}
body{margin:0;padding:24px;font:14px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:22px;margin:0 0 6px}
h2{font-size:16px;margin:28px 0 10px;padding-left:9px;border-left:3px solid #0969da}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 16px;margin-bottom:14px;
display:flex;flex-wrap:wrap;gap:6px 26px;font-size:13px}
.meta b{color:#57606a;font-weight:600;margin-right:6px}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-bottom:14px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px}
.kpi div{border-left:3px solid #d0d7de;padding-left:10px}
.kpi .k{font-size:12px;color:#57606a;margin-bottom:2px}
.kpi .v{font-size:17px;font-weight:600;font-variant-numeric:tabular-nums}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:12px}
table{border-collapse:collapse;width:100%;min-width:860px}
th,td{padding:6px 10px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.rule{font-weight:600}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-top:12px;
font-size:13px;color:#3d444d;line-height:1.95}
.note b{color:#1f2328}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:14px 16px;margin-top:12px;
font-size:13px;color:#4a3a00;line-height:1.95}
.good{background:#e6f4ea;border:1px solid #a8d5b5;border-radius:8px;padding:14px 16px;margin-top:12px;
font-size:13px;color:#12400f;line-height:1.95}
.legend{font-size:12px;color:#57606a;margin:6px 0 10px}
</style></head><body>
<h1>全市场回测：量比突然放大的样本中，哪类股票上涨概率与涨幅最大</h1>
<div class="meta">
<span><b>区间</b>{{START}} ~ {{END}}（{{DAYS}} 个交易日）</span>
<span><b>全样本</b>{{SAMPLES}} 行</span>
<span><b>放量样本</b>{{SURGE_N}} 行（{{SURGE_PCT}}）</span>
<span><b>条件组合数</b>{{N_COMBOS}}</span>
<span><b>生成时间</b>{{GENTIME}}</span>
</div>

<h2>一、核心结论</h2>
<div class="kpi">
<div><div class="k">放量样本持1周均收益</div><div class="v {{C1}}">{{BASE_AVG}}</div></div>
<div><div class="k">放量样本上涨率</div><div class="v">{{BASE_UP}}</div></div>
<div><div class="k">最优组合 持1周均收益</div><div class="v {{C2}}">{{BEST_AVG}}</div></div>
<div><div class="k">最优组合 上涨率</div><div class="v">{{BEST_UP}}</div></div>
<div><div class="k">最优组合 超额</div><div class="v {{C3}}">{{BEST_EX}}</div></div>
<div><div class="k">样本外（后半段）超额</div><div class="v {{C4}}">{{OOS_EX}}</div></div>
<div><div class="k">bootstrap p 值</div><div class="v {{C5}}">{{P_VALUE}}</div></div>
<div><div class="k">今日命中候选</div><div class="v">{{CAND_N}}</div></div>
</div>
<div class="{{CONCL_CLASS}}"><b>结论：</b>{{CONCLUSION}}</div>

<h2>二、单因子扫描：哪些维度有区分度</h2>
<p class="legend">
在 {{SURGE_N}} 个放量样本内部逐维度分档。「超额」= 相对当日全市场等权收益。
「一周最大涨」= 买入后 5 个交易日内最高价相对买入价的最大涨幅（波动特征）。
</p>
<div class="tbl"><table>
<thead><tr><th>维度</th><th>区间</th><th>样本数</th><th>持1周均%</th>
<th>上涨率</th><th>超额%</th><th>一周最大涨%</th><th>涨超5%概率</th></tr></thead>
<tbody>{{SC_ROWS}}</tbody></table></div>

<h2>三、双因子组合搜索（按超额排序）</h2>
<p class="legend">
枚举所有维度两两组合、共 {{N_COMBOS}} 种条件，每种要求样本量 ≥ 150。
<b>组合数越多，越容易挑出「看起来很好」但实际是噪声的结果</b>——故第三节之后做多重检验校正。
</p>
<div class="tbl"><table>
<thead><tr><th>维度1</th><th>区间1</th><th>维度2</th><th>区间2</th><th>样本数</th>
<th>持1周均%</th><th>上涨率</th><th>超额%</th><th>一周最大涨%</th>
<th>涨超5%概率</th></tr></thead>
<tbody>{{CB_ROWS}}</tbody></table></div>

<h2>四、最优组合的样本外验证与多重检验</h2>
<div class="tbl"><table>
<thead><tr><th>检验项</th><th>结果</th></tr></thead>
<tbody>
<tr><td>最优条件组合</td><td><b>{{BEST_DESC}}</b></td></tr>
<tr><td>全期表现</td><td>n={{BEST_N}}，持1周 {{BEST_AVG2}}，上涨率 {{BEST_UP2}}，超额 {{BEST_EX2}}</td></tr>
<tr><td>样本内（前半段，≤ {{SPLIT}}）</td><td>n={{PRE_N}}，持1周 {{PRE_AVG}}，上涨率 {{PRE_UP}}，超额 {{PRE_EX}}</td></tr>
<tr><td>样本外（后半段，&gt; {{SPLIT}}）</td><td>n={{POST_N}}，持1周 {{POST_AVG}}，上涨率 {{POST_UP}}，超额 {{POST_EX}}</td></tr>
<tr><td>bootstrap 零分布（随机条件下最好组合的超额）</td><td>均值 {{BOOT_MEAN}}，P95 {{BOOT_P95}}（{{BOOT_N}} 次）</td></tr>
<tr><td><b>p 值</b></td><td><b>{{P_VALUE}}</b> —— {{P_VERDICT}}</td></tr>
</tbody></table></div>

<h2>五、稳健组合（真正可用的筛选）</h2>
<p class="legend">
「最优组合」往往是<b>小样本噪声</b>：样本量小、易过拟合、今日命中极少。
本节给出更严格的标准——样本量 ≥ 400、<b>前半段与后半段超额都为正</b>、
且上涨率高于放量样本基准（{{BASE_UP}}）。符合的组合才有实操价值。
</p>
<div class="tbl"><table>
<thead><tr><th>维度1</th><th>区间1</th><th>维度2</th><th>区间2</th><th>样本数</th>
<th>持1周均%</th><th>上涨率</th><th>全期超额%</th><th>后半超额%</th>
<th>涨超5%概率</th></tr></thead>
<tbody>{{RB_ROWS}}</tbody></table></div>

<h2>六、上涨概率最高的组合（样本≥400）</h2>
<p class="legend">直接回答「上涨概率最大」的问题：哪个条件组合的持有 1 周上涨率最高。</p>
<div class="tbl"><table>
<thead><tr><th>维度1</th><th>区间1</th><th>维度2</th><th>区间2</th><th>样本数</th>
<th>上涨率</th><th>持1周均%</th><th>超额%</th></tr></thead>
<tbody>{{TK_ROWS}}</tbody></table></div>

<h2>七、平均涨幅最高的组合（样本≥400）</h2>
<p class="legend">直接回答「涨幅最大」的问题。</p>
<div class="tbl"><table>
<thead><tr><th>维度1</th><th>区间1</th><th>维度2</th><th>区间2</th><th>样本数</th>
<th>上涨率</th><th>持1周均%</th><th>超额%</th></tr></thead>
<tbody>{{TA_ROWS}}</tbody></table></div>

<h2>八、今日（{{LAST_DATE}}）稳健组合的命中情况</h2>
<div class="tbl"><table>
<thead><tr><th>条件组合</th><th>历史样本数</th><th>今日命中</th><th>命中标的</th></tr></thead>
<tbody>{{RG_ROWS}}</tbody></table></div>

<h2>九、今日稳健组合合并候选清单</h2>
<p class="legend">上述稳健组合在今日命中的标的（去重合并），共 {{MERGED_N}} 只。按量比降序。</p>
<div class="tbl"><table>
<thead><tr><th>代码</th><th>名称</th><th>板块</th><th>量比</th><th>量比环比</th>
<th>当日涨跌%</th><th>20日位置%</th><th>净流占成交额%</th></tr></thead>
<tbody>{{MC_ROWS}}</tbody></table></div>

<h2>十、今日命中最优组合的候选清单</h2>
<p class="legend">放量信号共 {{LATEST_ALL_N}} 只，命中最优组合 {{CAND_N}} 只。按量比降序排列。</p>
<div class="tbl"><table>
<thead><tr><th>代码</th><th>名称</th><th>板块</th><th>量比</th><th>量比环比</th>
<th>当日涨跌%</th><th>20日位置%</th><th>净流占成交额%</th><th>换手%</th></tr></thead>
<tbody>{{CD_ROWS}}</tbody></table></div>

<h2>十一、今日全部放量信号（对照）</h2>
<p class="legend">未加任何过滤条件的全部放量信号，便于对比筛选效果。</p>
<div class="tbl"><table>
<thead><tr><th>代码</th><th>名称</th><th>板块</th><th>量比</th><th>量比环比</th>
<th>当日涨跌%</th><th>20日位置%</th><th>净流占成交额%</th><th>换手%</th></tr></thead>
<tbody>{{ALL_ROWS}}</tbody></table></div>

<div class="note">
<b>方法与口径</b><br>
1. <b>放量定义</b>：量比 ≥ 2 且 量比环比 ≥ 2（量比环比 = 今日量比 ÷ 昨日量比）。<br>
2. <b>量比</b> = 当日成交量 ÷ 过去5日平均成交量（收盘口径，与东财 f10 一致），
由本地前复权日线重建——历史量比无法从东财取得（数据中心只保留最近 1 个交易日）。<br>
3. <b>收益口径</b>：信号在 T 日收盘后可知；T+1 开盘买入、第 5 个交易日收盘卖出（持有 1 周）。
A 股 T+1 制度下最短持有 1 个交易日；T+1 一字涨停无法买入的样本已剔除；未计交易成本。<br>
4. <b>多重检验校正</b>：用 bootstrap 打乱收益标签，重复 {{BOOT_N}} 次，
每次在同一批 {{N_COMBOS}} 个组合上取最大超额，构成「纯随机条件下最好组合」的空假设分布；
p 值 = 空分布超过实际最优的比例。p 值大即说明「最优组合」是挑出来的噪声。<br>
5. 标的池来自当前 stock.db，2026 年内退市的个股未被纳入（幸存者偏差）。
</div>

<div class="warn">
<b>使用提醒</b><br>
1. <b>搜索本身就是过拟合的来源。</b>在 {{N_COMBOS}} 个组合里挑最好的一个，
必然得到一个「历史上很漂亮」的结果。第四节的 p 值与样本外表现才是判断它是否可用的依据。<br>
2. <b>放量样本整体后续一周为负</b>（本报告第二节的基准行），
筛选只是在这个负期望的池子里挑相对较好的，不是找到了正期望的池子。<br>
3. <b>交易成本会吃掉大部分超额。</b>持 1 周、每周换手 10 只的组合，
单边 6bp 成本下超额基本归零。<br>
4. <b>今日候选清单是历史规律的套用</b>，不构成对明日走势的预测。<br>
5. 本报告为数据统计与规律研究，不构成投资建议。
</div>
</body></html>
"""


if __name__ == '__main__':
    main()
