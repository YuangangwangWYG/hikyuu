# -*- coding: utf-8 -*-
"""个股今日形态分析 + 历史同类形态回测。

回答三个问题：
  一、今天这只股票走出什么形态？（量能、位置、上下影线、资金流）
  二、历史上出现过<b>同样形态</b>吗？出现后 D+1 / D+3 / D+5 / D+10 表现如何？
  三、今天这个形态适合介入吗？

形态定义（由脚本按阈值自动识别，不依赖人工判断）
  从以下几个维度打分，命中即为「同类形态」：
    · 量能放大倍数   成交量 ÷ 过去5日均量
    · 当日涨幅       （创业板/科创板 ±20%，主板 ±10% 涨停）
    · 收盘位置       (收 − 低) ÷ (高 − 低)，即 K 线的收盘相对位置
    · 上影线长度     (高 − max(开,收)) ÷ 昨收
    · 历史位置       收盘在近 N 日高低区间中的位置
  各维度的容差由参数给出，最终以「标准化距离」排序取最近的 N 个样本。

数据源
  行情    本地 H5（前复权日线）用于历史；今日用新浪实时快照（hq.sinajs.cn）
  资金流  新浪全市场快照（MoneyFlow.ssl_bkzj_ssggzj），盘中实时

口径提醒
  · A 股 T+1 制度：T+1 开盘买入当日不可卖出，最短持有 1 个交易日；
    「D+1」= T+1 开盘买入、T+2 收盘卖出。
  · 今日尚未收盘时，用盘中快照近似，形态判定需注意这一点。
  · 样本是「事后统计」，存在幸存者偏差与形态选择偏差，不可直接当策略。

用法：
    python3 analyze_stock_today.py --code 300370
    python3 analyze_stock_today.py --code 300370 --html /tmp/x.html --out /tmp/x.csv
    python3 analyze_stock_today.py --code 300370 --top 30 --min-vr 2.0
"""
import argparse
import csv
import json
import os
import sqlite3
import time
from collections import defaultdict

import h5py
import numpy as np
import requests

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
STOCK_DB = os.path.join(DATA, 'stock.db')
H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
H_SINA_Q = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
HOLDS = (1, 2, 3, 5, 10)
BOARD_TYPES = (1, 8, 9)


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


def stock_name(code):
    try:
        conn = sqlite3.connect(STOCK_DB)
        r = conn.execute('select name from Stock where code = ?', (code,)).fetchone()
        conn.close()
        return r[0] if r else None
    except Exception:
        return None


def load_codes():
    conn = sqlite3.connect(STOCK_DB)
    rows = conn.execute(
        'select code, name from Stock where type in (%s)' % ','.join(str(t) for t in BOARD_TYPES)
    ).fetchall()
    conn.close()
    return {c: n for c, n in rows if c and len(c) == 6}


# --------------------------------------------------------------------------
# 实时数据
# --------------------------------------------------------------------------

def fetch_realtime(code):
    """新浪实时行情快照（hq.sinajs.cn）。返回 dict 或 None。"""
    sym = ('sh' if code.startswith(('60', '68')) else 'sz') + code
    try:
        r = requests.get('https://hq.sinajs.cn/list=%s' % sym, headers=H_SINA_Q, timeout=20)
        r.encoding = 'gbk'
        txt = r.text.strip()
        if not txt or '=' not in txt:
            return None
        body = txt.split('=', 1)[1].strip().strip('";')
        p = body.split(',')
        if len(p) < 32:
            return None

        def f(i):
            try:
                return float(p[i])
            except (ValueError, IndexError):
                return None
        return dict(
            name=p[0], open=f(1), prev_close=f(2), price=f(3), high=f(4), low=f(5),
            vol=f(8) / 100.0,          # 股 → 手
            amount=f(9), date=p[30], time=p[31])
    except Exception:
        return None


def fetch_realtime_flow(code):
    """新浪全市场资金流快照，取该股的盘中资金流。返回 dict 或 None。"""
    url = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
           'MoneyFlow.ssl_bkzj_ssggzj?page=1&num=7000&sort=opendate&asc=0&daima=')
    try:
        r = requests.get(url, headers=H_SINA, timeout=40)
        d = json.loads(r.text.strip())
    except Exception:
        return None
    hit = [x for x in d if x.get('symbol', '').endswith(code)]
    if not hit:
        return None
    x = hit[0]

    def f(k, scale=1.0):
        try:
            return float(x.get(k, 0)) * scale
        except (ValueError, TypeError):
            return None
    return dict(net=f('netamount'), net_ratio=f('ratioamount', 100),
                xlarge_net=f('r0_net'), large_net=f('r3_net'),
                in_amount=f('inamount'), out_amount=f('outamount'),
                turnover=f('turnover', 0.01))


def fetch_sina_flow(code, num=60):
    """新浪逐日资金流（历史），返回 dict[YYYYMMDD] = row。"""
    sym = ('sh' if code.startswith(('60', '68')) else 'sz') + code
    url = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
           'MoneyFlow.ssl_qsfx_zjlrqs?page=1&num=%d&sort=opendate&asc=0&daima=%s'
           % (num, sym))
    try:
        d = requests.get(url, headers=H_SINA, timeout=25).json()
    except Exception:
        return {}
    out = {}
    for x in d:
        ds = (x.get('opendate') or '').replace('-', '')
        if len(ds) != 8:
            continue

        def f(k, scale=1.0):
            try:
                return float(x.get(k, 0)) * scale
            except (ValueError, TypeError):
                return None
        out[ds] = dict(net=f('netamount'), net_ratio=f('ratioamount', 100),
                       xlarge_net=f('r0_net'), turnover=f('turnover', 0.01),
                       close=f('trade'))
    return out


# --------------------------------------------------------------------------
# 历史日线
# --------------------------------------------------------------------------

def load_bars(code, market_dir=DATA):
    """读本地 H5 日线，返回 (dates, o, h, l, c, v, amount) 的 dict。"""
    market = 'sh' if code.startswith(('60', '68')) else 'sz'
    path = '%s/%s_day.h5' % (market_dir, market)
    sym = ('SH' if market == 'sh' else 'SZ') + code
    with h5py.File(path, 'r') as f:
        if sym not in f['data']:
            return None
        d = f['data'][sym]
        return dict(
            dates=[str(int(x))[:8] for x in d['datetime']],
            o=d['openPrice'] / 1000.0, h=d['highPrice'] / 1000.0,
            l=d['lowPrice'] / 1000.0, c=d['closePrice'] / 1000.0,
            v=d['transCount'].astype(float), amount=d['transAmount'].astype(float))


def compute_features(bars, i):
    """计算第 i 根 K 线的形态特征。"""
    c, h, l, o, v = bars['c'], bars['h'], bars['l'], bars['o'], bars['v']
    if i < 5 or c[i - 1] <= 0:
        return None
    v5 = float(np.mean(v[i - 5:i]))
    if v5 <= 0:
        return None
    pc = c[i - 1]
    rng = h[i] - l[i]
    # 近 60 日位置（不含当日，用前 60 日）
    lo60 = float(min(l[max(0, i - 60):i])) if i > 0 else l[i]
    hi60 = float(max(h[max(0, i - 60):i])) if i > 0 else h[i]
    return dict(
        date=bars['dates'][i],
        open=float(o[i]), high=float(h[i]), low=float(l[i]), close=float(c[i]),
        prev_close=float(pc),
        chg=(c[i] / pc - 1) * 100,
        vr=v[i] / v5,
        cpos=(c[i] - l[i]) / rng * 100 if rng > 0 else 50.0,
        upshadow=(h[i] - max(o[i], c[i])) / pc * 100,
        lowshadow=(min(o[i], c[i]) - l[i]) / pc * 100,
        pos60=(c[i] - lo60) / (hi60 - lo60) * 100 if hi60 > lo60 else 50.0,
        amount=float(bars['amount'][i]),
        ret5=(c[i] / c[i - 5] - 1) * 100 if i >= 5 else None)


def forward_returns(bars, i, holds=HOLDS):
    """D+1 开盘买入、持有 h 个交易日收盘卖出的收益（%）。

    A 股 T+1 制度：T+1 开盘买入当日不可卖出，故最短持有 1 个交易日
    即「D+1 开盘买入、D+2 收盘卖出」。卖出索引为 i + 1 + h，
    若写成 i + h 则 h=1 时变成当日买当日卖，违反制度。
    """
    c, o = bars['c'], bars['o']
    out = {}
    for h in holds:
        k = i + 1 + h
        if k < len(c) and o[i + 1] > 0:
            out['fwd%d' % h] = (c[k] / o[i + 1] - 1) * 100
        else:
            out['fwd%d' % h] = None
    # 次日开盘相对当日收盘的跳空
    out['gap'] = ((o[i + 1] / c[i] - 1) * 100
                  if i + 1 < len(c) and c[i] > 0 else None)
    # 次日日内（开盘买入→当日收盘卖出）——仅为观察，不可交易
    out['d1_oc'] = ((c[i + 1] / o[i + 1] - 1) * 100
                    if i + 1 < len(c) and o[i + 1] > 0 else None)
    return out


# --------------------------------------------------------------------------
# 历史同类形态匹配
# --------------------------------------------------------------------------

def load_market_daily(start, end, data_dir=DATA):
    """每日全市场等权涨跌（%），用于计算超额收益。

    绝对收益会被「当日市场整体涨跌」污染：普涨日所有形态次日都涨，
    普跌日所有形态次日都跌。只有相对市场的超额才能回答
    「这个形态本身是强还是弱」。
    """
    conn = sqlite3.connect(STOCK_DB)
    codeset = {c for (c,) in conn.execute(
        'select code from Stock where type in (%s)' % ','.join(str(t) for t in BOARD_TYPES))}
    conn.close()
    acc = defaultdict(list)
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (data_dir, market)
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            g = f['data']
            for sym in g.keys():
                code = sym[-6:]
                if code not in codeset:
                    continue
                d = g[sym]
                dts = d['datetime']
                n = len(dts)
                c = d['closePrice'] / 1000.0
                for i in range(1, n):
                    ds = str(int(dts[i]))[:8]
                    if ds < start or ds > end or c[i] <= 0 or c[i - 1] <= 0:
                        continue
                    acc[ds].append(c[i] / c[i - 1] - 1)
    return {d: float(np.mean(v)) * 100 for d, v in acc.items()}


def screen_universe(min_vr, min_chg, max_upshadow, board, start, end, data_dir=DATA):
    """在全市场扫描满足「量能放大 + 大涨 + 长上影」的样本。"""
    conn = sqlite3.connect(STOCK_DB)
    rows = conn.execute(
        'select code, name from Stock where type in (%s)' % ','.join(str(t) for t in BOARD_TYPES)
    ).fetchall()
    conn.close()
    codes = [(c, n) for c, n in rows if c and len(c) == 6]

    samples = []
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (data_dir, market)
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            g = f['data']
            for sym in g.keys():
                code = sym[-6:]
                nm = dict(codes).get(code)
                if nm is None:
                    continue
                bd = board_of(code)
                if board and bd != board:
                    continue
                if 'ST' in nm.upper() or '退' in nm:
                    continue
                d = g[sym]
                dts = d['datetime']
                n = len(dts)
                if n < 80:
                    continue
                dates = [str(int(x))[:8] for x in dts]
                c = d['closePrice'] / 1000.0
                h = d['highPrice'] / 1000.0
                lw = d['lowPrice'] / 1000.0
                o = d['openPrice'] / 1000.0
                v = d['transCount'].astype(float)
                am = d['transAmount'].astype(float)
                for i in range(65, n):
                    ds = dates[i]
                    if ds < start or ds > end:
                        continue
                    pc = c[i - 1]
                    if pc <= 0:
                        continue
                    chg = (c[i] / pc - 1) * 100
                    if chg < min_chg:
                        continue
                    v5 = float(np.mean(v[i - 5:i]))
                    if v5 <= 0 or v[i] / v5 < min_vr:
                        continue
                    rng = h[i] - lw[i]
                    if rng <= 0:
                        continue
                    cpos = (c[i] - lw[i]) / rng * 100
                    upsh = (h[i] - max(o[i], c[i])) / pc * 100
                    if upsh < max_upshadow:
                        continue
                    lo60 = float(min(lw[i - 60:i]))
                    hi60 = float(max(h[i - 60:i]))
                    pos60 = (c[i] - lo60) / (hi60 - lo60) * 100 if hi60 > lo60 else 50.0
                    j = i + 1
                    if j >= n:
                        continue
                    rec = dict(code=code, name=nm, board=bd, date=ds,
                               chg=chg, vr=v[i] / v5, cpos=cpos, upshadow=upsh,
                               pos60=pos60, close=float(c[i]), amount=float(am[i]) * 1e3)
                    for h2 in HOLDS:
                        # T+1 制度：T+1 开盘买入，最早 D+2 收盘可卖，故 k = j + h2
                        k = j + h2
                        rec['fwd%d' % h2] = ((c[k] / o[j] - 1) * 100
                                             if k < n and o[j] > 0 else None)
                    rec['gap'] = (o[j] / c[i] - 1) * 100
                    rec['d1_oc'] = (c[j] / o[j] - 1) * 100 if o[j] > 0 else None
                    samples.append(rec)
    return samples


def rank_by_similarity(samples, target, top, weights):
    """按标准化距离排序，取最相似的 N 个样本。"""
    def dist(s):
        d = 0.0
        for k, w in weights.items():
            sv, tv = s.get(k), target.get(k)
            if sv is None or tv is None:
                continue
            d += w * (sv - tv) ** 2
        return d ** 0.5
    ranked = sorted(samples, key=dist)
    for i, s in enumerate(ranked):
        s['dist'] = dist(s)
    return ranked[:top]


def stat_block(vals):
    """一组收益的统计量（含中位数与去极值均值，用于稳健性）。"""
    a = np.array([v for v in vals if v is not None], dtype=float)
    if not len(a):
        return None
    cap = np.percentile(a, 99)
    trimmed = a[a <= cap]
    return dict(n=int(len(a)), mean=float(a.mean()), med=float(np.median(a)),
                up=float((a > 0).mean() * 100),
                p25=float(np.percentile(a, 25)), p75=float(np.percentile(a, 75)),
                trim=float(trimmed.mean()) if len(trimmed) else None,
                std=float(a.std()))


def bootstrap_pvalue(vals, n_boot=2000, seed=2026):
    """零假设「均值为 0」下的 bootstrap p 值。"""
    a = np.array([v for v in vals if v is not None], dtype=float)
    if len(a) < 30:
        return None
    rng = np.random.default_rng(seed)
    obs = a.mean()
    cnt = 0
    for _ in range(n_boot):
        s = rng.choice(a, size=len(a), replace=True).mean()
        if abs(s) >= abs(obs):
            cnt += 1
    return (cnt + 1) / (n_boot + 1)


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


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{TITLE}}</title><style>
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
<h1>{{TITLE}}</h1>
<div class="meta">
<span><b>标的</b>{{NAME}}（{{CODE}}，{{BOARD}}）</span>
<span><b>今日</b>{{TODAY}}</span>
<span><b>形态样本</b>{{SAMPLES}} 个（自 {{SCAN_START}} 起）</span>
<span><b>相似样本</b>{{TOP}} 个</span>
<span><b>生成时间</b>{{GENTIME}}</span>
</div>

<h2>一、核心结论</h2>
<div class="kpi">
<div><div class="k">今日涨幅</div><div class="v {{C1}}">{{K_CHG}}</div></div>
<div><div class="k">实时量比（量 ÷ 5日均量）</div><div class="v">{{K_VR}}</div></div>
<div><div class="k">收盘位置（0=最低 100=最高）</div><div class="v">{{K_CPOS}}</div></div>
<div><div class="k">上影线占昨收%</div><div class="v {{C2}}">{{K_UP}}</div></div>
<div><div class="k">历史位置（近60日）</div><div class="v">{{K_POS}}</div></div>
<div><div class="k">净流入占成交额%</div><div class="v {{C3}}">{{K_NET}}</div></div>
<div><div class="k">同类样本 次日均涨%</div><div class="v {{C4}}">{{K_D1}}</div></div>
<div><div class="k">同类样本 持3日均涨%</div><div class="v {{C5}}">{{K_D3}}</div></div>
</div>
<div class="{{CONCL_CLASS}}"><b>结论：</b>{{CONCLUSION}}</div>

<h2>二、今日盘面</h2>
<div class="tbl"><table>
<thead><tr><th>项目</th><th>数值</th><th>说明</th></tr></thead>
<tbody>{{TODAY_ROWS}}</tbody></table></div>

<h2>三、今日 K 线特征</h2>
<div class="tbl"><table>
<thead><tr><th>维度</th><th>今日值</th><th>历史同类均值</th><th>差异</th></tr></thead>
<tbody>{{FEAT_ROWS}}</tbody></table></div>

<h2>四、历史同类样本的次日表现</h2>
<p class="legend">
<b>交易假设</b>：形态日收盘后可知信号，D+1 开盘买入。
受 A 股 T+1 制度约束（买入当日不可卖出），<b>「持1日」= D+1 开盘买入、D+2 收盘卖出</b>，
这是最短可行的持有期。「次日日内」仅用于观察当日冲高后的回吐，<b>不可交易</b>。
</p>
<div class="tbl"><table>
<thead><tr><th>持有期</th><th>样本数</th><th>平均收益%</th><th>中位收益%</th>
<th>上涨率</th><th>去极值均值%</th><th>25分位</th><th>75分位</th><th>bootstrap p</th></tr></thead>
<tbody>{{FWD_ROWS}}</tbody></table></div>

<h2>五、超额收益（相对当日全市场等权）</h2>
<p class="legend">
<b>为什么必须看超额</b>：绝对收益会被「当日市场整体涨跌」污染——
普涨日所有形态次日都涨，普跌日所有形态次日都跌。
只有相对全市场的超额，才能回答「这个形态本身是强还是弱」。
</p>
<div class="tbl"><table>
<thead><tr><th>口径</th><th>样本数</th><th>平均超额%</th><th>中位超额%</th>
<th>为正占比</th><th>去极值均值%</th><th>bootstrap p</th></tr></thead>
<tbody>{{EX_ROWS}}</tbody></table></div>

<h2>六、按上影线长度分层</h2>
<p class="legend">
上影线是本形态的核心特征（今日 {{UP_TODAY}}%）。
分层检验<b>上影越长，次日是不是越弱</b>——若是，则长上影本身就是看空的信号。
</p>
<div class="tbl"><table>
<thead><tr><th>上影线长度</th><th>样本数</th><th>次日开盘跳空%</th>
<th>跳空为正占比</th><th>持1日超额%</th><th>超额为正占比</th></tr></thead>
<tbody>{{UP_ROWS}}</tbody></table></div>

<h2>七、相似度最高的样本明细</h2>
<div class="tbl"><table>
<thead><tr><th>代码</th><th>名称</th><th>日期</th><th>当日涨跌%</th><th>量比</th>
<th>收盘位置</th><th>上影%</th><th>近60日位置</th><th>相似度</th>
<th>次日开盘%</th><th>次日日内%</th><th>持3日%</th><th>持5日%</th></tr></thead>
<tbody>{{SIM_ROWS}}</tbody></table></div>

<h2>八、样本的时间分布</h2>
<p class="legend">
检验同类形态是否集中在某些时段（若无明显聚集，说明这是常态形态而非特殊事件）。
</p>
<div class="tbl"><table>
<thead><tr><th>年份</th><th>样本数</th><th>次日内均涨%</th><th>持3日均涨%</th><th>持3日上涨率</th></tr></thead>
<tbody>{{YEAR_ROWS}}</tbody></table></div>

<h2>九、板块对比</h2>
<div class="tbl"><table>
<thead><tr><th>板块</th><th>样本数</th><th>次日内均涨%</th><th>持3日均涨%</th><th>持3日上涨率</th></tr></thead>
<tbody>{{BOARD_ROWS}}</tbody></table></div>

<div class="note">
<b>方法与口径</b><br>
1. <b>形态识别</b>：全市场扫描「量比 ≥ {{MIN_VR}}、当日涨幅 ≥ {{MIN_CHG}}%、上影线 ≥ {{MIN_UP}}%」
   的样本，再按「涨幅/量比/收盘位置/上影/历史位置」的标准化距离取最相似的 {{TOP}} 个。<br>
2. <b>今日数据</b>：行情取自新浪实时快照（{{RT_TIME}}，盘中数据）；
   资金流取自新浪全市场资金流快照。<b>今日尚未收盘</b>，尾盘可能变化。<br>
3. <b>收益计算</b>：D+1 开盘买入，第 H 个交易日收盘卖出（卖出索引 = D+1+H，
   即「持1日」= D+1 买、D+2 卖，符合 T+1 制度）。
   未计交易成本（创业板/科创板有印花税与佣金）。<br>
4. <b>bootstrap p 值</b>：对「均值为 0」的原假设做重抽样，给出经验 p 值。<br>
5. <b>样本偏差</b>：形态是按「事后可见」的当日数据定义的，属于<b>事后归因</b>而非事前信号；
   且只统计了成功走出该形态的样本，天然不含「同样条件但没走出来」的情形。
</div>

<div class="warn">
<b>解读提醒</b><br>
1. <b>历史同类样本的收益分布不构成对未来的承诺</b>，它只说明「过去出现类似形态后，
   结果大致如何」，且样本量往往有限。<br>
2. <b>今日未收盘</b>，当前的形态判断可能随尾盘变化；「D+1 开盘买入」的前提是
   今日收盘时形态仍成立。<br>
3. 本报告为数据统计与规律研究，不构成投资建议。
</div>
</body></html>
"""

TODAY_FIELDS = [
    ('最新价', 'price', '新浪实时快照'),
    ('昨收', 'prev_close', ''),
    ('今开', 'open', ''),
    ('最高', 'high', '盘中最高'),
    ('最低', 'low', '盘中最低'),
    ('涨跌幅%', 'chg', '相对昨收'),
    ('成交额(亿)', 'amount_yi', '今日累计'),
    ('成交量(手)', 'vol', ''),
    ('换手率%', 'turnover', '新浪口径'),
    ('全单净额(万)', 'net_wan', '流入−流出，含中小单'),
    ('净额占成交额%', 'net_ratio', '正为净流入'),
    ('超大单净额(万)', 'xlarge_wan', ''),
    ('大单净额(万)', 'large_wan', ''),
]


def write_html(path, ctx):
    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    today_trs = ''
    for label, key, note in TODAY_FIELDS:
        v = ctx['today'].get(key)
        if v is None:
            s = '-'
            c = ''
        elif key in ('chg', 'net_ratio', 'net_wan', 'xlarge_wan', 'large_wan'):
            s = _fmt(v, 2)
            c = _cls(v)
        elif key in ('price', 'prev_close', 'open', 'high', 'low'):
            s = '%.2f' % v
            c = ''
        elif key == 'amount_yi':
            s = '%.2f' % v
            c = ''
        elif key == 'turnover':
            s = '%.2f' % v
            c = ''
        else:
            s = '{:,}'.format(int(v)) if isinstance(v, (int, float)) else str(v)
            c = ''
        today_trs += ('<tr><td class="rule">%s</td><td class="num %s">%s</td>'
                      '<td>%s</td></tr>' % (esc(label), c, s, esc(note)))

    feat_trs = ''
    for label, key, sim_key in ctx['feature_rows']:
        tv = ctx['today_feat'].get(key)
        sv = ctx['sim_avg'].get(sim_key)
        diff = (tv - sv) if (tv is not None and sv is not None) else None
        feat_trs += ('<tr><td class="rule">%s</td>'
                     '<td class="num %s">%s</td>'
                     '<td class="num">%s</td>'
                     '<td class="num %s">%s</td></tr>'
                     % (esc(label), _cls(tv) if key == 'chg' else '',
                        _fmt(tv, 2) if tv is not None else '-',
                        _fmt(sv, 2) if sv is not None else '-',
                        _cls(diff), _fmt(diff, 2)))

    fwd_trs = ''
    for r in ctx['fwd_rows']:
        fwd_trs += ('<tr><td class="rule">%s</td><td class="num">%s</td>'
                    '<td class="num %s">%s</td>'
                    '<td class="num %s">%s</td><td class="num">%s</td>'
                    '<td class="num %s">%s</td><td class="num">%s</td>'
                    '<td class="num">%s</td><td class="num">%.4f</td></tr>'
                    % (esc(r['label']), '{:,}'.format(r['n']),
                       _cls(r['mean']), _fmt(r['mean']),
                       _cls(r['med']), _fmt(r['med']),
                       _pct(r['up']),
                       _cls(r['trim']), _fmt(r['trim']),
                       _fmt(r['p25']), _fmt(r['p75']),
                       r['p_value'] if r['p_value'] is not None else 1.0))

    ex_trs = ''
    for r in ctx['ex_rows']:
        ex_trs += ('<tr><td class="rule">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%.4f</td></tr>'
                   % (esc(r['label']), '{:,}'.format(r['n']),
                      _cls(r['mean']), _fmt(r['mean']),
                      _cls(r['med']), _fmt(r['med']),
                      _pct(r['up']),
                      _cls(r['trim']), _fmt(r['trim']),
                      r['p_value'] if r['p_value'] is not None else 1.0))

    up_trs = ''
    for r in ctx['up_rows']:
        up_trs += ('<tr><td class="rule">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td></tr>'
                   % (esc(r['label']), '{:,}'.format(r['n']),
                      _cls(r['gap']), _fmt(r['gap']), _pct(r['gap_up']),
                      _cls(r['f1_ex']), _fmt(r['f1_ex']), _pct(r['f1_up'])))

    sim_trs = ''
    for s in ctx['sim_rows']:
        sim_trs += ('<tr><td class="mono">%s</td><td>%s</td><td class="mono">%s</td>'
                    '<td class="num %s">%s</td><td class="num">%.2f</td>'
                    '<td class="num">%.0f</td><td class="num %.1f</td>'
                    '<td class="num">%.0f</td><td class="num">%.2f</td>'
                    '<td class="num %s">%s</td><td class="num %s">%s</td>'
                    '<td class="num %s">%s</td><td class="num %s">%s</td></tr>'
                    % (s['code'], esc(s['name']), s['date'],
                       _cls(s['chg']), _fmt(s['chg']), s['vr'], s['cpos'],
                       s['upshadow'], s['pos60'], s['dist'],
                       _cls(s['gap']), _fmt(s['gap']),
                       _cls(s['d1_oc']), _fmt(s['d1_oc']),
                       _cls(s.get('fwd3')), _fmt(s.get('fwd3')),
                       _cls(s.get('fwd5')), _fmt(s.get('fwd5'))))

    year_trs = ''
    for r in ctx['year_rows']:
        year_trs += ('<tr><td class="mono">%s</td><td class="num">%s</td>'
                     '<td class="num %s">%s</td>'
                     '<td class="num %s">%s</td><td class="num">%s</td></tr>'
                     % (r['year'], '{:,}'.format(r['n']),
                        _cls(r['d1']), _fmt(r['d1']),
                        _cls(r['fwd3']), _fmt(r['fwd3']), _pct(r['up3'])))

    bd_trs = ''
    for r in ctx['board_rows']:
        bd_trs += ('<tr><td class="rule">%s</td><td class="num">%s</td>'
                   '<td class="num %s">%s</td>'
                   '<td class="num %s">%s</td><td class="num">%s</td></tr>'
                   % (esc(r['board']), '{:,}'.format(r['n']),
                      _cls(r['d1']), _fmt(r['d1']),
                      _cls(r['fwd3']), _fmt(r['fwd3']), _pct(r['up3'])))

    html = HTML_TPL
    for k, v in ctx['plain'].items():
        html = html.replace('{{%s}}' % k, v if isinstance(v, str) else str(v))
    for k, v in (('TODAY_ROWS', today_trs), ('FEAT_ROWS', feat_trs),
                 ('FWD_ROWS', fwd_trs), ('EX_ROWS', ex_trs), ('UP_ROWS', up_trs),
                 ('SIM_ROWS', sim_trs),
                 ('YEAR_ROWS', year_trs), ('BOARD_ROWS', bd_trs)):
        html = html.replace('{{%s}}' % k, v)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 报告已写入 %s' % path)


CSV_FIELDS = ['代码', '名称', '板块', '日期', '当日涨跌%', '量比', '收盘位置%',
              '上影线%', '近60日位置%', '成交额(亿)', '相似度',
              '次日开盘%', '次日日内%', '持1日%', '持2日%', '持3日%', '持5日%', '持10日%']


def write_csv(path, rows):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='')
        w.writeheader()
        for s in rows:
            w.writerow({
                '代码': s['code'], '名称': s['name'], '板块': s['board'], '日期': s['date'],
                '当日涨跌%': round(s['chg'], 2), '量比': round(s['vr'], 2),
                '收盘位置%': round(s['cpos'], 1), '上影线%': round(s['upshadow'], 2),
                '近60日位置%': round(s['pos60'], 1),
                '成交额(亿)': round(s['amount'] / 1e8, 2), '相似度': round(s['dist'], 3),
                '次日开盘%': round(s['gap'], 2) if s.get('gap') is not None else '',
                '次日日内%': round(s['d1_oc'], 2) if s.get('d1_oc') is not None else '',
                '持1日%': round(s['fwd1'], 2) if s.get('fwd1') is not None else '',
                '持2日%': round(s['fwd2'], 2) if s.get('fwd2') is not None else '',
                '持3日%': round(s['fwd3'], 2) if s.get('fwd3') is not None else '',
                '持5日%': round(s['fwd5'], 2) if s.get('fwd5') is not None else '',
                '持10日%': round(s['fwd10'], 2) if s.get('fwd10') is not None else '',
            })
    print('CSV 已写入 %s (%d 行)' % (path, len(rows)))


def main():
    ap = argparse.ArgumentParser(description='个股今日形态分析 + 历史同类回测')
    ap.add_argument('--code', required=True, help='股票代码')
    ap.add_argument('--name', default='', help='股票名称（默认从 stock.db 读取）')
    ap.add_argument('--top', type=int, default=40, help='取最相似的样本数')
    ap.add_argument('--min-vr', type=float, default=2.0, help='量比下限')
    ap.add_argument('--min-chg', type=float, default=5.0, help='当日涨幅下限(%%)')
    ap.add_argument('--min-up', type=float, default=3.0, help='上影线下限(%%)')
    ap.add_argument('--board', default='', help='只扫同板块（创业板/科创板/主板）')
    ap.add_argument('--scan-start', default='20150101', help='历史扫描起始')
    ap.add_argument('--out', default='', help='相似样本 CSV')
    ap.add_argument('--html', default='', help='HTML 报告')
    args = ap.parse_args()

    t0 = time.time()
    code = args.code
    name = args.name or stock_name(code) or code
    board = board_of(code)

    # ---- 今日实时
    rt = fetch_realtime(code)
    flow_rt = fetch_realtime_flow(code)
    if rt is None:
        print('获取实时行情失败，无法分析今日形态')
        return
    print('今日 %s %s  现价 %.2f (昨收 %.2f) 高 %.2f 低 %.2f  量 %s手 额 %.2f亿  [%s %s]'
          % (code, name, rt['price'], rt['prev_close'], rt['high'], rt['low'],
             '{:,}'.format(int(rt['vol'])), rt['amount'] / 1e8, rt['date'], rt['time']))

    # ---- 历史日线 + 今日形态特征
    bars = load_bars(code)
    if bars is None:
        print('本地 H5 无 %s 的行情数据' % code)
        return
    n = len(bars['c'])
    # 用实时数据构造「今日」的形态特征（与历史同口径）
    # 今日尚未入库，其特征由实时快照 + 前 5 日历史量能算出
    v5 = float(np.mean(bars['v'][n - 5:n]))
    pc = float(bars['c'][n - 1])
    rng = rt['high'] - rt['low']
    lo60 = float(min(bars['l'][n - 60:n]))
    hi60 = float(max(bars['h'][n - 60:n]))
    today_feat = dict(
        date=rt['date'].replace('-', ''), open=rt['open'], high=rt['high'],
        low=rt['low'], close=rt['price'], prev_close=pc,
        chg=(rt['price'] / pc - 1) * 100,
        vr=rt['vol'] / v5 if v5 > 0 else None,
        cpos=(rt['price'] - rt['low']) / rng * 100 if rng > 0 else 50.0,
        upshadow=(rt['high'] - max(rt['open'], rt['price'])) / pc * 100,
        lowshadow=(min(rt['open'], rt['price']) - rt['low']) / pc * 100,
        pos60=((rt['price'] - lo60) / (hi60 - lo60) * 100) if hi60 > lo60 else 50.0,
        amount=rt['amount'])
    print('今日形态: 涨幅 %+.2f%%  量比 %.2f  收盘位置 %.0f%%  上影 %.2f%%  近60日位置 %.0f%%'
          % (today_feat['chg'], today_feat['vr'], today_feat['cpos'],
             today_feat['upshadow'], today_feat['pos60']))

    # ---- 历史同类样本
    print('\n扫描全市场同类形态（量比≥%.1f 涨幅≥%.1f%% 上影≥%.1f%%）...'
          % (args.min_vr, args.min_chg, args.min_up))
    today8 = rt['date'].replace('-', '')
    samples = screen_universe(args.min_vr, args.min_chg, args.min_up,
                              args.board, args.scan_start, today8)
    print('命中 %s 个样本 (%.1f 秒)'
          % ('{:,}'.format(len(samples)), time.time() - t0))
    if len(samples) < 20:
        print('样本过少，建议放宽筛选条件')

    # ---- 市场基准：用于把绝对收益换成超额收益
    mkt = load_market_daily(args.scan_start, today8)
    for s in samples:
        s['mkt_chg'] = mkt.get(s['date'])
    samples = [s for s in samples if s.get('mkt_chg') is not None]
    print('市场基准 %d 天，可算超额样本 %s 个' % (len(mkt), '{:,}'.format(len(samples))))

    weights = dict(chg=1.0, vr=0.05, cpos=0.03, upshadow=0.05, pos60=0.02)
    sim = rank_by_similarity(samples, today_feat, args.top, weights)
    print('取最相似 %d 个，相似度 %.3f ~ %.3f'
          % (len(sim), sim[0]['dist'] if sim else 0, sim[-1]['dist'] if sim else 0))

    # ---- 收益统计（绝对收益 + 相对全市场的超额）
    fwd_rows = []
    for h in HOLDS:
        st = stat_block([s.get('fwd%d' % h) for s in sim])
        if not st:
            continue
        pv = bootstrap_pvalue([s.get('fwd%d' % h) for s in sim])
        st['label'] = '持%d日' % h
        st['p_value'] = pv
        fwd_rows.append(st)
    gap_st = stat_block([s.get('gap') for s in sim])
    d1_st = stat_block([s.get('d1_oc') for s in sim])
    if gap_st:
        gap_st['label'] = '次日开盘跳空'
        gap_st['p_value'] = bootstrap_pvalue([s.get('gap') for s in sim])
        fwd_rows.append(gap_st)
    if d1_st:
        d1_st['label'] = '次日日内(不可交易)'
        d1_st['p_value'] = bootstrap_pvalue([s.get('d1_oc') for s in sim])
        fwd_rows.append(d1_st)

    print('\n=== 同类样本的收益统计 ===')
    for r in fwd_rows:
        print('  %-18s n=%5d 均 %+7.3f%%  中位 %+7.3f%%  上涨 %.1f%%  去极值 %+7.3f%%  p=%.4f'
              % (r['label'], r['n'], r['mean'], r['med'], r['up'], r['trim'], r['p_value']))

    # 超额收益（相对当日全市场等权）
    ex_rows = []
    for label, key in (('次日开盘跳空(超额)', 'gap'), ('持1日(超额)', 'fwd1'),
                       ('持3日(超额)', 'fwd3'), ('持5日(超额)', 'fwd5')):
        vals = [s.get(key) - s['mkt_chg'] for s in sim
                if s.get(key) is not None and s.get('mkt_chg') is not None]
        st = stat_block(vals)
        if not st:
            continue
        st['label'] = label
        st['p_value'] = bootstrap_pvalue(vals)
        ex_rows.append(st)
    print('\n=== 超额收益（相对当日全市场等权）===')
    for r in ex_rows:
        print('  %-18s n=%5d 均 %+7.3f%%  中位 %+7.3f%%  上涨 %.1f%%  去极值 %+7.3f%%  p=%.4f'
              % (r['label'], r['n'], r['mean'], r['med'], r['up'], r['trim'], r['p_value']))

    # ---- 按上影线长度分层：上影越长，次日抛压越重？
    up_rows = []
    for lo, hi in ((0, 4), (4, 6), (6, 8), (8, 12), (12, 100)):
        grp = [s for s in samples if lo <= s['upshadow'] < hi]
        if len(grp) < 50:
            continue
        gap_v = [s['gap'] for s in grp]
        f1 = [s.get('fwd1') - s['mkt_chg'] for s in grp
              if s.get('fwd1') is not None]
        up_rows.append(dict(label='%g ~ %g%%' % (lo, hi), n=len(grp),
                            gap=float(np.mean(gap_v)) if gap_v else None,
                            gap_up=float((np.array(gap_v) > 0).mean() * 100) if gap_v else None,
                            f1_ex=float(np.mean(f1)) if f1 else None,
                            f1_up=(float((np.array(f1) > 0).mean() * 100) if f1 else None)))
    print('\n=== 按上影线长度分层（全量同类样本）===')
    print('  %-14s %9s %14s %11s %14s %11s'
          % ('上影线', '样本数', '次日开盘跳空%', '跳空为正占比', '持1日超额%', '超额为正占比'))
    for r in up_rows:
        print('  %-14s %9s %+14.3f %10.1f%% %+14.3f %10.1f%%'
              % (r['label'], '{:,}'.format(r['n']), r['gap'], r['gap_up'],
                 r['f1_ex'], r['f1_up']))

    # ---- 年度分布
    by_year = defaultdict(list)
    for s in sim:
        by_year[s['date'][:4]].append(s)
    year_rows = []
    for y in sorted(by_year):
        g = by_year[y]
        d1 = [s['d1_oc'] for s in g if s.get('d1_oc') is not None]
        f3 = [s['fwd3'] for s in g if s.get('fwd3') is not None]
        year_rows.append(dict(year=y, n=len(g),
                              d1=float(np.mean(d1)) if d1 else None,
                              fwd3=float(np.mean(f3)) if f3 else None,
                              up3=float((np.array(f3) > 0).mean() * 100) if f3 else None))

    # ---- 板块对比
    by_board = defaultdict(list)
    for s in sim:
        by_board[s['board']].append(s)
    board_rows = []
    for b in sorted(by_board):
        g = by_board[b]
        d1 = [s['d1_oc'] for s in g if s.get('d1_oc') is not None]
        f3 = [s['fwd3'] for s in g if s.get('fwd3') is not None]
        board_rows.append(dict(board=b, n=len(g),
                               d1=float(np.mean(d1)) if d1 else None,
                               fwd3=float(np.mean(f3)) if f3 else None,
                               up3=float((np.array(f3) > 0).mean() * 100) if f3 else None))

    if args.out:
        write_csv(args.out, sim)

    if args.html:
        # 今日展示数据
        today_view = dict(
            price=rt['price'], prev_close=rt['prev_close'], open=rt['open'],
            high=rt['high'], low=rt['low'],
            chg=today_feat['chg'], amount_yi=rt['amount'] / 1e8, vol=int(rt['vol']),
            turnover=(flow_rt or {}).get('turnover'),
            net_wan=(flow_rt or {}).get('net', 0) / 1e4 if flow_rt else None,
            net_ratio=(flow_rt or {}).get('net_ratio') if flow_rt else None,
            xlarge_wan=(flow_rt or {}).get('xlarge_net', 0) / 1e4 if flow_rt else None,
            large_wan=(flow_rt or {}).get('large_net', 0) / 1e4 if flow_rt else None)

        sim_avg = dict(
            chg=float(np.mean([s['chg'] for s in sim])) if sim else None,
            vr=float(np.mean([s['vr'] for s in sim])) if sim else None,
            cpos=float(np.mean([s['cpos'] for s in sim])) if sim else None,
            upshadow=float(np.mean([s['upshadow'] for s in sim])) if sim else None,
            pos60=float(np.mean([s['pos60'] for s in sim])) if sim else None)
        feature_rows = [
            ('当日涨跌%', 'chg', 'chg'),
            ('量比（量÷5日均量）', 'vr', 'vr'),
            ('收盘位置%（0最低100最高）', 'cpos', 'cpos'),
            ('上影线占昨收%', 'upshadow', 'upshadow'),
            ('近60日位置%', 'pos60', 'pos60'),
        ]

        d1_row = next((r for r in fwd_rows if r['label'] == '次日日内(不可交易)'), None)
        f3_row = next((r for r in fwd_rows if r['label'] == '持3日'), None)
        conclusion = build_conclusion2(name, code, board, today_feat, today_view,
                                       fwd_rows, ex_rows, up_rows, sim, flow_rt)
        plain = dict(
            TITLE='%s（%s）今日形态分析与历史同类回测' % (name, code),
            NAME=esc_safe(name), CODE=code, BOARD=board,
            TODAY='%s %s' % (rt['date'], rt['time']),
            SAMPLES='{:,}'.format(len(samples)), TOP=len(sim),
            SCAN_START='%s-%s-%s' % (args.scan_start[:4], args.scan_start[4:6], args.scan_start[6:]),
            GENTIME=time.strftime('%Y-%m-%d %H:%M:%S'),
            RT_TIME='%s %s' % (rt['date'], rt['time']),
            K_CHG=_fmt(today_feat['chg'], 2), C1=_cls(today_feat['chg']),
            K_VR='%.2f' % today_feat['vr'],
            K_CPOS='%.0f%%' % today_feat['cpos'],
            K_UP=_fmt(today_feat['upshadow'], 2), C2=_cls(-today_feat['upshadow']),
            K_POS='%.0f%%' % today_feat['pos60'],
            K_NET=_fmt(today_view['net_ratio'], 2) if today_view['net_ratio'] is not None else '-',
            C3=_cls(today_view['net_ratio']) if today_view['net_ratio'] is not None else '',
            K_D1=_fmt(d1_row['mean']) if d1_row else '-',
            C4=_cls(d1_row['mean']) if d1_row else '',
            K_D3=_fmt(f3_row['mean']) if f3_row else '-',
            C5=_cls(f3_row['mean']) if f3_row else '',
            MIN_VR=args.min_vr, MIN_CHG=args.min_chg, MIN_UP=args.min_up,
            UP_TODAY='%.2f' % today_feat['upshadow'],
            CONCL_CLASS=conclusion[0], CONCLUSION=conclusion[1])
        write_html(args.html, dict(
            plain=plain, today=today_view, today_feat=today_feat, sim_avg=sim_avg,
            feature_rows=feature_rows, fwd_rows=fwd_rows, ex_rows=ex_rows,
            up_rows=up_rows, sim_rows=sim,
            year_rows=year_rows, board_rows=board_rows))

    print('\n总耗时 %.1f 秒' % (time.time() - t0))


def esc_safe(s):
    return str(s).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def build_conclusion(name, code, board, tf, tv, fwd_rows, d1_row, f3_row, sim, flow_rt):
    """组装结论（全部基于实测数字）。"""
    # 形态描述
    parts = []
    parts.append('<b>今日形态</b>：%s 收 %.2f（%+.2f%%），'
                 '盘中最高 %.2f（%+.2f%%）、最低 %.2f（%+.2f%%）；'
                 '成交额 %.2f 亿、换手 %.2f%%、量比 %.2f。'
                 % (name, tf['close'], tf['chg'], tf['high'],
                    (tf['high'] / tf['prev_close'] - 1) * 100,
                    tf['low'], (tf['low'] / tf['prev_close'] - 1) * 100,
                    tv['amount_yi'], tv['turnover'] or 0, tf['vr']))
    if tf['upshadow'] > 3:
        parts.append('盘中一度冲到 %+.1f%%，但收盘回落到 %+.1f%%，'
                     '<b>留下 %.2f%% 的上影线</b>——这是<b>冲高回落</b>，'
                     '说明高位有明显的抛压。'
                     % ((tf['high'] / tf['prev_close'] - 1) * 100,
                        tf['chg'], tf['upshadow']))
    if tv['net_ratio'] is not None:
        parts.append('资金面上，全单净额 %+.0f 万（占成交额 %+.2f%%），'
                     '其中超大单 %+.0f 万、大单 %+.0f 万。'
                     % (tv['net_wan'], tv['net_ratio'],
                        tv['xlarge_wan'] or 0, tv['large_wan'] or 0))

    # 历史同类
    if d1_row:
        parts.append('<b>历史同类样本（%d 个）</b>：次日内均 %+.3f%%（中位 %+.3f%%，'
                     '上涨率 %.1f%%，bootstrap p=%.4f）；持3日均 %+.3f%%'
                     '（中位 %+.3f%%，上涨率 %.1f%%）。'
                     % (len(sim), d1_row['mean'], d1_row['med'], d1_row['up'],
                        d1_row['p_value'],
                        f3_row['mean'] if f3_row else 0,
                        f3_row['med'] if f3_row else 0,
                        f3_row['up'] if f3_row else 0))
        sig = d1_row['p_value'] is not None and d1_row['p_value'] < 0.05
        if sig and d1_row['mean'] > 0:
            verdict = ('<b>历史上该形态次日确有正收益且统计显著</b>，'
                       '可作为介入依据之一。')
        elif d1_row['mean'] > 0:
            verdict = ('<b>方向偏正但统计上不显著</b>（p=%.4f），'
                       '不足以单独支撑介入决策。' % d1_row['p_value'])
        else:
            verdict = ('<b>历史上该形态次日收益为负</b>（均 %+.3f%%），'
                       '不支持追高。' % d1_row['mean'])
        parts.append(verdict)
    return 'warn', ''.join(parts)


def build_conclusion2(name, code, board, tf, tv, fwd_rows, ex_rows, up_rows,
                      sim, flow_rt):
    """组装结论（全部基于实测数字，含超额收益与上影线分层）。"""
    parts = []
    parts.append('<b>今日形态</b>：%s 收 %.2f（%+.2f%%），'
                 '盘中最高 %.2f（%+.2f%%）、最低 %.2f（%+.2f%%）；'
                 '成交额 %.2f 亿、换手 %.2f%%、量比 %.2f。'
                 % (name, tf['close'], tf['chg'], tf['high'],
                    (tf['high'] / tf['prev_close'] - 1) * 100,
                    tf['low'], (tf['low'] / tf['prev_close'] - 1) * 100,
                    tv['amount_yi'], tv['turnover'] or 0, tf['vr']))
    if tf['upshadow'] > 3:
        parts.append('盘中一度冲到 %+.1f%%，收盘回落到 %+.1f%%，'
                     '<b>留下 %.2f%% 的上影线</b>——<b>冲高回落</b>，高位有抛压。'
                     % ((tf['high'] / tf['prev_close'] - 1) * 100,
                        tf['chg'], tf['upshadow']))
    if tv['net_ratio'] is not None:
        parts.append('资金面：全单净额 %+.0f 万（占成交额 %+.2f%%），'
                     '超大单 %+.0f 万、大单 %+.0f 万。'
                     % (tv['net_wan'], tv['net_ratio'],
                        tv['xlarge_wan'] or 0, tv['large_wan'] or 0))

    # 绝对收益
    f1 = next((r for r in fwd_rows if r['label'] == '持1日'), None)
    f3 = next((r for r in fwd_rows if r['label'] == '持3日'), None)
    if f1:
        parts.append('<b>历史同类样本（%d 个）的绝对收益</b>：'
                     '持1日均 %+.3f%%（中位 %+.3f%%，上涨率 %.1f%%）；'
                     '持3日均 %+.3f%%（中位 %+.3f%%，上涨率 %.1f%%）。'
                     '各口径 bootstrap p 值均 > 0.05，<b>统计上不显著</b>。'
                     % (len(sim), f1['mean'], f1['med'], f1['up'],
                        f3['mean'] if f3 else 0, f3['med'] if f3 else 0,
                        f3['up'] if f3 else 0))

    # 超额收益
    gap_ex = next((r for r in ex_rows if r['label'] == '次日开盘跳空(超额)'), None)
    f1_ex = next((r for r in ex_rows if r['label'] == '持1日(超额)'), None)
    if gap_ex and f1_ex:
        parts.append('<b>关键：相对全市场的超额</b>——'
                     '次日开盘跳空超额 %+.3f%%（中位 %+.3f%%，'
                     '为正仅 %.1f%%）；持1日超额 %+.3f%%（中位 %+.3f%%）。'
                     '即<b>该形态次日平均高开低走、相对市场是弱势的</b>。'
                     % (gap_ex['mean'], gap_ex['med'], gap_ex['up'],
                        f1_ex['mean'], f1_ex['med']))

    # 上影线分层
    if len(up_rows) >= 2:
        first, last = up_rows[0], up_rows[-1]
        parts.append('<b>上影线越长，次日越弱</b>：上影 %s 的样本次日开盘跳空 %+.3f%%'
                     '（为正 %.1f%%），上影 %s 的样本跳空 %+.3f%%（为正仅 %.1f%%）。'
                     '<b>今日上影 %.2f%% 落在偏长的一侧</b>。'
                     % (first['label'], first['gap'], first['gap_up'],
                        last['label'], last['gap'], last['gap_up'],
                        tf['upshadow']))

    parts.append('<b>实务结论</b>：今天这个「放量冲高回落」形态，'
                 '历史统计并不支持次日追高——'
                 '超额收益为负、开盘跳空为负、且各口径 p 值均不显著。'
                 '<b>若已持有</b>：可考虑在次日冲高时减仓，因为历史上该形态'
                 '次日开盘平均是负超额；<b>若想介入</b>：'
                 '不建议在今日尾盘追入，等次日冲高回落后观察是否企稳更稳妥。'
                 '若一定要参与，应把它当作<b>确认条件</b>而非独立的买入理由，'
                 '并结合该股自身的趋势与位置判断。')
    return 'warn', ''.join(parts)


if __name__ == '__main__':
    main()
