# -*- coding: utf-8 -*-
"""全历史（2015-01 ~ 2026-11）验证「换手 5 倍突增 + 次日跳空」策略。

用 hikyuu 本地全历史日线，成交量倍数作为换手率倍数的等价口径。
同时做可成交性检验：剔除次日一字涨停开盘（涨停开盘买不到）的样本。
"""
import json
from collections import defaultdict

import numpy as np
import hikyuu as hku

START = hku.Datetime(20150101)
END = hku.Datetime(20261118)
RATIO = 5.0
OUT = '/Users/whyszsy/hikyuu/tools/hk_pattern/_gap_full_history.json'


def agg(vals):
    v = np.array([x for x in vals if x is not None], dtype=float)
    if len(v) == 0:
        return dict(n=0, avg=None, med=None, win=None)
    return dict(n=len(v), avg=v.mean(), med=float(np.median(v)),
                win=float((v > 0).mean() * 100))


def main():
    hku.load_hikyuu()
    sm = hku.StockManager.instance()
    ev = []
    base_n = defaultdict(int)
    base_s = defaultdict(float)
    base_w = defaultdict(int)
    done = 0
    for st in sm.get_stock_list():
        # A 股类全市场：主板(1) + 创业板(8) + 科创板(9)
        if st.type not in (1, 8, 9) or st.market_code[:2].lower() not in ('sh', 'sz', 'bj'):
            continue
        if 'ST' in st.name or '退' in st.name:
            continue
        try:
            k = st.get_kdata(hku.Query(START, END, 'DAY', hku.Query.NO_RECOVER))
        except Exception:
            continue
        if len(k) < 200:
            continue
        a = k.to_np()
        o = a['open'].astype(float)
        c = a['close'].astype(float)
        h = a['high'].astype(float)
        lo = a['low'].astype(float)
        v = a['volume'].astype(float)
        dt = a['datetime']
        n = len(c)
        # 基准：任意日开盘买入，持有 H 日收盘卖出
        for H in (1, 2, 3, 5, 8, 10):
            for i in range(0, n - H):
                base_n[H] += 1
                r = c[i + H] / o[i] - 1
                base_s[H] += r
                base_w[H] += 1 if r > 0 else 0
        for i in range(1, n - 1):
            if v[i - 1] <= 0 or v[i] / v[i - 1] < RATIO:
                continue
            j = i + 1
            gap = (o[j] / c[i] - 1) * 100
            # 可成交性：次日一字板（开盘=最高=最低=收盘）视为涨停开盘买不到
            one_word = (o[j] == h[j] and o[j] == lo[j] and o[j] == c[j])
            limit_open = c[i] > 0 and (o[j] / c[i] - 1) * 100 >= 9.5
            row = dict(code=st.market_code, date=str(dt[i])[:10], gap=gap,
                       one_word=bool(one_word), limit_open=bool(limit_open))
            for H in (1, 2, 3, 5, 8, 10):
                kk = j + H
                row['h%d' % H] = float(c[kk] / o[j] - 1) * 100 if kk < n else None
            ev.append(row)
        done += 1
        if done % 800 == 0:
            print('done', done, 'events', len(ev), flush=True)
    json.dump(ev, open(OUT, 'w'))
    print('全历史事件', len(ev))

    # 基准
    print('\n=== 全历史基准（任意日开盘买入，持有 H 日）===')
    for H in (1, 2, 3, 5, 8, 10):
        print('  持有%2d日  n=%-10d 均值%+6.2f%%  胜率%5.1f%%'
              % (H, base_n[H], base_s[H] / base_n[H] * 100, base_w[H] / base_n[H] * 100))

    # 跳空分层
    print('\n=== 全历史：跳空分层 × 持有期 ===')
    buckets = [(-99, -5), (-5, -3), (-3, 0), (0, 2), (2, 4), (4, 9), (9, 99)]
    lab = {(-99, -5): '<-5%', (-5, -3): '-5~-3%', (-3, 0): '-3~0%',
           (0, 2): '0~2%', (2, 4): '2~4%', (4, 9): '4~9%', (9, 99): '>9%'}
    hs = (1, 2, 3, 5, 8, 10)
    print('%-10s' % '跳空\\持有', ''.join('%13s' % ('%d日' % H) for H in hs))
    for lo_, hi_ in buckets:
        sub = [r for r in ev if lo_ <= r['gap'] < hi_]
        line = '%-10s' % lab[(lo_, hi_)]
        for H in hs:
            a = agg([r['h%d' % H] for r in sub])
            line += '%13s' % ('%+.2f/%.0f%%' % (a['avg'], a['win'])) if a['avg'] is not None else '%13s' % '—'
        print(line + '  (n=%d)' % len(sub))

    # 阈值扫描
    print('\n=== 全历史：跳空阈值扫描 ===')
    print('%-8s' % '阈值', ''.join('%13s' % ('%d日' % H) for H in hs))
    for thr in (0, 2, 3, 5, 8):
        sub = [r for r in ev if r['gap'] > thr]
        line = '%-8s' % ('>%d%%' % thr)
        for H in hs:
            a = agg([r['h%d' % H] for r in sub])
            line += '%13s' % ('%+.2f/%.0f%%' % (a['avg'], a['win']))
        print(line + '  (n=%d)' % len(sub))

    # 可成交性检验：剔除涨停开盘 / 一字板
    print('\n=== 可成交性检验（跳空>3%）===')
    for label, sub in [
            ('全部', [r for r in ev if r['gap'] > 3]),
            ('剔除涨停开盘', [r for r in ev if r['gap'] > 3 and not r['limit_open']]),
            ('剔除一字板', [r for r in ev if r['gap'] > 3 and not r['one_word']]),
            ('剔除两者', [r for r in ev if r['gap'] > 3 and not r['limit_open'] and not r['one_word']])]:
        line = '  %-14s' % label
        for H in (1, 3, 5, 10):
            a = agg([r['h%d' % H] for r in sub])
            line += '  %d日 %+.2f%%/%.0f%%(n=%d)' % (H, a['avg'], a['win'], a['n'])
        print(line)

    # 年度稳定性
    print('\n=== 年度稳定性（跳空>3% / 持有3日，剔除涨停开盘）===')
    yr = defaultdict(list)
    for r in ev:
        if r['gap'] > 3 and not r['limit_open']:
            yr[r['date'][:4]].append(r['h3'])
    for y in sorted(yr):
        a = agg(yr[y])
        print('  %s  n=%-6d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
              % (y, a['n'], a['avg'], a['med'], a['win']))

    # 5 折交叉验证
    print('\n=== 5 折交叉验证（按信号年份分折，策略 = 跳空>3%/持有3日）===')
    days = sorted(set(r['date'] for r in ev))
    folds = [days[i::5] for i in range(5)]
    for i, fold in enumerate(folds):
        fs = set(fold)
        sub = [r for r in ev if r['date'] in fs and r['gap'] > 3 and not r['limit_open']]
        a = agg([r['h3'] for r in sub])
        print('  折%d  n=%-6d 均值%+6.2f%%  中位%+6.2f%%  胜率%5.1f%%'
              % (i + 1, a['n'], a['avg'], a['med'], a['win']))

    # 超额对比
    print('\n=== 策略 vs 基准（跳空>3%/持有3日，剔除涨停开盘）===')
    sub = [r for r in ev if r['gap'] > 3 and not r['limit_open']]
    a = agg([r['h3'] for r in sub])
    print('  策略 均值%+.2f%% 胜率%.1f%% (n=%d)  |  基准 均值%+.2f%% 胜率%.1f%% (n=%d)  |  超额%+.2f%%'
          % (a['avg'], a['win'], a['n'],
             base_s[3] / base_n[3] * 100, base_w[3] / base_n[3] * 100, base_n[3],
             a['avg'] - base_s[3] / base_n[3] * 100))


if __name__ == '__main__':
    main()
