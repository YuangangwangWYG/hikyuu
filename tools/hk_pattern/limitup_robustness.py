# -*- coding: utf-8 -*-
"""关键因子（低位/破MA20/20日位置低）的分年稳健性检验，避免过拟合结论。"""
import json
import numpy as np

IN = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_bt.json'
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_robust.json'


def stats(vals):
    a = np.array([x for x in vals if x is not None], dtype=float)
    if len(a) == 0:
        return None
    return dict(n=int(len(a)), mean=round(float(a.mean()), 2),
                win=round(float((a > 0).mean() * 100), 1))


def main():
    recs = json.load(open(IN, encoding='utf-8'))
    defs = {
        '基准(全部涨停)': lambda r: True,
        '低位(破MA20)': lambda r: r['days_from_ma20'] < 0,
        '破MA20+首板': lambda r: r['days_from_ma20'] < 0 and r['n_zt10'] == 1,
        '20日位置<50%': lambda r: r['pos20'] < 50,
        '20日位置<50%+首板': lambda r: r['pos20'] < 50 and r['n_zt10'] == 1,
        '20日位置<50%+破MA20': lambda r: r['pos20'] < 50 and r['days_from_ma20'] < 0,
        '高位(偏离MA20>15%)': lambda r: r['days_from_ma20'] > 15,
    }
    out = {}
    print('%-22s %-8s %s' % ('分组', '区间', '持1日 / 持3日 / 持5日 / 持10日 (胜率)'))
    for name, fn in defs.items():
        out[name] = {}
        periods = [('全历史', '2000-01-01', '2026-11-18'),
                   ('训练2016-2021', '2016-01-01', '2021-12-31'),
                   ('测试2022-2026', '2022-01-01', '2026-11-18'),
                   ('2024后', '2024-01-01', '2026-11-18'),
                   ('2025后', '2025-01-01', '2026-11-18'),
                   ('2026年', '2026-01-01', '2026-11-18')]
        for pname, s, e in periods:
            g = [r for r in recs if s <= r['date'] <= e and fn(r)]
            if not g:
                continue
            cells = []
            for H in (1, 3, 5, 10):
                st = stats([r['h%d' % H] for r in g])
                cells.append('%+.2f%%(%.0f%%)' % (st['mean'], st['win']) if st else '-')
            out[name][pname] = dict(n=len(g), cells=cells)
            print('%-22s %-14s n=%-6d %s' % (name, pname, len(g), '  '.join(cells)))
        print()
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('written', OUT)


if __name__ == '__main__':
    main()
