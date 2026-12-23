# -*- coding: utf-8 -*-
"""定时输出「近 5 分钟涨幅 TOP N」股票名单（急拉榜）。

<b>主指标：近 5 分钟涨幅</b>
  = 当前价 ÷ 5 分钟前的价格 − 1

  回答「刚刚这 5 分钟谁在猛拉」，与「5 分钟量占昨量比」（turnover_ratio_top）
  是两个维度：那个看量，这个看价。

<b>数据源与口径</b>
  · <b>新浪全市场资金流快照</b>：一次请求覆盖全市场 6400+ 只，约 1.2 秒，
    含<b>当日累计</b>成交额与现价。快照的价格精度到分（0.01 元），
    对低价股而言 5 分钟涨幅会有可观的量化误差（实测 1 元股 ±1 分
    即 ±1%），故低涨幅段只作参考。
  · <b>1 分钟 bar 来自新浪 K 线接口</b>（scale=1）：取最近若干根 1 分钟 bar，
    用「5 分钟前那一根的收盘价」作分母。bar 的时间标签是<b>该分钟的
    结束时刻</b>（14:45 这一根是 14:44~14:45），标签 &gt; 当前分钟的
    那根仍在形成中，其收盘价会变，不能作分母，故须剔除。
  · 快照与 K 线是两套独立请求，价格会有细微差异（实测同一时刻
    相差在 ±0.1 元以内）。故分母取 K 线的 bar 收盘价、分子取快照现价，
    两者之间的差异已包含在涨幅里，属可接受的量化误差。

<b>为什么不用滚动缓冲区</b>
  滚动记录快照价可以精确覆盖「过去 300 秒」，但进程重启后缓冲区为空，
  且快照价格精度只到分，低价股误差大。新浪 1 分钟 bar 覆盖整个当日，
  进程随时重启都能立刻算出结果，故采用 K 线口径。

数据源
  新浪资金流快照     当日实时现价/成交额/换手率（一次请求覆盖全市场，约 1.2 秒）
  新浪 1 分钟 K 线   最近若干根 1 分钟 bar 的收盘价与成交额
                    （并发 128，全市场 5580 只约 4 秒）

用法：
    # 单轮
    python3 surge_5min_top.py --once

    # 每 30 秒一轮（交易时段内），带通知与快照
    python3 surge_5min_top.py --interval 30 --notify \
            --snapshot-dir /Users/whyszsy/hikyuu/monitor_snapshots/surge
"""
import argparse
import csv
import json
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import requests

import monitor_realtime as mr
from board_store import BoardStore

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}

SNAPSHOT_URL = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                'MoneyFlow.ssl_bkzj_ssggzj?page=1&num=7000&sort=opendate&asc=0&daima=')
# 新浪 1 分钟 K 线：symbol 需带市场前缀，scale=1
SINA_KLINE = ('https://quotes.sina.cn/cn/api/openapi.php/'
              'CN_MarketDataService.getKLineData?symbol=%s&scale=1&ma=no&datalen=%d')

BOARD_TYPES = (1, 8, 9)
# stock.db 的 marketid → 新浪市场前缀（1=沪 2=深 3=北）
MARKET_PREFIX = {1: 'sh', 2: 'sz', 3: 'bj'}

# 取最近多少根 1 分钟 bar（需覆盖回看窗口 + 一点余量）
KLINE_BARS = 8
# 1 分钟 bar 抓取的并发数（实测 128 并发全市场 5580 只约 4 秒）
FETCH_WORKERS = 128

# 默认回看窗口（分钟）
LOOKBACK_MIN = 5

FIELDS = ['时间', '代码', '名称', '板块', '现价', '基准时刻', '基准价', '5分钟涨幅%',
          '当日涨幅%', '5分钟成交额(亿)', '当日成交额(亿)', '5分钟量占当日%',
          '换手%', '全单净额(元)', '净额占成交额%', '量比(分时口径)']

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
        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            'select code, name, marketid from Stock where type in (%s)'
            % ','.join(str(t) for t in types)).fetchall()
        conn.close()
        return {c: (n, m) for c, n, m in rows if c and len(c) == 6}
    except Exception:
        return {}


def fetch_snapshot():
    """新浪全市场资金流快照（当日实时）。返回 dict[code] = dict。

    与 monitor_realtime 同一数据源，此处独立一份以免监控进程互相耦合。
    """
    try:
        r = requests.get(SNAPSHOT_URL, headers=H_SINA, timeout=30)
        if r.status_code != 200:
            return {}
        txt = r.text.strip()
        if not txt or txt == '[]':
            return {}
        out = {}
        for x in json.loads(txt):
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
                xlarge_net=f('r0_net'))
        return out
    except Exception:
        return {}


def fetch_minute_bars(codes, marketids, now=None, tries=2, datalen=KLINE_BARS):
    """取每只股票今日最近的若干根 1 分钟 bar。

    返回 {code: [(标签时刻, 收盘价, 成交额), ...]}，bar 按时间升序。

    bar 的时间标签是<b>该分钟的结束时刻</b>（实测：14:45 这一根在
    14:44~14:45 之间形成，其收盘价在形成中会变）。标签 &gt; 当前分钟的
    那根仍在形成中，不能作基准，故剔除。

    并发抓取：实测 128 并发下全市场 5580 只约 4 秒。
    """
    now = now or datetime.now()
    today = now.strftime('%Y-%m-%d')
    # 当前时刻所在分钟的结束标签：标签 ≤ 该值的 bar 才算已完成
    cutoff = now.strftime('%Y-%m-%d %H:%M:00')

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
                        bars.append((day + ' ' + hm, float(it['close']),
                                     float(it.get('amount') or 0)))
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


def pick_base_bar(bars, now=None, lookback=LOOKBACK_MIN):
    """挑出「lookback 分钟前」那一根 bar 的收盘价。

    bar 标签是该分钟的结束时刻，故「lookback 分钟前的价格」= 标签 ≤
    (当前时刻 − lookback 分钟) 的最后一根 bar 的收盘价。

    返回 (基准收盘价, 基准标签, 基准之后的累计成交额) 或 (None, None, None)。
    """
    now = now or datetime.now()
    target = now.replace(second=0, microsecond=0) - timedelta(minutes=lookback)
    cutoff = target.strftime('%Y-%m-%d %H:%M:%S')
    base_price = None
    base_label = ''
    base_idx = -1
    for i, (label, close, _amt) in enumerate(bars):
        if label <= cutoff:
            base_price = close
            base_label = label
            base_idx = i
        else:
            break
    if base_price is None or base_price <= 0:
        return None, None, None
    # 5 分钟成交额 = 基准时刻之后各 bar 的成交额之和。
    # 收盘后基准 bar 就是最后一根，其后没有 bar，差额为 0 ——
    # 此时改用「最后一根 bar 往前 5 分钟」的窗口，否则该列恒为 0。
    amt5 = sum(b[2] for b in bars[base_idx + 1:])
    if not amt5:
        amt5 = trailing_amount(bars, lookback)
    return base_price, base_label, amt5


def trailing_amount(bars, lookback=LOOKBACK_MIN):
    """最后一根 bar 往前 lookback 分钟窗口内的成交额合计。

    收盘后（最后一根 bar 就是基准 bar）用这个口径，
    否则「5 分钟成交额」在尾盘及盘后会恒为 0。
    """
    if not bars:
        return 0.0
    last_label = bars[-1][0]
    end = datetime.strptime(last_label, '%Y-%m-%d %H:%M:%S')
    start = end - timedelta(minutes=lookback)
    lo = start.strftime('%Y-%m-%d %H:%M:%S')
    hi = last_label
    return sum(b[2] for b in bars if lo < b[0] <= hi)


def build_rows(snap, meta, bars=None, baseline=None, min_amount=1e6,
               now=None, lookback=LOOKBACK_MIN):
    """组装「近 5 分钟涨幅」监控行。

    主指标  5分钟涨幅% = 现价 ÷ 基准价 × 100% − 100
    """
    now = now or datetime.now()
    idx, frac = mr.elapsed_bar()
    bars = bars or {}
    rows = []
    for code, x in snap.items():
        if code not in meta:
            continue
        amt = x['amount'] or 0
        if amt < min_amount:
            continue
        name, _mid = meta[code]
        price = x['price']
        bl = bars.get(code) or []
        base_price, base_label, amt5 = pick_base_bar(bl, now=now, lookback=lookback)
        chg5 = None
        if base_price and price and base_price > 0:
            chg5 = (price / base_price - 1) * 100.0
        vr = None
        bl_base = (baseline or {}).get(code)
        if bl_base and idx is not None and idx < len(bl_base):
            base = bl_base[idx - 1] if idx > 0 else 0.0
            base += (bl_base[idx] - base) * frac
            if base > 0:
                vr = amt / base
        rows.append(dict(
            code=code, name=name or x['name'], board=board_of(code),
            price=price, chg=x['chg'], amount=amt,
            base_price=base_price, base_label=base_label, chg5=chg5,
            turnover=x['turnover'], net=x['net'] or 0,
            # 新浪 netamount 的单位是「元」（与 amount 同量纲：
            # 2640909.42 / 443989900 = 0.005948 = ratioamount），
            # 故与其它榜单一致，直接以元落库。
            net_ratio=x['net_ratio'] or 0, xlarge_net=x['xlarge_net'] or 0,
            vr=vr, amt5=amt5))
    return rows


def rank_chg5(rows, top=20):
    """按 5 分钟涨幅排序取 TOP N。

    剔除无基准价（开盘不足回看窗口）的行。涨幅为负的也保留 ——
    用户要的是「涨幅 TOP20」的完整榜单。
    """
    valid = [r for r in rows if r['chg5'] is not None]
    valid.sort(key=lambda r: -r['chg5'])
    return valid[:top]


def write_csv(path, rows, top=20):
    """写榜单 CSV（只写 TOP N）。返回写入的条数。"""
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    tops = rank_chg5(rows, top)
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        for r in tops:
            amt_ratio = ''
            if r['amt5'] and r['amount']:
                amt_ratio = round(r['amt5'] / r['amount'] * 100.0, 2)
            w.writerow({
                '时间': now,
                '代码': r['code'],
                '名称': r['name'],
                '板块': r['board'],
                '现价': r['price'],
                '基准时刻': r['base_label'],
                '基准价': r['base_price'],
                '5分钟涨幅%': round(r['chg5'], 3),
                '当日涨幅%': round(r['chg'], 3) if r['chg'] is not None else '',
                '5分钟成交额(亿)': round(r['amt5'] / 1e8, 3),
                '当日成交额(亿)': round(r['amount'] / 1e8, 3),
                '5分钟量占当日%': amt_ratio,
                '换手%': round(r['turnover'], 3),
                # 新浪 netamount 单位是「元」，列名带单位以免与其他榜单混淆
                '全单净额(元)': round(r['net'], 1),
                '净额占成交额%': round(r['net_ratio'], 2),
                '量比(分时口径)': round(r['vr'], 3) if r['vr'] is not None else '',
            })
    return len(tops)


def notify(title, message):
    """macOS 通知（复用 monitor_realtime 的实现，优先走 hk_notify）。"""
    mr.notify(title, '急拉监控', message, group='急拉')


def main():
    ap = argparse.ArgumentParser(description='近 5 分钟涨幅 TOP 榜（急拉）')
    ap.add_argument('--interval', type=int, default=30, help='轮询间隔（秒）')
    ap.add_argument('--once', action='store_true', help='只跑一轮')
    ap.add_argument('--top', type=int, default=20, help='TOP N 条数')
    ap.add_argument('--lookback', type=int, default=LOOKBACK_MIN,
                    help='回看分钟数')
    ap.add_argument('--min-amount', type=float, default=1e6, help='当日成交额下限（元）')
    ap.add_argument('--csv', default='', help='CSV 输出')
    ap.add_argument('--snapshot-dir', default='', help='快照 CSV 目录（按时间戳命名）')
    ap.add_argument('--push-dir', default='', help='推送名单落盘目录（按时间戳命名）')
    ap.add_argument('--notify', action='store_true', help='有命中时发通知')
    ap.add_argument('--session-only', action='store_true', help='只在交易时段取数')
    ap.add_argument('--baseline-cache', default='/tmp/hk_intraday_baseline.json',
                    help='分时量比基准缓存（量比口径）')
    ap.add_argument('--board-db', default='/Users/whyszsy/hikyuu/monitor_snapshots/boards.db',
                    help='榜单时序落库路径（sqlite，每轮留档）')
    args = ap.parse_args()

    print('急拉监控启动 | 间隔 %d 秒 | 回看 %d 分钟' % (args.interval, args.lookback))
    meta = load_meta()
    print('A 股白名单 %d 只' % len(meta))
    marketids = {c: m for c, (_n, m) in meta.items()}
    baseline = mr.load_intraday_baseline(cache_path=args.baseline_cache)
    print('分时量比基准 %d 只' % len(baseline))
    board_store = BoardStore(args.board_db) if args.board_db else None
    if board_store and board_store.conn:
        print('榜单时序落库：%s（可用）' % args.board_db)
    elif args.board_db:
        print('榜单时序落库：%s（不可用）' % args.board_db)

    sig_path = (os.path.join(args.snapshot_dir, 'surge_push_signatures.json')
                if args.snapshot_dir else '')
    pushed_sigs = mr.load_push_signatures(sig_path)
    sig_date = datetime.now().strftime('%Y%m%d')

    while True:
        if args.session_only:
            state, wait = mr.session_status()
            if state not in ('am', 'pm'):
                print('%s 非交易时段（%s），等待…' % (
                    datetime.now().strftime('%H:%M:%S'), state))
                if args.once:
                    break
                time.sleep(min(args.interval, max(1.0, wait)) if wait else args.interval)
                continue

        t0 = time.time()
        snap = fetch_snapshot()
        if not snap:
            print('%s 本轮无数据（接口异常），2 秒后重试'
                  % datetime.now().strftime('%H:%M:%S'))
            if args.once:
                break
            time.sleep(2)
            continue

        # 只对白名单内的标的取 1 分钟 bar（快照里还有北交所与指数等）
        codes = [c for c in snap if c in meta]
        bars = fetch_minute_bars(codes, marketids)
        rows = build_rows(snap, meta, bars=bars, baseline=baseline,
                          min_amount=args.min_amount, lookback=args.lookback)
        tops = rank_chg5(rows, args.top)
        el = time.time() - t0

        print('\n%s %s | 有效 %d 只 | 耗时 %.1f 秒' % (
            datetime.now().strftime('%H:%M:%S'), mr.market_state(),
            sum(1 for r in rows if r['chg5'] is not None), el))
        for i, r in enumerate(tops[:15], 1):
            print('  %2d %-8s %-10s %-6s %6.2f→%6.2f  5分%+7.2f%%  当日%+6.2f%%  换手%5.2f%%  额%6.2f亿'
                  % (i, r['code'], (r['name'] or '')[:9], r['board'],
                     r['base_price'], r['price'], r['chg5'], r['chg'] or 0,
                     r['turnover'], r['amount'] / 1e8))

        if args.csv:
            write_csv(args.csv, rows, args.top)
            print('CSV 已写入 %s' % args.csv)

        # 时间戳快照：每轮落一份 CSV，供看板读取
        if args.snapshot_dir:
            p = mr.timestamped_path(os.path.join(args.snapshot_dir, 'surge_5min_top'), '.csv')
            write_csv(p, rows, args.top)
            print('快照已写入 %s' % p)

        # 时序落库：每轮都留档，供看板做迭代呈现与历史回看
        if args.board_db and tops:
            bid = board_store.write('surge', '急拉榜', tops)
            if bid:
                print('本轮已入库：%s' % bid)

        if args.notify and tops:
            today_str = datetime.now().strftime('%Y%m%d')
            if today_str != sig_date:
                pushed_sigs = set()
                sig_date = today_str
            sig = mr.push_signature([r['code'] for r in tops])
            if sig in pushed_sigs:
                print('  榜单与上次相同，跳过推送（%d 只）' % len(tops))
            else:
                pushed_sigs.add(sig)
                mr.save_push_signatures(sig_path, pushed_sigs, today=sig_date)
                lines = ['近 %d 分钟涨幅 TOP%d（%s）' % (
                    args.lookback, args.top, datetime.now().strftime('%m-%d %H:%M')), '']
                for i, r in enumerate(tops, 1):
                    lines.append('%2d. %s %-8s  %6.2f→%6.2f  %+6.2f%%  当日%+6.2f%%  额%5.2f亿'
                                 % (i, r['code'], (r['name'] or '')[:8], r['base_price'],
                                    r['price'], r['chg5'], r['chg'] or 0,
                                    r['amount'] / 1e8))
                # 面板正文给完整名单
                notify('急拉 TOP%d（近 %d 分钟涨幅）' % (args.top, args.lookback),
                       '\n'.join(lines))
                p = mr.write_push_log(args.push_dir, 'surge_5min_top_push',
                                      '急拉 TOP%d' % args.top, lines)
                if p:
                    print('  推送名单已写入 %s' % p)

        if args.once:
            break
        time.sleep(args.interval)


if __name__ == '__main__':
    main()
