# -*- coding: utf-8 -*-
"""用 Claw 的 venv 跑它自己的缠论函数，输出结构供对账比对。

<b>为什么需要单独一个脚本</b>：Claw 的 <code>chanlun_monitor.py</code> 依赖
<code>loguru</code> / <code>yaml</code>，只装在它自己的 venv 里；
本机 python3 装不了 loguru。故用<b>它的 venv 解释器</b>跑这个脚本，
把 merge/fenxing/bi 的结果 dump 成 JSON，hikyuu 侧再逐项比对。

用法（由 <code>_test_chanlun_cross.py</code> 调用）：
    /Users/whyszsy/CodeBuddy/Claw/trading-system/venv/bin/python \
        tools/hk_pattern/_claw_dump.py <bars.json>
"""
import json
import sys

CLAW = '/Users/whyszsy/CodeBuddy/Claw/trading-system'


def main():
    bars_path = sys.argv[1]
    out_path = sys.argv[2] if len(sys.argv) > 2 else ''
    with open(bars_path, encoding='utf-8') as f:
        raw = json.load(f)

    sys.path.insert(0, CLAW)
    import chanlun_monitor as claw  # noqa: E402

    bars = [dict(date=b['key'], high=b['high'], low=b['low'], close=b['close'])
            for b in raw]
    merged = claw.merge_klines(bars)
    fx = claw.find_fenxing(merged)
    bis = claw.build_bi(fx, min_gap=4, min_pct=0.5)

    from data_feed import calc_macd
    _dif, _dea, bar = calc_macd([b['close'] for b in bars])
    idx = {b['date']: i for i, b in enumerate(bars)}
    areas = [claw.bi_area(b, idx, bar) for b in bis]

    out = dict(
        n_merged=len(merged),
        merged=[[m['date'], m['high'], m['low'], m['close']] for m in merged],
        fenxing=[[f['type'], f['price'], f['date']] for f in fx],
        bi=[[b['dir'], b['start']['date'], b['start']['price'],
             b['end']['date'], b['end']['price'], b['pct']] for b in bis],
        macd_bar=bar,
        bi_area=areas,
    )
    if out_path:
        with open(out_path, 'w', encoding='utf-8') as f:
            json.dump(out, f)
    else:
        print(json.dumps(out))


if __name__ == '__main__':
    main()
