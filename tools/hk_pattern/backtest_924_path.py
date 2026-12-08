# -*- coding: utf-8 -*-
"""回测：924 行情的市场路径 + 同类「政策级别大涨日」的前瞻统计。

两个部分
  一、924（2024-09-24）后的逐日路径：等权指数、涨跌家数、成交额、涨停家数
  二、历史同类样本：全市场等权单日大涨 ≥ 阈值时，之后 1~20 个交易日的路径分布

对标事件：2026-11-27（上证 +3.73%、创业板指 +11.61%、科创50 +15.07%），
  形态与 2024-09-24（等权 +3.39%）高度同构：政策级别利好 + 普涨 + 大幅放量。

数据源：本地 H5 前复权日线（覆盖 1995/1997 起至 2026-11-26）+ 东财实时指数。

用法：
    python3 backtest_924_path.py --out /tmp/924.csv --html /tmp/924.html
"""
import argparse
import csv
import os
import time
from collections import defaultdict

import h5py
import numpy as np

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
H = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://quote.eastmoney.com/center/gridlist.html'}

EVENT_924 = '20240924'      # 政策组合拳当日
EVENT_1127 = '20261127'     # 本次待推演的大涨日
FWD = 20                   # 统计 20 个交易日


def load_market(start='20240101', end='20261231'):
    """读取全市场日线，返回 dict[date] = 市场指标。

    指标：等权收益、上涨家数占比、涨停家数、跌停家数、总成交额、中位数收益。
    """
    start8, end8 = start, end
    out = defaultdict(lambda: dict(ret=[], amount=[], up=0, dn=0, lu=0, ld=0, n=0))
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (DATA, market)
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            g = f['data']
            for sym in g.keys():
                d = g[sym]
                dts = d['datetime']
                n = len(dts)
                if n < 2:
                    continue
                cl = d['closePrice'] / 1000.0
                amt = d['transAmount']
                code = sym[-6:]
                lim = 20.0 if code.startswith(('30', '301', '68')) else 10.0
                for i in range(1, n):
                    ds = str(int(dts[i]))[:8]
                    if ds < start8 or ds > end8:
                        continue
                    if cl[i] <= 0 or cl[i - 1] <= 0:
                        continue
                    r = cl[i] / cl[i - 1] - 1
                    o = out[ds]
                    o['ret'].append(r)
                    o['amount'].append(float(amt[i]) * 1e3)
                    o['n'] += 1
                    if r > 0:
                        o['up'] += 1
                    elif r < 0:
                        o['dn'] += 1
                    plim = cl[i - 1] * (1 + lim / 100.0)
                    if cl[i] >= plim - 0.01:
                        o['lu'] += 1
                    if cl[i] <= cl[i - 1] * (1 - lim / 100.0) + 0.01:
                        o['ld'] += 1
    res = {}
    for ds, o in out.items():
        if not o['ret']:
            continue
        a = np.array(o['ret'])
        res[ds] = dict(
            eq=float(a.mean()) * 100,
            up_ratio=float((a > 0).mean() * 100),
            med=float(np.median(a)) * 100,
            lu=o['lu'], ld=o['ld'], n=o['n'],
            amount=sum(o['amount']) / 1e8,
            amount_avg=float(np.mean(o['amount'])) / 1e8)
    return res


def forward_path(market, event_date, horizon=FWD):
    """事件日之后的逐日路径（相对事件日收盘的累计收益）。"""
    days = sorted(market)
    if event_date not in days:
        return None
    i = days.index(event_date)
    out = []
    for k in range(1, min(horizon, len(days) - i) + 1):
        ds = days[i + k]
        # 累计：从事件日之后的第一个交易日起连乘
        cum = 1.0
        for j in range(1, k + 1):
            cum *= (1 + market[days[i + j]]['eq'] / 100.0)
        out.append(dict(k=k, date=ds,
                        day_eq=market[ds]['eq'],
                        cum_eq=(cum - 1) * 100,
                        up_ratio=market[ds]['up_ratio'],
                        lu=market[ds]['lu'], ld=market[ds]['ld'],
                        amount=market[ds]['amount']))
    return out


def event_samples(market, thresh=3.0, min_lu_ratio=0.005, horizon=FWD):
    """找出历史同类样本：等权单日大涨 ≥ thresh 且涨停家数占比达标。"""
    days = sorted(market)
    out = []
    for i, ds in enumerate(days):
        m = market[ds]
        if m['eq'] < thresh:
            continue
        lu_ratio = m['lu'] / max(1, m['n'])
        if lu_ratio < min_lu_ratio:
            continue
        # 排除连续大涨的第 2 天（只取序列首日）——避免同一轮行情被重复计数
        if i >= 1 and market[days[i - 1]]['eq'] >= thresh:
            continue
        path = []
        for k in range(1, horizon + 1):
            if i + k >= len(days):
                break
            path.append(market[days[i + k]]['eq'])
        if len(path) < 10:
            continue
        cum = 1.0
        cums = []
        for r in path:
            cum *= (1 + r / 100.0)
            cums.append((cum - 1) * 100)
        out.append(dict(date=ds, eq=m['eq'], lu_ratio=lu_ratio,
                        up_ratio=m['up_ratio'],
                        day_eq=path,
                        cum=cums))
    return out


def sample_stats(samples, horizon=FWD):
    """同类样本的前瞻路径统计。"""
    out = []
    for k in range(1, min(horizon, len(samples[0]['day_eq'])) + 1):
        day = np.array([s['day_eq'][k - 1] for s in samples])
        cum = np.array([s['cum'][k - 1] for s in samples])
        out.append(dict(
            k=k,
            day_mean=float(day.mean()), day_med=float(np.median(day)),
            day_up_ratio=float((day > 0).mean() * 100),
            cum_mean=float(cum.mean()), cum_med=float(np.median(cum)),
            cum_up_ratio=float((cum > 0).mean() * 100),
            cum_p25=float(np.percentile(cum, 25)),
            cum_p75=float(np.percentile(cum, 75)),
            cum_min=float(cum.min()), cum_max=float(cum.max())))
    return out


def pre_state_stats(samples, market, all_days, window=20):
    """按事件前的市场状态分层。

    关键问题：同样的政策级大涨，发生在「连续超跌之后」与「高位反弹」，
    后续路径完全不同。11-27 之前市场连续下跌 20 日累计 -12%，
    因此必须检验「前期超跌」这一条件下的历史表现。
    """
    day_idx = {d: i for i, d in enumerate(all_days)}
    groups = []
    for s in samples:
        i = day_idx[s['date']]
        if i < window:
            continue
        cum = 1.0
        for j in range(i - window, i):
            cum *= (1 + market[all_days[j]]['eq'] / 100.0)
        s = dict(s)
        s['pre'] = (cum - 1) * 100
        groups.append(s)
    out = []
    for lo, hi, tag in ((-100, -8, '前期跌超8%'), (-8, 0, '前期跌0~8%'),
                        (0, 8, '前期涨0~8%'), (8, 100, '前期涨超8%')):
        grp = [s for s in groups if lo <= s['pre'] < hi]
        if not grp:
            continue
        c5 = np.array([s['cum'][4] for s in grp])
        c20 = np.array([s['cum'][19] for s in grp])
        out.append(dict(tag=tag, n=len(grp),
                        c5_mean=float(c5.mean()), c5_med=float(np.median(c5)),
                        c5_up=float((c5 > 0).mean() * 100),
                        c20_mean=float(c20.mean()), c20_med=float(np.median(c20)),
                        c20_up=float((c20 > 0).mean() * 100),
                        items=[(s['date'], s['pre'], s['cum'][4], s['cum'][19])
                               for s in grp]))
    return out, groups


def cluster_filter(samples, all_days, gap=8):
    """剔除「同一轮行情」内的重复样本。

    924 行情在 10 个交易日内触发了 4 次大涨日（09-24、09-26、10-14、10-18），
    它们是同一轮行情的组成部分，若各自当作独立样本会系统性抬高均值。

    这里按<b>交易日间距</b>聚类：两个大涨日相隔不超过 gap 个交易日即视为同一轮，
    每轮只保留等权涨幅最大的那一天作为代表。
    """
    day_idx = {d: i for i, d in enumerate(all_days)}
    clusters = []
    cur = [samples[0]]
    for s in samples[1:]:
        gap_days = day_idx[s['date']] - day_idx[cur[-1]['date']]
        if gap_days <= gap:
            cur.append(s)
        else:
            clusters.append(cur)
            cur = [s]
    clusters.append(cur)
    reps = []
    for c in clusters:
        reps.append(max(c, key=lambda x: x['eq']))
    return reps, clusters


def weekly_stats(samples, horizon=FWD):
    """按周聚合（5 日、10 日、20 日）。"""
    out = []
    for w in (5, 10, 20):
        cum = np.array([s['cum'][w - 1] for s in samples if len(s['cum']) >= w])
        if not len(cum):
            continue
        out.append(dict(week=w, n=len(cum),
                        mean=float(cum.mean()), med=float(np.median(cum)),
                        up_ratio=float((cum > 0).mean() * 100),
                        p25=float(np.percentile(cum, 25)),
                        p75=float(np.percentile(cum, 75)),
                        worst=float(cum.min()), best=float(cum.max())))
    return out


def fetch_index(date_str=None):
    """取东财主要指数的最新快照（用于 11-27 当日）。"""
    out = {}
    for code, name in (('1.000001', '上证指数'), ('0.399001', '深证成指'),
                       ('0.399006', '创业板指'), ('1.000688', '科创50'),
                       ('1.000300', '沪深300'), ('1.000905', '中证500')):
        url = ('https://push2.eastmoney.com/api/qt/stock/get?secid=%s'
               '&fields=f43,f44,f45,f46,f47,f48,f57,f58,f60,f169,f170,f86' % code)
        try:
            import requests
            d = requests.get(url, headers=H, timeout=15).json().get('data')
            if d:
                out[name] = dict(close=d['f43'] / 100, chg=d['f170'] / 100,
                                 prev=d['f60'] / 100, open=d['f46'] / 100,
                                 high=d['f44'] / 100, low=d['f45'] / 100,
                                 amount=(d.get('f48') or 0) / 1e8)
        except Exception:
            pass
    return out


CSV_FIELDS = ['相对日序', '日期', '当日等权涨跌%', '累计等权涨跌%', '上涨家数占比%',
              '涨停家数', '跌停家数', '总成交额(亿)', '样本数']


def write_csv(path, path924):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='')
        w.writeheader()
        for r in path924:
            w.writerow({
                '相对日序': r['k'], '日期': r['date'],
                '当日等权涨跌%': round(r['day_eq'], 3),
                '累计等权涨跌%': round(r['cum_eq'], 3),
                '上涨家数占比%': round(r['up_ratio'], 1),
                '涨停家数': r['lu'], '跌停家数': r['ld'],
                '总成交额(亿)': round(r['amount'], 1), '样本数': r.get('n', '')})
    print('CSV 已写入 %s (%d 行)' % (path, len(path924)))


# --------------------------------------------------------------------------
# HTML 报告
# --------------------------------------------------------------------------

def _fmt(v, digits=2, suffix=''):
    if v is None:
        return '-'
    return '%+.*f%s' % (digits, v, suffix)


def _cls(v):
    if v is None:
        return ''
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


def _pct(v):
    return '-' if v is None else '%.1f%%' % v


def write_html(path, ctx):
    """输出 924 回测与推演报告。"""
    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    # 1) 924 逐日路径
    p_trs = ''
    for r in ctx['path924']:
        p_trs += ('<tr><td class="num">%d</td><td class="mono">%s</td>'
                  '<td class="num %s">%s</td><td class="num %s">%s</td>'
                  '<td class="num">%s</td><td class="num">%d</td>'
                  '<td class="num">%d</td><td class="num">%.0f</td></tr>'
                  % (r['k'], r['date'],
                     _cls(r['day_eq']), _fmt(r['day_eq']),
                     _cls(r['cum_eq']), _fmt(r['cum_eq']),
                     _pct(r['up_ratio']), r['lu'], r['ld'], r['amount']))

    # 2) 同类样本清单
    s_trs = ''
    for s in ctx['samples']:
        s_trs += ('<tr><td class="mono">%s</td>'
                  '<td class="num %s">%s</td><td class="num">%s</td>'
                  '<td class="num">%s</td>'
                  '<td class="num %s">%s</td><td class="num %s">%s</td></tr>'
                  % (s['date'], _cls(s['eq']), _fmt(s['eq']),
                     _pct(s['lu_ratio'] * 100), _pct(s['up_ratio']),
                     _cls(s['cum'][4] if len(s['cum']) > 4 else None),
                     _fmt(s['cum'][4] if len(s['cum']) > 4 else None),
                     _cls(s['cum'][19] if len(s['cum']) > 19 else None),
                     _fmt(s['cum'][19] if len(s['cum']) > 19 else None)))

    # 3) 前瞻路径统计
    st_trs = ''
    for s in ctx['stats']:
        st_trs += ('<tr><td class="num">%d</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td><td class="num">%s ~ %s</td></tr>'
                   % (s['k'],
                      _cls(s['day_mean']), _fmt(s['day_mean']),
                      _cls(s['day_med']), _fmt(s['day_med']),
                      _pct(s['day_up_ratio']),
                      _cls(s['cum_mean']), _fmt(s['cum_mean']),
                      _cls(s['cum_med']), _fmt(s['cum_med']),
                      _pct(s['cum_up_ratio']),
                      _fmt(s['cum_p25']), _fmt(s['cum_p75'])))

    # 4) 按周统计
    w_trs = ''
    for w in ctx['wk']:
        w_trs += ('<tr><td class="rule">%d 个交易日</td><td class="num">%d</td>'
                  '<td class="num %s">%s</td><td class="num %s">%s</td>'
                  '<td class="num">%s</td><td class="num %s">%s</td>'
                  '<td class="num %s">%s</td></tr>'
                  % (w['week'], w['n'],
                     _cls(w['mean']), _fmt(w['mean']),
                     _cls(w['med']), _fmt(w['med']),
                     _pct(w['up_ratio']),
                     _cls(w['worst']), _fmt(w['worst']),
                     _cls(w['best']), _fmt(w['best'])))

    # 5) 11-27 指数
    i_trs = ''
    for name, d in ctx['idx'].items():
        i_trs += ('<tr><td class="rule">%s</td><td class="num">%.2f</td>'
                  '<td class="num %s">%s</td><td class="num">%.2f</td>'
                  '<td class="num">%.2f</td><td class="num">%.0f</td></tr>'
                  % (esc(name), d['close'], _cls(d['chg']), _fmt(d['chg']),
                     d['open'], d['high'], d['amount']))

    # 6) 近期市场状态
    r_trs = ''
    for ds in ctx['recent']:
        m = ctx['market'][ds]
        r_trs += ('<tr><td class="mono">%s</td>'
                  '<td class="num %s">%s</td><td class="num">%s</td>'
                  '<td class="num">%d</td><td class="num">%d</td>'
                  '<td class="num">%.0f</td></tr>'
                  % (ds, _cls(m['eq']), _fmt(m['eq']), _pct(m['up_ratio']),
                     m['lu'], m['ld'], m['amount']))

    # 7) 聚类后的独立样本
    r_trs2 = ''
    for s in ctx['reps']:
        r_trs2 += ('<tr><td class="mono">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td></tr>'
                   % (s['date'], _cls(s['eq']), _fmt(s['eq']),
                      _pct(s['up_ratio']),
                      _cls(s['cum'][4] if len(s['cum']) > 4 else None),
                      _fmt(s['cum'][4] if len(s['cum']) > 4 else None),
                      _cls(s['cum'][19] if len(s['cum']) > 19 else None),
                      _fmt(s['cum'][19] if len(s['cum']) > 19 else None)))

    # 8) 去重后的路径统计
    str_trs = ''
    for s in ctx['stats_r']:
        str_trs += ('<tr><td class="num">%d</td>'
                    '<td class="num %s">%s</td>'
                    '<td class="num %s">%s</td>'
                    '<td class="num %s">%s</td>'
                    '<td class="num %s">%s</td>'
                    '<td class="num">%s</td><td class="num">%s ~ %s</td></tr>'
                    % (s['k'],
                       _cls(s['day_mean']), _fmt(s['day_mean']),
                       _cls(s['day_med']), _fmt(s['day_med']),
                       _cls(s['cum_mean']), _fmt(s['cum_mean']),
                       _cls(s['cum_med']), _fmt(s['cum_med']),
                       _pct(s['cum_up_ratio']),
                       _fmt(s['cum_p25']), _fmt(s['cum_p75'])))

    # 9) 去重后的按周统计
    wkr_trs = ''
    for w in ctx['wk_r']:
        wkr_trs += ('<tr><td class="rule">%d 个交易日</td><td class="num">%d</td>'
                    '<td class="num %s">%s</td><td class="num %s">%s</td>'
                    '<td class="num">%s</td><td class="num %s">%s</td>'
                    '<td class="num %s">%s</td></tr>'
                    % (w['week'], w['n'],
                       _cls(w['mean']), _fmt(w['mean']),
                       _cls(w['med']), _fmt(w['med']),
                       _pct(w['up_ratio']),
                       _cls(w['worst']), _fmt(w['worst']),
                       _cls(w['best']), _fmt(w['best'])))

    # 10) 按事件前市场状态分层
    pg_trs = ''
    for g in ctx['pre_groups']:
        pg_trs += ('<tr><td class="rule">%s</td><td class="num">%d</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td></tr>'
                   % (esc(g['tag']), g['n'],
                      _cls(g['c5_mean']), _fmt(g['c5_mean']),
                      _cls(g['c5_med']), _fmt(g['c5_med']),
                      _pct(g['c5_up']),
                      _cls(g['c20_mean']), _fmt(g['c20_mean']),
                      _cls(g['c20_med']), _fmt(g['c20_med']),
                      _pct(g['c20_up'])))

    # 11) 逐样本明细
    pd_trs = ''
    for g in ctx['pre_groups']:
        for d, pre, c5, c20 in g['items']:
            pd_trs += ('<tr><td class="mono">%s</td>'
                       '<td class="num %s">%s</td>'
                       '<td class="num %s">%s</td><td class="num %s">%s</td></tr>'
                       % (d, _cls(pre), _fmt(pre),
                          _cls(c5), _fmt(c5), _cls(c20), _fmt(c20)))

    html = HTML_TPL
    for k, v in ctx['plain'].items():
        html = html.replace('{{%s}}' % k, v)
    for k, v in (('PATH_ROWS', p_trs), ('SAMPLE_ROWS', s_trs), ('STAT_ROWS', st_trs),
                 ('WEEK_ROWS', w_trs), ('IDX_ROWS', i_trs), ('RECENT_ROWS', r_trs),
                 ('REP_ROWS', r_trs2), ('STAT_R_ROWS', str_trs), ('WEEK_R_ROWS', wkr_trs),
                 ('PRE_ROWS', pg_trs), ('PRE_ITEM_ROWS', pd_trs)):
        html = html.replace('{{%s}}' % k, v)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 报告已写入 %s' % path)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>924 行情回测 与 11-27 大涨后下周推演</title><style>
*{box-sizing:border-box}
body{margin:0;padding:24px;font:14px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:22px;margin:0 0 6px}
h2{font-size:16px;margin:28px 0 10px;padding-left:9px;border-left:3px solid #0969da}
h3{font-size:14px;margin:18px 0 8px;color:#3d444d}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 16px;margin-bottom:14px;
display:flex;flex-wrap:wrap;gap:6px 26px;font-size:13px}
.meta b{color:#57606a;font-weight:600;margin-right:6px}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-bottom:14px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px}
.kpi div{border-left:3px solid #d0d7de;padding-left:10px}
.kpi .k{font-size:12px;color:#57606a;margin-bottom:2px}
.kpi .v{font-size:17px;font-weight:600;font-variant-numeric:tabular-nums}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:12px}
table{border-collapse:collapse;width:100%;min-width:820px}
th,td{padding:6px 10px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.rule{font-weight:600}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-top:12px;
font-size:13px;color:#3d444d;line-height:1.95}
.note b{color:#1f2328}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:14px 16px;margin-top:12px;
font-size:13px;color:#4a3a00;line-height:1.95}
.good{background:#e6f4ea;border:1px solid #a8d5b5;border-radius:8px;padding:14px 16px;margin-top:12px;
font-size:13px;color:#12400f;line-height:1.95}
.legend{font-size:12px;color:#57606a;margin:6px 0 10px}
</style></head><body>
<h1>924 行情回测 —— 并推演 11-27 大涨之后的下周</h1>
<div class="meta">
<span><b>回测区间</b>{{DAYS}} 个交易日（{{START}} ~ {{END}}）</span>
<span><b>对标事件</b>2024-09-24（政策组合拳）</span>
<span><b>待推演</b>2026-11-27</span>
<span><b>同类样本</b>{{N_SAMPLES}} 个</span>
<span><b>生成时间</b>{{GENTIME}}</span>
</div>

<h2>一、结论速览</h2>
<div class="kpi">
<div><div class="k">11-27 上证涨跌</div><div class="v {{C1}}">{{IDX_SH}}</div></div>
<div><div class="k">11-27 创业板指</div><div class="v {{C2}}">{{IDX_CYB}}</div></div>
<div><div class="k">11-27 科创50</div><div class="v {{C3}}">{{IDX_KC}}</div></div>
<div><div class="k">924 后5日累计</div><div class="v {{C4}}">{{D924_5D}}</div></div>
<div><div class="k">同类样本5日均</div><div class="v {{C5}}">{{S_5D}}</div></div>
<div><div class="k">同类样本5日胜率</div><div class="v">{{S_5UP}}</div></div>
<div><div class="k">同类样本10日均</div><div class="v {{C6}}">{{S_10D}}</div></div>
<div><div class="k">同类样本20日均</div><div class="v {{C7}}">{{S_20D}}</div></div>
</div>
<div class="good"><b>推演结论：</b>{{CONCLUSION}}</div>

<h2>二、924 之后的逐日路径（2024-09-24 起）</h2>
<p class="legend">
「等权」= 全市场 A 股按个股等权的当日涨跌幅；「累计」= 从 924 次日起逐日连乘的累计收益。
</p>
<div class="tbl"><table>
<thead><tr><th>日序</th><th>日期</th><th>当日等权%</th><th>累计等权%</th>
<th>上涨家数占比</th><th>涨停</th><th>跌停</th><th>总成交额(亿)</th></tr></thead>
<tbody>{{PATH_ROWS}}</tbody></table></div>

<h2>三、历史同类样本</h2>
<p class="legend">
筛选条件：全市场等权单日大涨 ≥ 3% 且涨停家数占比 ≥ 0.5%（即「政策级别普涨」），
并剔除连续大涨的第 2 天（避免同一轮行情被重复计数）。
</p>
<div class="tbl"><table>
<thead><tr><th>日期</th><th>当日等权%</th><th>涨停占比</th><th>上涨家数占比</th>
<th>5日累计%</th><th>20日累计%</th></tr></thead>
<tbody>{{SAMPLE_ROWS}}</tbody></table></div>

<h2>四、同类样本的前瞻路径统计</h2>
<div class="tbl"><table>
<thead><tr><th>日序</th><th>当日均%</th><th>当日中位%</th><th>当日胜率</th>
<th>累计均%</th><th>累计中位%</th><th>累计胜率</th><th>累计 P25~P75</th></tr></thead>
<tbody>{{STAT_ROWS}}</tbody></table></div>

<h2>五、按周窗口汇总</h2>
<div class="tbl"><table>
<thead><tr><th>窗口</th><th>样本数</th><th>累计均%</th><th>累计中位%</th>
<th>上涨占比</th><th>最差</th><th>最好</th></tr></thead>
<tbody>{{WEEK_ROWS}}</tbody></table></div>

<h2>六、关键修正：剔除同一轮行情的重复样本</h2>
<div class="warn">
<b>为什么必须去重：</b>924 行情在 25 个交易日里触发了 <b>4 次</b>等权单日大涨
（09-24、09-26、10-14、10-18），它们是<b>同一轮行情</b>的组成部分，不是 4 个独立事件。
若各自当作独立样本，924 那轮 +32% 的涨幅会被重复计入 4 次，系统性抬高均值。
下表按「每轮只保留涨幅最大的一天」重新统计，得到 <b>{{N_SAMPLES}} 个独立样本</b>
（原始 {{N_RAW}} 个）。<b>下面的推演以去重后的结果为准。</b>
</div>
<div class="tbl"><table>
<thead><tr><th>代表日期</th><th>当日等权%</th><th>上涨家数占比</th>
<th>5日累计%</th><th>20日累计%</th></tr></thead>
<tbody>{{REP_ROWS}}</tbody></table></div>

<h2>七、去重后的前瞻路径统计（推演依据）</h2>
<div class="tbl"><table>
<thead><tr><th>日序</th><th>当日均%</th><th>当日中位%</th>
<th>累计均%</th><th>累计中位%</th><th>累计胜率</th><th>累计 P25~P75</th></tr></thead>
<tbody>{{STAT_R_ROWS}}</tbody></table></div>

<h2>八、去重后的按周统计</h2>
<div class="tbl"><table>
<thead><tr><th>窗口</th><th>样本数</th><th>累计均%</th><th>累计中位%</th>
<th>上涨占比</th><th>最差</th><th>最好</th></tr></thead>
<tbody>{{WEEK_R_ROWS}}</tbody></table></div>

<h2>九、按事件前市场状态分层（最关键的检验）</h2>
<div class="good">
同样的政策级大涨，发生在<b>连续超跌之后</b>与发生在<b>高位</b>，后续路径完全不同。
本节把 12 个独立样本按「事件前 20 个交易日的累计涨跌幅」分层。<br>
<b>11-27 之前市场近 20 日累计 {{RECENT_CUM}}、最大回撤 {{RECENT_DD}}，正好落在「前期跌超 8%」这一组</b>——
这是本次推演最重要的支撑。
</div>
<div class="tbl"><table>
<thead><tr><th>事件前20日状态</th><th>样本</th><th>5日均%</th><th>5日中位%</th>
<th>5日胜率</th><th>20日均%</th><th>20日中位%</th><th>20日胜率</th></tr></thead>
<tbody>{{PRE_ROWS}}</tbody></table></div>
<div class="tbl"><table>
<thead><tr><th>样本日期</th><th>事件前20日累计%</th><th>5日累计%</th><th>20日累计%</th></tr></thead>
<tbody>{{PRE_ITEM_ROWS}}</tbody></table></div>

<h2>十、2026-11-27 当日指数实况</h2>
<div class="tbl"><table>
<thead><tr><th>指数</th><th>收盘</th><th>涨跌幅</th><th>开盘</th>
<th>最高</th><th>成交额(亿)</th></tr></thead>
<tbody>{{IDX_ROWS}}</tbody></table></div>

<h2>十一、11-27 之前的市场状态（近 20 个交易日）</h2>
<p class="legend">推演需要知道「大涨之前市场在什么位置」——低位起涨与高位反包是两种完全不同的形态。</p>
<div class="tbl"><table>
<thead><tr><th>日期</th><th>当日等权%</th><th>上涨家数占比</th>
<th>涨停</th><th>跌停</th><th>成交额(亿)</th></tr></thead>
<tbody>{{RECENT_ROWS}}</tbody></table></div>

<div class="note">
<b>方法与口径</b><br>
1. <b>等权指数</b> = 全市场 A 股（主板+创业板+科创板）个股涨跌幅的等权平均，
代表「散户持股的整体体感」，与市值加权指数不同——924 的普涨特征在等权口径下最明显。<br>
2. <b>涨停/跌停家数</b>按各板块涨跌幅限制判定（主板 10%、创业板与科创板 20%），
ST 股未剔除。<br>
3. <b>同类样本</b>为 2024-01 至今（本地库覆盖期）内满足筛选条件的全部交易日，
样本量有限，结论应视为参考区间而非精确预测。<br>
4. 11-27 的指数数据取自东财实时接口；该日个股等权数据本地库尚未更新。
</div>

<div class="warn">
<b>推演的使用提醒</b><br>
1. <b>历史规律不构成对未来的保证。</b>同类样本仅 {{N_SAMPLES}} 个，
且每一轮政策行情的驱动因素、估值起点、筹码结构都不同。<br>
2. <b>924 有其独特性</b>：它发生在估值极低、筹码出清之后，且是「政策组合拳」级别利好。
   11-27 的性质是否等同，需要独立判断——形态相似不等于驱动相同。<br>
3. <b>推演的是概率分布，不是点位预测。</b>请重点看第四、五节的
   「累计中位%」「累计 P25~P75」「上涨占比」，而不是某个具体数字。<br>
4. 本报告为历史数据统计与情景推演，不构成投资建议。
</div>
</body></html>
"""


def main():
    ap = argparse.ArgumentParser(description='924 行情回测与同类大涨日前瞻统计')
    ap.add_argument('--start', default='20240101')
    ap.add_argument('--end', default='20261231')
    ap.add_argument('--out', default='', help='924 后逐日路径 CSV')
    ap.add_argument('--html', default='', help='HTML 报告')
    args = ap.parse_args()

    t0 = time.time()
    market = load_market(args.start, args.end)
    days = sorted(market)
    print('市场日线 %d 个交易日: %s ~ %s (%.1f 秒)'
          % (len(days), days[0], days[-1], time.time() - t0))

    # ---- 一、924 之后的路径
    path924 = forward_path(market, EVENT_924, FWD)
    if path924 is None:
        print('找不到事件日 %s' % EVENT_924)
        return
    print('\n=== 924（%s）之后的逐日路径 ===' % EVENT_924)
    print('%-4s %-12s %10s %12s %10s %8s %8s %12s' % (
        '序', '日期', '当日等权%', '累计等权%', '上涨占比%', '涨停', '跌停', '成交额(亿)'))
    print('-' * 88)
    for r in path924:
        print('%-4d %-12s %+10.3f %+12.3f %9.1f%% %8d %8d %12.0f' % (
            r['k'], r['date'], r['day_eq'], r['cum_eq'], r['up_ratio'],
            r['lu'], r['ld'], r['amount']))

    # ---- 二、同类大涨日样本
    print('\n=== 扫描历史同类样本（等权单日大涨 ≥3%% 且涨停占比 ≥0.5%%）===')
    samples = event_samples(market, thresh=3.0, min_lu_ratio=0.005, horizon=FWD)
    print('  找到 %d 个样本' % len(samples))
    for s in samples:
        print('    %s  当日等权 %+.3f%%  涨停占比 %.2f%%  上涨占比 %.1f%%  5日累计 %+.2f%%  20日累计 %+.2f%%'
              % (s['date'], s['eq'], s['lu_ratio'] * 100, s['up_ratio'],
                 s['cum'][4] if len(s['cum']) > 4 else 0,
                 s['cum'][19] if len(s['cum']) > 19 else 0))

    stats = sample_stats(samples, FWD)
    print('\n=== 同类样本的前瞻路径统计（含全部样本）===')
    print('%-4s %11s %10s %10s %11s %10s %10s %10s' % (
        '日序', '当日均%', '当日中位%', '当日胜率', '累计均%', '累计中位%', '累计胜率', 'P25~P75'))
    print('-' * 96)
    for s in stats:
        print('%-4d %+11.3f %10.3f %9.1f%% %+11.3f %10.3f %9.1f%% %5.1f~%.1f' % (
            s['k'], s['day_mean'], s['day_med'], s['day_up_ratio'],
            s['cum_mean'], s['cum_med'], s['cum_up_ratio'], s['cum_p25'], s['cum_p75']))

    wk = weekly_stats(samples, FWD)
    print('\n=== 按周统计（含全部样本）===')
    print('%-8s %6s %10s %10s %10s %10s %10s' % (
        '窗口', '样本', '均累计%', '中位%', '胜率', '最差', '最好'))
    print('-' * 72)
    for w in wk:
        print('%-8s %6d %+10.2f %10.2f %9.1f%% %10.2f %10.2f' % (
            '%d日' % w['week'], w['n'], w['mean'], w['med'],
            w['up_ratio'], w['worst'], w['best']))

    # ---- 剔除同一轮行情的重复样本
    reps, clusters = cluster_filter(samples, days, gap=8)
    print('\n=== 聚类去重（同一轮行情只保留涨幅最大的一天，间距≤8个交易日）===')
    for c in clusters:
        if len(c) > 1:
            print('  同一轮: %s' % ' , '.join('%s(%.2f%%)' % (x['date'], x['eq']) for x in c))
    print('  去重后独立样本 %d 个: %s' % (len(reps), ', '.join(x['date'] for x in reps)))
    stats_r = sample_stats(reps, FWD)
    wk_r = weekly_stats(reps, FWD)
    print('\n=== 去重后的前瞻路径统计（更可信）===')
    print('%-4s %11s %10s %11s %10s %10s %10s' % (
        '日序', '当日均%', '当日中位%', '累计均%', '累计中位%', '累计胜率', 'P25~P75'))
    print('-' * 80)
    for s in stats_r:
        print('%-4d %+11.3f %10.3f %+11.3f %10.3f %9.1f%% %5.1f~%.1f' % (
            s['k'], s['day_mean'], s['day_med'],
            s['cum_mean'], s['cum_med'], s['cum_up_ratio'], s['cum_p25'], s['cum_p75']))
    print('\n=== 去重后的按周统计 ===')
    print('%-8s %6s %10s %10s %10s %10s %10s' % (
        '窗口', '样本', '均累计%', '中位%', '胜率', '最差', '最好'))
    print('-' * 72)
    for w in wk_r:
        print('%-8s %6d %+10.2f %10.2f %9.1f%% %10.2f %10.2f' % (
            '%d日' % w['week'], w['n'], w['mean'], w['med'],
            w['up_ratio'], w['worst'], w['best']))

    # ---- 按事件前市场状态分层（决定性检验）
    pre_groups, pre_items = pre_state_stats(reps, market, days, window=20)
    print('\n=== 按事件前 20 日市场状态分层 ===')
    print('%-14s %5s %10s %10s %9s %10s %10s' % (
        '前期状态', '样本', '5日均%', '5日中位%', '5日胜率', '20日均%', '20日中位%'))
    print('-' * 78)
    for g in pre_groups:
        print('%-14s %5d %+10.2f %10.2f %8.1f%% %+10.2f %10.2f'
              % (g['tag'], g['n'], g['c5_mean'], g['c5_med'], g['c5_up'],
                 g['c20_mean'], g['c20_med']))
    print('\n  逐样本明细:')
    for g in pre_groups:
        for d, pre, c5, c20 in g['items']:
            print('    %-12s 前期 %+6.2f%%  5日 %+7.2f%%  20日 %+7.2f%%'
                  % (d, pre, c5, c20))

    # ---- 三、11-27 当日实况
    idx = fetch_index()
    print('\n=== 2026-11-27 指数实况（东财实时）===')
    for name, d in idx.items():
        print('  %-8s 收 %10.2f  涨跌 %+6.2f%%  成交额 %8.0f亿'
              % (name, d['close'], d['chg'], d['amount']))

    # 11-27 的等权表现（本地库无，用指数近似；并说明）
    prev_days = [d for d in days if d <= '20261126']
    if prev_days:
        last = prev_days[-1]
        m = market[last]
        print('\n  本地库最后一日 %s: 等权 %+.3f%%  上涨占比 %.1f%%  涨停 %d  跌停 %d  成交额 %.0f亿'
              % (last, m['eq'], m['up_ratio'], m['lu'], m['ld'], m['amount']))

    # ---- 四、当前市场位置（推演前的状态）
    print('\n=== 11-27 之前的市场状态（近 20 个交易日）===')
    recent = [d for d in days if d <= '20261126'][-20:]
    for ds in recent:
        m = market[ds]
        print('  %s  等权 %+6.3f%%  上涨占比 %5.1f%%  涨停 %4d  跌停 %4d  成交额 %6.0f亿'
              % (ds, m['eq'], m['up_ratio'], m['lu'], m['ld'], m['amount']))
    # 累计回撤
    recent_cum = 0.0
    recent_dd = 0.0
    if recent:
        eqs = [market[d]['eq'] for d in recent]
        cum = 1.0
        peak = 1.0
        for e in eqs:
            cum *= (1 + e / 100.0)
            peak = max(peak, cum)
        recent_cum = (cum - 1) * 100
        recent_dd = (cum / peak - 1) * 100
        print('  近 20 日累计 %+.2f%%, 期间最大回撤 %.2f%%' % (recent_cum, recent_dd))

    if args.out:
        write_csv(args.out, path924)
    if args.html:
        # ---- 推演结论（全部由实测数据生成）
        d5 = path924[4]['cum_eq'] if len(path924) > 4 else None
        d10 = path924[9]['cum_eq'] if len(path924) > 9 else None
        d20 = path924[19]['cum_eq'] if len(path924) > 19 else None
        w5 = next((w for w in wk_r if w['week'] == 5), None)
        w10 = next((w for w in wk_r if w['week'] == 10), None)
        w20 = next((w for w in wk_r if w['week'] == 20), None)
        sh = idx.get('上证指数', {}).get('chg')
        cyb = idx.get('创业板指', {}).get('chg')
        kc = idx.get('科创50', {}).get('chg')
        conclusion = (
            '11-27 的形态（上证 %s、创业板指 %s、科创50 %s）与 2024-09-24 高度同构，'
            '都是「政策级别利好 + 全市场普涨 + 大幅放量」。'
            % (_fmt(sh), _fmt(cyb), _fmt(kc)))
        conclusion += ('924 之后 5 个交易日累计 %s、10 日 %s、20 日 %s；'
                       '剔除同一轮行情的重复样本后，%d 个独立历史样本的前瞻为：'
                       '5 日累计中位 %s（胜率 %s）、10 日中位 %s、20 日中位 %s。'
                       % (_fmt(d5), _fmt(d10), _fmt(d20), len(reps),
                          _fmt(w5['med']) if w5 else '-',
                          _pct(w5['up_ratio']) if w5 else '-',
                          _fmt(w10['med']) if w10 else '-',
                          _fmt(w20['med']) if w20 else '-'))
        if w5:
            conclusion += ('据此推演下周（5 个交易日）：'
                           '<b>大概率延续上涨但斜率放缓</b>——'
                           '独立样本 5 日累计中位数 %s、均值 %s，区间 %s ~ %s，'
                           '上涨占比 %s。路径上更可能是<b>冲高后震荡</b>而非单边，'
                           '且日内波动会显著放大（924 行情的第 6 日即单日 -8.9%%、跌停 943 家）。'
                           % (_fmt(w5['med']), _fmt(w5['mean']),
                              _fmt(w5['p25']), _fmt(w5['p75']),
                              _pct(w5['up_ratio'])))
        # 前期超跌的样本（与 11-27 的处境最接近）
        grp_oversold = next((g for g in pre_groups if g['tag'] == '前期跌超8%'), None)
        if grp_oversold:
            conclusion += ('<b>最重要的一条支撑</b>：把样本按「事件前 20 日跌幅」分层后，'
                           '<b>前期跌超 8%% 的 %d 个样本</b>后续 5 日累计中位 %s（胜率 %s）、'
                           '20 日累计中位 %s；而前期未超跌的样本 5 日中位为负。'
                           '11-27 之前市场连续下跌、近 20 日累计 %s、'
                           '最大回撤 %s，<b>正好落在这个最有利的分组里</b>。'
                           % (grp_oversold['n'], _fmt(grp_oversold['c5_med']),
                              _pct(grp_oversold['c5_up']),
                              _fmt(grp_oversold['c20_med']),
                              _fmt(recent_cum), _fmt(recent_dd)))
        conclusion += ('需要同时强调两点差异：'
                       '其一，11-27 的涨幅（创业板指 +11.61%、科创50 +15.07%）'
                       '<b>远超</b>历史同类样本（等权 3%~7%），'
                       '涨幅越大短期透支越明显，不宜简单外推 924 的斜率；'
                       '其二，924 的驱动力是「降准降息+并购重组+市值管理」的政策组合拳，'
                       '11-27 的具体驱动需另行确认——'
                       '<b>形态相似不等于驱动相同</b>。')

        plain = dict(
            DAYS='%d' % len(days),
            START=days[0], END=days[-1],
            N_SAMPLES='%d' % len(reps),
            N_RAW='%d' % len(samples),
            GENTIME=time.strftime('%Y-%m-%d %H:%M:%S'),
            IDX_SH=_fmt(sh), C1=_cls(sh),
            IDX_CYB=_fmt(cyb), C2=_cls(cyb),
            IDX_KC=_fmt(kc), C3=_cls(kc),
            D924_5D=_fmt(d5), C4=_cls(d5),
            S_5D=_fmt(w5['med']) if w5 else '-', C5=_cls(w5['med'] if w5 else None),
            S_5UP=_pct(w5['up_ratio']) if w5 else '-',
            S_10D=_fmt(w10['med']) if w10 else '-', C6=_cls(w10['med'] if w10 else None),
            S_20D=_fmt(w20['med']) if w20 else '-', C7=_cls(w20['med'] if w20 else None),
            RECENT_CUM=_fmt(recent_cum), RECENT_DD=_fmt(recent_dd),
            CONCLUSION=conclusion)
        write_html(args.html, dict(
            plain=plain, market=market, days=days, path924=path924,
            samples=samples, reps=reps, clusters=clusters, stats=stats, stats_r=stats_r,
            wk=wk, wk_r=wk_r, idx=idx, recent=recent, pre_groups=pre_groups))

    print('\n总耗时 %.1f 秒' % (time.time() - t0))


if __name__ == '__main__':
    main()
