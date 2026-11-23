# -*- coding: utf-8 -*-
"""抓取 11-19 涨停池（同花顺）+ 腾讯分时封板细节 + 本地日线前一日数据。

输出: /Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_20261119.json
"""
import json
import time
import requests

H = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://data.10jqka.com.cn/datacenterph/limitup/limtupInfo.html'}
DATE = '20261119'
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_20261119.json'


def tx_prefix(code):
    if code.startswith('60'):
        return 'sh'
    if code.startswith('68'):
        return 'sh'
    if code.startswith('30'):
        return 'sz'
    return 'sz'


def limit_price(prev_c, code):
    pct = 0.2 if code.startswith(('30', '68')) else 0.1
    return round(prev_c * (1 + pct) + 1e-9, 2)


def fetch_pool(date=DATE):
    u = ('https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool?page=1&limit=200'
         '&field=199112,10,9001,330329,330325,9002,133971,133970,1968584,3475914'
         '&filter=HS,GEM2STAR&order_field=330329&order_type=0&date=%s' % date)
    d = requests.get(u, timeout=15, headers=H).json()
    return (d.get('data') or {}).get('info') or []


def fetch_minutes(code):
    u = 'https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=%s%s' % (tx_prefix(code), code)
    d = requests.get(u, timeout=12, headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}).json()
    node = d.get('data', {}).get(tx_prefix(code) + code, {})
    raw = node.get('data', {})
    rows = []
    for line in raw.get('data', []):
        p = line.split()
        if len(p) >= 3:
            rows.append(dict(t=p[0], price=float(p[1]), vol=int(p[2]), amt=float(p[3])))
    return rows, raw.get('date')


def seal_detail(rows, lim):
    """从分时统计封板细节。"""
    if not rows:
        return None
    inlim = [r for r in rows if r['price'] >= lim - 1e-9]
    if not inlim:
        return None
    first = inlim[0]['t']
    last = inlim[-1]['t']
    # 开板次数：涨停区间的连续段数
    segs = 1
    prev = False
    for r in rows:
        cur = r['price'] >= lim - 1e-9
        if cur and not prev:
            segs += 1 if segs > 1 else 1
        prev = cur
    open_num = segs - 1
    # 封板时长（分钟）
    seal_min = sum(1 for r in rows if r['price'] >= lim - 1e-9)
    high = max(r['price'] for r in rows)
    low = min(r['price'] for r in rows)
    return dict(first_seal=first, last_seal=last, open_num=open_num,
                seal_min=seal_min, high=high, low=low)


def main():
    pool = fetch_pool()
    out = []
    for r in pool:
        code = r['code']
        rec = dict(code=code, name=r.get('name'), change_rate=r.get('change_rate'),
                   limit_up_type=r.get('limit_up_type'), high_days=r.get('high_days'),
                   change_tag=r.get('change_tag'), turnover_rate=r.get('turnover_rate'),
                   reason_type=r.get('reason_type'), order_volume=r.get('order_volume'),
                   order_amount=r.get('order_amount'), market_value=r.get('currency_value'),
                   latest=r.get('latest'))
        try:
            rows, dt = fetch_minutes(code)
            rec['minute_date'] = dt
            rec['n_minute'] = len(rows)
            if rows:
                rec['last_price'] = rows[-1]['price']
                rec['vol'] = rows[-1]['vol']
                rec['amount'] = rows[-1]['amt']
                rec['vwap'] = round(rows[-1]['amt'] / (rows[-1]['vol'] * 100), 3) if rows[-1]['vol'] else None
        except Exception as e:
            rec['err'] = str(e)[:80]
        out.append(rec)
        print(code, rec['name'], rec.get('last_price'), rec.get('n_minute'))
        time.sleep(0.25)
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('written', OUT, len(out))


if __name__ == '__main__':
    main()
