# -*- coding: utf-8 -*-
"""2026 年以来「当日换手率 ≥ 前一日 5 倍」事件的全市场回测。

换手率口径：
  主口径 = 成交量倍数（单日流通股本不变时与换手率倍数等价）
  交叉验证 = 成交额 / 流通市值（流通股本由东财流通市值÷现价推算）

输出：
  1) 事件明细（含各介入时点 × 持有期收益、退出规则收益）
  2) 介入时点 × 持有期 矩阵
  3) 退出指标对比
  4) 稳健性检验
"""
import csv
import json

import numpy as np

SRC = '/tmp/hk_2026.json'
META = '/tmp/em_stock_meta.json'
OUT_DIR = '/Users/whyszsy/hikyuu'
RATIO = 5.0
ENTRY_OFFSETS = [1, 2, 3, 4, 5, 6, 7, 8, 10]
HOLD_DAYS = list(range(1, 13))
ENTRY_LABEL = {o: ('信号次日' if o == 1 else '信号后第%d日' % o) for o in ENTRY_OFFSETS}


def load():
    data = json.load(open(SRC))
    meta = json.load(open(META))
    return data, meta


def to_arrays(bars):
    o = np.array([b['open'] for b in bars], dtype=float)
    c = np.array([b['close'] for b in bars], dtype=float)
    h = np.array([b['high'] for b in bars], dtype=float)
    lo = np.array([b['low'] for b in bars], dtype=float)
    v = np.array([b['volume'] for b in bars], dtype=float)
    amt = np.array([b['amount'] for b in bars], dtype=float)
    return o, c, h, lo, v, amt


def detect_vol(c, v, i):
    """成交量倍数口径：v[i] >= v[i-1] * RATIO"""
    if v[i - 1] <= 0 or v[i] <= 0:
        return False
    return v[i] / v[i - 1] >= RATIO


def detect_turnover(amt, float_shares, i):
    """真实换手率口径：amt[i]/float_shares 相对前一日的倍数"""
    if not float_shares or float_shares <= 0:
        return None
    t0 = amt[i - 1] / float_shares
    t1 = amt[i] / float_shares
    if t0 <= 0:
        return None
    return t1 / t0


def exit_rules(o, c, h, lo, v, j, hold_max=10):
    """在 j 买入后的 hold_max 日内，比较各类退出规则"""
    n = len(c)
    if j + 1 >= n:
        return None
    entry = c[j]
    res = {}

    # 固定持有到窗口末
    end = min(j + hold_max, n - 1)
    res['fixed'] = (c[end] / entry - 1) * 100

    # 止盈 +8%（按收盘价判定，保守可执行）
    tp = None
    for k in range(j + 1, end + 1):
        if c[k] / entry - 1 >= 0.08:
            tp = k
            break
    res['tp8'] = (c[tp] / entry - 1) * 100 if tp is not None else res['fixed']
    res['tp8_hit'] = 1 if tp is not None else 0

    # 止损 -5%（按收盘价判定）
    sl = None
    for k in range(j + 1, end + 1):
        if c[k] / entry - 1 <= -0.05:
            sl = k
            break
    res['sl5'] = (c[sl] / entry - 1) * 100 if sl is not None else res['fixed']
    res['sl5_hit'] = 1 if sl is not None else 0

    # 移动止盈：自最高价回撤 5%（按收盘价判定）
    peak = entry
    trail = None
    for k in range(j + 1, end + 1):
        peak = max(peak, h[k])
        if c[k] / peak - 1 <= -0.05:
            trail = k
            break
    res['trail5'] = (c[trail] / entry - 1) * 100 if trail is not None else res['fixed']
    res['trail5_hit'] = 1 if trail is not None else 0

    # 跌破 5 日均线收盘
    ma_exit = None
    for k in range(j + 1, end + 1):
        if k >= 4:
            w = c[k - 4:k + 1]
            if c[k] < w.mean():
                ma_exit = k
                break
    res['ma5'] = (c[ma_exit] / entry - 1) * 100 if ma_exit is not None else res['fixed']
    res['ma5_hit'] = 1 if ma_exit is not None else 0

    # 量能萎缩：成交量 < 5 日均量 × 0.6
    vol_exit = None
    for k in range(j + 1, end + 1):
        if k >= 4:
            w = v[k - 4:k + 1]
            if v[k] < w.mean() * 0.6:
                vol_exit = k
                break
    res['volshrink'] = (c[vol_exit] / entry - 1) * 100 if vol_exit is not None else res['fixed']
    res['volshrink_hit'] = 1 if vol_exit is not None else 0

    # 组合：+8% 止盈 或 -5% 止损（先触发者）
    comb = None
    for k in range(j + 1, end + 1):
        if c[k] / entry - 1 >= 0.08 or c[k] / entry - 1 <= -0.05:
            comb = k
            break
    res['tp_sl'] = (c[comb] / entry - 1) * 100 if comb is not None else res['fixed']
    res['tp_sl_hit'] = 1 if comb is not None else 0
    return res


def main():
    data, meta = load()
    rows = []
    n_detect = 0
    for code, rec in data.items():
        bars = rec['bars']
        if len(bars) < 25:
            continue
        name = rec.get('name') or meta.get(code, {}).get('name', '')
        if 'ST' in name or '退' in name:
            continue
        o, c, h, lo, v, amt = to_arrays(bars)
        fs = rec.get('float_shares')
        for i in range(1, len(c)):
            if not detect_vol(c, v, i):
                continue
            tr_ratio = detect_turnover(amt, fs, i)
            n_detect += 1
            row = dict(
                code=code, name=name,
                industry=rec.get('industry') or meta.get(code, {}).get('industry', ''),
                region=rec.get('region') or meta.get(code, {}).get('region', ''),
                concepts=rec.get('concepts') or meta.get(code, {}).get('concepts', ''),
                signal_date=bars[i]['date'], prev_date=bars[i - 1]['date'],
                vol_ratio=v[i] / v[i - 1],
                turnover_ratio=round(tr_ratio, 3) if tr_ratio else None,
                signal_open=o[i], signal_close=c[i], signal_high=h[i], signal_low=lo[i],
                signal_chg=round((c[i] / c[i - 1] - 1) * 100, 3),
                signal_amp=round((h[i] - lo[i]) / c[i - 1] * 100, 3),
                signal_vol=v[i], signal_amount=amt[i],
                float_mv=round(fs * c[i]) if fs else None)
            # 各介入时点 × 持有期
            # 收盘买入口径：第 j 日收盘买入，持有 H 个交易日 → 第 j+H 日收盘卖出
            for off in ENTRY_OFFSETS:
                j = i + off
                for hold in HOLD_DAYS:
                    k = j + hold
                    row['e%d_h%d' % (off, hold)] = round((c[k] / c[j] - 1) * 100,
                                                         3) if (j < len(c) and k < len(c)) else None
                # 次日开盘买入口径：第 j 日开盘买入，持有 H 个交易日（含当日）→ 第 j+H-1 日收盘卖出
                for hold in HOLD_DAYS:
                    k = j + hold - 1
                    row['eo%d_h%d' % (off, hold)] = round((c[k] / o[j] - 1) * 100,
                                                          3) if (j < len(c) and k < len(c)) else None
            # 退出规则（信号次日收盘买入）
            er = exit_rules(o, c, h, lo, v, i + 1, 10)
            if er:
                for k2, v2 in er.items():
                    row['x_' + k2] = round(v2, 3) if isinstance(v2, float) else v2
            rows.append(row)
    print('检测到事件', n_detect, '有效记录', len(rows))
    json.dump(rows, open(OUT_DIR + '/tools/hk_pattern/_turnover5x_events.json', 'w'), ensure_ascii=False)
    cols = list(rows[0].keys())
    with open(OUT_DIR + '/turnover5x_events_2026.csv', 'w', newline='', encoding='utf-8-sig') as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    print('已写出 turnover5x_events_2026.csv', len(rows))
    return rows


if __name__ == '__main__':
    main()
