# -*- coding: utf-8 -*-
"""本地 hikyuu 库 20cm（创业板+科创板）数据增量同步。

本地库的存储口径（实测 2026-11-24）：
  - HDF5 存放的是**前复权价**（锚定最新交易日）：300001 首日 open=5.939，
    而新浪原始价为 42.00，比值 7.0718 == 新浪 qfq 因子，说明
    `存储价 = 原始价 / qfq_factor`。见 apply_qfq_factor.py 的同款处理。
  - transAmount 存的是**千元**（驱动侧 ×0.1 得万元），transCount 存**手**。
  - 成交额必须取真实值：新浪日线接口不返回成交额，走资金流接口反推
    （`netamount / ratioamount`），与本地存量口径一致（误差 ~1%）。

数据源：
  1. 日线 / 分钟线：新浪 CN_MarketData.getKLineData（不复权原始价）
  2. 前复权因子：新浪 realstock/company/<sym>/qfq.js
  3. 成交额：新浪 MoneyFlow.ssl_qsfx_zjlrqs（按 netamount/ratioamount 反推）

用法：
    python3 sync_20cm_local.py --dest <数据目录>            # 增量补齐到最新
    python3 sync_20cm_local.py --dest <数据目录> --audit    # 只体检，不写入
"""
import argparse
import ast
import json
import os
import re
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

KLINE_URL = ('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/'
             'CN_MarketData.getKLineData')
QFQ_URL = 'https://finance.sina.com.cn/realstock/company/{}/qfq.js'
FLOW_URL = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
            'MoneyFlow.ssl_qsfx_zjlrqs?page=1&num={n}&sort=opendate&asc=0&daima={sym}')

H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}

# 新浪周期 → hikyuu 的 K 线类型
SCALE_TO_KTYPE = {240: 'DAY', 60: 'min60', 30: 'min30', 15: 'min15', 5: 'min5'}

# hikyuu 的 K 线类型 → 数据目录中的文件名后缀
KTYPE_TO_FILE = {'DAY': 'day', 'min5': '5min', 'min15': 'min15', 'min30': 'min30', 'min60': 'min60'}


def sina_symbol(code):
    return ('sh' if code.startswith(('60', '68')) else 'sz') + code


def market_of(code):
    return 'SH' if code.startswith(('60', '68')) else 'SZ'


def _get(url, session, tries=3, timeout=15, pause=0.5, encoding=None):
    for i in range(tries):
        try:
            r = session.get(url, timeout=timeout)
            if r.status_code == 200:
                if encoding:
                    r.encoding = encoding
                return r
        except Exception:
            pass
        time.sleep(pause * (i + 1))
    return None


def fetch_kline(session, code, scale=240, datalen=6000):
    """新浪日线/分钟线（不复权原始价）。返回 [(datetime, o, h, l, c, vol)]。"""
    sym = sina_symbol(code)
    url = KLINE_URL + '?symbol=%s&scale=%d&ma=no&datalen=%d' % (sym, scale, datalen)
    r = _get(url, session)
    if r is None:
        return None
    txt = r.text.strip()
    if not txt or txt == 'null':
        return []
    try:
        data = json.loads(txt)
    except Exception:
        return None
    if not isinstance(data, list):
        return []
    out = []
    for it in data:
        try:
            day = it['day']
            if len(day) <= 10:
                y, m, d = day.split('-')
                # 日线：YYYYMMDDHHMM（12 位）
                dt = (int(y) * 10000 + int(m) * 100 + int(d)) * 10000
            else:
                day, hm = day.split(' ')
                y, m, d = day.split('-')
                hh, mm, ss = hm.split(':')[:3]
                # 分钟线：YYYYMMDDHHMMSS（14 位）
                dt = ((int(y) * 10000 + int(m) * 100 + int(d)) * 10000 + int(hh) * 100 + int(mm)) * 100 + int(ss)
            o, h, l, c = (float(it['open']), float(it['high']),
                          float(it['low']), float(it['close']))
            v = float(it.get('volume') or 0)
            if o <= 0 or c <= 0:
                continue
            out.append((dt, o, h, l, c, v))
        except Exception:
            continue
    return out


def fetch_qfq(session, code):
    """新浪前复权因子。返回 [(yyyymmdd, factor)]，factor 语义为 原始价 = 前复权价 × factor。"""
    sym = sina_symbol(code)
    r = _get(QFQ_URL.format(sym), session, encoding='gbk')
    if r is None:
        return None
    m = re.search(r'=\s*(\{.*\})', r.text, re.S)
    if not m:
        return []
    try:
        obj = ast.literal_eval(m.group(1))
    except Exception:
        return None
    out = []
    for it in obj.get('data', []):
        try:
            y, mo, d = it['d'].split('-')
            out.append((int(y) * 10000 + int(mo) * 100 + int(d), float(it['f'])))
        except Exception:
            continue
    out.sort()
    return out


def fetch_amount(session, code, num=6000):
    """新浪资金流接口反推每日成交额（元）。返回 {yyyymmdd: amount_yuan}。"""
    sym = sina_symbol(code)
    r = _get(FLOW_URL.format(n=num, sym=sym), session, encoding='gbk')
    if r is None:
        return None
    txt = r.text.strip()
    if not txt or txt == 'null':
        return {}
    try:
        data = json.loads(txt)
    except Exception:
        return None
    out = {}
    for it in data:
        try:
            d = it['opendate'].replace('-', '')
            ratio = float(it['ratioamount'])
            net = float(it['netamount'])
            if ratio:
                out[d] = abs(net / ratio)
        except Exception:
            continue
    return out


def factor_at(factors, dates):
    """按日期 ffill 取因子。factors 已按日期升序。返回与 dates 等长的因子列表。"""
    if not factors:
        return [1.0] * len(dates)
    import bisect
    fdates = [d for d, _ in factors]
    fdict = dict(factors)
    out = []
    for d in dates:
        j = bisect.bisect_right(fdates, d) - 1
        out.append(fdict[fdates[j]] if j >= 0 else factors[0][1])
    return out


def load_universe(dest):
    """从 stock.db 读取创业板(type=8)与科创板(type=9)的证券清单。"""
    conn = sqlite3.connect(os.path.join(dest, 'stock.db'))
    rows = conn.execute(
        "select marketid, code, name, type from Stock where type in (8, 9)").fetchall()
    conn.close()
    return rows


def read_last_date(table):
    if table.nrows == 0:
        return None
    return int(table[-1]['datetime'])


def fetch_one(code, scale, datalen, use_amount):
    """并发阶段：只做抓取，不碰 HDF5。返回待写入的记录列表与状态。"""
    session = requests.Session()
    session.headers.update(H_SINA)
    bars = fetch_kline(session, code, scale=scale, datalen=datalen)
    if bars is None:
        return (code, [], '抓取失败')
    if not bars:
        return (code, [], '无数据(退市/长期停牌)')
    factors = fetch_qfq(session, code)
    if factors is None:
        return (code, [], '因子失败')
    amounts = {}
    if use_amount:
        amounts = fetch_amount(session, code) or {}
    return (code, bars, (factors, amounts))


def write_one(h5, code, mkt, bars, factors, amounts, last, full):
    """串行阶段：把新记录写入 HDF5。返回 (added, status)。"""
    if last is not None and not full:
        new_bars = [b for b in bars if b[0] > last]
    else:
        new_bars = bars
    if not new_bars:
        return (0, '已是最新')

    dates = [b[0] // 10000 for b in new_bars]
    facs = factor_at(factors, dates)

    row = h5.get_node('/data', mkt + code).row
    added = 0
    for i, (dt, o, hi, lo, c, v) in enumerate(new_bars):
        f = facs[i] or 1.0
        amt_yuan = amounts.get(str(dates[i]))
        if amt_yuan:
            # 本地 transAmount 为千元
            amt = int(round(amt_yuan / 1000.0))
        else:
            # 缺真实成交额时用收盘价×成交量估算（与存量导入脚本同口径）
            amt = int(round(c / f * v / 1000.0))
        row['datetime'] = dt
        row['openPrice'] = int(round(o / f * 1000))
        row['highPrice'] = int(round(hi / f * 1000))
        row['lowPrice'] = int(round(lo / f * 1000))
        row['closePrice'] = int(round(c / f * 1000))
        row['transAmount'] = amt
        row['transCount'] = int(round(v / 100))
        row.append()
        added += 1
    h5.get_node('/data', mkt + code).flush()
    return (added, '新增 %d 条' % added)


def audit(dest, rows):
    """全量体检：覆盖率、最新日期、落后清单。"""
    import tables
    report = {'missing': [], 'stale': [], 'empty': [], 'ok': 0, 'counts': []}
    files = {('SZ', 'DAY'): 'sz_day.h5', ('SZ', 'min5'): 'sz_5min.h5',
             ('SH', 'DAY'): 'sh_day.h5', ('SH', 'min5'): 'sh_5min.h5'}
    h5s = {}
    for (mkt, ktype), fn in files.items():
        p = os.path.join(dest, fn)
        if os.path.exists(p):
            h5s[(mkt, ktype)] = tables.open_file(p, 'r')

    for (mkt, ktype), h5 in h5s.items():
        grp = h5.get_node('/data')
        lasts = {}
        for mid, code, name, tp in rows:
            if market_of(code) != mkt:
                continue
            key = mkt + code
            if key not in grp:
                report['missing'].append((mkt, ktype, code, name))
                continue
            node = h5.get_node('/data', key)
            if node.nrows == 0:
                report['empty'].append((mkt, ktype, code, name))
                continue
            report['ok'] += 1
            lasts[code] = (int(node[-1]['datetime']), name)
        if not lasts:
            continue
        # 最新日期的众数即为全市场基准
        from collections import Counter
        cnt = Counter(v[0] for v in lasts.values())
        base, base_n = cnt.most_common(1)[0]
        report['counts'].append((mkt, ktype, len(lasts), base, base_n))
        if ktype == 'DAY':
            report['maxdate'] = base
        for code, (d, name) in lasts.items():
            if d < base:
                report['stale'].append((mkt, ktype, code, name, d, base))
    for h in h5s.values():
        h.close()
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dest', required=True, help='hikyuu 数据目录')
    ap.add_argument('--workers', type=int, default=12)
    ap.add_argument('--ktype', default='DAY', choices=list(SCALE_TO_KTYPE.values()))
    ap.add_argument('--scale', type=int, default=240)
    ap.add_argument('--datalen', type=int, default=6000, help='每次抓取的记录条数上限')
    ap.add_argument('--full', action='store_true', help='全量重写（默认仅增量追加）')
    ap.add_argument('--no-amount', action='store_true', help='不抓真实成交额，用收盘价×量估算')
    ap.add_argument('--audit', action='store_true', help='只体检不写入')
    args = ap.parse_args()

    dest = os.path.abspath(os.path.expanduser(args.dest))
    rows = load_universe(dest)
    gem = [r for r in rows if r[3] == 8]
    star = [r for r in rows if r[3] == 9]
    print('创业板 %d 只 / 科创板 %d 只，合计 %d 只' % (len(gem), len(star), len(rows)), flush=True)

    if args.audit:
        rep = audit(dest, rows)
        print('=== 覆盖情况 ===')
        for mkt, ktype, n, base, base_n in rep['counts']:
            print('  %s %-6s 有数据 %4d 只 | 最新日期基准 %d (占 %d 只)' % (mkt, ktype, n, base, base_n))
        print('  缺失 %d, 空 %d, 落后 %d' % (len(rep['missing']), len(rep['empty']), len(rep['stale'])))
        for m in rep['missing'][:20]:
            print('   [缺失]', m)
        for m in rep['stale'][:20]:
            print('   [落后]', m)
        return

    import tables
    t0 = time.time()
    done = [0]
    stats = {'新增': 0, '已是最新': 0, '无数据': 0, '失败': 0}

    def work(item):
        mid, code, name, tp = item
        r = fetch_one(code, args.scale, args.datalen, not args.no_amount)
        done[0] += 1
        if done[0] % 200 == 0:
            print('  抓取进度 %d/%d (%.0fs)' % (done[0], len(rows), time.time() - t0), flush=True)
        return r

    # HDF5 文件的读写按市场串行，避免多线程写冲突
    h5files = {}

    def h5_of(mkt):
        if mkt not in h5files:
            fn = '%s_%s.h5' % (mkt.lower(), KTYPE_TO_FILE[args.ktype])
            h5files[mkt] = tables.open_file(os.path.join(dest, fn), 'a')
        return h5files[mkt]

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for code, bars, payload in ex.map(work, rows):
            if not bars:
                if isinstance(payload, str):
                    stats['无数据' if '无数据' in payload else '失败'] += 1
                    if stats['失败'] <= 10 and '失败' in payload:
                        print('   [失败] %s: %s' % (code, payload), flush=True)
                continue
            factors, amounts = payload
            mkt = market_of(code)
            h5 = h5_of(mkt)
            node = h5.get_node('/data', mkt + code)
            last = read_last_date(node)
            added, status = write_one(h5, code, mkt, bars, factors, amounts, last, args.full)
            if added > 0:
                stats['新增'] += added
            else:
                stats['已是最新'] += 1

    for h in h5files.values():
        try:
            h.close()
        except Exception:
            pass

    print('\n完成（用时 %.1fs）: 新增 %d 条, 已是最新 %d 只, 无数据 %d 只, 失败 %d 只' % (
        time.time() - t0, stats['新增'], stats['已是最新'], stats['无数据'], stats['失败']))
    print('提示：日线写入后需刷新 week/month/quarter/halfyear/year 衍生周期索引')


if __name__ == '__main__':
    main()
