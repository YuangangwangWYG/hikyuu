# -*- coding: utf-8 -*-
"""输出最终 CSV：介入矩阵 / 分层 / 规则表 / 事件明细（2026年内）。"""
import csv
import json

import numpy as np

DS = '/Users/whyszsy/hikyuu/tools/hk_pattern/_hist_dataset_clean.json'
SRC = '/tmp/hk_2026.json'
OUT = '/Users/whyszsy/hikyuu'
HOLDS = (1, 2, 3, 5, 8, 10)
OFFSETS = (1, 2, 3, 4, 5, 6, 8, 10)
RULES = {
    'R1 前20日跌>10%': lambda r: r['pre20'] < -10,
    'R2 振幅>=12%+前20日跌>10%': lambda r: r['amp'] >= 12 and r['pre20'] < -10,
    'R3 收盘位>=0.8+前20日跌>10%': lambda r: r['cpos'] >= 0.8 and r['pre20'] < -10,
    'R4 信号日涨0~3%+前20日跌>10%': lambda r: 0 <= r['chg'] < 3 and r['pre20'] < -10,
    'R5 倍数>=8+前20日跌>10%': lambda r: r['vr'] >= 8 and r['pre20'] < -10,
}
BENCH = {1: (0.20, 48.8), 2: (0.25, 48.9), 3: (0.31, 49.0),
         5: (0.43, 49.0), 8: (0.59, 49.1), 10: (0.70, 49.0)}


def agg(v):
    a = np.array([x for x in v if x is not None], dtype=float)
    if len(a) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(a), avg=a.mean(), med=float(np.median(a)), win=float((a > 0).mean() * 100))


def main():
    rows = json.load(open(DS))
    rows = [r for r in rows if r['date'] < '2026-11-18']
    y26 = [r for r in rows if r['date'] >= '2026-01-01']
    data = json.load(open(SRC))
    bars_map = {c: r['bars'] for c, r in data.items()}
    meta = json.load(open('/tmp/em_stock_meta.json'))

    def norm(code):
        """全历史数据集用 SH600000/SZ000001/BJ920xxx 格式，本地 2026 数据用 6 位纯代码"""
        c = code.upper()
        if c[:2] in ('SH', 'SZ', 'BJ'):
            return c[2:]
        return c

    bars_map = {norm(c): v for c, v in bars_map.items()}

    # 1) 介入时点 × 持有期（2026年内，裸信号）
    mat = []
    for off in OFFSETS:
        for H in HOLDS:
            vals = []
            for r in y26:
                bars = bars_map.get(norm(r['code']))
                if not bars:
                    continue
                dd = {b['date']: k for k, b in enumerate(bars)}
                i = dd.get(r['date'])
                if i is None:
                    continue
                j = i + off
                if j + H >= len(bars):
                    continue
                vals.append((bars[j + H]['close'] / bars[j]['open'] - 1) * 100)
            a = agg(vals)
            mat.append(dict(entry_offset=off, entry_label='信号后第%d日' % off, hold_days=H,
                            n=a['n'], avg_ret=round(a['avg'], 3) if a['avg'] is not None else '',
                            median_ret=round(a['med'], 3) if a['med'] is not None else '',
                            win_rate=round(a['win'], 2) if a['win'] is not None else ''))
    with open(OUT + '/turnover5x_entry_matrix_2026.csv', 'w', newline='', encoding='utf-8-sig') as fh:
        w = csv.DictWriter(fh, fieldnames=list(mat[0].keys()))
        w.writeheader()
        w.writerows(mat)
    # 2) 规则表现表（多口径）
    rule_rows = []
    for nm, fn in RULES.items():
        for H in (1, 2, 3, 5, 8, 10):
            cells = {}
            for lab, sub in (('y2026', y26), ('all_hist', rows),
                             ('train_2015_2021', [r for r in rows if r['date'] <= '2021-12-31']),
                             ('test_2022_2026', [r for r in rows if r['date'] > '2021-12-31'])):
                a = agg([r.get('h%d' % H) for r in sub if fn(r)])
                cells[lab] = a
            b = BENCH[H]
            rule_rows.append(dict(
                rule=nm, hold_days=H,
                n_2026=cells['y2026']['n'], avg_2026=round(
                    cells['y2026']['avg'], 3) if cells['y2026']['avg'] is not None else '',
                win_2026=round(cells['y2026']['win'], 2) if cells['y2026']['win'] is not None else '',
                n_all=cells['all_hist']['n'], avg_all=round(
                    cells['all_hist']['avg'], 3) if cells['all_hist']['avg'] is not None else '',
                win_all=round(cells['all_hist']['win'], 2) if cells['all_hist']['win'] is not None else '',
                avg_train=round(cells['train_2015_2021']['avg'],
                                3) if cells['train_2015_2021']['avg'] is not None else '',
                win_train=round(cells['train_2015_2021']['win'],
                                2) if cells['train_2015_2021']['win'] is not None else '',
                avg_test=round(cells['test_2022_2026']['avg'], 3) if cells['test_2022_2026']['avg'] is not None else '',
                win_test=round(cells['test_2022_2026']['win'], 2) if cells['test_2022_2026']['win'] is not None else '',
                avg_bench=b[0], win_bench=b[1]))
    with open(OUT + '/turnover5x_rules_2026.csv', 'w', newline='', encoding='utf-8-sig') as fh:
        w = csv.DictWriter(fh, fieldnames=list(rule_rows[0].keys()))
        w.writeheader()
        w.writerows(rule_rows)

    # 3) 2026 年内事件明细
    ev_rows = []
    for r in y26:
        m = meta.get(norm(r['code']), {})
        row = dict(code=r['code'], name=m.get('name', ''), industry=m.get('industry', ''),
                   region=m.get('region', ''), concepts=m.get('concepts', ''),
                   signal_date=r['date'], vol_ratio=round(r['vr'], 3),
                   sig_chg=round(r['chg'], 2), sig_amp=round(r['amp'], 2),
                   sig_close=r['close'], cpos=round(r['cpos'], 3),
                   pos20=round(r['pos20'], 3), pre20=round(r['pre20'], 2),
                   open_gap=round(r['open_gap'], 2),
                   limit_open=r['limit_open'], one_word=r['one_word'])
        for H in HOLDS:
            row['h%d' % H] = round(r['h%d' % H], 3) if r.get('h%d' % H) is not None else ''
        row['R1'] = 1 if RULES['R1 前20日跌>10%'](r) else 0
        row['R2'] = 1 if RULES['R2 振幅>=12%+前20日跌>10%'](r) else 0
        ev_rows.append(row)
    with open(OUT + '/turnover5x_events_2026_final.csv', 'w', newline='', encoding='utf-8-sig') as fh:
        w = csv.DictWriter(fh, fieldnames=list(ev_rows[0].keys()))
        w.writeheader()
        w.writerows(ev_rows)
    print('已写出 3 个 CSV：entry_matrix(%d) rules(%d) events(%d)'
          % (len(mat), len(rule_rows), len(ev_rows)))


if __name__ == '__main__':
    main()
