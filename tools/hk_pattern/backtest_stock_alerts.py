# -*- coding: utf-8 -*-
"""单只股票的提醒回测：资金异动时点与买点分析。

<b>回答三个问题</b>
  1. <b>哪天开始有资金异动</b>：把该股在 alerts.db 里的全部提醒按日整理，
     标出首次触发的时间与当日净额曲线的形状。
  2. <b>哪天是最好的买点</b>：用 <b>日线 + 5 分钟</b> 算几个候选买点的
     后续收益（次日开盘 / 当日尾盘 / 突破当日最高 / 回调到均价）。
  3. <b>这些买点是否事前可识别</b>：区分「用当日收盘后才知道的信息」
     与「当日盘中就能知道的信号」，避免事后偏差。

<b>无前视约束</b>
  · 「次日开盘买入」——信号当日收盘后才知道，可执行
  · 「尾盘 14:30 买入」——同日盘中可知，可执行（但需要盯盘）
  · 「突破当日最高买入」——次日开盘才能确认，这里按<b>次日开盘价</b>成交
  · <b>不回溯</b>：绝不出现「当日最低点买入」这种事后才知道的买点

用法：
    python3 tools/hk_pattern/backtest_stock_alerts.py --code 002268
    python3 tools/hk_pattern/backtest_stock_alerts.py --code 002268 --holds 1,3,5
"""
import argparse
import os
import sys
from collections import defaultdict

import h5py

sys.path.insert(0, '/Users/whyszsy/hikyuu')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

BASE = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
DEFAULT_DB = '/Users/whyszsy/hikyuu/monitor_snapshots/alerts.db'

PRICE_SCALE = 1000.0
AMOUNT_SCALE = 1e3
DAY_DIV = 10000
MIN_DIV = 1000000
MIN_HM_DIV = 100

# 5 分钟 bar 的时点（结束时间）
BAR_OPEN = 935
BAR_1000 = 1000
BAR_1030 = 1030
BAR_1130 = 1130
BAR_1300 = 1300
BAR_1400 = 1400
BAR_1430 = 1430
BAR_TAIL = 1435
BAR_LAST15 = 1445
BAR_CLOSE = 1500


def load_daily(code, market='sz'):
    path = '%s/%s_day.h5' % (BASE, market)
    with h5py.File(path, 'r') as f:
        a = f['data'][market.upper() + code][:]
    out = []
    for i in range(len(a)):
        out.append(dict(
            date=int(a['datetime'][i]) // DAY_DIV,
            open=float(a['openPrice'][i]) / PRICE_SCALE,
            high=float(a['highPrice'][i]) / PRICE_SCALE,
            low=float(a['lowPrice'][i]) / PRICE_SCALE,
            close=float(a['closePrice'][i]) / PRICE_SCALE,
            amount=float(a['transAmount'][i]) * AMOUNT_SCALE,
            volume=float(a['transCount'][i]) * 100.0))
    out.sort(key=lambda x: x['date'])
    return out


def load_min5(code, market='sz'):
    path = '%s/%s_5min.h5' % (BASE, market)
    with h5py.File(path, 'r') as f:
        a = f['data'][market.upper() + code][:]
    out = []
    for i in range(len(a)):
        t = int(a['datetime'][i])
        out.append(dict(
            dt=t, date=t // MIN_DIV, hm=(t % MIN_DIV) // MIN_HM_DIV,
            open=float(a['openPrice'][i]) / PRICE_SCALE,
            high=float(a['highPrice'][i]) / PRICE_SCALE,
            low=float(a['lowPrice'][i]) / PRICE_SCALE,
            close=float(a['closePrice'][i]) / PRICE_SCALE,
            amount=float(a['transAmount'][i]) * AMOUNT_SCALE,
            volume=float(a['transCount'][i]) * 10000.0))
    out.sort(key=lambda x: x['dt'])
    return out


def load_alerts(db_path, code):
    import sqlite3
    conn = sqlite3.connect('file:%s?mode=ro' % db_path, uri=True)
    cur = conn.cursor()
    rows = cur.execute(
        'select ts, trade_date, source_cn, list_type, rank, name, price, chg, '
        'turnover, amount, net, net_ratio, vr, turn_prog, reason '
        'from alert_event where code=? order by ts', (code,)).fetchall()
    conn.close()
    out = []
    for r in rows:
        out.append(dict(ts=r[0], date=int(r[1]), source=r[2], list_type=r[3],
                        rank=r[4], name=r[5], price=r[6], chg=r[7],
                        turnover=r[8], amount=r[9], net=r[10],
                        net_ratio=r[11], vr=r[12], turn_prog=r[13],
                        reason=r[14]))
    return out


def daily_intraday(min5, date):
    """取某日的 5 分钟 bar（按 bar 数判断是否完整）。"""
    bars = [b for b in min5 if b['date'] == date]
    return bars


def build_entry_prices(daily, min5, holds):
    """算各候选买点的后续收益。

    <b>买点定义</b>（全部是<b>当日盘中或收盘后可知</b>的）：
      next_open  次日开盘价     —— 信号当日收盘后下单，最保守
      tail_1430 当日 14:30 价  —— 需盯盘，当日尾盘买入
      tail_1445 当日 14:45 价  —— 同上
      close     当日收盘价     —— 当日收盘后下单
      high_next 次日开盘价（以突破当日最高为触发）—— 突破需次日确认
    """
    by_date = defaultdict(list)
    for b in min5:
        by_date[b['date']].append(b)

    rows = []
    for i, d in enumerate(daily):
        nxt = i + 1
        if nxt >= len(daily):
            continue
        nd = daily[nxt]
        bars = by_date.get(d['date'], [])
        entry = {'next_open': nd['open'], 'close': d['close']}
        for hm, key in ((BAR_1430, 'tail_1430'), (BAR_LAST15, 'tail_1445'),
                        (BAR_OPEN, 'first_bar'), (BAR_1000, 'at_1000')):
            b = next((x for x in bars if x['hm'] == hm), None)
            if b:
                entry[key] = b['close']
        # 突破当日最高：需次日确认，按次日开盘成交
        entry['break_high'] = nd['open']
        # 回调到当日均价：用 5 分钟成交额加权的均价（当日可知）
        tot_amt = sum(b['amount'] for b in bars)
        if tot_amt > 0:
            vwap = sum(b['close'] * b['amount'] for b in bars) / tot_amt
            entry['vwap'] = vwap
        for h in holds:
            j = nxt + h - 1
            if j >= len(daily):
                continue
            exit_ = daily[j]['close']
            rec = {'date': d['date'], 'hold': h, 'exit_date': daily[j]['date'],
                   'exit': exit_, 'chg': d['close'] / d['open'] * 100 - 100
                   if d['open'] else 0,
                   'day_high': d['high'], 'day_low': d['low']}
            for k, px in entry.items():
                if px and px > 0:
                    rec[k] = (exit_ / px - 1) * 100
            rows.append(rec)
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description='单只股票提醒回测')
    ap.add_argument('--code', default='002268')
    ap.add_argument('--market', default='sz')
    ap.add_argument('--db', default=DEFAULT_DB)
    ap.add_argument('--holds', default='1,3,5,10')
    args = ap.parse_args(argv)

    holds = tuple(int(x) for x in args.holds.split(',') if x.strip())

    daily = load_daily(args.code, args.market)
    min5 = load_min5(args.code, args.market)
    alerts = load_alerts(args.db, args.code)
    name = alerts[0]['name'] if alerts else ''
    print('=' * 96)
    print('%s %s（%s）' % (args.code, name, args.market))
    print('日线 %d 根（%d ~ %d）| 5 分钟 %d 根（%d ~ %d）| 提醒 %d 条'
          % (len(daily), daily[0]['date'], daily[-1]['date'],
             len(min5), min5[0]['date'], min5[-1]['date'], len(alerts)))
    print('=' * 96)

    # ---------------- 一、每天的提醒与资金异动 ----------------
    by_day = defaultdict(list)
    for a in alerts:
        by_day[a['date']].append(a)

    print()
    print('【一】每天的资金异动轨迹（首次触发 → 当日累计净额）')
    print('%-10s %6s %-22s %9s %9s %10s %12s' % (
        '日期', '条数', '触发口径', '首次时间', '首次价', '当日涨跌', '净额(万) 末/首'))
    daily_rows = []
    for d in sorted(by_day):
        lst = by_day[d]
        srcs = defaultdict(int)
        for a in lst:
            srcs['%s/%s' % (a['source'], a['list_type'])] += 1
        nets = [a['net'] for a in lst if a['net'] is not None]
        first, last = lst[0], lst[-1]
        # 当日日线
        dr = next((x for x in daily if x['date'] == d), None)
        chg = dr['chg'] if False else (dr['close'] / dr['open'] * 100 - 100) if dr else 0
        # 涨跌用前收盘更准
        idx = next((i for i, x in enumerate(daily) if x['date'] == d), None)
        if idx and idx > 0:
            chg = (dr['close'] / daily[idx - 1]['close'] - 1) * 100
        print('%-10d %6d %-22s %9s %9.2f %+9.2f%% %11.0f→%.0f' % (
            d, len(lst),
            ','.join(sorted(srcs))[:22],
            first['ts'][11:16], first['price'] or 0, chg,
            min(nets) / 1e4 if nets else 0, max(nets) / 1e4 if nets else 0))
        daily_rows.append((d, len(lst), first, last, min(nets) if nets else 0,
                           max(nets) if nets else 0, dr, chg))

    # ---------------- 二、5 分钟的当日资金曲线 ----------------
    print()
    print('【二】有提醒那几天的 5 分钟资金轨迹（净额为该 bar 成交额，非累计）')
    for d in sorted(by_day):
        bars = daily_intraday(min5, d)
        if not bars:
            continue
        lst = by_day[d]
        print('\n--- %d（首次提醒 %s，%d 根 bar）---'
              % (d, lst[0]['ts'][11:16], len(bars)))
        print('   时刻    收盘价   涨跌%   bar成交额(万)  当日累计成交额(亿)')
        cum = 0.0
        mark = set()
        for b in bars:
            cum += b['amount']
            hm = b['hm']
            if hm in (BAR_OPEN, BAR_1000, BAR_1030, BAR_1130, BAR_1300,
                      BAR_1400, BAR_1430, BAR_LAST15, BAR_CLOSE):
                mark.add(hm)
        cum = 0.0
        for b in bars:
            cum += b['amount']
            if b['hm'] in mark:
                idx = next((i for i, x in enumerate(daily) if x['date'] == d), None)
                base = daily[idx - 1]['close'] if idx and idx > 0 else b['open']
                print('   %04d %8.2f %+7.2f%% %14.0f %19.2f'
                      % (b['hm'], b['close'], (b['close'] / base - 1) * 100,
                         b['amount'] / 1e4, cum / 1e8))

    # ---------------- 三、各买点的后续收益 ----------------
    rows = build_entry_prices(daily, min5, holds)
    alerted = set(by_day)
    print()
    print('【三】各候选买点的后续收益（对比「提醒日」与「非提醒日」）')
    print('%-12s %10s %8s %10s %10s %10s %10s'
          % ('买点', '持有期', '样本', '次日开盘', '尾盘1430', '尾盘1445',
             '当日均价'))
    for h in holds:
        for grp, sel in (('提醒日', lambda r: r['date'] in alerted),
                         ('全部日', lambda r: True)):
            sub = [r for r in rows if r['hold'] == h and sel(r)]
            if not sub:
                continue
            vals = {}
            for key in ('next_open', 'tail_1430', 'tail_1445', 'vwap'):
                v = [r[key] for r in sub if key in r]
                vals[key] = (sum(v) / len(v)) if v else None
            if grp == '提醒日':
                print('--- 提醒日（%d 个样本）---' % len(sub))
            else:
                print('--- 全部日（%d 个样本，用于对照）---' % len(sub))
            print('%-12s %10d %8d %+9.2f%% %+9.2f%% %+9.2f%% %+9.2f%%'
                  % ('%s %d日' % (grp, h), h, len(sub),
                     vals['next_open'] or 0, vals['tail_1430'] or 0,
                     vals['tail_1445'] or 0, vals['vwap'] or 0))
    return 0


if __name__ == '__main__':
    sys.exit(main())
