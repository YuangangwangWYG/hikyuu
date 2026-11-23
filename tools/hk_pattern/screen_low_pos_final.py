# -*- coding: utf-8 -*-
"""低位因子筛选（最终口径）+ 历史同型匹配。

口径修正说明：
  11-19 报告用的是「涨停当日(D0)收盘破 MA20」→ 需等收盘才知道，属事后视角；
  本脚本统一改为「D-1 收盘破 MA20」→ 盘中即可判定，无前视偏差。
  对 11-23 盘中候选，D-1 = 11-20 收盘；对 11-20 候选，D-1 = 11-19 收盘。
匹配样本池来自 _prelow_bt.json（同为 D-1 口径的 96,083 个涨停事件）。
"""
import json
import os
import time
import requests
import numpy as np

H = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://data.10jqka.com.cn/datacenterph/limitup/limtupInfo.html'}
HT = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}
HS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
BT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_prelow_bt.json'
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_low_pos_final.json'


def pool(date, retry=8):
    u = ('https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool?page=1&limit=200'
         '&field=199112,10,9001,330329,330325,9002,133971,133970,1968584,3475914'
         '&filter=HS,GEM2STAR&order_field=330329&order_type=0&date=%s' % date)
    cache = '/tmp/hk_pool_%s.json' % date
    if os.path.exists(cache):
        try:
            info = json.load(open(cache, encoding='utf-8'))
            if info:
                return info
        except Exception:
            pass
    for i in range(retry):
        try:
            d = requests.get(u, timeout=15, headers=H).json()
            info = (d.get('data') or {}).get('info') or []
            if info:
                json.dump(info, open(cache, 'w', encoding='utf-8'), ensure_ascii=False)
                return info
        except Exception:
            pass
        time.sleep(3 + i * 2)
    print('  涨停池获取失败:', date)
    return []


def pfx(code):
    return 'sh' if code.startswith(('60', '68')) else 'sz'


def kline(code, n=90, retry=4):
    """新浪日线（不复权），腾讯接口限流时的备选源。"""
    sym = ('sh' if code.startswith(('60', '68')) else 'sz') + code
    u = ('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.'
         'getKLineData?symbol=%s&scale=240&ma=no&datalen=%d' % (sym, n))
    for i in range(retry):
        try:
            d = requests.get(u, timeout=12, headers=HS).json()
            rows = [dict(date=x['day'], open=float(x['open']), close=float(x['close']),
                         high=float(x['high']), low=float(x['low']),
                         vol=float(x['volume']) / 100.0) for x in d]
            if rows:
                return rows
        except Exception:
            pass
        time.sleep(1.0 + i)
    # 退到腾讯
    u2 = 'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s,day,,,%d,' % (sym, n)
    for i in range(retry):
        try:
            d = requests.get(u2, timeout=12, headers=HT).json()
            node = d['data'][sym]
            key = 'day' if 'day' in node else 'qfqday'
            rows = [dict(date=r[0], open=float(r[1]), close=float(r[2]), high=float(r[3]),
                         low=float(r[4]), vol=float(r[5])) for r in node[key]]
            if rows:
                return rows
        except Exception:
            pass
        time.sleep(1.2 + i * 0.8)
    return []


def quote(codes, retry=4):
    out = {}
    for i in range(0, len(codes), 20):
        chunk = codes[i:i + 20]
        for t_i in range(retry):
            try:
                t = requests.get('https://qt.gtimg.cn/q=' + ','.join(chunk), timeout=12, headers=HT).text
                if '"' in t:
                    break
            except Exception:
                pass
            time.sleep(1.0 + t_i)
        for line in t.strip().split(';'):
            if '"' not in line:
                continue
            p = line.split('"')[1].split('~')
            if len(p) < 40:
                continue
            out[p[2]] = dict(name=p[1], price=p[3], prev_c=p[4], open=p[5], vol=p[6],
                             time=p[30], pct=p[32], high=p[33], low=p[34],
                             amount_wan=p[37], turnover=p[38],
                             liangbi=p[49] if len(p) > 49 else '',
                             float_mv=p[44] if len(p) > 44 else '')
    return out


def limit_pct(code):
    return 20.0 if code.startswith(('30', '68')) else 10.0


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


def zt_bucket(v):
    return 1 if v <= 1 else (2 if v == 2 else 3)


def ma_bucket(v):
    return 0 if v < 0 else (1 if v <= 15 else 2)


def pos_bucket(v):
    return 0 if v < 50 else (1 if v < 99 else 2)


def main():
    bt = json.load(open(BT, encoding='utf-8'))
    recent = [r for r in bt if r['date'] >= '2025-01-01']
    y24 = [r for r in bt if r['date'] >= '2024-01-01']

    result = {}
    for date, prev_date in [('20261123', '20261120'), ('20261120', '20261119')]:
        info = pool(date)
        prev_iso = '%s-%s-%s' % (prev_date[:4], prev_date[4:6], prev_date[6:])
        date_iso = '%s-%s-%s' % (date[:4], date[4:6], date[6:])
        codes = [p['code'] for p in info]
        # K线与行情本地缓存，避免重复请求被限流
        cache_path = '/tmp/hk_kline_%s_%s.json' % (date, 'all')
        cache = json.load(open(cache_path)) if os.path.exists(cache_path) else {}
        qcache_path = '/tmp/hk_quote_%s.json' % date
        q = json.load(open(qcache_path)) if os.path.exists(qcache_path) else {}
        need = [c for c in codes if c not in cache]
        for c in need:
            kl = kline(c)
            if kl:
                cache[c] = kl
            time.sleep(0.4)
        json.dump(cache, open(cache_path, 'w', encoding='utf-8'))
        need_q = [pfx(c) + c for c in codes if c not in q]
        if need_q:
            q.update(quote(need_q))
            json.dump(q, open(qcache_path, 'w', encoding='utf-8'))
        rows = []
        for p in info:
            code = p['code']
            kl = cache.get(code) or []
            if not kl:
                print('  K线缺失:', code)
                continue
            kl = [x for x in kl if x['date'] <= prev_iso]
            idx = {x['date']: i for i, x in enumerate(kl)}
            if prev_iso not in idx:
                print('  缺基准日:', code)
                continue
            i_prev = idx[prev_iso]
            i = i_prev          # 因子基准位（D-1 收盘）
            # D-1 因子（盘中已知）
            c_prev = kl[i_prev]['close']
            ma20 = sum(x['close'] for x in kl[i_prev - 19:i_prev + 1]) / 20
            ma10 = sum(x['close'] for x in kl[i_prev - 9:i_prev + 1]) / 10
            ma5 = sum(x['close'] for x in kl[i_prev - 4:i_prev + 1]) / 5
            hi20 = max(x['high'] for x in kl[i_prev - 19:i_prev + 1])
            lo20 = min(x['low'] for x in kl[i_prev - 19:i_prev + 1])
            dev20 = (c_prev / ma20 - 1) * 100
            pos20 = (c_prev - lo20) / (hi20 - lo20) * 100 if hi20 > lo20 else 50.0
            v5 = sum(x['vol'] for x in kl[i_prev - 4:i_prev + 1]) / 5
            vr5 = kl[i_prev]['vol'] / v5 if v5 else 0
            # D-1 近10日涨停次数（不含今日）
            zt10_prev = 0
            for x in range(max(1, i_prev - 9), i_prev + 1):
                lim = round(kl[x - 1]['close'] * (1 + limit_pct(code) / 100) + 1e-9, 2)
                if kl[x]['close'] >= lim - 0.005:
                    zt10_prev += 1
            # D0 涨停价与板型（今日未收盘则用实时价判断）
            limprice = round(kl[i_prev]['close'] * (1 + limit_pct(code) / 100) + 1e-9, 2)
            qq = q.get(code, {})
            d0_close = kl[i_prev]['close']
            d0_open = d0_high = d0_low = d0_vol = None
            if date_iso in {x['date'] for x in cache.get(code, [])}:
                i0 = [j for j, x in enumerate(cache[code]) if x['date'] == date_iso]
                if i0:
                    r0 = cache[code][i0[0]]
                    d0_close, d0_open = r0['close'], r0['open']
                    d0_high, d0_low, d0_vol = r0['high'], r0['low'], r0['vol']
                    one_word = r0['open'] >= limprice - 0.005 and r0['low'] >= limprice - 0.005
            else:
                # 盘中：用实时价
                px = float(qq['price']) if qq.get('price') else None
                d0_close = px if px else d0_close
                d0_open = float(qq['open']) if qq.get('open') else None
                d0_high = float(qq['high']) if qq.get('high') else None
                d0_low = float(qq['low']) if qq.get('low') else None
                d0_vol = float(qq['vol']) if qq.get('vol') else None
                one_word = bool(d0_open and d0_low and
                                d0_open >= limprice - 0.005 and d0_low >= limprice - 0.005)
            rows.append(dict(
                date=date, code=code, name=p.get('name'), d0_date=date_iso,
                d1_date=prev_iso,
                zt_days=p.get('high_days'), board_type=p.get('limit_up_type'),
                change_tag=p.get('change_tag'), reason=p.get('reason_type'),
                d0_close=d0_close, d0_open=d0_open, d0_high=d0_high,
                d0_low=d0_low, d0_vol=d0_vol,
                limit_price=limprice, one_word=bool(one_word),
                dev20=round(dev20, 2), pos20=round(pos20, 1), vr5=round(vr5, 2),
                ma5=round(ma5, 3), ma10=round(ma10, 3), ma20=round(ma20, 3),
                n_zt10_prev=zt10_prev,
                turnover=float(qq['turnover']) if qq.get('turnover') not in (None, '') else None,
                liangbi=float(qq['liangbi']) if qq.get('liangbi') not in (None, '') else None,
                price=float(qq['price']) if qq.get('price') else None,
                pct=float(qq['pct']) if qq.get('pct') else None,
                float_mv=float(qq['float_mv']) if qq.get('float_mv') not in (None, '') else None,
                amount_yi=round(float(qq['amount_wan']) / 1e4, 2) if qq.get('amount_wan') else None,
                qtime=qq.get('time'),
            ))
            time.sleep(0.12)
        result[date] = rows
        print('%s 涨停池 %d 只，因子基准日 %s' % (date, len(rows), prev_date))

    # 低位筛选 + 历史同型
    screen = {}
    for date, rows in result.items():
        cand = [r for r in rows if r['dev20'] < 0]
        out = []
        for r in cand:
            kz, km, kp = zt_bucket(r['n_zt10_prev']), ma_bucket(r['dev20']), pos_bucket(r['pos20'])

            def m(p):
                return [x for x in p if zt_bucket(x['n_zt10']) == kz and x['one_word'] == r['one_word']
                        and ma_bucket(x['dev20_pre']) == km and pos_bucket(x['pos20_pre']) == kp]
            grp = {}
            for gname, g in [('同型(2025后)', m(recent)), ('同型(2024后)', m(y24)),
                             ('同型(全历史)', m(bt)),
                             ('基准(2025后)', recent),
                             ('基准(2026年)', [x for x in bt if x['date'] >= '2026-01-01'])]:
                if not g:
                    continue
                gs = {('h%d' % H_): stats([x['h%d' % H_] for x in g]) for H_ in (1, 2, 3, 5, 10)}
                gs['d1_gap'] = stats([x['d1_gap'] for x in g])
                gs['d1_oc'] = stats([x['d1_oc'] for x in g])
                gs['path'] = [stats([x['path'][t] for x in g])['mean'] for t in range(10)]
                grp[gname] = gs
            e = dict(r)
            e['groups'] = grp
            out.append(e)
        screen[date] = out
        print('\n=== %s 低位候选（破MA20）%d 只 / 涨停池 %d 只' % (date, len(out), len(rows)))
        for e in sorted(out, key=lambda x: x['dev20']):
            g = e['groups'].get('同型(2025后)') or e['groups']['基准(2025后)']
            b26 = e['groups'].get('基准(2026年)')
            print('  %-6s %-6s dev20=%-7.2f pos20=%-5.1f zt10_prev=%d %-6s 同型n=%-5s 3日%-7s 10日%-7s(胜%s%%) | 2026基准10日%s' % (
                e['code'], e['name'], e['dev20'], e['pos20'], e['n_zt10_prev'],
                '一字' if e['one_word'] else '换手',
                g['h1']['n'], '%+.2f%%' % g['h3']['mean'], '%+.2f%%' % g['h10']['mean'],
                '%.0f' % g['h10']['win'], '%+.2f%%' % b26['h10']['mean']))
    json.dump(screen, open(OUT, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('\nwritten', OUT)


if __name__ == '__main__':
    main()
