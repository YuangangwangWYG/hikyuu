# -*- coding: utf-8 -*-
"""盘中实时监控：成交额、换手率、资金流入流出、量比。

一次拉取，全市场覆盖，实测 1.3 秒/6457 只（新浪单请求全量）。

监控口径（全部为<b>当日累计</b>值，随时间递增）
  成交额      当日累计成交金额（元）
  换手率      当日累计成交量 ÷ 流通股本（新浪口径，<b>万分比</b>，382.326 = 3.823%）
  全单净额    流入 − 流出（含中小单）
  超大单/大单 r0_net / r3_net
  量比        <b>标准量比</b> = 当日累计额 ÷ 过去 5 日<b>同时段</b>平均累计额
              （本地 5 分钟 H5 预计算，按交易日缓存；行情软件口径）
  量能进度    当日累计额 ÷ 过去 5 日<b>全天</b>均额，衡量「今天会不会放量收场」

  注意：量比与量能进度是两个不同口径，不可混用。
  量比回答「此刻比过去同时段放量多少」，量能进度回答「按今天这个量，收盘会是几倍」。

数据源（实测 2026-12-07 盘中，选源结论）
  主源  新浪 MoneyFlow.ssl_bkzj_ssggzj   1.03~1.26 秒 / 6457 只，
                                          连续 15 次调用全部成功，无限流
  副源  东财 clist / ulist.np             字段更全（含主力口径），
                                          但高频请求会被 RemoteDisconnected 限流，
                                          故仅作补充（逐笔成交等）
  校验  新浪 hq.sinajs.cn                 与快照的成交额差异 < 0.001%，价格完全一致

  <b>重要更正</b>：新浪全市场快照<b>盘中返回的就是当日实时数据</b>，
  不是上一交易日快照（此前代码注释有误，已修正）。

用法：
    # 单轮扫描，输出 TOP 榜到控制台
    python3 monitor_realtime.py --once

    # 持续监控（每 15 秒一轮），追加 CSV
    python3 monitor_realtime.py --interval 15 --csv /tmp/rt.csv

    # 输出 HTML 实时看板（每轮刷新）
    python3 monitor_realtime.py --interval 15 --html /tmp/rt.html

    # 只监控指定标的
    python3 monitor_realtime.py --codes 600410,300308 --interval 10

    # 自定义异动阈值（放量 + 资金流入）
    python3 monitor_realtime.py --interval 10 --alert-vr 2.0 --alert-net 50000000
"""
import argparse
import csv
import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, time as dtime, timedelta

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from alert_store import AlertStore  # noqa: E402
from board_store import BoardStore  # noqa: E402

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
STOCK_DB = os.path.join(DATA, 'stock.db')
H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
H_EM = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://quote.eastmoney.com/center/gridlist.html'}

SNAPSHOT_URL = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                'MoneyFlow.ssl_bkzj_ssggzj?page=1&num=7000&sort=opendate&asc=0&daima=')
DETAILS_URL = ('https://push2.eastmoney.com/api/qt/stock/details/get?secid=%s'
               '&fields1=f1,f2,f3,f4&fields2=f51,f52,f53,f54,f55&pos=-%d')
HQ_URL = 'https://hq.sinajs.cn/list=%s'

# A 股：主板(1) + 创业板(8) + 科创板(9)；北交所(11) 流动性弱且本地 H5 无行情
BOARD_TYPES = (1, 8, 9)
MIN_PREV_TURNOVER = 0.5   # 昨日换手率下限（%），低于此值换手进度失真，不计算


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def limit_pct(code, name):
    if name and 'ST' in name.upper():
        return 5.0
    if code.startswith(('30', '301', '68')):
        return 20.0
    return 10.0


def load_meta(db_path=STOCK_DB, types=BOARD_TYPES):
    """A 股白名单（排除 ETF/债券/基金）。"""
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        'select code, name from Stock where type in (%s)'
        % ','.join(str(t) for t in types)).fetchall()
    conn.close()
    return {c: n for c, n in rows if c and len(c) == 6}


def load_avg_amount(data_dir=DATA, days=5):
    """从本地 H5 取每只股票最近 N 日的全天均额（元），用于估算量能进度。

    量能进度 = 当日累计成交额 ÷ 过去 N 日全天均额。
    盘中该值 <1 表示「按当前节奏，今天还没平时的量」。

    结果按数据目录的最近交易日缓存到 JSON，避免每轮重算（实测全市场 3.6 秒）。
    """
    cache = os.path.join(data_dir, '_avg_amount_cache.json')
    stamp = _h5_last_date(data_dir, '_day.h5')
    if os.path.exists(cache):
        try:
            with open(cache, encoding='utf-8') as f:
                payload = json.load(f)
            if payload.get('stamp') == stamp and payload.get('days') == days:
                return payload['data']
        except Exception:
            pass

    import h5py
    out = {}
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (data_dir, market)
        if not os.path.exists(path):
            continue
        try:
            with h5py.File(path, 'r') as f:
                g = f['data']
                for sym in g.keys():
                    d = g[sym]
                    n = len(d['datetime'])
                    if n < days:
                        continue
                    amt = d['transAmount']
                    out[sym[-6:]] = float(sum(amt[n - days:n])) / days * 1e3
        except Exception:
            continue
    try:
        with open(cache, 'w', encoding='utf-8') as f:
            json.dump({'stamp': stamp, 'days': days, 'data': out}, f)
    except Exception:
        pass
    return out


def _h5_last_date(data_dir, suffix='_day.h5'):
    """取 H5 数据的最新交易日（用于缓存失效判断）。"""
    import h5py
    last = ''
    for market in ('sz', 'sh'):
        path = '%s/%s%s' % (data_dir, market, suffix)
        if not os.path.exists(path):
            continue
        try:
            with h5py.File(path, 'r') as f:
                g = f['data']
                for sym in g.keys():
                    d = g[sym][-1:]
                    if len(d) == 1:
                        s = str(int(d['datetime'][0]))[:8]
                        if s > last:
                            last = s
                    break
        except Exception:
            continue
    return last


def load_free_shares(data_dir=DATA, cache_path=None):
    """取每只股票的流通股本（万股）与基准换手率。

    数据来源与优先级：
      1. 本地 stock.db 的 stkWeight.freeCount（自由流通股，万股）——最准，
         但只覆盖 3195 只且多为年度/半年快照，需向前 carry-forward。
      2. 由新浪快照的 turnover（万分比）与成交量反推：
         流通股本(手) = 成交量(手) ÷ (turnover/100)。
         股本是常量，用当日值反推与历史值等价，且覆盖全市场。

    这里的基准换手率 = 昨日全天换手率，由「昨日成交量 ÷ 流通股本」得到，
    用于算「换手进度 = 今日换手率 ÷ 昨日全天换手率」。
    """
    if cache_path and os.path.exists(cache_path):
        try:
            with open(cache_path, encoding='utf-8') as f:
                payload = json.load(f)
            if payload.get('stamp') == _h5_last_date(data_dir):
                return payload['data']
        except Exception:
            pass

    import h5py
    out = {}
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (data_dir, market)
        if not os.path.exists(path):
            continue
        try:
            with h5py.File(path, 'r') as f:
                g = f['data']
                for sym in g.keys():
                    d = g[sym]
                    n = len(d['datetime'])
                    if n < 2:
                        continue
                    out[sym[-6:]] = dict(
                        prev_vol=float(d['transCount'][-1]),
                        prev_amount=float(d['transAmount'][-1]) * 1e3)
        except Exception:
            continue
    if cache_path:
        try:
            with open(cache_path, 'w', encoding='utf-8') as f:
                json.dump({'stamp': _h5_last_date(data_dir), 'data': out}, f)
        except Exception:
            pass
    return out


def load_intraday_baseline(data_dir=DATA, days=5, cache_path=None):
    """从 5 分钟 H5 预计算「过去 N 日分时累计成交额基准」。

    标准量比 = 当日累计成交额 ÷ 过去 N 日<b>同时段</b>平均累计成交额。
    与「全天均额」口径的差异：全天口径在早盘天然偏低（只走了 1/8 的时间却比全天），
    分时口径才是行情软件里量比的定义。

    数据格式：每只股票 48 根 5 分钟 bar（9:35~11:30、13:05~15:00）。
    返回 dict[code] = list[float]，下标 i 为第 i+1 根 bar 结束时的累计额（元）。
    结果按交易日缓存到 cache_path，避免每轮重算（实测全市场 6.3 秒）。
    """
    if cache_path and os.path.exists(cache_path):
        try:
            with open(cache_path, encoding='utf-8') as f:
                payload = json.load(f)
            if payload.get('last_date') == _last_data_date(data_dir):
                return {k: v for k, v in payload['baseline'].items()}
        except Exception:
            pass

    import h5py
    import numpy as np
    today = datetime.now().strftime('%Y%m%d')
    baseline = {}
    last_day = ''
    for market in ('sz', 'sh'):
        path = '%s/%s_5min.h5' % (data_dir, market)
        if not os.path.exists(path):
            continue
        try:
            with h5py.File(path, 'r') as f:
                g = f['data']
                for sym in g.keys():
                    d = g[sym][:]
                    dt = d['datetime'].astype('int64')
                    amt = d['transAmount'].astype('float64')
                    day_arr = np.array([str(x)[:8] for x in dt])
                    if len(day_arr) == 0:
                        continue
                    if str(day_arr[-1]) > last_day:
                        last_day = str(day_arr[-1])
                    # 只取「今天之前」的交易日；若本地已含今日数据则自然被排除
                    udays = sorted(set(d for d in day_arr.tolist() if d < today))
                    if len(udays) < days:
                        continue
                    sel = udays[-days:]
                    cums = []
                    for dd in sel:
                        m = day_arr == dd
                        cums.append(np.cumsum(amt[m]))
                    L = min(len(c) for c in cums)
                    baseline[sym[-6:]] = (np.mean([c[:L] for c in cums], axis=0) * 1e3).tolist()
        except Exception:
            continue

    if cache_path:
        try:
            with open(cache_path, 'w', encoding='utf-8') as f:
                json.dump({'last_date': last_day, 'baseline': baseline}, f)
        except Exception:
            pass
    return baseline


def _last_data_date(data_dir=DATA):
    """5 分钟数据的最新交易日（用于缓存失效判断）。"""
    import h5py
    last = ''
    for market in ('sz', 'sh'):
        path = '%s/%s_5min.h5' % (data_dir, market)
        if not os.path.exists(path):
            continue
        try:
            with h5py.File(path, 'r') as f:
                g = f['data']
                for sym in g.keys():
                    d = g[sym][-1:]
                    if len(d) == 1:
                        s = str(int(d['datetime'][0]))[:8]
                        if s > last:
                            last = s
                    break
        except Exception:
            continue
    return last


def fetch_snapshot(tries=3):
    """新浪全市场资金流快照（当日实时）。返回 dict[code] = dict。"""
    for i in range(tries):
        try:
            r = requests.get(SNAPSHOT_URL, headers=H_SINA, timeout=30)
            if r.status_code == 200:
                txt = r.text.strip()
                if txt and txt != '[]':
                    data = json.loads(txt)
                    out = {}
                    for x in data:
                        sym = x.get('symbol') or ''
                        code = sym[-6:] if len(sym) >= 6 else sym
                        if not code:
                            continue

                        def f(k, scale=1.0):
                            try:
                                return float(x.get(k, 0)) * scale
                            except (TypeError, ValueError):
                                return None
                        out[code] = dict(
                            symbol=sym, code=code, name=x.get('name'),
                            price=f('trade'), chg=f('changeratio', 100),
                            turnover=f('turnover', 0.01), amount=f('amount'),
                            net=f('netamount'), net_ratio=f('ratioamount', 100),
                            xlarge=f('r0_net'), xlarge_ratio=f('r0_ratio', 100),
                            large=f('r3_net'),
                            in_amount=f('inamount'), out_amount=f('outamount'))
                    return out
        except Exception:
            pass
        time.sleep(0.6 * (i + 1))
    return {}


def fetch_details(code, pos=60):
    """东财逐笔成交（单只）。返回 list[(时间, 价格, 成交量手, 成交额, 方向)]。

    实测第 3 字段是<b>该笔增量</b>（不是累计量），需自行求和。
    """
    secid = ('1.' if code.startswith(('60', '68')) else '0.') + code
    try:
        r = requests.get(DETAILS_URL % (secid, pos), headers=H_EM, timeout=12)
        if r.status_code != 200:
            return []
        det = (r.json().get('data') or {}).get('details') or []
        out = []
        for x in det:
            p = x.split(',')
            if len(p) < 3:
                continue
            try:
                out.append((p[0], float(p[1]),
                            float(p[2]), float(p[3]) if len(p) > 3 else None, p[4] if len(p) > 4 else ''))
            except ValueError:
                continue
        return out
    except Exception:
        return []


def fetch_hq(codes):
    """新浪实时行情（用于校验快照的涨跌幅与价格）。"""
    if not codes:
        return {}
    syms = ','.join(('sh' if c.startswith(('60', '68')) else 'sz') + c for c in codes)
    try:
        r = requests.get(HQ_URL % syms, headers=H_SINA, timeout=20)
        r.encoding = 'gbk'
    except Exception:
        return {}
    out = {}
    for line in r.text.strip().split('\n'):
        if '=' not in line:
            continue
        sym = line.split('=')[0].split('_')[-1]
        p = line.split('=', 1)[1].strip().strip('";').split(',')
        if len(p) < 32:
            continue
        try:
            prev, now = float(p[2]), float(p[3])
        except ValueError:
            continue
        # 竞价未撮合时当前价为 0（此时买一价/卖一价即虚拟竞价价），
        # 直接算涨跌幅会得到 -100%，须回退到买一/卖一价。
        bid = float(p[11]) if p[11] else 0.0
        ask = float(p[21]) if p[21] else 0.0
        eff = now or bid or ask
        out[sym[-6:]] = dict(price=eff, raw_price=now, prev_close=prev,
                             chg=((eff / prev - 1) * 100) if (prev > 0 and eff) else None,
                             amount=float(p[9]), vol=int(float(p[8])),
                             date=p[30], time=p[31])
    return out


def build_rows(snap, meta, avg_amount, min_amount=1e6, baseline=None, prev_vol=None):
    """整理成监控行。

    四个量能/换手口径并存，含义不同，不可混用：
      vr        标准量比 = 当日累计额 ÷ 过去 5 日<b>同时段</b>平均累计额（行情软件口径）
      progress  量能进度 = 当日累计额 ÷ 过去 5 日<b>全天</b>均额（衡量「今天会不会放量收场」）
      turnover  实时换手率（快照直接给，%）
      turn_prog 换手进度 = 实时换手率 ÷ 昨日全天换手率 × 100%（衡量「量是否已放大到昨天整天」）
    """
    idx, frac = elapsed_bar()
    rows = []
    for code, x in snap.items():
        if code not in meta:
            continue
        amt = x['amount'] or 0
        if amt < min_amount:
            continue
        aa = avg_amount.get(code)
        progress = (amt / aa) if (aa and aa > 0) else None
        vr = None
        bl = (baseline or {}).get(code)
        if bl and idx is not None and idx < len(bl):
            base = bl[idx - 1] if idx > 0 else 0.0
            if idx < len(bl):
                base += (bl[idx] - base) * frac
            if base > 0:
                vr = amt / base
        # 换手进度：今日换手率 ÷ 昨日全天换手率
        # 流通股本由当日快照反推（成交额、换手率、价格三者口径一致）：
        #   换手率(小数) = 成交额 ÷ 流通市值，流通市值 = 股本 × 价格
        #   → 股本(股) = 成交额(元) ÷ (换手率/100) ÷ 价格(元)
        # 股本是常量，用当日值反推昨日换手率与用昨日值等价。
        turn_prog = None
        pv = (prev_vol or {}).get(code)
        if pv and x['turnover'] and x['amount'] and x['price']:
            free_shares = x['amount'] / (x['turnover'] / 100.0) / x['price']
            if free_shares > 0:
                turn_prev = (pv['prev_vol'] * 100.0) / free_shares * 100.0
                # 昨日换手率过低时进度会失真（基数太小），
                # 实测某股昨日换手 0.10% 会算出 7000% 的进度，故设下限
                if turn_prev >= MIN_PREV_TURNOVER:
                    turn_prog = x['turnover'] / turn_prev * 100.0
        rows.append(dict(
            code=code, name=meta.get(code) or x['name'],
            board=board_of(code), limit_pct=limit_pct(code, meta.get(code)),
            price=x['price'], chg=x['chg'],
            amount=amt, turnover=x['turnover'], turn_prog=turn_prog,
            net=x['net'] or 0, net_ratio=x['net_ratio'] or 0,
            xlarge=x['xlarge'] or 0, large=x['large'] or 0,
            in_amount=x['in_amount'] or 0, out_amount=x['out_amount'] or 0,
            avg_amount=aa, progress=progress, vr=vr))
    return rows


def elapsed_bar(now=None):
    """当前时刻对应的 5 分钟 bar 位置，返回 (已完成 bar 数, 当前 bar 进度 0~1)。

    bar 顺序：0=09:30~09:35 ... 23=11:25~11:30，24=13:00~13:05 ... 47=14:55~15:00。
    午休时段返回 (24, 0.0)，即上午已走完、下午未开始。
    """
    now = now or datetime.now()
    d = now.date()
    am_start = datetime.combine(d, dtime(9, 30))
    am_end = datetime.combine(d, dtime(11, 30))
    pm_start = datetime.combine(d, dtime(13, 0))
    pm_end = datetime.combine(d, dtime(15, 0))
    if now < am_start:
        return (0, 0.0)
    if now <= am_end:
        m = (now - am_start).total_seconds() / 300.0
        i = min(int(m), 24)
        return (i, m - i)
    if now < pm_start:
        return (24, 0.0)
    if now <= pm_end:
        m = 24 + (now - pm_start).total_seconds() / 300.0
        i = min(int(m), 48)
        return (i, m - i)
    return (48, 1.0)


def is_trading_time(now=None):
    """A 股交易时段（含集合竞价）。"""
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    t = now.time()
    for a, b in ((dtime(9, 15), dtime(11, 30)), (dtime(13, 0), dtime(15, 0))):
        if a <= t <= b:
            return True
    return False


# 交易时段窗口：上午（含集合竞价 9:15）、下午
SESSION_WINDOWS = ((dtime(9, 15), dtime(11, 30)), (dtime(13, 0), dtime(15, 0)))


def next_session_start(now=None):
    """下一个交易时段的开始时刻（跳过周末）。

    收盘后与周末均指向下一个交易日的 9:15。
    """
    now = now or datetime.now()
    d = now.date()
    t = now.time()
    if now.weekday() < 5:
        if t < SESSION_WINDOWS[0][0]:
            return datetime.combine(d, SESSION_WINDOWS[0][0])
        if SESSION_WINDOWS[0][1] < t < SESSION_WINDOWS[1][0]:
            return datetime.combine(d, SESSION_WINDOWS[1][0])
    # 已收盘或非交易日：顺延到下一个工作日 9:15
    day = d + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return datetime.combine(day, SESSION_WINDOWS[0][0])


def session_status(now=None):
    """当前交易时段状态。

    返回 (状态, 距下一时段开始的秒数)：
      pre     盘前（快照是上一交易日收盘值，取数无意义）
      am      上午盘中
      lunch   午间休市（快照已冻结，轮询无意义）
      pm      下午盘中
      closed  已收盘
      weekend 非交易日
    """
    now = now or datetime.now()
    if now.weekday() >= 5:
        return ('weekend', (next_session_start(now) - now).total_seconds())
    t = now.time()
    for i, (a, b) in enumerate(SESSION_WINDOWS):
        if a <= t <= b:
            return ('am' if i == 0 else 'pm', 0.0)
    return ('pre' if t < SESSION_WINDOWS[0][0] else
            'lunch' if t < SESSION_WINDOWS[1][0] else 'closed',
            (next_session_start(now) - now).total_seconds())


def market_state(now=None):
    """当前市场状态。休市时快照数据会被冻结（实测成交额/净额/价格恒定不变）。"""
    now = now or datetime.now()
    if now.weekday() >= 5:
        return '非交易日（数据为最近收盘值）'
    t = now.time()
    if t < dtime(9, 15):
        return '盘前（数据为上一交易日收盘值）'
    if t <= dtime(11, 30):
        return '盘中实时'
    if t < dtime(13, 0):
        return '午间休市（快照已冻结，轮询无意义）'
    if t <= dtime(15, 0):
        return '盘中实时'
    return '已收盘（数据为当日收盘值）'


def session_progress(now=None):
    """已交易时长占全日（240 分钟）的比例，用于估算「量能进度」的合理上限。"""
    now = now or datetime.now()
    d = now.date()
    mins = 0
    # 上午 9:30-11:30
    am_start = datetime.combine(d, dtime(9, 30))
    am_end = datetime.combine(d, dtime(11, 30))
    if now >= am_start:
        mins += int((min(now, am_end) - am_start).total_seconds() // 60)
    # 下午 13:00-15:00
    pm_start = datetime.combine(d, dtime(13, 0))
    pm_end = datetime.combine(d, dtime(15, 0))
    if now >= pm_start:
        mins += int((min(now, pm_end) - pm_start).total_seconds() // 60)
    return max(0.0, min(1.0, mins / 240.0))


def rank_by(rows, key, top=20, reverse=True):
    return sorted([r for r in rows if r.get(key) is not None],
                  key=lambda r: r[key], reverse=reverse)[:top]


def detect_alerts(rows, min_vr, min_net, min_chg, min_turnover, top=15):
    """异动检测：放量 + 大额净流入（相对全市场筛选，不是绝对值）。

    「相对」很重要：全市场普涨日所有股票都净流入，
    绝对额阈值会选出全部标的。用「净流入排名 + 相对当日均值」更稳健。
    """
    if not rows:
        return []
    nets = [r['net'] for r in rows]
    mkt_avg = sum(nets) / len(nets)

    out = []
    for r in rows:
        reasons = []
        if r['vr'] is not None and r['vr'] >= min_vr:
            reasons.append('量比%.2f' % r['vr'])
        if r['net'] >= min_net and r['net'] > mkt_avg * 20:
            reasons.append('净流入%.0f万' % (r['net'] / 1e4))
        if r['chg'] is not None and r['chg'] >= min_chg:
            reasons.append('涨%.1f%%' % r['chg'])
        if r['turnover'] is not None and r['turnover'] >= min_turnover:
            reasons.append('换手%.1f%%' % r['turnover'])
        if len(reasons) >= 2:
            r['alert_reasons'] = reasons
            out.append(r)
    out.sort(key=lambda r: -(r['net'] or 0))
    return out[:top]


CSV_FIELDS = ['时间', '代码', '名称', '板块', '现价', '涨跌幅%', '成交额(亿)',
              '换手%', '换手进度%', '量比(分时口径)', '量能进度%', '全单净额(万)',
              '净额占成交额%', '超大单(万)', '大单(万)', '流入(亿)', '流出(亿)']


NOTIFY_BIN = os.path.join(BASE, '_build/hk_notify/hk_notify.app/Contents/MacOS/hk_notify')


def notify(title, subtitle, message, group=None, highlight=True):
    """发 macOS 本地通知（失败不影响主流程）。

    <b>优先用 hk_notify</b>：osascript 的通知在系统里归属 Script Editor2，
    且被标记为「匿名请求」，横幅可能不弹（只进通知中心历史）。
    hk_notify 有独立 bundle id，走正规应用通道，
    并由常驻面板进程以大窗口展示完整明细（横幅只显示一两行）。
    osascript 仅作回退。

    <b>group</b>：面板按分组各开一个独立窗口，不同监控互不干扰；
    不传则进默认窗口。

    <b>highlight</b>：消息级红色高亮开关。个股类监控传 True，
    面板按「个股是否首次出现」判色：第一次出现的股票标红，
    该股再次出现时转为黑色。板块类监控传 False，整条消息保持黑色。
    """
    args = [title, subtitle, message]
    if group:
        args = ['--group', group] + args
    if not highlight:
        args = ['--no-highlight'] + args
    if os.path.exists(NOTIFY_BIN):
        try:
            subprocess.run([NOTIFY_BIN] + args, check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=15)
            return
        except Exception:
            pass
    try:
        script = ('display notification "%s" with title "%s" subtitle "%s"'
                  % (message.replace('"', "'"), title.replace('"', "'"),
                     subtitle.replace('"', "'")))
        subprocess.run(['osascript', '-e', script], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    except Exception:
        pass


def timestamped_path(base, ext=None, now=None):
    """按时间戳生成文件名：<base>_YYYYMMDD_HHMMSS<ext>。

    用于「每轮单独落盘一个文件」，避免所有轮次混在一个 CSV 里。
    目录不存在时自动创建。
    """
    now = now or datetime.now()
    suffix = os.path.splitext(base)[1]
    e = ext or suffix or '.csv'
    stem = base[:-len(suffix)] if suffix else base
    d = os.path.dirname(stem)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    return '%s_%s%s' % (stem, now.strftime('%Y%m%d_%H%M%S'), e)


def write_push_log(dir_path, name, title, lines):
    """把一次推送的完整名单落盘（按时间戳命名）。

    弹窗被关掉后就查不到记录了，而榜单本身就是要看的内容，
    故名单一律落盘，通知只给摘要。
    """
    if not dir_path:
        return None
    try:
        p = timestamped_path(os.path.join(dir_path, name), '.txt')
        with open(p, 'w', encoding='utf-8') as f:
            f.write('%s\n%s\n\n' % (title, datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
            f.write('\n'.join(lines))
        return p
    except Exception:
        return None


def load_fired_state(path, today=None):
    """读取「今天已推送过」的标的集合。

    去重状态落盘而非只放内存：应用重启后进程会重来，
    若不落盘，同一只票在同一天会被重复推送（实测上午应用重启后重推了 271 条）。
    按交易日失效，跨日自动清空。

    <b>坑</b>：调用方必须在循环内按交易日重新加载，不能只在启动时读一次 ——
    常驻进程会跨越多个交易日，启动时读到的集合会被后续每一天沿用，
    于是「每票每天一次」的额度在第一天就用完，之后永远不再推送
    （实测 12-16 推满 30 只后，12-17/12-18/12-21 全部推送为空）。
    """
    if not path:
        return set()
    today = today or datetime.now().strftime('%Y%m%d')
    try:
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                payload = json.load(f)
            if payload.get('date') == today:
                return set(payload.get('codes') or [])
    except Exception:
        pass
    return set()


def save_fired_state(path, codes, today=None):
    """保存「今天已推送过」的标的集合。"""
    if not path:
        return
    try:
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'date': today or datetime.now().strftime('%Y%m%d'),
                       'codes': sorted(codes)}, f)
    except Exception:
        pass


def load_push_signatures(path, today=None):
    """读取「今天已推送过的榜单指纹」集合。

    榜单类监控（换手率榜/资金流入/量能四指标/板块资金）每轮都在算，
    但榜单内容常常与上一轮完全一样（实测 sector_flow_top 一天推了 524 次）。
    用「上榜标的集合的指纹」判重：指纹相同说明榜单没变化，不再重复推送。

    指纹按交易日失效，跨日自动清空。
    """
    if not path:
        return set()
    today = today or datetime.now().strftime('%Y%m%d')
    try:
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                payload = json.load(f)
            if payload.get('date') == today:
                return set(payload.get('signatures') or [])
    except Exception:
        pass
    return set()


def save_push_signatures(path, signatures, today=None):
    """保存「今天已推送过的榜单指纹」。"""
    if not path:
        return
    try:
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'date': today or datetime.now().strftime('%Y%m%d'),
                       'signatures': sorted(signatures)}, f)
    except Exception:
        pass


def push_signature(codes):
    """由上榜标的集合算出榜单指纹。

    只用标的代码，不含数值 —— 榜单的「成员」变了才需要再推一次；
    同一批标的的数值波动（量比从 18 变成 20）不再重复打扰。
    """
    return '|'.join(sorted(codes))


def write_csv(path, rows, append=True):
    exists = os.path.exists(path) and append
    with open(path, 'a' if append else 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='')
        if not exists:
            w.writeheader()
        for r in rows:
            prog = r.get('progress')
            w.writerow({
                '时间': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                '代码': r['code'], '名称': r['name'], '板块': r['board'],
                '现价': round(r['price'], 2) if r['price'] else '',
                '涨跌幅%': round(r['chg'], 2) if r['chg'] is not None else '',
                '成交额(亿)': round(r['amount'] / 1e8, 3),
                '换手%': round(r['turnover'], 3) if r['turnover'] is not None else '',
                '换手进度%': (round(r['turn_prog'], 1) if r.get('turn_prog') is not None else ''),
                '量比(分时口径)': round(r['vr'], 3) if r['vr'] is not None else '',
                '量能进度%': round(prog * 100, 1) if prog is not None else '',
                '全单净额(万)': round(r['net'] / 1e4, 1),
                '净额占成交额%': round(r['net_ratio'], 3),
                '超大单(万)': round(r['xlarge'] / 1e4, 1),
                '大单(万)': round(r['large'] / 1e4, 1),
                '流入(亿)': round(r['in_amount'] / 1e8, 3),
                '流出(亿)': round(r['out_amount'] / 1e8, 3)})
    return path


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>盘中实时监控看板</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:20px;font:13px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 4px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:10px 14px;margin-bottom:12px;
display:flex;flex-wrap:wrap;gap:4px 24px;font-size:12px}
.meta b{color:#57606a;font-weight:600;margin-right:5px}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-bottom:12px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(132px,1fr));gap:12px}
.kpi div{border-left:3px solid #d0d7de;padding-left:9px}
.kpi .k{font-size:11px;color:#57606a}
.kpi .v{font-size:16px;font-weight:600;font-variant-numeric:tabular-nums}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:10px}
table{border-collapse:collapse;width:100%;min-width:900px}
th,td{padding:5px 8px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a;position:sticky;top:0}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.rule{font-weight:600}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.badge{display:inline-block;background:#0969da;color:#fff;border-radius:3px;
padding:1px 6px;font-size:11px;margin-right:4px}
h2{font-size:15px;margin:22px 0 8px;padding-left:8px;border-left:3px solid #0969da}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#3d444d;line-height:1.9}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#4a3a00;line-height:1.9}
</style></head><body>
<h1>盘中实时监控看板</h1>
<div class="meta">
<span><b>数据时点</b>__TIME__</span>
<span><b>状态</b>__STATUS__</span>
<span><b>样本</b>__NSAMPLE__ 只</span>
<span><b>数据源</b>新浪全市场资金流快照（当日实时）</span>
<span><b>本轮耗时</b>__EL__ 秒</span>
<span><b>刷新</b>__REFRESH__</span>
</div>

<div class="kpi">
<div><div class="k">全市场成交额</div><div class="v">__AMT__ 亿</div></div>
<div><div class="k">全单净额</div><div class="v __C_NET__">__NET__ 亿</div></div>
<div><div class="k">净流入家数</div><div class="v pos">__N_IN__</div></div>
<div><div class="k">净流出家数</div><div class="v neg">__N_OUT__</div></div>
<div><div class="k">上涨家数</div><div class="v">__N_UP__</div></div>
<div><div class="k">平均换手率</div><div class="v">__TO__ %</div></div>
<div><div class="k">量比中位数</div><div class="v">__VR__ </div></div>
<div><div class="k">量能进度</div><div class="v">__PROG__ %</div></div>
<div><div class="k">换手进度中位数</div><div class="v">__TPMED__ %</div></div>
<div><div class="k">已交易时长占比</div><div class="v">__TPROG__ %</div></div>
</div>

<h2>换手进度 TOP30（今日换手率 ÷ 昨日全天换手率）</h2>
<div class="tbl"><table>
<thead><tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>换手%</th>
<th>换手进度%</th><th>昨日换手%</th><th>全单净额(万)</th><th>涨跌%</th><th>成交额(亿)</th></tr></thead>
<tbody>__TPROWS__</tbody></table></div>
<div class="note">换手进度 = 今日实时换手率 ÷ 昨日全天换手率 × 100%，
回答「今天的量是否已放大到昨天的水平」。
昨日换手率低于 0.5% 的标的不计算（基数过小会导致进度失真）。</div>

<h2>异动监控（放量 + 资金流入 + 上涨 同时满足）</h2>
<div class="tbl"><table>
<thead><tr><th>代码</th><th>名称</th><th>板块</th><th>现价</th><th>涨幅%</th>
<th>成交额(亿)</th><th>换手%</th><th>量比</th><th>量能进度%</th>
<th>净额(万)</th><th>净额占成交额%</th><th>超大单(万)</th><th>触发条件</th></tr></thead>
<tbody>__ALERT_ROWS__</tbody></table></div>

<h2>净流入 TOP30</h2>
<div class="tbl"><table>
<thead><tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>现价</th><th>涨幅%</th>
<th>成交额(亿)</th><th>换手%</th><th>量比</th><th>净额(万)</th>
<th>净额占成交额%</th><th>超大单(万)</th><th>大单(万)</th><th>流入(亿)</th></tr></thead>
<tbody>__INF_ROWS__</tbody></table></div>

<h2>净流出 TOP30</h2>
<div class="tbl"><table>
<thead><tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>现价</th><th>涨幅%</th>
<th>成交额(亿)</th><th>换手%</th><th>量比</th><th>净额(万)</th>
<th>净额占成交额%</th><th>超大单(万)</th><th>大单(万)</th><th>流出(亿)</th></tr></thead>
<tbody>__OUT_ROWS__</tbody></table></div>

<h2>换手率 TOP30</h2>
<div class="tbl"><table>
<thead><tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>现价</th><th>涨幅%</th>
<th>成交额(亿)</th><th>换手%</th><th>量比</th><th>净额(万)</th><th>净额占成交额%</th></tr></thead>
<tbody>__TO_ROWS__</tbody></table></div>

<div class="note">
<b>口径说明</b><br>
1. 全部为<b>当日累计</b>值（盘中随时间递增），非瞬时值。<br>
2. <b>换手率</b>为新浪口径（<b>万分比</b>，382.326 = 3.823%），
   已用「成交额 ÷ 换手率」反推流通市值交叉验证（安控科技约 30.7 亿、中际旭创约 5253 亿，量级合理）。<br>
3. <b>量比</b>为<b>标准分时口径</b> = 当日累计成交额 ÷ 过去 5 日<b>同时段</b>平均累计额，
   与行情软件口径一致（本地 5 分钟 K 线预计算，按交易日缓存）。<br>
   <b>量能进度</b> = 当日累计成交额 ÷ 过去 5 日<b>全天</b>均额，
   回答「按当前节奏今天收市能到几倍量」。<br>
   两个口径含义不同，不可混用：量比看<b>此刻</b>相对过去同时段的放量，
   量能进度看<b>全天</b>总量。<br>
4. <b>净额</b>为全单净额（流入−流出，含中小单），与东财「主力净额」口径不同。<br>
5. 数据源：新浪 MoneyFlow.ssl_bkzj_ssggzj 单请求全量（实测 1.0~1.3 秒 / 6457 只，
   连续调用无��流）；已与 hq.sinajs 交叉校验，成交额差异 &lt; 0.001%。
</div>

<div class="warn">
<b>解读提醒</b><br>
1. 资金流是「成交的拆分」：<b>净流入与上涨是同步关系，不是因果</b>。
   净流入榜不能直接当作买入信号。<br>
2. <b>大额净流出不等于下跌</b>：大宗交易、ETF 调仓等非方向性因素会造成大额净流出。<br>
3. 盘中数据随时变化，本看板每轮刷新一次，仅供参考，不构成投资建议。
</div>
</body></html>
"""


def write_html(path, rows, alerts, inflow, outflow, turnover_top, elapsed, status):
    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    def trs(lst, extra=None, n=30):
        """基础 11 列 + extra 追加列。

        extra 为 [(取值函数, css 类), ...]，列数必须与表头一致。
        """
        s = ''
        for i, r in enumerate(lst[:n], 1):
            cells = [
                '<td class="num rule">%d</td>' % i,
                '<td class="mono">%s</td>' % r['code'],
                '<td>%s</td>' % esc(r['name']),
                '<td>%s</td>' % r['board'],
                '<td class="num">%s</td>' % ('%.2f' % r['price'] if r['price'] else '-'),
                '<td class="num %s">%s</td>' % (_cls(r['chg']), _fmt(r['chg'])),
                '<td class="num">%.3f</td>' % (r['amount'] / 1e8),
                '<td class="num">%s</td>' % ('%.2f' % r['turnover'] if r['turnover'] is not None else '-'),
                '<td class="num">%s</td>' % ('%.2f' % r['vr'] if r['vr'] is not None else '-'),
                '<td class="num %s">%s</td>' % (_cls(r['net']), _fmt(r['net'] / 1e4, 1)),
                '<td class="num">%.2f</td>' % r['net_ratio'],
            ]
            for fn, cls in (extra or []):
                cells.append('<td class="num %s">%s</td>' % (cls, fn(r)))
            s += '<tr>%s</tr>' % ''.join(cells)
        return s

    def alert_trs(lst):
        s = ''
        for r in lst:
            badges = ''.join('<span class="badge">%s</span>' % esc(x)
                             for x in r.get('alert_reasons', []))
            s += ('<tr><td class="mono">%s</td><td>%s</td><td>%s</td>'
                  '<td class="num">%s</td><td class="num %s">%s</td>'
                  '<td class="num">%s</td><td class="num">%s</td><td class="num">%s</td>'
                  '<td class="num">%s</td>'
                  '<td class="num %s">%s</td><td class="num">%s</td>'
                  '<td class="num">%s</td><td>%s</td></tr>'
                  % (r['code'], esc(r['name']), r['board'],
                     '%.2f' % r['price'] if r['price'] else '-',
                     _cls(r['chg']), _fmt(r['chg']),
                     '%.3f' % (r['amount'] / 1e8),
                     '%.2f' % r['turnover'] if r['turnover'] is not None else '-',
                     '%.2f' % r['vr'] if r['vr'] is not None else '-',
                     '%.1f' % (r['progress'] * 100) if r['progress'] is not None else '-',
                     _cls(r['net']), _fmt(r['net'] / 1e4, 1),
                     '%.2f' % r['net_ratio'],
                     '%.1f' % (r['xlarge'] / 1e4),
                     badges))
        return s

    n_in = sum(1 for r in rows if r['net'] > 0)
    n_out = sum(1 for r in rows if r['net'] < 0)
    n_up = sum(1 for r in rows if r['chg'] is not None and r['chg'] > 0)
    net_sum = sum(r['net'] for r in rows) / 1e8
    amt_sum = sum(r['amount'] for r in rows) / 1e8
    tos = [r['turnover'] for r in rows if r['turnover'] is not None]
    to_avg = sum(tos) / len(tos) if tos else None
    prog = session_progress()
    # 量能进度 = 全市场当日成交额 ÷ 全市场近5日均额（用个股中位数近似）
    progs = [r['progress'] for r in rows if r['progress'] is not None]
    prog_med = sorted(progs)[len(progs) // 2] if progs else None
    vrs = [r['vr'] for r in rows if r['vr'] is not None]
    vr_med = sorted(vrs)[len(vrs) // 2] if vrs else None

    html = HTML_TPL
    html = html.replace('__TIME__', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    html = html.replace('__STATUS__', status)
    html = html.replace('__NSAMPLE__', '{:,}'.format(len(rows)))
    html = html.replace('__EL__', '%.2f' % elapsed)
    html = html.replace('__REFRESH__', '每 15 秒（可用 --interval 调整）')
    html = html.replace('__AMT__', '%.0f' % amt_sum)
    # 换手进度榜
    tp_rows = ''
    tp_top = sorted([r for r in rows if r.get('turn_prog') is not None],
                    key=lambda x: -x['turn_prog'])[:30]
    for i, r in enumerate(tp_top, 1):
        tp_rows += ('<tr><td class="num rule">%d</td><td class="mono">%s</td><td>%s</td>'
                    '<td>%s</td><td class="num">%.2f</td><td class="num">%.2f</td>'
                    '<td class="num">%.0f</td><td class="num">%.0f</td>'
                    '<td class="num %s">%+.2f</td><td class="num">%.3f</td></tr>'
                    % (i, r['code'], esc(r['name']), r['board'],
                       r['turnover'] or 0, r['turn_prog'],
                       r['turnover'] / (r['turn_prog'] / 100.0) if r['turn_prog'] else 0,
                       r['net'] / 1e4,
                       _cls(r['chg']), r['chg'] or 0, r['amount'] / 1e8))
    html = html.replace('__TPROWS__', tp_rows)
    tps = [r['turn_prog'] for r in rows if r.get('turn_prog') is not None]
    html = html.replace('__TPMED__', '%.0f' % sorted(tps)[len(tps) // 2] if tps else '-')
    html = html.replace('__C_NET__', _cls(net_sum))
    html = html.replace('__NET__', '%+.1f' % net_sum)
    html = html.replace('__N_IN__', '{:,}'.format(n_in))
    html = html.replace('__N_OUT__', '{:,}'.format(n_out))
    html = html.replace('__N_UP__', '{:,}'.format(n_up))
    html = html.replace('__TO__', '%.2f' % to_avg if to_avg else '-')
    html = html.replace('__VR__', '%.2f' % vr_med if vr_med else '-')
    html = html.replace('__PROG__', '%.0f' % (prog_med * 100) if prog_med else '-')
    html = html.replace('__TPROG__', '%.0f' % (prog * 100))
    html = html.replace('__ALERT_ROWS__', alert_trs(alerts) or
                        '<tr><td colspan="13" class="flat">本轮无标的满足全部触发条件</td></tr>')
    html = html.replace('__INF_ROWS__', trs(inflow, [
        (lambda r: '%.1f' % (r['xlarge'] / 1e4), ''),
        (lambda r: '%.1f' % (r['large'] / 1e4), ''),
        (lambda r: '%.3f' % (r['in_amount'] / 1e8), ''),
    ]))
    html = html.replace('__OUT_ROWS__', trs(outflow, [
        (lambda r: '%.1f' % (r['xlarge'] / 1e4), ''),
        (lambda r: '%.1f' % (r['large'] / 1e4), ''),
        (lambda r: '%.3f' % (r['out_amount'] / 1e8), ''),
    ]))
    html = html.replace('__TO_ROWS__', trs(turnover_top))
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 看板已写入 %s' % path)


def _fmt(v, d=2):
    return '-' if v is None else '%+.*f' % (d, v)


def _cls(v):
    if v is None:
        return ''
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


def print_top(title, rows, n=15):
    print('\n=== %s ===' % title)
    print('%-3s %-7s %-9s %-6s %7s %8s %9s %8s %9s %8s' % (
        '#', '代码', '名称', '板块', '涨跌%', '成交额(亿)', '换手%', '量比', '净额(万)', '净占比%'))
    for i, r in enumerate(rows[:n], 1):
        print('%-3d %-7s %-9s %-6s %+7.2f %8.2f %9.2f %8.2f %+9.0f %8.2f' % (
            i, r['code'], (r['name'] or '')[:8], r['board'], r['chg'] or 0,
            r['amount'] / 1e8, r['turnover'] or 0, r['vr'] or 0,
            r['net'] / 1e4, r['net_ratio'] or 0))


def main():
    ap = argparse.ArgumentParser(description='盘中实时监控：成交/换手/资金流')
    ap.add_argument('--interval', type=int, default=15, help='轮询间隔（秒）')
    ap.add_argument('--once', action='store_true', help='只跑一轮')
    ap.add_argument('--codes', default='', help='只监控指定标的（逗号分隔）')
    ap.add_argument('--top', type=int, default=30, help='TOP 榜条数')
    ap.add_argument('--csv', default='', help='CSV 输出（追加）')
    ap.add_argument('--html', default='', help='HTML 看板输出（每轮覆盖）')
    ap.add_argument('--min-amount', type=float, default=1e6, help='成交额下限（元）')
    ap.add_argument('--alert-vr', type=float, default=1.5, help='异动：量比阈值')
    ap.add_argument('--alert-net', type=float, default=5e7, help='异动：净流入阈值（元）')
    ap.add_argument('--alert-chg', type=float, default=3.0, help='异动：涨幅阈值（%%）')
    ap.add_argument('--alert-turnover', type=float, default=5.0, help='异动：换手率阈值（%%）')
    ap.add_argument('--no-trading-check', action='store_true', help='不检查交易时段')
    ap.add_argument('--session-only', action='store_true',
                    help='只在交易时段取数（休市期间等待，开盘自动恢复）')
    ap.add_argument('--baseline-cache', default='/tmp/hk_intraday_baseline.json',
                    help='分时量比基准缓存文件（按交易日失效）')
    ap.add_argument('--prev-vol-cache', default='/tmp/hk_prev_vol.json',
                    help='昨日成交量/成交额基准缓存（用于换手进度）')
    ap.add_argument('--notify', action='store_true', help='全市场异动时发 macOS 本地通知')
    ap.add_argument('--alert-turn-prog', type=float, default=300.0,
                    help='异动：换手进度阈值（%%，今日换手率÷昨日全天换手率）')
    ap.add_argument('--alert-turn-prog-up', type=float, default=0.0,
                    help='异动：换手进度告警的涨幅下限（%%，0 表示不限制）')
    ap.add_argument('--notify-top', type=int, default=10,
                    help='每轮最多推送几只（避免刷屏）')
    ap.add_argument('--notify-daily-max', type=int, default=30,
                    help='全天推送总量上限（只推每票一次，但仍需总量封顶）')
    ap.add_argument('--csv-dir', default='', help='每轮单独落盘的目录（文件名带时间戳）')
    ap.add_argument('--html-dir', default='', help='每轮单独落盘的 HTML 目录（文件名带时间戳）')
    ap.add_argument('--push-dir', default='', help='推送名单落盘目录（按时间戳命名）')
    ap.add_argument('--fired-state', default='/tmp/hk_realtime_fired.json',
                    help='异动推送去重状态文件（按交易日失效）')
    ap.add_argument('--alert-db', default='/Users/whyszsy/hikyuu/monitor_snapshots/alerts.db',
                    help='告警落库路径（sqlite）')
    ap.add_argument('--snapshot-interval', type=int, default=300,
                    help='快照落盘间隔（秒），与主循环间隔独立')
    ap.add_argument('--board-db', default='/Users/whyszsy/hikyuu/monitor_snapshots/boards.db',
                    help='榜单时序落库路径（sqlite，每轮留档）')
    args = ap.parse_args()

    print('实时监控启动 | 间隔 %d 秒 | 数据源: 新浪全市场快照（当日实时）' % args.interval)
    meta = load_meta()
    print('A 股白名单 %d 只' % len(meta))
    avg_amount = load_avg_amount()
    print('本地均额基准 %d 只（用于量能进度）' % len(avg_amount))
    baseline = load_intraday_baseline(cache_path=args.baseline_cache)
    print('分时量比基准 %d 只（标准量比，缓存: %s）' % (
        len(baseline), args.baseline_cache or '无'))
    prev_vol = load_free_shares(cache_path=args.prev_vol_cache)
    print('昨日量额基准 %d 只（用于换手进度）' % len(prev_vol))

    only = set(c.strip() for c in args.codes.split(',') if c.strip()) or None
    if only:
        print('仅监控指定标的: %s' % ','.join(sorted(only)))

    fired = load_fired_state(args.fired_state)   # 异动推送去重（每只票每天只推一次）
    if fired:
        print('已推送过的标的 %d 只（延续今日的去重记录）' % len(fired))
    fired_date = datetime.now().strftime('%Y%m%d')   # 去重集合所属的交易日
    store = AlertStore(args.alert_db)
    print('告警落库：%s（%s）' % (args.alert_db, '可用' if store.conn else '不可用'))
    board_store = BoardStore(args.board_db) if args.board_db else None
    if board_store and board_store.conn:
        print('榜单时序落库：%s（可用）' % args.board_db)
    elif args.board_db:
        print('榜单时序落库：%s（不可用）' % args.board_db)
    idle_since = None   # 进入休市等待的时刻
    # 起点回退一个快照间隔，使首轮就落盘一次（否则要等满一个间隔才有文件）
    last_snapshot = datetime.now() - timedelta(seconds=args.snapshot_interval)

    try:
        while True:
            # 跨交易日重置推送去重：常驻进程会连续跑多个交易日，
            # 若沿用前一天的集合，「每票每天一次」的额度在第一天就用完，
            # 之后每天都不再推送（实测 12-16 推满 30 只后连推 3 天全空）。
            today = datetime.now().strftime('%Y%m%d')
            if today != fired_date:
                print('%s 交易日切换（%s → %s），重置推送去重记录'
                      % (datetime.now().strftime('%H:%M:%S'), fired_date, today))
                fired = load_fired_state(args.fired_state, today=today)
                fired_date = today
            # 交易时段守卫：休市期间不取数（快照已冻结，重复取数只会重复推送）
            if args.session_only:
                state, wait = session_status()
                if state not in ('am', 'pm'):
                    if args.once:
                        print('%s 非交易时段（%s），单轮模式直接退出'
                              % (datetime.now().strftime('%H:%M:%S'), state))
                        break
                    if idle_since is None:
                        idle_since = datetime.now()
                        print('%s %s，等待开盘（下一时段还有 %.0f 秒）' % (
                            idle_since.strftime('%H:%M:%S'),
                            {'pre': '盘前', 'lunch': '午间休市',
                             'closed': '已收盘', 'weekend': '非交易日'}[state],
                            wait))
                    time.sleep(min(args.interval, max(1.0, wait)) if wait else args.interval)
                    continue
                if idle_since is not None:
                    print('%s 已开盘，恢复监控（休市等待 %.0f 秒）' % (
                        datetime.now().strftime('%H:%M:%S'),
                        (datetime.now() - idle_since).total_seconds()))
                    idle_since = None

            t0 = time.time()
            snap = fetch_snapshot()
            if not snap:
                print('%s 本轮无数据（接口异常），2 秒后重试' % datetime.now().strftime('%H:%M:%S'))
                if args.once:
                    break
                time.sleep(2)
                continue

            # 用行情接口修正涨跌幅（快照的 changeratio 对部分标的为 0）
            rows = build_rows(snap, meta, avg_amount, args.min_amount, baseline, prev_vol)
            if only:
                rows = [r for r in rows if r['code'] in only]
            # 对 TOP 候选拉行情校验
            top_cand = [r['code'] for r in rank_by(rows, 'net', args.top * 2)]
            top_cand += [r['code'] for r in rank_by(rows, 'turnover', args.top)]
            hq = fetch_hq(list(set(top_cand)))
            for r in rows:
                q = hq.get(r['code'])
                if q and q.get('chg') is not None:
                    r['chg'] = q['chg']
                    r['price'] = r['price'] or q['price']

            el = time.time() - t0
            status = market_state()

            inflow = rank_by(rows, 'net', args.top)
            outflow = rank_by(rows, 'net', args.top, reverse=False)
            to_top = rank_by(rows, 'turnover', args.top)
            alerts = detect_alerts(rows, args.alert_vr, args.alert_net,
                                   args.alert_chg, args.alert_turnover)

            print('\n%s 全市场 %d 只 | %s | 耗时 %.2f 秒' % (
                datetime.now().strftime('%H:%M:%S'), len(rows), status, el))
            print('  成交额 %.0f 亿 | 全单净额 %+.1f 亿 | 净流入 %d / 净流出 %d | 上涨 %d' % (
                sum(r['amount'] for r in rows) / 1e8,
                sum(r['net'] for r in rows) / 1e8,
                sum(1 for r in rows if r['net'] > 0),
                sum(1 for r in rows if r['net'] < 0),
                sum(1 for r in rows if r['chg'] is not None and r['chg'] > 0)))
            print_top('净流入 TOP%d' % args.top, inflow, 10)
            print_top('净流出 TOP%d' % args.top, outflow, 10)
            print_top('换手率 TOP%d' % args.top, to_top, 10)
            if alerts:
                print('\n=== 异动（放量+资金+涨幅 同时满足，%d 只）===' % len(alerts))
                for r in alerts[:10]:
                    print('  %-7s %-9s %6s  触发: %s' % (
                        r['code'], (r['name'] or '')[:8], r['board'],
                        ' + '.join(r['alert_reasons'])))

            # 全市场异动推送（换手进度突破 / 极端换手）
            if args.notify:
                # 每只票每天只推一次：换手进度会随成交推进不断刷新档位，
                # 按档位推送会让放量票一天推十几次（实测 002786 银宝山新 18 次），
                # 实质是噪音。改为「首次突破阈值时推一次」，并可叠加涨幅过滤。
                pushed = 0
                pushed_rows = []
                push_lines = ['换手进度异动（%s）' % datetime.now().strftime('%m-%d %H:%M'),
                              '每只票每天只推一次，全天总量上限 %d 只' % args.notify_daily_max,
                              '']
                # 今日已推总量达到上限就不再推了，否则每轮都会把新的票补进来，
                # 全天累计仍是几十条（实测按「每票一次」推送，一天 271 条）。
                daily_left = args.notify_daily_max - len(fired)
                if daily_left <= 0:
                    print('  今日换手进度推送已达上限 %d 只，不再推送'
                          % args.notify_daily_max)
                for r in rows:
                    if daily_left <= 0:
                        break
                    if only and r['code'] not in only:
                        continue
                    if r['code'] in fired:
                        continue
                    tp = r.get('turn_prog')
                    tv = r.get('turnover')
                    if not tp or not tv:
                        continue
                    if tp < args.alert_turn_prog:
                        continue
                    if args.alert_turn_prog_up and (
                            r['chg'] is None or r['chg'] < args.alert_turn_prog_up):
                        continue
                    fired.add(r['code'])
                    pushed += 1
                    daily_left -= 1
                    pushed_rows.append(r)
                    msg = ('%s %s 换手率 %.1f%%，进度 %.0f%%（昨全天换手 %.1f%%），'
                           '现价 %.2f (%+.1f%%)' % (
                               r['code'], r['name'] or '', tv, tp,
                               tv / (tp / 100.0) if tp else 0,
                               r['price'] or 0, r['chg'] or 0))
                    print('  ★ 推送: %s' % msg)
                    notify('%s %s 换手异动' % (r['code'], (r['name'] or '')[:6]),
                           '全市场监控', msg, group='换手异动')
                    push_lines.append('%s %s  换手%.1f%%  进度%.0f%%  %+.2f%%' % (
                        r['code'], (r['name'] or '')[:8], tv, tp, r['chg'] or 0))
                    if pushed >= args.notify_top:
                        break
                if pushed:
                    p = write_push_log(args.push_dir, 'realtime_turn_prog_push',
                                       '换手进度异动 %d 只' % pushed, push_lines)
                    if p:
                        print('  推送名单已写入 %s' % p)
                    save_fired_state(args.fired_state, fired, today=fired_date)
                    store.write('realtime_alert', '换手进度异动',
                                [{'code': r['code'], 'name': r['name'],
                                  'board': r['board'], 'price': r['price'],
                                  'chg': r['chg'], 'turnover': r['turnover'],
                                  'amount': r['amount'], 'net': r['net'],
                                  'net_ratio': r['net_ratio'], 'vr': r['vr'],
                                  'turn_prog': r['turn_prog'],
                                  'progress': r.get('progress'),
                                  'alert_reasons': '换手进度%.0f%%' % (r.get('turn_prog') or 0)}
                                 for r in pushed_rows],
                                list_type='alert', reason='换手进度超阈值', force=True)

            if args.csv:
                write_csv(args.csv, inflow + outflow + to_top)
            if args.html:
                write_html(args.html, rows, alerts, inflow, outflow, to_top, el, status)

            # 异动榜单落库（只写触发了提醒的）
            if alerts:
                store.write('realtime_alert', '全市场异动', alerts,
                            list_type='alert',
                            reason=' + '.join(alerts[0].get('alert_reasons') or []))

            # 按时间戳分文件落盘：主循环是 15 秒，但快照节奏单独控制
            # （默认 5 分钟），避免每 15 秒产生一个文件。
            now = datetime.now()
            due = (now - last_snapshot).total_seconds() >= args.snapshot_interval
            if due and (args.csv_dir or args.html_dir):
                last_snapshot = now
            if due and args.csv_dir:
                p = timestamped_path(os.path.join(args.csv_dir, 'realtime_monitor.csv'))
                write_csv(p, inflow + outflow + to_top, append=False)
                print('本轮 CSV 快照已写入 %s' % p)
            # 时序落库：每轮都留档，供看板做迭代呈现与历史回看
            # 只留三个榜单的前 N 名（全量是 6000+ 只/轮，存全量一年会到 GB 级）
            if due and args.board_db:
                db_rows = []
                for lst in (inflow, outflow, to_top):
                    for r in lst[:args.top]:
                        d = dict(r)
                        d['rank'] = len(db_rows) + 1
                        db_rows.append(d)
                bid = board_store.write('alerts', '全市场异动', db_rows)
                if bid:
                    print('本轮已入库：%s（%d 行）' % (bid, len(db_rows)))
            if due and args.html_dir:
                p = timestamped_path(os.path.join(args.html_dir, 'realtime_monitor.html'))
                write_html(p, rows, alerts, inflow, outflow, to_top, el, status)
                print('本轮 HTML 快照已写入 %s' % p)

            if args.once:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print('\n已停止')


if __name__ == '__main__':
    main()
