# -*- coding: utf-8 -*-
"""历史交易日资金流榜单：东财数据中心个股资金流报表。

数据源（实测 2026-11-25）：
  东财数据中心 RPT_DMSK_TS_STOCKNEW
    https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPT_DMSK_TS_STOCKNEW
    filter=(TRADE_DATE='2026-11-24')
    单页上限 500 条，实测一次请求 0.31 秒可取 5207 只 × 31 字段。
    这是全市场按交易日拉资金流的最快路径（东财 push2 的 ulist/clist
    只能取当日，历史需逐只走 fflow/daykline，5580 只要几分钟）。

  字段口径（实测）：
    SUPERDEAL_INFLOW / SUPERDEAL_OUTFLOW  超大单流入/流出
    BIGDEAL_INFLOW   / BIGDEAL_OUTFLOW    大单流入/流出
    主力净额 = (超大流入-超大流出) + (大流入-大流出)
    实测平安银行 11-24: 超大 +2.69亿, 大单 -1.35亿 => 主力 +1.34亿
    与东财当日 f62 口径一致（超大单 + 大单）。

用法：
    python3 moneyflow_history.py --date 2026-11-24 --top 20
    python3 moneyflow_history.py --date 2026-11-24 --out /tmp/x.csv --html /tmp/x.html
"""
import argparse
import csv
import json
import os
import time
from datetime import datetime

import requests

H = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
     '(KHTML, like Gecko) Chrome/120.0 Safari/537.36',
     'Referer': 'https://data.eastmoney.com/'}
H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}

DC_API = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
REPORT = 'RPT_DMSK_TS_STOCKNEW'
PAGE_SIZE = 500

A_SHARE_TYPES = (1, 8, 9, 11)
STOCK_DB = '/Users/whyszsy/CodeBuddy/hikyuu-project/data/stock.db'


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    if code.startswith(('43', '83', '87', '88', '92')):
        return '北交所'
    return '主板'


def limit_pct(code, name):
    if name and 'ST' in name.upper():
        return 5.0
    if code.startswith(('30', '301', '68')):
        return 20.0
    return 10.0


def load_whitelist(db_path=STOCK_DB):
    """从本地 stock.db 读 A 股白名单（排除基金/债券/退市）。"""
    if not os.path.exists(db_path):
        return None
    try:
        import sqlite3
        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            'select code from Stock where type in (%s)' % ','.join(str(t) for t in A_SHARE_TYPES)
        ).fetchall()
        conn.close()
        return set(r[0] for r in rows)
    except Exception:
        return None


def fetch_day(date, page_size=PAGE_SIZE, tries=4, pause=1.2):
    """拉取指定交易日的全市场资金流，返回 (rows, count)。

    rows 为 list[dict]，已归一化字段。
    """
    filt = "(TRADE_DATE%3D%27{date}%27)".format(date=date)
    out = []
    page = 1
    total = 0
    while True:
        url = ('{api}?reportName={rp}&columns=ALL&filter={f}'
               '&pageNumber={pn}&pageSize={ps}&sortColumns=SECURITY_CODE&sortTypes=1'
               '&source=WEB&client=WEB').format(
            api=DC_API, rp=REPORT, f=filt, pn=page, ps=page_size)
        data = None
        for i in range(tries):
            try:
                r = requests.get(url, headers=H, timeout=25)
                if r.status_code == 200:
                    data = r.json()
                    break
            except Exception:
                pass
            time.sleep(pause * (i + 1))
        if data is None:
            break
        res = data.get('result') or {}
        rows = res.get('data') or []
        if not rows:
            break
        total = res.get('count') or total
        for x in rows:
            out.append(_normalize(x))
        if len(out) >= total:
            break
        page += 1
        time.sleep(0.3)
    return (out, total)


def _f(v, default=None):
    try:
        if v is None:
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _normalize(x):
    """把东财报表行归一化为统一的资金流字段。

    买入占比字段的口径（实测 2026-11-26，30/30 样本精确成立）：
        BUY_SUPERDEAL_RATIO = 超大单买入额 / 当日总买入额
        BUY_BIGDEAL_RATIO   = 大单买入额   / 当日总买入额
        RATIO               = 上面两者之和
      验证方式一：各档反推的总买入额（流入 / 占比）相互一致，
                  相对差异中位 0.0006、最大 0.0034。
      验证方式二：反推的总买入额与新浪的当日成交额吻合（误差 ≤ 0.4%）。
      即「当日总买入额 = 当日总成交额」（每笔成交都有一方是买方）。
    """
    code = (x.get('SECURITY_CODE') or '').strip()
    name = (x.get('SECURITY_NAME_ABBR') or '').strip()
    sup_in = _f(x.get('SUPERDEAL_INFLOW'), 0) or 0
    sup_out = _f(x.get('SUPERDEAL_OUTFLOW'), 0) or 0
    big_in = _f(x.get('BIGDEAL_INFLOW'), 0) or 0
    big_out = _f(x.get('BIGDEAL_OUTFLOW'), 0) or 0
    sup_net = sup_in - sup_out
    big_net = big_in - big_out
    main_net = sup_net + big_net
    close = _f(x.get('CLOSE_PRICE'))
    chg = _f(x.get('CHANGE_RATE'))
    buy_sup_ratio = _f(x.get('BUY_SUPERDEAL_RATIO'))
    buy_big_ratio = _f(x.get('BUY_BIGDEAL_RATIO'))
    # 反推当日总买入额（= 总成交额）
    total_buy = None
    if buy_sup_ratio and sup_in:
        total_buy = sup_in / buy_sup_ratio
    elif buy_big_ratio and big_in:
        total_buy = big_in / buy_big_ratio
    return dict(
        source='eastmoney', date=date_of(x), code=code, name=name,
        board=board_of(code), limit_pct=limit_pct(code, name),
        price=close, chg=chg, turnover=_f(x.get('TURNOVERRATE')),
        sup_net=sup_net, big_net=big_net, main_net=main_net,
        sup_in=sup_in, sup_out=sup_out, big_in=big_in, big_out=big_out,
        ratio=_f(x.get('RATIO')),
        # 买入占比（小数，1.0 = 100%）
        buy_sup_ratio=buy_sup_ratio, buy_big_ratio=buy_big_ratio,
        # 由占比反推的当日总买入额
        total_buy=total_buy,
        # 全单净额：无法由该报表直接得出（缺中小单），留空
        net_all=None,
    )


def date_of(x):
    d = x.get('TRADE_DATE') or ''
    return str(d)[:10]


def fetch_sina_snapshot():
    """取新浪全市场资金流快照，返回 dict[code] = 原始记录。

    新浪的口径是「全单净额」（流入-流出），与东财的「主力净额」（超大单+大单）
    不同口径；两者交叉验证方向是否一致。
    实测（流入+流出）/成交额 的中位数为 0.96，即新浪口径自洽。
    """
    url = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
           'MoneyFlow.ssl_bkzj_ssggzj?page=1&num=7000&sort=opendate&asc=0&daima=')
    for i in range(3):
        try:
            r = requests.get(url, headers=H_SINA, timeout=40)
            if r.status_code == 200:
                txt = r.text.strip()
                if not txt or txt == '[]':
                    return {}
                d = json.loads(txt)
                out = {}
                for x in d:
                    if isinstance(x, dict):
                        out[x.get('symbol', '')[-6:]] = x
                return out
        except Exception:
            pass
        time.sleep(1.0 * (i + 1))
    return {}


def _sina_num(x, k, scale=1.0):
    try:
        return float(x.get(k, 0)) * scale
    except (TypeError, ValueError):
        return 0.0


CSV_FIELDS = ['排名', '代码', '名称', '板块', '收盘价', '涨跌幅%', '换手%',
              '主力净额(万)', '超大单净额(万)', '大单净额(万)',
              '超大单流入(万)', '超大单流出(万)', '大单流入(万)', '大单流出(万)',
              '买入超大单占比%', '买入大单占比%', '主力买入占比%',
              '当日总买入额(万)',
              '新浪全单净额(万)', '新浪超大单(万)', '新浪成交额(亿)',
              '涨停幅度%', '是否涨停', '交易日', '数据源']


def build_rows(rows, whitelist=None, sina=None):
    """按主力净额排序，生成输出行（含排名）。

    sina 为新浪快照 dict[code] = 原始记录，用于附上另一口径做交叉验证。
    """
    if whitelist is not None:
        rows = [r for r in rows if r['code'] in whitelist]
    rows = sorted(rows, key=lambda r: r['main_net'], reverse=True)
    sina = sina or {}
    out = []
    for i, r in enumerate(rows, 1):
        s = sina.get(r['code'])
        out.append({
            '排名': i,
            '代码': r['code'],
            '名称': r['name'],
            '板块': r['board'],
            '收盘价': r['price'],
            '涨跌幅%': round(r['chg'], 2) if r.get('chg') is not None else None,
            '换手%': round(r['turnover'], 2) if r.get('turnover') is not None else None,
            '主力净额(万)': round(r['main_net'] / 1e4, 1),
            '超大单净额(万)': round(r['sup_net'] / 1e4, 1),
            '大单净额(万)': round(r['big_net'] / 1e4, 1),
            '超大单流入(万)': round(r['sup_in'] / 1e4, 1),
            '超大单流出(万)': round(r['sup_out'] / 1e4, 1),
            '大单流入(万)': round(r['big_in'] / 1e4, 1),
            '大单流出(万)': round(r['big_out'] / 1e4, 1),
            '买入超大单占比%': (round(r['buy_sup_ratio'] * 100, 2)
                         if r.get('buy_sup_ratio') is not None else None),
            '买入大单占比%': (round(r['buy_big_ratio'] * 100, 2)
                        if r.get('buy_big_ratio') is not None else None),
            '主力买入占比%': (round(r['ratio'] * 100, 2)
                        if r.get('ratio') is not None else None),
            '当日总买入额(万)': (round(r['total_buy'] / 1e4, 1)
                          if r.get('total_buy') is not None else None),
            '新浪全单净额(万)': (round(_sina_num(s, 'netamount') / 1e4, 1) if s else None),
            '新浪超大单(万)': (round(_sina_num(s, 'r0_net') / 1e4, 1) if s else None),
            '新浪成交额(亿)': (round(_sina_num(s, 'amount') / 1e8, 3) if s else None),
            '涨停幅度%': r['limit_pct'],
            '是否涨停': '是' if (r.get('chg') or 0) >= r['limit_pct'] - 0.01 else '',
            '交易日': r['date'],
            '数据源': 'eastmoney',
        })
    return out


def write_csv(path, rows):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='', extrasaction='ignore')
        w.writeheader()
        for r in rows:
            w.writerow(r)
    print('CSV 已写入 %s (%d 行)' % (path, len(rows)))


def write_html(path, date_str, inflow, outflow, total, elapsed):
    """输出 HTML 报告：净流入 TOP 与净流出 TOP 两张表（双口径对照）。"""
    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    def num(v, digits=1):
        return '-' if v is None else ('%.*f' % (digits, v))

    def cls(v):
        if v is None:
            return ''
        return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')

    def table(rows):
        trs = []
        for r in rows:
            nm = r['主力净额(万)']
            sn = r.get('新浪全单净额(万)')
            # 单元格顺序与表头严格一致（15 列）：
            # # 代码 名称 板块 收盘价 涨跌幅 主力净额 超大单 大单
            # 买入超大% 买入大单% 主力买入% 新浪全单 换手 涨停
            trs.append(
                '<tr>'
                '<td class="num">%d</td>'          # 1 排名
                '<td class="mono">%s</td>'        # 2 代码
                '<td>%s</td>'                     # 3 名称
                '<td class="tag">%s</td>'         # 4 板块
                '<td class="num">%s</td>'         # 5 收盘价
                '<td class="num %s">%s</td>'      # 6 涨跌幅%
                '<td class="num %s">%s</td>'      # 7 主力净额
                '<td class="num %s">%s</td>'      # 8 超大单
                '<td class="num %s">%s</td>'      # 9 大单
                '<td class="num">%s</td>'         # 10 买入超大%
                '<td class="num">%s</td>'         # 11 买入大单%
                '<td class="num">%s</td>'         # 12 主力买入%
                '<td class="num %s">%s</td>'      # 13 新浪全单
                '<td class="num">%s</td>'         # 14 换手%
                '<td class="tag">%s</td>'         # 15 涨停
                '</tr>'
                % (r['排名'], esc(r['代码']), esc(r['名称']), esc(r['板块']),
                   num(r['收盘价'], 2),
                   cls(r.get('涨跌幅%')), num(r.get('涨跌幅%'), 2),
                   cls(nm), num(nm),
                   cls(r.get('超大单净额(万)')), num(r.get('超大单净额(万)')),
                   cls(r.get('大单净额(万)')), num(r.get('大单净额(万)')),
                   num(r.get('买入超大单占比%'), 2),
                   num(r.get('买入大单占比%'), 2),
                   num(r.get('主力买入占比%'), 2),
                   cls(sn), num(sn),
                   num(r.get('换手%'), 2),
                   esc(r.get('是否涨停') or '')))
        return '\n'.join(trs)

    # 口径一致性统计
    both = [r for r in inflow + outflow if r.get('新浪全单净额(万)') is not None]
    agree = sum(1 for r in both
                if (r['主力净额(万)'] > 0) == (r['新浪全单净额(万)'] > 0))
    # 方向相反者：主力净流入但全单净流出，即大单流入、中小单流出
    split_rows = [r for r in both
                  if (r['主力净额(万)'] > 0) != (r['新浪全单净额(万)'] > 0)]
    split_html = ''
    if split_rows:
        items = ''.join(
            '<tr><td class="mono">{code}</td><td>{name}</td>'
            '<td class="num {c1}">{main}</td>'
            '<td class="num {c2}">{all}</td>'
            '<td class="num {c3}">{chg}</td></tr>'.format(
                code=esc(r['代码']), name=esc(r['名称']),
                c1='pos' if r['主力净额(万)'] > 0 else 'neg',
                main=num(r['主力净额(万)'], 0),
                c2='pos' if r['新浪全单净额(万)'] > 0 else 'neg',
                all=num(r['新浪全单净额(万)'], 0),
                c3='pos' if (r.get('涨跌幅%') or 0) > 0 else 'neg',
                chg=num(r.get('涨跌幅%'), 2))
            for r in split_rows)
        split_html = (
            '<h2>资金结构分歧（大单流入 / 中小单流出）</h2>'
            '<p class="lead">以下 ' + str(len(split_rows)) + ' 只票的主力口径（超大单+大单）'
            '与全单口径方向相反：大资金在净流入，而中小单在净流出，差额即为中小单的派发量。'
            '这类形态常出现在主力吸筹、散户接盘阶段。</p>'
            '<div class="tbl"><table>'
            '<thead><tr><th>代码</th><th>名称</th><th>主力净额(万)</th>'
            '<th>全单净额(万)</th><th>涨跌%</th></tr></thead>'
            '<tbody>' + items + '</tbody></table></div>')

    html = HTML_TPL
    html = html.replace('{{DATE}}', date_str)
    html = html.replace('{{TOTAL}}', '%d' % total)
    html = html.replace('{{ELAPSED}}', '%.2f' % elapsed)
    html = html.replace('{{AGREE}}', '%d/%d' % (agree, len(both)))
    html = html.replace('{{SPLIT_BLOCK}}', split_html)
    html = html.replace('{{GEN_TIME}}', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    html = html.replace('{{IN_ROWS}}', table(inflow))
    html = html.replace('{{OUT_ROWS}}', table(outflow))
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 报告已写入 %s' % path)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>资金流入流出 TOP20 榜单</title><style>
*{box-sizing:border-box}
body{margin:0;padding:24px;font:14px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 4px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-bottom:14px;
display:flex;flex-wrap:wrap;gap:8px 28px;font-size:13px}
.meta b{color:#57606a;font-weight:600;margin-right:6px}
h2{font-size:15px;margin:22px 0 10px}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto}
table{border-collapse:collapse;width:100%;min-width:940px}
th,td{padding:8px 10px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a;position:sticky;top:0}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.tag{color:#57606a}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.note{color:#57606a;font-size:12px;margin-top:16px;line-height:1.9}
.lead{color:#57606a;font-size:13px;margin:0 0 10px;line-height:1.8}
</style></head><body>
<h1>资金流入流出 TOP20 榜单（{{DATE}}）</h1>
<div class="meta">
<span><b>交易日</b>{{DATE}}</span>
<span><b>全市场</b>{{TOTAL}} 只</span>
<span><b>取数耗时</b>{{ELAPSED}} 秒</span>
<span><b>生成时间</b>{{GEN_TIME}}</span>
<span><b>数据源</b>东方财富数据中心 + 新浪快照</span>
<span><b>双口径方向一致</b>{{AGREE}}</span>
</div>
<h2>主力净流入 TOP20</h2>
<div class="tbl"><table>
<thead><tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>收盘价</th><th>涨跌幅%</th>
<th>主力净额(万)</th><th>超大单(万)</th><th>大单(万)</th>
<th>买入超大%</th><th>买入大单%</th><th>主力买入%</th><th>新浪全单(万)</th>
<th>换手%</th><th>涨停</th></tr></thead>
<tbody>
{{IN_ROWS}}
</tbody></table></div>
<h2>主力净流出 TOP20</h2>
<div class="tbl"><table>
<thead><tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>收盘价</th><th>涨跌幅%</th>
<th>主力净额(万)</th><th>超大单(万)</th><th>大单(万)</th>
<th>买入超大%</th><th>买入大单%</th><th>主力买入%</th><th>新浪全单(万)</th>
<th>换手%</th><th>涨停</th></tr></thead>
<tbody>
{{OUT_ROWS}}
</tbody></table></div>
{{SPLIT_BLOCK}}
<p class="note">
<b>主力净额</b> = 超大单净额 + 大单净额（东财口径）；超大单/大单为流入减流出的净额。<br>
<b>买入超大%</b> = 超大单买入额 / 当日总买入额；<b>买入大单%</b> = 大单买入额 / 当日总买入额；
<b>主力买入%</b> = 两者之和。<br>
该口径经双向验证：各档用「买入额 ÷ 占比」反推出的总买入额相互一致
（相对差异中位 0.06%、最大 0.34%），且与新浪的当日成交额吻合（误差 ≤ 0.4%），
即「当日总买入额 = 当日总成交额」。<br>
<b>新浪全单(万)</b> = 流入 - 流出（新浪口径，含中小单）。两口径数值不可直接比较，
仅用于交叉验证资金方向是否一致——表中「双口径方向一致」即为两者同号的只数。<br>
数据源：东方财富数据中心个股资金流报表 RPT_DMSK_TS_STOCKNEW（按 TRADE_DATE 精确过滤）
与新浪全市场资金流快照。<br>
「涨停」列为该股当日是否触及涨停板（按所属板块的涨停幅度判定）。
</p>
</body></html>
"""


def main():
    ap = argparse.ArgumentParser(description='历史交易日资金流 TOP20 榜单')
    ap.add_argument('--date', required=True, help='交易日 YYYY-MM-DD')
    ap.add_argument('--top', type=int, default=20, help='榜单条数')
    ap.add_argument('--out', default='', help='CSV 输出路径')
    ap.add_argument('--html', default='', help='HTML 报告输出路径')
    ap.add_argument('--no-whitelist', action='store_true', help='不做 A 股白名单过滤')
    args = ap.parse_args()

    t0 = time.time()
    print('拉取 %s 的全市场资金流...' % args.date)
    rows, total = fetch_day(args.date)
    el = time.time() - t0
    if not rows:
        print('未取到数据，请确认该日是否为交易日')
        return
    print('  取到 %d 行 (报表总数 %s), 耗时 %.2f 秒' % (len(rows), total, el))

    wl = None if args.no_whitelist else load_whitelist()
    if wl is not None:
        before = len(rows)
        rows = [r for r in rows if r['code'] in wl]
        print('  A 股白名单过滤: %d -> %d 只' % (before, len(rows)))
    else:
        print('  未加载到本地白名单，不做过滤')

    sina = fetch_sina_snapshot()
    print('  新浪快照 %d 条（用于另一口径交叉验证）' % len(sina))

    built = build_rows(rows, sina=sina)
    inflow = built[:args.top]
    outflow = list(reversed(built[-args.top:]))
    # 流出榜的排名重编为 1..N（built 里是全市场排名，5201~5206 之类不便阅读）
    for i, r in enumerate(outflow, 1):
        r['排名'] = i

    both = [r for r in inflow + outflow if r.get('新浪全单净额(万)') is not None]
    agree = sum(1 for r in both
                if (r['主力净额(万)'] > 0) == (r['新浪全单净额(万)'] > 0))
    print('  双口径方向一致: %d/%d' % (agree, len(both)))

    print('\n=== 主力净流入 TOP%d ===' % args.top)
    for r in inflow:
        print('  %-7s %-9s %-6s %10.1f万  买超大%5.1f%% 买大单%5.1f%% 主力买%5.1f%%  涨跌%6s%%'
              % (r['代码'], r['名称'][:9], r['板块'], r['主力净额(万)'],
                 r.get('买入超大单占比%') or 0, r.get('买入大单占比%') or 0,
                 r.get('主力买入占比%') or 0, r['涨跌幅%']))
    print('\n=== 主力净流出 TOP%d ===' % args.top)
    for r in outflow:
        print('  %-7s %-9s %-6s %10.1f万  买超大%5.1f%% 买大单%5.1f%% 主力买%5.1f%%  涨跌%6s%%'
              % (r['代码'], r['名称'][:9], r['板块'], r['主力净额(万)'],
                 r.get('买入超大单占比%') or 0, r.get('买入大单占比%') or 0,
                 r.get('主力买入占比%') or 0, r['涨跌幅%']))

    if args.out:
        write_csv(args.out, built)
    if args.html:
        write_html(args.html, args.date, inflow, outflow, len(rows), el)


if __name__ == '__main__':
    main()
