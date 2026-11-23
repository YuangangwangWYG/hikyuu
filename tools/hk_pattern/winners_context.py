# -*- coding: utf-8 -*-
"""补充分析：绝对换手率、大盘环境、市值、板块横截面效应。

核心问题：既然信号日 K 线形态无法区分正负收益，那什么能？
"""
import json
from collections import Counter, defaultdict

import numpy as np

BASE = '/Users/whyszsy/hikyuu'
SRC = '/tmp/hk_2026.json'
EV = BASE + '/tools/hk_pattern/_hist_dataset_clean.json'
META = '/tmp/em_stock_meta.json'
OUT = BASE + '/tools/hk_pattern/_winners_ctx.json'


def norm(c):
    c = c.upper()
    return c[2:] if c[:2] in ('SH', 'SZ', 'BJ') else c


def agg(v):
    a = np.array([x for x in v if x is not None], dtype=float)
    if len(a) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(a), avg=a.mean(), med=float(np.median(a)), win=float((a > 0).mean() * 100))


def main():
    data = json.load(open(SRC))
    meta = json.load(open(META))
    bars_map = {}
    for c, r in data.items():
        bars_map[norm(c)] = r
    rows = [r for r in json.load(open(EV)) if r['date'] < '2026-11-18' and r['date'] >= '2026-01-01']

    recs = []
    for r in rows:
        rec = bars_map.get(norm(r['code']))
        if not rec:
            continue
        fs = rec.get('float_shares')
        if not fs:
            continue
        dd = {b['date']: k for k, b in enumerate(rec['bars'])}
        i = dd.get(r['date'])
        if i is None or i + 11 >= len(rec['bars']):
            continue
        bars = rec['bars']
        # 绝对换手率（成交额/流通股本）
        turnover_pct = bars[i]['amount'] / fs * 100
        # 信号日成交额占流通市值
        m = meta.get(norm(r['code']), {})
        rec2 = dict(r)
        rec2.update(dict(
            turnover_pct=turnover_pct,
            float_mv_yi=(fs * bars[i]['close']) / 1e8,
            amount_yi=bars[i]['amount'] / 1e8,
            industry=m.get('industry', ''), name=m.get('name', ''),
            concepts=m.get('concepts', '')))
        recs.append(rec2)
    print('有效样本', len(recs))
    W2 = [r for r in recs if r['h10'] is not None and r['h10'] > 0]
    recs = [r for r in recs if r['h10'] is not None]
    print('有完整 10 日收益的样本', len(recs))

    # ---------- 1. 绝对换手率分层 ----------
    print('\n=== 1. 信号日绝对换手率（成交额/流通股本）分层 ===')
    cuts = [0, 1, 3, 6, 10, 20, 999]
    trows = []
    for a, b in zip(cuts[:-1], cuts[1:]):
        sub = [r for r in recs if a <= r['turnover_pct'] < b]
        if len(sub) < 20:
            continue
        n_pos = sum(1 for r in sub if r['h10'] > 0)
        ag = agg([r['h10'] for r in sub])
        trows.append(dict(bucket='%g~%g%%' % (a, b), n=len(sub), n_pos=n_pos,
                          pos_ratio=round(n_pos / len(sub) * 100, 1),
                          avg=round(ag['avg'], 3), med=round(ag['med'], 3),
                          win=round(ag['win'], 2)))
        print('  换手 %5.1f~%-5.1f%%  n=%-5d 正收益占比%5.1f%%  均值%+6.2f%%  中位%+6.2f%%'
              % (a, b, len(sub), n_pos / len(sub) * 100, ag['avg'], ag['med']))

    # ---------- 2. 流通市值分层 ----------
    print('\n=== 2. 流通市值分层 ===')
    mcuts = [0, 30, 60, 120, 300, 99999]
    mrows = []
    for a, b in zip(mcuts[:-1], mcuts[1:]):
        sub = [r for r in recs if a <= r['float_mv_yi'] < b]
        if len(sub) < 20:
            continue
        n_pos = sum(1 for r in sub if r['h10'] > 0)
        ag = agg([r['h10'] for r in sub])
        mrows.append(dict(bucket='%g~%g亿' % (a, b), n=len(sub), n_pos=n_pos,
                          pos_ratio=round(n_pos / len(sub) * 100, 1),
                          avg=round(ag['avg'], 3), med=round(ag['med'], 3)))
        print('  市值 %5.0f~%-6.0f亿  n=%-5d 正收益占比%5.1f%%  均值%+6.2f%%'
              % (a, b, len(sub), n_pos / len(sub) * 100, ag['avg']))

    # ---------- 3. 大盘环境（信号日全市场等权涨跌）----------
    print('\n=== 3. 信号日大盘环境分层 ===')
    day_chg = defaultdict(list)
    for r in recs:
        day_chg[r['date']].append(r['chg'])
    mkt = {d: float(np.mean(v)) for d, v in day_chg.items()}
    mkt_n = {d: len(v) for d, v in day_chg.items()}
    for r in recs:
        r['mkt'] = mkt[r['date']]
        r['mkt_n'] = mkt_n[r['date']]
    mcuts = [-99, -0.5, 0.5, 1.5, 99]
    krows = []
    for a, b in zip(mcuts[:-1], mcuts[1:]):
        sub = [r for r in recs if a <= r['mkt'] < b]
        if len(sub) < 20:
            continue
        n_pos = sum(1 for r in sub if r['h10'] > 0)
        ag = agg([r['h10'] for r in sub])
        krows.append(dict(bucket='%g~%g%%' % (a, b), n=len(sub), n_pos=n_pos,
                          pos_ratio=round(n_pos / len(sub) * 100, 1),
                          avg=round(ag['avg'], 3), med=round(ag['med'], 3)))
        print('  大盘 %6.1f~%-6.1f%%  n=%-5d 正收益占比%5.1f%%  均值%+6.2f%%  中位%+6.2f%%'
              % (a, b, len(sub), n_pos / len(sub) * 100, ag['avg'], ag['med']))

    # ---------- 4. 信号日横截面：当天买一篮子 ----------
    print('\n=== 4. 信号日横截面效应：同一天买入一篮子 ===')
    by_day = defaultdict(list)
    for r in recs:
        by_day[r['date']].append(r)
    daily = []
    for d, sub in by_day.items():
        if len(sub) < 5:
            continue
        ag = agg([r['h10'] for r in sub])
        n_pos = sum(1 for r in sub if r['h10'] > 0)
        daily.append(dict(date=d, n=len(sub), n_pos=n_pos, pos_ratio=n_pos / len(sub) * 100,
                          avg=ag['avg'], med=ag['med'], mkt=mkt.get(d, 0)))
    daily.sort(key=lambda x: -x['pos_ratio'])
    print('  正收益占比最高的 10 个信号日:')
    for d in daily[:10]:
        print('    %s  %d/%d = %5.1f%%  均值%+6.2f%%  当日大盘%+.2f%%'
              % (d['date'], d['n_pos'], d['n'], d['pos_ratio'], d['avg'], d['mkt']))
    print('  正收益占比最低的 10 个信号日:')
    for d in daily[-10:]:
        print('    %s  %d/%d = %5.1f%%  均值%+6.2f%%  当日大盘%+.2f%%'
              % (d['date'], d['n_pos'], d['n'], d['pos_ratio'], d['avg'], d['mkt']))
    # 相关性
    if len(daily) > 10:
        pr = np.array([d['pos_ratio'] for d in daily])
        mv = np.array([d['mkt'] for d in daily])
        av = np.array([d['avg'] for d in daily])
        print('  信号日大盘涨跌 与 当日正收益占比 相关系数: %.3f' % np.corrcoef(mv, pr)[0, 1])
        print('  信号日大盘涨跌 与 当日平均收益 相关系数:   %.3f' % np.corrcoef(mv, av)[0, 1])

    # ---------- 5. 行业横截面：同一天同一行业 ----------
    print('\n=== 5. 同行业聚集度（信号日的行业集中 vs 次日表现）===')
    # 对每个信号日，计算该日事件在行业上的集中度（HHI）与次日行业平均收益的关系
    conc = []
    for d, sub in by_day.items():
        if len(sub) < 6:
            continue
        ind_count = Counter(r['industry'] for r in sub)
        hhi = sum((v / len(sub)) ** 2 for v in ind_count.values())
        # 该日占比最高的行业，在后续 10 日的表现
        top_ind = ind_count.most_common(1)[0][0]
        top_sub = [r for r in sub if r['industry'] == top_ind]
        other = [r for r in sub if r['industry'] != top_ind]
        conc.append(dict(date=d, hhi=hhi, n=len(sub),
                         top_ind=top_ind, n_top=len(top_sub),
                         avg_top=agg([r['h10'] for r in top_sub])['avg'],
                         avg_other=agg([r['h10'] for r in other])['avg']))
    if len(conc) > 10:
        hh = np.array([c['hhi'] for c in conc])
        at = np.array([c['avg_top'] for c in conc])
        ao = np.array([c['avg_other'] for c in conc])
        print('  行业集中度(HHI) 与 当日最大行业后续表现 相关系数: %.3f' % np.corrcoef(hh, at)[0, 1])
        print('  行业集中度(HHI) 与 其他行业后续表现 相关系数:     %.3f' % np.corrcoef(hh, ao)[0, 1])
        print('  当日最大行业 vs 其他行业的 平均收益差: %+.2fpp' % np.mean(at - ao))
        # 集中度高/低对比
        med = np.median(hh)
        hi_c = [c for c in conc if c['hhi'] >= med]
        lo_c = [c for c in conc if c['hhi'] < med]
        print('  高集中日(HHI>=%.2f, n=%d): 最大行业均值%+.2f%%  其他行业%+.2f%%'
              % (med, len(hi_c), np.mean([c['avg_top'] for c in hi_c]), np.mean([c['avg_other'] for c in hi_c])))
        print('  低集中日(HHI< %.2f, n=%d): 最大行业均值%+.2f%%  其他行业%+.2f%%'
              % (med, len(lo_c), np.mean([c['avg_top'] for c in lo_c]), np.mean([c['avg_other'] for c in lo_c])))

    # ---------- 6. 信号日的量能趋势（连续性）----------
    print('\n=== 6. 是否连续暴增（前一日也放量）===')
    seq = []
    for r in recs:
        bars = bars_map.get(norm(r['code']))['bars']
        dd = {b['date']: k for k, b in enumerate(bars)}
        i = dd.get(r['date'])
        if i is None or i < 2:
            continue
        v = [b['volume'] for b in bars]
        r['prev_vr'] = v[i - 1] / v[i - 2] if v[i - 2] > 0 else 0
        r['cont'] = 1 if r['prev_vr'] >= 3 else 0
    for lab, fn in (('前一日也放量(>=3x)', lambda r: r.get('cont') == 1),
                    ('前一日缩量', lambda r: r.get('cont') == 0)):
        sub = [r for r in recs if fn(r)]
        n_pos = sum(1 for r in sub if r['h10'] > 0)
        ag = agg([r['h10'] for r in sub])
        print('  %-20s n=%-5d 正收益占比%5.1f%%  均值%+6.2f%%' % (lab, len(sub), n_pos / len(sub) * 100, ag['avg']))

    json.dump(dict(turnover=trows, mv=mrows, mkt=krows,
                   daily=daily, conc=conc[:0],
                   corr_mkt_pr=float(np.corrcoef(np.array([d['mkt'] for d in daily]),
                                                 np.array([d['pos_ratio'] for d in daily]))[0, 1]) if len(daily) > 10 else None,
                   corr_mkt_av=float(np.corrcoef(np.array([d['mkt'] for d in daily]),
                                                 np.array([d['avg'] for d in daily]))[0, 1]) if len(daily) > 10 else None),
              open(OUT, 'w'), ensure_ascii=False, default=float)
    print('\n完成')


if __name__ == '__main__':
    main()
