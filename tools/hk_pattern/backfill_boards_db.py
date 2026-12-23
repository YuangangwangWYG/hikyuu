# -*- coding: utf-8 -*-
"""把已有的时间戳快照 CSV 回填进榜单时序库。

各监控从落地第一天起就在写 CSV 快照，但时序库是新加的，
历史数据只存在于那批 CSV 里。故用本脚本把它们补进库，
这样看板一上来就能回看到过去几天的每一轮榜单。

回填的 CSV 列名与各监控的 CSV 一致（中文列名），
而监控进程写库时用的是英文键的行结构 —— 故行内容会有些差异：
CSV 里的列是「展示用」的值（如金额已是亿），行结构里是原始值。
看板展示以字段名取值，两边都有同名字段即可。

用法：
    python3 backfill_boards_db.py --db /path/to/boards.db
    python3 backfill_boards_db.py --db /path/to/boards.db --date 20261223
    python3 backfill_boards_db.py --db /path/to/boards.db --dry-run
"""
import argparse
import csv
import glob
import os
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from board_store import BoardStore  # noqa: E402

SNAP_DIR = '/Users/whyszsy/hikyuu/monitor_snapshots'

# 快照目录 → (落库种类, 展示名)
SOURCES = [
    ('realtime', 'realtime_monitor', 'alerts', '全市场异动'),
    ('surge', 'surge_5min_top', 'surge', '急拉榜'),
    ('turnover', 'turnover_ratio_top', 'turnover', '5 分钟量榜'),
    ('flow', 'flow_inflow_top', 'flow', '资金流入'),
    ('vr_four', 'vr_four_top', 'vr_four', '量能四指标'),
    ('sector', 'sector_flow_top', 'sector', '板块资金'),
]

# 板块快照是「每个板块一行」的全量表（874 行/轮），全量入库一年会长到 GB 级。
# 只保留净流入/净流出两段榜单，与实时写入的口径一致。
SECTOR_TOP = 20
SECTOR_CATS = ('行业板块', '概念板块', '地域板块')

# 全市场异动快照也是「净流入 + 净流出 + 换手 TOP」三段并在一起，
# 共约 90 行/轮；各段只留前 N 名。
ALERTS_TOP = 20
ALERTS_SEGMENTS = 3


def trim_alerts(rows, top=ALERTS_TOP, segments=ALERTS_SEGMENTS):
    """裁剪全市场异动快照：每段只留前 N 名。

    快照是三段拼接（净流入 / 净流出 / 换手 TOP），
    段长固定，故按段长切分即可。
    """
    if len(rows) <= segments * top:
        return rows
    out = []
    for i in range(segments):
        out.extend(rows[i * top:(i + 1) * top])
    for i, r in enumerate(out, 1):
        d = dict(r)
        d['rank'] = i
        out[i - 1] = d
    return out


def trim_sector(rows, top=SECTOR_TOP):
    """裁剪板块全量表：只留各类别净流入 TOP N 与净流出 TOP N。"""
    by_cat = {}
    for r in rows:
        by_cat.setdefault(r.get('类别', ''), []).append(r)
    out = []
    for cat in SECTOR_CATS:
        seg = by_cat.get(cat) or []
        if not seg:
            continue
        inflow = sorted([x for x in seg if _f(x.get('主力净流入(亿)')) > 0],
                        key=lambda x: -_f(x.get('主力净流入(亿)')))
        outflow = sorted([x for x in seg if _f(x.get('主力净流入(亿)')) < 0],
                         key=lambda x: _f(x.get('主力净流入(亿)')))
        for lst in (inflow[:top], outflow[:top]):
            for r in lst:
                d = dict(r)
                d['rank'] = len(out) + 1
                out.append(d)
    return out


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def backfill(store, snap_dir=SNAP_DIR, only_date='', dry_run=False, limit_per_kind=0):
    """回填所有快照 CSV。

    返回 {种类: 回填轮数}。
    """
    done = {}
    for sub, prefix, kind, title in SOURCES:
        d = os.path.join(snap_dir, sub)
        files = sorted(glob.glob(os.path.join(d, prefix + '*.csv')))
        if only_date:
            files = [f for f in files if only_date in os.path.basename(f)]
        n = 0
        for f in files:
            if limit_per_kind and n >= limit_per_kind:
                break
            # 时间戳从文件名取，比 CSV 里的「时间」列更可靠
            # （有的源没有该列，有的列是写文件时刻而非数据时点）
            base = os.path.basename(f)
            stem = base[:-4] if base.endswith('.csv') else base
            stamp = stem.rsplit('_', 2)
            ts = ''
            if len(stamp) >= 3:
                d2, t2 = stamp[-2], stamp[-1]
                if len(d2) == 8 and len(t2) == 6 and d2.isdigit() and t2.isdigit():
                    ts = '%s-%s-%s %s:%s:%s' % (d2[:4], d2[4:6], d2[6:8],
                                                t2[:2], t2[2:4], t2[4:6])
            if not ts:
                # 兜底：用文件修改时间，避免时间戳为空导致批次互相覆盖
                ts = time.strftime('%Y-%m-%d %H:%M:%S',
                                   time.localtime(os.path.getmtime(f)))
            rows = []
            try:
                with open(f, encoding='utf-8-sig') as fh:
                    for r in csv.DictReader(fh):
                        if r.get('时间'):
                            ts = r['时间']
                        rows.append(r)
            except Exception:
                continue
            if not rows:
                continue
            if kind == 'sector':
                rows = trim_sector(rows)
                if not rows:
                    continue
            elif kind == 'alerts':
                rows = trim_alerts(rows)
            if not dry_run:
                store.write(kind, title, rows, ts=ts)
            n += 1
        done[kind] = n
        print('  %-10s %-26s %4d 轮%s'
              % (kind, prefix + '*.csv', n, '（试运行）' if dry_run else ''))
    return done


def main():
    ap = argparse.ArgumentParser(description='回填榜单时序库')
    ap.add_argument('--db', default='/Users/whyszsy/hikyuu/monitor_snapshots/boards.db',
                    help='目标数据库')
    ap.add_argument('--snap-dir', default=SNAP_DIR, help='快照根目录')
    ap.add_argument('--date', default='', help='只回填该日期（YYYYMMDD）')
    ap.add_argument('--dry-run', action='store_true', help='只统计不写入')
    ap.add_argument('--limit', type=int, default=0,
                    help='每个榜单最多回填多少轮（0 = 不限）')
    args = ap.parse_args()

    print('=== 回填榜单时序库 ===')
    print('  源目录：%s' % args.snap_dir)
    print('  目标库：%s' % args.db)
    if args.date:
        print('  只回填：%s' % args.date)
    store = BoardStore(args.db)
    if store.conn is None:
        print('数据库不可用')
        return
    backfill(store, args.snap_dir, args.date, args.dry_run, args.limit)
    if not args.dry_run:
        print()
        print('=== 写入后统计 ===')
        for r in store.stats():
            print('  %-10s %5d 轮  %8d 行  %s ~ %s' % (
                r['kind'], r['batches'], r['rows'] or 0,
                (r['first_ts'] or '')[:16], (r['last_ts'] or '')[:16]))
    store.close()


if __name__ == '__main__':
    main()
