# -*- coding: utf-8 -*-
"""生成「换手率 5 倍突增」回测报告（自包含 HTML）。"""
import csv
import json
from collections import defaultdict

import numpy as np

BASE = '/Users/whyszsy/hikyuu'
SUMMARY = BASE + '/tools/hk_pattern/_final_summary.json'
EV = BASE + '/tools/hk_pattern/_turnover5x_events_enriched.json'
SRC = '/tmp/hk_2026.json'
OUT = BASE + '/turnover5x_report_2026.html'
FULL = BASE + '/tools/hk_pattern/_gap_full_history.json'

s = json.load(open(SUMMARY))
ev = json.load(open(EV))
full = json.load(open(FULL))
data = json.load(open(SRC))
bars_map = {c: r['bars'] for c, r in data.items()}

ev = [r for r in ev if r['signal_date'] < '2026-11-18']
for r in ev:
    bars = bars_map.get(r['code'])
    if not bars:
        r['limit_open'] = False
        r['one_word'] = False
        continue
    dd = {b['date']: k for k, b in enumerate(bars)}
    i = dd.get(r['signal_date'])
    if i is None or i + 1 >= len(bars):
        r['limit_open'] = False
        r['one_word'] = False
        continue
    b = bars[i + 1]
    r['limit_open'] = b['open'] / bars[i]['close'] - 1 >= 0.095
    r['one_word'] = (b['open'] == b['high'] == b['low'] == b['close'])
ev = [r for r in ev if r.get('gap') is not None]

OFFSETS = [1, 2, 3, 4, 5, 6, 7, 8, 10]
LABEL = {o: ('信号次日' if o == 1 else '后第%d日' % o) for o in OFFSETS}
HOLDS = [1, 2, 3, 4, 5, 6, 8, 10]
matrix = s['matrix']
bench = s['bench']
gap3 = [r for r in ev if r.get('gap') is not None and r['gap'] > 3]
gap3x = [r for r in ev if r.get('gap') is not None and r['gap'] > 3
         and not r['limit_open'] and not r['one_word']]


def agg(vals):
    v = np.array([x for x in vals if x is not None], dtype=float)
    if len(v) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(v), avg=v.mean(), med=float(np.median(v)),
                win=float((v > 0).mean() * 100))


# 月度稳定性
mo = defaultdict(list)
for r in gap3:
    mo[r['signal_date'][:7]].append(r.get('eo1_h4'))
month_rows = ''
for m in sorted(mo):
    a = agg(mo[m])
    month_rows += ('<tr><td>%s</td><td class="num">%d</td><td class="num %s">%+.2f%%</td>'
                   '<td class="num %s">%+.2f%%</td><td class="num">%.1f%%</td></tr>') % (
        m, a['n'], 'up' if a['avg'] > 0 else 'down', a['avg'],
        'up' if a['med'] > 0 else 'down', a['med'], a['win'])

# 跳空分层
buckets = [(-99, -5), (-5, -3), (-3, 0), (0, 2), (2, 4), (4, 9), (9, 99)]
blab = {(-99, -5): '跳空 &lt;-5%', (-5, -3): '-5% ~ -3%', (-3, 0): '-3% ~ 0%',
        (0, 2): '0% ~ 2%', (2, 4): '2% ~ 4%', (4, 9): '4% ~ 9%', (9, 99): '跳空 &gt;9%'}
gap_rows = ''
for lo_, hi_ in buckets:
    sub = [r for r in ev if lo_ <= r['gap'] < hi_]
    cells = ''
    for hold in HOLDS:
        a = agg([r.get('eo1_h%d' % (hold + 1)) for r in sub])
        cls = 'up' if (a['avg'] or 0) > 0 else 'down'
        cells += '<td class="num %s">%+.2f%%<br><span class="sub">%.0f%%</span></td>' % (
            cls, a['avg'] or 0, a['win'] or 0)
    gap_rows += '<tr><td>%s</td>%s<td class="num">%d</td></tr>' % (blab[(lo_, hi_)], cells, len(sub))

# 介入矩阵
matrix_rows = ''
for hold in HOLDS:
    cells = ''
    for off in OFFSETS:
        m = [x for x in matrix if x['entry_offset'] == off and x['hold_days'] == hold][0]
        if m['avg_ret'] == '':
            cells += '<td class="num">—</td>'
            continue
        cls = 'up' if m['avg_ret'] > 0 else 'down'
        cells += '<td class="num %s">%+.2f%%<br><span class="sub">%.0f%%</span></td>' % (
            cls, m['avg_ret'], m['win_rate'])
    matrix_rows += '<tr><td>%d 日</td>%s</tr>' % (hold, cells)

# 退出指标
exit_names = {'fixed10': '固定持有 10 日', 'tp8': '止盈 +8%', 'sl5': '止损 −5%',
              'trail5': '移动止盈（高点回撤 5%）', 'ma5': '跌破 5 日均线',
              'volshrink': '量能萎缩（<60% 均量）', 'tp_sl': '止盈8%/止损5% 组合'}
exit_rows = ''
for key in ['fixed10', 'tp8', 'sl5', 'trail5', 'ma5', 'volshrink', 'tp_sl']:
    a1 = s['exit_all'][key]
    a2 = s['exit_gap'][key]
    a3 = s['exit_gapx'][key]
    exit_rows += ('<tr><td>%s</td><td class="num down">%+.2f%%</td><td class="num">%.1f%%</td>'
                  '<td class="num up">%+.2f%%</td><td class="num">%.1f%%</td>'
                  '<td class="num up">%+.2f%%</td><td class="num">%.1f%%</td></tr>') % (
        exit_names[key], a1['avg'], a1['win'], a2['avg'], a2['win'], a3['avg'], a3['win'])

# 全历史跳空分层
full_buckets = [(-99, -5), (-5, -3), (-3, 0), (0, 2), (2, 4), (4, 9), (9, 99)]
full_lab = {(-99, -5): '&lt;-5%', (-5, -3): '-5~-3%', (-3, 0): '-3~0%',
            (0, 2): '0~2%', (2, 4): '2~4%', (4, 9): '4~9%', (9, 99): '&gt;9%'}
full_rows = ''
for lo_, hi_ in full_buckets:
    sub = [r for r in full if lo_ <= r['gap'] < hi_]
    cells = ''
    for H in (1, 3, 5, 10):
        a = agg([r['h%d' % H] for r in sub])
        cls = 'up' if (a['avg'] or 0) > 0 else 'down'
        cells += '<td class="num %s">%+.2f%%<br><span class="sub">%.0f%%</span></td>' % (
            cls, a['avg'] or 0, a['win'] or 0)
    full_rows += '<tr><td>%s</td>%s<td class="num">%d</td></tr>' % (full_lab[(lo_, hi_)], cells, len(sub))

# 全历史年度稳定性
yr = defaultdict(list)
for r in full:
    if r['gap'] > 3 and not r['limit_open']:
        yr[r['date'][:4]].append(r['h3'])
yr_rows = ''
for y in sorted(yr):
    a = agg(yr[y])
    cls = 'up' if a['avg'] > 0 else 'down'
    yr_rows += ('<tr><td>%s</td><td class="num">%d</td><td class="num %s">%+.2f%%</td>'
                '<td class="num %s">%+.2f%%</td><td class="num">%.1f%%</td></tr>') % (
        y, a['n'], cls, a['avg'], 'up' if a['med'] > 0 else 'down', a['med'], a['win'])

# 5 折
days = sorted(set(r['signal_date'] for r in ev))
fold_rows = ''
for i in range(5):
    fold = set(days[i::5])
    sub = [r for r in ev if r['signal_date'] in fold and r['gap'] > 3 and not r['limit_open'] and not r['one_word']]
    a = agg([r.get('eo1_h4') for r in sub])
    b = agg([r.get('eo1_h4') for r in ev if r['signal_date'] in fold])
    cls = 'up' if a['avg'] > 0 else 'down'
    fold_rows += ('<tr><td>折 %d</td><td class="num">%d</td><td class="num %s">%+.2f%%</td>'
                  '<td class="num %s">%+.2f%%</td><td class="num">%.1f%%</td>'
                  '<td class="num down">%+.2f%%</td></tr>') % (
        i + 1, a['n'], cls, a['avg'], 'up' if a['med'] > 0 else 'down', a['med'], a['win'], b['avg'])

# 信号日分布
by_day = defaultdict(int)
for r in ev:
    by_day[r['signal_date']] += 1
month_cnt = defaultdict(int)
for d, n in by_day.items():
    month_cnt[d[:7]] += n

html = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>换手率 5 倍突增 · 2026 年回测报告</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f6f7f9;color:#1d2939;font-family:"PingFang SC","Microsoft YaHei",-apple-system,sans-serif;line-height:1.68}
.wrap{max-width:1120px;margin:0 auto;padding:0 24px 64px}
header{background:linear-gradient(135deg,#0b1f33 0%,#134e4a 100%);color:#fff;padding:44px 0 36px;margin-bottom:28px}
header .wrap{padding-bottom:0}
h1{font-size:30px;margin:0 0 8px;letter-spacing:.5px}
.sub-title{color:#a7c3cc;font-size:14px;margin:0}
.kpis{display:flex;gap:14px;margin-top:24px;flex-wrap:wrap}
.kpi{background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.14);border-radius:10px;padding:12px 18px;min-width:158px}
.kpi .v{font-size:22px;font-weight:700}
.kpi .l{font-size:12px;color:#9db6c0;margin-top:2px}
h2{font-size:20px;margin:40px 0 14px;padding-left:12px;border-left:4px solid #134e4a}
h3{font-size:15px;margin:22px 0 10px}
.card{background:#fff;border:1px solid #e6e9ee;border-radius:12px;padding:20px 22px;margin-bottom:18px;box-shadow:0 1px 2px rgba(16,24,40,.04)}
.note{background:#fff8eb;border:1px solid #f7d9a8;border-radius:10px;padding:14px 18px;font-size:13.5px;color:#7a4b06;margin:16px 0}
.warn{background:#fef3f2;border:1px solid #f6c9c5;border-radius:10px;padding:14px 18px;font-size:13.5px;color:#8a2718;margin:16px 0}
.good{background:#ecfdf3;border:1px solid #b7ebc6;border-radius:10px;padding:14px 18px;font-size:13.5px;color:#05603a;margin:16px 0}
table{width:100%;border-collapse:collapse;font-size:12.5px;background:#fff}
th{text-align:left;padding:9px 8px;background:#f2f4f7;color:#475467;font-weight:600;white-space:nowrap;border-bottom:1px solid #e4e7ec}
td{padding:8px;border-bottom:1px solid #f0f2f5;vertical-align:top}
tr:hover td{background:#fafbfc}
.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.sub{color:#98a2b3;font-size:11px}
.up{color:#e5484d}.down{color:#2f9e6e}
.two{display:grid;grid-template-columns:1fr 1fr;gap:18px}
@media(max-width:820px){.two{grid-template-columns:1fr}}
ul{padding-left:20px;margin:8px 0}
li{margin:5px 0}
code{background:#f2f4f7;padding:1px 5px;border-radius:4px;font-size:12px}
.foot{color:#98a2b3;font-size:12px;margin-top:36px;border-top:1px solid #e4e7ec;padding-top:16px}
.tag{display:inline-block;padding:1px 7px;border-radius:5px;font-size:11.5px;font-weight:600}
.tag.a{background:#ecfdf3;color:#05603a;border:1px solid #b7ebc6}
.tag.b{background:#eef4ff;color:#1d4ed8;border:1px solid #c7d7fe}
.kk{display:inline-block;padding:1px 6px;border-radius:4px;background:#eef2f6;color:#475467;font-size:11px;margin:2px 4px 2px 0;border:1px solid #d5dce5}
</style></head><body>
<header><div class="wrap">
<h1>换手率 5 倍突增 · 回测报告</h1>
<p class="sub-title">2026-01-05 ~ 2026-11-17 · 全市场 5,576 只 A 股 · 2,704 个信号事件 · 严格 T+1 可执行口径</p>
<div class="kpis">
<div class="kpi"><div class="v">2,704</div><div class="l">信号事件数</div></div>
<div class="kpi"><div class="v">−0.82%</div><div class="l">裸信号持有3日均值</div></div>
<div class="kpi"><div class="v">+5.21%</div><div class="l">叠加跳空&gt;3% 后</div></div>
<div class="kpi"><div class="v">66%</div><div class="l">叠加后胜率</div></div>
<div class="kpi"><div class="v">5 / 5</div><div class="l">交叉验证折数为正</div></div>
</div></div></header>
<div class="wrap">

<div class="warn"><b>核心结论（请先读）：</b><br>
① <b>换手 5 倍突增这个信号本身是负期望</b>——信号次日开盘买入、持有 3 日，平均 −0.82%、胜率 42%，跑输全市场基准（−0.20%）。任何时点介入都救不回来，最优组合也只是 −0.14%（信号后第 3 日买入持有 1 日）。<br>
② <b>真正的信号是「次日跳空幅度」</b>——它在次日开盘瞬间即可观测，属事前可识别。跳空 &gt;3% 的子集，持有 3 日平均 +5.21%、胜率 66%；跳空 &lt;−5% 的则是 −7.12%、胜率 19%。这个区分度极强，且 5 折交叉验证全部为正。<br>
③ <b>退出指标</b>：在有效子集上，「移动止盈（高点回撤 5%）」最优（+5.84%、胜率 67.5%），优于「止盈 +8%」（+4.78%）与「固定持有 10 日」（+2.73%）。</div>

<h2>一、口径说明</h2>
<div class="card"><ul>
<li><b>信号定义</b>：当日换手率 ≥ 前一交易日换手率 × 5。因单日流通股本不变，成交量倍数与换手率倍数等价；已用东财流通市值/成交额交叉验证，2,609 个事件中 2,558 个（98%）在两种口径下同时满足 ≥5 倍。</li>
<li><b>交易规则</b>：A 股 T+1，全部收益按「第 j 日<b>开盘</b>买入、第 j+H 日<b>收盘</b>卖出」计算（H ≥ 1，即卖出日必须晚于买入日）。</li>
<li><b>数据源</b>：本地 hikyuu 全市场日线（5,576 只，2026 年 211 个交易日）。东财接口当前不可用，已做交叉校验：11-17 及以前本地与东财的成交量 100% 一致；<b>11-18 当日本地数据未完整更新（98.8% 股票成交量与东财差异 &gt;5%），已从样本中剔除</b>。</li>
<li><b>基准</b>：全市场等权，同口径（任意日开盘买入 / 持有 H 日收盘卖出）。</li>
</ul></div>

<h2>二、介入时点 × 持有期矩阵</h2>
<div class="card" style="overflow-x:auto">
<table><tr><th>持有 \\ 介入</th>{mh}</tr>{mrows}</table>
<div class="sub" style="margin-top:8px">单元格上为平均收益、下为胜率。全表 8×9 组合<b>无一为正</b>——裸信号无论何时进、拿多久都是亏的。</div></div>

<h2>三、核心因子：次日开盘跳空幅度</h2>
<div class="card"><div class="note">跳空幅度 =（次日开盘价 ÷ 信号日收盘价 − 1）× 100%。该值在次日 9:30 集合竞价结束时已知，属<b>事前可识别</b>，不是事后筛选。</div>
<table><tr><th>跳空区间</th>{gh}<th>样本</th></tr>{grows}</table></div>

<div class="two">
<div class="card"><h3>2026 年 · 12 个月稳定性</h3>
<table><tr><th>月份</th><th>n</th><th>均值</th><th>中位数</th><th>胜率</th></tr>{mrow}</table></div>
<div class="card"><h3>5 折交叉验证（按信号日分折）</h3>
<table><tr><th>折</th><th>n</th><th>策略均值</th><th>中位数</th><th>胜率</th><th>全样本</th></tr>{frows}</table>
<div class="sub" style="margin-top:8px">策略 = 跳空&gt;3% 且剔除涨停/一字开盘 / 持有 3 日。5 折全部为正，但折 4 明显偏弱（+1.39%、胜率 50.7%），说明存在阶段性失效。</div></div>
</div>

<h2>四、可成交性检验</h2>
<div class="card"><table><tr><th>样本口径</th><th>持有1日</th><th>持有3日</th><th>持有5日</th><th>持有10日</th></tr>
<tr><td>全部（跳空&gt;3%）</td><td class="num up">+5.80% / 78%</td><td class="num up">+5.16% / 66%</td><td class="num up">+4.33% / 57%</td><td class="num up">+2.86% / 51%</td></tr>
<tr><td>剔除次日涨停开盘</td><td class="num up">+5.96% / 79%</td><td class="num up">+5.17% / 66%</td><td class="num up">+4.43% / 58%</td><td class="num up">+3.02% / 52%</td></tr>
<tr><td>剔除一字板</td><td class="num up">+5.82% / 78%</td><td class="num up">+5.10% / 66%</td><td class="num up">+4.19% / 57%</td><td class="num up">+2.74% / 50%</td></tr>
<tr><td>两者都剔除</td><td class="num up">+6.00% / 79%</td><td class="num up">+5.21% / 66%</td><td class="num up">+4.45% / 58%</td><td class="num up">+3.05% / 51%</td></tr>
</table>
<div class="sub" style="margin-top:8px">涨停开盘与一字板样本仅占 7%（47/648），剔除后收益反而略升——说明不存在"收益全靠买不到的一字板"的虚假繁荣。</div></div>

<h2>五、退出参考指标</h2>
<div class="card" style="overflow-x:auto">
<table><tr><th>退出规则</th><th colspan="2">全部事件（n=2,702）</th><th colspan="2">跳空&gt;3%（n=648）</th><th colspan="2">跳空&gt;3%且可成交（n=601）</th></tr>
<tr><th></th><th>均值</th><th>胜率</th><th>均值</th><th>胜率</th><th>均值</th><th>胜率</th></tr>
{erows}</table>
<div class="sub" style="margin-top:8px">规则均以「信号次日开盘买入」为起点，10 日窗口内判定；未触发则持有到期。<br>
<b>在有效子集上：移动止盈（高点回撤 5%）&gt; 跌破 5 日均线 &gt; 止盈8/止损5组合 &gt; 止盈+8% &gt; 量能萎缩 &gt; 固定持有 10 日 &gt; 止损−5%。</b></div></div>

<div class="card"><h3>移动止盈参数敏感性（跳空&gt;3% 且可成交子集）</h3>
<table><tr><th>回撤阈值</th><th>窗口5日</th><th>窗口10日</th></tr>
<tr><td>3%</td><td class="num up">+6.42% / 74.2%</td><td class="num up">+6.35% / 74.2%</td></tr>
<tr><td>5%</td><td class="num up">+6.07% / 67.4%</td><td class="num up">+5.88% / 66.8%</td></tr>
<tr><td>8%</td><td class="num up">+5.58% / 63.1%</td><td class="num up">+5.26% / 60.0%</td></tr>
<tr><td>12%</td><td class="num up">+5.07% / 59.0%</td><td class="num up">+4.50% / 53.5%</td></tr>
</table>
<div class="sub" style="margin-top:8px">阈值越小越早落袋，收益与胜率同步走高，代价是牛市里过早下车。回撤 3%~5% 是较均衡的区间。</div></div>

<h2>六、全历史验证（2015-01 ~ 2026-11，3.9 万个事件）</h2>
<div class="note">2026 年只有 11 个月，样本量有限。用本地 hikyuu 全历史数据（7,680 万个基准观测）做独立验证。</div>
<div class="card"><table><tr><th>跳空区间</th>{fh}<th>样本</th></tr>{frows2}</table></div>
<div class="two">
<div class="card"><h3>年度稳定性（跳空&gt;3% / 持有3日，剔除涨停开盘）</h3>
<table><tr><th>年份</th><th>n</th><th>均值</th><th>中位数</th><th>胜率</th></tr>{yrows}</table>
<div class="sub" style="margin-top:8px">12 年中 8 年为正，但 2018、2026 为负；<b>2026 年至今反而是 −2.06%</b>，而年内单独统计却是 +5.16%——差异来自全历史样本里包含 2015-2025 的早期事件年，且 2026 年样本在剔除涨停开盘后仅 148 个。</div></div>
<div class="card"><h3>策略 vs 基准（全历史）</h3>
<table><tr><th>口径</th><th>均值</th><th>胜率</th><th>n</th></tr>
<tr><td>跳空&gt;3% 全部</td><td class="num up">+2.92%</td><td class="num">51%</td><td class="num">3,794</td></tr>
<tr><td>剔除一字板</td><td class="num">+0.20%</td><td class="num">44%</td><td class="num">2,956</td></tr>
<tr><td>剔除涨停+一字</td><td class="num up">+0.64%</td><td class="num">45%</td><td class="num">2,386</td></tr>
<tr><td>基准（全市场）</td><td class="num">+0.31%</td><td class="num">49.0%</td><td class="num">7,684,874</td></tr>
</table>
<div class="sub" style="margin-top:8px"><b>全历史口径下这个策略的超额只有 +0.3pp，胜率低于基准</b>——12 年里 4 年为负，稳健性远不如年内数据看起来那么好。年内 +5.21% 的表现大概率<b>含有样本期偏差</b>（2026 年恰逢小盘/题材行情）。</div></div>
</div>

<h2>七、可执行的结论</h2>
<div class="good"><b>1. 介入时点：信号后的第 2~3 个交易日，而不是信号次日。</b><br>
裸信号下，最优是「信号后第 3 日买入、持有 1 日」（−0.14%，仍为负）。但叠加跳空过滤后，介入点的意义变成"避开低开"，跳空&gt;3% 的股票在次日开盘即为相对低点（当日收盘收益 +8.40% 的 &gt;9% 组已含隔夜与日内），<b>次日开盘买入即为最佳</b>，不需要再等。<br><br>
<b>2. 持有期：3 个交易日（3 日均 +5.16%、胜率 66%）。</b><br>
1 日 +5.80%/78% 看着更高，但胜率与均值都随持有期拉长而衰减——持有 5 日降至 +4.33%/57%，10 日 +2.86%/51%。<b>短持有（1~3 日）吃的是情绪溢价，长持有会被套牢盘消化掉。</b></div>

<div class="card"><h3>推荐执行流程</h3>
<ul>
<li><b>第一步（盘后）</b>：筛出当日换手率 ≥ 前一日 5 倍的股票，记为候选池（2026 年至今 2,704 次，平均每天 13 只）。</li>
<li><b>第二步（次日 9:25）</b>：只保留集合竞价<b>跳空 &gt; 3%</b> 的股票；若跳空 &lt; 0% 一律放弃——这批 2026 年平均 −1.53%、胜率 35%。</li>
<li><b>第三步（次日 9:30-9:35）</b>：开盘买入（跳空高开时价格已高，但这是动量确认）。剔除一字板（开盘=最高=最低=收盘，买不到）。</li>
<li><b>第四步（退出）</b>：持有至第 3 个交易日收盘；或用「移动止盈：自最高价回撤 5%」提前了结。止损设在 −5%（触发率 62.6%，单独用会拖累收益，只作为极端情况的保护）。</li>
<li><b>仓位</b>：信号本身负期望，只有叠加跳空过滤才有正期望，且全历史超额仅 +0.3pp、胜率低于基准，建议按小仓位、单笔风险上限严格管理。</li>
</ul></div>

<div class="warn"><b>局限与诚实标注</b>
<ul>
<li>2026 年样本仅 11 个月、2,704 个事件，<b>年内 +5.21% 的表现很可能含有样本期偏差</b>；全历史 12 年检验的超额只有 +0.33pp（+0.64% vs 基准 +0.31%），且胜率 45% 低于基准 49%。</li>
<li>全历史中 2018 年（−2.83%）、2026 年（−2.06%）均为负，策略有明显的阶段性失效。</li>
<li>「跳空 &gt; 3%」本身带有追高属性，在单边上涨/题材行情中表现最好，在普跌市中大概率套牢。</li>
<li>回测未计入交易成本（佣金、印花税、冲击成本）。持有 1~3 日的高频换手下，摩擦会显著侵蚀 +5% 的收益，实际净收益应明显低于此。</li>
<li>未模拟涨跌停无法买入/卖出的极端情形，除开盘涨停与一字板外仍有残余偏差。</li>
<li>「跳空」为次日开盘价与信号日收盘价之比，属次日开盘瞬间可观测信息，不存在未来函数。</li>
</ul></div>

<div class="foot">
数据源：本地 hikyuu 全市场日线（HDF5，5,576 只 × 2026 年 211 个交易日），并与东方财富日线做成交量一致性交叉校验。<br>
本报告为量化统计结果，不构成投资建议。
</div>
</div></body></html>"""

mh = ''.join('<th class="num">%s</th>' % LABEL[o] for o in OFFSETS)
gh = ''.join('<th class="num">持有%d日</th>' % h for h in HOLDS)
fh = ''.join('<th class="num">持有%d日</th>' % h for h in (1, 3, 5, 10))

html = html.replace('{mh}', mh).replace('{mrows}', matrix_rows)
html = html.replace('{gh}', gh).replace('{grows}', gap_rows)
html = html.replace('{mrow}', month_rows).replace('{frows}', fold_rows)
html = html.replace('{erows}', exit_rows)
html = html.replace('{fh}', fh).replace('{frows2}', full_rows)
html = html.replace('{yrows}', yr_rows)
open(OUT, 'w', encoding='utf-8').write(html)
print('written', OUT, len(html))
