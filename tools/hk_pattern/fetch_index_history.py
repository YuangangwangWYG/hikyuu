# -*- coding: utf-8 -*-
"""指数历史数据落盘：把主要指数的日线写成本地 H5。

<b>为什么</b>：本地原先没有任何指数行情 —— <code>stock.db</code> 里没有
000300/399001/399006 这些记录，<code>*_day.h5</code> 里也没有对应的表。
结果���回测的「基准」只能用「同批未命中样本的均值」近似，
无法直接与指数对比；也无法算真正的「相对指数超额」。

<b>落盘位置</b>
  <code>{data}/index_day.h5</code>
    表名 <code>SH000300</code> / <code>SZ399001</code> / ...
    字段与个股日线完全一致：
      (closePrice, datetime, highPrice, lowPrice, openPrice, transAmount, transCount)
    价格 = 元×1000；成交额 = 千元；成交量 = 手。
    datetime 是 12 位 YYYYMMDDHHMM（与个股日线同口径）。

<b>数据源</b>：新浪 CN_MarketData.getKLineData（scale=240，不复权）。
  指数本身没有除权复权问题，故直接存不复权价。

<b>用法</b>
    python3 tools/hk_pattern/fetch_index_history.py
    python3 tools/hk_pattern/fetch_index_history.py --verify
"""
import argparse
import json
import os
import sys
import time
import urllib.request

import h5py
import numpy as np

BASE = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
SINA_KLINE = ('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/'
              'CN_MarketData.getKLineData')
H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}

PRICE_SCALE = 1000.0     # 价格：元 → 存储值
AMOUNT_SCALE = 1e3       # 新浪成交额单位是元 → 千元
VOL_SCALE = 100.0        # 新浪成交量单位是股 → 手

OUT_H5 = os.path.join(BASE, 'index_day.h5')

# 指数清单：code → (名称, 新浪 symbol)
INDEXES = {
    '000001': ('上证指数', 'sh000001'),
    '000300': ('沪深300', 'sh000300'),
    '000016': ('上证50', 'sh000016'),
    '000905': ('中证500', 'sh000905'),
    '000852': ('中证1000', 'sh000852'),
    '000985': ('中证全指', 'sh000985'),
    '399001': ('深证成指', 'sz399001'),
    '399006': ('创业板指', 'sz399006'),
    '399330': ('深证100', 'sz399330'),
    '399673': ('创业板50', 'sz399673'),
    '399005': ('中小100', 'sz399005'),
    '399106': ('深证综指', 'sz399106'),
}

DTYPE = np.dtype([('closePrice', '<u4'), ('datetime', '<u8'),
                  ('highPrice', '<u4'), ('lowPrice', '<u4'),
                  ('openPrice', '<u4'), ('transAmount', '<u8'),
                  ('transCount', '<u8')])


def _get(url, tries=4, timeout=25):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=H_SINA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode('utf-8', 'ignore')
        except Exception:
            time.sleep(0.8 * (i + 1))
    return None


def fetch_index_daily(symbol, datalen=8000):
    """取指数日线，返回 [(date_str, o,h,l,c, amount_yuan, volume_share)]。

    新浪 datalen 实测上限约 8500 根（scale=240 时），够覆盖 1991 年至今。
    """
    url = ('%s?symbol=%s&scale=240&ma=no&datalen=%d'
           % (SINA_KLINE, symbol, datalen))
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
            o = float(it['open'])
            h = float(it['high'])
            low = float(it['low'])
            c = float(it['close'])
            v = float(it.get('volume') or 0)
            if c <= 0:
                continue
            out.append((day, o, h, low, c, v))
        except Exception:
            continue
    return out


def write_index(path, key, bars):
    """写入（或覆盖）一张指数日线表。

    <b>源数据瑕疵的处理</b>（实测 2026-12-17）：
      1. 沪深300 的 2002-01-04 ~ 2005 年初共 721 个交易日，新浪只给收盘价，
         open/high/low 全是 0 —— 用收盘价补齐。
      2. 上证指数 1994-1995 年有 6 天 open/high/low 自相矛盾
         （如 1994-02-18 的 low=771.80 > open=768.13）—— 把 high/low 收敛到
         包含 open/close 的合法区间。
    """
    rows = []
    for day, o, h, low, c, v in bars:
        dt = int(day.replace('-', '')) * 100
        # 源数据缺 open/high/low 时用收盘价补齐
        if o <= 0:
            o = c
        if h <= 0:
            h = c
        if low <= 0:
            low = c
        # 收敛到合法区间：low <= min(o,c) <= max(o,c) <= high
        hi = max(h, o, c)
        lo = min(low, o, c)
        rows.append((int(round(c * PRICE_SCALE)), dt,
                     int(round(hi * PRICE_SCALE)), int(round(lo * PRICE_SCALE)),
                     int(round(o * PRICE_SCALE)),
                     int(round(v * PRICE_SCALE / 1000.0 * VOL_SCALE)),
                     int(round(v / 100.0))))
    # 去重并按日期排序
    seen = {}
    for r in rows:
        seen[r[1]] = r
    rows = [seen[k] for k in sorted(seen)]

    with h5py.File(path, 'a') as f:
        if 'data' not in f:
            f.create_group('data')
        g = f['data']
        if key in g:
            del g[key]
        tbl = g.create_dataset(key, shape=(len(rows),), dtype=DTYPE,
                               chunks=(min(1024, max(1, len(rows))),),
                               compression='gzip', compression_opts=4)
        tbl[:] = rows
    return len(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description='指数历史落盘')
    ap.add_argument('--datalen', type=int, default=8000)
    ap.add_argument('--verify', action='store_true', help='只校验不写入')
    args = ap.parse_args(argv)

    if not os.path.exists(os.path.join(BASE, 'index_day.h5')) and args.verify:
        print('index_day.h5 不存在')
        return 1

    results = []
    for code, (name, sym) in INDEXES.items():
        key = ('SH' if sym.startswith('sh') else 'SZ') + code
        if args.verify:
            continue
        bars = fetch_index_daily(sym, datalen=args.datalen)
        if not bars:
            print('%-10s %-8s 无数据' % (key, name))
            results.append((key, name, 0, None, None))
            continue
        n = write_index(OUT_H5, key, bars)
        first = bars[0][0]
        last = bars[-1][0]
        print('%-10s %-8s %5d 根 | %s ~ %s' % (key, name, n, first, last))
        results.append((key, name, n, first, last))

    if args.verify:
        print('\n=== 校验 index_day.h5 ===')
        rc = 0
        with h5py.File(OUT_H5, 'r') as f:
            g = f['data']
            for code, (name, sym) in INDEXES.items():
                key = ('SH' if sym.startswith('sh') else 'SZ') + code
                if key not in g:
                    print('FAIL %s 缺失' % key)
                    rc = 1
                    continue
                a = g[key][:]
                dt = a['datetime'].astype('int64')
                n = len(dt)
                noninc = int((dt[1:] <= dt[:-1]).sum())
                o = a['openPrice'].astype('int64')
                h = a['highPrice'].astype('int64')
                low = a['lowPrice'].astype('int64')
                c = a['closePrice'].astype('int64')
                ohlc_bad = int(((low > np.minimum(o, c))
                                | (h < np.maximum(o, c))).sum())
                ok = (noninc == 0 and ohlc_bad == 0 and n > 0)
                print('%s %-8s %5d 根 | %d ~ %d | 非递增 %d | OHLC 异常 %d | %s'
                      % (key, name, n, dt[0] // 100, dt[-1] // 100,
                         noninc, ohlc_bad, 'PASS' if ok else 'FAIL'))
                if not ok:
                    rc = 1
        return rc

    ok = sum(1 for r in results if r[2] > 0)
    print('\n完成：%d / %d 个指数写入' % (ok, len(results)))
    return 0 if ok == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
