# -*- coding: utf-8 -*-
"""曼卡龙(300945) 自身历史回测（新浪日线，本地 hikyuu 数据缺失 11-18~11-20）。

样本：2021-02-10 上市至今所有「涨幅>=10%」的交易日，统计 D1 开盘买入后的表现。
输出: /Users/whyszsy/hikyuu/tools/hk_pattern/_300945_own.json
"""
import json
import requests

HS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_300945_own.json'
HOLDS = (1, 2, 3, 5, 10, 15, 20)


def stats(vals):
    a = [x for x in vals if x is not None]
    if not a:
        return None
    a = sorted(a)
    n = len(a)
    return dict(n=n, mean=round(sum(a) / n, 2), med=round(a[n // 2], 2),
                win=round(100 * sum(1 for x in a if x > 0) / n, 1),
                gt5=round(100 * sum(1 for x in a if x > 5) / n, 1),
                lt5=round(100 * sum(1 for x in a if x < -5) / n, 1),
                p25=round(a[n // 4], 2), p75=round(a[n * 3 // 4], 2))


def main():
    d = requests.get('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                     'CN_MarketData.getKLineData?symbol=sz300945&scale=240&ma=no&datalen=1200',
                     timeout=15, headers=HS).json()
    rows = [dict(date=x['day'], open=float(x['open']), close=float(x['close']),
                 high=float(x['high']), low=float(x['low']), vol=float(x['volume']) / 100.0)
            for x in d]
    print('日线 %d 条 %s ~ %s' % (len(rows), rows[0]['date'], rows[-1]['date']))

    recs = []
    for i in range(1, len(rows) - 21):
        c = rows[i]['close']
        pc = rows[i - 1]['close']
        if c / pc - 1 < 0.10:
            continue
        j = i + 1
        lim = round(pc * 1.2 + 1e-9, 2)
        ma20 = sum(x['close'] for x in rows[i - 19:i + 1]) / 20
        pre3 = (c / rows[i - 3]['close'] - 1) * 100
        hi20 = max(x['high'] for x in rows[i - 19:i + 1])
        lo20 = min(x['low'] for x in rows[i - 19:i + 1])
        v5 = sum(x['vol'] for x in rows[i - 4:i + 1]) / 5
        r = dict(date=rows[i]['date'], chg=round((c / pc - 1) * 100, 2),
                 seal=bool(c >= lim - 0.005),
                 touched=bool(rows[i]['high'] >= lim - 0.005),
                 vr5=round(rows[i]['vol'] / v5, 2) if v5 else 0,
                 up_shadow=round((rows[i]['high'] - c) / pc * 100, 2),
                 amp=round((rows[i]['high'] - rows[i]['low']) / pc * 100, 2),
                 pre3=round(pre3, 2),
                 dev20=round((c / ma20 - 1) * 100, 2),
                 pos20=round((c - lo20) / (hi20 - lo20) * 100, 1) if hi20 > lo20 else 50.0,
                 close=c, limit=lim)
        for H in HOLDS:
            k2 = j + H
            r['h%d' % H] = round((rows[k2]['close'] / rows[j]['open'] - 1) * 100, 2) if k2 < len(rows) else None
        r['path'] = [round((rows[j + t - 1]['close'] / c - 1) * 100, 2) if j + t - 1 < len(rows) else None
                     for t in range(1, 21)]
        recs.append(r)

    print('\n涨幅>=10%% 的交易日 %d 次' % len(recs))
    for tag, sub in [('全部', recs),
                     ('炸板(未封住)', [r for r in recs if not r['seal']]),
                     ('封板收盘', [r for r in recs if r['seal']]),
                     ('炸板+前期连跌>5%', [r for r in recs if not r['seal'] and r['pre3'] < -5]),
                     ('炸板+连跌>8%', [r for r in recs if not r['seal'] and r['pre3'] < -8]),
                     ('炸板+低位(偏离MA20<0)', [r for r in recs if not r['seal'] and r['dev20'] < 0]),
                     ('2024年后', [r for r in recs if r['date'] >= '2024-01-01']),
                     ('2025年后', [r for r in recs if r['date'] >= '2025-01-01'])]:
        if not sub:
            continue
        print('\n== %s n=%d' % (tag, len(sub)))
        print('  ' + ' | '.join('持%d日 %+.2f%%(胜%.0f%%,中位%+.2f%%)' % (
            H, stats([r['h%d' % H] for r in sub])['mean'],
            stats([r['h%d' % H] for r in sub])['win'],
            stats([r['h%d' % H] for r in sub])['med']) for H in HOLDS))
        p = [stats([r['path'][t] for r in sub])['mean'] for t in range(10)]
        print('  路径(相对涨停日收盘): ' + ' '.join('%d:%+.1f' % (t + 1, p[t]) for t in range(10)))

    print('\n== 逐次明细（日期, 涨幅, 封板, 3日/5日/10日）')
    for r in recs:
        print('  %s %+6.2f%% %s 前3日%+6.2f%% 偏离MA20%+6.2f%% | 3日%+7.2f%% 5日%+7.2f%% 10日%+7.2f%%' % (
            r['date'], r['chg'], '封' if r['seal'] else '炸', r['pre3'], r['dev20'],
            r['h3'], r['h5'], r['h10']))

    out = dict(records=recs, n=len(recs))
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
