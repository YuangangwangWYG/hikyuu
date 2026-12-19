#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""连续两天涨停后的走势回测与买卖点信号筛选。

<b>涨停判定</b>：按各板块的涨跌幅限制（主板 10%、创业板/科创板 20%、ST 5%），
用<b>不复权</b>的收盘价与前一日收盘价比较，容忍 0.3% 的舍入误差
（交易所的涨停价按 0.01 元取整）。

<b>信号日 T0</b>：第二个涨停日（连续两板中的后一天）。此时收盘才能确认两连板。

<b>流程</b>
  1. 扫描全市场，找出连续两天涨停的样本
  2. 统计 T0 之后 1/2/3/5/10/20 日的前瞻收益分布
  3. 按候选特征分层，找出能区分后续涨跌的信号
  4. 用入选信号构造买卖规则

用法：
    python3 backtest_two_limitup.py
    python3 backtest_two_limitup.py --out /tmp/detail.csv
"""
import argparse
import os
import sys

import h5py

BASE = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
PRICE_SCALE = 1000.0
DAY_DIV = 10000
HOLDS = [1, 2, 3, 5, 10, 20]

LIMIT_MAIN = 10.0
LIMIT_GROWTH = 20.0
LIMIT_ST = 5.0
TOL = 0.3  # 涨停价取整到 0.01 元带来的容差


def limit_pct(code, name):
    if name and 'ST' in name.upper():
        return LIMIT_ST
    if code.startswith(('30', '301', '688')):
        return LIMIT_GROWTH
    return LIMIT_MAIN


def load_names():
    import sqlite3
    p = '%s/stock.db' % BASE
    out = {}
    try:
        conn = sqlite3.connect('file:%s?mode=ro' % p, uri=True)
        for row in conn.execute('select code, name from stock'):
            out[str(row[0])] = row[1] or ''
        conn.close()
    except Exception:
        pass
    return out


def load_market(market, start_dt, end_dt):
    """读取某市场的日线，返回 {code: [(dt, o, h, l, c, vol), ...]}。"""
    path = '%s/%s_day.h5' % (BASE, market)
    out = {}
    if not os.path.exists(path):
        return out
    with h5py.File(path, 'r') as f:
        for code in f['data'].keys():
            a = f['data'][code][:]
            n = len(a)
            if n == 0:
                continue
            rows = []
            for i in range(n):
                dt = int(a['datetime'][i]) // DAY_DIV
                if dt < start_dt:
                    continue
                if dt > end_dt:
                    break
                rows.append((dt,
                             float(a['openPrice'][i]) / PRICE_SCALE,
                             float(a['highPrice'][i]) / PRICE_SCALE,
                             float(a['lowPrice'][i]) / PRICE_SCALE,
                             float(a['closePrice'][i]) / PRICE_SCALE,
                             float(a['transCount'][i])))
            if rows:
                out[code[2:]] = rows
    return out


def is_limit(rows, i, lp):
    """第 i 根是否涨停（与前一根比较）。"""
    if i < 1:
        return False
    return rows[i][4] / rows[i - 1][4] - 1 >= (lp - TOL) / 100.0


def find_signals(market_data, names):
    """找出连续两天涨停的样本（T0 = 第二个涨停日）。"""
    out = []
    for code, rows in market_data.items():
        name = names.get(code, '')
        lp = limit_pct(code, name)
        n = len(rows)
        for i in range(2, n):
            if not is_limit(rows, i, lp) or not is_limit(rows, i - 1, lp):
                continue
            # 连板数：往前数连续涨停的天数
            boards = 2
            j = i - 2
            while j >= 1 and is_limit(rows, j, lp):
                boards += 1
                j -= 1
            out.append(dict(
                code=code, name=name, boards=boards,
                signal_date=rows[i][0], d0_open=rows[i][1], d0_high=rows[i][2],
                d0_low=rows[i][3], d0_close=rows[i][4], d0_vol=rows[i][5],
                d1_date=rows[i - 1][0], d1_close=rows[i - 1][4],
                bars=rows, idx=i, limit=lp))
    return out


def fwd_returns(sig, holds=HOLDS):
    """T0 之后的前瞻收益（以 T0 收盘价为基准）。"""
    rows = sig['bars']
    i = sig['idx']
    base = rows[i][4]
    res = {}
    for hd in holds:
        j = i + hd
        res[hd] = (rows[j][4] / base - 1) * 100 if (j < len(rows) and base) else None
    # T+1 的盘面
    if i + 1 < len(rows) and base:
        res['d1_open'] = (rows[i + 1][1] / base - 1) * 100
        res['d1_high'] = (rows[i + 1][2] / base - 1) * 100
        res['d1_low'] = (rows[i + 1][3] / base - 1) * 100
        res['d1_close'] = (rows[i + 1][4] / base - 1) * 100
        # T+1 的振幅（盘中能摸到的最大涨幅 / 最小回撤）
        res['d1_range'] = res['d1_high'] - res['d1_low']
    else:
        res['d1_open'] = res['d1_high'] = res['d1_low'] = None
        res['d1_close'] = res['d1_range'] = None
    return res


def print_dist(title, vals, holds=HOLDS, indent='  '):
    print()
    print('%s%s  ——  样本 %d' % (indent, title, len(vals)))
    print('%s%s' % (indent, '-' * 88))
    if not vals:
        print('%s  无样本' % indent)
        return
    print('{}  {:<8}{:>8}{:>10}{:>10}{:>10}{:>10}{:>10}'.format(
        indent, '持有', '样本', '均值%', '中位%', '胜率%', '最大%', '最小%'))
    for hd in holds:
        v = sorted(x[hd] for x in vals if x.get(hd) is not None)
        if not v:
            continue
        print('{}  {:<8}{:>8}{:>10.2f}{:>10.2f}{:>10.1f}{:>10.2f}{:>10.2f}'.format(
            indent, '{}日'.format(hd), len(v), sum(v) / len(v), v[len(v) // 2],
            len([x for x in v if x > 0]) * 100.0 / len(v), v[-1], v[0]))


def group_by(fwd, sigs, key_fn, title):
    """按 key_fn 的取值分组，比较各组的后续收益。"""
    groups = {}
    for s, f in zip(sigs, fwd):
        k = key_fn(s, f)
        groups.setdefault(k, []).append(f)
    print('\n' + '=' * 92)
    print(title)
    print('=' * 92)
    for k in sorted(groups, key=lambda x: str(x)):
        label = k if isinstance(k, str) else '%s' % (k,)
        print_dist(label, groups[k])


def main():
    ap = argparse.ArgumentParser(description='连续两天涨停后的走势回测')
    ap.add_argument('--start', default='20260101')
    ap.add_argument('--end', default='20261218')
    ap.add_argument('--markets', default='sh,sz')
    ap.add_argument('--out', default='')
    args = ap.parse_args()

    start_dt = int(args.start)
    end_dt = int(args.end)
    names = load_names()

    print('=' * 92)
    print('连续两天涨停 —— 走势回测   %s ~ %s' % (args.start, args.end))
    print('=' * 92)

    all_sig = []
    for mkt in args.markets.split(','):
        md = load_market(mkt, start_dt, end_dt)
        sigs = find_signals(md, names)
        print('%s: %d 只, 两连板样本 %d 条' % (mkt, len(md), len(sigs)))
        all_sig.extend(sigs)

    fwd = [fwd_returns(s) for s in all_sig]
    keep = [(s, f) for s, f in zip(all_sig, fwd) if f.get(3) is not None]
    sigs = [s for s, _ in keep]
    fwd = [f for _, f in keep]
    print('\n有效样本（至少有 3 日前瞻）: %d 条' % len(sigs))

    # ── 总体 ──
    print_dist('总体', fwd, indent='')

    print('\n--- T+1 盘面（相对 T0 收盘价）---')
    for k, label in (('d1_open', '开盘'), ('d1_high', '最高'),
                     ('d1_low', '最低'), ('d1_close', '收盘')):
        v = [f[k] for f in fwd if f[k] is not None]
        if v:
            print('  T+1 {:<4} 均值 {:6.2f}%  中位 {:6.2f}%  上涨占比 {:5.1f}%'.format(
                label, sum(v) / len(v), sorted(v)[len(v) // 2],
                len([x for x in v if x > 0]) * 100.0 / len(v)))

    # ── 按连板数分层 ──
    group_by(fwd, sigs, lambda s, f: ('%d连板' % s['boards']) if s['boards'] <= 3
             else '4连板以上', '按连板数分层')

    # ── 按 T+1 开盘涨跌分层 ──
    def gap_bucket(s, f):
        if f['d1_open'] is None:
            return '无数据'
        g = f['d1_open']
        if g > 3:
            return 'T+1高开>3%'
        if g > 0:
            return 'T+1高开0~3%'
        if g > -3:
            return 'T+1低开0~3%'
        return 'T+1低开>3%'
    group_by(fwd, sigs, gap_bucket, '按 T+1 开盘幅度分层（最强区分度）')

    # ── 按 T+1 盘中回撤分层 ──
    def dd_bucket(s, f):
        if f['d1_low'] is None:
            return '无数据'
        d = f['d1_low']
        if d > -2:
            return 'T+1最低>-2%'
        if d > -5:
            return 'T+1最低-2~-5%'
        return 'T+1最低<-5%'
    group_by(fwd, sigs, dd_bucket, '按 T+1 盘中回撤分层')

    # ── 按 T+1 收盘涨跌分层（收盘确认）──
    def close_bucket(s, f):
        if f['d1_close'] is None:
            return '无数据'
        c = f['d1_close']
        if c > 0:
            return 'T+1收红'
        if c > -3:
            return 'T+1收绿<3%'
        return 'T+1收绿>3%'
    group_by(fwd, sigs, close_bucket, '按 T+1 收盘涨跌分层（收盘后可确认）')

    # ── 按 T0 的量能分层 ──
    def vol_ratio(s, f):
        rows = s['bars']
        i = s['idx']
        if i < 5:
            return '无数据'
        avg5 = sum(r[5] for r in rows[i - 5:i]) / 5.0
        if avg5 <= 0:
            return '无数据'
        r = s['d0_vol'] / avg5
        if r > 2:
            return 'T0放量>2倍'
        if r > 1.3:
            return 'T0放量1.3~2倍'
        return 'T0放量<1.3倍'
    group_by(fwd, sigs, vol_ratio, '按 T0 放量倍数分层')

    # ── 按 T0 涨停的封板质量分层 ──
    def seal_quality(s, f):
        rows = s['bars']
        i = s['idx']
        rng = rows[i][2] - rows[i][3]
        if rng <= 0:
            return '无数据'
        # 收盘价在当日振幅中的位置：1 = 收在最高
        pos = (rows[i][4] - rows[i][3]) / rng
        if pos > 0.9:
            return 'T0收盘贴近最高(强)'
        if pos > 0.6:
            return 'T0收盘居中'
        return 'T0收盘贴近最低(弱)'
    group_by(fwd, sigs, seal_quality, '按 T0 封板质量分层')

    # ── 导出明细 ──
    if args.out:
        import csv
        with open(args.out, 'w', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            w.writerow(['code', 'name', 'boards', 'limit', 'signal_date', 'd1_date',
                        'd0_open', 'd0_high', 'd0_low', 'd0_close', 'd0_vol']
                       + ['fwd{}d'.format(h) for h in HOLDS]
                       + ['d1_open%', 'd1_high%', 'd1_low%', 'd1_close%'])
            for s, fw in zip(sigs, fwd):
                w.writerow([s['code'], s['name'], s['boards'], s['limit'],
                            s['signal_date'], s['d1_date'],
                            '%.3f' % s['d0_open'], '%.3f' % s['d0_high'],
                            '%.3f' % s['d0_low'], '%.3f' % s['d0_close'],
                            '%.0f' % s['d0_vol']]
                           + ['%.2f' % fw[h] if fw.get(h) is not None else ''
                              for h in HOLDS]
                           + ['%.2f' % fw[k] if fw[k] is not None else ''
                              for k in ('d1_open', 'd1_high', 'd1_low', 'd1_close')])
        print('\n明细已写入: %s' % args.out)

    return 0


if __name__ == '__main__':
    sys.exit(main())
