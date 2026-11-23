# -*- coding: utf-8 -*-
"""清洗全历史数据集：剔除除权/价格跳变导致的失真样本。

hikyuu 本地日线为不复权价，遇到送转股会出现 >35% 的价格跳变，
这些样本的收益率不可信，需剔除。
"""
import json
import numpy as np

DS = '/Users/whyszsy/hikyuu/tools/hk_pattern/_hist_dataset.json'
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_hist_dataset_clean.json'


def main():
    rows = json.load(open(DS))
    print('原始事件', len(rows))
    bad = []
    for r in rows:
        # 跳空超过 ±35% 或持有期收益超过 ±100% 的都视为数据异常
        if abs(r['open_gap']) > 35:
            bad.append((r, 'gap'))
            continue
        for H in (1, 2, 3, 5, 8, 10):
            v = r.get('h%d' % H)
            if v is not None and abs(v) > 100:
                bad.append((r, 'ret'))
                break
    # 北交所（BJ）流动性差、价格剧烈跳变，2021-11 之前无涨跌停，全部剔除
    bj = [r for r in rows if r['code'].startswith('BJ')]
    bad_ids = {id(b[0]) for b in bad}
    for r in bj:
        if id(r) not in bad_ids:
            bad.append((r, 'bj'))
    clean = [r for r in rows if id(r) not in {id(b[0]) for b in bad}]
    print('剔除异常', len(bad), '（其中北交所 %d）' % len(bj), '剩余', len(clean))
    from collections import Counter
    print('异常年份分布', Counter(b[0]['date'][:4] for b in bad))

    def agg(v):
        a = np.array([x for x in v if x is not None], dtype=float)
        return (len(a), a.mean() * 100, np.median(a) * 100, (a > 0).mean() * 100) if len(a) else (0, 0, 0, 0)

    from collections import defaultdict
    print('\n=== 清洗后：裸信号跨年度（D1 开盘买入）===')
    yr = defaultdict(list)
    for r in clean:
        yr[r['date'][:4]].append(r)
    for y in sorted(yr):
        s = yr[y]
        o = agg([r['h3'] for r in s])
        f = agg([r['h10'] for r in s])
        print('  %s n=%-6d 持3日 %+6.2f%%/%5.1f%%   持10日 %+6.2f%%/%5.1f%%'
              % (y, len(s), o[1], o[3], f[1], f[3]))
    print('\n=== 清洗后：全部 ===')
    for H in (1, 2, 3, 5, 8, 10):
        a = agg([r.get('h%d' % H) for r in clean])
        print('  持%2d日 均值%+6.2f%% 中位%+6.2f%% 胜率%5.1f%% (n=%d)' % (H, a[1], a[2], a[3], a[0]))

    json.dump(clean, open(OUT, 'w'))
    print('\n已写出', OUT)


if __name__ == '__main__':
    main()
