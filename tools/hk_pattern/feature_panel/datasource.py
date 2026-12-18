# -*- coding: utf-8 -*-
"""特征面板的数据加载层：把本地 H5 的日线与 5 分钟线读成内存里的按日聚合结构。

<b>为什么要这一层</b>：
面板要给「几十个交易日 × 5000+ 只股票」算特征，若逐股逐日打开 H5 会慢到不可用。
这里做两件事：
  1. 日线：一次遍历每个 market 的 H5，按交易日聚合成「每日全市场快照」
  2. 5 分钟：一次遍历，按 (股票, 交易日) 聚合出面板需要的盘中结构量

<b>HDF5 单位约定</b>（本项目极易出错，务必记住）
  价格    元 × 1000      (UInt32)
  成交额  千元            (transAmount)
  成交量  日线=手 / 5分钟=股/10000
  日线 datetime 12 位 YYYYMMDDHHMM；5 分钟 14 位 YYYYMMDDHHMMSS
"""
import os
from collections import defaultdict

import h5py

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
STOCK_DB = os.path.join(DATA, 'stock.db')

PRICE_SCALE = 1000.0     # 价格：存储值 → 元
AMOUNT_SCALE = 1e3       # 成交额：存储值(千元) → 元

# 日线 datetime = YYYYMMDDHHMM（12 位），5 分钟 = YYYYMMDDHHMMSS（14 位）
# 取「交易日」的除数不同，写混会得到 202612 这种「年月」而非 20261216
DAY_DATE_DIV = 10000       # 12 位 → 去�� HHMM
MIN_DATE_DIV = 1000000     # 14 位 → 去掉 HHMMSS
MIN_HM_DIV = 100           # HHMMSS → HHMM

# 5 分钟 bar 时间戳（结束时间）→ 段内成交所属时段
# 注意：hm 是 HHMM 整数（1500 = 15:00），不是 HHMMSS
BAR_OPEN = 935          # 09:35 这根 = 09:30~09:35
BAR_MID = 1000          # 10:00 这根 = 09:55~10:00
BAR_1430 = 1430         # 14:30 时点价（这根覆盖 14:25~14:30）
BAR_TAIL_LO = 1435      # 尾盘半小时首根（覆盖 14:30~14:35）
BAR_TAIL_HI = 1500      # 尾盘半小时末根（覆盖 14:55~15:00）
BAR_LAST15_LO = 1445    # 尾盘 15 分钟首根
BAR_COUNT = 48          # 全天 48 根


def load_meta(db_path=STOCK_DB):
    """读本地 stock.db，返回 {code: (name, board, is_st)}。

    board：主板 / 创业板 / 科创板（只取 A 股三类，北交所在本项目不做）。
    """
    import sqlite3
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        'select code, name from Stock where type in (1, 8, 9)').fetchall()
    conn.close()
    out = {}
    for code, name in rows:
        if not code or len(code) != 6:
            continue
        up = (name or '').upper()
        out[code] = (name or '',
                     '创业板' if code.startswith(('30', '301')) else
                     '科创板' if code.startswith('68') else '主板',
                     1 if ('ST' in up) else 0)
    return out


def load_daily(data_dir=DATA, markets=('sz', 'sh')):
    """一次遍历日线 H5，返回 {date_int: {code: dict}}。

    每只股票的每个交易日产出：开高低收、成交额、成交量。
    价格转元、成交额转元、成交量日线为手→股。
    """
    by_date = defaultdict(dict)
    for mk in markets:
        path = '%s/%s_day.h5' % (data_dir, mk)
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            g = f['data']
            for key in g.keys():
                d = g[key]
                code = key[-6:]
                dt = d['datetime'].astype('int64')
                op = d['openPrice'].astype('float64')
                hi = d['highPrice'].astype('float64')
                lo = d['lowPrice'].astype('float64')
                cl = d['closePrice'].astype('float64')
                amt = d['transAmount'].astype('float64')
                vol = d['transCount'].astype('float64')
                for i in range(d.shape[0]):
                    di = int(dt[i]) // DAY_DATE_DIV
                    by_date[di][code] = dict(
                        open=op[i] / PRICE_SCALE, high=hi[i] / PRICE_SCALE,
                        low=lo[i] / PRICE_SCALE, close=cl[i] / PRICE_SCALE,
                        amount=amt[i] * AMOUNT_SCALE,
                        # 日线 transCount 单位为手（= 100 股）
                        volume=vol[i] * 100.0)
    return by_date


def load_intraday(data_dir=DATA, markets=('sz', 'sh')):
    """一次遍历 5 分钟 H5，返回 {date_int: {code: dict}} 的盘中结构量。

    产出字段（均为当日汇总）：
      tail_amt      尾盘半小时（14:30~15:00）成交额
      tail15_amt    尾盘 15 分钟（14:45~15:00）成交额
      open30_amt    开盘半小时（09:30~10:00）成交额
      first5_amt    首根 5 分钟（09:30~09:35）成交额
      day_amt       全天成交额（5 分钟口径）
      c1430         14:30 时点价（取自时间戳 143000 那根的收盘价）
      c1500         15:00 收盘价
      high          当日最高价
      low           当日最低价
      up_bars       收阳（收>开）的 bar 数
      n_bars        bar 总数
    """
    by_date = defaultdict(dict)
    for mk in markets:
        path = '%s/%s_5min.h5' % (data_dir, mk)
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            g = f['data']
            for key in g.keys():
                d = g[key]
                code = key[-6:]
                dt = d['datetime'].astype('int64')
                op = d['openPrice'].astype('float64')
                hi = d['highPrice'].astype('float64')
                lo = d['lowPrice'].astype('float64')
                cl = d['closePrice'].astype('float64')
                amt = d['transAmount'].astype('float64')
                acc = None
                for i in range(d.shape[0]):
                    t = int(dt[i])
                    di = t // MIN_DATE_DIV
                    hm = (t % MIN_DATE_DIV) // MIN_HM_DIV
                    if acc is None or acc[0] != di:
                        acc = (di, dict(tail_amt=0.0, tail15_amt=0.0,
                                        open30_amt=0.0, first5_amt=0.0,
                                        day_amt=0.0, c1430=None, c1500=None,
                                        high=0.0, low=1e18, up_bars=0,
                                        n_bars=0))
                    r = acc[1]
                    a = amt[i] * AMOUNT_SCALE
                    r['day_amt'] += a
                    if hi[i] > r['high']:
                        r['high'] = hi[i] / PRICE_SCALE
                    if 0 < lo[i] / PRICE_SCALE < r['low']:
                        r['low'] = lo[i] / PRICE_SCALE
                    if cl[i] > op[i]:
                        r['up_bars'] += 1
                    r['n_bars'] += 1
                    if BAR_TAIL_LO <= hm <= BAR_TAIL_HI:
                        r['tail_amt'] += a
                    if BAR_LAST15_LO <= hm <= BAR_TAIL_HI:
                        r['tail15_amt'] += a
                    if BAR_OPEN <= hm <= BAR_MID:
                        r['open30_amt'] += a
                    if hm == BAR_OPEN:
                        r['first5_amt'] += a
                    if hm == BAR_1430:
                        r['c1430'] = cl[i] / PRICE_SCALE
                    elif hm == BAR_TAIL_HI:
                        r['c1500'] = cl[i] / PRICE_SCALE
                    by_date[di][code] = r
    return by_date


def load_tail_baseline(intra, days=5):
    """计算每只股票每个交易日的「尾盘半小时基准额」（过去 N 日同时段均额）。

    入参是 load_intraday() 的结果（{date: {code: 结构量}}）。
    基准只取「有尾盘成交」的交易日，样本不足 3 日的不给基准。

    用滑动窗口增量维护，避免「每个日期都回扫全部历史」的 O(N²) 写法。
    """
    out = defaultdict(dict)
    # 每只股票的历史尾盘额（按日期有序）
    hist = defaultdict(list)
    for di in sorted(intra):
        for code, r in intra[di].items():
            if r['tail_amt'] > 0:
                hist[code].append(r['tail_amt'])
        for code, r in intra[di].items():
            h = hist[code]
            if len(h) < 3:
                continue
            win = h[-1 - days:-1] if len(h) > days else h[:-1]
            if win:
                out[di][code] = sum(win) / len(win)
    return out
