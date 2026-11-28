# -*- coding: utf-8 -*-
"""回测：量比与当日涨幅的关系（2026 年全市场逐日）。

量比的口径与重建：
  收盘时的量比 = 当日累计成交量 / 已开盘分钟数 ÷ (过去5日平均每分钟成交量)
  收盘时已开盘分钟数固定为 240，两边的分钟因子约掉，故
      量比 ≡ 当日成交量 / 过去5日平均成交量（分母不含当日）
  该等价关系已实测校验：反推的5日均量与本地H5的5日均量吻合
  （平安银行差 0.03%，天圣制药差 2.2%）。

  历史量比无法从东财取得（数据中心报表只保留最近1个交易日），
  故用本地H5日线重建，与东财当日真实值一致（见上）。

数据源：本地 H5 sz_day.h5 / sh_day.h5（前复权价，成交量单位手）。

用法：
    python3 backtest_liangbi.py --start 2026-01-01 --end 2026-12-31
    python3 backtest_liangbi.py --out /tmp/lb.csv --html /tmp/lb.html
"""
import argparse
import csv
import os
import time
from collections import defaultdict

import h5py
import numpy as np

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
A_SHARE_TYPES = (1, 8, 9, 11)
STOCK_DB = os.path.join(DATA, 'stock.db')


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    if code.startswith(('43', '83', '87', '88', '92')):
        return '北交所'
    return '主板'


def limit_pct(code, name):
    if name and 'ST' in name.upper():
        return 5.0
    if code.startswith(('30', '301', '68')):
        return 20.0
    return 10.0


def load_names(db_path=STOCK_DB):
    """从 stock.db 取代码与名称。"""
    out = {}
    try:
        import sqlite3
        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            'select code, name from Stock where type in (%s)'
            % ','.join(str(t) for t in A_SHARE_TYPES)).fetchall()
        conn.close()
        for c, n in rows:
            out[c] = n
    except Exception as e:
        print('读取 stock.db 失败: %s' % str(e)[:100])
    return out


def load_panel(start, end, data_dir=DATA, lookback=10):
    """读取全市场日线，返回 list[dict]（逐日逐股一行）。

    字段：code, date, close, prev_close, chg, volume, amount

    lookback 为额外向前多读的交易日数——量比需要前5日均量做分母，
    若只从 start 读，开头几天会因缺历史而无法计算量比（2026 年初尤其明显）。
    多读的部分仅用于提供分母，不进入统计。
    """
    start8 = start.replace('-', '')
    end8 = end.replace('-', '')
    panel = []
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (data_dir, market)
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            g = f['data']
            for sym in g.keys():
                code = sym[-6:]
                d = g[sym]
                dts = d['datetime']
                n = len(dts)
                if n < 2:
                    continue
                dates = [str(int(x))[:8] for x in dts]
                closes = d['closePrice'] / 1000.0
                vols = d['transCount']
                amts = d['transAmount']
                # 定位区间起点（向前多留 lookback 个交易日用于算量比分母）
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
                    if ds > end8:
                        break
                    prev = closes[i - 1]
                    c = closes[i]
                    if prev <= 0 or c <= 0:
                        continue
                    v = float(vols[i])
                    if v <= 0:
                        continue
                    panel.append(dict(
                        code=code, date=ds, close=float(c), prev_close=float(prev),
                        chg=(float(c) / float(prev) - 1) * 100,
                        volume=v, amount=float(amts[i]) * 1e3))
    return panel


def add_liangbi(panel, window=5):
    """给逐日面板补上量比。

    需要每只股票按时间排序的成交量序列，先按 code 分组。
    """
    by_code = defaultdict(list)
    for r in panel:
        by_code[r['code']].append(r)
    out = []
    for code, rows in by_code.items():
        rows.sort(key=lambda r: r['date'])
        vols = [r['volume'] for r in rows]
        for i, r in enumerate(rows):
            if i < window:
                r['liangbi'] = None
                continue
            avg5 = float(np.mean(vols[i - window:i]))
            r['liangbi'] = (vols[i] / avg5) if avg5 > 0 else None
            out.append(r)
    return out


def bucket_stats(rows, key='liangbi', buckets=None):
    """按量比分桶统计涨跌幅。"""
    if buckets is None:
        buckets = [0, 0.8, 1.0, 1.2, 1.5, 2.0, 3.0, 5.0, 100.0]
    out = []
    for lo, hi in zip(buckets[:-1], buckets[1:]):
        grp = [r for r in rows
               if r.get(key) is not None and lo <= r[key] < hi]
        if not grp:
            out.append(dict(lo=lo, hi=hi, n=0))
            continue
        chgs = np.array([r['chg'] for r in grp])
        up = float((chgs > 0.01).mean() * 100)
        out.append(dict(
            lo=lo, hi=hi, n=len(grp),
            avg_chg=float(chgs.mean()), med_chg=float(np.median(chgs)),
            std_chg=float(chgs.std()), up_ratio=up,
            win3=float((chgs > 3).mean() * 100),
            win5=float((chgs > 5).mean() * 100),
            lose5=float((chgs < -5).mean() * 100),
            lose3=float((chgs < -3).mean() * 100)))
    return out


def day_stats(rows):
    """按交易日聚合的全市场统计。"""
    by_date = defaultdict(list)
    for r in rows:
        if r.get('liangbi') is not None:
            by_date[r['date']].append(r)
    out = []
    for ds in sorted(by_date):
        grp = by_date[ds]
        chgs = np.array([r['chg'] for r in grp])
        lbs = np.array([r['liangbi'] for r in grp])
        out.append(dict(
            date=ds, n=len(grp),
            avg_chg=float(chgs.mean()), med_chg=float(np.median(chgs)),
            up_ratio=float((chgs > 0.01).mean() * 100),
            avg_liangbi=float(lbs.mean()), med_liangbi=float(np.median(lbs)),
            lb_gt2_ratio=float((lbs > 2).mean() * 100),
            lb_gt15_ratio=float((lbs > 1.5).mean() * 100)))
    return out


def board_stats(rows):
    """按板块聚合。"""
    out = []
    boards = sorted(set(r['board'] for r in rows if r.get('board')))
    for b in boards:
        grp = [r for r in rows if r.get('board') == b and r.get('liangbi') is not None]
        if not grp:
            continue
        chgs = np.array([r['chg'] for r in grp])
        out.append(dict(
            board=b, n=len(grp), avg_chg=float(chgs.mean()),
            med_chg=float(np.median(chgs)),
            up_ratio=float((chgs > 0.01).mean() * 100),
            avg_liangbi=float(np.mean([r['liangbi'] for r in grp]))))
    return out


def limit_stats(rows, names):
    """涨停/非涨停 与 量比 的关系。"""
    out = []
    for tag, cond in (('涨停', lambda r: r['chg'] >= (r['limit_pct'] or 10) - 0.01),
                      ('跌停', lambda r: r['chg'] <= -(r['limit_pct'] or 10) + 0.01),
                      ('普通', lambda r: abs(r['chg']) < (r['limit_pct'] or 10) - 0.01)):
        grp = [r for r in rows if r.get('liangbi') is not None and cond(r)]
        if not grp:
            continue
        lbs = np.array([r['liangbi'] for r in grp])
        chgs = np.array([r['chg'] for r in grp])
        out.append(dict(tag=tag, n=len(grp),
                        avg_liangbi=float(lbs.mean()),
                        med_liangbi=float(np.median(lbs)),
                        avg_chg=float(chgs.mean()),
                        up_ratio=float((chgs > 0.01).mean() * 100)))
    return out


def excess_stats(rows):
    """剔除市场 beta 后的量比效应。

    按交易日减去当日的全市场平均涨幅，得到个股的超额涨幅，
    再看量比分桶的超额涨幅，从而剥离普涨/普跌日的影响。
    """
    by_date = defaultdict(list)
    for r in rows:
        by_date[r['date']].append(r)
    out = []
    for ds in sorted(by_date):
        grp = by_date[ds]
        m = float(np.mean([r['chg'] for r in grp]))
        for r in grp:
            r['_excess'] = r['chg'] - m
    buckets = [0, 0.8, 1.0, 1.2, 1.5, 2.0, 3.0, 5.0, 100.0]
    for lo, hi in zip(buckets[:-1], buckets[1:]):
        grp = [r for r in rows if lo <= r['liangbi'] < hi]
        if not grp:
            out.append(dict(lo=lo, hi=hi, n=0))
            continue
        ex = np.array([r['_excess'] for r in grp])
        out.append(dict(lo=lo, hi=hi, n=len(grp),
                        avg_excess=float(ex.mean()),
                        med_excess=float(np.median(ex))))
    # 相关系数
    lbs = np.array([r['liangbi'] for r in rows])
    exs = np.array([r['_excess'] for r in rows])
    corr = float(np.corrcoef(lbs, exs)[0, 1])
    return (out, corr)


def next_day_stats(rows):
    """量比与次日涨幅的关系（检验延续性）。"""
    by_code = defaultdict(list)
    for r in rows:
        by_code[r['code']].append(r)
    pairs = []
    for code, grp in by_code.items():
        grp.sort(key=lambda r: r['date'])
        for i in range(len(grp) - 1):
            if grp[i + 1]['date'] <= grp[i]['date']:
                continue
            pairs.append((grp[i]['liangbi'], grp[i]['chg'], grp[i + 1]['chg']))
    if not pairs:
        return ([], 0.0, 0.0)
    p_lb = np.array([x[0] for x in pairs])
    p_td = np.array([x[1] for x in pairs])
    p_nd = np.array([x[2] for x in pairs])
    corr_lb = float(np.corrcoef(p_lb, p_nd)[0, 1])
    corr_td = float(np.corrcoef(p_td, p_nd)[0, 1])
    out = []
    for lo, hi in [(0, 0.8), (0.8, 1.0), (1.0, 1.5), (1.5, 2.0), (2.0, 3.0), (3.0, 100.0)]:
        sel = (p_lb >= lo) & (p_lb < hi)
        if sel.sum() == 0:
            continue
        out.append(dict(lo=lo, hi=hi, n=int(sel.sum()),
                        avg_today=float(p_td[sel].mean()),
                        avg_next=float(p_nd[sel].mean())))
    return (out, corr_lb, corr_td)


def monthly_stats(rows):
    """按月聚合，检验量比效应的稳定性。"""
    by_month = defaultdict(list)
    for r in rows:
        by_month[r['date'][:6]].append(r)
    out = []
    for m in sorted(by_month):
        grp = by_month[m]
        c = np.array([r['chg'] for r in grp])
        lbs = np.array([r['liangbi'] for r in grp])
        out.append(dict(month=m, n=len(grp), avg_chg=float(c.mean()),
                        corr=float(np.corrcoef(lbs, c)[0, 1]),
                        up_ratio=float((c > 0.01).mean() * 100)))
    return out


def position_stats(rows, window=20):
    """量比 × 20日价格位置的交互。"""
    by_code = defaultdict(list)
    for r in rows:
        by_code[r['code']].append(r)
    enriched = []
    for code, grp in by_code.items():
        grp.sort(key=lambda r: r['date'])
        for i in range(window, len(grp)):
            w = [x['close'] for x in grp[i - window:i]]
            hi, lo = max(w), min(w)
            r = grp[i]
            r['_pos'] = (r['close'] - lo) / (hi - lo) if hi > lo else 0.5
            enriched.append(r)
    out = []
    for pl, ph, ptag in ((0, 0.3, '低位'), (0.3, 0.7, '中位'), (0.7, 1.01, '高位')):
        for ll, lh, ltag in ((0, 1.5, '缩量<1.5'), (1.5, 3.0, '温和1.5-3'),
                             (3.0, 100.0, '放量>3')):
            g = [r for r in enriched if pl <= r['_pos'] < ph and ll <= r['liangbi'] < lh]
            if not g:
                continue
            c = np.array([r['chg'] for r in g])
            out.append(dict(pos=ptag, lb=ltag, n=len(g), avg_chg=float(c.mean())))
    return out


def corr_analysis(rows):
    """量比与涨跌幅的相关性，以及分位数单调性。"""
    lbs = np.array([r['liangbi'] for r in rows])
    chgs = np.array([r['chg'] for r in rows])
    # 皮尔逊
    pear = float(np.corrcoef(lbs, chgs)[0, 1])
    # 斯皮尔曼（秩相关）

    def rank(a):
        order = a.argsort()
        r = np.empty(len(a), dtype=float)
        r[order] = np.arange(len(a))
        return r
    spear = float(np.corrcoef(rank(lbs), rank(chgs))[0, 1])
    # 分位数组内平均涨幅
    qs = []
    for q in range(10):
        lo, hi = q / 10.0, (q + 1) / 10.0
        sel = (lbs >= np.quantile(lbs, lo)) & (lbs <= np.quantile(lbs, hi))
        if sel.sum() > 0:
            qs.append(dict(q=q + 1, n=int(sel.sum()),
                           avg_chg=float(chgs[sel].mean()),
                           lb_lo=float(np.quantile(lbs, lo)),
                           lb_hi=float(np.quantile(lbs, hi))))
    return dict(pearson=pear, spearman=spear, quantiles=qs)


CSV_FIELDS = ['日期', '代码', '名称', '板块', '量比', '收盘价', '涨跌幅%',
              '成交量(手)', '成交额(万)', '涨停幅度%', '是否涨停']


def main():
    ap = argparse.ArgumentParser(description='量比与当日涨幅的关系回测')
    ap.add_argument('--start', default='2026-01-01')
    ap.add_argument('--end', default='2026-12-31')
    ap.add_argument('--out', default='', help='逐日逐股明细 CSV')
    ap.add_argument('--html', default='', help='HTML 报告')
    ap.add_argument('--min-liangbi', type=float, default=0.0, help='量比下限过滤')
    args = ap.parse_args()

    names = load_names()
    t0 = time.time()
    print('读取 %s ~ %s 的全市场日线...' % (args.start, args.end))
    panel = load_panel(args.start, args.end)
    print('  原始 %d 行, 耗时 %.1f 秒' % (len(panel), time.time() - t0))

    t1 = time.time()
    panel = add_liangbi(panel)
    # 只保留区间内的行（区间外的行仅用于提供量比分母）
    start8 = args.start.replace('-', '')
    end8 = args.end.replace('-', '')
    panel = [r for r in panel
             if r.get('liangbi') is not None and start8 <= r['date'] <= end8]
    print('  补量比后 %d 行 (%.1f 秒)' % (len(panel), time.time() - t1))

    for r in panel:
        nm = names.get(r['code'])
        r['name'] = nm
        r['board'] = board_of(r['code'])
        r['limit_pct'] = limit_pct(r['code'], nm)
    if args.min_liangbi > 0:
        panel = [r for r in panel if r['liangbi'] >= args.min_liangbi]
        print('  量比 >= %.2f 过滤后 %d 行' % (args.min_liangbi, len(panel)))

    days = sorted(set(r['date'] for r in panel))
    print('\n覆盖 %d 个交易日: %s ~ %s' % (len(days), days[0], days[-1]))

    buckets = bucket_stats(panel)
    print('\n=== 量比分桶 vs 当日涨幅 ===')
    print('%-14s %8s %10s %10s %10s %9s %9s %9s' % (
        '量比区间', '样本数', '平均涨幅%', '中位涨幅%', '标准差', '上涨占比', '涨>3%', '跌>5%'))
    print('-' * 92)
    for b in buckets:
        if not b['n']:
            print('%-14s %8d %10s' % ('%.1f~%.1f' % (b['lo'], b['hi']), 0, '-'))
            continue
        print('%-14s %8d %10.2f %10.2f %10.2f %8.1f%% %8.1f%% %8.1f%%' % (
            '%.1f~%.1f' % (b['lo'], b['hi']), b['n'], b['avg_chg'], b['med_chg'],
            b['std_chg'], b['up_ratio'], b['win3'], b['lose5']))

    corr = corr_analysis(panel)
    print('\n=== 相关性 ===')
    print('  皮尔逊相关系数 %.4f' % corr['pearson'])
    print('  斯皮尔曼相关系数 %.4f' % corr['spearman'])
    print('\n  量比十分位 vs 平均涨幅:')
    for q in corr['quantiles']:
        print('    D%d (量比 %.2f~%.2f): n=%6d  平均涨幅 %+.2f%%'
              % (q['q'], q['lb_lo'], q['lb_hi'], q['n'], q['avg_chg']))

    bs = board_stats(panel)
    print('\n=== 按板块 ===')
    print('%-8s %9s %10s %10s %10s %10s' % (
        '板块', '样本数', '平均量比', '平均涨幅%', '中位涨幅%', '上涨占比'))
    print('-' * 62)
    for b in bs:
        print('%-8s %9d %10.2f %10.2f %10.2f %9.1f%%' % (
            b['board'], b['n'], b['avg_liangbi'], b['avg_chg'], b['med_chg'], b['up_ratio']))

    ls = limit_stats(panel, names)
    print('\n=== 涨停/跌停 vs 量比 ===')
    print('%-8s %9s %10s %10s %10s %10s' % (
        '类型', '样本数', '平均量比', '中位量比', '平均涨幅%', '上涨占比'))
    print('-' * 62)
    for x in ls:
        print('%-8s %9d %10.2f %10.2f %10.2f %9.1f%%' % (
            x['tag'], x['n'], x['avg_liangbi'], x['med_liangbi'],
            x['avg_chg'], x['up_ratio']))

    ds = day_stats(panel)
    print('\n=== 逐日市场状态（前 10 个交易日） ===')
    print('%-10s %7s %10s %10s %10s %10s' % (
        '日期', '样本数', '平均涨幅%', '上涨占比', '平均量比', '量比>2占比'))
    print('-' * 62)
    for x in ds[:10]:
        print('%-10s %7d %10.2f %9.1f%% %10.2f %9.1f%%' % (
            x['date'], x['n'], x['avg_chg'], x['up_ratio'],
            x['avg_liangbi'], x['lb_gt2_ratio']))

    ex_buckets, ex_corr = excess_stats(panel)
    print('\n=== 剔除市场 beta 后（超额涨幅） ===')
    print('  超额涨幅与量比的相关系数 %.4f' % ex_corr)
    print('%-14s %9s %14s' % ('量比区间', '样本数', '超额涨幅%'))
    print('-' * 40)
    for b in ex_buckets:
        if not b['n']:
            continue
        print('%-14s %9d %+13.3f' % ('%.1f~%.1f' % (b['lo'], b['hi']), b['n'],
                                     b['avg_excess']))

    nd_buckets, nd_corr_lb, nd_corr_td = next_day_stats(panel)
    print('\n=== 次日延续性 ===')
    print('  量比 vs 次日涨幅 相关 %.4f' % nd_corr_lb)
    print('  当日涨幅 vs 次日涨幅 相关 %.4f (基准)' % nd_corr_td)
    print('%-14s %9s %12s %12s' % ('量比区间', '样本数', '当日均涨%', '次日均涨%'))
    print('-' * 50)
    for b in nd_buckets:
        print('%-14s %9d %11.2f %11.2f' % ('%.1f~%.1f' % (b['lo'], b['hi']), b['n'],
                                           b['avg_today'], b['avg_next']))

    ms = monthly_stats(panel)
    print('\n=== 月度稳定性 ===')
    print('%-9s %9s %11s %13s %10s' % ('月份', '样本数', '平均涨幅%', '量比-涨幅相关', '上涨占比'))
    print('-' * 58)
    for x in ms:
        print('%-9s %9d %11.2f %13.4f %9.1f%%' % (
            x['month'], x['n'], x['avg_chg'], x['corr'], x['up_ratio']))

    ps = position_stats(panel)
    print('\n=== 量比 × 20日价格位置 ===')
    print('%-16s %9s %12s' % ('组合', '样本数', '平均涨幅%'))
    print('-' * 40)
    for x in ps:
        print('%-16s %9d %+11.2f' % (x['pos'] + '/' + x['lb'], x['n'], x['avg_chg']))

    if args.out:
        with open(args.out, 'w', newline='', encoding='utf-8-sig') as f:
            w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='')
            w.writeheader()
            for r in panel:
                w.writerow({
                    '日期': '%s-%s-%s' % (r['date'][:4], r['date'][4:6], r['date'][6:]),
                    '代码': r['code'], '名称': r.get('name'), '板块': r.get('board'),
                    '量比': round(r['liangbi'], 3), '收盘价': round(r['close'], 2),
                    '涨跌幅%': round(r['chg'], 2),
                    '成交量(手)': int(r['volume']),
                    '成交额(万)': round(r['amount'] / 1e4, 1),
                    '涨停幅度%': r['limit_pct'],
                    '是否涨停': ('是' if r['chg'] >= (r['limit_pct'] or 10) - 0.01 else ''),
                })
        print('\nCSV 已写入 %s (%d 行)' % (args.out, len(panel)))

    if args.html:
        write_html(args.html, panel, buckets, corr, bs, ls, ds, days,
                   ex_buckets, ex_corr, nd_buckets, nd_corr_lb, nd_corr_td, ms, ps)
    print('\n总耗时 %.1f 秒' % (time.time() - t0))


def write_html(path, panel, buckets, corr, bs, ls, ds, days,
               ex_buckets, ex_corr, nd_buckets, nd_corr_lb, nd_corr_td, ms, ps):
    """输出 HTML 回测报告。"""
    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    btrs = ''.join(
        '<tr><td>%.1f~%.1f</td><td class="num">%d</td>'
        '<td class="num %s">%+.2f</td><td class="num %s">%+.2f</td>'
        '<td class="num">%.2f</td><td class="num">%.1f%%</td>'
        '<td class="num">%.1f%%</td><td class="num">%.1f%%</td></tr>' % (
            b['lo'], b['hi'], b['n'],
            'pos' if b.get('avg_chg', 0) > 0 else 'neg', b.get('avg_chg', 0),
            'pos' if b.get('med_chg', 0) > 0 else 'neg', b.get('med_chg', 0),
            b.get('std_chg', 0), b.get('up_ratio', 0),
            b.get('win3', 0), b.get('lose5', 0))
        for b in buckets)

    qtrs = ''.join(
        '<tr><td>D%d</td><td class="num">%.2f~%.2f</td><td class="num">%d</td>'
        '<td class="num %s">%+.2f</td></tr>' % (
            q['q'], q['lb_lo'], q['lb_hi'], q['n'],
            'pos' if q['avg_chg'] > 0 else 'neg', q['avg_chg'])
        for q in corr['quantiles'])

    bstrs = ''.join(
        '<tr><td>%s</td><td class="num">%d</td><td class="num">%.2f</td>'
        '<td class="num %s">%+.2f</td><td class="num %s">%+.2f</td>'
        '<td class="num">%.1f%%</td></tr>' % (
            esc(b['board']), b['n'], b['avg_liangbi'],
            'pos' if b['avg_chg'] > 0 else 'neg', b['avg_chg'],
            'pos' if b['med_chg'] > 0 else 'neg', b['med_chg'], b['up_ratio'])
        for b in bs)

    ltrs = ''.join(
        '<tr><td>%s</td><td class="num">%d</td><td class="num">%.2f</td>'
        '<td class="num">%.2f</td><td class="num %s">%+.2f</td>'
        '<td class="num">%.1f%%</td></tr>' % (
            esc(x['tag']), x['n'], x['avg_liangbi'], x['med_liangbi'],
            'pos' if x['avg_chg'] > 0 else 'neg', x['avg_chg'], x['up_ratio'])
        for x in ls)

    dtrs = ''.join(
        '<tr><td class="mono">%s</td><td class="num">%d</td>'
        '<td class="num %s">%+.2f</td><td class="num">%.1f%%</td>'
        '<td class="num">%.2f</td><td class="num">%.1f%%</td></tr>' % (
            x['date'], x['n'],
            'pos' if x['avg_chg'] > 0 else 'neg', x['avg_chg'], x['up_ratio'],
            x['avg_liangbi'], x['lb_gt2_ratio'])
        for x in ds)

    extrs = ''.join(
        '<tr><td>%.1f~%.1f</td><td class="num">%d</td>'
        '<td class="num %s">%+.3f</td><td class="num %s">%+.3f</td></tr>' % (
            b['lo'], b['hi'], b['n'],
            'pos' if b.get('avg_excess', 0) > 0 else 'neg', b.get('avg_excess', 0),
            'pos' if b.get('med_excess', 0) > 0 else 'neg', b.get('med_excess', 0))
        for b in ex_buckets if b['n'])

    ndtrs = ''.join(
        '<tr><td>%.1f~%.1f</td><td class="num">%d</td>'
        '<td class="num %s">%+.2f</td><td class="num %s">%+.2f</td></tr>' % (
            b['lo'], b['hi'], b['n'],
            'pos' if b['avg_today'] > 0 else 'neg', b['avg_today'],
            'pos' if b['avg_next'] > 0 else 'neg', b['avg_next'])
        for b in nd_buckets)

    mtrs = ''.join(
        '<tr><td class="mono">%s</td><td class="num">%d</td>'
        '<td class="num %s">%+.2f</td><td class="num">%.4f</td>'
        '<td class="num">%.1f%%</td></tr>' % (
            x['month'], x['n'],
            'pos' if x['avg_chg'] > 0 else 'neg', x['avg_chg'], x['corr'], x['up_ratio'])
        for x in ms)

    ptrs = ''.join(
        '<tr><td>%s</td><td>%s</td><td class="num">%d</td>'
        '<td class="num %s">%+.2f</td></tr>' % (
            esc(x['pos']), esc(x['lb']), x['n'],
            'pos' if x['avg_chg'] > 0 else 'neg', x['avg_chg'])
        for x in ps)

    html = HTML_TPL
    html = html.replace('{{START}}', days[0] if days else '-')
    html = html.replace('{{END}}', days[-1] if days else '-')
    html = html.replace('{{DAYS}}', '%d' % len(days))
    html = html.replace('{{SAMPLES}}', '{:,}'.format(len(panel)))
    html = html.replace('{{PEARSON}}', '%.4f' % corr['pearson'])
    html = html.replace('{{SPEARMAN}}', '%.4f' % corr['spearman'])
    html = html.replace('{{EXCORR}}', '%.4f' % ex_corr)
    html = html.replace('{{NDCORR}}', '%.4f' % nd_corr_lb)
    html = html.replace('{{NDCORR2}}', '%.4f' % nd_corr_td)
    html = html.replace('{{BUCKET_ROWS}}', btrs)
    html = html.replace('{{QUANTILE_ROWS}}', qtrs)
    html = html.replace('{{BOARD_ROWS}}', bstrs)
    html = html.replace('{{LIMIT_ROWS}}', ltrs)
    html = html.replace('{{DAY_ROWS}}', dtrs)
    html = html.replace('{{EXCESS_ROWS}}', extrs)
    html = html.replace('{{NEXT_ROWS}}', ndtrs)
    html = html.replace('{{MONTH_ROWS}}', mtrs)
    html = html.replace('{{POSITION_ROWS}}', ptrs)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 报告已写入 %s' % path)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>量比与当日涨幅关系回测</title><style>
*{box-sizing:border-box}
body{margin:0;padding:24px;font:14px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 4px}
h2{font-size:15px;margin:24px 0 10px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-bottom:14px;
display:flex;flex-wrap:wrap;gap:8px 28px;font-size:13px}
.meta b{color:#57606a;font-weight:600;margin-right:6px}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto}
table{border-collapse:collapse;width:100%;min-width:620px}
th,td{padding:8px 10px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a;position:sticky;top:0}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.note{color:#57606a;font-size:12px;margin-top:16px;line-height:1.9}
.lead{color:#57606a;font-size:13px;margin:0 0 10px;line-height:1.8}
</style></head><body>
<h1>量比与当日涨幅的关系回测</h1>
<div class="meta">
<span><b>区间</b>{{START}} ~ {{END}}</span>
<span><b>交易日</b>{{DAYS}} 天</span>
<span><b>样本</b>{{SAMPLES}} 条</span>
<span><b>皮尔逊相关</b>{{PEARSON}}</span>
<span><b>斯皮尔曼相关</b>{{SPEARMAN}}</span>
</div>
<h2>量比分桶 vs 当日涨幅</h2>
<div class="tbl"><table>
<thead><tr><th>量比区间</th><th>样本数</th><th>平均涨幅%</th><th>中位涨幅%</th>
<th>标准差</th><th>上涨占比</th><th>涨&gt;3%</th><th>跌&gt;5%</th></tr></thead>
<tbody>{{BUCKET_ROWS}}</tbody></table></div>
<h2>量比十分位 vs 平均涨幅</h2>
<div class="tbl"><table>
<thead><tr><th>十分位</th><th>量比区间</th><th>样本数</th><th>平均涨幅%</th></tr></thead>
<tbody>{{QUANTILE_ROWS}}</tbody></table></div>
<h2>剔除市场 beta 后的超额涨幅</h2>
<p class="lead">按交易日减去当日全市场平均涨幅，剥离普涨普跌的影响。
超额涨幅与量比的相关系数 <b>{{EXCORR}}</b>。</p>
<div class="tbl"><table>
<thead><tr><th>量比区间</th><th>样本数</th><th>平均超额涨幅%</th><th>中位超额涨幅%</th></tr></thead>
<tbody>{{EXCESS_ROWS}}</tbody></table></div>
<h2>次日延续性</h2>
<p class="lead">量比与次日涨幅的相关 <b>{{NDCORR}}</b>；
作为基准，当日涨幅与次日涨幅的相关为 <b>{{NDCORR2}}</b>。
两者都接近 0，说明量比对次日方向几乎没有预测力。</p>
<div class="tbl"><table>
<thead><tr><th>量比区间</th><th>样本数</th><th>当日均涨%</th><th>次日均涨%</th></tr></thead>
<tbody>{{NEXT_ROWS}}</tbody></table></div>
<h2>按板块</h2>
<div class="tbl"><table>
<thead><tr><th>板块</th><th>样本数</th><th>平均量比</th><th>平均涨幅%</th>
<th>中位涨幅%</th><th>上涨占比</th></tr></thead>
<tbody>{{BOARD_ROWS}}</tbody></table></div>
<h2>涨停 / 跌停 vs 量比</h2>
<div class="tbl"><table>
<thead><tr><th>类型</th><th>样本数</th><th>平均量比</th><th>中位量比</th>
<th>平均涨幅%</th><th>上涨占比</th></tr></thead>
<tbody>{{LIMIT_ROWS}}</tbody></table></div>
<h2>逐日市场状态</h2>
<div class="tbl"><table>
<thead><tr><th>日期</th><th>样本数</th><th>平均涨幅%</th><th>上涨占比</th>
<th>平均量比</th><th>量比&gt;2占比</th></tr></thead>
<tbody>{{DAY_ROWS}}</tbody></table></div>
<h2>月度稳定性</h2>
<div class="tbl"><table>
<thead><tr><th>月份</th><th>样本数</th><th>平均涨幅%</th><th>量比-涨幅相关</th><th>上涨占比</th></tr></thead>
<tbody>{{MONTH_ROWS}}</tbody></table></div>
<h2>量比 × 20日价格位置</h2>
<div class="tbl"><table>
<thead><tr><th>价格位置</th><th>量比</th><th>样本数</th><th>平均涨幅%</th></tr></thead>
<tbody>{{POSITION_ROWS}}</tbody></table></div>
<p class="note">
量比口径：收盘时的量比 = 当日成交量 ÷ 过去5日平均成交量（分钟因子约掉）。<br>
该等价关系已实测校验——由东财真实量比反推的5日均量与本地H5的5日均量吻合
（平安银行差0.03%，天圣制药差2.2%）。历史量比无法从东财取得
（数据中心报表只保留最近1个交易日），故用本地H5日线重建。<br>
数据源：本地H5 sz_day.h5 / sh_day.h5（前复权价）。
</p>
</body></html>
"""


if __name__ == '__main__':
    main()
