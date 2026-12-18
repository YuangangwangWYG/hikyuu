# -*- coding: utf-8 -*-
"""统一回测器的主入口。

用法：
    # 跑内置全部信号，横评
    python3 -m tools.hk_pattern.feature_panel.run_bt

    # 指定信号（支持 AND/OR/NOT 表达式）
    python3 -m tools.hk_pattern.feature_panel.run_bt --signals "尾盘抢筹,量比异动"

    # 自定义表达式
    python3 -m tools.hk_pattern.feature_panel.run_bt --signals "量比异动 AND 均线多头"

    # 加上分层分析与 IC
    python3 -m tools.hk_pattern.feature_panel.run_bt --layered 尾盘抢筹 --layer-feature tail_amount_x
"""
import argparse
import glob
import os
import sys

from . import engine, report, signal as sg

DEFAULT_PANEL_DIR = '/Users/whyszsy/hikyuu/outputs/feature_panel'
DEFAULT_OUT = '/Users/whyszsy/hikyuu/outputs/backtest'


def latest_panel(panel_dir):
    """取最新的面板 CSV。"""
    files = sorted(glob.glob(os.path.join(panel_dir, '*.csv')))
    if not files:
        raise SystemExit('未找到面板文件（%s），请先运行 feature_panel.build'
                         % panel_dir)
    return files[-1]


def main(argv=None):
    ap = argparse.ArgumentParser(description='统一回测器')
    ap.add_argument('--panel', default='', help='面板 CSV（默认取最新）')
    ap.add_argument('--panel-dir', default=DEFAULT_PANEL_DIR, help='面板目录')
    ap.add_argument('--signals', default='', help='信号列表（逗号分隔），空=全部内置')
    ap.add_argument('--holds', default='1,3,5,10', help='持有期（交易日），逗号分隔')
    ap.add_argument('--out-dir', default=DEFAULT_OUT, help='输出目录')
    ap.add_argument('--layered', default='', help='做分层分析的信号')
    ap.add_argument('--layer-feature', default='tail_amount_x',
                    help='分层依据的特征列')
    ap.add_argument('--ic-features', default='', help='算 IC 的特征列（逗号分隔，空=不���')
    ap.add_argument('--name', default='', help='输出文件名')
    args = ap.parse_args(argv)

    panel = args.panel or latest_panel(args.panel_dir)
    holds = tuple(int(x) for x in args.holds.split(',') if x.strip())
    print('面板：%s' % panel)
    print('持有期：%s' % (holds,))

    rows = engine.load_panel(panel)
    dates = sorted(set(r['date'] for r in rows))
    print('样本：%d 行，%d 个交易日（%d ~ %d）'
          % (len(rows), len(dates), dates[0], dates[-1]))

    # 信号列表
    if args.signals.strip():
        names = [s.strip() for s in args.signals.split(',') if s.strip()]
        sigs = [sg.build(n) for n in names]
    else:
        sigs = list(sg.REGISTRY.values())
    print('信号：%d 个（%s）' % (len(sigs), ', '.join(s.name for s in sigs)))
    print()

    bt = engine.Backtester(rows)
    results = bt.compare(sigs, holds=holds)

    # 打印横评
    h0 = holds[0]
    print('=' * 96)
    print('%-14s %8s %8s %10s %10s %10s %10s' % (
        '信号', '命中数', '命中率', '命中均值', '基准均值', '超额', '加权日超额'))
    print('-' * 96)
    for r in results:
        k = r['h%d' % h0]
        print('%-14s %8d %7.2f%% %+9.2f%% %+9.2f%% %+9.2f%% %+9.2f%%' % (
            r['signal'], r['n_hits'], r['hit_rate'],
            k['hit_avg'] or 0, k['base_avg'] or 0,
            k['excess_avg'] or 0, k['excess_dayavg'] or 0))
    print('=' * 96)
    print()

    # 分层
    layers = None
    if args.layered:
        sig = sg.build(args.layered)
        lay = bt.layered(sig, args.layer_feature, hold=h0)
        if lay:
            layers = dict(signal=sig.name, feature=args.layer_feature, rows=lay)
            print('── 分层分析：%s 按 %s ──' % (sig.name, args.layer_feature))
            for L in lay:
                print('  Q%d  n=%5d  均值 %+7.2f%%  中位 %+7.2f%%  胜率 %.1f%%'
                      % (L['quantile'], L['n'], L['avg'] or 0, L['med'] or 0,
                         L['win'] or 0))
            print()

    # IC
    ic_rows = []
    if args.ic_features:
        feats = [f.strip() for f in args.ic_features.split(',') if f.strip()]
        for f in feats:
            x = bt.ic(f, hold=h0)
            if x:
                ic_rows.append(x)
        if ic_rows:
            print('── 特征 IC（%d 日收益）──' % h0)
            for x in ic_rows:
                print('  %-22s IC %+.4f  IC_IR %s  |IC|均值 %.4f  为正占比 %.0f%%'
                      % (x['feature'], x['ic_mean'],
                         '%+.4f' % x['ic_ir'] if x['ic_ir'] is not None else '-',
                         x['ic_abs_mean'], x['ic_pos_ratio']))
            print()

    # 样本外检验
    oos_rows = []
    for r in results:
        o = bt.oos(sg.get(r['signal']) if r['signal'] in sg.REGISTRY
                   else sg.build(r['signal']), hold=h0)
        if o:
            oos_rows.append((r['signal'], o))
    if oos_rows:
        print('── 样本外检验（前半 vs 后半，%d 日持有）──' % h0)
        print('%-14s %10s %10s %8s %8s' % (
            '信号', '前半超额', '后半超额', '同号', '一致'))
        for name, o in oos_rows:
            e1 = o['first']['excess']
            e2 = o['second']['excess']
            print('%-14s %+9.2f%% %+9.2f%% %8s %8s' % (
                name, e1 or 0, e2 or 0,
                '是' if o['same_sign'] else '否',
                '是' if o['consistent'] else '否'))
        print('  分割日：%d' % oos_rows[0][1]['split_date'])
        print()

    # 输出
    os.makedirs(args.out_dir, exist_ok=True)
    name = args.name or ('signal_compare_%d' % dates[-1])
    csv_path = os.path.join(args.out_dir, name + '.csv')
    html_path = os.path.join(args.out_dir, name + '.html')
    report.write_compare_csv(csv_path, results, holds)
    report.write_html(html_path, results, holds, layers=layers, ic_rows=ic_rows,
                      oos_rows=oos_rows,
                      meta='面板 %s ｜ %d 行 ｜ %d 个交易日（%d ~ %d）'
                           % (os.path.basename(panel), len(rows), len(dates),
                              dates[0], dates[-1]))
    if layers:
        report.write_layered_csv(
            os.path.join(args.out_dir, name + '_layered.csv'),
            layers['rows'], layers['signal'], layers['feature'])
    if ic_rows:
        report.write_ic_csv(
            os.path.join(args.out_dir, name + '_ic.csv'), ic_rows)

    print('已写入 %s' % csv_path)
    print('已写入 %s' % html_path)
    return 0


if __name__ == '__main__':
    sys.exit(main())
