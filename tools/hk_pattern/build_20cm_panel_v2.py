# -*- coding: utf-8 -*-
"""20cm（创业板+科创板）涨停事件面板 v2 —— 加入市场环境因子。

相比 v1 增加：
  · board20：30x 创业板 / 688 科创板
  · 市场环境：大盘等权指数涨跌/动量/偏离MA20、全市场20cm涨停家数、赚钱效应、封板率
  · 个股：换手率代理、相对强弱、MA 结构、波动率、上市年数
  · 标签：ret1/2/3/5/10（D1 开盘买入）+ ret15/ret20

输出: /Users/whyszsy/hikyuu/tools/hk_pattern/_20cm_panel_v2.csv
      /Users/whyszsy/hikyuu/tools/hk_pattern/_20cm_sentiment.json
"""
import csv
import json
import os
import time
import concurrent.futures as cf
import requests

HS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
OUT_CSV = '/Users/whyszsy/hikyuu/tools/hk_pattern/_20cm_panel_v2.csv'
OUT_SENTI = '/Users/whyszsy/hikyuu/tools/hk_pattern/_20cm_sentiment.json'
CACHE = '/tmp/hk_20cm_kline.json'
HOLDS = (1, 2, 3, 5, 10, 15, 20)


def fetch(code):
    u = ('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.'
         'getKLineData?symbol=%s&scale=240&ma=no&datalen=1600' % code)
    for i in range(5):
        try:
            d = requests.get(u, timeout=15, headers=HS).json()
            if d:
                return code, [dict(date=x['day'], open=float(x['open']), close=float(x['close']),
                                   high=float(x['high']), low=float(x['low']),
                                   vol=float(x['volume']) / 100.0) for x in d]
        except Exception:
            time.sleep(1.0 + i)
    return code, []


def get_code_list():
    codes = []
    for node, pre in (('sz_a', '30'), ('sh_a', '688')):
        page = 1
        while True:
            u = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                 'Market_Center.getHQNodeData?page=%d&num=100&sort=symbol&asc=1&node=%s'
                 % (page, node))
            try:
                d = requests.get(u, timeout=20, headers=HS).json()
            except Exception:
                break
            if not isinstance(d, list) or not d:
                break
            for x in d:
                s = x.get('code')
                if not s:
                    continue
                if pre == '30' and s.startswith('30'):
                    codes.append('sz' + s)
                elif pre == '688' and s.startswith('688'):
                    codes.append('sh' + s)
            if len(d) < 100:
                break
            page += 1
            if page > 60:
                break
    return sorted(set(codes))


def main():
    codes = get_code_list()
    print('20cm 标的数', len(codes))
    cache = {}
    if os.path.exists(CACHE):
        cache = json.load(open(CACHE, encoding='utf-8'))
    need = [c for c in codes if c not in cache]
    print('待抓取', len(need))
    t0 = time.time()
    if need:
        with cf.ThreadPoolExecutor(8) as ex:
            for i, (c, rows) in enumerate(ex.map(fetch, need)):
                if rows:
                    cache[c] = rows
                if (i + 1) % 400 == 0:
                    print('  %d/%d %.0fs' % (i + 1, len(need), time.time() - t0))
        json.dump(cache, open(CACHE, 'w', encoding='utf-8'))
    print('K线缓存', len(cache), '%.0fs' % (time.time() - t0))

    # ---- 展开为「代码 -> 序列」
    series = {}
    for c, kl in cache.items():
        if len(kl) < 120:
            continue
        series[c] = kl
    print('有效序列', len(series))

    # ---- 市场等权指数（20cm 板块内）
    all_dates = sorted({x['date'] for kl in series.values() for x in kl})
    print('交易日', len(all_dates))
    daily_ret = {}
    for c, kl in series.items():
        for i in range(1, len(kl)):
            daily_ret.setdefault(kl[i]['date'], []).append(
                kl[i]['close'] / kl[i - 1]['close'] - 1)
    mkt = {d: float(sum(v) / len(v)) for d, v in daily_ret.items() if v}
    mdates = sorted(mkt.keys())
    mret = [mkt[d] for d in mdates]
    midx = {d: i for i, d in enumerate(mdates)}
    mkt_cum = []
    acc = 1.0
    for r in mret:
        acc *= (1 + r)
        mkt_cum.append(acc)

    # ---- 每日涨停事件（用于情绪因子）
    zt_by_day = {}
    for c, kl in series.items():
        n = len(kl)
        pc = [kl[0]['close']] + [kl[i - 1]['close'] for i in range(1, n)]
        for i in range(65, n - 21):
            lim = round(pc[i] * 1.2 + 1e-9, 2)
            if kl[i]['close'] < lim - 0.005:
                continue
            chg = (kl[i]['close'] / pc[i] - 1) * 100
            if chg < 10:
                continue
            zt_by_day.setdefault(kl[i]['date'], []).append((c, i))
    print('涨停日天数', len(zt_by_day))

    senti = {}
    for d in all_dates:
        zc = zt_by_day.get(d, [])
        heights = []
        sealed = 0
        for c, i in zc:
            kl = series[c]
            z = 0
            for x in range(i, max(-1, i - 10), -1):
                pcx = kl[x - 1]['close'] if x > 0 else kl[0]['close']
                limx = round(pcx * 1.2 + 1e-9, 2)
                if kl[x]['close'] >= limx - 0.005:
                    z += 1
                else:
                    break
            heights.append(z)
            pcx = kl[i - 1]['close']
            limx = round(pcx * 1.2 + 1e-9, 2)
            if kl[i]['close'] >= limx - 0.005:
                sealed += 1
        mi = midx.get(d)
        row = dict(zt_count=len(zc),
                   zt_height=max(heights) if heights else 0,
                   seal_rate=round(sealed / len(heights), 4) if heights else 0.0,
                   mkt_ret=round(mkt.get(d, 0.0) * 100, 4))
        if mi is not None:
            row['mkt_dev20'] = round(
                (mkt_cum[mi] / (sum(mkt_cum[max(0, mi - 19):mi + 1]) / len(mkt_cum[max(0, mi - 19):mi + 1])) - 1) * 100, 4)
            row['mkt_mom5'] = round(sum(mret[max(0, mi - 4):mi + 1]) / len(mret[max(0, mi - 4):mi + 1]) * 100, 4)
            row['mkt_mom20'] = round(sum(mret[max(0, mi - 19):mi + 1]) / len(mret[max(0, mi - 19):mi + 1]) * 100, 4)
        else:
            row['mkt_dev20'] = row['mkt_mom5'] = row['mkt_mom20'] = 0.0
        # 赚钱效应：昨日涨停股今日平均收益
        if mi is not None and mi > 0:
            prev = mdates[mi - 1]
            rs = []
            for c, j in zt_by_day.get(prev, []):
                kl = series[c]
                for k in range(j + 1, min(j + 3, len(kl))):
                    if kl[k]['date'] == d:
                        rs.append(kl[k]['close'] / kl[k - 1]['close'] - 1)
                        break
            row['money_effect'] = round(sum(rs) / len(rs) * 100, 4) if rs else 0.0
            row['prev_zt_ret'] = row['money_effect']
        else:
            row['money_effect'] = row['prev_zt_ret'] = 0.0
        senti[d] = row
    json.dump(senti, open(OUT_SENTI, 'w', encoding='utf-8'), ensure_ascii=False)
    print('情绪表已导出', len(senti))

    # ---- 构造事件
    rows_out = []
    for c, kl in series.items():
        n = len(kl)
        o = [x['open'] for x in kl]
        cl = [x['close'] for x in kl]
        h = [x['high'] for x in kl]
        lo = [x['low'] for x in kl]
        v = [x['vol'] for x in kl]
        dt = [x['date'] for x in kl]
        pc = [cl[0]] + cl[:-1]
        for i in range(65, n - 21):
            lim = round(pc[i] * 1.2 + 1e-9, 2)
            if cl[i] < lim - 0.005:
                continue
            chg = (cl[i] / pc[i] - 1) * 100
            if chg < 10:
                continue
            j = i + 1
            d = dt[i]
            s = senti.get(d, {})
            v5 = sum(v[i - 4:i + 1]) / 5
            v10 = sum(v[i - 9:i + 1]) / 10
            v20 = sum(v[i - 19:i + 1]) / 20
            d1 = i - 1
            ma5 = sum(cl[i - 4:i + 1]) / 5
            ma10 = sum(cl[i - 9:i + 1]) / 10
            ma20 = sum(cl[i - 19:i + 1]) / 20
            ma60 = sum(cl[i - 59:i + 1]) / 60
            ma20_d1 = sum(cl[d1 - 19:d1 + 1]) / 20
            hi20 = max(h[i - 19:i + 1])
            lo20 = min(lo[i - 19:i + 1])
            hi60 = max(h[i - 59:i + 1])
            lo60 = min(lo[i - 59:i + 1])
            hi20_d1 = max(h[d1 - 19:d1 + 1])
            lo20_d1 = min(lo[d1 - 19:d1 + 1])
            ret_ser = [0.0] + [(cl[k] / cl[k - 1] - 1) for k in range(1, n)]
            stock5 = sum(ret_ser[i - 4:i + 1]) / 5 * 100
            stock20 = sum(ret_ser[i - 19:i + 1]) / 20 * 100
            row = dict(
                code=c, date=d,
                board20=('科创板' if c.startswith('sh688') else '创业板'),
                chg=round(chg, 3),
                amp=round((h[i] - lo[i]) / pc[i] * 100, 2),
                seal=1,
                one_word=int(o[i] >= lim - 0.005 and lo[i] >= lim - 0.005),
                opened=int(lo[i] < lim - 0.005),
                up_shadow=round((h[i] - cl[i]) / pc[i] * 100, 2),
                cpos=round((cl[i] - lo[i]) / (h[i] - lo[i]) * 100, 1) if h[i] > lo[i] else 100.0,
                vr5=round(v[i] / v5, 2) if v5 else 0,
                vr10=round(v[i] / v10, 2) if v10 else 0,
                vr20=round(v[i] / v20, 2) if v20 else 0,
                turnover_proxy=round(v[i] / v20 * 100, 2) if v20 else 0,
                dev20=round((cl[i] / ma20 - 1) * 100, 2),
                dev60=round((cl[i] / ma60 - 1) * 100, 2),
                dev20_d1=round((cl[d1] / ma20_d1 - 1) * 100, 2),
                pos20=round((cl[i] - lo20) / (hi20 - lo20) * 100, 1) if hi20 > lo20 else 50.0,
                pos20_d1=round((cl[d1] - lo20_d1) / (hi20_d1 - lo20_d1) * 100, 1) if hi20_d1 > lo20_d1 else 50.0,
                pos60=round((cl[i] - lo60) / (hi60 - lo60) * 100, 1) if hi60 > lo60 else 50.0,
                pre3=round((cl[i] / cl[i - 3] - 1) * 100, 2),
                pre5=round((cl[i] / cl[i - 5] - 1) * 100, 2),
                pre10=round((cl[i] / cl[i - 10] - 1) * 100, 2),
                pre20=round((cl[i] / cl[i - 20] - 1) * 100, 2),
                pre60=round((cl[i] / cl[i - 60] - 1) * 100, 2),
                ma_bull=round((ma5 - ma10) / ma10 * 100, 3),
                ma20_slope=round((ma20 - sum(cl[i - 40:i - 20]) / 20) / ma20 * 100, 3),
                above_ma5=int(cl[i] > ma5), above_ma20=int(cl[i] > ma20),
                vol20=round(float((sum((cl[k] - cl[k - 1]) ** 2 for k in range(i - 19, i + 1)) / 20) ** 0.5)
                            / cl[i] * 100, 3),
                rel5=round(stock5 - s.get('mkt_mom5', 0.0), 3),
                rel20=round(stock20 - s.get('mkt_mom20', 0.0), 3),
                amt_log=round(float(len(str(int(v[i] * cl[i])))), 3),
                list_years=round((int(d[:4]) - int(dt[0][:4])), 2),
                mkt_ret=s.get('mkt_ret', 0.0),
                mkt_dev20=s.get('mkt_dev20', 0.0),
                mkt_mom5=s.get('mkt_mom5', 0.0),
                mkt_mom20=s.get('mkt_mom20', 0.0),
                mkt_zt_count=s.get('zt_count', 0),
                mkt_zt_height=s.get('zt_height', 0),
                mkt_seal_rate=s.get('seal_rate', 0.0),
                mkt_prev_zt_ret=s.get('prev_zt_ret', 0.0),
                money_effect=s.get('money_effect', 0.0),
                d1_gap=round((o[j] / cl[i] - 1) * 100, 2),
                d1_oc=round((cl[j] / o[j] - 1) * 100, 2),
            )
            for H in HOLDS:
                k2 = j + H
                row['ret%d' % H] = round((cl[k2] / o[j] - 1) * 100, 4) if k2 < n else ''
            rows_out.append(row)
    print('20cm 涨停事件', len(rows_out))
    with open(OUT_CSV, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=list(rows_out[0].keys()))
        w.writeheader()
        for r in rows_out:
            w.writerow(r)
    print('written', OUT_CSV)


if __name__ == '__main__':
    main()
