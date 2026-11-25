# -*- coding: utf-8 -*-
"""个股资金流入流出分析：新浪逐日资金流 + 本地 H5 权威行情。

数据源组合（实测 2026-11-25）：
  新浪 MoneyFlow.ssl_qsfx_zjlrqs  逐日资金流（主力净额/超大单/占比）
    netamount  实测为全单净额（流入-流出），非主力口径
    r0_net     超大单净额
    ratioamount 主力净占比（小数）
    turnover   换手率（万分比，180.6 = 1.806%）
  本地 H5 sz_day.h5 / sh_day.h5   权威行情（开盘/最高/最低/收盘/成交额）
    用于校验新浪的收盘价，并补充成交额（新浪逐日接口无此字段）

口径提醒：新浪的 netamount 是全单净额，与东财的主力净额（超大单+大单）不同口径，
本模块的字段名统一用「净额」而非「主力净额」以免混淆。

用法：
    python3 analyze_stock_flow.py --code 002349 --days 60
    python3 analyze_stock_flow.py --code 600519 --days 40 --out /tmp/x.csv --html /tmp/x.html
"""
import argparse
import csv
import json
import os
import time

import h5py
import requests

DATA_DIR = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
STOCK_DB = os.path.join(DATA_DIR, 'stock.db')
H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
SINA_URL = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
            'MoneyFlow.ssl_qsfx_zjlrqs?page=1&num={n}&sort=opendate&asc=0&daima={sym}')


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


def sina_sym(code):
    return ('sh' if code.startswith(('60', '68')) else 'sz') + code


def stock_name(code):
    try:
        import sqlite3
        conn = sqlite3.connect(STOCK_DB)
        r = conn.execute('select name from Stock where code = ?', (code,)).fetchone()
        conn.close()
        return r[0] if r else None
    except Exception:
        return None


def load_h5(code, limit=400):
    """从本地 H5 读日线，返回 dict[YYYYMMDD] = 行数据。"""
    market = 'sz' if code.startswith(('00', '30')) else 'sh'
    path = '%s/%s_day.h5' % (DATA_DIR, market)
    if not os.path.exists(path):
        return {}
    out = {}
    try:
        with h5py.File(path, 'r') as f:
            sym = ('SZ' if market == 'sz' else 'SH') + code
            if sym not in f['data']:
                return {}
            d = f['data'][sym]
            dts = d['datetime']
            n = len(dts)
            for i in range(max(0, n - limit), n):
                ds = str(int(dts[i]))
                if len(ds) < 8:
                    continue
                out[ds[:8]] = dict(
                    date='%s-%s-%s' % (ds[:4], ds[4:6], ds[6:8]),
                    open=d['openPrice'][i] / 1000.0,
                    high=d['highPrice'][i] / 1000.0,
                    low=d['lowPrice'][i] / 1000.0,
                    close=d['closePrice'][i] / 1000.0,
                    amount=d['transAmount'][i] * 1e3,
                    vol=d['transCount'][i] * 100)
    except Exception as e:
        print('读取本地 H5 失败: %s' % str(e)[:120])
    return out


def fetch_sina_realtime(code, tries=3):
    """取今日实时资金流（新浪全市场快照），返回 dict 或 None。

    实测（2026-11-25 11:30）：新浪的 ssl_bkzj_ssggzj 盘中是实时更新的，
    6455 只一次请求 1.34 秒即可取全，与新浪行情接口的现价/成交额完全一致。
    字段口径与逐日接口一致：netamount = 流入 - 流出（全单净额）。
    """
    url = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
           'MoneyFlow.ssl_bkzj_ssggzj?page=1&num=7000&sort=opendate&asc=0&daima=')
    for i in range(tries):
        try:
            r = requests.get(url, headers=H_SINA, timeout=40)
            if r.status_code == 200:
                txt = r.text.strip()
                if not txt or txt == '[]':
                    return None
                d = json.loads(txt)
                hit = [x for x in d if x.get('symbol', '').endswith(code)]
                if hit:
                    return _norm_snapshot(hit[0])
                return None
        except Exception:
            pass
        time.sleep(1.0 * (i + 1))
    return None


def _norm_snapshot(x):
    """把新浪全市场快照的原始字段归一化。"""
    def f(k, scale=1.0, digits=2):
        try:
            return round(float(x.get(k, 0)) * scale, digits)
        except (TypeError, ValueError):
            return None
    return dict(
        source='sina', code=x.get('symbol', '')[-6:], name=x.get('name'),
        price=f('trade'), chg=f('changeratio', 100), turnover=f('turnover', 0.01),
        amount=f('amount'),
        net_all=f('netamount'), net_ratio=f('ratioamount', 100),
        in_amount=f('inamount'), out_amount=f('outamount'),
        xlarge_net=f('r0_net'), xlarge_ratio=f('r0_ratio', 100),
        large_net=f('r3_net'), large_ratio=f('r3_ratio', 100),
        xlarge_in=f('r0_in'), xlarge_out=f('r0_out'),
        large_in=f('r3_in'), large_out=f('r3_out'),
    )


def fetch_sina_flow(code, num=60, tries=3):
    """取新浪逐日资金流，返回 list[dict]（已归一化）。"""
    url = SINA_URL.format(n=num, sym=sina_sym(code))
    for i in range(tries):
        try:
            r = requests.get(url, headers=H_SINA, timeout=20)
            if r.status_code == 200:
                txt = r.text.strip()
                if not txt or txt == '[]':
                    return []
                d = json.loads(txt)
                out = []
                for x in d:
                    if not isinstance(x, dict):
                        continue

                    def f(k, scale=1.0, digits=2):
                        try:
                            return round(float(x.get(k, 0)) * scale, digits)
                        except (TypeError, ValueError):
                            return None
                    out.append(dict(
                        date=x.get('opendate'),
                        close=f('trade', 1.0, 4),
                        chg=f('changeratio', 100),
                        turnover=f('turnover', 0.01),
                        net_all=f('netamount'),      # 全单净额（元）
                        net_ratio=f('ratioamount', 100),
                        xlarge_net=f('r0_net'),       # 超大单净额（元）
                        xlarge_ratio=f('r0_ratio', 100),
                        xlarge_share=f('r0x_ratio'),
                        cate_ratio=f('cate_ra', 100),
                        cate_amount=f('cate_na')))
                return out
        except Exception:
            pass
        time.sleep(1.0 * (i + 1))
    return []


def build_rows(code, name, days=60):
    """合并新浪资金流与本地 H5 行情，返回 (rows, stats, realtime)。"""
    flow = fetch_sina_flow(code, num=days + 10)
    h5 = load_h5(code, limit=days + 30)
    realtime = fetch_sina_realtime(code)
    if not flow:
        return ([], {}, realtime)

    keys = sorted(h5.keys())
    rows = []
    for x in flow[:days]:
        ds = str(x.get('date') or '').replace('-', '')
        h = h5.get(ds)
        prev_close = None
        if ds in keys:
            i = keys.index(ds)
            if i > 0:
                prev_close = h5[keys[i - 1]]['close']
        chg = x.get('chg')
        # 新浪的 changeratio 与本地收盘价推算的涨跌可能有微小差异，以本地为准
        if h and prev_close:
            chg = round((h['close'] - prev_close) / prev_close * 100, 2)
        net = x.get('net_all')
        amount = h['amount'] if h else None
        rows.append(dict(
            code=code, name=name, board=board_of(code),
            date=x.get('date'),
            open=h['open'] if h else None,
            high=h['high'] if h else None,
            low=h['low'] if h else None,
            close=h['close'] if h else x.get('close'),
            chg=chg,
            turnover=x.get('turnover'),
            amount=amount,
            net_all=net,
            net_ratio=x.get('net_ratio'),
            xlarge_net=x.get('xlarge_net'),
            xlarge_ratio=x.get('xlarge_ratio'),
            net_pct=(round(net / amount * 100, 2) if (net is not None and amount) else None),
        ))

    # 统计
    stats = {}
    if rows:
        nets = [r['net_all'] for r in rows if r['net_all'] is not None]
        stats['days'] = len(rows)
        stats['net_sum'] = sum(nets)
        stats['net_pos'] = sum(1 for n in nets if n > 0)
        stats['net_neg'] = sum(1 for n in nets if n < 0)
        stats['avg_net'] = sum(nets) / len(nets) if nets else None
        stats['max_net'] = max(nets) if nets else None
        stats['min_net'] = min(nets) if nets else None
        stats['first_close'] = rows[-1]['close']
        stats['last_close'] = rows[0]['close']
        stats['chg_total'] = (round((rows[0]['close'] / rows[-1]['close'] - 1) * 100, 2)
                              if rows[-1]['close'] else None)
        stats['avg_turnover'] = (round(sum(r['turnover'] for r in rows if r.get('turnover')) /
                                       max(1, len([r for r in rows if r.get('turnover')])), 2))
        stats['avg_amount'] = (round(sum(r['amount'] for r in rows if r.get('amount')) /
                                     max(1, len([r for r in rows if r.get('amount')])) / 1e8, 2))
    return (rows, stats, realtime)


CSV_FIELDS = ['日期', '代码', '名称', '板块', '开盘', '最高', '最低', '收盘', '涨跌幅%',
              '换手%', '成交额(亿)', '净额(万)', '净额占成交额%', '净额占比%',
              '超大单净额(万)', '超大单占比%']


def to_csv_rows(rows):
    out = []
    for r in rows:
        out.append({
            '日期': r['date'], '代码': r['code'], '名称': r['name'], '板块': r['board'],
            '开盘': r['open'], '最高': r['high'], '最低': r['low'], '收盘': r['close'],
            '涨跌幅%': r['chg'], '换手%': r['turnover'],
            '成交额(亿)': round(r['amount'] / 1e8, 2) if r.get('amount') else None,
            '净额(万)': round(r['net_all'] / 1e4, 1) if r.get('net_all') is not None else None,
            '净额占成交额%': r.get('net_pct'),
            '净额占比%': r.get('net_ratio'),
            '超大单净额(万)': (round(r['xlarge_net'] / 1e4, 1)
                         if r.get('xlarge_net') is not None else None),
            '超大单占比%': r.get('xlarge_ratio'),
        })
    return out


def write_csv(path, rows):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='', extrasaction='ignore')
        w.writeheader()
        for r in rows:
            w.writerow(r)
    print('CSV 已写入 %s (%d 行)' % (path, len(rows)))


def write_html(path, code, name, rows, stats, realtime=None):
    """输出 HTML 分析报告。"""
    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    def num(v, digits=2):
        return '-' if v is None else ('%.*f' % (digits, v))

    trs = []
    for r in rows:
        nw = r['net_all'] / 1e4 if r.get('net_all') is not None else None
        cls = '' if nw is None else ('pos' if nw > 0 else ('neg' if nw < 0 else 'flat'))
        chg = r.get('chg')
        ccls = '' if chg is None else ('pos' if chg > 0 else ('neg' if chg < 0 else 'flat'))
        npct = r.get('net_pct')
        pcls = '' if npct is None else ('pos' if npct > 0 else ('neg' if npct < 0 else 'flat'))
        xlw = r['xlarge_net'] / 1e4 if r.get('xlarge_net') is not None else None
        xcls = '' if xlw is None else ('pos' if xlw > 0 else ('neg' if xlw < 0 else 'flat'))
        # 单元格顺序与表头严格一致：
        # 日期 收盘 涨跌% 换手% 成交额(亿) 净额(万) 净额占成交额% 超大单(万)
        trs.append(
            '<tr><td class="mono">%s</td>'
            '<td class="num">%s</td><td class="num %s">%s</td>'
            '<td class="num">%s</td><td class="num">%s</td>'
            '<td class="num %s">%s</td>'
            '<td class="num %s">%s</td><td class="num %s">%s</td>'
            '</tr>'
            % (esc(r['date']),
               num(r.get('close')), ccls, num(chg),
               num(r.get('turnover')), num(r.get('amount') / 1e8 if r.get('amount') else None),
               cls, num(nw),
               pcls, num(npct),
               xcls, num(xlw)))

    # 今日实时区块
    rt_block = ''
    if realtime:
        net = realtime.get('net_all') or 0
        cls = 'pos' if net > 0 else ('neg' if net < 0 else 'flat')
        xl = realtime.get('xlarge_net') or 0
        lg = realtime.get('large_net') or 0
        xlc = 'pos' if xl > 0 else 'neg'
        lgc = 'pos' if lg > 0 else 'neg'
        rt_block = (
            '<h2>今日实时（%s）</h2><div class="kpi">'
            '<div><div class="k">现价</div><div class="v %s">%s</div></div>'
            '<div><div class="k">涨跌幅</div><div class="v %s">%s%%</div></div>'
            '<div><div class="k">换手率</div><div class="v">%s%%</div></div>'
            '<div><div class="k">成交额(亿)</div><div class="v">%s</div></div>'
            '<div><div class="k">净额(亿)</div><div class="v %s">%s</div></div>'
            '<div><div class="k">净额占比</div><div class="v %s">%s%%</div></div>'
            '<div><div class="k">超大单净额(万)</div><div class="v %s">%s</div></div>'
            '<div><div class="k">大单净额(万)</div><div class="v %s">%s</div></div>'
            '<div><div class="k">流入资金(亿)</div><div class="v">%s</div></div>'
            '<div><div class="k">流出资金(亿)</div><div class="v">%s</div></div>'
            '</div>'
            % (time.strftime('%Y-%m-%d %H:%M:%S'),
               'pos' if (realtime.get('chg') or 0) > 0 else 'neg',
               num(realtime.get('price')),
               'pos' if (realtime.get('chg') or 0) > 0 else 'neg',
               num(realtime.get('chg')),
               num(realtime.get('turnover'), 3),
               num((realtime.get('amount') or 0) / 1e8, 4),
               cls, num(net / 1e8, 4),
               cls, num(realtime.get('net_ratio')),
               xlc, num(xl / 1e4),
               lgc, num(lg / 1e4),
               num((realtime.get('in_amount') or 0) / 1e8, 4),
               num((realtime.get('out_amount') or 0) / 1e8, 4)))

    html = HTML_TPL
    html = html.replace('{{CODE}}', esc(code))
    html = html.replace('{{NAME}}', esc(name or ''))
    html = html.replace('{{BOARD}}', esc(board_of(code)))
    html = html.replace('{{DAYS}}', '%d' % stats.get('days', 0))

    def sign(v, digits=2, suffix=''):
        """带正负着色的数值。"""
        if v is None:
            return '-'
        c = 'pos' if v > 0 else ('neg' if v < 0 else 'flat')
        return '<span class="%s">%.*f%s</span>' % (c, digits, v, suffix)

    net_sum = stats.get('net_sum')
    avg_net = stats.get('avg_net')
    max_net = stats.get('max_net')
    min_net = stats.get('min_net')
    chg_total = stats.get('chg_total')
    html = html.replace('{{NETSUM}}', sign(net_sum / 1e8 if net_sum is not None else None, 2))
    html = html.replace('{{POSN}}', '%d' % stats.get('net_pos', 0))
    html = html.replace('{{NEGN}}', '%d' % stats.get('net_neg', 0))
    html = html.replace('{{AVGNET}}', sign(avg_net / 1e4 if avg_net is not None else None))
    html = html.replace('{{MAXNET}}', sign(max_net / 1e4 if max_net is not None else None))
    html = html.replace('{{MINNET}}', sign(min_net / 1e4 if min_net is not None else None))
    html = html.replace('{{FIRSTCLOSE}}', num(stats.get('first_close')))
    html = html.replace('{{LASTCLOSE}}', num(stats.get('last_close')))
    html = html.replace('{{CHGTOTAL}}', sign(chg_total))
    html = html.replace('{{AVGTURN}}', num(stats.get('avg_turnover')))
    html = html.replace('{{AVGAMT}}', num(stats.get('avg_amount')))
    html = html.replace('{{GENTIME}}', time.strftime('%Y-%m-%d %H:%M:%S'))
    html = html.replace('{{RTBLOCK}}', rt_block)
    html = html.replace('{{ROWS}}', '\n'.join(trs))
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 报告已写入 %s' % path)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>个股资金流分析</title><style>
*{box-sizing:border-box}
body{margin:0;padding:24px;font:14px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 4px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-bottom:14px;
display:flex;flex-wrap:wrap;gap:8px 28px;font-size:13px}
.meta b{color:#57606a;font-weight:600;margin-right:6px}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-bottom:14px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px}
.kpi div{border-left:3px solid #d0d7de;padding-left:10px}
.kpi .k{font-size:12px;color:#57606a;margin-bottom:2px}
.kpi .v{font-size:18px;font-weight:600;font-variant-numeric:tabular-nums}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto}
table{border-collapse:collapse;width:100%;min-width:880px}
th,td{padding:7px 10px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a;position:sticky;top:0}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.note{color:#57606a;font-size:12px;margin-top:16px;line-height:1.9}
</style></head><body>
<h1>{{NAME}}（{{CODE}}）资金流入流出分析</h1>
<div class="meta">
<span><b>代码</b>{{CODE}}</span><span><b>板块</b>{{BOARD}}</span>
<span><b>统计区间</b>近 {{DAYS}} 个交易日</span><span><b>生成时间</b>{{GENTIME}}</span>
<span><b>数据源</b>新浪逐日资金流 + 本地 H5 行情</span>
</div>
{{RTBLOCK}}
<div class="kpi">
<div><div class="k">累计净额(亿)</div><div class="v">{{NETSUM}}</div></div>
<div><div class="k">净流入天数 / 净流出天数</div><div class="v">{{POSN}} / {{NEGN}}</div></div>
<div><div class="k">日均净额(万)</div><div class="v">{{AVGNET}}</div></div>
<div><div class="k">单日最大净额(万)</div><div class="v">{{MAXNET}}</div></div>
<div><div class="k">单日最小净额(万)</div><div class="v">{{MINNET}}</div></div>
<div><div class="k">区间涨跌%</div><div class="v">{{CHGTOTAL}}</div></div>
<div><div class="k">均价 / 末价</div><div class="v">{{FIRSTCLOSE}} → {{LASTCLOSE}}</div></div>
<div><div class="k">日均换手% / 日均成交额(亿)</div><div class="v">{{AVGTURN}} / {{AVGAMT}}</div></div>
</div>
<div class="tbl"><table>
<thead><tr><th>日期</th><th>收盘</th><th>涨跌%</th><th>换手%</th><th>成交额(亿)</th>
<th>净额(万)</th><th>净额占成交额%</th><th>超大单(万)</th></tr></thead>
<tbody>
{{ROWS}}
</tbody></table></div>
<p class="note">
口径说明：新浪逐日接口的 netamount 实测恒等于 流入-流出，属<b>全单净额</b>，
与东财的「主力净额（超大单+大单）」口径不同，两者不可直接比较。<br>
r0_net 为超大单净额；占比% 为该净额占当日成交额的比重。<br>
行情（开高低收/成交额/换手）以本地 H5 库为准，新浪的 changeratio 与 turnover 已做归一化处理。<br>
红色为净流入/上涨，绿色为净流出/下跌（A 股惯例）。
</p>
</body></html>
"""


def main():
    ap = argparse.ArgumentParser(description='个股资金流入流出分析')
    ap.add_argument('--code', required=True, help='股票代码')
    ap.add_argument('--days', type=int, default=60, help='统计天数')
    ap.add_argument('--out', default='', help='CSV 输出路径')
    ap.add_argument('--html', default='', help='HTML 输出路径')
    args = ap.parse_args()

    name = stock_name(args.code) or args.code
    print('=== %s (%s) 资金流分析 ===' % (name, args.code))
    rows, stats, realtime = build_rows(args.code, name, args.days)
    if not rows:
        print('未取到数据')
        return

    if realtime:
        print('\n--- 今日实时 (%s) ---' % time.strftime('%Y-%m-%d %H:%M:%S'))
        print('  现价 %s  涨跌 %s%%  换手 %s%%  成交额 %.4f 亿'
              % (realtime.get('price'), realtime.get('chg'), realtime.get('turnover'),
                 (realtime.get('amount') or 0) / 1e8))
        print('  流入 %.4f 亿  流出 %.4f 亿  净额 %+.4f 亿 (占比 %s%%)'
              % ((realtime.get('in_amount') or 0) / 1e8, (realtime.get('out_amount') or 0) / 1e8,
                 (realtime.get('net_all') or 0) / 1e8, realtime.get('net_ratio')))
        print('  超大单 %+.2f 万 (占比 %s%%)   大单 %+.2f 万 (占比 %s%%)'
              % ((realtime.get('xlarge_net') or 0) / 1e4, realtime.get('xlarge_ratio'),
                 (realtime.get('large_net') or 0) / 1e4, realtime.get('large_ratio')))

    print('\n--- 近 %d 个交易日 ---' % len(rows))
    print('  累计净额 %.4f 亿, 净流入 %d 天 / 净流出 %d 天'
          % (stats['net_sum'] / 1e8, stats['net_pos'], stats['net_neg']))
    print('  区间涨跌 %s%% (%s -> %s)'
          % (stats['chg_total'], stats['first_close'], stats['last_close']))

    print('\n%-12s %7s %8s %9s %11s %11s' % ('日期', '收盘', '涨跌%', '换手%', '净额(万)', '占成交额%'))
    print('-' * 66)
    for r in rows[:20]:
        print('%-12s %7s %8s %9s %11.1f %11s' % (
            r['date'], r['close'], r['chg'], r['turnover'],
            (r['net_all'] or 0) / 1e4, r.get('net_pct')))

    if args.out:
        write_csv(args.out, to_csv_rows(rows))
    if args.html:
        write_html(args.html, args.code, name, rows, stats, realtime)


if __name__ == '__main__':
    main()
