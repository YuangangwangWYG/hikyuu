# -*- coding: utf-8 -*-
"""按「低位因子」逻辑筛选当前符合的标的。

低位因子（来自 2026-11-19 涨停池回测）：
  - 信号日 D0 收盘仍在 MA20 下方（偏离 MA20 < 0）
  - 附加优选：20 日位置 < 50%、首板（近 10 日仅 1 次涨停）、非高位
D0 取最近一个已收盘交易日（2026-11-20）；今日(11-23)盘中涨停的标的，
因子一律用 11-20 收盘价计算，保证是「盘中已知」的信息，无前视偏差。
"""
import json
import time
import requests

H = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://data.10jqka.com.cn/datacenterph/limitup/limtupInfo.html'}
HT = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}
DATES = ['20261120', '20261123']      # 11-20 已收盘；11-23 盘中
POOL_OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_pool_now.json'


def pool(date):
    u = ('https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool?page=1&limit=200'
         '&field=199112,10,9001,330329,330325,9002,133971,133970,1968584,3475914'
         '&filter=HS,GEM2STAR&order_field=330329&order_type=0&date=%s' % date)
    d = requests.get(u, timeout=15, headers=H).json()
    return (d.get('data') or {}).get('info') or []


def pfx(code):
    return 'sh' if code.startswith(('60', '68')) else 'sz'


def kline(code, n=90):
    u = ('https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s%s,day,,,%d,'
         % (pfx(code), code, n))
    d = requests.get(u, timeout=12, headers=HT).json()
    node = d['data']['%s%s' % (pfx(code), code)]
    key = 'day' if 'day' in node else 'qfqday'
    return [dict(date=r[0], open=float(r[1]), close=float(r[2]),
                 high=float(r[3]), low=float(r[4]), vol=float(r[5])) for r in node[key]]


def quote(codes):
    out = {}
    for i in range(0, len(codes), 20):
        chunk = codes[i:i + 20]
        t = requests.get('https://qt.gtimg.cn/q=' + ','.join(chunk), timeout=12, headers=HT).text
        for line in t.strip().split(';'):
            if '"' not in line:
                continue
            p = line.split('"')[1].split('~')
            if len(p) < 40:
                continue
            out[p[2]] = dict(name=p[1], code=p[2], price=p[3], prev_c=p[4], open=p[5],
                             vol=p[6], time=p[30], pct=p[32], high=p[33], low=p[34],
                             amount_wan=p[37], turnover=p[38], liangbi=p[49] if len(p) > 49 else '',
                             float_mv=p[44] if len(p) > 44 else '')
    return out


def limit_pct(code):
    return 20.0 if code.startswith(('30', '68')) else 10.0


def zt_days(rows, code, upto_idx):
    """统计截至 upto_idx 的近 10 日涨停次数（含当日）"""
    cnt = 0
    for x in range(max(1, upto_idx - 9), upto_idx + 1):
        lim = round(rows[x - 1]['close'] * (1 + limit_pct(code) / 100) + 1e-9, 2)
        if rows[x]['close'] >= lim - 0.005:
            cnt += 1
    return cnt


def main():
    result = {}
    for date in DATES:
        info = pool(date)
        print('\n=== %s 涨停池 %d 只' % (date, len(info)))
        codes = [p['code'] for p in info]
        q = quote([pfx(c) + c for c in codes])
        rows = []
        for p in info:
            code = p['code']
            try:
                kl = kline(code)
            except Exception as e:
                print(code, 'K线ERR', str(e)[:60])
                continue
            kl = [x for x in kl if x['date'] <= date]
            if len(kl) < 25:
                print(code, '数据不足')
                continue
            i = len(kl) - 1
            # D0：若 date 为今日(11-23)且未收盘，则用前一交易日 11-20 作为因子基准
            d0_idx = i if date == '20261120' else (i - 1 if kl[i]['date'] == date else i)
            d0 = kl[d0_idx]
            closes = [x['close'] for x in kl]
            ma20 = sum(closes[d0_idx - 19:d0_idx + 1]) / 20
            ma10 = sum(closes[d0_idx - 9:d0_idx + 1]) / 10
            ma5 = sum(closes[d0_idx - 4:d0_idx + 1]) / 5
            hi20 = max(x['high'] for x in kl[d0_idx - 19:d0_idx + 1])
            lo20 = min(x['low'] for x in kl[d0_idx - 19:d0_idx + 1])
            dev20 = (d0['close'] / ma20 - 1) * 100
            pos20 = (d0['close'] - lo20) / (hi20 - lo20) * 100 if hi20 > lo20 else 50.0
            v5 = sum(x['vol'] for x in kl[d0_idx - 4:d0_idx + 1]) / 5
            vr5 = d0['vol'] / v5 if v5 else 0
            lim = round(d0['close'] / (1 + limit_pct(code) / 100) * (1 + limit_pct(code) / 100), 2)
            # 涨停价（按 D0 前收盘）
            prev_c = kl[d0_idx - 1]['close']
            limprice = round(prev_c * (1 + limit_pct(code) / 100) + 1e-9, 2)
            one_word = d0['open'] >= limprice - 0.005 and d0['low'] >= limprice - 0.005
            qq = q.get(code, {})
            rows.append(dict(
                date=date, code=code, name=p.get('name'), d0_date=d0['date'],
                zt_days=p.get('high_days'), board_type=p.get('limit_up_type'),
                change_tag=p.get('change_tag'), reason=p.get('reason_type'),
                d0_close=d0['close'], ma5=round(ma5, 3), ma10=round(ma10, 3), ma20=round(ma20, 3),
                dev20=round(dev20, 2), pos20=round(pos20, 1),
                vr5=round(vr5, 2),
                n_zt10=zt_days(kl, code, i),
                one_word=bool(one_word),
                turnover=float(qq['turnover']) if qq.get('turnover') not in (None, '') else None,
                liangbi=float(qq['liangbi']) if qq.get('liangbi') not in (None, '') else None,
                price=float(qq['price']) if qq.get('price') else None,
                pct=float(qq['pct']) if qq.get('pct') else None,
                float_mv=float(qq['float_mv']) if qq.get('float_mv') not in (None, '') else None,
                amount_yi=round(float(qq['amount_wan']) / 1e4, 2) if qq.get('amount_wan') else None,
            ))
            time.sleep(0.15)
        result[date] = rows
        print('  有效 %d 只' % len(rows))
    json.dump(result, open(POOL_OUT, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('\nwritten', POOL_OUT)


if __name__ == '__main__':
    main()
