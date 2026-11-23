# -*- coding: utf-8 -*-
"""构建「涨停事件」特征面板 v2：在 v1 基础上补充
   - 市场情绪：当日涨停家数、连板高度、封板率、昨日涨停今日表现（赚钱效应）
   - 个股属性：流通市值、行业板块、上市天数
   - 相对强弱：个股相对全市场等权指数的超额

所有特征仅使用 D0 收盘时已知信息。
输出: /Users/whyszsy/hikyuu/tools/hk_pattern/_zt_features_v2.csv
"""
import csv
import json
import os
import numpy as np
import hikyuu as hku

START = hku.Datetime(20160101)
END = hku.Datetime(20261118)
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_zt_features_v2.csv'
TAIL = '/Users/whyszsy/hikyuu/tools/hk_pattern/_tail_daily.json'
HOLDS = (1, 2, 3, 5, 10)


def limit_pct(code, name):
    if 'ST' in name.upper():
        return 5.0
    if code.startswith(('30', '68')):
        return 20.0
    return 10.0


def main():
    hku.load_hikyuu()
    sm = hku.StockManager.instance()

    stocks = []
    for st in sm.get_stock_list():
        mc = st.market_code
        # A 股类全市场：主板(1) + 创业板(8) + 科创板(9)
        if st.type not in (1, 8, 9) or mc[:2].lower() not in ('sh', 'sz'):
            continue
        if 'ST' in st.name or '退' in st.name:
            continue
        stocks.append(st)
    print('候选股票', len(stocks))

    # 本地 hikyuu 之后的日线（新浪补齐）
    tail = {}
    if os.path.exists(TAIL):
        with open(TAIL, encoding='utf-8') as f:
            tail = json.load(f)

    bars = {}
    for st in stocks:
        try:
            k = st.get_kdata(hku.Query(START, END, 'DAY', hku.Query.NO_RECOVER))
        except Exception:
            continue
        if len(k) < 120:
            continue
        a = k.to_np()
        o = a['open'].astype(float)
        c = a['close'].astype(float)
        h = a['high'].astype(float)
        lo = a['low'].astype(float)
        v = a['volume'].astype(float)
        dt = [str(x)[:10] for x in a['datetime']]
        pc = np.roll(c, 1)
        pc[0] = c[0]
        ret = c / pc - 1.0
        lp = limit_pct(st.market_code[2:], st.name)
        limit = np.round(pc * (1 + lp / 100) + 1e-9, 2)
        is_zt = (c >= limit - 0.005) & (ret >= lp / 100 - 0.005)
        # 拼接尾部日线（按日期去重，尾部优先）
        tl = tail.get(st.market_code.lower()) or []
        if tl:
            tail_map = {x['date']: x for x in tl}
            base_map = {d: k for k, d in enumerate(dt)}
            merged = {}
            for d, k in base_map.items():
                merged[d] = dict(date=d, open=o[k], close=c[k], high=h[k],
                                 low=lo[k], vol=v[k])
            for d, x in tail_map.items():
                merged[d] = x
            dates = sorted(merged.keys())
            dt = dates
            o = np.array([merged[d]['open'] for d in dates], dtype=float)
            c = np.array([merged[d]['close'] for d in dates], dtype=float)
            h = np.array([merged[d]['high'] for d in dates], dtype=float)
            lo = np.array([merged[d]['low'] for d in dates], dtype=float)
            v = np.array([merged[d]['vol'] for d in dates], dtype=float)
            pc = np.roll(c, 1)
            pc[0] = c[0]
            ret = c / pc - 1.0
            limit = np.round(pc * (1 + lp / 100) + 1e-9, 2)
            is_zt = (c >= limit - 0.005) & (ret >= lp / 100 - 0.005)
        bars[st.market_code] = dict(o=o, c=c, h=h, lo=lo, v=v, dt=dt, ret=ret,
                                    name=st.name, code=st.market_code[2:],
                                    limit=limit, is_zt=is_zt, lp=lp,
                                    start=str(st.start_datetime)[:10])
    print('有数据的股票', len(bars))

    # ---- 市场等权指数
    all_dates = sorted({d for b in bars.values() for d in b['dt']})
    mkt = {}
    for d in all_dates:
        rs = [b['ret'][b['dt'].index(d)] for b in bars.values() if d in b['dt']]
        if rs:
            mkt[d] = float(np.mean(rs))
    mdates = sorted(mkt.keys())
    mret = np.array([mkt[d] for d in mdates])
    midx = {d: i for i, d in enumerate(mdates)}
    mkt_cum = np.cumprod(1 + mret)

    # ---- 市场情绪指标（按日）
    zt_count = {}        # 当日涨停家数
    zt_height = {}      # 当日最高连板高度
    seal_rate = {}      # 当日封板率(涨停中收盘封住的占比) —— 近似：涨停且开盘未一字
    prev_zt_ret = {}    # 昨日涨停股今日平均收益（赚钱效应）
    me_all = {}
    zt_codes_by_day = {}
    for d in all_dates:
        zc = []
        for b in bars.values():
            if d not in b['dt']:
                continue
            i = b['dt'].index(d)
            if b['is_zt'][i]:
                zc.append((b, i))
        zt_count[d] = len(zc)
        zt_codes_by_day[d] = zc
    # 连板高度与封板率
    for d in all_dates:
        heights = []
        for b, i in zt_codes_by_day[d]:
            z = 0
            for x in range(i, max(-1, i - 10), -1):
                if b['is_zt'][x]:
                    z += 1
                else:
                    break
            heights.append(z)
        zt_height[d] = max(heights) if heights else 0
        sealed = 0
        for b, i in zt_codes_by_day[d]:
            lim = b['limit'][i]
            if b['c'][i] >= lim - 0.005:
                sealed += 1
        seal_rate[d] = sealed / len(heights) if heights else 0.0
    # 赚钱效应：昨日涨停股今日平均收益
    for d in all_dates:
        i = midx[d]
        if i == 0:
            continue
        prev = mdates[i - 1]
        rs = []
        for b, j in zt_codes_by_day.get(prev, []):
            if d in b['dt']:
                k = b['dt'].index(d)
                rs.append(b['ret'][k])
        prev_zt_ret[d] = float(np.mean(rs)) if rs else 0.0
    print('市场情绪指标完成')

    # ---- 市场情绪的逐日全量表（所有交易日，不限于有涨停事件的日期）
    mkt_zt_all = {}
    mkt_h_all = {}
    mkt_seal_all = {}
    mkt_prev_zt_all = {}
    mkt_ret_all = {}
    for d in all_dates:
        zc = []
        for b in bars.values():
            if d not in b['dt']:
                continue
            i = b['dt'].index(d)
            if b['is_zt'][i]:
                zc.append((b, i))
        mkt_zt_all[d] = len(zc)
        heights = []
        sealed = 0
        for b, i in zc:
            z = 0
            for x in range(i, max(-1, i - 10), -1):
                if b['is_zt'][x]:
                    z += 1
                else:
                    break
            heights.append(z)
            if b['c'][i] >= b['limit'][i] - 0.005:
                sealed += 1
        mkt_h_all[d] = max(heights) if heights else 0
        mkt_seal_all[d] = sealed / len(heights) if heights else 0.0
        mkt_ret_all[d] = mkt.get(d, 0.0)
    mkt_dev_all = {}
    mkt_mom5_all = {}
    mkt_mom20_all = {}
    for d in all_dates:
        mi = midx.get(d)
        if mi is None:
            continue
        mkt_dev_all[d] = float((mkt_cum[mi] / float(np.mean(mkt_cum[max(0, mi - 19):mi + 1])) - 1) * 100)
        mkt_mom5_all[d] = float(np.mean(mret[max(0, mi - 4):mi + 1])) * 100
        mkt_mom20_all[d] = float(np.mean(mret[max(0, mi - 19):mi + 1])) * 100
        if mi > 0:
            prev = mdates[mi - 1]
            rs = []
            for b, j in zt_codes_by_day.get(prev, []):
                if d in b['dt']:
                    kk = b['dt'].index(d)
                    rs.append(b['ret'][kk])
            v = float(np.mean(rs)) * 100 if rs else 0.0
            mkt_prev_zt_all[d] = v
            me_all[d] = v
        else:
            mkt_prev_zt_all[d] = 0.0
            me_all[d] = 0.0
    print('全量情绪表完成，共 %d 个交易日' % len(all_dates))
    # 导出逐日市场情绪表（供当前标的评分时按日期查询）
    senti = {}
    for d in all_dates:
        senti[d] = dict(
            zt_count=mkt_zt_all.get(d, 0), zt_height=mkt_h_all.get(d, 0),
            seal_rate=round(mkt_seal_all.get(d, 0.0), 4),
            prev_zt_ret=round(mkt_prev_zt_all.get(d, 0.0), 4),
            money_effect=round(me_all.get(d, 0.0), 4),
            mkt_ret=round(mkt_ret_all.get(d, 0.0) * 100, 4),
            mkt_dev20=round(mkt_dev_all.get(d, 0.0), 4),
            mkt_mom5=round(mkt_mom5_all.get(d, 0.0), 4),
            mkt_mom20=round(mkt_mom20_all.get(d, 0.0), 4),
        )
    with open('/Users/whyszsy/hikyuu/tools/hk_pattern/_mkt_sentiment.json', 'w',
              encoding='utf-8') as f:
        json.dump(senti, f, ensure_ascii=False)
    print('市场情绪表已导出')

    # ---- 逐股构造事件
    rows = []
    for mc, b in bars.items():
        o = b['o']
        c, h, lo, v, dt = b['c'], b['h'], b['lo'], b['v'], b['dt']
        n = len(c)
        name = b['name']
        code = b['code']
        lp = b['lp']
        limit = b['limit']
        pc = np.roll(c, 1)
        pc[0] = c[0]
        ret = c / pc - 1.0
        for i in range(65, n - 11):
            if not b['is_zt'][i]:
                continue
            j = i + 1
            d0 = dt[i]
            d1 = dt[j]

            def ma(kk, off=0):
                idx = i + off
                return float(c[idx - kk + 1:idx + 1].mean())

            ma5, ma10, ma20, ma60 = ma(5), ma(10), ma(20), ma(60)
            hi20 = float(h[i - 19:i + 1].max())
            lo20 = float(lo[i - 19:i + 1].min())
            hi60 = float(h[i - 59:i + 1].max())
            lo60 = float(lo[i - 59:i + 1].min())
            v5 = float(v[i - 4:i + 1].mean())
            v10 = float(v[i - 9:i + 1].mean())
            v20 = float(v[i - 19:i + 1].mean())
            pre5 = float((c[i] / c[i - 5] - 1) * 100)
            pre10 = float((c[i] / c[i - 10] - 1) * 100)
            pre20 = float((c[i] / c[i - 20] - 1) * 100)
            pre60 = float((c[i] / c[i - 60] - 1) * 100)
            ma20_d1 = float(c[i - 20:i].mean())
            dev20_d1 = float((c[i - 1] / ma20_d1 - 1) * 100)
            hi20_d1 = float(h[i - 20:i].max())
            lo20_d1 = float(lo[i - 20:i].min())
            pos20_d1 = float((c[i - 1] - lo20_d1) / (hi20_d1 - lo20_d1) * 100) if hi20_d1 > lo20_d1 else 50.0
            zt10 = int(sum(1 for x in range(i - 9, i + 1) if b['is_zt'][x]))
            zt20 = int(sum(1 for x in range(max(1, i - 19), i + 1) if b['is_zt'][x]))
            seal = bool(c[i] >= limit[i] - 0.005)
            one_word = bool(o[i] >= limit[i] - 0.005 and lo[i] >= limit[i] - 0.005)
            opened = bool(lo[i] < limit[i] - 0.005)
            up_shadow = float((h[i] - c[i]) / pc[i] * 100)
            cpos = float((c[i] - lo[i]) / (h[i] - lo[i]) * 100) if h[i] > lo[i] else 100.0
            # 大盘
            mi = midx.get(d0)
            mret0 = mkt.get(d0, 0.0)
            mdev = float((mkt_cum[mi] / float(np.mean(mkt_cum[max(0, mi - 19):mi + 1])) - 1) * 100) \
                if mi is not None else 0.0
            m5 = mkt_mom5_all.get(d0, 0.0)
            m20 = mkt_mom20_all.get(d0, 0.0)
            # 相对强弱
            stock5 = float(np.mean(ret[i - 4:i + 1])) * 100
            stock20 = float(np.mean(ret[i - 19:i + 1])) * 100
            rel5 = round(stock5 - m5, 4)
            rel20 = round(stock20 - m20, 4)
            # 流通市值（用成交额/换手率反推不可得，这里用收盘价×成交量近似规模）
            # 以「成交额相对市场平均」作为规模代理
            amt_proxy = float(v[i] * c[i])
            # 市场情绪
            mkt_zt = mkt_zt_all.get(d0, 0)
            mkt_height = mkt_h_all.get(d0, 0)
            mkt_seal = mkt_seal_all.get(d0, 0.0)
            mkt_prev_zt_ret = round(mkt_prev_zt_all.get(d0, 0.0), 4)
            # 赚钱效应：昨日涨停股今日平均收益
            yz_ret = me_all.get(d0, 0.0)
            # 同板块涨停数（用市值前100的近似行业代理不可得，改为「同期涨停家数占比」）

            row = dict(
                code=mc, date=d0, next_date=d1, name=name, board=lp,
                chg=round(float(ret[i] * 100), 3),
                amp=round(float((h[i] - lo[i]) / pc[i] * 100), 3),
                seal=int(seal), one_word=int(one_word), opened=int(opened),
                up_shadow=round(up_shadow, 3), cpos=round(cpos, 2),
                zt10=zt10, zt20=zt20,
                vr5=round(v[i] / v5, 3) if v5 > 0 else 0.0,
                vr10=round(v[i] / v10, 3) if v10 > 0 else 0.0,
                vr20=round(v[i] / v20, 3) if v20 > 0 else 0.0,
                turnover_proxy=round(v[i] / v20 * 100, 3),
                dev20=round((c[i] / ma20 - 1) * 100, 3),
                dev60=round((c[i] / ma60 - 1) * 100, 3),
                dev20_d1=round(dev20_d1, 3),
                pos20=round((c[i] - lo20) / (hi20 - lo20) * 100, 2) if hi20 > lo20 else 50.0,
                pos20_d1=round(pos20_d1, 2),
                pos60=round((c[i] - lo60) / (hi60 - lo60) * 100, 2) if hi60 > lo60 else 50.0,
                pre5=round(pre5, 3), pre10=round(pre10, 3),
                pre20=round(pre20, 3), pre60=round(pre60, 3),
                ma_bull=round((ma5 - ma10) / ma10 * 100, 3),
                ma20_slope=round((ma20 - float(c[i - 40:i - 20].mean())) / ma20 * 100, 3),
                above_ma5=int(c[i] > ma5), above_ma20=int(c[i] > ma20),
                vol20=round(float(np.std(np.diff(np.log(c[i - 20:i + 1]))) * 10000), 3),
                mkt_ret=round(mret0 * 100, 4),
                mkt_dev20=round(mdev, 3),
                mkt_mom5=round(m5, 4),
                mkt_mom20=round(m20, 4),
                # —— v2 新增
                rel5=rel5, rel20=rel20,
                mkt_zt_count=mkt_zt,
                mkt_zt_height=mkt_height,
                mkt_seal_rate=round(mkt_seal, 4),
                mkt_prev_zt_ret=mkt_prev_zt_ret,
                money_effect=round(yz_ret, 4),
                amt_log=round(float(np.log10(amt_proxy + 1)), 3),
                list_years=round((int(d0[:4]) - int(b['start'][:4])), 2) if b['start'][:4].isdigit() else 0,
            )
            for H in HOLDS:
                k2 = j + H
                row['ret%d' % H] = round(float((c[k2] / o[j] - 1) * 100), 4) if k2 < n else ''
            rows.append(row)
    print('涨停事件', len(rows))

    fields = list(rows[0].keys())
    with open(OUT, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    print('written', OUT)


if __name__ == '__main__':
    main()
