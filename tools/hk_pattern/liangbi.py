# -*- coding: utf-8 -*-
"""全市场量比（量比 = 当前每分钟平均成交量 / 过去5日每分钟平均成交量）。

数据源（实测 2026-11-28）：
  东财 ulist.np 批量接口
    https://push2.eastmoney.com/api/qt/ulist.np/get?secids=...&fields=f10,...
    f10 = 量比；单只快照接口里对应字段是 f50（实测两者一致）。
    新浪行情接口不含量比。

实测性能（5580 只 A 股）：
    批 100 / 并发 8 → 1.10 秒（5057 只/秒）
    批 200 / 并发 6 → 0.74 秒（7560 只/秒）
    批 400 / 并发 4 → 0.56 秒（10014 只/秒）  <- 最优
    批 800 / 并发 2 → 0.73 秒（7662 只/秒）
  连续 17 轮压测（含 1 秒高频）覆盖率恒为 100%，无衰减。
  原因是单轮只发 14 个请求（5580 / 400），请求量远低于东财的累积限流阈值。

  注意：clist 接口单页上限仍是 100 条，遍历全市场需 60 页，反而更慢。

用法：
    python3 liangbi.py --once                    # 单轮扫描，控制台输出 TOP
    python3 liangbi.py --once --out /tmp/lb.csv  # 输出 CSV
    python3 liangbi.py --interval 30             # 每 30 秒轮询一次
"""
import argparse
import csv
import os
import time
from concurrent.futures import ThreadPoolExecutor

import requests

import moneyflow as mf
import moneyflow_realtime as mr

H = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://quote.eastmoney.com/center/gridlist.html'}

# 单只快照接口里的量比字段（与 ulist 的 f10 同源，实测值一致）
FIELDS_ULIST = 'f12,f14,f10,f2,f3,f8,f6'
FIELDS_SINGLE = 'f50,f57,f58,f43,f170,f168,f47,f48'


def em_secid(code):
    return ('1.' if code.startswith(('60', '68')) else '0.') + code


def _fetch_batch(chunk, host, fields=FIELDS_ULIST, tries=3):
    """取一批标的的量比，返回 dict[code] = row。"""
    secids = ','.join(em_secid(c) for c in chunk)
    url = ('https://%s/api/qt/ulist.np/get?secids=%s&fields=%s&fltt=2&invt=2'
           % (host, secids, fields))
    for _ in range(tries):
        try:
            r = requests.get(url, headers=H, timeout=12)
            if r.status_code == 200:
                diff = (r.json().get('data') or {}).get('diff') or []
                if isinstance(diff, dict):
                    diff = list(diff.values())
                out = {}
                for x in diff:
                    code = x.get('f12')
                    if not code:
                        continue
                    out[code] = dict(
                        code=code, name=x.get('f14'),
                        price=_f(x.get('f2')), chg=_f(x.get('f3')),
                        turnover=_f(x.get('f8')), amount=_f(x.get('f6')),
                        liangbi=_f(x.get('f10')))
                return out
        except Exception:
            pass
        time.sleep(0.4)
    return {}


def _f(v):
    try:
        if v is None or v == '-':
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def scan_all(codes=None, batch=400, workers=4, rotate=True):
    """遍历全市场取量比，返回 (rows, elapsed, stats)。

    rows 为 list[dict]，字段：code, name, price, chg, turnover, amount, liangbi。
    """
    t0 = time.time()
    if codes is None:
        wl = mr.load_a_share_codes()
        codes = sorted(wl) if wl else []
    if not codes:
        return ([], 0.0, {})

    chunks = [codes[i:i + batch] for i in range(0, len(codes), batch)]
    hosts = mf.EM_PUSH_HOSTS if rotate else [mf.EM_PUSH_HOSTS[0]]
    got = {}
    failed = 0

    def worker(chunk):
        # 轮转东财的多个分区，降低单域名被限流的概率
        for h in hosts:
            d = _fetch_batch(chunk, h)
            if d:
                return d
        return {}

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for d in ex.map(worker, chunks):
            got.update(d)

    rows = []
    for code in codes:
        r = got.get(code)
        if not r:
            failed += 1
            continue
        r['board'] = mr.board_of(code)
        r['limit_pct'] = mr.limit_pct(code, r.get('name'))
        rows.append(r)
    el = time.time() - t0
    stats = dict(total=len(codes), ok=len(rows), failed=failed,
                 batches=len(chunks), rate=(len(codes) / el if el else 0))
    return (rows, el, stats)


def get_single_liangbi(code, hosts=None):
    """取单只标的的量比（走单只快照接口），用于抽查校验。"""
    if hosts is None:
        hosts = mf.EM_PUSH_HOSTS
    secid = em_secid(code)
    url = ('https://%s/api/qt/stock/get?secid=%s&fields=%s'
           % (hosts[0], secid, FIELDS_SINGLE))
    try:
        r = requests.get(url, headers=H, timeout=12)
        if r.status_code != 200:
            return None
        d = (r.json().get('data') or {})
        return dict(code=d.get('f57'), name=d.get('f58'),
                    liangbi=(_f(d.get('f50')) or 0) / 100 if d.get('f50') is not None else None,
                    price=(_f(d.get('f43')) or 0) / 100 if d.get('f43') is not None else None,
                    chg=(_f(d.get('f170')) or 0) / 100 if d.get('f170') is not None else None)
    except Exception:
        return None


CSV_FIELDS = ['排名', '代码', '名称', '板块', '量比', '现价', '涨跌幅%', '换手%',
              '成交额(万)', '涨停幅度%', '是否涨停', '快照时间']


def build_rows(rows):
    """按量比降序生成输出行。"""
    valid = [r for r in rows if r.get('liangbi') is not None]
    valid.sort(key=lambda r: r['liangbi'], reverse=True)
    out = []
    for i, r in enumerate(valid, 1):
        out.append({
            '排名': i,
            '代码': r['code'],
            '名称': r.get('name'),
            '板块': r.get('board'),
            '量比': r['liangbi'],
            '现价': r.get('price'),
            '涨跌幅%': round(r['chg'], 2) if r.get('chg') is not None else None,
            '换手%': r.get('turnover'),
            '成交额(万)': round(r['amount'] / 1e4, 1) if r.get('amount') else None,
            '涨停幅度%': r.get('limit_pct'),
            '是否涨停': ('是' if (r.get('chg') or 0) >= (r.get('limit_pct') or 10) - 0.01
                     else ''),
            '快照时间': mr.ts(),
        })
    return out


def write_csv(path, rows):
    exists = os.path.exists(path)
    with open(path, 'a', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='', extrasaction='ignore')
        if not exists:
            w.writeheader()
        for r in rows:
            w.writerow(r)
    print('CSV 已写入 %s (%d 行)' % (path, len(rows)))


def print_top(rows, n=30):
    print('\n%-4s %-7s %-10s %-6s %8s %8s %8s %10s' % (
        '#', '代码', '名称', '板块', '量比', '现价', '涨跌%', '换手%'))
    print('-' * 76)
    for r in rows[:n]:
        print('%-4d %-7s %-10s %-6s %8.2f %8s %8s %10s' % (
            r['排名'], r['代码'], (r.get('名称') or '')[:10], r.get('板块'),
            r['量比'], r.get('现价'), r.get('涨跌幅%'), r.get('换手%')))


def main():
    ap = argparse.ArgumentParser(description='全市场量比扫描')
    ap.add_argument('--interval', type=int, default=0, help='轮询间隔秒数，0 表示只跑一轮')
    ap.add_argument('--batch', type=int, default=400, help='每批只数')
    ap.add_argument('--workers', type=int, default=4, help='并发线程数')
    ap.add_argument('--codes', default='', help='只查指定标的（逗号分隔）')
    ap.add_argument('--top', type=int, default=30, help='控制台输出条数')
    ap.add_argument('--out', default='', help='CSV 输出路径')
    ap.add_argument('--once', action='store_true', help='只跑一轮')
    args = ap.parse_args()

    if not args.once and args.interval <= 0:
        args.interval = 30
    codes = [c.strip() for c in args.codes.split(',') if c.strip()] or None

    if not mr.is_trading_time():
        print('提示：当前不在交易时段（09:15-11:30 / 13:00-15:00），'
              '量比为最近一个交易日的收盘值。')

    try:
        while True:
            rows, el, stats = scan_all(codes=codes, batch=args.batch, workers=args.workers)
            built = build_rows(rows)
            print('%s 遍历 %d 只, 有效 %d (%.1f%%), %d 批, 耗时 %.2f 秒 (%.0f 只/秒)'
                  % (mr.ts(), stats['total'], stats['ok'],
                     100.0 * stats['ok'] / max(1, stats['total']), stats['batches'],
                     el, stats['rate']))
            if built:
                print_top(built, args.top)
            if args.out:
                write_csv(args.out, built)
            if args.once or args.interval <= 0:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print('\n已停止')


if __name__ == '__main__':
    main()
