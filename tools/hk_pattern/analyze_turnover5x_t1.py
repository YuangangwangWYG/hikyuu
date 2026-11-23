# -*- coding: utf-8 -*-
"""严格 T+1 可执行口径下的分析 + 更细的分层搜索。"""
import json
from collections import defaultdict

import numpy as np

SRC = '/tmp/hk_2026.json'
EV = '/Users/whyszsy/hikyuu/tools/hk_pattern/_turnover5x_events.json'
ENTRY_OFFSETS = [1, 2, 3, 4, 5, 6, 7, 8, 10]
HOLD_DAYS = list(range(1, 13))
ENTRY_LABEL = {o: ('信号次日' if o == 1 else '信号后第%d日' % o) for o in ENTRY_OFFSETS}


def agg(vals):
    v = np.array([x for x in vals if x is not None], dtype=float)
    if len(v) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(v), avg=v.mean(), med=float(np.median(v)),
                win=float((v > 0).mean() * 100))


def main():
    ev = json.load(open(EV))
    data = json.load(open(SRC))
    bars_map = {code: rec['bars'] for code, rec in data.items()}

    # 补充字段：信号前的位置、跳空、连续暴增次数
    for r in ev:
        bars = bars_map.get(r['code'])
        if not bars:
            continue
        dd = {b['date']: k for k, b in enumerate(bars)}
        i = dd.get(r['signal_date'])
        if i is None:
            continue
        r['i'] = i
        c = np.array([b['close'] for b in bars])
        v = np.array([b['volume'] for b in bars])
        h = np.array([b['high'] for b in bars])
        lo = np.array([b['low'] for b in bars])
        # 信号前 20 日位置
        if i >= 20:
            w_lo = lo[i - 20:i + 1].min()
            w_hi = h[i - 20:i + 1].max()
            r['pos20'] = (c[i] - w_lo) / (w_hi - w_lo) if w_hi > w_lo else 0.5
            r['pre20'] = (c[i] / c[i - 20] - 1) * 100
        else:
            r['pos20'] = 0.5
            r['pre20'] = 0.0
        # 次日跳空
        r['gap'] = (c[i + 1] / c[i] - 1) * 100 if i + 1 < len(c) else None
        # 连续暴增天数
        cnt = 1
        k = i
        while k >= 1 and v[k] / v[k - 1] >= 5.0:
            cnt += 1
            k -= 1
        r['consec'] = cnt
        # 信号日成交额占流通市值
        fs = None
        r['turnover_pct'] = None
    print('补充字段完成')

    # ---------- 1) 严格 T+1 矩阵 ----------
    print('\n=== 严格 T+1 可执行口径（开盘买入，卖出日 ≥ 买入日+1）===')
    print('%-10s' % '持有', ''.join('%13s' % ENTRY_LABEL[o] for o in ENTRY_OFFSETS))
    best = []
    for hold in HOLD_DAYS:
        line = '%-10s' % ('%d日' % hold)
        for off in ENTRY_OFFSETS:
            a = agg([r.get('eo%d_h%d' % (off, hold + 1)) for r in ev])
            if a['avg'] is None:
                line += '%13s' % '—'
                continue
            line += '%13s' % ('%+.2f/%.0f%%' % (a['avg'], a['win']))
            best.append((a['avg'], off, hold, a['n'], a['win'], a['med']))
        print(line)
    print('\n可执行组合 Top 8:')
    for b in sorted(best, key=lambda x: -(x[0] if x[0] is not None else -999))[:8]:
        print('  %s 买入 / 持有%d日  n=%-5d 均值%+.2f%%  中位%+.2f%%  胜率%.1f%%'
              % (ENTRY_LABEL[b[1]], b[2], b[3], b[0], b[5], b[4]))

    # ---------- 2) 分层搜索 ----------
    day_mkt = {}
    for r in ev:
        day_mkt.setdefault(r['signal_date'], []).append(r['signal_chg'])
    mkt = {d: float(np.mean(v)) for d, v in day_mkt.items()}
    for r in ev:
        r['mkt'] = mkt.get(r['signal_date'], 0.0)

    conds = {
        '基准(全部)': lambda r: True,
        '信号日跌': lambda r: r['signal_chg'] < 0,
        '信号日0~3%': lambda r: 0 <= r['signal_chg'] < 3,
        '信号日3~7%': lambda r: 3 <= r['signal_chg'] < 7,
        '信号日7~9.5%': lambda r: 7 <= r['signal_chg'] < 9.5,
        '信号日涨停': lambda r: r['signal_chg'] >= 9.5,
        '放量滞涨(涨<3%)': lambda r: r['signal_chg'] < 3,
        '振幅<6%': lambda r: r['signal_amp'] < 6,
        '振幅6~10%': lambda r: 6 <= r['signal_amp'] < 10,
        '振幅>10%': lambda r: r['signal_amp'] > 10,
        '倍数5~6': lambda r: r['vol_ratio'] < 6,
        '倍数6~10': lambda r: 6 <= r['vol_ratio'] < 10,
        '倍数>10': lambda r: r['vol_ratio'] >= 10,
        '起点低位(pos20<0.4)': lambda r: r['pos20'] < 0.4,
        '起点中高位(pos20>0.6)': lambda r: r['pos20'] > 0.6,
        '前20日跌>15%': lambda r: r['pre20'] < -15,
        '前20日涨>15%': lambda r: r['pre20'] > 15,
        '连续暴增>=2日': lambda r: r['consec'] >= 2,
        '单日暴增(首次)': lambda r: r['consec'] == 1,
        '大盘跌': lambda r: r['mkt'] < 0,
        '大盘涨': lambda r: r['mkt'] > 0,
    }
    print('\n=== 分层（次日开盘买入 / 持有3日收盘卖）===')
    print('%-22s %-7s %-9s %-9s %-8s' % ('条件', 'n', '均值%', '中位%', '胜率%'))
    for name, fn in conds.items():
        sub = [r for r in ev if fn(r)]
        if len(sub) < 40:
            continue
        a = agg([r.get('eo1_h4') for r in sub])
        if a['avg'] is None:
            continue
        print('%-22s %-7d %+9.2f %+9.2f %8.1f' % (name, a['n'], a['avg'], a['med'], a['win']))

    # ---------- 3) 二维组合搜索 ----------
    print('\n=== 二维组合搜索（次日开盘买入 / 持有1~6日）===')
    feats = {
        '跌': lambda r: r['signal_chg'] < 0,
        '涨': lambda r: r['signal_chg'] >= 0,
        '低振幅': lambda r: r['signal_amp'] < 8,
        '高振幅': lambda r: r['signal_amp'] >= 8,
        '大盘跌': lambda r: r['mkt'] < 0,
        '大盘涨': lambda r: r['mkt'] >= 0,
        '低位': lambda r: r['pos20'] < 0.5,
        '高位': lambda r: r['pos20'] >= 0.5,
        '倍数<8': lambda r: r['vol_ratio'] < 8,
        '倍数>=8': lambda r: r['vol_ratio'] >= 8,
    }
    names = list(feats.keys())
    results = []
    for i1 in range(len(names)):
        for i2 in range(i1 + 1, len(names)):
            n1, n2 = names[i1], names[i2]
            f1, f2 = feats[n1], feats[n2]
            sub = [r for r in ev if f1(r) and f2(r)]
            if len(sub) < 60:
                continue
            for hold in (2, 3, 4, 5, 6):
                a = agg([r.get('eo1_h%d' % (hold + 1)) for r in sub])
                if a['avg'] is None:
                    continue
                results.append((a['avg'], n1 + '&' + n2, hold, a['n'], a['win'], a['med']))
    print('%-30s %-8s %-7s %-9s %-8s' % ('组合', '持有', 'n', '均值%', '胜率%'))
    for r in sorted(results, key=lambda x: -x[0])[:15]:
        print('%-30s %-8d %-7d %+9.2f %8.1f' % (r[1], r[2], r[3], r[0], r[4]))

    # ---------- 4) 跳空影响 ----------
    print('\n=== 按次日跳空幅度分层（次日开盘买入/持有3日）===')
    for lo_, hi_ in [(-99, -3), (-3, 0), (0, 3), (3, 6), (6, 99)]:
        sub = [r for r in ev if r.get('gap') is not None and lo_ <= r['gap'] < hi_]
        if len(sub) < 40:
            continue
        a = agg([r.get('eo1_h4') for r in sub])
        lab = {-99: '跳空<-3%', -3: '-3~0%', 0: '0~3%', 3: '3~6%', 6: '>6%'}
        print('  %-12s n=%-5d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
              % (lab[lo_], a['n'], a['avg'], a['med'], a['win']))

    json.dump(ev, open('/Users/whyszsy/hikyuu/tools/hk_pattern/_turnover5x_events_enriched.json', 'w'), ensure_ascii=False)


if __name__ == '__main__':
    main()
