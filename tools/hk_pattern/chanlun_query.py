# -*- coding: utf-8 -*-
"""缠论数据库查询工具。

用法：
    # 概览（各周期规模 + 背驰分层）
    python3 chanlun_query.py --summary

    # 某只票的缠论结构历史
    python3 chanlun_query.py --code 300050

    # 背驰榜（力度衰减越明显越靠前）
    python3 chanlun_query.py --divergence --limit 30

    # 只看候选池里的背驰（今日有异动的票）
    python3 chanlun_query.py --divergence --candidates-only

    # 多周期共振
    python3 chanlun_query.py --resonance

    # 自由 SQL
    python3 chanlun_query.py --sql "select * from chanlun_scan limit 5"
"""
import argparse
import os
import sqlite3
import time

DEFAULT_DB = '/Users/whyszsy/hikyuu/monitor_snapshots/chanlun.db'
ALERTS_DB = '/Users/whyszsy/hikyuu/monitor_snapshots/alerts.db'


def query(db_path, sql, args=()):
    conn = sqlite3.connect('file:%s?mode=ro' % db_path, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def candidate_codes(alerts_db=ALERTS_DB):
    """今日候选池（今日有异动的票）。"""
    if not os.path.exists(alerts_db):
        return set()
    conn = sqlite3.connect('file:%s?mode=ro' % alerts_db, uri=True)
    try:
        rows = conn.execute(
            'select distinct code from alert_event where trade_date=?',
            (time.strftime('%Y%m%d'),)).fetchall()
        return {r[0] for r in rows if r[0]}
    finally:
        conn.close()


def print_summary(db_path):
    print('=== %s ===' % db_path)
    for t in ('chanlun_scan', 'chanlun_resonance'):
        rows = query(db_path, 'select count(*) as n from %s' % t)
        print('  %-22s %8d 行' % (t, rows[0]['n']))
    print()
    print('=== 各周期规模 ===')
    rows = query(db_path, '''
        select period, count(*) as n,
               sum(case when completed_divergence != '-' then 1 else 0 end) as div,
               sum(case when dynamic_divergence != '-' then 1 else 0 end) as pend
        from chanlun_scan group by period order by period''')
    print('  %-8s %8s %8s %8s' % ('周期', '总数', '已确认背驰', '待确认'))
    for r in rows:
        print('  %-8s %8d %8d %8d'
              % (r['period'], r['n'], r['div'] or 0, r['pend'] or 0))
    print()
    print('=== 背驰类型（按力度比分档）===')
    rows = query(db_path, '''
        select case
                 when completed_divergence like 'bottom%' then '底背驰'
                 else '顶背驰' end as kind,
               case when cast(substr(completed_divergence,
                                     instr(completed_divergence,'@')+1) as real) < 0.3
                    then '强(<0.3)'
                    when cast(substr(completed_divergence,
                                     instr(completed_divergence,'@')+1) as real) < 0.6
                    then '中(0.3~0.6)'
                    else '弱(>0.6)' end as strength,
               count(*) as n
        from chanlun_scan where completed_divergence != '-'
        group by kind, strength order by kind, strength''')
    print('  %-10s %-12s %8s' % ('类型', '力度', '数量'))
    for r in rows:
        print('  %-10s %-12s %8d'
              % (r['kind'], r['strength'], r['n']))


def print_code(db_path, code, limit=40):
    rows = query(db_path, '''
        select trade_date, ts, period, close, bi_dir, bi_start_date,
               bi_end_date, bi_pct, completed_divergence, dynamic_divergence,
               dyn_area_ratio, n_bi, n_zs, zs_zg, zs_zd
        from chanlun_scan where code=?
        order by trade_date desc, period limit ?''', (code, limit))
    if not rows:
        print('%s 无记录' % code)
        return
    print('=== %s 的缠论结构（最近 %d 条）===' % (code, len(rows)))
    for r in rows:
        print('  %s %s %-4s 收%9.2f 笔=%-4s %s→%s %+7.2f%%  笔%d 中枢%d '
              '[%.2f, %.2f]  %s %s%s'
              % (r['trade_date'], r['ts'][11:16], r['period'],
                 r['close'] or 0, r['bi_dir'], r['bi_start_date'],
                 r['bi_end_date'], r['bi_pct'] or 0, r['n_bi'] or 0,
                 r['n_zs'] or 0, r['zs_zd'] or 0, r['zs_zg'] or 0,
                 r['completed_divergence'], r['dynamic_divergence'],
                 ('@%s' % r['dyn_area_ratio'])
                 if r['dyn_area_ratio'] else ''))


def print_divergence(db_path, limit=30, candidates_only=False,
                     trade_date=None, min_ratio=1.0):
    td = trade_date or time.strftime('%Y%m%d')
    where = ["trade_date=?", "completed_divergence != '-'"]
    args = [td]
    if candidates_only:
        cand = candidate_codes()
        if not cand:
            print('候选池为空')
            return
        where.append('code in (%s)' % ','.join(['?'] * len(cand)))
        args += sorted(cand)
    sql = '''
        select code, name, period, close, chg, bi_dir, completed_divergence,
               dyn_area_ratio, n_bi, n_zs, zs_zg, zs_zd
        from chanlun_scan where %s
        order by cast(substr(completed_divergence,
                              instr(completed_divergence,'@')+1) as real) asc
        limit ?''' % ' and '.join(where)
    rows = query(db_path, sql, (*args, limit))
    if not rows:
        print('无背驰记录')
        return
    print('=== %s 背驰榜（力度比越小=衰减越明显）===' % td)
    print('%-8s %-10s %-5s %9s %8s %-4s %-28s %8s %5s'
          % ('代码', '名称', '周期', '收盘', '涨幅', '笔', '背驰', '力度比', '中枢'))
    for r in rows:
        ratio = r['dyn_area_ratio']
        if ratio is None:
            ratio = float(r['completed_divergence'].split('@')[1])
        print('%-8s %-10s %-5s %9.2f %+7.2f%% %-4s %-28s %8.2f %5d'
              % (r['code'], (r['name'] or '')[:8], r['period'], r['close'] or 0,
                 r['chg'] or 0, r['bi_dir'], r['completed_divergence'],
                 ratio, r['n_zs'] or 0))


def print_resonance(db_path, trade_date=None, limit=30):
    td = trade_date or time.strftime('%Y%m%d')
    rows = query(db_path, '''
        select code, name, direction, n_periods, n_intraday, periods, ratios,
               close, chg, ts
        from chanlun_resonance where trade_date=?
        order by n_intraday desc, n_periods desc limit ?''', (td, limit))
    if not rows:
        print('%s 无共振记录' % td)
        return
    print('=== %s 多周期共振 ===' % td)
    for r in rows:
        print('  %-8s %-10s %-5s 共振%d周期(日内%d) %-18s 比值%s 收%9.2f %+7.2f%%'
              % (r['code'], (r['name'] or '')[:8], r['direction'],
                 r['n_periods'], r['n_intraday'] or 0, r['periods'],
                 r['ratios'], r['close'] or 0, r['chg'] or 0))


def main():
    ap = argparse.ArgumentParser(description='缠论数据库查询')
    ap.add_argument('--db', default=DEFAULT_DB)
    ap.add_argument('--summary', action='store_true')
    ap.add_argument('--code', default='')
    ap.add_argument('--divergence', action='store_true')
    ap.add_argument('--resonance', action='store_true')
    ap.add_argument('--candidates-only', action='store_true',
                    help='只看今日有异动的票')
    ap.add_argument('--date', default='', help='交易日 YYYYMMDD')
    ap.add_argument('--sql', default='')
    ap.add_argument('--limit', type=int, default=30)
    args = ap.parse_args()

    if not os.path.exists(args.db):
        print('数据库不存在：%s' % args.db)
        return
    td = args.date or time.strftime('%Y%m%d')
    if args.summary:
        print_summary(args.db)
        return
    if args.code:
        print_code(args.db, args.code, args.limit)
        return
    if args.divergence:
        print_divergence(args.db, args.limit, args.candidates_only, td)
        return
    if args.resonance:
        print_resonance(args.db, td, args.limit)
        return
    if args.sql:
        for r in query(args.db, args.sql)[:args.limit]:
            print(r)
        return
    print_summary(args.db)


if __name__ == '__main__':
    main()
