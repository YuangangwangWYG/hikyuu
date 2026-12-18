# -*- coding: utf-8 -*-
"""盘口/竞价快照采集入库。

<b>三个采集模式</b>（可同时跑）：
  · <b>depth</b>    盘中五档快照（默认 5 分钟一轮）
  · <b>auction</b>  集合竞价虚拟撮合明细（只在 09:15~09:30 之间跑）
  · <b>summary</b>  竞价摘要（撤单幅度 —— 开盘前 3 分钟即可得出）

<b>为什么要落库</b>：盘口/竞价是<b>稠密快照</b>，不能塞进 <code>alerts.db</code>
（那是稀疏事件库），故独立 <code>orderbook.db</code>。
落库后「竞价尾段撤单」这个信号才能<b>积累样本做回测</b>。

<b>幂等</b>：三张表都有唯一索引 + <code>INSERT OR REPLACE</code>，
同一时刻重复采集不会产生重复行。

用法：
    # 盘中五档（全市场，一轮约 3 秒）
    python3 collect_orderbook.py --mode depth --interval 300

    # 竞价明细（开盘前后跑，每 30 秒一轮）
    python3 collect_orderbook.py --mode auction --interval 30

    # 只跑一轮就退出（给定时任务用）
    python3 collect_orderbook.py --mode depth --once
"""
import argparse
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import monitor_realtime as mr  # noqa: E402
from orderbook_fetch import (calc_wei_ratio, fetch_auction,  # noqa: E402
                             fetch_depth)
from orderbook_store import OrderbookStore  # noqa: E402

DEFAULT_DB = '/Users/whyszsy/hikyuu/monitor_snapshots/orderbook.db'

# 竞价时段窗口（含集合竞价的起止）
AUCTION_FROM = (9, 15)
AUCTION_TO = (9, 30)


def in_auction_window(now=None):
    now = now or datetime.now()
    hm = now.hour * 60 + now.minute
    return (AUCTION_FROM[0] * 60 + AUCTION_FROM[1] <= hm <=
            AUCTION_TO[0] * 60 + AUCTION_TO[1])


def collect_depth(store, codes, limit=None):
    """采集一轮五档并落库。"""
    t0 = time.time()
    rows = calc_wei_ratio(fetch_depth(codes))
    if limit:
        rows = rows[:limit]
    n = store.write_depth(rows)
    print('[%s] depth 抓取 %d 只，落库 %d 行，耗时 %.1f 秒'
          % (datetime.now().strftime('%H:%M:%S'), len(rows), n, time.time() - t0))
    return n


def collect_auction(store, meta, codes, workers=8):
    """采集竞价明细并落库（含摘要）。

    <b>只取 09:15~09:25 的 type=4 记录</b>：09:25 之后的撮合记录类型是 1/2，
    不属于竞价段。

    <b>并发要克制</b>：东财 <code>push2</code> 对高频请求会直接断连
    （实测扫完 1500 只后整个 host 被限流，连单只请求都失败）。
    故默认并发只有 8，且<b>失败不重试过猛</b>。
    """
    t0 = time.time()
    results = []

    def work(c):
        rows, prev = fetch_auction(c)
        return c, rows, prev

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for code, rows, prev in ex.map(work, codes):
            if not rows:
                continue
            results.append((code, rows, prev))

    n_detail = 0
    summaries = []
    for code, rows, prev in results:
        name = meta.get(code, '')
        # 竞价段只有 type=4；fetch_auction 已过滤
        rows = [r for r in rows if r['time'] <= '09:25:59']
        if not rows:
            continue
        n_detail += store.write_auction(code, name, rows)
        summaries.append(build_summary(code, name, rows, prev))

    n_sum = store.write_auction_summary(summaries)
    print('[%s] auction 抓取 %d 只，明细 %d 行，摘要 %d 行，耗时 %.1f 秒'
          % (datetime.now().strftime('%H:%M:%S'), len(results), n_detail,
             n_sum, time.time() - t0))
    return n_detail + n_sum


def build_summary(code, name, rows, prev):
    """从竞价明细里抽取关键时点，生成摘要记录。"""
    def at(prefix):
        # 取该时刻的<b>最后</b>一条
        cand = [r for r in rows if r['time'] <= prefix]
        return cand[-1] if cand else None

    r15 = at('09:15:59')
    r20 = at('09:20:59')
    r25 = rows[-1]
    return dict(
        code=code, name=name, prev_close=prev,
        price_0915=r15['price'] if r15 else None,
        price_0920=r20['price'] if r20 else None,
        price_0925=r25['price'],
        vol_0915=r15['cum_vol'] if r15 else None,
        vol_0920=r20['cum_vol'] if r20 else None,
        vol_0925=r25['cum_vol'],
        tick_count=len(rows))


def fill_vol_ratio(store, trade_date):
    """用本地日线的昨日成交量补上「竞价量占昨量%」。

    <b>坑</b>：H5 的 <code>transCount</code> 单位<b>已经是手</b>，不要再乘 100。
    """
    try:
        import h5py
    except ImportError:
        return 0
    conn = store.conn
    if conn is None:
        return 0
    rows = conn.execute(
        'select code, vol_0925 from auction_summary where trade_date=? '
        'and vol_ratio is null', (trade_date,)).fetchall()
    if not rows:
        return 0
    upd = []
    for code, vol in rows:
        try:
            mkt = 'sh' if code.startswith(('60', '68')) else 'sz'
            with h5py.File('%s/%s_day.h5' % (mr.DATA, mkt), 'r') as f:
                a = f['data'][mkt.upper() + code][:]
                if not len(a):
                    continue
                prev_vol = float(a['transCount'][-1])
                upd.append((vol * 100.0 / prev_vol, code, trade_date))
        except Exception:
            continue
    if upd:
        conn.executemany(
            'update auction_summary set vol_ratio=? where code=? and trade_date=?',
            upd)
        conn.commit()
    return len(upd)


def main(argv=None):
    ap = argparse.ArgumentParser(description='盘口/竞价快照采集入库')
    ap.add_argument('--mode', default='depth',
                    choices=['depth', 'auction', 'both'], help='采集模式')
    ap.add_argument('--db', default=DEFAULT_DB)
    ap.add_argument('--interval', type=int, default=300, help='轮询间隔（秒）')
    ap.add_argument('--codes', default='', help='逗号分隔；留空=全市场')
    ap.add_argument('--limit', type=int, default=0, help='只处理前 N 只（调试用）')
    ap.add_argument('--once', action='store_true', help='只跑一轮就退出')
    ap.add_argument('--workers', type=int, default=8,
                    help='竞价抓取并发数（别调太高，东财会限流）')
    args = ap.parse_args(argv)

    store = OrderbookStore(args.db)
    if store.conn is None:
        print('无法打开数据库：%s' % args.db)
        return 1
    meta = mr.load_meta()
    if args.codes:
        codes = [c.strip() for c in args.codes.split(',') if c.strip()]
    else:
        codes = sorted(meta.keys())
    if args.limit:
        codes = codes[:args.limit]
    td = time.strftime('%Y%m%d')

    try:
        if args.once:
            if args.mode in ('depth', 'both'):
                collect_depth(store, codes, args.limit or None)
            if args.mode in ('auction', 'both'):
                collect_auction(store, meta, codes, args.workers)
                n = fill_vol_ratio(store, td)
                if n:
                    print('  补充占昨量比例 %d 行' % n)
            return 0

        # 常驻轮询
        while True:
            now = datetime.now()
            hm = now.hour * 60 + now.minute
            in_auc = (AUCTION_FROM[0] * 60 + AUCTION_FROM[1] <= hm <=
                      AUCTION_TO[0] * 60 + AUCTION_TO[1])
            if args.mode == 'both':
                if in_auc:
                    collect_auction(store, meta, codes, args.workers)
                    fill_vol_ratio(store, td)
                else:
                    collect_depth(store, codes, args.limit or None)
            elif args.mode == 'auction':
                if not in_auc:
                    print('[%s] 不在竞价时段（%02d:%02d-%02d:%02d），等待…'
                          % (now.strftime('%H:%M:%S'), AUCTION_FROM[0],
                             AUCTION_FROM[1], AUCTION_TO[0], AUCTION_TO[1]))
                    time.sleep(min(args.interval, 60))
                    continue
                collect_auction(store, meta, codes, args.workers)
                fill_vol_ratio(store, td)
            else:
                collect_depth(store, codes, args.limit or None)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print('\n已停止')
    finally:
        store.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
