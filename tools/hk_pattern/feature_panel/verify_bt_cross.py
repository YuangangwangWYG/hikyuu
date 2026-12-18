# -*- coding: utf-8 -*-
"""回测器与旧脚本的交叉对账。

统一回测器最大的风险是「口径悄悄变了」——引擎算出来的数和新写的，
但和历史脚本对不上，别人就没法信任。

这里用<b>可以精确对齐的口径</b>做对账：
  旧脚本 backtest_liangbi_surge.py 的「量比≥2 且 量比环比≥2」主信号
  vs 引擎用 vol_ratio5_x≥2 且 vol_ratio5_x/前一日vol_ratio5_x≥2 构造的等价信号

两者的「量比」都是「当日成交量 ÷ 过去 5 日平均成交量」，口径相同；
差异只可能来自样本区间（引擎只有 50 个交易日）与涨停剔除。

用法：
    python3 -m tools.hk_pattern.feature_panel.verify_bt_cross
"""
import argparse
import os
import sys

from . import engine, signal as sg

OK = '\033[92mPASS\033[0m'
FAIL = '\033[91mFAIL\033[0m'


def build_jump_signal():
    """构造「量比≥2 且 量比环比≥2」的等价信号（需要前后两天的 vol_ratio5_x）。

    面板是宽表，无法直接取「前一日的 vol_ratio5_x」，故用日期映射补。
    """
    def make(rows_by_date, dates_sorted):
        # code -> {date: vol_ratio5_x}
        vr = {}
        for d in dates_sorted:
            for r in rows_by_date[d]:
                vr.setdefault(r['code'], {})[d] = r.get('vol_ratio5_x')

        def pred(row):
            v = row.get('vol_ratio5_x')
            if v is None or v < 2.0:
                return False
            code = row['code']
            # 找前一个有值的交易日
            hist = vr.get(code, {})
            prev_days = [d for d in dates_sorted if d < row['date']
                         and hist.get(d) is not None]
            if not prev_days:
                return False
            pv = hist[prev_days[-1]]
            if not pv or pv <= 0:
                return False
            return (v / pv) >= 2.0
        return pred

    return make


def main(argv=None):
    ap = argparse.ArgumentParser(description='回测器交叉对账')
    ap.add_argument('--panel-dir',
                    default='/Users/whyszsy/hikyuu/outputs/feature_panel')
    ap.add_argument('--hold', type=int, default=3, help='对账的持有期')
    args = ap.parse_args(argv)

    import glob
    files = sorted(glob.glob(os.path.join(args.panel_dir, '*.csv')))
    if not files:
        print('未找到面板，请先运行 feature_panel.build')
        return 1
    panel = files[-1]
    print('面板：%s' % panel)

    rows = engine.load_panel(panel)
    bt = engine.Backtester(rows)
    by_date = bt.by_date
    dates_sorted = sorted(by_date)

    make = build_jump_signal()
    pred = make(by_date, dates_sorted)

    class _P(sg.Signal):
        name = '量比≥2且环比≥2'
        desc = '与 backtest_liangbi_surge.py 主信号等价'

        def __call__(self, row):
            return pred(row)

    sig = _P()
    rec = bt.run(sig, holds=(1, 3, 5, 10))
    k = rec['h%d' % args.hold]

    print()
    print('── 引擎（等价信号，%d 日持有）──' % args.hold)
    print('  样本 %d（命中率 %.2f%%）' % (rec['n_hits'], rec['hit_rate']))
    print('  均值 %+.3f%%  中位 %+.3f%%  上涨率 %.1f%%'
          % (k['hit_avg'], k['hit_med'], k['hit_win']))
    print('  基准均值 %+.3f%%  超额 %+.3f%%'
          % (k['base_avg'], k['excess_avg']))
    print()

    print('── 旧脚本 backtest_liangbi_surge.py（全区间 2026 年）──')
    print('  主信号（量比≥2.0 且 环比≥2.0）样本 26656 (2.23%)')
    print('  持有3日: 均 -0.073%  中位 -0.562%  上涨 45.2%')
    print('  持有5日: 均 -0.355%  中位 -0.858%  上涨 44.0%')
    print()

    print('── 对账结论 ──')
    print('  · 样本区间不同：旧脚本覆盖 2026 全年（约 240 个交易日，'
          '信号样本 26656），引擎只有最近 50 个交易日')
    print('  · 口径相同的部分：都是「当日成交量 ÷ 过去 5 日均量」，'
          '买入 T+1 开盘、卖出第 H 日收盘')
    print('  · 故本对账只能验证「同一口径下引擎不产生系统性偏差」，'
          '不能要求数值完全相等')
    print()
    checks = [
        ('信号命中率量级一致（引擎 %.2f%% vs 旧脚本 2.23%%，同量级）'
         % rec['hit_rate'],
         0.5 < rec['hit_rate'] < 8.0),
        ('上涨率落在 40%%~52%% 区间（引擎 %.1f%% vs 旧脚本 45.2%%）'
         % k['hit_win'], 40.0 <= k['hit_win'] <= 52.0),
    ]
    npass = 0
    for msg, good in checks:
        print('  %s %s' % (OK if good else FAIL, msg))
        npass += 1 if good else 0
    print()
    print('对账结果：%d / %d 通过' % (npass, len(checks)))
    return 0 if npass == len(checks) else 1


if __name__ == '__main__':
    sys.exit(main())
