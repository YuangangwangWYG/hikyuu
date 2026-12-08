# -*- coding: utf-8 -*-
"""个股实时换手率与资金流入流出监控。

数据源（实测 2026-12-07，选源结论）：

  新浪 MoneyFlow.ssl_bkzj_ssggzj   <b>主源</b>。单请求取全市场 6457 只，
                                    1.03~1.26 秒，连续调用零失败。
                                    换手率（万分比）+ 全单净额 + 超大单净额。
  新浪 hq.sinajs.cn                实时行情，用于校验涨跌幅与价格。

  东财 ulist.np / daykline          <b>副源</b>，提供新浪没有的<b>主力五档</b>
                                    （超大/大/中/小单）与各自占比。
                                    ulist 单请求上限 800 只（900 起返回非 JSON），
                                    全市场 5580 只需 7 批、4.4~5.7 秒。
                                    实测东财限流是<b>按 IP 与路径的配额</b>：
                                    ulist 连���约 20~30 次后开始限流，
                                    但 daykline 入口仍可用（8/8 稳定，单只 0.056 秒），
                                    且该限流<b>不影响新浪</b>。

<b>口径注意</b>：两个源的「资金流」不是同一口径，数值不可直接混用。
  新浪 netamount  = 全单净额（流入−流出，含全部单档）
  东财 f62        = 主力净额（超大单 + 大单）
  实测同一只票两者差异很大（华胜天成：新浪 −4.62 亿 vs 东财 −24.29 亿），
  因为「主力」只统计大资金，与全单口径本就不同。
  新浪 r3_net（所谓大单）实测 p99 仅 0.11 亿、|值|>1 亿的为 0 只，
  且 |net − r0 − r3| / |net| 中位数 0.31，<b>该字段不可信</b>，已不采用。

用法：
    # 查单只（实时换手率 + 资金流）
    python3 stock_realtime.py 600410

    # 查多只
    python3 stock_realtime.py 600410,300308,688795

    # 持续监控并写入 CSV（每 10 秒一轮）
    python3 stock_realtime.py 600410,300308 --interval 10 --csv /tmp/stock_rt.csv

    # 输出 HTML 看板
    python3 stock_realtime.py 600410,300308 --interval 10 --html /tmp/stock_rt.html

    # 只用新浪（最快、最稳，单请求即可覆盖全市场）
    python3 stock_realtime.py 600410 --source sina
"""
import argparse
import csv
import json
import os
import sqlite3
import time
from datetime import datetime, time as dtime

import requests

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
STOCK_DB = os.path.join(DATA, 'stock.db')

H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
H_EM = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://quote.eastmoney.com/center/gridlist.html'}
H_EM_HIS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://data.eastmoney.com/zjlx/list.html'}

SNAPSHOT_URL = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                'MoneyFlow.ssl_bkzj_ssggzj?page=1&num=7000&sort=opendate&asc=0&daima=')
EM_HOST = 'https://push2.eastmoney.com'
EM_HIS_HOST = 'https://push2his.eastmoney.com'
EM_ULIST_URL = EM_HOST + '/api/qt/ulist.np/get'
HQ_URL = 'https://hq.sinajs.cn/list=%s'

# 东财字段
EM_FIELDS = ('f2,f3,f6,f8,f12,f14,f62,f66,f69,f72,f75,f78,f81,f84,f87,f184')
EM_BATCH_MAX = 800   # 实测 900 起返回非 JSON
BOARD_TYPES = (1, 8, 9)


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def em_secid(code):
    """东财市场前缀：沪市 1.，深市 0.。

    注意：前缀错了不会报错，只会让 f62（主力净额）返回 '-'。
    实测 920 段（北交所）必须用 0.，A 股则沪 1. 深 0.。
    """
    return ('1.' if code.startswith(('60', '68')) else '0.') + code


def sina_sym(code):
    return ('sh' if code.startswith(('60', '68')) else 'sz') + code


def load_meta(db_path=STOCK_DB, types=BOARD_TYPES):
    """A 股白名单与名称。"""
    try:
        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            'select code, name from Stock where type in (%s)'
            % ','.join(str(t) for t in types)).fetchall()
        conn.close()
        return {c: n for c, n in rows if c and len(c) == 6}
    except Exception:
        return {}


def _f(x, k, scale=1.0):
    try:
        return float(x.get(k, 0)) * scale
    except (TypeError, ValueError):
        return None


def _g(d, k):
    """东财用 '-' 表示缺失。"""
    v = d.get(k)
    if v is None or v == '-':
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def fetch_sina_snapshot(tries=3):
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
                        out[code] = dict(
                            source='sina', code=code, name=x.get('name'),
                            price=_f(x, 'trade'), chg=_f(x, 'changeratio', 100),
                            # turnover 为万分比（实测 382.326 → 3.823%）
                            turnover=_f(x, 'turnover', 0.01),
                            amount=_f(x, 'amount'),
                            net=_f(x, 'netamount'), net_ratio=_f(x, 'ratioamount', 100),
                            xlarge_net=_f(x, 'r0_net'), xlarge_ratio=_f(x, 'r0_ratio', 100),
                            in_amount=_f(x, 'inamount'), out_amount=_f(x, 'outamount'))
                    return out
        except Exception:
            pass
        time.sleep(0.6 * (i + 1))
    return {}


def fetch_em_batch(codes, tries=2):
    """东财 ulist 批量（单请求上限 800 只）。返回 dict[code] = dict。

    注：实测东财对高频请求会直接断开连接（RemoteDisconnected），
    连续调用约 20~30 次后开始限流，此时改用 fetch_em_fflow。
    """
    if not codes:
        return {}
    url = ('%s?secids=%s&fields=%s&fltt=2&invt=2'
           % (EM_ULIST_URL, ','.join(em_secid(c) for c in codes), EM_FIELDS))
    for i in range(tries):
        try:
            r = requests.get(url, headers=H_EM, timeout=25)
            if r.status_code == 200:
                d = r.json()
                diff = (d.get('data') or {}).get('diff') or []
                if isinstance(diff, dict):
                    diff = list(diff.values())
                out = {}
                for x in diff:
                    code = x.get('f12')
                    if not code:
                        continue
                    out[code] = dict(
                        source='eastmoney', code=code, name=x.get('f14'),
                        price=_g(x, 'f2'), chg=_g(x, 'f3'), amount=_g(x, 'f6'),
                        turnover=_g(x, 'f8'),
                        main_net=_g(x, 'f62'), main_ratio=_g(x, 'f184'),
                        xlarge_net=_g(x, 'f66'), xlarge_ratio=_g(x, 'f69'),
                        large_net=_g(x, 'f72'), large_ratio=_g(x, 'f75'),
                        medium_net=_g(x, 'f78'), medium_ratio=_g(x, 'f81'),
                        small_net=_g(x, 'f84'), small_ratio=_g(x, 'f87'))
                return out
        except Exception:
            pass
        if i < tries - 1:
            time.sleep(0.4 * (i + 1))
    return {}


def fetch_em_batch_quiet(codes):
    """fetch_em_batch 的静默版本：失败不触发重试开销，直接返回空。"""
    if not codes:
        return {}
    url = ('%s?secids=%s&fields=%s&fltt=2&invt=2'
           % (EM_ULIST_URL, ','.join(em_secid(c) for c in codes), EM_FIELDS))
    try:
        r = requests.get(url, headers=H_EM, timeout=20)
        if r.status_code != 200:
            return {}
        diff = (r.json().get('data') or {}).get('diff') or []
        if isinstance(diff, dict):
            diff = list(diff.values())
        out = {}
        for x in diff:
            code = x.get('f12')
            if not code:
                continue
            out[code] = dict(
                source='eastmoney', code=code, name=x.get('f14'),
                price=_g(x, 'f2'), chg=_g(x, 'f3'), amount=_g(x, 'f6'),
                turnover=_g(x, 'f8'),
                main_net=_g(x, 'f62'), main_ratio=_g(x, 'f184'),
                xlarge_net=_g(x, 'f66'), xlarge_ratio=_g(x, 'f69'),
                large_net=_g(x, 'f72'), large_ratio=_g(x, 'f75'),
                medium_net=_g(x, 'f78'), medium_ratio=_g(x, 'f81'),
                small_net=_g(x, 'f84'), small_ratio=_g(x, 'f87'))
        return out
    except Exception:
        return {}


def fetch_em_daykline(code):
    """东财 daykline 日线资金流（单只）。返回 dict 或 None。

    实测这是<b>最稳的主力资金流入口</b>：连续 10 次调用零失败，
    且在 ulist / fflow 被限流时仍然可用（限流是按 IP 与路径的配额）。

    字段顺序（实测验证）：f51=日期, f52=主力, f53=小单, f54=中单, f55=大单,
    f56=超大单, f57=主力占比, f58=小单占比, f59=中单占比, f60=大单占比,
    f61=超大单占比, f62=收盘价, f63=涨跌幅。
    其中 主力 = 超大单 + 大单（实测完全相等）。
    """
    secid = em_secid(code)
    url = ('%s/api/qt/stock/fflow/daykline/get?secid=%s'
           '&fields1=f1,f2,f3,f7'
           '&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65'
           '&lmt=1&klt=101' % (EM_HIS_HOST, secid))
    try:
        r = requests.get(url, headers=H_EM_HIS, timeout=15)
        if r.status_code != 200:
            return None
        node = (r.json().get('data') or {})
        klines = node.get('klines') or []
        if not klines:
            return None
        p = klines[-1].split(',')
        if len(p) < 13:
            return None

        def fv(i):
            try:
                return float(p[i])
            except (TypeError, ValueError):
                return None
        return dict(source='eastmoney', code=node.get('code') or code,
                    name=node.get('name'),
                    main_net=fv(1), small_net=fv(2), medium_net=fv(3),
                    large_net=fv(4), xlarge_net=fv(5),
                    main_ratio=fv(6), small_ratio=fv(7), medium_ratio=fv(8),
                    large_ratio=fv(9), xlarge_ratio=fv(10),
                    close=fv(11), chg=fv(12),
                    date=p[0])
    except Exception:
        return None


def fetch_em_daykline_batch(codes, workers=6):
    """并发调用 daykline 取多只的主力五档。返回 dict[code] = dict。"""
    import concurrent.futures as cf
    out = {}
    if not codes:
        return out
    with cf.ThreadPoolExecutor(workers) as ex:
        for rec in ex.map(fetch_em_daykline, codes):
            if rec and rec.get('code'):
                out[rec['code']] = rec
    return out


# 东财限流熔断：限流后进入长冷却，期间只用新浪（避免每轮白撞限流墙）
_em_blocked_until = 0.0
EM_COOLDOWN = 900.0


def fetch_em(codes, batch=EM_BATCH_MAX, pause=0.25):
    """东财资金流（ulist 批量优先，限流后降级 daykline）。返回 dict[code] = dict。

    选路依据（实测 2026-12-07）：
      ulist 批量   800 只/请求，全市场 5580 只需 7 批、4.4~5.7 秒，字段最全。
                    但连续调用约 20~30 次后开始限流。
      daykline 逐只 实测连续 10 次零失败、单只 0.056 秒，同样含主力五档与占比，
                    实测可在 ulist 被限流后继续使用一段时间。

    东财限流是<b>按 IP 的整体配额</b>（实测 ulist 与 daykline 会先后失效，
    持续超过 10 分钟），因此完全失效后进入 15 分钟冷却，
    期间<b>不再请求东财</b>，直接用新浪兜底——新浪不受东财限流影响。
    """
    global _em_blocked_until
    if time.time() < _em_blocked_until:
        return {}
    out = {}
    codes = list(codes)
    for i in range(0, len(codes), batch):
        part = fetch_em_batch_quiet(codes[i:i + batch])
        if not part:
            print('[提示] 东财 ulist 限流，改用 daykline 取主力五档'
                  '（新浪的换手率与全单净额不受影响）')
            merged = fetch_em_daykline_batch(codes)
            if not merged:
                _em_blocked_until = time.time() + EM_COOLDOWN
                print('[提示] 东财完全不可用，15 分钟内不再请求')
                return out
            merged.update(out)
            return merged
        out.update(part)
        if i + batch < len(codes):
            time.sleep(pause)
    return out


def fetch_hq(codes):
    """新浪实时行情（校验涨跌幅与价格）。"""
    if not codes:
        return {}
    syms = ','.join(sina_sym(c) for c in codes)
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
        out[sym[-6:]] = dict(price=now, prev_close=prev,
                             chg=((now / prev - 1) * 100) if prev > 0 else None,
                             amount=float(p[9]), vol=int(float(p[8])),
                             date=p[30], time=p[31])
    return out


def market_state(now=None):
    """当前市场状态。休市时快照数据会被冻结。"""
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


def build_row(code, meta, sina, em, hq):
    """合并三源为一行。缺失的源以 None 表示，不做臆造。"""
    s = sina.get(code) or {}
    e = em.get(code) or {}
    q = hq.get(code) or {}
    name = (meta.get(code) or s.get('name') or e.get('name') or '')
    row = dict(
        code=code, name=name, board=board_of(code),
        price=q.get('price') if q.get('price') else (s.get('price') or e.get('price')),
        chg=q.get('chg') if q.get('chg') is not None else s.get('chg'),
        amount=q.get('amount') if q.get('amount') else (s.get('amount') or e.get('amount')),
        # 换手率：新浪与东财实测差异 < 0.02%，优先取新浪
        turnover=s.get('turnover') if s.get('turnover') is not None else e.get('turnover'),
        # 新浪口径：全单净额
        net=s.get('net'), net_ratio=s.get('net_ratio'),
        xlarge_net=s.get('xlarge_net'), xlarge_ratio=s.get('xlarge_ratio'),
        in_amount=s.get('in_amount'), out_amount=s.get('out_amount'),
        # 东财口径：主力五档
        main_net=e.get('main_net'), main_ratio=e.get('main_ratio'),
        em_xlarge_net=e.get('xlarge_net'), em_xlarge_ratio=e.get('xlarge_ratio'),
        large_net=e.get('large_net'), large_ratio=e.get('large_ratio'),
        medium_net=e.get('medium_net'), medium_ratio=e.get('medium_ratio'),
        small_net=e.get('small_net'), small_ratio=e.get('small_ratio'),
        has_sina=bool(s), has_em=bool(e))
    return row


FIELDS = ['时间', '代码', '名称', '板块', '现价', '涨跌幅%', '成交额(亿)', '换手%',
          '新浪全单净额(万)', '净额占成交额%', '新浪超大单(万)',
          '东财主力净额(万)', '主力占比%', '东财超大单(万)', '东财大单(万)',
          '东财中单(万)', '东财小单(万)', '流入(亿)', '流出(亿)']


def _w(v, scale=1.0, digits=2):
    return '' if v is None else round(v * scale, digits)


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
                '现价': _w(r['price'], digits=2), '涨跌幅%': _w(r['chg'], digits=2),
                '成交额(亿)': _w(r['amount'], 1e-8, 3), '换手%': _w(r['turnover'], digits=3),
                '新浪全单净额(万)': _w(r['net'], 1e-4, 1),
                '净额占成交额%': _w(r['net_ratio'], digits=3),
                '新浪超大单(万)': _w(r['xlarge_net'], 1e-4, 1),
                '东财主力净额(万)': _w(r['main_net'], 1e-4, 1),
                '主力占比%': _w(r['main_ratio'], digits=3),
                '东财超大单(万)': _w(r['em_xlarge_net'], 1e-4, 1),
                '东财大单(万)': _w(r['large_net'], 1e-4, 1),
                '东财中单(万)': _w(r['medium_net'], 1e-4, 1),
                '东财小单(万)': _w(r['small_net'], 1e-4, 1),
                '流入(亿)': _w(r['in_amount'], 1e-8, 3),
                '流出(亿)': _w(r['out_amount'], 1e-8, 3)})


def _fmt(v, d=2):
    return '-' if v is None else '%+.*f' % (d, v)


def _cls(v):
    if v is None:
        return ''
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


def print_rows(rows):
    print('%-7s %-11s %-6s %8s %8s %10s %8s %12s %12s %10s' % (
        '代码', '名称', '板块', '现价', '涨跌%', '成交额(亿)', '换手%',
        '新浪全单(万)', '东财主力(万)', '主力占比%'))
    for r in rows:
        main = ('%+.0f' % (r['main_net'] / 1e4)) if r['main_net'] is not None else '-'
        print('%-7s %-11s %-6s %8.2f %8.2f %10.2f %8.2f %12s %12s %10s' % (
            r['code'], (r['name'] or '')[:10], r['board'],
            r['price'] or 0, r['chg'] or 0, (r['amount'] or 0) / 1e8,
            r['turnover'] or 0,
            _fmt((r['net'] or 0) / 1e4, 0), main,
            '%.2f' % r['main_ratio'] if r['main_ratio'] is not None else '-'))


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>个股实时换手与资金流</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:20px;font:13px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 4px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:10px 14px;margin-bottom:12px;
display:flex;flex-wrap:wrap;gap:4px 24px;font-size:12px}
.meta b{color:#57606a;font-weight:600;margin-right:5px}
.card{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px;margin-bottom:12px}
.card h2{font-size:15px;margin:0 0 10px;padding-left:8px;border-left:3px solid #0969da}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:10px}
table{border-collapse:collapse;width:100%;min-width:820px}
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
<h1>个股实时换手率与资金流入流出</h1>
<div class="meta">
<span><b>数据时点</b>__TIME__</span>
<span><b>状态</b>__STATUS__</span>
<span><b>标的数</b>__N__</span>
<span><b>数据源</b>新浪资金流快照 + 东财主力五档 + 新浪行情校验</span>
<span><b>本轮耗时</b>__EL__ 秒</span>
<span><b>主力五档</b>__EMSTATE__</span>
</div>
<div class="tbl"><table>
<thead><tr><th>代码</th><th>名称</th><th>板块</th><th>现价</th><th>涨跌%</th>
<th>成交额(亿)</th><th>换手%</th><th>新浪全单净额(万)</th><th>净额占成交额%</th>
<th>新浪超大单(万)</th><th>东财主力净额(万)</th><th>主力占比%</th>
<th>超大单(万)</th><th>大单(万)</th><th>中单(万)</th><th>小单(万)</th></tr></thead>
<tbody>__ROWS__</tbody></table></div>
<div class="note">
<b>口径说明</b><br>
1. 全部为<b>当日累计</b>值，盘中随时间递增。<br>
2. <b>换手率</b>：新浪口径（万分比），与东财实测差异 &lt; 0.02%。<br>
3. <b>新浪全单净额</b> = 流入 − 流出（含全部单档）；
   <b>东财主力净额</b> = 超大单 + 大单，只统计大资金。
   两者<b>口径不同、数值不可混用</b>（实测华胜天成：新浪 −4.62 亿 vs 东财 −24.29 亿）。<br>
4. 新浪的 r3_net（「大单」）字段经检验<b>不可信</b>（p99 仅 0.11 亿，
   |全单 − 超大 − 大|/|全单| 中位数 0.31），已不采用；大单请以东财为准。<br>
5. 数据源实测：新浪单请求全量 6457 只 1.03~1.26 秒，连续调用稳定；
   东财 ulist 单请求上限 800 只，全市场 5580 只需 7 批、4.4~5.7 秒，
   但连���约 20~30 次后限流（按 IP 与路径的配额），此时自动降级到 daykline
   入口（实测 8/8 稳定、单只 0.056 秒）。
   <b>东财列留空即表示该源当前完全不可用</b>，不影响新浪列。
</div>
<div class="warn">
<b>解读提醒</b><br>
1. 资金流是「成交的拆分」：<b>净流入与上涨是同步关系，不是因果</b>。<br>
2. <b>大额净流出不等于下跌</b>：大宗交易、ETF 调仓等非方向性因素会造成大额净流出。<br>
3. 盘中数据随时变化，仅供参考，不构成投资建议。
</div>
</body></html>
"""


def write_html(path, rows, elapsed, status):
    def esc(x):
        return str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')

    def cell(v, cls=''):
        return '<td class="num %s">%s</td>' % (cls, '-' if v is None else v)

    body = ''
    for r in rows:
        main = _fmt((r['main_net'] or 0) / 1e4, 1) if r['main_net'] is not None else '-'
        body += ('<tr><td class="mono">%s</td><td>%s</td><td>%s</td>'
                 '<td class="num">%s</td><td class="num %s">%s</td>'
                 '<td class="num">%.3f</td><td class="num">%s</td>'
                 '<td class="num %s">%s</td><td class="num">%s</td>'
                 '<td class="num">%s</td><td class="num %s">%s</td><td class="num">%s</td>'
                 '%s%s%s%s</tr>'
                 % (r['code'], esc(r['name']), r['board'],
                    '%.2f' % r['price'] if r['price'] else '-',
                    _cls(r['chg']), _fmt(r['chg']),
                    (r['amount'] or 0) / 1e8,
                    '%.2f' % r['turnover'] if r['turnover'] is not None else '-',
                    _cls(r['net']), _fmt((r['net'] or 0) / 1e4, 1),
                    '%.2f' % r['net_ratio'] if r['net_ratio'] is not None else '-',
                    _fmt((r['xlarge_net'] or 0) / 1e4, 1),
                    _cls(r['main_net']), main,
                    '%.2f' % r['main_ratio'] if r['main_ratio'] is not None else '-',
                    cell(_fmt((r['em_xlarge_net'] or 0) / 1e4, 1) if r['em_xlarge_net'] is not None else None),
                    cell(_fmt((r['large_net'] or 0) / 1e4, 1) if r['large_net'] is not None else None),
                    cell(_fmt((r['medium_net'] or 0) / 1e4, 1) if r['medium_net'] is not None else None),
                    cell(_fmt((r['small_net'] or 0) / 1e4, 1) if r['small_net'] is not None else None)))
    html = HTML_TPL
    html = html.replace('__TIME__', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    html = html.replace('__STATUS__', status)
    html = html.replace('__N__', str(len(rows)))
    html = html.replace('__EL__', '%.2f' % elapsed)
    n_main = sum(1 for r in rows if r['main_net'] is not None)
    if n_main == len(rows) and n_main:
        em_state = '正常'
    elif n_main:
        em_state = '部分可用 (%d/%d)' % (n_main, len(rows))
    else:
        em_state = '<span class="flat">东财限流，本轮无（换手率与全单净额不受影响）</span>'
    html = html.replace('__EMSTATE__', em_state)
    html = html.replace('__ROWS__', body or
                        '<tr><td colspan="16" class="flat">无数据</td></tr>')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 已写入 %s' % path)


def main():
    ap = argparse.ArgumentParser(description='个股实时换手率与资金流入流出')
    ap.add_argument('codes', nargs='+', help='股票代码（可多个，逗号分隔）')
    ap.add_argument('--interval', type=int, default=0, help='轮询间隔（秒），0=只跑一轮')
    ap.add_argument('--csv', default='', help='CSV 输出（追加）')
    ap.add_argument('--html', default='', help='HTML 看板输出')
    ap.add_argument('--source', default='both', choices=['sina', 'em', 'both'],
                    help='数据源：sina=新浪（最快）/em=东财（含五档）/both=合并')
    args = ap.parse_args()

    codes = []
    for c in args.codes:
        codes.extend(x.strip() for x in c.split(',') if x.strip())
    codes = list(dict.fromkeys(codes))
    meta = load_meta()
    print('监控 %d 只: %s' % (len(codes), ','.join(codes)))

    try:
        while True:
            t0 = time.time()
            sina = em = hq = {}
            if args.source in ('sina', 'both'):
                sina = fetch_sina_snapshot()
            if args.source in ('em', 'both'):
                em = fetch_em(codes)
            if not sina and not em:
                print('%s 本轮无数据（接口异常）' % datetime.now().strftime('%H:%M:%S'))
                if args.interval <= 0:
                    break
                time.sleep(2)
                continue
            hq = fetch_hq(codes)

            rows = [build_row(c, meta, sina, em, hq) for c in codes]
            el = time.time() - t0
            status = market_state()

            print('\n%s %s | 耗时 %.2f 秒' % (
                datetime.now().strftime('%H:%M:%S'), status, el))
            print_rows(rows)

            if args.csv:
                write_csv(args.csv, rows)
            if args.html:
                write_html(args.html, rows, el, status)

            if args.interval <= 0:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print('\n已停止')


if __name__ == '__main__':
    main()
