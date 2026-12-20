#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""个股走势回测与上涨概率分析。

<b>分析维度</b>
  1. <b>全历史无条件基准</b>：该股每根 K 线的前瞻收益（作为对照）
  2. <b>形态样本</b>：涨停 / 多连板 / 超跌反弹 等形态的历史表现
  3. <b>条件扫描</b>：在形态样本上扫描技术指标条件，找出真正有区分度的组合
  4. <b>当前判定</b>：把当前形态与历史同形态样本对照，给出概率

<b>重要</b>：个股的历史样本天然稀少，结论的统计意义有限。脚本会明确标注样本量，
并在样本不足时给出警告。

用法：
    python3 stock_probability_backtest.py sz300608
    python3 stock_probability_backtest.py sz300608 --min-n 20
"""
import argparse
import sqlite3
import sys

import h5py

BASE = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
PRICE_SCALE = 1000.0
DAY_DIV = 10000
HOLDS = [1, 2, 3, 5, 10, 20]


def load_day(code, market):
    path = '%s/%s_day.h5' % (BASE, market)
    pure = code[2:] if code[:2].lower() == market.lower() else code
    with h5py.File(path, 'r') as f:
        node = f['data'].get(market.upper() + pure)
        if node is None:
            return []
        a = node[:]
    n = len(a)
    return [(int(a['datetime'][i]) // DAY_DIV,
             float(a['openPrice'][i]) / PRICE_SCALE,
             float(a['highPrice'][i]) / PRICE_SCALE,
             float(a['lowPrice'][i]) / PRICE_SCALE,
             float(a['closePrice'][i]) / PRICE_SCALE,
             float(a['transCount'][i])) for i in range(n)]


def load_names():
    out = {}
    try:
        conn = sqlite3.connect('file:%s/stock.db?mode=ro' % BASE, uri=True)
        for row in conn.execute('select code, name from Stock'):
            out[str(row[0])] = row[1] or ''
        conn.close()
    except Exception:
        pass
    return out


def ema(data, period):
    out = []
    k = 2.0 / (period + 1)
    for i, v in enumerate(data):
        if i == 0:
            out.append(v)
        elif i < period - 1:
            out.append(sum(data[:i + 1]) / (i + 1))
        else:
            out.append((v - out[-1]) * k + out[-1])
    return out


def macd(closes, fast=12, slow=26, signal=9):
    ef, es = ema(closes, fast), ema(closes, slow)
    dif = [a - b for a, b in zip(ef, es)]
    dea = ema(dif, signal)
    return dif, dea, [(d - e) * 2 for d, e in zip(dif, dea)]


def sma(data, n):
    out = []
    s = 0.0
    for i, v in enumerate(data):
        s += v
        if i >= n:
            s -= data[i - n]
        out.append(s / min(i + 1, n))
    return out


def rsi(closes, n=14):
    out = [None] * len(closes)
    if len(closes) <= n:
        return out
    g = al = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        g += max(d, 0)
        al += max(-d, 0)
    ag, alv = g / n, al / n
    out[n] = 100.0 if alv == 0 else 100 - 100 / (1 + ag / alv)
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        alv = (alv * (n - 1) + max(-d, 0)) / n
        out[i] = 100.0 if alv == 0 else 100 - 100 / (1 + ag / alv)
    return out


def kdj(highs, lows, closes, n=9, m1=3, m2=3):
    k_l, d_l, j_l = [], [], []
    k = d = 50.0
    for i in range(len(closes)):
        lo = min(lows[max(0, i - n + 1):i + 1])
        hi = max(highs[max(0, i - n + 1):i + 1])
        rsv = 50.0 if hi == lo else (closes[i] - lo) / (hi - lo) * 100
        k = (m1 - 1) / m1 * k + 1 / m1 * rsv
        d = (m2 - 1) / m2 * d + 1 / m2 * k
        k_l.append(k)
        d_l.append(d)
        j_l.append(3 * k - 2 * d)
    return k_l, d_l, j_l


class Feats:
    """一次性算好所有 bar 的技术特征。"""

    def __init__(self, rows):
        self.rows = rows
        n = len(rows)
        closes = [r[4] for r in rows]
        highs = [r[2] for r in rows]
        lows = [r[3] for r in rows]
        vols = [r[5] for r in rows]
        self.ma5 = sma(closes, 5)
        self.ma10 = sma(closes, 10)
        self.ma20 = sma(closes, 20)
        self.ma60 = sma(closes, 60) if n >= 60 else [None] * n
        self.dif, self.dea, self.bar = macd(closes)
        self.rsi6 = rsi(closes, 6)
        self.rsi14 = rsi(closes, 14)
        self.k, self.d, self.j = kdj(highs, lows, closes)
        self.vma5 = sma(vols, 5)
        # 连板数
        self.boards = []
        b = 0
        for i in range(n):
            up = i >= 1 and closes[i] / closes[i - 1] - 1 >= 0.197
            b = b + 1 if up else 0
            self.boards.append(b)

    def get(self, i):
        r = self.rows[i]
        c = r[4]
        rng = r[2] - r[3]
        vma = self.vma5[i]
        d = dict(
            close=c, open=r[1], high=r[2], low=r[3], vol=r[5],
            ma5=self.ma5[i], ma10=self.ma10[i], ma20=self.ma20[i], ma60=self.ma60[i],
            dif=self.dif[i], dea=self.dea[i], bar=self.bar[i],
            rsi6=self.rsi6[i], rsi14=self.rsi14[i], k=self.k[i], d=self.d[i], j=self.j[i],
            vol_ratio=r[5] / vma if vma and vma > 0 else None,
            seal=(c - r[3]) / rng if rng > 0 else None,
            boards=self.boards[i],
        )
        for hd, key in ((5, 'ret5'), (10, 'ret10'), (20, 'ret20')):
            d[key] = (c / self.rows[i - hd][4] - 1) * 100 if i >= hd else None
        hi60 = max(x[2] for x in self.rows[max(0, i - 59):i + 1])
        d['dist_hi'] = (c / hi60 - 1) * 100
        d['above_ma5'] = c > self.ma5[i]
        d['above_ma10'] = c > self.ma10[i]
        d['above_ma20'] = c > self.ma20[i]
        d['macd_gold'] = self.dif[i] > self.dea[i]
        d['macd_red'] = self.bar[i] > 0
        d['kdj_gold'] = self.k[i] > self.d[i]
        d['rsi6_lt30'] = self.rsi6[i] is not None and self.rsi6[i] < 30
        d['rsi6_lt50'] = self.rsi6[i] is not None and self.rsi6[i] < 50
        d['kdj_j_lt0'] = self.j[i] < 0
        d['vol_expand'] = d['vol_ratio'] is not None and d['vol_ratio'] > 1.5
        d['vol_shrink'] = d['vol_ratio'] is not None and d['vol_ratio'] < 0.8
        return d


def fwd(rows, i, holds=HOLDS):
    base = rows[i][4]
    out = {}
    for hd in holds:
        j = i + hd
        out[hd] = (rows[j][4] / base - 1) * 100 if (j < len(rows) and base) else None
    if i + 1 < len(rows):
        nxt = rows[i + 1]
        out['gap'] = (nxt[1] / base - 1) * 100
        out['broke'] = nxt[3] < base
    else:
        out['gap'] = out['broke'] = None
    return out


def stat(vals):
    v = sorted(x for x in vals if x is not None)
    if not v:
        return None
    return dict(n=len(v), mean=sum(v) / len(v), med=v[len(v) // 2],
                win=len([x for x in v if x > 0]) * 100.0 / len(v),
                best=v[-1], worst=v[0])


def fmt(s):
    return 'n/a' if not s else '{:.2f}%/{:.0f}%'.format(s['mean'], s['win'])


def print_dist(title, fwd_list, holds=HOLDS, indent='  '):
    print('\n{}{}'.format(indent, title))
    print('{}  {:<8}{:>8}{:>10}{:>10}{:>10}{:>10}{:>10}'.format(
        indent, '持有', '样本', '均值%', '中位%', '胜率%', '最大%', '最小%'))
    for hd in holds:
        s = stat([f.get(hd) for f in fwd_list])
        if not s:
            continue
        print('{}  {:<8}{:>8}{:>10.2f}{:>10.2f}{:>10.1f}{:>10.2f}{:>10.2f}'.format(
            indent, '{}日'.format(hd), s['n'], s['mean'], s['med'], s['win'],
            s['best'], s['worst']))


def main():
    ap = argparse.ArgumentParser(description='个股走势回测与上涨概率分析')
    ap.add_argument('code')
    ap.add_argument('--market', default='')
    ap.add_argument('--min-n', type=int, default=10,
                    help='低于该样本量时给出统计警告')
    args = ap.parse_args()

    code = args.code
    market = args.market or ('sh' if code.startswith(('60', '68')) else
                             ('bj' if code.startswith(('4', '8', '92')) else 'sz'))
    if code[:2].lower() in ('sh', 'sz', 'bj'):
        code = code[2:]
    names = load_names()
    rows = load_day(code, market)
    if not rows:
        print('no data for {}'.format(args.code))
        return 1

    name = names.get(code, '')
    n = len(rows)
    last = n - 1
    ft = Feats(rows)

    print('=' * 104)
    print('{} ({})   {} ~ {}   共 {} 根日K'.format(
        name, code, rows[0][0], rows[-1][0], n))
    print('=' * 104)

    # ── 一、当前状态 ──
    f = ft.get(last)
    print('\n【一】当前技术状态（{}）'.format(rows[last][0]))
    print('  收盘 {:.2f}  开盘 {:.2f}  最高 {:.2f}  最低 {:.2f}  量 {:.0f}'.format(
        f['close'], f['open'], f['high'], f['low'], f['vol']))
    print('  MA5 {:.2f}  MA10 {:.2f}  MA20 {:.2f}  MA60 {}'.format(
        f['ma5'], f['ma10'], f['ma20'],
        '{:.2f}'.format(f['ma60']) if f['ma60'] else 'n/a'))
    print('  MACD  DIF {:.4f}  DEA {:.4f}  BAR {:.4f}  ({})'.format(
        f['dif'], f['dea'], f['bar'], '红柱' if f['macd_red'] else '绿柱'))
    print('  RSI6 {}  RSI14 {}   KDJ  K={:.1f} D={:.1f} J={:.1f}'.format(
        '{:.1f}'.format(f['rsi6']) if f['rsi6'] else 'n/a',
        '{:.1f}'.format(f['rsi14']) if f['rsi14'] else 'n/a',
        f['k'], f['d'], f['j']))
    print('  量比 {:.2f}   收盘在振幅中 {:.0%}   距60日高点 {:+.1f}%   连板 {} 板'.format(
        f['vol_ratio'] or 0, f['seal'] or 0, f['dist_hi'], f['boards']))
    print('  近5/10/20日涨幅 {:+.1f}% / {:+.1f}% / {:+.1f}%'.format(
        f['ret5'] or 0, f['ret10'] or 0, f['ret20'] or 0))

    # ── 二、全历史基准 ──
    all_fwd = [fwd(rows, i) for i in range(n - 1)]
    print('\n【二】全历史无条件基准（每根 K 线都算一次）')
    print_dist('基准', all_fwd)

    # ── 三、各种形态样本 ──
    patterns = {
        '涨停（任意）': [i for i in range(n - 1) if ft.boards[i] >= 1],
        '两连板及以上': [i for i in range(n - 1) if ft.boards[i] >= 2],
        '三连板及以上': [i for i in range(n - 1) if ft.boards[i] >= 3],
        '放量上涨(量比>1.5)': [i for i in range(n - 1)
                         if (ft.get(i)['vol_ratio'] or 0) > 1.5],
        '超跌反弹(RSI6<30)': [i for i in range(n - 1)
                          if ft.rsi6[i] is not None and ft.rsi6[i] < 30],
        '站上MA20': [i for i in range(n - 1) if ft.rows[i][4] > ft.ma20[i]],
    }
    print('\n【三】各形态的历史表现（信号日收盘买入，按收盘价算前瞻收益）')
    for label, idxs in patterns.items():
        sub = [fwd(rows, i) for i in idxs]
        if len(sub) < 2:
            continue
        print('\n  ▶ {} —— {} 次'.format(label, len(sub)))
        print_dist('', sub, indent='   ')
        if len(sub) < args.min_n:
            print('    ⚠ 样本仅 {} 个，统计意义有限'.format(len(sub)))

    # ── 四、条件扫描（在「涨停」样本上）──
    zt_idx = patterns['涨停（任意）']
    zt_fwd = [fwd(rows, i) for i in zt_idx]
    print('\n【四】条件扫描：在 {} 次涨停样本上寻找有区分度的条件'.format(len(zt_fwd)))
    conds = [
        ('次日高开>3%', lambda d, ff: (ff.get('gap') or 0) > 3),
        ('次日高开0~3%', lambda d, ff: 0 <= (ff.get('gap') or 0) <= 3),
        ('次日低开', lambda d, ff: (ff.get('gap') or 0) < 0),
        ('次日守住(不破板)', lambda d, ff: ff.get('broke') is False),
        ('次日破板', lambda d, ff: ff.get('broke') is True),
        ('放量(量比>1.5)', lambda d, ff: (d['vol_ratio'] or 0) > 1.5),
        ('缩量(量比<0.8)', lambda d, ff: d['vol_ratio'] is not None and d['vol_ratio'] < 0.8),
        ('MACD金叉(DIF>DEA)', lambda d, ff: d['macd_gold']),
        ('MACD红柱', lambda d, ff: d['macd_red']),
        ('KDJ金叉(K>D)', lambda d, ff: d['kdj_gold']),
        ('站上MA5', lambda d, ff: d['above_ma5']),
        ('站上MA10', lambda d, ff: d['above_ma10']),
        ('站上MA20', lambda d, ff: d['above_ma20']),
        ('RSI6<30(超卖)', lambda d, ff: d['rsi6_lt30']),
        ('RSI6<50', lambda d, ff: d['rsi6_lt50']),
        ('KDJ J<0(深度超卖)', lambda d, ff: d['kdj_j_lt0']),
        ('收盘在振幅中>60%', lambda d, ff: d['seal'] is not None and d['seal'] > 0.6),
        ('收盘在振幅中<40%', lambda d, ff: d['seal'] is not None and d['seal'] < 0.4),
        ('距60日高点>-5%', lambda d, ff: d['dist_hi'] > -5),
        ('距60日高点<-20%', lambda d, ff: d['dist_hi'] < -20),
    ]
    print('  {:<24}{:>7}{:>16}{:>16}{:>12}'.format(
        '条件', '样本', '1日 均值/胜率', '3日 均值/胜率', '3日区分度'))
    base3 = stat([x.get(3) for x in zt_fwd])
    for label, fn in conds:
        sub = [(ft.get(i), ff) for i, ff in zip(zt_idx, zt_fwd) if fn(ft.get(i), ff)]
        if len(sub) < 3:
            continue
        s1 = stat([x[1].get(1) for x in sub])
        s3 = stat([x[1].get(3) for x in sub])
        d3 = (s3['mean'] - base3['mean']) if (s3 and base3) else 0
        print('  {:<24}{:>7}{:>16}{:>16}{:>12.2f}'.format(
            label, len(sub), fmt(s1), fmt(s3), d3))

    # ── 五、当前形态判定 ──
    print('\n【五】当前形态与历史同形态样本对照')
    # 找出最近一次涨停
    last_zt = None
    for i in range(last, 0, -1):
        if ft.boards[i] >= 1:
            last_zt = i
            break
    if last_zt is None:
        print('  最近无涨停')
    else:
        t0 = rows[last_zt]
        nxt = rows[last_zt + 1] if last_zt + 1 < n else None
        print('  最近涨停日 {}（收 {:.2f}，{} 板）'.format(
            t0[0], t0[4], ft.boards[last_zt]))
        if nxt:
            gap = (nxt[1] / t0[4] - 1) * 100
            broke = nxt[3] < t0[4]
            print('  次日 {}: 开 {:.2f} 高 {:.2f} 低 {:.2f} 收 {:.2f}  量 {:.0f}'.format(
                nxt[0], nxt[1], nxt[2], nxt[3], nxt[4], nxt[5]))
            print('  高开 {:+.1f}%   {}'.format(
                gap, '破板（最低 {} < T0 收盘 {:.2f}）'.format(nxt[3], t0[4])
                if broke else '守住 T0 收盘'))
            # 同形态样本：同样的破板/守住 + 同样的连板数
            same = []
            for i in zt_idx:
                if i + 1 >= n - 1:
                    continue
                b = rows[i + 1][3] < rows[i][4]
                if b == broke and ft.boards[i] == ft.boards[last_zt]:
                    same.append(fwd(rows, i))
            if len(same) >= 3:
                print('\n  历史同形态（同 {} 板 + 同 {}）样本 {} 个:'.format(
                    ft.boards[last_zt], '破板' if broke else '守住', len(same)))
                print_dist('同形态前瞻收益', same, indent='   ')
            else:
                print('\n  历史同形态样本不足（{} 个），无法给出概率'.format(len(same)))

    # ── 六、当前超买程度 ──
    print('\n【六】当前超买诊断（决定是追还是等）')
    diag = []
    if f['rsi6'] and f['rsi6'] > 80:
        diag.append('RSI6 {:.0f} > 80，严重超买'.format(f['rsi6']))
    elif f['rsi6'] and f['rsi6'] > 70:
        diag.append('RSI6 {:.0f} > 70，超买'.format(f['rsi6']))
    if f['j'] > 100:
        diag.append('KDJ J={:.0f} > 100，严重超买'.format(f['j']))
    elif f['j'] > 80:
        diag.append('KDJ J={:.0f} > 80，超买'.format(f['j']))
    if f['ret5'] and f['ret5'] > 25:
        diag.append('5日涨幅 {:+.1f}% > 25%，短期涨幅过大'.format(f['ret5']))
    if f['dist_hi'] > -5:
        diag.append('距60日高点仅 {:+.1f}%，处于高位'.format(f['dist_hi']))
    if f['vol_ratio'] and f['vol_ratio'] > 2:
        diag.append('量比 {:.1f} > 2，放量'.format(f['vol_ratio']))
    if f['seal'] is not None and f['seal'] < 0.4:
        diag.append('收盘仅在振幅 {:.0%} 处，冲高回落'.format(f['seal']))
    if not diag:
        diag.append('无明显超买信号')
    for d in diag:
        print('  · {}'.format(d))

    return 0


if __name__ == '__main__':
    sys.exit(main())
