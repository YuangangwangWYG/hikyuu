# -*- coding: utf-8 -*-
"""生成「换手率 5 倍突增」回测报告（v2，严格无前视口径）。"""
import csv
import json
from collections import defaultdict

import numpy as np

BASE = '/Users/whyszsy/hikyuu'
DS = BASE + '/tools/hk_pattern/_hist_dataset_clean.json'
EXIT = BASE + '/tools/hk_pattern/_exit_final.json'
OUT = BASE + '/turnover5x_report_2026.html'
BENCH = {1: (0.20, 48.8), 2: (0.25, 48.9), 3: (0.31, 49.0),
         5: (0.43, 49.0), 8: (0.59, 49.1), 10: (0.70, 49.0)}
HOLDS = (1, 2, 3, 5, 8, 10)
OFFSETS = (1, 2, 3, 4, 5, 6, 8, 10)
RULE_NAMES = {
    'R1 前20日跌>10%': '前 20 日累计跌幅 &gt; 10%（超跌）',
    'R2 振幅>=12%+前20日跌>10%': '振幅 ≥ 12% <b>且</b> 前 20 日跌 &gt; 10%',
    'R3 收盘位>=0.8+前20日跌>10%': '信号日收在日内高位（≥80%）<b>且</b> 前 20 日跌 &gt; 10%',
    'R4 信号日涨0~3%+前20日跌>10%': '信号日涨 0~3% <b>且</b> 前 20 日跌 &gt; 10%',
    'R5 倍数>=8+前20日跌>10%': '换手倍数 ≥ 8 <b>且</b> 前 20 日跌 &gt; 10%',
}
RULES = {
    'R1 前20日跌>10%': lambda r: r['pre20'] < -10,
    'R2 振幅>=12%+前20日跌>10%': lambda r: r['amp'] >= 12 and r['pre20'] < -10,
    'R3 收盘位>=0.8+前20日跌>10%': lambda r: r['cpos'] >= 0.8 and r['pre20'] < -10,
    'R4 信号日涨0~3%+前20日跌>10%': lambda r: 0 <= r['chg'] < 3 and r['pre20'] < -10,
    'R5 倍数>=8+前20日跌>10%': lambda r: r['vr'] >= 8 and r['pre20'] < -10,
}


def agg(v):
    a = np.array([x for x in v if x is not None], dtype=float)
    if len(a) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(a), avg=a.mean(), med=float(np.median(a)), win=float((a > 0).mean() * 100))


rows = json.load(open(DS))
rows = [r for r in rows if r['date'] < '2026-11-18']
y26 = [r for r in rows if r['date'] >= '2026-01-01']
exit_rows = json.load(open(EXIT))

# 介入矩阵（2026年内，裸信号）
mat = list(csv.DictReader(open(BASE + '/turnover5x_entry_matrix_2026.csv', encoding='utf-8-sig')))

# ---------- 表格构造 ----------
mat_rows = ''
for H in HOLDS:
    cells = ''
    for off in OFFSETS:
        m = [x for x in mat if int(x['entry_offset']) == off and int(x['hold_days']) == H][0]
        if m['avg_ret'] == '':
            cells += '<td class="num">—</td>'
            continue
        v = float(m['avg_ret'])
        w = float(m['win_rate'])
        cls = 'up' if v > 0 else 'down'
        cells += '<td class="num %s">%+.2f%%<br><span class="sub">%.0f%%</span></td>' % (cls, v, w)
    mat_rows += '<tr><td>%d 日</td>%s</tr>' % (H, cells)

bench_rows = ''
for H in HOLDS:
    a = agg([r.get('h%d' % H) for r in rows])
    b = agg([r.get('h%d' % H) for r in y26])
    bench_rows += ('<tr><td>%d 日</td><td class="num up">%+.2f%%<br><span class="sub">%.0f%%</span></td>'
                   '<td class="num down">%+.2f%%<br><span class="sub">%.0f%%</span></td>'
                   '<td class="num">%+.2f%%<br><span class="sub">%.0f%%</span></td></tr>') % (
        H, a['avg'], a['win'], b['avg'], b['win'], BENCH[H][0], BENCH[H][1])

rule_rows = ''
for nm in RULES:
    fn = RULES[nm]
    cells = ''
    for H in (1, 3, 5, 10):
        a26 = agg([r.get('h%d' % H) for r in y26 if fn(r)])
        aa = agg([r.get('h%d' % H) for r in rows if fn(r)])
        at = agg([r.get('h%d' % H) for r in rows if fn(r) and r['date'] <= '2021-12-31'])
        ae = agg([r.get('h%d' % H) for r in rows if fn(r) and r['date'] > '2021-12-31'])
        c1 = 'up' if a26['avg'] > 0 else 'down'
        c2 = 'up' if aa['avg'] > 0 else 'down'
        c3 = 'up' if at['avg'] > 0 else 'down'
        c4 = 'up' if ae['avg'] > 0 else 'down'
        cells += ('<td class="num %s">%+.2f%%<br><span class="sub">%.0f%%</span></td>'
                  '<td class="num %s">%+.2f%%<br><span class="sub">%.0f%%</span></td>'
                  '<td class="num %s">%+.2f%%<br><span class="sub">%.0f%%</span></td>'
                  '<td class="num %s">%+.2f%%<br><span class="sub">%.0f%%</span></td>') % (
            c1, a26['avg'], a26['win'], c2, aa['avg'], aa['win'],
            c3, at['avg'], at['win'], c4, ae['avg'], ae['win'])
    rule_rows += '<tr><td>%s</td>%s</tr>' % (RULE_NAMES[nm], cells)

# 跨年度
yr = defaultdict(list)
for r in rows:
    yr[r['date'][:4]].append(r)
year_rows = ''
for y in sorted(yr):
    s = yr[y]
    a3 = agg([r.get('h3') for r in s])
    a10 = agg([r.get('h10') for r in s])
    c3 = 'up' if a3['avg'] > 0 else 'down'
    c10 = 'up' if a10['avg'] > 0 else 'down'
    year_rows += ('<tr><td>%s</td><td class="num">%d</td><td class="num %s">%+.2f%%</td>'
                  '<td class="num">%.1f%%</td><td class="num %s">%+.2f%%</td>'
                  '<td class="num">%.1f%%</td></tr>') % (
        y, len(s), c3, a3['avg'], a3['win'], c10, a10['avg'], a10['win'])

# R1 跨年度
fn1 = RULES['R1 前20日跌>10%']
yr1 = defaultdict(list)
for r in rows:
    if fn1(r):
        yr1[r['date'][:4]].append(r)
r1_rows = ''
for y in sorted(yr1):
    s = yr1[y]
    a = agg([r.get('h10') for r in s])
    c = 'up' if a['avg'] > 0 else 'down'
    r1_rows += ('<tr><td>%s</td><td class="num">%d</td><td class="num %s">%+.2f%%</td>'
                '<td class="num">%.1f%%</td></tr>') % (y, len(s), c, a['avg'], a['win'])

# 退出指标
exit_map = {}
for e in exit_rows:
    exit_map[(e['sample'], e['rule'])] = e
exit_rows_html = ''
for nm in ['全历史全部事件', '2026年内全部事件', '全历史 R1 前20日跌>10%',
           '全历史 R2 振幅>=12%+前20日跌>10%']:
    for key in ['fixed10', 'tp8', 'sl5', 'trail5', 'ma5', 'volshrink', 'tp_sl']:
        e = exit_map.get((nm, key))
        if not e:
            continue
        v = float(e['avg_ret'])
        w = float(e['win_rate'])
        cls = 'up' if v > 0 else 'down'
        exit_rows_html += ('<tr><td>%s</td><td>%s</td><td class="num %s">%+.2f%%</td>'
                           '<td class="num">%.1f%%</td><td class="num">%.1f%%</td></tr>') % (
            nm, e['rule_name'], cls, v, w, float(e['hit_rate']))

html = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>换手率 5 倍突增 · 回测报告（2026 年 · 无前视口径）</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f6f7f9;color:#1d2939;font-family:"PingFang SC","Microsoft YaHei",-apple-system,sans-serif;line-height:1.68}
.wrap{max-width:1140px;margin:0 auto;padding:0 24px 64px}
header{background:linear-gradient(135deg,#1a1035 0%,#3b2f6b 100%);color:#fff;padding:44px 0 36px;margin-bottom:28px}
header .wrap{padding-bottom:0}
h1{font-size:30px;margin:0 0 8px;letter-spacing:.5px}
.sub-title{color:#c3bce0;font-size:14px;margin:0}
.kpis{display:flex;gap:14px;margin-top:24px;flex-wrap:wrap}
.kpi{background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.14);border-radius:10px;padding:12px 18px;min-width:160px}
.kpi .v{font-size:22px;font-weight:700}
.kpi .l{font-size:12px;color:#b0a8d0;margin-top:2px}
h2{font-size:20px;margin:40px 0 14px;padding-left:12px;border-left:4px solid #3b2f6b}
h3{font-size:15px;margin:22px 0 10px}
.card{background:#fff;border:1px solid #e6e9ee;border-radius:12px;padding:20px 22px;margin-bottom:18px;box-shadow:0 1px 2px rgba(16,24,40,.04)}
.note{background:#eef4ff;border:1px solid #c7d7fe;border-radius:10px;padding:14px 18px;font-size:13.5px;color:#1e3a8a;margin:16px 0}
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
@media(max-width:860px){.two{grid-template-columns:1fr}}
ul{padding-left:20px;margin:8px 0}
li{margin:5px 0}
.foot{color:#98a2b3;font-size:12px;margin-top:36px;border-top:1px solid #e4e7ec;padding-top:16px}
.hl{background:#fff4e5;padding:0 4px;border-radius:3px}
</style></head><body>
<header><div class="wrap">
<h1>换手率 5 倍突增 · 回测报告</h1>
<p class="sub-title">2026-01-05 ~ 2026-11-17（年内） + 2015-01 ~ 2026-11（全历史，30,396 个事件）· 严格 T+1 · 零前视偏差</p>
<div class="kpis">
<div class="kpi"><div class="v">1,660</div><div class="l">2026 年内信号事件</div></div>
<div class="kpi"><div class="v">30,396</div><div class="l">全历史信号事件</div></div>
<div class="kpi"><div class="v">−0.92%</div><div class="l">年内裸信号持 3 日</div></div>
<div class="kpi"><div class="v">+6.94%</div><div class="l">全历史 R1 规则持 10 日</div></div>
<div class="kpi"><div class="v">62.7%</div><div class="l">该规则胜率</div></div>
</div></div></header>
<div class="wrap">

<div class="warn"><b>先说结论（三条，都与直觉相反）：</b><br>
① <b>「换手 5 倍突增」这个信号本身，在 2026 年是负期望。</b>信号次日开盘买入、持有 3 日，平均 −0.92%、胜率 42.5%，跑输全市场基准（−0.20%）。任何介入时点、任何持有期都救不回来——8×10 的组合里没有一个是正的。<br>
② <b>年内唯一有正期望的是「超跌反弹」子集，但今年它也失效了。</b>加「前 20 日累计跌幅 &gt; 10%」过滤后，全历史持有 10 日可达 +6.94%、胜率 62.7%（训练期 +7.55% → 测试期 +4.41%，衰减但仍为正）；但 <b>2026 年内该规则是 −0.59%、胜率 39%</b>。<br>
③ <b>退出指标里，「持有到期」反而常常最优。</b>在 R1 子集上，固定持有 10 日 +6.90%、胜率 62.5%，优于止盈 +8%（+4.43%）与移动止盈（+5.94%）。止盈/止损在这个信号上主要作用是<b>截断右尾</b>，牺牲了均值。</div>

<div class="note"><b>关于口径的重要说明（本次回测修正了前一轮的前视偏差）：</b><br>
前一轮我曾报告「叠加跳空过滤后持有 3 日 +5.16%、胜率 66%」。该结论<b>不成立</b>——那个「跳空」实际是<b>次日收盘价对信号日收盘价</b>的涨幅（要等收盘才知道），却按<b>次日开盘价</b>买入，属于典型的未来函数。<br>
本报告全部过滤条件只使用<b>信号日（D0）收盘时已知的信息</b>，买入统一在 <b>D1 开盘</b>，卖出统一在 <b>D1+H 收盘</b>（A 股 T+1，卖出日必须晚于买入日）。</div>

<h2>一、信号定义与数据口径</h2>
<div class="card"><ul>
<li><b>信号</b>：D0 当日换手率 ≥ D0-1 换手率 × 5。单日流通股本不变，成交量倍数与换手率倍数等价；已用东财流通市值/成交额交叉验证，2,609 个事件中 2,558 个（98%）两种口径同时满足。</li>
<li><b>交易</b>：D1 开盘买入，D1+H 收盘卖出（H = 1,2,3,5,8,10）。</li>
<li><b>数据</b>：本地 hikyuu 全市场日线。2026 年 5,576 只（211 个交易日）；全历史 2015-2026 共 30,396 个事件。已剔除北交所全部 6,548 个事件（无涨跌停、价格剧烈跳变、数据失真）与 52 个除权跳变异常样本。</li>
<li><b>数据校验</b>：本地与东财 11-17 及以前的成交量 100% 一致（5,347 只逐只核对）；<b>11-18 当日本地数据未完整更新（98.8% 股票成交量差异 &gt;5%），已从样本中剔除</b>。</li>
<li><b>基准</b>：全市场等权，同口径（任意日开盘买入 / 持有 H 日收盘卖出），2015-2026 共 768 万个观测。</li>
</ul></div>

<h2>二、介入时点 × 持有期（2026 年内，裸信号）</h2>
<div class="card" style="overflow-x:auto">
<table><tr><th>持有 \\ 介入</th>{mh}</tr>{mrows}</table>
<div class="sub" style="margin-top:8px">单元格上为平均收益、下为胜率。10 个持有期 × 8 个介入时点共 80 个组合，<b>均值区间仅 −2.20% ~ +0.11%</b>——最好的「信号后第 4 日买入、持有 1 日」也只有 +0.11%、胜率 46.9%，比基准（+0.20%/48.8%）还差。<b>结论：裸信号无解，不存在"哪天进、拿几天"的正收益组合。</b></div></div>

<h2>三、裸信号 vs 基准（跨口径）</h2>
<div class="card" style="overflow-x:auto">
<table><tr><th>持有</th><th>全历史事件组</th><th>2026 年内事件组</th><th>全市场基准</th></tr>{brows}</table>
<div class="sub" style="margin-top:8px">全历史上事件组略好于基准（+0.71% vs +0.31%），但胜率反而更低（46.9% vs 49.0%），且收益高度集中在 2015、2020 两轮；2026 年内则是明确的负期望。</div></div>

<h2>四、真正有效的过滤：超跌反弹</h2>
<div class="card" style="overflow-x:auto">
<table><tr><th rowspan="2">过滤规则（仅用 D0 已知信息）</th><th colspan="4">持有期收益 / 胜率</th></tr>
<tr><th>2026 年内</th><th>全历史</th><th>训练期 15-21</th><th>测试期 22-26</th></tr>
{rrows}</table>
<div class="sub" style="margin-top:8px">每格上为平均收益、下为胜率。<b>训练 → 测试的衰减是关键检验</b>：R1 从 +7.55% 降到 +4.41%，仍为正；R2 从 +13.12% 降到 +7.80%，也仍为正。而未加过滤的裸信号在测试期是负的。<b>但 2026 年内所有规则都是负的</b>——今年这类超跌反弹标的整体失效。</div></div>

<div class="two">
<div class="card"><h3>裸信号的跨年度表现</h3>
<table><tr><th>年份</th><th>n</th><th>持3日</th><th>胜率</th><th>持10日</th><th>胜率</th></tr>{yrows}</table>
<div class="sub" style="margin-top:8px">12 年中 6 年为负。2026 年至今 −0.92% / −2.17%，是历史上最差的一年之一。</div></div>
<div class="card"><h3>R1 规则（前20日跌&gt;10%）的跨年度表现</h3>
<table><tr><th>年份</th><th>n</th><th>持10日</th><th>胜率</th></tr>{r1rows}</table>
<div class="sub" style="margin-top:8px">同样有明显的年度分化：2015 +15.07%、2020 +12.22% 极好，2016 −3.12%、2018 −1.21% 为负。</div></div>
</div>

<h2>五、退出参考指标</h2>
<div class="card" style="overflow-x:auto">
<table><tr><th>样本</th><th>退出规则</th><th>平均收益</th><th>胜率</th><th>触发率</th></tr>{erows}</table>
<div class="sub" style="margin-top:8px">所有规则均以 D1 开盘买入为起点，在 10 日窗口内判定，未触发则持有到期。<br>
<b>关键发现：在有效子集（R1/R2）上，「固定持有 10 日」的均值与胜率均优于任何主动止盈/止损。</b>原因是该信号分布极度右偏——少数超跌反弹标的贡献了大部分收益，主动止盈恰好截断了这批赢家。止损 −5% 触发率高达 39%，但它锁定的正是亏损尾部。<br>
若必须主动管理，用「移动止盈（高点回撤 5%）」：R1 上 +5.94%/58.7%、R2 上 +9.72%/67.1%，介于两者之间，是风险收益较平衡的选择。</div></div>

<h2>六、可执行的结论</h2>
<div class="good"><b>1. 介入时点：信号次日（D1）开盘，是唯一合理的选择。</b><br>
在裸信号下各时点差异很小（−0.27% ~ +0.11%，持 1 日），越晚介入收益越差但幅度有限。没有"等几天更从容"的空间。</div>
<div class="card"><h3>推荐流程</h3>
<ul>
<li><b>D0 收盘后</b>：筛出当日换手率 ≥ 前一日 5 倍的股票，并叠加<b>「前 20 日累计跌幅 &gt; 10%」</b>（超跌反弹）这一过滤。全历史 5,329 个样本，持有 10 日 +6.94%、胜率 62.7%。</li>
<li><b>D1 开盘买入</b>：开盘价成交，避免一字板与涨停开盘（买不到）。</li>
<li><b>持有 10 个交易日</b>：历史最优持有期。收益随持有期单调改善（1 日 +3.54% → 10 日 +6.94%），说明这是趋势型而非情绪型信号。</li>
<li><b>退出</b>：默认持有到期。若要控制回撤，用「自最高价回撤 5% 卖出」，牺牲约 1pp 均值换更早落袋；不建议单独用 −5% 止损（触发率 39%，会砍掉反弹股的中间回撤）。</li>
<li><b>仓位</b>：2026 年内该规则为负（−0.59%），全历史超额也只有 +6.2pp（约 0.6%/年）。建议小仓位、分散，严格止损在 −10% 以上。</li>
</ul></div>

<div class="warn"><b>局限与诚实标注</b>
<ul>
<li><b>2026 年内该策略无效</b>：R1 规则年内 −0.59%、胜率 39%。历史上有效的超跌反弹逻辑，今年在 A 股整体下行 + 小盘退潮的环境下失效。</li>
<li><b>全历史超额有限</b>：+6.94% 相对基准 +0.70%，10 年累计超额约 6 个百分点；胜率 62.7% 虽高于基准 49%，但样本集中于少数年份（2015/2020 贡献了大部分收益）。</li>
<li><b>年度分化解法</b>：R1 在 12 年中 5 年为负（2016/2017/2018/2026）。规则并非稳定有效，需要配合市场环境判断。</li>
<li><b>未计交易成本</b>：佣金 + 印花税 + 冲击成本。10 日持有期的摩擦成本会侵蚀一部分超额，但 10 日持有比 1~3 日的摩擦友好。</li>
<li><b>数据口径</b>：使用不复权价，已剔除检测到除权跳变（&gt;35%）的 52 个样本；北交所 6,548 个事件因无涨跌停、价格剧烈跳变全部剔除，实际策略在北交所不可用。</li>
<li><b>样本偏差</b>：换手率 5 倍本身会筛出小市值、低流动性、高波动标的，这类标的的滑点成本高于回测假设。</li>
</ul></div>

<div class="foot">
数据源：本地 hikyuu 全市场日线（HDF5），并与东方财富日线做逐只成交量一致性交叉校验。<br>
本报告为量化统计结果，不构成投资建议。
</div>
</div></body></html>"""

mh = ''.join('<th class="num">后第%d日</th>' % o for o in OFFSETS)
html = html.replace('{mh}', mh).replace('{mrows}', mat_rows)
html = html.replace('{brows}', bench_rows).replace('{rrows}', rule_rows)
html = html.replace('{yrows}', year_rows).replace('{r1rows}', r1_rows)
html = html.replace('{erows}', exit_rows_html)
open(OUT, 'w', encoding='utf-8').write(html)
print('written', OUT, len(html))
