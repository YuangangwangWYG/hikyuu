# -*- coding: utf-8 -*-
"""特征面板的标签（未来收益）生成。

<b>标签口径</b>（全部相对<b>次日开盘价</b>，这是可执行的入场价）：
  fwd_ret{H}d  = 第 H 个交易日收盘价 ÷ 次日开盘价 − 1        （持有到期的收益）
  fwd_max{H}d  = 未来 H 日内最高价 ÷ 次日开盘价 − 1          （期间最大涨幅）
  fwd_min{H}d  = 未来 H 日内最低价 ÷ 次日开盘价 − 1          （期间最大跌幅）

<b>为什么用次日开盘价而不是当日收盘价</b>：
当日收盘价已知，用它算标签会高估「信号日买入」的实际收益（买不到），
且信号往往在盘中产生，当日收盘买入并不总是可行。
次日开盘价是「信号出现后最早能成交的价格」，口径更保守也更可复现。

<b>无前视提醒</b>：标签本身引用未来数据，列名统一带 <code>fwd_</code> 前缀。
任何特征筛选都必须只用非 <code>fwd_</code> 列，否则就是前视偏差。

<b>停牌与涨跌停的处理</b>：
  - 次日停牌（无开盘价）→ 该样本标签全部置空（不参与统计）
  - 未来 H 日内停牌 → 用已有的交易日计算，标签按实际存在的交易日计算
  - 样本量在 meta 中记录，含缺失比例
"""
from collections import defaultdict

from . import schema


def build_labels(daily, rows, holds=schema.LABEL_HOLDS, max_h=20):
    """给面板行填充标签列。

    入参：
      daily  {date: {code: 日线记录}}，必须按日期升序的完整数据
      rows   [{date, code, ...}] 面板特征行（会被就地修改）
      holds  标签持有期列表
      max_h  计算 fwd_max/fwd_min 的最大窗口

    就地为每个 row 填入 'fwd_ret{H}d' / 'fwd_max{H}d' / 'fwd_min{H}d'。
    """
    dates = sorted(daily)

    # 预建 (date, code) -> 后续 N 日的日线记录列表，避免逐行回扫
    by_code = defaultdict(list)
    for di in dates:
        for code, r in daily[di].items():
            by_code[code].append((di, r))
    seq_by_code = {c: [r for _, r in lst] for c, lst in by_code.items()}
    pos_by_code = {}
    for c, lst in by_code.items():
        pos_by_code[c] = {di: i for i, (di, _) in enumerate(lst)}

    for row in rows:
        di = row['date']
        code = row['code']
        seq = seq_by_code.get(code)
        pos = pos_by_code.get(code, {}).get(di)
        if seq is None or pos is None:
            continue
        # 次日：序列中位于今日之后的第一个交易日
        nxt = pos + 1
        if nxt >= len(seq):
            continue
        entry = seq[nxt]['open']          # 次日开盘价（入场价）
        if not entry or entry <= 0:
            continue
        # 未来 H 日内的记录
        future = seq[nxt:nxt + max_h]
        for h in holds:
            if len(future) < h:
                row['fwd_ret%dd' % h] = None
            else:
                row['fwd_ret%dd' % h] = (future[h - 1]['close'] / entry - 1) * 100
        for h in (5, 10, 20):
            if len(future) < h:
                row['fwd_max%dd' % h] = None
                row['fwd_min%dd' % h] = None
            else:
                win = future[:h]
                hi = max(r['high'] for r in win)
                lo = min(r['low'] for r in win)
                row['fwd_max%dd' % h] = (hi / entry - 1) * 100
                row['fwd_min%dd' % h] = (lo / entry - 1) * 100
    return rows


def label_stats(rows, holds=schema.LABEL_HOLDS):
    """统计各标签列的非空率（数据完整性的自检）。"""
    out = {}
    total = len(rows)
    for h in holds:
        k = 'fwd_ret%dd' % h
        n = sum(1 for r in rows if r.get(k) is not None)
        out[k] = dict(non_null=n, total=total,
                      coverage=(n / total * 100 if total else 0.0))
    return out
