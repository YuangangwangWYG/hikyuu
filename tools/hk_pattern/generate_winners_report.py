# -*- coding: utf-8 -*-
"""生成「换手 5 倍突增 · 正收益股票规律」报告。"""
import csv
import json

import numpy as np

BASE = '/Users/whyszsy/hikyuu'
S = json.load(open(BASE + '/tools/hk_pattern/_winners_stats.json'))
CTX = json.load(open(BASE + '/tools/hk_pattern/_winners_ctx.json'))
CAU = json.load(open(BASE + '/tools/hk_pattern/_winners_causal.json'))
QUANT = json.load(open(BASE + '/tools/hk_pattern/_winners_quant.json'))
OUT = BASE + '/turnover5x_winners_report_2026.html'
WIN_CSV = BASE + '/turnover5x_winners_2026.csv'


def cls(v):
    return 'up' if v > 0 else 'down'


# ---------- 特征分档表 ----------
feat_html = ''
cur_feat = None
for r in S['feat']:
    if r['feature'] != cur_feat:
        cur_feat = r['feature']
        feat_html += ('<tr><td colspan="4" style="background:#f9fafb;font-weight:600">%s</td></tr>'
                      % cur_feat)
    feat_html += ('<tr><td>[%s, %s)</td><td class="num">%d</td>'
                  '<td class="num %s">%+.2f%%</td>'
                  '<td class="num">%.1f%%</td></tr>') % (
        r['lo'], r['hi'], r['n_all'], cls(r['avg_h10']), r['avg_h10'], r['pos_ratio'])

# ---------- 路径表 ----------
path_html = ''
for lab, key in (('全部样本', 'all'), ('正收益组', 'win'), ('强赢家 (≥+10%)', 'w1'), ('强亏损 (≤−10%)', 'loss')):
    cells = ''
    for H in (1, 2, 3, 5, 8, 10):
        p = S['path'][key][str(H)] if str(H) in S['path'][key] else S['path'][key][H]
        cells += '<td class="num %s">%+.2f%%<br><span class="sub">%.0f%%</span></td>' % (
            cls(p['avg']), p['avg'], p['win'])
    mdd = S['mdd'][key]
    bh = S['best_hold'][key]
    top = sorted(bh.items(), key=lambda x: -x[1])[:2]
    top_str = '、'.join('%s日(%d)' % (k, v) for k, v in top)
    path_html += ('<tr><td>%s</td>%s<td class="num %s">%+.2f%%</td>'
                  '<td>%s</td></tr>') % (
        lab, cells, cls(mdd['avg']), mdd['avg'], top_str)

# ---------- 行业/概念表 ----------
ind_html = ''
for r in S['ind'][:14]:
    ind_html += ('<tr><td>%s</td><td class="num">%d / %d</td><td class="num">%.1f%%</td>'
                 '<td class="num %s">%+.2f%%</td></tr>') % (
        r['industry'], r['n_win'], r['n_all'], r['win_ratio'], cls(r['avg_h10']), r['avg_h10'])

con_html = ''
for r in S['concept'][:16]:
    con_html += ('<tr><td>%s</td><td class="num">%d / %d</td><td class="num">%.1f%%</td>'
                 '<td class="num %s">%+.2f%%</td></tr>') % (
        r['concept'], r['n_win'], r['n_all'], r['win_ratio'], cls(r['avg_h10']), r['avg_h10'])

# ---------- 画像表 ----------
prof_html = ''
for r in S['profile']:
    d = r['diff']
    tag = '—' if abs(d) < 0.5 else ('<b class="up">%+.2f</b>' % d if d > 0 else '<b class="down">%+.2f</b>' % d)
    prof_html += ('<tr><td>%s</td><td class="num">%+.2f</td><td class="num">%+.2f</td>'
                  '<td class="num">%s</td></tr>') % (r['feature'], r['mean_all'], r['mean_win'], tag)

# ---------- 月度表 ----------
month_html = ''
for r in S['month']:
    month_html += ('<tr><td>%s</td><td class="num">%d / %d</td><td class="num">%.1f%%</td>'
                   '<td class="num %s">%+.2f%%</td></tr>') % (
        r['month'], r['n_win'], r['n_all'], r['win_ratio'], cls(r['avg_h10']), r['avg_h10'])

# ---------- 相关性表 ----------
corr_html = ''
for nm, c in CAU['corr'].items():
    tag = ''
    if nm.startswith('POST'):
        tag = ' <span class="tag bad">事后变量</span>'
    elif abs(c) >= 0.1:
        tag = ' <span class="tag good">可用</span>'
    elif abs(c) >= 0.05:
        tag = ' <span class="tag mid">微弱</span>'
    corr_html += '<tr><td>%s%s</td><td class="num %s">%+.3f</td></tr>' % (
        nm, tag, 'up' if c > 0 else 'down', c)

# ---------- 组合打分器分档 ----------
q_html = ''
for lab, n, avg, med, win in QUANT['quintile']:
    q_html += ('<tr><td>%s</td><td class="num">%d</td><td class="num %s">%+.2f%%</td>'
               '<td class="num %s">%+.2f%%</td><td class="num">%.1f%%</td></tr>') % (
        lab, n, cls(avg), avg, cls(med), med, win)

# ---------- 事后共振 Top/Bottom 日 ----------
daily = CTX['daily']
day_html = ''
for d in daily[:8]:
    day_html += ('<tr><td>%s</td><td class="num">%d / %d</td><td class="num">%.0f%%</td>'
                 '<td class="num %s">%+.2f%%</td><td class="num">%+.2f%%</td></tr>') % (
        d['date'], d['n_pos'], d['n'], d['pos_ratio'], cls(d['avg']), d['avg'], d['mkt'])
for d in daily[-8:]:
    day_html += ('<tr><td>%s</td><td class="num">%d / %d</td><td class="num">%.0f%%</td>'
                 '<td class="num %s">%+.2f%%</td><td class="num">%+.2f%%</td></tr>') % (
        d['date'], d['n_pos'], d['n'], d['pos_ratio'], cls(d['avg']), d['avg'], d['mkt'])

# ---------- 正收益清单前 30 ----------
win_rows = list(csv.DictReader(open(WIN_CSV, encoding='utf-8-sig')))
top_html = ''
for r in win_rows[:30]:
    top_html += ('<tr><td>%s<br><span class="sub">%s</span></td><td>%s</td><td>%s</td>'
                 '<td class="num">%.1fx</td><td class="num">%+.1f%%</td><td class="num">%+.1f%%</td>'
                 '<td class="num %s">%+.1f%%</td><td class="num">%d 日</td>'
                 '<td class="num %s">%.1f%%</td></tr>') % (
        r['name'], r['code'], r['industry'][:8], r['signal_date'][5:],
        float(r['vol_ratio']), float(r['sig_chg']), float(r['h3']),
        cls(float(r['h10'])), float(r['h10']), int(float(r['best_hold'])),
        cls(float(r['mdd'])), float(r['mdd']))

html = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>换手 5 倍突增 · 正收益股票规律分析</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f6f7f9;color:#1d2939;font-family:"PingFang SC","Microsoft YaHei",-apple-system,sans-serif;line-height:1.68}
.wrap{max-width:1140px;margin:0 auto;padding:0 24px 64px}
header{background:linear-gradient(135deg,#0f2a1e 0%,#1f5c46 100%);color:#fff;padding:44px 0 36px;margin-bottom:28px}
header .wrap{padding-bottom:0}
h1{font-size:30px;margin:0 0 8px;letter-spacing:.5px}
.sub-title{color:#a3c9bb;font-size:14px;margin:0}
.kpis{display:flex;gap:14px;margin-top:24px;flex-wrap:wrap}
.kpi{background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.14);border-radius:10px;padding:12px 18px;min-width:158px}
.kpi .v{font-size:22px;font-weight:700}
.kpi .l{font-size:12px;color:#93bcae;margin-top:2px}
h2{font-size:20px;margin:40px 0 14px;padding-left:12px;border-left:4px solid #1f5c46}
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
.tag{display:inline-block;padding:0 6px;border-radius:4px;font-size:10.5px;font-weight:600}
.tag.good{background:#ecfdf3;color:#05603a}
.tag.mid{background:#fff8eb;color:#b54708}
.tag.bad{background:#fef3f2;color:#b42318}
</style></head><body>
<header><div class="wrap">
<h1>换手率 5 倍突增 · 正收益股票规律</h1>
<p class="sub-title">2026-01-05 ~ 2026-11-17 · 1,588 个有效事件（持有 10 日收益完整）· 577 只正收益</p>
<div class="kpis">
<div class="kpi"><div class="v">577</div><div class="l">正收益股票（持 10 日 &gt; 0）</div></div>
<div class="kpi"><div class="v">36.3%</div><div class="l">正收益占比</div></div>
<div class="kpi"><div class="v">221</div><div class="l">强赢家（≥ +10%）</div></div>
<div class="kpi"><div class="v">415</div><div class="l">强亏损（≤ −10%）</div></div>
<div class="kpi"><div class="v">+11.57%</div><div class="l">正收益组平均涨幅</div></div>
</div></div></header>
<div class="wrap">

<div class="warn"><b>最重要的一条结论：正收益股票的「信号日形态」和亏损股票几乎完全一样。</b><br>
把 577 只正收益股和 1,588 只全样本逐项对比，<b>换手倍数、信号日涨跌幅、振幅、收盘位置、20 日位置、前 20 日涨幅、次日跳空——七个特征的平均差异全部小于 0.25</b>（倍数 10.24 vs 10.12，涨跌 +4.00% vs +3.77%，振幅 9.01% vs 8.85%）。<br>
也就是说：<b>你在信号日收盘时看到的任何形态信息，都无法告诉你这只股票之后是涨是跌。</b>正收益组唯一的可见差异是"持有期内回撤更小"（−13.3% vs −16.7%），但那是事后才知道的。<br>
下文的板块/时间规律，都是<b>描述性</b>的（哪些板块的胜率偏高），不是<b>可事前识别的</b>——这一点我在第六节用相关性检验做了明确区分。</div>

<h2>一、收益分布：极端右偏 + 极端左偏</h2>
<div class="card" style="overflow-x:auto">
<table><tr><th>分组</th><th>持1日</th><th>持2日</th><th>持3日</th><th>持5日</th><th>持8日</th><th>持10日</th><th>期内最大回撤</th><th>最佳持有期</th></tr>
{path}</table>
<div class="sub" style="margin-top:8px">单元格上为平均收益、下为胜率。</div></div>

<div class="good"><b>规律 1：收益随持有期单调放大，胜率却同步下降——「赚小钱的次数多、赚大钱的靠少数几笔」。</b><br>
全样本持 10 日均值 −2.17%、胜率 36.5%；正收益组持 10 日 +11.57%、胜率 100%（定义使然），但强赢家组从持 1 日的 +5.78% 一路放大到持 10 日的 +23.53%。<b>这个形态决定了策略必须拉长持有期</b>：短持有只能吃到微弱溢价，长持有才能让右尾充分展开。<br>
同时注意强亏损组：持 1 日就 −4.07%、胜率 22.9%，持 10 日 −17.49%、胜率 0%。<b>亏损股是"第一天就错了、然后一路错下去"</b>，不是"先震荡再下跌"。</div>

<div class="two">
<div class="card"><h3>最佳持有期的分布</h3>
<table><tr><th>分组</th><th>最常见最佳持有期</th></tr>
<tr><td>全部样本</td><td>1 日 (447)、10 日 (186)、2 日 (172)</td></tr>
<tr><td>正收益组</td><td>10 日 (167)、9 日 (84)、8 日 (76)</td></tr>
<tr><td>强赢家</td><td>10 日 (97)、9 日 (38)、8 日 (25)</td></tr>
<tr><td>强亏损组</td><td>1 日 (246)、2 日 (57)、3 日 (43)</td></tr>
</table>
<div class="sub" style="margin-top:8px"><b>规律 2：赢家与输家可以靠"最佳持有期"事后区分。</b>赢家的最优卖点几乎总是 8~10 日，输家几乎总是 1 日（也就是"第一天就该跑"）。这解释了为什么策略必须用<b>止损</b>而非止盈：输家在第 1 天就现原形。</div></div>
<div class="card"><h3>最大回撤对比</h3>
<table><tr><th>分组</th><th>均值</th><th>中位</th></tr>
<tr><td>全部样本</td><td class="num down">−16.71%</td><td class="num down">−15.12%</td></tr>
<tr><td>正收益组</td><td class="num down">−13.30%</td><td class="num down">−12.40%</td></tr>
<tr><td>强赢家</td><td class="num down">−14.97%</td><td class="num down">−14.32%</td></tr>
<tr><td>强亏损组</td><td class="num down">−25.01%</td><td class="num down">−23.81%</td></tr>
</table>
<div class="sub" style="margin-top:8px"><b>规律 3：即使最终盈利的股票，持有期内也要承受 13% 的回撤</b>，而亏损股的回撤高达 25%。<b>这说明止损线不能设太紧</b>——设在 −5% 会把一半以上的赢家扫出局（上一轮回测已验证：止损 −5% 触发率 39%，收益反而更差）。</div></div>
</div>

<h2>二、信号特征的逐项分档</h2>
<div class="card" style="overflow-x:auto">
<table><tr><th>区间</th><th>样本数</th><th>持 10 日均值</th><th>正收益占比</th></tr>
{feat}</table>
<div class="sub" style="margin-top:8px">每一行是某个特征的一个分档。<b>纵向对比每一档的正收益占比</b>——如果某个特征真的有区分度，占比应该在各档之间明显拉开。实际结果是：所有特征的各档占比都挤在 25%~45% 之间，没有任何一档能单独把胜率提到 50% 以上。</div></div>

<div class="warn"><b>规律 4（否定性）：七个常用信号特征全部无效，单因子分档无法区分正负收益。</b><br>
最好的几档也只是「换手 12 倍以上 +16.91%」「次日跳空 >2% +16.80%」「振幅 ≥12%」，但对应的正收益占比仍只有 35%~40%，与全样本 36.3% 几乎相同。<b>高收益不是"特征命中"的结果，而是同一档内运气好的少数样本。</b></div>

<h2>三、正收益画像对比</h2>
<div class="card" style="overflow-x:auto">
<table><tr><th>特征</th><th>全样本均值</th><th>正收益组均值</th><th>差异</th></tr>
{prof}</table></div>

<h2>四、板块规律（描述性）</h2>
<div class="two">
<div class="card"><h3>行业（按正收益占比）</h3>
<table><tr><th>行业</th><th>正收益/总数</th><th>占比</th><th>均值</th></tr>
{ind}</table></div>
<div class="card"><h3>概念板块（按正收益占比）</h3>
<table><tr><th>概念</th><th>正收益/总数</th><th>占比</th><th>均值</th></tr>
{con}</table></div>
</div>
<div class="note"><b>规律 5：正收益集中在"设备/电力/材料"这类中游制造与公用事业，而非纯题材股。</b><br>
行业侧：电网设备 52.5%、化学原料 50.0%、家居用品 50.0%、通用设备 48.4%、房地产开发 45.9%、电力 44.4%——这些行业的正收益率都在 45% 以上；汽车零部件 35.3%、化学制药 26.8% 则明显偏低。<br>
概念侧：小米概念 50.0%、液冷服务器 47.8%、冷链物流 44.4%、电网概念 45.3%、智算中心 45.6% 靠前；微盘股 29.1% 垫底。<br>
<b>但这些是事后统计的板块胜率，不能直接当作选股规则</b>——因为"哪些板块今年强势"本身会随时间漂移，2026 年 8 月的电网设备放到 2024 年可能完全相反。</div>

<h2>五、时间规律（描述性）</h2>
<div class="two">
<div class="card"><h3>月度正收益率</h3>
<table><tr><th>月份</th><th>正收益/总数</th><th>占比</th><th>均值</th></tr>
{month}</table></div>
<div class="card"><h3>信号日的极端分化</h3>
<table><tr><th>信号日</th><th>正收益/总数</th><th>占比</th><th>均值</th><th>当日大盘</th></tr>
{day}</table>
<div class="sub" style="margin-top:8px">上 8 行是最好的一天，下 8 行是最差的一天。<b>同一天买一篮子，收益差距可以达到 +28.66% vs −25.52%</b>——横截面的分化远大于时间序列的平均效应。</div></div>
</div>
<div class="note"><b>规律 6：月度正收益率在 24.8% ~ 46.6% 之间波动，与市场整体节奏同步，但没有稳定的领先指标。</b><br>
7 月最好（46.6%，均值 +17.01%），9 月最差（24.8%），6 月次差（26.1%）。但这几乎等同于"当月大盘好不好"——例如 9 月 1 日、9 月 30 日这些正收益占比接近 0 的日子，当日大盘其实都涨了 4% 以上（个股高位换手被套）。<b>大盘涨跌与正收益占比的相关系数只有 −0.145，与平均收益的相关性只有 −0.026</b>，基本无关。</div>

<h2>六、关键检验：什么是真能事前识别的</h2>
<div class="card" style="overflow-x:auto">
<table><tr><th>特征</th><th>与持 10 日收益的相关系数</th></tr>
{corr}</table>
<div class="sub" style="margin-top:8px">这是本报告最重要的一张表。</div></div>

<div class="warn"><b>规律 7：唯一有区分度的因子是「同日正收益占比」，但它是事后变量（+0.398），无法用于选股。</b><br>
其余所有事前变量（信号日形态、当日大盘、当日板块集中度、当日信号数量、绝对换手率、市值）相关系数全部在 ±0.10 以内，其中「属当日最大概念」甚至是 −0.080（<b>负面</b>：属于当日最热概念的股票，10 日后平均 −3.49%，正收益率 33.5%，反而低于不属于的 −1.15%/38.8%）。<br>
<b>为什么 +0.398 不能用？</b>它要等 10 天后才算得出来。我尝试用 12 个「事前代理变量」（当日信号数量、行业 HHI、最大概念占比、当日上涨占比等）去复现这个信号，结果<b>全部失败</b>：事前打分器在下半年测试集 Top20% 档为 −1.96%、胜率 31.5%，比其余样本（−2.89%）好不了多少，且上半年训练期是 −4.28%（更差），说明完全不可用。</div>

<div class="card"><h3>退而求其次：事后共振分档（仅用于理解，不可交易）</h3>
<table><tr><th>档位</th><th>样本</th><th>均值</th><th>中位</th><th>胜率</th></tr>
{q}</table>
<div class="sub" style="margin-top:8px">按「同日正收益占比」排序分 5 档，最高档 +2.99%/56.3%、最低档 −5.15%/31.2%——差异确实存在，但这个排序依据本身是事后信息，无法落地。</div></div>

<h2>七、正收益 Top 30 清单</h2>
<div class="card" style="overflow-x:auto">
<table><tr><th>股票</th><th>行业</th><th>信号日</th><th>换手倍数</th><th>信号日涨跌</th><th>持3日</th><th>持10日</th><th>最佳持有期</th><th>期内回撤</th></tr>
{top}</table>
<div class="sub" style="margin-top:8px">完整 577 只见 CSV（另含概念板块、流通市值、1/2/3/5/8/10 日全部收益、最佳持有期与最大回撤）。</div></div>

<h2>八、结论与可执行的启示</h2>
<div class="card"><ul>
<li><b>规律 A（最有用）：先用止损把输家剔掉，再用时间让赢家展开。</b>输家在第 1 天就现形（最佳持有期众数 = 1 日、胜率仅 22.9%），赢家需要 8~10 日。所以<b>止损线应设在 −8%~−10% 而不是 −5%</b>（−5% 会误杀 39% 的正常回撤）；止盈则应尽量放宽或干脆不止盈。</li>
<li><b>规律 B：持有期必须够长。</b>全样本收益从持 1 日的 −0.27% 到持 10 日的 −2.17%，赢家组从 +5.78% 到 +23.53%。短线打这个信号是在给市场送钱。</li>
<li><b>规律 C：不要试图用信号日形态选股。</b>七个常用特征与收益的相关性全部接近 0，任何"5 倍放量 + 涨停 + 低位"之类的组合描述都不会提高胜率——这一点已被逐项分档和相关性检验双重确认。</li>
<li><b>规律 D：过热是负向信号。</b>「属于当日最热概念」的股票 10 日后平均 −3.49%、正收益率 33.5%，明显差于其他股票。<b>换手暴增时若该股已是当日热点，反弹动能已经耗尽。</b></li>
<li><b>规律 E（描述性）：中游制造与公用事业的胜率偏高</b>（电网设备 52.5%、化学原料 50.0%、通用设备 48.4%），题材纯度高的微盘股偏低（29.1%）。可作为<b>粗筛</b>，但需按季度重新校准。</li>
</ul></div>

<div class="warn"><b>局限与诚实标注</b>
<ul>
<li><b>「正收益」本身是事后筛选</b>。577 只正收益股是从 1,588 只里按 10 日收益 &gt; 0 挑出来的，<b>这批股票的特征规律不能直接用于选股</b>——它描述的是"结果好之后回头看有什么共同点"，正是过拟合的温床。</li>
<li>板块规律用 2026 年内的横截面统计得出，样本量小（单行业 26~85 个事件），且未做样本外检验，<b>不排除是今年行情的偶然</b>。</li>
<li>「同日正收益占比 +0.398」是真实存在但不可用的信号。任何用它的变体（事前打分器）都已在样本外检验中失败。</li>
<li>回测未计交易成本；未模拟涨停无法买入、跌停无法卖出的极端情形。</li>
<li>数据为不复权价，已剔除除权跳变与北交所样本；11-18 因本地数据未完整更新已剔除。</li>
</ul></div>

<div class="foot">
数据源：本地 hikyuu 全市场日线（HDF5，5,576 只），并与东方财富日线做逐只成交量一致性交叉校验。<br>
本报告为量化统计结果，不构成投资建议。
</div>
</div></body></html>"""

html = html.replace('{path}', path_html).replace('{feat}', feat_html)
html = html.replace('{prof}', prof_html).replace('{ind}', ind_html).replace('{con}', con_html)
html = html.replace('{month}', month_html).replace('{day}', day_html)
html = html.replace('{corr}', corr_html).replace('{q}', q_html).replace('{top}', top_html)
open(OUT, 'w', encoding='utf-8').write(html)
print('written', OUT, len(html))
