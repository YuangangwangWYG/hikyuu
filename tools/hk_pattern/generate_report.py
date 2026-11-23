# -*- coding: utf-8 -*-
"""生成常铝股份式形态匹配报告（自包含 HTML）。"""
import json
import numpy as np

CACHE = '/tmp/em_klines.json'
META = '/tmp/em_stock_meta.json'
MATCH = '/Users/whyszsy/hikyuu/tools/hk_pattern/_match_full.json'
BT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_backtest_full.json'
OUT = '/Users/whyszsy/hikyuu/changlv_pattern_20261118.html'

TPL_CODE = '002160'
TPL_DATES = ['2026-11-03', '2026-11-04', '2026-11-05', '2026-11-06', '2026-11-09']

klines = json.load(open(CACHE))
meta = json.load(open(META))
rows = json.load(open(MATCH))
bt = json.load(open(BT))

best = {}
for r in rows:
    if r['code'] not in best or r['score'] < best[r['code']]['score']:
        best[r['code']] = r
rows = list(best.values())
TPL_CONCEPTS = set('生物疫苗,长江三角,特斯拉概念,医疗器械概念,央国企改革,新能源车,刀片电池,储能概念,'
                   '汽车热管理,电池技术,金属回收'.split(','))
for r in rows:
    r['status'] = '进行中' if r['win_end'] >= '2026-11-16' else '已完成'
    r['float_mv_yi'] = round(r['float_mv'] / 1e8, 1) if r['float_mv'] else 0
    cs = set(x for x in (r['concepts'] or '').split(',') if x)
    r['theme'] = len(cs & TPL_CONCEPTS)


def path(code, start, end):
    bars = klines[code]
    seg = [b for b in bars if start <= b['date'] <= end]
    if len(seg) != 5:
        return None
    base = seg[0]['close']
    return [b['close'] / base * 100 for b in seg]


tpl_bars = {b['date']: b for b in klines[TPL_CODE]}
tpl = [tpl_bars[d] for d in TPL_DATES]
tpl_path = [b['close'] / tpl[0]['close'] * 100 for b in tpl]

A = sorted([r for r in rows if r['level'] == 'A'], key=lambda r: r['score'])
ONGOING = sorted([r for r in rows if r['status'] == '进行中'], key=lambda r: r['score'])
DONE = [r for r in rows if r['status'] == '已完成']

# ---------------- 统计 ----------------
ev = bt
stats = {}
for k in (1, 2, 3, 5, 10):
    v = np.array([e['f%d' % k] for e in ev if e['f%d' % k] is not None])
    stats[k] = dict(n=len(v), avg=v.mean() * 100, med=np.median(v) * 100,
                    win=(v > 0).mean() * 100)

base_stats = {}
for ed in ['2026-11-10', '2026-11-11', '2026-11-12', '2026-11-13', '2026-11-16']:
    arr = []
    for code, bars in klines.items():
        dd = {b['date']: i for i, b in enumerate(bars)}
        if ed not in dd:
            continue
        i = dd[ed]
        if i + 1 < len(bars):
            arr.append(bars[i + 1]['close'] / bars[i]['close'] - 1)
    if arr:
        a = np.array(arr)
        base_stats[ed] = dict(avg=a.mean() * 100, win=(a > 0).mean() * 100, n=len(a))

tiers = []
for lo_, hi_, label in [(2.0, 3.0, '2.0 ~ 3.0x'), (3.0, 5.0, '3.0 ~ 5.0x'),
                        (5.0, 99, '≥ 5.0x')]:
    v = np.array([e['f5'] for e in ev if e['f5'] is not None and lo_ <= e['mvr'] < hi_])
    if len(v):
        tiers.append(dict(label=label, n=len(v), avg=v.mean() * 100, win=(v > 0).mean() * 100))

tail = {}
for k in (3, 5, 10):
    v = np.array([e['f%d' % k] for e in ev if e['f%d' % k] is not None])
    tail[k] = dict(gt10=(v > 0.10).mean() * 100, gt15=(v > 0.15).mean() * 100)


# ---------------- SVG ----------------
def candle_svg():
    w, h = 920, 360
    pad_l, pad_r, pad_t, pad_b = 50, 20, 30, 46
    n = len(tpl)
    lo = min(b['low'] for b in tpl) * 0.995
    hi = max(b['high'] for b in tpl) * 1.005
    plot_w = w - pad_l - pad_r
    plot_h = 230
    step = plot_w / n

    def y(v):
        return pad_t + (hi - v) / (hi - lo) * plot_h

    vmax = max(b['volume'] for b in tpl)
    vol_top = pad_t + plot_h + 28
    vol_h = 62

    s = [
        '<svg viewBox="0 0 %d %d" xmlns="http://www.w3.org/2000/svg" font-family="PingFang SC,Microsoft YaHei,sans-serif">' % (w, h)]
    # 网格
    for gv in np.linspace(lo, hi, 5):
        yy = y(gv)
        s.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#eef1f5"/>' % (pad_l, yy, w - pad_r, yy))
        s.append('<text x="%d" y="%.1f" font-size="10" fill="#98a2b3" text-anchor="end">%.2f</text>' %
                 (pad_l - 8, yy + 3, gv))
    x0 = pad_l + step / 2
    for i, b in enumerate(tpl):
        cx = x0 + i * step
        col = '#e5484d' if b['close'] >= b['open'] else '#2f9e6e'
        up = b['close'] >= b['open']
        body_top = y(max(b['open'], b['close']))
        body_bot = y(min(b['open'], b['close']))
        body_h = max(2, body_bot - body_top)
        s.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="1.4"/>'
                 % (cx, y(b['high']), cx, y(b['low']), col))
        s.append('<rect x="%.1f" y="%.1f" width="26" height="%.1f" fill="%s" rx="1"/>'
                 % (cx - 13, body_top, body_h, col if up else col))
        # 成交量
        vh = b['volume'] / vmax * vol_h
        s.append('<rect x="%.1f" y="%.1f" width="26" height="%.1f" fill="%s" opacity="0.55" rx="1"/>'
                 % (cx - 13, vol_top + vol_h - vh, vh, col))
        s.append('<text x="%.1f" y="%d" font-size="10.5" fill="#667085" text-anchor="middle">%s</text>'
                 % (cx, vol_top + vol_h + 18, b['date'][5:]))
        s.append('<text x="%.1f" y="%d" font-size="10" fill="%s" text-anchor="middle">%+.2f%%</text>'
                 % (cx, y(b['high']) - 8, col, b['chg_pct']))
    # 标注关键日
    cx4 = x0 + 3 * step
    s.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#f59e0b" stroke-dasharray="3,3"/>'
             % (cx4 + 14, y(tpl[3]['high']) - 4, cx4 + 40, y(tpl[3]['high']) - 4))
    s.append('<text x="%.1f" y="%.1f" font-size="10.5" fill="#b54708" text-anchor="start" font-weight="600">放量长上影</text>'
             % (cx4 + 44, y(tpl[3]['high']) - 0.5))
    s.append('<text x="%d" y="%d" font-size="10" fill="#98a2b3">成交量</text>' % (pad_l - 8, vol_top + 10))
    s.append('</svg>')
    return ''.join(s)


def overlay_svg():
    w, h = 920, 380
    pad_l, pad_r, pad_t, pad_b = 52, 150, 24, 30
    series = [('常铝股份', tpl_path, '#e5484d', 3.4, '5,0')]
    palette = ['#f79009', '#7a5af8', '#0ea5e9', '#14b8a6', '#ec4899', '#64748b', '#84cc16', '#a855f7']
    for i, r in enumerate(A[:4]):
        p = path(r['code'], r['win_start'], r['win_end'])
        if p:
            series.append(('%s %s' % (r['name'], r['code']), p, palette[i], 1.6, ''))
    for i, r in enumerate(ONGOING[:8]):
        p = path(r['code'], r['win_start'], r['win_end'])
        if p:
            series.append(('%s %s' % (r['name'], r['code']), p, '#b6c2d2', 1.0, ''))
    allv = [v for _, p, _, _, _ in series for v in p]
    lo, hi = min(allv) - 2, max(allv) + 2
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    def x(i):
        return pad_l + i / 4 * plot_w

    def y(v):
        return pad_t + (hi - v) / (hi - lo) * plot_h

    s = [
        '<svg viewBox="0 0 %d %d" xmlns="http://www.w3.org/2000/svg" font-family="PingFang SC,Microsoft YaHei,sans-serif">' % (w, h)]
    for gv in range(90, 115, 5):
        if lo <= gv <= hi:
            s.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#eef1f5"/>' % (pad_l, y(gv), w - pad_r, y(gv)))
            s.append('<text x="%d" y="%.1f" font-size="10" fill="#98a2b3" text-anchor="end">%d</text>' %
                     (pad_l - 8, y(gv) + 3, gv))
    s.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#d0d5dd" stroke-dasharray="3,3"/>'
             % (pad_l, y(100), w - pad_r, y(100)))
    for i, dt in enumerate(TPL_DATES):
        s.append('<text x="%.1f" y="%d" font-size="10.5" fill="#667085" text-anchor="middle">%s</text>'
                 % (x(i), h - 8, dt[5:]))
    for name, p, col, wd, dash in series:
        pts = ' '.join('%.1f,%.1f' % (x(i), y(v)) for i, v in enumerate(p))
        s.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="%.1f"%s/>'
                 % (pts, col, wd, ' stroke-dasharray="%s"' % dash if dash else ''))
    # 图例
    lx = w - pad_r + 14
    for i, (name, p, col, wd, dash) in enumerate(series):
        ly = pad_t + 14 + i * 20
        s.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s" stroke-width="%.1f"/>'
                 % (lx, ly, lx + 16, ly, col, max(1.4, wd - 1)))
        s.append('<text x="%d" y="%d" font-size="10.5" fill="#475467">%s</text>' % (lx + 22, ly + 3.5, name))
    s.append('</svg>')
    return ''.join(s)


# ---------------- 表格 ----------------
def row_html(r, show_fwd=False):
    lvl = '<span class="badge %s">%s</span>' % ('a' if r['level'] == 'A' else 'b', r['level'])
    path_s = ' → '.join('%+.1f' % x for x in [r['r1'], r['r2'], r['r3'], r['r4'], r['r5']])
    fwd = ''
    if show_fwd:
        fwd = ' / '.join('—' if r['fwd%d' % k] is None else ('<b class="%s">%+.1f%%</b>'
                                                             % ('up' if r['fwd%d' % k] > 0 else 'down', r['fwd%d' % k]))
                         for k in (1, 2, 3, 5))
    concept = r['concepts'] or ''
    theme = ('<span class="theme">题材×%d</span>' % r['theme']) if r.get('theme') else ''
    return ('<tr><td>%s</td><td><b>%s</b><br><span class="sub">%s</span></td><td>%s</td>'
            '<td>%s<br><span class="sub">%s ~ %s</span></td><td class="num">%+.1f%%</td>'
            '<td class="num">%d/5</td><td class="num">%.1f%%</td><td class="num">%.1fx</td>'
            '<td class="num">%.1f%%</td><td class="num">%.2f</td><td class="num">%.2f</td>'
            '<td class="num">%s</td><td class="num">%.1f亿</td>%s</tr>') % (
        lvl, r['name'], r['code'], r['industry'],
        path_s, r['win_start'][5:], r['win_end'][5:], r['cum'], r['up_days'],
        r['max_amp'], r['max_vr'], r['upper_shadow'], r['d5_shrink'], r['pos20'],
        r['close'], r['float_mv_yi'], ('<td>%s</td>' % fwd) if show_fwd else '')


head_base = ('<tr><th>级别</th><th>股票</th><th>行业</th><th>5日涨跌序列</th><th>累计</th>'
             '<th>阳线</th><th>最大振幅</th><th>量能峰值</th><th>上影</th><th>缩量比</th>'
             '<th>起点位置</th><th>收盘</th><th>流通市值</th>')
ongoing_rows = ''.join(row_html(r) for r in ONGOING[:20])
done_rows = ''.join(row_html(r, show_fwd=True) for r in A)

tier_rows = ''.join('<tr><td>%s</td><td class="num">%d</td><td class="num">%+.2f%%</td>'
                    '<td class="num">%.1f%%</td></tr>' % (t['label'], t['n'], t['avg'], t['win'])
                    for t in tiers)

base_rows = ''.join(
    '<tr><td>%s</td><td class="num">%+.2f%%</td><td class="num">%.0f%%</td></tr>'
    % (k, v['avg'], v['win']) for k, v in sorted(base_stats.items()))

# ---------------- 突破确认扫描 ----------------
conf_rows = []
for r in ONGOING:
    bars = klines[r['code']]
    dd = {b['date']: i for i, b in enumerate(bars)}
    i5 = dd[r['win_end']]
    d4h = bars[i5 - 1]['high']
    d5v = bars[i5]['volume']
    later = bars[i5 + 1:]
    status = '待确认'
    cd = cc = cv = chg = None
    for b in later:
        if b['high'] > d4h and b['volume'] > d5v * 1.2:
            status = '已确认'
            cd = b['date']
            cc = b['close']
            cv = b['volume'] / d5v
            chg = b['chg_pct']
            break
    if status != '已确认' and later:
        status = '未确认'
    last = bars[-1]
    since = (last['close'] / cc - 1) * 100 if status == '已确认' else None
    conf_rows.append(dict(r=r, status=status, d4h=d4h, cd=cd or '', cc=cc,
                          cv=cv, chg=chg, since=since, last=last['close'],
                          last_date=last['date']))

conf_rows.sort(key=lambda x: ({'已确认': 0, '待确认': 1, '未确认': 2}[x['status']],
                              -x['r']['theme'], x['r']['score']))


def conf_row(x):
    r = x['r']
    tag = {'已确认': '<span class="tag ok">已确认</span>',
           '待确认': '<span class="tag wait">待确认</span>',
           '未确认': '<span class="tag no">未确认</span>'}[x['status']]
    detail = ''
    if x['status'] == '已确认':
        detail = '%s · %+.1f%% · 量%.2fx' % (x['cd'][5:], x['chg'], x['cv'])
        if x['cd'] == x['last_date']:
            tail = '<span class="sub">当日确认</span>'
        else:
            tail = '<b class="%s">%+.1f%%</b>' % ('up' if x['since'] > 0 else 'down', x['since'])
    elif x['status'] == '未确认':
        detail = '突破未放量/未突破'
        tail = '—'
    else:
        detail = '等待 11-19 确认'
        tail = '—'
    return ('<tr><td>%s</td><td><b>%s</b><br><span class="sub">%s</span></td><td>%s</td>'
            '<td class="num">%d</td><td class="num">%+.1f%%</td><td class="num">%.1fx</td>'
            '<td class="num">%.2f</td><td>%s</td><td class="num">%s</td></tr>') % (
        tag, r['name'], r['code'], r['industry'], r['theme'], r['cum'], r['max_vr'],
        r['close'], detail, tail)


conf_html = ''.join(conf_row(x) for x in conf_rows if x['status'] != '未确认')
n_ok = sum(1 for x in conf_rows if x['status'] == '已确认')
n_wait = sum(1 for x in conf_rows if x['status'] == '待确认')
n_no = sum(1 for x in conf_rows if x['status'] == '未确认')

html = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>常铝股份式走势匹配清单 · 2026-11-18</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f6f7f9;color:#1d2939;font-family:"PingFang SC","Microsoft YaHei",-apple-system,sans-serif;line-height:1.65}
.wrap{max-width:1080px;margin:0 auto;padding:0 24px 64px}
header{background:linear-gradient(135deg,#101828 0%,#1d3a5f 100%);color:#fff;padding:44px 0 36px;margin-bottom:28px}
header .wrap{padding-bottom:0}
h1{font-size:30px;margin:0 0 8px;letter-spacing:.5px}
.sub-title{color:#b9c6d8;font-size:14px;margin:0}
.kpis{display:flex;gap:14px;margin-top:24px;flex-wrap:wrap}
.kpi{background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.14);border-radius:10px;padding:12px 18px;min-width:150px}
.kpi .v{font-size:22px;font-weight:700}
.kpi .l{font-size:12px;color:#a9b8ca;margin-top:2px}
h2{font-size:20px;margin:40px 0 14px;padding-left:12px;border-left:4px solid #1d3a5f}
h3{font-size:15px;margin:24px 0 10px}
.card{background:#fff;border:1px solid #e6e9ee;border-radius:12px;padding:20px 22px;margin-bottom:18px;box-shadow:0 1px 2px rgba(16,24,40,.04)}
.note{background:#fff8eb;border:1px solid #f7d9a8;border-radius:10px;padding:14px 18px;font-size:13.5px;color:#7a4b06;margin:16px 0}
.warn{background:#fef3f2;border:1px solid #f6c9c5;border-radius:10px;padding:14px 18px;font-size:13.5px;color:#8a2718;margin:16px 0}
.good{background:#ecfdf3;border:1px solid #b7ebc6;border-radius:10px;padding:14px 18px;font-size:13.5px;color:#05603a;margin:16px 0}
table{width:100%;border-collapse:collapse;font-size:12.5px;background:#fff}
th{text-align:left;padding:9px 8px;background:#f2f4f7;color:#475467;font-weight:600;white-space:nowrap;border-bottom:1px solid #e4e7ec}
td{padding:9px 8px;border-bottom:1px solid #f0f2f5;vertical-align:top}
tr:hover td{background:#fafbfc}
.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.sub{color:#98a2b3;font-size:11px}
.badge{display:inline-block;padding:1px 7px;border-radius:5px;font-size:11.5px;font-weight:700}
.badge.a{background:#fff3e0;color:#b54708;border:1px solid #f7c99b}
.badge.b{background:#eef2f6;color:#475467;border:1px solid #d5dce5}
.theme{display:inline-block;padding:0 6px;border-radius:4px;background:#eef4ff;color:#1d4ed8;font-size:10.5px;margin-left:4px}
.tag{display:inline-block;padding:1px 7px;border-radius:5px;font-size:11.5px;font-weight:600;white-space:nowrap}
.tag.ok{background:#ecfdf3;color:#05603a;border:1px solid #b7ebc6}
.tag.wait{background:#eef4ff;color:#1d4ed8;border:1px solid #c7d7fe}
.tag.no{background:#f2f4f7;color:#667085;border:1px solid #e4e7ec}
.up{color:#e5484d}.down{color:#2f9e6e}
.chart{overflow-x:auto;padding:6px 0}
.legend{font-size:12px;color:#667085;margin-top:6px}
ul{padding-left:20px;margin:8px 0}
li{margin:4px 0}
code{background:#f2f4f7;padding:1px 5px;border-radius:4px;font-size:12px}
.two{display:grid;grid-template-columns:1fr 1fr;gap:18px}
@media(max-width:760px){.two{grid-template-columns:1fr}}
.foot{color:#98a2b3;font-size:12px;margin-top:36px;border-top:1px solid #e4e7ec;padding-top:16px}
</style></head><body>
<header><div class="wrap">
<h1>常铝股份式走势 · 全市场匹配清单</h1>
<p class="sub-title">模板区间 2026-11-03 ~ 2026-11-09（002160 常铝股份） · 扫描 5,706 只 A 股 · 数据截至 2026-11-18</p>
<div class="kpis">
<div class="kpi"><div class="v">4</div><div class="l">A 级（结构高相似）</div></div>
<div class="kpi"><div class="v">40</div><div class="l">进行中候选（11-16~18 窗口）</div></div>
<div class="kpi"><div class="v">1,378</div><div class="l">全历史同形态样本（11 年）</div></div>
<div class="kpi"><div class="v">42%</div><div class="l">形态后 T+1 胜率（基准 48%）</div></div>
</div></div></header>
<div class="wrap">

<div class="warn"><b>先看结论：</b>这个形态本身<b>不是上涨信号</b>。2015 年至今全市场共出现 1,378 次同结构形态，T+1 平均收益 −0.08%、胜率 42%，低于全市场基准（+0.05% / 48%）；量能峰值越大，后续越弱。常铝股份在 11-09 之后两天再涨 20.9%，属于 <b>约 3% 的尾部事件</b>，主要由板块题材驱动，不能归因于形态本身。因此下面的清单是"形似"清单，不是"看涨"清单。</div>

<h2>一、常铝股份 11-03 ~ 11-09 形态解剖</h2>
<div class="card"><div class="chart">{candle}</div>
<div class="legend">红涨绿跌；柱状为成交量。11-06 是形态核心：换手率由 2.06% 骤增至 7.58%（3.7 倍）、振幅 12.7%、盘中冲高 3.98 后回落收 3.70，留下长上影，但收盘仍涨 2.21%；11-09 缩量 30% 回调 −1.62%，收盘站稳 5 日线。</div></div>

<div class="two">
<div class="card"><h3>五日序列</h3>
<table><tr><th>日期</th><th>涨跌</th><th>振幅</th><th>换手</th><th>量能</th></tr>
{tpl_rows}
</table></div>
<div class="card"><h3>形态要点</h3>
<ul>
<li><b>低位启动</b>：起点 3.36 元位于 20 日区间下沿（位置 0.15），前两日刚跌 −7.7%</li>
<li><b>四连阳</b>：+0.30% / +3.25% / +3.72% / +2.21%，合计 +9.7%，无涨停、无跳空</li>
<li><b>放量长上影</b>：第 4 日量能 3.7 倍、振幅 12.7%，冲高回落但收阳</li>
<li><b>缩量回调</b>：第 5 日量能缩至 0.70，跌幅仅 −1.62%，未破 5 日线</li>
<li><b>后续</b>：11-10 +9.89%、11-11 涨停 +10.00%，两日 +20.9%；11-12 起连续大跌，5 日后回到 −3.3%</li>
</ul></div>
</div>

<h2>二、走势叠加：常铝 vs 最相似的股票</h2>
<div class="card"><div class="chart">{overlay}</div>
<div class="legend">红线为常铝股份；橙/紫/蓝/青为 4 只 A 级匹配股；灰线为进行中的 B 级候选（归一化至各自第 1 日收盘 = 100）。</div></div>

<h2>三、进行中清单（窗口结束于 11-16 ~ 11-18）</h2>
<div class="note">这 40 只股票的形态窗口尚未结束或刚结束，是当前最接近"常铝 11-06 状态"的候选。按相似度排序展示前 20 只，完整 350 只见 CSV。</div>
<div class="card" style="overflow-x:auto">
<table><thead>{head}</thead><tbody>{ongoing}</tbody></table></div>

<h2>四、已完成的 A 级（结构最接近，用于验证）</h2>
<div class="card" style="overflow-x:auto">
<table><thead>{head}<th>后续 T+1/T+2/T+3/T+5</th></thead><tbody>{done}</tbody></table></div>
<div class="note">4 只 A 级匹配股在形态结束后均未复制常铝的上涨：T+1 全部下跌（−2.4% ~ −5.8%）。同期大盘（11-12 起）本身处于快速回落中，平均个股单日 −2.1%，因此这里既有形态失效，也有 β 拖累。</div>

<h2>五、全历史回测：这个形态到底有没有用</h2>
<div class="two">
<div class="card"><h3>形态后收益（2015-01 ~ 2026-11）</h3>
<table><tr><th>持有</th><th>样本</th><th>均值</th><th>中位数</th><th>胜率</th></tr>
<tr><td>T+1</td><td class="num">{n1}</td><td class="num">{a1}</td><td class="num">{m1}</td><td class="num">{w1}</td></tr>
<tr><td>T+2</td><td class="num">{n2}</td><td class="num">{a2}</td><td class="num">{m2}</td><td class="num">{w2}</td></tr>
<tr><td>T+3</td><td class="num">{n3}</td><td class="num">{a3}</td><td class="num">{m3}</td><td class="num">{w3}</td></tr>
<tr><td>T+5</td><td class="num">{n5}</td><td class="num">{a5}</td><td class="num">{m5}</td><td class="num">{w5}</td></tr>
<tr><td>T+10</td><td class="num">{n10}</td><td class="num">{a10}</td><td class="num">{m10}</td><td class="num">{w10}</td></tr>
</table>
<div class="sub" style="margin-top:8px">同期全市场基准：T+1 +0.05% / 48%、T+5 +0.29% / 48%、T+10 +0.56% / 49%。</div></div>
<div class="card"><h3>按量能峰值分层（T+5）</h3>
<table><tr><th>量能放大</th><th>样本</th><th>均值</th><th>胜率</th></tr>{tiers}</table>
<div class="sub" style="margin-top:8px">放量越猛，后续越差：≥5 倍的样本 T+5 均值 −1.04%、胜率 33%。</div></div>
</div>

<div class="card"><h3>尾部概率：常铝式的两天 +20% 有多罕见</h3>
<table><tr><th>持有期</th><th>&gt; +10% 概率</th><th>&gt; +15% 概率</th></tr>
<tr><td>T+3</td><td class="num">{t310}</td><td class="num">{t315}</td></tr>
<tr><td>T+5</td><td class="num">{t510}</td><td class="num">{t515}</td></tr>
<tr><td>T+10</td><td class="num">{t1010}</td><td class="num">{t1015}</td></tr>
</table></div>

<h2>六、近期市场背景</h2>
<div class="card"><table><tr><th>信号日之后一日</th><th>全市场平均涨跌</th><th>上涨家数占比</th></tr>{base}</table>
<div class="sub" style="margin-top:8px">11-11 起全市场进入普跌，11-12 / 11-13 单日平均 −2.1% / −2.4%，八成以上个股下跌，这是近期样本后续收益偏弱的主因。</div></div>

<h2>七、突破确认扫描（执行结果）</h2>
<div class="note">确认规则：形态第 5 日之后的 1~2 个交易日内，最高价突破第 4 日上影线高点，且成交量 &gt; 第 5 日 × 1.2。截至 11-18：<b>已确认 {n_ok} 只</b>、待确认 {n_wait} 只（等 11-19）；另有 {n_no} 只未确认（未放量突破），见 CSV。</div>
<div class="card" style="overflow-x:auto">
<table><tr><th>状态</th><th>股票</th><th>行业</th><th>题材重合</th><th>5日累计</th><th>量能峰值</th><th>收盘</th><th>确认明细</th><th>确认后至今</th></tr>
{conf}
</table></div>
<div class="card"><h3>确认策略的历史验证（167 次，2015-01 ~ 2026-11）</h3>
<table><tr><th>持有</th><th>样本</th><th>均值</th><th>中位数</th><th>胜率</th></tr>
<tr><td>T+1</td><td class="num">167</td><td class="num">+0.18%</td><td class="num">−0.74%</td><td class="num">43.1%</td></tr>
<tr><td>T+2</td><td class="num">167</td><td class="num">−0.32%</td><td class="num">−0.82%</td><td class="num">43.7%</td></tr>
<tr><td>T+3</td><td class="num">167</td><td class="num">+0.03%</td><td class="num">−0.65%</td><td class="num">44.3%</td></tr>
<tr><td>T+5</td><td class="num">166</td><td class="num">+0.46%</td><td class="num">−0.81%</td><td class="num">43.4%</td></tr>
<tr><td>T+10</td><td class="num">166</td><td class="num">+0.60%</td><td class="num">−0.71%</td><td class="num">46.4%</td></tr>
</table>
<div class="sub" style="margin-top:8px">加确认后，T+1 均值由 −0.08% 升至 +0.18%，T+5 由 −0.31% 升至 +0.46%，但仍低于全市场基准（T+1 +0.05%/48%、T+5 +0.29%/48%）；胜率 43%~46%、中位数为负，说明确认只过滤掉部分弱势形态，并未构成稳定正期望。</div></div>

<h2>八、怎么用这份清单</h2>
<div class="card"><ul>
<li><b>不要单独使用</b>：形态只描述"资金在低位试盘"，不预测方向。回测显示其期望收益为负。</li>
<li><b>叠加题材</b>：常铝的 +20.9% 来自铝/新能源车产业链共振，而非 K 线本身。清单中"题材×N"标记与常铝概念重合数量，可优先关注 ≥2 的股票。</li>
<li><b>叠加确认</b>：等第 6 日放量突破第 4 日上影线高点再介入。167 次历史样本显示，确认能把 T+1 均值从 −0.08% 拉到 +0.18%、T+5 从 −0.31% 拉到 +0.46%，但胜率仍只有 43%~46%、中位数为负，只是过滤掉部分弱势形态，不构成稳定优势。</li>
<li><b>控制仓位</b>：若在第 5 日收盘买入，历史 T+1 中位数 −0.39%，需接受较高失败率。</li>
</ul></div>

<div class="foot">
数据源：东方财富日线（不复权）与本地 hikyuu 全历史日线交叉验证。相似度 = 5 日涨跌序列 / 累计涨幅 / 最大振幅 / 量能峰值 / 上影 / 缩量比 / 起点位置 的加权归一化距离，越小越像。<br>
本报告为量化统计结果，不构成投资建议。样本 1,378 次、覆盖 2015-01 至 2026-11，已剔除 ST / 退市股。
</div>
</div></body></html>"""

tpl_rows = ''
for b in tpl:
    tpl_rows += ('<tr><td>%s</td><td class="num %s">%+.2f%%</td><td class="num">%.2f%%</td>'
                 '<td class="num">%.2f%%</td><td class="num">%.0f 手</td></tr>') % (
        b['date'][5:], 'up' if b['chg_pct'] > 0 else 'down', b['chg_pct'],
        b['amplitude'], b['turnover'], b['volume'])

kv = dict(
    candle=candle_svg(), overlay=overlay_svg(), tpl_rows=tpl_rows,
    head=head_base, ongoing=ongoing_rows, done=done_rows, tiers=tier_rows, base=base_rows,
    conf=conf_html, n_ok=n_ok, n_wait=n_wait, n_no=n_no,
    n1=stats[1]['n'], a1='%+.2f%%' % stats[1]['avg'], m1='%+.2f%%' % stats[1]['med'], w1='%.1f%%' % stats[1]['win'],
    n2=stats[2]['n'], a2='%+.2f%%' % stats[2]['avg'], m2='%+.2f%%' % stats[2]['med'], w2='%.1f%%' % stats[2]['win'],
    n3=stats[3]['n'], a3='%+.2f%%' % stats[3]['avg'], m3='%+.2f%%' % stats[3]['med'], w3='%.1f%%' % stats[3]['win'],
    n5=stats[5]['n'], a5='%+.2f%%' % stats[5]['avg'], m5='%+.2f%%' % stats[5]['med'], w5='%.1f%%' % stats[5]['win'],
    n10=stats[10]['n'], a10='%+.2f%%' % stats[10]['avg'], m10='%+.2f%%' % stats[10]['med'], w10='%.1f%%' % stats[10]['win'],
    t310='%.1f%%' % tail[3]['gt10'], t315='%.1f%%' % tail[3]['gt15'],
    t510='%.1f%%' % tail[5]['gt10'], t515='%.1f%%' % tail[5]['gt15'],
    t1010='%.1f%%' % tail[10]['gt10'], t1015='%.1f%%' % tail[10]['gt15'])
for k, v in kv.items():
    html = html.replace('{' + k + '}', str(v))
open(OUT, 'w', encoding='utf-8').write(html)
print('written', OUT, len(html))
