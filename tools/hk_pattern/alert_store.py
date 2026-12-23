# -*- coding: utf-8 -*-
"""监控告警的本地数据库存储。

<b>设计要点</b>
  1. <b>只在触发提醒时写入</b>：不落全市场每分钟的快照（实测那要 4.4 万行/天），
     只记录「触发了提醒」的标的及其当时的全部指标值。
  2. <b>统一表结构</b>：五路监控的指标不同，但共有的字段（时间/代码/名称/板块/
     现价/涨跌幅/换手率/成交额/净额）用固定列，各源特有的指标放进 extra（JSON），
     这样跨路查询（如「同一只票被几路同时命中」）可以直接用 SQL。
  3. <b>永久保留</b>：sqlite 单文件，按交易日/代码/来源建索引。
  4. <b>写入降频</b>：1 分钟轮询的两路（量能四指标、板块资金流）若每轮都写，
     一年会到千万行，故用 db_interval 控制落盘的最小间隔（默认 300 秒），
     <b>通知频率不受影响</b>。

<b>表结构</b>
  alert_event
    id          自增主键
    ts          写入时刻 YYYY-MM-DD HH:MM:SS
    trade_date  交易日 YYYYMMDD
    source      来源标识（realtime_alert / turnover_ratio / flow_inflow / vr_four / sector_flow）
    source_cn   来源中文名
    list_type   榜单类型（alert/top/inflow/outflow）
    rank        榜内名次
    code        股票代码或板块代码
    name        名称
    board       股票的板块 / 板块流的类别（行业板块、概念板块…）
    price       现价
    chg         涨跌幅 %
    turnover    换手率 %
    amount      成交额（元）
    net         净额（元）
    net_ratio   净额占成交额 %
    vr          量比（分时口径）
    turn_prog   换手进度 %
    reason      触发原因
    extra       JSON：各源特有的指标

用法：
    # 查询（命令行）
    python3 alert_store.py --db /path/to/alerts.db --summary 20261211
    python3 alert_store.py --db /path/to/alerts.db --code 002786
    python3 alert_store.py --db /path/to/alerts.db --multi-hit 20261211
    python3 alert_store.py --db /path/to/alerts.db --sql "select * from alert_event limit 5"

    # 写入（供各监控模块调用）
    from alert_store import AlertStore
    st = AlertStore('/path/to/alerts.db')
    st.write('vr_four', '量能四指标', rows, list_type='top')
"""
import argparse
import json
import os
import sqlite3
import time

DEFAULT_DB = '/Users/whyszsy/hikyuu/monitor_snapshots/alerts.db'

SCHEMA = """
CREATE TABLE IF NOT EXISTS alert_event (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    source      TEXT NOT NULL,
    source_cn   TEXT,
    list_type   TEXT,
    rank        INTEGER,
    code        TEXT,
    name        TEXT,
    board       TEXT,
    price       REAL,
    chg         REAL,
    turnover    REAL,
    amount      REAL,
    net         REAL,
    net_ratio   REAL,
    vr          REAL,
    turn_prog   REAL,
    reason      TEXT,
    extra       TEXT
);
CREATE INDEX IF NOT EXISTS idx_alert_date ON alert_event(trade_date);
CREATE INDEX IF NOT EXISTS idx_alert_code ON alert_event(code);
CREATE INDEX IF NOT EXISTS idx_alert_source ON alert_event(source, trade_date);
CREATE INDEX IF NOT EXISTS idx_alert_ts ON alert_event(ts);
"""

# 各源写入时需要额外放进 extra 的字段（英文键，与各监控的行结构一致）
EXTRA_FIELDS = {
    'realtime_alert': ['progress', 'xlarge', 'large', 'in_amount', 'out_amount',
                       'vr', 'alert_reasons'],
    'turnover_ratio': ['turn_prev', 'ratio', 'vr', 'bar_vol', 'bar_ratio', 'prev_vol'],
    'flow_inflow': ['xlarge_net', 'large_net', 'net_mcap'],
    'vr_four': ['vr_amt', 'vr_vol', 'turn_prog', 'hit_count', 'hit_names'],
    'sector_flow': ['inflow', 'outflow', 'total_mcap', 'leader', 'leader_chg'],
}

# 通用字段的候选键（中文列名 / 英文行键，按顺序取第一个非空）
FIELD_KEYS = {
    'code': ['代码', 'code'],
    'name': ['名称', 'name'],
    'board': ['板块', 'board'],
    'price': ['现价', 'price'],
    'chg': ['涨跌幅%', 'chg'],
    'turnover': ['换手%', '换手率%', 'turnover'],
    'amount': ['成交额(亿)', 'amount'],
    'net': ['全单净额(万)', '主力净流入(亿)', 'net'],
    'net_ratio': ['净额占成交额%', '净流入占成交额%', 'net_ratio'],
    'vr': ['量比(分时口径)', 'vr'],
    'turn_prog': ['换手进度%', 'turn_prog'],
}


class AlertStore:
    """告警落库。

    用法：
        st = AlertStore(db_path)
        st.write(source, source_cn, rows, list_type='top', reason='')
    """

    def __init__(self, db_path=DEFAULT_DB):
        self.db_path = db_path
        self.conn = None
        self.last_write = {}
        self.interval = 300.0     # 落盘最小间隔（秒）
        self._ensure_schema()

    def _ensure_schema(self):
        d = os.path.dirname(self.db_path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        try:
            self.conn = sqlite3.connect(self.db_path, timeout=15)
            # 五个监控进程并发写同一个库：WAL 允许「多读单写」并发，
            # 写者之间靠 busy_timeout 等待，避免 database is locked。
            self.conn.execute('PRAGMA journal_mode=WAL')
            self.conn.execute('PRAGMA busy_timeout=15000')
            self.conn.executescript(SCHEMA)
            self.conn.commit()
        except Exception:
            self.conn = None

    def should_write(self, source, source_cn='', list_type='top', force=False):
        """是否到了落盘时间（用于降频）。

        降频按「来源 + 榜单 + 中文名」分别计时：同一轮里流入榜与流出榜、
        「全市场异动」与「换手进度异动」都要落库，若只按来源计时，
        后一次写会被降频规则吞掉。
        """
        if force:
            return True
        return (time.time() - self.last_write.get(_wkey(source, source_cn, list_type), 0)) \
            >= self.interval

    def write(self, source, source_cn, rows, list_type='top', reason='',
              trade_date=None, force=False):
        """写入一批行。

        rows 为 dict 列表，字段名用各监控的行结构（英文键）或其 CSV 列名（中文键），
        两者都支持，见 FIELD_KEYS。
        <b>金额单位统一为元</b>：各源的原始单位不同（个股用「元」，
        板块用「亿元」），落库前统一换算，否则跨源求和没有意义。
        """
        if not rows:
            return 0
        if self.conn is None:
            return 0
        if not self.should_write(source, source_cn, list_type, force):
            return 0

        now = time.strftime('%Y-%m-%d %H:%M:%S')
        td = trade_date or time.strftime('%Y%m%d')
        extra_keys = EXTRA_FIELDS.get(source, [])
        payload = []
        for i, r in enumerate(rows, 1):
            payload.append((
                now, td, source, source_cn, list_type,
                _i(r.get('排名') or r.get('rank')) or i,
                _pick(r, 'code'),
                _pick(r, 'name'),
                _pick(r, 'board'),
                _num(_pick(r, 'price')),
                _num(_pick(r, 'chg')),
                _num(_pick(r, 'turnover')),
                _amount(r, 'amount'),
                _amount(r, 'net'),
                _num(_pick(r, 'net_ratio')),
                _num(_pick(r, 'vr')),
                _num(_pick(r, 'turn_prog')),
                reason,
                json.dumps({k: r.get(k) for k in extra_keys if r.get(k) is not None},
                           ensure_ascii=False, default=str),
            ))
        try:
            self.conn.executemany(
                'INSERT INTO alert_event (ts, trade_date, source, source_cn, '
                'list_type, rank, code, name, board, price, chg, turnover, '
                'amount, net, net_ratio, vr, turn_prog, reason, extra) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', payload)
            self.conn.commit()
            self.last_write[_wkey(source, source_cn, list_type)] = time.time()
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


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _wkey(source, source_cn, list_type):
    """降频计时的键：同一来源的不同榜单各自计时。"""
    return '%s:%s:%s' % (source, source_cn or '', list_type)


def _pick(row, field):
    """按候选键顺序取第一个非空值。"""
    for k in FIELD_KEYS.get(field, [field]):
        v = row.get(k)
        if v is not None and v != '':
            return v
    return None


# 金额类字段的单位：个股用「元」，板块用「亿元」，CSV 列名用「万」
AMOUNT_SCALE = {
    '成交额(亿)': 1e8,
    '主力净流入(亿)': 1e8,
    '全单净额(万)': 1e4,
    '净额(万)': 1e4,
}


def _amount(row, field):
    """取金额并统一换算为元。"""
    for k in FIELD_KEYS.get(field, [field]):
        v = row.get(k)
        if v is None or v == '':
            continue
        n = _num(v)
        if n is None:
            continue
        return n * AMOUNT_SCALE.get(k, 1.0)
    return None


def _i(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 查询

def query(db_path, sql, args=()):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def print_summary(db_path, trade_date):
    """当日各来源的告警统计。"""
    rows = query(db_path, """
        select source, source_cn, list_type, count(*) as cnt,
               count(distinct code) as codes,
               sum(coalesce(net, 0)) as net_sum,
               min(ts) as first_ts, max(ts) as last_ts
        from alert_event where trade_date = ?
        group by source, source_cn, list_type
        order by source, list_type""", (trade_date,))
    print('=== %s 告警统计 ===' % trade_date)
    if not rows:
        print('  无记录')
        return
    print('%-16s %-10s %8s %8s %14s  %s' % (
        '来源', '榜单', '行数', '标的数', '净额合计(亿)', '时间范围'))
    for r in rows:
        print('%-16s %-10s %8d %8d %14.2f  %s ~ %s' % (
            r['source_cn'] or r['source'], r['list_type'], r['cnt'], r['codes'],
            (r['net_sum'] or 0) / 1e8,
            (r['first_ts'] or '')[11:], (r['last_ts'] or '')[11:]))


def print_by_code(db_path, code, limit=100):
    """某只标的的全部告警历史。"""
    rows = query(db_path, """
        select * from alert_event where code = ?
        order by ts desc limit ?""", (code, limit))
    print('=== %s 的告警记录（%d 条）===' % (code, len(rows)))
    for r in rows:
        print('  %s  %-14s %-8s %3s  价%8.2f %+7.2f%% 换手%6.2f%%  净额%+10.0f万  %s' % (
            r['ts'], r['source_cn'] or r['source'], r['list_type'], r['rank'],
            r['price'] or 0, r['chg'] or 0, r['turnover'] or 0,
            (r['net'] or 0) / 1e4, (r['reason'] or '')[:40]))


def print_multi_hit(db_path, trade_date=None, limit=30):
    """被多路监控同时命中的标的（跨源交叉验证）。

    净额取各源记录的<b>最大值</b>而非求和：同一只票会被多路各记一次，
    求和会把同一笔净额重复计入。
    """
    where = 'where trade_date = ?' if trade_date else ''
    sql = ("""
        select code, name, count(distinct source) as srcs,
               group_concat(distinct source_cn) as names,
               count(*) as cnt, max(ts) as last_ts,
               max(coalesce(net, 0)) as net_max,
               max(chg) as chg, max(turnover) as turnover
        from alert_event
        """ + where + """
        group by code
        having srcs >= 2
        order by srcs desc, net_max desc
        limit ?""")
    args = (trade_date, limit) if trade_date else (limit,)
    rows = query(db_path, sql, args)
    title = trade_date or '全部'
    print('=== %s 被多路同时命中的标的（%d 只）===' % (title, len(rows)))
    for r in rows:
        print('  %-8s %-10s 命中%d路 %-28s %3d次  净额%+9.0f万  %+6.2f%%  换手%5.2f%%  %s' % (
            r['code'], (r['name'] or '')[:8], r['srcs'],
            (r['names'] or '')[:28], r['cnt'], (r['net_max'] or 0) / 1e4,
            r['chg'] or 0, r['turnover'] or 0, r['last_ts']))


def main():
    ap = argparse.ArgumentParser(description='告警数据库查询')
    ap.add_argument('--db', default=DEFAULT_DB, help='数据库路径')
    ap.add_argument('--summary', default='', help='按交易日统计（YYYYMMDD）')
    ap.add_argument('--code', default='', help='查某只标的的记录')
    ap.add_argument('--multi-hit', nargs='?', const='', default=None,
                    help='被多路同时命中的标的（可指定交易日 YYYYMMDD）')
    ap.add_argument('--sql', default='', help='自由 SQL 查询')
    ap.add_argument('--limit', type=int, default=100, help='输出条数上限')
    args = ap.parse_args()

    if not os.path.exists(args.db):
        print('数据库不存在：%s' % args.db)
        return

    if args.sql:
        rows = query(args.db, args.sql)
        if not rows:
            print('无结果')
            return
        for r in rows[:args.limit]:
            print(r)
        print('共 %d 行' % len(rows))
        return
    if args.code:
        print_by_code(args.db, args.code, args.limit)
        return
    if args.multi_hit is not None:
        print_multi_hit(args.db, args.multi_hit or None, args.limit)
        return
    if args.summary:
        print_summary(args.db, args.summary)
        return

    rows = query(args.db, """
        select trade_date, count(*) as cnt, count(distinct code) as codes
        from alert_event group by trade_date order by trade_date desc limit 30""")
    print('=== 各交易日告警量 ===')
    for r in rows:
        print('  %s  %6d 行  %5d 只标的' % (
            r['trade_date'], r['cnt'], r['codes']))


if __name__ == '__main__':
    main()
