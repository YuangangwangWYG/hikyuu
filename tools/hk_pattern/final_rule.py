# -*- coding: utf-8 -*-
"""最终规则确定与验证（严格无前视口径）。

候选稳健规则（仅用 D0 收盘已知信息）：
  R1 = 前20日跌幅 > 10%（超跌反弹）
  R2 = 振幅 >= 12% + 前20日跌 > 10%
  R3 = 收盘位 >= 0.8 + 前20日跌 > 10%
  R4 = 信号日涨 0~3% + 前20日跌 > 10%
输出：
  - 2026 年内表现
  - 全历史跨年度表现（训练/测试分离已验证）
  - 退出指标对比
  - 介入时点对比
"""
import json
from collections import defaultdict

import numpy as np

DS = '/Users/whyszsy/hikyuu/tools/hk_pattern/_hist_dataset.json'
SRC = '/tmp/hk_2026.json'
OUT = '/Users/whyszsy/hikyuu'
HOLDS = (1, 2, 3, 5, 8, 10)


def agg(vals):
    v = np.array([x for x in vals if x is not None], dtype=float)
    if len(v) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(v), avg=v.mean(), med=float(np.median(v)),
                win=float((v > 0).mean() * 100))


RULES = {
    'R1 前20日跌>10%': lambda r: r['pre20'] < -10,
    'R2 振幅>=12% + 前20日跌>10%': lambda r: r['amp'] >= 12 and r['pre20'] < -10,
    'R3 收盘位>=0.8 + 前20日跌>10%': lambda r: r['cpos'] >= 0.8 and r['pre20'] < -10,
    'R4 信号日涨0~3% + 前20日跌>10%': lambda r: 0 <= r['chg'] < 3 and r['pre20'] < -10,
    'R5 倍数>=8 + 前20日跌>10%': lambda r: r['vr'] >= 8 and r['pre20'] < -10,
}


def main():
    rows = json.load(open(DS))
    rows = [r for r in rows if r['date'] < '2026-11-18']
    y2026 = [r for r in rows if r['date'] >= '2026-01-01']
    print('全历史', len(rows), ' 2026年内', len(y2026))

    print('\n=== 各规则在 2026 年内 vs 全历史的表现 ===')
    print('%-30s %-6s %-26s %-26s' % ('规则', '持有', '2026年内', '全历史'))
    for nm, fn in RULES.items():
        for H in (1, 3, 5, 10):
            s26 = [r for r in y2026 if fn(r)]
            sall = [r for r in rows if fn(r)]
            a1 = agg([r.get('h%d' % H) for r in s26])
            a2 = agg([r.get('h%d' % H) for r in sall])
            if a1['avg'] is None or a2['avg'] is None:
                continue
            c1 = 'up' if a1['avg'] > 0 else 'down'
            c2 = 'up' if a2['avg'] > 0 else 'down'
            print('%-30s %-6d %s%7.2f%%/%5.1f%%(n=%-5d) %s%7.2f%%/%5.1f%%(n=%-6d)'
                  % (nm, H, c1, a1['avg'], a1['win'], a1['n'], c2, a2['avg'], a2['win'], a2['n']))

    # ---- 选定规则 R1/R2 的跨年度稳定性 ----
    for nm in ('R1 前20日跌>10%', 'R2 振幅>=12% + 前20日跌>10%'):
        fn = RULES[nm]
        print('\n=== %s 跨年度稳定性（持有 5 日 / 10 日）===' % nm)
        yr = defaultdict(list)
        for r in rows:
            if fn(r):
                yr[r['date'][:4]].append(r)
        for y in sorted(yr):
            s = yr[y]
            a5 = agg([r.get('h5') for r in s])
            a10 = agg([r.get('h10') for r in s])
            print('  %s n=%-6d 持5日 %+6.2f%%/%5.1f%%   持10日 %+6.2f%%/%5.1f%%'
                  % (y, len(s), a5['avg'], a5['win'], a10['avg'], a10['win']))

    # ---- 退出指标（全历史、严格无前视：D1 开盘买入，10 日窗口）----
    print('\n=== 退出指标对比（全历史事件，D1 开盘买入，10 日窗口）===')
    import hikyuu as hku
    hku.load_hikyuu()
    sm = hku.StockManager.instance()
    # 抽取需要的股票数据
    need = defaultdict(list)
    for r in rows:
        need[r['code']].append(r['date'])
    cache = {}
    for code, ds in need.items():
        st = sm.get_stock(code)
        if st is None:
            continue
        k = st.get_kdata(hku.Query(hku.Datetime(20150101), hku.Datetime(20261118), 'DAY',
                                   hku.Query.NO_RECOVER))
        if len(k) < 60:
            continue
        a = k.to_np()
        cache[code] = dict(
            o=a['open'].astype(float), c=a['close'].astype(float),
            h=a['high'].astype(float), lo=a['low'].astype(float),
            v=a['volume'].astype(float), dt=[str(x)[:10] for x in a['datetime']])

    def exit_eval(sub, label):
        acc = defaultdict(list)
        hit = defaultdict(int)
        for r in sub:
            d = cache.get(r['code'])
            if not d:
                continue
            try:
                i = d['dt'].index(r['date'])
            except ValueError:
                continue
            j = i + 1
            n = len(d['c'])
            if j + 1 >= n:
                continue
            c, h, lo, v = d['c'], d['h'], d['lo'], d['v']
            entry = d['o'][j]
            end = min(j + 10, n - 1)
            acc['fixed10'].append((c[end] / entry - 1) * 100)
            tp = sl = trail = ma = vs = comb = None
            peak = entry
            for k in range(j + 1, end + 1):
                if tp is None and c[k] / entry - 1 >= 0.08:
                    tp = k
                if sl is None and c[k] / entry - 1 <= -0.05:
                    sl = k
                peak = max(peak, h[k])
                if trail is None and c[k] / peak - 1 <= -0.05:
                    trail = k
                if ma is None and k >= 4 and c[k] < c[k - 4:k + 1].mean():
                    ma = k
                if vs is None and k >= 4 and v[k] < v[k - 4:k + 1].mean() * 0.6:
                    vs = k
                if comb is None and (c[k] / entry - 1 >= 0.08 or c[k] / entry - 1 <= -0.05):
                    comb = k
            for key, kk in (('tp8', tp), ('sl5', sl), ('trail5', trail), ('ma5', ma),
                            ('volshrink', vs), ('tp_sl', comb)):
                acc[key].append((c[kk] / entry - 1) * 100 if kk is not None else (c[end] / entry - 1) * 100)
                if kk is not None:
                    hit[key] += 1
        names = {'fixed10': '固定持有10日', 'tp8': '止盈+8%', 'sl5': '止损-5%',
                 'trail5': '移动止盈(回撤5%)', 'ma5': '跌破5日均线',
                 'volshrink': '量能萎缩', 'tp_sl': '止盈8/止损5组合'}
        print('--- %s (n=%d) ---' % (label, len(sub)))
        out = {}
        for key in ['fixed10', 'tp8', 'sl5', 'trail5', 'ma5', 'volshrink', 'tp_sl']:
            a = agg(acc[key])
            out[key] = dict(a, hit=hit[key] / max(1, len(acc[key])) * 100)
            print('  %-20s 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%  触发率%5.1f%%'
                  % (names[key], a['avg'], a['med'], a['win'], out[key]['hit']))
        return out

    exit_all = exit_eval(rows, '全部事件')
    exit_r1 = exit_eval([r for r in rows if RULES['R1 前20日跌>10%'](r)], 'R1 前20日跌>10%')
    exit_r2 = exit_eval([r for r in rows if RULES['R2 振幅>=12% + 前20日跌>10%'](r)],
                        'R2 振幅>=12% + 前20日跌>10%')

    json.dump({'exit_all': exit_all, 'exit_r1': exit_r1, 'exit_r2': exit_r2},
              open(OUT + '/tools/hk_pattern/_final_exit.json', 'w'), default=float)
    print('\n完成')


if __name__ == '__main__':
    main()
