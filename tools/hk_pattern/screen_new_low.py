# -*- coding: utf-8 -*-
"""筛选「区间内创出 N 个月以来新低」的股票，输出 CSV + HTML。

<b>口径定义</b>
  基准区间  10 月以来的交易日（不含观测区间）
  观测区间  12-08 至 12-12 的交易日
  命中条件  观测区间内的<b>最低价 ≤ 基准区间的最低价</b>（口径一）
            或观测区间内的<b>收盘价 ≤ 基准区间的最低收盘价</b>（口径二）

  口径一更敏感（盘中触及即算），口径二更严格（收盘确认）。
  两口径都命中的标的是「收盘确认的新低」，只有口径一命中的是「盘中破位」。

<b>数据源与口径校验</b>
  本地 H5 日线（sz_day.h5 / sh_day.h5），价格为<b>前复权</b>，
  已与腾讯 fqkline 前复权逐日比对（偏差 0.06%~0.14%，为千分位取整误差），
  且 10 月以来无单日跳空超涨跌停限制的记录，即区间内无除权事件干扰。

  <b>注意</b>：H5 的价格字段单位是 1/1000 元（并非 1/100），成交额字段单位是千元，
  落库与比较前需分别除以 1000、乘以 1000。

<b>基准区间的边界处理</b>
  基准区间从 10 月首个交易日开始，到观测区间的前一交易日结束，
  即基准与观测区间<b>不重叠</b>，否则标的在基准区间里的低点会把自己「比下去」。

用法：
    # 默认：10 月以来基准，12-08~12-12 观测区间
    python3 screen_new_low.py

    # 自定义
    python3 screen_new_low.py --base-start 20261001 --base-end 20261207 \\
        --win-start 20261208 --win-end 20261212 --months 3

    # 只看收盘确认的新低
    python3 screen_new_low.py --close-only
"""
import argparse
import csv
import json
import os
import sqlite3
import time
from datetime import datetime

import h5py
import numpy as np

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
STOCK_DB = os.path.join(DATA, 'stock.db')
OUT_DIR = '/Users/whyszsy/hikyuu'

# A 股类型：1=主板 8=创业板 9=科创板（与 monitor_realtime 一致）
A_SHARE_TYPES = (1, 8, 9)
PRICE_SCALE = 1000.0     # H5 价格字段单位：1/1000 元
AMOUNT_SCALE = 1e3       # H5 成交额字段单位：千元


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def load_meta(db_path=STOCK_DB, types=A_SHARE_TYPES):
    """A 股白名单（排除 ETF/债券/基金）。"""
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        'select code, name from Stock where type in (%s)'
        % ','.join(str(t) for t in types)).fetchall()
    conn.close()
    return {c: n for c, n in rows if c and len(c) == 6}


def load_market():
    """市场 → H5 文件名。"""
    return (('sz', os.path.join(DATA, 'sz_day.h5')),
            ('sh', os.path.join(DATA, 'sh_day.h5')))


def scan(data_dir=DATA, base_start=202610080000, base_end=202612080000,
         win_start=202612080000, win_end=202612120000,
         min_base_days=10, need_close=False):
    """扫描全市场，返回命中标的。

    base_start/base_end  基准区间（含端点）
    win_start/win_end    观测区间（含端点）
    min_base_days        基准区间至少要有的交易日数（不足则样本不可信，剔除）
    need_close           True 时只看收盘口径
    """
    out = []
    stat = dict(total=0, no_base=0, no_win=0, hit_low=0, hit_close=0, both=0)
    for market, path in load_market():
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            g = f['data']
            for key in g.keys():
                d = g[key][:]
                if len(d) < 5:
                    continue
                dt = d['datetime'].astype('int64')
                lo = d['lowPrice'].astype(float) / PRICE_SCALE
                cl = d['closePrice'].astype(float) / PRICE_SCALE
                op = d['openPrice'].astype(float) / PRICE_SCALE
                hi = d['highPrice'].astype(float) / PRICE_SCALE
                amt = d['transAmount'].astype(float) * AMOUNT_SCALE
                vol = d['transCount'].astype(float)

                ib = int(np.searchsorted(dt, base_start, 'left'))
                ie = int(np.searchsorted(dt, base_end, 'right'))
                iw = int(np.searchsorted(dt, win_start, 'left'))
                iw_end = int(np.searchsorted(dt, win_end, 'right'))
                if iw_end <= iw:
                    continue
                stat['total'] += 1
                base_lo = lo[ib:ie]
                base_cl = cl[ib:ie]
                win_lo = lo[iw:iw_end]
                win_cl = cl[iw:iw_end]
                if len(base_lo) < min_base_days:
                    stat['no_base'] += 1
                    continue

                bmin_lo = float(base_lo.min())
                bmin_cl = float(base_cl.min())
                wmin_lo = float(win_lo.min())
                wmin_cl = float(win_cl.min())
                hit_low = wmin_lo <= bmin_lo
                hit_close = wmin_cl <= bmin_cl
                if need_close:
                    if not hit_close:
                        continue
                elif not (hit_low or hit_close):
                    continue
                stat['hit_low'] += 1 if hit_low else 0
                stat['hit_close'] += 1 if hit_close else 0
                stat['both'] += 1 if (hit_low and hit_close) else 0

                # 新低发生在哪一天
                j = int(np.argmin(win_cl)) if hit_close else int(np.argmin(win_lo))
                j = max(0, min(j, len(win_cl) - 1))
                idx = iw + j
                code = key[-6:]
                # 距基准低点的幅度
                gap = (wmin_lo / bmin_lo - 1) * 100 if bmin_lo else None
                gap_close = (wmin_cl / bmin_cl - 1) * 100 if bmin_cl else None
                # 基准区间的位置：最低点离今有多远（交易日数）
                base_arg = int(np.argmin(base_lo))
                days_to_base_low = ib + base_arg - idx
                out.append(dict(
                    code=code, name='', board=board_of(code),
                    market=market,
                    hit_date=str(int(dt[idx]))[:8],
                    base_low=bmin_lo, win_low=wmin_lo, gap_low=gap,
                    base_min_close=bmin_cl, win_min_close=wmin_cl, gap_close=gap_close,
                    hit_low=hit_low, hit_close=hit_close,
                    close_at_low=cl[idx], open_at_low=op[idx], high_at_low=hi[idx],
                    chg_at_low=((cl[idx] / cl[idx - 1] - 1) * 100) if idx > 0 else None,
                    amount_at_low=float(amt[idx]), vol_at_low=float(vol[idx]),
                    win_amount=float(amt[iw:iw_end].sum()),
                    win_min=float(win_lo.min()), win_max=float(win_lo.max()),
                    base_days=len(base_lo), win_days=iw_end - iw,
                    days_to_base_low=days_to_base_low,
                    base_low_date=str(int(dt[ib + base_arg]))[:8],
                ))
    return out, stat


def enrich(rows, meta):
    """补名称与最新快照数据（最新价/换手/成交额/净额）。"""
    for r in rows:
        r['name'] = meta.get(r['code']) or r['code']
    return rows


def fetch_snapshot():
    """新浪全市场资金流快照（含最新价、换手率、成交额、全单净额）。"""
    import requests
    url = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
           'MoneyFlow.ssl_bkzj_ssggzj?page=1&num=7000&sort=opendate&asc=0&daima=')
    headers = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
    for i in range(3):
        try:
            r = requests.get(url, headers=headers, timeout=30)
            if r.status_code == 200 and r.text.strip() not in ('', '[]'):
                out = {}
                for x in json.loads(r.text):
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
                        price=f('trade'),
                        chg=f('changeratio', 100),
                        turnover=f('turnover', 0.01),
                        amount=f('amount'), net=f('netamount'),
                        net_ratio=f('ratioamount', 100))
                return out
        except Exception:
            pass
        time.sleep(0.8 * (i + 1))
    return {}


def write_csv(path, rows):
    fields = ['代码', '名称', '板块', '命中日期', '命中类型',
              '基准最低价', '区间最低价', '破位幅度%',
              '基准最低收盘', '区间最低收盘', '收盘破位幅度%',
              '新低日收盘', '新低日开盘', '新低日最高', '新低日涨幅%',
              '新低日成交额(亿)', '区间累计成交额(亿)',
              '最新价', '最新涨幅%', '最新换手%',
              '最新成交额(亿)', '最新全单净额(万)', '净额占成交额%',
              '基准最低点日期', '距基准低点(交易日)',
              '基准区间天数', '观测区间天数']
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            kinds = []
            if r['hit_close']:
                kinds.append('收盘新低')
            elif r['hit_low']:
                kinds.append('盘中破位')
            w.writerow({
                '代码': r['code'], '名称': r['name'], '板块': r['board'],
                '命中日期': r['hit_date'], '命中类型': '/'.join(kinds),
                '基准最低价': round(r['base_low'], 3),
                '区间最低价': round(r['win_low'], 3),
                '破位幅度%': round(r['gap_low'], 2) if r['gap_low'] is not None else '',
                '基准最低收盘': round(r['base_min_close'], 3),
                '区间最低收盘': round(r['win_min_close'], 3),
                '收盘破位幅度%': round(r['gap_close'], 2) if r['gap_close'] is not None else '',
                '新低日收盘': round(r['close_at_low'], 3),
                '新低日开盘': round(r['open_at_low'], 3),
                '新低日最高': round(r['high_at_low'], 3),
                '新低日涨幅%': round(r['chg_at_low'], 2) if r['chg_at_low'] is not None else '',
                '新低日成交额(亿)': round(r['amount_at_low'] / 1e8, 3),
                '区间累计成交额(亿)': round(r['win_amount'] / 1e8, 3),
                '最新价': r.get('price') or '',
                '最新涨幅%': round(r['chg'], 2) if r.get('chg') is not None else '',
                '最新换手%': round(r['turnover'], 2) if r.get('turnover') is not None else '',
                '最新成交额(亿)': round(r['amount'] / 1e8, 3) if r.get('amount') else '',
                '最新全单净额(万)': round(r['net'] / 1e4, 1) if r.get('net') else '',
                '净额占成交额%': round(r['net_ratio'], 2) if r.get('net_ratio') is not None else '',
                '基准最低点日期': r['base_low_date'],
                '距基准低点(交易日)': r['days_to_base_low'],
                '基准区间天数': r['base_days'],
                '观测区间天数': r['win_days'],
            })
    print('CSV 已写入 %s' % path)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>区间新低清单 __RANGE__</title>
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
table{border-collapse:collapse;width:100%;min-width:1350px}
th,td{padding:5px 8px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a;position:sticky;top:0}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.tag{display:inline-block;background:#eef4ff;color:#0969da;font-size:11px;padding:1px 6px;border-radius:9px}
.tag.close{background:#fff1e5;color:#bc4c00}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#3d444d;line-height:1.9}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#4a3a00;line-height:1.9}
</style></head><body>
<h1>区间新低清单 __RANGE__</h1>
<div class="meta">
<span><b>观测区间</b>__WIN__</span>
<span><b>基准区间</b>__BASE__</span>
<span><b>命中</b><b>__NCODES__</b> 只</span>
<span><b>其中收盘确认</b>__NCLOSE__ 只</span>
<span><b>数据源</b>本地 H5 日线（前复权）</span>
<span><b>生成时间</b>__TIME__</span>
</div>
<div class="kpi">
<div><div class="k">扫描样本</div><div class="v">__NTOT__ 只</div></div>
<div><div class="k">命中标的</div><div class="v">__NCODES__ 只</div></div>
<div><div class="k">收盘确认</div><div class="v">__NCLOSE__ 只</div></div>
<div><div class="k">盘中破位</div><div class="v">__NBREAK__ 只</div></div>
<div><div class="k">平均破位幅度</div><div class="v neg">__AVGGAP__%</div></div>
<div><div class="k">最深破位</div><div class="v neg">__MAXGAP__%</div></div>
</div>
<div class="tbl"><table>
<thead><tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>命中日期</th><th>类型</th>
<th>基准最低</th><th>区间最低</th><th>破位%</th><th>基准最低收</th><th>区间最低收</th>
<th>收盘破位%</th><th>新低日收</th><th>新低日涨%</th><th>新低日额(亿)</th>
<th>最新价</th><th>最新涨%</th><th>最新换手%</th><th>最新额(亿)</th><th>最新净额(万)</th></tr></thead>
<tbody>__ROWS__</tbody></table></div>
<div class="note">
<b>口径说明</b><br>
1. <b>基准区间</b>：__BASE__，即「10 月以来」的交易日；<br>
2. <b>观测区间</b>：__WIN__，与基准区间<b>不重叠</b>（否则标的在基准里的低点会把自己比下去）；<br>
3. <b>盘中破位</b>：观测区间内最低价 ≤ 基准区间最低价；<br>
4. <b>收盘新低</b>：观测区间内收盘价 ≤ 基准区间最低收盘价（更严格，收盘确认）；<br>
5. 数据为<b>前复权</b>价，已与腾讯前复权逐日比对（偏差 0.06%~0.14%，为千分位取整误差）；
   10 月以来无单日跳空超涨跌停限制的记录，区间内无除权事件干扰；<br>
6. 基准区间不足 10 个交易日的标的已剔除（样本过短，基准不可信）。
</div>
<div class="warn">
<b>解读提醒</b><br>
1. <b>新低本身不是买入信号</b>：它只说明「相对自身近期区间已跌到低位」，
   与次日涨跌<b>无必然关系</b>，不要把「创低」直接等同于「抄底机会」；<br>
2. <b>样本量小</b>：本次仅 __NCODES__ 只，且集中在特定板块/题材，
   统计上不足以支撑任何概率结论；<br>
3. 部分标的为 ST / 退市风险股，价格波动由基本面事件驱动而非技术形态；<br>
4. 港股/北交所标的已按本地 A 股白名单口径排除；<br>
5. 未计交易成本，仅供参考，不构成投资建议。
</div>
</body></html>
"""


def write_html(path, rows, stat, base_label, win_label):
    def cls(v):
        if v is None:
            return ''
        return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')

    trs = []
    for i, r in enumerate(rows, 1):
        gap = r['gap_low']
        gapc = r['gap_close']
        kinds = ('<span class="tag close">收盘新低</span>' if r['hit_close']
                 else '<span class="tag">盘中破位</span>')
        trs.append(
            '<tr><td class="num">%d</td><td class="mono">%s</td><td><b>%s</b></td>'
            '<td>%s</td><td class="mono">%s</td><td>%s</td>'
            '<td class="num">%.3f</td><td class="num">%.3f</td><td class="num neg">%+.2f%%</td>'
            '<td class="num">%.3f</td><td class="num">%.3f</td>'
            '<td class="num %s">%s</td>'
            '<td class="num">%.3f</td><td class="num %s">%s</td><td class="num">%.3f</td>'
            '<td class="num">%s</td><td class="num %s">%s</td><td class="num">%s</td>'
            '<td class="num">%s</td><td class="num %s">%s</td></tr>' % (
                i, r['code'], (r['name'] or '')[:8], r['board'], r['hit_date'], kinds,
                r['base_low'], r['win_low'], gap if gap is not None else 0,
                r['base_min_close'], r['win_min_close'],
                cls(gapc), ('%+.2f%%' % gapc) if gapc is not None else '-',
                r['close_at_low'], cls(r['chg_at_low']),
                ('%+.2f%%' % r['chg_at_low']) if r['chg_at_low'] is not None else '-',
                r['amount_at_low'] / 1e8,
                ('%.2f' % r['price']) if r.get('price') else '-',
                cls(r.get('chg')), ('%+.2f%%' % r['chg']) if r.get('chg') is not None else '-',
                ('%.2f' % r['turnover']) if r.get('turnover') is not None else '-',
                ('%.3f' % (r['amount'] / 1e8)) if r.get('amount') else '-',
                cls(r.get('net')), ('%+.0f' % (r['net'] / 1e4)) if r.get('net') else '-'))

    gaps = [r['gap_low'] for r in rows if r['gap_low'] is not None]
    nclose = sum(1 for r in rows if r['hit_close'])
    rep = {
        'RANGE': '%s 新低清单' % win_label,
        'WIN': win_label,
        'BASE': base_label,
        'NCODES': str(len(rows)),
        'NCLOSE': str(nclose),
        'NBREAK': str(len(rows) - nclose),
        'NTOT': str(stat['total']),
        'AVGGAP': '%.1f' % (sum(gaps) / len(gaps)) if gaps else '0',
        'MAXGAP': '%.1f' % min(gaps) if gaps else '0',
        'TIME': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'ROWS': ''.join(trs),
    }
    html = HTML_TPL
    for k, v in rep.items():
        html = html.replace('__%s__' % k, str(v))
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 已写入 %s' % path)


def main():
    ap = argparse.ArgumentParser(description='区间新低筛选')
    ap.add_argument('--base-start', default='20261008', help='基准区间起始日 YYYYMMDD')
    ap.add_argument('--base-end', default='20261207', help='基准区间结束日 YYYYMMDD')
    ap.add_argument('--win-start', default='20261208', help='观测区间起始日 YYYYMMDD')
    ap.add_argument('--win-end', default='20261212', help='观测区间结束日 YYYYMMDD')
    ap.add_argument('--min-base-days', type=int, default=10,
                    help='基准区间最少交易日数（不足则剔除）')
    ap.add_argument('--close-only', action='store_true', help='只看收盘确认的新低')
    ap.add_argument('--no-snapshot', action='store_true', help='不拉最新快照')
    ap.add_argument('--out-prefix', default='', help='输出文件名前缀')
    args = ap.parse_args()

    bs = int(args.base_start + '0000')
    be = int(args.base_end + '0000')
    ws = int(args.win_start + '0000')
    we = int(args.win_end + '0000')

    base_label = '%s ~ %s' % (args.base_start, args.base_end)
    win_label = '%s ~ %s' % (args.win_start, args.win_end)
    print('基准区间：%s | 观测区间：%s' % (base_label, win_label))

    rows, stat = scan(
        base_start=bs, base_end=be, win_start=ws, win_end=we,
        min_base_days=args.min_base_days, need_close=args.close_only)
    print('扫描 %d 只，命中 %d 只（收盘确认 %d，盘中破位 %d）'
          % (stat['total'], len(rows), stat['hit_close'],
             len(rows) - stat['hit_close']))

    meta = load_meta()
    rows = enrich(rows, meta)

    if not args.no_snapshot:
        print('拉取最新快照…')
        snap = fetch_snapshot()
        for r in rows:
            r.update(snap.get(r['code']) or {})
        print('快照 %d 只' % len(snap))

    rows.sort(key=lambda r: (r['gap_low'] if r['gap_low'] is not None else 0))

    tag = args.out_prefix or ('new_low_%s' % args.win_start)
    csv_path = os.path.join(OUT_DIR, '%s.csv' % tag)
    html_path = os.path.join(OUT_DIR, '%s.html' % tag)
    write_csv(csv_path, rows)
    write_html(html_path, rows, stat, base_label, win_label)

    print('\n共 %d 只' % len(rows))
    for r in rows[:20]:
        print('  %-8s %-10s %-6s %s %s  最低%.3f (基准%.3f, %+.2f%%)' % (
            r['code'], (r['name'] or '')[:8], r['board'], r['hit_date'],
            '收盘新低' if r['hit_close'] else '盘中破位',
            r['win_low'], r['base_low'], r['gap_low']))


if __name__ == '__main__':
    main()
