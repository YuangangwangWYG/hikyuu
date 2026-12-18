# -*- coding: utf-8 -*-
"""信号定义层：把「什么样的样本算命中」抽成可复用的对象。

<b>设计目标</b>：新增一个信号的成本 = 实现一个函数，而不是写一整个回测脚本。
信号只负责回答「这一行算不算命中」，所有统计口径由 engine 统一负责。

<b>信号接口</b>
    def signal(row) -> bool        # row 是面板的一行（dict）
也可以是「多条件组合」：
    AND(a, b)、OR(a, b)、NOT(a)、ANY([a, b])

<b>内置信号库</b>（<code>REGISTRY</code>）覆盖当前研究过的几类：
    尾盘抢筹、量比异动、新低反弹、换手异动、突破、均线多头、放量滞涨（见涨出货）
"""
from collections import OrderedDict


# ---------------------------------------------------------------- 组合器

class Signal(object):
    """信号基类：call(row) -> bool。"""

    name = 'signal'
    desc = ''

    def __call__(self, row):
        raise NotImplementedError

    def __repr__(self):
        return '<Signal %s>' % self.name


class Func(Signal):
    """把普通函数包装成 Signal。"""

    def __init__(self, name, fn, desc=''):
        self.name = name
        self.desc = desc
        self._fn = fn

    def __call__(self, row):
        return bool(self._fn(row))


class And(Signal):
    """逻辑与。"""

    def __init__(self, *sigs, **kwargs):
        self.sigs = sigs
        self.name = kwargs.get('name') or ' AND '.join(s.name for s in sigs)
        self.desc = kwargs.get('desc', '')

    def __call__(self, row):
        return all(s(row) for s in self.sigs)


class Or(Signal):
    """逻辑或。"""

    def __init__(self, *sigs, **kwargs):
        self.sigs = sigs
        self.name = kwargs.get('name') or ' OR '.join(s.name for s in sigs)
        self.desc = kwargs.get('desc', '')

    def __call__(self, row):
        return any(s(row) for s in self.sigs)


class Not(Signal):
    """逻辑非。"""

    def __init__(self, sig, **kwargs):
        self.sig = sig
        self.name = kwargs.get('name') or 'NOT(%s)' % sig.name
        self.desc = kwargs.get('desc', '')

    def __call__(self, row):
        return not self.sig(row)


class Any(Signal):
    """命中任一子信号即可（用于「同族信号」的合并统计）。"""

    def __init__(self, sigs, **kwargs):
        self.sigs = list(sigs)
        self.name = kwargs.get('name') or 'ANY(%s)' % ','.join(s.name for s in sigs)
        self.desc = kwargs.get('desc', '')

    def __call__(self, row):
        return any(s(row) for s in self.sigs)


# ---------------------------------------------------------------- 条件助手

def _f(row, key):
    """取数值列，缺失返回 None。"""
    v = row.get(key)
    return v if isinstance(v, (int, float)) else None


def ge(row, key, value):
    """row[key] >= value（缺失时为 False）。"""
    v = _f(row, key)
    return v is not None and v >= value


def gt(row, key, value):
    v = _f(row, key)
    return v is not None and v > value


def le(row, key, value):
    v = _f(row, key)
    return v is not None and v <= value


def lt(row, key, value):
    v = _f(row, key)
    return v is not None and v < value


def between(row, key, lo, hi):
    v = _f(row, key)
    return v is not None and lo <= v <= hi


def is_true(row, key):
    v = row.get(key)
    return v is not None and v != 0


# ---------------------------------------------------------------- 内置信号

def _tail_grab(row):
    """尾盘抢筹：尾盘放量 × 尾盘上涨 × 收盘在当日上沿 × 全天净流入为正。

    全天净流入用面板的 chg_pct > 0 近似替代（面板暂无资金流维度），
    严格版见 screen_tail_grab.py。
    """
    return (ge(row, 'tail_amount_x', 2.0)
            and gt(row, 'tail_ret_pct', 0)
            and ge(row, 'tail_close_pos_pct', 70)
            and gt(row, 'chg_pct', 0))


def _vol_ratio_surge(row):
    """量比异动：5 日量比 ≥ 2 倍。"""
    return ge(row, 'vol_ratio5_x', 2.0)


def _new_low_bounce(row):
    """新低反弹：收盘接近 20 日低点（区间位置 ≤10%）且当日上涨。"""
    return (le(row, 'pos_in_range_pct', 10) and gt(row, 'chg_pct', 0))


def _turnover_progress(row):
    """换手进度异动：相对换手显著放大（20 日量比 ≥ 3）。"""
    return ge(row, 'vol_ratio20_x', 3.0)


def _break_high20(row):
    """突破：收盘创 20 日新高（区间位置 ≥ 99%）且当日上涨。"""
    return (ge(row, 'pos_in_range_pct', 99) and gt(row, 'chg_pct', 0))


def _ma_bull(row):
    """均线多头：收盘 > MA5 > MA10 > MA20。"""
    c, m5, m10, m20 = (_f(row, k) for k in ('close', 'ma5', 'ma10', 'ma20'))
    if None in (c, m5, m10, m20):
        return False
    return c > m5 > m10 > m20


def _volume_stall(row):
    """放量滞涨（见涨出货）：显著放量但涨幅平淡。

    量比 ≥ 2 且涨幅在 [-1%, 3%] 之间 —— 放量却没涨起来，是分歧信号。
    """
    return (ge(row, 'vol_ratio5_x', 2.0)
            and between(row, 'chg_pct', -1.0, 3.0))


def _tail_sell(row):
    """尾盘出货：尾盘放量但尾盘下跌。"""
    return (ge(row, 'tail_amount_x', 2.0) and lt(row, 'tail_ret_pct', 0))


# ---------------------------------------------------------------- 注册表

REGISTRY = OrderedDict()


def _reg(sig):
    REGISTRY[sig.name] = sig
    return sig


_reg(Func('尾盘抢筹', _tail_grab,
          '尾盘放量≥2倍 且 尾盘上涨 且 收盘在当日上沿 且 当日上涨'))
_reg(Func('量比异动', _vol_ratio_surge, '5 日量比 ≥ 2 倍'))
_reg(Func('新低反弹', _new_low_bounce, '收盘在 20 日区间位置≤10% 且 当日上涨'))
_reg(Func('换手异动', _turnover_progress, '20 日量比 ≥ 3 倍'))
_reg(Func('突破新高', _break_high20, '收盘创 20 日新高且当日上涨'))
_reg(Func('均线多头', _ma_bull, '收盘 > MA5 > MA10 > MA20'))
_reg(Func('放量滞涨', _volume_stall, '量比≥2倍 但涨幅在 [-1%,3%]'))
_reg(Func('尾盘出货', _tail_sell, '尾盘放量≥2倍 但尾盘下跌'))


def get(name):
    """按名字取信号。"""
    if name not in REGISTRY:
        raise KeyError('未知信号：%s（可选 %s）'
                       % (name, ', '.join(REGISTRY.keys())))
    return REGISTRY[name]


def build(name):
    """按名字或表达式构造信号。

    支持：
        build('尾盘抢筹')
        build('量比异动 AND 均线多头')
        build('NOT(尾盘出货)')
        build('突破新高 OR 尾盘抢筹')
    """
    name = name.strip()
    if name in REGISTRY:
        return REGISTRY[name]
    # 解析简单表达式（AND/OR/NOT），只支持一层
    for op in (' AND ', ' OR '):
        if op in name:
            parts = name.split(op)
            sigs = [build(p.strip()) for p in parts]
            return And(*sigs, name=name) if op == ' AND ' else Or(*sigs, name=name)
    if name.startswith('NOT(') and name.endswith(')'):
        inner = name[4:-1].strip()
        return Not(build(inner), name=name)
    raise KeyError('无法解析信号：%s（内置 %s）'
                   % (name, ', '.join(REGISTRY.keys())))
