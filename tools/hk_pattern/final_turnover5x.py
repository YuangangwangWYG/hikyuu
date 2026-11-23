# -*- coding: utf-8 -*-
"""最终版分析：换手 5 倍突增信号的介入时点、持有期、退出指标与稳健性。

关键修正：
  1) 剔除 2026-11-18（本地数据当日未完整更新）
  2) 严格 T+1 可执行口径（买入日 +1 以后才能卖）
  3) 可成交性检验（剔除次日涨停开盘 / 一字板）
  4) 基准对比 + 5 折交叉验证 + 年度稳定性
"""
import csv
import json
from collections import defaultdict

import numpy as np

SRC = '/tmp/hk_2026.json'
EV = '/Users/whyszsy/hikyuu/tools/hk_pattern/_turnover5x_events_enriched.json'
OUT = '/Users/whyszsy/hikyuu'
OFFSETS = [1, 2, 3, 4, 5, 6, 7, 8, 10]
LABEL = {o: ('信号次日' if o == 1 else '信号后第%d日' % o) for o in OFFSETS}
HOLDS = [1, 2, 3, 4, 5, 6, 8, 10, 12]


def agg(vals):
    v = np.array([x for x in vals if x is not None], dtype=float)
    if len(v) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(v), avg=v.mean(), med=float(np.median(v)),
                win=float((v > 0).mean() * 100))


def main():
    ev = json.load(open(EV))
    # 剔除 11-18（数据未完整）
    ev = [r for r in ev if r['signal_date'] < '2026-11-18']
    print('事件数（剔除 11-18）', len(ev))

    data = json.load(open(SRC))
    bars_map = {code: rec['bars'] for code, rec in data.items()}
    for r in ev:
        bars = bars_map.get(r['code'])
        if not bars:
            r['limit_open'] = False
            r['one_word'] = False
            continue
        dd = {b['date']: k for k, b in enumerate(bars)}
        i = dd.get(r['signal_date'])
        if i is None:
            r['limit_open'] = False
            r['one_word'] = False
            continue
        j = i + 1
        if j >= len(bars):
            r['limit_open'] = False
            r['one_word'] = False
            continue
        b = bars[j]
        r['limit_open'] = b['open'] / bars[i]['close'] - 1 >= 0.095
        r['one_word'] = (b['open'] == b['high'] == b['low'] == b['close'])
    ev = [r for r in ev if r.get('gap') is not None]

    # ---------- A. 介入时点 × 持有期矩阵（严格 T+1） ----------
    matrix = []
    for off in OFFSETS:
        for hold in HOLDS:
            a = agg([r.get('eo%d_h%d' % (off, hold + 1)) for r in ev])
            matrix.append(dict(entry_offset=off, entry_label=LABEL[off], hold_days=hold,
                               n=a['n'], avg_ret=round(a['avg'], 3) if a['avg'] is not None else '',
                               median_ret=round(a['med'], 3) if a['med'] is not None else '',
                               win_rate=round(a['win'], 2) if a['win'] is not None else ''))
    with open(OUT + '/turnover5x_entry_matrix_2026.csv', 'w', newline='', encoding='utf-8-sig') as fh:
        w = csv.DictWriter(fh, fieldnames=list(matrix[0].keys()))
        w.writeheader()
        w.writerows(matrix)
    print('\n=== A. 介入时点 × 持有期（严格 T+1；均值% / 胜率%）===')
    print('%-9s' % '持有\\介入', ''.join('%14s' % LABEL[o] for o in OFFSETS))
    for hold in HOLDS:
        line = '%-9s' % ('%d日' % hold)
        for off in OFFSETS:
            m = [x for x in matrix if x['entry_offset'] == off and x['hold_days'] == hold][0]
            line += '%14s' % ('%+.2f/%.0f%%' % (m['avg_ret'], m['win_rate'])) if m['avg_ret'] != '' else '%14s' % '—'
        print(line)

    # ---------- B. 基准 ----------
    print('\n=== B. 全市场等权基准 ===')
    day_close = defaultdict(dict)
    for rec in data.values():
        for b in rec['bars']:
            day_close[b['date']][rec['code']] = (b['open'], b['close'])
    dates = sorted(day_close.keys())
    bench = {}
    for hold in HOLDS:
        rets = []
        for k in range(1, len(dates) - hold):
            d0, d1 = dates[k], dates[k + hold]
            a, b = day_close.get(d0, {}), day_close.get(d1, {})
            for code, (o, c0) in a.items():
                if code in b:
                    rets.append(b[code][1] / o - 1)
        r = np.array(rets) * 100
        bench[hold] = dict(n=len(r), avg=r.mean(), win=(r > 0).mean() * 100)
        print('  持有%2d日  均值%+6.2f%%  胜率%5.1f%%' % (hold, bench[hold]['avg'], bench[hold]['win']))

    # ---------- C. 跳空分层 ----------
    print('\n=== C. 次日开盘跳空幅度分层（次日开盘买入 / T+1 卖出）===')
    buckets = [(-99, -5), (-5, -3), (-3, 0), (0, 2), (2, 4), (4, 9), (9, 99)]
    blab = {(-99, -5): '<-5%', (-5, -3): '-5~-3%', (-3, 0): '-3~0%',
            (0, 2): '0~2%', (2, 4): '2~4%', (4, 9): '4~9%', (9, 99): '>9%'}
    gap_rows = []
    print('%-9s' % '跳空\\持有', ''.join('%14s' % ('%d日' % h) for h in HOLDS))
    for lo_, hi_ in buckets:
        sub = [r for r in ev if lo_ <= r['gap'] < hi_]
        line = '%-9s' % blab[(lo_, hi_)]
        for hold in HOLDS:
            a = agg([r.get('eo1_h%d' % (hold + 1)) for r in sub])
            line += '%14s' % ('%+.2f/%.0f%%' % (a['avg'], a['win'])) if a['avg'] is not None else '%14s' % '—'
            gap_rows.append(dict(gap_bucket=blab[(lo_, hi_)], hold_days=hold, n=a['n'],
                                 avg_ret=round(a['avg'], 3) if a['avg'] is not None else '',
                                 win_rate=round(a['win'], 2) if a['win'] is not None else ''))
        print(line + '  (n=%d)' % len(sub))
    with open(OUT + '/turnover5x_gap_buckets_2026.csv', 'w', newline='', encoding='utf-8-sig') as fh:
        w = csv.DictWriter(fh, fieldnames=list(gap_rows[0].keys()))
        w.writeheader()
        w.writerows(gap_rows)

    # ---------- D. 可成交性 ----------
    print('\n=== D. 可成交性检验（跳空>3%）===')
    for label, sub in [
            ('全部', lambda r: r['gap'] > 3),
            ('剔除涨停开盘', lambda r: r['gap'] > 3 and not r['limit_open']),
            ('剔除一字板', lambda r: r['gap'] > 3 and not r['one_word']),
            ('剔除两者', lambda r: r['gap'] > 3 and not r['limit_open'] and not r['one_word'])]:
        s = [r for r in ev if sub(r)]
        line = '  %-14s' % label
        for hold in (1, 3, 5, 10):
            a = agg([r.get('eo1_h%d' % (hold + 1)) for r in s])
            line += '  %d日 %+.2f%%/%.0f%%(n=%d)' % (hold, a['avg'], a['win'], a['n'])
        print(line)

    # ---------- E. 退出指标 ----------
    print('\n=== E. 退出指标对比 ===')

    def exit_stats(sub, label):
        acc = defaultdict(list)
        for r in sub:
            bars = bars_map.get(r['code'])
            if not bars:
                continue
            dd = {b['date']: k for k, b in enumerate(bars)}
            i = dd.get(r['signal_date'])
            if i is None:
                continue
            j = i + 1
            n = len(bars)
            if j + 1 >= n:
                continue
            c = np.array([b['close'] for b in bars])
            h = np.array([b['high'] for b in bars])
            v = np.array([b['volume'] for b in bars])
            entry = bars[j]['open']
            end = min(j + 10, n - 1)
            acc['fixed10'].append((c[end] / entry - 1) * 100)
            tp = sl = trail = ma = vs = comb = None
            peak = entry
            for k in range(j + 1, end + 1):
                if tp is None and c[k] / entry - 1 >= 0.08:
                    tp = k
                if sl is None and c[k] / entry - 1 <= -0.05:
                    sl = k
                peak = max(peak, h[k])
                if trail is None and c[k] / peak - 1 <= -0.05:
                    trail = k
                if ma is None and k >= 4 and c[k] < c[k - 4:k + 1].mean():
                    ma = k
                if vs is None and k >= 4 and v[k] < v[k - 4:k + 1].mean() * 0.6:
                    vs = k
                if comb is None and (c[k] / entry - 1 >= 0.08 or c[k] / entry - 1 <= -0.05):
                    comb = k
            for key, kk in (('tp8', tp), ('sl5', sl), ('trail5', trail), ('ma5', ma),
                            ('volshrink', vs), ('tp_sl', comb)):
                acc[key].append((c[kk] / entry - 1) * 100 if kk is not None else (c[end] / entry - 1) * 100)
        names = {'fixed10': '固定持有10日', 'tp8': '止盈+8%', 'sl5': '止损-5%',
                 'trail5': '移动止盈(回撤5%)', 'ma5': '跌破5日均线',
                 'volshrink': '量能萎缩(<60%均量)', 'tp_sl': '止盈8/止损5组合'}
        print('  --- %s (n=%d) ---' % (label, len(sub)))
        out = {}
        for key in ['fixed10', 'tp8', 'sl5', 'trail5', 'ma5', 'volshrink', 'tp_sl']:
            a = agg(acc[key])
            out[key] = a
            print('    %-20s 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
                  % (names[key], a['avg'], a['med'], a['win']))
        return out

    exit_all = exit_stats(ev, '全部事件（信号次日开盘买入）')
    gap3 = [r for r in ev if r['gap'] > 3]
    exit_gap = exit_stats(gap3, '跳空>3% 子集')
    gap3x = [r for r in ev if r['gap'] > 3 and not r['limit_open'] and not r['one_word']]
    exit_gapx = exit_stats(gap3x, '跳空>3% 且剔除涨停/一字开盘')

    # ---------- F. 稳健性 ----------
    print('\n=== F. 稳健性：5 折交叉验证（按信号日分折）===')
    days = sorted(set(r['signal_date'] for r in ev))
    for label, pred in [('跳空>3%/持有3日', lambda r: r['gap'] > 3),
                        ('跳空>3%剔除涨停/持有3日', lambda r: r['gap'] > 3 and not r['limit_open'] and not r['one_word']),
                        ('全部/持有3日', lambda r: True)]:
        print('  --- %s ---' % label)
        for i in range(5):
            fold = set(days[i::5])
            s = [r for r in ev if r['signal_date'] in fold and pred(r)]
            a = agg([r.get('eo1_h4') for r in s])
            print('    折%d n=%-5d 均值%+6.2f%% 中位%+6.2f%% 胜率%5.1f%%'
                  % (i + 1, a['n'], a['avg'], a['med'], a['win']))

    # ---------- G. 月度稳定性 ----------
    print('\n=== G. 月度稳定性（跳空>3% / 持有3日）===')
    mo = defaultdict(list)
    for r in ev:
        if r['gap'] > 3:
            mo[r['signal_date'][:7]].append(r.get('eo1_h4'))
    for m in sorted(mo):
        a = agg(mo[m])
        print('  %s  n=%-5d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
              % (m, a['n'], a['avg'], a['med'], a['win']))

    # ---------- H. 额外过滤条件 ----------
    print('\n=== H. 跳空>3% 基础上的额外过滤（持有3日）===')
    base = [r for r in ev if r['gap'] > 3]
    day_mkt = defaultdict(list)
    for r in ev:
        day_mkt[r['signal_date']].append(r['signal_chg'])
    mkt = {d: float(np.mean(v)) for d, v in day_mkt.items()}
    filters = {
        '无额外过滤': lambda r: True,
        '信号日跌': lambda r: r['signal_chg'] < 0,
        '信号日涨<5%': lambda r: r['signal_chg'] < 5,
        '振幅>10%': lambda r: r['signal_amp'] > 10,
        '振幅<10%': lambda r: r['signal_amp'] < 10,
        '倍数>8': lambda r: r['vol_ratio'] > 8,
        '倍数<8': lambda r: r['vol_ratio'] < 8,
        '大盘跌': lambda r: mkt.get(r['signal_date'], 0) < 0,
        '大盘涨': lambda r: mkt.get(r['signal_date'], 0) >= 0,
        '低位(pos20<0.5)': lambda r: r['pos20'] < 0.5,
        '剔除涨停开盘': lambda r: not r['limit_open'],
        '剔除一字板': lambda r: not r['one_word'],
    }
    for name, fn in filters.items():
        s = [r for r in base if fn(r)]
        if len(s) < 40:
            continue
        a = agg([r.get('eo1_h4') for r in s])
        print('  %-18s n=%-5d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
              % (name, a['n'], a['avg'], a['med'], a['win']))

    json.dump(dict(
        matrix=matrix,
        bench={str(k): v for k, v in bench.items()},
        exit_all={k: v for k, v in exit_all.items()},
        exit_gap={k: v for k, v in exit_gap.items()},
        exit_gapx={k: v for k, v in exit_gapx.items()},
    ), open(OUT + '/tools/hk_pattern/_final_summary.json', 'w'), ensure_ascii=False, default=float)
    print('\n完成')


if __name__ == '__main__':
    main()
