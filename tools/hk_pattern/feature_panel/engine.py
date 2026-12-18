# -*- coding: utf-8 -*-
"""统一回测引擎：所有信号用同一套统计口径，输出可横向对比的指标。

<b>为什么需要</b>：此前 19 个 backtest_* 脚本各有各的统计实现，
同一个信号在不同脚本里算出的「平均收益」「胜率」不能直接比较，
也没法回答「哪个信号更好」。这里把口径统一。

<b>交易假设（无前视）</b>
  信号在 T 日<b>收盘后</b>即可知（T 日的量比、尾盘结构等都是收盘数据）
  → 买入 T+1 开盘价 → 卖出第 H 个交易日收盘价
  这与面板的标签口径完全一致（<code>fwd_ret{H}d</code>），故引擎直接用面板标签。

<b>基准</b>：同一批样本里「未命中」的样本（即全市场等权）：
  - <b>对照基准</b>：同日全市场所有样本的平均收益（含命中样本）
  - <b>纯基准</b>：同日全市场<b>未命中</b>样本的平均收益（更严格的对照）
  超额 = 命中组均值 − 纯基准；另给出<b>日均超额</b>（逐日算差再平均，
  可消除大盘整体涨跌的干扰，是最可比的口径）。

<b>输出指标</b>
  样本量、命中率、命中组/基准的均值·中位·胜率·标准差、超额、
  分位数（p10/p25/p50/p75/p90）、涨跌停触及比例
"""
import csv
from collections import defaultdict


# ---------------------------------------------------------------- 面板读取

def load_panel(path):
    """读面板 CSV 为 list[dict]（标识列保持字符串，数值列转 float）。"""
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


# ---------------------------------------------------------------- 统计工具

def _stats(vals, prefix=''):
    """一组数值的统计量。"""
    out = {}
    vals = [v for v in vals if v is not None]
    n = len(vals)
    out[prefix + 'n'] = n
    if n == 0:
        for k in ('avg', 'med', 'std', 'win', 'p10', 'p25', 'p75', 'p90',
                  'avg_win', 'avg_lose', 'hit5', 'hit10'):
            out[prefix + k] = None
        return out
    sv = sorted(vals)
    mean = sum(sv) / n
    var = sum((x - mean) ** 2 for x in sv) / n
    wins = [x for x in sv if x > 0]
    loses = [x for x in sv if x <= 0]
    out[prefix + 'avg'] = mean
    out[prefix + 'med'] = sv[n // 2]
    out[prefix + 'std'] = var ** 0.5
    out[prefix + 'win'] = len(wins) / n * 100
    out[prefix + 'p10'] = sv[int(n * 0.10)]
    out[prefix + 'p25'] = sv[int(n * 0.25)]
    out[prefix + 'p75'] = sv[int(n * 0.75)]
    out[prefix + 'p90'] = sv[min(n - 1, int(n * 0.90))]
    out[prefix + 'avg_win'] = (sum(wins) / len(wins)) if wins else None
    out[prefix + 'avg_lose'] = (sum(loses) / len(loses)) if loses else None
    out[prefix + 'hit5'] = sum(1 for x in sv if x >= 5) / n * 100
    out[prefix + 'hit10'] = sum(1 for x in sv if x >= 10) / n * 100
    return out


def build_benchmarks(rows):
    """按交易日分组。"""
    by_date = defaultdict(list)
    for r in rows:
        by_date[r['date']].append(r)
    return dict(by_date)


# ---------------------------------------------------------------- 引擎

class Backtester(object):
    """统一回测器。

    用法：
        bt = Backtester(panel_rows)
        bt.run(signal, holds=(1, 3, 5, 10))
        bt.compare([sig1, sig2], holds=(3,))
    """

    def __init__(self, rows, label_prefix='fwd_ret'):
        self.rows = rows
        self.label_prefix = label_prefix
        self.by_date = build_benchmarks(rows)
        self.results = []

    # -------------------------------------------------- 单信号

    def run(self, sig, holds=(1, 3, 5, 10), dates=None):
        """跑一个信号，返回统计结果 dict。"""
        rows = self.rows if dates is None else [
            r for r in self.rows if r['date'] in dates]
        hits = [r for r in rows if sig(r)]
        hit_keys = {(r['date'], r['code']) for r in hits}
        miss = [r for r in rows if (r['date'], r['code']) not in hit_keys]

        rec = dict(signal=sig.name, desc=getattr(sig, 'desc', ''),
                   total_rows=len(rows), n_hits=len(hits),
                   hit_rate=(len(hits) / len(rows) * 100 if rows else 0.0),
                   n_dates=len(set(r['date'] for r in rows)),
                   dates_hit=len(set(r['date'] for r in hits)))

        for h in holds:
            col = '%s%dd' % (self.label_prefix, h)
            key = 'h%d' % h
            rec[key] = _stats([r[col] for r in hits if r.get(col) is not None], 'hit_')
            rec[key].update(
                _stats([r[col] for r in miss if r.get(col) is not None], 'base_'))

            # 超额
            rec[key]['excess_avg'] = (
                rec[key]['hit_avg'] - rec[key]['base_avg']
                if rec[key]['hit_avg'] is not None
                and rec[key]['base_avg'] is not None else None)
            rec[key]['excess_med'] = (
                rec[key]['hit_med'] - rec[key]['base_med']
                if rec[key]['hit_med'] is not None
                and rec[key]['base_med'] is not None else None)
            rec[key]['excess_win'] = (
                rec[key]['hit_win'] - rec[key]['base_win']
                if rec[key]['hit_win'] is not None
                and rec[key]['base_win'] is not None else None)

            # 日均超额：逐日「命中组均值 − 同日未命中组均值」再平均。
            # <b>按样本加权</b>而非按日等权 —— 信号在普跌日会大量命中
            # （实测某普跌日命中 546 只、另一日只命中 3 只），
            # 按日等权会让「命中数少的日」和「命中数多的日」同权，结论失真。
            day_pure = {}
            for d, dayrows in self.by_date.items():
                if dates is not None and d not in dates:
                    continue
                pv = [r[col] for r in dayrows
                      if r.get(col) is not None and (d, r['code']) not in hit_keys]
                if pv:
                    day_pure[d] = sum(pv) / len(pv)
            # 每个命中样本配它当天的纯基准差，逐样本累加（= 按样本加权）
            exc = []
            for r in hits:
                v = r.get(col)
                b = day_pure.get(r['date'])
                if v is not None and b is not None:
                    exc.append(v - b)
            rec[key]['excess_dayavg'] = (sum(exc) / len(exc)) if exc else None
            rec[key]['excess_dayavg_n'] = len(exc)
            rec[key]['excess_dayavg_win'] = (
                sum(1 for x in exc if x > 0) / len(exc) * 100 if exc else None)
            # 按日等权的版本（仅作参考，用于看超额是否集中在少数几天）
            day_exc = []
            for d in sorted(set(r['date'] for r in hits)):
                hv = [r[col] for r in hits
                      if r['date'] == d and r.get(col) is not None]
                b = day_pure.get(d)
                if hv and b is not None:
                    day_exc.append(sum(hv) / len(hv) - b)
            rec[key]['excess_byday'] = (
                sum(day_exc) / len(day_exc)) if day_exc else None
            rec[key]['excess_byday_n'] = len(day_exc)

            # 期间最大涨幅/最大跌幅
            if h in (5, 10, 20):
                mx = '%smax%dd' % (self.label_prefix, h)
                mn = '%smin%dd' % (self.label_prefix, h)
                mxv = [r[mx] for r in hits if r.get(mx) is not None]
                mnv = [r[mn] for r in hits if r.get(mn) is not None]
                rec[key]['max_avg'] = (sum(mxv) / len(mxv)) if mxv else None
                rec[key]['min_avg'] = (sum(mnv) / len(mnv)) if mnv else None

        self.results.append(rec)
        return rec

    # -------------------------------------------------- 多信号横评

    def compare(self, sigs, holds=(3,), dates=None):
        """跑多个信号并按日均超额排序。"""
        for s in sigs:
            self.run(s, holds=holds, dates=dates)
        key = 'h%d' % holds[0]
        return sorted(
            self.results,
            key=lambda r: -(r[key]['excess_dayavg']
                            if r[key]['excess_dayavg'] is not None else -999))

    # -------------------------------------------------- 样本外检验

    def oos(self, sig, hold=3, split_ratio=0.5, min_samples=200):
        """样本外检验：把交易日分成前后两半，比较两半的超额。

        <b>为什么必须有这一步</b>：在历史上反复调参数，总能找到「看起来很好」的参数。
        若前后两半的超额差异巨大，说明参数是拟合出来的，不是真的有 alpha。
        一个可用的信号应该<b>前后两半超额同号且量级接近</b>。

        返回 dict(前半/后半的样本数与超额、两半之差)。
        """
        col = '%s%dd' % (self.label_prefix, hold)
        dates = sorted(self.by_date)
        if len(dates) < 10:
            return None
        cut = dates[int(len(dates) * split_ratio)]
        first = set(dates[:int(len(dates) * split_ratio)])
        out = dict(split_date=cut, hold=hold)
        for name, dset in (('first', first), ('second', set(dates) - first)):
            rows = [r for r in self.rows if r['date'] in dset]
            hits = [r for r in rows if sig(r)]
            hit_keys = {(r['date'], r['code']) for r in hits}
            miss = [r for r in rows if (r['date'], r['code']) not in hit_keys]
            hv = [r[col] for r in hits if r.get(col) is not None]
            mv = [r[col] for r in miss if r.get(col) is not None]
            if not hv or not mv:
                out[name] = dict(n=len(hits), excess=None)
                continue
            out[name] = dict(
                n=len(hits),
                hit_avg=sum(hv) / len(hv),
                base_avg=sum(mv) / len(mv),
                excess=sum(hv) / len(hv) - sum(mv) / len(mv))
        e1 = out['first']['excess']
        e2 = out['second']['excess']
        out['excess_diff'] = (abs(e1 - e2)
                              if e1 is not None and e2 is not None else None)
        out['same_sign'] = (e1 is not None and e2 is not None
                            and e1 * e2 > 0)
        out['consistent'] = (e1 is not None and e2 is not None
                             and e1 * e2 > 0
                             and abs(e1 - e2) < max(abs(e1), abs(e2), 0.5))
        return out

    # -------------------------------------------------- 参数网格

    def grid(self, sig_factory, hold=3, min_samples=200):
        """参数网格检验：遍历一批信号变体，看「最优参数」是否稳定。

        <b>判读方式</b>（来自旧脚本 backtest_liangbi_surge.py 的教训）：
        若网格中「超额为正」的组合占比接近 50%，说明挑出的最优参数与随机无异，
        不可信；若绝大多数组合都为正，才说明信号本身有效。
        """
        results = []
        for sig in sig_factory:
            rec = self.run(sig, holds=(hold,))
            k = rec['h%d' % hold]
            results.append(dict(
                name=sig.name,
                n=rec['n_hits'],
                excess=k['excess_avg'],
                excess_dayavg=k['excess_dayavg']))
        valid = [r for r in results if r['n'] >= min_samples]
        pos = sum(1 for r in valid if r['excess'] is not None and r['excess'] > 0)
        return dict(rows=results, n_valid=len(valid),
                    n_positive=pos,
                    positive_ratio=(pos / len(valid) * 100 if valid else None))

    # -------------------------------------------------- 分层分析

    def layered(self, sig, feature, quantiles=5, hold=3, dates=None):
        """按某个特征列做分层，看信号在不同特征分位上的表现。

        判断「信号是不是只在某个特定状态下有效」的关键工具。
        """
        rows = self.rows if dates is None else [
            r for r in self.rows if r['date'] in dates]
        col = '%s%dd' % (self.label_prefix, hold)
        hits = [r for r in rows if sig(r) and r.get(col) is not None]
        vals = [r[feature] for r in hits if r.get(feature) is not None]
        if len(vals) < quantiles * 20:
            return []
        vals.sort()
        cuts = [vals[int(len(vals) * i / quantiles)] for i in range(1, quantiles)]
        buckets = [[] for _ in range(quantiles)]
        for r in hits:
            v = r.get(feature)
            if v is None:
                continue
            b = 0
            while b < quantiles - 1 and v >= cuts[b]:
                b += 1
            buckets[b].append(r)
        out = []
        for i, bk in enumerate(buckets):
            if not bk:
                continue
            rs = _stats([r[col] for r in bk])
            out.append(dict(
                quantile=i + 1, feature=feature, n=len(bk),
                avg=rs['avg'], med=rs['med'], win=rs['win'], std=rs['std']))
        return out

    # -------------------------------------------------- IC（信息系数）

    def ic(self, feature, hold=3, dates=None, method='spearman'):
        """计算某特征列与未来收益的 IC（信息系数）。

        IC 衡量「特征值大的样本，未来收益是否系统性更好」。
        经验阈值：|IC| &gt; 0.03 算有效，&gt; 0.05 较强；
        IC_IR = IC 均值 / IC 标准差，衡量稳定性。
        """
        rows = self.rows if dates is None else [
            r for r in self.rows if r['date'] in dates]
        col = '%s%dd' % (self.label_prefix, hold)
        by_date = defaultdict(list)
        for r in rows:
            if r.get(feature) is not None and r.get(col) is not None:
                by_date[r['date']].append((r[feature], r[col]))
        ics = []
        for d, pairs in sorted(by_date.items()):
            if len(pairs) < 30:
                continue
            c = _corr([p[0] for p in pairs], [p[1] for p in pairs], method)
            if c is not None:
                ics.append((d, c))
        if not ics:
            return None
        vals = [x[1] for x in ics]
        mean = sum(vals) / len(vals)
        var = sum((x - mean) ** 2 for x in vals) / len(vals)
        std = var ** 0.5
        return dict(feature=feature, hold=hold, method=method,
                    n_dates=len(ics), ic_mean=mean, ic_std=std,
                    ic_ir=(mean / std if std > 0 else None),
                    ic_abs_mean=(sum(abs(x) for x in vals) / len(vals)),
                    ic_pos_ratio=(sum(1 for x in vals if x > 0) / len(vals) * 100),
                    daily=dict(ics))


def _rank(vals):
    """秩（并列取平均秩）。"""
    order = sorted(range(len(vals)), key=lambda i: vals[i])
    ranks = [0.0] * len(vals)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        r = (i + j) / 2.0 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = r
        i = j + 1
    return ranks


def _corr(xs, ys, method='spearman'):
    n = len(xs)
    if n < 3:
        return None
    if method == 'spearman':
        xs, ys = _rank(xs), _rank(ys)
    mx = sum(xs) / n
    my = sum(ys) / n
    cov = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    vx = sum((a - mx) ** 2 for a in xs)
    vy = sum((b - my) ** 2 for b in ys)
    if vx <= 0 or vy <= 0:
        return None
    return cov / (vx * vy) ** 0.5
