# -*- coding: utf-8 -*-
"""全市场缠论背驰监控。

<b>与 Claw 版的差异</b>
  · 标的：4 个指数 → <b>全市场个股 + 指数</b>（默认只扫「今日有异动」的候选池）
  · 数据源：新浪 500 根 → <b>本地 H5</b>（日线全历史、5分钟自 2026-07-16）
  · 周期：5/15/30/60分钟+日线 → <b>5/15/30/60分钟 + 日线</b>
    （15/30/60 分钟由本地 5 分钟 bar 合成）
  · 新增：<b>中枢识别</b>、<b>个股过滤</b>（成交额/换手/涨幅）、
    <b>落库到本地 alerts 体系</b>

<b>扫描对象的选择</b>：全市场 5580 只 × 5 周期做缠论分析要约 1 分钟，
但绝大多数票没有任何结构意义。故默认只扫<b>「今日有异动」的候选池</b>
（量比/换手/涨幅/资金流任一命中），候选池来自 <code>alerts.db</code>；
也可传 <code>--all</code> 全扫。

用法：
    # 扫今日候选池（默认，0.7 秒）
    python3 chanlun_monitor.py scan

    # 全市场扫（5580 只 × 5 周期，约 63 秒）
    python3 chanlun_monitor.py scan --all

    # 常驻监控（每 5 分钟一轮）
    python3 chanlun_monitor.py serve --interval 300

    # 单只详情
    python3 chanlun_monitor.py watch 300050
"""
import argparse
import os
import sqlite3
import subprocess
import sys
import time
from collections import defaultdict
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from chanlun_core import (analyze, resample,  # noqa: E402
                          self_check)

BASE = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
ALERTS_DB = '/Users/whyszsy/hikyuu/monitor_snapshots/alerts.db'
DEFAULT_DB = '/Users/whyszsy/hikyuu/monitor_snapshots/chanlun.db'

PRICE_SCALE = 1000.0
DAY_DIV = 10000
MIN_DIV = 1000000
MIN_HM_DIV = 100

# 候选池的最低门槛（与量比榜口径一致）
MIN_AMOUNT = 1e8          # 成交额 ≥ 1 亿
MIN_TURNOVER = 3.0        # 换手率 ≥ 3%
MIN_CHG = 3.0             # 涨幅 ≥ 3%
MIN_VR = 2.0              # 量比 ≥ 2


# ──────────────────────────────────────────────
#  本地 H5 数据读取
# ──────────────────────────────────────────────

def load_bars(code, market, source='min5', count=500):
    """读本地 H5 的 bar，转成缠论用的 dict 列表。

    <b>坑</b>：H5 的 <code>datetime</code> 是整数
    （日线 12 位 <code>YYYYMMDDHHMM</code>，5 分钟 14 位 <code>YYYYMMDDHHMMSS</code>），
    且 5 分钟 bar 的时间戳是<b>结束时间</b>（09:35 那根 = 09:30~09:35）。
    """
    import h5py
    if source == 'day':
        path = '%s/%s_day.h5' % (BASE, market)
        div = DAY_DIV
        with h5py.File(path, 'r') as f:
            a = f['data'][market.upper() + code][:]
        n = len(a)
        out = []
        for i in range(max(0, n - count), n):
            dt = int(a['datetime'][i])
            out.append(dict(
                key=str(dt), date=str(dt // div),
                open=float(a['openPrice'][i]) / PRICE_SCALE,
                high=float(a['highPrice'][i]) / PRICE_SCALE,
                low=float(a['lowPrice'][i]) / PRICE_SCALE,
                close=float(a['closePrice'][i]) / PRICE_SCALE,
                vol=float(a['transCount'][i]),
                hm=0))
        return out

    path = '%s/%s_5min.h5' % (BASE, market)
    with h5py.File(path, 'r') as f:
        a = f['data'][market.upper() + code][:]
    n = len(a)
    out = []
    for i in range(max(0, n - count), n):
        t = int(a['datetime'][i])
        out.append(dict(
            key=str(t), date=str(t // MIN_DIV),
            open=float(a['openPrice'][i]) / PRICE_SCALE,
            high=float(a['highPrice'][i]) / PRICE_SCALE,
            low=float(a['lowPrice'][i]) / PRICE_SCALE,
            close=float(a['closePrice'][i]) / PRICE_SCALE,
            vol=float(a['transCount'][i]),
            hm=(t % MIN_DIV) // MIN_HM_DIV))
    return out


#  周期 → 合成步长（分钟）。day 用 H5 的日线文件，其余都由 5 分钟合成。
PERIOD_STEP = {'5m': 5, '15m': 15, '30m': 30, 'm30': 30, '60m': 60, 'm60': 60}

#  默认扫描周期：与 Claw 版一致（5 个周期），共振才有足够样本
DEFAULT_PERIODS = ('5m', '15m', 'm30', 'm60', 'day')


def load_bars_multi(code, market, period='5m', count=500):
    """按周期取 bar。

    非 5 分钟的周期都由 5 分钟 bar 合成，故要按比例多取源 bar：
    30 分钟一根 ≈ 6 根 5 分钟，60 分钟 ≈ 12 根。
    """
    if period == 'day':
        return load_bars(code, market, 'day', count=count)
    step = PERIOD_STEP.get(period, 5)
    if step == 5:
        return load_bars(code, market, 'min5', count=count)
    # 合成会「吃掉」不足一整桶的尾巴，故多取 20% 余量
    need = int(count * step / 5 * 1.2) + 20
    bars = load_bars(code, market, 'min5', count=need)
    bars = resample(bars, step)
    return bars[-count:] if len(bars) > count else bars


# ──────────────────────────────────────────────
#  候选池
# ──────────────────────────────────────────────

def market_of(code):
    if code.startswith(('60', '68')):
        return 'sh'
    if code.startswith(('4', '8', '92')):
        return 'bj'
    return 'sz'


def load_candidates(alerts_db=ALERTS_DB, trade_date=None, limit=800):
    """候选池：今日有异动的标的。

    取自 <code>alerts.db</code> 的当日记录，按「命中口径数 + 净额」排序。
    """
    td = trade_date or time.strftime('%Y%m%d')
    if not os.path.exists(alerts_db):
        return []
    conn = sqlite3.connect('file:%s?mode=ro' % alerts_db, uri=True)
    try:
        rows = conn.execute(
            'select code, name, max(chg) as chg, max(turnover) as turnover, '
            'max(amount) as amount, max(vr) as vr, max(net) as net, '
            'count(distinct source) as srcs '
            'from alert_event where trade_date=? group by code '
            'order by srcs desc, net desc limit ?', (td, limit)).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        code = r[0]
        if not code or len(code) != 6:
            continue
        out.append(dict(code=code, name=r[1], chg=r[2], turnover=r[3],
                        amount=r[4], vr=r[5], net=r[6], srcs=r[7]))
    return out


def filter_candidates(cands, min_amount=MIN_AMOUNT, min_turnover=MIN_TURNOVER,
                      min_chg=MIN_CHG, min_vr=MIN_VR):
    """按门槛过滤候选池（去掉明显不活跃的）。"""
    out = []
    for c in cands:
        if c['amount'] and c['amount'] < min_amount:
            continue
        if c['turnover'] and c['turnover'] < min_turnover:
            continue
        if c['chg'] is not None and c['chg'] < min_chg:
            continue
        if c['vr'] is not None and c['vr'] < min_vr and (c['srcs'] or 0) < 2:
            continue
        out.append(c)
    return out


def load_all_codes():
    """全市场代码表（本地 stock.db 白名单）。"""
    import monitor_realtime as mr
    return sorted(mr.load_meta().keys())


# ──────────────────────────────────────────────
#  扫描
# ──────────────────────────────────────────────

def scan(cands, periods=DEFAULT_PERIODS, min_bi_gap=4,
         min_bi_pct=0.5, min_bars=40):
    """对候选池做缠论扫描。

    返回 list of dict（每个「标的 × 周期」一行）。

    <b>性能</b>：同一只票的多个周期都源自同一份 5 分钟 bar，
    故<b>只读一次 H5</b>，再分别合成 —— 否则 5 个周期要开 5 次 H5 文件。
    """
    out = []
    for c in cands:
        code = c['code']
        mkt = market_of(code)
        min5 = None
        for period in periods:
            try:
                if period == 'day':
                    bars = load_bars(code, mkt, 'day')
                else:
                    if min5 is None:
                        min5 = load_bars(code, mkt, 'min5', count=4000)
                    step = PERIOD_STEP.get(period, 5)
                    bars = resample(min5, step) if step > 5 else min5
                    if len(bars) > 500:
                        bars = bars[-500:]
            except Exception:
                continue
            if len(bars) < min_bars:
                continue
            r = analyze(bars, min_bi_gap=min_bi_gap, min_bi_pct=min_bi_pct,
                        min_bars=min_bars)
            if not r:
                continue
            r.update(code=code, name=c.get('name') or '', market=mkt,
                     period=period, chg=c.get('chg'), turnover=c.get('turnover'),
                     amount=c.get('amount'), vr=c.get('vr'), net=c.get('net'),
                     srcs=c.get('srcs'))
            out.append(r)
    return out


def detect_resonance(rows, threshold=2):
    """多周期共振：同一标的在**日内周期簇**内 ≥threshold 个周期同向背驰。

    只认「已确认」的背驰（completed_divergence），
    <b>不认 pending_</b>（未完成笔，随时会消失）。

    <b>为什么按「日内簇」而不是「总周期数」判</b>：
    Claw 版跑 4 个指数、阈值 3，指数的信号密度远高于个股。
    换成 5500 只个股后，<b>全市场 3 周期同向背驰为 0 条</b> ——
    阈值 3 在个股上不可达，等于关掉了共振功能。
    而「5m + 30m 同向」在个股上有 60 条，是真正有意义的
    <b>短周期同步衰竭</b>。故按日内簇计数（5m/15m/m30/m60 算同一簇）。

    日线单独一簇（日线只有 1 个周期，故实际不参与计数），
    但会记录在结果里供人工判断。
    """
    by_code = defaultdict(list)
    for r in rows:
        by_code[r['code']].append(r)

    out = []
    for code, lst in by_code.items():
        for direction, tag in (('down', 'bottom_divergence'),
                               ('up', 'top_divergence')):
            hits = [r for r in lst
                    if r['completed_divergence'].startswith(tag)]
            if len(hits) < threshold:
                continue
            intraday = [r for r in hits if r['period'] != 'day']
            if len(intraday) < threshold:
                continue
            out.append(dict(
                code=code, name=lst[0]['name'], direction=direction,
                n_periods=len(hits),
                n_intraday=len(intraday),
                periods=[r['period'] for r in hits],
                ratios=[round(float(r['completed_divergence'].split('@')[1]), 2)
                        for r in hits],
                close=lst[0]['close'], chg=lst[0]['chg'],
                ts=datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
    out.sort(key=lambda x: (-x['n_intraday'], -(x['chg'] or 0)))
    return out


# ──────────────────────────────────────────────
#  存储
# ──────────────────────────────────────────────

SCHEMA = """
CREATE TABLE IF NOT EXISTS chanlun_scan (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    code TEXT NOT NULL,
    name TEXT,
    market TEXT,
    period TEXT NOT NULL,
    close REAL, bi_dir TEXT,
    bi_start_date TEXT, bi_start_price REAL,
    bi_end_date TEXT, bi_end_price REAL, bi_pct REAL,
    completed_divergence TEXT, dynamic_divergence TEXT,
    dyn_area_ratio REAL, macd_bar REAL,
    n_bi INTEGER, n_zs INTEGER,
    zs_zg REAL, zs_zd REAL,
    chg REAL, turnover REAL, amount REAL, vr REAL, net REAL, srcs INTEGER,
    UNIQUE (trade_date, code, period)
);
CREATE INDEX IF NOT EXISTS idx_cls_date ON chanlun_scan(trade_date);
CREATE INDEX IF NOT EXISTS idx_cls_code ON chanlun_scan(code, trade_date);
CREATE INDEX IF NOT EXISTS idx_cls_div ON chanlun_scan(trade_date, completed_divergence);

CREATE TABLE IF NOT EXISTS chanlun_resonance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    code TEXT NOT NULL,
    name TEXT,
    direction TEXT,
    n_periods INTEGER,
    n_intraday INTEGER,
    periods TEXT,
    ratios TEXT,
    close REAL, chg REAL,
    UNIQUE (trade_date, code, direction)
);
CREATE INDEX IF NOT EXISTS idx_clr_date ON chanlun_resonance(trade_date);
"""

COLUMNS = [
    'ts', 'trade_date', 'code', 'name', 'market', 'period', 'close', 'bi_dir',
    'bi_start_date', 'bi_start_price', 'bi_end_date', 'bi_end_price',
    'bi_pct', 'completed_divergence', 'dynamic_divergence', 'dyn_area_ratio',
    'macd_bar', 'n_bi', 'n_zs', 'zs_zg', 'zs_zd', 'chg', 'turnover', 'amount',
    'vr', 'net', 'srcs',
]


def ensure_db(db_path):
    d = os.path.dirname(db_path)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=20)
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA busy_timeout=20000')
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()
    return conn


def _migrate(conn):
    """补齐后加的列。

    <b>坑</b>：<code>CREATE TABLE IF NOT EXISTS</code> <b>不会</b>给已存在的表加列，
    所以改 SCHEMA 后旧库会报「no column named XXX」。这里做幂等补列。
    """
    for table, col, decl in (('chanlun_resonance', 'n_intraday', 'INTEGER'),):
        cols = {r[1] for r in conn.execute('PRAGMA table_info(%s)' % table)}
        if col not in cols:
            conn.execute('ALTER TABLE %s ADD COLUMN %s %s' % (table, col, decl))


def save_rows(conn, rows, trade_date=None):
    """写入扫描结果（幂等：同 (交易日, 代码, 周期) 覆盖）。"""
    if not rows:
        return 0
    td = trade_date or time.strftime('%Y%m%d')
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    payload = []
    for r in rows:
        zs = r.get('zs_last') or {}
        payload.append((
            now, td, r['code'], r.get('name'), r.get('market'), r['period'],
            r.get('close'), r.get('bi_dir'),
            r.get('bi_start_date'), r.get('bi_start_price'),
            r.get('bi_end_date'), r.get('bi_end_price'), r.get('bi_pct'),
            r.get('completed_divergence', '-'),
            r.get('dynamic_divergence', '-'), r.get('dyn_area_ratio'),
            r.get('macd_bar'), r.get('n_bi'), r.get('n_zs'),
            zs.get('zg'), zs.get('zd'),
            r.get('chg'), r.get('turnover'), r.get('amount'), r.get('vr'),
            r.get('net'), r.get('srcs')))
    conn.executemany(
        'INSERT OR REPLACE INTO chanlun_scan (%s) VALUES (%s)'
        % (','.join(COLUMNS), ','.join(['?'] * len(COLUMNS))), payload)
    conn.commit()
    return len(payload)


def save_resonance(conn, res_list, trade_date=None):
    if not res_list:
        return 0
    td = trade_date or time.strftime('%Y%m%d')
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    payload = [(now, td, r['code'], r.get('name'), r['direction'],
                r['n_periods'], r.get('n_intraday', 0),
                ','.join(r['periods']),
                ','.join(str(x) for x in r['ratios']),
                r.get('close'), r.get('chg')) for r in res_list]
    conn.executemany(
        'INSERT OR REPLACE INTO chanlun_resonance ('
        'ts, trade_date, code, name, direction, n_periods, n_intraday, '
        'periods, ratios, close, chg) VALUES (?,?,?,?,?,?,?,?,?,?,?)', payload)
    conn.commit()
    return len(payload)


def load_fired(path):
    """已推送记录（用于去重）。

    <b>坑</b>：只保留<b>最近 3 个交易日</b>的记录 ——
    旧记录留着没意义（键里已含日期），反而让文件无限膨胀。
    """
    import json
    import time as _t
    try:
        with open(path, encoding='utf-8') as f:
            fired = json.load(f)
    except Exception:
        return {}
    if not isinstance(fired, dict):
        return {}
    cutoff = _t.strftime('%Y%m%d', _t.localtime(_t.time() - 3 * 86400))
    return {k: v for k, v in fired.items()
            if not k.startswith('res|') and not k.startswith('div|')
            or _key_date(k) >= cutoff}


def _key_date(key):
    """从去重键里取出交易日（键的格式是 `res|20261218|code|dir`）。"""
    parts = key.split('|')
    return parts[1] if len(parts) > 1 and len(parts[1]) == 8 else '0'


def save_fired(path, fired):
    import json
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(fired, f, ensure_ascii=False)
    except Exception:
        pass


def notify(title, subtitle, message):
    """macOS 通知栏。"""
    try:
        script = ('display notification "%s" with title "%s" subtitle "%s"'
                  % (message.replace('"', "'").replace('\n', ' '),
                     title.replace('"', "'"), subtitle.replace('"', "'")))
        subprocess.run(['osascript', '-e', script], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=10)
    except Exception:
        pass


# ──────────────────────────────────────────────
#  主流程
# ──────────────────────────────────────────────

def fmt_signal(r):
    return ('%s %s %s 收%8.2f %+6.2f%%  笔=%s %s→%s  %s'
            % (r['code'], (r.get('name') or '')[:6], r['period'],
               r.get('close') or 0, r.get('chg') or 0,
               r.get('bi_dir'), r.get('bi_start_date'), r.get('bi_end_date'),
               r.get('completed_divergence')))


def div_ratio(div_str):
    """从 'top_divergence@0.42' 解析力度比；无法解析返回 None。"""
    if not div_str or '@' not in div_str:
        return None
    try:
        return float(div_str.split('@')[1])
    except ValueError:
        return None


def run_once(args):
    ok, fails = self_check()
    if not ok:
        print('核心算法自检失败：%s' % fails)
        return 1

    if args.all:
        meta = load_all_codes()
        cands = [dict(code=c, name='', chg=None, turnover=None, amount=None,
                      vr=None, net=None, srcs=0) for c in meta]
        print('全市场扫描 %d 只（较慢，约 2 分钟）' % len(cands))
    else:
        cands = load_candidates(args.alerts_db, limit=args.candidate_limit)
        total = len(cands)
        cands = filter_candidates(cands)
        print('候选池 %d 只 → 过滤后 %d 只' % (total, len(cands)))

    if not cands:
        print('无候选标的')
        return 0

    t0 = time.time()
    rows = scan(cands, periods=args.periods.split(','),
                min_bi_gap=args.min_bi_gap, min_bi_pct=args.min_bi_pct)
    el = time.time() - t0

    conn = ensure_db(args.db)
    n = save_rows(conn, rows)
    res = detect_resonance(rows, args.res_threshold)
    n_res = save_resonance(conn, res)
    conn.close()

    print('扫描 %d 行，落库 %d 行，共振 %d 条，耗时 %.1f 秒'
          % (len(rows), n, n_res, el))

    div = [r for r in rows if r['completed_divergence'] != '-']
    pend = [r for r in rows if r['dynamic_divergence'] != '-']
    if div:
        print()
        print('=== 已确认背驰 %d 条 ===' % len(div))
        for r in sorted(div, key=lambda x: x['code']):
            print('  ' + fmt_signal(r))
    if pend:
        print()
        print('=== 待确认（动态背驰）%d 条 ===' % len(pend))
        for r in sorted(pend, key=lambda x: x['code'])[:20]:
            print('  %s %-8s %s 收%8.2f %+6.2f%%  笔=%s  %s@%s'
                  % (r['code'], (r.get('name') or '')[:6], r['period'],
                     r.get('close') or 0, r.get('chg') or 0, r.get('bi_dir'),
                     r.get('dynamic_divergence'), r.get('dyn_area_ratio')))
    if res:
        print()
        print('=== 多周期共振 %d 条 ===' % len(res))
        for r in res:
            print('  %s %-8s %s 共振%d周期(日内%d) %s 比值%s 收%.2f %+.2f%%'
                  % (r['code'], (r.get('name') or '')[:6], r['direction'],
                     r['n_periods'], r.get('n_intraday', 0),
                     ','.join(r['periods']), r['ratios'],
                     r['close'] or 0, r['chg'] or 0))
    return 0


def cmd_serve(args):
    """常驻轮询。

    <b>推送策略</b>：<b>不推全量背驰</b> —— 全市场一天有 1700+ 条背驰，
    全推就是噪音。只推两种：
      · <b>多周期共振</b>（≥res_threshold 个周期同向）—— 这才是重点信号
      · <b>候选池里的个股</b>（今日有异动的票）出现背驰 —— 有上下文
    其余的落库即可，供事后回测。
    """
    fired = load_fired(args.fired_state)
    while True:
        try:
            run_once(args)
            conn = ensure_db(args.db)
            td = time.strftime('%Y%m%d')
            # 只看候选池（今日有异动的票）
            cand = {c['code'] for c in
                    filter_candidates(load_candidates(args.alerts_db))}
            rows = conn.execute(
                'select code,name,period,close,chg,bi_dir,'
                'completed_divergence,dyn_area_ratio from chanlun_scan '
                'where trade_date=? and completed_divergence != \'-\''
                ' and code in (%s)' % ','.join(['?'] * len(cand)),
                (td, *sorted(cand))).fetchall() if cand else []
            res = conn.execute(
                'select code,name,direction,n_periods,n_intraday,periods,'
                'ratios,close,chg from chanlun_resonance where trade_date=?',
                (td,)).fetchall()
            conn.close()

            fresh = []
            for r in res:
                # <b>去重键含交易日</b> —— 否则同一只票明天出现同样的共振，
                # 就因为「已经推过」而永远不再推了。
                key = 'res|%s|%s|%s' % (td, r[0], r[2])
                if key not in fired:
                    fired[key] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                    fresh.append(('res',) + tuple(r))
            for r in rows:
                # <b>去重键不含力度比</b> —— 力度比每轮都会随新 bar 微变，
                # 放进键里会导致同一只票每 5 分钟重推一次（噪音）。
                key = 'div|%s|%s|%s|%s' % (td, r[0], r[2], r[6].split('@')[0])
                if key not in fired:
                    fired[key] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                    fresh.append(('div',) + tuple(r))

            if fresh:
                # 每轮最多推 max_push 条，且<b>共振优先</b>
                res_first = [x for x in fresh if x[0] == 'res']
                div_rest = [x for x in fresh if x[0] == 'div']
                # 背驰里只保留力度比 <0.8 的（衰减明显的才有价值）
                # <b>力度比取「已确认背驰」自身的 @值</b>，不是 pending 的 dyn_area_ratio
                div_rest = [x for x in div_rest
                            if (div_ratio(x[7]) is not None
                                and div_ratio(x[7]) < 0.8)]
                picked = (res_first + div_rest)[:args.max_push]
                save_fired(args.fired_state, fired)
                lines = []
                for r in picked:
                    if r[0] == 'div':
                        lines.append('%s %s %s %+.2f%% %s'
                                     % (r[1], r[2] or '', r[3], r[5] or 0, r[7]))
                    else:
                        # res 元组：(tag, code, name, direction, n_periods,
                        #           n_intraday, periods, ratios, close, chg)
                        lines.append('%s %s 共振%s周期 %s'
                                     % (r[1], r[2] or '', r[4], r[6]))
                notify('缠论背驰 %d 条' % len(picked),
                       datetime.now().strftime('%H:%M:%S'),
                       ' ｜ '.join(lines)[:400])
                print('[%s] 新信号 %d 条（共振 %d / 背驰 %d），推送 %d 条'
                      % (datetime.now().strftime('%H:%M:%S'), len(fresh),
                         len(res_first), len(div_rest), len(picked)))
        except Exception as e:
            print('[%s] 轮询异常：%s'
                  % (datetime.now().strftime('%H:%M:%S'), e))
        time.sleep(args.interval)


def cmd_watch(args):
    """单只详情：打印各周期的分型/笔/背驰结构。"""
    mkt = market_of(args.code)
    for period in args.periods.split(','):
        bars = load_bars_multi(args.code, mkt, period)
        print('=== %s %s（%d 根 bar）===' % (args.code, period, len(bars)))
        r = analyze(bars, min_bi_gap=args.min_bi_gap,
                    min_bi_pct=args.min_bi_pct)
        if not r:
            print('  数据不足或结构不足')
            continue
        print('  最新收盘 %.3f（%s）  笔数 %d  中枢数 %d'
              % (r['close'], r['last_date'], r['n_bi'], r['n_zs']))
        print('  当前笔：%s  %s(%.3f) → %s(%.3f)  %+.2f%%'
              % (r['bi_dir'], r['bi_start_date'], r['bi_start_price'],
                 r['bi_end_date'], r['bi_end_price'], r['bi_pct']))
        print('  已确认背驰：%s   动态背驰：%s  力度比 %s'
              % (r['completed_divergence'], r['dynamic_divergence'],
                 r['dyn_area_ratio']))
        if r['zs_last']:
            z = r['zs_last']
            print('  最近中枢：%s ~ %s  下沿 %.3f 上沿 %.3f'
                  % (z['start'], z['end'], z['zd'], z['zg']))
    return 0


def main():
    ap = argparse.ArgumentParser(description='全市场缠论背驰监控')
    ap.add_argument('cmd', choices=['scan', 'serve', 'watch'])
    ap.add_argument('code_pos', nargs='?', default='',
                    help='watch 模式的目标代码（位置参数）')
    ap.add_argument('--code', default='', help='watch 模式的目标代码')
    ap.add_argument('--db', default=DEFAULT_DB)
    ap.add_argument('--alerts-db', default=ALERTS_DB)
    ap.add_argument('--periods', default='5m,15m,m30,m60,day')
    ap.add_argument('--all', action='store_true', help='扫全市场（慢）')
    ap.add_argument('--candidate-limit', type=int, default=800)
    ap.add_argument('--min-bi-gap', type=int, default=4)
    ap.add_argument('--min-bi-pct', type=float, default=0.5)
    ap.add_argument('--res-threshold', type=int, default=2,
                    help='日内周期簇内同向背驰的最小周期数')
    ap.add_argument('--max-push', type=int, default=8, help='每轮最多推送条数')
    ap.add_argument('--interval', type=int, default=300)
    ap.add_argument('--fired-state', default='/tmp/hk_chanlun_fired.json')
    args = ap.parse_args()
    if args.code_pos:
        args.code = args.code_pos

    if args.cmd == 'scan':
        return run_once(args)
    if args.cmd == 'serve':
        return cmd_serve(args)
    if args.cmd == 'watch':
        if not args.code:
            print('watch 模式需要 --code')
            return 1
        return cmd_watch(args)
    return 1


if __name__ == '__main__':
    sys.exit(main())
