# -*- coding: utf-8 -*-
"""5 分钟历史补刷的结果校验。

<b>校验项</b>（全部通过才算补刷成功）：
  1. <b>datetime 严格递增</b>：每张表都不许出现非递增（补历史段最容易踩这个坑）。
  2. <b>无遗留临时表</b>：补刷用「临时表 → 删原表 → 重命名」，中断会留下 `__tmp`。
  3. <b>字段无错位</b>：open/high/low/close 必须为正且满足 low <= min(o,c) <= max(o,c) <= high。
  4. <b>单位自洽</b>：成交额(千元) 与 收盘价(元) × 成交量 的量级关系一致。
  5. <b>与日线交叉</b>：用 5 分钟的当日最高/最低/收盘 与日线的 high/low/close 比对。
  6. <b>覆盖度统计</b>：各表的起始日期分布、交易日数、每日 bar 数。

<b>性能</b>：全程用 numpy 向量化读整列，14M 行约 1 分钟（逐行 h5py 访问会慢 20 倍）。

用法：
    python3 tools/hk_pattern/verify_min5_backfill.py [--markets sz sh] [--sample 400]
"""
import argparse
import collections
import os
import sys

import h5py
import numpy as np

BASE = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'

PRICE_SCALE = 1000.0
AMOUNT_SCALE = 1e3      # 5min transAmount 单位是千元
VOL_SCALE = 10000.0     # 5min transCount 单位是股/10000
DAY_DIV = 1000000       # 5min datetime(14位) → 交易日
FULL_DAY_BARS = 40      # 一个完整交易日的 5min bar 数（48 根，尾盘边界取 40）
LEGACY_CUT = 20260929  # 本地 5min 原有数据的起始日（此前的为补刷段）


def load_daily(mk):
    """读日线，返回 {code: {date: (open, high, low, close, amount, volume)}}。

    日线 datetime 是 12 位 YYYYMMDDHHMM，取 //10000 得交易日。
    """
    path = '%s/%s_day.h5' % (BASE, mk)
    if not os.path.exists(path):
        return {}
    out = {}
    with h5py.File(path, 'r') as f:
        if 'data' not in f:
            return {}
        g = f['data']
        for k in g.keys():
            t = g[k]
            n = len(t)
            if n == 0:
                continue
            arr = t[:]
            code = k[2:] if len(k) > 2 else k
            d = arr['datetime'].astype('int64') // 10000
            out[code] = {
                int(d[i]): (float(arr['openPrice'][i]), float(arr['highPrice'][i]),
                            float(arr['lowPrice'][i]), float(arr['closePrice'][i]),
                            float(arr['transAmount'][i]), float(arr['transCount'][i]))
                for i in range(n)}
    return out


def check_table(tbl, cut=LEGACY_CUT):
    """检查单张表，返回 (problems, days 数组, 分段统计)。

    分段统计把「补刷段」（datetime < cut）与「原有段」分开，
    因为两段的成交额口径不同（新浪真实额 vs 东财估算额）。
    """
    problems = []
    arr = tbl[:]
    n = len(arr)
    if n == 0:
        return ['空表'], None, None

    dt = arr['datetime'].astype('int64')
    o = arr['openPrice'].astype('int64')
    h = arr['highPrice'].astype('int64')
    low = arr['lowPrice'].astype('int64')
    c = arr['closePrice'].astype('int64')
    v = arr['transCount'].astype('int64')
    a = arr['transAmount'].astype('int64')

    # 1) 严格递增
    noninc = int((dt[1:] <= dt[:-1]).sum())
    if noninc:
        problems.append('datetime 非递增 %d 处' % noninc)

    # 3) 字段错位：0 < low <= min(o,c) <= max(o,c) <= high
    bad_ohlc = int(((low <= 0) | (low > np.minimum(o, c)) |
                    (h < np.maximum(o, c)) | (o <= 0) | (c <= 0)).sum())
    if bad_ohlc:
        problems.append('OHLC 关系异常 %d 处' % bad_ohlc)

    # 4) 单位自洽：成交额(元) ≈ 收盘价(元) × 成交量(股)。
    # <b>容差要随成交量放大</b>：成交量存的是「股/10000」的整数，
    # 最小刻度 1 万股；1 万股 × 20 元 = 20 万元的取整误差，
    # 对小成交量 bar 的相对误差可达 50%。
    # <b>另一个来源</b>：本地 5 分钟的成交额有两个口径 ——
    #   补刷段（新浪）用真实成交额；原有段（东财）是 close×volume 的估算。
    # 后者与「收盘价×成交量」有系统性小偏差（实测中位相对偏离 0.4%），
    # 且 bar 内实际成交价≠收盘价，故给 2% 的相对容差。
    amt_yuan = a.astype('float64') * AMOUNT_SCALE
    vol_share = v.astype('float64') * VOL_SCALE
    px = c.astype('float64') / PRICE_SCALE
    ok = vol_share > 0
    seg = None
    if ok.any():
        expect = px[ok] * vol_share[ok]
        tol = px[ok] * (VOL_SCALE / 2.0) + expect * 0.02
        bad = np.abs(amt_yuan[ok] - expect) > tol
        is_new = (dt[ok] // DAY_DIV) < cut
        seg = dict(
            new_n=int(is_new.sum()), new_bad=int((bad & is_new).sum()),
            old_n=int((~is_new).sum()), old_bad=int((bad & ~is_new).sum()))
        if bad.sum() / int(ok.sum()) > 0.05:
            problems.append('成交额与量价不自洽 %d/%d' % (int(bad.sum()), int(ok.sum())))

    return problems, dt // DAY_DIV, seg


def main(argv=None):
    ap = argparse.ArgumentParser(description='5 分钟补刷结果校验')
    ap.add_argument('--markets', nargs='+', default=['sz', 'sh'])
    ap.add_argument('--sample', type=int, default=400, help='与日线交叉校验的样本数')
    args = ap.parse_args(argv)

    rc = 0
    summary = []
    for mk in args.markets:
        path = '%s/%s_5min.h5' % (BASE, mk)
        if not os.path.exists(path):
            print('FAIL %s: 文件不存在' % mk)
            rc = 1
            continue

        print('=== %s ===' % mk, flush=True)
        n_table = 0
        n_total_rows = 0
        n_bad_inc = 0
        n_bad_ohlc = 0
        n_bad_amt = 0
        n_empty = 0
        n_read_err = 0
        seg_new_n = seg_new_bad = seg_old_n = seg_old_bad = 0
        tmp_left = []
        first_days = collections.Counter()
        day_counts = collections.Counter()
        bars_per_day = collections.Counter()
        codes = []
        start_days = []

        with h5py.File(path, 'r') as f:
            g = f['data']
            keys = list(g.keys())
            for k in keys:
                if k.endswith('__tmp'):
                    tmp_left.append(k)
                    continue
                try:
                    tbl = g[k]
                    n = len(tbl)
                    if n == 0:
                        n_empty += 1
                        continue
                    problems, days, seg = check_table(tbl)
                except Exception as e:
                    n_read_err += 1
                    print('  读取失败 %s: %s' % (k, e))
                    continue
                n_table += 1
                n_total_rows += n
                if seg:
                    seg_new_n += seg['new_n']
                    seg_new_bad += seg['new_bad']
                    seg_old_n += seg['old_n']
                    seg_old_bad += seg['old_bad']
                for p in problems:
                    if '非递增' in p:
                        n_bad_inc += 1
                    elif 'OHLC' in p:
                        n_bad_ohlc += 1
                    elif '成交额' in p:
                        n_bad_amt += 1
                if days is not None and len(days):
                    udays = np.unique(days)
                    first_days[int(udays[0])] += 1
                    start_days.append(int(udays[0]))
                    day_counts[len(udays)] += 1
                    uc, cnt = np.unique(days, return_counts=True)
                    for x in cnt:
                        bars_per_day[int(x)] += 1
                    codes.append(k)

        print('  表数 %d | 总行数 %d | 空表 %d | 读取失败 %d'
              % (n_table, n_total_rows, n_empty, n_read_err))
        print('  datetime 非递增的表: %d | OHLC 异常的表: %d | 成交额不自洽的表: %d'
              % (n_bad_inc, n_bad_ohlc, n_bad_amt))
        if tmp_left:
            print('  FAIL 遗留临时表: %s' % tmp_left)
            rc = 1
        else:
            print('  PASS 无遗留临时表')

        if start_days:
            sd = sorted(start_days)
            print('  起始日期：最早 %d | 中位数 %d | 最晚 %d'
                  % (sd[0], sd[len(sd) // 2], sd[-1]))
            print('  起始日期分布（前 6）: %s' % sorted(first_days.items())[:6])
            print('  每表交易日数分布（前 6）: %s' % sorted(day_counts.items())[:6])
            print('  每日 bar 数分布（前 6）: %s' % sorted(bars_per_day.items())[:6])

        if n_bad_inc:
            print('  FAIL 有 %d 张表 datetime 非递增' % n_bad_inc)
            rc = 1
        else:
            print('  PASS 全部表 datetime 严格递增')
        if n_bad_ohlc:
            print('  FAIL 有 %d 张表 OHLC 关系异常' % n_bad_ohlc)
            rc = 1
        else:
            print('  PASS 全部表 OHLC 关系正常')
        if n_bad_amt:
            print('  WARN 有 %d 张表成交额与量价不自洽（多为原有段，见下）' % n_bad_amt)
        else:
            print('  PASS 全部表成交额与量价自洽')
        # 分段看：补刷段（新浪真实成交额）与原有段（东财估算额）分开统计。
        # 判定以<b>补刷段</b>为准 —— 那是我们本次写入的数据；
        # 原有段的偏差是东财估算额固有的，不应算作本次补刷的问题。
        if seg_new_n + seg_old_n:
            print('  成交额口径分段：补刷段 %d/%d 不自洽 (%.3f%%) | '
                  '原有段 %d/%d 不自洽 (%.3f%%)'
                  % (seg_new_bad, seg_new_n, seg_new_bad / max(seg_new_n, 1) * 100,
                     seg_old_bad, seg_old_n, seg_old_bad / max(seg_old_n, 1) * 100))
            print('  （两段口径不同：补刷段用新浪真实成交额，原有段是东财的 '
                  'close×volume 估算）')
            new_rate = seg_new_bad / max(seg_new_n, 1)
            if new_rate > 0.02:
                print('  FAIL 补刷段成交额不自洽率 %.3f%% 超阈值 2%%' % (new_rate * 100))
                rc = 1
            else:
                print('  PASS 补刷段成交额自洽')

        # 5) 与日线交叉
        daily = load_daily(mk)
        if not daily:
            print('  SKIP 无日线数据，跳过交叉校验')
        else:
            import random
            random.seed(20261217)
            picks = codes[:]
            random.shuffle(picks)
            picks = picks[:args.sample]
            n_day = 0
            n_hi = 0
            n_lo = 0
            n_cl = 0
            n_partial = 0
            n_partial_ok = 0
            bad_hi = bad_lo = bad_cl = 0
            worst_hi = worst_lo = worst_cl = 0.0
            with h5py.File(path, 'r') as f:
                g = f['data']
                for k in picks:
                    code = k[2:]
                    drec = daily.get(code)
                    if not drec:
                        continue
                    arr = g[k][:]
                    dt = arr['datetime'].astype('int64')
                    h = arr['highPrice'].astype('int64')
                    low = arr['lowPrice'].astype('int64')
                    c = arr['closePrice'].astype('int64')
                    days = dt // DAY_DIV
                    udays = np.unique(days)
                    for d in udays:
                        m = days == d
                        dr = drec.get(int(d))
                        if dr is None:
                            continue
                        nbars = int(m.sum())
                        hi5 = float(h[m].max())
                        lo5 = float(low[m].min())
                        cl5 = float(c[m][-1])
                        # <b>整日才比</b>：新浪 5min 接口按 5000 根截断，
                        # 截断边界那一日只有半天的 bar，最高/最低必然对不上，
                        # 但<b>收盘价仍然一致</b>（那天的最后一根就是收盘）。
                        # 故整日样本才校验 high/low，末日 bar 的收盘价单独校验。
                        if nbars < FULL_DAY_BARS:
                            n_partial += 1
                            if abs(cl5 - dr[3]) <= max(3.0, dr[1] * 0.01):
                                n_partial_ok += 1
                            continue
                        n_day += 1
                        # 日线是前复权，5min 也是前复权；容差 1%（价格上限 3 分）
                        tol = max(3.0, dr[1] * 0.01)
                        dh = abs(hi5 - dr[1])
                        dl = abs(lo5 - dr[2])
                        dc = abs(cl5 - dr[3])
                        worst_hi = max(worst_hi, dh)
                        worst_lo = max(worst_lo, dl)
                        worst_cl = max(worst_cl, dc)
                        if dh > tol:
                            bad_hi += 1
                        else:
                            n_hi += 1
                        if dl > tol:
                            bad_lo += 1
                        else:
                            n_lo += 1
                        if dc > tol:
                            bad_cl += 1
                        else:
                            n_cl += 1
            print('  交叉校验：%d 只股票 / %d 个整日样本 / %d 个残缺日'
                  % (len(picks), n_day, n_partial))
            print('    最高价一致 %d/%d（最大偏差 %.2f）' % (n_hi, n_day, worst_hi))
            print('    最低价一致 %d/%d（最大偏差 %.2f）' % (n_lo, n_day, worst_lo))
            print('    收盘价一致 %d/%d（最大偏差 %.2f）' % (n_cl, n_day, worst_cl))
            if n_partial:
                print('    残缺日收盘价一致 %d/%d（新浪 5000 根截断边界，'
                      '最高/最低不参与校验）' % (n_partial_ok, n_partial))
            if n_day >= 20:
                if (bad_hi / n_day > 0.02 or bad_lo / n_day > 0.02
                        or bad_cl / n_day > 0.02):
                    print('  FAIL 与日线交叉偏差过大')
                    rc = 1
                else:
                    print('  PASS 与日线交叉一致')
            else:
                print('  SKIP 日线交叉样本不足')

        summary.append((mk, n_table, n_total_rows))

    print()
    print('总表数 %d，总行数 %d' % (sum(s[1] for s in summary),
                             sum(s[2] for s in summary)))
    return rc


if __name__ == '__main__':
    sys.exit(main())
