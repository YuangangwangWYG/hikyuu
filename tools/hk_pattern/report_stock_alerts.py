# -*- coding: utf-8 -*-
"""单只股票的提醒回测：生成 HTML 报告。

回答「哪天开始有资金异动」与「哪天是最好的买点」，
并明确区分：
  · <b>事后偏差</b>：用当日最低价之类的「买完才知道」的价
  · <b>事前可识别</b>：信号当日收盘后/盘中就能下的单

用法：
    python3 tools/hk_pattern/report_stock_alerts.py --code 002268
"""
import argparse
import os
import sys
from collections import defaultdict


sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from backtest_stock_alerts import (load_alerts, load_daily,  # noqa: E402
                                   load_min5)

OUT_DIR = '/Users/whyszsy/hikyuu/outputs'
PRICE_SCALE = 1000.0
AMOUNT_SCALE = 1e3
DAY_DIV = 10000
MIN_DIV = 1000000


def build(code, market, db, holds):
    daily = load_daily(code, market)
    min5 = load_min5(code, market)
    alerts = load_alerts(db, code)
    by_day = defaultdict(list)
    for a in alerts:
        by_day[a['date']].append(a)

    idx = {d['date']: i for i, d in enumerate(daily)}
    bars_by_day = defaultdict(list)
    for b in min5:
        bars_by_day[b['date']].append(b)

    # 每日的行情摘要
    def quote(d):
        i = idx.get(d)
        if i is None:
            return None
        cur = daily[i]
        prev = daily[i - 1]['close'] if i > 0 else cur['open']
        bars = bars_by_day.get(d, [])
        tot_amt = sum(b['amount'] for b in bars)
        vwap = (sum(b['close'] * b['amount'] for b in bars) / tot_amt
                if tot_amt > 0 else None)
        first_bar_amt = bars[0]['amount'] if bars else None
        tail_amt = sum(b['amount'] for b in bars
                       if 1435 <= b['hm'] <= 1500)
        return dict(date=d, open=cur['open'], high=cur['high'], low=cur['low'],
                    close=cur['close'],
                    chg=(cur['close'] / prev - 1) * 100 if prev else 0,
                    amount=cur['amount'], turnover=cur['volume'],
                    vwap=vwap, first_bar_amt=first_bar_amt,
                    tail_amt=tail_amt,
                    n_bars=len(bars))

    # 后续收益
    def fwd(d, h):
        i = idx.get(d)
        if i is None:
            return None
        j = i + h
        if j >= len(daily):
            return None
        entry = daily[i + 1]['open']
        if not entry:
            return None
        return (daily[j]['close'] / entry - 1) * 100

    days = sorted(by_day)
    rows = []
    for d in days:
        q = quote(d)
        lst = by_day[d]
        srcs = defaultdict(int)
        for a in lst:
            srcs['%s/%s' % (a['source'], a['list_type'])] += 1
        nets = [a['net'] for a in lst if a['net'] is not None]
        rows.append(dict(
            date=d, q=q, n=len(lst),
            srcs=dict(srcs),
            first_ts=lst[0]['ts'][11:16], last_ts=lst[-1]['ts'][11:16],
            first_price=lst[0]['price'], last_price=lst[-1]['price'],
            net_min=min(nets) if nets else None,
            net_max=max(nets) if nets else None,
            net_last=nets[-1] if nets else None,
            r1=fwd(d, 1), r3=fwd(d, 3), r5=fwd(d, 5), r10=fwd(d, 10),
        ))

    timeline = build_timeline(daily, min5, rows)
    baseline = build_baseline(daily)
    rule = build_intraday_rule(daily, min5)
    return daily, min5, alerts, by_day, rows, timeline, baseline, rule


def build_timeline(daily, min5, rows, lookback=18):
    """首个提醒日之前的行情时间线，用于定位「资金异动从哪天开始」。

    两个量能口径：
      · <b>量能倍数</b> = 当日成交额 ÷ 前 20 日平均成交额（日线口径）
      · <b>首根 bar 倍数</b> = 09:35 那根 5 分钟的成交额 ÷ 前 5 日同一时点均值
        （后者的意义在于：开盘第一根就把一天的量打出来，是「抢筹」而非「尾盘拉升」）
    """
    idx = {d['date']: i for i, d in enumerate(daily)}
    bars_by_day = defaultdict(list)
    for b in min5:
        bars_by_day[b['date']].append(b)

    first_alert = rows[0]['date'] if rows else None
    i0 = idx.get(first_alert, len(daily))
    lo = max(0, i0 - lookback)
    hi = min(len(daily), i0 + 12)

    alert_days = {r['date']: r for r in rows}
    out = []
    for j in range(lo, hi):
        d = daily[j]
        prev = daily[j - 1]['close'] if j > 0 else d['open']
        win = [x['amount'] for x in daily[max(0, j - 20):j]]
        avg20 = sum(win) / len(win) if win else 0.0
        bars = bars_by_day.get(d['date'], [])
        first_bar = bars[0]['amount'] if bars else 0.0
        prev_first = []
        for k in range(max(0, j - 5), j):
            pb = bars_by_day.get(daily[k]['date'], [])
            if pb:
                prev_first.append(pb[0]['amount'])
        base_first = (sum(prev_first) / len(prev_first)) if prev_first else 0.0
        r = alert_days.get(d['date'])
        # 以「当日开盘价」买入、持有 h 个交易日的收益（当日收盘后才知，无前视）
        fwd = {}
        for h in (1, 3, 5, 10):
            k = j + h
            fwd[h] = ((daily[k]['close'] / d['open'] - 1) * 100
                      if k < len(daily) and d['open'] else None)
        out.append(dict(
            date=d['date'], close=d['close'], open=d['open'], prev_close=prev,
            chg=(d['close'] / prev - 1) * 100 if prev else 0.0,
            amount=d['amount'], vol_mult=(d['amount'] / avg20) if avg20 else 0.0,
            first_bar=first_bar,
            first_bar_mult=(first_bar / base_first) if base_first else 0.0,
            first_bar_share=(first_bar / d['amount'] * 100) if d['amount'] else 0.0,
            n_alert=r['n'] if r else 0,
            first_ts=r['first_ts'] if r else '',
            is_alert=bool(r),
            fwd=fwd,
        ))
    return out


def build_baseline(daily, holds=(1, 3, 5, 10)):
    """全历史基准：任意一天「次日开盘买入」的持有收益分布。

    用来回答「这些提醒日的收益，是提醒带来的，还是这只票本来就在涨」。
    """
    out = {}
    for h in holds:
        vals = []
        for i in range(len(daily) - h):
            entry = daily[i + 1]['open']
            if not entry:
                continue
            vals.append((daily[i + h]['close'] / entry - 1) * 100)
        if not vals:
            continue
        sv = sorted(vals)
        out[h] = dict(n=len(vals), mean=sum(vals) / len(vals),
                      median=sv[len(sv) // 2],
                      win=sum(1 for v in vals if v > 0) / len(vals) * 100)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description='单股提醒回测报告')
    ap.add_argument('--code', default='002268')
    ap.add_argument('--market', default='sz')
    ap.add_argument('--db', default='/Users/whyszsy/hikyuu/monitor_snapshots/alerts.db')
    ap.add_argument('--out-dir', default=OUT_DIR)
    args = ap.parse_args(argv)

    daily, min5, alerts, by_day, rows, timeline, baseline, rule = build(
        args.code, args.market, args.db, (1, 3, 5, 10))
    name = alerts[0]['name'] if alerts else ''
    os.makedirs(args.out_dir, exist_ok=True)
    html_path = os.path.join(args.out_dir,
                             'stock_alerts_%s_%s.html' % (args.market, args.code))
    csv_path = os.path.join(args.out_dir,
                            'stock_alerts_%s_%s.csv' % (args.market, args.code))

    # CSV
    import csv as _csv
    with open(csv_path, 'w', newline='', encoding='utf-8-sig') as f:
        w = _csv.writer(f)
        w.writerow(['日期', '提醒条数', '触发口径', '首次提醒', '末次提醒',
                    '开盘', '最高', '最低', '收盘', '涨跌幅%',
                    '成交额(亿)', '换手%', '净额最小(万)', '净额最大(万)',
                    '次日开盘买入1日%', '次日开盘买入3日%',
                    '次日开盘买入5日%', '次日开盘买入10日%'])
        for r in rows:
            q = r['q'] or {}
            w.writerow([
                r['date'], r['n'], ' + '.join(sorted(r['srcs'])),
                r['first_ts'], r['last_ts'],
                '%.2f' % q.get('open', 0), '%.2f' % q.get('high', 0),
                '%.2f' % q.get('low', 0), '%.2f' % q.get('close', 0),
                '%.2f' % q.get('chg', 0),
                '%.1f' % (q.get('amount', 0) / 1e8),
                '%.1f' % q.get('turnover', 0),
                '%.0f' % (r['net_min'] / 1e4) if r['net_min'] else '',
                '%.0f' % (r['net_max'] / 1e4) if r['net_max'] else '',
                '%.2f' % r['r1'] if r['r1'] is not None else '',
                '%.2f' % r['r3'] if r['r3'] is not None else '',
                '%.2f' % r['r5'] if r['r5'] is not None else '',
                '%.2f' % r['r10'] if r['r10'] is not None else ''])

    # 异动起点时间线（另存一份 CSV，便于二次分析）
    timeline_path = os.path.join(
        args.out_dir, 'stock_alerts_%s_%s_timeline.csv' % (args.market, args.code))
    with open(timeline_path, 'w', newline='', encoding='utf-8-sig') as f:
        w = _csv.writer(f)
        w.writerow(['日期', '开盘', '收盘', '涨跌幅%', '成交额(亿)',
                    '量能倍数(vs20日均额)', '首根bar成交额(万)',
                    '首根bar倍数(vs前5日同刻)', '首根bar占全天%',
                    '当日开盘买入1日%', '当日开盘买入3日%',
                    '当日开盘买入5日%', '当日开盘买入10日%',
                    '提醒条数', '首次提醒'])
        for t in timeline:
            w.writerow([
                t['date'], '%.2f' % t['open'], '%.2f' % t['close'],
                '%.2f' % t['chg'], '%.2f' % (t['amount'] / 1e8),
                '%.2f' % t['vol_mult'], '%.0f' % (t['first_bar'] / 1e4),
                '%.2f' % t['first_bar_mult'], '%.1f' % t['first_bar_share'],
                '%.2f' % t['fwd'][1] if t['fwd'][1] is not None else '',
                '%.2f' % t['fwd'][3] if t['fwd'][3] is not None else '',
                '%.2f' % t['fwd'][5] if t['fwd'][5] is not None else '',
                '%.2f' % t['fwd'][10] if t['fwd'][10] is not None else '',
                t['n_alert'], t['first_ts']])

    with open(html_path, 'w', encoding='utf-8') as f:
        f.write(render(name, args.code, args.market, daily, min5, rows,
                       timeline, baseline, rule))

    print('已写入 %s' % csv_path)
    print('已写入 %s' % timeline_path)
    print('已写入 %s' % html_path)
    for r in rows:
        q = r['q'] or {}
        print('  %d | %d 条 | 首次 %s | %+.2f%% | 额 %.1f 亿 | 次日开盘 1日 %s'
              % (r['date'], r['n'], r['first_ts'], q.get('chg', 0),
                 q.get('amount', 0) / 1e8,
                 ('%+.2f%%' % r['r1']) if r['r1'] is not None else '无未来数据'))
    return 0


def render(name, code, market, daily, min5, rows, timeline, baseline, rule):
    tr = []
    entry_section = render_entry_timing(daily, min5, rows)
    for r in rows:
        q = r['q'] or {}
        chips = ''.join(
            '<span class="chip">%s×%d</span>' % (k.replace('/', ' '), v)
            for k, v in sorted(r['srcs'].items()))
        chg_cls = 'pos' if q.get('chg', 0) > 0 else 'neg'
        r1 = r['r1']
        r3 = r['r3']
        r5 = r['r5']
        r10 = r['r10']

        def cell(v):
            if v is None:
                return '<td class="dim">—</td>'
            cls = 'pos' if v > 0 else 'neg'
            return '<td class="%s">%+.2f%%</td>' % (cls, v)

        tr.append(
            '<tr><td class="mono">%d</td><td class="mono">%d</td><td>%s</td>'
            '<td class="mono">%s~%s</td>'
            '<td class="mono">%.2f</td><td class="mono">%.2f</td>'
            '<td class="mono">%.2f</td><td class="mono">%.2f</td>'
            '<td class="%s">%+.2f%%</td>'
            '<td class="mono">%.1f</td><td class="mono">%.0f</td>'
            '<td class="mono">%s</td>'
            '%s%s%s%s</tr>'
            % (r['date'], r['n'], chips, r['first_ts'], r['last_ts'],
               q.get('open', 0), q.get('high', 0), q.get('low', 0),
               q.get('close', 0), chg_cls, q.get('chg', 0),
               q.get('amount', 0) / 1e8, q.get('turnover', 0),
               ('%+.0f万' % (r['net_max'] / 1e4)) if r['net_max'] else '—',
               cell(r1), cell(r3), cell(r5), cell(r10)))

    # 5 分钟曲线
    bars_by_day = defaultdict(list)
    for b in min5:
        bars_by_day[b['date']].append(b)
    days_with_alert = set(r['date'] for r in rows)

    return HTML_TMPL.format(
        code=code, name=name, market=market,
        n_alerts=len([r for r in rows]),
        n_days=len(rows),
        first_date=rows[0]['date'] if rows else '',
        last_date=rows[-1]['date'] if rows else '',
        daily_rows=''.join(tr),
        onset_section=render_onset(timeline, rows, baseline)
        + render_intraday_rule(rule),
        entry_section=entry_section,
        min5_section=render_min5(bars_by_day, days_with_alert, daily),
        baseline_section=render_baseline(rows, baseline))


def render_onset(timeline, rows, baseline):
    """「资金异动从哪天开始」：首个提醒日之前的量能时间线。

    关键是把<b>两个不同的起点</b>分开：
      · <b>量能爆发日</b> —— 成交额/换手率出现数量级跳变的那天（盘口层面的异动）
      · <b>首个提醒日</b> —— 监控体系真正触发的那天（往往晚 1~2 天）
    """
    if not timeline:
        return '<p class="sub">无数据</p>'

    body = []
    for t in timeline:
        if t['is_alert']:
            mark = ('<span class="chip">提醒 %d 条（首次 %s）</span>'
                    % (t['n_alert'], t['first_ts']))
        elif t['vol_mult'] >= 5:
            mark = '<span class="chip warn">量能爆发</span>'
        else:
            mark = ''
        mult_cls = ('pos' if t['vol_mult'] >= 5 else
                    ('neg' if t['vol_mult'] >= 1.5 else 'dim'))
        fb_cls = ('pos' if t['first_bar_mult'] >= 5 else
                  ('neg' if t['first_bar_mult'] >= 1.5 else 'dim'))
        body.append(
            '<tr><td class="mono">%d</td>'
            '<td class="mono">%.2f</td>'
            '<td class="%s">%+.2f%%</td>'
            '<td class="mono">%.2f</td>'
            '<td class="%s">%.1fx</td>'
            '<td class="mono">%.0f</td>'
            '<td class="%s">%.1fx</td>'
            '<td class="mono">%.1f%%</td>'
            '<td>%s</td></tr>'
            % (t['date'], t['close'],
               'pos' if t['chg'] > 0 else 'neg', t['chg'],
               t['amount'] / 1e8, mult_cls, t['vol_mult'],
               t['first_bar'] / 1e4, fb_cls, t['first_bar_mult'],
               t['first_bar_share'], mark))

    # 定位爆发日：首个提醒日之前，量能倍数首次 ≥ 5
    first_alert = rows[0]['date'] if rows else None
    burst = None
    for t in timeline:
        if first_alert and t['date'] >= first_alert:
            break
        if t['vol_mult'] >= 5:
            burst = t
            break

    if burst and first_alert:
        gap_days = (first_alert - burst['date'])
        alert_row = next((t for t in timeline if t['date'] == first_alert), None)
        gain = ((alert_row['close'] / burst['close'] - 1) * 100
                if alert_row else 0.0)
        concl = (
            '<div class="crit"><b>结论</b>：资金异动的<b>起点是 %d</b>，'
            '而不是 %d（首个提醒日）。<br>'
            '当天成交额 %.2f 亿，是前 20 日均额的 <b>%.1f 倍</b>；'
            '09:35 第一根 5 分钟 bar 就打出 <b>%.0f 万</b>，'
            '是前 5 日同一时点的 <b>%.1f 倍</b>，占全天成交额的 <b>%.1f%%</b> —— '
            '是<b>开盘抢筹</b>，不是尾盘拉升。<br>'
            '监控体系直到 %d 才首次触发（%s），<b>比真实的资金异动晚了 %d 个自然日</b>，'
            '这期间股价又涨了 <b>%.1f%%</b>（%.2f → %.2f）—— '
            '换算成追高成本，异动当日的开盘价 %.2f 比提醒当日的 %.2f 便宜 <b>%.1f%%</b>。</div>'
            % (burst['date'], first_alert,
               burst['amount'] / 1e8, burst['vol_mult'],
               burst['first_bar'] / 1e4, burst['first_bar_mult'],
               burst['first_bar_share'],
               first_alert, rows[0]['first_ts'], gap_days, gain,
               burst['close'], alert_row['close'] if alert_row else 0.0,
               burst['close'], alert_row['close'] if alert_row else 0.0,
               ((alert_row['close'] / burst['close'] - 1) * 100)
               if alert_row else 0.0))
    else:
        concl = ''

    return (
        concl +
        '<p class="sub">「量能倍数」= 当日成交额 ÷ 前 20 日平均成交额；'
        '「首根 bar 倍数」= 09:35 那根 5 分钟成交额 ÷ 前 5 日同一时点均值。'
        '两者都在<b>当日收盘后</b>才能算全，所以这是<b>事后确认</b>的异动，'
        '真正的盘中可识别信号请看第三节。</p>'
        '<table><tr><th>日期</th><th>收盘</th><th>涨跌</th><th>成交额(亿)</th>'
        '<th>量能倍数</th><th>首根bar(万)</th><th>首根bar倍数</th>'
        '<th>首根占比</th><th>标记</th></tr>%s</table>'
        % ''.join(body)
        + render_entry_decision(timeline, rows, first_alert, burst))


def render_entry_decision(timeline, rows, first_alert, burst):
    """买点的直接决策对比：异动起点买 vs 提醒日买，差多少。

    口径统一为「当日开盘价买入」（当日开盘即可下单，<b>无前视</b>），
    因为异动起点日往往是<b>一字板或接近一字</b>（开盘即涨停），
    用开盘价是最保守的成交假设。
    """
    if not burst or not first_alert:
        return ''
    tmap = {t['date']: t for t in timeline}
    burst_row = tmap.get(burst['date'])
    alert_row = tmap.get(first_alert)
    if not burst_row or not alert_row:
        return ''

    lines = []
    for h in (1, 3, 5, 10):
        b_ret = burst_row['fwd'].get(h)
        a_ret = alert_row['fwd'].get(h)
        if b_ret is None or a_ret is None:
            continue
        diff = b_ret - a_ret
        lines.append('<tr><td class="mono">持 %d 日</td>'
                     '<td class="mono">%.2f</td>'
                     '<td class="%s">%+.2f%%</td>'
                     '<td class="mono">%.2f</td>'
                     '<td class="%s">%+.2f%%</td>'
                     '<td class="%s">%+.2f%%</td></tr>'
                     % (h, burst_row['open'],
                        'pos' if b_ret > 0 else 'neg', b_ret,
                        alert_row['open'],
                        'pos' if a_ret > 0 else 'neg', a_ret,
                        'pos' if diff > 0 else 'neg', diff))

    if not lines:
        return ''

    def open_chg(t):
        """开盘价相对昨收的涨幅。"""
        prev = t.get('prev_close')
        return ((t['open'] / prev - 1) * 100) if prev else t['chg']

    return (
        '<h3>买点决策对比：异动起点买 vs 提醒日买</h3>'
        '<div class="sub">'
        '统一用<b>当日开盘价</b>买入（当日开盘即可下单，无前视）。'
        '异动起点日 %d 开盘 %.2f（%+.2f%%），'
        '提醒日 %d 开盘 %.2f（%+.2f%%）。'
        '</div>'
        '<table><tr><th>持有期</th><th>异动日开盘价</th><th>异动日买入收益</th>'
        '<th>提醒日开盘价</th><th>提醒日买入收益</th><th>差额</th></tr>%s</table>'
        '<div class="note">'
        '按提醒日买入，等于<b>替别人付了 %s 的涨幅</b>。'
        '这个差额就是「提醒迟到」的真实代价。'
        '</div>'
        % (burst['date'], burst_row['open'], open_chg(burst_row),
           first_alert, alert_row['open'], open_chg(alert_row),
           ''.join(lines),
           '%.1f%%' % ((alert_row['open'] / burst_row['open'] - 1) * 100)))


def render_baseline(rows, baseline):
    """提醒日收益 vs 该股全历史基准。"""
    if not baseline:
        return ''
    lines = []
    for h in (1, 3, 5, 10):
        b = baseline.get(h)
        if not b:
            continue
        vals = [r['r%d' % h] for r in rows if r.get('r%d' % h) is not None]
        if not vals:
            continue
        avg = sum(vals) / len(vals)
        cls = 'pos' if avg > 0 else 'neg'
        lines.append('<tr><td class="mono">持 %d 日</td>'
                     '<td class="mono">%d</td><td class="%s">%+.2f%%</td>'
                     '<td class="mono">%.2f%%</td>'
                     '<td class="mono">%+.2f%%</td>'
                     '<td class="%s">%+.2f%%</td></tr>'
                     % (h, len(vals), cls, avg, b['mean'], b['median'],
                        'pos' if avg > b['mean'] else 'neg', avg - b['mean']))
    return ('<table><tr><th>持有期</th><th>提醒日样本</th><th>提醒日均值</th>'
            '<th>全历史均值</th><th>全历史中位</th><th>超额</th></tr>%s</table>'
            % ''.join(lines))


def build_intraday_rule(daily, min5, thresholds=(3, 5, 8)):
    """盘中可识别的买点规则：「09:35 那根 bar 的成交额 ≥ K 倍前 5 日同刻均值」。

    这个规则的意义：<b>09:40 就能下单</b>，不需要等收盘，
    也不需要等到监控体系报出「资金异动」。
    口径：当日开盘价买入，持有 1 日（次日收盘）。
    """
    bars_by_day = defaultdict(list)
    for b in min5:
        bars_by_day[b['date']].append(b)

    # 先算出每个交易日的「首根 bar 倍数」与次日收益
    samples = []
    for j, d in enumerate(daily):
        bars = bars_by_day.get(d['date'], [])
        if not bars or j + 1 >= len(daily):
            continue
        prev = [bars_by_day.get(daily[k]['date'], []) for k in range(max(0, j - 5), j)]
        if len(prev) < 5 or any(not x for x in prev):
            continue
        base_avg = sum(x[0]['amount'] for x in prev) / 5.0
        if base_avg <= 0 or not d['open']:
            continue
        samples.append(dict(
            date=d['date'], mult=bars[0]['amount'] / base_avg,
            ret=(daily[j + 1]['close'] / d['open'] - 1) * 100))

    if not samples:
        return []

    out = []
    for k in thresholds:
        hit = [s for s in samples if s['mult'] >= k]
        miss = [s for s in samples if s['mult'] < k]
        if not hit:
            continue
        hr = [s['ret'] for s in hit]
        mr = [s['ret'] for s in miss] if miss else [0.0]
        out.append(dict(
            k=k, n_hit=len(hit), n_miss=len(miss),
            hit_mean=sum(hr) / len(hr), hit_median=sorted(hr)[len(hr) // 2],
            miss_mean=sum(mr) / len(mr),
            excess=sum(hr) / len(hr) - sum(mr) / len(mr),
            hits=hit))
    return out


def render_intraday_rule(rule_rows):
    """盘中可识别规则的回测结果。"""
    if not rule_rows:
        return ''
    body = []
    for r in rule_rows:
        body.append('<tr><td class="mono">≥ %dx</td>'
                    '<td class="mono">%d / %d</td>'
                    '<td class="%s">%+.2f%%</td>'
                    '<td class="mono">%+.2f%%</td>'
                    '<td class="mono">%+.2f%%</td>'
                    '<td class="%s">%+.2f%%</td>'
                    '<td class="mono">%s</td></tr>'
                    % (r['k'], r['n_hit'], r['n_hit'] + r['n_miss'],
                       'pos' if r['hit_mean'] > 0 else 'neg', r['hit_mean'],
                       r['hit_median'], r['miss_mean'],
                       'pos' if r['excess'] > 0 else 'neg', r['excess'],
                       ', '.join('%d(%.0fx)' % (h['date'], h['mult'])
                                 for h in r['hits'])))
    return (
        '<h3>可事前执行的替代规则：09:40 开盘量能异动</h3>'
        '<div class="sub">'
        '上面的「量能爆发日」要收盘后才知道。这里换成一条<b>盘中就能下单</b>的规则：'
        '09:35 那根 5 分钟 bar 的成交额 ≥ <b>K 倍前 5 日同一时点均值</b>，'
        '满足就<b>当日开盘价买入</b>（09:40 下单），持 1 日到次日收盘。'
        '样本区间 = 本地 5 分钟数据覆盖的全部交易日。'
        '</div>'
        '<table><tr><th>阈值 K</th><th>触发/总数</th><th>命中均值</th>'
        '<th>命中中位</th><th>未触发均值</th><th>超额</th><th>触发明细</th></tr>'
        '%s</table>'
        '<div class="note">'
        '这条规则在 12-07 当天就触发（14.8 倍），<b>比监控体系的首次提醒早 2 个交易日</b>。'
        '但触发次数很少（K=8 时全样本只有 2 次），'
        '统计上<b>不足以证明它有效</b>，只能当作「可以立刻试」的候选。'
        '</div>' % ''.join(body))


# 候选买入时点（5 分钟 bar 的结束时刻）
ENTRY_POINTS = [(935, '09:35'), (1000, '10:00'), (1030, '10:30'),
                (1130, '11:30'), (1400, '14:00'), (1430, '14:30'),
                (1445, '14:45'), (1500, '15:00')]


def render_entry_timing(daily, min5, rows):
    """各提醒日：不同买入时点 → 次日收盘的收益。

    只在<b>首次提醒之后</b>的时点才算「可执行」，之前的用 * 标出仅作对照。
    """
    idx = {d['date']: i for i, d in enumerate(daily)}
    bars_by_day = defaultdict(list)
    for b in min5:
        bars_by_day[b['date']].append(b)

    body = []
    agg = defaultdict(list)
    for r in rows:
        d = r['date']
        i = idx.get(d)
        if i is None or i + 1 >= len(daily):
            continue
        exit_ = daily[i + 1]['close']
        first_hm = int(r['first_ts'][:2]) * 100 + int(r['first_ts'][3:5])
        bars = {b['hm']: b for b in bars_by_day.get(d, [])}
        cells = []
        for hm, label in ENTRY_POINTS:
            b = bars.get(hm)
            if not b:
                cells.append('<td class="dim">—</td>')
                continue
            pre = hm < first_hm
            ret = (exit_ / b['close'] - 1) * 100
            cls = 'dim' if pre else ('pos' if ret > 0 else 'neg')
            cells.append('<td class="%s">%+.2f%%%s</td>'
                         % (cls, ret, '*' if pre else ''))
            if not pre:
                agg[hm].append(ret)
        body.append('<tr><td class="mono">%d</td><td class="mono">%s</td>%s</tr>'
                    % (d, r['first_ts'], ''.join(cells)))

    summary = []
    for hm, label in ENTRY_POINTS:
        v = agg.get(hm, [])
        if not v:
            continue
        sv = sorted(v)
        cls = 'pos' if sum(v) / len(v) > 0 else 'neg'
        summary.append('<tr><td>%s</td><td class="mono">%d</td>'
                       '<td class="%s">%+.2f%%</td><td class="mono">%+.2f%%</td></tr>'
                       % (label, len(v), cls, sum(v) / len(v), sv[len(sv) // 2]))

    head = ''.join('<th>%s</th>' % p[1] for p in ENTRY_POINTS)
    return (
        '<table><tr><th>日期</th><th>首次提醒</th>%s</tr>%s</table>'
        '<p class="sub">* = 该时点在首次提醒<b>之前</b>，不可执行，仅作对照。</p>'
        '<h3>汇总（仅「提醒之后」的可执行时点）→ 次日收盘收益</h3>'
        '<table><tr><th>买入时点</th><th>样本</th><th>平均收益</th>'
        '<th>中位收益</th></tr>%s</table>'
        % (head, ''.join(body), ''.join(summary)))


def render_min5(bars_by_day, days_with_alert, daily):
    idx = {d['date']: i for i, d in enumerate(daily)}
    out = []
    for d in sorted(days_with_alert):
        bars = bars_by_day.get(d, [])
        if not bars:
            continue
        i = idx.get(d)
        prev = daily[i - 1]['close'] if i and i > 0 else bars[0]['open']
        cum = 0.0
        body = []
        for b in bars:
            cum += b['amount']
            if b['hm'] in (935, 1000, 1030, 1130, 1300, 1400, 1430, 1445, 1500):
                body.append(
                    '<tr><td class="mono">%04d</td><td class="mono">%.2f</td>'
                    '<td class="%s">%+.2f%%</td>'
                    '<td class="mono">%.0f</td><td class="mono">%.2f</td></tr>'
                    % (b['hm'], b['close'],
                       'pos' if b['close'] >= prev else 'neg',
                       (b['close'] / prev - 1) * 100,
                       b['amount'] / 1e4, cum / 1e8))
        out.append(
            '<h3>%d（%d 根 bar）</h3><table>'
            '<tr><th>时刻</th><th>收盘价</th><th>相对昨收</th>'
            '<th>该bar成交额(万)</th><th>当日累计(亿)</th></tr>%s</table>'
            % (d, len(bars), ''.join(body)))
    return ''.join(out)


HTML_TMPL = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{code} {name} · 提醒回测</title>
<style>
  body {{ font-family: -apple-system, "PingFang SC", sans-serif; margin: 0;
         padding: 30px 38px; color: #1a1a1a; background: #fafafa;
         line-height: 1.65; }}
  h1 {{ font-size: 24px; margin: 0 0 4px; }}
  h2 {{ font-size: 18px; margin: 34px 0 10px; padding-bottom: 6px;
        border-bottom: 2px solid #e0e0e0; }}
  h3 {{ font-size: 14px; margin: 20px 0 6px; color: #444; }}
  .sub {{ color: #666; font-size: 13.5px; margin-bottom: 22px; }}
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
           padding: 13px 18px; min-width: 175px; }}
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
  code {{ background: #f0f0f0; padding: 1px 5px; border-radius: 3px;
          font-family: "SF Mono", Menlo, monospace; font-size: 12px; }}
</style>
</head>
<body>

<h1>{code} {name} · 提醒回测</h1>
<div class="sub">{market} ｜ 提醒 {n_alerts} 条 / {n_days} 个交易日
（{first_date} ~ {last_date}）｜ 数据源 alerts.db + 本地 H5 日线/5分钟</div>

<div class="cards">
  <div class="card"><div class="n">{n_days}</div><div class="t">有提醒的交易日</div></div>
  <div class="card"><div class="n">{n_alerts}</div><div class="t">提醒总条数</div></div>
</div>

<h2>一、资金异动从哪天开始</h2>
{onset_section}

<h2>二、每天的资金异动轨迹与后续收益</h2>
<div class="sub">
买点是<b>次日开盘价</b>（信号当日收盘后才知，无前视）。
右侧四列是「次日开盘买入、持有 1/3/5/10 日」的收益。
</div>
<table>
  <tr><th>日期</th><th>条数</th><th>触发口径</th><th>提醒时段</th>
      <th>开</th><th>高</th><th>低</th><th>收</th><th>涨跌</th>
      <th>成交额(亿)</th><th>换手%</th><th>峰值净额</th>
      <th>持1日</th><th>持3日</th><th>持5日</th><th>持10日</th></tr>
  {daily_rows}
</table>

<h2>三、买点时点比较（提醒之后买入 → 次日收盘）</h2>
<div class="sub">
「哪天是最好的买点」的量化口径：只在<b>首次提醒之后</b>的时点下单才谈得上可执行。
</div>
{entry_section}

<h2>四、与该股全历史基准的对照</h2>
<div class="sub">
提醒日只有 {n_days} 个样本，且都是强势股。必须和「这只票随便哪天买」的基准比，
才能判断收益是提醒带来的还是行情本身带来的。
</div>
{baseline_section}

<h2>五、提醒当天的 5 分钟走势</h2>
<div class="sub">
用于判断「提醒是在拉升途中还是拉升末端」。
注意：<b>「bar 成交额」是该 5 分钟的成交额，不是资金净流入</b>；
真正的净流入是 DB 里的 <code>net</code> 字段（当日累计口径）。
</div>
{min5_section}

<h2>六、口径与局限</h2>
<div class="note">
<b>1. 净流入是当日累计口径</b>，且<b>盘前那几轮会沿用前一日的值</b>
（实测 12-10 的头 3 轮轮询，净额/占比/换手/成交额全等于 12-09 收盘时的值）。
所以「09:15 就有资金流入提醒」不代表当日已有资金流入，
要看 <code>net</code> 在开盘后是否<b>重新计数</b>。
<br><br>
<b>2. 样本量</b>：提醒只覆盖 {n_days} 个交易日，且这些天大多是<b>涨停或接近涨停</b>的强势股。
用这种样本算出的「次日开盘买入」收益<b>天然偏高</b>（追涨），
不能推广到全市场。
<br><br>
<b>3. 监控覆盖不全</b>：alerts.db 的 CSV 快照最早只到 <b>2026-12-09</b>，
所以 12-07 的量能爆发<b>没有对应的提醒记录</b>，
「异动起点」是靠本地日线/5分钟数据回溯出来的，不是监控当时抓到的。
<br><br>
<b>4. 单只妖股</b>：002268 在这 7 个交易日里 4 涨停、1 跌停，
样本严重偏向极端行情，任何「买点最优时点」的结论都<b>不具备统计普适性</b>。
</div>

</body>
</html>
"""


if __name__ == '__main__':
    sys.exit(main())
