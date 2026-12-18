# -*- coding: utf-8 -*-
"""北交所（BJ）历史数据补齐：日线 + 5 分钟线。

<b>缺口背景</b>（实测 2026-12-17）：
  <code>bj_day.h5</code>  356 张表，覆盖 2010-04-22 ~ <b>2026-11-17</b>（停更 30 天）
  <code>bj_5min.h5</code> 356 张表，覆盖 2026-09-28 ~ <b>2026-11-17</b>
  根因：<code>tools/hk_update/run_daily.sh</code> 只跑 <code>--markets SH SZ</code>，
  BJ 从 2026-11-18 起就没人更新了。

<b>本脚本做两件事</b>：
  1. <b>日线</b>：用新浪 scale=240 补到最新（追加式，不动已有数据）。
  2. <b>5 分钟</b>：复用 <code>fetch_min5_history.py</code> 的追加式 + 前复权逻辑，
     补到新浪 5000 根上限（约 104 个交易日）。

<b>前复权</b>：日线沿用本地既有口径（新浪 qfq 因子<b>除以</b>，见
<code>apply_qfq_factor.py:113-118</code>），与本地已有的 BJ 日线保持一致。

用法：
    python3 tools/hk_pattern/fetch_bj_history.py --day
    python3 tools/hk_pattern/fetch_bj_history.py --min5 --workers 8
"""
import argparse
import json
import os
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import h5py

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fetch_min5_history import (MARKET_ID, append_to_table,  # noqa: E402
                                convert_bars, fetch_min5, fetch_qfq)

BASE = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
SINA_KLINE = ('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/'
              'CN_MarketData.getKLineData')
H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}

PRICE_SCALE = 1000.0
AMOUNT_SCALE = 1e3       # 新浪成交额单位是元 → 千元
VOL_SCALE = 100.0        # 新浪成交量单位是股 → 手

DAY_DT_LEN = 12          # 日线 datetime 是 12 位 YYYYMMDDHHMM

# HDF5 同一文件的写操作必须串行（并发写会冲突）
write_lock = threading.Lock()


def _get(url, tries=4, timeout=25):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=H_SINA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode('utf-8', 'ignore')
        except Exception:
            time.sleep(0.8 * (i + 1))
    return None


def fetch_day(code, market='bj', datalen=8000):
    """取新浪日线，返回 [(date_str, o,h,l,c, amount_yuan, volume_share)]。"""
    url = ('%s?symbol=%s&scale=240&ma=no&datalen=%d'
           % (SINA_KLINE, market + code, datalen))
    txt = _get(url)
    if not txt or txt.strip() in ('null', '[]'):
        return []
    try:
        data = json.loads(txt)
    except Exception:
        return []
    out = []
    for it in data:
        try:
            day = it['day'].split(' ')[0]
            o, h, l, c = (float(it[k]) for k in ('open', 'high', 'low', 'close'))
            v = float(it.get('volume') or 0)
            if c <= 0:
                continue
            out.append((day, o, h, l, c, v))
        except Exception:
            continue
    return out


def convert_day(bars, qfq, adjusted=True):
    """日线换算到本地口径：价格×1000、成交额→千元、成交量→手。

    <b>adjusted</b>：
      True  → 前复权（除以因子），与沪深本地的口径一致
      False → 不复权（直接用新浪 raw）

    <b>本地 BJ 日线是不复权的</b>（实测 2026-12-17）：
    抽查 920000/920001/920003/920010 各 300 个交易日，
    本地日线收盘 ÷ 新浪 raw 收盘 ≡ 1.00000，
    即本地 BJ 日线<b>从未被复权</b>（沪深的 <code>apply_qfq_factor.py</code>
    没覆盖到北交所）。

    所以 BJ 的 5 分钟也必须保持<b>不复权</b>，
    否则两者口径不一致，5min 与日线会有 3.5% 的样本对不上
    （比值恰好等于因子，实测 BJ920003 是 0.6876）。

    <b>坑</b>：日线 datetime 是 <b>12 位</b> YYYYMMDDHHMM，
    所以日期要 <code>* 10000</code>（写成 <code>* 100</code> 会得到 10 位数，
    排序时全部跑到最前面，末端日期看起来毫无推进 —— 实测踩过）。
    """
    out = []
    for day, o, h, l, c, v in bars:
        f = 1.0
        if adjusted:
            for d, ff in qfq:
                if d <= day:
                    f = ff
                    break
            else:
                if qfq:
                    f = qfq[-1][1]
        out.append((int(day.replace('-', '')) * 10000,
                    int(round(o / f * PRICE_SCALE)),
                    int(round(h / f * PRICE_SCALE)),
                    int(round(l / f * PRICE_SCALE)),
                    int(round(c / f * PRICE_SCALE)),
                    int(round(c / f * v / 1000.0)),
                    int(round(v / 100.0))))
    return out


def append_day(path, key, rows):
    """追加日线（保持 datetime 严格递增）。"""
    with h5py.File(path, 'a') as f:
        g = f['data']
        if key not in g:
            raise KeyError('%s 不存在' % key)
        tbl = g[key]
        dtype = tbl.dtype
        old_dt = tbl['datetime'].astype('int64').tolist()
        existing = set(old_dt)
        new = [r for r in rows if r[0] not in existing]
        if not new:
            return 0
        merged_dt = old_dt + [r[0] for r in new]
        # rows = (dt, o, h, l, c, amt, vol)，与 dtype 字段顺序对应
        field_map = [('openPrice', 1), ('highPrice', 2), ('lowPrice', 3),
                     ('closePrice', 4), ('transAmount', 5), ('transCount', 6)]
        cols = {n: tbl[n].tolist() for n in dtype.names}
        for n, idx in field_map:
            cols[n] = cols[n] + [r[idx] for r in new]
        cols['datetime'] = merged_dt

        order = sorted(range(len(merged_dt)), key=lambda i: merged_dt[i])
        seen = set()
        keep = []
        for i in order:
            if merged_dt[i] in seen:
                continue
            seen.add(merged_dt[i])
            keep.append(i)

        tmp_key = key + '__tmp'
        if tmp_key in g:
            del g[tmp_key]
        # <b>chunk 不能大于数据行数</b>：原表 chunks=(1638,)，而小盘股
        # 补刷后总行数可能不到 1638，h5py 会直接报错
        # （实测 BJ 920003 补完只有 270 行）。
        chunks = tbl.chunks
        if chunks and chunks[0] > len(keep):
            chunks = (len(keep),)
        tmp = g.create_dataset(tmp_key, shape=(len(keep),), dtype=dtype,
                               chunks=chunks, compression=tbl.compression,
                               compression_opts=tbl.compression_opts)
        for j in range(len(keep)):
            tmp[j] = tuple(cols[n][keep[j]] for n in dtype.names)
        del g[key]
        g.move(tmp_key, key)
    return len(new)


def bj_codes():
    import sqlite3
    conn = sqlite3.connect(os.path.join(BASE, 'stock.db'))
    rows = conn.execute(
        'select code from Stock where marketid=? and valid=1 and type=1',
        (MARKET_ID['bj'],)).fetchall()
    conn.close()
    return [c for (c,) in rows]


def do_day(codes, workers=8):
    path = os.path.join(BASE, 'bj_day.h5')
    if not os.path.exists(path):
        print('bj_day.h5 不存在')
        return
    added = 0
    errors = []

    def work(code):
        """只做网络抓取（并发安全，不碰 H5）。"""
        bars = fetch_day(code, 'bj')
        if not bars:
            return (code, None, '新浪日线无数据')
        qfq = fetch_qfq(code, market='bj')
        # 本地 BJ 日线是<b>不复权</b>的，保持一致
        return (code, convert_day(bars, qfq, adjusted=False), None)

    t0 = time.time()
    n_ok = n_fail = 0
    # 抓取与写盘<b>分离</b>：抓取并发，写盘串行。
    # 混在一起时 H5 的只读句柄与写句柄会打架
    # （报 "file is already open for read-only" —— 实测踩过 12 只）。
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (code, rows, err) in enumerate(ex.map(work, codes), 1):
            if err or rows is None:
                n_fail += 1
                if len(errors) < 8:
                    errors.append('%s: %s' % (code, err))
                continue
            key = 'BJ' + code
            try:
                with write_lock:
                    n = append_day(path, key, rows)
                added += n
                n_ok += 1
            except Exception as e:
                n_fail += 1
                if len(errors) < 8:
                    errors.append('%s: 写入 %s' % (code, e))
            if i % 100 == 0:
                print('  %d/%d | 成功 %d 失败 %d | 新增 %d 条 | %.0f 秒'
                      % (i, len(codes), n_ok, n_fail, added, time.time() - t0),
                      flush=True)
    print('日线：成功 %d / 失败 %d | 新增 %d 条 | 用时 %.0f 秒'
          % (n_ok, n_fail, added, time.time() - t0))
    for e in errors:
        print('  失败样例 %s' % e)


def do_min5(codes, workers=8):
    path = os.path.join(BASE, 'bj_5min.h5')
    if not os.path.exists(path):
        print('bj_5min.h5 不存在')
        return
    added = 0
    errors = []
    n_ok = n_fail = n_skip = 0

    def work(code):
        """只做网络抓取（并发安全，不碰 H5）。"""
        bars = fetch_min5(code, market='bj')
        if not bars:
            return (code, None, '新浪5分钟无数据')
        qfq = fetch_qfq(code, market='bj')
        # 本地 BJ 日线是<b>不复权</b>的，5 分钟也必须保持一致
        return (code, convert_bars(bars, qfq, adjusted=False), None)

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (code, conv, err) in enumerate(ex.map(work, codes), 1):
            if err or conv is None:
                n_fail += 1
                if len(errors) < 8:
                    errors.append('%s: %s' % (code, err))
                continue
            key = 'BJ' + code
            try:
                with write_lock:
                    with h5py.File(path, 'r') as f:
                        if key not in f['data']:
                            n_skip += 1
                            continue
                        existing = set(
                            f['data'][key]['datetime'].astype('int64').tolist())
                    new = [r for r in conv if r[0] not in existing]
                    if not new:
                        n_skip += 1
                        continue
                    new.sort(key=lambda x: x[0])
                    append_to_table(path, key, new)
                added += len(new)
                n_ok += 1
            except Exception as e:
                n_fail += 1
                if len(errors) < 8:
                    errors.append('%s: 写入 %s' % (code, e))
            if i % 100 == 0:
                print('  %d/%d | 成功 %d 跳过 %d 失败 %d | 新增 %d 条 | %.0f 秒'
                      % (i, len(codes), n_ok, n_skip, n_fail, added,
                         time.time() - t0), flush=True)
    print('5 分钟：成功 %d / 跳过 %d / 失败 %d | 新增 %d 条 | 用时 %.0f 秒'
          % (n_ok, n_skip, n_fail, added, time.time() - t0))
    for e in errors:
        print('  失败样例 %s' % e)


def verify():
    """校验 BJ 的覆盖度与一致性。"""
    for label, path, div in (('日线', 'bj_day.h5', 10000),
                             ('5分钟', 'bj_5min.h5', 1000000)):
        p = os.path.join(BASE, path)
        if not os.path.exists(p):
            continue
        starts = []
        ends = []
        noninc = 0
        rows = 0
        with h5py.File(p, 'r') as f:
            g = f['data']
            for k in g.keys():
                a = g[k][:]
                n = len(a)
                if n == 0:
                    continue
                dt = a['datetime'].astype('int64')
                noninc += int((dt[1:] <= dt[:-1]).sum())
                starts.append(int(dt[0]) // div)
                ends.append(int(dt[-1]) // div)
                rows += n
        print('%s: 表 %d | 行 %d | datetime 非递增 %d | 覆盖 %d ~ %d'
              % (label, len(starts), rows, noninc, min(starts), max(ends)))


def main(argv=None):
    ap = argparse.ArgumentParser(description='北交所历史数据补齐')
    ap.add_argument('--day', action='store_true', help='补日线')
    ap.add_argument('--min5', action='store_true', help='补 5 分钟线')
    ap.add_argument('--verify', action='store_true', help='只校验')
    ap.add_argument('--workers', type=int, default=8)
    args = ap.parse_args(argv)

    if args.verify:
        verify()
        return 0
    if not (args.day or args.min5):
        args.day = args.min5 = True

    codes = bj_codes()
    print('北交所 %d 只' % len(codes))
    if args.day:
        do_day(codes, args.workers)
    if args.min5:
        do_min5(codes, args.workers)
    print()
    verify()
    return 0


if __name__ == '__main__':
    sys.exit(main())
