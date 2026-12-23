# -*- coding: utf-8 -*-
"""板块实时监控：成交金额 + 资金流入流出 TOP 榜。

<b>监控对象</b>：申万一级行业（31 个）、概念板块、地域板块。
<b>输出</b>：三个 TOP 榜（成交额 / 主力净流入 / 主力净流出）+ 全量明细。

<b>数据源</b>（2026-12-11 实测选定）
  主源  腾讯板块行情 qt.gtimg.cn        批量 63 字段，与个股同构：
                                       6=成交量 30=时间戳 32=涨跌% 37=成交额(万)
                                       38=换手% 44=流通市值(亿) 45=总市值(亿)
                                       板块代码形如 pt01801980 / pt02GN2458 / pt03001176
  副源  腾讯板块排行 proxy.finance.qq.com  板块级资金流（主力净流入 zljlr、
                                       主力流入 zllr、主力流出 zllc、领涨股 lzg）
                                       一次请求可取回全部板块（count=100 即可）
  校验  新浪成分股聚合 getHQNodeData    按板块拉成分股实时行情，聚合出成交额，
                                       用于交叉校验腾讯的板块口径

<b>单位</b>
  成交额  腾讯板块行情字段 37，单位「万元」，换算成「亿」除以 1e4
  资金流  腾讯排行接口 zllr/zllc/zljlr，单位「万元」，换算成「亿」除以 1e4
  判定依据：主力流入+流出 与 板块成交额 同量级（实测占比 60%~90%，
  主力即大单+超大单，本就占成交额的大头），若按「元」解释则占比只有 0.008%，不成立。

<b>已知限制</b>
  1. 腾讯板块 hq 的字段 47/48（主力流入/流出）恒为 -1 占位，<b>板块级资金流只能取自
     排行接口</b>，且该接口的 sort_type 仅支持 volume / turnover / speed 三个，
     故按成交额排序拉全量后在本地排序。
  2. 概念板块共 811 个，接口单次上限 100 个，需分页拉取（约 9 次）。
  3. 板块资金流为腾讯「主力」口径（大单+超大单），与新浪的全单口径不同，
     两者不可直接相加比较。

用法：
    # 单轮扫描
    python3 sector_flow_top.py --once

    # 持续监控（每 60 秒一轮，命中 TOP 时通知）
    python3 sector_flow_top.py --interval 60 --notify

    # 只看行业板块
    python3 sector_flow_top.py --board hy --top 20
"""
import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import monitor_realtime as mr  # noqa: E402
from alert_store import AlertStore  # noqa: E402
from board_store import BoardStore  # noqa: E402

H_TX = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}
H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}

QUOTE_URL = 'https://qt.gtimg.cn/q=%s'
RANK_URL = ('https://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank'
            '?board_type=%s&sort_type=%s&direct=down&offset=%d&count=%d')
SINA_NODE_URL = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/'
                 'json_v2.php/Market_Center.getHQNodeData'
                 '?page=%d&num=100&sort=symbol&asc=1&node=%s&symbol=')

# 板块类别 → (腾讯 board_type, 中文名)
BOARD_TYPES = {
    'hy': '行业板块',
    'gn': '概念板块',
    'dy': '地域板块',
}

FIELDS = ['类别', '排名', '板块', '涨跌幅%', '成交额(亿)', '主力净流入(亿)',
          '主力流入(亿)', '主力流出(亿)', '净流入占成交额%', '换手%', '流通市值(亿)',
          '总市值(亿)', '领涨股', '领涨股涨幅%']


# ---------------------------------------------------------------- 板块列表

def _f(v):
    """安全转 float（腾讯的数值字段有时是字符串）。"""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def fetch_sector_list(board_type='hy', tries=3):
    """取全部板块的行情代码（腾讯板块代码）。

    一次请求 count=100 即可覆盖行业（31）/地域（31）；概念板块 811 个需分页。
    """
    out = {}
    offset = 0
    page = 100
    while True:
        got = False
        for t in range(tries):
            try:
                url = RANK_URL % (board_type, 'volume', offset, page)
                r = requests.get(url, headers=H_TX, timeout=15)
                d = json.loads(r.text)
                if d.get('code') != 0:
                    time.sleep(0.4 * (t + 1))
                    continue
                lst = d['data']['rank_list']
                if not lst:
                    return out
                for x in lst:
                    out[x['code']] = x['name']
                total = d['data'].get('total', 0)
                got = True
                break
            except Exception:
                pass
            time.sleep(0.4 * (t + 1))
        if not got:
            return out
        offset += page
        if offset >= total:
            return out


# ---------------------------------------------------------------- 板块行情

def fetch_sector_quotes(codes, batch=50, tries=3):
    """批量取板块实时行情（腾讯 qt.gtimg，字段与个股同构）。

    板块代码已带 pt 前缀（如 pt01801980），此处直接拼成 hq 查询串。
    """
    out = {}
    codes = list(codes)
    for i in range(0, len(codes), batch):
        group = codes[i:i + batch]
        syms = ','.join(c if c.startswith('pt') else 'pt' + c for c in group)
        for t in range(tries):
            try:
                r = requests.get(QUOTE_URL % syms, headers=H_TX, timeout=20)
                r.encoding = 'gbk'
                got = {}
                for line in r.text.strip().split('\n'):
                    if '"' not in line:
                        continue
                    p = line.split('"')[1].split('~')
                    if len(p) < 46:
                        continue

                    def num(idx, scale=1.0):
                        try:
                            return float(p[idx]) * scale
                        except (ValueError, IndexError):
                            return None
                    stamp = p[30] if len(p) > 30 else ''
                    # p[2] 是板块代码但已去掉 pt 前缀，需补回以与列表键一致
                    key = p[2] if p[2].startswith('pt') else 'pt' + p[2]
                    got[key] = dict(
                        name=p[1], stamp=stamp,
                        price=num(3), prev=num(4),
                        chg=num(32), high=num(33), low=num(34),
                        vol=num(6), amount=num(37, 1e4), turnover=num(38),
                        mcap=num(44), total_mcap=num(45),
                        leader=''
                    )
                if got:
                    out.update(got)
                    break
            except Exception:
                pass
            time.sleep(0.4 * (t + 1))
    return out


def fetch_sector_flow(board_type='hy', tries=3):
    """取板块级资金流（腾讯排行接口）。

    排行接口的 sort_type 仅支持 volume/turnover/speed，按成交额拉全量后在本地排序。
    """
    out = {}
    offset = 0
    page = 100
    while True:
        got = False
        for t in range(tries):
            try:
                url = RANK_URL % (board_type, 'volume', offset, page)
                r = requests.get(url, headers=H_TX, timeout=15)
                d = json.loads(r.text)
                if d.get('code') != 0:
                    time.sleep(0.4 * (t + 1))
                    continue
                lst = d['data']['rank_list']
                if not lst:
                    return out
                for x in lst:
                    lzg = x.get('lzg') or {}
                    out[x['code']] = dict(
                        name=x.get('name', ''),
                        net=_f(x.get('zljlr')), inflow=_f(x.get('zllr')),
                        outflow=_f(x.get('zllc')),
                        leader=lzg.get('name', ''), leader_chg=_f(lzg.get('zdf')),
                        leader_code=lzg.get('code', ''))
                total = d['data'].get('total', 0)
                got = True
                break
            except Exception:
                pass
            time.sleep(0.4 * (t + 1))
        if not got:
            return out
        offset += page
        if offset >= total:
            return out


# ---------------------------------------------------------------- 组装

def build_rows(board_types, today):
    """组装全量板块行（行情 + 资金流合并）。"""
    rows = []
    for bt in board_types:
        label = BOARD_TYPES.get(bt, bt)
        names = fetch_sector_list(bt)
        if not names:
            print('  %s: 板块列表获取失败' % label)
            continue
        quotes = fetch_sector_quotes(names.keys())
        flows = fetch_sector_flow(bt)
        for code, name in names.items():
            q = quotes.get(code)
            f = flows.get(code)
            if not q:
                continue
            # 时间戳必须是今日，否则是上一交易日的冻结值
            if not (q.get('stamp') or '').startswith(today):
                continue
            amt = q.get('amount') or 0
            row = dict(
                board=label, code=code, name=q.get('name') or name,
                chg=q.get('chg'), amount=amt, vol=q.get('vol'),
                turnover=q.get('turnover'), mcap=q.get('mcap'),
                total_mcap=q.get('total_mcap'),
                net=None, inflow=None, outflow=None,
                leader=f.get('leader') if f else '',
                leader_chg=f.get('leader_chg') if f else None,
                leader_code=f.get('leader_code') if f else '')
            if f:
                row['net'] = _f(f.get('net'))
                row['inflow'] = _f(f.get('inflow'))
                row['outflow'] = _f(f.get('outflow'))
                row['leader_chg'] = _f(f.get('leader_chg'))
            rows.append(row)
        print('  %s: %d 个板块（行情 %d，资金流 %d）'
              % (label, len(names), len(quotes), len(flows)))
    return rows


# ---------------------------------------------------------------- 排行

def rank_list(rows, key, top, reverse=True, board=None):
    """按指定指标排序取 TOP n（None 值排在最后）。

    board 为 None 时在全部板块上排序，否则只在该类别内排序。
    """
    vals = [r for r in rows if r.get(key) is not None
            and (board is None or r['board'] == board)]
    vals.sort(key=lambda r: r[key], reverse=reverse)
    return vals[:top]


# ---------------------------------------------------------------- 输出

def _db_rows(rows):
    """转换成落库用的行（金额统一为元，净额占比为 %）。

    板块的成交额取自腾讯行情（已是元），资金流取自腾讯排行接口（单位万元），
    落库前需把资金流换算成元，否则与成交额不同量纲。
    """
    out = []
    for r in rows:
        if r.get('net') is None:
            continue
        net = r['net'] * 1e4
        inflow = r['inflow'] * 1e4 if r.get('inflow') is not None else None
        outflow = r['outflow'] * 1e4 if r.get('outflow') is not None else None
        out.append(dict(
            code=r['code'], name=r['name'], board=r['board'],
            chg=r['chg'], amount=r['amount'], net=net,
            net_ratio=(net / r['amount'] * 100) if r.get('amount') else None,
            inflow=inflow, outflow=outflow,
            total_mcap=(r['total_mcap'] * 1e8) if r.get('total_mcap') else None,
            leader=r.get('leader'), leader_chg=r.get('leader_chg')))
    return out


def write_csv(path, rows, boards):
    """写全量板块快照：每个板块一行。

    不能按 boards 的排行维度逐段写——boards 里同一类别会出现多次
    （成交额/净流入/净流出/涨幅各一段），逐段写会让同一板块重复 4 次。
    这里直接按 rows 原始顺序输出，排名列按各维度另行计算。
    """
    # 各维度的排名（同一板块在不同维度下名次不同）
    ranks = {}
    for label, key, rev in boards:
        for i, r in enumerate(rank_list(rows, key, 10 ** 9, rev, label), 1):
            ranks.setdefault((label, r['name']), {})[key] = i

    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        for r in rows:
            label = r['board']
            # 净流入占成交额比：主力净额(万元) / 成交额(元) → 需统一到万元
            ratio = (r['net'] / (r['amount'] / 1e4) * 100) \
                if (r['net'] is not None and r['amount']) else None
            rk = ranks.get((label, r['name']), {})
            w.writerow([
                label, rk.get('amount', ''), r['name'],
                round(r['chg'], 2) if r['chg'] is not None else '',
                round(r['amount'] / 1e8, 3),
                round(r['net'] / 1e4, 2) if r['net'] is not None else '',
                round(r['inflow'] / 1e4, 2) if r['inflow'] is not None else '',
                round(r['outflow'] / 1e4, 2) if r['outflow'] is not None else '',
                round(ratio, 2) if ratio is not None else '',
                round(r['turnover'], 2) if r['turnover'] is not None else '',
                round(r['mcap'], 1) if r['mcap'] else '',
                round(r['total_mcap'], 1) if r['total_mcap'] else '',
                r['leader'],
                round(r['leader_chg'], 2) if r['leader_chg'] is not None else ''])
    print('CSV 已写入 %s' % path)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>板块实时监控 __DATE__</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:20px;font:13px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 4px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:10px 14px;margin-bottom:12px;font-size:12px}
.meta b{color:#57606a;font-weight:600;margin-right:5px}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-bottom:12px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px}
.kpi div{border-left:3px solid #d0d7de;padding-left:9px}
.kpi .k{font-size:11px;color:#57606a}
.kpi .v{font-size:16px;font-weight:600}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:10px}
h2{font-size:15px;margin:16px 0 8px}
table{border-collapse:collapse;width:100%;min-width:900px}
th,td{padding:5px 8px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.tag{background:#eef4ff;color:#0969da;font-size:11px;padding:1px 6px;border-radius:9px}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#3d444d;line-height:1.9}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#4a3a00;line-height:1.9}
</style></head><body>
<h1>板块实时监控 __DATE__</h1>
<div class="meta">
<span><b>数据时点</b>__TIME__</span>
<span><b>状态</b>__STATUS__</span>
<span><b>板块总数</b>__NSECTOR__ 个</span>
<span><b>全市场成交额</b>__AMT__ 亿</span>
<span><b>耗时</b>__EL__ 秒</span>
</div>
<div class="kpi">
<div><div class="k">净流入板块数</div><div class="v">__NIN__ 个</div></div>
<div><div class="k">净流出板块数</div><div class="v">__NOUT__ 个</div></div>
<div><div class="k">主力净流入合计</div><div class="v">__NETSUM__ 亿</div></div>
<div><div class="k">净流入最大</div><div class="v">__MAXIN__</div></div>
<div><div class="k">净流出最大</div><div class="v">__MAXOUT__</div></div>
</div>
__TABLES__
<div class="note">
<b>口径说明</b><br>
1. <b>成交额</b> 取自腾讯板块行情（qt.gtimg.cn），为该板块全部成分股的当日累计成交金额；<br>
2. <b>主力净流入</b> 取自腾讯板块排行接口，<b>主力 = 大单 + 超大单</b>，
   与个股监控里的「全单净额」（含中小单）<b>不是同一口径</b>，两者不可直接比较；<br>
3. <b>涨跌幅</b> 为该板块指数的当日涨跌幅；<br>
4. <b>领涨股</b> 为该板块内当日涨幅最高的个股（腾讯给出）。
</div>
<div class="warn">
<b>解读提醒</b><br>
1. 板块资金流是<b>存量博弈的结果</b>，不是驱动力量：资金流入板块往往是板块内个股先涨，
   资金流是价格的<b>结果</b>而非原因，用它做买点容易追在高位；<br>
2. 「主力净流入」在板块层面会被<b>大市值权重股主导</b>，中小市值个股的活跃度被稀释；<br>
3. 概念板块（811 个）成分股高度重叠，一个概念的资金流入常由少数几只题材股贡献，
   排名靠前不等于板块整体走强；<br>
4. 板块成交额高说明<b>关注度高</b>，但同样可能是<b>分歧激烈</b>（放量的同时涨跌互现）；<br>
5. 未计交易成本，仅供参考，不构成投资建议。
</div>
</body></html>
"""


def _cls(v):
    if v is None:
        return ''
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


def write_html(path, rows, boards, status, elapsed, top):
    def tbl(board, title, key, rev):
        lst = rank_list(rows, key, top, rev, board)
        body = ''
        for i, r in enumerate(lst, 1):
            # 净流入占成交额比：主力净额(万元) / 成交额(元) → 需统一到万元
            ratio = (r['net'] / (r['amount'] / 1e4) * 100) \
                if (r['net'] is not None and r['amount']) else None
            body += ('<tr><td class="num">%d</td><td>%s</td>'
                     '<td class="num %s">%+.2f</td>'
                     '<td class="num">%.1f</td>'
                     '<td class="num %s">%s</td>'
                     '<td class="num">%s</td><td class="num">%s</td>'
                     '<td class="num %s">%s</td>'
                     '<td class="num">%.2f</td><td class="num">%.0f</td>'
                     '<td><span class="tag">%s</span></td>'
                     '<td class="num %s">%s</td></tr>'
                     % (i, r['name'], _cls(r['chg']), r['chg'] or 0,
                        r['amount'] / 1e8, _cls(r['net']),
                        ('%+.2f' % (r['net'] / 1e4)) if r['net'] is not None else '—',
                        ('%.2f' % (r['inflow'] / 1e4)) if r['inflow'] is not None else '—',
                        ('%.2f' % (r['outflow'] / 1e4)) if r['outflow'] is not None else '—',
                        _cls(ratio), ('%+.1f%%' % ratio) if ratio is not None else '—',
                        r['turnover'] or 0, r['mcap'] or 0, r['leader'] or '—',
                        _cls(r['leader_chg']),
                        ('%+.2f' % r['leader_chg']) if r['leader_chg'] is not None else '—'))
        head = ('<th>#</th><th>板块</th><th>涨跌%</th><th>成交额(亿)</th>'
                '<th>主力净流入(亿)</th><th>主力流入(亿)</th><th>主力流出(亿)</th>'
                '<th>净流入占成交额%</th>'
                '<th>换手%</th><th>流通市值(亿)</th><th>领涨股</th><th>领涨股涨幅%</th>')
        return ('<h2>%s</h2><div class="tbl"><table><thead><tr>%s</tr></thead>'
                '<tbody>%s</tbody></table></div>'
                % (title, head, body or '<tr><td colspan="12" class="flat">无</td></tr>'))

    tables = ''
    for label, key, rev in boards:
        title = {'amount': '成交额 TOP %d' % top,
                 'net': ('主力净流入 TOP %d' % top) if rev else ('主力净流出 TOP %d' % top),
                 'chg': '涨幅 TOP %d' % top}[key]
        tables += tbl(label, '%s · %s' % (label, title), key, rev)

    nets = [r['net'] for r in rows if r.get('net') is not None]
    h = HTML_TPL
    h = h.replace('__DATE__', datetime.now().strftime('%Y-%m-%d'))
    h = h.replace('__TIME__', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    h = h.replace('__STATUS__', status)
    h = h.replace('__NSECTOR__', str(len(rows)))
    h = h.replace('__AMT__', '%.0f' % (sum(r['amount'] for r in rows) / 1e8))
    h = h.replace('__EL__', '%.2f' % elapsed)
    h = h.replace('__NIN__', str(sum(1 for v in nets if v > 0)))
    h = h.replace('__NOUT__', str(sum(1 for v in nets if v < 0)))
    h = h.replace('__NETSUM__', '%.1f' % (sum(nets) / 1e4))
    h = h.replace('__MAXIN__', '%.1f 亿' % (max(nets) / 1e4) if nets else '-')
    h = h.replace('__MAXOUT__', '%.1f 亿' % (min(nets) / 1e4) if nets else '-')
    h = h.replace('__TABLES__', tables)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(h)
    print('HTML 已写入 %s' % path)


# ---------------------------------------------------------------- 通知

def notify(title, message):
    """macOS 通知（复用 monitor_realtime 的实现，优先走 hk_notify）。

    板块变化不做红色高亮：板块是背景信息，只有个股的新增才需要一眼可见。
    """
    mr.notify(title, '板块资金监控', message, group='板块资金', highlight=False)


# ---------------------------------------------------------------- 主流程

def main():
    ap = argparse.ArgumentParser(description='板块成交额与资金流 TOP 榜')
    ap.add_argument('--boards', default='hy',
                    help='板块类别，逗号分隔：hy=行业 gn=概念 dy=地域')
    ap.add_argument('--top', type=int, default=20, help='每个榜的条数')
    ap.add_argument('--csv', default='', help='CSV 输出')
    ap.add_argument('--html', default='', help='HTML 输出')
    ap.add_argument('--interval', type=int, default=60, help='轮询间隔（秒）')
    ap.add_argument('--notify', action='store_true', help='有异动时发通知')
    ap.add_argument('--once', action='store_true', help='只跑一轮')
    ap.add_argument('--session-only', action='store_true',
                    help='只在交易时段取数（休市期间等待，开盘自动恢复）')
    ap.add_argument('--snapshot-dir', default='', help='快照 CSV 目录（按时间戳命名）')
    ap.add_argument('--push-dir', default='', help='推送名单落盘目录（按时间戳命名）')
    ap.add_argument('--alert-db', default='/Users/whyszsy/hikyuu/monitor_snapshots/alerts.db',
                    help='告警落库路径（sqlite）')
    ap.add_argument('--snapshot-interval', type=int, default=300,
                    help='快照落盘间隔（秒），0 表示不落盘')
    ap.add_argument('--board-db', default='/Users/whyszsy/hikyuu/monitor_snapshots/boards.db',
                    help='榜单时序落库路径（sqlite，每轮留档）')
    args = ap.parse_args()

    store = AlertStore(args.alert_db)
    print('告警落库：%s（%s）' % (args.alert_db, '可用' if store.conn else '不可用'))
    board_store = BoardStore(args.board_db) if args.board_db else None
    if board_store and board_store.conn:
        print('榜单时序落库：%s（可用）' % args.board_db)
    elif args.board_db:
        print('榜单时序落库：%s（不可用）' % args.board_db)

    board_types = [b.strip() for b in args.boards.split(',') if b.strip()]
    for b in board_types:
        if b not in BOARD_TYPES:
            print('未知的板块类别：%s（可选 %s）' % (b, ','.join(BOARD_TYPES)))
            return
    boards = []
    for b in board_types:
        label = BOARD_TYPES[b]
        boards.append((label, 'amount', True))
        boards.append((label, 'net', True))
        boards.append((label, 'net', False))
        boards.append((label, 'chg', True))

    idle_since = None
    last_snap = [0.0]

    # 榜单去重：上榜板块没变化就不重复推送（实测一天推了 524 次）
    sig_path = os.path.join(args.snapshot_dir or '.', 'sector_push_signatures.json')
    pushed_sigs = mr.load_push_signatures(sig_path)
    sig_date = datetime.now().strftime('%Y%m%d')

    while True:
        if args.session_only:
            state, wait = mr.session_status()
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
                    datetime.now().strftime('%H:%M:%S'), (datetime.now() - idle_since).total_seconds()))
                idle_since = None

        t0 = time.time()
        today = datetime.now().strftime('%Y%m%d')
        print('\n[%s] 拉取板块数据…' % datetime.now().strftime('%H:%M:%S'))
        rows = build_rows(board_types, today)
        el = time.time() - t0
        status = mr.market_state()

        if not rows:
            print('⚠ 未取到今日板块数据（数据源未更新或时间戳非今日）')
            if args.once:
                break
            time.sleep(args.interval)
            continue

        print('[%s] %s | 板块 %d 个 | 耗时 %.1f 秒'
              % (datetime.now().strftime('%H:%M:%S'), status, len(rows), el))
        for label, key, rev in boards:
            lst = rank_list(rows, key, 5, rev, label)
            if not lst:
                continue
            title = {'amount': '成交额', 'net': ('主力净流入' if rev else '主力净流出'),
                     'chg': '涨幅'}[key]

            def brief(r):
                if key == 'amount':
                    return '%.1f亿' % (r['amount'] / 1e8)
                if key == 'net':
                    return '%+.2f亿' % (r['net'] / 1e4)
                return '%+.2f%%' % r['chg']

            print('  %s · %s TOP5：%s' % (
                label, title, '  '.join('%s(%s)' % (r['name'], brief(r)) for r in lst)))

        if args.csv:
            write_csv(args.csv, rows, boards)
        if args.html:
            write_html(args.html, rows, boards, status, el, args.top)
        if args.snapshot_dir and args.snapshot_interval:
            if t0 - last_snap[0] >= args.snapshot_interval:
                last_snap[0] = t0
                base_csv = os.path.join(args.snapshot_dir, 'sector_flow_top')
                write_csv(mr.timestamped_path(base_csv, '.csv'), rows, boards)
        # 时序落库：每轮都留档，供看板做迭代呈现与历史回看
        # 只入库「净流入 TOP N + 净流出 TOP N」的板块，不存全量：
        # 全量有 874 个板块/轮，一天下来库会长到 GB 级，
        # 而看板只展示净流入/净流出两段榜单，存全量没有意义。
        if args.board_db and rows:
            db_rows = []
            for label, key, rev in boards:
                if key != 'net':
                    continue
                for r in rank_list(rows, key, args.top, rev, label):
                    d = dict(r)
                    d['rank'] = len(db_rows) + 1
                    # 板块的 net 单位是「万」，落库时统一成「元」
                    d['net_wan'] = d.pop('net', None)
                    db_rows.append(d)
            bid = board_store.write('sector', '板块资金', db_rows)
            if bid:
                print('本轮已入库：%s（%d 个板块）' % (bid, len(db_rows)))

        if args.notify:
            nets = [r for r in rows if r.get('net') is not None]
            if nets:
                # 先算出榜单，再按名单判重（榜单没变就不重复推送）
                sections = []
                pushed = []
                for label, key, rev in boards:
                    if key != 'net':
                        continue
                    lst = rank_list(rows, key, args.top, rev, label)
                    if not lst:
                        continue
                    title = '主力净流入 TOP%d' % args.top if rev else '主力净流出 TOP%d' % args.top
                    sections.append((label, title, lst))
                    pushed.extend(lst)

                sig = mr.push_signature([r['name'] for _, _, lst in sections
                                         for r in lst])
                today_str = datetime.now().strftime('%Y%m%d')
                if today_str != sig_date:
                    pushed_sigs = set()
                    sig_date = today_str
                if sig in pushed_sigs:
                    print('  榜单与上次相同，跳过推送（%d 个板块）' % len(pushed))
                else:
                    pushed_sigs.add(sig)
                    mr.save_push_signatures(sig_path, pushed_sigs, today=sig_date)
                    lines = ['板块资金异动（%s）' % datetime.now().strftime('%m-%d %H:%M'), '']
                    for label, title, lst in sections:
                        lines.append('【%s · %s】' % (label, title))
                        for i, r in enumerate(lst, 1):
                            lines.append('%2d. %-10s  %+8.2f亿  成交额%8.1f亿  %+6.2f%%' % (
                                i, r['name'], r['net'] / 1e4, r['amount'] / 1e8, r['chg'] or 0))
                        lines.append('')
                    # 面板正文给完整名单（摘要只够一行，看不到板块榜单）
                    notify('板块资金异动', '\n'.join(lines))
                    p = mr.write_push_log(args.push_dir, 'sector_flow_top_push',
                                          '板块资金异动', lines)
                    if p:
                        print('  推送名单已写入 %s' % p)
                    # 只落库真正进了推送榜单的板块（与「只写触发了提醒的」口径一致）
                    store.write('sector_flow', '板块资金流', _db_rows(pushed),
                                list_type='top', reason='板块主力资金')

        if args.once:
            break
        time.sleep(args.interval)


if __name__ == '__main__':
    main()
