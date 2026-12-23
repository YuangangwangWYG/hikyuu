# -*- coding: utf-8 -*-
"""定时输出「5 分钟量 TOP N」股票名单（全市场）。

<b>主指标：5 分钟量占昨量比</b>
  = 最近一根<b>已完成</b>的 5 分钟 bar 成交量 ÷ 上一交易日全天成交量 × 100%

  例：10:03 取 09:55~10:00 那一根。100% 表示这一根 5 分钟就干掉了昨天一整天的量。
  反映「刚刚这一段有多凶」，盘中随时间变化，适合盯盘抓异动。

<b>附加指标：换手率倍数</b>
  = 今日实时换手率 ÷ 昨日全天换手率 × 100%（保留原有的累计口径，作为参考列）

口径与实现要点
  · <b>5 分钟 bar 来自新浪 K 线接口</b>（scale=5），bar 的时间标签是<b>该段的结束时刻</b>
    （09:35 表示 09:30~09:35）。要取「最近一根已完成的 bar」，
    即标签 ≤ 当前时间的那一根，不能直接取最后一根 ——
    最后一根可能仍在形成中（量不完整），且盘后会多出一根。
  · <b>成交量单位</b>：新浪 5 分钟接口给「股」，昨日全天量取自本地 H5 日线，
    单位是「手」，故需 ÷100 换算。实测与本地 H5 5 分钟线交叉校验误差 < 0.15%。
  · <b>市场前缀</b>：必须按 stock.db 的 marketid 取前缀（sh/sz/bj），
    不能按代码首字符猜 —— 北交所 920xxx 与沪市 B 股 900xxx 都以 9 开头。
    猜错会导致该批股票整体取不到数据（实测 356 只北交所股全部失败）。
  · 实时换手率来自新浪全市场资金流快照（turnover 为<b>万分比</b>，
    实测 886.703 → 8.867%），一次请求覆盖全市场，约 1.1 秒。
  · 昨日全天换手率 = 昨日成交量(手) ÷ 流通股本(股)×100。
    流通股本由<b>当日</b>快照反推：股本 = 成交额 ÷ (换手率/100) ÷ 价格。
    全部用当日口径（成交额、换手率、价格同属快照），避免与本地 H5 的
    前复权价混用——H5 是前复权价而快照 price 是原始价，混用会导致
    反推股本差上百倍（实测已踩坑修正）。
  · 昨日换手率低于 0.5% 的标的不计算换手倍数（基数过小会使倍数失真，
    实测某股昨日换手 0.10% 会算出 7000% 的倍数）。

数据源
  新浪 5 分钟 K 线   逐只取最近若干根 bar（并发 64，全市场 5580 只约 8 秒）
  新浪资金流快照     当日实时成交额/换手率/净额（一次请求覆盖全市场，约 1.1 秒）
  本地 H5 日线       上一交易日全天成交量（昨量分母）

用法：
    # 单轮
    python3 turnover_ratio_top.py

    # 每 5 分钟一轮（交易时段内），带通知与看板
    python3 turnover_ratio_top.py --interval 300 --notify \
            --html /Users/whyszsy/hikyuu/turnover_ratio_top.html \
            --csv /Users/whyszsy/hikyuu/turnover_ratio_top.csv
"""
import argparse
import csv
import json
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time as dtime

import requests

import monitor_realtime as mr
from alert_store import AlertStore
from board_store import BoardStore

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}

SNAPSHOT_URL = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                'MoneyFlow.ssl_bkzj_ssggzj?page=1&num=7000&sort=opendate&asc=0&daima=')
# 新浪 5 分钟 K 线：symbol 需带市场前缀，scale=5，datalen 取最近若干根
SINA_KLINE = ('https://quotes.sina.cn/cn/api/openapi.php/'
              'CN_MarketDataService.getKLineData?symbol=%s&scale=5&ma=no&datalen=%d')
BOARD_TYPES = (1, 8, 9)
MIN_PREV_TURNOVER = 0.5   # 昨日换手率下限（%），低于此值倍数失真

# stock.db 的 marketid → 新浪市场前缀（1=沪 2=深 3=北）
MARKET_PREFIX = {1: 'sh', 2: 'sz', 3: 'bj'}

# 取最近多少根 bar 用于定位「最近一根已完成的 bar」
KLINE_BARS = 8
# 5 分钟 bar 抓取的并发数（实测 64 并发全市场约 8 秒）
FETCH_WORKERS = 64

FIELDS = ['时间', '代码', '名称', '板块', '现价', '涨跌幅%', '5分钟量(手)',
          '5分钟量占昨量%', '昨日全天量(手)', '换手%', '昨日换手%',
          '换手倍数%', '成交额(亿)', '全单净额(万)', '净额占成交额%', '量比(分时口径)']

# 线程本地的 requests.Session：每线程一个连接池，避免重复建连
_tls = threading.local()


def _session():
    if not hasattr(_tls, 's'):
        _tls.s = requests.Session()
        _tls.s.headers.update(H_SINA)
    return _tls.s


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def load_meta(db_path=os.path.join(DATA, 'stock.db'), types=BOARD_TYPES):
    """A 股白名单与名称，返回 {code: (name, marketid)}。"""
    try:
        import sqlite3
        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            'select code, name, marketid from Stock where type in (%s)'
            % ','.join(str(t) for t in types)).fetchall()
        conn.close()
        return {c: (n, m) for c, n, m in rows if c and len(c) == 6}
    except Exception:
        return {}


def load_prev_vol(data_dir=DATA, cache_path=None):
    """上一交易日的全天成交量（手）与成交额（元），按交易日缓存。

    取的是<b>严格早于今日</b>的最后一根：本地 H5 可能已含当日数据，
    直接取 [-1] 会把今天当成昨天，昨量分母就错了。
    """
    cache = cache_path or os.path.join(data_dir, '_prev_vol_cache.json')
    # 缓存键必须含「今日」：昨量的取法是「严格早于今日的最后一根」，
    # 结果同时取决于 H5 的最新日期与今天。只用 H5 日期做键的话，
    # 昨天算的缓存今天会被误复用（昨量会少一天）。
    stamp = '%s_%s' % (_h5_last_date(data_dir), datetime.now().strftime('%Y%m%d'))
    if os.path.exists(cache):
        try:
            with open(cache, encoding='utf-8') as f:
                payload = json.load(f)
            if payload.get('stamp') == stamp:
                return payload['data']
        except Exception:
            pass
    import h5py
    today = datetime.now().strftime('%Y%m%d')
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
                    if len(d) < 2:
                        continue
                    dt = d['datetime'].astype('int64')
                    # datetime 为 14 位 YYYYMMDDHHMMSS，日期是前 8 位
                    prior = [i for i, v in enumerate(dt.tolist())
                             if str(v)[:8] < today]
                    if not prior:
                        continue
                    i = prior[-1]
                    out[sym[-6:]] = dict(
                        prev_vol=float(d['transCount'][i]),
                        prev_amount=float(d['transAmount'][i]) * 1e3)
        except Exception:
            continue
    try:
        with open(cache, 'w', encoding='utf-8') as f:
            json.dump({'stamp': stamp, 'data': out}, f)
    except Exception:
        pass
    return out


def _h5_last_date(data_dir=DATA):
    import h5py
    last = ''
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (data_dir, market)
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


def load_intraday_baseline(data_dir=DATA, days=5, cache_path=None):
    """过去 N 日分时累计成交额基准（标准量比用），按交易日缓存。"""
    cache = cache_path or '/tmp/hk_intraday_baseline.json'
    stamp = _h5_last_date(data_dir)
    if os.path.exists(cache):
        try:
            with open(cache, encoding='utf-8') as f:
                payload = json.load(f)
            if payload.get('stamp') == stamp and payload.get('days') == days:
                return payload['baseline']
        except Exception:
            pass
    import h5py
    import numpy as np
    today = datetime.now().strftime('%Y%m%d')
    baseline = {}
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
                    udays = sorted(set(d for d in day_arr.tolist() if d < today))
                    if len(udays) < days:
                        continue
                    cums = []
                    for dd in udays[-days:]:
                        m = day_arr == dd
                        cums.append(np.cumsum(amt[m]))
                    L = min(len(c) for c in cums)
                    baseline[sym[-6:]] = (np.mean([c[:L] for c in cums], axis=0) * 1e3).tolist()
        except Exception:
            continue
    try:
        with open(cache, 'w', encoding='utf-8') as f:
            json.dump({'stamp': stamp, 'days': days, 'baseline': baseline}, f)
    except Exception:
        pass
    return baseline


def fetch_snapshot(tries=3):
    """新浪全市场资金流快照（当日实时）。返回 dict[code] = dict。"""
    for i in range(tries):
        try:
            r = requests.get(SNAPSHOT_URL, headers=H_SINA, timeout=30)
            if r.status_code == 200:
                txt = r.text.strip()
                if txt and txt != '[]':
                    out = {}
                    for x in json.loads(txt):
                        sym = x.get('symbol') or ''
                        code = sym[-6:] if len(sym) >= 6 else ''
                        if not code:
                            continue

                        def f(k, scale=1.0):
                            try:
                                return float(x.get(k, 0)) * scale
                            except (TypeError, ValueError):
                                return None
                        out[code] = dict(
                            name=x.get('name'), price=f('trade'),
                            chg=f('changeratio', 100),
                            # turnover 原始值为<b>万分比</b>（实测 886.703 → 8.867%）
                            turnover=f('turnover', 0.01),
                            amount=f('amount'),
                            net=f('netamount'), net_ratio=f('ratioamount', 100),
                            xlarge_net=f('r0_net'))
                    return out
        except Exception:
            pass
        time.sleep(0.6 * (i + 1))
    return {}


def elapsed_bar(now=None):
    """当前时刻对应的 5 分钟 bar 位置，返回 (已完成 bar 数, 进度 0~1)。"""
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


def fetch_5min_bars(codes, marketids, now=None, tries=2, datalen=KLINE_BARS):
    """取每只股票今日最近的若干根 5 分钟 bar。

    返回 {code: [(标签时刻, 成交量(手)), ...]}，bar 按时间升序。
    成交量单位已从「股」换算为「手」（÷100，与本地 H5 日线的 transCount 一致）。

    只保留<b>今日</b>且已走完的 bar：
      · bar 的时间标签是「该段的结束时刻」，故标签 ≤ 当前时刻才算走完；
      · 停牌股的最后一根 bar 可能是几天前的，不过滤会被误当成今日的量
        （实测全市场有 12 只停牌股返回的是更早日期的 bar）。

    并发抓取：实测 64 并发下全市场 5580 只约 8 秒。
    """
    now = now or datetime.now()
    # 当前时刻的日期 + 时间：bar 标签是「该段的结束时刻」，
    # 故只取标签 ≤ 当前时刻的 bar，即「已经走完的那一段」。
    today = now.strftime('%Y-%m-%d')
    cutoff = now.strftime('%Y-%m-%d %H:%M:%S')

    def one(code):
        prefix = MARKET_PREFIX.get(marketids.get(code))
        if not prefix:
            return code, []
        url = SINA_KLINE % (prefix + code, datalen)
        for i in range(tries):
            try:
                r = _session().get(url, timeout=15)
                data = (r.json().get('result') or {}).get('data') or []
                bars = []
                for it in data:
                    try:
                        day, hm = it['day'].split(' ')
                        if day != today or day + ' ' + hm > cutoff:
                            continue
                        # volume 为股 → 手
                        bars.append((day + ' ' + hm, float(it.get('volume') or 0) / 100.0))
                    except Exception:
                        continue
                return code, bars
            except Exception:
                time.sleep(0.3 * (i + 1))
        return code, []

    out = {}
    if not codes:
        return out
    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as ex:
        for code, bars in ex.map(one, codes):
            if bars:
                out[code] = bars
    return out


def build_rows(snap, meta, prev_vol, baseline=None, min_amount=1e6,
               bars=None, now=None):
    """组装「5 分钟量占昨量比」监控行。

    主指标  5 分钟量占昨量% = 最近一根已完成 5min bar 量 ÷ 昨日全天量 × 100%
    附加指标 换手倍数%       = 今日实时换手率 ÷ 昨日全天换手率 × 100%
    """
    idx, frac = elapsed_bar()
    bars = bars or {}
    rows = []
    for code, x in snap.items():
        if code not in meta:
            continue
        amt = x['amount'] or 0
        if amt < min_amount:
            continue
        name, _mid = meta[code]
        pv = prev_vol.get(code)
        ratio = None
        turn_prev = None
        if pv and x['turnover'] and x['amount'] and x['price']:
            # 流通股本(股) = 成交额(元) ÷ (换手率/100) ÷ 价格(元)
            free_shares = x['amount'] / (x['turnover'] / 100.0) / x['price']
            if free_shares > 0:
                turn_prev = (pv['prev_vol'] * 100.0) / free_shares * 100.0
                if turn_prev >= MIN_PREV_TURNOVER:
                    ratio = x['turnover'] / turn_prev * 100.0
        # 5 分钟量占昨量比：最近一根已完成 bar 的量 ÷ 昨日全天量
        bar_vol = None
        bar_label = ''
        bar_ratio = None
        bl = bars.get(code)
        if bl and pv and pv['prev_vol'] > 0:
            bar_label, bar_vol = bl[-1]
            bar_ratio = bar_vol / pv['prev_vol'] * 100.0
        vr = None
        bl = (baseline or {}).get(code)
        if bl and idx is not None and idx < len(bl):
            base = bl[idx - 1] if idx > 0 else 0.0
            if idx < len(bl):
                base += (bl[idx] - base) * frac
            if base > 0:
                vr = amt / base
        rows.append(dict(
            code=code, name=name or x['name'], board=board_of(code),
            price=x['price'], chg=x['chg'], amount=amt,
            turnover=x['turnover'], turn_prev=turn_prev, ratio=ratio, vr=vr,
            bar_vol=bar_vol, bar_label=bar_label, bar_ratio=bar_ratio,
            prev_vol=(pv['prev_vol'] if pv else None),
            net=x['net'] or 0, net_ratio=x['net_ratio'] or 0,
            xlarge_net=x['xlarge_net'] or 0))
    return rows


def session_status(now=None):
    """当前交易时段状态。

    返回 (状态, 距下一时段开始的秒数)：
      pre 盘前 / lunch 午间休市 / closed 已收盘 / weekend 非交易日 / am|pm 盘中
    """
    return mr.session_status(now)


def market_state(now=None):
    """当前市场状态。"""
    now = now or datetime.now()
    if now.weekday() >= 5:
        return '非交易日（数据为最近收盘值）'
    t = now.time()
    if t < dtime(9, 15):
        return '盘前（数据为上一交易日收盘值）'
    if t <= dtime(11, 30):
        return '盘中实时'
    if t < dtime(13, 0):
        return '午间休市（快照已冻结）'
    if t <= dtime(15, 0):
        return '盘中实时'
    return '已收盘（数据为当日收盘值）'


def notify(title, message):
    """发 macOS 本地通知（复用 monitor_realtime 的实现，优先走 hk_notify）。"""
    mr.notify(title, '5 分钟量监控', message, group='换手率榜')


def show_dialog(title, message):
    """弹 macOS 对话框（承载完整 30 行名单）。

    用 Popen 异步执行，否则模态对话框会阻塞主循环。
    """
    try:
        script = ('display dialog "%s" with title "%s" buttons {"好"} '
                  'default button "好"'
                  % (message.replace('\\', '\\\\').replace('"', '\\"'),
                     title.replace('"', '\\"')))
        subprocess.Popen(['osascript', '-e', script],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    except Exception:
        pass


def _opt(v, digits=1):
    """可选值的格式化：None → 空串。"""
    if v is None:
        return ''
    return round(v, digits)


def write_csv(path, rows, append=True):
    exists = os.path.exists(path) and append
    with open(path, 'a' if append else 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, restval='')
        if not exists:
            w.writeheader()
        for r in rows:
            w.writerow({
                '时间': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                '代码': r['code'], '名称': r['name'], '板块': r['board'],
                '现价': round(r['price'], 2) if r['price'] else '',
                '涨跌幅%': round(r['chg'], 2) if r['chg'] is not None else '',
                '5分钟量(手)': _opt(r.get('bar_vol'), 0),
                '5分钟量占昨量%': _opt(r.get('bar_ratio'), 2),
                '昨日全天量(手)': _opt(r.get('prev_vol'), 0),
                '换手%': round(r['turnover'], 3) if r['turnover'] is not None else '',
                '昨日换手%': _opt(r.get('turn_prev'), 3),
                '换手倍数%': _opt(r.get('ratio'), 1),
                '成交额(亿)': round(r['amount'] / 1e8, 3),
                '全单净额(万)': round(r['net'] / 1e4, 1),
                '净额占成交额%': round(r['net_ratio'], 3),
                '量比(分时口径)': _opt(r.get('vr'), 3)})


def _fmt(v, d=2):
    return '-' if v is None else '%+.*f' % (d, v)


def _cls(v):
    if v is None:
        return ''
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>5 分钟量占昨量榜</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:20px;font:13px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 4px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:10px 14px;margin-bottom:12px;font-size:12px}
.meta b{color:#57606a;font-weight:600;margin-right:5px}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-bottom:12px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px}
.kpi div{border-left:3px solid #d0d7de;padding-left:9px}
.kpi .k{font-size:11px;color:#57606a}
.kpi .v{font-size:16px;font-weight:600}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:10px}
table{border-collapse:collapse;width:100%;min-width:960px}
th,td{padding:5px 8px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#3d444d;line-height:1.9}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#4a3a00;line-height:1.9}
</style></head><body>
<h1>5 分钟量占昨量榜（TOP__TOP__）</h1>
<div class="meta">
<span><b>数据时点</b>__TIME__</span>
<span><b>状态</b>__STATUS__</span>
<span><b>5分钟bar</b>__BAR__</span>
<span><b>全市场</b>__NSAMPLE__ 只</span>
<span><b>有效样本</b>__NVALID__ 只</span>
<span><b>数据源</b>新浪 5 分钟 K 线 + 全市场资金流快照（当日实时）</span>
<span><b>本轮耗时</b>__EL__ 秒</span>
</div>
<div class="kpi">
<div><div class="k">全市场成交额</div><div class="v">__AMT__ 亿</div></div>
<div><div class="k">全单净额</div><div class="v __C_NET__">__NET__ 亿</div></div>
<div><div class="k">占昨量中位数</div><div class="v">__MED__ %</div></div>
<div><div class="k">占比 ≥ 10% 的家数</div><div class="v">__N10__</div></div>
<div><div class="k">占比 ≥ 20% 的家数</div><div class="v">__N20__</div></div>
<div><div class="k">上涨家数</div><div class="v">__NUP__</div></div>
</div>
<div class="tbl"><table>
<thead><tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>现价</th><th>涨跌%</th>
<th>5分钟量(手)</th><th>占昨量%</th><th>昨日全天量(手)</th>
<th>换手%</th><th>换手倍数%</th><th>成交额(亿)</th>
<th>全单净额(万)</th><th>量比</th></tr></thead>
<tbody>__ROWS__</tbody></table></div>
<div class="note">
<b>口径说明</b><br>
1. <b>5 分钟量占昨量%</b> = 最近一根<b>已完成</b>的 5 分钟 bar 成交量 ÷ 上一交易日全天成交量 × 100%。
   bar 的时间标签是该段的<b>结束时刻</b>（09:35 表示 09:30~09:35）。<br>
2. <b>换手倍数%</b> = 今日实时换手率 ÷ 昨日全天换手率 × 100%（累计口径，作参考列）。<br>
3. 昨日全天换手率 = 昨日成交量 ÷ 流通股本；流通股本由当日快照反推
   （成交额 ÷ 换手率 ÷ 价格，三者口径一致）。<br>
4. 昨日换手率低于 0.5% 的标的不计算换手倍数——基数过小会使倍数失真。<br>
5. 5 分钟量取自新浪 5 分钟 K 线（成交量单位由「股」折为「手」），
   昨量取自本地 H5 日线；两者交叉校验误差 &lt; 0.15%。
</div>
<div class="warn">
<b>解读提醒</b><br>
1. <b>单根 5 分钟放量不等于看涨</b>：它只说明「这一段换手很急」，
   方向需结合涨跌与资金流。<br>
2. 尾盘与开盘的 5 分钟天然放量，需与盘中时段横向比较。<br>
3. 资金流是「成交的拆分」：<b>净流入与上涨是同步关系，不是因果</b>。<br>
4. 次新股与低基数标的容易出现极端值，需人工核对。<br>
5. 未计交易成本，仅供参考，不构成投资建议。
</div>
</body></html>
"""


def write_html(path, rows, top, elapsed, status, total, valid, bar_label=''):
    body = ''
    for i, r in enumerate(top, 1):
        body += ('<tr><td class="num rule">%d</td><td class="mono">%s</td><td>%s</td>'
                 '<td>%s</td><td class="num">%.2f</td><td class="num %s">%s</td>'
                 '<td class="num">%.0f</td><td class="num rule">%.2f</td>'
                 '<td class="num">%.0f</td>'
                 '<td class="num">%.2f</td><td class="num">%.0f</td><td class="num">%.3f</td>'
                 '<td class="num %s">%+.0f</td>'
                 '<td class="num">%.2f</td></tr>'
                 % (i, r['code'], r['name'], r['board'],
                    r['price'] or 0, _cls(r['chg']), _fmt(r['chg']),
                    r['bar_vol'] or 0, r['bar_ratio'] or 0, r['prev_vol'] or 0,
                    r['turnover'] or 0, r['ratio'] or 0,
                    r['amount'] / 1e8, _cls(r['net']), r['net'] / 1e4,
                    r['vr'] if r.get('vr') is not None else 0))
    ratios = [r['bar_ratio'] for r in rows if r.get('bar_ratio') is not None]
    h = HTML_TPL
    h = h.replace('__TIME__', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    h = h.replace('__TOP__', str(len(top)))
    h = h.replace('__STATUS__', status)
    h = h.replace('__BAR__', bar_label or '-')
    h = h.replace('__NSAMPLE__', '{:,}'.format(total))
    h = h.replace('__NVALID__', '{:,}'.format(valid))
    h = h.replace('__EL__', '%.2f' % elapsed)
    h = h.replace('__AMT__', '%.0f' % (sum(r['amount'] for r in rows) / 1e8))
    net_sum = sum(r['net'] for r in rows) / 1e8
    h = h.replace('__C_NET__', _cls(net_sum))
    h = h.replace('__NET__', '%+.1f' % net_sum)
    h = h.replace('__MED__', '%.1f' % sorted(ratios)[len(ratios) // 2] if ratios else '-')
    h = h.replace('__N10__', '{:,}'.format(sum(1 for x in ratios if x >= 10)))
    h = h.replace('__N20__', '{:,}'.format(sum(1 for x in ratios if x >= 20)))
    h = h.replace('__NUP__', '{:,}'.format(
        sum(1 for r in rows if r['chg'] is not None and r['chg'] > 0)))
    h = h.replace('__ROWS__', body or
                  '<tr><td colspan="14" class="flat">无有效样本</td></tr>')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(h)
    print('HTML 看板已写入 %s' % path)


def main():
    ap = argparse.ArgumentParser(description='5 分钟量占昨量比 TOP N 定时输出')
    ap.add_argument('--interval', type=int, default=300, help='轮询间隔（秒）')
    ap.add_argument('--top', type=int, default=20, help='输出条数')
    ap.add_argument('--notify', action='store_true', help='弹 macOS 对话框+通知')
    ap.add_argument('--html', default='', help='HTML 看板输出')
    ap.add_argument('--csv', default='', help='CSV 输出（追加）')
    ap.add_argument('--csv-dir', default='', help='每轮单独落盘的目录（文件名带时间戳）')
    ap.add_argument('--html-dir', default='', help='每轮单独落盘的 HTML 目录（文件名带时间戳）')
    ap.add_argument('--min-amount', type=float, default=1e6, help='成交额下限（元）')
    ap.add_argument('--once', action='store_true', help='只跑一轮')
    ap.add_argument('--session-only', action='store_true',
                    help='只在交易时段取数（休市期间等待，开盘自动恢复）')
    ap.add_argument('--push-dir', default='',
                    help='推送名单落盘目录（按时间戳命名）')
    ap.add_argument('--dialog', action='store_true',
                    help='同时弹对话框（默认只发通知栏，避免每轮弹窗打扰）')
    ap.add_argument('--alert-db', default='/Users/whyszsy/hikyuu/monitor_snapshots/alerts.db',
                    help='告警落库路径（sqlite）')
    ap.add_argument('--board-db', default='/Users/whyszsy/hikyuu/monitor_snapshots/boards.db',
                    help='榜单时序落库路径（sqlite，每轮留档）')
    args = ap.parse_args()

    print('5 分钟量占昨量比 TOP%d 监控启动 | 间隔 %d 秒' % (args.top, args.interval))
    store = AlertStore(args.alert_db)
    print('告警落库：%s（%s）' % (args.alert_db, '可用' if store.conn else '不可用'))
    board_store = BoardStore(args.board_db) if args.board_db else None
    if board_store and board_store.conn:
        print('榜单时序落库：%s（可用）' % args.board_db)
    elif args.board_db:
        print('榜单时序落库：%s（不可用）' % args.board_db)
    meta = load_meta()
    print('A 股白名单 %d 只' % len(meta))
    prev_vol = load_prev_vol()
    print('昨日量额基准 %d 只' % len(prev_vol))
    baseline = load_intraday_baseline()
    print('分时量比基准 %d 只' % len(baseline))
    marketids = {c: m for c, (_, m) in meta.items()}

    idle_since = None   # 进入休市等待的时刻

    # 榜单去重：上榜名单没变化就不重复推送（实测一天推了 132 次）
    sig_path = os.path.join(args.csv_dir or '.', 'turnover_push_signatures.json')
    pushed_sigs = mr.load_push_signatures(sig_path)
    sig_date = datetime.now().strftime('%Y%m%d')

    try:
        while True:
            # 交易时段守卫：休市期间不取数（快照已冻结，倍数不会变）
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
                print('%s 取数失败' % datetime.now().strftime('%H:%M:%S'))
                if args.once:
                    break
                time.sleep(5)
                continue
            # 5 分钟 bar：全市场逐只并发取（64 并发约 8 秒）
            bars = fetch_5min_bars(list(snap.keys()), marketids)
            rows = build_rows(snap, meta, prev_vol, baseline, args.min_amount,
                              bars=bars)
            # 排名按主指标：5 分钟量占昨量比
            top = sorted([r for r in rows if r.get('bar_ratio') is not None],
                         key=lambda x: -x['bar_ratio'])[:args.top]
            el = time.time() - t0
            status = market_state()
            bar_label = top[0]['bar_label'] if top else ''

            print('\n[%s] %s | 5分钟bar %s | 有效 %d 只 | 耗时 %.2f 秒' % (
                datetime.now().strftime('%H:%M:%S'), status, bar_label or '-',
                sum(1 for r in rows if r.get('bar_ratio') is not None), el))
            print('%-4s %-8s %-11s %-6s %7s %8s %11s %9s %11s %8s %10s %8s' % (
                '#', '代码', '名称', '板块', '现价', '涨跌%', '5分钟量(手)',
                '占昨量%', '昨全天量(手)', '换手%', '换手倍数%', '成交额亿'))
            for i, r in enumerate(top, 1):
                print('%-4d %-8s %-11s %-6s %7.2f %8.2f %11.0f %9.2f %11.0f %8.2f %10.0f %8.2f' % (
                    i, r['code'], (r['name'] or '')[:10], r['board'],
                    r['price'] or 0, r['chg'] or 0, r['bar_vol'] or 0,
                    r['bar_ratio'] or 0, r['prev_vol'] or 0, r['turnover'] or 0,
                    r['ratio'] or 0, r['amount'] / 1e8))

            if args.csv and top:
                write_csv(args.csv, top)
            if args.csv_dir and top:
                # 每轮单独落盘一个文件，文件名带时间戳
                p = mr.timestamped_path(os.path.join(args.csv_dir, 'turnover_ratio_top.csv'))
                write_csv(p, top, append=False)
                print('本轮 CSV 已写入 %s' % p)
            # 时序落库：每轮都留档，供看板做迭代呈现与历史回看
            if args.board_db and top:
                bid = board_store.write('turnover', '5 分钟量榜', top)
                if bid:
                    print('本轮已入库：%s' % bid)
            if args.html:
                write_html(args.html, rows, top, el, status, len(rows),
                           sum(1 for r in rows if r.get('bar_ratio') is not None),
                           bar_label)
            if args.html_dir:
                p = mr.timestamped_path(os.path.join(args.html_dir, 'turnover_ratio_top.html'))
                write_html(p, rows, top, el, status, len(rows),
                           sum(1 for r in rows if r.get('bar_ratio') is not None),
                           bar_label)

            if args.notify and top:
                # 榜单去重：上榜名单与上一轮相同时不再重复推送
                today_str = datetime.now().strftime('%Y%m%d')
                if today_str != sig_date:
                    pushed_sigs = set()
                    sig_date = today_str
                sig = mr.push_signature([r['code'] for r in top])
                if sig in pushed_sigs:
                    print('  榜单与上次相同，跳过推送（%d 只）' % len(top))
                else:
                    pushed_sigs.add(sig)
                    mr.save_push_signatures(sig_path, pushed_sigs, today=sig_date)
                    head = top[0]
                    lines = ['5 分钟量占昨量比 TOP%d（%s · bar %s）' % (
                        args.top, datetime.now().strftime('%m-%d %H:%M'), bar_label), '']
                    for i, r in enumerate(top, 1):
                        lines.append('%2d. %s %s  占昨%5.1f%%  5分钟%8.0f手  昨%9.0f手  %+6.2f%%' % (
                            i, r['code'], (r['name'] or '')[:8], r['bar_ratio'] or 0,
                            r['bar_vol'] or 0, r['prev_vol'] or 0, r['chg'] or 0))
                    # 面板正文给完整名单（摘要只够一行，看不到榜单）
                    notify('5 分钟量占昨量 TOP%d' % args.top, '\n'.join(lines))
                    p = mr.write_push_log(args.push_dir, 'turnover_ratio_top_push',
                                          '5 分钟量占昨量 TOP%d' % args.top, lines)
                    if p:
                        print('  推送名单已写入 %s' % p)
                    if args.dialog:
                        show_dialog('5 分钟量占昨量 TOP%d' % args.top, '\n'.join(lines))
                    store.write('turnover_ratio', '5分钟量占昨量', top, list_type='top',
                                reason='占昨量%.1f%%' % (head['bar_ratio'] or 0))

            if args.once:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print('\n已停止')


if __name__ == '__main__':
    main()
