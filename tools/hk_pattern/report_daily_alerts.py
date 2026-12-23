# -*- coding: utf-8 -*-
"""当日提醒统计：把 alerts.db 的当日数据汇总成清单文件。

<b>为什么要区分三种计数</b>：
  A. <b>原始记录数</b> —— 监控是轮询的（15 秒 ~ 5 分钟一轮），
     同一只股票会���记几十次。10590 条里有 95% 以上是重复快照。
  B. <b>去重股票数</b> —— 当日被任一监控口径点过名的股票数（跨口径也去重）。
  C. <b>首次上榜数</b> —— 按时间顺序，某只股票<b>第一次</b>进入某个榜单。
     这才是「提醒」的合理口径。

另给出<b>跨口径共振</b>：命中 ≥2 / ≥3 个监控口径的股票。
多个独立口径同时指向同一只，比单个口径的信号强得多。

用法：
    python3 tools/hk_pattern/report_daily_alerts.py
    python3 tools/hk_pattern/report_daily_alerts.py --date 20261216
"""
import argparse
import datetime
import glob
import os
import re
import sqlite3
import sys
from collections import defaultdict

DB = '/Users/whyszsy/hikyuu/monitor_snapshots/alerts.db'
SNAP = '/Users/whyszsy/hikyuu/monitor_snapshots'
OUT_DIR = '/Users/whyszsy/hikyuu/outputs'

# 监控口径的中文名与排序权重
SOURCE_ORDER = [
    ('量能四指标', 'vr_four/top'),
    ('5分钟量占昨量', 'turnover_ratio/top'),
    ('资金流入', 'flow_inflow/inflow'),
    ('全市场异动', 'realtime_alert/alert'),
    ('资金流出', 'flow_inflow/outflow'),
    ('板块资金流', 'sector_flow/top'),
]


def query(conn, day):
    cur = conn.cursor()
    raw = cur.execute(
        'select source_cn, list_type, count(*) from alert_event '
        'where trade_date=? group by 1,2', (day,)).fetchall()
    uniq = cur.execute(
        'select source_cn, list_type, count(distinct code) from alert_event '
        'where trade_date=? group by 1,2', (day,)).fetchall()
    rows = cur.execute(
        'select ts, source_cn, list_type, code, name, board, price, chg, '
        'turnover, amount, net, net_ratio, vr, turn_prog, reason '
        'from alert_event where trade_date=? order by ts', (day,)).fetchall()
    return raw, uniq, rows


def build(day):
    conn = sqlite3.connect('file:%s?mode=ro' % DB, uri=True)
    raw, uniq, rows = query(conn, day)
    conn.close()

    raw_map = {(sc, lt): n for sc, lt, n in raw}
    uniq_map = {(sc, lt): n for sc, lt, n in uniq}

    # 首次上榜（按 ts 顺序，股票×口径 去重）
    first = {}
    seen = set()
    for (ts, sc, lt, code, name, board, price, chg, turnover, amount,
         net, net_ratio, vr, turn_prog, reason) in rows:
        k = (sc, lt, code)
        if k in seen:
            continue
        seen.add(k)
        first[k] = dict(ts=ts, name=name, board=board, price=price, chg=chg,
                        turnover=turnover, amount=amount, net=net,
                        net_ratio=net_ratio, vr=vr, turn_prog=turn_prog,
                        reason=reason)

    # 跨口径共振
    by_code = defaultdict(dict)
    for (sc, lt, code) in first:
        by_code[code]['%s/%s' % (sc, lt)] = first[(sc, lt, code)]

    resonance = sorted(
        [(len(v), c, v) for c, v in by_code.items() if len(v) >= 2],
        key=lambda x: (-x[0], x[1]))
    return raw_map, uniq_map, first, by_code, resonance


def write_csv(path, resonance, first):
    """写多口径共振清单。

    <b>单位</b>：alerts.db 里 amount / net 的单位是<b>元</b>（实测
    603893 成交额 7,630,654,651 元 = 76.3 亿），此处换算成<b>亿</b>更易读。
    """
    import csv
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['代码', '名称', '板块', '命中口径数', '命中口径',
                    '最新价', '涨跌幅%', '换手率%', '成交额(亿)',
                    '主力净额(亿)', '净额占成交额%', '量比', '换手进度%',
                    '首次上榜时间'])
        for n, code, srcs in resonance:
            last = max(srcs.values(), key=lambda d: d['ts'])
            w.writerow([
                code, last['name'], last['board'], n,
                ' + '.join(sorted(srcs.keys())),
                last['price'], last['chg'], last['turnover'],
                '%.2f' % (last['amount'] / 1e8) if last['amount'] else '',
                '%.2f' % (last['net'] / 1e8) if last['net'] else '',
                '%.1f' % last['net_ratio'] if last['net_ratio'] is not None else '',
                '%.2f' % last['vr'] if last['vr'] else '',
                '%.0f' % last['turn_prog'] if last['turn_prog'] else '',
                last['ts']])
    return len(resonance)


def write_html(path, day, raw_map, uniq_map, first, by_code, resonance,
               digest_new, lim, near):
    src_rows = []
    for sc, key in SOURCE_ORDER:
        lt = key.split('/')[1]
        r = raw_map.get((sc, lt), 0)
        u = uniq_map.get((sc, lt), 0)
        src_rows.append(
            '<tr><td class="sig">%s</td><td>%s</td><td class="mono">%d</td>'
            '<td class="mono">%d</td><td class="mono">%d</td></tr>'
            % (sc, key, r, u, u / r * 100 if r else 0))

    res_rows = []
    for n, code, srcs in resonance:
        last = max(srcs.values(), key=lambda d: d['ts'])
        chips = ''.join(
            '<span class="chip">%s</span>' % k.replace('/', ' ') for k in sorted(srcs))
        net = '%.2f' % (last['net'] / 1e8) if last['net'] else '—'
        res_rows.append(
            '<tr><td class="mono">%s</td><td class="sig">%s</td><td>%s</td>'
            '<td class="mono">%d</td><td>%s</td><td class="mono">%s</td>'
            '<td class="mono">%s</td><td class="mono">%s</td>'
            '<td class="mono">%s</td><td class="mono">%s</td></tr>'
            % (code, last['name'] or '', last['board'] or '', n, chips,
               last['price'], last['chg'], last['turnover'], net,
               '%.2f' % last['vr'] if last['vr'] else '—'))

    n_multi = len(resonance)
    n_all = len(by_code)
    buckets = defaultdict(int)
    for c, v in by_code.items():
        buckets[len(v)] += 1

    def lim_rows(items):
        out = []
        for chg, code, name, board, price, turn, ns, srcs in items:
            out.append(
                '<tr><td class="mono">%s</td><td class="sig">%s</td><td>%s</td>'
                '<td class="mono">%+.2f%%</td><td class="mono">%s</td>'
                '<td class="mono">%s</td><td class="mono">%d</td>'
                '<td class="dim">%s</td></tr>'
                % (code, name or '', board or '', chg,
                   '%.2f' % price if price else '—',
                   '%.1f%%' % turn if turn else '—', ns, srcs))
        return ''.join(out)

    return HTML_TMPL.format(
        day=day,
        n_raw=sum(raw_map.values()), n_uniq=n_all, n_first=len(first),
        n_multi=n_multi, digest_new=digest_new,
        n_lim=len(lim), n_near=len(near),
        src_rows=''.join(src_rows),
        b2=buckets.get(2, 0), b3=buckets.get(3, 0), b4=buckets.get(4, 0),
        b1=buckets.get(1, 0),
        lim_rows=lim_rows(lim), near_rows=lim_rows(near),
        res_rows=''.join(res_rows))


HTML_TMPL = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>当日提醒汇总 · {day}</title>
<style>
  body {{ font-family: -apple-system, "PingFang SC", sans-serif; margin: 0;
         padding: 30px 38px; color: #1a1a1a; background: #fafafa;
         line-height: 1.6; }}
  h1 {{ font-size: 24px; margin: 0 0 4px; }}
  h2 {{ font-size: 18px; margin: 32px 0 10px; padding-bottom: 6px;
        border-bottom: 2px solid #e0e0e0; }}
  .sub {{ color: #666; font-size: 13.5px; margin-bottom: 22px; }}
  table {{ border-collapse: collapse; width: 100%; background: #fff;
           font-size: 13px; margin: 10px 0 16px; }}
  th, td {{ border: 1px solid #e3e3e3; padding: 6px 10px;
            text-align: left; vertical-align: top; }}
  th {{ background: #f4f5f7; font-weight: 600; white-space: nowrap; }}
  td.mono {{ font-family: "SF Mono", Menlo, monospace; font-size: 12px; }}
  td.sig {{ font-weight: 600; }}
  .cards {{ display: flex; gap: 14px; flex-wrap: wrap; margin: 16px 0; }}
  .card {{ background: #fff; border: 1px solid #e3e3e3; border-radius: 8px;
           padding: 13px 18px; min-width: 165px; }}
  .card .n {{ font-size: 23px; font-weight: 700; }}
  .card .t {{ font-size: 12px; color: #666; margin-top: 2px; }}
  .note {{ background: #fff8e6; border-left: 4px solid #e8a33d;
           padding: 12px 16px; margin: 14px 0; font-size: 13.5px; }}
  .chip {{ display: inline-block; background: #eef3fb; color: #2c5aa0;
           border: 1px solid #cddff5; border-radius: 10px; padding: 1px 8px;
           margin: 1px 3px 1px 0; font-size: 11.5px; white-space: nowrap; }}
</style>
</head>
<body>

<h1>当日提醒汇总</h1>
<div class="sub">{day} ｜ 数据源 monitor_snapshots/alerts.db</div>

<div class="cards">
  <div class="card"><div class="n">{n_raw}</div><div class="t">原始记录（轮询快照）</div></div>
  <div class="card"><div class="n">{n_first}</div><div class="t">首次上榜（股票×口径）</div></div>
  <div class="card"><div class="n">{n_uniq}</div><div class="t">去重股票数</div></div>
  <div class="card"><div class="n">{n_multi}</div><div class="t">多口径共振（≥2 口径）</div></div>
</div>

<div class="note">
<b>口径说明</b>：监控是<b>轮询</b>的（量能四指标 1 分钟一轮、换手/资金流 5 分钟一轮、
全市场异动 15 秒一轮），同一只股票一天会被记几十次。
所以「{n_raw} 条原始记录」里有 95% 以上是重复快照；
真正有意义的是<b>首次上榜 {n_first} 条</b>（股票×口径 去重）
与<b>去重后的 {n_uniq} 只股票</b>。
</div>

<h2>1 · 各监控口径的记录情况</h2>
<table>
  <tr><th>监控口径</th><th>来源</th><th>原始记录</th><th>去重股票</th>
      <th>重复倍数</th></tr>
  {src_rows}
</table>

<h2>2 · 跨口径共振分布</h2>
<table>
  <tr><th>命中口径数</th><th>股票数</th><th>说明</th></tr>
  <tr><td class="mono">4 个口径</td><td class="mono">{b4}</td><td>最强信号</td></tr>
  <tr><td class="mono">3 个口径</td><td class="mono">{b3}</td><td>强信号</td></tr>
  <tr><td class="mono">2 个口径</td><td class="mono">{b2}</td><td>值得看</td></tr>
  <tr><td class="mono">1 个口径</td><td class="mono">{b1}</td><td>单一来源，噪声较大</td></tr>
</table>

<h2>3 · 多口径共振清单（{n_multi} 只）</h2>
<table>
  <tr><th>代码</th><th>名称</th><th>板块</th><th>口径数</th><th>命中口径</th>
      <th>最新价</th><th>涨跌幅%</th><th>换手%</th><th>主力净额(亿)</th>
      <th>量比</th></tr>
  {res_rows}
</table>

<h2>4 · 提醒里涨停的股票（{n_lim} 只）</h2>
<div class="sub">
涨停幅度按板块判定：主板 10%，创业板/科创板 20%（ST 股同此幅度，不设 5%）。
</div>
<table>
  <tr><th>代码</th><th>名称</th><th>板块</th><th>涨跌幅</th><th>最新价</th>
      <th>换手%</th><th>口径数</th><th>命中口径</th></tr>
  {lim_rows}
</table>

<h2>5 · 接近涨停（距涨停 0.3%~2%）的 {n_near} 只</h2>
<table>
  <tr><th>代码</th><th>名称</th><th>板块</th><th>涨跌幅</th><th>最新价</th>
      <th>换手%</th><th>口径数</th><th>命中口径</th></tr>
  {near_rows}
</table>

</body>
</html>
"""


def limit_pct(code):
    """涨停幅度：主板 10%，创业板/科创板 20%。

    <b>注意</b>：ST 股主板也是 10%（不设 5%），
    创业板/科创板 ST 是 20%（同样不设 5%）—— 三处独立证据。
    """
    if code.startswith(('30', '301', '68')):
        return 20.0
    return 10.0


def find_limit_up(first):
    """在首次上榜的记录里找涨停与接近涨停的股票。

    按 code 聚合（同一只股票可能多次上榜），取当日最高 chg。
    """
    agg = {}
    for (sc, lt, code), d in first.items():
        a = agg.get(code)
        if a is None:
            agg[code] = dict(chg=d['chg'], name=d['name'], board=d['board'],
                             price=d['price'], turnover=d['turnover'],
                             srcs=set())
            a = agg[code]
        a['srcs'].add('%s/%s' % (sc, lt))
        if d['chg'] is not None and (a['chg'] is None or d['chg'] > a['chg']):
            a['chg'] = d['chg']
            a['price'] = d['price']
            a['turnover'] = d['turnover']

    lim = []
    near = []
    for code, a in agg.items():
        if a['chg'] is None:
            continue
        p = limit_pct(code)
        item = (a['chg'], code, a['name'], a['board'], a['price'],
                a['turnover'], len(a['srcs']), ', '.join(sorted(a['srcs'])))
        if a['chg'] >= p - 0.3:
            lim.append(item)
        elif a['chg'] >= p - 2.0:
            near.append(item)
    return sorted(lim, reverse=True), sorted(near, reverse=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description='当日提醒统计')
    ap.add_argument('--date', default='', help='YYYYMMDD（默认今天）')
    ap.add_argument('--out-dir', default=OUT_DIR)
    args = ap.parse_args(argv)

    day = args.date or datetime.date.today().strftime('%Y%m%d')
    raw_map, uniq_map, first, by_code, resonance = build(day)

    # digest 里的「新进榜」累计
    digest_new = 0
    n_digest = 0
    for f in sorted(glob.glob('%s/digest/alert_digest_%s_*.txt' % (SNAP, day))):
        n_digest += 1
        m = re.findall(r'新进榜\s*(\d+)\s*只', open(f, encoding='utf-8').read())
        if m:
            digest_new += int(m[0])

    os.makedirs(args.out_dir, exist_ok=True)
    csv_path = os.path.join(args.out_dir, 'daily_alerts_%s.csv' % day)
    html_path = os.path.join(args.out_dir, 'daily_alerts_%s.html' % day)
    lim, near = find_limit_up(first)
    n = write_csv(csv_path, resonance, first)
    with open(html_path, 'w', encoding='utf-8') as f:
        f.write(write_html(html_path, day, raw_map, uniq_map, first, by_code,
                           resonance, digest_new, lim, near))

    print('日期：%s' % day)
    print('原始记录 %d | 首次上榜 %d | 去重股票 %d | 多口径共振 %d 只'
          % (sum(raw_map.values()), len(first), len(by_code), n))
    print('涨停 %d 只 | 接近涨停 %d 只' % (len(lim), len(near)))
    print('digest %d 份，「新进榜」累计 %d 只次' % (n_digest, digest_new))
    print('已写入 %s' % csv_path)
    print('已写入 %s' % html_path)
    return 0


if __name__ == '__main__':
    sys.exit(main())
