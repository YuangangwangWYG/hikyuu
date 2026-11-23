# -*- coding: utf-8 -*-
"""本地 hikyuu 数据体检：创业板 + 科创板覆盖度与完整性。

检查项：
  1. stock.db 中的 20cm 股票 vs HDF5 中实际有数据的股票（缺失清单）
  2. 每只股票的数据条数与起止日期（判断是否有截断）
  3. 数据日期的连续性（缺失的交易日）
  4. 尾��日期分布（各股票最后更新到哪天）
"""
import sqlite3
import h5py
import numpy as np
from collections import Counter

DB = '/Users/whyszsy/CodeBuddy/hikyuu-project/data/stock.db'
DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
HOLDS = ('sz_day.h5', 'SZ30'), ('sh_day.h5', 'SH688')


def load_dates(path, prefix):
    """返回 {code: (nrows, first_date, last_date)} 与全市场日期集合"""
    f = h5py.File(path, 'r')
    d = f['data']
    out = {}
    alldates = set()
    for k in d.keys():
        if not k.startswith(prefix):
            continue
        ds = d[k]
        n = ds.shape[0]
        if n == 0:
            out[k] = (0, None, None)
            continue
        dt = ds['datetime'][:]
        dates = [str(int(x))[:8] for x in dt]
        out[k] = (n, dates[0], dates[-1])
        alldates.update(dates)
    f.close()
    return out, alldates


def main():
    conn = sqlite3.connect(DB)
    cur = conn.cursor()
    cur.execute("select marketid, code, name, type, valid, startDate from Stock")
    rows = cur.fetchall()
    db = {}
    for mid, code, name, tp, valid, sd in rows:
        db[(mid, code)] = dict(name=name, type=tp, valid=valid, start=sd)

    print('=' * 70)
    print('1. HDF5 覆盖 vs stock.db 元数据')
    all_dates = None
    for fn, pref in HOLDS:
        h5, alld = load_dates(DATA + '/' + fn, pref)
        all_dates = alld if all_dates is None else (all_dates | alld)
        mid = 1 if pref.startswith('SH') else 2
        dbcodes = {c for (m, c) in db if m == mid and c.startswith(pref[2:])}
        h5codes = {k[2:] for k in h5}
        miss_h5 = dbcodes - h5codes      # 元数据有但无K线
        miss_db = h5codes - dbcodes      # 有K线但元数据缺失
        empty = [k for k, v in h5.items() if v[0] == 0]
        print('\n  %s: H5 %d 只 | 元数据 %d 只' % (pref, len(h5), len(dbcodes)))
        print('    元数据有但 H5 无K线: %d 只 %s' % (
            len(miss_h5), sorted(miss_h5)[:8] if miss_h5 else ''))
        print('    H5 有但元数据缺失: %d 只 %s' % (
            len(miss_db), sorted(miss_db)[:8] if miss_db else ''))
        print('    H5 中空数据: %d 只' % len(empty))

    print('\n' + '=' * 70)
    print('2. 数据条数与起止日期分布')
    for fn, pref in HOLDS:
        h5, _ = load_dates(DATA + '/' + fn, pref)
        ns = sorted(v[0] for v in h5.values())
        firsts = Counter(v[1] for v in h5.values())
        lasts = Counter(v[2] for v in h5.values())
        print('\n  %s (%d 只)' % (pref, len(h5)))
        print('    条数: 最小 %d / 中位 %d / 最大 %d' % (
            ns[0], ns[len(ns) // 2], ns[-1]))
        print('    最早日期 TOP5:', firsts.most_common(5))
        print('    最新日期 TOP8:', lasts.most_common(8))

    print('\n' + '=' * 70)
    print('3. 全市场交易日覆盖（20cm 板块）')
    alld = sorted(all_dates)
    print('  日期范围: %s ~ %s，共 %d 天' % (alld[0], alld[-1], len(alld)))
    # 检查最近 30 个日期是否有股票缺失
    recent = alld[-30:]
    miss_by_date = {}
    for fn, pref in HOLDS:
        f = h5py.File(DATA + '/' + fn, 'r')
        for k in f['data'].keys():
            if not k.startswith(pref):
                continue
            ds = f['data'][k]
            if ds.shape[0] == 0:
                continue
            dates = set(str(int(x))[:8] for x in ds['datetime'][:])
            for d in recent:
                if d not in dates:
                    miss_by_date.setdefault(d, []).append(k)
        f.close()
    print('  近 30 个交易日中缺失的股票数:')
    for d in recent[-15:]:
        n = len(miss_by_date.get(d, []))
        flag = '  <-- 缺失' if n else ''
        print('    %s  缺失 %d 只%s' % (d, n, flag))


if __name__ == '__main__':
    main()
