# -*- coding: utf-8 -*-
"""涨停炸板监控：当日「触及涨停但收盘没封住」的股票清单。

<b>为什么要单独盯炸板</b>
  涨停封住是强势的确认，而<b>炸板是「曾经强势、最后没守住」</b>：
  盘中买方力量曾经把价格推到涨停，却在大盘或自身抛压下被打回。
  这类票的次日表现通常弱于封板票，但强于根本没碰过涨停的票，
  是「资金曾经认可、但没能坚持」的一类信号。

<b>判定口径</b>
  · prev_close  = 前一交易日收盘价
  · limit_price = prev_close × (1 + limit_pct / 100)
  · touched（触及涨停）= 当日最高价 ≥ limit_price × 0.999
  · sealed （封住涨停）= 当日收盘价 ≥ limit_price × 0.999
  · <b>炸板 = touched 且 NOT sealed</b>

  0.999 的容差是因为交易所的涨停价按四舍五入取到分，
  用理论价直接比较会把「正好涨停」误判成差一点。

<b>涨跌停比例</b>（不同板块与股票类型不同）
  · 名称含 ST → 5%
  · 创业板（30/301）→ 20%，但 2020-08-24 之前是 10%
  · 科创板（688）→ 20%
  · 北交所（92/43/83/87）→ 30%
  · 其余主板 → 10%

<b>数据源</b>
  本地日线 H5（sh_day.h5 / sz_day.h5），一次读完即覆盖全市场，
  比逐只请求行情接口快得多，也没有限流问题。

<b>输出</b>
  结果同时进两处：
  · 时序库（board_store 的 kind='zb'）—— 看板据此做迭代呈现与回看
  · 带时间戳的 CSV 快照 —— 留档，可离线查看

用法：
    python3 zb_limitup_monitor.py
    python3 zb_limitup_monitor.py --date 20261223
    python3 zb_limitup_monitor.py --top 30 --snapshot-dir /tmp/zb
"""
import argparse
import csv
import os
import sqlite3
import sys
import time
from datetime import datetime

import h5py

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from board_store import BoardStore  # noqa: E402

BASE = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
STOCK_DB = os.path.join(BASE, 'stock.db')
PRICE_SCALE = 1000.0
DAY_DIV = 10000

DEFAULT_BOARD_DB = '/Users/whyszsy/hikyuu/monitor_snapshots/boards.db'
DEFAULT_SNAPSHOT_DIR = '/Users/whyszsy/hikyuu/monitor_snapshots/zb'

# 创业板改成 20% 涨跌停的日期（此前也是 10%）
CHINEXT_20PCT_DATE = 20200824

# 涨跌停比例的判定顺序：先按板块，最后才是主板
# 用元组存（前缀列表, 比例），按顺序第一个匹配���生效
BOARD_TYPES = [
    (('300', '301', '302'), '创业板'),
    (('688',), '科创板'),
    (('92', '43', '83', '87'), '北交所'),
]

CSV_FIELDS = ['时间', '代码', '名称', '板块', '涨停价', '收盘价', '距涨停%',
              '最高价', '最低价', '涨跌幅%', '成交额(亿)', '换手%', '昨收']


def limit_pct(code, name, dt):
    """该股当日的涨跌停比例（%）。

    ST 股是 5%，创业板 2020-08-24 之前是 10%，北交所是 30%。
    """
    if name and 'ST' in name.upper():
        return 5.0
    if code.startswith(('300', '301', '302')):
        return 20.0 if dt >= CHINEXT_20PCT_DATE else 10.0
    if code.startswith('688'):
        return 20.0
    if code.startswith(('92', '43', '83', '87')):
        return 30.0
    return 10.0


def board_of(code):
    """板块名。"""
    for prefixes, label in BOARD_TYPES:
        if code.startswith(prefixes):
            return label
    return '主板'


def load_stock_meta(db_path=STOCK_DB):
    """读 stock.db，取股票名称。

    返回 {code: name}。
    """
    out = {}
    try:
        conn = sqlite3.connect('file:%s?mode=ro' % db_path, uri=True)
        for row in conn.execute('select code, name from Stock'):
            out[str(row[0])] = row[1] or ''
        conn.close()
    except Exception as e:
        print('[warn] 读取 stock.db 失败：%s' % e)
    return out


def load_turnover():
    """从新浪快照取当日换手率。

    <b>为什么用新浪而不是本地库</b>：本地 stock.db 只有 8 列
    （code / name / type / marketid 等），没有流通市值，
    换手率算不出来。新浪快照直接给 turnover（万分比），
    一次请求覆盖全市场，是现成监控的同一数据源。

    返回 {code: turnover_pct}，取不到就是空 dict。
    """
    import requests
    url = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
           'MoneyFlow.ssl_bkzj_ssggzj?page=1&num=7000&sort=opendate&asc=0&daima=')
    headers = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
    out = {}
    try:
        r = requests.get(url, headers=headers, timeout=30)
        if r.status_code != 200:
            return out
        data = r.json()
    except Exception:
        return out
    for x in data:
        sym = x.get('symbol') or ''
        code = sym[-6:] if len(sym) >= 6 else sym
        if not code:
            continue
        try:
            # turnover 是万分比，转成百分数
            out[code] = float(x.get('turnover', 0)) * 0.01
        except (TypeError, ValueError):
            continue
    return out


def read_daily(market, date=None):
    """读一个市场的日线，只保留最后一根 bar。

    返回 {code: dict(...)}，各字段含义见 build_row。

    date 为 None 时取最后一根；给了日期则取该日的那根
    （找不到就是空）。
    """
    path = os.path.join(BASE, '%s_day.h5' % market)
    out = {}
    if not os.path.exists(path):
        return out
    with h5py.File(path, 'r') as f:
        for key in f['data'].keys():
            a = f['data'][key][:]
            n = len(a)
            if n < 2:
                continue
            i = n - 1
            dt = int(a['datetime'][i]) // DAY_DIV
            if date is not None and dt != date:
                continue
            code = key[2:]
            out[code] = dict(
                dt=dt,
                open=float(a['openPrice'][i]) / PRICE_SCALE,
                high=float(a['highPrice'][i]) / PRICE_SCALE,
                low=float(a['lowPrice'][i]) / PRICE_SCALE,
                close=float(a['closePrice'][i]) / PRICE_SCALE,
                prev_close=float(a['closePrice'][i - 1]) / PRICE_SCALE,
                # 成交量单位是「手」，成交额 = 收盘价 × 手数 × 100
                vol=float(a['transCount'][i]),
            )
    return out


def build_row(code, bar, meta, turnovers=None):
    """把一根 bar 组装成一行输出。

    返回 None 表示该股不是炸板。
    """
    name = meta.get(code, '')
    dt = bar['dt']
    lp = limit_pct(code, name, dt)
    prev_close = bar['prev_close']
    if prev_close <= 0:
        return None

    limit_price = prev_close * (1 + lp / 100.0)
    high = bar['high']
    close = bar['close']
    # 容差 0.999：涨停价按分取整，直接比理论价会误判「正好涨停」
    touched = high >= limit_price * 0.999
    sealed = close >= limit_price * 0.999
    if not touched or sealed:
        return None

    amount = close * bar['vol'] * 100
    turnover = (turnovers or {}).get(code)
    return dict(
        code=code,
        name=name,
        board=board_of(code),
        dt=dt,
        price=close,
        chg=(close / prev_close - 1) * 100,
        limit_pct=lp,
        limit_price=limit_price,
        high=high,
        low=bar['low'],
        open=bar['open'],
        prev_close=prev_close,
        amount=amount,
        turnover=turnover,
        # 距涨停还差多少（负数），越接近 0 说明封单越坚决
        broke_pct=(close / limit_price - 1) * 100,
    )


def scan(markets=('sh', 'sz'), date=None):
    """扫描全市场，返回 (炸板清单, 封板数, 统计总数)。"""
    meta = load_stock_meta()
    turnovers = load_turnover()
    broken = []
    sealed_cnt = 0
    total = 0
    for market in markets:
        for code, bar in read_daily(market, date).items():
            name = meta.get(code, '')
            lp = limit_pct(code, name, bar['dt'])
            if bar['prev_close'] <= 0:
                continue
            total += 1
            limit_price = bar['prev_close'] * (1 + lp / 100.0)
            if bar['close'] >= limit_price * 0.999:
                sealed_cnt += 1
            row = build_row(code, bar, meta, turnovers)
            if row is not None:
                broken.append(row)
    return broken, sealed_cnt, total


def sort_rows(rows):
    """排序：距涨停越近越强（broke_pct 越接近 0），其次成交额大的在前。"""
    return sorted(rows, key=lambda r: (r['broke_pct'], -r['amount']))


def write_csv(path, rows, ts=None):
    """写带时间戳的 CSV 快照。"""
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    now = ts or datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({
                '时间': now,
                '代码': r['code'],
                '名称': r['name'],
                '板块': r['board'],
                '涨停价': round(r['limit_price'], 3),
                '收盘价': round(r['price'], 3),
                '距涨停%': round(r['broke_pct'], 2),
                '最高价': round(r['high'], 3),
                '最低价': round(r['low'], 3),
                '涨跌幅%': round(r['chg'], 2),
                '成交额(亿)': round(r['amount'] / 1e8, 3),
                '换手%': round(r['turnover'], 2) if r['turnover'] is not None else '',
                '昨收': round(r['prev_close'], 3),
            })
    return path


def print_table(rows):
    """打印终端表格。"""
    print('%-4s%-8s%-10s%-8s%9s%9s%9s%10s%8s' % (
        '#', '代码', '名称', '板块', '涨停价', '收盘价', '距涨停%',
        '成交额(亿)', '换手%'))
    for i, r in enumerate(rows, 1):
        print('%-4d%-8s%-10s%-8s%9.2f%9.2f%9.2f%10.2f%8s' % (
            i, r['code'], (r['name'] or '')[:8], r['board'],
            r['limit_price'], r['price'], r['broke_pct'],
            r['amount'] / 1e8,
            ('%.2f' % r['turnover']) if r['turnover'] is not None else '-'))


def run_once(args, markets, date):
    """跑一轮：扫描、打印、落库、写快照。

    返回 True 表示成功落库。
    """
    t0 = datetime.now()
    rows, sealed_cnt, total = scan(markets, date)
    rows = sort_rows(rows)
    if args.top > 0:
        rows = rows[:args.top]
    el = (datetime.now() - t0).total_seconds()

    day = date if date else (rows[0]['dt'] if rows else None)
    print('涨停炸板  %s  |  炸板 %d 只 / 封板 %d 只 / 共 %d 只  |  耗时 %.1f 秒'
          % (day or '无数据', len(rows), sealed_cnt, total, el))

    if not rows:
        print('（当日无炸板股票）')
        return False

    print()
    print_table(rows)

    if total:
        print()
        print('  炸板率: %.1f%%（%d / %d）'
              % (len(rows) / (len(rows) + sealed_cnt) * 100
                 if (len(rows) + sealed_cnt) else 0.0,
                 len(rows), len(rows) + sealed_cnt))

    # 落时序库：看板据此做迭代呈现与回看
    store = BoardStore(args.board_db)
    if store.conn is not None:
        bid = store.write('zb', '涨停炸板', rows)
        if bid:
            print('本轮已入库：%s（%d 行）' % (bid, len(rows)))
    store.close()

    # 写带时间戳的 CSV 快照
    if not args.no_snapshot:
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        p = os.path.join(args.snapshot_dir, 'zb_limitup_broken_%s.csv' % stamp)
        write_csv(p, rows)
        print('CSV 快照已写入 %s' % p)
    return True


def latest_data_date(markets):
    """本地日线里最新的交易日。

    盘中 H5 还是昨天的数据（收盘后才更新），
    故常驻模式要靠它判断「今天的数据到了没有」。
    """
    best = None
    for market in markets:
        path = os.path.join(BASE, '%s_day.h5' % market)
        if not os.path.exists(path):
            continue
        try:
            with h5py.File(path, 'r') as f:
                for key in f['data'].keys():
                    a = f['data'][key]
                    dt = int(a['datetime'][-1]) // DAY_DIV
                    if best is None or dt > best:
                        best = dt
                    break   # 每只票的最后日期都一样，看一只就够
        except Exception:
            continue
    return best


def main():
    ap = argparse.ArgumentParser(description='涨停炸板监控')
    ap.add_argument('--date', default='', help='交易日 YYYYMMDD（默认最后一根 bar）')
    ap.add_argument('--markets', default='sh,sz', help='市场，逗号分隔')
    ap.add_argument('--top', type=int, default=50, help='只保留前 N 只')
    ap.add_argument('--board-db', default=DEFAULT_BOARD_DB, help='时序库路径')
    ap.add_argument('--snapshot-dir', default=DEFAULT_SNAPSHOT_DIR,
                    help='CSV 快照目录')
    ap.add_argument('--no-snapshot', action='store_true', help='不写 CSV 快照')
    ap.add_argument('--interval', type=int, default=0,
                    help='轮询间隔（秒）；0 = 只跑一轮')
    args = ap.parse_args()

    date = int(args.date) if args.date else None
    markets = [m.strip() for m in args.markets.split(',') if m.strip()]

    if args.interval <= 0:
        run_once(args, markets, date)
        return 0

    # 常驻模式：数据没更新到当天就一直等，不落库
    # （盘中 H5 是昨天的数据，落了库只会给出陈旧的炸板清单）
    print('涨停炸板监控启动 | 间隔 %d 秒' % args.interval)
    last_date = None
    while True:
        try:
            today = datetime.now().strftime('%Y%m%d')
            data_date = latest_data_date(markets)
            if date is None and data_date is not None and int(data_date) < int(today):
                print('[%s] 本地日线最新为 %s，今日数据未更新，等待…'
                      % (datetime.now().strftime('%H:%M:%S'), data_date))
            else:
                if data_date != last_date:
                    print('\n[%s] 数据日期 %s，开始扫描'
                          % (datetime.now().strftime('%H:%M:%S'), data_date))
                    run_once(args, markets, date)
                    last_date = data_date
                else:
                    print('[%s] 数据日期未变（%s），跳过'
                          % (datetime.now().strftime('%H:%M:%S'), data_date))
        except Exception as e:
            print('[%s] 轮询异常：%s'
                  % (datetime.now().strftime('%H:%M:%S'), e))
        time.sleep(args.interval)


if __name__ == '__main__':
    sys.exit(main())
