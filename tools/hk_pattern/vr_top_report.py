# -*- coding: utf-8 -*-
"""量比 TOP N 清单（收盘后为全天量比，盘中为分时口径）。

量比口径
  标准分时量比 = 当日累计成交额 ÷ 过去 5 日<b>同时段</b>平均累计成交额
  （行情软件口径；收盘后分母即「过去 5 日全天均额」）

用法：
    python3 vr_top_report.py --top 20 \
        --csv /Users/whyszsy/hikyuu/vr_top20_20261209.csv \
        --html /Users/whyszsy/hikyuu/vr_top20_20261209.html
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

FIELDS = ['排名', '代码', '名称', '板块', '现价', '涨跌幅%', '量比', '成交额(亿)',
          '成交量(手)', '换手%', '流通市值(亿)', '全单净额(万)', '净额占成交额%',
          '昨日成交额(亿)', '昨5日均额(亿)']

HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>量比 TOP __TOP__ 清单</title>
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
table{border-collapse:collapse;width:100%;min-width:1280px}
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
<h1>量比 TOP __TOP__ 清单</h1>
<div class="meta">
<span><b>数据时点</b>__TIME__</span>
<span><b>状态</b>__STATUS__</span>
<span><b>全市场</b>__NSAMPLE__ 只</span>
<span><b>有效样本</b>__NVALID__ 只</span>
<span><b>数据源</b>新浪全市场快照 + 本地 H5 分时基准</span>
<span><b>本轮耗时</b>__EL__ 秒</span>
</div>
<div class="kpi">
<div><div class="k">全市场成交额</div><div class="v">__AMT__ 亿</div></div>
<div><div class="k">量比中位数</div><div class="v">__MED__</div></div>
<div><div class="k">量比 ≥2 的家数</div><div class="v">__N2__</div></div>
<div><div class="k">量比 ≥5 的家数</div><div class="v">__N5__</div></div>
<div><div class="k">TOP1 量比</div><div class="v">__TOP1__</div></div>
<div><div class="k">上涨家数</div><div class="v">__NUP__</div></div>
</div>
<div class="tbl"><table>
<thead><tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>现价</th><th>涨跌%</th>
<th>量比</th><th>成交额(亿)</th><th>成交量(手)</th><th>换手%</th><th>流通市值(亿)</th>
<th>全单净额(万)</th><th>净额占比%</th><th>昨成交额(亿)</th><th>昨5日均额(亿)</th></tr></thead>
<tbody>__ROWS__</tbody></table></div>
<div class="note">
<b>口径说明</b><br>
1. <b>量比</b> = 当日累计成交额 ÷ 过去 5 日<b>同时段</b>平均累计成交额
（行情软件口径；收盘后分母即「过去 5 日全天均额」）；<br>
2. 分时基准取自本地 H5 5 分钟数据（每只 48 根 bar），
已排除当日，仅用之前的交易日；<br>
3. <b>昨成交额</b>与<b>昨5日均额</b>为计算量比的分母来源，便于核对；<br>
4. 流通市值由「成交额 ÷ 换手率」推算（两者同为当日口径）。
</div>
<div class="warn">
<b>解读提醒</b><br>
1. <b>量比只衡量「量能放大倍数」，不预示方向</b>：量比高但股价下跌，
   反而是<b>抛压释放</b>的信号。<br>
2. 放量需结合涨跌方向、涨跌幅位置与资金流综合判断，不能单独作为买入依据。<br>
3. 量比极端值（&gt;10）多见于小盘股与次新股，流动性风险高。<br>
4. 资金流是「成交的拆分」，净流入与上涨同步，不是因果。<br>
5. 未计交易成本，仅供参考，不构成投资建议。
</div>
</body></html>
"""


def _cls(v):
    if v is None:
        return ''
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


def main():
    ap = argparse.ArgumentParser(description='量比 TOP N 清单')
    ap.add_argument('--top', type=int, default=20, help='输出条数')
    ap.add_argument('--csv', default='', help='CSV 输出')
    ap.add_argument('--html', default='', help='HTML 输出')
    ap.add_argument('--min-amount', type=float, default=1e6, help='成交额下限（元）')
    ap.add_argument('--baseline-cache', default='/tmp/hk_intraday_baseline.json')
    args = ap.parse_args()

    t0 = datetime.now()
    snap = mr.fetch_snapshot()
    if not snap:
        print('快照获取失败')
        return
    meta = mr.load_meta()
    baseline = mr.load_intraday_baseline(cache_path=args.baseline_cache)
    idx, frac = mr.elapsed_bar()

    rows = []
    for code, x in snap.items():
        if code not in meta or code not in baseline:
            continue
        amt = x['amount'] or 0
        if amt <= args.min_amount:
            continue
        bl = baseline[code]
        j = min(idx, len(bl) - 1)
        base = bl[j - 1] if j > 0 else 0.0
        if idx < len(bl):
            base += (bl[idx] - base) * frac
        elif j > 0:
            base = bl[j]
        if base <= 0:
            continue
        turn = x['turnover']
        cap = (amt / (turn / 100.0) / 1e8) if turn else None
        rows.append(dict(
            code=code, name=meta.get(code) or x['name'], board=mr.board_of(code),
            price=x['price'], chg=x['chg'], vr=amt / base,
            amount=amt, vol=amt / x['price'] / 100.0 if x['price'] else 0,
            turnover=turn, mcap=cap,
            net=x['net'] or 0, net_ratio=x['net_ratio'] or 0,
            base_amount=base, base_days=base / 5.0 if base else 0))

    rows.sort(key=lambda r: -r['vr'])
    top = rows[:args.top]
    el = (datetime.now() - t0).total_seconds()
    status = mr.market_state()

    print('有效样本 %d 只，耗时 %.2f 秒' % (len(rows), el))
    print('\n%-4s %-8s %-11s %-6s %7s %8s %7s %9s %9s %8s %10s' % (
        '#', '代码', '名称', '板块', '现价', '涨跌%', '量比', '成交额亿',
        '成交量手', '换手%', '净额万'))
    for i, r in enumerate(top, 1):
        print('%-4d %-8s %-11s %-6s %7.2f %8.2f %7.2f %9.2f %9.0f %8.2f %10.0f' % (
            i, r['code'], (r['name'] or '')[:10], r['board'], r['price'] or 0,
            r['chg'] or 0, r['vr'], r['amount'] / 1e8, r['vol'], r['turnover'] or 0,
            r['net'] / 1e4))

    if args.csv:
        with open(args.csv, 'w', newline='', encoding='utf-8-sig') as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            w.writeheader()
            for i, r in enumerate(top, 1):
                w.writerow({
                    '排名': i, '代码': r['code'], '名称': r['name'], '板块': r['board'],
                    '现价': round(r['price'], 2) if r['price'] else '',
                    '涨跌幅%': round(r['chg'], 2) if r['chg'] is not None else '',
                    '量比': round(r['vr'], 2),
                    '成交额(亿)': round(r['amount'] / 1e8, 3),
                    '成交量(手)': round(r['vol'], 0),
                    '换手%': round(r['turnover'], 2) if r['turnover'] is not None else '',
                    '流通市值(亿)': round(r['mcap'], 1) if r['mcap'] else '',
                    '全单净额(万)': round(r['net'] / 1e4, 1),
                    '净额占成交额%': round(r['net_ratio'], 2),
                    '昨日成交额(亿)': round(r['base_amount'] / 1e8, 3),
                    '昨5日均额(亿)': round(r['base_days'] / 1e8, 3)})
        print('\nCSV 已写入 %s' % args.csv)

    if args.html:
        body = ''
        for i, r in enumerate(top, 1):
            body += ('<tr><td class="num">%d</td><td class="mono">%s</td><td>%s</td>'
                     '<td>%s</td><td class="num">%.2f</td><td class="num %s">%+.2f</td>'
                     '<td class="num rule">%.2f</td><td class="num">%.3f</td>'
                     '<td class="num">%.0f</td><td class="num">%.2f</td>'
                     '<td class="num">%.1f</td><td class="num %s">%+.0f</td>'
                     '<td class="num">%.1f</td><td class="num">%.3f</td>'
                     '<td class="num">%.3f</td></tr>'
                     % (i, r['code'], r['name'], r['board'], r['price'] or 0,
                        _cls(r['chg']), r['chg'] or 0, r['vr'], r['amount'] / 1e8,
                        r['vol'], r['turnover'] or 0, r['mcap'] or 0,
                        _cls(r['net']), r['net'] / 1e4, r['net_ratio'] or 0,
                        r['base_amount'] / 1e8, r['base_days'] / 1e8))
        vrs = sorted(r['vr'] for r in rows)
        h = HTML_TPL
        h = h.replace('__TOP__', str(args.top))
        h = h.replace('__TIME__', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
        h = h.replace('__STATUS__', status)
        h = h.replace('__NSAMPLE__', '{:,}'.format(len(snap)))
        h = h.replace('__NVALID__', '{:,}'.format(len(rows)))
        h = h.replace('__EL__', '%.2f' % el)
        h = h.replace('__AMT__', '%.0f' % (sum(r['amount'] for r in rows) / 1e8))
        h = h.replace('__MED__', '%.2f' % vrs[len(vrs) // 2])
        h = h.replace('__N2__', '{:,}'.format(sum(1 for v in vrs if v >= 2)))
        h = h.replace('__N5__', '{:,}'.format(sum(1 for v in vrs if v >= 5)))
        h = h.replace('__TOP1__', '%.2f' % (top[0]['vr'] if top else 0))
        h = h.replace('__NUP__', '{:,}'.format(
            sum(1 for r in rows if r['chg'] is not None and r['chg'] > 0)))
        h = h.replace('__ROWS__', body)
        with open(args.html, 'w', encoding='utf-8') as f:
            f.write(h)
        print('HTML 已写入 %s' % args.html)


if __name__ == '__main__':
    main()
