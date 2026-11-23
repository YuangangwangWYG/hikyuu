# -*- coding: utf-8 -*-
"""最终版退出指标评估（严格无前视口径，D1 开盘买入），并输出 CSV。"""
import csv
import json
from collections import defaultdict

import numpy as np
import hikyuu as hku

DS = '/Users/whyszsy/hikyuu/tools/hk_pattern/_hist_dataset_clean.json'
OUT = '/Users/whyszsy/hikyuu'
RULES = {
    '全部事件': lambda r: True,
    'R1 前20日跌>10%': lambda r: r['pre20'] < -10,
    'R2 振幅>=12%+前20日跌>10%': lambda r: r['amp'] >= 12 and r['pre20'] < -10,
}
NAMES = {'fixed10': '固定持有10日', 'tp8': '止盈+8%', 'sl5': '止损-5%',
         'trail5': '移动止盈(高点回撤5%)', 'ma5': '跌破5日均线',
         'volshrink': '量能萎缩(<60%均量)', 'tp_sl': '止盈8%/止损5%组合'}


def agg(v):
    a = np.array([x for x in v if x is not None], dtype=float)
    if len(a) == 0:
        return None
    return dict(n=len(a), avg=a.mean(), med=float(np.median(a)), win=float((a > 0).mean() * 100))


def main():
    rows = json.load(open(DS))
    rows = [r for r in rows if r['date'] < '2026-11-18']
    y26 = [r for r in rows if r['date'] >= '2026-01-01']

    hku.load_hikyuu()
    sm = hku.StockManager.instance()
    need = sorted(set(r['code'] for r in rows))
    cache = {}
    for code in need:
        st = sm.get_stock(code)
        if st is None:
            continue
        try:
            k = st.get_kdata(hku.Query(hku.Datetime(20150101), hku.Datetime(20261118), 'DAY',
                                       hku.Query.NO_RECOVER))
        except Exception:
            continue
        if len(k) < 60:
            continue
        a = k.to_np()
        cache[code] = dict(o=a['open'].astype(float), c=a['close'].astype(float),
                           h=a['high'].astype(float), lo=a['low'].astype(float),
                           v=a['volume'].astype(float),
                           dt=[str(x)[:10] for x in a['datetime']])

    def evaluate(sub, label, window=10):
        acc = defaultdict(list)
        hit = defaultdict(int)
        for r in sub:
            d = cache.get(r['code'])
            if not d:
                continue
            try:
                i = d['dt'].index(r['date'])
            except ValueError:
                continue
            j = i + 1
            n = len(d['c'])
            if j + 1 >= n:
                continue
            c, h, lo, v = d['c'], d['h'], d['lo'], d['v']
            entry = d['o'][j]
            end = min(j + window, n - 1)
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
                if kk is not None:
                    hit[key] += 1
        out = []
        for key in ['fixed10', 'tp8', 'sl5', 'trail5', 'ma5', 'volshrink', 'tp_sl']:
            a = agg(acc[key])
            out.append(dict(sample=label, rule=key, rule_name=NAMES[key], n=a['n'],
                            avg_ret=round(a['avg'], 3), median_ret=round(a['med'], 3),
                            win_rate=round(a['win'], 2),
                            hit_rate=round(hit[key] / max(1, len(acc[key])) * 100, 2)))
        return out

    all_rows = []
    all_rows += evaluate(rows, '全历史全部事件')
    all_rows += evaluate(y26, '2026年内全部事件')
    for nm, fn in RULES.items():
        if nm == '全部事件':
            continue
        all_rows += evaluate([r for r in rows if fn(r)], '全历史 ' + nm)
        all_rows += evaluate([r for r in y26 if fn(r)], '2026年内 ' + nm)

    with open(OUT + '/turnover5x_exit_rules_final.csv', 'w', newline='', encoding='utf-8-sig') as fh:
        w = csv.DictWriter(fh, fieldnames=list(all_rows[0].keys()))
        w.writeheader()
        w.writerows(all_rows)
    for r in all_rows:
        print('%-28s %-20s n=%-6d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%  触发率%5.1f%%'
              % (r['sample'], r['rule_name'], r['n'], r['avg_ret'], r['median_ret'],
                 r['win_rate'], r['hit_rate']))
    json.dump(all_rows, open(OUT + '/tools/hk_pattern/_exit_final.json', 'w'))


if __name__ == '__main__':
    main()
