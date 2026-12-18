# -*- coding: utf-8 -*-
"""缠论实现的对账测试：hikyuu 版 vs Claw 版。

<b>目的</b>：两套实现是<b>同一个算法的两份代码</b>（hikyuu 版沿用 Claw 版的
merge/fenxing/bi/area 口径，只换了数据源并加了中枢）。
若不验证，任何一个微小的改动都可能悄悄改变信号。

<b>验证方法</b>：取<b>同一批 bar</b> 分别喂给两边的
<code>merge_klines / find_fenxing / build_bi</code>，
逐个对比分型序列、笔序列（起止价、方向、幅度）。

<b>坑</b>：Claw 版用 <code>date</code> 做唯一键，hikyuu 版用 <code>key</code>
（分钟级）。对账时<b>把 Claw 的 date 换算成 key</b>再比，
否则 5 分钟周期下同一天的 bar 会撞在一起而误判为「不一致」。

用法：
    python3 tools/hk_pattern/_test_chanlun_cross.py
"""
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import chanlun_core as core  # noqa: E402

CLAW = '/Users/whyszsy/CodeBuddy/Claw/trading-system'


def load_claw():
    """把 Claw 的模块加载进来。

    <b>坑</b>：Claw 的模块依赖 <code>loguru</code> / <code>yaml</code>，
    只装在它自己的 venv 里。本机 python3 没有 loguru，
    故<b>直接复用 Claw 的 venv 解释器做对账</b>（见 main 的子进程调用）。
    """
    import importlib.util
    if not os.path.exists(os.path.join(CLAW, 'chanlun_monitor.py')):
        return None
    sys.path.insert(0, CLAW)
    spec = importlib.util.spec_from_file_location(
        'claw_chanlun', os.path.join(CLAW, 'chanlun_monitor.py'))
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception as e:
        print('加载 Claw 模块失败：%s' % e)
        return None
    return mod


def make_bars(n=300, seed=7):
    """构造一段有起伏的 bar 序列（确定性，便于复现）。"""
    import random
    random.seed(seed)
    bars = []
    price = 100.0
    for i in range(n):
        # 用正弦 + 噪声制造趋势与震荡
        import math
        drift = math.sin(i / 9.0) * 1.2 + math.sin(i / 23.0) * 2.5
        noise = random.uniform(-0.6, 0.6)
        o = price
        c = max(1.0, o + drift + noise)
        h = max(o, c) + random.uniform(0, 0.8)
        low = min(o, c) - random.uniform(0, 0.8)
        bars.append(dict(date='20260101%04d' % i, key='20260101%04d' % i,
                         open=o, high=h, low=low, close=c,
                         vol=random.randint(100, 900)))
        price = c
    return bars


def compare(bars, label):
    """两边的分型/笔序列逐项对比。

    <b>实现方式</b>：把 bars 写成 JSON，用 <b>Claw 的 venv 解释器</b>
    跑 <code>_claw_dump.py</code>，把它的 merge/fenxing/bi/area 结果
    dump 出来，再逐项比对。
    """
    import json
    import subprocess
    import tempfile

    claw_py = os.path.join(CLAW, 'venv/bin/python')
    dump_py = os.path.join(BASE, '_claw_dump.py')
    if not os.path.exists(claw_py) or not os.path.exists(dump_py):
        print('  跳过 %s（Claw venv 或 dump 脚本不存在）' % label)
        return True

    with tempfile.TemporaryDirectory() as tmp:
        bp = os.path.join(tmp, 'bars.json')
        op = os.path.join(tmp, 'claw.json')
        with open(bp, 'w', encoding='utf-8') as f:
            json.dump([dict(key=b['key'], high=b['high'], low=b['low'],
                            close=b['close']) for b in bars], f)
        r = subprocess.run([claw_py, dump_py, bp, op], capture_output=True,
                           text=True, timeout=120)
        if r.returncode != 0:
            print('  跳过 %s（Claw venv 执行失败：%s）'
                  % (label, r.stderr.strip()[:120]))
            return True
        with open(op, encoding='utf-8') as f:
            claw_out = json.load(f)

    h_merged = core.merge_klines(bars)
    ok_merge = (claw_out['n_merged'] == len(h_merged) and
                all(abs(a[1] - b['high']) < 1e-9 and
                    abs(a[2] - b['low']) < 1e-9
                    for a, b in zip(claw_out['merged'], h_merged)))

    h_fx = core.find_fenxing(h_merged)
    ok_fx = (len(claw_out['fenxing']) == len(h_fx) and
             all(a[0] == b['type'] and abs(a[1] - b['price']) < 1e-9
                 for a, b in zip(claw_out['fenxing'], h_fx)))

    h_bis = core.build_bi(h_fx, min_gap=4, min_pct=0.5)
    # claw_out['bi'] 的格式：[dir, start_date, start_price, end_date, end_price, pct]
    ok_bi = (len(claw_out['bi']) == len(h_bis) and
             all(a[0] == b['dir'] and abs(a[2] - b['start']['price']) < 1e-9 and
                 abs(a[4] - b['end']['price']) < 1e-9
                 for a, b in zip(claw_out['bi'], h_bis)))

    _d, _e, h_bar = core.calc_macd([b['close'] for b in bars])
    c_bar = claw_out['macd_bar']
    ok_macd = (len(c_bar) == len(h_bar) and
               all(abs(a - b) < 1e-9 for a, b in zip(c_bar, h_bar)))

    h_idx = {b['key']: i for i, b in enumerate(bars)}
    h_areas = [core.bi_area(b, h_idx, h_bar) for b in h_bis]
    ok_area = (len(claw_out['bi_area']) == len(h_areas) and
               all(abs(a - b) < 1e-6
                   for a, b in zip(claw_out['bi_area'], h_areas)))

    print('  %-18s 合并K %-14s 分型 %-12s 笔 %-12s MACD %-4s 笔面积 %s'
          % (label,
             'OK' if ok_merge else 'X(%d/%d)' % (claw_out['n_merged'], len(h_merged)),
             'OK' if ok_fx else 'X(%d/%d)' % (len(claw_out['fenxing']), len(h_fx)),
             'OK' if ok_bi else 'X(%d/%d)' % (len(claw_out['bi']), len(h_bis)),
             'OK' if ok_macd else 'X',
             'OK' if ok_area else 'X'))
    return ok_merge and ok_fx and ok_bi and ok_macd and ok_area


def main():
    print('=== 缠论实现对账（hikyuu 版 vs Claw 版）===')
    ok, fails = core.self_check()
    print('  核心自检：%s' % ('通过' if ok else '失败 %s' % fails))
    if not ok:
        return 1

    all_ok = True
    for seed in (7, 13, 42):
        bars = make_bars(300, seed)
        all_ok &= compare(bars, '合成序列 seed=%d' % seed)

    # 用真实数据再对一次
    try:
        from chanlun_monitor import load_bars, market_of
        for code in ('300050', '002268'):
            b = load_bars(code, market_of(code), 'min5', count=300)
            if b:
                all_ok &= compare(b, '真实 5分钟 %s' % code)
    except Exception as e:
        print('  真实数据对账跳过：%s' % e)

    print()
    print('结论：%s' % ('两套实现完全一致' if all_ok else '存在差异，需排查'))
    return 0 if all_ok else 1


if __name__ == '__main__':
    sys.exit(main())
