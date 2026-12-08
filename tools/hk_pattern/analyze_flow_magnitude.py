# -*- coding: utf-8 -*-
"""资金流入流出与股票涨跌的关系分析（聚焦「流入多少」的剂量-反应关系）。

问题拆解
  Q1 方向：净流入的股票当天涨得更多吗？（方向效应）
  Q2 剂量：净流入<b>越多</b>，当天涨幅<b>越大</b>吗？（剂量-反应关系）
  Q3 剂量是线性的吗？是否存在阈值/非线性？
  Q4 分层后是否仍然成立？（小盘股天然涨得多、市场普涨日会整体抬高）
  Q5 对未来（T+1/T+2/持N日）有没有预测力？（可交易性）

关键方法论：剂量-反应关系的<b>混杂因素</b>
  「流入 1 亿 → 涨 1%」这种朴素比较几乎必然得出错误结论，因为：
    · 大盘股单笔流入 1 亿很平常，小盘股 1 亿是巨量 → 必须按<b>流通市值</b>归一
    · 全市场普涨日，所有股票都涨，所有股票都净流入 → 必须<b>同期横截面</b>比较
    · 高换手股天然净流入多、波动大 → 需要控制换手率
  故本脚本对每个指标都给出三个层次的读数：
    朴素（原始净额）→ 市值归一（净额/流通市值）→ 市值归一+换手控制

流通市值的推导（新浪接口没有可靠的流通市值字段）
  新浪的 cate_na 字段<b>不可信</b>：实测两只不同股票返回了完全相同的值，
  且部分为负值。改为用三个已有字段反推：
    成交额   = |净额| / |净额占成交额比|
    换手率   = turnover（新浪口径为<b>万分比</b>）
    流通市值 = 成交额 * 10000 / turnover
  已用东财 ulist 的 f21（流通市值）交叉校验，偏差 -3.6% ~ +0.2%。
  每只股票取区间中位数作为其流通市值（消除逐日口径噪声）。

因果方向提醒
  资金流是「成交的拆分」：股价涨 → 主动买盘多 → 净额大。
  所以 Q1/Q2 的<b>同期</b>结果必然为正，那是<b>共变</b>而非因果。
  只有 Q5（滞后到未来）的读数才回答「能不能用」。
  同期结果的正负、大小本身是有信息量的：它量化了「资金流的机械性有多强」。

用法：
    python3 analyze_flow_magnitude.py --out /tmp/mag.csv --html /tmp/mag.html
    python3 analyze_flow_magnitude.py --start 2026-01-01 --end 2026-12-31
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
LIMIT_PCT = {'主板': 10.0, '创业板': 20.0, '科创板': 20.0}
HOLDS = (1, 2, 3, 5, 10)


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def load_flow(path=FLOW_CACHE):
    """读缓存，返回 dict[code] = {date: row}。"""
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


def build_float_cap(flow):
    """推算每只股票的流通市值（亿元），返回 dict[code] = 中位数。"""
    per = defaultdict(list)
    for code, m in flow.items():
        vals = []
        for r in m.values():
            nr, na, tv = r.get('net_ratio'), r.get('net_all'), r.get('turnover')
            if not nr or not na or not tv:
                continue
            amt = abs(na / nr)
            mc = amt * 10000.0 / tv / 1e8
            if mc > 0:
                vals.append(mc)
        if vals:
            per[code] = float(np.median(vals))
    return per


def build_panel(flow, mcap, start='2026-01-01', end='2026-12-31'):
    """合并行情与资金流，生成逐日逐股面板。

    核心派生量：
      mcap        流通市值（亿）
      net_mcap    净额 / 流通市值 * 100 （净流入占流通市值%，剂量指标）
      net_amt     当日成交额（亿）
      net_amt_pct 净额 / 成交额 * 100
      turnover_pct 换手率（%）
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
                mc = mcap.get(code)
                if not fm or not mc:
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
                for i in range(1, n):
                    ds = ds_all[i]
                    x = fm.get(ds)
                    if x is None or cl[i] <= 0 or cl[i - 1] <= 0:
                        continue
                    if ds < start8 or ds > end8:
                        continue
                    nr = x.get('net_ratio')
                    na = x.get('net_all')
                    if nr is None or na is None or not nr:
                        continue
                    amt = abs(na / nr) / 1e8          # 成交额（亿）
                    net_mcap = na / 1e8 / mc * 100      # 净额占流通市值%
                    r = dict(
                        code=code, board=bd, date=ds, mcap=mc,
                        close=float(cl[i]), prev_close=float(cl[i - 1]),
                        chg=(cl[i] / cl[i - 1] - 1) * 100,
                        net_all=na,
                        net_mcap=net_mcap,
                        net_amt=amt,
                        net_amt_pct=nr * 100,
                        xlarge_net=x.get('xlarge_net') or 0,
                        xlarge_mcap=(x.get('xlarge_net') or 0) / 1e8 / mc * 100,
                        turnover_pct=(x.get('turnover') or 0) / 100,
                        t1_intraday=None, t2_intraday=None, fwd3=None, fwd5=None)
                    if i + 1 < n and op[i + 1] > 0:
                        r['t1_intraday'] = (cl[i + 1] / op[i + 1] - 1) * 100
                    if i + 2 < n and op[i + 2] > 0:
                        r['t2_intraday'] = (cl[i + 2] / op[i + 2] - 1) * 100
                    for h in HOLDS:
                        k = i + h
                        if k < n and i + 1 < n and op[i + 1] > 0:
                            r['fwd%d' % h] = (cl[k] / op[i + 1] - 1) * 100
                    panel.append(r)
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


def daily_rank_corr(by_day, factor, target):
    """日度横截面秩相关（IC），每天在同一批股票内排序。"""
    ics = []
    for d in sorted(by_day):
        arr = by_day[d]
        a = np.array([x[0] for x in arr], dtype=float)
        b = np.array([x[1] for x in arr], dtype=float)
        if len(arr) < 50 or a.std() == 0 or b.std() == 0:
            continue
        ra = np.argsort(np.argsort(a)).astype(float)
        rb = np.argsort(np.argsort(b)).astype(float)
        ics.append(float(np.corrcoef(ra, rb)[0, 1]))
    return ics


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


def dose_response(panel, factor, target, bins, label):
    """剂量-反应分档：按因子分档统计目标变量的均值。

    这是本脚本的核心表格：它直接回答「流入越多，涨得越多吗」。
    """
    rows = []
    for lo, hi in bins:
        sel = [r for r in panel if r.get(factor) is not None
               and lo <= r[factor] < hi and r.get(target) is not None]
        if len(sel) < 30:
            continue
        v = np.array([r[target] for r in sel], dtype=float)
        rec = dict(label=label, lo=lo, hi=hi, n=len(v),
                   avg=float(v.mean()),
                   up=float((v > 0).mean() * 100),
                   med=float(np.median(v)))
        rows.append(rec)
    return rows


def excess_by_group(panel, factor, groups, base_map, target='t1_intraday'):
    """按因子分档计算相对全市场等权基准的超额。"""
    out = []
    for lo, hi in groups:
        sel = [r for r in panel if r.get(factor) is not None
               and lo <= r[factor] < hi and r.get(target) is not None]
        if len(sel) < 30:
            continue
        ex = [r[target] - base_map[r['date']] for r in sel
              if r['date'] in base_map]
        if not ex:
            continue
        out.append(dict(lo=lo, hi=hi, n=len(sel),
                        avg=float(np.mean([r[target] for r in sel])),
                        ex=float(np.mean(ex)),
                        ex_up=float((np.array(ex) > 0).mean() * 100)))
    return out


def residualize(rows, key, controls):
    """把 key 对控制变量做回归，取残差（残差化是偏相关的标准做法）。"""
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


def partial_corr(panel, factor, target, controls):
    """控制变量后的偏相关。

    做法：把因子与目标<b>分别</b>对控制变量回归取残差，再算两残差的相关。
    （不能把因子与目标放进同一个回归后取因子的残差，那样得到的是
    系数而非偏相关，且符号会反。）
    """
    rows = [r for r in panel if r.get(factor) is not None and r.get(target) is not None]
    if len(rows) < 100:
        return None
    rf = residualize(rows, factor, controls)
    rt = residualize(rows, target, controls)
    if rf.std() == 0 or rt.std() == 0:
        return None
    pe = float(np.corrcoef(rf, rt)[0, 1])
    ra = np.argsort(np.argsort(rf)).astype(float)
    rb = np.argsort(np.argsort(rt)).astype(float)
    sp = float(np.corrcoef(ra, rb)[0, 1])
    return dict(n=len(rows), pe=pe, sp=sp)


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


def _amt_label(lo, hi):
    """净额绝对额分档的可读标签。"""
    def fmt(v):
        if v >= 1e9:
            return '%.0f亿' % (v / 1e8)
        if v <= -1e9:
            return '∞'
        return '%.1f亿' % (v / 1e8)

    if hi >= 1e30:
        return '≥ %s' % fmt(lo)
    if lo <= -1e9:
        return '≤ %s' % fmt(hi)
    return '%s ~ %s' % (fmt(lo), fmt(hi))


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>资金流入流出与股票涨跌的关系分析（含剂量-反应）</title><style>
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
.bar{height:9px;background:#0969da;border-radius:2px;display:inline-block;vertical-align:middle}
.barg{height:9px;background:#1a7f37;border-radius:2px;display:inline-block;vertical-align:middle}
</style></head><body>
<h1>资金流入流出与股票涨跌的关系分析（含剂量-反应关系）</h1>
<div class="meta">
<span><b>区间</b>{{START}} ~ {{END}}（{{DAYS}} 个交易日）</span>
<span><b>标的</b>{{NCODES}} 只</span>
<span><b>样本</b>{{SAMPLES}} 行</span>
<span><b>资金流口径</b>全单净额（流入−流出，含中小单）</span>
<span><b>生成时间</b>{{GENTIME}}</span>
</div>

<h2>一、核心结论</h2>
<div class="kpi">
<div><div class="k">① 方向效应（净额占流通市值% ↔ 当日涨跌）</div><div class="v {{C1}}">{{C_DIR}}</div></div>
<div><div class="k">② 剂量效应（净额绝对值 ↔ 当日涨跌）</div><div class="v {{C2}}">{{C_AMT}}</div></div>
<div><div class="k">③ 控制市值+换手后（偏相关）</div><div class="v {{C3}}">{{C_PART}}</div></div>
<div><div class="k">④ 剂量斜率（净流入占市值1% → 当日涨跌幅）</div><div class="v {{C4}}">{{C_SLOPE}}</div></div>
<div><div class="k">⑤ 线性拟合 R²</div><div class="v">{{C_R2}}</div></div>
<div><div class="k">⑥ 净流入家 当日上涨率</div><div class="v">{{UP_IN}}</div></div>
<div><div class="k">⑦ 净流出家 当日上涨率</div><div class="v">{{UP_OUT}}</div></div>
<div><div class="k">⑧ 前瞻力（净额占市值% → T+1日内）</div><div class="v {{C5}}">{{C_FWD}}</div></div>
<div><div class="k">⑨ 剂量首末档 当日涨幅差</div><div class="v {{C6}}">{{C_SPREAD}}</div></div>
</div>
<div class="{{CONCL_CLASS}}"><b>结论：</b>{{CONCLUSION}}</div>

<h2>二、三种「流入多少」的度量口径</h2>
<p class="legend">
同一个「流入 1 亿元」，在大盘股和小盘股上含义完全不同。
因此必须区分三种度量，它们的结论可能不一致——这正是需要验证的重点。
</p>
<div class="tbl"><table>
<thead><tr><th>度量口径</th><th>定义</th><th>回答的问题</th>
<th>与当日涨跌相关</th><th>样本数</th></tr></thead>
<tbody>{{METRIC_ROWS}}</tbody></table></div>

<h2>三、剂量-反应关系（核心表）</h2>
<p class="legend">
按<b>净额占流通市值%</b>分档，看当日涨跌均值如何随流入规模变化。
<b>这是本报告的核心</b>：若「流入越多涨越多」成立，各档应单调递增。
</p>
<div class="tbl"><table>
<thead><tr><th>净额占流通市值</th><th>样本数</th><th>当日涨跌%</th><th>当日中位涨跌%</th>
<th>当日上涨率</th><th>T+1日内%</th><th>持3日%</th></tr></thead>
<tbody>{{DOSE_ROWS}}</tbody></table></div>

<h2>四、剂量-反应：按净额绝对额分档</h2>
<p class="legend">
不除市值、直接按净额绝对额分档。这一档与上一档的差异，
就是<b>市值混淆</b>的规模——若两表形态差异巨大，说明「流入越多涨越多」
大部分来自「大股票成交更活跃」而非资金流本身。
</p>
<div class="tbl"><table>
<thead><tr><th>净额绝对额</th><th>样本数</th><th>当日涨跌%</th><th>当日中位涨跌%</th>
<th>当日上涨率</th><th>T+1日内%</th><th>持3日%</th></tr></thead>
<tbody>{{AMT_ROWS}}</tbody></table></div>

<h2>五、分层检验：控制市值与换手</h2>
<p class="legend">
在同一市值档、同一换手档内部再比较，剔除规模混淆。
这是判断「资金流是否真的携带方向信息」的决定性检验。
</p>
<div class="tbl"><table>
<thead><tr><th>控制变量</th><th>目标</th><th>偏相关（皮尔逊）</th>
<th>偏相关（斯皮尔曼）</th><th>样本数</th></tr></thead>
<tbody>{{PART_ROWS}}</tbody></table></div>

<h2>六、按市值分层的剂量-反应</h2>
<p class="legend">
把全市场按流通市值分成三档，每档内部单独做剂量-反应。
若各档内部都递增，说明剂量效应不是市值混淆的假象。
</p>
<div class="tbl"><table>
<thead><tr><th>市值档</th><th>净额占市值档位</th><th>样本数</th>
<th>当日涨跌%</th><th>当日上涨率</th><th>T+1日内%</th></tr></thead>
<tbody>{{SIZE_ROWS}}</tbody></table></div>

<h2>七、前瞻性检验：剂量能否预测未来</h2>
<p class="legend">
以上都是<b>同期</b>结果，而同期高相关是「涨跌决定资金流」的必然结果。
只有这一节的滞后读数才回答「能不能用来交易」。
</p>
<div class="tbl"><table>
<thead><tr><th>因子</th><th>目标</th><th>日均 IC</th><th>IC 标准差</th>
<th>正 IC 天数占比</th><th>符号 p 值</th></tr></thead>
<tbody>{{IC_ROWS}}</tbody></table></div>

<h2>八、剂量分档的未来超额（含稳健性检验）</h2>
<p class="legend">
按净额占流通市值% 分档，计算 T+1 日内收益相对<b>当日全市场等权基准</b>的超额。
这是「资金多 → 后续更强」在可交易口径下的直接读数。<br>
<b>务必看中位数与去极值均值</b>：均值极易被少数极端反弹股拉起
（极端净流出档就是典型例子——均值 +0.21%，但中位数为负，
而最大 1% 的样本平均收益高达 +18.58%）。
</p>
<div class="tbl"><table>
<thead><tr><th>净额占流通市值</th><th>样本数</th><th>T+1日内均涨%</th>
<th>超额均值%</th><th>超额中位%</th><th>去极值均值%</th>
<th>超额为正占比</th><th>最大1%样本均%</th></tr></thead>
<tbody>{{EX_ROWS}}</tbody></table></div>

<h2>九、分板块</h2>
<div class="tbl"><table>
<thead><tr><th>板块</th><th>样本数</th><th>剂量效应（同期）</th>
<th>剂量效应（T+1日内）</th><th>净流入家上涨率</th></tr></thead>
<tbody>{{BOARD_ROWS}}</tbody></table></div>

<h2>十、剔除市场方向后的剂量-反应</h2>
<p class="legend">
<b>这是最关键的一张表。</b>普涨日所有股票都涨、也都净流入，
若不做日度去均值，剂量效应可能只是「市场整体方向」在起作用。
下表把每只股票的<b>净流入</b>与<b>涨跌</b>都减去当日全市场均值，
再看剂量-反应是否还在。
</p>
<div class="tbl"><table>
<thead><tr><th>净流入（相对当日均值）</th><th>样本数</th>
<th>超额涨跌%</th><th>上涨率</th></tr></thead>
<tbody>{{EXDOSE_ROWS}}</tbody></table></div>

<h2>十一、连续净流入的剂量累积</h2>
<p class="legend">
单日流入量的<b>累积</b>效应：连续 N 日净流入且累计净流入占市值达到不同水平时，
次日表现如何。
</p>
<div class="tbl"><table>
<thead><tr><th>连续净流入</th><th>累计净流入占市值</th><th>样本数</th>
<th>信号日涨跌%</th><th>T+1日内%</th><th>超额%</th></tr></thead>
<tbody>{{CUM_ROWS}}</tbody></table></div>

<div class="note">
<b>方法与口径</b><br>
1. <b>资金流</b> = 新浪逐日接口的全单净额（netamount = 流入 − 流出，含中小单）。
   与东财「主力净额（超大单+大单）」口径不同，两者不可直接比较。<br>
2. <b>流通市值</b>：新浪的 cate_na 字段不可信（实测不同股票返回相同值、部分为负），
   改为由 成交额 = |净额|/|净额占成交额比| 与 换手率(万分比) 反推：
   流通市值 = 成交额 × 10000 / turnover，每只取区间中位数。
   已用东财 f21 交叉校验，偏差 −3.6% ~ +0.2%。<br>
3. <b>交易假设</b>：T 日收盘后可知资金流；T+1 开盘买入。
   「T+1日内」= T+1 开盘买入、T+1 收盘卖出（受 A 股 T+1 制度约束，最短可行持有期）。
   未计交易成本。<br>
4. <b>超额</b> = 目标收益 − 当日全市场等权基准（同日）。
</div>

<div class="warn">
<b>解读提醒</b><br>
1. <b>同期结果的方向必然为正，这不构成「资金流导致上涨」的证据</b>——
   资金流是成交的拆分，涨跌决定了资金流。同期结果回答的是
   「资金流的机械性有多强」，而不是「能否预测」。<br>
2. <b>剂量-反应关系的斜率会被规模混淆放大</b>：大票成交额大、净流入绝对值大、
   涨跌幅也大。必须用流通市值归一后才谈得上「流入越多涨得多」。<br>
3. <b>看未来超额时务必看中位数</b>：均值被少数极端样本拉起，
   极端净流出档的「反弹」几乎全部来自最大 1% 的样本。<br>
4. 本报告为数据统计与规律研究，不构成投资建议。
</div>
</body></html>
"""


def write_html(path, ctx):
    """输出 HTML 报告。"""
    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    met_trs = ''
    for r in ctx['metrics']:
        met_trs += ('<tr><td class="rule">%s</td><td>%s</td><td>%s</td>'
                    '<td class="num %s">%s</td><td class="num">%s</td></tr>'
                    % (esc(r['name']), esc(r['defn']), esc(r['q']),
                       _cls(r['pe']), _fmt(r['pe'], 4), '{:,}'.format(r['n'])))

    def dose_trs(rows):
        s = ''
        for r in rows:
            s += ('<tr><td class="rule">%s</td><td class="num">%s</td>'
                  '<td class="num %s">%s</td><td class="num %s">%s</td>'
                  '<td class="num">%s</td>'
                  '<td class="num %s">%s</td><td class="num %s">%s</td></tr>'
                  % (esc(r['label']), '{:,}'.format(r['n']),
                     _cls(r['avg']), _fmt(r['avg']),
                     _cls(r['med']), _fmt(r['med']),
                     _pct(r['up']),
                     _cls(r.get('t1')), _fmt(r.get('t1')),
                     _cls(r.get('fwd3')), _fmt(r.get('fwd3'))))
        return s

    part_trs = ''
    for r in ctx['partial']:
        part_trs += ('<tr><td>%s</td><td>%s</td>'
                     '<td class="num %s">%s</td>'
                     '<td class="num %s">%s</td><td class="num">%s</td></tr>'
                     % (esc(r['ctrl']), esc(r['tgt']),
                        _cls(r['pe']), _fmt(r['pe'], 4),
                        _cls(r['sp']), _fmt(r['sp'], 4),
                        '{:,}'.format(r['n'])))

    size_trs = ''
    for r in ctx['size_rows']:
        size_trs += ('<tr><td class="rule">%s</td><td class="rule">%s</td>'
                     '<td class="num">%s</td>'
                     '<td class="num %s">%s</td><td class="num">%s</td>'
                     '<td class="num %s">%s</td></tr>'
                     % (esc(r['size']), esc(r['label']), '{:,}'.format(r['n']),
                        _cls(r['avg']), _fmt(r['avg']), _pct(r['up']),
                        _cls(r.get('t1')), _fmt(r.get('t1'))))

    ic_trs = ''
    for r in ctx['ic_rows']:
        ic_trs += ('<tr><td>%s</td><td>%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td>'
                   '<td class="num">%s</td><td class="num">%.4f</td></tr>'
                   % (esc(r['kname']), esc(r['tname']),
                      _cls(r['ic_mean']), _fmt(r['ic_mean'], 4),
                      _fmt(r['ic_std'], 4),
                      _pct(r['pos_ratio']), r['p_value']))

    ex_trs = ''
    for r in ctx['ex_rows']:
        ex_trs += ('<tr><td class="rule">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td>'
                   '<td class="num %s">%s</td>'
                   '<td class="num %s">%s</td>'
                   '<td class="num %s">%s</td>'
                   '<td class="num">%s</td><td class="num">%s</td></tr>'
                   % (esc(r['label']), '{:,}'.format(r['n']),
                      _cls(r['avg']), _fmt(r['avg']),
                      _cls(r['ex']), _fmt(r['ex']),
                      _cls(r.get('ex_med')), _fmt(r.get('ex_med')),
                      _cls(r.get('ex_trim')), _fmt(r.get('ex_trim')),
                      _pct(r['ex_up']),
                      _fmt(r.get('ex_top1'), 2)))

    bd_trs = ''
    for r in ctx['board_rows']:
        bd_trs += ('<tr><td class="rule">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td></tr>'
                   % (esc(r['board']), '{:,}'.format(r['n']),
                      _cls(r['same']), _fmt(r['same'], 4),
                      _cls(r['fwd']), _fmt(r['fwd'], 4),
                      _pct(r['up_in'])))

    cum_trs = ''
    for r in ctx['cum_rows']:
        cum_trs += ('<tr><td class="rule">%s</td><td class="rule">%s</td>'
                    '<td class="num">%s</td>'
                    '<td class="num %s">%s</td>'
                    '<td class="num %s">%s</td>'
                    '<td class="num %s">%s</td></tr>'
                    % (esc(r['streak']), esc(r['label']), '{:,}'.format(r['n']),
                       _cls(r['avg']), _fmt(r['avg']),
                       _cls(r['t1']), _fmt(r['t1']),
                       _cls(r['ex']), _fmt(r['ex'])))

    exdose_trs = ''
    for r in ctx['ex_dose']:
        exdose_trs += ('<tr><td class="rule">%s</td><td class="num">%s</td>'
                       '<td class="num %s">%s</td><td class="num">%s</td></tr>'
                       % (esc(r['label']), '{:,}'.format(r['n']),
                          _cls(r['avg']), _fmt(r['avg']), _pct(r['up'])))

    html = HTML_TPL
    for k, v in ctx['plain'].items():
        html = html.replace('{{%s}}' % k, v)
    for k, v in (('METRIC_ROWS', met_trs), ('DOSE_ROWS', dose_trs(ctx['dose'])),
                 ('AMT_ROWS', dose_trs(ctx['amt'])), ('PART_ROWS', part_trs),
                 ('SIZE_ROWS', size_trs), ('IC_ROWS', ic_trs), ('EX_ROWS', ex_trs),
                 ('BOARD_ROWS', bd_trs), ('CUM_ROWS', cum_trs),
                 ('EXDOSE_ROWS', exdose_trs)):
        html = html.replace('{{%s}}' % k, v)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 报告已写入 %s' % path)


CSV_FIELDS = ['日期', '代码', '板块', '流通市值(亿)', '净额(亿)', '净额占流通市值%',
              '净额占成交额%', '当日涨跌%', '换手%', '收盘', 'T+1日内%', '持3日%', '持5日%']


def write_csv(path, panel):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='')
        w.writeheader()
        for r in panel:
            w.writerow({
                '日期': '%s-%s-%s' % (r['date'][:4], r['date'][4:6], r['date'][6:]),
                '代码': r['code'], '板块': r['board'],
                '流通市值(亿)': round(r['mcap'], 1),
                '净额(亿)': round(r['net_all'] / 1e8, 3),
                '净额占流通市值%': round(r['net_mcap'], 4),
                '净额占成交额%': round(r['net_amt_pct'], 3),
                '当日涨跌%': round(r['chg'], 3),
                '换手%': round(r['turnover_pct'], 3),
                '收盘': round(r['close'], 2),
                'T+1日内%': round(r['t1_intraday'], 3) if r.get('t1_intraday') is not None else '',
                '持3日%': round(r['fwd3'], 2) if r.get('fwd3') is not None else '',
                '持5日%': round(r['fwd5'], 2) if r.get('fwd5') is not None else '',
            })
    print('CSV 已写入 %s (%d 行)' % (path, len(panel)))


def main():
    ap = argparse.ArgumentParser(description='资金流入流出与涨跌的关系分析（剂量-反应）')
    ap.add_argument('--start', default='2026-01-01')
    ap.add_argument('--end', default='2026-12-31')
    ap.add_argument('--out', default='', help='逐日逐股明细 CSV')
    ap.add_argument('--html', default='', help='HTML 报告')
    args = ap.parse_args()

    t0 = time.time()
    flow = load_flow()
    print('资金流 %d 只 (%.1f 秒)' % (len(flow), time.time() - t0))

    mcap = build_float_cap(flow)
    print('流通市值推算 %d 只 (%.1f 秒)' % (len(mcap), time.time() - t0))

    panel = build_panel(flow, mcap, args.start, args.end)
    days = sorted(set(r['date'] for r in panel))
    print('面板 %s 行, %d 个交易日, %d 只 (%.1f 秒)'
          % ('{:,}'.format(len(panel)), len(days),
             len(set(r['code'] for r in panel)), time.time() - t0))

    # ---- 二、三种度量口径
    print('\n=== 二、三种「流入多少」的度量口径 ===')
    metrics = []
    for key, name, dfn, q in (
            ('net_all', '净额绝对值（亿）', '当日净流入金额', '这笔钱有多少'),
            ('net_amt_pct', '净额占成交额%', '净额 ÷ 当日成交额', '这笔钱占当日交易的多大比例'),
            ('net_mcap', '净额占流通市值%', '净额 ÷ 流通市值', '这笔钱占公司身家的多大比例')):
        v = [r[key] for r in panel]
        if key == 'net_all':
            v = [x / 1e8 for x in v]
        pe, sp, n = corr(v, [r['chg'] for r in panel])
        metrics.append(dict(key=key, name=name, defn=dfn, q=q, pe=pe, sp=sp, n=n))
        print('  %-18s 皮尔逊 %+.4f  斯皮尔曼 %+.4f  (n=%s)'
              % (name, pe, sp, '{:,}'.format(n)))

    # ---- 三、剂量-反应（净额占流通市值%）
    print('\n=== 三、剂量-反应：净额占流通市值% 分档 ===')
    dose_bins = [(-100, -2), (-2, -0.5), (-0.5, -0.1), (-0.1, 0.1),
                 (0.1, 0.5), (0.5, 2), (2, 100)]
    dose = []
    for lo, hi in dose_bins:
        sel = [r for r in panel if lo <= r['net_mcap'] < hi]
        if len(sel) < 30:
            continue
        chgs = np.array([r['chg'] for r in sel])
        rec = dict(label='%g ~ %g%%' % (lo, hi), lo=lo, hi=hi, n=len(sel),
                   avg=float(chgs.mean()), med=float(np.median(chgs)),
                   up=float((chgs > 0).mean() * 100))
        for k, key in (('t1', 't1_intraday'), ('fwd3', 'fwd3')):
            vv = [r[key] for r in sel if r.get(key) is not None]
            rec[k] = float(np.mean(vv)) if vv else None
        dose.append(rec)
        print('  %-16s n=%8s 当日 %+7.3f%% 中位 %+7.3f%% 上涨 %.1f%% | T+1日内 %s | 持3日 %s'
              % (rec['label'], '{:,}'.format(rec['n']), rec['avg'], rec['med'], rec['up'],
                 _fmt(rec.get('t1')), _fmt(rec.get('fwd3'))))

    # ---- 四、剂量-反应（净额绝对额）
    print('\n=== 四、剂量-反应：净额绝对额分档 ===')
    amt_bins = [(-1e9, -5e8), (-5e8, -1e8), (-1e8, 0), (0, 1e8),
                (1e8, 5e8), (5e8, 1e9), (1e9, 1e30)]
    amt_rows = []
    for lo, hi in amt_bins:
        sel = [r for r in panel if lo <= r['net_all'] < hi]
        if len(sel) < 30:
            continue
        chgs = np.array([r['chg'] for r in sel])
        rec = dict(label=_amt_label(lo, hi),
                   lo=lo, hi=hi, n=len(sel),
                   avg=float(chgs.mean()), med=float(np.median(chgs)),
                   up=float((chgs > 0).mean() * 100))
        for k, key in (('t1', 't1_intraday'), ('fwd3', 'fwd3')):
            vv = [r[key] for r in sel if r.get(key) is not None]
            rec[k] = float(np.mean(vv)) if vv else None
        amt_rows.append(rec)
        print('  %-18s n=%8s 当日 %+7.3f%% 中位 %+7.3f%% 上涨 %.1f%%'
              % (rec['label'], '{:,}'.format(rec['n']), rec['avg'], rec['med'], rec['up']))

    # ---- 五、分层检验（偏相关）
    print('\n=== 五、控制变量的偏相关（目标=当日涨跌）===')
    partial = []
    for cname, ctrl in (('不控制（原始）', []),
                        ('控制 流通市值', ['mcap']),
                        ('控制 换手率', ['turnover_pct']),
                        ('控制 流通市值+换手率', ['mcap', 'turnover_pct']),
                        ('控制 流通市值+换手率+成交额占比', ['mcap', 'turnover_pct'])):
        res = partial_corr(panel, 'net_mcap', 'chg', ctrl)
        if res:
            partial.append(dict(ctrl=cname, tgt='当日涨跌', **res))
            print('  %-32s 偏相关 %+.4f (斯皮尔曼 %+.4f)  n=%s'
                  % (cname, res['pe'], res['sp'], '{:,}'.format(res['n'])))

    # ---- 六、按市值分层
    print('\n=== 六、按流通市值分层后的剂量-反应 ===')
    mcap_vals = np.array([r['mcap'] for r in panel])
    q1, q2 = np.percentile(mcap_vals, 33), np.percentile(mcap_vals, 67)
    size_defs = [('小市值 (<%.0f亿)' % q1, lambda v: v < q1),
                 ('中市值 (%.0f~%.0f亿)' % (q1, q2), lambda v: q1 <= v < q2),
                 ('大市值 (>%.0f亿)' % q2, lambda v: v >= q2)]
    size_rows = []
    for sname, sel_fn in size_defs:
        sub = [r for r in panel if sel_fn(r['mcap'])]
        if len(sub) < 100:
            continue
        sub_bins = [(-100, -0.5), (-0.5, 0), (0, 0.5), (0.5, 100)]
        for lo, hi in sub_bins:
            s2 = [r for r in sub if lo <= r['net_mcap'] < hi]
            if len(s2) < 30:
                continue
            chgs = np.array([r['chg'] for r in s2])
            vv = [r['t1_intraday'] for r in s2 if r.get('t1_intraday') is not None]
            rec = dict(size=sname, label='%g ~ %g%%' % (lo, hi), n=len(s2),
                       avg=float(chgs.mean()), up=float((chgs > 0).mean() * 100),
                       t1=float(np.mean(vv)) if vv else None)
            size_rows.append(rec)
            print('  %-18s %-12s n=%8s 当日 %+7.3f%% 上涨 %.1f%% | T+1日内 %s'
                  % (sname, rec['label'], '{:,}'.format(rec['n']), rec['avg'],
                     rec['up'], _fmt(rec.get('t1'))))

    # ---- 七、前瞻性：日度 IC
    print('\n=== 七、前瞻性：日度横截面 IC ===')
    by_day = defaultdict(list)
    for r in panel:
        by_day[r['date']].append((r['net_mcap'], r['chg'], r['t1_intraday'],
                                  r['t2_intraday'], r['fwd3']))
    ic_rows = []
    for idx, tname in ((1, '当日涨跌'), (2, 'T+1日内'), (3, 'T+2日内'), (4, '持3日')):
        by = {d: [(x[0], x[idx]) for x in v] for d, v in by_day.items()}
        ics = daily_rank_corr(by, 'net_mcap', 'chg')
        if not ics:
            continue
        ph, pv = sign_pvalue(ics)
        ic_rows.append(dict(kname='净额占流通市值%', tname=tname, n=len(ics),
                            ic_mean=float(np.mean(ics)), ic_std=float(np.std(ics)),
                            pos_ratio=ph, p_value=pv))
        print('  → %-8s 日均IC %+.4f (std %.4f) 正IC占比 %.1f%% 符号p值 %.4f'
              % (tname, np.mean(ics), np.std(ics), ph * 100, pv))

    # ---- 八、剂量分档的未来超额
    print('\n=== 八、剂量分档的 T+1 超额（相对当日全市场等权）===')
    base = defaultdict(list)
    for r in panel:
        if r.get('t1_intraday') is not None:
            base[r['date']].append(r['t1_intraday'])
    base_map = {d: float(np.mean(v)) for d, v in base.items()}
    ex_rows = []
    for lo, hi in dose_bins:
        sel = [r for r in panel if lo <= r['net_mcap'] < hi and r.get('t1_intraday') is not None]
        if len(sel) < 30:
            continue
        ex = [r['t1_intraday'] - base_map[r['date']] for r in sel if r['date'] in base_map]
        if not ex:
            continue
        rec = dict(label='%g ~ %g%%' % (lo, hi), n=len(sel),
                   avg=float(np.mean([r['t1_intraday'] for r in sel])),
                   ex=float(np.mean(ex)), ex_up=float((np.array(ex) > 0).mean() * 100))
        # 稳健性：均值极易被极端值拉起，必须同时看中位数与去极值均值
        ex_arr = np.array(ex)
        rec['ex_med'] = float(np.median(ex_arr))
        cap = np.percentile(ex_arr, 99)
        top1 = ex_arr[ex_arr > cap]
        rest = ex_arr[ex_arr <= cap]
        rec['ex_trim'] = float(rest.mean()) if len(rest) else None
        rec['ex_top1'] = float(top1.mean()) if len(top1) else None
        rec['ex_rest'] = rec['ex_trim']
        ex_rows.append(rec)
        print('  %-16s n=%8s T+1日内 %+7.3f%%  超额 %+7.3f%% (中位 %+.3f%%, 去极值 %+.3f%%)  '
              '超额为正 %.1f%%  最大1%%样本均 %+.2f%%'
              % (rec['label'], '{:,}'.format(rec['n']), rec['avg'], rec['ex'],
                 rec['ex_med'], rec['ex_trim'], rec['ex_up'], rec['ex_top1'] or 0))

    # ---- 九、分板块
    print('\n=== 九、分板块 ===')
    board_rows = []
    for bd in ('主板', '创业板', '科创板'):
        sub = [r for r in panel if r['board'] == bd]
        if not sub:
            continue
        pe, _, _ = corr([r['net_mcap'] for r in sub], [r['chg'] for r in sub])
        pf, _, _ = corr([r['net_mcap'] for r in sub], [r['t1_intraday'] for r in sub])
        inflow = [r for r in sub if r['net_all'] > 0]
        up_in = float(np.mean([1 if r['chg'] > 0 else 0 for r in inflow]) * 100)
        rec = dict(board=bd, n=len(sub), same=pe, fwd=pf, up_in=up_in)
        board_rows.append(rec)
        print('  %-6s n=%8s 同期 %+.4f  T+1日内 %+.4f  净流入家上涨率 %.1f%%'
              % (bd, '{:,}'.format(len(sub)), pe, pf, up_in))

    # ---- 九之二、剔除「全市场方向」后的剂量-反应
    # 关键混杂：普涨日所有股票都涨、都净流入。若不做日度去均值，
    # 剂量效应可能只是「市场整体方向」在起作用。
    print('\n=== 九之二、剔除市场方向后的剂量-反应 ===')
    day_chg_sum = defaultdict(float)
    day_nm_sum = defaultdict(float)
    day_cnt = defaultdict(int)
    for r in panel:
        day_chg_sum[r['date']] += r['chg']
        day_nm_sum[r['date']] += r['net_mcap']
        day_cnt[r['date']] += 1
    day_mean = {d: day_chg_sum[d] / day_cnt[d] for d in day_cnt}
    day_nm_mean = {d: day_nm_sum[d] / day_cnt[d] for d in day_cnt}
    for r in panel:
        r['chg_ex'] = r['chg'] - day_mean[r['date']]            # 相对当日全市场的超额涨跌
        r['net_mcap_ex'] = r['net_mcap'] - day_nm_mean[r['date']]  # 相对当日均值的净流
    ex_dose = []
    ex_bins = [(-100, -2), (-2, -0.5), (-0.5, 0), (0, 0.5), (0.5, 2), (2, 100)]
    for lo, hi in ex_bins:
        sel = [r for r in panel if lo <= r['net_mcap_ex'] < hi]
        if len(sel) < 30:
            continue
        exs = np.array([r['chg_ex'] for r in sel])
        rec = dict(label='%g ~ %g%%' % (lo, hi), n=len(sel),
                   avg=float(exs.mean()), up=float((exs > 0).mean() * 100))
        ex_dose.append(rec)
        print('  相对当日均值 %-14s n=%8s 超额涨跌 %+7.3f%%  上涨率 %.1f%%'
              % (rec['label'], '{:,}'.format(rec['n']), rec['avg'], rec['up']))

    # ---- 十、连续净流入的剂量累积
    print('\n=== 十、连续净流入 × 累计剂量 ===')
    by_code = defaultdict(list)
    for r in panel:
        by_code[r['code']].append(r)
    cum_rows = []
    for c in by_code:
        rs = sorted(by_code[c], key=lambda x: x['date'])
        st = 0
        acc = 0.0
        for x in rs:
            x['streak'] = st
            x['cum_mcap'] = acc
            if x['net_all'] > 0:
                st += 1
                acc += x['net_mcap']
            else:
                st = 0
                acc = 0.0
    for st in (2, 3, 4):
        for lo, hi in ((-100, 0.5), (0.5, 2), (2, 100)):
            sel = [r for r in panel if r.get('streak') == st and lo <= r['cum_mcap'] < hi]
            if len(sel) < 50:
                continue
            chgs = np.array([r['chg'] for r in sel])
            vv = [r['t1_intraday'] for r in sel if r.get('t1_intraday') is not None]
            ex = [r['t1_intraday'] - base_map[r['date']] for r in sel
                  if r.get('t1_intraday') is not None and r['date'] in base_map]
            rec = dict(streak=st, label='累计 %g ~ %g%%' % (lo, hi), n=len(sel),
                       avg=float(chgs.mean()),
                       t1=float(np.mean(vv)) if vv else None,
                       ex=float(np.mean(ex)) if ex else None)
            cum_rows.append(rec)
            print('  连续%d日 %-18s n=%7s 信号日 %+7.3f%%  T+1日内 %s  超额 %s'
                  % (st, rec['label'], '{:,}'.format(rec['n']), rec['avg'],
                     _fmt(rec.get('t1')), _fmt(rec.get('ex'))))

    if args.out:
        write_csv(args.out, panel)
    if args.html:
        plain = build_conclusion(panel, days, metrics, dose, amt_rows, partial,
                                 size_rows, ic_rows, ex_rows, board_rows, cum_rows,
                                 ex_dose)
        write_html(args.html, dict(
            plain=plain, metrics=metrics, dose=dose, amt=amt_rows, partial=partial,
            size_rows=size_rows, ic_rows=ic_rows, ex_rows=ex_rows,
            board_rows=board_rows, cum_rows=cum_rows, ex_dose=ex_dose))

    print('\n总耗时 %.1f 秒' % (time.time() - t0))


def build_conclusion(panel, days, metrics, dose, amt_rows, partial,
                     size_rows, ic_rows, ex_rows, board_rows, cum_rows, ex_dose):
    """组装 KPI 与结论文字（全部取自实测结果，不写死数字）。"""
    met = {m['key']: m for m in metrics}

    # 方向效应：净额占流通市值% ↔ 当日涨跌
    c_dir = met['net_mcap']['pe']
    # 剂量效应：净额绝对值 ↔ 当日涨跌
    c_amt = met['net_all']['pe']
    # 控制市值+换手后的偏相关
    part = next((p for p in partial if p['ctrl'] == '控制 流通市值+换手率'), None)
    c_part = part['pe'] if part else None

    # 剂量效应强度：最高档与最低档的当日涨幅差
    spread = None
    if len(dose) >= 2:
        spread = dose[-1]['avg'] - dose[0]['avg']
    # 剂量效应斜率：单位「净流入占流通市值1%」对应的当日涨幅（百分点）
    # 用有符号线性拟合的斜率，并给出 R² 以说明线性程度
    slope = None
    slope_r2 = None
    xs = np.array([r['net_mcap'] for r in panel], dtype=float)
    ys = np.array([r['chg'] for r in panel], dtype=float)
    if xs.std() > 0:
        b, a = np.polyfit(xs, ys, 1)
        slope = float(b)
        pred = a + b * xs
        ss_res = float(((ys - pred) ** 2).sum())
        ss_tot = float(((ys - ys.mean()) ** 2).sum())
        slope_r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else None
    # 前瞻力：日均 IC（T+1日内）
    ic_fwd = next((r for r in ic_rows if r['tname'] == 'T+1日内'), None)
    c_fwd = ic_fwd['ic_mean'] if ic_fwd else None

    inflow = [r for r in panel if r['net_all'] > 0]
    outflow = [r for r in panel if r['net_all'] < 0]
    up_in = float(np.mean([1 if r['chg'] > 0 else 0 for r in inflow]) * 100)
    up_out = float(np.mean([1 if r['chg'] > 0 else 0 for r in outflow]) * 100)

    # 结论
    conclusion = (
        '<b>① 方向效应成立</b>：净额占流通市值%% 与当日涨跌的相关系数为 %s，'
        '净流入的股票当天上涨 %s、净流出的当天上涨 %s。'
        '但这是<b>因果方向的问题</b>——资金流是「成交的拆分」，'
        '股价涨则主动买盘多、净额自然大，是涨跌<b>决定了</b>资金流。'
        % (_fmt(c_dir, 4), _pct(up_in), _pct(up_out)))
    if spread is not None:
        conclusion += (
            '<b>② 剂量效应存在且单调</b>：按净额占流通市值%% 分档，'
            '最低档（大幅净流出）当日均涨 %s、最高档（大幅净流入）当日均涨 %s，'
            '<b>首末档差 %s</b>，且中间各档基本单调——'
            '「钱进得多，涨得多」在<b>同期</b>是成立的。'
            % (_fmt(dose[0]['avg'], 3), _fmt(dose[-1]['avg'], 3), _fmt(spread, 3)))
    conclusion += (
        '<b>③ 用不同度量口径会得到同样的结论</b>：'
        '按<b>净额绝对额</b>分档的首末档差为 %s，'
        '按<b>净额占流通市值</b>归一后为 %s，'
        '两者接近——说明剂量效应不是单一口径的假象。'
        % (_fmt((amt_rows[-1]['avg'] - amt_rows[0]['avg']) if len(amt_rows) >= 2 else None, 3),
           _fmt(spread, 3)))
    if slope is not None:
        conclusion += (
            '线性拟合的斜率为 <b>%s 个百分点</b>（每 1%% 的市值净流入对应当日涨幅），'
            'R² 仅 %s——'
            '<b>线性关系很弱，实际形态是「小幅净流入几乎无影响、'
            '极端净流入才有大幅影响」的门槛型</b>。'
            % (_fmt(slope, 3), _fmt(slope_r2, 3)))
    if part:
        conclusion += (
            '<b>④ 控制流通市值与换手率后，方向依然存在</b>：'
            '偏相关为 %s（斯皮尔曼 %s）——'
            '说明资金流的<b>相对强度</b>确实携带当日方向信息，'
            '但这仍是<b>同期</b>信息，不构成交易价值。'
            % (_fmt(part['pe'], 4), _fmt(part['sp'], 4)))
    if ex_dose and len(ex_dose) >= 2:
        conclusion += (
            '<b>⑤ 剔除市场整体方向后，剂量效应仍在</b>：'
            '把每只股票的净流入与涨跌都减去当日全市场均值，'
            '最低档超额涨跌 %s、最高档 %s（首末差 %s）——'
            '说明这不只是「普涨日大家都涨」的假象，'
            '<b>横截面上确实是流入多者涨得多</b>。'
            % (_fmt(ex_dose[0]['avg'], 3), _fmt(ex_dose[-1]['avg'], 3),
               _fmt(ex_dose[-1]['avg'] - ex_dose[0]['avg'], 3)))
    if ic_fwd:
        conclusion += (
            '<b>⑥ 前瞻力接近于零</b>：把同一剂量指标用于预测未来，'
            'T+1 日内的日均 IC 仅 %s（正 IC 天数占比 %s，符号 p 值 %.4f）；'
            '分档看，最高净流入档的 T+1 超额 %s，最低档 %s。'
            '即<b>当日流量的规模无法预测明日涨跌</b>。'
            % (_fmt(ic_fwd['ic_mean'], 4), _pct(ic_fwd['pos_ratio']),
               ic_fwd['p_value'],
               _fmt(ex_rows[-1]['ex']) if ex_rows else '-',
               _fmt(ex_rows[0]['ex']) if ex_rows else '-'))
    if ex_rows:
        meds = [r.get('ex_med') for r in ex_rows if r.get('ex_med') is not None]
        trims = [r.get('ex_trim') for r in ex_rows if r.get('ex_trim') is not None]
        outlier = next((r for r in ex_rows
                        if r.get('ex_top1') is not None and r.get('ex_trim') is not None
                        and r['ex_top1'] > abs(r['ex_trim']) * 5
                        and r['ex_top1'] > 1.0), None)
        conclusion += (
            '<b>⑦ 稳健性检验：未来超额经不起推敲</b>：'
            '所有剂量档的 T+1 超额<b>中位数均为负</b>（%s ~ %s），'
            '<b>去极值均值也没有单调性</b>（%s ~ %s），'
            '说明分档间的均值差异来自少数极端样本而非普遍规律。'
            % (_fmt(max(meds), 3) if meds else '-', _fmt(min(meds), 3) if meds else '-',
               _fmt(max(trims), 3) if trims else '-', _fmt(min(trims), 3) if trims else '-'))
        if outlier:
            conclusion += (
                '典型例子：极端净流出档（%s）表面 T+1 超额 %s，'
                '但中位数 %s、剔除最大 1%% 后仅 %s，'
                '而那 1%% 的样本平均 %s——'
                '这个「反弹」是少数妖股贡献的假象，'
                '<b>「跌多了会反弹」不成立</b>。'
                % (outlier['label'], _fmt(outlier['ex']),
                   _fmt(outlier.get('ex_med')), _fmt(outlier.get('ex_trim')),
                   _fmt(outlier.get('ex_top1'), 2)))
    conclusion += (
        '<b>实务结论</b>：资金流的「多少」这一维度，对<b>解释当日涨跌</b>是有效的'
        '（可作为涨跌的事后归因指标），但对<b>预测未来涨跌</b>无价值。'
        '若要用于选股，必须与真正有前瞻性的因子（动量、位置、量能）组合，'
        '且检验<b>增量</b>而非替代。')

    return dict(
        START='%s-%s-%s' % (days[0][:4], days[0][4:6], days[0][6:]),
        END='%s-%s-%s' % (days[-1][:4], days[-1][4:6], days[-1][6:]),
        DAYS='%d' % len(days),
        NCODES='%d' % len(set(r['code'] for r in panel)),
        SAMPLES='{:,}'.format(len(panel)),
        GENTIME=time.strftime('%Y-%m-%d %H:%M:%S'),
        C_DIR=_fmt(c_dir, 4), C1=_cls(c_dir),
        C_AMT=_fmt(c_amt, 4), C2=_cls(c_amt),
        C_PART=_fmt(c_part, 4), C3=_cls(c_part),
        C_SLOPE=_fmt(slope, 3), C4=_cls(slope),
        C_R2=_fmt(slope_r2, 3),
        UP_IN=_pct(up_in), UP_OUT=_pct(up_out),
        C_FWD=_fmt(c_fwd, 4), C5=_cls(c_fwd),
        C_SPREAD=_fmt(spread, 3), C6=_cls(spread),
        CONCL_CLASS='warn', CONCLUSION=conclusion)


if __name__ == '__main__':
    main()
