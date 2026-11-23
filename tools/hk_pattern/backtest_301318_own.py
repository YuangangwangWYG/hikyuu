# -*- coding: utf-8 -*-
"""维海德(301318) 自身历史回测 + 资金流。

输出: /Users/whyszsy/hikyuu/tools/hk_pattern/_301318_own.json
"""
import json
import requests

HS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_301318_own.json'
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
                     'CN_MarketData.getKLineData?symbol=sz301318&scale=240&ma=no&datalen=1200',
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
        ma20_d1 = sum(x['close'] for x in rows[i - 20:i]) / 20
        hi20 = max(x['high'] for x in rows[i - 19:i + 1])
        lo20 = min(x['low'] for x in rows[i - 19:i + 1])
        hi20_d1 = max(x['high'] for x in rows[i - 20:i])
        lo20_d1 = min(x['low'] for x in rows[i - 20:i])
        v5 = sum(x['vol'] for x in rows[i - 4:i + 1]) / 5
        r = dict(date=rows[i]['date'], chg=round((c / pc - 1) * 100, 2),
                 seal=bool(c >= lim - 0.005),
                 opened=bool(rows[i]['low'] < lim - 0.005),
                 vr5=round(rows[i]['vol'] / v5, 2) if v5 else 0,
                 amp=round((rows[i]['high'] - rows[i]['low']) / pc * 100, 2),
                 pre3=round((c / rows[i - 3]['close'] - 1) * 100, 2),
                 pre5=round((c / rows[i - 5]['close'] - 1) * 100, 2),
                 dev20=round((c / ma20 - 1) * 100, 2),
                 dev20_d1=round((rows[i - 1]['close'] / ma20_d1 - 1) * 100, 2),
                 pos20=round((c - lo20) / (hi20 - lo20) * 100, 1) if hi20 > lo20 else 50.0,
                 pos20_d1=round((rows[i - 1]['close'] - lo20_d1) / (hi20_d1 - lo20_d1) * 100, 1)
                 if hi20_d1 > lo20_d1 else 50.0,
                 close=c)
        for H in HOLDS:
            k2 = j + H
            r['h%d' % H] = round((rows[k2]['close'] / rows[j]['open'] - 1) * 100, 2) if k2 < len(rows) else None
        recs.append(r)

    print('\n涨幅>=10%% 的交易日 %d 次' % len(recs))
    for tag, sub in [('全部', recs),
                     ('封板收盘', [r for r in recs if r['seal']]),
                     ('炸板', [r for r in recs if not r['seal']]),
                     ('D-1低位(破MA20)', [r for r in recs if r['dev20_d1'] < 0]),
                     ('低位+位置<20%', [r for r in recs if r['dev20_d1'] < 0 and r['pos20_d1'] < 20]),
                     ('2024年后', [r for r in recs if r['date'] >= '2024-01-01'])]:
        if not sub:
            continue
        print('\n== %s n=%d' % (tag, len(sub)))
        print('  ' + ' | '.join('持%d日 %+.2f%%(胜%.0f%%,中位%+.2f%%)' % (
            H, stats([r['h%d' % H] for r in sub])['mean'],
            stats([r['h%d' % H] for r in sub])['win'],
            stats([r['h%d' % H] for r in sub])['med']) for H in HOLDS))

    print('\n== 逐次明细（日期 涨幅 板型 D-1偏离MA20 D-1位置 前5日 | 3日 5日 10日）')
    for r in recs:
        print('  %s %+6.2f%% %s %+7.2f%% pos%5.1f%% 前5日%+6.2f%% | %+7.2f%% %+7.2f%% %+7.2f%%' % (
            r['date'], r['chg'], '封' if r['seal'] else '炸', r['dev20_d1'], r['pos20_d1'],
            r['pre5'], r['h3'], r['h5'], r['h10']))

    json.dump(dict(records=recs, n=len(recs)), open(OUT, 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
