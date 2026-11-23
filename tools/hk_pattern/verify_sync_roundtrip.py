# -*- coding: utf-8 -*-
"""增量同步脚本的回填验证：截断尾部数据 → 脚本补回 → 与原值逐字段比对。

用法:
    python3 verify_sync_roundtrip.py --dest <数据目录> --codes 300001,688001
"""
import argparse
import os
import shutil
import sqlite3
import subprocess
import sys

import numpy as np
import tables

BASE = os.path.dirname(os.path.abspath(__file__))


def read_tail(path, table_name, n=5):
    with tables.open_file(path, 'r') as f:
        node = f.get_node('/data', table_name)
        data = node.read()
        return data[-n:]


def truncate(path, table_name, n):
    """删除表的最后 n 行（备份原文件由调用方负责）。"""
    with tables.open_file(path, 'a') as f:
        node = f.get_node('/data', table_name)
        total = node.nrows
        if total <= n:
            return 0
        # pytables 不支持原地截断，重写表
        data = node.read()
        desc = node.description
        f.remove_node('/data', table_name)
        new = f.create_table('/data', table_name, desc)
        row = new.row
        for r in data[:total - n]:
            for k in data.dtype.names:
                row[k] = r[k]
            row.append()
        new.flush()
        return total - n


def compare(a, b, label):
    ok = True
    for i in range(len(a)):
        ra, rb = a[i], b[i]
        diffs = []
        for k in ('datetime', 'openPrice', 'highPrice', 'lowPrice', 'closePrice'):
            if int(ra[k]) != int(rb[k]):
                diffs.append('%s: %d != %d' % (k, int(ra[k]), int(rb[k])))
        # 成交额允许 5% 误差（新浪资金流与存量数据源本身存在口径差，非写入误差）
        if ra['transAmount']:
            d = abs(int(ra['transAmount']) - int(rb['transAmount'])) / max(int(ra['transAmount']), 1)
            if d > 0.05:
                diffs.append('transAmount: %d != %d (%.2f%%)' % (
                    int(ra['transAmount']), int(rb['transAmount']), d * 100))
        if ra['transCount'] != rb['transCount']:
            diffs.append('transCount: %d != %d' % (int(ra['transCount']), int(rb['transCount'])))
        if diffs:
            ok = False
            print('   [差异] %s 第%d行: %s' % (label, i, '; '.join(diffs)))
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dest', required=True)
    ap.add_argument('--codes', default='300001,688001,300750,688981')
    ap.add_argument('--truncate', type=int, default=5)
    ap.add_argument('--workdir', default='/tmp/hk_roundtrip')
    args = ap.parse_args()

    dest = os.path.abspath(os.path.expanduser(args.dest))
    work = args.workdir
    if os.path.exists(work):
        shutil.rmtree(work)
    os.makedirs(work)
    for fn in ('stock.db', 'sz_day.h5', 'sh_day.h5'):
        p = os.path.join(dest, fn)
        if os.path.exists(p):
            shutil.copy(p, os.path.join(work, fn))

    codes = [c.strip() for c in args.codes.split(',') if c.strip()]
    backup = {}
    for code in codes:
        fn = 'sh_day.h5' if code.startswith(('60', '68')) else 'sz_day.h5'
        mkt = 'SH' if code.startswith(('60', '68')) else 'SZ'
        key = mkt + code
        backup[code] = (fn, key, read_tail(os.path.join(work, fn), key, args.truncate))
        truncate(os.path.join(work, fn), key, args.truncate)
        print('截断 %s 尾部 %d 行' % (key, args.truncate))

    print('\n--- 运行增量同步 ---')
    r = subprocess.run(
        [sys.executable, os.path.join(BASE, 'sync_20cm_local.py'),
         '--dest', work, '--workers', '4'],
        capture_output=True, text=True)
    print(r.stdout[-2000:])
    if r.returncode != 0:
        print('同步失败:', r.stderr[-2000:])
        return 1

    print('\n--- 比对回填结果 ---')
    all_ok = True
    for code in codes:
        fn, key, orig = backup[code]
        new = read_tail(os.path.join(work, fn), key, args.truncate)
        if len(new) != len(orig):
            print('   [%s] 行数不符: %d vs %d' % (key, len(new), len(orig)))
            all_ok = False
            continue
        if compare(orig, new, key):
            print('   [%s] 回填完全一致 ✓' % key)
        else:
            all_ok = False
    print('\n结论:', '全部通过' if all_ok else '存在差异')
    return 0 if all_ok else 1


if __name__ == '__main__':
    sys.exit(main())
