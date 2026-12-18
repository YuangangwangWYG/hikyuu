# -*- coding: utf-8 -*-
"""特征面板的计算引擎：把「日线 + 5 分钟线」算成日频特征行。

<b>核心约束：无前视</b>
每行的特征列只能用<b>该交易日收盘时点已知</b>的信息计算。
实现上通过「按日期升序、只向前看」的结构保证：处理第 D 日时，
所有滚动窗口只取 ≤ D 的数据，基准只取 &lt; D 的数据。

<b>流通股本的处理</b>：换手率需要流通股本，而本地 H5 没有这个字段。
这里用「成交额 ÷ 换手率 ÷ 价格」的口径无法自举（没有换手率），
故改用<b>成交量 / (成交量/成交额)</b> 的思路也不行。
实用做法：用<b>本地 H5 的成交量 ÷ 换手率</b> 无法得到，改为
「成交量（股）÷ 估算流通股本」，其中流通股本由<b>价格 × 成交量 / 成交额</b>…
实际上流通股本无法从 H5 单独恢复，因此面板的换手率<b>不做绝对值</b>，
改用<b>相对换手</b>（成交量 / 过去 N 日均量的倍数），
后者是无量纲且完全可从 H5 得到，信息量等价。
"""
import os
from collections import defaultdict

from . import datasource as ds


def _pct(a, b):
    """a 相对 b 的百分比变化，b 为 0 或 None 时返回 None。"""
    if b is None or b == 0:
        return None
    return (a / b - 1.0) * 100.0


def _ma(vals, n):
    """末尾 n 个值的均值，不足 n 个返回 None。"""
    if len(vals) < n:
        return None
    return sum(vals[-n:]) / n


def _ma_incl(hist, today, n):
    """含今日的 n 日均值：hist 是今日之前的历史。"""
    if len(hist) + 1 < n:
        return None
    return (sum(hist[-(n - 1):]) + today) / n


def _pos_in_range(close, hi, lo):
    """收盘价在 [lo, hi] 区间中的位置（%）。"""
    if hi is None or lo is None or hi <= lo:
        return None
    return (close - lo) / (hi - lo) * 100.0


class PanelBuilder(object):
    """按日期升序逐日算特征。

    用法：
        b = PanelBuilder()
        b.load()
        rows = b.build(start=20261001, end=20261216)
    """

    def __init__(self, data_dir=ds.DATA, markets=('sz', 'sh')):
        self.data_dir = data_dir
        self.markets = markets
        self.daily = None
        self.intra = None
        self.tail_base = None
        self.meta = None

    def load(self):
        """加载全部数据。约 30 秒 / 5000 只 × 7500 个交易日。"""
        self.daily = ds.load_daily(self.data_dir, self.markets)
        self.intra = ds.load_intraday(self.data_dir, self.markets)
        self.tail_base = ds.load_tail_baseline(self.intra)
        self.meta = ds.load_meta(os.path.join(self.data_dir, 'stock.db'))
        return self

    # ------------------------------------------------------------ 滚动状态

    def _init_history(self):
        """建立每只股票的历史序列（收盘价、成交量）。

        滚动窗口（MA5/MA20、高低点、量比）需要跨越 start 之前的历史，
        故这里先把 start 之前的历史全部灌入，只是不输出对应的行。

        注意：均量均线<b>不预先累算</b>，而是在算特征时直接从 vols 的末段取，
        避免「对含 None 的均线序列再求平均」导致永远得不到有效值。
        """
        self.closes = defaultdict(list)   # code -> [close]
        self.vols = defaultdict(list)     # code -> [volume]
        self.highs = defaultdict(list)     # code -> [high]
        self.lows = defaultdict(list)      # code -> [low]

    def _push_history(self, di):
        """把某日的日线推进滚动状态。"""
        for code, r in self.daily.get(di, {}).items():
            self.closes[code].append(r['close'])
            self.vols[code].append(r['volume'])
            self.highs[code].append(r['high'])
            self.lows[code].append(r['low'])

    # ------------------------------------------------------------ 单日计算

    def _row_features(self, di, code, r, prev_r, intr, tail_base):
        """算某只股票某日的特征（不含标签）。"""
        name, board, is_st = self.meta.get(code, ('', '主板', 0))
        close = r['close']
        prev_close = prev_r['close'] if prev_r else None
        amount = r['amount']
        volume = r['volume']

        out = dict(
            date=di, code=code, name=name, board=board, is_st=is_st,
            close=close, open=r['open'], high=r['high'], low=r['low'],
            prev_close=prev_close,
            chg_pct=_pct(close, prev_close),
            amount_amt=amount, vol_shares=volume)

        # 振幅 / 跳空 / 收盘位置
        out['amplitude_pct'] = _pct(r['high'] - r['low'], prev_close)
        out['gap_pct'] = _pct(r['open'], prev_close)
        out['close_pos_pct'] = _pos_in_range(close, r['high'], r['low'])

        # VWAP = 成交额 / 成交量
        out['vwap'] = (amount / volume) if volume > 0 else None
        out['close_above_vwap'] = (1 if (out['vwap'] and close > out['vwap']) else 0)

        # 均线与乖离：MA 含当日（标准口径：MA5 = 最近 5 天收盘均值，含今天）
        cl = self.closes[code]
        for n, key in ((5, 'ma5'), (10, 'ma10'), (20, 'ma20'), (60, 'ma60')):
            out[key] = _ma_incl(cl, close, n)
        out['bias20_pct'] = _pct(close, out['ma20']) if out['ma20'] else None

        # 过去 20 日高低点（含当日，Donchian 口径）
        hs = self.highs[code]
        ls = self.lows[code]
        out['high20'] = max(hs[-19:] + [r['high']]) if len(hs) >= 19 else None
        out['low20'] = min(ls[-19:] + [r['low']]) if len(ls) >= 19 else None
        out['pos_in_range_pct'] = _pos_in_range(close, out['high20'], out['low20'])

        # 过去 N 日收益（今日收盘 vs N 个交易日前的收盘）
        # 注意：closes 里此刻是「今日之前」的历史（今日尚未 push）
        for n, key in ((5, 'ret5_pct'), (10, 'ret10_pct'),
                       (20, 'ret20_pct'), (60, 'ret60_pct')):
            if len(cl) >= n:
                out[key] = _pct(close, cl[-n])
            else:
                out[key] = None

        # 量比（相对过去 N 日均量，均量不含今日）
        vs = self.vols[code]
        for n, key in ((5, 'vol_ratio5_x'), (20, 'vol_ratio20_x')):
            if len(vs) >= n:
                base = sum(vs[-n:]) / n
                out[key] = (volume / base) if base > 0 else None
            else:
                out[key] = None

        # 相对换手：用「成交量 / 过去 20 日均量」代替绝对换手率（H5 无流通股本）
        out['turnover_pct'] = None

        # 盘中结构
        self._fill_intraday(out, intr, tail_base)
        return out

    def _fill_intraday(self, out, intr, tail_base):
        """填充 5 分钟线派生的盘中结构特征。"""
        if not intr:
            for k in ('amount_share_open_pct', 'amount_share_tail_pct',
                      'amount_share_last15_pct', 'tail_amount_x', 'tail_ret_pct',
                      'tail_close_pos_pct', 'open_amount_share_pct',
                      'day_range_pct', 'up_bar_ratio'):
                out[k] = None
            return
        day_amt = intr.get('day_amt', 0.0)
        out['amount_share_open_pct'] = (
            intr.get('open30_amt', 0.0) / day_amt * 100 if day_amt > 0 else None)
        out['amount_share_tail_pct'] = (
            intr.get('tail_amt', 0.0) / day_amt * 100 if day_amt > 0 else None)
        out['amount_share_last15_pct'] = (
            intr.get('tail15_amt', 0.0) / day_amt * 100 if day_amt > 0 else None)
        out['open_amount_share_pct'] = (
            intr.get('first5_amt', 0.0) / day_amt * 100 if day_amt > 0 else None)
        out['up_bar_ratio'] = (
            intr.get('up_bars', 0) / intr.get('n_bars', 1) * 100
            if intr.get('n_bars') else None)

        base = tail_base if tail_base else None
        if base and base > 0:
            out['tail_amount_x'] = intr.get('tail_amt', 0.0) / base
        else:
            out['tail_amount_x'] = None

        c1430 = intr.get('c1430')
        c1500 = intr.get('c1500')
        if c1430 and c1500:
            out['tail_ret_pct'] = (c1500 / c1430 - 1.0) * 100
            out['tail_close_pos_pct'] = _pos_in_range(
                c1500, intr.get('high'), intr.get('low'))
        else:
            out['tail_ret_pct'] = None
            out['tail_close_pos_pct'] = None
        out['day_range_pct'] = _pct(
            intr.get('high', 0) - intr.get('low', 0), out.get('prev_close'))

    # ------------------------------------------------------------ 主流程

    def build(self, start=None, end=None, min_amount=1e6):
        """构建面板行。

        start/end 为 YYYYMMDD；None 表示不限。
        min_amount：当日成交额下限（元），过滤掉流动性过差的标的。

        注意：start 之前的历史只推进<b>一次</b>滚动状态（不输出行），
        重复推进会让所有滚动窗口（均线/收益/量比/高低点）的长度翻倍而算错。
        """
        self._init_history()
        all_dates = sorted(self.daily)

        rows = []
        for di in all_dates:
            if start and di < start:
                # 历史日：只推进滚动状态，不输出行
                self._push_history(di)
                continue
            if end and di > end:
                break
            day = self.daily.get(di, {})
            intra_day = self.intra.get(di, {})
            base_day = self.tail_base.get(di, {})
            prev_day = self.daily.get(self._prev_date(di), {})
            for code, r in day.items():
                if r['amount'] < min_amount:
                    continue
                row = self._row_features(
                    di, code, r, prev_day.get(code),
                    intra_day.get(code), base_day.get(code))
                rows.append(row)
            self._push_history(di)
        return rows

    def _prev_date(self, di):
        """上一个有数据的交易日。"""
        if not hasattr(self, '_date_list'):
            self._date_list = sorted(self.daily)
        idx = self._date_list.index(di)
        return self._date_list[idx - 1] if idx > 0 else None
