# -*- coding: utf-8 -*-
"""盘口/竞价的本地数据库存储。

<b>为什么要单独一个库</b>：<code>alerts.db</code> 存的是<b>稀疏事件</b>
（只记触发了提醒的标的，7 天 5.2 万行）；而盘口/竞价是<b>稠密快照</b>
（每只票每分钟一条，全市场一天就是百万级），两者混在一起会把告警库撑爆，
查询也会变慢。故独立成 <code>orderbook.db</code>。

<b>三张表</b>
  1. <code>depth_snapshot</code>  五档盘口快照（买一~买五 / 卖一~卖五）
  2. <code>auction_detail</code>  集合竞价的虚拟撮合明细（每 9 秒一条）
  3. <code>auction_summary</code> 竞价摘要（每只票每日一行，含<b>撤单幅度</b>）

<b>表 3 是核心</b>：它是「隔夜挂单撤单」信号的最小可回测单元 ——
<b>09:20（不可撤单起点）→ 09:25（撮合）之间的虚拟价变化</b>，
可以在开盘前 3 分钟就得到，不需要任何盘中数据。

<b>幂等</b>：三张表都用唯一索引 + <code>INSERT OR REPLACE</code>，
重复执行不会产生重复行。

用法：
    from orderbook_store import OrderbookStore
    st = OrderbookStore('/path/to/orderbook.db')
    st.write_depth(rows)
    st.write_auction(code, name, rows)
"""
import argparse
import os
import sqlite3
import time

DEFAULT_DB = '/Users/whyszsy/hikyuu/monitor_snapshots/orderbook.db'

# 各表的列清单 —— INSERT 语句的占位符按列数生成，
# <b>不要手写 ? 的个数</b>（手写极易与列数错位，且 sqlite 只会报
# "N values for M columns" 这种难定位的错）。
DEPTH_COLUMNS = [
    'ts', 'trade_date', 'code', 'name', 'board', 'price', 'prev_close',
    'chg', 'amount', 'volume', 'turnover',
    'bid1_price', 'bid1_vol', 'bid2_price', 'bid2_vol', 'bid3_price',
    'bid3_vol', 'bid4_price', 'bid4_vol', 'bid5_price', 'bid5_vol',
    'ask1_price', 'ask1_vol', 'ask2_price', 'ask2_vol', 'ask3_price',
    'ask3_vol', 'ask4_price', 'ask4_vol', 'ask5_price', 'ask5_vol',
    'bid_sum', 'ask_sum', 'wei_ratio', 'wei_diff',
]
AUCTION_DETAIL_COLUMNS = [
    'trade_date', 'code', 'name', 'tick_time', 'ts', 'price', 'cum_vol',
    'delta_vol', 'virtual_amount', 'chg',
]
AUCTION_SUMMARY_COLUMNS = [
    'trade_date', 'code', 'name', 'prev_close', 'price_0915', 'price_0920',
    'price_0925', 'open_price', 'vol_0915', 'vol_0920', 'vol_0925',
    'chg_0915', 'chg_0920', 'chg_0925', 'withdraw_pct', 'vol_ratio',
    'tick_count', 'ts',
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS depth_snapshot (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    code        TEXT NOT NULL,
    name        TEXT,
    board       TEXT,
    price       REAL,
    prev_close  REAL,
    chg         REAL,
    amount      REAL,          -- 成交额（元）
    volume      REAL,          -- 成交量（手）
    turnover    REAL,          -- 换手率 %
    bid1_price  REAL, bid1_vol REAL,
    bid2_price  REAL, bid2_vol REAL,
    bid3_price  REAL, bid3_vol REAL,
    bid4_price  REAL, bid4_vol REAL,
    bid5_price  REAL, bid5_vol REAL,
    ask1_price  REAL, ask1_vol REAL,
    ask2_price  REAL, ask2_vol REAL,
    ask3_price  REAL, ask3_vol REAL,
    ask4_price  REAL, ask4_vol REAL,
    ask5_price  REAL, ask5_vol REAL,
    bid_sum     REAL,          -- 买盘五档合计（手）
    ask_sum     REAL,          -- 卖盘五档合计（手）
    wei_ratio   REAL,          -- 委比 %
    wei_diff    REAL,          -- 委差（手）
    UNIQUE (trade_date, code, ts)
);
CREATE INDEX IF NOT EXISTS idx_depth_date ON depth_snapshot(trade_date);
CREATE INDEX IF NOT EXISTS idx_depth_code ON depth_snapshot(code, trade_date);

CREATE TABLE IF NOT EXISTS auction_detail (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date  TEXT NOT NULL,
    code        TEXT NOT NULL,
    name        TEXT,
    tick_time   TEXT NOT NULL,  -- HH:MM:SS
    ts          TEXT,           -- 抓取时刻
    price       REAL,           -- 虚拟撮合价
    cum_vol     REAL,           -- 累计匹配量（手）
    delta_vol   REAL,           -- 相对上一条的增量（手）
    virtual_amount REAL,        -- 估算虚拟金额（元）= 累计量 × 价 × 100
    chg         REAL,           -- 相对昨收 %
    UNIQUE (trade_date, code, tick_time)
);
CREATE INDEX IF NOT EXISTS idx_auc_date ON auction_detail(trade_date);
CREATE INDEX IF NOT EXISTS idx_auc_code ON auction_detail(code, trade_date);

CREATE TABLE IF NOT EXISTS auction_summary (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date   TEXT NOT NULL,
    code         TEXT NOT NULL,
    name         TEXT,
    prev_close   REAL,
    price_0915   REAL,   -- 09:15 虚拟价（可撤单阶段起点）
    price_0920   REAL,   -- 09:20 虚拟价（不可撤单起点）
    price_0925   REAL,   -- 09:25 撮合前最后虚拟价
    open_price   REAL,   -- 实际开盘价（可从行情快照补）
    vol_0915     REAL,   -- 各时点的累计匹配量（手）
    vol_0920     REAL,
    vol_0925     REAL,
    chg_0915     REAL,   -- 相对昨收 %
    chg_0920     REAL,
    chg_0925     REAL,
    withdraw_pct REAL,   -- 撤单幅度 % = (price_0925/price_0920 - 1) × 100  ← 核心信号
    vol_ratio    REAL,   -- 最终匹配量占昨日全天成交量的 %
    tick_count   INTEGER,
    ts           TEXT,
    UNIQUE (trade_date, code)
);
CREATE INDEX IF NOT EXISTS idx_aucsum_date ON auction_summary(trade_date);
CREATE INDEX IF NOT EXISTS idx_aucsum_code ON auction_summary(code, trade_date);
CREATE INDEX IF NOT EXISTS idx_aucsum_wd ON auction_summary(trade_date, withdraw_pct);
"""


class OrderbookStore:
    """盘口/竞价落库。"""

    def __init__(self, db_path=DEFAULT_DB):
        self.db_path = db_path
        self.conn = None
        self._ensure_schema()

    def _ensure_schema(self):
        d = os.path.dirname(self.db_path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        try:
            self.conn = sqlite3.connect(self.db_path, timeout=20)
            self.conn.execute('PRAGMA journal_mode=WAL')
            self.conn.execute('PRAGMA busy_timeout=20000')
            self.conn.executescript(SCHEMA)
            self.conn.commit()
        except Exception:
            self.conn = None

    # ---------------- 五档盘口 ----------------

    def write_depth(self, rows, trade_date=None):
        """写入一批五档快照。

        rows 为 <code>orderbook_fetch.fetch_depth()</code> 的返回结构
        （含 bid/ask 两个 [(价,量)] 列表）。
        """
        if not rows or self.conn is None:
            return 0
        td = trade_date or time.strftime('%Y%m%d')
        now = time.strftime('%Y-%m-%d %H:%M:%S')
        payload = []
        for r in rows:
            bid = r.get('bid') or []
            ask = r.get('ask') or []
            if len(bid) < 5 or len(ask) < 5:
                continue
            vals = [now, td, r['code'], r.get('name'), r.get('board'),
                    r.get('price'), r.get('prev'),
                    ((r['price'] / r['prev'] - 1) * 100) if r.get('prev') else None,
                    (r.get('amount') or 0) * 1e8,
                    r.get('vol'), r.get('turnover')]
            for pr, vo in bid:
                vals += [pr, vo]
            for pr, vo in ask:
                vals += [pr, vo]
            vals += [r.get('bid_sum'), r.get('ask_sum'),
                     r.get('wei_ratio'), r.get('wei_diff')]
            payload.append(tuple(vals))
        if not payload:
            return 0
        try:
            self.conn.executemany(
                'INSERT OR REPLACE INTO depth_snapshot (%s) VALUES (%s)'
                % (','.join(DEPTH_COLUMNS),
                   ','.join(['?'] * len(DEPTH_COLUMNS))), payload)
            self.conn.commit()
            return len(payload)
        except Exception:
            try:
                self.conn.rollback()
            except Exception:
                pass
            return 0

    # ---------------- 竞价明细 ----------------

    def write_auction(self, code, name, rows, trade_date=None):
        """写入某只票的竞价虚拟撮合明细。"""
        if not rows or self.conn is None:
            return 0
        td = trade_date or time.strftime('%Y%m%d')
        now = time.strftime('%Y-%m-%d %H:%M:%S')
        payload = []
        for i, r in enumerate(rows):
            prev_vol = rows[i - 1]['cum_vol'] if i else 0.0
            payload.append((
                td, code, name, r['time'], now, r['price'],
                r['cum_vol'], r['cum_vol'] - prev_vol,
                r['cum_vol'] * r['price'] * 100,
                ((r['price'] / rows[0].get('prev') - 1) * 100)
                if rows[0].get('prev') else None))
        try:
            self.conn.executemany(
                'INSERT OR REPLACE INTO auction_detail (%s) VALUES (%s)'
                % (','.join(AUCTION_DETAIL_COLUMNS),
                   ','.join(['?'] * len(AUCTION_DETAIL_COLUMNS))), payload)
            self.conn.commit()
            return len(payload)
        except Exception:
            try:
                self.conn.rollback()
            except Exception:
                pass
            return 0

    # ---------------- 竞价摘要 ----------------

    def write_auction_summary(self, records, trade_date=None):
        """写入竞价摘要（每只票一行）。

        record 需含：code, name, prev_close, price_0915, price_0920,
        price_0925, vol_0915, vol_0920, vol_0925, tick_count
        """
        if not records or self.conn is None:
            return 0
        td = trade_date or time.strftime('%Y%m%d')
        now = time.strftime('%Y-%m-%d %H:%M:%S')
        payload = []
        for r in records:
            p20 = r.get('price_0920')
            p25 = r.get('price_0925')
            prev = r.get('prev_close')
            wd = ((p25 / p20 - 1) * 100) if (p20 and p25) else None
            payload.append((
                td, r['code'], r.get('name'), prev,
                r.get('price_0915'), p20, p25, r.get('open_price'),
                r.get('vol_0915'), r.get('vol_0920'), r.get('vol_0925'),
                ((r.get('price_0915') / prev - 1) * 100) if (prev and r.get('price_0915')) else None,
                ((p20 / prev - 1) * 100) if (prev and p20) else None,
                ((p25 / prev - 1) * 100) if (prev and p25) else None,
                wd, r.get('vol_ratio'), r.get('tick_count'), now))
        try:
            self.conn.executemany(
                'INSERT OR REPLACE INTO auction_summary (%s) VALUES (%s)'
                % (','.join(AUCTION_SUMMARY_COLUMNS),
                   ','.join(['?'] * len(AUCTION_SUMMARY_COLUMNS))), payload)
            self.conn.commit()
            return len(payload)
        except Exception:
            try:
                self.conn.rollback()
            except Exception:
                pass
            return 0

    def close(self):
        if self.conn:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None


# ---------------------------------------------------------------- 查询

def query(db_path, sql, args=()):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def print_summary(db_path):
    """各表规模概览。"""
    conn = sqlite3.connect(db_path)
    print('=== %s ===' % db_path)
    for t in ('depth_snapshot', 'auction_detail', 'auction_summary'):
        n = conn.execute('select count(*) from %s' % t).fetchone()[0]
        print('  %-18s %10d 行' % (t, n))
    print()
    print('=== 竞价撤单榜（按交易日）===')
    rows = conn.execute('''
        select trade_date, count(*) as n,
               sum(case when withdraw_pct <= -3 then 1 else 0 end) as w3,
               sum(case when withdraw_pct <= -1 then 1 else 0 end) as w1,
               sum(case when withdraw_pct >= 1 then 1 else 0 end) as u1
        from auction_summary group by trade_date order by trade_date desc''').fetchall()
    print('  %-10s %8s %10s %10s %10s' % ('交易日', '样本', '撤单>3%', '撤单>1%', '升>1%'))
    for r in rows:
        print('  %-10s %8d %10d %10d %10d' % (r[0], r[1], r[2] or 0, r[3] or 0, r[4] or 0))
    conn.close()


def print_withdraw(db_path, trade_date=None, limit=30):
    """撤单幅度最大的标的。"""
    where = 'where trade_date = ?' if trade_date else ''
    args = (trade_date, limit) if trade_date else (limit,)
    rows = query(db_path, '''
        select trade_date, code, name, prev_close, price_0920, price_0925,
               withdraw_pct, chg_0920, chg_0925, vol_0925, vol_ratio
        from auction_summary ''' + where + '''
        order by withdraw_pct asc limit ?''', args)
    title = trade_date or '全部'
    print('=== %s 竞价撤单幅度榜（负数=撤单，虚拟价下移）===' % title)
    if not rows:
        print('  无记录')
        return
    for r in rows:
        print('  %s %-10s 昨收%7.2f  09:20 %7.2f → 09:25 %7.2f  撤单%+6.2f%%  '
              '涨幅%+6.2f%%→%+6.2f%%  竞价量%8.0f手(占昨%5.1f%%)'
              % (r['code'], (r['name'] or '')[:8], r['prev_close'] or 0,
                 r['price_0920'] or 0, r['price_0925'] or 0,
                 r['withdraw_pct'] or 0, r['chg_0920'] or 0, r['chg_0925'] or 0,
                 r['vol_0925'] or 0, r['vol_ratio'] or 0))


def main():
    ap = argparse.ArgumentParser(description='盘口/竞价数据库查询')
    ap.add_argument('--db', default=DEFAULT_DB)
    ap.add_argument('--summary', action='store_true', help='规模概览')
    ap.add_argument('--withdraw', nargs='?', const='', default=None,
                    help='撤单幅度榜（可指定交易日 YYYYMMDD）')
    ap.add_argument('--code', default='', help='查某只票的竞价明细')
    ap.add_argument('--sql', default='')
    ap.add_argument('--limit', type=int, default=30)
    args = ap.parse_args()

    if not os.path.exists(args.db):
        print('数据库不存在：%s' % args.db)
        return
    if args.summary:
        print_summary(args.db)
        return
    if args.withdraw is not None:
        print_withdraw(args.db, args.withdraw or None, args.limit)
        return
    if args.code:
        rows = query(args.db, '''
            select trade_date, tick_time, price, cum_vol, delta_vol, chg
            from auction_detail where code=? order by trade_date desc, tick_time
            limit ?''', (args.code, args.limit))
        print('=== %s 的竞价明细 ===' % args.code)
        for r in rows:
            print('  %s %s  价%7.2f  累计%10.0f  增量%+9.0f  %+6.2f%%'
                  % (r['trade_date'], r['tick_time'], r['price'] or 0,
                     r['cum_vol'] or 0, r['delta_vol'] or 0, r['chg'] or 0))
        return
    if args.sql:
        rows = query(args.db, args.sql)
        for r in rows[:args.limit]:
            print(r)
        print('共 %d 行' % len(rows))


if __name__ == '__main__':
    main()
