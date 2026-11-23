# -*- coding: utf-8 -*-
"""为低位因子筛出的候选标的匹配历史同型样本表现，输出排序。

同型定义（与 11-19 报告一致）：(板数档, 板型, MA20偏离档, 20日位置档) 四维匹配，
取 2025-01 之后的样本为主，同时给出全历史与 2024 后口径。
"""
import json
import numpy as np

BT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_bt.json'
POOL = '/Users/whyszsy/hikyuu/tools/hk_pattern/_pool_now.json'
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_low_pos_screen.json'
HOLDS = (1, 2, 3, 5, 10)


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


def zt_bucket(v):
    return 1 if v <= 1 else (2 if v == 2 else 3)


def ma_bucket(v):
    return 0 if v < 0 else (1 if v <= 15 else 2)


def pos_bucket(v):
    return 0 if v < 50 else (1 if v < 99 else 2)


def main():
    recs = json.load(open(BT, encoding='utf-8'))
    pool = json.load(open(POOL, encoding='utf-8'))
    recent = [r for r in recs if r['date'] >= '2025-01-01']
    y24 = [r for r in recs if r['date'] >= '2024-01-01']

    out = {}
    for date, rows in pool.items():
        res = []
        for r in rows:
            if r['dev20'] >= 0:
                continue
            # 历史同型
            kz, km, kp = zt_bucket(r['n_zt10']), ma_bucket(r['dev20']), pos_bucket(r['pos20'])

            def m(p):
                return [x for x in p if zt_bucket(x['n_zt10']) == kz and x['one_word'] == r['one_word']
                        and ma_bucket(x['days_from_ma20']) == km and pos_bucket(x['pos20']) == kp]
            grp = {}
            for gname, g in [('同型(2025后)', m(recent)), ('同型(2024后)', m(y24)),
                             ('同型(全历史)', m(recs)),
                             ('低位组(2025后)', [x for x in recent if x['days_from_ma20'] < 0]),
                             ('基准(2025后)', recent)]:
                if not g:
                    continue
                gs = {('h%d' % H): stats([x['h%d' % H] for x in g]) for H in HOLDS}
                gs['d1_gap'] = stats([x['d1_gap'] for x in g])
                gs['d1_oc'] = stats([x['d1_oc'] for x in g])
                gs['path'] = [stats([x['path'][t] for x in g])['mean'] for t in range(10)]
                grp[gname] = gs
            e = dict(r)
            e['groups'] = grp
            res.append(e)
        out[date] = res
        print('\n=== %s 低位候选 %d 只' % (date, len(res)))
        for e in res:
            g = e['groups'].get('同型(2025后)') or e['groups'].get('基准(2025后)')
            b = e['groups'].get('基准(2025后)')
            print('  %-6s %-6s dev20=%-7.2f pos20=%-5.1f vr5=%-5.1f 换手%-6s | 同型n=%-5s 1日%-7s 3日%-7s 10日%-7s(胜%s%%) | 基准10日%s' % (
                e['code'], e['name'], e['dev20'], e['pos20'], e['vr5'],
                ('%.1f%%' % e['turnover']) if e.get('turnover') else '-',
                g['h1']['n'], '%+.2f%%' % g['h1']['mean'], '%+.2f%%' % g['h3']['mean'],
                '%+.2f%%' % g['h10']['mean'], '%.0f' % g['h10']['win'],
                '%+.2f%%' % b['h10']['mean']))
    json.dump(out, open(OUT, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
