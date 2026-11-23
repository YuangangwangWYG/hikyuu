# -*- coding: utf-8 -*-
"""换手 5 倍突增事件中的「正收益股票」梳理与规律分析。

正收益口径（均为事后统计，用于规律挖掘，不作交易依据）：
  W1 强赢家：持有 10 日收益 >= +10%
  W2 正收益：持有 10 日收益 > 0
  L1 强亏损：持有 10 日收益 <= -10%

分析维度：
  A. 信号特征（倍数/涨跌/振幅/收盘位置/20日位置/前20日涨幅/开盘跳空）
  B. 路径特征（1/2/3/5/8/10 日收益曲线、最大回撤、最佳持有期）
  C. 行业与概念聚集
  D. 时间聚集（月份/信号日）
  E. 正负样本的可事前识别区分（信号日收盘即可知）
"""
import csv
import json
from collections import Counter, defaultdict

import numpy as np

BASE = '/Users/whyszsy/hikyuu'
SRC = '/tmp/hk_2026.json'
EV = BASE + '/tools/hk_pattern/_hist_dataset_clean.json'
META = '/tmp/em_stock_meta.json'
OUT_CSV = BASE + '/turnover5x_winners_2026.csv'
OUT_STATS = BASE + '/tools/hk_pattern/_winners_stats.json'


def agg(v):
    a = np.array([x for x in v if x is not None], dtype=float)
    if len(a) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(a), avg=a.mean(), med=float(np.median(a)), win=float((a > 0).mean() * 100))


def norm(code):
    c = code.upper()
    return c[2:] if c[:2] in ('SH', 'SZ', 'BJ') else c


def main():
    data = json.load(open(SRC))
    bars_map = {norm(c): r['bars'] for c, r in data.items()}
    meta = json.load(open(META))
    rows = [r for r in json.load(open(EV)) if r['date'] < '2026-11-18' and r['date'] >= '2026-01-01']

    # 补齐路径特征
    recs = []
    for r in rows:
        bars = bars_map.get(norm(r['code']))
        if not bars:
            continue
        dd = {b['date']: k for k, b in enumerate(bars)}
        i = dd.get(r['date'])
        if i is None or i + 11 >= len(bars):
            continue
        j = i + 1
        entry = bars[j]['open']
        path = [(bars[j + k]['close'] / entry - 1) * 100 for k in range(11)]
        # 持有期内最大回撤（相对买入价）
        peak = entry
        mdd = 0.0
        for k in range(0, 11):
            peak = max(peak, bars[j + k]['high'])
            dd_v = (bars[j + k]['low'] / peak - 1) * 100
            mdd = min(mdd, dd_v)
        # 最佳持有期（1~10 日中收益最高）
        best_h = int(np.argmax(path[1:11])) + 1
        m = meta.get(norm(r['code']), {})
        rec = dict(r)
        rec.update(dict(
            path=path, mdd=mdd, best_hold=best_h,
            best_ret=path[best_h], name=m.get('name', ''),
            industry=m.get('industry', ''), region=m.get('region', ''),
            concepts=m.get('concepts', ''), float_mv=m.get('float_mv')))
        recs.append(rec)

    print('有效样本', len(recs))
    W1 = [r for r in recs if r['h10'] is not None and r['h10'] >= 10]
    W2 = [r for r in recs if r['h10'] is not None and r['h10'] > 0]
    L1 = [r for r in recs if r['h10'] is not None and r['h10'] <= -10]
    print('强赢家(>=+10%%): %d | 正收益(>0): %d | 强亏损(<=-10%%): %d'
          % (len(W1), len(W2), len(L1)))

    # ---------- A. 信号特征对比 ----------
    feats = [
        ('换手倍数', 'vr', [5, 6, 8, 12, 99]),
        ('信号日涨跌%', 'chg', [-99, 0, 3, 7, 9.5, 99]),
        ('信号日振幅%', 'amp', [0, 5, 8, 12, 99]),
        ('信号日收盘位置', 'cpos', [0, 0.5, 0.8, 1.01]),
        ('20日区间位置', 'pos20', [0, 0.3, 0.5, 0.7, 1.01]),
        ('前20日涨幅%', 'pre20', [-99, -10, 0, 15, 999]),
        ('次日开盘跳空%', 'open_gap', [-99, -3, 0, 2, 99]),
    ]
    feat_rows = []
    print('\n=== A. 信号特征：各分档中「正收益」占比与均值 ===')
    for label, key, cuts in feats:
        print('--- %s ---' % label)
        for a, b in zip(cuts[:-1], cuts[1:]):
            sub_all = [r for r in recs if a <= r[key] < b]
            if len(sub_all) < 20:
                continue
            n_pos = sum(1 for r in sub_all if r['h10'] is not None and r['h10'] > 0)
            ra = agg([r['h10'] for r in sub_all])
            pos_ratio = n_pos / len(sub_all) * 100
            feat_rows.append(dict(feature=label, lo=a, hi=b, n_all=len(sub_all),
                                  n_pos=n_pos, pos_ratio=round(pos_ratio, 1),
                                  avg_h10=round(ra['avg'], 3),
                                  med_h10=round(ra['med'], 3),
                                  win_rate=round(ra['win'], 2)))
            print('  [%6.1f,%6.1f)  n=%-5d 正收益占比%5.1f%%  均值%+6.2f%%  中位%+6.2f%%'
                  % (a, b, len(sub_all), pos_ratio, ra['avg'], ra['med']))

    # ---------- B. 路径特征 ----------
    print('\n=== B. 路径特征 ===')
    for label, grp in (('全部', recs), ('正收益', W2), ('强赢家', W1), ('强亏损', L1)):
        print('--- %s (n=%d) ---' % (label, len(grp)))
        for H in (1, 2, 3, 5, 8, 10):
            a = agg([r['h%d' % H] for r in grp])
            print('   持%2d日 均值%+6.2f%% 中位%+6.2f%% 胜率%5.1f%%' % (H, a['avg'], a['med'], a['win']))
        mdd = agg([r['mdd'] for r in grp])
        bh = Counter(r['best_hold'] for r in grp)
        best_mode = bh.most_common(3)
        print('   持有期最大回撤 均值%+.2f%%  中位%+.2f%%   最常见最佳持有期: %s'
              % (mdd['avg'], mdd['med'], best_mode))

    # ---------- C. 行业聚集 ----------
    print('\n=== C. 行业聚集（正收益组 Top 15）===')
    ind_all = Counter(r['industry'] for r in recs)
    ind_win = Counter(r['industry'] for r in W2)
    rows_ind = []
    for ind, n in ind_win.most_common(15):
        sub = [r for r in W2 if r['industry'] == ind]
        a = agg([r['h10'] for r in sub])
        base = ind_all.get(ind, 1)
        rows_ind.append(dict(industry=ind, n_win=n, n_all=base,
                             win_ratio=round(n / base * 100, 1), avg_h10=round(a['avg'], 3)))
        print('  %-14s 正收益 %-4d / 全样本 %-5d 占比%5.1f%%  均值%+6.2f%%'
              % (ind, n, base, n / base * 100, a['avg']))

    # 概念聚集
    concept_win = Counter()
    concept_all = Counter()
    for r in recs:
        for c in (r['concepts'] or '').split(','):
            if c:
                concept_all[c] += 1
                if r['h10'] is not None and r['h10'] > 0:
                    concept_win[c] += 1
    print('\n--- 概念板块（正收益率 Top 15，需样本>=30）---')
    concept_rows = []
    for c, n in concept_win.most_common(60):
        tot = concept_all.get(c, 1)
        if tot < 30:
            continue
        ratio = n / tot * 100
        sub = [r for r in W2 if c in (r['concepts'] or '').split(',')]
        a = agg([r['h10'] for r in sub])
        concept_rows.append(dict(concept=c, n_win=n, n_all=tot, win_ratio=round(ratio, 1),
                                 avg_h10=round(a['avg'], 3)))
        print('  %-16s 正收益 %-4d / %-5d = %5.1f%%  均值%+6.2f%%' % (c, n, tot, ratio, a['avg']))

    # ---------- D. 时间聚集 ----------
    print('\n=== D. 时间聚集 ===')
    mo_all = Counter(r['date'][:7] for r in recs)
    mo_win = Counter(r['date'][:7] for r in W2)
    month_rows = []
    for m in sorted(mo_all):
        sub = [r for r in W2 if r['date'][:7] == m]
        a = agg([r['h10'] for r in sub])
        month_rows.append(dict(month=m, n_all=mo_all[m], n_win=mo_win[m],
                               win_ratio=round(mo_win[m] / mo_all[m] * 100, 1),
                               avg_h10=round(a['avg'], 3) if a['avg'] is not None else ''))
        print('  %s  正收益 %-4d / %-5d = %5.1f%%  均值%+6.2f%%'
              % (m, mo_win[m], mo_all[m], mo_win[m] / mo_all[m] * 100, a['avg'] if a['avg'] is not None else 0))
    # 信号日
    day_all = Counter(r['date'] for r in recs)
    day_win = Counter(r['date'] for r in W2)
    top_days = sorted(day_win.items(), key=lambda x: -x[1])[:10]
    print('\n  正收益最多的信号日:')
    for d, n in top_days:
        print('    %s  %d / %d' % (d, n, day_all[d]))

    # ---------- E. 可事前识别的组合筛选 ----------
    print('\n=== E. 可事前识别的组合（仅用信号日收盘已知信息）===')
    combos = {
        '前20日跌>10%': lambda r: r['pre20'] < -10,
        '前20日跌>10% 且 信号日涨<3%': lambda r: r['pre20'] < -10 and r['chg'] < 3,
        '前20日跌>10% 且 信号日跌': lambda r: r['pre20'] < -10 and r['chg'] < 0,
        '前20日跌>10% 且 振幅>=12%': lambda r: r['pre20'] < -10 and r['amp'] >= 12,
        '前20日跌>10% 且 收盘位>=0.8': lambda r: r['pre20'] < -10 and r['cpos'] >= 0.8,
        '前20日跌>10% 且 倍数>=8': lambda r: r['pre20'] < -10 and r['vr'] >= 8,
        '前20日跌>10% 且 倍数5~8': lambda r: r['pre20'] < -10 and 5 <= r['vr'] < 8,
        '前20日跌>10% 且 20日位置<0.3': lambda r: r['pre20'] < -10 and r['pos20'] < 0.3,
        '信号日跌 且 振幅>=12%': lambda r: r['chg'] < 0 and r['amp'] >= 12,
        '振幅>=12% 且 倍数>=8': lambda r: r['amp'] >= 12 and r['vr'] >= 8,
    }
    combo_rows = []
    for nm, fn in combos.items():
        sub = [r for r in recs if fn(r)]
        if len(sub) < 25:
            continue
        a = agg([r['h10'] for r in sub])
        n_pos = sum(1 for r in sub if r['h10'] is not None and r['h10'] > 0)
        combo_rows.append(dict(rule=nm, n=len(sub), avg_h10=round(a['avg'], 3),
                               win_rate=round(a['win'], 2), median_h10=round(a['med'], 3),
                               n_pos=n_pos, pos_ratio=round(n_pos / len(sub) * 100, 1)))
        print('  %-34s n=%-5d 均值%+6.2f%% 胜率%5.1f%%  中位%+6.2f%%  正收益占比%5.1f%%'
              % (nm, len(sub), a['avg'], a['win'], a['med'], n_pos / len(sub) * 100))

    # ---------- F. 正收益组的「共同点」画像 ----------
    print('\n=== F. 正收益组 vs 全样本：特征均值对比 ===')
    compare = [('换手倍数', 'vr'), ('信号日涨跌%', 'chg'), ('信号日振幅%', 'amp'),
               ('信号日收盘位置', 'cpos'), ('20日区间位置', 'pos20'),
               ('前20日涨幅%', 'pre20'), ('次日开盘跳空%', 'open_gap'),
               ('持有期最大回撤%', 'mdd'), ('流通市值(亿)', '_mv')]
    profile_rows = []
    for label, key in compare:
        if key == '_mv':
            av = [r['float_mv'] / 1e8 for r in recs if r.get('float_mv')]
            aw = [r['float_mv'] / 1e8 for r in W2 if r.get('float_mv')]
            am = np.median(av)
            wm = np.median(aw)
        else:
            av = [r[key] for r in recs if r.get(key) is not None]
            aw = [r[key] for r in W2 if r.get(key) is not None]
            am = np.mean(av)
            wm = np.mean(aw)
        profile_rows.append(dict(feature=label, mean_all=round(float(am), 3),
                                 mean_win=round(float(wm), 3),
                                 diff=round(float(wm - am), 3)))
        print('  %-16s 全样本均值%+8.2f   正收益组均值%+8.2f   差%+7.2f' % (label, am, wm, wm - am))

    # ---------- 输出正收益清单 CSV ----------
    winners = sorted(W2, key=lambda r: -(r['h10'] or 0))
    cols = ['code', 'name', 'industry', 'region', 'signal_date', 'vol_ratio', 'sig_chg',
            'sig_amp', 'sig_close', 'cpos', 'pos20', 'pre20', 'open_gap',
            'h1', 'h2', 'h3', 'h5', 'h8', 'h10', 'best_hold', 'best_ret', 'mdd',
            'limit_open', 'one_word', 'float_mv', 'concepts']
    with open(OUT_CSV, 'w', newline='', encoding='utf-8-sig') as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction='ignore')
        w.writeheader()
        for r in winners:
            rec = dict(code=r['code'], name=r['name'], industry=r['industry'], region=r['region'],
                       signal_date=r['date'], vol_ratio=round(r['vr'], 3), sig_chg=round(r['chg'], 2),
                       sig_amp=round(r['amp'], 2), sig_close=r['close'], cpos=round(r['cpos'], 3),
                       pos20=round(r['pos20'], 3), pre20=round(r['pre20'], 2),
                       open_gap=round(r['open_gap'], 2),
                       h1=round(r['h1'], 3) if r.get('h1') is not None else '',
                       h2=round(r['h2'], 3) if r.get('h2') is not None else '',
                       h3=round(r['h3'], 3) if r.get('h3') is not None else '',
                       h5=round(r['h5'], 3) if r.get('h5') is not None else '',
                       h8=round(r['h8'], 3) if r.get('h8') is not None else '',
                       h10=round(r['h10'], 3) if r.get('h10') is not None else '',
                       best_hold=r['best_hold'], best_ret=round(r['best_ret'], 3),
                       mdd=round(r['mdd'], 2), limit_open=r['limit_open'],
                       one_word=r['one_word'], float_mv=r['float_mv'], concepts=r['concepts'])
            w.writerow(rec)
    print('\n已写出', OUT_CSV, len(winners))

    json.dump(dict(
        n_all=len(recs), n_w1=len(W1), n_w2=len(W2), n_l1=len(L1),
        feat=feat_rows, ind=rows_ind, concept=concept_rows, month=month_rows,
        combo=combo_rows, profile=profile_rows,
        path={lab: {H: agg([r['h%d' % H] for r in grp]) for H in (1, 2, 3, 5, 8, 10)}
              for lab, grp in (('all', recs), ('win', W2), ('w1', W1), ('loss', L1))},
        mdd={lab: agg([r['mdd'] for r in grp]) for lab, grp in
             (('all', recs), ('win', W2), ('w1', W1), ('loss', L1))},
        best_hold={lab: dict(Counter(r['best_hold'] for r in grp)) for lab, grp in
                   (('all', recs), ('win', W2), ('w1', W1), ('loss', L1))},
        day_top=[[d, n, day_all[d]] for d, n in top_days],
    ), open(OUT_STATS, 'w'), ensure_ascii=False, default=float)
    print('统计已保存')


if __name__ == '__main__':
    main()
