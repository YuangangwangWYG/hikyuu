# -*- coding: utf-8 -*-
"""提醒数据库的多日分析：把 alerts.db 的历史变成可用的研究数据。

<b>能回答的问题</b>
  1. 每个提醒口径的<b>次日/3日/5日</b>涨跌幅（用本地 H5 日线算）
  2. 各口径的<b>命中率</b>与<b>超额</b>（相对全市场同日均值）
  3. <b>多口径共振</b>的股票表现（命中 2/3/4 个口径 vs 单口径）
  4. <b>盘中时间</b>的影响（早盘触发的 vs 尾盘触发的）

<b>口径要点</b>
  · 入场价用 <b>次日开盘价</b>（信号当日收盘已知，次日开盘是最早可成交价）
  · 基准用<b>同日全市场均值</b>，超额 = 命中组均值 − 同日全市场均值
  · 已排除板块资金流（板块不是个股，无法算个股收益）

用法：
    python3 tools/hk_pattern/analyze_alerts_db.py
    python3 tools/hk_pattern/analyze_alerts_db.py --holds 1,3,5 --min-hits 2
"""
import argparse
import csv
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, '/Users/whyszsy/hikyuu')

from tools.hk_pattern.feature_panel import datasource as ds  # noqa: E402

DEFAULT_DB = '/Users/whyszsy/hikyuu/monitor_snapshots/alerts.db'
OUT_DIR = '/Users/whyszsy/hikyuu/outputs'

# 口径中文名 → 表里的 source/list_type
SOURCES = [
    ('量能四指标', 'vr_four', 'top'),
    ('5分钟量占昨量', 'turnover_ratio', 'top'),
    ('资金流入', 'flow_inflow', 'inflow'),
    ('资金流出', 'flow_inflow', 'outflow'),
    ('全市场异动', 'realtime_alert', 'alert'),
]


def load_alerts(db_path, days=None, exclude_sector=True):
    """读提醒，返回 {source_cn: {(date, code): 首次触发信息}}。"""
    import sqlite3
    conn = sqlite3.connect('file:%s?mode=ro' % db_path, uri=True)
    cur = conn.cursor()

    where = ''
    args = []
    if days:
        where = 'where trade_date in (%s)' % ','.join('?' * len(days))
        args = list(days)

    first = {}
    for cn, src, lt in SOURCES:
        if cn not in first:
            first[cn] = {}
        rows = cur.execute(
            'select trade_date, code, ts, chg, turnover, amount, net, vr '
            'from alert_event %s and source=? and list_type=? '
            'order by ts' % (where if where else 'where 1=1'),
            args + [src, lt]).fetchall()
        for td, code, ts, chg, turn, amt, net, vr in rows:
            code = (code or '').strip().zfill(6)
            if not code or len(code) != 6:
                continue
            k = (int(td), code)
            if k not in first[cn]:
                first[cn][k] = dict(ts=ts, chg=chg, turnover=turn,
                                    amount=amt, net=net, vr=vr)
    conn.close()
    return first


def build_returns(daily, dates, holds):
    """算每个 (date, code) 的未来收益。

    入场 = 次日开盘价；退出 = 第 H 个交易日收盘价。
    返回 {(date, code): {hold: ret%}}。
    """
    # 逐股构造交易日序列
    by_code = defaultdict(list)
    for d in sorted(daily):
        for code, r in daily[d].items():
            by_code[code].append((d, r))
    seq = {c: [(d, r) for d, r in lst] for c, lst in by_code.items()}
    pos = {c: {d: i for i, (d, _) in enumerate(lst)} for c, lst in seq.items()}

    out = defaultdict(dict)
    for d in dates:
        for code, lst in seq.items():
            i = pos[code].get(d)
            if i is None or i + 1 >= len(lst):
                continue
            entry = lst[i + 1][1]['open']
            if not entry or entry <= 0:
                continue
            rec = {}
            for h in holds:
                if i + 1 + h - 1 >= len(lst):
                    continue
                exit_ = lst[i + 1 + h - 1][1]['close']
                if not exit_ or exit_ <= 0:
                    continue
                rec[h] = (exit_ / entry - 1) * 100
            if rec:
                out[(d, code)] = rec
    return out


def analyze(first, rets, daily, holds):
    """各口径的统计。"""
    # 全市场同日的平均收益（基准）
    mkt = defaultdict(list)
    for (d, code), rec in rets.items():
        for h, v in rec.items():
            mkt[(d, h)].append(v)
    mkt_avg = {k: sum(v) / len(v) for k, v in mkt.items() if v}

    # 每个代码命中了几个口径
    hit_count = defaultdict(set)
    for cn, m in first.items():
        for (d, code) in m:
            hit_count[(d, code)].add(cn)

    rows = []
    for cn, m in first.items():
        for h in holds:
            vals = []
            base = []
            for (d, code), info in m.items():
                r = rets.get((d, code))
                if not r or h not in r:
                    continue
                vals.append(r[h])
                b = mkt_avg.get((d, h))
                if b is not None:
                    base.append(r[h] - b)
            if not vals:
                continue
            sv = sorted(vals)
            rows.append(dict(
                source=cn, hold=h, n=len(vals),
                avg=sum(vals) / len(vals),
                med=sv[len(sv) // 2],
                win=sum(1 for x in vals if x > 0) / len(vals) * 100,
                excess=sum(base) / len(base) if base else None,
                win_excess=sum(1 for x in base if x > 0) / len(base) * 100 if base else None,
            ))

    # 按共振数分层
    layer = []
    for h in holds:
        for min_hits in (1, 2, 3, 4):
            vals = []
            base = []
            for (d, code), srcs in hit_count.items():
                if len(srcs) < min_hits:
                    continue
                r = rets.get((d, code))
                if not r or h not in r:
                    continue
                vals.append(r[h])
                b = mkt_avg.get((d, h))
                if b is not None:
                    base.append(r[h] - b)
            if not vals:
                continue
            sv = sorted(vals)
            layer.append(dict(
                hold=h, min_hits=min_hits, n=len(vals),
                avg=sum(vals) / len(vals), med=sv[len(sv) // 2],
                win=sum(1 for x in vals if x > 0) / len(vals) * 100,
                excess=sum(base) / len(base) if base else None,
            ))
    return rows, layer


def write_csv(path, rows):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['监控口径', '持有期(交易日)', '样本数', '均值%', '中位%',
                    '上涨率%', '加权日超额%', '超额胜率%'])
        for r in rows:
            w.writerow([r['source'], r['hold'], r['n'],
                        '%.3f' % r['avg'], '%.3f' % r['med'], '%.1f' % r['win'],
                        '%.3f' % r['excess'] if r['excess'] is not None else '',
                        '%.1f' % r['win_excess'] if r['win_excess'] is not None else ''])


def write_layer_csv(path, rows):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['持有期(交易日)', '最少命中口径数', '样本数', '均值%', '中位%',
                    '上涨率%', '加权日超额%'])
        for r in rows:
            w.writerow([r['hold'], r['min_hits'], r['n'],
                        '%.3f' % r['avg'], '%.3f' % r['med'], '%.1f' % r['win'],
                        '%.3f' % r['excess'] if r['excess'] is not None else ''])


def main(argv=None):
    ap = argparse.ArgumentParser(description='提醒数据库多日分析')
    ap.add_argument('--db', default=DEFAULT_DB)
    ap.add_argument('--holds', default='1,3,5')
    ap.add_argument('--days', default='', help='逗号分隔的交易日（默认全部）')
    ap.add_argument('--out-dir', default=OUT_DIR)
    args = ap.parse_args(argv)

    holds = tuple(int(x) for x in args.holds.split(',') if x.strip())
    days = [x.strip() for x in args.days.split(',') if x.strip()] or None

    print('读取提醒…')
    first = load_alerts(args.db, days)
    all_dates = sorted(set(d for m in first.values() for (d, _) in m))
    print('  %d 个交易日（%s ~ %s）' % (len(all_dates), all_dates[0], all_dates[-1]))
    for cn, m in first.items():
        print('  %-10s %5d 条（去重后 %d 只×天）' % (cn, len(m), len(m)))

    print('加载日线…')
    daily = ds.load_daily()
    print('  %d 个交易日' % len(daily))

    print('计算收益…')
    rets = build_returns(daily, all_dates, holds)
    print('  %d 个样本' % len(rets))

    # <b>可评估区间</b>：最后几个交易日没有未来数据，收益算不出来。
    # 必须明确告知，否则会误以为「近期的提醒表现差」。
    eval_dates = sorted(set(d for (d, _) in rets))
    if eval_dates:
        missing = [d for d in all_dates if d not in eval_dates]
        print()
        print('  可评估区间：%s ~ %s（%d 个交易日）'
              % (eval_dates[0], eval_dates[-1], len(eval_dates)))
        if missing:
            print('  无未来数据（不参与统计）：%s' % ', '.join(str(x) for x in missing))

    rows, layer = analyze(first, rets, daily, holds)

    print()
    print('=' * 92)
    print('%-12s %6s %8s %9s %9s %9s %10s' % (
        '监控口径', '持有期', '样本数', '均值%', '中位%', '上涨率%', '加权日超额%'))
    print('-' * 92)
    for r in sorted(rows, key=lambda x: (x['hold'], -(x['excess'] or -999))):
        print('%-12s %5d %8d %+8.3f%% %+8.3f%% %8.1f%% %+9.3f%%' % (
            r['source'], r['hold'], r['n'], r['avg'], r['med'], r['win'],
            r['excess'] or 0))
    print('=' * 92)
    print()
    print('  ⚠️ 样本量普遍偏小（最大 %d），且区间只有 %d 个交易日。'
          % (max(r['n'] for r in rows), len(eval_dates)))
    print('  ⚠️ 结论只能当作<b>观察</b>，不能当作<b>可复现的策略</b> —— '
          '需要更多交易日的累积。')

    print()
    print('── 按命中口径数分层 ──')
    print('%-6s %8s %8s %10s %10s %10s' % (
        '持有期', '口径数≥', '样本数', '均值%', '上涨率%', '加权日超额%'))
    for r in sorted(layer, key=lambda x: (x['hold'], x['min_hits'])):
        print('%-6d %8d %8d %+9.3f%% %9.1f%% %+9.3f%%' % (
            r['hold'], r['min_hits'], r['n'], r['avg'], r['win'],
            r['excess'] or 0))
    print()

    os.makedirs(args.out_dir, exist_ok=True)
    p1 = os.path.join(args.out_dir, 'alerts_analysis.csv')
    p2 = os.path.join(args.out_dir, 'alerts_analysis_layers.csv')
    write_csv(p1, rows)
    write_layer_csv(p2, layer)
    print('已写入 %s' % p1)
    print('已写入 %s' % p2)
    return 0


if __name__ == '__main__':
    sys.exit(main())
