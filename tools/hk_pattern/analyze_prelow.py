# -*- coding: utf-8 -*-
"""分析「D-1 收盘破 MA20」的涨停事件后续表现，含样本外检验。"""
import json
import numpy as np

IN = '/Users/whyszsy/hikyuu/tools/hk_pattern/_prelow_bt.json'
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_prelow_stats.json'


def stats(vals):
    a = np.array([x for x in vals if x is not None], dtype=float)
    if len(a) == 0:
        return None
    return dict(n=int(len(a)), mean=round(float(a.mean()), 2),
                med=round(float(np.median(a)), 2),
                win=round(float((a > 0).mean() * 100), 1),
                gt5=round(float((a > 5).mean() * 100), 1),
                lt5=round(float((a < -5).mean() * 100), 1),
                p25=round(float(np.percentile(a, 25)), 2),
                p75=round(float(np.percentile(a, 75)), 2))


def main():
    recs = json.load(open(IN, encoding='utf-8'))
    defs = {
        '基准(全部涨停)': lambda r: True,
        'D-1破MA20': lambda r: r['dev20_pre'] < 0,
        'D-1破MA20+首板': lambda r: r['dev20_pre'] < 0 and r['n_zt10'] == 1,
        'D-1破MA20+20日位置<50%': lambda r: r['dev20_pre'] < 0 and r['pos20_pre'] < 50,
        'D-1破MA20+位置<50%+首板': lambda r: (r['dev20_pre'] < 0 and r['pos20_pre'] < 50
                                         and r['n_zt10'] == 1),
        'D-1破MA20+缩量(vr5<1.5)': lambda r: r['dev20_pre'] < 0 and (r['vr5_pre'] or 9) < 1.5,
        'D-1高位(>MA20 +15%)': lambda r: r['dev20_pre'] > 15,
    }
    periods = [('全历史', '2000-01-01', '2026-11-18'),
               ('训练2016-2021', '2016-01-01', '2021-12-31'),
               ('测试2022-2026', '2022-01-01', '2026-11-18'),
               ('2024后', '2024-01-01', '2026-11-18'),
               ('2025后', '2025-01-01', '2026-11-18'),
               ('2026年', '2026-01-01', '2026-11-18')]
    out = {}
    for name, fn in defs.items():
        out[name] = {}
        print('\n== %s' % name)
        for pname, s, e in periods:
            g = [r for r in recs if s <= r['date'] <= e and fn(r)]
            if not g:
                continue
            cells = []
            for H in (1, 3, 5, 10):
                st = stats([r['h%d' % H] for r in g])
                cells.append('%+.2f%%(%.0f%%)' % (st['mean'], st['win']))
            gap = stats([r['d1_gap'] for r in g])
            path = [stats([r['path'][t] for r in g])['mean'] for t in range(10)]
            out[name][pname] = dict(n=len(g), cells=cells,
                                    gap=gap['mean'], gap_win=gap['win'],
                                    path=[round(x, 2) for x in path])
            print('  %-14s n=%-6d 跳空%+.2f%%(高开%.0f%%) | %s' % (
                pname, len(g), gap['mean'], gap['win'], '  '.join(cells)))
            print('       路径: ' + ' '.join('%d:%+.1f' % (t + 1, path[t]) for t in range(10)))
    json.dump(out, open(OUT, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
