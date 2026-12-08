# -*- coding: utf-8 -*-
"""抓取全市场 A 股逐日资金流（新浪），落盘为 JSON 缓存。

数据源：新浪 MoneyFlow.ssl_qsfx_zjlrqs（逐日）
  netamount    全单净额（流入-流出，含中小单）
  ratioamount  全单净额占成交额比重（小数）
  r0_net       超大单净额
  r0_ratio     超大单净额占成交额比重
  turnover     换手率（万分比）
  cate_na      流通市值

实测（2026-11-29）：并发 20 时约 56 只/秒，5300 只全量约 95 秒；
  num=250 可回溯约 250 个交易日（2025-11 ~ 2026-11）。

用法：
    python3 fetch_flow_all.py --out _all_flow.json
    python3 fetch_flow_all.py --num 250 --workers 20
"""
import argparse
import json
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

import requests

STOCK_DB = '/Users/whyszsy/CodeBuddy/hikyuu-project/data/stock.db'
H = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
URL = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
       'MoneyFlow.ssl_qsfx_zjlrqs?page=1&num={n}&sort=opendate&asc=0&daima={sym}')
# 主板(1) + 创业板(8) + 科创板(9)；北交所(11) 的本地 H5 无行情，故不纳入
BOARD_TYPES = (1, 8, 9)


def sina_sym(code):
    return ('sh' if code.startswith(('60', '68')) else 'sz') + code


def load_codes(db_path=STOCK_DB, types=BOARD_TYPES):
    """从 stock.db 读取 A 股代码。"""
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        'select code, name from Stock where type in (%s)' % ','.join(str(t) for t in types)
    ).fetchall()
    conn.close()
    return [(c, n) for c, n in rows if c and len(c) == 6]


def fetch_one(code, num=250, tries=3):
    """抓单只的逐日资金流，返回 (code, list[dict])。"""
    url = URL.format(n=num, sym=sina_sym(code))
    for i in range(tries):
        try:
            r = requests.get(url, headers=H, timeout=25)
            if r.status_code == 200:
                txt = r.text.strip()
                if not txt or txt == '[]':
                    return (code, [])
                data = json.loads(txt)
                out = []
                for x in data:
                    if not isinstance(x, dict):
                        continue

                    def f(k):
                        try:
                            return float(x.get(k, 0) or 0)
                        except (TypeError, ValueError):
                            return 0.0
                    out.append(dict(
                        date=x.get('opendate'),
                        net_all=f('netamount'),
                        net_ratio=f('ratioamount'),
                        xlarge_net=f('r0_net'),
                        xlarge_ratio=f('r0_ratio'),
                        turnover=f('turnover'),
                        float_cap=f('cate_na'),
                        # 新增：收盘价与涨跌幅（当日行情，供日报直接使用）
                        trade=f('trade'),
                        changeratio=f('changeratio')))
                return (code, out)
        except Exception:
            pass
        time.sleep(0.6 * (i + 1))
    return (code, [])


def main():
    ap = argparse.ArgumentParser(description='抓取全市场 A 股逐日资金流')
    ap.add_argument('--num', type=int, default=250, help='每只回溯的交易日数')
    ap.add_argument('--workers', type=int, default=20, help='并发线程数')
    ap.add_argument('--out', default='_all_flow.json', help='输出缓存路径')
    ap.add_argument('--daily', action='store_true',
                    help='每日增量模式：只取缓存中缺少的最新交易日，已有的历史不重复抓')
    args = ap.parse_args()

    codes = load_codes()
    print('A 股（主板+创业板+科创板）共 %d 只' % len(codes))

    cache = {}
    if os.path.exists(args.out):
        with open(args.out, encoding='utf-8') as f:
            cache = json.load(f)
        print('已有缓存 %d 只' % len(cache))

    if args.daily:
        # 增量模式：找出缓存里最新的日期，只抓比它更新的
        latest = max((max(r['date'] for r in v) for v in cache.values() if v),
                     default=None)
        print('缓存最新日期: %s' % latest)
        need = list(cache.keys())
        # 增量模式下每只只取最近 3 天，够补最新的交易日
        num = 3
    else:
        need = [c for c, _ in codes if c not in cache]
        num = args.num
    print('待抓取 %d 只' % len(need))

    t0 = time.time()
    ok = 0
    added = 0
    if need:
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            for i, (code, rows) in enumerate(ex.map(lambda c: fetch_one(c, num), need)):
                if rows:
                    if args.daily:
                        # 合并：按日期去重，保留最新
                        merged = {r['date']: r for r in cache.get(code, [])}
                        new_cnt = 0
                        for r in rows:
                            if r['date'] not in merged:
                                merged[r['date']] = r
                                new_cnt += 1
                        cache[code] = sorted(merged.values(), key=lambda x: x['date'])
                        added += new_cnt
                    else:
                        cache[code] = rows
                    ok += 1
                if (i + 1) % 500 == 0:
                    print('  %d/%d 成功 %d  %.0f 秒' % (i + 1, len(need), ok, time.time() - t0))
                    with open(args.out, 'w', encoding='utf-8') as f:
                        json.dump(cache, f)
    with open(args.out, 'w', encoding='utf-8') as f:
        json.dump(cache, f)

    el = time.time() - t0
    nrows = sum(len(v) for v in cache.values())
    print('\n完成: 成功 %d 只, 共 %d 行, 耗时 %.1f 秒 (%.0f 只/秒)'
          % (ok, nrows, el, len(need) / el if el else 0))
    if args.daily:
        print('新增 %d 行' % added)
    print('缓存已写入 %s' % args.out)

    if cache:
        dmin = min(min(r['date'] for r in v) for v in cache.values() if v)
        dmax = max(max(r['date'] for r in v) for v in cache.values() if v)
        print('日期覆盖: %s ~ %s' % (dmin, dmax))


if __name__ == '__main__':
    main()
