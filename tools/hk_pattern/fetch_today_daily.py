# -*- coding: utf-8 -*-
"""抓取今日(2026-11-19)涨停股的日线（腾讯，复权=不复权 day），并与本地 hikyuu 历史拼接。

本地 hikyuu 日线止于 2026-11-18，故今日数据取自腾讯接口。
输出: /Users/whyszsy/hikyuu/tools/hk_pattern/_today_daily.json
"""
import json
import time
import requests

H = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_today_daily.json'


def pfx(code):
    if code.startswith(('60', '68')):
        return 'sh'
    return 'sz'


def fetch(code, n=60):
    u = ('https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s%s,day,,,%d,'
         % (pfx(code), code, n))
    d = requests.get(u, timeout=12, headers=H).json()
    node = d['data']['%s%s' % (pfx(code), code)]
    key = 'day' if 'day' in node else 'qfqday'
    rows = []
    for r in node[key]:
        rows.append(dict(date=r[0], open=float(r[1]), close=float(r[2]),
                         high=float(r[3]), low=float(r[4]), vol=float(r[5])))
    return rows


def main():
    pool = json.load(open('/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_20261119.json', encoding='utf-8'))
    out = {}
    for r in pool:
        code = r['code']
        try:
            rows = fetch(code)
            out[code] = rows
            last = rows[-1]
            prev = rows[-2]
            print(code, r['name'], last['date'], 'C%.2f' % last['close'], 'H%.2f' % last['high'],
                  'L%.2f' % last['low'], 'vol%.0f' % last['vol'],
                  '(前收%.2f)' % prev['close'])
        except Exception as e:
            print(code, 'ERR', str(e)[:90])
            out[code] = []
        time.sleep(0.3)
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('written', OUT, len(out))


if __name__ == '__main__':
    main()
