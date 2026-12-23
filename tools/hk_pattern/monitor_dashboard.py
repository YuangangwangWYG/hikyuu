# -*- coding: utf-8 -*-
"""盘中监控实时看板：一个网页分区域展示各路监控的榜单。

<b>为什么读快照而不自己取数</b>：各监控的数据源与刷新节奏各不相同
（新浪快照 1.2 秒一轮、腾讯 7 秒一轮、5 分钟 bar 8 秒一轮），
直接读各监控已落盘的时间戳快照 CSV，能保证与各看板口径完全一致，
也不会给数据源增加额外压力。

<b>各区域</b>
  1. 全市场异动   realtime/realtime_monitor_*.csv
  2. 5 分钟量榜   turnover/turnover_ratio_top_*.csv
  3. 资金流入     flow/flow_inflow_top_*.csv
  4. 量能四指标   vr_four/vr_four_top_*.csv
  5. 板块资金     sector/sector_flow_top_*.csv（按类别分段取净流入/净流出）
  6. 异动汇总     读取 alert_digest 的推送名单（跨路合并）

<b>刷新</b>：前端定时轮询 /api/data（默认 15 秒），页面自身也按数据的新鲜度提示。

<b>访问控制</b>：监听 0.0.0.0 时必须带账号密码（HTTP Basic Auth），
否则同网段的任何设备都能看到盘口数据。凭据存在仓库外的
~/.hikyuu/dashboard_auth.json（权限 600），内容是「用户名 + 密码的 sha256」，
服务���只存哈希不存明文。连续认证失败会临时锁定该来源 IP。

用法：
    # 仅本机访问（默认 127.0.0.1:8877，不带认证）
    python3 monitor_dashboard.py

    # 局域网访问（需先配置账号密码）
    python3 monitor_dashboard.py --host 0.0.0.0 --auth ~/.hikyuu/dashboard_auth.json

    # 生成账号密码文件
    python3 monitor_dashboard.py --init-auth --user me

    # 只看数据接口（自检用）
    python3 monitor_dashboard.py --once
"""
import argparse
import base64
import csv
import glob
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from board_store import BoardStore  # noqa: E402

SNAP_DIR = '/Users/whyszsy/hikyuu/monitor_snapshots'
BOARD_DB = os.path.join(SNAP_DIR, 'boards.db')
HTML_PATH = os.path.join(BASE, 'monitor_dashboard.html')
HOME_PATH = os.path.join(BASE, 'monitor_home.html')
DEFAULT_AUTH_FILE = os.path.expanduser('~/.hikyuu/dashboard_auth.json')

# 认证失败锁定：同一 IP 连续错 N 次后锁 M 秒
AUTH_MAX_FAILS = 5
AUTH_LOCK_SECONDS = 300

# 会话 Cookie（URL 参数登录后下发，让手机后续刷新免带参数）
SESSION_COOKIE = 'hk_dash_auth'
SESSION_TTL_SECONDS = 7 * 24 * 3600     # 7 天

# 各区域 → (种类, 中文名, 快照目录, 展示行数, 副标题)
# 种类同时用作独立页面的路径片段：/m/<种类>
SECTIONS = [
    ('alerts', '全市场异动', 'realtime/realtime_monitor', 20,
     '放量 + 资金 + 涨幅同时满足'),
    ('surge', '急拉榜', 'surge/surge_5min_top', 20,
     '近 5 分钟涨幅 TOP20'),
    ('turnover', '5 分钟量榜', 'turnover/turnover_ratio_top', 20,
     '最近一根已完成 5 分钟 bar 量 ÷ 昨日全天量'),
    ('flow', '资金流入', 'flow/flow_inflow_top', 20,
     '全单净额 TOP N'),
    ('vr_four', '量能四指标', 'vr_four/vr_four_top', 20,
     '放量/昨量/换手/进度 四指标命中 ≥2'),
    ('sector', '板块资金', 'sector/sector_flow_top', 30,
     '板块主力净流入 / 净流出'),
]

# 独立页面的补充说明（主页卡片上显示的一句话）
PAGE_DESC = {
    'alerts': '放量、主力资金与涨幅同时满足的异动股',
    'surge': '刚刚这 5 分钟谁在猛拉',
    'turnover': '单根 5 分钟 bar 干掉了昨天多少量',
    'flow': '全市场主力资金净流入排行',
    'vr_four': '放量/昨量/换手/进度 四指标命中',
    'sector': '板块主力资金净流入与净流出',
    'orderbook': '最新一轮五档盘口与委比（按成交额排序）',
    'auction': '开盘集合竞价的撤单率排行',
    'chanlun': '当日已完成的缠论背驰',
    'zb': '当日涨停炸板清单',
    'digest': '各路监控合并后的异动清单',
}


def latest_csv(prefix):
    """取某目录里最新的一份时间戳快照 CSV。"""
    files = glob.glob(os.path.join(SNAP_DIR, prefix + '*.csv'))
    files = [f for f in files if 'rows_' not in os.path.basename(f)]
    if not files:
        return None
    return max(files, key=os.path.getmtime)


# ──────────────────────────────────────────────
#  访问控制

def hash_password(password, salt=''):
    """口令哈希：sha256(salt + password)。

    用带盐的 sha256 而非裸 sha256：裸哈希对短口令可被彩虹表直接反查。
    """
    return hashlib.sha256((salt + password).encode('utf-8')).hexdigest()


def init_auth(path, user, password=None):
    """生成账号密码文件（权限 600）。

    不传密码则随机生成一个并打印出来。
    """
    if password is None:
        password = secrets.token_urlsafe(12)
    salt = secrets.token_hex(8)
    payload = {
        'user': user,
        'salt': salt,
        'hash': hash_password(password, salt),
    }
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.chmod(path, 0o600)
    return password


def load_auth(path):
    """读取账号密码文件，返回 (user, salt, hash)；文件不存在返回 None。"""
    try:
        with open(path, encoding='utf-8') as f:
            p = json.load(f)
        return p['user'], p['salt'], p['hash']
    except Exception:
        return None


class AuthGuard:
    """HTTP Basic Auth 校验 + 失败锁定 + 会话 Cookie。

    比对用 hmac.compare_digest（常数时间），避免通过响应时间侧信道
    逐字节猜出口令。
    """

    def __init__(self, path):
        self.path = path
        self.cred = load_auth(path)
        self.locked = {}       # ip → 解锁时刻
        self.fails = {}        # ip → 连续失败次数
        self.sessions = {}     # token → (user, 过期时刻)
        self.lock = threading.Lock()

    @property
    def enabled(self):
        return self.cred is not None

    def check(self, ip, user, password):
        """校验账号口令。

        返回 (是否通过, 提示信息)。
        """
        if not self.enabled:
            return False, '服务端未配置账号密码'
        with self.lock:
            until = self.locked.get(ip)
            if until and until > time.time():
                return False, '认证失败次数过多，已临时锁定，请 %d 秒后重试' % (
                    int(until - time.time()))
            if until:
                self.locked.pop(ip, None)
                self.fails.pop(ip, None)

        user_got, salt, hash_got = self.cred
        ok_user = hmac.compare_digest(user_got, user or '')
        ok_pass = hmac.compare_digest(hash_got, hash_password(password or '', salt))
        if ok_user and ok_pass:
            with self.lock:
                self.fails.pop(ip, None)
            return True, ''

        with self.lock:
            n = self.fails.get(ip, 0) + 1
            self.fails[ip] = n
            if n >= AUTH_MAX_FAILS:
                self.locked[ip] = time.time() + AUTH_LOCK_SECONDS
                self.fails.pop(ip, None)
                return False, '认证失败次数过多，已锁定 %d 秒' % AUTH_LOCK_SECONDS
        return False, '账号或密码错误'

    def new_session(self, user):
        """新建一个会话，返回随机 token。"""
        token = secrets.token_urlsafe(24)
        with self.lock:
            now = time.time()
            # 顺手清掉过期的会话
            for k in [k for k, v in self.sessions.items() if v[1] <= now]:
                self.sessions.pop(k, None)
            self.sessions[token] = (user, now + SESSION_TTL_SECONDS)
        return token

    def check_token(self, user, token):
        """校验会话 Cookie。"""
        if not token:
            return False
        with self.lock:
            item = self.sessions.get(token)
            if not item:
                return False
            u, until = item
            if until <= time.time():
                self.sessions.pop(token, None)
                return False
            return hmac.compare_digest(u, user or '')


def parse_basic_auth(header):
    """从 Authorization 头解析出 (user, password)。"""
    if not header or not header.startswith('Basic '):
        return None, None
    try:
        raw = base64.b64decode(header[6:].strip()).decode('utf-8')
    except Exception:
        return None, None
    user, sep, pwd = raw.partition(':')
    return (user if sep else ''), (pwd if sep else '')


def read_csv(path):
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, encoding='utf-8-sig') as f:
            return list(csv.DictReader(f))
    except Exception:
        return []


def fnum(v, default=None):
    """字符串 → float，空串/非数返回 default。"""
    if v is None or v == '':
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def snapshot_time(path, rows=None):
    """取快照的「数据时点」。

    优先用 CSV 里的「时间」列（那是数据本身的时点，最准）；
    没有该列的源（板块 / 量能四指标）改用文件的写入时间。
    """
    if not path:
        return ''
    if rows:
        for r in rows:
            t = (r.get('时间') or '').strip()
            if t:
                return t
    try:
        return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(os.path.getmtime(path)))
    except OSError:
        return ''


def build_section(kind, title, prefix, limit, subtitle):
    """组装一个区域的展示数据。"""
    path = latest_csv(prefix)
    rows = read_csv(path)

    if kind == 'alerts':
        items = [{
            'rank': i,
            'code': r.get('代码', ''),
            'name': r.get('名称', ''),
            'board': r.get('板块', ''),
            'price': fnum(r.get('现价')),
            'chg': fnum(r.get('涨跌幅%')),
            'turnover': fnum(r.get('换手%')),
            'vr': fnum(r.get('量比(分时口径)')),
            'net': fnum(r.get('全单净额(万)')),
            'amount': fnum(r.get('成交额(亿)')),
            'flags': [],
        } for i, r in enumerate(rows[:limit], 1)]
    elif kind == 'surge':
        items = [{
            'rank': i,
            'code': r.get('代码', ''),
            'name': r.get('名称', ''),
            'board': r.get('板块', ''),
            'price': fnum(r.get('现价')),
            'base_price': fnum(r.get('基准价')),
            'base_label': r.get('基准时刻', ''),
            'chg5': fnum(r.get('5分钟涨幅%')),
            'chg': fnum(r.get('当日涨幅%')),
            'amt5': fnum(r.get('5分钟成交额(亿)')),
            'amount': fnum(r.get('当日成交额(亿)')),
            'turnover': fnum(r.get('换手%')),
            'net': fnum(r.get('全单净额(万)')),
            'net_ratio': fnum(r.get('净额占成交额%')),
            'flags': [],
        } for i, r in enumerate(rows[:limit], 1)]
    elif kind == 'turnover':
        items = [{
            'rank': i,
            'code': r.get('代码', ''),
            'name': r.get('名称', ''),
            'board': r.get('板块', ''),
            'price': fnum(r.get('现价')),
            'chg': fnum(r.get('涨跌幅%')),
            'bar_vol': fnum(r.get('5分钟量(手)')),
            'bar_ratio': fnum(r.get('5分钟量占昨量%')),
            'prev_vol': fnum(r.get('昨日全天量(手)')),
            'ratio': fnum(r.get('换手倍数%')),
            'turnover': fnum(r.get('换手%')),
            'flags': [],
        } for i, r in enumerate(rows[:limit], 1)]
    elif kind == 'flow':
        items = [{
            'rank': i,
            'code': r.get('代码', ''),
            'name': r.get('名称', ''),
            'board': r.get('板块', ''),
            'price': fnum(r.get('现价')),
            'chg': fnum(r.get('涨跌幅%')),
            'turnover': fnum(r.get('换手%')),
            'net': fnum(r.get('全单净额(万)')),
            'net_ratio': fnum(r.get('净额占成交额%')),
            'xlarge': fnum(r.get('超大单净额(万)')),
            'amount': fnum(r.get('成交额(亿)')),
            'flags': [],
        } for i, r in enumerate(rows[:limit], 1)]
    elif kind == 'vr_four':
        items = [{
            'rank': i,
            'code': r.get('代码', ''),
            'name': r.get('名称', ''),
            'board': r.get('板块', ''),
            'price': fnum(r.get('现价')),
            'chg': fnum(r.get('涨跌幅%')),
            'vr_amt': fnum(r.get('放量倍数')),
            'vr_vol': fnum(r.get('量占昨量比%')),
            'turnover': fnum(r.get('换手率%')),
            'turn_prog': fnum(r.get('换手进度%')),
            'hit': fnum(r.get('命中指标数'), 0),
            'hit_names': r.get('命中的指标', ''),
            'flags': [],
        } for i, r in enumerate(rows[:limit], 1)]
    else:   # sector
        # 板块快照是「每个板块一行」的全量表，按类别分段取净流入/净流出。
        # 同一类别内再分「净流入 / 净流出」两段，段首给一行分隔标记，
        # 否则三类板块连在一起看不出边界。
        by_cat = {}
        for r in rows:
            by_cat.setdefault(r.get('类别', ''), []).append(r)
        items = []
        for cat in ('行业板块', '概念板块', '地域板块'):
            seg = by_cat.get(cat) or []
            if not seg:
                continue
            inflow = sorted([x for x in seg if (fnum(x.get('主力净流入(亿)')) or 0) > 0],
                            key=lambda x: -(fnum(x.get('主力净流入(亿)')) or 0))
            outflow = sorted([x for x in seg if (fnum(x.get('主力净流入(亿)')) or 0) < 0],
                             key=lambda x: (fnum(x.get('主力净流入(亿)')) or 0))
            half = max(1, limit // 2)
            seq = 0
            for tag, group in (('净流入', inflow[:half]), ('净流出', outflow[:half])):
                if not group:
                    continue
                items.append({
                    'rank': 0, 'group': '%s · %s' % (cat, tag),
                    'code': '', 'name': '', 'board': '',
                    'chg': None, 'net': None, 'net_ratio': None,
                    'amount': None, 'turnover': None,
                    'leader': '', 'leader_chg': None, 'flags': [cat],
                })
                for r in group:
                    seq += 1
                    items.append({
                        'rank': seq,
                        'code': '',
                        'name': r.get('板块', ''),
                        'board': cat[:2],
                        'chg': fnum(r.get('涨跌幅%')),
                        'net': fnum(r.get('主力净流入(亿)')),
                        'net_ratio': fnum(r.get('净流入占成交额%')),
                        'amount': fnum(r.get('成交额(亿)')),
                        'turnover': fnum(r.get('换手%')),
                        'leader': r.get('领涨股', ''),
                        'leader_chg': fnum(r.get('领涨股涨幅%')),
                        'flags': [cat],
                    })

    return {
        'kind': kind,
        'title': title,
        'subtitle': subtitle,
        'count': sum(1 for x in items if x.get('rank')),
        'snapshot_time': snapshot_time(path, rows),
        'items': items,
    }


def build_digest(limit=16):
    """异动汇总：读 alert_digest 的最新推送名单（跨路合并）。

    文件落在 digest/ 目录（alert_digest 的 --out-dir），
    正文前半段是「新进榜 N 只：」+ 每行「代码 名称 ← 来源1/来源2」。
    """
    files = glob.glob(os.path.join(SNAP_DIR, 'digest', 'alert_digest_*.txt'))
    if not files:
        return {'kind': 'digest', 'title': '异动汇总',
                'subtitle': '各路监控的跨路合并清单',
                'count': 0, 'snapshot_time': '', 'items': []}
    path = max(files, key=os.path.getmtime)
    items = []
    in_fresh = False
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.rstrip('\n')
            if not line.strip():
                continue
            if line.startswith('新进榜'):
                in_fresh = True
                continue
            if not in_fresh:
                continue
            # 行格式：「 002017 东信和平 ← 全市场异动/资金流入」
            if '←' not in line:
                continue
            head, _, tail = line.partition('←')
            parts = head.split()
            if len(parts) < 2:
                continue
            items.append({
                'rank': len(items) + 1,
                'code': parts[0],
                'name': parts[1],
                'flags': [x for x in tail.split('/') if x],
                'raw': line.strip(),
            })
            if len(items) >= limit:
                break
    return {
        'kind': 'digest',
        'title': '异动汇总',
        'subtitle': '各路监控的跨路合并清单',
        'count': len(items),
        'snapshot_time': snapshot_time(path),
        'items': items,
    }


def collect():
    """汇总所有区域的数据。"""
    sections = [build_section(*s) for s in SECTIONS]
    sections.append(build_digest())
    return {
        'server_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'sections': sections,
    }


def collect_one(kind):
    """只取一个区域的数据（独立页面用）。

    kind 为区域种类（alerts / surge / ...）或 digest。

    <b>只覆盖有 CSV 快照的源</b>：时序库里的榜单（如炸板）走
    collect_one_db。两者由路由择一调用。
    """
    for s in SECTIONS:
        if s[0] == kind:
            return build_section(*s)
    if kind == 'digest':
        return build_digest()
    if kind == 'orderbook':
        return build_orderbook()
    if kind == 'auction':
        return build_auction()
    if kind == 'chanlun':
        return build_chanlun()
    return None


# ──────────────────────────────────────────────
#  时序库读取（迭代呈现的数据源）

# 各榜单的落库种类 → 展示名与行字段映射
DB_KINDS = {
    'alerts': '全市场异动',
    'surge': '急拉榜',
    'turnover': '5 分钟量榜',
    'flow': '资金流入',
    'vr_four': '量能四指标',
    'sector': '板块资金',
    'zb': '涨停炸板',
}

# 独立数据库的数据源（不走时序库，直接查各自的库）
ORDERBOOK_DB = os.path.join(SNAP_DIR, 'orderbook.db')
CHANLUN_DB = os.path.join(SNAP_DIR, 'chanlun.db')


def _query_db(db_path, sql, args=()):
    """查独立数据库（每次开短连接，见 board_store 的说明）。"""
    if not os.path.exists(db_path):
        return []
    try:
        c = sqlite3.connect(db_path, timeout=15)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA busy_timeout=15000')
        try:
            return [dict(r) for r in c.execute(sql, args).fetchall()]
        finally:
            c.close()
    except Exception:
        return []


def build_orderbook(limit=20):
    """盘口数据：最新一轮的五档盘口快照。

    按<b>成交额</b>排序：成交额大的票盘口数据才有参考价值，
    而按卖一量排会让 ST / 停牌股霸榜（它们买盘全 0、卖一挂着几百万手，
    委比恒为 -100%，占了前 12 名却毫无信息量）。

    <b>取最新一轮</b>时直接按 ts 取，不用「每只票的 max(ts)」自连接：
    后者要在 500 万行上做 group by，实测 6.8 秒，
    而前端 15 秒轮询一次会拖垮整个看板。
    """
    rows = _query_db(ORDERBOOK_DB, """
        select d.* from depth_snapshot d
        where d.ts = (select max(ts) from depth_snapshot
                      where trade_date = (select max(trade_date) from depth_snapshot))
        order by d.amount desc
        limit ?""", (limit,))
    items = []
    for r in rows:
        bid = sum(r.get('bid%d_vol' % i) or 0 for i in range(1, 6))
        ask = sum(r.get('ask%d_vol' % i) or 0 for i in range(1, 6))
        total = bid + ask
        items.append({
            'rank': len(items) + 1,
            'code': r.get('code', ''),
            'name': r.get('name', ''),
            'board': r.get('board', ''),
            'price': r.get('price'),
            'chg': r.get('chg'),
            'turnover': r.get('turnover'),
            'amount': r.get('amount'),
            'bid_vol': bid,
            'ask_vol': ask,
            # 委比 = (买盘 - 卖盘) / (买盘 + 卖盘) × 100
            'bid_ratio': round((bid - ask) / total * 100, 2) if total else None,
            'ts': r.get('ts', ''),
            'flags': [],
        })
    ts = items[0]['ts'] if items else ''
    return {
        'kind': 'orderbook',
        'title': '盘口快照',
        'subtitle': '最新一轮五档盘口（按成交额排序）',
        'count': len(items),
        'snapshot_time': ts,
        'items': items,
    }


def build_auction(limit=20):
    """集合竞价：当日 09:15~09:25 的撤单率排行。

    撤单率 = (9:25 竞价量 - 9:20 竞价量) / 9:20 竞价量，
    撤单率极端 = 竞价阶段挂单被大量撤走，开盘往往有剧烈波动。
    """
    rows = _query_db(ORDERBOOK_DB, """
        select * from auction_summary
        where trade_date = (select max(trade_date) from auction_summary)
          and withdraw_pct is not null
        order by abs(withdraw_pct) desc
        limit ?""", (limit,))
    items = []
    for r in rows:
        items.append({
            'rank': len(items) + 1,
            'code': r.get('code', ''),
            'name': r.get('name', ''),
            'board': '',
            'price': r.get('price_0925'),
            'chg': r.get('chg_0925'),
            'turnover': None,
            'amount': None,
            'net': None,
            'withdraw_pct': r.get('withdraw_pct'),
            'vol_0915': r.get('vol_0915'),
            'vol_0920': r.get('vol_0920'),
            'vol_0925': r.get('vol_0925'),
            'price_0915': r.get('price_0915'),
            'price_0920': r.get('price_0920'),
            'tick_count': r.get('tick_count'),
            'ts': r.get('ts', ''),
            'flags': [],
        })
    ts = items[0]['ts'] if items else ''
    return {
        'kind': 'auction',
        'title': '集合竞价',
        'subtitle': '当日 09:15~09:25 撤单率排行',
        'count': len(items),
        'snapshot_time': ts,
        'items': items,
    }


def build_chanlun(limit=20):
    """缠论背驰：当日命中的标的。

    只取<b>真正完成</b>的背驰：
      · completed_divergence 非空<b>且不为 '-'</b> —— '-' 表示本周期没识别出背驰，
        缠论监控自己写库时用 '-' 占位，SQL 的 IS NOT NULL 判断不了。
      · 力度比（@ 后的数）必须 &gt; 0 —— '@0.00' 是退化值，
        力度比为 0 等于没有背驰力度，不该上榜。
    """
    rows = _query_db(CHANLUN_DB, """
        select s.* from chanlun_scan s
        join (select code, period, max(ts) as ts from chanlun_scan
              where trade_date = (select max(trade_date) from chanlun_scan)
              group by code, period) m
          on m.code = s.code and m.period = s.period and m.ts = s.ts
        where s.trade_date = (select max(trade_date) from chanlun_scan)
          and s.completed_divergence is not null
          and s.completed_divergence <> '-'
          and cast(substr(s.completed_divergence, instr(s.completed_divergence, '@') + 1) as real) > 0
        order by s.bi_pct desc
        limit ?""", (limit,))
    items = []
    for r in rows:
        items.append({
            'rank': len(items) + 1,
            'code': r.get('code', ''),
            'name': r.get('name', ''),
            'board': r.get('period', ''),
            'price': r.get('close'),
            'chg': r.get('chg'),
            'turnover': r.get('turnover'),
            'amount': r.get('amount'),
            'net': r.get('net'),
            'bi_pct': r.get('bi_pct'),
            'divergence': r.get('completed_divergence', ''),
            'bi_dir': r.get('bi_dir', ''),
            'ts': r.get('ts', ''),
            'flags': [r.get('period', '')],
        })
    ts = items[0]['ts'] if items else ''
    return {
        'kind': 'chanlun',
        'title': '缠论背驰',
        'subtitle': '当日已完成的背驰（按笔涨幅排序）',
        'count': len(items),
        'snapshot_time': ts,
        'items': items,
    }


def _row_payload(r):
    """把落库的一行还原成结构化数据。

    payload 里存的是各监控的原生字段（英文键），这里统一成
    看板用的中文字段名，便于前端一套代码渲染所有榜单。
    """
    try:
        p = json.loads(r.get('payload') or '{}')
    except Exception:
        p = {}

    def g(*keys):
        for k in keys:
            v = p.get(k)
            if v is not None and v != '':
                return v
        return None

    def gy(*keys):
        """取金额并统一换算成「元」。

        必须按<b>实际命中的那个键</b>决定倍数：英文键（net / amount）
        的值已是「元」，中文键的值带单位（万 / 亿）。故先定位命中键，
        再按该键的倍数换算。
        """
        for k in keys:
            v = p.get(k)
            if v is None or v == '':
                continue
            n = fnum(v)
            if n is None:
                return None
            return n * AMOUNT_SCALE.get(k, 1.0)
        return None

    code = g('code', '代码') or r.get('code') or ''
    name = g('name', '名称') or r.get('name') or ''
    board = g('board', '板块', '类别') or r.get('board') or ''
    out = {
        'rank': r.get('rank'),
        'code': code,
        'name': name or board,
        'board': board,
        'price': fnum(g('price', '现价')),
        'chg': fnum(g('chg', '涨跌幅%', '当日涨幅%')),
        'turnover': fnum(g('turnover', '换手%', '换手率%')),
        # 金额一律换算成「元」，前端只管显示
        'net': gy('net', '全单净额(元)', '全单净额(万)', '主力净流入(亿)'),
        'net_ratio': fnum(g('net_ratio', '净额占成交额%', '净流入占成交额%')),
        'amount': gy('amount', '成交额(亿)'),
        'vr': fnum(g('vr', '量比(分时口径)')),
        'turn_prog': fnum(g('turn_prog', '换手进度%')),
        'flags': [],
    }
    # 各源的特有指标
    out['chg5'] = fnum(g('chg5', '5分钟涨幅%'))
    out['base_price'] = fnum(g('base_price', '基准价'))
    out['base_label'] = g('base_label', '基准时刻') or ''
    out['amt5'] = gy('amt5', '5分钟成交额(亿)')
    out['bar_vol'] = fnum(g('bar_vol', '5分钟量(手)'))
    out['bar_ratio'] = fnum(g('bar_ratio', '5分钟量占昨量%', '量占昨量比%'))
    out['prev_vol'] = fnum(g('prev_vol', '昨日全天量(手)'))
    out['ratio'] = fnum(g('ratio', '换手倍数%'))
    out['xlarge'] = gy('xlarge_net', 'xlarge', '超大单净额(万)', '超大单(万)')
    out['vr_amt'] = fnum(g('vr_amt', '放量倍数'))
    out['vr_vol'] = fnum(g('vr_vol', '量占昨量比%'))
    out['hit'] = fnum(g('hit_count', '命中指标数'))
    out['hit_names'] = g('hit_names', '命中的指标') or ''
    # 板块榜没有「代码」，用板块名作标识；领涨股单独取
    out['leader'] = g('leader', '领涨股') or ''
    out['leader_chg'] = fnum(g('leader_chg', '领涨股涨幅%'))
    # 炸板榜：距涨停多少、涨停价、最高价
    out['broke_pct'] = fnum(g('broke_pct', '距涨停%'))
    out['limit_price'] = fnum(g('limit_price', '涨停价'))
    out['limit_pct'] = fnum(g('limit_pct'))
    out['high'] = fnum(g('high', '最高价'))
    out['low'] = fnum(g('low', '最低价'))
    out['prev_close'] = fnum(g('prev_close', '昨收'))
    return out


# 落库形态的金额单位：实时写入用「元」（英文键），
# CSV 回填用「万」或「亿」（中文键，列名带单位）
AMOUNT_SCALE = {
    '全单净额(万)': 1e4,
    '超大单(万)': 1e4,
    '超大单净额(万)': 1e4,
    '主力净流入(亿)': 1e8,
    '成交额(亿)': 1e8,
    '5分钟成交额(亿)': 1e8,
    # 「全单净额(元)」已是元，无需换算；列出以示明确
    '全单净额(元)': 1.0,
}


def build_section_db(store, kind, limit=20, rounds=6):
    """从时序库取一个榜单的最近若干轮。

    返回 {'kind','title','rounds':[{'batch_id','ts','items':[...]}, ...]}，
    轮次按时间倒序（最新在前）。前端据此做迭代呈现：
    每次刷新把新出现的那一轮追加到列表里，并标上时间戳。
    """
    title = DB_KINDS.get(kind, kind)
    out = {
        'kind': kind,
        'title': title,
        'subtitle': PAGE_DESC.get(kind, ''),
        'count': 0,
        'snapshot_time': '',
        'items': [],
        'rounds': [],
    }
    if store is None:
        return out
    data = store.rounds(kind, rounds)
    for b in data:
        items = [_row_payload(r) for r in b['rows'][:limit]]
        if not out['snapshot_time']:
            out['snapshot_time'] = b['ts']
        out['rounds'].append({
            'batch_id': b['batch_id'],
            'ts': b['ts'],
            'count': len(items),
            'items': items,
        })
    if out['rounds']:
        out['items'] = out['rounds'][0]['items']
        out['count'] = out['rounds'][0]['count']
    return out


def collect_db(store, rounds=6):
    """取全部区域的数据（主页与总览用）。"""
    sections = []
    for kind in DB_KINDS:
        sections.append(build_section_db(store, kind, rounds=rounds))
    # 独立数据库的三个源（盘口 / 集合竞价 / 缠论），不走时序库
    sections.append(build_orderbook())
    sections.append(build_auction())
    sections.append(build_chanlun())
    # 异动汇总是各路榜单的合并结果，不在时序库里（它由 alert_digest 落 txt）
    sections.append(build_digest())
    return {
        'server_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'sections': sections,
    }


def collect_one_db(store, kind, rounds=6):
    """取单个区域的数据（独立页面用）。"""
    if kind == 'digest':
        return build_digest()
    if kind == 'orderbook':
        return build_orderbook()
    if kind == 'auction':
        return build_auction()
    if kind == 'chanlun':
        return build_chanlun()
    if kind not in DB_KINDS:
        return None
    return build_section_db(store, kind, rounds=rounds)


def section_catalog():
    """主页用的目录：每个监控的种类、名称、简介与独立页地址。"""
    out = []
    for kind, title, _prefix, _limit, subtitle in SECTIONS:
        out.append({
            'kind': kind,
            'title': title,
            'subtitle': subtitle,
            'desc': PAGE_DESC.get(kind, ''),
            'url': '/m/%s' % kind,
        })
    # 只在时序库里、不在 SECTIONS 里的榜单（如涨停炸板）
    for kind, title in DB_KINDS.items():
        if any(s[0] == kind for s in SECTIONS):
            continue
        out.append({
            'kind': kind,
            'title': title,
            'subtitle': PAGE_DESC.get(kind, ''),
            'desc': PAGE_DESC.get(kind, ''),
            'url': '/m/%s' % kind,
        })
    # 独立数据库的三个源
    for kind, title, subtitle in (
            ('orderbook', '盘口快照', '最新一轮五档盘口（按成交额排序）'),
            ('auction', '集合竞价', '当日 09:15~09:25 撤单率排行'),
            ('chanlun', '缠论背驰', '当日已完成的背驰（按笔涨幅排序）')):
        out.append({
            'kind': kind,
            'title': title,
            'subtitle': subtitle,
            'desc': PAGE_DESC.get(kind, ''),
            'url': '/m/%s' % kind,
        })
    out.append({
        'kind': 'digest',
        'title': '异动汇总',
        'subtitle': '各路监控的跨路合并清单',
        'desc': PAGE_DESC.get('digest', ''),
        'url': '/m/digest',
    })
    return out


def read_html(refresh=15, path=HTML_PATH):
    """读页面（每次请求都重读，便于改完刷新即生效）。

    把 --refresh 写进页面，前端用它作为默认轮询间隔，
    这样命令行改一次间隔，页面上的默认值也跟着变。
    """
    with open(path, encoding='utf-8') as f:
        html = f.read()
    html = html.replace('__DEFAULT_REFRESH__', str(refresh))
    return html


# 统计 /api/data 的请求次数（用于自检页面的自动刷新是否在跑）
REQ_COUNT = {'data': 0}

# 服务端配置的默认刷新间隔（秒），由 --refresh 设定
DEFAULT_REFRESH = 15


class Handler(BaseHTTPRequestHandler):
    server_version = 'HikyuuMonitorDashboard/1.0'

    # 由 main() 注入的全局认证器
    auth = None
    # 由 main() 注入的榜单时序库（读多轮数据用）
    store = None
    # 待下发的会话 Cookie（由 _authorized 设置，_send 统一写出）
    _pending_cookie = None

    def log_message(self, fmt, *args):
        """不写 stderr（launchd 下会刷日志）。"""
        pass

    def _send(self, code, body, ctype):
        data = body if isinstance(body, bytes) else body.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        if self._pending_cookie:
            self.send_header('Set-Cookie', self._pending_cookie)
            self._pending_cookie = None
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _unauthorized(self, msg):
        """401 响应：带 WWW-Authenticate 头，浏览器会弹出登录框。

        注意：HTTP 头只能�� latin-1 编码，realm 里放中文会抛
        UnicodeEncodeError（头里的非 ASCII 字符浏览器也不认），故用英文。
        """
        body = ('<!DOCTYPE html><html><head><meta charset="utf-8">'
                '<title>需要认证</title></head><body style="font:14px/1.6 '
                '-apple-system,sans-serif;padding:40px;color:#c9d1d9;'
                'background:#0d1117">'
                '<h2>需要账号密码</h2><p>%s</p>'
                '<p style="color:#8b949e">请在弹出的登录框中输入账号密码；'
                '或在 URL 后加 ?u=用户名&amp;p=密码</p>'
                '</body></html>' % msg)
        data = body.encode('utf-8')
        self.send_response(401)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('WWW-Authenticate', 'Basic realm="Hikyuu Dashboard"')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _authorized(self):
        """校验请求是否通过认证。

        凭据来源（按优先级）：
          1. Authorization 头（浏览器登录框 / curl -u）
          2. URL 查询参数 u=用户名&p=密码（手机浏览器不方便弹框时用）

        <b>参数登录会下发 Cookie</b>：手机 Safari 对 Basic Auth 弹框支持不佳，
        用 ?u=&p= 访问一次后，服务端回一个会话 Cookie，
        之后的请求（含页内 fetch 的自动刷新）都靠 Cookie 免密，
        不必每次都带参数。
        """
        guard = self.auth
        if guard is None or not guard.enabled:
            return True, ''

        # Cookie 优先（参数登录后由浏览器自动带上）
        cookie_user, cookie_token = self._read_session_cookie()
        if cookie_token:
            ok = guard.check_token(cookie_user, cookie_token)
            if ok:
                return True, ''

        user, pwd = parse_basic_auth(self.headers.get('Authorization'))
        from_url = False
        if user is None:
            # 退回到 URL 参数
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            user = (q.get('u') or [None])[0]
            pwd = (q.get('p') or [None])[0]
            from_url = user is not None

        ip = self.client_address[0] if self.client_address else '-'
        ok, msg = guard.check(ip, user, pwd)
        if ok and from_url:
            # 参数登录成功：下发会话 Cookie，让后续请求免带参数
            token = guard.new_session(user)
            self._set_session_cookie(user, token)
        return ok, msg

    def _read_session_cookie(self):
        """从 Cookie 头里取出会话信息。"""
        raw = self.headers.get('Cookie') or ''
        for part in raw.split(';'):
            k, _, v = part.strip().partition('=')
            if k == SESSION_COOKIE:
                user, _, token = v.partition(':')
                return user, token
        return None, None

    def _set_session_cookie(self, user, token):
        """下发会话 Cookie（HttpOnly，SameSite=Lax）。"""
        self._pending_cookie = '%s=%s:%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Lax' % (
            SESSION_COOKIE, quote(user, safe=''), quote(token, safe=''),
            SESSION_TTL_SECONDS)

    def do_GET(self):
        path = self.path.split('?')[0]
        # 健康检查不参与认证（只回 ok 与时间，不泄露任何数据）
        if path == '/api/health':
            self._send(200, json.dumps({
                'ok': True,
                'time': datetime.now().strftime('%H:%M:%S'),
                'data_requests': REQ_COUNT['data'],
                'auth': bool(self.auth and self.auth.enabled),
            }), 'application/json; charset=utf-8')
            return

        ok, msg = self._authorized()
        if not ok:
            self._unauthorized(msg)
            return

        if path in ('/', '/index.html', '/m'):
            self._send(200, read_html(DEFAULT_REFRESH, HOME_PATH),
                       'text/html; charset=utf-8')
        elif path.startswith('/m/'):
            # 独立监控页：/m/<种类>
            kind = path[3:].strip('/')
            # 用时序库版判定（有库优先），它认全部的榜单种类；
            # 纯 CSV 版只覆盖 SECTIONS 里那几个，炸板等只在时序库里的会 404
            known = (collect_one_db(self.store, kind) if self.store
                     else collect_one(kind))
            if known is None:
                self._send(404, 'not found', 'text/plain; charset=utf-8')
                return
            self._send(200, read_html(DEFAULT_REFRESH), 'text/html; charset=utf-8')
        elif path == '/api/data':
            REQ_COUNT['data'] += 1
            try:
                # 有时序库就读库（可回看多轮），否则回退到读 CSV 快照
                data = collect_db(self.store) if self.store else collect()
                self._send(200, json.dumps(data, ensure_ascii=False),
                           'application/json; charset=utf-8')
            except Exception as e:
                self._send(500, json.dumps({'error': str(e)}, ensure_ascii=False),
                           'application/json; charset=utf-8')
        elif path.startswith('/api/section/'):
            # 单个区域的数据（独立页面轮询用）
            kind = path[len('/api/section/'):].strip('/')
            sec = collect_one_db(self.store, kind) if self.store else collect_one(kind)
            if sec is None:
                self._send(404, json.dumps({'error': 'unknown section'}),
                           'application/json; charset=utf-8')
                return
            REQ_COUNT['data'] += 1
            try:
                self._send(200, json.dumps({
                    'server_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                    'section': sec,
                }, ensure_ascii=False), 'application/json; charset=utf-8')
            except Exception as e:
                self._send(500, json.dumps({'error': str(e)}, ensure_ascii=False),
                           'application/json; charset=utf-8')
        elif path == '/api/catalog':
            # 主页的监控目录
            try:
                self._send(200, json.dumps({
                    'server_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                    'sections': section_catalog(),
                }, ensure_ascii=False), 'application/json; charset=utf-8')
            except Exception as e:
                self._send(500, json.dumps({'error': str(e)}, ensure_ascii=False),
                           'application/json; charset=utf-8')
        else:
            self._send(404, 'not found', 'text/plain; charset=utf-8')


def main():
    ap = argparse.ArgumentParser(description='盘中监控实时看板')
    ap.add_argument('--port', type=int, default=8877, help='监听端口')
    ap.add_argument('--host', default='127.0.0.1',
                    help='监听地址（0.0.0.0 = 局域网可访问，需配账号密码）')
    ap.add_argument('--refresh', type=int, default=15,
                    help='前端刷新间隔（秒，写入页面）')
    ap.add_argument('--auth', default='',
                    help='账号密码文件路径（默认 ~/.hikyuu/dashboard_auth.json）')
    ap.add_argument('--init-auth', action='store_true',
                    help='生成账号密码文件并退出')
    ap.add_argument('--user', default='hikyuu', help='--init-auth 时的用户名')
    ap.add_argument('--password', default='',
                    help='--init-auth 时的密码（不传则随机生成）')
    ap.add_argument('--once', action='store_true', help='只打印一次数据（自检）')
    ap.add_argument('--board-db', default=BOARD_DB,
                    help='榜单时序库路径（sqlite），用于回看多轮数据')
    ap.add_argument('--rounds', type=int, default=6,
                    help='每个榜单回看多少轮（迭代呈现的轮数）')
    ap.add_argument('--purge-days', type=int, default=90,
                    help='保留多少天的历史（0 = 不清理）')
    args = ap.parse_args()

    global DEFAULT_REFRESH
    DEFAULT_REFRESH = args.refresh

    auth_path = args.auth or DEFAULT_AUTH_FILE

    if args.init_auth:
        pwd = init_auth(auth_path, args.user, args.password or None)
        print('已生成账号密码文件：%s' % auth_path)
        print('  用户名：%s' % args.user)
        print('  密码：  %s' % pwd)
        print()
        print('手机访问：http://<本机局域网IP>:%d/?u=%s&p=%s'
              % (args.port, args.user, pwd))
        return

    # 时序库：各监控每轮都往里写，这里读出来做迭代呈现
    store = BoardStore(args.board_db) if args.board_db else None
    if store and store.conn:
        print('榜单时序库：%s（可用，回看 %d 轮）' % (args.board_db, args.rounds))
        # 库会一直涨（一天几百万行），定期清掉太老的历史
        if args.purge_days:
            n = store.purge(args.purge_days)
            if n:
                print('  已清理 %d 个超过 %d 天的历史批次'
                      % (n, args.purge_days))
    else:
        store = None
        print('榜单时序库：%s（不可用，回退到读 CSV 快照）' % args.board_db)

    if args.once:
        data = collect_db(store, rounds=args.rounds) if store else collect()
        for s in data['sections']:
            print('=== %s（%s）%d 条  快照 %s' % (
                s['title'], s['subtitle'], s['count'], s['snapshot_time']))
            for it in s['items'][:5]:
                print('   ', json.dumps(it, ensure_ascii=False))
            if s.get('rounds'):
                print('    历史轮次：%s' % ' | '.join(r['ts'][11:] for r in s['rounds']))
        return

    if not os.path.exists(HTML_PATH):
        print('看板页面不存在：%s' % HTML_PATH)
        sys.exit(1)
    if not os.path.exists(HOME_PATH):
        print('主页文件不存在：%s' % HOME_PATH)
        sys.exit(1)

    # 启动前自检：能否读到快照
    data = collect_db(store, rounds=args.rounds) if store else collect()
    total = sum(s['count'] for s in data['sections'])
    print('数据自检：%d 个区域，共 %d 条' % (len(data['sections']), total))
    for s in data['sections']:
        print('  %-12s %3d 条  快照 %s' % (
            s['title'], s['count'], s['snapshot_time'] or '-'))

    # 对外监听必须配账号密码：否则同网段任何设备都能看到盘口数据
    Handler.auth = AuthGuard(auth_path)
    Handler.store = store
    if args.host in ('0.0.0.0', '::'):
        if not Handler.auth.enabled:
            print()
            print('拒绝启动：监听 %s 会让同网段任意设备访问盘口数据，' % args.host)
            print('必须先配置账号密码：')
            print('  python3 %s --init-auth --user 你的用户名'
                  % os.path.basename(__file__))
            sys.exit(1)
        print()
        print('访问控制： 已启用（账号 %s）' % Handler.auth.cred[0])

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print()
    print('看板已启动： http://%s:%d' % (args.host, args.port))
    if args.host in ('0.0.0.0', '::'):
        print('局域网访问： http://<本机局域网IP>:%d/（会提示输入账号密码）'
              % args.port)
    print('数据源：%s' % SNAP_DIR)
    print('刷新间隔：%d 秒' % args.refresh)
    print('停止： Ctrl-C')
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print('\n已停止')
    finally:
        httpd.server_close()


if __name__ == '__main__':
    main()
