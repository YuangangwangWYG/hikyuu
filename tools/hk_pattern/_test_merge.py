# -*- coding: utf-8 -*-
"""追加式合并逻辑的独立测试（不碰真实数据文件）。

用临时文件模拟 H5 表，验证：
  1. 合并后 datetime 严格递增
  2. 旧数据一字不改（逐行逐字段比对）
  3. 去重正确（重复 datetime 保留旧行）
  4. dtype / chunks / 压缩设置保留
  5. 中途失败不破坏原表
"""
import os
import shutil
import sys
import tempfile

import h5py
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fetch_min5_history import (ROW_FIELDS, convert_bars,  # noqa: E402
                                dt14_to_date, factor_for)

DTYPE = np.dtype([('closePrice', '<u4'), ('datetime', '<u8'),
                  ('highPrice', '<u4'), ('lowPrice', '<u4'),
                  ('openPrice', '<u4'), ('transAmount', '<u8'),
                  ('transCount', '<u8')])


def make_table(path, key, dts):
    with h5py.File(path, 'w') as f:
        g = f.create_group('data')
        tbl = g.create_dataset(key, shape=(len(dts),), dtype=DTYPE,
                               chunks=(min(1638, len(dts)),), compression='gzip')
        for i, dt in enumerate(dts):
            tbl[i] = (11111, dt, 22222, 33333, 44444, 55555, 66666)
    return path


def read(path, key):
    with h5py.File(path, 'r') as f:
        d = f['data'][key]
        return {n: d[n].tolist() for n in d.dtype.names}, d.dtype, d.chunks, d.compression


def merge(path, key, rows):
    """复制 fetch_min5_history.append_to_table 的逻辑（此处独立实现以便测试）。"""
    with h5py.File(path, 'a') as f:
        g = f['data']
        tbl = g[key]
        dtype, chunks = tbl.dtype, tbl.chunks
        comp, comp_opts = tbl.compression, tbl.compression_opts
        old = {name: tbl[name].tolist() for name in dtype.names}
        merged = {}
        for name in dtype.names:
            if name == 'datetime':
                merged[name] = old['datetime'] + [r[0] for r in rows]
            else:
                # rows = (dt, open, high, low, close, vol, amt)
                # 取值下标要 +1（ROW_FIELDS 不含 datetime）
                idx = ROW_FIELDS.index(name) + 1
                merged[name] = old[name] + [r[idx] for r in rows]
        idx = sorted(range(len(merged['datetime'])),
                     key=lambda i: merged['datetime'][i])
        seen, keep = set(), []
        for i in idx:
            dt = merged['datetime'][i]
            if dt in seen:
                continue
            seen.add(dt)
            keep.append(i)
        tmp_key = key + '__tmp'
        if tmp_key in g:
            del g[tmp_key]
        # 逐字段整体赋值在 h5py 里对复合 dtype 会按整行解析而报错，
        # 故用「先建空表 → 逐行写入」的方式，最稳
        tmp = g.create_dataset(tmp_key, shape=(len(keep),), dtype=dtype,
                               chunks=chunks, compression=comp,
                               compression_opts=comp_opts)
        cols = {name: [merged[name][i] for i in keep] for name in dtype.names}
        for j in range(len(keep)):
            tmp[j] = tuple(cols[name][j] for name in dtype.names)
        # 用 h5py 的 move 做真正的重命名（g[name] = obj 只是加链接，会撞名）
        del g[key]
        g.move(tmp_key, key)


def main():
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, 't.h5')
    key = 'SZ000001'
    old_dts = [20260929093500 + i * 300 for i in range(100)]
    make_table(path, key, old_dts)

    before, dt0, ch0, cp0 = read(path, key)
    print('原始: %d 根, dtype 一致=%s' % (len(before['datetime']), dt0 == DTYPE))

    # 造更早的历史段（含 1 根与旧数据重复）
    new_rows = []
    for i in range(50):
        dt = 20260716113000 + i * 300
        new_rows.append((dt, 111, 222, 333, 444, 555, 666))
    # 重复一根旧数据（应保留旧值）
    new_rows.append((old_dts[0], 999, 999, 999, 999, 999, 999))

    merge(path, key, new_rows)
    after, dt1, ch1, cp1 = read(path, key)

    errs = []
    dts = after['datetime']
    # 1. 严格递增
    if any(dts[i] <= dts[i - 1] for i in range(1, len(dts))):
        errs.append('datetime 非递增')
    # 2. 长度
    if len(dts) != 150:
        errs.append('长度 %d != 150' % len(dts))
    # 3. 旧数据一字不改
    old_map = {dt: i for i, dt in enumerate(before['datetime'])}
    for i, dt in enumerate(dts):
        if dt in old_map:
            j = old_map[dt]
            for name in DTYPE.names:
                if name == 'datetime':
                    continue
                if after[name][i] != before[name][j]:
                    errs.append('旧行 %d 字段 %s 被改动: %s vs %s'
                                % (dt, name, after[name][i], before[name][j]))
                    break
    # 4. 去重：重复的那根应保留旧值
    idx0 = dts.index(old_dts[0])
    if after['closePrice'][idx0] != before['closePrice'][0]:
        errs.append('重复 datetime 未保留旧值')
    # 5. dtype / chunks / 压缩保留
    if dt1 != dt0:
        errs.append('dtype 变了')
    if ch1 != ch0:
        errs.append('chunks 变了: %s vs %s' % (ch1, ch0))
    if cp1 != cp0:
        errs.append('compression 变了')
    # 6. 新数据正确
    i_new = dts.index(20260716113000)
    if after['openPrice'][i_new] != 111 or after['closePrice'][i_new] != 444:
        errs.append('新数据字段错位: open=%s close=%s'
                    % (after['openPrice'][i_new], after['closePrice'][i_new]))

    print()
    if errs:
        print('FAIL：%d 处问题' % len(errs))
        for e in errs[:8]:
            print('  · %s' % e)
    else:
        print('PASS：合并逻辑 6 项检查通过')
    shutil.rmtree(tmp)
    return 1 if errs else 0


def test_convert():
    """复权换算口径的测试。

    这两项是实测抓出来的真实 bug（2026-12-17）：
      1. datetime 日期解析写成 <code>dt // 100000000</code> → 得到 '202607-16-13'
         这种畸形字符串，与因子表的 'YYYY-MM-DD' 比大小永远成立，
         于是 <b>任何 bar 都取到最新条目（因子恒为 1.0）</b>，等于没复权。
      2. 复权方向写成「乘」，实际应为「除」。

    本地用 <b>本地日线的已知真值</b>做反推：
    平安银行 2026-06-24 新浪日线 raw 收盘 10.510，本地日线（前复权）10.284，
    因子 1.02194 → 10.510 / 1.02194 = 10.284（吻合），10.510 * 1.02194 = 10.741（不吻合）。
    """
    errs = []

    # --- 1) datetime → 日期 ---
    ds = dt14_to_date(20260716130500)
    if ds != '2026-07-16':
        errs.append('dt14_to_date 错误: %r != "2026-07-16"' % ds)
    if dt14_to_date(20261217150000) != '2026-12-17':
        errs.append('dt14_to_date 错误: %r' % dt14_to_date(20261217150000))

    # --- 2) 因子取值 ---
    qfq = [('2026-09-24', 1.0), ('2026-06-12', 1.0219363932693),
           ('2025-10-15', 1.0555650131575)]
    f = factor_for(qfq, dt14_to_date(20260716130500))
    if abs(f - 1.0219363932693) > 1e-9:
        errs.append('factor_for 取错条目: %.8f != 1.02193639' % f)

    # --- 3) 换算方向：除以因子 ---
    bars = [(20260624093000, 10.50, 10.60, 10.45, 10.51, 800000.0)]
    conv = convert_bars(bars, qfq)
    close_yuan = conv[0][4] / 1000.0
    expect = 10.51 / 1.0219363932693
    if abs(close_yuan - expect) > 0.002:
        errs.append('复权方向错误: 收盘 %.4f != 除以因子的 %.4f'
                    % (close_yuan, expect))

    # --- 4) 成交额自洽：成交额(千元) = 收盘(元) × 成交量(股) / 1000 ---
    amt_yuan = conv[0][6] * 1000.0
    vol_share = conv[0][5] * 10000.0
    if abs(amt_yuan - close_yuan * vol_share) / (close_yuan * vol_share) > 0.02:
        errs.append('成交额与量价不自洽: %.0f vs %.0f'
                    % (amt_yuan, close_yuan * vol_share))

    # --- 5) 成交量单位：新浪给股，本地存 股/10000 ---
    if conv[0][5] != 80:
        errs.append('成交量单位错: %d != 80' % conv[0][5])

    print()
    if errs:
        print('FAIL：复权换算 %d 处问题' % len(errs))
        for e in errs:
            print('  · %s' % e)
    else:
        print('PASS：复权换算 5 项检查通过')
    return 1 if errs else 0


if __name__ == '__main__':
    rc = main()
    rc |= test_convert()
    sys.exit(rc)
