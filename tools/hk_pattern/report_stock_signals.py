# -*- coding: utf-8 -*-
"""单只股票的「监控信号」回测报告（HTML + CSV）。

回答两个问题：
  1. <b>买点在哪一天</b> —— 量能爆发日 / 监控看到日，各买点的后续收益
  2. <b>监控到底报没报</b> —— 落库了吗？没落库的话是被哪条规则挡掉的？

<b>关键区别</b>：<code>monitor_realtime</code> 的实时 CSV 是<b>全市场快照</b>
（净流入榜 + 净流出榜 + 换手榜三合一），<b>不是</b>「触发了提醒的子集」。
所以「在 CSV 里出现过」= <b>系统那一刻看见过这只票</b>，
但可能因为 <code>detect_alerts()</code> 的 top=15 截断而<b>没有落库</b>。
本脚本把这两件事分开统计。

用法：
    python3 tools/hk_pattern/report_stock_signals.py --code 300050
"""
import argparse
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from backtest_stock_alerts import (load_alerts, load_daily,  # noqa: E402
                                   load_min5)
from backtest_stock_signals import (ENTRY_POINTS, baseline,  # noqa: E402
                                    db_cutoff, entry_timing,
                                    rescan_alerts, scan_snapshots)

OUT_DIR = '/Users/whyszsy/hikyuu/outputs'
SNAP_DIR = '/Users/whyszsy/hikyuu/monitor_snapshots'
DEFAULT_DB = os.path.join(SNAP_DIR, 'alerts.db')


def build(code, market, db, snap_dir, lookback=45):
    daily = load_daily(code, market)
    min5 = load_min5(code, market)
    alerts = load_alerts(db, code)
    snaps = scan_snapshots(code, snap_dir)
    idx = {d['date']: i for i, d in enumerate(daily)}
    n = len(daily)
    lo = max(0, n - lookback)

    # 监控快照按日分组 + 重算 detect_alerts
    by_day = defaultdict(list)
    for s in snaps:
        by_day[s['ts'][:10]].append(s)
    rescan = {}
    for d, lst in by_day.items():
        csv_path = os.path.join(snap_dir, 'realtime', lst[-1]['path'])
        _, info = rescan_alerts(csv_path, code)
        if info:
            info['cutoff'] = db_cutoff(db, lst[-1]['ts'], code)
            rescan[d] = info

    # 关注日：监控看到 + 量能爆发
    signal_days = {int(s['ts'][:10].replace('-', '')) for s in snaps}
    burst_days = set()
    timeline = []
    for j in range(lo, n):
        d = daily[j]
        prev = daily[j - 1]['close'] if j > 0 else d['open']
        win = [x['amount'] for x in daily[max(0, j - 20):j]]
        avg = sum(win) / len(win) if win else 0
        mult = (d['amount'] / avg) if avg else 0
        is_burst = mult >= 2
        if is_burst:
            burst_days.add(d['date'])
        fwd = {}
        for h in (1, 3, 5):
            k = j + h
            fwd[h] = ((daily[k]['close'] / d['open'] - 1) * 100
                      if k < n and d['open'] else None)
        timeline.append(dict(
            date=d['date'], open=d['open'], close=d['close'],
            chg=(d['close'] / prev - 1) * 100 if prev else 0,
            amount=d['amount'], vol_mult=mult, is_burst=is_burst,
            in_snap=d['date'] in signal_days,
            snap_info=rescan.get(d['date']),
            fwd=fwd))

    focus = sorted(d for d in (signal_days | burst_days) if d in idx)
    rows = entry_timing(daily, min5, focus)
    base = baseline(daily)
    name = (alerts[0]['name'] if alerts else
            (snaps[0]['name'] if snaps else ''))
    return dict(code=code, market=market, name=name, daily=daily, min5=min5,
                alerts=alerts, snaps=snaps, by_day=by_day, rescan=rescan,
                timeline=timeline, rows=rows, base=base, n=n, lo=lo)


def main(argv=None):
    ap = argparse.ArgumentParser(description='单股监控信号回测报告')
    ap.add_argument('--code', default='300050')
    ap.add_argument('--market', default='sz')
    ap.add_argument('--db', default=DEFAULT_DB)
    ap.add_argument('--snap-dir', default=SNAP_DIR)
    ap.add_argument('--out-dir', default=OUT_DIR)
    ap.add_argument('--lookback', type=int, default=45)
    args = ap.parse_args(argv)

    d = build(args.code, args.market, args.db, args.snap_dir, args.lookback)
    os.makedirs(args.out_dir, exist_ok=True)
    html_path = os.path.join(args.out_dir,
                             'stock_signals_%s_%s.html' % (args.market, args.code))
    csv_path = os.path.join(args.out_dir,
                            'stock_signals_%s_%s.csv' % (args.market, args.code))

    import csv as _csv
    with open(csv_path, 'w', newline='', encoding='utf-8-sig') as f:
        w = _csv.writer(f)
        w.writerow(['日期', '开盘', '收盘', '涨跌幅%', '成交额(亿)',
                    '量能倍数(vs20日均额)', '是否爆发', '监控快照出现',
                    'detect_alerts命中排名', '命中总数', '触发原因',
                    '当日开盘买入1日%', '当日开盘买入3日%', '当日开盘买入5日%'])
        for t in d['timeline']:
            info = t['snap_info']
            w.writerow([
                t['date'], '%.2f' % t['open'], '%.2f' % t['close'],
                '%.2f' % t['chg'], '%.2f' % (t['amount'] / 1e8),
                '%.2f' % t['vol_mult'],
                '是' if t['is_burst'] else '',
                '是' if t['in_snap'] else '',
                info['rank'] if info and info['rank'] else '',
                info['n_hit'] if info else '',
                ' + '.join(info['reasons']) if info and info['reasons'] else '',
                '%.2f' % t['fwd'][1] if t['fwd'][1] is not None else '',
                '%.2f' % t['fwd'][3] if t['fwd'][3] is not None else '',
                '%.2f' % t['fwd'][5] if t['fwd'][5] is not None else ''])

    with open(html_path, 'w', encoding='utf-8') as f:
        f.write(render(d))

    print('已写入 %s' % csv_path)
    print('已写入 %s' % html_path)
    return 0


def render(d):
    code, name, market = d['code'], d['name'], d['market']
    timeline, rows, base = d['timeline'], d['rows'], d['base']

    # ---- 时间线表 ----
    tr = []
    for t in timeline:
        tags = []
        if t['is_burst']:
            tags.append('<span class="chip warn">量能爆发</span>')
        if t['in_snap']:
            tags.append('<span class="chip">监控快照</span>')
        info = t['snap_info']
        if info and info['rank']:
            cut = info.get('cutoff')
            if cut and cut['landed']:
                tags.append('<span class="chip ok">命中 #%d 已落库</span>'
                            % info['rank'])
            else:
                tags.append('<span class="chip bad">命中 #%d 被截断</span>'
                            % info['rank'])
        cls = 'pos' if t['chg'] > 0 else 'neg'
        mcls = 'pos' if t['vol_mult'] >= 2 else 'dim'
        fwd = []
        for h in (1, 3, 5):
            v = t['fwd'][h]
            fwd.append('<td class="%s">%s</td>'
                       % ('pos' if (v or 0) > 0 else 'neg',
                          ('%+.2f%%' % v) if v is not None else '—'))
        tr.append('<tr><td class="mono">%d</td><td class="mono">%.2f</td>'
                  '<td class="mono">%.2f</td><td class="%s">%+.2f%%</td>'
                  '<td class="mono">%.2f</td><td class="%s">%.1fx</td>'
                  '<td>%s</td>%s</tr>'
                  % (t['date'], t['open'], t['close'], cls, t['chg'],
                     t['amount'] / 1e8, mcls, t['vol_mult'],
                     ''.join(tags), ''.join(fwd)))

    # ---- 买点时点表 ----
    er = []
    agg = defaultdict(list)
    for r in rows:
        cells = []
        for hm, label in ENTRY_POINTS:
            v = r.get(label)
            if v is None:
                cells.append('<td class="dim">—</td>')
                continue
            cells.append('<td class="%s">%+.2f%%</td>'
                         % ('pos' if v > 0 else 'neg', v))
            agg[label].append(v)
        er.append('<tr><td class="mono">%d</td>'
                  '<td class="%s">%+.2f%%</td>%s</tr>'
                  % (r['date'],
                     'pos' if r['open_ret'] > 0 else 'neg', r['open_ret'],
                     ''.join(cells)))
    head = ''.join('<th>%s</th>' % p[1] for p in ENTRY_POINTS)
    summary = []
    for hm, label in ENTRY_POINTS:
        v = agg.get(label, [])
        if not v:
            continue
        sv = sorted(v)
        summary.append('<tr><td>%s</td><td class="mono">%d</td>'
                       '<td class="%s">%+.2f%%</td><td class="mono">%+.2f%%</td></tr>'
                       % (label, len(v),
                          'pos' if sum(v) / len(v) > 0 else 'neg',
                          sum(v) / len(v), sv[len(sv) // 2]))

    # ---- 基准表 ----
    br = []
    for h in (1, 3, 5, 10):
        b = base.get(h)
        if not b:
            continue
        br.append('<tr><td class="mono">持 %d 日</td><td class="mono">%d</td>'
                  '<td class="mono">%+.2f%%</td><td class="mono">%+.2f%%</td>'
                  '<td class="mono">%.1f%%</td></tr>'
                  % (h, b['n'], b['mean'], b['median'], b['win']))

    # ---- 监控明细 ----
    mr = []
    for day in sorted(d['by_day']):
        lst = d['by_day'][day]
        s = lst[-1]
        info = d['rescan'].get(day)
        cut = info.get('cutoff') if info else None
        if info and info['rank']:
            detail = '命中 #%d/%d（%s）' % (
                info['rank'], info['n_hit'], ' + '.join(info['reasons'] or []))
        else:
            detail = '未命中判据'
        if cut:
            if cut['landed']:
                detail += '<br><span class="chip ok">已落库</span>'
            else:
                detail += ('<br><span class="chip bad">漏报</span>'
                           ' 第15名 %s %s %.0f万 > 该股 %.0f万'
                           % (cut['cutoff_code'], cut['cutoff_name'],
                              cut['cutoff_net'] / 1e4, s['net_wan'] or 0))
        mr.append('<tr><td class="mono">%s</td><td class="mono">%d</td>'
                  '<td class="mono">%.2f</td><td class="%s">%+.2f%%</td>'
                  '<td class="mono">%.2f</td><td class="mono">%.0f</td>'
                  '<td class="mono">%.2f%%</td><td>%s</td></tr>'
                  % (day, len(lst), s['price'] or 0,
                     'pos' if (s['chg'] or 0) > 0 else 'neg', s['chg'] or 0,
                     s['vr'] or 0, s['net_wan'] or 0, s['turnover'] or 0, detail))

    n_alert = len(d['alerts'])
    n_snap = len(d['snaps'])
    snap_days = sorted(d['by_day'])
    # 判定「漏报」的决定性证据：实际落库的第 15 名净额 > 该股净额
    miss = []
    for day, info in d['rescan'].items():
        cut = info.get('cutoff')
        if info['rank'] and cut and not cut['landed']:
            miss.append((day, info, cut))

    if n_alert == 0 and miss:
        day, info, cut = miss[0]
        s = d['by_day'][day][-1]
        cutoff_wan = cut['cutoff_net'] / 1e4
        my_wan = s['net_wan'] or 0
        verdict = (
            '<div class="crit"><b>结论</b>：监控<b>看到过这只票</b>，'
            '它也<b>满足了异动判据</b>（%s），'
            '但因为 <code>detect_alerts()</code> 按净流入降序<b>只取前 15</b>，'
            '它<b>一条提醒都没落库</b>。<br>'
            '决定性证据：那一轮实际落库的第 15 名是 %s %s，净额 %.0f 万；'
            '而该股当轮净额只有 %.0f 万 —— <b>差 %.0f 万就被挡在门外</b>。<br>'
            '监控日志里只留了一行榜单快照，事后无法追溯「系统曾经看见过它」。</div>'
            % (' + '.join(info['reasons'] or []),
               cut['cutoff_code'], cut['cutoff_name'],
               cutoff_wan, my_wan, cutoff_wan - my_wan))
    elif n_alert == 0:
        verdict = ('<div class="note"><b>结论</b>：监控从未在快照里看到过这只票，'
                   '也没有任何提醒 —— 它完全没进入过系统的视野。</div>')
    else:
        verdict = ('<div class="ok"><b>结论</b>：监控共落库 %d 条提醒。</div>'
                   % n_alert)

    return HTML_TMPL.format(
        code=code, name=name, market=market,
        n_daily=d['n'], n_min5=len(d['min5']),
        first_daily=d['daily'][0]['date'], last_daily=d['daily'][-1]['date'],
        n_alert=n_alert, n_snap=n_snap,
        snap_day_text='、'.join(snap_days) if snap_days else '无',
        verdict=verdict,
        timeline_rows=''.join(tr),
        entry_head=head,
        entry_rows=''.join(er),
        entry_summary=''.join(summary),
        baseline_rows=''.join(br),
        monitor_rows=''.join(mr))


HTML_TMPL = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{code} {name} · 监控信号回测</title>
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
  .chip.warn {{ background: #fdeeee; color: #c0392b; border-color: #f5c6c0; }}
  .chip.bad {{ background: #fff1e0; color: #b35c00; border-color: #f5d3a8; }}
  .chip.ok {{ background: #eefaf1; color: #1e8449; border-color: #b9e4c6; }}
  code {{ background: #f0f0f0; padding: 1px 5px; border-radius: 3px;
          font-family: "SF Mono", Menlo, monospace; font-size: 12px; }}
</style>
</head>
<body>

<h1>{code} {name} · 监控信号回测</h1>
<div class="sub">{market} ｜ 日线 {n_daily} 根（{first_daily} ~ {last_daily}）
｜ 5 分钟 {n_min5} 根 ｜ alerts.db 提醒 <b>{n_alert}</b> 条
｜ 实时快照中出现 <b>{n_snap}</b> 次（{snap_day_text}）</div>

<div class="cards">
  <div class="card"><div class="n">{n_alert}</div><div class="t">落库提醒</div></div>
  <div class="card"><div class="n">{n_snap}</div><div class="t">快照中被看到</div></div>
  <div class="card"><div class="n">{n_daily}</div><div class="t">日线根数</div></div>
</div>

<h2>一、监控到底报没报</h2>
{verdict}
<div class="sub">
「快照中出现」≠「触发了提醒」：
<code>monitor_realtime</code> 的实时 CSV 是<b>全市场快照</b>（三榜合一），
而落库只写 <code>detect_alerts()</code> 判定出的异动，
且还要按净流入降序<b>截断到前 15</b>。
下表用同一套判据重算了该股在每一轮里的真实命中排名。
</div>
<table>
  <tr><th>日期</th><th>轮次</th><th>现价</th><th>涨幅</th><th>量比</th>
      <th>净额(万)</th><th>换手</th><th>detect_alerts 重算</th></tr>
  {monitor_rows}
</table>

<h2>二、走势时间线（近 {n_daily} 个交易日的末尾部分）</h2>
<div class="sub">
「量能倍数」= 当日成交额 ÷ 前 20 日平均成交额，≥2 倍记为<b>量能爆发</b>。
右侧三列是<b>当日开盘买入</b>（开盘即可下单，无前视）持有 1/3/5 日的收益。
</div>
<table>
  <tr><th>日期</th><th>开盘</th><th>收盘</th><th>涨跌</th><th>成交额(亿)</th>
      <th>量能倍数</th><th>标记</th><th>持1日</th><th>持3日</th><th>持5日</th></tr>
  {timeline_rows}
</table>

<h2>三、买点时点比较</h2>
<div class="sub">
关注日 = <b>监控快照出现过的日</b> ∪ <b>量能爆发日</b>。
每个时点买入 → 次日收盘的收益。开盘买入无前视；盘中时点需盯盘。
</div>
<table>
  <tr><th>日期</th><th>开盘买入</th>{entry_head}</tr>
  {entry_rows}
</table>
<h3>汇总（各时点 → 次日收盘）</h3>
<table>
  <tr><th>买入时点</th><th>样本</th><th>平均收益</th><th>中位收益</th></tr>
  {entry_summary}
</table>

<h2>四、该股全历史基准</h2>
<div class="sub">
任意一天「当日开盘买入」的持有收益分布 —— 用来判断上面的收益
是信号带来的，还是这只票本来就在涨。
</div>
<table>
  <tr><th>持有期</th><th>样本</th><th>均值</th><th>中位</th><th>胜率</th></tr>
  {baseline_rows}
</table>

<h2>五、口径与局限</h2>
<div class="note">
<b>1. 快照只保留榜单</b>：<code>realtime_monitor</code> 的 CSV 写的是
净流入榜 + 净流出榜 + 换手榜三者的并集，<b>不是全市场</b>。
所以「没在快照里出现」只能说明它<b>没进过这三张榜</b>，
不能断言系统完全没看见它。
<br><br>
<b>2. 命中排名是事后重算</b>：用当轮快照重跑 <code>detect_alerts()</code>，
反映的是<b>那一轮</b>的判据，不等于当时系统内部的状态。
<br><br>
<b>3. 快照起始于 2026-12-09</b>，更早的异动无法回溯。
<br><br>
<b>4. 样本极少</b>：这只票的关注日只有几个，任何「最佳买点」的结论
都不具备统计意义，只能当作个案观察。
</div>

</body>
</html>
"""


if __name__ == '__main__':
    sys.exit(main())
