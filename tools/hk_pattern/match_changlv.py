# -*- coding: utf-8 -*-
"""扫描全市场，匹配与常铝股份(002160) 2026-11-03 ~ 11-09 相似的走势形态。

模板 5 日结构:
  D1 +0.30%(窄幅)  D2 +3.25%  D3 +3.72%  D4 +2.21%(量能 3.7x / 振幅 12.7% / 长上影)
  D5 -1.62%(缩量回调)，5 日累计 +7.9%，起点位于 20 日区间低位。
"""
import json
import numpy as np

CACHE = '/tmp/em_klines.json'
META = '/tmp/em_stock_meta.json'
OUT_CSV = '/Users/whyszsy/hikyuu/changlv_pattern_20261118.csv'
OUT_JSON = '/Users/whyszsy/hikyuu/tools/hk_pattern/_match_full.json'

END_DATES = ['2026-11-10', '2026-11-11', '2026-11-12', '2026-11-13',
             '2026-11-16', '2026-11-17', '2026-11-18']


def to_arrays(bars):
    o = np.array([b['open'] for b in bars], dtype=float)
    c = np.array([b['close'] for b in bars], dtype=float)
    h = np.array([b['high'] for b in bars], dtype=float)
    lo = np.array([b['low'] for b in bars], dtype=float)
    v = np.array([b['volume'] for b in bars], dtype=float)
    to = np.array([b['turnover'] for b in bars], dtype=float)
    chg = np.array([b['chg_pct'] for b in bars], dtype=float)
    amp = np.array([b['amplitude'] for b in bars], dtype=float)
    dates = [b['date'] for b in bars]
    return o, c, h, lo, v, to, chg, amp, dates


def feats(o, c, h, lo, v, to, chg, amp, i):
    s = i - 4
    rets = chg[s:i + 1]
    cum = (np.prod(1 + rets / 100.0) - 1) * 100
    max_amp = float(amp[s:i + 1].max())
    climax_off = int(np.argmax(amp[s:i + 1]))          # 0..4 窗口内位置
    ci = s + climax_off
    upper_shadow = (h[ci] - max(o[ci], c[ci])) / c[ci - 1] * 100 if ci > 0 else 0
    close_pos = (c[ci] - lo[ci]) / (h[ci] - lo[ci]) * 100 if h[ci] > lo[ci] else 50
    vr = []
    for k in range(s + 1, i + 1):
        vr.append(v[k] / v[k - 1] if v[k - 1] > 0 else 0)
    max_vr = float(max(vr)) if vr else 0
    d5_shrink = v[i] / v[i - 1] if v[i - 1] > 0 else 9
    lb = max(0, s - 20)
    w_lo, w_hi = lo[lb:s + 1].min(), h[lb:s + 1].max()
    pos20 = (c[s] - w_lo) / (w_hi - w_lo) if w_hi > w_lo else 0.5
    pre10 = (c[s - 1] / c[max(0, s - 11)] - 1) * 100 if s >= 2 else 0
    return dict(rets=[round(float(x), 2) for x in rets], cum=float(cum),
                up_days=int((rets > 0).sum()), first4_up=bool((rets[:4] > 0).all()),
                max_amp=max_amp, climax_off=climax_off, upper_shadow=float(upper_shadow),
                close_pos=float(close_pos), max_vr=max_vr, d5_shrink=float(d5_shrink),
                pos20=float(pos20), pre10=float(pre10), peak_to=float(to[s:i + 1].max()),
                start_idx=s, end_idx=i)


def score(f):
    t = dict(r1=0.30, r2=3.25, r3=3.72, r4=2.21, r5=-1.62, cum=7.86,
             max_amp=12.71, max_vr=3.68, us=8.37, shrink=0.70, pos=0.15)
    s = 0.0
    s += abs(f['rets'][0] - t['r1']) / 2.0 * 0.5
    s += abs(f['rets'][1] - t['r2']) / 2.5 * 1.0
    s += abs(f['rets'][2] - t['r3']) / 2.5 * 1.0
    s += abs(f['rets'][3] - t['r4']) / 2.5 * 1.0
    s += abs(f['rets'][4] - t['r5']) / 2.5 * 1.2
    s += abs(f['cum'] - t['cum']) / 5.0 * 1.5
    s += abs(f['max_amp'] - t['max_amp']) / 4.0 * 0.15
    s += abs(f['max_vr'] - t['max_vr']) / 1.5 * 1.0
    s += abs(f['upper_shadow'] - t['us']) / 3.0 * 0.5
    s += abs(f['d5_shrink'] - t['shrink']) / 0.3 * 0.6
    s += abs(f['pos20'] - t['pos']) / 0.25 * 1.5
    s += abs(f['climax_off'] - 3) * 1.2
    return s


def tier(f):
    if (4.0 <= f['cum'] <= 14.0 and f['first4_up'] and f['up_days'] >= 4
            and -4.0 <= f['rets'][4] <= 1.5 and f['max_amp'] >= 7.0
            and f['max_vr'] >= 2.0 and f['d5_shrink'] <= 0.90
            and f['pos20'] <= 0.45 and f['pre10'] <= 12.0
            and f['climax_off'] in (3, 4) and f['upper_shadow'] >= 3.0):
        return 'A'
    if (2.0 <= f['cum'] <= 20.0 and f['up_days'] >= 3
            and -5.0 <= f['rets'][4] <= 2.5 and f['max_amp'] >= 5.0
            and f['max_vr'] >= 1.6 and f['d5_shrink'] <= 1.0
            and f['pos20'] <= 0.60 and f['climax_off'] in (2, 3, 4)):
        return 'B'
    return None


def main():
    klines = json.load(open(CACHE))
    meta = json.load(open(META))
    rows = []
    for code, bars in klines.items():
        if not bars or len(bars) < 15:
            continue
        m = meta.get(code, {})
        name = m.get('name', '')
        if 'ST' in name or '退' in name:
            continue
        o, c, h, lo, v, to, chg, amp, dates = to_arrays(bars)
        didx = {dt: k for k, dt in enumerate(dates)}
        for ed in END_DATES:
            if ed not in didx:
                continue
            i = didx[ed]
            if i < 12:
                continue
            f = feats(o, c, h, lo, v, to, chg, amp, i)
            lv = tier(f)
            if not lv:
                continue
            fwd = {}
            for k in range(1, 8):
                j = i + k
                fwd[k] = round((c[j] / c[i] - 1) * 100, 2) if j < len(c) else None
            rows.append(dict(
                code=code, name=name, industry=m.get('industry', ''),
                region=m.get('region', ''), concepts=m.get('concepts', ''),
                float_mv=m.get('float_mv'), level=lv, score=round(score(f), 2),
                win_start=dates[i - 4], win_end=ed,
                cum=round(f['cum'], 2), up_days=f['up_days'],
                r1=f['rets'][0], r2=f['rets'][1], r3=f['rets'][2],
                r4=f['rets'][3], r5=f['rets'][4],
                max_amp=round(f['max_amp'], 2), max_vr=round(f['max_vr'], 2),
                climax_off=f['climax_off'], upper_shadow=round(f['upper_shadow'], 2),
                close_pos=round(f['close_pos'], 1), d5_shrink=round(f['d5_shrink'], 2),
                pos20=round(f['pos20'], 2), pre10=round(f['pre10'], 2),
                peak_to=round(f['peak_to'], 2), close=round(float(c[i]), 2),
                fwd1=fwd[1], fwd2=fwd[2], fwd3=fwd[3], fwd5=fwd[5], fwd7=fwd[7]))
    rows.sort(key=lambda r: (r['level'], r['score']))
    json.dump(rows, open(OUT_JSON, 'w'), ensure_ascii=False, indent=1)

    cols = ['code', 'name', 'industry', 'region', 'concepts', 'float_mv', 'level',
            'score', 'win_start', 'win_end', 'cum', 'up_days', 'r1', 'r2', 'r3', 'r4', 'r5',
            'max_amp', 'max_vr', 'climax_off', 'upper_shadow', 'close_pos', 'd5_shrink',
            'pos20', 'pre10', 'peak_to', 'close', 'fwd1', 'fwd2', 'fwd3', 'fwd5', 'fwd7']
    import csv
    with open(OUT_CSV, 'w', newline='', encoding='utf-8-sig') as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in cols})

    na = sum(1 for r in rows if r['level'] == 'A')
    nb = len(rows) - na
    print('A=%d B=%d -> %s' % (na, nb, OUT_CSV))
    for r in rows:
        if r['level'] != 'A':
            continue
        print('A %s %-5s %-7s %s~%s cum%+5.1f 阳%d 振幅%5.1f 量%4.1fx 上影%4.1f 缩%.2f 位%.2f 收%.2f 后:%s' % (
            r['code'], r['name'], r['industry'][:7], r['win_start'][5:], r['win_end'][5:],
            r['cum'], r['up_days'], r['max_amp'], r['max_vr'], r['upper_shadow'],
            r['d5_shrink'], r['pos20'], r['close'],
            '/'.join('-' if r['fwd%d' % k] is None else '%+.1f' % r['fwd%d' % k]
                     for k in (1, 2, 3, 5))))
    return rows


if __name__ == '__main__':
    main()
