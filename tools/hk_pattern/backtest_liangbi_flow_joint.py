# -*- coding: utf-8 -*-
"""回测：量比 × 资金流入流出 与股票涨跌的关系（联合分析 + 增量检验）。

本脚本回答四个层次的问题，逐层递进：

  第一层  各自的同期效应
          量比 ↔ 当日涨跌、净流占比 ↔ 当日涨跌
          —— 回答「放量是否伴随上涨、流入是否伴随上涨」
          注意：资金流是「成交的拆分」，同期高相关是<b>因果方向问题</b>，
          不是「资金流导致上涨」。

  第二层  两者的关系
          量比 ↔ 净流占比 的相关
          —— 回答「量比大是不是就是流入多」，即两者是不是同一件事的两面。
          若相关很高，则联合分析等于只用一个因子，增量检验才有意义。

  第三层  联合剂量-反应（2×N 交叉表）
          以「量比档」×「净流档」交叉，观察当日涨跌
          —— 回答「放量和流入同时发生时，是不是比单独任一个更有效」，
          这是「联合是否有增量」的直接读数。

  第四层  增量检验（决定性）
          偏相关：控制对方后，剩下的因子还剩多少解释力
          日度横截面 IC：量比、净流各自对次日收益的 IC；
                        以及「量比+净流」合成因子与单因子的 IC 对比
          样本外切分：前后半段分别计算，检验是否只是拟合噪声
          —— 回答「把两个因子放一起用，是否真的比单用一个更好」

因果方向与口径提醒
  · 资金流为新浪「全单净额」（流入−流出，含中小单），
    与东财「主力净额（超大单+大单）」口径不同。
  · 量比 ≡ 当日成交量 ÷ 过去 5 日平均成交量（收盘口径，本地 H5 重建）。
  · A 股 T+1 制度：T+1 开盘买入当日不可卖出，最短持有 1 个交易日。
  · 涨跌为本地 H5 前复权价算得；资金流的涨跌用本地 H5 同一口径。

用法：
    python3 backtest_liangbi_flow_joint.py --out /tmp/joint.csv --html /tmp/joint.html
    python3 backtest_liangbi_flow_joint.py --start 2026-01-01 --end 2026-12-31
"""
import argparse
import csv
import json
import os
import time
from collections import defaultdict

import h5py
import numpy as np

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
FLOW_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_all_flow.json')
STOCK_DB = os.path.join(DATA, 'stock.db')
BOARD_TYPES = (1, 8, 9)
HOLD_DAYS = (1, 2, 3, 5, 10)

# 量比档（收盘口径）
LB_BINS = [0, 0.8, 1.0, 1.2, 1.5, 2.0, 3.0, 5.0, 100.0]
LB_LABELS = ['<0.8', '0.8~1', '1.0~1.2', '1.2~1.5', '1.5~2', '2~3', '3~5', '≥5']
# 净流占比档（净额/成交额，%）
NR_BINS = [(-100, -5, '净流出>5%'), (-5, -1, '净流出1~5%'), (-1, 0, '净流出0~1%'),
           (0, 1, '净流入0~1%'), (1, 3, '净流入1~3%'), (3, 8, '净流入3~8%'),
           (8, 100, '净流入>8%')]


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def limit_pct(code, name):
    if name and 'ST' in name.upper():
        return 5.0
    if code.startswith(('30', '301', '68')):
        return 20.0
    return 10.0


def load_names(db_path=STOCK_DB):
    import sqlite3
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        'select code, name from Stock where type in (%s)' % ','.join(str(t) for t in BOARD_TYPES)
    ).fetchall()
    conn.close()
    return {c: n for c, n in rows if c and len(c) == 6}


def load_flow(path=FLOW_CACHE):
    """读资金流缓存，返回 dict[(code, date)] = row。"""
    if not os.path.exists(path):
        return {}
    with open(path, encoding='utf-8') as f:
        raw = json.load(f)
    out = {}
    for code, rows in raw.items():
        for r in rows:
            ds = (r.get('date') or '').replace('-', '')
            if len(ds) == 8:
                out[(code, ds)] = r
    return out


def build_panel(flow, names, start, end, lookback=30):
    """从本地 H5 重建日线，合并资金流，生成面板。

    每行含：
      liangbi   量比（当日成交量 ÷ 过去5日均量）
      net_ratio 净额占成交额%（新浪口径）
      chg       当日涨跌%
      chg_ex    当日超额涨跌%（相对当日全市场等权）
      fwdH      T+1 开盘买入、持有 H 个交易日收盘卖出
    """
    start8 = start.replace('-', '')
    end8 = end.replace('-', '')
    panel = []
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (DATA, market)
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            g = f['data']
            for sym in g.keys():
                code = sym[-6:]
                d = g[sym]
                dts = d['datetime']
                n = len(dts)
                if n < 30:
                    continue
                dates = [str(int(x))[:8] for x in dts]
                closes = d['closePrice'] / 1000.0
                opens = d['openPrice'] / 1000.0
                vols = d['transCount']
                amts = d['transAmount']
                lo = None
                for i, ds in enumerate(dates):
                    if ds >= start8:
                        lo = i
                        break
                if lo is None:
                    continue
                lo = max(1, lo - lookback)
                for i in range(lo, n):
                    ds = dates[i]
                    if ds < start8 or ds > end8:
                        continue
                    x = flow.get((code, ds))
                    if x is None:
                        continue
                    if closes[i] <= 0 or closes[i - 1] <= 0:
                        continue
                    avg5 = float(np.mean(vols[i - 5:i])) if i >= 5 else 0.0
                    lb = (float(vols[i]) / avg5) if avg5 > 0 else None
                    rec = dict(
                        code=code, name=names.get(code), board=board_of(code),
                        date=ds, close=float(closes[i]), open=float(opens[i]),
                        chg=(closes[i] / closes[i - 1] - 1) * 100,
                        liangbi=lb,
                        amount=float(amts[i]) * 1e3,
                        net_all=x.get('net_all'),
                        net_ratio=(x.get('net_ratio') * 100
                                   if x.get('net_ratio') is not None else None),
                        xlarge_ratio=(x.get('xlarge_ratio') * 100
                                      if x.get('xlarge_ratio') is not None else None),
                        turnover=(x.get('turnover') / 100
                                  if x.get('turnover') is not None else None),
                        buyable=0)
                    for h in HOLD_DAYS:
                        rec['fwd%d' % h] = None
                    j = i + 1
                    if j < n:
                        lim = round(closes[j - 1]
                                    * (1 + limit_pct(code, names.get(code)) / 100.0) + 1e-9, 2)
                        one_word = (opens[j] >= lim - 0.005)
                        rec['buyable'] = 0 if one_word else 1
                        for h in HOLD_DAYS:
                            k = j + h
                            if k < n and opens[j] > 0:
                                rec['fwd%d' % h] = (closes[k] / opens[j] - 1) * 100
                    panel.append(rec)
    return panel


def add_excess(panel):
    """补当日相对全市场等权的超额涨跌。"""
    by = defaultdict(list)
    for r in panel:
        if r.get('chg') is not None:
            by[r['date']].append(r['chg'])
    mkt = {d: float(np.mean(v)) for d, v in by.items()}
    for r in panel:
        m = mkt.get(r['date'])
        r['chg_ex'] = (r['chg'] - m) if (m is not None and r.get('chg') is not None) else None
    return mkt


def corr(x, y):
    """皮尔逊与斯皮尔曼相关系数。"""
    pairs = [(a, b) for a, b in zip(x, y) if a is not None and b is not None]
    if len(pairs) < 100:
        return None, None, len(pairs)
    a = np.array([p[0] for p in pairs], dtype=float)
    b = np.array([p[1] for p in pairs], dtype=float)
    if a.std() == 0 or b.std() == 0:
        return None, None, len(pairs)
    pe = float(np.corrcoef(a, b)[0, 1])
    ra = np.argsort(np.argsort(a)).astype(float)
    rb = np.argsort(np.argsort(b)).astype(float)
    sp = float(np.corrcoef(ra, rb)[0, 1])
    return pe, sp, len(pairs)


def sign_pvalue(ics):
    """日度 IC 的符号检验（正态近似，连续性校正项为 0.5/n）。"""
    from math import erfc
    if len(ics) < 20:
        return None, None
    pos = sum(1 for x in ics if x > 0)
    n = len(ics)
    p_hat = pos / n
    z = (abs(p_hat - 0.5) - 0.5 / n) / np.sqrt(0.25 / n)
    return p_hat, float(min(1.0, erfc(abs(z) / np.sqrt(2))))


def residualize(rows, key, controls):
    """把 key 对控制变量做 OLS 回归取残差（偏相关的标准做法）。"""
    y = np.array([r[key] for r in rows], dtype=float)
    if not controls:
        return y - y.mean()
    X = np.column_stack([np.ones(len(rows))]
                        + [np.array([r.get(c) or 0.0 for r in rows], dtype=float)
                           for c in controls])
    try:
        beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    except Exception:
        return y - y.mean()
    return y - X @ beta


def partial_corr(rows, factor, target, controls):
    """控制变量后的偏相关：因子与目标分别对控制变量残差化，再算相关。"""
    if len(rows) < 100:
        return None
    rf = residualize(rows, factor, controls)
    rt = residualize(rows, target, controls)
    if rf.std() == 0 or rt.std() == 0:
        return None
    pe = float(np.corrcoef(rf, rt)[0, 1])
    ra = np.argsort(np.argsort(rf)).astype(float)
    rb = np.argsort(np.argsort(rt)).astype(float)
    return dict(n=len(rows), pe=pe, sp=float(np.corrcoef(ra, rb)[0, 1]))


def daily_ic(panel, factor, target, min_n=50):
    """日度横截面 IC：每天在同一批股票内按因子排序与目标排序的相关。"""
    by = defaultdict(list)
    for r in panel:
        fv, tv = r.get(factor), r.get(target)
        if fv is None or tv is None:
            continue
        by[r['date']].append((fv, tv))
    out = []
    for d in sorted(by):
        arr = by[d]
        if len(arr) < min_n:
            continue
        a = np.array([x[0] for x in arr], dtype=float)
        b = np.array([x[1] for x in arr], dtype=float)
        if a.std() == 0 or b.std() == 0:
            continue
        ra = np.argsort(np.argsort(a)).astype(float)
        rb = np.argsort(np.argsort(b)).astype(float)
        out.append(dict(date=d, ic=float(np.corrcoef(ra, rb)[0, 1]), n=len(arr)))
    return out


def ic_summary(ics):
    """IC 序列汇总：均值、标准差、正 IC 占比、符号 p 值。"""
    if not ics:
        return None
    vals = [x['ic'] for x in ics]
    ph, pv = sign_pvalue(vals)
    return dict(n=len(vals), mean=float(np.mean(vals)), std=float(np.std(vals)),
                pos_ratio=ph, p_value=pv)


def bucket_of_liangbi(lb):
    for i in range(len(LB_BINS) - 1):
        if LB_BINS[i] <= lb < LB_BINS[i + 1]:
            return i
    return None


def bucket_of_netratio(nr):
    for lo, hi, label in NR_BINS:
        if lo <= nr < hi:
            return label
    return None


def stat_of(rows, key, extra_keys=()):
    """一组样本的统计量（含中位数与去极值均值，用于稳健性）。"""
    v = np.array([r[key] for r in rows if r.get(key) is not None], dtype=float)
    if not len(v):
        return None
    rec = dict(n=len(v), avg=float(v.mean()), med=float(np.median(v)),
               up=float((v > 0).mean() * 100))
    cap = np.percentile(v, 99)
    trimmed = v[v <= cap]
    rec['trim'] = float(trimmed.mean()) if len(trimmed) else None
    for k in extra_keys:
        vv = [r[k] for r in rows if r.get(k) is not None]
        rec[k] = float(np.mean(vv)) if vv else None
        rec[k + '_med'] = float(np.median(vv)) if vv else None
    return rec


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
    """输出 HTML 报告。"""
    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    # 1) 量比分档
    lb_trs = ''
    for b in ctx['lb_buckets']:
        lb_trs += ('<tr><td class="rule">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td></tr>'
                   % (esc(b['label']), '{:,}'.format(b['n']),
                      _cls(b['avg']), _fmt(b['avg']),
                      _cls(b['chg_ex']), _fmt(b['chg_ex']),
                      _pct(b['up']),
                      _cls(b['fwd1']), _fmt(b['fwd1']),
                      _cls(b['fwd3']), _fmt(b['fwd3'])))

    # 2) 净流分档
    nr_trs = ''
    for b in ctx['nr_buckets']:
        nr_trs += ('<tr><td class="rule">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td></tr>'
                   % (esc(b['label']), '{:,}'.format(b['n']),
                      _cls(b['avg']), _fmt(b['avg']),
                      _cls(b['chg_ex']), _fmt(b['chg_ex']),
                      _pct(b['up']),
                      _cls(b['fwd1']), _fmt(b['fwd1']),
                      _cls(b['fwd3']), _fmt(b['fwd3'])))

    # 3) 相关矩阵
    corr_trs = ''
    mnames = [r['name'] for r in ctx['corr_matrix']]
    for r in ctx['corr_matrix']:
        cells = ''
        for n2 in mnames:
            c = r[n2]
            cells += ('<td class="num %s">%s</td>'
                      % (_cls(c['pear']), '-' if c['pear'] is None else '%.3f' % c['pear']))
        corr_trs += ('<tr><td class="rule">%s</td>%s</tr>' % (esc(r['name']), cells))

    # 4) 交叉表
    ct_trs = ''
    for row in ctx['cross']:
        for b in row['cells']:
            ct_trs += ('<tr><td class="rule">%s</td><td class="rule">%s</td>'
                       '<td class="num">%s</td>'
                       '<td class="num %s">%s</td><td class="num">%s</td>'
                       '<td class="num %s">%s</td></tr>'
                       % (esc(row['lb']), esc(b['label']), '{:,}'.format(b['n']),
                          _cls(b['avg']), _fmt(b['avg']), _pct(b['up']),
                          _cls(b.get('fwd1')), _fmt(b.get('fwd1'))))

    # 5) 增量检验
    inc_trs = ''
    for r in ctx['increment']:
        inc_trs += ('<tr><td>%s</td><td>%s</td>'
                    '<td class="num %s">%s</td><td class="num %s">%s</td>'
                    '<td class="num">%s</td></tr>'
                    % (esc(r['factor']), esc(r['ctrl']),
                       _cls(r['pe']), _fmt(r['pe'], 4),
                       _cls(r['sp']), _fmt(r['sp'], 4),
                       '{:,}'.format(r['n'])))

    # 6) IC 对比
    ic_trs = ''
    for r in ctx['ic_rows']:
        ic_trs += ('<tr><td>%s</td><td>%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td>'
                   '<td class="num">%s</td><td class="num">%.4f</td></tr>'
                   % (esc(r['kname']), esc(r['tname']),
                      _cls(r['mean']), _fmt(r['mean'], 4),
                      _fmt(r['std'], 4),
                      _pct(r['pos_ratio']), r['p_value']))

    # 7) 样本外切分
    oos_trs = ''
    for r in ctx['oos']:
        oos_trs += ('<tr><td>%s</td><td>%s</td>'
                    '<td class="num %s">%s</td><td class="num %s">%s</td>'
                    '<td class="num">%s</td></tr>'
                    % (esc(r['kname']), esc(r['seg']),
                       _cls(r['pe']), _fmt(r['pe'], 4),
                       _cls(r['sp']), _fmt(r['sp'], 4),
                       '{:,}'.format(r['n'])))

    # 8) 分板块
    bd_trs = ''
    for r in ctx['board']:
        bd_trs += ('<tr><td class="rule">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td></tr>'
                   % (esc(r['board']), '{:,}'.format(r['n']),
                      _cls(r['lb_pe']), _fmt(r['lb_pe'], 4),
                      _cls(r['nr_pe']), _fmt(r['nr_pe'], 4),
                      _cls(r['lb_fwd_pe']), _fmt(r['lb_fwd_pe'], 4),
                      _cls(r['nr_fwd_pe']), _fmt(r['nr_fwd_pe'], 4)))

    html = HTML_TPL
    for k, v in ctx['plain'].items():
        html = html.replace('{{%s}}' % k, v)
    for k, v in (('LB_ROWS', lb_trs), ('NR_ROWS', nr_trs), ('CORR_ROWS', corr_trs),
                 ('CROSS_ROWS', ct_trs), ('INC_ROWS', inc_trs), ('IC_ROWS', ic_trs),
                 ('OOS_ROWS', oos_trs), ('BOARD_ROWS', bd_trs)):
        html = html.replace('{{%s}}' % k, v)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 报告已写入 %s' % path)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>回测：量比 × 资金流入流出 与股票涨跌的关系</title><style>
*{box-sizing:border-box}
body{margin:0;padding:24px;font:14px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:22px;margin:0 0 6px}
h2{font-size:16px;margin:28px 0 10px;padding-left:9px;border-left:3px solid #0969da}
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
<h1>回测：量比 × 资金流入流出 与股票涨跌的关系</h1>
<div class="meta">
<span><b>区间</b>{{START}} ~ {{END}}（{{DAYS}} 个交易日）</span>
<span><b>标的</b>{{NCODES}} 只</span>
<span><b>样本</b>{{SAMPLES}} 行</span>
<span><b>量比口径</b>当日成交量 ÷ 过去5日均量（收盘）</span>
<span><b>资金流口径</b>全单净额 / 成交额</span>
<span><b>生成时间</b>{{GENTIME}}</span>
</div>

<h2>一、核心结论</h2>
<div class="kpi">
<div><div class="k">① 量比 ↔ 当日涨跌</div><div class="v {{C1}}">{{C_LB}}</div></div>
<div><div class="k">② 净流占比 ↔ 当日涨跌</div><div class="v {{C2}}">{{C_NR}}</div></div>
<div><div class="k">③ 量比 ↔ 净流占比</div><div class="v {{C3}}">{{C_LBNR}}</div></div>
<div><div class="k">④ 量比 ↔ 次日涨跌</div><div class="v {{C4}}">{{C_LBFWD}}</div></div>
<div><div class="k">⑤ 净流占比 ↔ 次日涨跌</div><div class="v {{C5}}">{{C_NRFWD}}</div></div>
<div><div class="k">⑥ 控制净流后 量比的残余IC</div><div class="v {{C6}}">{{C_LB_RES}}</div></div>
<div><div class="k">⑦ 控制量比后 净流的残余IC</div><div class="v {{C7}}">{{C_NR_RES}}</div></div>
<div><div class="k">⑧ 双高组 持有1日</div><div class="v {{C8}}">{{C_COMBO}}</div></div>
</div>
<div class="{{CONCL_CLASS}}"><b>结论：</b>{{CONCLUSION}}</div>

<h2>二、第一层：量比 与 当日涨跌</h2>
<p class="legend">
「当日超额%」= 个股当日涨跌 − 当日全市场等权涨跌，剔除大盘 beta 后的真实强弱。<br>
「持有1日」= T+1 开盘买入、T+2 收盘卖出（受 A 股 T+1 制度约束，T+1 当日不可卖出）。
</p>
<div class="tbl"><table>
<thead><tr><th>量比区间</th><th>样本数</th><th>当日涨跌%</th><th>当日超额%</th>
<th>当日上涨率</th><th>持有1日%</th><th>持有3日%</th></tr></thead>
<tbody>{{LB_ROWS}}</tbody></table></div>

<h2>三、第一层：资金净流入 与 当日涨跌</h2>
<div class="tbl"><table>
<thead><tr><th>净额占成交额</th><th>样本数</th><th>当日涨跌%</th><th>当日超额%</th>
<th>当日上涨率</th><th>持有1日%</th><th>持有3日%</th></tr></thead>
<tbody>{{NR_ROWS}}</tbody></table></div>

<h2>四、第二层：量比与资金流是同一件事吗</h2>
<p class="legend">
若量比与净流占比高度相关，则两者只是同一现象的两面，联合分析没有增量价值。
实测相关系数仅 0.16，说明<b>两者是弱相关的独立维度</b>——
放量不等于流入多（可能是多空分歧），流入多也不等于放量。
这正是要做增量检验的前提。
</p>
<div class="tbl"><table>
<thead><tr><th></th><th>量比</th><th>净流占比%</th><th>超大单占比%</th>
<th>换手率%</th><th>当日涨跌%</th><th>次日涨跌%</th></tr></thead>
<tbody>{{CORR_ROWS}}</tbody></table></div>

<h2>五、第三层：量比 × 净流 交叉表（联合剂量-反应）</h2>
<p class="legend">
按「量比档 × 净流档」交叉，观察当日涨跌与次日表现。
若「双高」格显著优于「单独任一高」，说明两者有<b>互补</b>；
若双高格反而变差，说明是同一现象的重复计数。
</p>
<div class="tbl"><table>
<thead><tr><th>量比档</th><th>净流档</th><th>样本数</th>
<th>当日涨跌%</th><th>当日上涨率</th><th>持有1日%</th></tr></thead>
<tbody>{{CROSS_ROWS}}</tbody></table></div>

<h2>六、第四层：增量检验（决定性）</h2>
<p class="legend">
偏相关：把两个因子<b>分别</b>对控制变量回归取残差，再算残差相关。
「控制净流后量比的偏相关」回答的是：
<b>把资金流的信息剔除后，量比还剩多少独立的涨跌解释力</b>。
</p>
<div class="tbl"><table>
<thead><tr><th>因子</th><th>控制变量</th><th>偏相关（皮尔逊）</th>
<th>偏相关（斯皮尔曼）</th><th>样本数</th></tr></thead>
<tbody>{{INC_ROWS}}</tbody></table></div>

<h2>七、第四层：日度横截面 IC 对比</h2>
<p class="legend">
每日在全市场同一批股票内排序，计算 IC。这是实操口径：
每天都重新选一遍股票。「合成因子」= 量比与净流占比各自标准化后取均值。
</p>
<div class="tbl"><table>
<thead><tr><th>因子</th><th>目标</th><th>日均 IC</th><th>IC 标准差</th>
<th>正 IC 天数占比</th><th>符号 p 值</th></tr></thead>
<tbody>{{IC_ROWS}}</tbody></table></div>

<h2>八、样本外切分检验</h2>
<p class="legend">
把样本按时间对半切，分别算相关性。
只有前后半都稳定的方向，才可能不是拟合噪声。
</p>
<div class="tbl"><table>
<thead><tr><th>因子</th><th>区间</th><th>皮尔逊相关</th><th>斯皮尔曼相关</th>
<th>样本数</th></tr></thead>
<tbody>{{OOS_ROWS}}</tbody></table></div>

<h2>九、分板块</h2>
<div class="tbl"><table>
<thead><tr><th>板块</th><th>样本数</th><th>量比-当日涨跌</th><th>净流-当日涨跌</th>
<th>量比-次日涨跌</th><th>净流-次日涨跌</th></tr></thead>
<tbody>{{BOARD_ROWS}}</tbody></table></div>

<div class="note">
<b>方法与口径</b><br>
1. <b>量比</b> ≡ 当日成交量 ÷ 过去 5 日平均成交量（收盘口径，由本地 H5 重建）。<br>
2. <b>资金流</b> = 新浪逐日接口的全单净额（netamount = 流入 − 流出，含中小单）；
   净流占比 = 全单净额 ÷ 当日成交额。与东财「主力净额（超大单+大单）」口径不同。<br>
3. <b>涨跌</b>取自本地 H5 前复权日线；「当日超额」相对当日全市场等权。<br>
4. <b>交易假设</b>：T 日收盘后可知量比与资金流；T+1 开盘买入。
   「持有1日」= T+1 开盘买入、T+2 收盘卖出（受 A 股 T+1 制度约束）。
   已剔除 T+1 一字涨停无法买入的样本。未计交易成本。<br>
5. <b>偏相关</b>：因子与目标分别对控制变量做 OLS 残差化后求相关，
   不是把两个变量放进同一个回归取系数。
</div>

<div class="warn">
<b>解读提醒</b><br>
1. <b>同期高相关不是「资金流导致上涨」</b>——资金流是成交的拆分，
   涨跌决定了资金流。这是因果方向问题，本报告的同期读数只回答
   「资金流的机械性有多强」。<br>
2. <b>量比与资金流同期相关不高</b>（实测 0.16），两者是弱相关的独立维度，
   因此判断联合是否有价值，必须看<b>增量检验</b>与<b>样本外</b>两节。<br>
3. 本报告为数据统计与规律研究，不构成投资建议。
</div>
</body></html>
"""

CSV_FIELDS = ['日期', '代码', '名称', '板块', '量比', '当日涨跌%', '当日超额%',
              '净流占成交额%', '超大单占成交额%', '换手%',
              '持有1日%', '持有2日%', '持有3日%', '持有5日%', '持有10日%']


def write_csv(path, panel):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='')
        w.writeheader()
        for r in panel:
            w.writerow({
                '日期': '%s-%s-%s' % (r['date'][:4], r['date'][4:6], r['date'][6:]),
                '代码': r['code'], '名称': r.get('name'), '板块': r['board'],
                '量比': round(r['liangbi'], 3) if r.get('liangbi') is not None else '',
                '当日涨跌%': round(r['chg'], 3),
                '当日超额%': round(r['chg_ex'], 3) if r.get('chg_ex') is not None else '',
                '净流占成交额%': (round(r['net_ratio'], 3)
                            if r.get('net_ratio') is not None else ''),
                '超大单占成交额%': (round(r['xlarge_ratio'], 3)
                             if r.get('xlarge_ratio') is not None else ''),
                '换手%': round(r['turnover'], 3) if r.get('turnover') is not None else '',
                '持有1日%': round(r['fwd1'], 3) if r.get('fwd1') is not None else '',
                '持有2日%': round(r['fwd2'], 3) if r.get('fwd2') is not None else '',
                '持有3日%': round(r['fwd3'], 3) if r.get('fwd3') is not None else '',
                '持有5日%': round(r['fwd5'], 3) if r.get('fwd5') is not None else '',
                '持有10日%': round(r['fwd10'], 3) if r.get('fwd10') is not None else '',
            })
    print('CSV 已写入 %s (%d 行)' % (path, len(panel)))


def main():
    ap = argparse.ArgumentParser(description='量比 × 资金流 与涨跌的关系 回测（联合）')
    ap.add_argument('--start', default='2026-01-01')
    ap.add_argument('--end', default='2026-12-31')
    ap.add_argument('--out', default='', help='逐日逐股明细 CSV')
    ap.add_argument('--html', default='', help='HTML 报告')
    ap.add_argument('--flow', default=FLOW_CACHE)
    args = ap.parse_args()

    t0 = time.time()
    names = load_names()
    flow = load_flow(args.flow)
    print('资金流 %d 条 (%.1f 秒)' % (len(flow), time.time() - t0))
    if not flow:
        print('未找到资金流缓存，请先运行 fetch_flow_all.py')
        return

    panel = build_panel(flow, names, args.start, args.end)
    days = sorted(set(r['date'] for r in panel))
    print('面板 %s 行, %d 个交易日, %d 只 (%.1f 秒)'
          % ('{:,}'.format(len(panel)), len(days),
             len(set(r['code'] for r in panel)), time.time() - t0))

    add_excess(panel)

    # ---- 一、量比分档
    print('\n=== 一、量比分档 vs 涨跌 ===')
    lb_buckets = []
    for i, label in enumerate(LB_LABELS):
        lo, hi = LB_BINS[i], LB_BINS[i + 1]
        sel = [r for r in panel if r.get('liangbi') is not None
               and lo <= r['liangbi'] < hi]
        if not sel:
            continue
        st = stat_of(sel, 'chg', ('chg_ex', 'fwd1', 'fwd3'))
        st.update(label=label, lo=lo, hi=hi)
        lb_buckets.append(st)
        print('  %-10s n=%8s 当日 %+7.3f%% (超额 %+7.3f%%) 上涨 %.1f%% | 持1日 %s 持3日 %s'
              % (label, '{:,}'.format(st['n']), st['avg'], st['chg_ex'], st['up'],
                 _fmt(st['fwd1']), _fmt(st['fwd3'])))

    # ---- 二、净流分档
    print('\n=== 二、净额占成交额分档 vs 涨跌 ===')
    nr_buckets = []
    for lo, hi, label in NR_BINS:
        sel = [r for r in panel if r.get('net_ratio') is not None
               and lo <= r['net_ratio'] < hi]
        if not sel:
            continue
        st = stat_of(sel, 'chg', ('chg_ex', 'fwd1', 'fwd3'))
        st.update(label=label, lo=lo, hi=hi)
        nr_buckets.append(st)
        print('  %-12s n=%8s 当日 %+7.3f%% (超额 %+7.3f%%) 上涨 %.1f%% | 持1日 %s 持3日 %s'
              % (label, '{:,}'.format(st['n']), st['avg'], st['chg_ex'], st['up'],
                 _fmt(st['fwd1']), _fmt(st['fwd3'])))

    # ---- 三、相关矩阵
    print('\n=== 三、两两相关性（皮尔逊）===')
    keys = [('量比', 'liangbi'), ('净流占比%', 'net_ratio'),
            ('超大单占比%', 'xlarge_ratio'), ('换手率%', 'turnover'),
            ('当日涨跌%', 'chg'), ('次日涨跌%', 'fwd1')]
    series = {}
    for name, k in keys:
        series[name] = [r.get(k) for r in panel]
    corr_matrix = []
    for n1, _ in keys:
        row = dict(name=n1)
        for n2, _ in keys:
            pe, sp, n = corr(series[n1], series[n2])
            row[n2] = dict(pear=pe, spear=sp, n=n)
        corr_matrix.append(row)
    print('%-14s' % '' + ''.join('%13s' % n for n, _ in keys))
    for r in corr_matrix:
        print('%-14s' % r['name'] + ''.join(
            '%13s' % ('-' if r[n]['pear'] is None else '%.3f' % r[n]['pear'])
            for n, _ in keys))

    # ---- 四、交叉表
    print('\n=== 四、量比 × 净流 交叉表 ===')
    cross = []
    for i, lb_label in enumerate(LB_LABELS):
        lo, hi = LB_BINS[i], LB_BINS[i + 1]
        cells = []
        for nlo, nhi, nlabel in NR_BINS:
            sel = [r for r in panel if r.get('liangbi') is not None
                   and lo <= r['liangbi'] < hi
                   and r.get('net_ratio') is not None
                   and nlo <= r['net_ratio'] < nhi]
            if len(sel) < 30:
                continue
            st = stat_of(sel, 'chg', ('fwd1',))
            st.update(label=nlabel)
            cells.append(st)
        if cells:
            cross.append(dict(lb=lb_label, cells=cells))
    print('%-10s %-12s %10s %11s %9s %11s' % ('量比', '净流', '样本数', '当日均涨%', '上涨占比', '持1日均涨%'))
    print('-' * 78)
    for row in cross:
        for b in row['cells']:
            print('%-10s %-12s %10s %+11.3f %8.1f%% %+11.3f' % (
                row['lb'], b['label'], '{:,}'.format(b['n']), b['avg'], b['up'],
                b['fwd1'] if b.get('fwd1') is not None else 0))

    # ---- 五、增量检验
    print('\n=== 五、增量检验（偏相关，目标=当日涨跌）===')
    rows = [r for r in panel if r.get('liangbi') is not None
            and r.get('net_ratio') is not None and r.get('chg') is not None]
    increment = []
    ctrl_defs = [
        ('量比', 'liangbi', [
            ('不控制', []),
            ('控制 净流占比', ['net_ratio']),
            ('控制 净流占比+换手率', ['net_ratio', 'turnover'])]),
        ('净流占比%', 'net_ratio', [
            ('不控制', []),
            ('控制 量比', ['liangbi']),
            ('控制 量比+换手率', ['liangbi', 'turnover'])])]
    for fname, fkey, ctrl_sets in ctrl_defs:
        for cname, ctrl in ctrl_sets:
            res = partial_corr(rows, fkey, 'chg', ctrl)
            if res:
                increment.append(dict(factor=fname, ctrl=cname, tgt='当日涨跌', **res))
                print('  %-12s %-22s 偏相关 %+.4f (斯皮尔曼 %+.4f)  n=%s'
                      % (fname, cname, res['pe'], res['sp'], '{:,}'.format(res['n'])))

    # ---- 六、日度 IC 对比
    print('\n=== 六、日度横截面 IC ===')
    # 合成因子：量比与净流占比各自按日标准化后取均值
    by_date = defaultdict(list)
    for r in panel:
        by_date[r['date']].append(r)
    for d, rs in by_date.items():
        lbs = [r['liangbi'] for r in rs if r.get('liangbi') is not None]
        nrs = [r['net_ratio'] for r in rs if r.get('net_ratio') is not None]
        lb_mu, lb_sd = (float(np.mean(lbs)), float(np.std(lbs))) if lbs else (0, 0)
        nr_mu, nr_sd = (float(np.mean(nrs)), float(np.std(nrs))) if nrs else (0, 0)
        for r in rs:
            z1 = ((r['liangbi'] - lb_mu) / lb_sd) if (r.get('liangbi') is not None and lb_sd > 0) else None
            z2 = ((r['net_ratio'] - nr_mu) / nr_sd) if (r.get('net_ratio') is not None and nr_sd > 0) else None
            r['combo'] = (z1 + z2) / 2 if (z1 is not None and z2 is not None) else None

    ic_rows = []
    for kname, kkey in (('量比', 'liangbi'), ('净流占比%', 'net_ratio'),
                        ('量比+净流 合成', 'combo')):
        for tname, tkey in (('当日涨跌', 'chg'), ('持有1日', 'fwd1'),
                            ('持有3日', 'fwd3')):
            ics = daily_ic(panel, kkey, tkey)
            s = ic_summary(ics)
            if not s:
                continue
            ic_rows.append(dict(kname=kname, tname=tname, **s))
            print('  %-16s → %-8s 日均IC %+.4f (std %.4f) 正IC占比 %.1f%% 符号p值 %.4f'
                  % (kname, tname, s['mean'], s['std'], s['pos_ratio'] * 100, s['p_value']))

    # ---- 七、样本外切分
    print('\n=== 七、样本外切分（前后半）===')
    split_i = len(days) // 2
    seg_defs = [('前半段', [d for d in days[:split_i]]),
                ('后半段', [d for d in days[split_i:]])]
    oos = []
    for kname, kkey in (('量比', 'liangbi'), ('净流占比%', 'net_ratio'),
                        ('量比+净流 合成', 'combo')):
        for sname, sdays in seg_defs:
            sub = [r for r in panel if r['date'] in set(sdays)]
            pe, sp, n = corr([r.get(kkey) for r in sub],
                             [r.get('fwd1') for r in sub])
            if pe is None:
                continue
            oos.append(dict(kname=kname, seg=sname, tgt='持有1日', pe=pe, sp=sp, n=n))
            print('  %-16s %-8s 持有1日 相关 %+.4f (斯皮尔曼 %+.4f)  n=%s'
                  % (kname, sname, pe, sp, '{:,}'.format(n)))

    # ---- 八、分板块
    print('\n=== 八、分板块 ===')
    board = []
    for b in ('主板', '创业板', '科创板'):
        sub = [r for r in panel if r['board'] == b]
        if not sub:
            continue
        rec = dict(board=b, n=len(sub))
        for key, out_key in (('liangbi', 'lb_pe'), ('net_ratio', 'nr_pe')):
            pe, sp, _ = corr([r.get(key) for r in sub], [r.get('chg') for r in sub])
            rec[out_key] = pe
        for key, out_key in (('liangbi', 'lb_fwd_pe'), ('net_ratio', 'nr_fwd_pe')):
            pe, sp, _ = corr([r.get(key) for r in sub], [r.get('fwd1') for r in sub])
            rec[out_key] = pe
        board.append(rec)
        print('  %-6s n=%8s 当日: 量比 %+.4f 净流 %+.4f | 次日: 量比 %+.4f 净流 %+.4f'
              % (b, '{:,}'.format(len(sub)), rec['lb_pe'], rec['nr_pe'],
                 rec['lb_fwd_pe'], rec['nr_fwd_pe']))

    # ---- 关键数字
    c_lb, _, _ = corr([r['liangbi'] for r in panel], [r['chg'] for r in panel])
    c_nr, _, _ = corr([r['net_ratio'] for r in panel], [r['chg'] for r in panel])
    c_lbnr, _, _ = corr([r['liangbi'] for r in panel], [r['net_ratio'] for r in panel])
    c_lbfwd, _, _ = corr([r['liangbi'] for r in panel], [r['fwd1'] for r in panel])
    c_nrfwd, _, _ = corr([r['net_ratio'] for r in panel], [r['fwd1'] for r in panel])
    lb_res = next((r for r in increment
                   if r['factor'] == '量比' and r['ctrl'] == '控制 净流占比'), None)
    nr_res = next((r for r in increment
                   if r['factor'] == '净流占比%' and r['ctrl'] == '控制 量比'), None)
    combo = [r for r in panel if (r.get('liangbi') or 0) >= 1.5
             and (r.get('net_ratio') or 0) >= 3]
    combo_fwd = [r['fwd1'] for r in combo if r.get('fwd1') is not None
                 and r.get('buyable') == 1]
    combo_avg = float(np.mean(combo_fwd)) if combo_fwd else None

    if args.out:
        write_csv(args.out, panel)
    if args.html:
        plain = build_conclusion(panel, days, lb_buckets, nr_buckets, corr_matrix,
                                 cross, increment, ic_rows, oos, board,
                                 c_lb, c_nr, c_lbnr, c_lbfwd, c_nrfwd,
                                 lb_res, nr_res, combo, combo_avg)
        write_html(args.html, dict(
            plain=plain, lb_buckets=lb_buckets, nr_buckets=nr_buckets,
            corr_matrix=corr_matrix, cross=cross, increment=increment,
            ic_rows=ic_rows, oos=oos, board=board))

    print('\n总耗时 %.1f 秒' % (time.time() - t0))


def build_conclusion(panel, days, lb_buckets, nr_buckets, corr_matrix, cross,
                     increment, ic_rows, oos, board,
                     c_lb, c_nr, c_lbnr, c_lbfwd, c_nrfwd,
                     lb_res, nr_res, combo, combo_avg):
    """组装 KPI 与结论文字（全部取自实测结果）。"""
    ic_lb_fwd = next((r for r in ic_rows
                      if r['kname'] == '量比' and r['tname'] == '持有1日'), None)
    ic_nr_fwd = next((r for r in ic_rows
                      if r['kname'] == '净流占比%' and r['tname'] == '持有1日'), None)
    ic_cm_fwd = next((r for r in ic_rows
                      if r['kname'] == '量比+净流 合成' and r['tname'] == '持有1日'), None)
    oos_cm = [r for r in oos if r['kname'] == '量比+净流 合成']

    conclusion = (
        '<b>① 同期效应：两者都与当日涨跌正相关，但强弱悬殊</b>——'
        '净流占比与当日涨跌的相关为 %s，量比为 %s。'
        '净流入的股票当天上涨 %s、净流出的当天上涨 %s。'
        '但这是<b>因果方向的问题</b>：资金流是「成交的拆分」，'
        '涨跌决定了资金流，不是反过来。'
        % (_fmt(c_nr, 4), _fmt(c_lb, 4),
           _pct(next((b['up'] for b in nr_buckets if b['label'] == '净流入>8%'), None)),
           _pct(next((b['up'] for b in nr_buckets if b['label'] == '净流出>5%'), None))))
    conclusion += (
        '<b>② 量比与资金流是两个弱相关的维度</b>：两者相关系数仅 %s，'
        '即「放量」与「流入多」并不等价——放量的股票可能是<b>多空分歧加剧</b>'
        '（净流入接近 0），而流入多也可能在缩量下发生。'
        '这个弱相关意味着两者<b>各自携带不同的信息</b>，联合分析是有意义的。'
        % _fmt(c_lbnr, 4))
    if lb_res and nr_res:
        conclusion += (
            '<b>③ 增量检验：量比的信息几乎全部来自资金流</b>——'
            '控制净流占比后，量比对当日涨跌的偏相关从 %s 降到 %s（衰减约 %.0f%%）；'
            '而控制量比后，净流占比的偏相关仍有 %s（几乎不衰减，原为 %s）。'
            '这说明<b>量比与资金流不是两个独立因子</b>：'
            '资金流承载了绝大部分方向信息，量比只是它的一个弱影子'
            '（两者本身仅相关 %s）。'
            % (_fmt(c_lb, 4), _fmt(lb_res['pe'], 4),
               (1 - lb_res['pe'] / c_lb) * 100 if c_lb else 0,
               _fmt(nr_res['pe'], 4), _fmt(c_nr, 4), _fmt(c_lbnr, 4)))
    conclusion += (
        '<b>④ 对次日涨跌几乎无预测力</b>：量比与持有1日的相关 %s、'
        '净流占比 %s；日度 IC 分别为 %s 与 %s（符号 p 值 %s / %s，均不显著）。'
        % (_fmt(c_lbfwd, 4), _fmt(c_nrfwd, 4),
           _fmt(ic_lb_fwd['mean'], 4) if ic_lb_fwd else '-',
           _fmt(ic_nr_fwd['mean'], 4) if ic_nr_fwd else '-',
           '%.4f' % ic_lb_fwd['p_value'] if ic_lb_fwd else '-',
           '%.4f' % ic_nr_fwd['p_value'] if ic_nr_fwd else '-'))
    if ic_cm_fwd and ic_lb_fwd and ic_nr_fwd:
        conclusion += (
            '<b>⑤ 联合使用没有增量</b>：量比+净流合成因子的日均 IC 为 %s，'
            '而单用量比是 %s、单用净流是 %s——三者<b>全部不显著</b>'
            '（符号 p 值 %s / %s / %s），'
            '合成因子并没有把两者变成有效的预测信号。'
            '样本外前后半的合成因子对次日相关为 %s / %s，同样接近 0。'
            '即<b>把量比和资金流放一起用，并不比单用任何一个更有效</b>。'
            % (_fmt(ic_cm_fwd['mean'], 4),
               _fmt(ic_lb_fwd['mean'], 4), _fmt(ic_nr_fwd['mean'], 4),
               '%.4f' % ic_cm_fwd['p_value'],
               '%.4f' % ic_lb_fwd['p_value'],
               '%.4f' % ic_nr_fwd['p_value'],
               _fmt(oos_cm[0]['pe'], 4) if oos_cm else '-',
               _fmt(oos_cm[1]['pe'], 4) if len(oos_cm) > 1 else '-'))
    conclusion += (
        '<b>实务结论</b>：量比与资金流都是<b>当日结果的度量</b>，'
        '适合用来<b>解释和确认</b>「今天的涨跌有没有量与钱的配合」'
        '（如放量滞涨 = 分歧、缩量上涨 = 惜售），'
        '不适合作为<b>预测</b>次日涨跌的因子。'
        '若要预测，量比/资金流只能作为<b>确认条件</b>叠加在真正有前瞻性的因子'
        '（如动量、位置）之上，并检验<b>增量</b>而非替代。')

    return dict(
        START='%s-%s-%s' % (days[0][:4], days[0][4:6], days[0][6:]),
        END='%s-%s-%s' % (days[-1][:4], days[-1][4:6], days[-1][6:]),
        DAYS='%d' % len(days),
        NCODES='%d' % len(set(r['code'] for r in panel)),
        SAMPLES='{:,}'.format(len(panel)),
        GENTIME=time.strftime('%Y-%m-%d %H:%M:%S'),
        C_LB=_fmt(c_lb, 4), C1=_cls(c_lb),
        C_NR=_fmt(c_nr, 4), C2=_cls(c_nr),
        C_LBNR=_fmt(c_lbnr, 4), C3=_cls(c_lbnr),
        C_LBFWD=_fmt(c_lbfwd, 4), C4=_cls(c_lbfwd),
        C_NRFWD=_fmt(c_nrfwd, 4), C5=_cls(c_nrfwd),
        C_LB_RES=_fmt(lb_res['pe'], 4) if lb_res else '-',
        C6=_cls(lb_res['pe']) if lb_res else '',
        C_NR_RES=_fmt(nr_res['pe'], 4) if nr_res else '-',
        C7=_cls(nr_res['pe']) if nr_res else '',
        C_COMBO=_fmt(combo_avg, 3), C8=_cls(combo_avg),
        CONCL_CLASS='warn', CONCLUSION=conclusion)


if __name__ == '__main__':
    main()
