# -*- coding: utf-8 -*-
"""特征面板的端到端冒烟测试：用面板跑几个真实信号，看结果是否合理。

这是面板的「可用性」验证 —— 校验脚本证明的是「算得对」，
这个脚本证明的是「能直接拿来出结论」。

用法：
    python3 -m tools.hk_pattern.feature_panel.smoke
"""
import argparse
import csv
import os
import sys

DEFAULT_PANEL = ('/Users/whyszsy/hikyuu/outputs/feature_panel/'
                 'feature_panel_20261216.csv')


def load(path):
    rows = []
    str_cols = {'code', 'name', 'board'}
    with open(path, encoding='utf-8-sig') as f:
        for r in csv.DictReader(f):
            for k in list(r.keys()):
                if k in str_cols:
                    continue
                v = r[k]
                if v == '':
                    r[k] = None
                else:
                    try:
                        r[k] = float(v)
                    except ValueError:
                        pass
            r['date'] = int(r['date'])
            r['code'] = str(r['code']).strip().zfill(6)
            rows.append(r)
    return rows


def signal_tail_grab(r):
    """尾盘抢筹信号：尾盘放量 + 尾盘上涨 + 收盘在上沿 + 全天净流入。

    用面板里的量比/尾盘特征复现 screen_tail_grab.py 的四维逻辑。
    """
    return (r.get('tail_amount_x') is not None and r['tail_amount_x'] >= 2.0
            and r.get('tail_ret_pct') is not None and r['tail_ret_pct'] > 0
            and r.get('tail_close_pos_pct') is not None and r['tail_close_pos_pct'] >= 70)


def signal_vol_ratio(r):
    """量比异动：5 日量比 ≥ 2。"""
    return r.get('vol_ratio5_x') is not None and r['vol_ratio5_x'] >= 2.0


def signal_new_low(r):
    """新低反弹候选：收盘接近 20 日低点且当日上涨。"""
    return (r.get('pos_in_range_pct') is not None and r['pos_in_range_pct'] <= 10
            and r.get('chg_pct') is not None and r['chg_pct'] > 0)


SIGNALS = {
    '尾盘抢筹(四维交叉)': (signal_tail_grab, 'fwd_ret3d'),
    '量比异动(>=2倍)': (signal_vol_ratio, 'fwd_ret3d'),
    '新低反弹候选': (signal_new_low, 'fwd_ret3d'),
}


def eval_signal(rows, pred, label_col, hold=3):
    """评估一个信号：命中率、平均收益、中位数、胜率。"""
    hits = [r for r in rows if pred(r) and r.get(label_col) is not None]
    base = [r for r in rows if r.get(label_col) is not None]
    if not hits or not base:
        return None
    hv = sorted(r[label_col] for r in hits)
    bv = sorted(r[label_col] for r in base)
    n, m = len(hv), len(bv)

    def med(v):
        return v[len(v) // 2]

    def avg(v):
        return sum(v) / len(v)

    win = sum(1 for x in hv if x > 0) / n * 100
    win_b = sum(1 for x in bv if x > 0) / m * 100
    return dict(
        n_hits=n, n_base=m,
        hit_rate=n / m * 100,
        avg=avg(hv), median=med(hv),
        avg_base=avg(bv), median_base=med(bv),
        excess=avg(hv) - avg(bv),
        excess_med=med(hv) - med(bv),
        win=win, win_base=win_b,
        p10=hv[max(0, n // 10)], p90=hv[min(n - 1, n * 9 // 10)])


def main(argv=None):
    ap = argparse.ArgumentParser(description='特征面板冒烟测试')
    ap.add_argument('--panel', default=DEFAULT_PANEL, help='面板 CSV')
    ap.add_argument('--hold', type=int, default=3, help='标签持有期（交易日）')
    args = ap.parse_args(argv)

    if not os.path.exists(args.panel):
        print('未找到面板：%s' % args.panel)
        print('请先运行：python3 -m tools.hk_pattern.feature_panel.build')
        return 1

    rows = load(args.panel)
    label_col = 'fwd_ret%dd' % args.hold
    dates = sorted(set(r['date'] for r in rows))
    print('面板：%s' % args.panel)
    print('%d 行，%d 个交易日（%d ~ %d）'
          % (len(rows), len(dates), dates[0], dates[-1]))
    print('标签：%s（持有 %d 个交易日）' % (label_col, args.hold))
    print()

    for name, (pred, _) in SIGNALS.items():
        st = eval_signal(rows, pred, label_col)
        if not st:
            print('%s: 无有效样本' % name)
            continue
        print('── %s ──' % name)
        print('  命中 %6d 只 / 样本 %6d 只（命中率 %.2f%%）'
              % (st['n_hits'], st['n_base'], st['hit_rate']))
        print('  命中组收益  均值 %+7.2f%%  中位 %+7.2f%%  胜率 %.1f%%'
              % (st['avg'], st['median'], st['win']))
        print('  基准收益    均值 %+7.2f%%  中位 %+7.2f%%  胜率 %.1f%%'
              % (st['avg_base'], st['median_base'], st['win_base']))
        print('  超额        均值 %+7.2f%%  中位 %+7.2f%%'
              % (st['excess'], st['excess_med']))
        print('  命中组分位  p10 %+7.2f%%  p90 %+7.2f%%' % (st['p10'], st['p90']))
        print()

    # 逐日信号数（看信号是否稳定出现，而非集中在少数几天）
    print('── 尾盘抢筹信号的逐日命中数（看是否稳定）──')
    for d in dates:
        n = sum(1 for r in rows if r['date'] == d and signal_tail_grab(r))
        print('  %d: %3d 只' % (d, n))
    return 0


if __name__ == '__main__':
    sys.exit(main())
