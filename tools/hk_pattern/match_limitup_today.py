# -*- coding: utf-8 -*-
"""为今日(2026-11-19)涨停的 23 只股票计算 D0 特征，并匹配历史同类样本给出后续走势统计。

D0 = 2026-11-19（涨停日），历史样本池 = 2016-01 ~ 2026-11-18 的全部涨停事件。
"""
import json
import numpy as np
import hikyuu as hku

BT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_bt.json'
POOL = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_20261119.json'
QUOTE = '/Users/whyszsy/hikyuu/tools/hk_pattern/_today_quote.json'
TD = '/Users/whyszsy/hikyuu/tools/hk_pattern/_today_daily.json'
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_limitup_today_match.json'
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


def limit_pct(code):
    return 20.0 if code.startswith(('30', '68')) else 10.0


def main():
    recs = json.load(open(BT, encoding='utf-8'))
    pool = json.load(open(POOL, encoding='utf-8'))
    quote = json.load(open(QUOTE, encoding='utf-8'))

    hku.load_hikyuu()
    sm = hku.StockManager.instance()
    tdaily = json.load(open(TD, encoding='utf-8'))
    rows = []
    for p in pool:
        code = p['code']
        q = quote.get(code, {})
        mc = ('sh' if code.startswith(('60', '68')) else 'sz') + code
        st = sm.get_stock(mc)
        k = st.get_kdata(hku.Query(hku.Datetime(20260401), hku.Datetime(20261118), 'DAY',
                                   hku.Query.NO_RECOVER)).to_np()
        o = np.append(k['open'].astype(float), 0)
        c = np.append(k['close'].astype(float), 0)
        h = np.append(k['high'].astype(float), 0)
        lo = np.append(k['low'].astype(float), 0)
        v = np.append(k['volume'].astype(float), 0)
        dt = [str(x)[:10] for x in k['datetime']]
        # 今日（2026-11-19）来自腾讯，本地无此日
        t = tdaily.get(code)
        if not t:
            print(code, '缺今日日线，跳过')
            continue
        td = [x for x in t if x['date'] <= '2026-11-19'][-1]
        assert td['date'] == '2026-11-19', (code, td['date'])
        o[-1], c[-1], h[-1], lo[-1], v[-1] = (td['open'], td['close'], td['high'], td['low'], td['vol'])
        i = len(c) - 1          # 今日
        prev_c = c[i - 1]
        lp = limit_pct(code)
        limit = round(prev_c * (1 + lp / 100) + 1e-9, 2)
        v5 = v[i - 5:i].mean()
        v10 = v[i - 10:i].mean()
        hi20 = h[i - 20:i].max()
        lo20 = lo[i - 20:i].min()
        one_word = o[i] >= limit - 0.005 and lo[i] >= limit - 0.005
        # 近10日涨停次数（含今日），用本地价格与各日涨跌停判定
        zt10 = 0
        for x in range(i - 9, i + 1):
            pct_lim = limit_pct(code)
            lim_x = round(c[x - 1] * (1 + pct_lim / 100) + 1e-9, 2)
            if c[x] >= lim_x - 0.005:
                zt10 += 1
        r = dict(
            code=code, name=p['name'], mc=mc,
            prev_c=round(float(prev_c), 2), close=round(float(c[i]), 2),
            open=round(float(o[i]), 2), high=round(float(h[i]), 2), low=round(float(lo[i]), 2),
            limit=limit, chg=round(float((c[i] / prev_c - 1) * 100), 2),
            vr5=round(float(v[i] / v5), 2), vr10=round(float(v[i] / v10), 2),
            turnover=float(q.get('turnover')) if q.get('turnover') not in (None, '') else None,
            liangbi=float(q.get('liangbi')) if q.get('liangbi') not in (None, '') else None,
            float_mv=float(q.get('float_mv')) if q.get('float_mv') not in (None, '') else None,
            amount_yi=round(float(q.get('amount_wan', 0)) / 1e4, 2),
            one_word=bool(one_word),
            open_board=bool(lo[i] < limit - 0.005),
            seal_ratio=round(float((c[i] - lo[i]) / (h[i] - lo[i]) * 100), 1) if h[i] > lo[i] else 100.0,
            pos20=round(float((c[i] - lo20) / (hi20 - lo20) * 100), 1) if hi20 > lo20 else 50.0,
            ma5=round(float(c[i - 5:i].mean()), 3), ma10=round(float(c[i - 10:i].mean()), 3),
            ma20=round(float(c[i - 20:i].mean()), 3),
            above_ma5=bool(c[i] > c[i - 5:i].mean()),
            above_ma20=bool(c[i] > c[i - 20:i].mean()),
            days_from_ma20=round(float((c[i] / c[i - 20:i].mean() - 1) * 100), 2),
            n_zt10=zt10,
            high_days=p.get('high_days'), change_tag=p.get('change_tag'),
            limit_up_type=p.get('limit_up_type'), reason_type=p.get('reason_type'),
        )
        rows.append(r)
        print(code, r['name'], '一字' if r['one_word'] else '换手', 'zt10=%d' % zt10,
              'MA20偏离%.1f%%' % r['days_from_ma20'], 'pos20=%.0f' % r['pos20'], 'vr5=%.1f' % r['vr5'])

    # 特征分组定义（与 analyze_limitup_bt 一致）
    def buckets(rec):
        d = {}
        d['首板'] = rec['n_zt10'] == 1
        d['连板'] = rec['n_zt10'] >= 2
        d['一字板'] = rec['one_word']
        d['换手板'] = not rec['one_word']
        d['放量'] = rec['vr5'] >= 3
        d['缩量'] = rec['vr5'] < 1.5
        d['高位'] = rec['days_from_ma20'] > 15
        d['低位破MA20'] = rec['days_from_ma20'] < 0
        d['新高'] = rec['pos20'] >= 99
        d['位置中低'] = rec['pos20'] < 50
        return d

    # 历史样本打分：与今日个股特征距离最近的 K 个样本（欧氏距离，标准化）
    feats = ['vr5', 'vr10', 'days_from_ma20', 'pos20', 'seal_ratio', 'n_zt10']
    hk = recs
    X = np.array([[r.get(f) if r.get(f) is not None else 0 for f in feats] for r in hk], dtype=float)
    mu, sd = X.mean(0), X.std(0)
    sd[sd == 0] = 1
    Xs = (X - mu) / sd

    out = []
    for r in rows:
        x = np.array([r.get(f) if r.get(f) is not None else 0 for f in feats], dtype=float)
        xs = (x - mu) / sd
        d = np.linalg.norm(Xs - xs, axis=1)
        order = np.argsort(d)
        b = buckets(r)
        cand = [hk[order[i]] for i in order[:4000]]

        def zt_bucket(v):
            return 1 if v <= 1 else (2 if v == 2 else 3)

        def ma_bucket(v):
            return 0 if v < 0 else (1 if v <= 15 else 2)

        def pos_bucket(v):
            return 0 if v < 50 else (1 if v < 99 else 2)

        # 结构化分档：在全历史样本池中按 (板数档, 板型, MA20偏离档, 20日位置档) 精确匹配
        def struct_match(pool, rec):
            kz, km, kp = zt_bucket(rec['n_zt10']), ma_bucket(rec['days_from_ma20']), pos_bucket(rec['pos20'])
            return [y for y in pool
                    if zt_bucket(y['n_zt10']) == kz and y['one_word'] == rec['one_word']
                    and ma_bucket(y['days_from_ma20']) == km and pos_bucket(y['pos20']) == kp]

        # 同型：全历史 + 2025年后 两个口径
        pool_all = hk
        pool_recent = [y for y in hk if y['date'] >= '2025-01-01']
        struct_all = struct_match(pool_all, r)
        struct_recent = struct_match(pool_recent, r)
        # 关键因子单独分组
        low_pos = [y for y in pool_recent if y['days_from_ma20'] < 0]
        low_pos_all = [y for y in pool_all if y['days_from_ma20'] < 0]
        high_pos = [y for y in pool_recent if y['days_from_ma20'] > 15]
        same_boards = [y for y in pool_recent if zt_bucket(y['n_zt10']) == zt_bucket(r['n_zt10'])]
        one_word_pool = [y for y in pool_recent if y['one_word'] == r['one_word']]

        groups = {
            '结构同型(全历史)': struct_all,
            '结构同型(2025后)': struct_recent,
            '近邻2000': cand[:2000],
            '近邻500': cand[:500],
            '低位组(2025后)': low_pos,
            '高位组(2025后)': high_pos,
            '同板数组(2025后)': same_boards,
            '同板型组(2025后)': one_word_pool,
            '基准(2025-2026全部)': pool_recent,
        }
        entry = dict(base=r)
        entry['groups'] = {}
        for gname, g in groups.items():
            if not g:
                continue
            gs = {('h%d' % H): stats([x['h%d' % H] for x in g]) for H in HOLDS}
            gs['d1_gap'] = stats([x['d1_gap'] for x in g])
            gs['d1_oc'] = stats([x['d1_oc'] for x in g])
            gs['path'] = [stats([x['path'][t] for x in g])['mean'] for t in range(10)]
            entry['groups'][gname] = gs
        out.append(entry)

    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
