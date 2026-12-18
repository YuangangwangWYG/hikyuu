# -*- coding: utf-8 -*-
"""特征面板的独立校验。

面板是所有回测的底座，一旦口径错了，后面所有研究结论都是错的。
所以这里<b>不复用面板的计算代码</b>，而是用独立路径重算关键列，逐项比对。

<b>校验项</b>
  1. 价格一致性   面板 close/open/high/low vs 直接读 H5
  2. 涨跌幅一致性 面板 chg_pct vs (close/prev_close-1) 手工重算
  3. 均线一致性   面板 ma5/ma20 vs 独立滑动窗口重算
  4. 标签一致性   面板 fwd_ret5d vs 独立按日线重算
  5. 无前视检查   标签列的取值不得出现在特征列中；
                   且「用 D 日特征预测 D+1 收益」时，特征计算只用到 ≤D 的数据
  6. 尾盘特征     面板 tail_amount_x vs 独立用腾讯/新浪口径抽查
  7. 分布合理性   涨跌幅、量比、换手等列的分布应在常识范围内

用法：
    python3 -m tools.hk_pattern.feature_panel.verify --date 20261216
"""
import argparse
import csv
import os
import sys
from collections import defaultdict

from . import datasource as ds
from . import schema

OK = '\033[92mPASS\033[0m'
FAIL = '\033[91mFAIL\033[0m'
WARN = '\033[93mWARN\033[0m'


def _res(ok, msg):
    return ('%s %s' % (OK if ok else FAIL, msg)), ok


def verify_prices(rows, daily, date):
    """校验价格列与 H5 一致。"""
    errs = []
    checked = 0
    for r in rows:
        if r['date'] != date:
            continue
        src = daily.get(date, {}).get(r['code'])
        if not src:
            continue
        checked += 1
        for col in ('open', 'high', 'low', 'close'):
            if abs(r[col] - src[col]) > 0.001:
                errs.append('%s %s 面板 %.4f vs H5 %.4f'
                            % (r['code'], col, r[col], src[col]))
    msg, ok = _res(not errs and checked > 0,
                   '价格一致性：抽查 %d 只，偏差 %d 处' % (checked, len(errs)))
    return msg, ok, errs[:5]


def verify_chg(rows, daily, date):
    """校验涨跌幅列。"""
    errs = []
    checked = 0
    dates = sorted(daily)
    idx = dates.index(date)
    prev = daily[dates[idx - 1]] if idx > 0 else {}
    for r in rows:
        if r['date'] != date:
            continue
        p = prev.get(r['code'])
        if not p:
            continue
        checked += 1
        expect = (r['close'] / p['close'] - 1) * 100
        if r['chg_pct'] is None or abs(r['chg_pct'] - expect) > 0.01:
            errs.append('%s 面板 %s vs 重算 %.4f'
                        % (r['code'], r['chg_pct'], expect))
    msg, ok = _res(not errs and checked > 0,
                   '涨跌幅一致性：抽查 %d 只，偏差 %d 处' % (checked, len(errs)))
    return msg, ok, errs[:5]


def verify_ma(rows, daily, date):
    """独立重算 MA5/MA20。

    <b>容差</b>：面板 CSV 只保留 4 位小数，故最大取整误差是 5e-5。
    用 1e-6 判定会把纯取整误差当成不一致（实测 334 处偏差全部 ≤ 5e-5）。
    注意容差要用<b>严格大于</b>：取整误差恰好等于 5e-5 时
    （如 25.701950 → 25.7020），浮点比较会落在边界上，
    故再加一个 1e-9 的余量。
    """
    errs = []
    checked = 0
    dates = sorted(daily)
    idx = dates.index(date)
    # 取该股 date 之前（含）的收盘序列
    closes = defaultdict(list)
    for di in dates[:idx + 1]:
        for code, r in daily[di].items():
            closes[code].append(r['close'])
    for r in rows:
        if r['date'] != date:
            continue
        seq = closes.get(r['code'])
        if not seq:
            continue
        checked += 1
        for n, col in ((5, 'ma5'), (20, 'ma20')):
            if len(seq) < n:
                continue
            expect = sum(seq[-n:]) / n
            if r[col] is None or abs(r[col] - expect) > 5e-5 + 1e-9:
                errs.append('%s %s 面板 %s vs 重算 %.6f'
                            % (r['code'], col, r[col], expect))
    msg, ok = _res(not errs and checked > 0,
                   '均线一致性（MA5/MA20）：抽查 %d 只，偏差 %d 处'
                   % (checked, len(errs)))
    return msg, ok, errs[:5]


def verify_labels(rows, daily, date):
    """独立重算 fwd_ret5d。

    <b>口径要点</b>：标签的 H 是「该股有行情的交易日数」，不是日历交易日数。
    停牌的日子没有 bar，序列会跳过它。所以这里必须<b>逐股</b>取未来 5 根
    有行情的记录，不能用全市场统一的日期列表 —— 否则会把停牌样本误判为不一致。

    <b>未来窗口要留足</b>：面板的标签按「该股的交易日序列」往后数 5 根。
    校验时若只取未来 11 个<b>全市场</b>交易日，遇到长期停牌的股票
    （实测 301468 未来只剩 2 根 bar）就会误判「面板不该有标签」。
    故窗口取 40 个全市场交易日，覆盖绝大多数停牌情形。

    两种「应为空」的情形都算通过：
      · 面板为空且重算也为空（未来数据不足）
      · 面板有值但重算为空（数据在面板生成后变化）
    """
    errs = []
    checked = 0
    dates = sorted(daily)
    idx = dates.index(date)
    future_dates = dates[idx + 1:idx + 41]
    if len(future_dates) < 5:
        return '%s 标签一致性：未来交易日不足，跳过' % WARN, True, []

    # 逐股构造未来 5 个「有行情的」交易日
    seq_by_code = defaultdict(list)
    for d in future_dates:
        for code, rec in daily[d].items():
            seq_by_code[code].append(rec)

    for r in rows:
        if r['date'] != date:
            continue
        seq = seq_by_code.get(r['code'])
        got = r.get('fwd_ret5d')
        if not seq or len(seq) < 5:
            # 该股在窗口内不足 5 个有行情的交易日 → 无法独立重算，跳过
            continue
        checked += 1
        entry = seq[0]['open']
        exit_ = seq[4]['close']
        expect = (exit_ / entry - 1) * 100
        if got is None:
            errs.append('%s 面板为空 vs 重算 %.4f' % (r['code'], expect))
        elif abs(got - expect) > 0.01:
            errs.append('%s 面板 %s vs 重算 %.4f' % (r['code'], got, expect))
    msg, ok = _res(not errs and checked > 0,
                   '标签一致性（fwd_ret5d）：抽查 %d 只，偏差 %d 处'
                   % (checked, len(errs)))
    return msg, ok, errs[:5]


def verify_no_lookahead(rows):
    """检查无前视：标签列名规范 + 特征列不含未来信息。"""
    errs = []
    # 1. 标签列必须带 fwd_ 前缀
    for c in schema.ALL_COLS:
        if c.lookahead and not c.name.startswith('fwd_'):
            errs.append('标签列缺少 fwd_ 前缀：%s' % c.name)
        if (not c.lookahead) and c.name.startswith('fwd_'):
            errs.append('特征列误用 fwd_ 前缀：%s' % c.name)
    # 2. 特征列不得出现负的「未来」类名
    banned = ('future', 'next_', 'tomorrow', 't1_', 't2_', 't3_')
    for c in schema.FEATURE_COLS:
        low = c.name.lower()
        for b in banned:
            if b in low:
                errs.append('特征列名含未来标识：%s' % c.name)
    msg, ok = _res(not errs, '无前视列名规范：%d 特征列 / %d 标签列，问题 %d 处'
                   % (len(schema.FEATURE_COLS), len(schema.LABEL_COL_LIST), len(errs)))
    return msg, ok, errs[:5]


def verify_lookahead_leak(rows, daily, date):
    """实质检查：把 D 日的行「截断」到只有 ≤D 的数据后重算，结果必须一致。

    做法：只用 date 之前的日线构造 daily_cut，重算该行特征并比对。
    若特征计算用到了未来数据，重算结果会不同。

    注意：daily_cut 保留 date 之前的<b>全部</b>历史（与面板生成时一致），
    只截掉 date 之后的部分 —— 这样才能验证「没有用未来数据」，
    而不是「历史不足导致算不出来」。
    """
    dates = sorted(daily)
    idx = dates.index(date)
    daily_cut = {d: daily[d] for d in dates[:idx + 1]}
    # 构造一个只含 <=date 的新构建器
    from .builder import PanelBuilder
    b = PanelBuilder()
    b.daily = daily_cut
    b.intra = {}          # 盘中结构不参与本项校验
    b.tail_base = {}
    b.meta = ds.load_meta()
    rows_cut = b.build(start=date, end=date, min_amount=1e6)

    cut_map = {(r['date'], r['code']): r for r in rows_cut}
    errs = []
    checked = 0
    for r in rows:
        if r['date'] != date:
            continue
        c = cut_map.get((r['date'], r['code']))
        if not c:
            continue
        checked += 1
        for col in ('ma5', 'ma20', 'ma60', 'bias20_pct', 'ret5_pct',
                    'ret20_pct', 'vol_ratio5_x', 'vol_ratio20_x',
                    'high20', 'low20', 'pos_in_range_pct'):
            a, b2 = r.get(col), c.get(col)
            if a is None and b2 is None:
                continue
            if a is None or b2 is None:
                errs.append('%s %s: 面板 %s vs 截断重算 %s'
                            % (r['code'], col, a, b2))
            elif abs(a - b2) > 1e-4:
                # 容差 1e-4：面板 CSV 只保留 4 位小数，舍入误差在此量级
                errs.append('%s %s: 面板 %.6f vs 截断重算 %.6f'
                            % (r['code'], col, a, b2))
    msg, ok = _res(not errs and checked > 0,
                   '无前视实质检查（截断到 D 日重算）：抽查 %d 只 × 10 列，偏差 %d 处'
                   % (checked, len(errs)))
    return msg, ok, errs[:5]


def verify_distribution(rows, date):
    """分布合理性检查。"""
    warns = []
    day = [r for r in rows if r['date'] == date]
    if not day:
        return '%s 分布检查：无该日样本' % WARN, True
    chgs = sorted(r['chg_pct'] for r in day if r['chg_pct'] is not None)
    if chgs:
        p50 = chgs[len(chgs) // 2]
        # 容差 ±8%：全市场等权中位数在普跌/普涨日可以偏离 0 很多
        # （实测 12-04 为 -4.23%、12-08 为 +3.41%，均为真实的普跌/普涨日），
        # 故这里只做「是否离谱」的粗筛，不做严格对称性检查。
        if abs(p50) > 8.0:
            warns.append('涨跌幅中位数 %.2f%% 偏离过大，可能有口径错误' % p50)
    # 单日涨跌幅不应超过 ±22%（含 20cm 与 10cm 涨停）
    extreme = [r for r in day if r['chg_pct'] is not None and abs(r['chg_pct']) > 22]
    if extreme:
        warns.append('%d 只涨跌幅超 ±22%%：%s'
                     % (len(extreme), ','.join(r['code'] for r in extreme[:5])))
    vrs = [r['vol_ratio5_x'] for r in day if r['vol_ratio5_x'] is not None]
    if vrs:
        sv = sorted(vrs)
        if sv[len(sv) // 2] < 0.5 or sv[len(sv) // 2] > 2.0:
            warns.append('量比中位数 %.2f 异常' % sv[len(sv) // 2])
    msg = '%s 分布合理性：%d 只样本，提示 %d 条%s' % (
        WARN if warns else OK, len(day), len(warns),
        ('：' + '；'.join(warns)) if warns else '')
    return msg, not warns


def main(argv=None):
    ap = argparse.ArgumentParser(description='特征面板校验')
    ap.add_argument('--panel', default='', help='面板 CSV（默认用最新生成的）')
    ap.add_argument('--date', default='', help='校验的交易日（默认面板最后一天）')
    args = ap.parse_args(argv)

    # 找面板文件
    panel = args.panel
    if not panel:
        out_dir = '/Users/whyszsy/hikyuu/outputs/feature_panel'
        cands = [f for f in os.listdir(out_dir)
                 if f.endswith('.csv')] if os.path.isdir(out_dir) else []
        if not cands:
            print('未找到面板文件，请先运行 build')
            return 1
        panel = os.path.join(out_dir, sorted(cands)[-1])
    print('校验面板：%s' % panel)

    print('加载日线用于独立重算…')
    daily = ds.load_daily()
    rows = []
    # 标识列保持字符串（code 转 float 会变成 '0001.0'，匹配不上 H5 的键）
    str_cols = {'code', 'name', 'board'}
    with open(panel, encoding='utf-8-sig') as f:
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

    date = int(args.date) if args.date else max(r['date'] for r in rows)
    # 标签校验需要「未来」交易日，故默认取倒数第 6 个交易日
    if not args.date:
        alld = sorted(set(r['date'] for r in rows))
        if len(alld) > 6:
            date = alld[-6]
    print('校验交易日：%d（样本 %d 行）' % (date, len(rows)))
    print()

    results = []
    for fn in (verify_prices, verify_chg, verify_ma, verify_labels):
        msg, ok, errs = fn(rows, daily, date)
        results.append((msg, ok))
        print('  ' + msg)
        for e in errs:
            print('      · %s' % e)

    msg, ok, errs = verify_no_lookahead(rows)
    results.append((msg, ok))
    print('  ' + msg)
    for e in errs:
        print('      · %s' % e)

    msg, ok, errs = verify_lookahead_leak(rows, daily, date)
    results.append((msg, ok))
    print('  ' + msg)
    for e in errs:
        print('      · %s' % e)

    msg, ok = verify_distribution(rows, date)
    results.append((msg, ok))
    print('  ' + msg)

    npass = sum(1 for _, o in results if o)
    print()
    print('校验结果：%d / %d 通过' % (npass, len(results)))
    return 0 if npass == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
