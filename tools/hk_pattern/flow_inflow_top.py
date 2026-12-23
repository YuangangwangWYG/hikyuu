# -*- coding: utf-8 -*-
"""资金流入 TOP N 实时监控：开盘期间每 5 分钟轮询一次全市场资金流入榜。

监控对象
  「资金流入 TOP N」= 按<b>全单净额</b>（netamount = 流入 − 流出，含中小单）
  降序排列取前 N 只，同时给出净流出榜用于对照。

数据源
  新浪全市场资金流快照 MoneyFlow.ssl_bkzj_ssggzj，单请求覆盖 6458 只，
  实测 1.0~1.3 秒/轮，连续调用零失败，是当前唯一稳定的实时全市场源
  （东财的 clist/ulist/details 按 IP 限流，不适合做 5 分钟轮询）。

口径要点（实测）
  · netamount  全单净额，单位元；含中小单
  · r0_net     超大单净额（元），全市场覆盖率约 70%（小盘股分档不完整）
  · r3_net     大单净额（元），有成交额的标的中覆盖率 100%
  · turnover   原始值为<b>万分比</b>（实测 886.703 → 8.867%），需 ÷100 得百分数
  · ratioamount 全单净额占成交额比重（小数，0.2 = 20%）
  · changeratio 涨跌幅（小数，0.03 = 3%），部分标的为 0，
    故用新浪 hq 接口（hq.sinajs.cn）二次校正

  与东财「主力净额（超大单+大单）」口径不同，两者<b>不可直接比较</b>。

交易时段守卫
  只在 09:15-11:30 / 13:00-15:00 取数；午休、收盘后、周末挂起等待，
  开盘自动恢复（与 monitor_realtime.py 共用 session_status 实现）。

用法：
    # 单轮
    python3 flow_inflow_top.py --once

    # 开盘期间每 5 分钟一轮，带通知与看板
    python3 flow_inflow_top.py --interval 300 --top 20 --notify \
            --html /Users/whyszsy/hikyuu/flow_inflow_top.html \
            --csv /Users/whyszsy/hikyuu/flow_inflow_top.csv
"""
import argparse
import csv
import json
import os
import subprocess
import time
from datetime import datetime

import requests

import monitor_realtime as mr
from alert_store import AlertStore
from board_store import BoardStore

FIELDS = ['时间', '排名', '代码', '名称', '板块', '现价', '涨跌幅%', '换手%',
          '全单净额(万)', '净额占成交额%', '超大单净额(万)', '大单净额(万)',
          '成交额(亿)', '净额占流通市值%']


def fetch_snapshot(tries=3):
    """新浪全市场资金流快照（当日实时）。

    返回 dict[code] = dict。turnover 原始值为万分比，此处已换算为百分数。
    """
    for i in range(tries):
        try:
            r = requests.get(mr.SNAPSHOT_URL, headers=mr.H_SINA, timeout=30)
            if r.status_code == 200:
                txt = r.text.strip()
                if txt and txt != '[]':
                    out = {}
                    for x in json.loads(txt):
                        sym = x.get('symbol') or ''
                        code = sym[-6:] if len(sym) >= 6 else ''
                        if not code:
                            continue

                        def f(k, scale=1.0):
                            try:
                                return float(x.get(k, 0)) * scale
                            except (TypeError, ValueError):
                                return None
                        out[code] = dict(
                            name=x.get('name'), price=f('trade'),
                            chg=f('changeratio', 100),
                            # turnover 原始值为<b>万分比</b>（实测 886.703 → 8.867%）
                            turnover=f('turnover', 0.01),
                            amount=f('amount'),
                            net=f('netamount'), net_ratio=f('ratioamount', 100),
                            xlarge_net=f('r0_net'), large_net=f('r3_net'))
                    return out
        except Exception:
            pass
        time.sleep(0.6 * (i + 1))
    return {}


def build_rows(snap, meta, min_amount=1e6):
    """整理成清单行。

    过滤：
      · 必须是 stock.db 中的 A 股白名单（排除 ETF/债券/基金）
      · 成交额 > min_amount（剔除停牌与极低流动性，它们常出现异常净额）
    """
    rows = []
    for code, x in snap.items():
        if code not in meta:
            continue
        amt = x['amount'] or 0
        if amt <= min_amount:
            continue
        turn = x['turnover']
        # 流通市值 = 成交额 ÷ (换手率/100)
        mcap = (amt / (turn / 100.0)) if turn else None
        net = x['net'] or 0
        rows.append(dict(
            code=code, name=meta.get(code) or x['name'], board=mr.board_of(code),
            price=x['price'], chg=x['chg'], turnover=turn,
            net=net, net_ratio=x['net_ratio'],
            xlarge_net=x['xlarge_net'] or 0, large_net=x['large_net'] or 0,
            amount=amt, mcap=mcap,
            net_mcap=(net / mcap * 100) if mcap else None))
    return rows


def rank(rows, top):
    """按全单净额排序，取净流入 TOP 与净流出 TOP。"""
    inflow = sorted([r for r in rows if r['net'] > 0],
                    key=lambda r: -r['net'])[:top]
    outflow = sorted([r for r in rows if r['net'] < 0],
                     key=lambda r: r['net'])[:top]
    return inflow, outflow


def write_csv(path, rows, append=True):
    exists = os.path.exists(path) and append
    with open(path, 'a' if append else 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, restval='')
        if not exists:
            w.writeheader()
        for i, r in enumerate(rows, 1):
            w.writerow({
                '时间': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                '排名': i, '代码': r['code'], '名称': r['name'], '板块': r['board'],
                '现价': round(r['price'], 2) if r['price'] else '',
                '涨跌幅%': round(r['chg'], 2) if r['chg'] is not None else '',
                '换手%': round(r['turnover'], 2) if r['turnover'] is not None else '',
                '全单净额(万)': round(r['net'] / 1e4, 1),
                '净额占成交额%': round(r['net_ratio'], 2) if r['net_ratio'] is not None else '',
                '超大单净额(万)': round(r['xlarge_net'] / 1e4, 1),
                '大单净额(万)': round(r['large_net'] / 1e4, 1),
                '成交额(亿)': round(r['amount'] / 1e8, 3),
                '净额占流通市值%': round(r['net_mcap'], 3) if r['net_mcap'] is not None else ''})


def _fmt(v, d=2):
    return '-' if v is None else '%+.*f' % (d, v)


def _cls(v):
    if v is None:
        return ''
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


def show_dialog(title, message):
    """弹 macOS 对话框（承载完整 N 行名单）。

    用 Popen 异步执行，否则模态对话框会阻塞主循环。
    """
    try:
        script = ('display dialog "%s" with title "%s" buttons {"好"} '
                  'default button "好"'
                  % (message.replace('\\', '\\\\').replace('"', '\\"'),
                     title.replace('"', '\\"')))
        subprocess.Popen(['osascript', '-e', script],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    except Exception:
        pass


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>资金流入 TOP __TOP__</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:20px;font:13px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 4px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:10px 14px;margin-bottom:12px;font-size:12px}
.meta b{color:#57606a;font-weight:600;margin-right:5px}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-bottom:12px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px}
.kpi div{border-left:3px solid #d0d7de;padding-left:9px}
.kpi .k{font-size:11px;color:#57606a}
.kpi .v{font-size:16px;font-weight:600}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:10px}
table{border-collapse:collapse;width:100%;min-width:1100px}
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
<h1>资金流入 TOP __TOP__</h1>
<div class="meta">
<span><b>数据时点</b>__TIME__</span>
<span><b>状态</b>__STATUS__</span>
<span><b>全市场</b>__NSAMPLE__ 只</span>
<span><b>有效样本</b>__NVALID__ 只</span>
<span><b>数据源</b>新浪全市场资金流快照（当日实时）</span>
<span><b>本轮耗时</b>__EL__ 秒</span>
</div>
<div class="kpi">
<div><div class="k">全市场成交额</div><div class="v">__AMT__ 亿</div></div>
<div><div class="k">全单净额</div><div class="v __C_NET__">__NET__ 亿</div></div>
<div><div class="k">净流入家数</div><div class="v">__NIN__</div></div>
<div><div class="k">净流出家数</div><div class="v">__NOUT__</div></div>
<div><div class="k">上涨家数</div><div class="v">__NUP__</div></div>
<div><div class="k">TOP1 净额</div><div class="v">__TOPNET__ 亿</div></div>
</div>
<div class="tbl"><table>
<thead><tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>现价</th><th>涨跌%</th>
<th>换手%</th><th>全单净额(万)</th><th>净额占成交额%</th><th>超大单(万)</th>
<th>大单(万)</th><th>成交额(亿)</th><th>净额占流通市值%</th></tr></thead>
<tbody>__ROWS__</tbody></table></div>
<div class="tbl"><table>
<thead><tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>现价</th><th>涨跌%</th>
<th>换手%</th><th>全单净额(万)</th><th>净额占成交额%</th><th>超大单(万)</th>
<th>大单(万)</th><th>成交额(亿)</th><th>净额占流通市值%</th></tr></thead>
<tbody>__OUT_ROWS__</tbody></table></div>
<div class="note">
<b>口径说明</b><br>
1. <b>全单净额</b> = 新浪 netamount = 流入 − 流出，<b>含中小单</b>，单位元；<br>
2. <b>超大单</b> r0_net（元）、<b>大单</b> r3_net（元）；
   超大单在全市场的覆盖率约 70%（小盘股分档不完整），缺失时按 0 显示；<br>
3. 全部为<b>当日累计</b>值，盘中随时间递增；<br>
4. 流通市值由「成交额 ÷ 换手率」推算（两者同为当日口径）。
</div>
<div class="warn">
<b>解读提醒</b><br>
1. <b>资金流是「成交的拆分」</b>：净流入与上涨是<b>同步关系，不是因果</b>，
   净流入大不等于后续看涨，只能说明当日买盘占优。<br>
2. <b>全单净额 ≠ 主力净额</b>：前者含中小单，与东财「主力（超大单+大单）」口径不同，
   两者不可直接比较。<br>
3. 高净额占比的小盘股易出现异常值（单笔大额成交即可扭曲），需人工核对。<br>
4. 次新股上市初期无历史对比意义。<br>
5. 未计交易成本，仅供参考，不构成投资建议。
</div>
</body></html>
"""


def write_html(path, inflow, outflow, elapsed, status, total, valid, top):
    def rows_html(lst):
        out = ''
        for i, r in enumerate(lst, 1):
            out += ('<tr><td class="num rule">%d</td><td class="mono">%s</td><td>%s</td>'
                    '<td>%s</td><td class="num">%.2f</td><td class="num %s">%s</td>'
                    '<td class="num">%.2f</td><td class="num %s">%+.0f</td>'
                    '<td class="num">%.1f</td><td class="num">%.0f</td>'
                    '<td class="num">%.0f</td><td class="num">%.3f</td>'
                    '<td class="num">%.3f</td></tr>'
                    % (i, r['code'], r['name'], r['board'], r['price'] or 0,
                       _cls(r['chg']), _fmt(r['chg']), r['turnover'] or 0,
                       _cls(r['net']), r['net'] / 1e4, r['net_ratio'] or 0,
                       r['xlarge_net'] / 1e4, r['large_net'] / 1e4,
                       r['amount'] / 1e8, r['net_mcap'] or 0))
        return out or '<tr><td colspan="13" class="flat">无数据</td></tr>'

    h = HTML_TPL
    h = h.replace('__TOP__', str(top))
    h = h.replace('__TIME__', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    h = h.replace('__STATUS__', status)
    h = h.replace('__NSAMPLE__', '{:,}'.format(total))
    h = h.replace('__NVALID__', '{:,}'.format(valid))
    h = h.replace('__EL__', '%.2f' % elapsed)
    h = h.replace('__AMT__', '%.0f' % (sum(r['amount'] for r in inflow + outflow) / 1e8))
    net_sum = sum(r['net'] for r in inflow + outflow) / 1e8
    h = h.replace('__C_NET__', _cls(net_sum))
    h = h.replace('__NET__', '%+.1f' % net_sum)
    h = h.replace('__NIN__', '{:,}'.format(len(inflow)))
    h = h.replace('__NOUT__', '{:,}'.format(len(outflow)))
    h = h.replace('__NUP__', '{:,}'.format(
        sum(1 for r in inflow + outflow if r['chg'] is not None and r['chg'] > 0)))
    h = h.replace('__TOPNET__', '%.2f' % (inflow[0]['net'] / 1e8) if inflow else '-')
    h = h.replace('__ROWS__', rows_html(inflow))
    h = h.replace('__OUT_ROWS__', rows_html(outflow))
    with open(path, 'w', encoding='utf-8') as f:
        f.write(h)
    print('HTML 看板已写入 %s' % path)


def main():
    ap = argparse.ArgumentParser(description='资金流入 TOP N 实时监控')
    ap.add_argument('--interval', type=int, default=300, help='轮询间隔（秒）')
    ap.add_argument('--top', type=int, default=20, help='输出条数')
    ap.add_argument('--notify', action='store_true', help='弹 macOS 对话框+通知')
    ap.add_argument('--html', default='', help='HTML 看板输出')
    ap.add_argument('--csv', default='', help='CSV 输出（追加）')
    ap.add_argument('--csv-dir', default='', help='每轮单独落盘的目录（文件名带时间戳）')
    ap.add_argument('--html-dir', default='', help='每轮单独落盘的 HTML 目录（文件名带时间戳）')
    ap.add_argument('--min-amount', type=float, default=1e6, help='成交额下限（元）')
    ap.add_argument('--once', action='store_true', help='只跑一轮')
    ap.add_argument('--session-only', action='store_true',
                    help='只在交易时段取数（休市期间等待，开盘自动恢复）')
    ap.add_argument('--push-dir', default='',
                    help='推送名单落盘目录（按时间戳命名）')
    ap.add_argument('--dialog', action='store_true',
                    help='同时弹对话框（默认只发通知栏，避免每轮弹窗打扰）')
    ap.add_argument('--alert-db', default='/Users/whyszsy/hikyuu/monitor_snapshots/alerts.db',
                    help='告警落库路径（sqlite）')
    ap.add_argument('--board-db', default='/Users/whyszsy/hikyuu/monitor_snapshots/boards.db',
                    help='榜单时序落库路径（sqlite，每轮留档）')
    args = ap.parse_args()

    print('资金流入 TOP%d 监控启动 | 间隔 %d 秒' % (args.top, args.interval))
    store = AlertStore(args.alert_db)
    print('告警落库：%s（%s）' % (args.alert_db, '可用' if store.conn else '不可用'))
    board_store = BoardStore(args.board_db) if args.board_db else None
    if board_store and board_store.conn:
        print('榜单时序落库：%s（可用）' % args.board_db)
    elif args.board_db:
        print('榜单时序落库：%s（不可用）' % args.board_db)
    meta = mr.load_meta()
    print('A 股白名单 %d 只' % len(meta))

    idle_since = None   # 进入休市等待的时刻

    # 榜单去重：上榜名单没变化就不重复推送（实测一天推了 131 次）
    sig_path = os.path.join(args.csv_dir or '.', 'flow_push_signatures.json')
    pushed_sigs = mr.load_push_signatures(sig_path)
    sig_date = datetime.now().strftime('%Y%m%d')
    try:
        while True:
            # 交易时段守卫：休市期间不取数（快照已冻结，净额不会变）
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
                        datetime.now().strftime('%H:%M:%S'),
                        (datetime.now() - idle_since).total_seconds()))
                    idle_since = None

            t0 = time.time()
            snap = fetch_snapshot()
            if not snap:
                print('%s 取数失败' % datetime.now().strftime('%H:%M:%S'))
                if args.once:
                    break
                time.sleep(5)
                continue

            rows = build_rows(snap, meta, args.min_amount)
            inflow, outflow = rank(rows, args.top)

            # 用行情接口修正涨跌幅（快照的 changeratio 对部分标的为 0）
            # 只对将要上榜的标的拉取，避免对全市场逐只请求
            cand = {r['code'] for r in inflow} | {r['code'] for r in outflow}
            hq = mr.fetch_hq(list(cand))
            for r in rows:
                q = hq.get(r['code'])
                if q and q.get('chg') is not None:
                    r['chg'] = q['chg']
                    r['price'] = r['price'] or q['price']

            el = time.time() - t0
            status = mr.market_state()

            print('\n[%s] %s | 有效 %d 只 | 耗时 %.2f 秒' % (
                datetime.now().strftime('%H:%M:%S'), status, len(rows), el))
            print('全市场成交额 %.0f 亿 | 全单净额 %+.1f 亿 | 净流入 %d / 净流出 %d | 上涨 %d' % (
                sum(r['amount'] for r in rows) / 1e8,
                sum(r['net'] for r in rows) / 1e8,
                sum(1 for r in rows if r['net'] > 0),
                sum(1 for r in rows if r['net'] < 0),
                sum(1 for r in rows if r['chg'] is not None and r['chg'] > 0)))
            print('\n%-4s %-8s %-11s %-6s %7s %8s %8s %11s %9s %10s %10s' % (
                '#', '代码', '名称', '板块', '现价', '涨跌%', '换手%',
                '净额(万)', '净额占比%', '超大单万', '成交额亿'))
            for i, r in enumerate(inflow, 1):
                print('%-4d %-8s %-11s %-6s %7.2f %8.2f %8.2f %11.0f %9.2f %10.0f %10.2f' % (
                    i, r['code'], (r['name'] or '')[:10], r['board'], r['price'] or 0,
                    r['chg'] if r['chg'] is not None else 0, r['turnover'] or 0,
                    r['net'] / 1e4, r['net_ratio'] or 0, r['xlarge_net'] / 1e4,
                    r['amount'] / 1e8))

            if args.csv and inflow:
                write_csv(args.csv, inflow)
            if args.csv_dir and inflow:
                # 每轮单独落盘一个文件，文件名带时间戳
                p = mr.timestamped_path(os.path.join(args.csv_dir, 'flow_inflow_top.csv'))
                write_csv(p, inflow, append=False)
                print('本轮 CSV 已写入 %s' % p)
            # 时序落库：每轮都留档，供看板做迭代呈现与历史回看
            if args.board_db and inflow:
                bid = board_store.write('flow', '资金流入', inflow)
                if bid:
                    print('本轮已入库：%s' % bid)
            if args.html:
                write_html(args.html, inflow, outflow, el, status, len(snap), len(rows), args.top)
            if args.html_dir:
                p = mr.timestamped_path(os.path.join(args.html_dir, 'flow_inflow_top.html'))
                write_html(p, inflow, outflow, el, status, len(snap), len(rows), args.top)

            if args.notify and inflow:
                # 榜单去重：上榜名单与上一轮相同时不再重复推送
                today_str = datetime.now().strftime('%Y%m%d')
                if today_str != sig_date:
                    pushed_sigs = set()
                    sig_date = today_str
                sig = mr.push_signature([r['code'] for r in inflow])
                if sig in pushed_sigs:
                    print('  榜单与上次相同，跳过推送（%d 只）' % len(inflow))
                else:
                    pushed_sigs.add(sig)
                    mr.save_push_signatures(sig_path, pushed_sigs, today=sig_date)
                    head = inflow[0]
                    lines = ['资金流入 TOP%d（%s）' % (
                        args.top, datetime.now().strftime('%m-%d %H:%M')), '']
                    for i, r in enumerate(inflow, 1):
                        lines.append('%2d. %s %s  %+7.1f亿  %+6.2f%%  换手%5.1f%%  %5.2f亿' % (
                            i, r['code'], (r['name'] or '')[:8], r['net'] / 1e8,
                            r['chg'] or 0, r['turnover'] or 0, r['amount'] / 1e8))
                    # 面板正文给完整名单（摘要只够一行，看不到榜单）
                    mr.notify('资金流入 TOP%d' % args.top, '全市场监控', '\n'.join(lines),
                              group='资金流入')
                    p = mr.write_push_log(args.push_dir, 'flow_inflow_top_push',
                                          '资金流入 TOP%d' % args.top, lines)
                    if p:
                        print('  推送名单已写入 %s' % p)
                    if args.dialog:
                        show_dialog('资金流入 TOP%d' % args.top, '\n'.join(lines))
                    store.write('flow_inflow', '资金流入', inflow, list_type='inflow',
                                reason='净流入%.2f亿' % (head['net'] / 1e8))
                    store.write('flow_inflow', '资金流出', outflow, list_type='outflow',
                                reason='净流出%.2f亿' % (outflow[0]['net'] / 1e8) if outflow else '')

            if args.once:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print('\n已停止')


if __name__ == '__main__':
    main()
