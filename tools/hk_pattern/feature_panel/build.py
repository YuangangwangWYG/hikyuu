# -*- coding: utf-8 -*-
"""特征面板构建入口。

用法：
    # 构建（默认输出到 outputs/feature_panel/）
    python3 -m tools.hk_pattern.feature_panel.build --start 20261001

    # 指定范围与输出
    python3 -m tools.hk_pattern.feature_panel.build --start 20260929 --end 20261216 \\
        --out-dir /Users/whyszsy/hikyuu/outputs/feature_panel

    # 只看数据质量（不写文件）
    python3 -m tools.hk_pattern.feature_panel.build --check
"""
import argparse
import os
import sys
import time

from . import datasource as ds
from . import labels as lb
from .builder import PanelBuilder
from .writer import column_stats, write_csv, write_meta

DEFAULT_OUT = '/Users/whyszsy/hikyuu/outputs/feature_panel'


def main(argv=None):
    ap = argparse.ArgumentParser(description='构建特征面板')
    ap.add_argument('--start', default='20261001', help='起始交易日 YYYYMMDD')
    ap.add_argument('--end', default='', help='结束交易日 YYYYMMDD（空=最新）')
    ap.add_argument('--out-dir', default=DEFAULT_OUT, help='输出目录')
    ap.add_argument('--min-amount', type=float, default=1e6,
                    help='当日成交额下限（元）')
    ap.add_argument('--name', default='', help='输出文件名（不含日期）')
    ap.add_argument('--check', action='store_true', help='只做数据质量检查，不写文件')
    ap.add_argument('--no-labels', action='store_true', help='不生成标签列')
    args = ap.parse_args(argv)

    start = int(args.start)
    end = int(args.end) if args.end else None

    t0 = time.time()
    print('[1/4] 加载本地 H5（日线 + 5 分钟线）…')
    b = PanelBuilder().load()
    print('      日线 %d 个交易日，5 分钟 %d 个交易日，耗时 %.1f 秒'
          % (len(b.daily), len(b.intra), time.time() - t0))

    print('[2/4] 计算特征（%d ~ %s）…' % (start, end or '最新'))
    t1 = time.time()
    rows = b.build(start=start, end=end, min_amount=args.min_amount)
    print('      %d 行，耗时 %.1f 秒' % (len(rows), time.time() - t1))

    if not args.no_labels:
        print('[3/4] 生成标签（未来收益）…')
        t2 = time.time()
        lb.build_labels(b.daily, rows)
        lstats = lb.label_stats(rows)
        print('      耗时 %.1f 秒' % (time.time() - t2))
        for k, v in lstats.items():
            print('      %-14s 非空 %7d / %7d (%.1f%%)'
                  % (k, v['non_null'], v['total'], v['coverage']))
    else:
        lstats = {}

    print('[4/4] 统计列质量…')
    stats = column_stats(rows)
    stats['_labels'] = lstats

    # 数据质量检查：关键列的缺失率
    print()
    print('      关键列缺失率：')
    for name in ('close', 'chg_pct', 'amount_amt', 'vol_ratio5_x',
                 'tail_amount_x', 'tail_ret_pct', 'ma20', 'bias20_pct'):
        s = stats.get(name, {})
        print('      %-18s 缺失 %5.1f%%  非空 %7d'
              % (name, s.get('missing_pct', 0), s.get('non_null', 0)))

    if args.check:
        print()
        print('--check 模式，不写文件。')
        return 0

    os.makedirs(args.out_dir, exist_ok=True)
    stamp = (end or max(r['date'] for r in rows))
    name = args.name or 'feature_panel'
    csv_path = os.path.join(args.out_dir, '%s_%d.csv' % (name, stamp))
    meta_path = os.path.join(args.out_dir, '%s_%d_meta.json' % (name, stamp))
    write_csv(csv_path, rows)
    write_meta(meta_path, rows, stats, extra=dict(
        start=start, end=end, min_amount=args.min_amount,
        data_dir=ds.DATA, builder='PanelBuilder'))
    print()
    print('已写入 %s（%.1f MB）' % (csv_path, os.path.getsize(csv_path) / 1e6))
    print('已写入 %s' % meta_path)
    return 0


if __name__ == '__main__':
    sys.exit(main())
