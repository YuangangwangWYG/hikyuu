# -*- coding: utf-8 -*-
"""全市场量比 TOP20 清单。

<b>量比口径</b>（与行情软件一致，标准量比）：
  量比 = 当日累计成交额 ÷ 过去 5 日<b>同时段</b>平均累计成交额

  必须用<b>同时段</b>口径而非全天口径：全天口径在早盘天然偏低（只走了 1/8 的时间
  却和全天比），分时口径才是量比的定义。
  基准由本地 5 分钟 H5 预计算（每只 48 根 bar 的累计额均值），按交易日缓存。

  取整点时点：收盘后取 48 根 bar 的累计额（当日全天成交额）。

<b>数据源</b>
  当日累计成交额：新浪全市场资金流快照（ MoneyFlow.ssl_bkzj_ssggzj ）
  同时段基准：本地 5 分钟 H5（sz_5min.h5 / sh_5min.h5）

<b>输出</b>：CSV 明细 + HTML 看板（按量比降序，附资金与涨幅维度便于交叉判断）

用法：
    # 取收盘时点的量比榜
    python3 screen_liangbi_top.py

    # 指定交易日
    python3 screen_liangbi_top.py --date 20261216

    # 只看前 50
    python3 screen_liangbi_top.py --top 50
"""
import argparse
import csv
import os
import sys
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import monitor_realtime as mr  # noqa: E402
import turnover_ratio_top as trt  # noqa: E402  （复用其昨量基准加载）

FIELDS = ['排名', '代码', '名称', '板块', '量比(分时口径)', '累计成交额(亿)', '基准同时段均额(亿)',
          '涨跌幅%', '换手率%', '量能进度%', '全单净额(万)',
          '净额占成交额%', '超大单净额(万)', '大单净额(万)', '换手进度%',
          '现价']


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def build_rows(date_str):
    """算全市场量比。返回按量比降序的行列表。"""
    print('  加载分时量比基准（过去 5 日同时段累计额均值）…')
    baseline = mr.load_intraday_baseline()
    print('  基准 %d 只' % len(baseline))

    print('  拉取新浪全市场快照…')
    snap = mr.fetch_snapshot()
    print('  快照 %d 只' % len(snap))

    print('  加载全天均额基准（量能进度用）…')
    avg_amount = mr.load_avg_amount()
    print('  均额 %d 只' % len(avg_amount))

    print('  加载昨日量额基准（换手进度用）…')
    prev_vol = trt.load_prev_vol()
    print('  昨量 %d 只' % len(prev_vol))

    # 取整点时点：收盘后用 48 根 bar（全天）
    idx, frac = mr.elapsed_bar()
    rows = []
    for code, x in snap.items():
        amt = x['amount'] or 0
        if amt <= 0:
            continue
        bl = baseline.get(code)
        if not bl:
            continue
        # idx 为已完成的 bar 数，基准数组下标 i 是第 i+1 根 bar 结束时的累计额
        if idx <= 0:
            continue
        base = bl[min(idx, len(bl)) - 1]
        if base <= 0:
            continue
        vr = amt / base

        aa = avg_amount.get(code)
        progress = (amt / aa) if (aa and aa > 0) else None

        turn_prog = None
        pv = prev_vol.get(code)
        if pv and x['turnover'] and amt and x['price']:
            free_shares = amt / (x['turnover'] / 100.0) / x['price']
            if free_shares > 0:
                turn_prev = (pv['prev_vol'] * 100.0) / free_shares * 100.0
                if turn_prev >= mr.MIN_PREV_TURNOVER:
                    turn_prog = x['turnover'] / turn_prev * 100.0

        rows.append(dict(
            code=code, name=x.get('name') or '', board=board_of(code),
            vr=vr, amount=amt, base=base,
            chg=x['chg'], turnover=x['turnover'], progress=progress,
            net=x['net'] or 0, net_ratio=x['net_ratio'] or 0,
            xlarge=x['xlarge'] or 0, large=x['large'] or 0,
            turn_prog=turn_prog, price=x['price']))

    rows.sort(key=lambda r: -r['vr'])
    return rows, idx


def write_csv(path, rows, top):
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        for i, r in enumerate(rows[:top], 1):
            w.writerow([
                i, r['code'], r['name'], r['board'],
                '%.2f' % r['vr'], '%.2f' % (r['amount'] / 1e8),
                '%.2f' % (r['base'] / 1e8),
                '%.2f' % (r['chg'] or 0), '%.2f' % (r['turnover'] or 0),
                '%.1f' % (r['progress'] * 100) if r['progress'] else '',
                '%.0f' % (r['net'] / 1e4), '%.1f' % r['net_ratio'],
                '%.0f' % (r['xlarge'] / 1e4), '%.0f' % (r['large'] / 1e4),
                '%.0f' % r['turn_prog'] if r['turn_prog'] else '',
                '%.2f' % (r['price'] or 0)])


HTML_TMPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>量比 TOP{top} · {date}</title>
<style>
body{{font-family:-apple-system,"PingFang SC",sans-serif;margin:24px;color:#222;background:#fafafa}}
h1{{font-size:22px;margin-bottom:4px}}
.sub{{color:#666;font-size:13px;margin-bottom:18px}}
.note{{background:#e8f4fd;border-left:4px solid #31708f;padding:12px 16px;margin:16px 0;font-size:13px;line-height:1.8}}
table{{border-collapse:collapse;width:100%;background:#fff;font-size:13px}}
th,td{{border:1px solid #e0e0e0;padding:6px 8px;text-align:right;white-space:nowrap}}
th{{background:#f5f5f5;font-weight:600;position:sticky;top:0}}
td.l,th.l{{text-align:left}}
.vr{{font-weight:700;color:#c0392b}}
.up{{color:#d9534f;font-weight:600}}
.down{{color:#3c763d;font-weight:600}}
</style></head><body>
<h1>全市场量比 TOP{top} · {date}</h1>
<div class="sub">标准量比 = 当日累计成交额 ÷ 过去 5 日同时段平均累计成交额 ｜ 全市场 {total} 只有效样本</div>
<div class="note"><b>口径说明</b><br>
· <b>标准量比</b>（行情软件口径）：当日累计成交额 ÷ 过去 5 日<b>同时段</b>平均累计成交额<br>
· 必须用同时段口径：全天口径在早盘天然偏低（只走了 1/8 的时间却和全天比），分时口径才是量比的定义<br>
· 基准由本地 5 分钟 H5 预计算（每只 48 根 bar 的累计额均值），随交易日缓存<br>
· 资金为新浪全市场快照口径（净额含大中小单，超大单为 r0_net）<br>
· <b>量比只说明「此刻比过去同时段放量多少」，不说明方向</b> —— 需结合涨跌幅与资金流交叉判断</div>
<table>
<tr><th class="l">#</th><th class="l">代码</th><th class="l">名称</th><th class="l">板块</th>
<th>量比</th><th>累计额(亿)</th><th>基准均额(亿)</th><th>涨幅</th><th>换手%</th>
<th>量能进度%</th><th>换手进度%</th><th>净额(万)</th><th>净额占比%</th><th>超大单(万)</th></tr>
{body}
</table>
</body></html>
"""


def write_html(path, date_str, rows, top, total):
    body = []
    for i, r in enumerate(rows[:top], 1):
        chg_cls = 'up' if (r['chg'] or 0) > 0 else 'down'
        prog = '%.1f' % (r['progress'] * 100) if r['progress'] else '-'
        tprog = '%.0f' % r['turn_prog'] if r['turn_prog'] else '-'
        body.append(
            '<tr><td class="l">%d</td><td class="l">%s</td><td class="l">%s</td><td class="l">%s</td>'
            '<td class="vr">%.2f</td><td>%.2f</td><td>%.2f</td>'
            '<td class="%s">%+.2f%%</td><td>%.2f</td><td>%s</td><td>%s</td>'
            '<td>%.0f</td><td>%.1f</td><td>%.0f</td></tr>'
            % (i, r['code'], (r['name'] or '')[:8], r['board'], r['vr'],
               r['amount'] / 1e8, r['base'] / 1e8, chg_cls, r['chg'] or 0,
               r['turnover'] or 0, prog, tprog, r['net'] / 1e4, r['net_ratio'],
               r['xlarge'] / 1e4))
    html = HTML_TMPL.format(date=date_str, top=top, total=total,
                            body=''.join(body))
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)


def main():
    ap = argparse.ArgumentParser(description='全市场量比 TOP20 清单')
    ap.add_argument('--date', default='', help='交易日（YYYYMMDD），默认今日')
    ap.add_argument('--top', type=int, default=20, help='输出条数')
    ap.add_argument('--out-dir', default='/Users/whyszsy/hikyuu', help='输出目录')
    args = ap.parse_args()

    date_str = args.date or datetime.now().strftime('%Y%m%d')
    print('交易日: %s' % date_str)
    print('计算量比…')
    rows, idx = build_rows(date_str)
    print('  有效样本 %d 只（时点 bar=%d）' % (len(rows), idx))

    # 量比分布，用于说明阈值的分位
    vs = sorted(r['vr'] for r in rows)
    n = len(vs)
    if n:
        print('  量比分布: p50=%.2f p75=%.2f p90=%.2f p95=%.2f p99=%.2f max=%.2f'
              % (vs[n // 2], vs[n * 3 // 4], vs[n * 9 // 10], vs[n * 19 // 20],
                 vs[n * 99 // 100], vs[-1]))

    sel = rows[:args.top]
    os.makedirs(args.out_dir, exist_ok=True)
    csv_path = os.path.join(args.out_dir, 'liangbi_top%d_%s.csv' % (args.top, date_str))
    html_path = os.path.join(args.out_dir, 'liangbi_top%d_%s.html' % (args.top, date_str))
    write_csv(csv_path, sel, args.top)
    write_html(html_path, date_str, rows, args.top, len(rows))
    print('已写入 %s' % csv_path)
    print('已写入 %s' % html_path)

    print()
    print('%-4s %-7s %-11s %-6s %7s %9s %8s %9s %8s %9s %9s'
          % ('名次', '代码', '名称', '板块', '量比', '累计额(亿)', '涨幅%', '换手%',
             '净额(万)', '超大单(万)', '量能进度%'))
    for i, r in enumerate(sel, 1):
        prog = ('%.0f' % (r['progress'] * 100)) if r['progress'] else '-'
        print('%-4d %-7s %-11s %-6s %7.2f %9.2f %+8.2f %8.2f %9.0f %9.0f %9s'
              % (i, r['code'], r['name'][:10], r['board'], r['vr'],
                 r['amount'] / 1e8, r['chg'] or 0, r['turnover'] or 0,
                 r['net'] / 1e4, r['xlarge'] / 1e4, prog))


if __name__ == '__main__':
    sys.exit(main())
