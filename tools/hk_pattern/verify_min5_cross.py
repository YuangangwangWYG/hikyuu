# -*- coding: utf-8 -*-
"""5 分钟与日线的一致性交叉校验（可复用于任意市场的 *_5min.h5）。

用法：
    python3 tools/hk_pattern/verify_min5_cross.py --markets sz sh bj --sample 200
"""
import argparse
import os
import sys

import h5py
import numpy as np

BASE = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
DAY_DIV = 1000000      # 5min datetime(14位) → 交易日
FULL_DAY_BARS = 40     # 完整交易日的 5min bar 数下限


def load_daily(mk):
    path = '%s/%s_day.h5' % (BASE, mk)
    out = {}
    if not os.path.exists(path):
        return out
    with h5py.File(path, 'r') as f:
        g = f['data']
        for k in g.keys():
            a = g[k][:]
            n = len(a)
            if n == 0:
                continue
            dt = a['datetime'].astype('int64')
            code = k[2:] if len(k) > 2 else k
            out[code] = {
                int(dt[i] // 10000): (float(a['openPrice'][i]),
                                      float(a['highPrice'][i]),
                                      float(a['lowPrice'][i]),
                                      float(a['closePrice'][i]))
                for i in range(n)}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description='5min 与日线交叉校验')
    ap.add_argument('--markets', nargs='+', default=['sz', 'sh'])
    ap.add_argument('--sample', type=int, default=200)
    args = ap.parse_args(argv)

    import random
    rc = 0
    for mk in args.markets:
        p5 = '%s/%s_5min.h5' % (BASE, mk)
        if not os.path.exists(p5):
            print('%s: 无 5min 文件' % mk)
            continue
        daily = load_daily(mk)
        if not daily:
            print('%s: 无日线文件，跳过' % mk)
            continue
        random.seed(20261217)
        with h5py.File(p5, 'r') as f:
            g = f['data']
            keys = list(g.keys())
            random.shuffle(keys)
            picks = keys[:args.sample]
            n_full = n_part = 0
            ok_hi = ok_lo = ok_cl = 0
            bad_hi = bad_lo = bad_cl = 0
            ok_part = 0
            worst = 0.0
            for k in picks:
                code = k[2:]
                drec = daily.get(code)
                if not drec:
                    continue
                a = g[k][:]
                dt = a['datetime'].astype('int64')
                h = a['highPrice'].astype('int64')
                low = a['lowPrice'].astype('int64')
                c = a['closePrice'].astype('int64')
                days = dt // DAY_DIV
                for d in np.unique(days):
                    m = days == d
                    dr = drec.get(int(d))
                    if dr is None:
                        continue
                    nb = int(m.sum())
                    hi = float(h[m].max())
                    lo = float(low[m].min())
                    cl = float(c[m][-1])
                    tol = max(3.0, dr[1] * 0.01)
                    if nb < FULL_DAY_BARS:
                        # 残缺日（新浪 5000 根截断边界）：只校验收盘价
                        n_part += 1
                        if abs(cl - dr[3]) <= tol:
                            ok_part += 1
                        continue
                    n_full += 1
                    dh = abs(hi - dr[1])
                    dl = abs(lo - dr[2])
                    dc = abs(cl - dr[3])
                    worst = max(worst, dh, dl, dc)
                    ok_hi += dh <= tol
                    ok_lo += dl <= tol
                    ok_cl += dc <= tol
                    bad_hi += dh > tol
                    bad_lo += dl > tol
                    bad_cl += dc > tol
        print('=== %s ===' % mk)
        print('  整日样本 %d 个：最高价一致 %d | 最低价一致 %d | 收盘价一致 %d'
              '（最大偏差 %.2f）'
              % (n_full, ok_hi, ok_lo, ok_cl, worst))
        if n_part:
            print('  残缺日 %d 个：收盘价一致 %d' % (n_part, ok_part))
        bad_total = bad_hi + bad_lo + bad_cl
        tot = n_full * 3
        rate = bad_total / tot if tot else 1
        if rate <= 0.02:
            print('  PASS 不一致率 %.3f%%（阈值 2%%）' % (rate * 100))
        else:
            print('  FAIL 不一致率 %.3f%%（阈值 2%%）' % (rate * 100))
            rc = 1
    return rc


if __name__ == '__main__':
    sys.exit(main())
