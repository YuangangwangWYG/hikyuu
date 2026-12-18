# -*- coding: utf-8 -*-
"""单只股票的「监控信号」回测：买点在哪天 + 监控到底报没报。

与 <code>backtest_stock_alerts.py</code> 的区别：
那个脚本只分析 <b>alerts.db 里已有的提醒</b>；
本脚本补上「<b>监控看到了但没报警</b>」的那部分 ——

<b>为什么会漏报</b>：<code>monitor_realtime.py</code> 的异动检测
（<code>detect_alerts()</code>）在满足「量比/净流入/涨幅/换手 ≥2 条」之后，
还要按<b>净流入降序取前 15</b>。所以一只当天<b>所有条件都满足</b>、
但净流入排不到前 15 的股票，<b>一条提醒都不会落库</b>，
监控日志里只留一行榜单快照，事后无从得知它曾经被系统「看见」过。

本脚本的做法：
  1. 扫描 <code>monitor_snapshots/realtime/*.csv</code>（全市场快照，含未入榜的票）
     找出该股<b>出现在快照里</b>的所有时点 —— 即「系统看见过它」
  2. 用同一套判据（<code>detect_alerts</code>，去掉 top 截断）重算，
     给出它在<b>无 top 限制</b>时的真实命中排名
  3. 给出「当天不同买入时点」的后续收益，并和该股全历史基准对照

用法：
    python3 tools/hk_pattern/backtest_stock_signals.py --code 300050
    python3 tools/hk_pattern/backtest_stock_signals.py --code 300050 --market sz
"""
import argparse
import csv
import glob
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from backtest_stock_alerts import (load_alerts, load_daily,  # noqa: E402
                                   load_min5)

SNAP_DIR = '/Users/whyszsy/hikyuu/monitor_snapshots'
DEFAULT_DB = os.path.join(SNAP_DIR, 'alerts.db')

# 买入时点（5 分钟 bar 的结束时刻）
ENTRY_POINTS = [(935, '09:35'), (1000, '10:00'), (1030, '10:30'),
                (1130, '11:30'), (1400, '14:00'), (1430, '14:30'),
                (1445, '14:45'), (1500, '15:00')]


def num(v):
    try:
        return float(v) if v not in ('', '-', None) else None
    except (TypeError, ValueError):
        return None


def scan_snapshots(code, snap_dir=SNAP_DIR):
    """扫描 realtime 全市场快照，找出该股出现过的每一轮。

    <b>注意</b>：realtime 的 CSV 是<b>全市场快照</b>（不是提醒子集），
    所以「出现在 CSV 里」= 「系统那一刻看到了这只票」，
    <b>不等于</b>「触发了提醒」。
    """
    hits = []
    pattern = os.path.join(snap_dir, 'realtime', 'realtime_monitor_*.csv')
    for path in sorted(glob.glob(pattern)):
        with open(path, encoding='utf-8-sig') as f:
            for row in csv.DictReader(f):
                if (row.get('代码') or '').strip() != code:
                    continue
                hits.append(dict(
                    ts=(row.get('时间') or '').strip(),
                    path=os.path.basename(path),
                    name=row.get('名称'), board=row.get('板块'),
                    price=num(row.get('现价')), chg=num(row.get('涨跌幅%')),
                    amount=num(row.get('成交额(亿)')),
                    turnover=num(row.get('换手%')),
                    turn_prog=num(row.get('换手进度%')),
                    vr=num(row.get('量比(分时口径)')),
                    prog=num(row.get('量能进度%')),
                    net_wan=num(row.get('全单净额(万)')),
                    net_ratio=num(row.get('净额占成交额%')),
                ))
    # 同一轮可能有重复行（快照被写了两次），按 (ts, code) 去重
    seen = set()
    out = []
    for h in hits:
        key = (h['ts'], code)
        if key in seen:
            continue
        seen.add(key)
        out.append(h)
    return out


def rescan_alerts(csv_path, code, top=15):
    """用快照重算 detect_alerts，返回 (命中列表, 该股的无 top 排名)。

    判据与 <code>monitor_realtime.detect_alerts</code> 完全一致
    （量比 ≥1.5 / 净流入 ≥5e7 且 > 全市场均值×20 / 涨幅 ≥3% / 换手 ≥5%，满足 ≥2 条）。

    <b>注意排名口径</b>：落盘的 CSV 只是<b>三榜并集</b>（净流入/净流出/换手），
    而生产环境的 <code>detect_alerts()</code> 跑的是<b>全市场</b>。
    所以这里算出的排名是<b>下界</b>（真实全市场排名只会更靠后），
    真正的判定依据是「该股净额 vs 实际落库的第 15 名净额」。
    """
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from monitor_realtime import detect_alerts

    rows = []
    with open(csv_path, encoding='utf-8-sig') as f:
        for r in csv.DictReader(f):
            rows.append(dict(
                code=(r.get('代码') or '').strip(),
                name=r.get('名称'), board=r.get('板块'),
                price=num(r.get('现价')), chg=num(r.get('涨跌幅%')),
                amount=(num(r.get('成交额(亿)')) or 0) * 1e8,
                turnover=num(r.get('换手%')), vr=num(r.get('量比(分时口径)')),
                net=(num(r.get('全单净额(万)')) or 0) * 1e4))
    dedup = {}
    for r in rows:
        dedup[r['code']] = r
    rows = list(dedup.values())
    if not rows:
        return [], None, 0

    hit_all = detect_alerts(rows, 1.5, 5e7, 3.0, 5.0, top=999)
    hit_top = detect_alerts(rows, 1.5, 5e7, 3.0, 5.0, top=top)

    rank = None
    reasons = None
    for i, r in enumerate(hit_all):
        if r['code'] == code:
            rank = i + 1
            reasons = r.get('alert_reasons')
            break
    return hit_top, dict(rank=rank, reasons=reasons, n_hit=len(hit_all),
                         mkt_avg=sum(x['net'] for x in rows) / len(rows))


def db_cutoff(db_path, ts, code):
    """从 alerts.db 取该轮实际落库的第 15 名净额（真实截断线）。

    这是判定「是否被 top 截断」的<b>决定性证据</b>：
    该股净额 &lt; 第 15 名净额 ⇒ 必然被截断（无论全市场排名如何）。
    """
    import sqlite3
    conn = sqlite3.connect('file:%s?mode=ro' % db_path, uri=True)
    rows = conn.execute(
        'select code, name, net from alert_event where ts=? '
        'and source=\'realtime_alert\' and list_type=\'alert\' order by rank',
        (ts,)).fetchall()
    conn.close()
    if not rows:
        return None
    cutoff = rows[-1]
    me = next((r for r in rows if r[0] == code), None)
    return dict(n=len(rows), cutoff_code=cutoff[0], cutoff_name=cutoff[1],
                cutoff_net=cutoff[2], landed=bool(me))


def entry_timing(daily, min5, days):
    """各时点买入 → 次日收盘的收益。

    「哪一天/哪个时点是买点」的量化口径：
      · <b>当日开盘买入</b>（开盘即可下单，无前视）
      · <b>盘中时点买入</b>（需盯盘，但当日可知）
    """
    idx = {d['date']: i for i, d in enumerate(daily)}
    bars_by_day = defaultdict(list)
    for b in min5:
        bars_by_day[b['date']].append(b)

    rows = []
    for d in days:
        i = idx.get(d)
        if i is None or i + 1 >= len(daily):
            continue
        exit_ = daily[i + 1]['close']
        bars = {b['hm']: b for b in bars_by_day.get(d, [])}
        rec = dict(date=d, open=daily[i]['open'],
                   next_close=exit_,
                   open_ret=(exit_ / daily[i]['open'] - 1) * 100)
        for hm, label in ENTRY_POINTS:
            b = bars.get(hm)
            if b:
                rec[label] = (exit_ / b['close'] - 1) * 100
        rows.append(rec)
    return rows


def baseline(daily, holds=(1, 3, 5, 10)):
    """全历史基准：任意一天「当日开盘买入」的持有收益分布。"""
    out = {}
    for h in holds:
        vals = []
        for i in range(len(daily) - h):
            if daily[i]['open']:
                vals.append((daily[i + h]['close'] / daily[i]['open'] - 1) * 100)
        if not vals:
            continue
        sv = sorted(vals)
        out[h] = dict(n=len(vals), mean=sum(vals) / len(vals),
                      median=sv[len(sv) // 2],
                      win=sum(1 for v in vals if v > 0) / len(vals) * 100)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description='单股监控信号回测')
    ap.add_argument('--code', default='300050')
    ap.add_argument('--market', default='sz')
    ap.add_argument('--db', default=DEFAULT_DB)
    ap.add_argument('--snap-dir', default=SNAP_DIR)
    ap.add_argument('--lookback', type=int, default=45,
                    help='回看多少个交易日')
    args = ap.parse_args(argv)

    daily = load_daily(args.code, args.market)
    min5 = load_min5(args.code, args.market)
    alerts = load_alerts(args.db, args.code)
    snaps = scan_snapshots(args.code, args.snap_dir)
    base = baseline(daily)

    name = ''
    if alerts:
        name = alerts[0]['name']
    elif snaps:
        name = snaps[0]['name']

    n = len(daily)
    lo = max(0, n - args.lookback)
    idx = {d['date']: i for i, d in enumerate(daily)}

    print('=' * 100)
    print('%s %s（%s）' % (args.code, name, args.market))
    print('日线 %d 根（%d ~ %d）｜ 5 分钟 %d 根 ｜ alerts.db 提醒 %d 条 ｜ '
          '快照中被看到 %d 次'
          % (n, daily[0]['date'], daily[-1]['date'], len(min5),
             len(alerts), len(snaps)))
    print('=' * 100)

    # ---------------- 一、走势回顾 ----------------
    print()
    print('【一】近 %d 个交易日走势（开盘买入 → 持有 k 日）' % (n - lo))
    print('%-10s %7s %8s %8s %9s %8s %8s %8s %8s'
          % ('日期', '开盘', '收盘', '涨跌%', '成交额(亿)', '量能x',
             '持1日', '持3日', '持5日'))
    for j in range(lo, n):
        d = daily[j]
        prev = daily[j - 1]['close'] if j > 0 else d['open']
        win = [x['amount'] for x in daily[max(0, j - 20):j]]
        avg = sum(win) / len(win) if win else 0
        fwd = []
        for h in (1, 3, 5):
            k = j + h
            fwd.append('%+.1f%%' % ((daily[k]['close'] / d['open'] - 1) * 100)
                       if k < n and d['open'] else '  -  ')
        print('%-10d %7.2f %8.2f %+8.2f%% %9.2f %8s %8s %8s %8s'
              % (d['date'], d['open'], d['close'],
                 (d['close'] / prev - 1) * 100, d['amount'] / 1e8,
                 ('%.1fx' % (d['amount'] / avg)) if avg else '-',
                 fwd[0], fwd[1], fwd[2]))

    # ---------------- 二、监控到底报没报 ----------------
    print()
    print('【二】监控是否报出信号')
    if not alerts:
        print('  alerts.db 中无任何提醒。')
    else:
        for a in alerts:
            print('  %s %s %s rank=%s %s'
                  % (a['ts'], a['source'], a['list_type'], a['rank'], a['reason']))

    if not snaps:
        print('  realtime 全市场快照中也从未出现该股 —— '
              '监控体系完全没见过它（成交额太小或被过滤）。')
    else:
        by_day = defaultdict(list)
        for s in snaps:
            by_day[s['ts'][:10]].append(s)
        print()
        print('  realtime 快照中出现 %d 轮，分布：' % len(snaps))
        print('  %-12s %6s %10s %8s %8s %10s %10s'
              % ('日期', '轮次', '现价', '涨幅%', '量比', '净额(万)', '换手%'))
        for d in sorted(by_day):
            lst = by_day[d]
            s = lst[-1]
            print('  %-12s %6d %10.2f %+8.2f%% %8.2f %10.0f %10.2f'
                  % (d, len(lst), s['price'] or 0, s['chg'] or 0,
                     s['vr'] or 0, s['net_wan'] or 0, s['turnover'] or 0))

        # 重算 detect_alerts，定位漏报原因
        print()
        print('  重算 detect_alerts（判据：量比≥1.5 / 净流入≥5e7且>全市场均值×20 / '
              '涨幅≥3% / 换手≥5%，满足≥2条）：')
        for d in sorted(by_day):
            last = by_day[d][-1]
            csv_path = os.path.join(args.snap_dir, 'realtime', last['path'])
            _, info = rescan_alerts(csv_path, args.code)
            if not info:
                continue
            cut = db_cutoff(args.db, last['ts'], args.code)
            if info['rank'] is None:
                print('    %s  该股未满足≥2条判据（无命中）' % d)
                continue
            print('    %s  命中排名第 %d/%d，触发: %s'
                  % (d, info['rank'], info['n_hit'],
                     ' + '.join(info['reasons'] or [])))
            if cut:
                verdict = ('<b>本应落库</b>' if cut['landed']
                           else '<b>被 top=15 截断，漏报</b>')
                print('        实际落库第15名 %s %s 净额 %.0f万；'
                      '该股当轮净额 %.0f万 → %s'
                      % (cut['cutoff_code'], cut['cutoff_name'],
                         cut['cutoff_net'] / 1e4, (last['net_wan'] or 0),
                         verdict))

    # ---------------- 三、买点时点 ----------------
    # 关注日 = 监控快照里出现过的日 + 量能爆发日（成交额 ≥2 倍前 20 日均额）
    signal_days = {int(s['ts'][:10].replace('-', '')) for s in snaps}
    burst_days = set()
    for j in range(lo, n):
        win = [x['amount'] for x in daily[max(0, j - 20):j]]
        avg = sum(win) / len(win) if win else 0
        if avg and daily[j]['amount'] / avg >= 2:
            burst_days.add(daily[j]['date'])
    focus = sorted(signal_days | burst_days)
    focus = [x for x in focus if x in idx]

    print()
    print('【三】买点时点比较（当日各时点买入 → 次日收盘）')
    print('  关注日 = 监控快照出现过的日 ∪ 量能爆发日（成交额≥2倍20日均额）')
    rows = entry_timing(daily, min5, [int(x) for x in focus])
    for r in rows:
        cells = ''.join(
            '  %s %+7.2f%%' % (label, r[label])
            for hm, label in ENTRY_POINTS if label in r)
        tags = []
        if r['date'] in signal_days:
            tags.append('监控看到')
        if r['date'] in burst_days:
            tags.append('量能爆发')
        print('  %d  开盘买入 %+7.2f%%   |%s   %s'
              % (r['date'], r['open_ret'], cells,
                 ('[' + '+'.join(tags) + ']') if tags else ''))

    # ---------------- 四、基准对照 ----------------
    print()
    print('【四】该股全历史基准（任意一天当日开盘买入）')
    for h in (1, 3, 5, 10):
        b = base.get(h)
        if not b:
            continue
        print('  持%2d日: n=%d 均值%+.2f%% 中位%+.2f%% 胜率%.1f%%'
              % (h, b['n'], b['mean'], b['median'], b['win']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
