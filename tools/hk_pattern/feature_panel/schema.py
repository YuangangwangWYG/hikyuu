# -*- coding: utf-8 -*-
"""特征面板的列定义（schema）。

每一列都声明了：<b>含义</b>、<b>单位</b>、<b>计算依据</b>、<b>是否可能缺失</b>。
这是面板的唯一口径来源 —— 计算代码与回测代码都从这里取定义，避免口径漂移。

<b>命名约定</b>
  价格类      <code>{name}</code>          单位「元」
  金额类      <code>{name}_amt</code>      单位「元」
  比例类      <code>{name}_pct</code>      单位「%」（百分数，不是小数）
  倍数类      <code>{name}_x</code>        单位「倍」
  未来收益    <code>fwd_ret{H}d</code>     单位「%」，H 为持有交易日数

<b>无前视</b>：特征列的 <code>lookahead</code> 均为 False；标签列为 True。
"""
from collections import OrderedDict


class Col(object):
    """一列的定义。"""

    def __init__(self, name, desc, unit='', lookahead=False, nullable=True):
        self.name = name
        self.desc = desc
        self.unit = unit
        self.lookahead = lookahead
        self.nullable = nullable

    def __repr__(self):
        return '<Col %s %s>' % (self.name, self.unit)


# ---------------------------------------------------------------- 标识列
IDENT_COLS = [
    Col('date', '交易日', 'YYYYMMDD', nullable=False),
    Col('code', '股票代码', '', nullable=False),
    Col('name', '股票名称', ''),
    Col('board', '板块（主板/创业板/科创板）', ''),
    Col('is_st', '是否 ST（名称含 ST 或 *ST）', '0/1'),
]

# ---------------------------------------------------------------- 价格与成交
PRICE_COLS = [
    Col('close', '当日收盘价', '元', nullable=False),
    Col('open', '当日开盘价', '元'),
    Col('high', '当日最高价', '元'),
    Col('low', '当日最低价', '元'),
    Col('prev_close', '前一日收盘价', '元'),
    Col('chg_pct', '当日涨跌幅', '%'),
    Col('amplitude_pct', '当日振幅 = (最高-最低)/前收', '%'),
    Col('turnover_pct', '当日换手率（成交股数/流通股本）', '%'),
    Col('amount_amt', '当日成交额', '元'),
    Col('vol_shares', '当日成交量', '股'),
    Col('vwap', '当日成交均价 = 成交额/成交量', '元'),
    Col('close_pos_pct', '收盘价在当日高低区间的位置', '%'),
    Col('gap_pct', '开盘跳空幅度 = (开盘-前收)/前收', '%'),
]

# ---------------------------------------------------------------- 趋势位置
TREND_COLS = [
    Col('ma5', '5 日收盘均价', '元'),
    Col('ma10', '10 日收盘均价', '元'),
    Col('ma20', '20 日收盘均价', '元'),
    Col('ma60', '60 日收盘均价', '元'),
    Col('bias20_pct', '20 日乖离率 = (收盘/MA20-1)', '%'),
    Col('high20', '过去 20 日最高价', '元'),
    Col('low20', '过去 20 日最低价', '元'),
    Col('pos_in_range_pct', '收盘价在过去 20 日高低区间的位置', '%'),
    Col('ret5_pct', '过去 5 日累计收益', '%'),
    Col('ret10_pct', '过去 10 日累计收益', '%'),
    Col('ret20_pct', '过去 20 日累计收益', '%'),
    Col('ret60_pct', '过去 60 日累计收益', '%'),
    Col('vol_ratio5_x', '5 日量比 = 当日成交量/过去 5 日均量', '倍'),
    Col('vol_ratio20_x', '20 日量比 = 当日成交量/过去 20 日均量', '倍'),
]

# ---------------------------------------------------------------- 盘中结构（5 分钟线）
INTRADAY_COLS = [
    Col('amount_share_open_pct', '开盘半小时（09:30-10:00）成交额占全天比', '%'),
    Col('amount_share_tail_pct', '尾盘半小时（14:30-15:00）成交额占全天比', '%'),
    Col('amount_share_last15_pct', '尾盘 15 分钟（14:45-15:00）成交额占全天比', '%'),
    Col('tail_amount_x', '尾盘半小时放量倍数 = 尾盘额/过去 5 日同时段均额', '倍'),
    Col('tail_ret_pct', '尾盘半小时涨幅 = 15:00 收盘/14:30 时点价-1', '%'),
    Col('tail_close_pos_pct', '尾盘收盘价在当日高低区间位置', '%'),
    Col('open_amount_share_pct', '首根 5 分钟（09:30-09:35）成交额占全天比', '%'),
    Col('day_range_pct', '日内振幅（当日最高-最低）/前收', '%'),
    Col('up_bar_ratio', '全天 48 根 5 分钟 bar 中收阳的比例', '%'),
    Col('close_above_vwap', '收盘价是否高于全天 VWAP', '0/1'),
]

# ---------------------------------------------------------------- 标签（未来收益）
LABEL_HOLDS = (1, 2, 3, 5, 10, 20)
LABEL_COLS = [
    Col('fwd_ret%dd' % h, '未来 %d 个交易日开盘买入持有的收益率（次日开盘→第 H 日收盘）' % h,
        '%', lookahead=True)
    for h in LABEL_HOLDS
] + [
    Col('fwd_max%dd' % h, '未来 %d 个交易日内的最高涨幅（相对次日开盘价）' % h,
        '%', lookahead=True)
    for h in (5, 10, 20)
] + [
    Col('fwd_min%dd' % h, '未来 %d 个交易日内的最低跌幅（相对次日开盘价）' % h,
        '%', lookahead=True)
    for h in (5, 10, 20)
]

ALL_COLS = IDENT_COLS + PRICE_COLS + TREND_COLS + INTRADAY_COLS + LABEL_COLS

FEATURE_COLS = [c for c in ALL_COLS if not c.lookahead]
LABEL_COL_LIST = [c for c in ALL_COLS if c.lookahead]

# 列名清单（写文件时的表头顺序）
COL_NAMES = [c.name for c in ALL_COLS]
FEATURE_NAMES = [c.name for c in FEATURE_COLS]
LABEL_NAMES = [c.name for c in LABEL_COL_LIST]

# 口径版本：任何影响数值结果的改动都要递增，面板文件里记录该版本
SCHEMA_VERSION = 1


def describe():
    """返回 schema 的可读描述（写进 _meta.json）。"""
    return OrderedDict(
        (c.name, OrderedDict(desc=c.desc, unit=c.unit,
                             lookahead=c.lookahead, nullable=c.nullable))
        for c in ALL_COLS)
