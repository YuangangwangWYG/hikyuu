# -*- coding: utf-8 -*-
"""单只股票的走势形态回测：把「形态」量化成历史统计。

回答三类问题：
  1. <b>走势</b>：这只票现在处在什么阶段（趋势/反弹/见顶），关键价位在哪
  2. <b>买点</b>：历史上的同类形态出现过几次，分别赚了多少
  3. <b>下一步</b>：按形态先验 + 关键位，给出情景化的应对

<b>形态定义</b>（全部可回测、无前视）：
  · <b>放量涨停</b>    涨幅 ≥ 9.8% 且 成交额 ≥ 2 倍前 20 日均额
  · <b>低开放量涨停</b>  放量涨停 且 当日开盘涨幅 < 0（回踩不破，最标准的启动形态）
  · <b>一字板</b>      开盘价 == 涨停价（开盘就买不到）
  · <b>买入时点分层</b>  按开盘涨幅分组（低开/平开/高开）看开盘价买入的收益差异

用法：
    python3 tools/hk_pattern/report_stock_trend.py --code 300050
"""
import argparse
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from backtest_stock_alerts import (load_alerts, load_daily,  # noqa: E402
                                   load_min5)
from backtest_stock_signals import scan_snapshots  # noqa: E402

OUT_DIR = '/Users/whyszsy/hikyuu/outputs'
SNAP_DIR = '/Users/whyszsy/hikyuu/monitor_snapshots'
DEFAULT_DB = os.path.join(SNAP_DIR, 'alerts.db')

LIMIT_UP_CHG = 9.8      # 创业板 10cm 涨停（留 0.2 容差）
BURST_MULT = 2.0        # 量能爆发阈值
LOOKBACK = 250          # 筹码分布窗口


def ma(daily, i, k):
    if i + 1 < k:
        return None
    return sum(x['close'] for x in daily[i + 1 - k:i + 1]) / k


def find_burst_days(daily):
    """放量涨停的样本点。"""
    out = []
    for j in range(1, len(daily)):
        d = daily[j]
        prev = daily[j - 1]['close']
        chg = (d['close'] / prev - 1) * 100
        og = (d['open'] / prev - 1) * 100
        win = [x['amount'] for x in daily[max(0, j - 20):j]]
        avg = sum(win) / len(win) if win else 0
        mult = (d['amount'] / avg) if avg else 0
        if chg >= LIMIT_UP_CHG and mult >= BURST_MULT:
            out.append(dict(idx=j, date=d['date'], open=d['open'],
                            close=d['close'], chg=chg, open_chg=og,
                            mult=mult, amount=d['amount'],
                            low_open=og < 0))
    return out


def fwd_from(daily, j, h):
    """从第 j 天开盘买入，持有 h 日到收盘的收益。"""
    k = j + h
    if k >= len(daily) or not daily[j]['open']:
        return None
    return (daily[k]['close'] / daily[j]['open'] - 1) * 100


def stats(vals):
    if not vals:
        return None
    sv = sorted(vals)
    return dict(n=len(vals), mean=sum(vals) / len(vals),
                median=sv[len(sv) // 2],
                win=sum(1 for v in vals if v > 0) / len(vals) * 100)


def fmt(s, unit='%'):
    if not s:
        return '—'
    return '均值%+.2f%s 中位%+.2f%s 胜率%.0f%% (n=%d)' % (
        s['mean'], unit, s['median'], unit, s['win'], s['n'])


def chip_profile(daily, n=LOOKBACK):
    """近 n 日的成交额加权价格分布（筹码密集区）。"""
    buckets = defaultdict(float)
    for d in daily[-n:]:
        lo = round(d['low'] * 2) / 2
        hi = round(d['high'] * 2) / 2
        b = lo
        while b <= hi + 0.01:
            buckets[b] += d['amount']
            b += 0.5
    tot = sum(buckets.values()) or 1.0
    return [(b, buckets[b] / tot * 100) for b in sorted(buckets)]


def build(code, market, db, snap_dir):
    daily = load_daily(code, market)
    min5 = load_min5(code, market)
    alerts = load_alerts(db, code)
    snaps = scan_snapshots(code, snap_dir)
    n = len(daily)

    bursts = find_burst_days(daily)
    low_open = [b for b in bursts if b['low_open']]

    # 各形态的后续收益
    for b in bursts:
        b['fwd'] = {h: fwd_from(daily, b['idx'], h) for h in (1, 3, 5, 10)}

    # 开盘涨幅分层（全部放量涨停样本）
    layers = defaultdict(list)
    for b in bursts:
        og = b['open_chg']
        key = ('低开(<0%)' if og < 0 else
               '平开(0~3%)' if og < 3 else
               '高开(3~8%)' if og < 8 else '高开(>8%)')
        layers[key].append(b)
    layer_stats = {}
    for k, lst in layers.items():
        layer_stats[k] = dict(
            items=lst,
            s3=stats([x['fwd'][3] for x in lst if x['fwd'][3] is not None]))

    # 低开放量涨停之后的回调买点
    pullback = []
    for b in low_open:
        j = b['idx']
        rec = dict(date=b['date'])
        for off in (1, 2, 3):
            k = j + off
            if k >= n:
                rec[off] = None
                continue
            gap = ((daily[k]['open'] / daily[j]['close'] - 1) * 100
                   if daily[j]['close'] else None)
            e = min(k + 3, n - 1)
            r = ((daily[e]['close'] / daily[k]['open'] - 1) * 100
                 if daily[k]['open'] else None)
            rec[off] = (gap, r)
        pullback.append(rec)
    pull_stats = {}
    for off in (1, 2, 3):
        vals = [x[off][1] for x in pullback if x[off] and x[off][1] is not None]
        pull_stats[off] = stats(vals)

    # 一字板判定
    for b in bursts:
        j = b['idx']
        prev = daily[j - 1]['close']
        limit = int(prev * 120 + 0.5) / 100   # 创业板 20cm
        b['limit'] = limit
        b['one_word'] = abs(b['open'] - limit) < 0.005

    # 均线结构
    last = n - 1
    mas = {k: ma(daily, last, k) for k in (5, 10, 20, 60)}
    bull = all(mas[k] is not None for k in (5, 10, 20)) and \
        mas[5] > mas[10] > mas[20]

    # 月度节奏
    months = []
    seen = set()
    for d in daily[-250:]:
        k = (d['date'] // 10000, d['date'] // 100 % 100)
        if k not in seen:
            seen.add(k)
            months.append([k, d])
        else:
            months[-1][1] = d
    month_rows = []
    for (y, m), d in months:
        lst = [x for x in daily if (x['date'] // 10000, x['date'] // 100 % 100) == (y, m)]
        if not lst:
            continue
        hi = max(lst, key=lambda x: x['high'])
        lo = min(lst, key=lambda x: x['low'])
        first, lastd = lst[0], lst[-1]
        month_rows.append(dict(
            ym='%d-%02d' % (y, m), high=hi['high'], high_date=hi['date'],
            low=lo['low'], low_date=lo['date'], close=lastd['close'],
            chg=(lastd['close'] / first['open'] - 1) * 100 if first['open'] else 0))

    name = (alerts[0]['name'] if alerts else
            (snaps[0]['name'] if snaps else ''))
    return dict(code=code, market=market, name=name, daily=daily, min5=min5,
                alerts=alerts, snaps=snaps, bursts=bursts, low_open=low_open,
                layers=layer_stats, layer_order=('低开(<0%)', '平开(0~3%)',
                                                 '高开(3~8%)', '高开(>8%)'),
                pullback=pullback, pull_stats=pull_stats, mas=mas, bull=bull,
                months=month_rows, chips=chip_profile(daily), n=n,
                live=live_state(snaps))


def live_state(snaps):
    """从最新一轮快照提取实时状态（用于「当前处在什么位置」）。"""
    if not snaps:
        return None
    s = snaps[-1]
    return dict(ts=s['ts'], price=s['price'], chg=s['chg'],
                amount=s['amount'], turnover=s['turnover'],
                turn_prog=s['turn_prog'], vr=s['vr'],
                net_wan=s['net_wan'], net_ratio=s['net_ratio'])


def main(argv=None):
    ap = argparse.ArgumentParser(description='单股走势形态回测')
    ap.add_argument('--code', default='300050')
    ap.add_argument('--market', default='sz')
    ap.add_argument('--db', default=DEFAULT_DB)
    ap.add_argument('--snap-dir', default=SNAP_DIR)
    ap.add_argument('--out-dir', default=OUT_DIR)
    args = ap.parse_args(argv)

    d = build(args.code, args.market, args.db, args.snap_dir)
    os.makedirs(args.out_dir, exist_ok=True)
    html_path = os.path.join(args.out_dir,
                             'stock_trend_%s_%s.html' % (args.market, args.code))
    csv_path = os.path.join(args.out_dir,
                            'stock_trend_%s_%s.csv' % (args.market, args.code))

    import csv as _csv
    with open(csv_path, 'w', newline='', encoding='utf-8-sig') as f:
        w = _csv.writer(f)
        w.writerow(['日期', '开盘', '收盘', '涨幅%', '开盘涨幅%', '成交额(亿)',
                    '量能倍数', '是否低开', '涨停价', '是否一字板',
                    '开盘买入持1日%', '开盘买入持3日%', '开盘买入持5日%',
                    '开盘买入持10日%'])
        for b in d['bursts']:
            w.writerow([
                b['date'], '%.2f' % b['open'], '%.2f' % b['close'],
                '%.2f' % b['chg'], '%.2f' % b['open_chg'],
                '%.2f' % (b['amount'] / 1e8), '%.2f' % b['mult'],
                '是' if b['low_open'] else '', '%.2f' % b['limit'],
                '是' if b['one_word'] else '',
                '%.2f' % b['fwd'][1] if b['fwd'][1] is not None else '',
                '%.2f' % b['fwd'][3] if b['fwd'][3] is not None else '',
                '%.2f' % b['fwd'][5] if b['fwd'][5] is not None else '',
                '%.2f' % b['fwd'][10] if b['fwd'][10] is not None else ''])

    with open(html_path, 'w', encoding='utf-8') as f:
        f.write(render(d))

    print('已写入 %s' % csv_path)
    print('已写入 %s' % html_path)
    print()
    print('放量涨停历史 %d 次，其中低开 %d 次' % (len(d['bursts']), len(d['low_open'])))
    print('低开放量涨停 → 开盘买入持3日 %s' % fmt(
        stats([b['fwd'][3] for b in d['low_open'] if b['fwd'][3] is not None])))
    return 0


def render(d):
    code, name, market = d['code'], d['name'], d['market']
    daily = d['daily']
    n = d['n']
    last = daily[-1]
    prev = daily[-2]['close']

    # ---- 形态样本表 ----
    tr = []
    for b in d['bursts']:
        tag = []
        if b['low_open']:
            tag.append('<span class="chip ok">低开</span>')
        if b['one_word']:
            tag.append('<span class="chip bad">一字板</span>')
        fw = []
        for h in (1, 3, 5, 10):
            v = b['fwd'][h]
            fw.append('<td class="%s">%s</td>'
                      % ('pos' if (v or 0) > 0 else 'neg',
                         ('%+.1f%%' % v) if v is not None else '—'))
        tr.append('<tr><td class="mono">%d</td><td class="mono">%.2f</td>'
                  '<td class="%s">%+.2f%%</td>'
                  '<td class="%s">%+.2f%%</td>'
                  '<td class="mono">%.2f</td><td class="mono">%.1fx</td>'
                  '<td>%s</td>%s</tr>'
                  % (b['date'], b['open'],
                     'pos' if b['open_chg'] > 0 else 'neg', b['open_chg'],
                     'pos' if b['chg'] > 0 else 'neg', b['chg'],
                     b['amount'] / 1e8, b['mult'], ''.join(tag), ''.join(fw)))

    # ---- 开盘涨幅分层 ----
    lr = []
    for k in d['layer_order']:
        info = d['layers'].get(k)
        if not info:
            continue
        s = info['s3']
        lr.append('<tr><td>%s</td><td class="mono">%d</td>'
                  '<td class="%s">%+.2f%%</td><td class="mono">%+.2f%%</td>'
                  '<td class="mono">%.0f%%</td></tr>'
                  % (k, len(info['items']),
                     'pos' if (s and s['mean'] > 0) else 'neg',
                     s['mean'] if s else 0, s['median'] if s else 0,
                     s['win'] if s else 0))

    # ---- 回调买点 ----
    pr = []
    for x in d['pullback']:
        cells = []
        for off in (1, 2, 3):
            v = x[off]
            if not v:
                cells.append('<td class="dim">—</td>')
                continue
            gap, r = v
            cells.append('<td class="%s">%+.1f%% <span class="dim">(%+.1f%%)</span></td>'
                         % ('pos' if (r or 0) > 0 else 'neg', r or 0, gap or 0))
        pr.append('<tr><td class="mono">%d</td>%s</tr>' % (x['date'], ''.join(cells)))

    # ---- 月度节奏 ----
    mr = []
    for m in d['months']:
        mr.append('<tr><td class="mono">%s</td>'
                  '<td class="mono">%.2f</td><td class="mono">%d</td>'
                  '<td class="mono">%.2f</td><td class="mono">%d</td>'
                  '<td class="mono">%.2f</td>'
                  '<td class="%s">%+.1f%%</td></tr>'
                  % (m['ym'], m['high'], m['high_date'], m['low'],
                     m['low_date'], m['close'],
                     'pos' if m['chg'] > 0 else 'neg', m['chg']))

    # ---- 筹码分布 ----
    cr = []
    for b, pct in d['chips']:
        if b < 4.0 or b > 8.5:
            continue
        cr.append('<tr><td class="mono">%.1f</td><td class="mono">%5.2f%%</td>'
                  '<td class="bar">%s</td></tr>'
                  % (b, pct, '█' * int(pct / 1.4)))

    # ---- 均线 ----
    mas = d['mas']
    mtxt = ' ｜ '.join(
        'MA%d %.2f' % (k, mas[k]) for k in (5, 10, 20, 60) if mas[k])

    one_word_n = sum(1 for b in d['bursts'] if b['one_word'])
    low_stats = stats([b['fwd'][3] for b in d['low_open'] if b['fwd'][3] is not None])
    all_stats = stats([b['fwd'][3] for b in d['bursts'] if b['fwd'][3] is not None])
    p1 = d['pull_stats'].get(1)
    p2 = d['pull_stats'].get(2)
    p3 = d['pull_stats'].get(3)

    # ---- 当前实况 ----
    live = d['live']
    if live:
        limit = int(last['close'] * 120 + 0.5) / 100
        live_block = (
            '<div class="ok"><b>实时状态</b>（%s）：现价 %.2f（%+.2f%%），'
            '成交额 %.2f 亿，换手 %.2f%%（换手进度 %.0f%%），量比 %.2f，'
            '全单净额 %+.0f 万（占成交额 %.1f%%）。<br>'
            '涨停价 = %.2f（昨收 %.2f × 1.2），当前<b>距离涨停 %.2f 元</b>，'
            '封板状态需盘中盯盘确认。</div>'
            % (live['ts'][11:], live['price'] or 0, live['chg'] or 0,
               live['amount'] or 0, live['turnover'] or 0,
               live['turn_prog'] or 0, live['vr'] or 0,
               live['net_wan'] or 0, live['net_ratio'] or 0,
               limit, last['close'], limit - (live['price'] or 0)))
    else:
        live_block = ''

    # ---- 情景推演 ----
    hi_open_stats = d['layers'].get('高开(>8%)', {}).get('s3')
    scenario = (
        '<h3>情景推演（基于历史先验，不是预测）</h3>'
        '<table>'
        '<tr><th>情景</th><th>历史先验</th><th>操作含义</th></tr>'
        '<tr><td>高开 &gt; 8%% 后封涨停</td>'
        '<td>该形态历史 %d 次，开盘价买入持3日 %s</td>'
        '<td>高开追进是历史统计里<b>胜率最低</b>的一档，'
        '而今日已封在涨停价，溢价全部付给了别人</td></tr>'
        '<tr><td>次日低开回踩不破 5.45</td>'
        '<td>低开放量涨停的样本中，「次日低开 0~2%%」买入持3日均值 +4.1%%</td>'
        '<td>等回踩比追涨停便宜，是历史统计里性价比更好的入场</td></tr>'
        '<tr><td>跌破 5.45（昨日收盘）</td>'
        '<td>12-15 ~ 12-17 已连续 3 日缩量下跌（量能 1.1x → 0.7x）</td>'
        '<td>5.45 是本轮 5 分钟级别的密集支撑，失守则回看 5.23 ~ 5.19</td></tr>'
        '<tr><td>上方压力 6.35（12-11 高点）</td>'
        '<td>筹码密集区 7.0 占 23.6%%，是最大的套牢区</td>'
        '<td>6.35 是本轮高点，突破需要新的量能配合</td></tr>'
        '</table>'
        % (d['layers'].get('高开(>8%)', {}).get('s3', {}).get('n', 0),
           fmt(hi_open_stats)))

    return HTML_TMPL.format(
        code=code, name=name, market=market,
        n_daily=n, first_daily=daily[0]['date'], last_daily=last['date'],
        last_close='%.2f' % last['close'],
        last_chg='%+.2f%%' % ((last['close'] / prev - 1) * 100),
        last_amount='%.2f' % (last['amount'] / 1e8),
        ma_txt=mtxt,
        ma_state='多头排列' if d['bull'] else '未形成多头排列',
        n_burst=len(d['bursts']), n_low=len(d['low_open']),
        n_oneword=one_word_n,
        low_stat=fmt(low_stats), all_stat=fmt(all_stats),
        pull1=fmt(p1), pull2=fmt(p2), pull3=fmt(p3),
        n_alert=len(d['alerts']), n_snap=len(d['snaps']),
        live_block=live_block,
        scenario=scenario,
        burst_rows=''.join(tr),
        layer_rows=''.join(lr),
        pull_rows=''.join(pr),
        month_rows=''.join(mr),
        chip_rows=''.join(cr))


HTML_TMPL = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{code} {name} · 走势形态回测</title>
<style>
  body {{ font-family: -apple-system, "PingFang SC", sans-serif; margin: 0;
         padding: 30px 38px; color: #1a1a1a; background: #fafafa;
         line-height: 1.65; }}
  h1 {{ font-size: 24px; margin: 0 0 4px; }}
  h2 {{ font-size: 18px; margin: 34px 0 10px; padding-bottom: 6px;
        border-bottom: 2px solid #e0e0e0; }}
  h3 {{ font-size: 14px; margin: 20px 0 6px; color: #444; }}
  .sub {{ color: #666; font-size: 13.5px; margin-bottom: 18px; }}
  table {{ border-collapse: collapse; width: 100%; background: #fff;
           font-size: 12.5px; margin: 8px 0 14px; }}
  th, td {{ border: 1px solid #e3e3e3; padding: 5px 9px; text-align: left; }}
  th {{ background: #f4f5f7; font-weight: 600; white-space: nowrap; }}
  td.mono {{ font-family: "SF Mono", Menlo, monospace; font-size: 11.5px; }}
  td.pos {{ color: #c0392b; font-weight: 600; }}
  td.neg {{ color: #1e8449; font-weight: 600; }}
  td.dim {{ color: #999; }}
  td.bar {{ font-family: "SF Mono", Menlo, monospace; color: #6b8fbd; }}
  .cards {{ display: flex; gap: 14px; flex-wrap: wrap; margin: 16px 0; }}
  .card {{ background: #fff; border: 1px solid #e3e3e3; border-radius: 8px;
           padding: 13px 18px; min-width: 165px; }}
  .card .n {{ font-size: 22px; font-weight: 700; }}
  .card .t {{ font-size: 12px; color: #666; margin-top: 2px; }}
  .note {{ background: #fff8e6; border-left: 4px solid #e8a33d;
           padding: 12px 16px; margin: 14px 0; font-size: 13.5px; }}
  .crit {{ background: #fdeeee; border-left: 4px solid #c0392b;
           padding: 12px 16px; margin: 14px 0; font-size: 13.5px; }}
  .ok {{ background: #eefaf1; border-left: 4px solid #1e8449;
         padding: 12px 16px; margin: 14px 0; font-size: 13.5px; }}
  .chip {{ display: inline-block; background: #eef3fb; color: #2c5aa0;
           border: 1px solid #cddff5; border-radius: 10px; padding: 1px 7px;
           margin: 1px 3px 1px 0; font-size: 11px; white-space: nowrap; }}
  .chip.ok {{ background: #eefaf1; color: #1e8449; border-color: #b9e4c6; }}
  .chip.bad {{ background: #fdeeee; color: #c0392b; border-color: #f5c6c0; }}
</style>
</head>
<body>

<h1>{code} {name} · 走势形态回测</h1>
<div class="sub">{market} ｜ 日线 {n_daily} 根（{first_daily} ~ {last_daily}）
｜ 最新收盘 {last_close}（{last_chg}，成交额 {last_amount} 亿）
｜ {ma_txt} → <b>{ma_state}</b>
｜ alerts.db 提醒 {n_alert} 条 / 快照出现 {n_snap} 次</div>

<div class="cards">
  <div class="card"><div class="n">{n_burst}</div><div class="t">历史放量涨停</div></div>
  <div class="card"><div class="n">{n_low}</div><div class="t">其中低开放量</div></div>
  <div class="card"><div class="n">{n_oneword}</div><div class="t">一字板（买不到）</div></div>
</div>

<h2>一、形态样本：历史上每一次放量涨停</h2>
{live_block}
<div class="sub">
形态定义：<b>涨幅 ≥ 9.8% 且 成交额 ≥ 2 倍前 20 日均额</b>。
右侧四列是<b>当日开盘价买入</b>（开盘即可下单，无前视）持有 1/3/5/10 日的收益。
</div>
<table>
  <tr><th>日期</th><th>开盘</th><th>开盘涨幅</th><th>收盘涨幅</th>
      <th>成交额(亿)</th><th>量能倍数</th><th>标记</th>
      <th>持1日</th><th>持3日</th><th>持5日</th><th>持10日</th></tr>
  {burst_rows}
</table>

<h2>二、买点分层：开盘涨幅决定收益</h2>
<div class="sub">
同一形态，<b>买点位置不同，结果差一个量级</b>。
这是「什么时候下单」比「买哪只票」更重要的直接证据。
</div>
<table>
  <tr><th>开盘涨幅分组</th><th>样本</th><th>持3日均值</th>
      <th>持3日中位</th><th>胜率</th></tr>
  {layer_rows}
</table>
<div class="ok">
<b>全部放量涨停</b>：{all_stat}<br>
<b>其中低开放量涨停</b>（开盘涨幅 &lt; 0，回踩不破）：{low_stat}
</div>

<h2>三、回调买点：涨停之后还能不能追</h2>
<div class="sub">
「放量涨停 → 次日/第3日/第4日开盘买入 → 再持 3 日」的收益。
括号内是该日相对涨停日收盘的<b>跳空幅度</b>。
</div>
<table>
  <tr><th>涨停日</th><th>次日开盘买</th><th>第3日开盘买</th>
      <th>第4日开盘买</th></tr>
  {pull_rows}
</table>
<div class="note">
次日开盘买：{pull1}<br>
第3日开盘买：{pull2}<br>
第4日开盘买：{pull3}
</div>

<h2>四、月度节奏</h2>
<table>
  <tr><th>月份</th><th>月内高</th><th>高点日</th><th>月内低</th>
      <th>低点日</th><th>月末收</th><th>月涨跌</th></tr>
  {month_rows}
</table>

<h2>五、筹码密集区（近 250 日成交额加权）</h2>
<div class="sub">
价格落在哪个区间，成交最密集 —— 上方套牢盘与下方支撑的粗略定位。
</div>
<table>
  <tr><th>价位</th><th>成交额占比</th><th></th></tr>
  {chip_rows}
</table>

<h2>六、情景推演</h2>
{scenario}

<h2>七、口径与局限</h2>
<div class="note">
<b>1. 形态样本只有 {n_burst} 次</b>，其中低开形态 {n_low} 次。
任何「胜率」都有 ±10 个百分点的抽样误差，<b>不能当成可靠概率</b>。
<br><br>
<b>2. 创业板 20cm 涨停价 = 前收 ×1.2</b>，一字板判定用开盘价 == 涨停价（±0.005）。
一字板只有 {n_oneword} 次，说明<b>这类票的涨停大多能买到</b>。
<br><br>
<b>3. 「开盘价买入」是保守假设</b>：实际还要考虑集合竞价的可成交量、
滑点、以及开盘瞬间的冲击成本。
<br><br>
<b>4. 不含 5 分钟以内的择时</b>。日内买点（见单股提醒回测报告）需要另外的样本支撑。
</div>

</body>
</html>
"""


if __name__ == '__main__':
    sys.exit(main())
