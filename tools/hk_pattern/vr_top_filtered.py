# -*- coding: utf-8 -*-
"""量比 + 净流入 + 涨幅 三条件过滤后的量比榜。

<b>为什么需要过滤</b>：原始量比 TOP20 里混着「<b>放量出货</b>」的票 ——
量比只衡量<b>放量倍数</b>，不预示方向。实测 2026-12-18 上午的榜首
<code>*ST华西</code> 量比 16.32（最高），但跌 4.49%、净流出 4848 万
（占成交额 -44%），是典型的出货盘。照单操作风险很大。

<b>三条件</b>（可在命令行调参）：
  · <b>量比</b>    ≥ --min-vr（默认 5）
  · <b>净流入</b>  &gt; 0 且 净额占成交额 ≥ --min-net-ratio（默认 15%）
  · <b>涨幅</b>    ≥ --min-chg（默认 2%）
另加两条硬剔除：
  · <b>ST 股一律剔除</b>（涨跌幅限制 ±5%，流动性与风险都不同）
  · <b>净流出票剔除</b>（含「量比高但下跌」与「量比高但净流出」）

<b>量比口径</b>：标准分时量比 = 当日累计成交额 ÷ 过去 5 日<b>同时段</b>平均累计成交额
（行情软件口径，与 <code>monitor_realtime</code> 一致）。

用法：
    python3 tools/hk_pattern/vr_top_filtered.py --top 20
    python3 tools/hk_pattern/vr_top_filtered.py --top 20 --min-vr 3 --min-chg 0
"""
import argparse
import csv
import os
import sqlite3
import sys
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import monitor_realtime as mr  # noqa: E402

FIELDS = ['排名', '代码', '名称', '板块', '现价', '涨跌幅%', '量比', '成交额(亿)',
          '成交量(手)', '换手%', '流通市值(亿)', '全单净额(万)', '净额占成交额%',
          '昨日成交额(亿)', '昨5日均额(亿)', '涨停幅度%', '是否涨停',
          '命中提醒数', '命中口径', '最新提醒时间']

HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>量比 TOP __TOP__（三条件过滤）</title>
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
table{border-collapse:collapse;width:100%;min-width:1440px}
th,td{padding:5px 8px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.zt{background:#fff1f0;color:#cf222e;font-weight:600;border-radius:3px;padding:0 4px}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#3d444d;line-height:1.9}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#4a3a00;line-height:1.9}
.crit{background:#ffebe9;border:1px solid #ff8182;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#82071e;line-height:1.9}
</style></head><body>
<h1>量比 TOP __TOP__（三条件过滤后）</h1>
<div class="meta">
<span><b>数据时点</b>__TIME__</span>
<span><b>状态</b>__STATUS__</span>
<span><b>全市场</b>__NSAMPLE__ 只</span>
<span><b>有效样本</b>__NVALID__ 只</span>
<span><b>通过过滤</b>__NPASS__ 只</span>
<span><b>本轮耗时</b>__EL__ 秒</span>
</div>
<div class="kpi">
<div><div class="k">过滤条件</div><div class="v">量比≥__MINVR__</div></div>
<div><div class="k">净额占成交额≥</div><div class="v">__MINNR__%</div></div>
<div><div class="k">涨幅≥</div><div class="v">__MINCHG__%</div></div>
<div><div class="k">被剔除（出货/下跌）</div><div class="v">__NOUT__ 只</div></div>
<div><div class="k">被剔除（ST）</div><div class="v">__NST__ 只</div></div>
<div><div class="k">TOP1 量比</div><div class="v">__TOP1__</div></div>
</div>
<div class="tbl"><table>
<thead><tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>现价</th><th>涨跌%</th>
<th>量比</th><th>成交额(亿)</th><th>成交量(手)</th><th>换手%</th><th>流通市值(亿)</th>
<th>全单净额(万)</th><th>净额占比%</th><th>昨成交额(亿)</th><th>昨5日均额(亿)</th>
<th>涨停幅度</th><th>涨停</th><th>提醒数</th><th>命中口径</th></tr></thead>
<tbody>__ROWS__</tbody></table></div>
<div class="crit">
<b>被剔除的高量比出货票（量比高但跌 / 净流出）</b><br>
__OUTROWS__
</div>
<div class="note">
<b>过滤口径</b><br>
1. <b>量比</b> = 当日累计成交额 ÷ 过去 5 日<b>同时段</b>平均累计成交额（行情软件标准分时口径）；<br>
2. <b>净流入</b> 取全单净额（超大单+大单+中单+小单），要求为正且占成交额 ≥ __MINNR__%；<br>
3. <b>涨幅</b> 为相对昨收的百分比，要求 ≥ __MINCHG__%；<br>
4. <b>ST 股一律剔除</b>：±5% 涨跌幅限制与主板不同，流动性与风险都不可比；<br>
5. <b>涨停幅度</b>按各板块限制计算（主板 10%、创业板/科创板 20%、ST 5%）。
</div>
<div class="warn">
<b>解读提醒</b><br>
1. 三条件过滤提高的是<b>信号质量</b>，不是胜率 —— 样本量小、且当日普涨时全部满足。<br>
2. 净额与上涨<b>同步</b>，是成交的拆分，不是因果。<br>
3. 涨停票的净流入里含大量<b>封单排队</b>的成交，次日可能无法成交。<br>
4. 未计交易成本，仅供参考，不构成投资建议。
</div>
</body></html>
"""


def _cls(v):
    if v is None:
        return 'flat'
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


def load_alerts(db_path, trade_date):
    """取当日各票的提醒数与命中口径（用于交叉验证监控是否也看到了）。"""
    try:
        conn = sqlite3.connect('file:%s?mode=ro' % db_path, uri=True)
        rows = conn.execute(
            'select code, count(*), group_concat(distinct source), max(ts) '
            'from alert_event where trade_date=? group by code', (trade_date,)).fetchall()
        conn.close()
        return {r[0]: dict(n=r[1], sources=r[2] or '', last=r[3]) for r in rows}
    except Exception:
        return {}


def rows_from_csv(path):
    """从已保存的量比 TOP CSV 读回，用于复盘某个历史时点。

    <b>坑</b>：<code>vr_top_report.py</code> 的 CSV 里，
    「昨日成交额(亿)」是<b>分母（5 日同时段累计均额）</b>而非昨日单日成交额，
    「昨5日均额(亿)」才是分母 ÷ 5。两者差 5 倍，不要搞混。
    """
    out = []
    with open(path, encoding='utf-8-sig') as f:
        for r in csv.DictReader(f):
            def g(k, scale=1.0):
                v = r.get(k)
                try:
                    return float(v) * scale if v not in ('', '-', None) else None
                except (TypeError, ValueError):
                    return None
            base = (g('昨日成交额(亿)', 1e8) or 0)
            out.append(dict(
                code=r['代码'], name=r['名称'],
                board=r.get('板块') or mr.board_of(r['代码']),
                price=g('现价'), chg=g('涨跌幅%'), vr=g('量比'),
                amount=(g('成交额(亿)', 1e8) or 0),
                vol=g('成交量(手)', 100.0) or 0,
                turnover=g('换手%'), mcap=g('流通市值(亿)'),
                net=(g('全单净额(万)', 1e4) or 0),
                net_ratio=g('净额占成交额%') or 0,
                base_amount=base, base_days=(g('昨5日均额(亿)', 1e8) or 0)))
    return out, len(out)


def main():
    ap = argparse.ArgumentParser(description='量比三条件过滤清单')
    ap.add_argument('--top', type=int, default=20, help='输出条数')
    ap.add_argument('--min-vr', type=float, default=5.0, help='量比下限')
    ap.add_argument('--min-net-ratio', type=float, default=15.0, help='净额占成交额下限（%%）')
    ap.add_argument('--min-chg', type=float, default=2.0, help='涨幅下限（%%）')
    ap.add_argument('--min-amount', type=float, default=1e6, help='成交额下限（元）')
    ap.add_argument('--baseline-cache', default='/tmp/hk_intraday_baseline.json')
    ap.add_argument('--alerts-db', default='/Users/whyszsy/hikyuu/monitor_snapshots/alerts.db')
    ap.add_argument('--from-csv', default='',
                    help='从已有的量比 TOP CSV 过滤（不重新抓取），用于复盘某个历史时点')
    ap.add_argument('--csv', default='')
    ap.add_argument('--html', default='')
    args = ap.parse_args()

    t0 = datetime.now()
    if args.from_csv:
        rows, snap_n = rows_from_csv(args.from_csv)
    else:
        snap = mr.fetch_snapshot()
        if not snap:
            print('快照获取失败')
            return
        meta = mr.load_meta()
        baseline = mr.load_intraday_baseline(cache_path=args.baseline_cache)
        idx, frac = mr.elapsed_bar()
        snap_n = len(snap)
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
                code=code, name=meta.get(code) or x['name'],
                board=mr.board_of(code),
                price=x['price'], chg=x['chg'], vr=amt / base,
                amount=amt, vol=amt / x['price'] / 100.0 if x['price'] else 0,
                turnover=turn, mcap=cap,
                net=x['net'] or 0, net_ratio=x['net_ratio'] or 0,
                base_amount=base, base_days=base / 5.0 if base else 0))

    # 分流：出货票（跌 或 净流出/净额占比不足）vs 候选
    passed = []
    out_rows = []
    n_st = 0
    for r in rows:
        is_st = 'ST' in (r['name'] or '').upper()
        vr_ok = r['vr'] >= args.min_vr
        net_ok = r['net'] > 0 and r['net_ratio'] >= args.min_net_ratio
        chg_ok = r['chg'] is not None and r['chg'] >= args.min_chg
        if is_st:
            n_st += 1
            if vr_ok:
                out_rows.append((r, 'ST 股'))
            continue
        if vr_ok and not (net_ok and chg_ok):
            # 剔除原因要能区分「真净流出」与「净流入但占比不足」
            why = []
            if r['net'] <= 0:
                why.append('净流出')
            elif r['net_ratio'] < args.min_net_ratio:
                why.append('净额占比不足')
            if not chg_ok:
                why.append('涨幅不足')
            out_rows.append((r, '+'.join(why)))
            continue
        if vr_ok and net_ok and chg_ok:
            passed.append(r)

    passed.sort(key=lambda r: -r['vr'])
    out_rows.sort(key=lambda x: -x[0]['vr'])
    top = passed[:args.top]
    el = (datetime.now() - t0).total_seconds()
    status = mr.market_state()

    # 涨停判定：按各板块的涨跌幅限制
    def limit_of(r):
        return mr.limit_pct(r['code'], r['name'])

    alerts = load_alerts(args.alerts_db, datetime.now().strftime('%Y%m%d'))

    print('有效样本 %d 只，过滤通过 %d 只，耗时 %.2f 秒' % (len(rows), len(passed), el))
    print('\n%-4s %-8s %-11s %-6s %7s %8s %7s %9s %8s %10s %8s' % (
        '#', '代码', '名称', '板块', '现价', '涨跌%', '量比', '成交额亿',
        '换手%', '净额万', '占比%'))
    for i, r in enumerate(top, 1):
        a = alerts.get(r['code'])
        print('%-4d %-8s %-11s %-6s %7.2f %8.2f %7.2f %9.2f %8.2f %10.0f %8.1f%s' % (
            i, r['code'], (r['name'] or '')[:10], r['board'], r['price'] or 0,
            r['chg'] or 0, r['vr'], r['amount'] / 1e8, r['turnover'] or 0,
            r['net'] / 1e4, r['net_ratio'] or 0,
            ('  提醒%d条' % a['n']) if a else ''))

    if args.csv:
        with open(args.csv, 'w', newline='', encoding='utf-8-sig') as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            w.writeheader()
            for i, r in enumerate(top, 1):
                a = alerts.get(r['code'])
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
                    '昨5日均额(亿)': round(r['base_days'] / 1e8, 3),
                    '涨停幅度%': limit_of(r),
                    '是否涨停': '是' if (r['chg'] or 0) >= limit_of(r) - 0.3 else '',
                    '命中提醒数': a['n'] if a else 0,
                    '命中口径': a['sources'] if a else '',
                    '最新提醒时间': a['last'] if a else ''})
        print('\nCSV 已写入 %s' % args.csv)

    if args.html:
        body = ''
        for i, r in enumerate(top, 1):
            a = alerts.get(r['code'])
            lim = limit_of(r)
            zt = (r['chg'] or 0) >= lim - 0.3
            body += ('<tr><td class="num">%d</td><td class="mono">%s</td><td>%s</td>'
                     '<td>%s</td><td class="num">%.2f</td><td class="num %s">%+.2f</td>'
                     '<td class="num">%.2f</td><td class="num">%.3f</td>'
                     '<td class="num">%.0f</td><td class="num">%.2f</td><td class="num">%.1f</td>'
                     '<td class="num %s">%+.0f</td><td class="num">%.1f</td>'
                     '<td class="num">%.3f</td><td class="num">%.3f</td>'
                     '<td class="num">%.0f%%</td><td>%s</td><td class="num">%s</td><td>%s</td></tr>'
                     % (i, r['code'], r['name'], r['board'], r['price'] or 0,
                        _cls(r['chg']), r['chg'] or 0, r['vr'], r['amount'] / 1e8,
                        r['vol'], r['turnover'] or 0, r['mcap'] or 0,
                        _cls(r['net']), r['net'] / 1e4, r['net_ratio'] or 0,
                        r['base_amount'] / 1e8, r['base_days'] / 1e8,
                        lim,
                        '<span class="zt">涨停</span>' if zt else '',
                        a['n'] if a else 0,
                        (a['sources'] if a else '')[:40]))
        out_body = ''
        for r, why in out_rows[:12]:
            out_body += ('%s %s 量比%.2f %+.2f%% 净额%+.0f万（%s）<br>'
                         % (r['code'], r['name'], r['vr'], r['chg'] or 0,
                            r['net'] / 1e4, why))
        h = HTML_TPL
        h = h.replace('__TOP__', str(args.top))
        h = h.replace('__TIME__', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
        h = h.replace('__STATUS__', status)
        h = h.replace('__NSAMPLE__', '{:,}'.format(snap_n))
        h = h.replace('__NVALID__', '{:,}'.format(len(rows)))
        h = h.replace('__NPASS__', '{:,}'.format(len(passed)))
        h = h.replace('__EL__', '%.2f' % el)
        h = h.replace('__MINVR__', str(args.min_vr))
        h = h.replace('__MINNR__', str(args.min_net_ratio))
        h = h.replace('__MINCHG__', str(args.min_chg))
        h = h.replace('__NOUT__', str(len(out_rows)))
        h = h.replace('__NST__', str(n_st))
        h = h.replace('__TOP1__', '%.2f' % (top[0]['vr'] if top else 0))
        h = h.replace('__OUTROWS__', out_body or '（无）')
        h = h.replace('__ROWS__', body)
        with open(args.html, 'w', encoding='utf-8') as f:
            f.write(h)
        print('HTML 已写入 %s' % args.html)


if __name__ == '__main__':
    main()
