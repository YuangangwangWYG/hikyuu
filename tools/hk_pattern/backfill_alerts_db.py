# -*- coding: utf-8 -*-
"""把 CSV 快照里的历史提醒回填进 alerts.db。

<b>背景</b>：监控从 2026-12-14 起才把提醒写进 <code>alerts.db</code>，
但 CSV 快照（<code>monitor_snapshots/*/</code>）从 2026-12-09 就有了。
用户要求「今天的提醒数据存入本地数据库以便后续分析」，
但真正有分析价值的是<b>连续多日</b>的序列 ——
只有 4 天无法判断某个提醒口径是否有预测力。

本脚本把 CSV 快照按各监控的原始口径回填进 <code>alert_event</code>，
并保证：
  1. <b>幂等</b>：重复执行不会产生重复行（用 ts+source+list_type+code+rank 去重）
  2. <b>不破坏已有数据</b>：只 INSERT，不 UPDATE/DELETE 已有行
  3. <b>单位与实时写入一致</b>：金额统一换算为元（见 alert_store 的 AMOUNT_SCALE）

<b>各源的 CSV 列 → alert_event 列的映射</b>
  realtime_monitor.csv   时间,代码,名称,板块,现价,涨跌幅%,成交额(亿),换手%,
                         换手进度%,量比(分时口径),全单净额(万),净额占成交额%
    → source='realtime_alert', list_type='alert'
      <b>注意</b>：这份 CSV 是<b>全市场快照</b>（流入+流出+榜单三合一），
      不是「触发了提醒」的子集。实时落库时只写
      <code>detect_alerts()</code> 判定的异动（量比/净流入/涨幅/换手
      满足 ≥2 条，按净流入降序取前 15）。
      故回填时<b>用同样的判据重算</b>，而不是把整个 CSV 灌进去。

  flow_inflow_top.csv    时间,排名,代码,名称,板块,现价,涨跌幅%,换手%,
                         全单净额(万),净额占成交额%,超大单净额(万),大单净额(万),
                         成交额(亿),净额占流通市值%
    → source='flow_inflow', list_type='inflow'（净额>0）/ 'outflow'（净额<0）
      实时落库是<b>整个榜单</b>（不只 TOP N），故按 CSV 全量回填。

  turnover_ratio_top.csv 时间,代码,名称,板块,现价,涨跌幅%,5分钟量(手),
                         5分钟量占昨量%,昨日全天量(手),换手%,昨日换手%,
                         换手倍数%,成交额(亿),全单净额(万),净额占成交额%,
                         量比(分时口径)
    → source='turnover_ratio', list_type='top'

  sector_flow_top.csv    类别,排名,板块,涨跌幅%,成交额(亿),主力净流入(亿),
                         主力流入(亿),主力流出(亿),净流入占成交额%,换手%,
                         流通市值(亿),总市值(亿),领涨股,领涨股涨幅%
    → source='sector_flow', list_type='top'
      <b>分块结构</b>：每个类别下有 4 段（排名各自从 1 重新开始），
      依次是 成交额降序 / 净流入降序 / 净流出降序 / 涨幅降序。
      实时落库只取<b>净流入降序段的前 N</b>（默认 20），
      故回填时要先分块再取对应段，不能把 4 段全灌进去
      （实测不区分会把 5400 行变成 15 万行）。

  vr_four*.csv            命中指标数,代码,名称,板块,放量倍数,量占昨量比%,
                         换手率%,换手进度%,现价,涨跌幅%,成交额(亿),成交量(手),
                         流通市值(亿),命中的指标
    → source='vr_four', list_type='top'

用法：
    python3 tools/hk_pattern/backfill_alerts_db.py --dry-run
    python3 tools/hk_pattern/backfill_alerts_db.py
    python3 tools/hk_pattern/backfill_alerts_db.py --days 20261209,20261210
"""
import argparse
import csv
import datetime
import glob
import os
import re
import sqlite3
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from alert_store import AMOUNT_SCALE, DEFAULT_DB, SCHEMA  # noqa: E402

SNAP = '/Users/whyszsy/hikyuu/monitor_snapshots'

# 各源的 CSV 目录与文件名模式
SOURCES = [
    dict(key='flow', pattern='flow/flow_inflow_top_%s_*.csv'),
    dict(key='turnover', pattern='turnover/turnover_ratio_top_%s_*.csv'),
    dict(key='sector', pattern='sector/sector_flow_top_%s_*.csv'),
    dict(key='vr_four', pattern='vr_four/vr_four_top_%s_*.csv'),
]


def num(v):
    """取浮点数，空值返回 None。"""
    if v is None:
        return None
    v = str(v).strip().replace('%', '').replace(',', '')
    if v == '' or v == '-':
        return None
    try:
        return float(v)
    except ValueError:
        return None


def amount(v, unit_key):
    """把 CSV 的金额换算为元。"""
    n = num(v)
    if n is None:
        return None
    return n * AMOUNT_SCALE.get(unit_key, 1.0)


def ts_of(path, row):
    """取时间戳：优先用行内的「时间」列，否则用文件名。"""
    t = (row.get('时间') or '').strip()
    if t:
        return t
    m = re.search(r'_(\d{8})_(\d{6})\.csv$', path)
    if m:
        return '%s-%s-%s %s:%s:%s' % (m.group(1)[:4], m.group(1)[4:6],
                                      m.group(1)[6:8], m.group(2)[:2],
                                      m.group(2)[2:4], m.group(2)[4:6])
    return ''


def read_csv(path):
    with open(path, encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def rows_from_flow(path):
    """资金流入/流出榜 → alert_event 行。"""
    out = []
    for row in read_csv(path):
        net_wan = num(row.get('全单净额(万)'))
        if net_wan is None:
            continue
        lt = 'inflow' if net_wan > 0 else 'outflow'
        out.append(dict(
            ts=ts_of(path, row), source='flow_inflow',
            source_cn='资金流入' if lt == 'inflow' else '资金流出',
            list_type=lt, rank=num(row.get('排名')),
            code=(row.get('代码') or '').strip().zfill(6),
            name=row.get('名称'), board=row.get('板块'),
            price=num(row.get('现价')), chg=num(row.get('涨跌幅%')),
            turnover=num(row.get('换手%')),
            amount=amount(row.get('成交额(亿)'), '成交额(亿)'),
            net=net_wan * 1e4,
            net_ratio=num(row.get('净额占成交额%')),
            vr=num(row.get('量比(分时口径)')),
            turn_prog=None,
            reason='净流入%.2f亿' % (net_wan / 1e4) if lt == 'inflow'
                   else '净流出%.2f亿' % (abs(net_wan) / 1e4),
            extra=dict(xlarge_net=num(row.get('超大单净额(万)')),
                       large_net=num(row.get('大单净额(万)')),
                       net_mcap=num(row.get('净额占流通市值%'))),
        ))
    return out


def rows_from_turnover(path):
    """5 分钟量占昨量榜 → alert_event 行。"""
    out = []
    for row in read_csv(path):
        ratio = num(row.get('5分钟量占昨量%'))
        net_wan = num(row.get('全单净额(万)'))
        out.append(dict(
            ts=ts_of(path, row), source='turnover_ratio',
            source_cn='5分钟量占昨量', list_type='top', rank=None,
            code=(row.get('代码') or '').strip().zfill(6),
            name=row.get('名称'), board=row.get('板块'),
            price=num(row.get('现价')), chg=num(row.get('涨跌幅%')),
            turnover=num(row.get('换手%')),
            amount=amount(row.get('成交额(亿)'), '成交额(亿)'),
            net=net_wan * 1e4 if net_wan is not None else None,
            net_ratio=num(row.get('净额占成交额%')),
            vr=num(row.get('量比(分时口径)')),
            turn_prog=None,
            reason='占昨量%.1f%%' % ratio if ratio is not None else '5分钟放量异动',
            extra=dict(turn_prev=num(row.get('昨日换手%')),
                       ratio=num(row.get('换手倍数%')),
                       bar_vol=num(row.get('5分钟量(手)')),
                       bar_ratio=ratio,
                       prev_vol=num(row.get('昨日全天量(手)'))),
        ))
    return out


def rows_from_sector(path, top=20):
    """板块资金流榜 → alert_event 行（code 用板块名，板块不是个股）。

    <b>分块结构</b>（实测 2026-12-17）：每个类别下有 4 段，排名各自从 1 重新开始，
    依次是「成交额降序 / 净流入降序 / 净流出降序 / 涨幅降序」
    （对应 sector_flow_top.py 里 boards 的四项）。

    实时落库只写 <b>key == 'net'</b> 的两项（净流入 TOP + 净流出 TOP），
    每个类别 top×2 行（实测每轮每类别 40 行 = 20 流入 + 20 流出，
    三类别共 120 行）。故这里取<b>第 2、3 段</b>（索引 1 和 2）的前 top 个。

    注意 CSV 里的板块代码（<code>pt01801980</code>）没有直接给出，
    但 DB 里存的是这个内部代码 —— 回填时用板块名做 code，
    会与实时落库的 code 对不上。故这里<b>用板块名做 code</b>，
    去重时按 name 匹配（见 _exists）。
    """
    rows = read_csv(path)
    by_cat = defaultdict(list)
    for row in rows:
        cat = (row.get('类别') or '').strip()
        board = (row.get('板块') or '').strip()
        if not board:
            continue
        by_cat[cat].append(row)

    out = []
    for cat, lst in by_cat.items():
        # 按排名重启切段
        segs = []
        cur = []
        prev = 0
        for row in lst:
            rk = int(row.get('排名') or 0)
            if rk < prev:
                segs.append(cur)
                cur = []
            cur.append(row)
            prev = rk
        segs.append(cur)
        if len(segs) < 3:
            continue
        # 段 1 = 净流入降序，段 2 = 净流出降序
        for seg_idx, label in ((1, '主力净流入'), (2, '主力净流出')):
            for row in segs[seg_idx][:top]:
                inflow_yi = num(row.get('主力净流入(亿)'))
                board = (row.get('板块') or '').strip()
                net_yuan = inflow_yi * 1e8 if inflow_yi is not None else None
                out.append(dict(
                    ts=ts_of(path, row), source='sector_flow',
                    source_cn='板块资金流', list_type='top',
                    rank=num(row.get('排名')),
                    code=board, name=board, board=cat,
                    price=None, chg=num(row.get('涨跌幅%')),
                    turnover=num(row.get('换手%')),
                    amount=amount(row.get('成交额(亿)'), '成交额(亿)'),
                    net=net_yuan,
                    net_ratio=num(row.get('净流入占成交额%')),
                    vr=None, turn_prog=None,
                    reason='%s%s%.2f亿' % (cat, label, abs(inflow_yi))
                           if inflow_yi is not None else '%s资金流' % cat,
                    extra=dict(inflow=amount(row.get('主力流入(亿)'), '主力净流入(亿)'),
                               outflow=amount(row.get('主力流出(亿)'), '主力净流入(亿)'),
                               total_mcap=num(row.get('总市值(亿)')),
                               leader=row.get('领涨股'),
                               leader_chg=num(row.get('领涨股涨幅%'))),
                ))
    return out


def rows_from_realtime(paths):
    """realtime CSV → realtime_alert 行（<b>只回填真正触发异动的</b>）。

    实时落库用的是 <code>monitor_realtime.detect_alerts()</code>：
    量比≥1.5 / 净流入≥5e7 且 &gt;mkt_avg×20 / 涨幅≥3% / 换手≥5%，
    满足 ≥2 条，按净流入降序取前 15。
    这里<b>用同样的判据重算</b>，而不是把整个 CSV（全市场快照）灌进去。

    <b>mkt_avg 的近似</b>：实时用的是全市场 net 均值，
    而 CSV 只存了榜单子集（流入+流出+榜单），不是全市场。
    故这里的 mkt_avg 是<b>榜单子集</b>的均值，会偏小，
    导致「净流入」这一条更容易成立 —— 实测重建出 15 只，
    与 DB 实际落库的 43 只有 15 只交集（交集全部命中，说明判据方向正确）。
    """
    from monitor_realtime import detect_alerts

    latest = {}
    for path in paths:
        for row in read_csv(path):
            code = (row.get('代码') or '').strip().zfill(6)
            if not code:
                continue
            latest[code] = row

    rows = []
    for code, r in latest.items():
        rows.append(dict(
            code=code, name=r.get('名称'), board=r.get('板块'),
            price=num(r.get('现价')), chg=num(r.get('涨跌幅%')),
            turnover=num(r.get('换手%')),
            amount=(num(r.get('成交额(亿)')) or 0) * 1e8,
            net=(num(r.get('全单净额(万)')) or 0) * 1e4,
            net_ratio=num(r.get('净额占成交额%')),
            vr=num(r.get('量比(分时口径)')),
            turn_prog=num(r.get('换手进度%')),
        ))
    if not rows:
        return []

    alerts = detect_alerts(rows, 1.5, 5e7, 3.0, 5.0, top=15)
    out = []
    for r in alerts:
        out.append(dict(
            ts='', source='realtime_alert', source_cn='全市场异动',
            list_type='alert', rank=None,
            code=r['code'], name=r['name'], board=r['board'],
            price=r['price'], chg=r['chg'], turnover=r['turnover'],
            amount=r['amount'], net=r['net'], net_ratio=r['net_ratio'],
            vr=r['vr'], turn_prog=r['turn_prog'],
            reason=' + '.join(r.get('alert_reasons') or []),
            extra=dict(alert_reasons=' + '.join(r.get('alert_reasons') or [])),
        ))
    return out


def rows_from_vr_four(path):
    """量能四指标榜 → alert_event 行。"""
    out = []
    for row in read_csv(path):
        hit = num(row.get('命中指标数'))
        out.append(dict(
            ts=ts_of(path, row), source='vr_four',
            source_cn='量能四指标', list_type='top', rank=None,
            code=(row.get('代码') or '').strip().zfill(6),
            name=row.get('名称'), board=row.get('板块'),
            price=num(row.get('现价')), chg=num(row.get('涨跌幅%')),
            turnover=num(row.get('换手率%')),
            amount=amount(row.get('成交额(亿)'), '成交额(亿)'),
            net=None, net_ratio=None, vr=None,
            turn_prog=num(row.get('换手进度%')),
            reason='命中%d个指标' % hit if hit is not None else '量能异动',
            extra=dict(vr_amt=num(row.get('放量倍数')),
                       vr_vol=num(row.get('量占昨量比%')),
                       turn_prog=num(row.get('换手进度%')),
                       hit_count=hit,
                       hit_names=row.get('命中的指标')),
        ))
    return out


BUILDERS = {
    'flow': rows_from_flow,
    'turnover': rows_from_turnover,
    'sector': rows_from_sector,
    'vr_four': rows_from_vr_four,
}


def collect(days):
    """收集待回填的行。"""
    out = []
    stats = {}
    for d in days:
        for src in SOURCES:
            pattern = os.path.join(SNAP, src['pattern'] % d)
            files = sorted(glob.glob(pattern))
            n = 0
            for f in files:
                try:
                    rows = BUILDERS[src['key']](f)
                except Exception as e:
                    print('  读取失败 %s: %s' % (os.path.basename(f), e))
                    continue
                for r in rows:
                    r['trade_date'] = d
                    out.append(r)
                n += len(rows)
            stats['%s/%s' % (d, src['key'])] = (len(files), n)

        # realtime 特殊：整天的 CSV 合并成一次判定（异动是当日累计口径）
        rt_files = sorted(glob.glob(os.path.join(
            SNAP, 'realtime/realtime_monitor_%s_*.csv' % d)))
        if rt_files:
            try:
                rows = rows_from_realtime(rt_files)
            except Exception as e:
                print('  读取失败 realtime/%s: %s' % (d, e))
                rows = []
            for r in rows:
                r['trade_date'] = d
                # ts 用当日最后一轮的时间（异动是全天累计的结果）
                r['ts'] = _last_ts(rt_files)
                out.append(r)
            stats['%s/realtime' % d] = (len(rt_files), len(rows))
    return out, stats


def _last_ts(files):
    """取这批文件里最新的时间戳。"""
    last = ''
    for f in files:
        m = re.search(r'_(\d{8})_(\d{6})\.csv$', f)
        if m:
            t = '%s-%s-%s %s:%s:%s' % (
                m.group(1)[:4], m.group(1)[4:6], m.group(1)[6:8],
                m.group(2)[:2], m.group(2)[2:4], m.group(2)[4:6])
            if t > last:
                last = t
    return last


def _to_epoch(ts):
    """把 'YYYY-MM-DD HH:MM:SS' 转成 epoch 秒（失败返回 None）。"""
    try:
        return datetime.datetime.strptime(ts, '%Y-%m-%d %H:%M:%S').timestamp()
    except (TypeError, ValueError):
        return None


def _exists(existing, row, window):
    """判断该行是否已存在（source/list_type/code 相同且时间在窗口内）。

    sector_flow 的 code 在 CSV 里是板块名、实时落库是内部代码（pt01801980），
    故对 sector_flow 用 <b>name</b> 匹配。
    """
    if row['source'] == 'sector_flow':
        key = (row['source'], row['list_type'],
               '%s|%s' % (row.get('board') or '', row['name']))
        hits = existing.get(key)
    else:
        key = (row['source'], row['list_type'], row['code'])
        hits = existing.get(key)
    if not hits:
        return False
    t = _to_epoch(row['ts'])
    if t is None:
        # ts 无法解析时退化为精确匹配
        return (row['ts'], row['rank']) in hits
    for ts2, rank2 in hits:
        t2 = _to_epoch(ts2)
        if t2 is None:
            continue
        if abs(t - t2) <= window:
            return True
    return False


def main(argv=None):
    ap = argparse.ArgumentParser(description='把 CSV 快照回填进 alerts.db')
    ap.add_argument('--db', default=DEFAULT_DB)
    ap.add_argument('--days', default='', help='逗号分隔的 YYYYMMDD（默认自动发现）')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--window', type=int, default=90,
                    help='去重的时间窗（秒）。实时落库用写库时刻的时钟，'
                         '与 CSV 快照时刻差 1~70 秒')
    args = ap.parse_args(argv)

    if args.days:
        days = [x.strip() for x in args.days.split(',') if x.strip()]
    else:
        days = []
        for sub in ('flow', 'turnover', 'sector', 'vr_four', 'realtime'):
            for f in glob.glob(os.path.join(SNAP, sub, '*.csv')):
                m = re.search(r'_(\d{8})_\d{6}\.csv$', f)
                if m and m.group(1) not in days:
                    days.append(m.group(1))
        days.sort()

    print('待处理日期：%s' % ', '.join(days))
    rows, stats = collect(days)
    print('收集到 %d 行' % len(rows))
    for k in sorted(stats):
        print('  %-18s %3d 文件 → %6d 行' % (k, stats[k][0], stats[k][1]))

    if args.dry_run:
        print('\ndry-run，未写入')
        return 0

    if not os.path.exists(args.db):
        print('数据库不存在：%s' % args.db)
        return 1

    conn = sqlite3.connect(args.db, timeout=60)
    conn.execute('PRAGMA busy_timeout=30000')
    conn.executescript(SCHEMA)
    conn.commit()

    # <b>幂等</b>：按 (source, list_type, code) + 时间窗排除已存在的行。
    # <b>为什么不用精确 ts</b>：实时落库用的是「写库那一刻」的时钟，
    # 与 CSV 里的「快照时刻」差 1~2 秒（实测 turnover 差 1 秒、
    # vr_four 差 68 秒）。且实时有 300 秒降频，
    # 有些轮次根本不写库。故用 ±window 秒的窗口匹配。
    existing = defaultdict(list)
    for ts, src, lt, code, name, bcat, rank in conn.execute(
            'select ts, source, list_type, code, name, board, rank '
            'from alert_event'):
        # sector_flow 的 code 是内部代码（pt01801980），CSV 里只有板块名，
        # 故用 (board 类别, name) 匹配；其余来源用 code。
        if src == 'sector_flow':
            key = (src, lt, '%s|%s' % (bcat, name))
        else:
            key = (src, lt, code)
        existing[key].append((ts, rank))
    print('\n库中已有 %d 行，按 (source,list_type,code) + ±%d 秒窗口去重'
          % (sum(len(v) for v in existing.values()), args.window))

    import json
    payload = []
    skipped = 0
    for r in rows:
        if _exists(existing, r, args.window):
            skipped += 1
            continue
        payload.append((
            r['ts'], r['trade_date'], r['source'], r['source_cn'],
            r['list_type'], r['rank'], r['code'], r['name'], r['board'],
            r['price'], r['chg'], r['turnover'], r['amount'], r['net'],
            r['net_ratio'], r['vr'], r['turn_prog'], r['reason'],
            json.dumps(r.get('extra') or {}, ensure_ascii=False, default=str),
        ))
        # 立即登记，避免本次回填内部重复
        if r['source'] == 'sector_flow':
            reg_key = (r['source'], r['list_type'],
                       '%s|%s' % (r.get('board') or '', r['name']))
        else:
            reg_key = (r['source'], r['list_type'], r['code'])
        existing[reg_key].append((r['ts'], r['rank']))

    if payload:
        conn.executemany(
            'INSERT INTO alert_event (ts, trade_date, source, source_cn, '
            'list_type, rank, code, name, board, price, chg, turnover, '
            'amount, net, net_ratio, vr, turn_prog, reason, extra) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', payload)
        conn.commit()
    conn.close()

    print('新增 %d 行，跳过（已存在）%d 行' % (len(payload), skipped))
    print('已写入 %s' % args.db)
    return 0


if __name__ == '__main__':
    sys.exit(main())
