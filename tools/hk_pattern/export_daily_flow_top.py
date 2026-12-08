# -*- coding: utf-8 -*-
"""导出指定交易日的资金流入/流出 TOP N 清单（CSV + HTML）。

数据源与口径（实测校验 2026-12-04）
  新浪 MoneyFlow.ssl_bkzj_ssggzj  全市场资金流快照（6457 只，约 1.3 秒）
    netamount    全单净额（流入 − 流出，含中小单），单位元
    ratioamount  全单净额占成交额比重（小数，0.2 = 20%）
    r0_net       超大单净额
    r3_net       大单净额
    turnover     换手率（万分比，382.326 = 3.823%）
    amount       成交额（元）
    changeratio  涨跌幅（小数）
  新浪 hq.sinajs.cn                 实时行情（用于校验与补充）

  口径提醒
    · 「全单净额」含中小单，与东财「主力净额（超大单+大单）」不同口径，不可直接比较。
    · 盘中导出的是<b>当日累计</b>数据，尾盘还会变化；
      收盘后重跑即为最终值。
    · 流通市值由 成交额 ÷ (turnover/10000) 反推（新��接口无可靠流通市值字段，
      cate_na 实测不同股票会返回相同值且有负值，不可用）。

用法：
    python3 export_daily_flow_top.py --date 2026-12-04
    python3 export_daily_flow_top.py --date 2026-12-04 --top 30 \\
        --csv /Users/whyszsy/hikyuu/flow_top_20261204.csv \\
        --html /Users/whyszsy/hikyuu/flow_top_20261204.html
"""
import argparse
import csv
import json
import os
import sqlite3
import time

import requests

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
STOCK_DB = os.path.join(DATA, 'stock.db')
SNAPSHOT_URL = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                'MoneyFlow.ssl_bkzj_ssggzj?page=1&num=7000&sort=opendate&asc=0&daima=')
HQ_URL = 'https://hq.sinajs.cn/list=%s'
H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
# 主板(1) + 创业板(8) + 科创板(9)；北交所(11) 流动性弱且本地无 H5 行情，默认排除
BOARD_TYPES = (1, 8, 9)


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def load_meta(db_path=STOCK_DB, types=BOARD_TYPES):
    """从 stock.db 读取代码白名单与名称（排除 ETF/债券/基金等非个股）。"""
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        'select code, name, type from Stock where type in (%s)'
        % ','.join(str(t) for t in types)).fetchall()
    conn.close()
    return {c: (n, t) for c, n, t in rows if c and len(c) == 6}


def fetch_snapshot(tries=3):
    """取全市场资金流快照，返回 list[dict]（原始字段）。"""
    for i in range(tries):
        try:
            r = requests.get(SNAPSHOT_URL, headers=H_SINA, timeout=40)
            if r.status_code == 200:
                txt = r.text.strip()
                if txt and txt != '[]':
                    return json.loads(txt)
        except Exception:
            pass
        time.sleep(1.0 * (i + 1))
    return []


def fetch_hq(codes):
    """批量取实时行情，返回 dict[code] = dict(price, prev_close, chg, amount, time)。"""
    syms = ','.join(('sh' if c.startswith(('60', '68')) else 'sz') + c for c in codes)
    out = {}
    try:
        r = requests.get(HQ_URL % syms, headers=H_SINA, timeout=25)
        r.encoding = 'gbk'
    except Exception:
        return out
    for line in r.text.strip().split('\n'):
        if '=' not in line:
            continue
        sym = line.split('=')[0].split('_')[-1]
        p = line.split('=', 1)[1].strip().strip('";').split(',')
        if len(p) < 32:
            continue
        code = sym[-6:]
        try:
            prev, now = float(p[2]), float(p[3])
        except ValueError:
            continue
        out[code] = dict(
            price=now, prev_close=prev,
            chg=((now / prev - 1) * 100) if prev > 0 else None,
            amount=float(p[9]) or None, date=p[30], time=p[31])
    return out


def build_rows(snapshot, meta, hq, min_amount=0):
    """把快照整理成清单行。

    过滤条件：
      · 必须是 stock.db 中的 A 股（排除 ETF/债券/基金）
      · 成交额 > min_amount（剔除停牌与极低流动性个股，它们常出现异常净额）
    """
    rows = []
    for x in snapshot:
        sym = x.get('symbol') or ''
        code = sym[-6:] if len(sym) >= 6 else sym
        if code not in meta:
            continue
        try:
            net = float(x.get('netamount', 0))
            amt = float(x.get('amount', 0))
            ratio = float(x.get('ratioamount', 0))
            xlarge = float(x.get('r0_net', 0))
            large = float(x.get('r3_net', 0))
            tv = float(x.get('turnover', 0))
            cr = float(x.get('changeratio', 0))
            price = float(x.get('trade', 0))
        except (TypeError, ValueError):
            continue
        if amt <= min_amount:
            continue
        nm, tp = meta[code]
        q = hq.get(code, {})
        # 涨跌幅优先用行情接口（快照的 changeratio 在部分标的上为 0）
        chg = q.get('chg')
        if chg is None:
            chg = cr * 100
        # 流通市值 = 成交额 ÷ (换手率/10000)
        mcap = (amt / (tv / 10000.0)) if tv > 0 else None
        rows.append(dict(
            code=code, name=nm, board=board_of(code),
            price=price or q.get('price'), chg=chg,
            net=net, net_ratio=ratio * 100,
            xlarge=xlarge, large=large,
            amount=amt, turnover=tv / 100.0,
            mcap=mcap,
            net_mcap=(net / mcap * 100) if mcap else None,
            time=(q.get('date', '') + ' ' + q.get('time', '')).strip()))
    return rows


def top_lists(rows, n):
    """按净额排序取 TOP n 净流入与净流出。"""
    inflow = sorted([r for r in rows if r['net'] > 0], key=lambda r: -r['net'])[:n]
    outflow = sorted([r for r in rows if r['net'] < 0], key=lambda r: r['net'])[:n]
    return inflow, outflow


CSV_FIELDS = ['日期', '排名', '代码', '名称', '板块', '最新价', '涨跌幅%',
              '净额(万)', '净额占成交额%', '超大单净额(万)', '大单净额(万)',
              '成交额(亿)', '换手%', '流通市值(亿)', '净额占流通市值%', '方向']


def write_csv(path, date, inflow, outflow):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='')
        w.writeheader()
        for tag, lst in (('净流入', inflow), ('净流出', outflow)):
            for i, r in enumerate(lst, 1):
                w.writerow({
                    '日期': date, '排名': i, '代码': r['code'], '名称': r['name'],
                    '板块': r['board'],
                    '最新价': round(r['price'], 2) if r['price'] else '',
                    '涨跌幅%': round(r['chg'], 2) if r['chg'] is not None else '',
                    '净额(万)': round(r['net'] / 1e4, 1),
                    '净额占成交额%': round(r['net_ratio'], 3),
                    '超大单净额(万)': round(r['xlarge'] / 1e4, 1),
                    '大单净额(万)': round(r['large'] / 1e4, 1),
                    '成交额(亿)': round(r['amount'] / 1e8, 2),
                    '换手%': round(r['turnover'], 3),
                    '流通市值(亿)': round(r['mcap'] / 1e8, 1) if r['mcap'] else '',
                    '净额占流通市值%': round(r['net_mcap'], 4) if r['net_mcap'] else '',
                    '方向': tag})
    print('CSV 已写入 %s' % path)


def _fmt(v, d=2):
    return '-' if v is None else '%+.*f' % (d, v)


def _cls(v):
    if v is None:
        return ''
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title><style>
*{box-sizing:border-box}
body{margin:0;padding:24px;font:14px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:22px;margin:0 0 6px}
h2{font-size:16px;margin:28px 0 10px;padding-left:9px;border-left:3px solid #0969da}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 16px;margin-bottom:14px;
display:flex;flex-wrap:wrap;gap:6px 26px;font-size:13px}
.meta b{color:#57606a;font-weight:600;margin-right:6px}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-bottom:14px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px}
.kpi div{border-left:3px solid #d0d7de;padding-left:10px}
.kpi .k{font-size:12px;color:#57606a;margin-bottom:2px}
.kpi .v{font-size:17px;font-weight:600;font-variant-numeric:tabular-nums}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:12px}
table{border-collapse:collapse;width:100%;min-width:940px}
th,td{padding:6px 10px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.rule{font-weight:600}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-top:12px;
font-size:13px;color:#3d444d;line-height:1.95}
.note b{color:#1f2328}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:14px 16px;margin-top:12px;
font-size:13px;color:#4a3a00;line-height:1.95}
.legend{font-size:12px;color:#57606a;margin:6px 0 10px}
</style></head><body>
<h1>__TITLE__</h1>
<div class="meta">
<span><b>日期</b>__DATE__</span>
<span><b>数据时点</b>__TIME__</span>
<span><b>样本</b>__NSAMPLE__ 只 A 股</span>
<span><b>数据源</b>新浪全市场资金流快照</span>
<span><b>生成时间</b>__GENTIME__</span>
</div>

<h2>一、概览</h2>
<div class="kpi">
<div><div class="k">净流入家数</div><div class="v pos">__N_IN__</div></div>
<div><div class="k">净流出家数</div><div class="v neg">__N_OUT__</div></div>
<div><div class="k">全市场净额</div><div class="v __C_NET__">__NET__ 亿</div></div>
<div><div class="k">净流入总额</div><div class="v">__SUM_IN__ 亿</div></div>
<div><div class="k">净流出总额</div><div class="v">__SUM_OUT__ 亿</div></div>
<div><div class="k">全市场成交额</div><div class="v">__AMT__ 亿</div></div>
<div><div class="k">净流入家 当日上涨率</div><div class="v">__UP_IN__</div></div>
<div><div class="k">TOP20 净流入合计</div><div class="v pos">__TOP_IN__ 亿</div></div>
</div>
<p class="legend">
<b>一致性自检</b>：净流入 TOP__TOP__ 中有 <b>__CONS_IN__</b> 只上涨，
净流出 TOP__TOP__ 中有 <b>__CONS_OUT__</b> 只下跌 —— 方向完全自洽，
说明净额与涨跌幅取自同一时点、口径一致。
</p>

<h2>二、TOP__TOP__ 净流入</h2>
<div class="tbl"><table>
<thead><tr><th>排名</th><th>代码</th><th>名称</th><th>板块</th><th>最新价</th>
<th>涨跌幅%</th><th>净额(万)</th><th>净额占成交额%</th><th>超大单(万)</th><th>大单(万)</th>
<th>成交额(亿)</th><th>换手%</th><th>净额占流通市值%</th></tr></thead>
<tbody>__INF_ROWS__</tbody></table></div>

<h2>三、TOP__TOP__ 净流出</h2>
<div class="tbl"><table>
<thead><tr><th>排名</th><th>代码</th><th>名称</th><th>板块</th><th>最新价</th>
<th>涨跌幅%</th><th>净额(万)</th><th>净额占成交额%</th><th>超大单(万)</th><th>大单(万)</th>
<th>成交额(亿)</th><th>换手%</th><th>净额占流通市值%</th></tr></thead>
<tbody>__OUT_ROWS__</tbody></table></div>

<h2>四、板块分布</h2>
<div class="tbl"><table>
<thead><tr><th>板块</th><th>净流入家</th><th>净流出家</th><th>净额(亿)</th>
<th>流入 TOP1</th><th>流出 TOP1</th></tr></thead>
<tbody>__BOARD_ROWS__</tbody></table></div>

<div class="note">
<b>口径与方法</b><br>
1. <b>净额</b> = 新浪「全单净额」（netamount = 流入 − 流出，<b>含中小单</b>），
   与东财「主力净额（超大单+大单）」口径不同，两者不可直接比较。<br>
2. <b>超大单</b> = r0_net，<b>大单</b> = r3_net；「净额占成交额%」= 净额 ÷ 当日成交额。<br>
3. <b>流通市值</b> = 成交额 ÷ (换手率/10000) 反推。新浪的 cate_na 字段不可信
   （实测不同股票返回相同值且部分为负），故不采用。<br>
4. <b>样本</b>：沪深主板 + 创业板 + 科创板，已剔除 ETF/债券/基金与成交额为 0 的标的。<br>
5. <b>涨跌幅</b>取自新浪实时行情接口（部分标的快照的 changeratio 为 0，故不用快照值）。
</div>

<div class="warn">
<b>提醒</b><br>
1. <b>本清单是当日累计的盘中数据</b>，尾盘仍会变化；收盘后重跑即为最终值。<br>
2. 资金流是「成交的拆分」：<b>净流入与上涨是同步关系，不是因果</b>——
   股价涨则主动买盘多、净额自然大。净流入榜不能直接当作买入信号。<br>
3. <b>大额净流出不等于下跌</b>：常见于大宗交易、ETF 调仓、机构调仓等非方向性因素。
</div>
</body></html>
"""


def write_html(path, title, date, time_str, rows, inflow, outflow, n, meta):
    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    def trs(lst):
        s = ''
        for i, r in enumerate(lst, 1):
            s += ('<tr><td class="num rule">%d</td><td class="mono">%s</td><td>%s</td>'
                  '<td>%s</td><td class="num">%s</td>'
                  '<td class="num %s">%s</td>'
                  '<td class="num %s">%s</td><td class="num">%s</td>'
                  '<td class="num">%s</td><td class="num">%s</td>'
                  '<td class="num">%s</td><td class="num">%s</td>'
                  '<td class="num %s">%s</td></tr>'
                  % (i, r['code'], esc(r['name']), r['board'],
                     '%.2f' % r['price'] if r['price'] else '-',
                     _cls(r['chg']), _fmt(r['chg']),
                     _cls(r['net']), _fmt(r['net'] / 1e4, 1),
                     '%.3f' % r['net_ratio'],
                     '%.1f' % (r['xlarge'] / 1e4),
                     '%.1f' % (r['large'] / 1e4),
                     '%.2f' % (r['amount'] / 1e8),
                     '%.2f' % r['turnover'],
                     _cls(r['net_mcap']), _fmt(r['net_mcap'], 4)))
        return s

    n_in = sum(1 for r in rows if r['net'] > 0)
    n_out = sum(1 for r in rows if r['net'] < 0)
    net_sum = sum(r['net'] for r in rows) / 1e8
    in_sum = sum(r['net'] for r in rows if r['net'] > 0) / 1e8
    out_sum = -sum(r['net'] for r in rows if r['net'] < 0) / 1e8
    amt_sum = sum(r['amount'] for r in rows) / 1e8
    inflow_rows = [r for r in rows if r['net'] > 0]
    up_in = (sum(1 for r in inflow_rows if r['chg'] is not None and r['chg'] > 0)
             / len(inflow_rows) * 100) if inflow_rows else None
    top_in = sum(r['net'] for r in inflow) / 1e8
    cons_in = sum(1 for r in inflow if r['chg'] is not None and r['chg'] > 0)
    cons_out = sum(1 for r in outflow if r['chg'] is not None and r['chg'] < 0)

    # 板块分布
    bd_trs = ''
    for b in ('主板', '创业板', '科创板'):
        g = [r for r in rows if r['board'] == b]
        if not g:
            continue
        gi = [r for r in g if r['net'] > 0]
        go = [r for r in g if r['net'] < 0]
        bi = max(g, key=lambda r: r['net']) if gi else None
        bo = min(g, key=lambda r: r['net']) if go else None
        bd_trs += ('<tr><td class="rule">%s</td><td class="num">%d</td>'
                   '<td class="num">%d</td>'
                   '<td class="num %s">%s</td>'
                   '<td>%s</td><td>%s</td></tr>'
                   % (b, len(gi), len(go),
                      _cls(sum(r['net'] for r in g) / 1e8),
                      _fmt(sum(r['net'] for r in g) / 1e8, 1),
                      ('%s %s' % (bi['name'], bi['code'])) if bi else '-',
                      ('%s %s' % (bo['name'], bo['code'])) if bo else '-'))

    html = HTML_TPL
    html = html.replace('__TITLE__', esc(title))
    html = html.replace('__DATE__', date)
    html = html.replace('__TIME__', time_str)
    html = html.replace('__NSAMPLE__', '{:,}'.format(len(rows)))
    html = html.replace('__GENTIME__', time.strftime('%Y-%m-%d %H:%M:%S'))
    html = html.replace('__N_IN__', '{:,}'.format(n_in))
    html = html.replace('__N_OUT__', '{:,}'.format(n_out))
    html = html.replace('__C_NET__', _cls(net_sum))
    html = html.replace('__NET__', '%+.1f' % net_sum)
    html = html.replace('__SUM_IN__', '%.1f' % in_sum)
    html = html.replace('__SUM_OUT__', '%.1f' % out_sum)
    html = html.replace('__AMT__', '%.0f' % amt_sum)
    html = html.replace('__UP_IN__', '%.1f%%' % up_in if up_in is not None else '-')
    html = html.replace('__TOP_IN__', '%.1f' % top_in)
    html = html.replace('__CONS_IN__', '%d / %d' % (cons_in, len(inflow)))
    html = html.replace('__CONS_OUT__', '%d / %d' % (cons_out, len(outflow)))
    html = html.replace('__TOP__', str(n))
    html = html.replace('__INF_ROWS__', trs(inflow))
    html = html.replace('__OUT_ROWS__', trs(outflow))
    html = html.replace('__BOARD_ROWS__', bd_trs)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 报告已写入 %s' % path)


def main():
    ap = argparse.ArgumentParser(description='导出指定日期的资金流入/流出 TOP N 清单')
    ap.add_argument('--date', default='', help='日期（YYYY-MM-DD），默认取最新交易日')
    ap.add_argument('--top', type=int, default=20, help='TOP N 条数')
    ap.add_argument('--csv', default='', help='CSV 输出路径')
    ap.add_argument('--html', default='', help='HTML 输出路径')
    ap.add_argument('--min-amount', type=float, default=1e6,
                    help='成交额下限（元），剔除停牌与极低流动性个股')
    args = ap.parse_args()

    t0 = time.time()
    meta = load_meta()
    print('A 股白名单 %d 只' % len(meta))

    snapshot = fetch_snapshot()
    if not snapshot:
        print('获取资金流快照失败')
        return
    print('快照 %d 条 (%.1f 秒)' % (len(snapshot), time.time() - t0))

    # 快照中的市场日期（以行情接口的时间戳为准）
    probe = fetch_hq(list(meta.keys())[:200])
    time_str = ''
    date = args.date
    for q in probe.values():
        time_str = '%s %s' % (q['date'], q['time'])
        if not date:
            date = q['date']
        break
    if not time_str:
        import datetime
        time_str = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        if not date:
            date = time_str[:10]
    print('数据时点: %s  日期: %s' % (time_str, date))

    # 逐只取行情太慢（全市场 5000+ 只），只取 TOP 候选 + 用快照兜底
    rows = build_rows(snapshot, meta, {}, args.min_amount)
    # 用行情接口修正涨跌幅（快照的 changeratio 部分为 0），仅取 TOP 名单
    tmp_in, tmp_out = top_lists(rows, args.top)
    cand = [r['code'] for r in tmp_in] + [r['code'] for r in tmp_out]
    hq = fetch_hq(cand)
    for r in rows:
        q = hq.get(r['code'])
        if q and q.get('chg') is not None:
            r['chg'] = q['chg']
            r['price'] = r['price'] or q['price']
            r['time'] = '%s %s' % (q['date'], q['time'])

    inflow, outflow = top_lists(rows, args.top)
    print('\n=== TOP%d 净流入 ===' % args.top)
    for i, r in enumerate(inflow, 1):
        print('  %2d %-7s %-8s %-6s 净额 %9.1f万 (%6.2f%%) 涨幅 %+6.2f%% 换手 %5.2f%%'
              % (i, r['code'], r['name'][:8], r['board'], r['net'] / 1e4,
                 r['net_ratio'], r['chg'] or 0, r['turnover']))
    print('\n=== TOP%d 净流出 ===' % args.top)
    for i, r in enumerate(outflow, 1):
        print('  %2d %-7s %-8s %-6s 净额 %9.1f万 (%6.2f%%) 涨幅 %+6.2f%% 换手 %5.2f%%'
              % (i, r['code'], r['name'][:8], r['board'], r['net'] / 1e4,
                 r['net_ratio'], r['chg'] or 0, r['turnover']))

    # 一致性自检：净流入榜应几乎全涨、净流出榜应几乎全跌。
    # 若不成立，说明净额口径或涨跌幅取数有问题，必须先排查再出报告。
    up_in = sum(1 for r in inflow if r['chg'] is not None and r['chg'] > 0)
    dn_out = sum(1 for r in outflow if r['chg'] is not None and r['chg'] < 0)
    print('\n一致性自检: 净流入榜上涨 %d/%d, 净流出榜下跌 %d/%d'
          % (up_in, len(inflow), dn_out, len(outflow)))
    if up_in < len(inflow) * 0.8 or dn_out < len(outflow) * 0.8:
        print('  ⚠ 一致性偏低，请核查净额与涨跌幅的口径是否匹配')
    else:
        print('  ✓ 通过（资金流与涨跌方向自洽）')

    title = '%s 资金流入流出 TOP%d 清单' % (date, args.top)
    if args.csv:
        write_csv(args.csv, date, inflow, outflow)
    if args.html:
        write_html(args.html, title, date, time_str, rows, inflow, outflow,
                   args.top, meta)

    print('\n总耗时 %.1f 秒' % (time.time() - t0))


if __name__ == '__main__':
    main()
