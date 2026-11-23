# -*- coding: utf-8 -*-
"""验证 11-20 低位候选在 11-23 的实际表现（用腾讯实时快照，盘中数据）。"""
import json
import time
import requests

SCREEN = '/Users/whyszsy/hikyuu/tools/hk_pattern/_low_pos_final.json'
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_verify_1120.json'
HS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
HT = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}


def sina_kline(code, n=30):
    sym = ('sh' if code.startswith(('60', '68')) else 'sz') + code
    u = ('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.'
         'getKLineData?symbol=%s&scale=240&ma=no&datalen=%d' % (sym, n))
    for i in range(5):
        try:
            d = requests.get(u, timeout=12, headers=HS).json()
            return {x['day']: float(x['close']) for x in d}
        except Exception:
            time.sleep(1.2 + i)
    return {}


def realtime(codes):
    out = {}
    for i in range(0, len(codes), 20):
        chunk = codes[i:i + 20]
        for t_i in range(4):
            try:
                t = requests.get('https://qt.gtimg.cn/q=' + ','.join(chunk), timeout=12, headers=HT).text
                if '"' in t:
                    break
            except Exception:
                pass
            time.sleep(1 + t_i)
        for line in t.strip().split(';'):
            if '"' not in line:
                continue
            p = line.split('"')[1].split('~')
            if len(p) < 40:
                continue
            out[p[2]] = dict(name=p[1], price=p[3], prev_c=p[4], open=p[5], pct=p[32],
                             high=p[33], low=p[34], time=p[30])
    return out


def main():
    screen = json.load(open(SCREEN, encoding='utf-8'))
    cands = screen.get('20261120', [])
    syms = [('sh' if c['code'].startswith(('60', '68')) else 'sz') + c['code'] for c in cands]
    rt = realtime(syms)
    out = []
    for e in cands:
        code = e['code']
        kl = sina_kline(code)
        c0 = kl.get('2026-11-20')
        q = rt.get(code, {})
        c1 = float(q['price']) if q.get('price') else None
        r = dict(code=code, name=e['name'], dev20=e['dev20'], pos20=e['pos20'],
                 c_1120=c0, c_1123=c1, qtime=q.get('time'), qpct=q.get('pct'),
                 chg=round((c1 / c0 - 1) * 100, 2) if (c0 and c1) else None)
        out.append(r)
        print('%s %-6s 11-20 %.2f -> 现价 %.2f  %+.2f%%  (%s)' % (
            code, e['name'], c0 or 0, c1 or 0, r['chg'] if r['chg'] is not None else 0,
            q.get('time')))
        time.sleep(0.25)
    valid = [x for x in out if x['chg'] is not None]
    if valid:
        arr = [x['chg'] for x in valid]
        print('\n样本 %d 只，平均 %+.2f%%，上涨 %d 只(%.0f%%)，中位 %+.2f%%，最好 %+.2f%% 最差 %+.2f%%' % (
            len(arr), sum(arr) / len(arr), sum(1 for x in arr if x > 0),
            100 * sum(1 for x in arr if x > 0) / len(arr),
            sorted(arr)[len(arr) // 2], max(arr), min(arr)))
    json.dump(out, open(OUT, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('written', OUT)


if __name__ == '__main__':
    main()
