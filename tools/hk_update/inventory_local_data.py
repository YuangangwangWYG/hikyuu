# -*- coding: utf-8 -*-
"""本地数据资产盘点：每个数据文件的覆盖范围与缺口。

<b>用途</b>：定期体检本地行情数据，回答「本地到底有哪些数据、覆盖到哪天、
还缺什么」。原先这类检查散落在各个临时脚本里（且多数在 /tmp，随时会丢），
本脚本把它固化下来。

<b>检查项</b>
  1. 每个 H5 文件：表数、总行数、覆盖起止、<b>datetime 严格递增</b>、
     末端日期分布（有多少只没跟上最新）
  2. 每个 H5 文件：<b>是否有表落后于文件最新日期</b>（停更/停牌/孤儿表）
  3. 5 分钟与日线的<b>交叉一致性</b>（抽样）
  4. 指数数据的覆盖范围

用法：
    python3 tools/hk_update/inventory_local_data.py
    python3 tools/hk_update/inventory_local_data.py --cross --sample 100
"""
import argparse
import collections
import os
import sys

import h5py
import numpy as np

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'

# 市场 → (日线文件, 5min 文件, 表前缀, 日线日期除数, 5min 日期除数)
MARKETS = {
    'sh': ('sh_day.h5', 'sh_5min.h5', 'SH', 10000, 1000000),
    'sz': ('sz_day.h5', 'sz_5min.h5', 'SZ', 10000, 1000000),
    'bj': ('bj_day.h5', 'bj_5min.h5', 'BJ', 10000, 1000000),
}


def scan_h5(path, div, label):
    """扫描一个 H5 文件的覆盖情况。"""
    if not os.path.exists(path):
        print('  %-14s 文件不存在' % label)
        return None
    starts = []
    ends = []
    rows = 0
    ntab = 0
    noninc = 0
    empty = 0
    tmp_left = []
    with h5py.File(path, 'r') as f:
        if 'data' not in f:
            print('  %-14s 无 data 组' % label)
            return None
        g = f['data']
        for k in g.keys():
            if k.endswith('__tmp'):
                tmp_left.append(k)
                continue
            try:
                a = g[k][:]
            except Exception:
                continue
            n = len(a)
            if n == 0:
                empty += 1
                continue
            dt = a['datetime'].astype('int64')
            noninc += int((dt[1:] <= dt[:-1]).sum())
            starts.append(int(dt[0]) // div)
            ends.append(int(dt[-1]) // div)
            rows += n
            ntab += 1
    if not starts:
        return None
    end_dist = collections.Counter(ends).most_common(3)
    print('  %-14s 表 %4d | 行 %9d | 覆盖 %d ~ %d | 非递增 %d | 空表 %d | __tmp %d'
          % (label, ntab, rows, min(starts), max(ends), noninc, empty,
             len(tmp_left)))
    print('  %-14s 末端日期分布: %s' % ('', end_dist))
    return dict(ntab=ntab, rows=rows, lo=min(starts), hi=max(ends),
                ends=ends, noninc=noninc, tmp=tmp_left, empty=empty)


def scan_index():
    path = os.path.join(DATA, 'index_day.h5')
    if not os.path.exists(path):
        print('  %-14s 文件不存在' % 'index_day.h5')
        return
    with h5py.File(path, 'r') as f:
        g = f['data']
        for k in sorted(g.keys()):
            a = g[k][:]
            n = len(a)
            if n == 0:
                continue
            dt = a['datetime'].astype('int64') // 100
            print('  %-14s %5d 根 | %d ~ %d'
                  % (k, n, int(dt[0]), int(dt[-1])))


def cross_check(mk, sample):
    """5 分钟与日线的交叉一致性。"""
    day_f, min_f, prefix, ddiv, mdiv = MARKETS[mk]
    dp = os.path.join(DATA, day_f)
    mp = os.path.join(DATA, min_f)
    if not (os.path.exists(dp) and os.path.exists(mp)):
        return None
    import random
    random.seed(20261217)
    with h5py.File(dp, 'r') as fd, h5py.File(mp, 'r') as fm:
        gd = fd['data']
        gm = fm['data']
        daily = {}
        for k in gd.keys():
            a = gd[k][:]
            n = len(a)
            if n == 0:
                continue
            dt = a['datetime'].astype('int64')
            daily[k[2:] if len(k) > 2 else k] = {
                int(dt[i] // ddiv): (float(a['openPrice'][i]),
                                     float(a['highPrice'][i]),
                                     float(a['lowPrice'][i]),
                                     float(a['closePrice'][i]))
                for i in range(n)}
        keys = list(gm.keys())
        random.shuffle(keys)
        n_full = n_part = 0
        ok = bad = 0
        for k in keys[:sample]:
            code = k[2:] if len(k) > 2 else k
            drec = daily.get(code)
            if not drec:
                continue
            a = gm[k][:]
            dt = a['datetime'].astype('int64')
            h = a['highPrice'].astype('int64')
            low = a['lowPrice'].astype('int64')
            c = a['closePrice'].astype('int64')
            days = dt // mdiv
            for d in np.unique(days):
                m = days == d
                dr = drec.get(int(d))
                if dr is None:
                    continue
                tol = max(3.0, dr[1] * 0.01)
                cl = float(c[m][-1])
                if int(m.sum()) < 40:
                    n_part += 1
                    continue
                n_full += 1
                hi = float(h[m].max())
                lo = float(low[m].min())
                dev = max(abs(hi - dr[1]), abs(lo - dr[2]), abs(cl - dr[3]))
                if dev <= tol:
                    ok += 1
                else:
                    bad += 1
    return n_full, n_part, ok, bad


def main(argv=None):
    ap = argparse.ArgumentParser(description='本地数据资产盘点')
    ap.add_argument('--cross', action='store_true', help='做 5min 与日线的交叉校验')
    ap.add_argument('--sample', type=int, default=100)
    args = ap.parse_args(argv)

    print('=== 行情数据 ===')
    for mk in ('sh', 'sz', 'bj'):
        day_f, min_f, prefix, ddiv, mdiv = MARKETS[mk]
        print('%s:' % mk.upper())
        scan_h5(os.path.join(DATA, day_f), ddiv, '日线')
        scan_h5(os.path.join(DATA, min_f), mdiv, '5分钟')

    print('\n=== 指数数据 ===')
    scan_index()

    if args.cross:
        print('\n=== 5分钟 与 日线 交叉一致性 ===')
        for mk in ('sh', 'sz', 'bj'):
            r = cross_check(mk, args.sample)
            if not r:
                continue
            n_full, n_part, ok, bad = r
            rate = bad / n_full if n_full else 1
            verdict = 'PASS' if rate <= 0.02 else 'FAIL'
            print('  %-4s 整日样本 %6d | 一致 %6d | 不一致 %4d (%.3f%%) | '
                  '残缺日 %4d | %s'
                  % (mk.upper(), n_full, ok, bad, rate * 100, n_part, verdict))

    print('\n=== data 目录文件 ===')
    import time
    for f in sorted(os.listdir(DATA)):
        p = os.path.join(DATA, f)
        if os.path.isfile(p):
            print('  %-32s %9.1f MB  %s'
                  % (f, os.path.getsize(p) / 1e6,
                     time.strftime('%m-%d %H:%M',
                                   time.localtime(os.path.getmtime(p)))))
    return 0


if __name__ == '__main__':
    sys.exit(main())
