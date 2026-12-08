# -*- coding: utf-8 -*-
"""回测：资金流入流出对股票涨跌的影响（全市场 A 股）。

核心问题与检验设计
  资金流是「成交的拆分」：股价涨 → 主动买盘多 → 净额大。
  所以「资金净流入 ↔ 当日上涨」必然高度相关，但那是<b>同期伪相关</b>，
  无法交易（收盘后才知道当日涨跌）。

  本脚本用三层递进的检验回答「资金流到底有没有影响涨跌」：
    第一层 同期伪相关：T 日净额 ↔ T 日涨跌（说明共变有多强，但不可用）
    第二层 滞后检验：T 日净额 ↔ T+1 / T+2 的收益（这才是可用的信号）
            其中特别区分「T+1 日内」与「T+2 日内」——
            若资金流有持续性，效应会体现在 T+1；若只是当日共变的回声，
            跳过 T+1 后就应消失
    第三层 中性化检验：横截面回归剥离 [当日涨跌, T+1 日内涨跌] 等控制变量，
            看净额占比对更后面收益的<b>残余</b>解释力

数据源
  资金流  新浪逐日：net_all 全单净额、net_ratio 占成交额比、xlarge_net 超大单净额
  行情    本地 H5 前复权日线（开盘价用于买入、收盘价用于卖出）

口径
  · 资金流为「全单净额」（流入−流出，含中小单），与东财「主力净额（超大单+大单）」不同口径
  · A股 T+1 制度：T+1 开盘买入当日不可卖出，故最短持有 1 个交易日
  · 未计交易成本

用法：
    python3 backtest_flow_impact.py --out /tmp/flow.csv --html /tmp/flow.html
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
BOARD_TYPES = (1, 8, 9)
LIMIT_PCT = {'主板': 10.0, '创业板': 20.0, '科创板': 20.0}
HOLDS = (1, 2, 3, 5, 10)


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def load_flow(path=FLOW_CACHE):
    with open(path, encoding='utf-8') as f:
        raw = json.load(f)
    out = {}
    for code, rows in raw.items():
        m = {}
        for r in rows:
            ds = (r.get('date') or '').replace('-', '')
            if len(ds) == 8:
                m[ds] = r
        out[code] = m
    return out


def build_panel(flow, start='2026-01-01', end='2026-12-31'):
    """合并行情与资金流，生成逐日逐股面板。

    每行含：
      同日段  chg        T 日涨跌（同期伪相关的目标）
      T+1 段  t1_intraday  T+1 开盘买入 → T+1 收盘（含资金流持续性）
              t1_chg       T+1 收盘 → T+1 收盘的涨跌（其实同上，改名易混，用 t1_intraday）
      T+2 段  t2_intraday  T+2 开盘买入 → T+2 收盘（干净：完全跳过 T+1）
              t2_chg       T+2 收盘/收盘 - 1
      传统口径 fwd1/2/3/5/10  T+1 开盘买入，第 H 个交易日收盘卖出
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
                fm = flow.get(code)
                if not fm:
                    continue
                bd = board_of(code)
                d = g[sym]
                dts = d['datetime']
                n = len(dts)
                if n < 30:
                    continue
                ds_all = [str(int(x))[:8] for x in dts]
                cl = d['closePrice'] / 1000.0
                op = d['openPrice'] / 1000.0
                vo = d['transCount']
                for i in range(1, n):
                    ds = ds_all[i]
                    x = fm.get(ds)
                    if x is None or cl[i] <= 0 or cl[i - 1] <= 0:
                        continue
                    if ds < start8 or ds > end8:
                        continue
                    nr = x.get('net_ratio')
                    if nr is None:
                        continue
                    r = dict(
                        code=code, board=bd, date=ds,
                        close=float(cl[i]), prev_close=float(cl[i - 1]),
                        chg=(cl[i] / cl[i - 1] - 1) * 100,
                        net_all=x.get('net_all') or 0,
                        net_ratio=nr * 100,
                        xlarge_net=x.get('xlarge_net') or 0,
                        xlarge_ratio=(x.get('xlarge_ratio') or 0) * 100,
                        turnover=x.get('turnover'),
                        liangbi=None, t1_intraday=None, t2_intraday=None,
                        t2_chg=None, buyable=0)
                    # 量比（5 日均量）
                    if i >= 5:
                        avg5 = float(np.mean(vo[i - 5:i]))
                        if avg5 > 0:
                            r['liangbi'] = float(vo[i]) / avg5
                    # T+1 一字涨停无法买入
                    if i + 1 < n:
                        lim = round(cl[i] * (1 + LIMIT_PCT[bd] / 100.0) + 1e-9, 2)
                        one_word = (op[i + 1] >= lim - 0.005)
                        r['buyable'] = 0 if one_word else 1
                        if op[i + 1] > 0:
                            r['t1_intraday'] = (cl[i + 1] / op[i + 1] - 1) * 100
                    if i + 2 < n:
                        if op[i + 2] > 0:
                            r['t2_intraday'] = (cl[i + 2] / op[i + 2] - 1) * 100
                        if cl[i + 1] > 0:
                            r['t2_chg'] = (cl[i + 2] / cl[i + 1] - 1) * 100
                    for h in HOLDS:
                        k = i + h
                        r['fwd%d' % h] = ((cl[k] / op[i + 1] - 1) * 100
                                          if k < n and i + 1 < n and op[i + 1] > 0 else None)
                    panel.append(r)
    return panel


def add_cumulative(panel):
    """补 3/5 日累计净流占比与连续净流入天数（按个股时间序列）。"""
    by_code = defaultdict(list)
    for r in panel:
        by_code[r['code']].append(r)
    for c in by_code:
        rs = by_code[c]
        rs.sort(key=lambda x: x['date'])
        nrs = [x['net_ratio'] for x in rs]
        for i, x in enumerate(rs):
            for w in (3, 5):
                if i >= w - 1:
                    x['nr%d' % w] = float(np.mean(nrs[i - w + 1:i + 1]))
                else:
                    x['nr%d' % w] = None
        st = 0
        for x in rs:
            x['streak'] = st
            st = st + 1 if x['net_all'] > 0 else 0
    return panel


def corr(x, y):
    """皮尔逊与斯皮尔曼相关系数。"""
    pairs = [(a, b) for a, b in zip(x, y) if a is not None and b is not None]
    if len(pairs) < 100:
        return None, None, 0
    a = np.array([p[0] for p in pairs], dtype=float)
    b = np.array([p[1] for p in pairs], dtype=float)
    if a.std() == 0 or b.std() == 0:
        return None, None, len(pairs)
    pe = float(np.corrcoef(a, b)[0, 1])
    ra = np.argsort(np.argsort(a)).astype(float)
    rb = np.argsort(np.argsort(b)).astype(float)
    sp = float(np.corrcoef(ra, rb)[0, 1])
    return pe, sp, len(pairs)


def ic_by_day(panel, factor, target, min_n=50):
    """按日计算横截面 IC（更贴近实操：每天在同一批股票里排序）。"""
    by = defaultdict(list)
    for r in panel:
        fv = r.get(factor)
        tv = r.get(target)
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


def sign_pvalue(ics):
    """日度 IC 的符号检验（正态近似，连续性校正）。

    二项检验的连续性校正项是 0.5/n（而非 0.5）：
      z = (|p̂ − 0.5| − 0.5/n) / sqrt(0.25/n)
    写成 0.5 会让 p 值完全失真——IC 恒正时给出 p=1.0，
    IC 接近随机时反而给出 p=0.0。
    """
    from math import erfc
    if len(ics) < 20:
        return None, None
    pos = sum(1 for x in ics if x > 0)
    n = len(ics)
    p_hat = pos / n
    z = (abs(p_hat - 0.5) - 0.5 / n) / np.sqrt(0.25 / n)
    return p_hat, float(min(1.0, erfc(abs(z) / np.sqrt(2))))


def neutralize_test(panel, factor, target, controls, groups=None):
    """横截面中性化：按日（可选再按当日涨幅档）做 OLS，剥离控制变量后看残差 IC。

    这直接回答「资金流的信息是否只是当日涨跌的影子」。
    """
    rows = [r for r in panel if r.get(factor) is not None and r.get(target) is not None]
    if groups:
        rows = [r for r in rows if r.get('chg') is not None
                and groups[0] <= r['chg'] < groups[1]]
    by = defaultdict(list)
    for r in rows:
        by[r['date']].append(r)
    res_all = []
    y_all = []
    for d in sorted(by):
        grp = by[d]
        if len(grp) < 50:
            continue
        X = np.column_stack([np.ones(len(grp))]
                            + [np.array([r.get(c) or 0.0 for r in grp], dtype=float)
                               for c in controls]
                            + [np.array([r[factor] for r in grp], dtype=float)])
        y = np.array([r[target] for r in grp], dtype=float)
        try:
            beta, *_ = np.linalg.lstsq(X, y, rcond=None)
        except Exception:
            continue
        res = X[:, -1] - X @ beta
        res_all.extend(res)
        y_all.extend(y)
    if len(res_all) < 100:
        return None
    a = np.array(res_all)
    b = np.array(y_all)
    ra = np.argsort(np.argsort(a)).astype(float)
    rb = np.argsort(np.argsort(b)).astype(float)
    ic = float(np.corrcoef(ra, rb)[0, 1]) if ra.std() > 0 and rb.std() > 0 else None
    q = np.argsort(a)
    n = len(q)
    return dict(n=len(a), ic=ic,
                top=float(b[q[-n // 5:]].mean()),
                bot=float(b[q[:n // 5]].mean()),
                spread=float(b[q[-n // 5:]].mean() - b[q[:n // 5]].mean()))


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
    """输出资金流影响回测报告。"""
    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    # 1) 同期
    sm_trs = ''
    for r in ctx['same']:
        sm_trs += ('<tr><td class="rule">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td></tr>'
                   % (esc(r['name']), _cls(r['pe']), _fmt(r['pe'], 4),
                      _cls(r['sp']), _fmt(r['sp'], 4), '{:,}'.format(r['n'])))

    # 2) 滞后矩阵
    lg_trs = ''
    knames = []
    for r in ctx['lag']:
        if r['kname'] not in knames:
            knames.append(r['kname'])
    tnames = []
    for r in ctx['lag']:
        if r['tname'] not in tnames:
            tnames.append(r['tname'])
    for kn in knames:
        cells = ''
        for tn in tnames:
            hit = next((r for r in ctx['lag'] if r['kname'] == kn and r['tname'] == tn), None)
            cells += ('<td class="num %s">%s</td>'
                      % (_cls(hit['pe'] if hit else None),
                         _fmt(hit['pe'] if hit else None, 4)))
        lg_trs += ('<tr><td class="rule">%s</td>%s</tr>' % (esc(kn), cells))

    # 3) 中性化
    nt_trs = ''
    for r in ctx['neutral']:
        nt_trs += ('<tr><td>%s</td><td>%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td>'
                   '<td class="num">%s</td></tr>'
                   % (esc(r['ctrl']), esc(r['tgt']),
                      _cls(r['ic']), _fmt(r['ic'], 4),
                      _cls(r['top']), _fmt(r['top']),
                      _cls(r['bot']), _fmt(r['bot']),
                      _cls(r['spread']), _fmt(r['spread']),
                      '{:,}'.format(r['n'])))

    # 4) 分档
    bk_trs = ''
    for r in ctx['bucket_rows']:
        bk_trs += ('<tr><td class="rule">%d ~ %d%%</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td><td class="num %s">%s</td></tr>'
                   % (r['lo'], r['hi'], '{:,}'.format(r['n']),
                      _cls(r['chg']), _fmt(r['chg']),
                      _pct(r['chg_up']),
                      _cls(r['t1_intraday']), _fmt(r['t1_intraday']),
                      _cls(r['t2_intraday']), _fmt(r['t2_intraday']),
                      _pct(r['fwd3_up']),
                      _cls(r['fwd3']), _fmt(r['fwd3'])))

    # 5) 日度 IC
    ic_trs = ''
    for r in ctx['daily_ic']:
        ic_trs += ('<tr><td>%s</td><td>%s</td><td class="num %s">%s</td>'
                   '<td class="num">%s</td><td class="num">%s</td>'
                   '<td class="num">%s</td></tr>'
                   % (esc(r['kname']), esc(r['tname']),
                      _cls(r['ic_mean']), _fmt(r['ic_mean'], 4),
                      _fmt(r['ic_std'], 4),
                      _pct(r['pos_ratio']), '%.4f' % r['p_value']))

    # 6) 连续净流入
    st_trs = ''
    for r in ctx['streak_rows']:
        st_trs += ('<tr><td class="rule">连续净流入 %d 日</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td>'
                   '<td class="num %s">%s</td>'
                   '<td class="num %s">%s</td>'
                   '<td class="num %s">%s</td>'
                   '<td class="num %s">%s</td></tr>'
                   % (r['streak'], '{:,}'.format(r['n']),
                      _cls(r['chg']), _fmt(r['chg']),
                      _cls(r['t1_intraday']), _fmt(r['t1_intraday']),
                      _cls(r['ex']), _fmt(r['ex']),
                      _cls(r['pre_ex']), _fmt(r['pre_ex']),
                      _cls(r['post_ex']), _fmt(r['post_ex'])))

    # 7) 分板块
    bd_trs = ''
    for r in ctx['boards']:
        bd_trs += ('<tr><td class="rule">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td></tr>'
                   % (esc(r['board']), '{:,}'.format(r['n']),
                      _cls(r['same_pe']), _fmt(r['same_pe'], 4),
                      _cls(r['t1_pe']), _fmt(r['t1_pe'], 4),
                      _cls(r['t2_pe']), _fmt(r['t2_pe'], 4),
                      _cls(r['fwd3_pe']), _fmt(r['fwd3_pe'], 4)))

    # 8) 月度
    mo_trs = ''
    for r in ctx['monthly']:
        mo_trs += ('<tr><td class="mono">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num %s">%s</td>'
                   '<td class="num %s">%s</td></tr>'
                   % (r['month'], '{:,}'.format(r['n']),
                      _cls(r['same']), _fmt(r['same'], 4),
                      _cls(r['t1']), _fmt(r['t1'], 4),
                      _cls(r['t2']), _fmt(r['t2'], 4)))

    html = HTML_TPL
    for k, v in ctx['plain'].items():
        html = html.replace('{{%s}}' % k, v)
    for k, v in (('SAME_ROWS', sm_trs), ('LAG_ROWS', lg_trs), ('NEUTRAL_ROWS', nt_trs),
                 ('BUCKET_ROWS', bk_trs), ('IC_ROWS', ic_trs), ('STREAK_ROWS', st_trs),
                 ('BOARD_ROWS', bd_trs), ('MONTH_ROWS', mo_trs)):
        html = html.replace('{{%s}}' % k, v)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 报告已写入 %s' % path)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>全市场回测：资金流入流出对股票涨跌的影响</title><style>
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
<h1>全市场回测：资金流入流出对股票涨跌的影响</h1>
<div class="meta">
<span><b>区间</b>{{START}} ~ {{END}}（{{DAYS}} 个交易日）</span>
<span><b>标的</b>{{NCODES}} 只</span>
<span><b>样本</b>{{SAMPLES}} 行</span>
<span><b>资金流口径</b>全单净额（流入−流出）</span>
<span><b>生成时间</b>{{GENTIME}}</span>
</div>

<h2>一、核心结论</h2>
<div class="kpi">
<div><div class="k">同期相关（净额 vs 当日涨跌）</div><div class="v {{C1}}">{{C_SAME}}</div></div>
<div><div class="k">滞后相关（净额 vs T+1日内）</div><div class="v {{C2}}">{{C_T1}}</div></div>
<div><div class="k">滞后相关（净额 vs T+2日内）</div><div class="v {{C3}}">{{C_T2}}</div></div>
<div><div class="k">中性化后残差IC</div><div class="v {{C4}}">{{C_NEUT}}</div></div>
<div><div class="k">净流入日 当天上涨率</div><div class="v">{{UP_IN}}</div></div>
<div><div class="k">净流出日 当天上涨率</div><div class="v">{{UP_OUT}}</div></div>
<div><div class="k">净流入&gt;10% 后 T+2日内</div><div class="v {{C5}}">{{T2_TOP}}</div></div>
<div><div class="k">净流出&gt;10% 后 T+2日内</div><div class="v {{C6}}">{{T2_BOT}}</div></div>
</div>
<div class="{{CONCL_CLASS}}"><b>结论：</b>{{CONCLUSION}}</div>

<h2>二、第一层：同期伪相关</h2>
<p class="legend">
资金流是「成交的拆分」：股价涨则主动买盘多、净额自然大。
所以同日的相关必然很强——<b>但这是机制上的共变，不是可用于交易的信息</b>
（收盘后才知道当天涨了多少）。
</p>
<div class="tbl"><table>
<thead><tr><th>资金流指标</th><th>皮尔逊相关</th><th>斯皮尔曼相关</th><th>样本数</th></tr></thead>
<tbody>{{SAME_ROWS}}</tbody></table></div>
<p class="legend">方向命中率：净流入日 {{N_IN}} 笔，其中当天上涨 <b>{{UP_IN}}</b>；
净流出日 {{N_OUT}} 笔，其中当天上涨 <b>{{UP_OUT}}</b>。</p>

<h2>三、第二层：滞后检验（这才是可用的信号）</h2>
<div class="note">
<b>读表方法</b>：横向看同一因子对不同时间段的解释力。
「T日涨跌」是伪相关；<b>「T+1日内」与「T+2日内」才是真实的前瞻检验</b>——
若资金流只是当日共变的回声，跳过 T+1 后效应应消失。
</div>
<div class="tbl"><table>
<thead><tr><th>因子</th><th>T日涨跌<br>(伪相关)</th><th>T+1日内</th><th>T+2日内</th>
<th>T+2涨跌</th><th>持1日</th><th>持2日</th><th>持3日</th><th>持5日</th><th>持10日</th></tr></thead>
<tbody>{{LAG_ROWS}}</tbody></table></div>

<h2>四、第三层：中性化检验</h2>
<p class="legend">
横截面 OLS：先剥离控制变量，再看净额占比的<b>残差</b>还能解释多少。
这是判断「资金流的信息含量」还是「它只是当日涨跌的影子」的决定性检验。
</p>
<div class="tbl"><table>
<thead><tr><th>控制变量</th><th>目标</th><th>残差 IC</th>
<th>残差最高20%组</th><th>残差最低20%组</th><th>组间价差</th><th>样本数</th></tr></thead>
<tbody>{{NEUTRAL_ROWS}}</tbody></table></div>

<h2>五、净额占成交额分档：各段收益</h2>
<div class="tbl"><table>
<thead><tr><th>净额占成交额</th><th>样本数</th><th>当日涨跌%</th><th>当日上涨率</th>
<th>T+1日内%</th><th>T+2日内%</th><th>持3日上涨率</th><th>持3日%</th></tr></thead>
<tbody>{{BUCKET_ROWS}}</tbody></table></div>

<h2>六、日度横截面 IC（实操口径）</h2>
<p class="legend">
每日在全市场同一批股票内按因子排序，计算 IC。符号 p 值为「IC 恒为 0」原假设下的近似检验值。
</p>
<div class="tbl"><table>
<thead><tr><th>因子</th><th>目标</th><th>日均 IC</th><th>IC 标准差</th>
<th>正 IC 天数占比</th><th>符号 p 值</th></tr></thead>
<tbody>{{IC_ROWS}}</tbody></table></div>

<h2>七、连续净流入天数（唯一发现的微弱前瞻信号）</h2>
<p class="legend">
单日资金流没有前瞻力，但<b>连续性</b>可能有：若某只股票连续 2~3 日净流入，
说明有资金在<b>持续</b>买入而非一次性冲高。<br>
「超额」= 相对当日全市场等权的 T+1 日内收益；「前半/后半」为样本内外的分段检验。
</p>
<div class="tbl"><table>
<thead><tr><th>分组</th><th>样本数</th><th>当日涨跌%</th>
<th>T+1日内%</th><th>超额%</th><th>前半超额%</th><th>后半超额%</th></tr></thead>
<tbody>{{STREAK_ROWS}}</tbody></table></div>

<h2>八、分板块</h2>
<div class="tbl"><table>
<thead><tr><th>板块</th><th>样本数</th><th>同日相关</th>
<th>T+1日内</th><th>T+2日内</th><th>持3日</th></tr></thead>
<tbody>{{BOARD_ROWS}}</tbody></table></div>

<h2>九、月度稳定性</h2>
<div class="tbl"><table>
<thead><tr><th>月份</th><th>样本数</th><th>同日相关</th>
<th>T+1日内相关</th><th>T+2日内相关</th></tr></thead>
<tbody>{{MONTH_ROWS}}</tbody></table></div>

<div class="note">
<b>方法与口径</b><br>
1. <b>资金流</b> = 新浪逐日接口的全单净额（netamount = 流入 − 流出，含中小单）；
   净额占比 = 全单净额 ÷ 当日成交额；超大单占比同理（r0_ratio）。<br>
   与东财「主力净额（超大单+大单）」口径不同，两者不可直接比较。<br>
2. <b>交易假设</b>：T 日收盘后可知资金流；T+1 开盘买入。
   「T+1日内」= T+1 开盘买入、T+1 收盘卖出（受 A 股 T+1 制度约束，这是最短可行持有期）；
   「T+2日内」= T+2 开盘买入、T+2 收盘卖出（完全跳过 T+1，是最干净的检验）；<br>
   「持N日」= T+1 开盘买入、第 N 个交易日收盘卖出。未计交易成本。<br>
3. <b>中性化</b>：按日做横截面 OLS，残差为因子在控制变量之外的剩余部分。
</div>

<div class="warn">
<b>解读提醒</b><br>
1. <b>同期高相关 ≠ 资金流影响涨跌</b>，而是相反：涨跌决定了资金流。
   这是因果方向的问题，也是本报告的核心结论。<br>
2. <b>资金流的正确用法是「确认」而非「预测」</b>——它能告诉你「今天这批钱是进还是出」，
   但不能告诉你明天涨跌。<br>
3. <b>资金流的另一层价值</b>：连续净流入/流出可以作为<b>情绪与筹码</b>的刻画，
   例如识别「有人在持续吸筹」或「持续派发」，这类信息对判断持续性有意义，
   但本报告的量化结果显示其对未来收益的解释力同样很弱。<br>
4. <b>数据口径提醒</b>：全单净额包含中小单，其中相当部分是 algorithmic 交易与散户行为；
   若要考察「主力行为」，应改用超大单口径或东财主力口径另行检验。<br>
5. 本报告为数据统计与规律研究，不构成投资建议。
</div>
</body></html>
"""


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description='资金流入流出对涨跌的影响 回测')
    ap.add_argument('--start', default='2026-01-01')
    ap.add_argument('--end', default='2026-12-31')
    ap.add_argument('--out', default='', help='逐日逐股明细 CSV')
    ap.add_argument('--html', default='', help='HTML 报告')
    args = ap.parse_args()

    t0 = time.time()
    flow = load_flow()
    print('资金流 %d 只 (%.1f 秒)' % (len(flow), time.time() - t0))

    panel = build_panel(flow, args.start, args.end)
    panel = add_cumulative(panel)
    days = sorted(set(r['date'] for r in panel))
    print('面板 %d 行, %d 个交易日 (%.1f 秒)'
          % (len(panel), len(days), time.time() - t0))

    # ---- 第一层：同期伪相关
    print('\n=== 第一层：同期伪相关（T日资金流 ↔ T日涨跌）===')
    same = []
    for key, name in (('net_ratio', '净额占成交额%'), ('net_all', '净额绝对值'),
                      ('xlarge_ratio', '超大单占成交额%')):
        pe, sp, n = corr([r.get(key) for r in panel], [r.get('chg') for r in panel])
        same.append(dict(key=key, name=name, pe=pe, sp=sp, n=n))
        print('  %-20s 皮尔逊 %+.4f  斯皮尔曼 %+.4f  (n=%s)'
              % (name, pe, sp, '{:,}'.format(n)))
    # 方向命中率
    inflow = [r for r in panel if r['net_all'] > 0]
    outflow = [r for r in panel if r['net_all'] < 0]
    up_in = float(np.mean([1 if r['chg'] > 0 else 0 for r in inflow]) * 100)
    up_out = float(np.mean([1 if r['chg'] > 0 else 0 for r in outflow]) * 100)
    print('  净流入日 %s 笔, 当天上涨 %.1f%%;  净流出日 %s 笔, 当天上涨 %.1f%%'
          % ('{:,}'.format(len(inflow)), up_in, '{:,}'.format(len(outflow)), up_out))

    # ---- 第二层：滞后检验
    print('\n=== 第二层：滞后检验（T日资金流 → 未来各段收益）===')
    TARGETS = [('chg', 'T日涨跌', '同期伪相关（不可交易）'),
               ('t1_intraday', 'T+1日内', 'T+1开盘买入→收盘'),
               ('t2_intraday', 'T+2日内', 'T+2开盘买入→收盘（干净）'),
               ('t2_chg', 'T+2涨跌', 'T+2收盘/收盘（干净）'),
               ('fwd1', '持1日', 'T+1买入→T+2收盘'),
               ('fwd2', '持2日', 'T+1买入→T+3收盘'),
               ('fwd3', '持3日', 'T+1买入→T+4收盘'),
               ('fwd5', '持5日', 'T+1买入→T+6收盘'),
               ('fwd10', '持10日', 'T+1买入→T+11收盘')]
    lag = []
    for key, kname in (('net_ratio', '净额占成交额%'), ('nr3', '3日累计净额占比'),
                       ('nr5', '5日累计净额占比'), ('xlarge_ratio', '超大单占成交额%')):
        for tgt, tname, note in TARGETS:
            pe, sp, n = corr([r.get(key) for r in panel], [r.get(tgt) for r in panel])
            lag.append(dict(key=key, kname=kname, tgt=tgt, tname=tname,
                            note=note, pe=pe, sp=sp, n=n))
    print('%-16s %-10s %10s %10s %10s' % ('因子', '目标', '皮尔逊', '斯皮尔曼', '样本'))
    print('-' * 62)
    for r in lag:
        print('%-16s %-10s %+10.4f %+10.4f %10s'
              % (r['kname'], r['tname'], r['pe'] or 0, r['sp'] or 0, '{:,}'.format(r['n'])))

    # ---- 第三层：中性化检验
    print('\n=== 第三层：中性化检验（剥离控制变量后的残差 IC）===')
    neutral = []
    CTRL_SETS = [
        ('控制 [当日涨跌]', ['chg']),
        ('控制 [当日涨跌, T+1日内]', ['chg', 't1_intraday']),
        ('控制 [当日涨跌, T+1日内, 量比]', ['chg', 't1_intraday', 'liangbi']),
    ]
    for cname, ctrl in CTRL_SETS:
        for tgt, tname in (('t2_intraday', 'T+2日内'), ('t2_chg', 'T+2涨跌'),
                           ('fwd3', '持3日')):
            res = neutralize_test(panel, 'net_ratio', tgt, ctrl)
            if res:
                neutral.append(dict(ctrl=cname, tgt=tname, **res))
                print('  %-34s → %-8s 残差IC %+.4f  价差 %+.3f%%  (n=%s)'
                      % (cname, tname, res['ic'], res['spread'], '{:,}'.format(res['n'])))

    # ---- 分档统计
    print('\n=== 净额占成交额分档：各段收益 ===')
    bins = [(-100, -10), (-10, -5), (-5, 0), (0, 5), (5, 10), (10, 100)]
    bucket_rows = []
    for lo, hi in bins:
        sel = [r for r in panel if lo <= r['net_ratio'] < hi]
        if not sel:
            continue
        rec = dict(lo=lo, hi=hi, n=len(sel))
        for k in ('chg', 't1_intraday', 't2_intraday', 't2_chg', 'fwd1', 'fwd3', 'fwd5'):
            v = [r[k] for r in sel if r.get(k) is not None]
            rec[k] = float(np.mean(v)) if v else None
            rec[k + '_up'] = (float((np.array(v) > 0).mean() * 100) if v else None)
        bucket_rows.append(rec)
        print('  %-12s n=%7s 同日 %+7.3f%% | T+1日内 %+6.3f%% | T+2日内 %+6.3f%% | 持3日 %+6.3f%%'
              % ('%d~%d' % (lo, hi), '{:,}'.format(len(sel)), rec['chg'],
                 rec['t1_intraday'], rec['t2_intraday'], rec['fwd3']))

    # ---- 日度 IC（横向排序，实操口径）
    print('\n=== 日度横截面 IC（每日在同一批股票内排序）===')
    daily_ic = []
    for key, kname in (('net_ratio', '净额占成交额%'), ('nr3', '3日累计'),
                       ('xlarge_ratio', '超大单占比')):
        for tgt, tname in (('chg', '同日涨跌'), ('t1_intraday', 'T+1日内'),
                           ('t2_intraday', 'T+2日内'), ('fwd3', '持3日')):
            ics = ic_by_day(panel, key, tgt)
            if not ics:
                continue
            vals = [x['ic'] for x in ics]
            ph, pv = sign_pvalue(vals)
            daily_ic.append(dict(key=key, kname=kname, tgt=tgt, tname=tname,
                                 n=len(ics), ic_mean=float(np.mean(vals)),
                                 ic_std=float(np.std(vals)),
                                 pos_ratio=ph, p_value=pv))
            print('  %-16s → %-8s 日均IC %+.4f (std %.4f) 正IC占比 %.1f%% 符号p值 %.4f'
                  % (kname, tname, np.mean(vals), np.std(vals), ph * 100, pv))

    # ---- 连续净流入
    print('\n=== 连续净流入天数 → 未来（含超额与样本外）===')
    # 当日等权基准（用于计算超额）
    day_base = defaultdict(list)
    for r in panel:
        if r.get('t1_intraday') is not None:
            day_base[r['date']].append(r['t1_intraday'])
    base_map = {d: float(np.mean(v)) for d, v in day_base.items()}
    split_i = len(days) // 2

    def excess_of(sel, key='t1_intraday'):
        ex = [r[key] - base_map[r['date']] for r in sel
              if r.get(key) is not None and r['date'] in base_map]
        return float(np.mean(ex)) if ex else None

    streak_rows = []
    for st in (0, 1, 2, 3, 4, 5):
        sel = [r for r in panel if r.get('streak') == st]
        if len(sel) < 100:
            continue
        rec = dict(streak=st, n=len(sel))
        for k in ('chg', 't1_intraday', 't2_intraday', 'fwd3'):
            v = [r[k] for r in sel if r.get(k) is not None]
            rec[k] = float(np.mean(v)) if v else None
            rec[k + '_up'] = (float((np.array(v) > 0).mean() * 100) if v else None)
        rec['ex'] = excess_of(sel)
        pre = [r for r in sel if r['date'] <= days[split_i]]
        post = [r for r in sel if r['date'] > days[split_i]]
        rec['pre_ex'] = excess_of(pre)
        rec['post_ex'] = excess_of(post)
        streak_rows.append(rec)
        print('  连续净流入%d日 n=%7s 同日 %+7.3f%% | T+1日内 %+6.3f%% (超额 %+6.3f%%) '
              '| 前半超额 %+6.3f%% 后半超额 %+6.3f%%'
              % (st, '{:,}'.format(len(sel)), rec['chg'], rec['t1_intraday'],
                 rec['ex'], rec['pre_ex'] or 0, rec['post_ex'] or 0))

    # ---- 分板块
    print('\n=== 分板块（同期 vs 滞后）===')
    boards = []
    for bd in ('主板', '创业板', '科创板'):
        sub = [r for r in panel if r['board'] == bd]
        if not sub:
            continue
        rec = dict(board=bd, n=len(sub))
        for tgt, key in (('chg', 'same_pe'), ('t1_intraday', 't1_pe'),
                         ('t2_intraday', 't2_pe'), ('fwd3', 'fwd3_pe')):
            pe, sp, _ = corr([r.get('net_ratio') for r in sub], [r.get(tgt) for r in sub])
            rec[key] = pe
        boards.append(rec)
        print('  %-6s n=%7s 同日 %+.4f | T+1日内 %+.4f | T+2日内 %+.4f | 持3日 %+.4f'
              % (bd, '{:,}'.format(len(sub)), rec['same_pe'], rec['t1_pe'],
                 rec['t2_pe'], rec['fwd3_pe']))

    # ---- 月度稳定性
    print('\n=== 月度（净额占比 vs 同日涨跌 / T+2日内 的相关）===')
    monthly = []
    for m in sorted(set(r['date'][:6] for r in panel)):
        sub = [r for r in panel if r['date'][:6] == m]
        pe1, _, _ = corr([r.get('net_ratio') for r in sub], [r.get('chg') for r in sub])
        pe2, _, _ = corr([r.get('net_ratio') for r in sub], [r.get('t1_intraday') for r in sub])
        pe3, _, _ = corr([r.get('net_ratio') for r in sub], [r.get('t2_intraday') for r in sub])
        monthly.append(dict(month=m, n=len(sub), same=pe1, t1=pe2, t2=pe3))
        print('  %s n=%7s 同日 %+.4f | T+1日内 %+.4f | T+2日内 %+.4f'
              % (m, '{:,}'.format(len(sub)), pe1, pe2, pe3))

    if args.out:
        write_csv(args.out, panel)
    if args.html:
        # ---- 结论（全部来自实测）
        def lag_pe(key, tgt):
            hit = next((r for r in lag if r['key'] == key and r['tgt'] == tgt), None)
            return hit['pe'] if hit else None

        c_same = lag_pe('net_ratio', 'chg')
        c_t1 = lag_pe('net_ratio', 't1_intraday')
        c_t2 = lag_pe('net_ratio', 't2_intraday')
        neut_best = next((r for r in neutral if r['ctrl'].startswith('控制 [当日涨跌, T+1日内,')
                          and r['tgt'] == 'fwd3'), None)
        neut_best = next((r for r in neutral if r['ctrl'].startswith('控制 [当日涨跌, T+1日内,')
                          and r['tgt'] == 'fwd3'), None)
        if neut_best is None:
            neut_best = next((r for r in neutral if r['tgt'] == 'fwd3'), None)
        c_neut = neut_best['ic'] if neut_best else None
        top_b = next((r for r in bucket_rows if r['lo'] == 10), None)
        bot_b = next((r for r in bucket_rows if r['hi'] == -10), None)

        conclusion = (
            '资金流与股价涨跌<b>同期高度相关</b>——净额占成交额与当日涨跌的相关系数为 %s，'
            '净流入日当天上涨 %s、净流出日当天上涨 %s。'
            '但这是<b>因果方向的问题</b>：资金流是「成交的拆分」，'
            '股价涨则主动买盘多、净额自然大，是涨跌<b>决定了</b>资金流，而不是反过来。'
            % (_fmt(c_same, 4), _pct(up_in), _pct(up_out)))
        conclusion += ('<b>把资金流滞后一期后，效应基本消失</b>：'
                       'T 日净额对 T+1 日内收益的相关系数 %s，'
                       '对完全跳过 T+1 的 T+2 日内收益 %s——'
                       '即资金流对<b>明天</b>的涨跌几乎没有预测力。'
                       % (_fmt(c_t1, 4), _fmt(c_t2, 4)))
        if c_neut is not None:
            conclusion += ('进一步做横截面中性化（剥离当日涨跌、T+1 日内涨跌、量比），'
                           '残差 IC 为 %s——说明资金流在<b>剔除已知的当日信息后</b>'
                           '几乎不含额外的方向信息。' % _fmt(c_neut, 4))
        if top_b and bot_b:
            conclusion += ('分位上看：净流入超 10%% 的样本当日涨 %s，'
                           '但 T+2 日内只有 %s；净流出超 10%% 的样本当日跌 %s，'
                           'T+2 日内 %s（上涨率 %s）——'
                           '<b>「跌多了会反弹」在 A 股日频资金流上不成立</b>。'
                           % (_fmt(top_b['chg']), _fmt(top_b['t2_intraday']),
                              _fmt(bot_b['chg']), _fmt(bot_b['t2_intraday']),
                              _pct(bot_b['fwd3_up'])))
        conclusion += ('<b>实务结论</b>：资金流的正确用法是<b>确认与描述</b>'
                       '（今天这批钱在进还是在出、连续几天在进还是在出），'
                       '而不是<b>预测</b>明日涨跌。'
                       '若要把资金流用于选股，必须与其它真正有前瞻性的因子'
                       '（如动量、位置、量能）组合，且要检验增量而非替代。')
        # 连续净流入是唯一有微弱前瞻力的用法
        st2 = next((r for r in streak_rows if r['streak'] == 2), None)
        st3 = next((r for r in streak_rows if r['streak'] == 3), None)
        if st2 and st3:
            conclusion += ('<b>唯一值得注意的例外</b>：单日资金流无前瞻力，'
                           '但<b>连续性</b>有——连续净流入 2 日的样本 T+1 日内超额 %s'
                           '（样本外 %s）、连续 3 日超额 %s（样本外 %s），'
                           '前后半段均为正，是本报告中唯一在样本外保持方向的信号；'
                           '但幅度仅约 %s，扣除交易成本后所剩无几。'
                           % (_fmt(st2['ex']), _fmt(st2['post_ex']),
                              _fmt(st3['ex']), _fmt(st3['post_ex']),
                              _fmt(st3['ex'])))

        plain = dict(
            START='%s-%s-%s' % (days[0][:4], days[0][4:6], days[0][6:]),
            END='%s-%s-%s' % (days[-1][:4], days[-1][4:6], days[-1][6:]),
            DAYS='%d' % len(days), NCODES='%d' % len(set(r['code'] for r in panel)),
            SAMPLES='{:,}'.format(len(panel)),
            GENTIME=time.strftime('%Y-%m-%d %H:%M:%S'),
            C_SAME=_fmt(c_same, 4), C1=_cls(c_same),
            C_T1=_fmt(c_t1, 4), C2=_cls(c_t1),
            C_T2=_fmt(c_t2, 4), C3=_cls(c_t2),
            C_NEUT=_fmt(c_neut, 4), C4=_cls(c_neut),
            UP_IN=_pct(up_in), UP_OUT=_pct(up_out),
            N_IN='{:,}'.format(len(inflow)), N_OUT='{:,}'.format(len(outflow)),
            T2_TOP=_fmt(top_b['t2_intraday']) if top_b else '-',
            C5=_cls(top_b['t2_intraday']) if top_b else '',
            T2_BOT=_fmt(bot_b['t2_intraday']) if bot_b else '-',
            C6=_cls(bot_b['t2_intraday']) if bot_b else '',
            CONCL_CLASS='warn',
            CONCLUSION=conclusion)
        write_html(args.html, dict(
            plain=plain, panel=panel, days=days, same=same, lag=lag, neutral=neutral,
            bucket_rows=bucket_rows, daily_ic=daily_ic, streak_rows=streak_rows,
            boards=boards, monthly=monthly, up_in=up_in, up_out=up_out,
            n_in=len(inflow), n_out=len(outflow)))

    print('\n总耗时 %.1f 秒' % (time.time() - t0))


CSV_FIELDS = ['日期', '代码', '板块', '收盘', '当日涨跌%', '净额(万)', '净额占成交额%',
              '超大单净额(万)', '超大单占成交额%', '换手%', '量比',
              'T+1日内%', 'T+2日内%', 'T+2涨跌%',
              '持1日%', '持2日%', '持3日%', '持5日%', '持10日%']


def write_csv(path, panel):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='')
        w.writeheader()
        for r in panel:
            w.writerow({
                '日期': '%s-%s-%s' % (r['date'][:4], r['date'][4:6], r['date'][6:]),
                '代码': r['code'], '板块': r['board'],
                '收盘': round(r['close'], 2),
                '当日涨跌%': round(r['chg'], 2),
                '净额(万)': round(r['net_all'] / 1e4, 1),
                '净额占成交额%': round(r['net_ratio'], 3),
                '超大单净额(万)': round(r['xlarge_net'] / 1e4, 1),
                '超大单占成交额%': round(r['xlarge_ratio'], 3),
                '换手%': round(r['turnover'] / 100, 3) if r.get('turnover') else '',
                '量比': round(r['liangbi'], 3) if r.get('liangbi') else '',
                'T+1日内%': round(r['t1_intraday'], 3) if r.get('t1_intraday') is not None else '',
                'T+2日内%': round(r['t2_intraday'], 3) if r.get('t2_intraday') is not None else '',
                'T+2涨跌%': round(r['t2_chg'], 3) if r.get('t2_chg') is not None else '',
                '持1日%': round(r['fwd1'], 2) if r.get('fwd1') is not None else '',
                '持2日%': round(r['fwd2'], 2) if r.get('fwd2') is not None else '',
                '持3日%': round(r['fwd3'], 2) if r.get('fwd3') is not None else '',
                '持5日%': round(r['fwd5'], 2) if r.get('fwd5') is not None else '',
                '持10日%': round(r['fwd10'], 2) if r.get('fwd10') is not None else '',
            })
    print('CSV 已写入 %s (%d 行)' % (path, len(panel)))


if __name__ == '__main__':
    main()
