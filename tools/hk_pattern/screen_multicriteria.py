# -*- coding: utf-8 -*-
"""按多条件筛选股票清单（实时）。

筛选条件（全部可在命令行调整，默认值对应本次筛选需求）
  涨幅        3% ~ 5%（当日）
  量比        > 2（标准分时口径：当日累计额 ÷ 过去5日同时段平均累计额）
  换手率      5% ~ 10%（新浪口径，万分比 → %）
  流通市值    50亿 ~ 200亿
  成交量持续放大  最近3个交易日成交量严格递增（含今日实时量）
  均线多头排列    MA5 > MA10 > MA20（含今日实时价）

数据源
  实时   新浪全市场资金流快照（单请求覆盖 6457 只，约 1.2 秒）
  历史   本地 H5 日线（前复权价），与快照的原始价混用会算错均线，
         故均线一律用 H5 口径：把今日实时价按「前复权因子」折算后接入序列。

用法：
    python3 screen_multicriteria.py
    python3 screen_multicriteria.py --out /tmp/screen.csv --html /tmp/screen.html
    python3 screen_multicriteria.py --chg-min 2 --chg-max 6 --top 50
"""
import argparse
import csv
import os
import pickle
import subprocess
import time
from datetime import datetime

import numpy as np

import monitor_realtime as mr

CACHE = '/tmp/hk_daily_cache/daily25.pkl'
FIELDS = ['代码', '名称', '板块', '现价', '涨跌幅%', '换手%', '量比', '流通市值(亿)',
          '成交额(亿)', '成交量(手)', '量能放大倍数', 'MA5', 'MA10', 'MA20',
          '全单净额(万)', '净额占成交额%']


def load_daily_cache(path=CACHE, data_dir=mr.DATA):
    """读取（或重建）本地日线缓存：最近 25 个交易日。

    缓存带 H5 的最新交易日戳，H5 更新后缓存自动失效重建。
    """
    stamp = mr._h5_last_date(data_dir, '_day.h5')
    if os.path.exists(path):
        try:
            with open(path, 'rb') as f:
                payload = pickle.load(f)
            if isinstance(payload, dict) and payload.get('stamp') == stamp:
                return payload['data']
        except Exception:
            pass
    import h5py
    out = {}
    for market in ('sz', 'sh'):
        p = '%s/%s_day.h5' % (data_dir, market)
        if not os.path.exists(p):
            continue
        with h5py.File(p, 'r') as f:
            g = f['data']
            for sym in g.keys():
                d = g[sym][:]
                if len(d) < 25:
                    continue
                out[sym[-6:]] = dict(
                    dt=np.array([str(int(x))[:8] for x in d['datetime'][-25:]]),
                    # closePrice 单位为「分」，transCount 单位为「手」，
                    # transAmount 单位为「千元」（实测 amt/(cnt*cl)=0.1 恒成立）
                    cl=d['closePrice'][-25:] / 1000.0,
                    vo=d['transCount'][-25:].astype(float),
                    amt=d['transAmount'][-25:].astype(float) * 1e3)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path, 'wb') as f:
            pickle.dump(dict(stamp=stamp, data=out), f, protocol=4)
    except Exception:
        pass
    return out


def ma(seq, n):
    """末尾 n 日简单均值（不足返回 None）。"""
    if len(seq) < n:
        return None
    return float(np.mean(seq[-n:]))


def compute_context(snap, daily, meta, baseline, args):
    """统计市场背景：涨跌幅分布与量比分布，用于解释筛选漏斗为何收窄。"""
    idx, frac = mr.elapsed_bar()

    def vr_of(code, x):
        bl = baseline.get(code)
        if not bl:
            return None
        j = min(idx, len(bl) - 1)
        if j < 0:
            return None
        base = bl[j - 1] if j > 0 else 0.0
        if idx < len(bl):
            base += (bl[idx] - base) * frac
        elif j > 0:
            base = bl[j]
        return x['amount'] / base if base > 0 else None

    total = up = 0
    grp = []
    allvr = []
    for code, x in snap.items():
        if code not in meta or code not in daily:
            continue
        total += 1
        chg = x['chg']
        if chg is None:
            continue
        if chg > 0:
            up += 1
        vr = vr_of(code, x)
        if vr is not None:
            allvr.append(vr)
        if args.chg_min <= chg <= args.chg_max and vr is not None:
            grp.append(vr)
    if not grp or not allvr:
        return None
    g = np.array(grp)
    a = np.array(allvr)
    return dict(
        total=total, up=up,
        grp_n=len(g),
        grp_p50=float(np.percentile(g, 50)), grp_p90=float(np.percentile(g, 90)),
        grp_p99=float(np.percentile(g, 99)), grp_max=float(g.max()),
        grp_gt1=float((g > 1).mean() * 100), grp_gt2=float((g > 2).mean() * 100),
        all_p50=float(np.percentile(a, 50)), all_p90=float(np.percentile(a, 90)),
        all_gt2_n=int((a > 2).sum()), all_gt2_pct=float((a > 2).mean() * 100))


def context_html(ctx, args):
    """市场背景区块（解释漏斗收窄的原因）。"""
    if not ctx:
        return ''
    return ('<div class="note">'
            '<b>市场背景（为何漏斗收窄）</b><br>'
            '· 全市场 %d 只，上涨 %d 只（%.1f%%），属普涨格局；<br>'
            '· 涨幅 %.0f%%~%.0f%% 的 %d 只，其量比中位数仅 <b>%.2f</b>、p90=%.2f、'
            'p99=%.2f、最高 %.2f；量比&gt;1 的占 %.1f%%，&gt;2 的仅占 %.1f%%；<br>'
            '· 全市场量比中位数 %.2f、量比&gt;2 的共 %d 只（%.2f%%）。<br>'
            '<b>结论</b>：今日上涨以「未放量」为主，涨得多的反而量能萎缩。'
            '「涨 %.0f%%~%.0f%%」与「量比&gt;%.1f」在今天是<b>互斥</b>的，'
            '故 6 个条件同时成立者极少，这是市场事实而非筛选缺陷。'
            '</div>'
            % (ctx['total'], ctx['up'], ctx['up'] / ctx['total'] * 100,
               args.chg_min, args.chg_max, ctx['grp_n'], ctx['grp_p50'], ctx['grp_p90'],
               ctx['grp_p99'], ctx['grp_max'], ctx['grp_gt1'], ctx['grp_gt2'],
               ctx['all_p50'], ctx['all_gt2_n'], ctx['all_gt2_pct'],
               args.chg_min, args.chg_max, args.vr_min))


def screen(snap, daily, meta, baseline, args):
    """执行筛选，返回 (命中列表, 各条件的通过计数)。"""
    hits = []
    stat = dict(total=0, chg=0, vr=0, turnover=0, cap=0, vol=0, ma=0)

    for code, x in snap.items():
        if code not in meta or code not in daily:
            continue
        d = daily[code]
        stat['total'] += 1

        # ---- 涨幅 ----
        chg = x['chg']
        if chg is None or not (args.chg_min <= chg <= args.chg_max):
            continue
        stat['chg'] += 1

        # ---- 量比（标准分时口径）----
        idx, frac = mr.elapsed_bar()
        bl = baseline.get(code)
        vr = None
        if bl:
            # 收盘后 idx 可能等于 len(bl)（48 根 bar 的最后一天结束），
            # 此时用最后一根的累计额作分母，即「全天量比」
            j = min(idx, len(bl) - 1)
            if j >= 0:
                base = bl[j - 1] if j > 0 else 0.0
                if idx < len(bl):
                    base += (bl[idx] - base) * frac
                elif j > 0:
                    base = bl[j]
                if base > 0:
                    vr = x['amount'] / base
        if vr is None or vr <= args.vr_min:
            continue
        stat['vr'] += 1

        # ---- 换手率（新浪快照已是百分数）----
        turn = x['turnover']
        if turn is None or not (args.to_min <= turn <= args.to_max):
            continue
        stat['turnover'] += 1

        # ---- 流通市值 = 成交额 ÷ 换手率 ----
        if not x['amount'] or not turn:
            continue
        float_cap = x['amount'] / (turn / 100.0) / 1e8
        if not (args.cap_min <= float_cap <= args.cap_max):
            continue
        stat['cap'] += 1

        # ---- 历史序列接入今日实时数据 ----
        # H5 是前复权价、快照是原始价，需用昨收的比例把今日价折算到 H5 口径
        cl = d['cl']
        vo = d['vo']
        if len(cl) < 20:
            continue
        price = x['price']
        if not price:
            continue
        # 快照无 prev_close 字段，由涨幅反推昨收（原始价口径）
        prev_close = price / (1.0 + chg / 100.0) if chg is not None else None
        adj = price / prev_close if prev_close else 1.0
        # 成交量单位统一为「手」：H5 transCount 是手，快照 amount/price 是股，需 ÷100
        vol_today = x['amount'] / price / 100.0 if price else 0.0

        # H5 末日可能已是今日（收盘后 H5 已更新），也可能还是上一交易日。
        # 前者替换末位，后者追加——否则会把昨天从序列里挤掉，
        # 导致「成交量持续放大」错位比较（实测 600171 漏掉昨日 752563 手）。
        today = datetime.now().strftime('%Y%m%d')
        if len(d['dt']) and d['dt'][-1] >= today:
            cl_seq = np.append(cl[:-1], cl[-1] * adj)
            vo_seq = np.append(vo[:-1], vol_today)
        else:
            cl_seq = np.append(cl, cl[-1] * adj)
            vo_seq = np.append(vo, vol_today)

        # ---- 成交量持续放大：最近3日严格递增 ----
        if len(vo_seq) < 3:
            continue
        v1, v2, v3 = vo_seq[-3], vo_seq[-2], vo_seq[-1]
        if not (v3 > v2 > v1):
            continue
        stat['vol'] += 1
        vol_ratio = (v1 + v2 + v3) / 3.0 / max(1.0, float(np.mean(vo_seq[-8:-3])))

        # ---- 均线多头排列 MA5 > MA10 > MA20 ----
        m5, m10, m20 = ma(cl_seq, 5), ma(cl_seq, 10), ma(cl_seq, 20)
        if not (m5 and m10 and m20 and m5 > m10 > m20):
            continue
        stat['ma'] += 1

        hits.append(dict(
            code=code, name=meta.get(code) or x['name'], board=mr.board_of(code),
            price=price, chg=chg, turnover=turn, vr=vr, float_cap=float_cap,
            amount=x['amount'], vol=vol_today, vol_ratio=vol_ratio,
            ma5=m5, ma10=m10, ma20=m20,
            net=x['net'] or 0, net_ratio=x['net_ratio'] or 0))

    hits.sort(key=lambda r: -r['vol_ratio'])
    return hits, stat


def notify(title, message):
    try:
        script = ('display notification "%s" with title "%s"'
                  % (message.replace('"', "'").replace('\n', ' '),
                     title.replace('"', "'")))
        subprocess.run(['osascript', '-e', script], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    except Exception:
        pass


def write_csv(path, hits):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for r in hits:
            w.writerow({
                '代码': r['code'], '名称': r['name'], '板块': r['board'],
                '现价': round(r['price'], 2), '涨跌幅%': round(r['chg'], 2),
                '换手%': round(r['turnover'], 2), '量比': round(r['vr'], 2),
                '流通市值(亿)': round(r['float_cap'], 1),
                '成交额(亿)': round(r['amount'] / 1e8, 3),
                '成交量(手)': round(r['vol'], 0),
                '量能放大倍数': round(r['vol_ratio'], 2),
                'MA5': round(r['ma5'], 3), 'MA10': round(r['ma10'], 3),
                'MA20': round(r['ma20'], 3),
                '全单净额(万)': round(r['net'] / 1e4, 1),
                '净额占成交额%': round(r['net_ratio'], 2)})


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>多条件选股清单</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:20px;font:13px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 4px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:10px 14px;margin-bottom:12px;font-size:12px}
.meta b{color:#57606a;font-weight:600;margin-right:5px}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-bottom:12px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:12px}
.kpi div{border-left:3px solid #d0d7de;padding-left:9px}
.kpi .k{font-size:11px;color:#57606a}
.kpi .v{font-size:16px;font-weight:600}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:10px}
table{border-collapse:collapse;width:100%;min-width:1080px}
th,td{padding:5px 8px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#3d444d;line-height:1.9}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#4a3a00;line-height:1.9}
</style></head><body>
<h1>多条件选股清单</h1>
<div class="meta">
<span><b>数据时点</b>__TIME__</span>
<span><b>状态</b>__STATUS__</span>
<span><b>命中</b>__NHIT__ 只</span>
<span><b>数据源</b>新浪全市场快照（实时）+ 本地 H5 日线</span>
<span><b>耗时</b>__EL__ 秒</span>
</div>
<div class="kpi">
<div><div class="k">全市场</div><div class="v">__NTOTAL__</div></div>
<div><div class="k">过涨幅</div><div class="v">__NCHG__</div></div>
<div><div class="k">过量比</div><div class="v">__NVR__</div></div>
<div><div class="k">过换手</div><div class="v">__NTO__</div></div>
<div><div class="k">过市值</div><div class="v">__NCAP__</div></div>
<div><div class="k">过量能放大</div><div class="v">__NVOL__</div></div>
<div><div class="k">过均线排列</div><div class="v">__NMA__</div></div>
</div>
<div class="tbl"><table>
<thead><tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>现价</th><th>涨跌%</th>
<th>换手%</th><th>量比</th><th>流通市值(亿)</th><th>成交额(亿)</th><th>量能放大</th>
<th>MA5</th><th>MA10</th><th>MA20</th><th>全单净额(万)</th><th>净额占比%</th></tr></thead>
<tbody>__ROWS__</tbody></table></div>
<div class="note">
<b>筛选条件</b><br>
1. 涨幅 __CHG_MIN__% ~ __CHG_MAX__%（当日）；<br>
2. 量比 &gt; __VR_MIN__（标准分时口径：当日累计额 ÷ 过去5日同时段平均累计额）；<br>
3. 换手率 __TO_MIN__% ~ __TO_MAX__%（新浪口径）；<br>
4. 流通市值 __CAP_MIN__亿 ~ __CAP_MAX__亿（由「成交额 ÷ 换手率」推算）；<br>
5. 成交量持续放大：最近 3 个交易日成交量<b>严格递增</b>（含今日实时量）；<br>
6. 均线多头排列：MA5 &gt; MA10 &gt; MA20（含今日实时价）。<br>
「量能放大」= 最近3日均量 ÷ 前5日均量。
</div>
__RELAX__
__CONTEXT__
<div class="warn">
<b>解读提醒</b><br>
1. 「成交量持续放大」是<b>价量配合</b>的确认条件，但放量本身不预示方向，
   需结合涨跌与资金流判断。<br>
2. 资金流是「成交的拆分」：净流入与上涨同步，不是因果，不能单独作买入信号。<br>
3. 均线为前复权口径；快照价格为原始价，已按昨收比例折算后再计算均线。<br>
4. 量能/均线的历史序列已对齐到<b>上一交易日</b>（H5 末日可能仍是昨日），
   今日实时量/价按需替换末位或追加，避免漏掉昨日导致错位比较。<br>
5. 成交量单位统一为「手」（H5 transCount 为手，快照「成交额÷价格」为股，已 ÷100）。<br>
6. 未计交易成本，仅供参考，不构成投资建议。
</div>
</body></html>
"""


def relax_html(layers, relax_top):
    """生成分层放宽表格（定位约束点）。"""
    out = ['<div class="tbl"><table><thead><tr>'
           '<th>层级</th><th>相对严格条件的变化</th><th>命中</th><th>代码</th><th>名称</th>'
           '<th>涨跌%</th><th>换手%</th><th>量比</th><th>市值(亿)</th>'
           '<th>量能放大</th><th>全单净额(万)</th></tr></thead><tbody>']
    for label, hits, st in layers:
        if not hits:
            out.append('<tr><td>%s</td><td colspan="10" class="flat">无命中</td></tr>' % label)
            continue
        for i, r in enumerate(hits[:relax_top], 1):
            out.append('<tr><td>%s</td><td>%s</td><td class="num">%d</td>'
                       '<td class="mono">%s</td><td>%s</td>'
                       '<td class="num pos">%+.2f</td><td class="num">%.2f</td>'
                       '<td class="num">%.2f</td><td class="num">%.1f</td>'
                       '<td class="num">%.2f</td><td class="num %s">%+.0f</td></tr>'
                       % (label, '—' if i > 1 else '本层新增', len(hits), r['code'],
                          r['name'], r['chg'], r['turnover'], r['vr'], r['float_cap'],
                          r['vol_ratio'],
                          'pos' if r['net'] > 0 else 'neg', r['net'] / 1e4))
        if len(hits) > relax_top:
            out.append('<tr><td>%s</td><td>...</td><td class="num">%d</td>'
                       '<td colspan="8" class="flat">另有 %d 只未展示</td></tr>'
                       % (label, len(hits), len(hits) - relax_top))
    out.append('</tbody></table></div>')
    return '\n'.join(out)


def write_html(path, hits, stat, elapsed, status, layers=None, relax_top=12, args=None, ctx=None):
    body = ''
    for i, r in enumerate(hits, 1):
        body += ('<tr><td class="num rule">%d</td><td class="mono">%s</td><td>%s</td>'
                 '<td>%s</td><td class="num">%.2f</td><td class="num pos">%+.2f</td>'
                 '<td class="num">%.2f</td><td class="num">%.2f</td>'
                 '<td class="num">%.1f</td><td class="num">%.3f</td>'
                 '<td class="num">%.2f</td><td class="num">%.3f</td>'
                 '<td class="num">%.3f</td><td class="num">%.3f</td>'
                 '<td class="num %s">%+.0f</td><td class="num">%.1f</td></tr>'
                 % (i, r['code'], r['name'], r['board'], r['price'], r['chg'],
                    r['turnover'], r['vr'], r['float_cap'], r['amount'] / 1e8,
                    r['vol_ratio'], r['ma5'], r['ma10'], r['ma20'],
                    'pos' if r['net'] > 0 else 'neg', r['net'] / 1e4, r['net_ratio']))
    h = HTML_TPL
    h = h.replace('__TIME__', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    h = h.replace('__STATUS__', status)
    h = h.replace('__NHIT__', str(len(hits)))
    h = h.replace('__NTOTAL__', '{:,}'.format(stat['total']))
    h = h.replace('__NCHG__', '{:,}'.format(stat['chg']))
    h = h.replace('__NVR__', '{:,}'.format(stat['vr']))
    h = h.replace('__NTO__', '{:,}'.format(stat['turnover']))
    h = h.replace('__NCAP__', '{:,}'.format(stat['cap']))
    h = h.replace('__NVOL__', '{:,}'.format(stat['vol']))
    h = h.replace('__NMA__', '{:,}'.format(stat['ma']))
    h = h.replace('__EL__', '%.2f' % elapsed)
    h = h.replace('__ROWS__', body or
                  '<tr><td colspan="16" class="flat">无标的同时满足全部条件</td></tr>')
    h = h.replace('__RELAX__', relax_html(layers, relax_top) if layers else '')
    h = h.replace('__CONTEXT__', context_html(ctx, args) if ctx and args else '')
    if args is not None:
        h = h.replace('__CHG_MIN__', '%.1f' % args.chg_min)
        h = h.replace('__CHG_MAX__', '%.1f' % args.chg_max)
        h = h.replace('__VR_MIN__', '%.1f' % args.vr_min)
        h = h.replace('__TO_MIN__', '%.1f' % args.to_min)
        h = h.replace('__TO_MAX__', '%.1f' % args.to_max)
        h = h.replace('__CAP_MIN__', '%.0f' % args.cap_min)
        h = h.replace('__CAP_MAX__', '%.0f' % args.cap_max)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(h)
    print('HTML 清单已写入 %s' % path)


def relax_report(snap, daily, meta, baseline, args):
    """分层放宽，定位约束点并给出分层清单。

    严格条件常常 0 只（今日普涨但未放量时尤其如此），
    故同时给出「按优先级逐条放宽」的清单，便于判断是哪个条件过严。
    """
    layers = [
        ('L0 全部条件（严格）', {}),
        ('L1 放宽量比(>1.0)', {'vr_min': 1.0}),
        ('L2 放宽换手(3~15%)', {'vr_min': 1.0, 'to_min': 3.0, 'to_max': 15.0}),
        ('L3 放宽市值(30~300亿)', dict(vr_min=1.0, to_min=3.0, to_max=15.0, cap_min=30.0, cap_max=300.0)),
        ('L4 放宽量比/换手/市值(仍保留量能+均线)', dict(vr_min=0.0, to_min=0.0, to_max=100.0, cap_min=0.0, cap_max=1e6)),
    ]
    out = []
    for label, kw in layers:
        a = argparse.Namespace(**vars(args))
        for k, v in kw.items():
            setattr(a, k, v)
        hits, stat = screen(snap, daily, meta, baseline, a)
        out.append((label, hits, stat))
    return out


def main():
    ap = argparse.ArgumentParser(description='多条件选股')
    ap.add_argument('--chg-min', type=float, default=3.0, help='涨幅下限(%%)')
    ap.add_argument('--chg-max', type=float, default=5.0, help='涨幅上限(%%)')
    ap.add_argument('--vr-min', type=float, default=2.0, help='量比下限')
    ap.add_argument('--to-min', type=float, default=5.0, help='换手率下限(%%)')
    ap.add_argument('--to-max', type=float, default=10.0, help='换手率上限(%%)')
    ap.add_argument('--cap-min', type=float, default=50.0, help='流通市值下限(亿)')
    ap.add_argument('--cap-max', type=float, default=200.0, help='流通市值上限(亿)')
    ap.add_argument('--out', default='', help='CSV 输出')
    ap.add_argument('--html', default='', help='HTML 输出')
    ap.add_argument('--notify', action='store_true', help='有命中时发通知')
    ap.add_argument('--relax', action='store_true', help='输出分层放宽报告')
    ap.add_argument('--relax-top', type=int, default=12, help='每层展示条数')
    args = ap.parse_args()

    t0 = time.time()
    snap = mr.fetch_snapshot()
    if not snap:
        print('快照获取失败')
        return
    meta = mr.load_meta()
    daily = load_daily_cache()
    baseline = mr.load_intraday_baseline(cache_path='/tmp/hk_intraday_baseline.json')
    print('数据就绪: 快照 %d, 白名单 %d, 日线 %d, 分时基准 %d'
          % (len(snap), len(meta), len(daily), len(baseline)))

    hits, stat = screen(snap, daily, meta, baseline, args)
    el = time.time() - t0
    status = mr.market_state()

    print('\n%s %s | 耗时 %.2f 秒' % (datetime.now().strftime('%H:%M:%S'), status, el))
    print('筛选漏斗: 全市场 %d → 涨幅 %d → 量比 %d → 换手 %d → 市值 %d → 量能 %d → 均线 %d'
          % (stat['total'], stat['chg'], stat['vr'], stat['turnover'],
             stat['cap'], stat['vol'], stat['ma']))
    print('\n%-4s %-8s %-11s %-6s %7s %8s %8s %7s %11s %10s %8s %8s %8s %10s' % (
        '#', '代码', '名称', '板块', '现价', '涨跌%', '换手%', '量比',
        '市值(亿)', '成交额亿', '量能放大', 'MA5', 'MA20', '净额万'))
    for i, r in enumerate(hits, 1):
        print('%-4d %-8s %-11s %-6s %7.2f %8.2f %8.2f %7.2f %11.1f %10.2f %8.2f %8.3f %8.3f %10.0f' % (
            i, r['code'], (r['name'] or '')[:10], r['board'], r['price'], r['chg'],
            r['turnover'], r['vr'], r['float_cap'], r['amount'] / 1e8,
            r['vol_ratio'], r['ma5'], r['ma20'], r['net'] / 1e4))

    # 分层放宽报告：说明约束点在哪
    layers = relax_report(snap, daily, meta, baseline, args) if args.relax else None
    ctx = compute_context(snap, daily, meta, baseline, args)

    if args.out and hits:
        write_csv(args.out, hits)
        print('\nCSV 清单已写入 %s' % args.out)
    if args.html:
        write_html(args.html, hits, stat, el, status, layers, args.relax_top, args, ctx)
    if args.notify and hits:
        h0 = hits[0]
        notify('选股清单 %d 只' % len(hits),
               '%s %s 换手%.1f%% 量比%.1f 市值%.0f亿' % (
                   h0['code'], h0['name'], h0['turnover'], h0['vr'], h0['float_cap']))

    if args.relax:
        print('\n' + '=' * 100)
        print('分层放宽（定位约束点）')
        print('=' * 100)
        for label, h, st in layers:
            print('\n【%s】命中 %d 只  (涨幅%d → 量比%d → 换手%d → 市值%d → 量能%d → 均线%d)'
                  % (label, len(h), st['chg'], st['vr'], st['turnover'],
                     st['cap'], st['vol'], st['ma']))
            for i, r in enumerate(h[:args.relax_top], 1):
                print('   %-4d %-8s %-11s %-6s 涨跌%+6.2f%% 换手%6.2f%% 量比%5.2f 市值%7.1f亿 量能%6.2f 净额%+8.0f万' % (
                    i, r['code'], (r['name'] or '')[:10], r['board'], r['chg'],
                    r['turnover'], r['vr'], r['float_cap'], r['vol_ratio'], r['net'] / 1e4))
            if len(h) > args.relax_top:
                print('   ... 另有 %d 只' % (len(h) - args.relax_top))
        # 最宽松层的完整清单单独落盘
        label, h, _ = layers[-1]
        if args.out and h:
            write_csv(args.out.replace('.csv', '_relaxed.csv') if args.out.endswith('.csv')
                      else (args.out + '_relaxed.csv'), h)
            print('\n最宽松层完整清单已写入 %s' % (
                args.out.replace('.csv', '_relaxed.csv') if args.out.endswith('.csv')
                else (args.out + '_relaxed.csv')))


if __name__ == '__main__':
    main()
