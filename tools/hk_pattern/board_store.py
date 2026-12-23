# -*- coding: utf-8 -*-
"""盘中监控榜单的时序存储。

<b>为什么另建一张表而不用 alert_event</b>
  · <b>alert_event 是稀疏事件</b>：只在触发提醒时写入，一天几千行；
  · <b>榜单快照是稠密时序</b>：每轮都要留档，一天几万行。
  两者的写入时机、查询方式、保留策略都不同，混在一张表里既拖慢告警查询，
  又会让「按时间戳回看每一轮榜单」变成全表扫描。故分开存。

<b>表结构</b>
  board_batch   一轮榜单的元信息（批次）
    batch_id     批次 ID（数据时点，形如 20261223_150743）
    ts           数据时点 YYYY-MM-DD HH:MM:SS
    trade_date   交易日 YYYYMMDD
    kind         榜单种类（alerts / surge / turnover / flow / vr_four / sector）
    title        榜单中文名
    row_count    本轮行数

  board_row     一轮榜单里的每一行
    batch_id     批次 ID
    kind         榜单种类
    rank         榜内名次
    code         代码（板块为空）
    name         名称
    board        板块 / 板块类别
    payload      JSON：该行的完整字段（各监控的列不同，用 JSON 存最省事）

  两张表按 (batch_id) 与 (kind, ts) 建索引，按批次取整轮数据是主路径。

<b>写入是追加的</b>：同一 kind 的每一轮都新增一个批次，不覆盖历史。
  看板据此做「迭代呈现」——刷新时把新批次追加到页面上并标上时间戳。

用法：
    # 写入一轮
    from board_store import BoardStore
    st = BoardStore('/path/to/boards.db')
    st.write('surge', '急拉榜', rows)

    # 查询
    st.latest('surge')            # 最新一轮
    st.rounds('surge', limit=20)  # 最近 N 轮
    st.batches('surge', limit=50) # 批次列表（只取元信息）
"""
import argparse
import json
import os
import sqlite3
import time

DEFAULT_DB = '/Users/whyszsy/hikyuu/monitor_snapshots/boards.db'

SCHEMA = """
CREATE TABLE IF NOT EXISTS board_batch (
    batch_id     TEXT PRIMARY KEY,
    ts           TEXT NOT NULL,
    trade_date   TEXT NOT NULL,
    kind         TEXT NOT NULL,
    title        TEXT,
    row_count    INTEGER
);
CREATE TABLE IF NOT EXISTS board_row (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id     TEXT NOT NULL,
    kind         TEXT NOT NULL,
    ts           TEXT NOT NULL,
    rank         INTEGER,
    code         TEXT,
    name         TEXT,
    board        TEXT,
    payload      TEXT
);
CREATE INDEX IF NOT EXISTS idx_row_batch ON board_row(batch_id);
CREATE INDEX IF NOT EXISTS idx_row_kind_ts ON board_row(kind, ts);
CREATE INDEX IF NOT EXISTS idx_row_code ON board_row(kind, code);
CREATE TABLE IF NOT EXISTS board_meta (
    key          TEXT PRIMARY KEY,
    value        TEXT
);
"""


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _pick(row, keys):
    """按候选键顺序取第一个非空值。"""
    for k in keys:
        v = row.get(k)
        if v is not None and v != '':
            return v
    return None


# 各源的字段候选键（中文列名 / 英文行键）
CODE_KEYS = ['代码', 'code']
NAME_KEYS = ['名称', 'name', '板块', 'board']
BOARD_KEYS = ['板块', '类别', 'board']
RANK_KEYS = ['排名', 'rank', '命中指标数']

# 落库形态的金额单位：实时写入用「元」（英文键），
# CSV 回填用「万」或「亿」（中文键，列名带单位）。
# 读取时按<b>实际命中的那个键</b>决定倍数 —— 候选列表里同时有
# 英文键和中文列名，按列表判断会把英文键也乘一遍。
AMOUNT_SCALE = {
    '全单净额(万)': 1e4,
    '超大单(万)': 1e4,
    '超大单净额(万)': 1e4,
    '主力净流入(亿)': 1e8,
    '成交额(亿)': 1e8,
    '5分钟成交额(亿)': 1e8,
    '全单净额(元)': 1.0,
}


# 落库时金额统一换算成「元」。
# 各监控的行结构单位不统一：个股类的 net 是「元」，而 surge 与 sector
# 的 net 是「万」。混着存的话看板上的金额会一会儿大一百倍、
# 一会儿小一万倍。故在落库时按来源统一。
#
# 调用方通过 net_wan 明确声明「这个 net 的单位是万」，
# 落库时换算成元并改名为 net —— 这样看板只认 net 一个字段。
def _normalize_amounts(row):
    """把行里的金额字段统一成「元」。"""
    out = dict(row)
    if 'net_wan' in out:
        v = out.pop('net_wan')
        try:
            out['net'] = float(v) * 1e4
        except (TypeError, ValueError):
            out['net'] = None
    return out


class BoardStore:
    """榜单时序存储。

    用法：
        st = BoardStore(db_path)
        st.write('surge', '急拉榜', rows)
    """

    def __init__(self, db_path=DEFAULT_DB):
        self.db_path = db_path
        self.conn = None
        self._ensure_schema()

    def _ensure_schema(self):
        d = os.path.dirname(self.db_path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        try:
            self.conn = sqlite3.connect(self.db_path, timeout=15)
            # 多个监控进程同时写：WAL 允许「多读单写」并发，
            # 写者之间靠 busy_timeout 等待，避免 database is locked。
            self.conn.execute('PRAGMA journal_mode=WAL')
            self.conn.execute('PRAGMA busy_timeout=15000')
            self.conn.executescript(SCHEMA)
            self.conn.commit()
        except Exception:
            self.conn = None

    def _read_conn(self):
        """查询用的独立连接。

        sqlite3 的连接<b>不能跨线程复用</b>：HTTP 服务是 ThreadingHTTPServer，
        每个请求在自己的线程里跑，共用主连接会抛
        "SQLite objects created in a thread can only be used in that thread"，
        异常被查询层吞掉后表现为「查不到数据」。
        故每次查询开一个短连接，用完即关。
        """
        try:
            c = sqlite3.connect(self.db_path, timeout=15)
            c.row_factory = sqlite3.Row
            c.execute('PRAGMA busy_timeout=15000')
            return c
        except Exception:
            return None

    def write(self, kind, title, rows, ts=None, rank_key=None):
        """写入一轮榜单。

        rows 为 dict 列表，字段名用各监控的行结构（英文键）或其 CSV 列名（中文键），
        两者都支持。

        返回写入的批次的 batch_id；失败返回 None。
        """
        if self.conn is None:
            return None
        if not rows:
            return None

        ts = ts or time.strftime('%Y-%m-%d %H:%M:%S')
        batch_id = '%s_%s' % (ts.replace('-', '').replace(':', '').replace(' ', '_'), kind)
        td = ts[:10].replace('-', '')

        payload = []
        for i, r in enumerate(rows, 1):
            rk = rank_key
            if rk is None:
                rk = _pick(r, RANK_KEYS)
            if rk is None:
                rk = i
            payload.append((
                batch_id, kind, ts,
                int(rk) if str(rk).isdigit() else i,
                _pick(r, CODE_KEYS) or '',
                _pick(r, NAME_KEYS) or '',
                _pick(r, BOARD_KEYS) or '',
                json.dumps(_normalize_amounts(r), ensure_ascii=False, default=str),
            ))

        try:
            # 同一批次重复写入时先清掉旧行，保证「一轮一份」不被重试写重
            self.conn.execute('DELETE FROM board_row WHERE batch_id = ?', (batch_id,))
            self.conn.execute(
                'INSERT OR REPLACE INTO board_batch '
                '(batch_id, ts, trade_date, kind, title, row_count) '
                'VALUES (?,?,?,?,?,?)',
                (batch_id, ts, td, kind, title, len(payload)))
            self.conn.executemany(
                'INSERT INTO board_row '
                '(batch_id, kind, ts, rank, code, name, board, payload) '
                'VALUES (?,?,?,?,?,?,?,?)', payload)
            self.conn.commit()
            return batch_id
        except Exception:
            try:
                self.conn.rollback()
            except Exception:
                pass
            return None

    def latest(self, kind):
        """最新一轮的元信息。"""
        rows = self._query(
            'SELECT * FROM board_batch WHERE kind = ? '
            'ORDER BY ts DESC LIMIT 1', (kind,))
        return rows[0] if rows else None

    def batches(self, kind, limit=50):
        """批次列表（只取元信息），按时间倒序。"""
        return self._query(
            'SELECT * FROM board_batch WHERE kind = ? '
            'ORDER BY ts DESC LIMIT ?', (kind, limit))

    def rows_of(self, batch_id):
        """取某一批次的全部行。"""
        return self._query(
            'SELECT * FROM board_row WHERE batch_id = ? ORDER BY rank', (batch_id,))

    def rounds(self, kind, limit=20):
        """最近 N 轮完整数据。

        返回 [{'batch_id':..., 'ts':..., 'title':..., 'rows':[...]}, ...]，
        按时间倒序（最新在前）。
        """
        out = []
        for b in self.batches(kind, limit):
            out.append({
                'batch_id': b['batch_id'],
                'ts': b['ts'],
                'title': b['title'],
                'row_count': b['row_count'],
                'rows': self.rows_of(b['batch_id']),
            })
        return out

    def history(self, kind, code, limit=50):
        """某标的在该榜单下的历史记录（按时间倒序）。

        用于「这只票什么时候进过榜、每次的值是多少」。
        """
        return self._query(
            'SELECT ts, rank, payload FROM board_row '
            'WHERE kind = ? AND code = ? ORDER BY ts DESC LIMIT ?',
            (kind, code, limit))

    def stats(self, kind=None):
        """各榜单的行数统计。"""
        if kind:
            return self._query(
                'SELECT kind, count(*) as batches, sum(row_count) as rows, '
                'min(ts) as first_ts, max(ts) as last_ts '
                'FROM board_batch WHERE kind = ? GROUP BY kind', (kind,))
        return self._query(
            'SELECT kind, count(*) as batches, sum(row_count) as rows, '
            'min(ts) as first_ts, max(ts) as last_ts '
            'FROM board_batch GROUP BY kind ORDER BY kind')

    def purge(self, keep_days=90):
        """删除 keep_days 之前的历史批次。

        榜单时序是稠密的，一天几百万行；不清理的话库会一直涨。
        默认保留 90 天（约 0.5 GB），够回看一季度的盘中走势。
        返回删除的批次数。
        """
        if self.conn is None:
            return 0
        cutoff = time.strftime('%Y-%m-%d %H:%M:%S',
                               time.localtime(time.time() - keep_days * 86400))
        try:
            cur = self.conn.execute(
                'DELETE FROM board_batch WHERE ts < ?', (cutoff,))
            self.conn.execute(
                'DELETE FROM board_row WHERE ts < ?', (cutoff,))
            self.conn.commit()
            return cur.rowcount or 0
        except Exception:
            try:
                self.conn.rollback()
            except Exception:
                pass
            return 0

    def diff_batches(self, kind, old_batch_id, new_batch_id):
        old_rows = self.rows_of(old_batch_id)
        new_rows = self.rows_of(new_batch_id)
        old_dict = {row['code']: row for row in old_rows}
        new_dict = {row['code']: row for row in new_rows}

        entered = []
        left = []
        changed = []

        for code in new_dict:
            new_row = new_dict[code]
            old_row = old_dict.get(code)
            if old_row is None:
                entered.append(self._format_diff_row(new_row, old_row))
            else:
                if self._is_changed(old_row, new_row):
                    changed.append(self._format_diff_row(new_row, old_row))
                else:
                    pass

        for code in old_dict:
            new_row = new_dict.get(code)
            old_row = old_dict[code]
            if new_row is None:
                left.append(self._format_diff_row(new_row, old_row))
            else:
                pass

        entered.sort(key=lambda x: x['rank'])
        left.sort(key=lambda x: x['rank'])
        changed.sort(key=lambda x: x['rank'])

        return {'entered': entered, 'left': left, 'changed': changed}

    def _format_diff_row(self, new_row, old_row):
        if new_row is None and old_row is None:
            return None

        result = {}

        # 初始化 'old' 和 'new' 为 None
        result['old'] = None
        result['new'] = None

        # 处理 new_row 存在的情况
        if new_row is not None:
            result['code'] = new_row['code']
            result['name'] = new_row['name']
            result['rank'] = new_row['rank']
            result['new'] = self._extract_key_values(new_row)
        else:
            result['code'] = old_row['code']
            result['name'] = old_row['name']
            result['rank'] = old_row['rank']
            result['old'] = self._extract_key_values(old_row)

        # 如果 old_row 和 new_row 都存在，补充 old_rank 和 new_rank
        if old_row is not None and new_row is not None:
            result['old_rank'] = old_row['rank']
            result['new_rank'] = new_row['rank']
            result['old'] = self._extract_key_values(old_row)
            result['new'] = self._extract_key_values(new_row)

        return result

    def _is_changed(self, old_row, new_row):
        if old_row['rank'] != new_row['rank']:
            return True

        old_values = self._extract_key_values(old_row)
        new_values = self._extract_key_values(new_row)

        for key in ['price', 'chg', 'net', 'amount']:
            if old_values.get(key) != new_values.get(key):
                return True

        return False

    def _extract_key_values(self, row):
        payload = row.get('payload')
        if not payload:
            return {}

        try:
            payload_dict = json.loads(payload)
        except json.JSONDecodeError:
            return {}

        price_keys = ['price', '现价']
        chg_keys = ['chg', '涨跌幅%', '当日涨幅%']
        net_keys = ['net', '全单净额(元)', '全单净额(万)', '主力净流入(亿)']
        amount_keys = ['amount', '成交额(亿)']

        price = self._plain(payload_dict, price_keys)
        chg = self._plain(payload_dict, chg_keys)
        net = self._amount(payload_dict, net_keys)
        amount = self._amount(payload_dict, amount_keys)

        return {
            'price': price,
            'chg': chg,
            'net': net,
            'amount': amount
        }

    def _amount(self, payload, keys):
        for k in keys:
            v = payload.get(k)
            if v is None or v == '':
                continue
            n = self._num(v)
            if n is None:
                return None
            return n * AMOUNT_SCALE.get(k, 1.0)
        return None

    def _plain(self, payload, keys):
        for k in keys:
            v = payload.get(k)
            if v is not None and v != '':
                return self._num(v)
        return None

    def _num(self, v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def _query(self, sql, args=()):
        """只读查询：用独立的短连接（见 _read_conn 的说明）。"""
        c = self._read_conn()
        if c is None:
            return []
        try:
            return [dict(r) for r in c.execute(sql, args).fetchall()]
        except Exception:
            return []
        finally:
            try:
                c.close()
            except Exception:
                pass

    def close(self):
        if self.conn:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None


def main():
    ap = argparse.ArgumentParser(description='榜单时序数据库')
    ap.add_argument('--db', default=DEFAULT_DB, help='数据库路径')
    ap.add_argument('--stats', action='store_true', help='各榜单行数统计')
    ap.add_argument('--kind', default='', help='只看某个榜单')
    ap.add_argument('--rounds', type=int, default=5, help='显示最近 N 轮')
    ap.add_argument('--code', default='', help='查某标的在某榜单下的历史')
    ap.add_argument('--purge', type=int, default=0,
                    help='删除 N 天之前的历史（0 = 不清理）')
    ap.add_argument('--keep-days', type=int, default=90,
                    help='清理时保留的天数')
    args = ap.parse_args()

    if not os.path.exists(args.db):
        print('数据库不存在：%s' % args.db)
        return

    st = BoardStore(args.db)
    if args.purge:
        n = st.purge(args.keep_days)
        print('已清理 %d 个批次（保留最近 %d 天）' % (n, args.keep_days))
    if args.stats or not args.kind:
        print('=== 各榜单存储量 ===')
        for r in st.stats(args.kind or None):
            print('  %-12s %5d 轮  %8d 行  %s ~ %s' % (
                r['kind'], r['batches'], r['rows'] or 0,
                (r['first_ts'] or '')[:16], (r['last_ts'] or '')[:16]))
        return

    if args.code:
        print('=== %s 在 %s 榜单下的历史 ===' % (args.code, args.kind))
        for r in st.history(args.kind, args.code):
            p = json.loads(r['payload'])
            print('  %s  第%s名  %s' % (r['ts'], r['rank'], p))
        return

    print('=== %s 最近 %d 轮 ===' % (args.kind, args.rounds))
    for b in st.rounds(args.kind, args.rounds):
        print('  [%s] %s  %d 行' % (b['ts'], b['batch_id'], len(b['rows'])))


if __name__ == '__main__':
    main()
