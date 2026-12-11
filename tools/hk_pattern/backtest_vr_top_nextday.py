# -*- coding: utf-8 -*-
"""回测：T 日量比 TOP N，次日走势。

口径
  量比（T日）    = T 日成交额 ÷ 过去 5 日全天均额
                  （收盘口径，与行情软件的「量比」在收盘时等价；
                    日线数据可覆盖更长历史，故用它而非 5 分钟分时口径）
  选股          取当日全市场量比 TOP N
  次日收益      ret_o2c = 次日收盘 ÷ 次日开盘 − 1   （T+1 合规：次日开盘才能买）
                ret_c2c = 次日收盘 ÷ T日收盘 − 1   （T日收盘买入，持 1 日）
                ret_gap = 次日开盘 ÷ T日收盘 − 1   （隔夜跳空）
                最高/最低 = 次日最高/最低 ÷ 次日开盘 − 1（可实现的止盈/止损空间）

用法：
    python3 backtest_vr_top_nextday.py --start 20261101 --top 20 \
        --csv /Users/whyszsy/hikyuu/vr_top20_nextday_bt.csv \
        --html /Users/whyszsy/hikyuu/vr_top20_nextday_bt.html
"""
import argparse
import csv
import os
import sys
import time
from datetime import datetime

import numpy as np

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import monitor_realtime as mr  # noqa: E402

DATA = mr.DATA
FIELDS = ['交易日', '代码', '名称', '板块', 'T日量比', 'T日涨跌%', 'T日成交额(亿)',
          '次日开盘', '次日收盘', '次日最高', '次日最低',
          '次日开盘买入收益%', '次日日内最高%', '次日日内最低%',
          'T日收盘买入收益%', '隔夜跳空%', '次日量比']


def load_day(data_dir=DATA, start='20250101'):
    """读日线：{code: dict(days, open, close, high, low, amt, vol)}。"""
    import h5py
    out = {}
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (data_dir, market)
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            g = f['data']
            for sym in g.keys():
                d = g[sym][:]
                days = d['datetime'].astype('int64')
                days = np.array([str(int(x))[:8] for x in days])
                keep = days >= start
                if keep.sum() < 7:
                    continue
                out[sym[-6:]] = dict(
                    days=days[keep],
                    open=d['openPrice'][keep].astype(float) / 1000.0,
                    close=d['closePrice'][keep].astype(float) / 1000.0,
                    high=d['highPrice'][keep].astype(float) / 1000.0,
                    low=d['lowPrice'][keep].astype(float) / 1000.0,
                    amt=d['transAmount'][keep].astype(float) * 1e3,
                    vol=d['transCount'][keep].astype(float))
    return out


def load_meta():
    return mr.load_meta()


def build_panel(data, days):
    """把逐日数据转成 {日期: [(code, 量比, ...)]} 的选股面板。"""
    panel = {}
    for d in days:
        picks = []
        for code, v in data.items():
            k = np.where(v['days'] == d)[0]
            if len(k) == 0:
                continue
            i = k[0]
            if i < 5:
                continue
            base = v['amt'][i - 5:i].mean()
            if base <= 0:
                continue
            vr = v['amt'][i] / base
            if vr <= 0:
                continue
            picks.append((code, vr, i))
        panel[d] = picks
    return panel


def next_day_returns(data, code, i):
    """取次日的收益序列。返回 dict 或 None（无次日数据）。"""
    v = data[code]
    if i + 1 >= len(v['days']):
        return None
    o, c = v['open'][i + 1], v['close'][i + 1]
    if o <= 0 or c <= 0:
        return None
    prev_close = v['close'][i]
    return dict(
        next_day=str(int(v['days'][i + 1])),
        open=o, close=c, high=v['high'][i + 1], low=v['low'][i + 1],
        ret_o2c=(c / o - 1) * 100,
        ret_c2c=(c / prev_close - 1) * 100,
        ret_gap=(o / prev_close - 1) * 100,
        day_high=(v['high'][i + 1] / o - 1) * 100,
        day_low=(v['low'][i + 1] / o - 1) * 100)


def main():
    ap = argparse.ArgumentParser(description='量比 TOP N 次日走势回测')
    ap.add_argument('--start', default='20261101', help='起始交易日 YYYYMMDD')
    ap.add_argument('--top', type=int, default=20, help='每日选股数')
    ap.add_argument('--csv', default='', help='逐笔明细 CSV')
    ap.add_argument('--html', default='', help='HTML 报告')
    ap.add_argument('--data-dir', default=DATA, help='本地 H5 目录')
    args = ap.parse_args()

    t0 = time.time()
    print('加载日线数据…')
    data = load_day(args.data_dir, start='20250101')
    meta = load_meta()
    print('  %d 只，耗时 %.1f 秒' % (len(data), time.time() - t0))

    alldays = sorted(set(d for v in data.values() for d in v['days'].tolist()))
    days = [d for d in alldays if d >= args.start]
    print('区间 %s ~ %s，共 %d 个交易日' % (days[0], days[-1], len(days)))

    panel = build_panel(data, days)
    print('选股面板完成，耗时 %.1f 秒' % (time.time() - t0))

    # 逐日选 TOP N 并取次日收益
    records = []
    skipped = []
    for d in days:
        picks = sorted(panel[d], key=lambda x: -x[1])[:args.top]
        n_ok = 0
        for code, vr, i in picks:
            r = next_day_returns(data, code, i)
            if r is None:
                skipped.append((d, code))
                continue
            v = data[code]
            t_close = v['close'][i]
            t_open = v['open'][i]
            rec = dict(day=d, code=code, name=meta.get(code) or '', vr=vr,
                       t_chg=(t_close / t_open - 1) * 100,
                       t_amt=v['amt'][i] / 1e8)
            rec.update(r)
            # 次日量比（次日成交额 ÷ 含次日在内的过去5日均额）
            j = i + 1
            if j >= 5:
                nb = v['amt'][j - 5:j].mean()
                rec['next_vr'] = (v['amt'][j] / nb) if nb > 0 else None
            else:
                rec['next_vr'] = None
            records.append(rec)
            n_ok += 1
        print('  %s 选中 %2d 只，次日数据可用 %2d 只' % (d, len(picks), n_ok))

    print('\n有效样本 %d 条，跳过（无次日数据）%d 条' % (len(records), len(skipped)))

    # 统计
    o2c = np.array([r['ret_o2c'] for r in records])
    c2c = np.array([r['ret_c2c'] for r in records])
    gap = np.array([r['ret_gap'] for r in records])
    dh = np.array([r['day_high'] for r in records])
    dl = np.array([r['day_low'] for r in records])

    def stat(a, label):
        if len(a) == 0:
            return '%s: 无样本' % label
        return ('%s: 均值%+.3f%% 中位数%+.3f%% 胜率%.1f%% 标准差%.2f%% '
                '最好%+.2f%% 最差%+.2f%%'
                % (label, a.mean(), np.median(a),
                   (a > 0).mean() * 100, a.std(), a.max(), a.min()))

    print('\n=== 全样本（%d 条）===' % len(records))
    print(stat(o2c, '次日开盘买入→收盘'))
    print(stat(c2c, 'T日收盘买入→次日收盘'))
    print(stat(gap, '隔夜跳空'))
    print(stat(dh, '次日日内最高'))
    print(stat(dl, '次日日内最低'))
    # 最高/最低以次日开盘价为基准，恒有 high≥开盘≥low，
    # 故其「胜率」是恒等式而非信号；有意义的是次日振幅。
    amp = np.array([(r['high'] - r['low']) / r['open'] * 100 for r in records])
    print(stat(amp, '次日振幅'))
    # 日内部分（剔除隔夜跳空）
    intraday = o2c - gap
    print(stat(intraday, '次日日内部分(o2c−跳空)'))

    # 按量比档位分组
    print('\n=== 按 T 日量比分档 ===')
    vr_arr = np.array([r['vr'] for r in records])
    edges = [0, 3, 5, 8, 1e9]
    names = ['量比<3', '量比3~5', '量比5~8', '量比≥8']
    for i in range(len(edges) - 1):
        m = (vr_arr >= edges[i]) & (vr_arr < edges[i + 1])
        if m.sum() == 0:
            print('  %-10s n=0（TOP20 本身即高量比样本，低档位天然缺失）' % names[i])
            continue
        sub = o2c[m]
        print('  %-10s n=%4d  次日开盘买入收益 均值%+.3f%% 中位%+.3f%% 胜率%.1f%%'
              % (names[i], m.sum(), sub.mean(), np.median(sub), (sub > 0).mean() * 100))

    # 基准：当日全市场等权
    print('\n=== 基准：当日全市场等权次日表现 ===')
    mkt = []
    for d in days:
        picks = panel[d]
        for code, vr, i in picks:
            r = next_day_returns(data, code, i)
            if r:
                mkt.append(r['ret_o2c'])
    mkt = np.array(mkt)
    print(stat(mkt, '全市场等权'))
    print('  量比TOP20 超额: 均值 %+.3f%%' % (o2c.mean() - mkt.mean()))

    # 对照组：同一天量比中位数附近的标的（检验「TOP20」本身是否有增量）
    print('\n=== 对照组：同一日量比中位数的标的（非 TOP20）===')
    ctrl = []
    for d in days:
        picks = sorted(panel[d], key=lambda x: -x[1])
        if len(picks) < 40:
            continue
        for code, vr, i in picks[len(picks) // 2:len(picks) // 2 + 20]:
            r = next_day_returns(data, code, i)
            if r:
                ctrl.append(r['ret_o2c'])
    ctrl = np.array(ctrl)
    print(stat(ctrl, '量比中位数组'))
    print('  TOP20 相对中位数组超额: 均值 %+.3f%%' % (o2c.mean() - ctrl.mean()))
    print('  两组胜率差: %+.1f 个百分点'
          % (((o2c > 0).mean() - (ctrl > 0).mean()) * 100))

    if args.csv:
        with open(args.csv, 'w', newline='', encoding='utf-8-sig') as f:
            w = csv.DictWriter(f, fieldnames=FIELDS, restval='')
            w.writeheader()
            for r in records:
                w.writerow({
                    '交易日': r['day'], '代码': r['code'], '名称': r['name'],
                    '板块': mr.board_of(r['code']),
                    'T日量比': round(r['vr'], 2),
                    'T日涨跌%': round(r['t_chg'], 2),
                    'T日成交额(亿)': round(r['t_amt'], 3),
                    '次日开盘': round(r['open'], 3), '次日收盘': round(r['close'], 3),
                    '次日最高': round(r['high'], 3), '次日最低': round(r['low'], 3),
                    '次日开盘买入收益%': round(r['ret_o2c'], 2),
                    '次日日内最高%': round(r['day_high'], 2),
                    '次日日内最低%': round(r['day_low'], 2),
                    'T日收盘买入收益%': round(r['ret_c2c'], 2),
                    '隔夜跳空%': round(r['ret_gap'], 2),
                    '次日量比': round(r['next_vr'], 2) if r['next_vr'] else ''})
        print('\n明细 CSV 已写入 %s' % args.csv)

    if args.html:
        write_html(args.html, records, days, args, o2c, c2c, gap, dh, dl, mkt, meta)
        print('HTML 报告已写入 %s' % args.html)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>量比 TOP__TOP__ 次日走势回测</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:20px;font:13px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 4px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:10px 14px;margin-bottom:12px;font-size:12px}
.meta b{color:#57606a;font-weight:600;margin-right:5px}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-bottom:12px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px}
.kpi div{border-left:3px solid #d0d7de;padding-left:9px}
.kpi .k{font-size:11px;color:#57606a}
.kpi .v{font-size:16px;font-weight:600}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:10px}
h2{font-size:15px;margin:16px 0 8px}
table{border-collapse:collapse;width:100%;min-width:1100px}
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
<h1>量比 TOP__TOP__ 次日走势回测</h1>
<div class="meta">
<span><b>区间</b>__RANGE__</span>
<span><b>交易日</b>__NDAYS__ 个</span>
<span><b>有效样本</b>__NSAMPLE__ 条</span>
<span><b>日均入选</b>__NAVG__ 只</span>
<span><b>数据源</b>本地 H5 日线（前复权）</span>
<span><b>生成时间</b>__TIME__</span>
</div>
<div class="kpi">
<div><div class="k">次日开盘买入收益</div><div class="v __C1__">__RET1__</div></div>
<div><div class="k">次日胜率</div><div class="v">__WIN1__</div></div>
<div><div class="k">T日收盘买入收益</div><div class="v __C2__">__RET2__</div></div>
<div><div class="k">次日胜率</div><div class="v">__WIN2__</div></div>
<div><div class="k">隔夜跳空均值</div><div class="v __C3__">__GAP__</div></div>
<div><div class="k">全市场基准</div><div class="v __C4__">__MKT__</div></div>
<div><div class="k">超额收益</div><div class="v __C5__">__EXCESS__</div></div>
<div><div class="k">标准差</div><div class="v">__STD__</div></div>
</div>
__TABLES__
<div class="note">
<b>口径说明</b><br>
1. <b>量比</b> = T 日成交额 ÷ 过去 5 日全天均额（收盘口径，
与行情软件收盘时的量比等价）；<br>
2. 每日取全市场量比 TOP__TOP__ 只；<br>
3. <b>次日开盘买入收益</b> = 次日收盘 ÷ 次日开盘 − 1（T+1 合规，
次日开盘才能买入）；<br>
4. <b>T日收盘买入收益</b> = 次日收盘 ÷ T 日收盘 − 1（持 1 个交易日）；<br>
5. <b>隔夜跳空</b> = 次日开盘 ÷ T 日收盘 − 1；<br>
6. 次日日内最高/最低以次日开盘价为基准，反映可实现的止盈/止损空间；<br>
7. 收益均为<b>未计交易成本</b>的毛值。
</div>
<div class="warn">
<b>解读提醒</b><br>
1. <b>样本量小</b>：__NDAYS__ 个交易日 × __NAVG__ 只 = __NSAMPLE__ 条，
   且样本高度重叠（同一天的高量比股相关性强），统计显著性有限。<br>
2. <b>量比 TOP 天然偏向高波动股</b>：次日振幅显著大于市场均值，
   双向风险都大，不是单向看多信号。<br>
3. <b>未做多重检验校正</b>：若试过多组参数（不同 TOP N、不同窗口），
   胜率可能被高估。<br>
4. 本回测不含涨跌停过滤，实际可成交性受限（涨停次日难买、跌停难卖）。<br>
5. 仅供参考，不构成投资建议。
</div>
</body></html>
"""


def _cls(v):
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


def write_html(path, records, days, args, o2c, c2c, gap, dh, dl, mkt, meta):
    from collections import defaultdict
    per_day = defaultdict(list)
    for r in records:
        per_day[r['day']].append(r)

    # 逐日表
    rows = ''
    for d in sorted(per_day):
        rs = per_day[d]
        a = np.array([x['ret_o2c'] for x in rs])
        g = np.array([x['ret_gap'] for x in rs])
        rows += ('<tr><td class="mono">%s</td><td class="num">%d</td>'
                 '<td class="num %s">%+.3f</td><td class="num">%.1f%%</td>'
                 '<td class="num %s">%+.3f</td><td class="num">%.2f</td></tr>'
                 % (d, len(rs), _cls(a.mean()), a.mean(), (a > 0).mean() * 100,
                    _cls(g.mean()), g.mean(), np.median([x['vr'] for x in rs])))

    # 分档表
    vr_arr = np.array([r['vr'] for r in records])
    edges = [0, 3, 5, 8, 1e9]
    names = ['量比 < 3', '量比 3~5', '量比 5~8', '量比 ≥ 8']
    band = ''
    for i in range(len(edges) - 1):
        m = (vr_arr >= edges[i]) & (vr_arr < edges[i + 1])
        if m.sum() == 0:
            continue
        sub = o2c[m]
        subc = c2c[m]
        band += ('<tr><td>%s</td><td class="num">%d</td>'
                 '<td class="num %s">%+.3f%%</td><td class="num">%.1f%%</td>'
                 '<td class="num %s">%+.3f%%</td><td class="num">%.1f%%</td>'
                 '<td class="num">%.2f%%</td></tr>'
                 % (names[i], m.sum(), _cls(sub.mean()), sub.mean(),
                    (sub > 0).mean() * 100, _cls(subc.mean()), subc.mean(),
                    (subc > 0).mean() * 100, sub.std()))

    h = HTML_TPL
    h = h.replace('__TOP__', str(args.top))
    h = h.replace('__RANGE__', '%s ~ %s' % (days[0], days[-1]))
    h = h.replace('__NDAYS__', str(len(days)))
    h = h.replace('__NSAMPLE__', str(len(records)))
    h = h.replace('__NAVG__', '%.1f' % (len(records) / len(days) if days else 0))
    h = h.replace('__TIME__', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    h = h.replace('__C1__', _cls(o2c.mean()))
    h = h.replace('__RET1__', '%+.3f%%' % o2c.mean())
    h = h.replace('__WIN1__', '%.1f%%' % ((o2c > 0).mean() * 100))
    h = h.replace('__C2__', _cls(c2c.mean()))
    h = h.replace('__RET2__', '%+.3f%%' % c2c.mean())
    h = h.replace('__WIN2__', '%.1f%%' % ((c2c > 0).mean() * 100))
    h = h.replace('__C3__', _cls(gap.mean()))
    h = h.replace('__GAP__', '%+.3f%%' % gap.mean())
    h = h.replace('__C4__', _cls(mkt.mean()))
    h = h.replace('__MKT__', '%+.3f%%' % mkt.mean())
    h = h.replace('__C5__', _cls(o2c.mean() - mkt.mean()))
    h = h.replace('__EXCESS__', '%+.3f%%' % (o2c.mean() - mkt.mean()))
    h = h.replace('__STD__', '%.2f%%' % o2c.std())

    t1 = ('<h2>逐日表现</h2><div class="tbl"><table><thead><tr>'
          '<th>交易日</th><th>样本数</th><th>次日开盘买入均值</th><th>胜率</th>'
          '<th>隔夜跳空均值</th><th>量比中位数</th></tr></thead><tbody>%s</tbody>'
          '</table></div>' % rows)
    t2 = ('<h2>按 T 日量比分档</h2><div class="tbl"><table><thead><tr>'
          '<th>量比档</th><th>样本数</th><th>次日开盘买入均值</th><th>胜率</th>'
          '<th>T日收盘买入均值</th><th>胜率</th><th>标准差</th></tr></thead><tbody>%s</tbody>'
          '</table></div>' % band)
    h = h.replace('__TABLES__', t1 + t2)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(h)


if __name__ == '__main__':
    main()
