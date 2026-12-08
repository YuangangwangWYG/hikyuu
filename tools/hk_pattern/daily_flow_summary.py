# -*- coding: utf-8 -*-
"""全市场每日资金流入流出汇总（日报）。

从逐日资金流缓存汇总出：
  一、每日市场级资金流：流入总额、流出总额、净额、净流入家数、上榜统计
  二、每日 TOP 净流入 / 净流出个股（含连续流入/流出天数）
  三、资金流与当日涨跌的对应关系（验证「钱进 → 涨」的同步性）
  四、连续净流入 / 净流出的持续性统计

数据源
  新浪逐日资金流（net_all 全单净额 = 流入 − 流出，含中小单）
  行情    本地 H5 前复权日线（当日涨跌幅、成交额）

口径提醒
  · 全单净额包含中小单，与东财「主力净额（超大单+大单）」口径不同
  · 每日汇总的「流入总额 / 流出总额」是按个股净额的正负分别累加，
    反映的是「净额分布的规模」，不等于真实买卖成交额（真实买卖成交额恒等）

用法：
    python3 daily_flow_summary.py --out /tmp/daily.csv --html /tmp/daily.html
    python3 daily_flow_summary.py --date 2026-11-27 --top 30
"""
import argparse
import csv
import json
import os
import sqlite3
import time
from collections import defaultdict

import h5py
import numpy as np

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
FLOW_CACHE = os.path.join(BASE, '_all_flow.json')
STOCK_DB = os.path.join(DATA, 'stock.db')
BOARD_TYPES = (1, 8, 9)


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def load_names():
    conn = sqlite3.connect(STOCK_DB)
    rows = conn.execute(
        'select code, name from Stock where type in (%s)' % ','.join(str(t) for t in BOARD_TYPES)
    ).fetchall()
    conn.close()
    return {c: n for c, n in rows if c and len(c) == 6}


def load_flow(path=FLOW_CACHE):
    """读缓存，返回 dict[date] = list[row]（row 含 code 与各资金流字段）。"""
    with open(path, encoding='utf-8') as f:
        raw = json.load(f)
    by_date = defaultdict(list)
    for code, rows in raw.items():
        for r in rows:
            ds = (r.get('date') or '').replace('-', '')
            if len(ds) != 8:
                continue
            by_date[ds].append(dict(
                code=code, date=ds,
                net_all=r.get('net_all') or 0,
                net_ratio=r.get('net_ratio'),
                xlarge_net=r.get('xlarge_net') or 0,
                xlarge_ratio=r.get('xlarge_ratio'),
                turnover=r.get('turnover'),
                float_cap=r.get('float_cap'),
                # 资金流接口自带当日行情（与净额严格同日，无需外部补齐）
                close=r.get('trade'),
                chg=(r.get('changeratio') * 100 if r.get('changeratio') is not None else None)))
    return by_date


def load_market(start, end):
    """从本地 H5 读每日涨跌幅与成交额，返回 dict[(code, date)] = (chg, amount)。"""
    out = {}
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (DATA, market)
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            g = f['data']
            for sym in g.keys():
                d = g[sym]
                dts = d['datetime']
                cl = d['closePrice'] / 1000.0
                amt = d['transAmount']
                n = len(dts)
                for i in range(1, n):
                    ds = str(int(dts[i]))[:8]
                    if ds < start or ds > end:
                        continue
                    if cl[i] <= 0 or cl[i - 1] <= 0:
                        continue
                    out[(sym[-6:], ds)] = ((cl[i] / cl[i - 1] - 1) * 100, float(amt[i]) * 1e3)
    return out


def fetch_sina_quote(codes=None):
    """从新浪取当日全市场行情（本地 H5 只到上一交易日，当日需联网补齐）。

    实测（2026-11-30）：沪深 A 股节点 hs_a 分 80 只/页，约 26 秒取 5520 只。
    东财 clist 在高频请求后会被拒，新浪更稳定，故作为补齐源。
    """
    import requests
    HS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
    out = {}
    for pn in range(1, 75):
        u = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
             'Market_Center.getHQNodeData?page=%d&num=80&sort=symbol&asc=1&node=hs_a'
             % pn)
        try:
            d = requests.get(u, headers=HS, timeout=20).json()
        except Exception:
            break
        if not isinstance(d, list) or not d:
            break
        for x in d:
            c = x.get('code')
            if not c:
                continue

            def f(k, scale=1.0):
                try:
                    v = x.get(k)
                    return float(v) * scale if v not in (None, '-', '') else None
                except (TypeError, ValueError):
                    return None
            out[c] = dict(chg=f('changepercent'), amount=f('amount'),
                          price=f('trade'), turnover=f('turnover', 0.01))
        if len(d) < 80:
            break
    return out


def summarize_day(rows, market, names, streak_map):
    """汇总单日的市场级资金流与涨跌对应关系。"""
    inflow = [r for r in rows if r['net_all'] > 0]
    outflow = [r for r in rows if r['net_all'] < 0]
    net_sum = sum(r['net_all'] for r in rows)
    in_sum = sum(r['net_all'] for r in inflow)
    out_sum = -sum(r['net_all'] for r in outflow)

    # 与涨跌的对应关系
    up_in = 0
    in_with_mkt = [r for r in inflow if (r['code'], r['date']) in market]
    up_in = sum(1 for r in in_with_mkt if market[(r['code'], r['date'])][0] > 0)
    dn_out = 0
    out_with_mkt = [r for r in outflow if (r['code'], r['date']) in market]
    dn_out = sum(1 for r in out_with_mkt if market[(r['code'], r['date'])][0] < 0)

    chgs = [market[(r['code'], r['date'])][0] for r in rows if (r['code'], r['date']) in market]
    amts = [market[(r['code'], r['date'])][1] for r in rows if (r['code'], r['date']) in market]

    # 净流占比（净额 / 当日成交额）
    net_ratio_mkt = []
    for r in rows:
        m = market.get((r['code'], r['date']))
        if m and m[1] > 0:
            net_ratio_mkt.append(r['net_all'] / m[1] * 100)

    return dict(
        n=len(rows), n_in=len(inflow), n_out=len(outflow),
        inflow=in_sum / 1e8, outflow=out_sum / 1e8, net=net_sum / 1e8,
        up_in_ratio=(up_in / len(in_with_mkt) * 100 if in_with_mkt else None),
        dn_out_ratio=(dn_out / len(out_with_mkt) * 100 if out_with_mkt else None),
        avg_chg=(float(np.mean(chgs)) if chgs else None),
        up_ratio=(float(np.mean([c > 0 for c in chgs]) * 100) if chgs else None),
        total_amount=(float(np.sum(amts)) / 1e8 if amts else None),
        avg_net_ratio=(float(np.mean(net_ratio_mkt)) if net_ratio_mkt else None))


def build_streaks(by_date):
    """按个股计算连续净流入 / 净流出天数。"""
    per_code = defaultdict(list)
    for ds in sorted(by_date):
        for r in by_date[ds]:
            per_code[r['code']].append(r)
    streak = {}
    for code, rs in per_code.items():
        rs.sort(key=lambda x: x['date'])
        st = 0
        for r in rs:
            r['streak'] = st
            st = st + 1 if r['net_all'] > 0 else 0
        # 记录每只的历史最大连续天数
        mx = 0
        cur = 0
        for r in rs:
            cur = cur + 1 if r['net_all'] > 0 else 0
            mx = max(mx, cur)
        streak[code] = mx
    return streak


def top_lists(rows, market, names, n=20):
    """当日 TOP 净流入 / 净流出个股。"""
    with_mkt = [r for r in rows if (r['code'], r['date']) in market]
    inflow = sorted([r for r in with_mkt if r['net_all'] > 0],
                    key=lambda r: -r['net_all'])[:n]
    outflow = sorted([r for r in with_mkt if r['net_all'] < 0],
                     key=lambda r: r['net_all'])[:n]
    return inflow, outflow


CSV_FIELDS = ['日期', '标的数', '净流入家数', '净流出家数',
              '流入总额(亿)', '流出总额(亿)', '净额(亿)',
              '净流入家当日上涨率%', '净流出家当日下跌率%',
              '全市场当日均涨%', '全市场上涨率%', '总成交额(亿)',
              '平均净流占成交额%']


def write_csv(path, day_rows):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='')
        w.writeheader()
        for r in day_rows:
            w.writerow({
                '日期': r['date'],
                '标的数': r['n'], '净流入家数': r['n_in'], '净流出家数': r['n_out'],
                '流入总额(亿)': round(r['inflow'], 1),
                '流出总额(亿)': round(r['outflow'], 1),
                '净额(亿)': round(r['net'], 1),
                '净流入家当日上涨率%': round(r['up_in_ratio'], 2) if r['up_in_ratio'] is not None else '',
                '净流出家当日下跌率%': round(r['dn_out_ratio'], 2) if r['dn_out_ratio'] is not None else '',
                '全市场当日均涨%': round(r['avg_chg'], 3) if r['avg_chg'] is not None else '',
                '全市场上涨率%': round(r['up_ratio'], 2) if r['up_ratio'] is not None else '',
                '总成交额(亿)': round(r['total_amount'], 0) if r['total_amount'] else '',
                '平均净流占成交额%': round(r['avg_net_ratio'], 4) if r['avg_net_ratio'] is not None else '',
            })
    print('CSV 已写入 %s (%d 行)' % (path, len(day_rows)))


TOP_CSV_FIELDS = ['日期', '排名', '代码', '名称', '板块', '净额万', '净额占成交额',
                  '超大单净额万', '换手', '当日涨跌', '连续净流入', '方向']

DETAIL_CSV_FIELDS = ['日期', '代码', '名称', '板块', '净额万', '净额占成交额%',
                     '超大单净额万', '超大单占成交额%', '换手%', '收盘价', '当日涨跌%',
                     '连续净流入天数']


def write_detail_csv(path, by_date, dates, names, market):
    """导出个股逐日资金流明细（全量）。"""
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=DETAIL_CSV_FIELDS, restval='')
        w.writeheader()
        n = 0
        for d in dates:
            for r in by_date[d]:
                m = market.get((r['code'], d))
                w.writerow({
                    '日期': d, '代码': r['code'], '名称': names.get(r['code'], ''),
                    '板块': board_of(r['code']),
                    '净额万': round(r['net_all'] / 1e4, 1),
                    '净额占成交额%': round((r['net_ratio'] or 0) * 100, 4),
                    '超大单净额万': round(r['xlarge_net'] / 1e4, 1),
                    '超大单占成交额%': round((r['xlarge_ratio'] or 0) * 100, 4),
                    '换手%': round((r['turnover'] or 0) / 100, 3),
                    '收盘价': r.get('close'),
                    '当日涨跌%': round(m[0], 3) if m else '',
                    '连续净流入天数': r.get('streak'),
                })
                n += 1
    print('个股明细 CSV 已写入 %s (%d 行)' % (path, n))


def board_stats(by_date, dates, market):
    """按板块拆分每日资金流。"""
    boards = ('创业板', '科创板', '主板')
    out = []
    for d in dates:
        agg = {b: dict(n=0, net=0.0, in_n=0, out_n=0, chg=[]) for b in boards}
        for r in by_date[d]:
            b = board_of(r['code'])
            a = agg[b]
            a['n'] += 1
            a['net'] += r['net_all']
            if r['net_all'] > 0:
                a['in_n'] += 1
            elif r['net_all'] < 0:
                a['out_n'] += 1
            m = market.get((r['code'], d))
            if m:
                a['chg'].append(m[0])
        rec = dict(date=d)
        for b in boards:
            a = agg[b]
            rec[b] = dict(n=a['n'], net=a['net'] / 1e8, in_n=a['in_n'], out_n=a['out_n'],
                          avg_chg=(float(np.mean(a['chg'])) if a['chg'] else None),
                          up_ratio=(float(np.mean([c > 0 for c in a['chg']]) * 100)
                                    if a['chg'] else None))
        out.append(rec)
    return out


def write_top_csv(path, all_top):
    exists = os.path.exists(path)
    with open(path, 'a', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=TOP_CSV_FIELDS, restval='')
        if not exists:
            w.writeheader()
        for r in all_top:
            w.writerow(r)
    print('TOP 榜 CSV 已追加 %s (%d 行)' % (path, len(all_top)))


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>全市场每日资金流入流出日报</title><style>
*{box-sizing:border-box}
body{margin:0;padding:24px;font:14px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:22px;margin:0 0 6px}
h2{font-size:16px;margin:28px 0 10px;padding-left:9px;border-left:3px solid #0969da}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 16px;margin-bottom:14px;
display:flex;flex-wrap:wrap;gap:6px 26px;font-size:13px}
.meta b{color:#57606a;font-weight:600;margin-right:6px}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-bottom:14px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(148px,1fr));gap:14px}
.kpi div{border-left:3px solid #d0d7de;padding-left:10px}
.kpi .k{font-size:12px;color:#57606a;margin-bottom:2px}
.kpi .v{font-size:17px;font-weight:600;font-variant-numeric:tabular-nums}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:12px}
table{border-collapse:collapse;width:100%;min-width:900px}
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
<h1>全市场每日资金流入流出日报</h1>
<div class="meta">
<span><b>区间</b>{{START}} ~ {{END}}（{{DAYS}} 个交易日）</span>
<span><b>标的</b>{{NCODES}} 只</span>
<span><b>数据源</b>新浪逐日资金流 + 本地 H5 行情</span>
<span><b>生成时间</b>{{GENTIME}}</span>
</div>

<h2>一、最近交易日概览</h2>
<div class="kpi">
<div><div class="k">最近交易日</div><div class="v">{{LAST_DATE}}</div></div>
<div><div class="k">当日净额</div><div class="v {{C1}}">{{LAST_NET}}</div></div>
<div><div class="k">净流入家数</div><div class="v">{{LAST_NIN}}</div></div>
<div><div class="k">净流入家 当日上涨率</div><div class="v">{{LAST_UPINRATE}}</div></div>
<div><div class="k">当日全市场均涨</div><div class="v {{C2}}">{{LAST_CHG}}</div></div>
<div><div class="k">全市场上涨率</div><div class="v">{{LAST_UPRATE}}</div></div>
<div><div class="k">当日总成交额</div><div class="v">{{LAST_AMT}}</div></div>
<div><div class="k">区间净流入天数占比</div><div class="v">{{IN_DAY_RATIO}}</div></div>
</div>

<h2>二、每日资金流汇总</h2>
<p class="legend">
「流入总额 / 流出总额」= 按个股净额的正负分别累加，反映<b>净额分布的规模</b>，
不等于真实买卖成交额（真实买卖金额恒等）。
红色为净流入日、绿色为净流出日。
</p>
<div class="tbl"><table>
<thead><tr><th>日期</th><th>标的数</th><th>净流入家</th><th>净流出家</th>
<th>流入总额(亿)</th><th>流出总额(亿)</th><th>净额(亿)</th>
<th>净流入家上涨率</th><th>净流出家下跌率</th>
<th>全市场均涨%</th><th>全市场上涨率</th><th>总成交额(亿)</th></tr></thead>
<tbody>{{DAY_ROWS}}</tbody></table></div>

<h2>三、净额与涨跌的对应关系</h2>
<p class="legend">
这是检验「资金流能否解释涨跌」的核心：<b>同一日</b>内，
净流入的股票当天涨了多少、净流出的股票当天跌了多少。
</p>
<div class="tbl"><table>
<thead><tr><th>日期</th><th>净流入家上涨率</th><th>净流出家下跌率</th>
<th>全市场上涨率</th><th>净额(亿)</th><th>全市场均涨%</th></tr></thead>
<tbody>{{CORR_ROWS}}</tbody></table></div>

<h2>四、最近交易日 TOP 净流入</h2>
<div class="tbl"><table>
<thead><tr><th>排名</th><th>代码</th><th>名称</th><th>板块</th><th>净额(万)</th>
<th>净额占成交额%</th><th>超大单净额(万)</th><th>换手%</th>
<th>当日涨跌%</th><th>连续净流入</th></tr></thead>
<tbody>{{INF_ROWS}}</tbody></table></div>

<h2>五、最近交易日 TOP 净流出</h2>
<div class="tbl"><table>
<thead><tr><th>排名</th><th>代码</th><th>名称</th><th>板块</th><th>净额(万)</th>
<th>净额占成交额%</th><th>超大单净额(万)</th><th>换手%</th>
<th>当日涨跌%</th></tr></thead>
<tbody>{{OUT_ROWS}}</tbody></table></div>

<h2>六、连续性统计</h2>
<p class="legend">
单日资金流是「当日结果」，但<b>连续性</b>可能含增量信息：统计历史上出现过
「连续净流入 ≥N 日」的股票，在信号日的次日表现。
</p>
<div class="tbl"><table>
<thead><tr><th>连续净流入天数</th><th>样本数</th><th>信号日均涨%</th>
<th>次日均涨%</th><th>次日上涨率</th><th>次日超额%</th></tr></thead>
<tbody>{{STREAK_ROWS}}</tbody></table></div>

<h2>七、板块拆分</h2>
<p class="legend">
按创业板 / 科创板 / 主板拆分每日资金流。三个板块同属「全单净额」口径，
可比性强。
</p>
<div class="tbl"><table>
<thead><tr><th>日期</th><th>板块</th><th>标的数</th><th>净额(亿)</th>
<th>当日均涨%</th><th>上涨率</th></tr></thead>
<tbody>{{BOARD_ROWS}}</tbody></table></div>

<h2>八、区间板块汇总</h2>
<div class="tbl"><table>
<thead><tr><th>板块</th><th>日均净额(亿)</th><th>净流入日占比</th><th>日均涨跌幅%</th></tr></thead>
<tbody>{{BOARD_SUM_ROWS}}</tbody></table></div>

<div class="note">
<b>口径与方法</b><br>
1. <b>资金流</b> = 新浪逐日接口的全单净额（netamount = 流入 − 流出，含中小单）；
   净额占成交额% = 全单净额 ÷ 当日成交额；超大单为 r0_net / r0_ratio。<br>
   与东财「主力净额（超大单+大单）」口径不同，两者不可直接比较。<br>
2. <b>数据覆盖</b>：{{NCODES}} 只 × {{DAYS}} 个交易日（2025-11-19 至今），
   由 fetch_flow_all.py 一次抓取（约 87 秒）落盘缓存，之后每日增量更新（--daily，约 70 秒）。<br>
3. <b>涨跌</b>取自本地 H5 前复权日线；本地 H5 尚未覆盖的最新交易日，
   用资金流接口自带的 changeratio 补齐（与净额严格同日，口径一致）。<br>
4. <b>每日增量更新</b>见 fetch_flow_all.py 的 --daily 参数。<br>
5. <b>配套 CSV</b>：daily_flow_2026.csv（每日市场级汇总）、
   daily_flow_top.csv（每日 TOP20 净流入/净流出）、daily_flow_detail.csv（个股逐日明细）。
</div>

<div class="warn">
<b>解读提醒</b><br>
1. <b>「净流入家当日上涨率」高是因果方向问题</b>——资金流是成交的拆分，
   股价涨则主动买盘多、净额自然大；这是<b>同步</b>关系，不是资金流「导致」上涨。<br>
2. 资金流对<b>次日</b>的预测力很弱（详见 backtest_flow_impact.py 的检验）：
   同期相关 +0.64，滞后到 T+1 仅 +0.001。<br>
3. 「流入总额 / 流出总额」按净额正负累加，是分布规模指标，
   不是「真实有多少钱买进来」。<br>
4. 本报告为数据统计，不构成投资建议。
</div>
</body></html>
"""


def main():
    ap = argparse.ArgumentParser(description='全市场每日资金流入流出汇总')
    ap.add_argument('--start', default='2025-11-01')
    ap.add_argument('--end', default='2026-12-31')
    ap.add_argument('--date', default='', help='只看指定日期（YYYY-MM-DD）')
    ap.add_argument('--top', type=int, default=20, help='TOP 榜条数')
    ap.add_argument('--out', default='', help='每日汇总 CSV')
    ap.add_argument('--top-out', default='', help='TOP 榜 CSV')
    ap.add_argument('--top-all', action='store_true', help='TOP 榜 CSV 覆盖全部交易日')
    ap.add_argument('--detail-out', default='', help='个股逐日资金流明细 CSV')
    ap.add_argument('--html', default='', help='HTML 日报')
    args = ap.parse_args()

    t0 = time.time()
    names = load_names()
    by_date = load_flow()
    print('资金流 %d 个交易日, %d 只 (%.1f 秒)'
          % (len(by_date), len(names), time.time() - t0))

    dates = sorted(d for d in by_date if args.start.replace('-', '') <= d <= args.end.replace('-', ''))
    if args.date:
        d = args.date.replace('-', '')
        dates = [x for x in dates if x == d]
    if not dates:
        print('区间内无数据')
        return

    # 早期日期覆盖不全（缓存首批抓取时只回溯到 250 个交易日，
    # 头几日只有个别股票有数据），这类日期的市场级汇总没有意义，按覆盖度剔除
    cover = {d: len(by_date[d]) for d in dates}
    max_cover = max(cover.values())
    full = [d for d in dates if cover[d] >= max_cover * 0.9]
    dropped = [d for d in dates if d not in full]
    if dropped:
        print('剔除覆盖不足的 %d 个交易日: %s' % (len(dropped), ', '.join(dropped)))
    dates = full

    market = load_market(dates[0], dates[-1])
    print('行情 %d 条 (%.1f 秒)' % (len(market), time.time() - t0))

    # 资金流接口自带当日涨跌幅（changeratio），与净额严格同日，
    # 因此本地 H5 缺的最新交易日也能正确补上——比联网取「今日行情」可靠
    # （后者只能拿到当天，无法回补历史缺口）。
    filled = 0
    for ds in dates:
        for r in by_date[ds]:
            if (r['code'], ds) in market:
                continue
            if r.get('chg') is None:
                continue
            # 成交额：净额 ÷ 净额占比，可反推当日成交额
            amt = 0.0
            if r.get('net_ratio'):
                amt = r['net_all'] / r['net_ratio']
            market[(r['code'], ds)] = (r['chg'], amt)
            filled += 1
    if filled:
        print('用资金流接口自带的涨跌幅补齐 %d 条 (%.1f 秒)' % (filled, time.time() - t0))

    build_streaks(by_date)

    day_rows = []
    for ds in dates:
        rows = by_date[ds]
        s = summarize_day(rows, market, names, None)
        s['date'] = ds
        day_rows.append(s)

    boards = board_stats(by_date, dates, market)

    print('\n=== 每日汇总（最近 12 日）===')
    print('%-12s %7s %8s %10s %10s %10s %10s %9s' % (
        '日期', '标的数', '净流入家', '流入(亿)', '流出(亿)', '净额(亿)', '均涨%', '上涨率'))
    print('-' * 88)
    for s in day_rows[-12:]:
        print('%-12s %7d %8d %10.1f %10.1f %+10.1f %+9.3f %8.1f%%'
              % (s['date'], s['n'], s['n_in'], s['inflow'], s['outflow'], s['net'],
                 s['avg_chg'] or 0, s['up_ratio'] or 0))

    # 净额与涨跌的相关性
    print('\n=== 净额 与 当日涨跌 的关系 ===')
    nets = np.array([s['net'] for s in day_rows])
    chgs = np.array([s['avg_chg'] for s in day_rows if s['avg_chg'] is not None])
    if len(chgs) == len(nets):
        print('  日频相关系数（净额 vs 全市场均涨）: %+.4f'
              % float(np.corrcoef(nets, chgs)[0, 1]))
    up_ratio = np.array([s['up_in_ratio'] for s in day_rows if s['up_in_ratio'] is not None])
    dn_ratio = np.array([s['dn_out_ratio'] for s in day_rows if s['dn_out_ratio'] is not None])
    if len(up_ratio):
        print('  净流入家当日上涨率: 平均 %.1f%%  最低 %.1f%%  最高 %.1f%%'
              % (up_ratio.mean(), up_ratio.min(), up_ratio.max()))
    if len(dn_ratio):
        print('  净流出家当日下跌率: 平均 %.1f%%  最低 %.1f%%  最高 %.1f%%'
              % (dn_ratio.mean(), dn_ratio.min(), dn_ratio.max()))
    in_days = sum(1 for s in day_rows if s['net'] > 0)
    print('  区间内净流入日 %d / %d (%.0f%%)'
          % (in_days, len(day_rows), in_days / len(day_rows) * 100))

    # TOP 榜
    last = dates[-1]
    inf, out = top_lists(by_date[last], market, names, args.top)
    all_top = []
    print('\n=== %s TOP 净流入 ===' % last)
    for i, r in enumerate(inf, 1):
        m = market.get((r['code'], r['date']))
        rec = dict(日期=last, 排名=i, 代码=r['code'], 名称=names.get(r['code']),
                   板块=board_of(r['code']),
                   净额万=round(r['net_all'] / 1e4, 1),
                   净额占成交额=round((r['net_ratio'] or 0) * 100, 3),
                   超大单净额万=round(r['xlarge_net'] / 1e4, 1),
                   换手=round((r['turnover'] or 0) / 100, 2),
                   当日涨跌=round(m[0], 2) if m else None,
                   连续净流入=r.get('streak'), 方向='净流入')
        all_top.append(rec)
        print('  %2d %-8s %-8s %-6s 净额 %9.1f万 (%6.2f%%) 涨幅 %+6.2f%% 连流 %s日'
              % (i, r['code'], (names.get(r['code']) or '')[:8], board_of(r['code']),
                 rec['净额万'], rec['净额占成交额'], rec['当日涨跌'] or 0, rec['连续净流入']))
    print('\n=== %s TOP 净流出 ===' % last)
    for i, r in enumerate(out, 1):
        m = market.get((r['code'], r['date']))
        rec = dict(日期=last, 排名=i, 代码=r['code'], 名称=names.get(r['code']),
                   板块=board_of(r['code']),
                   净额万=round(r['net_all'] / 1e4, 1),
                   净额占成交额=round((r['net_ratio'] or 0) * 100, 3),
                   超大单净额万=round(r['xlarge_net'] / 1e4, 1),
                   换手=round((r['turnover'] or 0) / 100, 2),
                   当日涨跌=round(m[0], 2) if m else None,
                   连续净流入=r.get('streak'), 方向='净流出')
        all_top.append(rec)
        print('  %2d %-8s %-8s %-6s 净额 %9.1f万 (%6.2f%%) 涨幅 %+6.2f%%'
              % (i, r['code'], (names.get(r['code']) or '')[:8], board_of(r['code']),
                 rec['净额万'], rec['净额占成交额'], rec['当日涨跌'] or 0))

    # 全部交易日的 TOP 榜（供 CSV 使用）
    if args.top_out and args.top_all:
        for d in dates:
            i_rows, o_rows = top_lists(by_date[d], market, names, args.top)
            for i, r in enumerate(i_rows, 1):
                m = market.get((r['code'], r['date']))
                all_top.append(dict(
                    日期=d, 排名=i, 代码=r['code'], 名称=names.get(r['code']),
                    板块=board_of(r['code']), 净额万=round(r['net_all'] / 1e4, 1),
                    净额占成交额=round((r['net_ratio'] or 0) * 100, 3),
                    超大单净额万=round(r['xlarge_net'] / 1e4, 1),
                    换手=round((r['turnover'] or 0) / 100, 2),
                    当日涨跌=round(m[0], 2) if m else None,
                    连续净流入=r.get('streak'), 方向='净流入'))
            for i, r in enumerate(o_rows, 1):
                m = market.get((r['code'], r['date']))
                all_top.append(dict(
                    日期=d, 排名=i, 代码=r['code'], 名称=names.get(r['code']),
                    板块=board_of(r['code']), 净额万=round(r['net_all'] / 1e4, 1),
                    净额占成交额=round((r['net_ratio'] or 0) * 100, 3),
                    超大单净额万=round(r['xlarge_net'] / 1e4, 1),
                    换手=round((r['turnover'] or 0) / 100, 2),
                    当日涨跌=round(m[0], 2) if m else None,
                    连续净流入=r.get('streak'), 方向='净流出'))
        print('\n全区间 TOP 榜 %d 行' % len(all_top))

    # 连续性统计
    # 先算每日全市场均涨（作为次日超额基准）
    day_avg = {}
    for d in dates:
        vals = [market[(r['code'], d)][0] for r in by_date[d]
                if (r['code'], d) in market]
        if vals:
            day_avg[d] = float(np.mean(vals))

    streak_stats = []
    print('\n=== 连续净流入的次日表现 ===')
    for st in (0, 1, 2, 3, 4):
        sel = [r for d in dates for r in by_date[d] if r.get('streak') == st]
        if len(sel) < 100:
            continue
        fwd = []
        ex_arr = []
        sig = []
        for r in sel:
            i = dates.index(r['date']) if r['date'] in dates else -1
            if i < 0 or i + 1 >= len(dates):
                continue
            nd = dates[i + 1]
            m = market.get((r['code'], nd))
            if not m:
                continue
            fwd.append(m[0])
            sm = market.get((r['code'], r['date']))
            if sm:
                sig.append(sm[0])
            if nd in day_avg:
                ex_arr.append(m[0] - day_avg[nd])
        if not fwd:
            continue
        a = np.array(fwd)
        rec = dict(streak=st, n=len(a), avg=float(a.mean()),
                   sig_avg=float(np.mean(sig)) if sig else None,
                   up=float((a > 0).mean() * 100),
                   ex=float(np.mean(ex_arr)) if ex_arr else None)
        streak_stats.append(rec)
        print('  连续净流入%d日 n=%7d 信号日均 %s 次日均 %+.3f%% 上涨 %.1f%% 超额 %s'
              % (st, rec['n'],
                 ('%+.3f%%' % rec['sig_avg']) if rec['sig_avg'] is not None else '-',
                 rec['avg'], rec['up'],
                 ('%+.3f%%' % rec['ex']) if rec['ex'] is not None else '-'))

    if args.out:
        write_csv(args.out, day_rows)
    if args.top_out:
        write_top_csv(args.top_out, all_top)
    if args.detail_out:
        write_detail_csv(args.detail_out, by_date, dates, names, market)
    if args.html:
        write_html(args.html, day_rows, streak_stats, inf, out, names, market, last,
                   boards)

    print('\n总耗时 %.1f 秒' % (time.time() - t0))


def write_html(path, day_rows, streak_stats, inf, out, names, market, last, boards):
    """输出 HTML 日报。"""
    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    day_trs = ''
    for s in day_rows[-60:]:
        day_trs += ('<tr><td class="mono">%s</td><td class="num">%d</td>'
                    '<td class="num">%d</td><td class="num">%d</td>'
                    '<td class="num">%.1f</td><td class="num">%.1f</td>'
                    '<td class="num %s">%s</td>'
                    '<td class="num">%s</td><td class="num">%s</td>'
                    '<td class="num %s">%s</td><td class="num">%s</td>'
                    '<td class="num">%s</td></tr>'
                    % (s['date'], s['n'], s['n_in'], s['n_out'],
                       s['inflow'], s['outflow'], _cls(s['net']), _fmt(s['net'], 1),
                       _pct(s['up_in_ratio']), _pct(s['dn_out_ratio']),
                       _cls(s['avg_chg']), _fmt(s['avg_chg'], 3), _pct(s['up_ratio']),
                       ('%.0f' % s['total_amount']) if s['total_amount'] else '-'))

    corr_trs = ''
    for s in day_rows[-30:]:
        corr_trs += ('<tr><td class="mono">%s</td>'
                     '<td class="num">%s</td><td class="num">%s</td>'
                     '<td class="num">%s</td>'
                     '<td class="num %s">%s</td>'
                     '<td class="num %s">%s</td></tr>'
                     % (s['date'], _pct(s['up_in_ratio']), _pct(s['dn_out_ratio']),
                        _pct(s['up_ratio']), _cls(s['net']), _fmt(s['net']),
                        _cls(s['avg_chg']), _fmt(s['avg_chg'])))

    inf_trs = ''
    for i, r in enumerate(inf, 1):
        m = market.get((r['code'], r['date']))
        inf_trs += ('<tr><td class="num">%d</td><td class="mono">%s</td><td>%s</td>'
                    '<td>%s</td><td class="num">%.1f</td>'
                    '<td class="num">%.3f</td><td class="num">%.1f</td>'
                    '<td class="num">%.2f</td>'
                    '<td class="num %s">%s</td><td class="num">%s</td></tr>'
                    % (i, r['code'], esc(names.get(r['code']) or ''),
                       board_of(r['code']), r['net_all'] / 1e4,
                       (r['net_ratio'] or 0) * 100, r['xlarge_net'] / 1e4,
                       (r['turnover'] or 0) / 100,
                       _cls(m[0] if m else None), _fmt(m[0] if m else None),
                       r.get('streak')))

    out_trs = ''
    for i, r in enumerate(out, 1):
        m = market.get((r['code'], r['date']))
        out_trs += ('<tr><td class="num">%d</td><td class="mono">%s</td><td>%s</td>'
                    '<td>%s</td><td class="num">%.1f</td>'
                    '<td class="num">%.3f</td><td class="num">%.1f</td>'
                    '<td class="num">%.2f</td>'
                    '<td class="num %s">%s</td></tr>'
                    % (i, r['code'], esc(names.get(r['code']) or ''),
                       board_of(r['code']), r['net_all'] / 1e4,
                       (r['net_ratio'] or 0) * 100, r['xlarge_net'] / 1e4,
                       (r['turnover'] or 0) / 100,
                       _cls(m[0] if m else None), _fmt(m[0] if m else None)))

    st_trs = ''
    for s in streak_stats:
        st_trs += ('<tr><td class="rule">连续净流入 %d 日</td><td class="num">%d</td>'
                   '<td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td></tr>'
                   % (s['streak'], s['n'], _cls(s['sig_avg']), _fmt(s['sig_avg'], 3),
                      _cls(s['avg']), _fmt(s['avg'], 3), _pct(s['up']),
                      _cls(s['ex']), _fmt(s['ex'], 3)))

    # 板块拆分（最近 30 个交易日）
    board_trs = ''
    for b in boards[-30:]:
        for bd in ('创业板', '科创板', '主板'):
            a = b[bd]
            board_trs += ('<tr><td class="mono">%s</td><td class="rule">%s</td>'
                          '<td class="num">%d</td>'
                          '<td class="num %s">%s</td>'
                          '<td class="num %s">%s</td>'
                          '<td class="num">%s</td></tr>'
                          % (b['date'], bd, a['n'], _cls(a['net']), _fmt(a['net'], 1),
                             _cls(a['avg_chg']), _fmt(a['avg_chg'], 3),
                             _pct(a['up_ratio'])))

    # 板块汇总（整个区间）
    board_sum = {}
    for bd in ('创业板', '科创板', '主板'):
        nets = [b[bd]['net'] for b in boards]
        chgs = [b[bd]['avg_chg'] for b in boards if b[bd]['avg_chg'] is not None]
        board_sum[bd] = dict(
            net=float(np.mean(nets)), net_up=float(np.mean([x > 0 for x in nets]) * 100),
            chg=float(np.mean(chgs)) if chgs else None)

    last_s = day_rows[-1]
    in_days = sum(1 for s in day_rows if s['net'] > 0)

    html = HTML_TPL
    for k, v in (
            ('START', '%s-%s-%s' % (day_rows[0]['date'][:4], day_rows[0]['date'][4:6],
                                    day_rows[0]['date'][6:])),
            ('END', '%s-%s-%s' % (last_s['date'][:4], last_s['date'][4:6],
                                  last_s['date'][6:])),
            ('DAYS', '%d' % len(day_rows)),
            ('NCODES', '%d' % last_s['n']),
            ('GENTIME', time.strftime('%Y-%m-%d %H:%M:%S')),
            ('LAST_DATE', last_s['date']),
            ('LAST_NET', _fmt(last_s['net'], 1)),
            ('LAST_NIN', '%d' % last_s['n_in']),
            ('LAST_UPINRATE', _pct(last_s['up_in_ratio'])),
            ('LAST_CHG', _fmt(last_s['avg_chg'], 3)),
            ('LAST_UPRATE', _pct(last_s['up_ratio'])),
            ('C1', _cls(last_s['net'])),
            ('C2', _cls(last_s['avg_chg'])),
            ('LAST_AMT', '%.0f亿' % last_s['total_amount'] if last_s['total_amount'] else '-'),
            ('IN_DAY_RATIO', '%.0f%%' % (in_days / len(day_rows) * 100))):
        html = html.replace('{{%s}}' % k, v)
    for k, v in (('DAY_ROWS', day_trs), ('CORR_ROWS', corr_trs),
                 ('INF_ROWS', inf_trs), ('OUT_ROWS', out_trs), ('STREAK_ROWS', st_trs),
                 ('BOARD_ROWS', board_trs)):
        html = html.replace('{{%s}}' % k, v)
    board_sum_trs = ''
    for bd in ('创业板', '科创板', '主板'):
        a = board_sum[bd]
        board_sum_trs += ('<tr><td class="rule">%s</td>'
                          '<td class="num %s">%s</td>'
                          '<td class="num">%s</td>'
                          '<td class="num %s">%s</td></tr>'
                          % (bd, _cls(a['net']), _fmt(a['net'], 1),
                             _pct(a['net_up']), _cls(a['chg']), _fmt(a['chg'], 3)))
    html = html.replace('{{BOARD_SUM_ROWS}}', board_sum_trs)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 日报已写入 %s' % path)


def _fmt(v, digits=2, suffix=''):
    if v is None:
        return '-'
    return '%+.*f%s' % (digits, v, suffix)


def _cls(v):
    if v is None:
        return ''
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


def _pct(v):
    return '-' if v is None else '%.1f%%' % v


if __name__ == '__main__':
    main()
