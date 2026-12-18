# -*- coding: utf-8 -*-
"""5 分钟历史数据补刷：把本地 H5 的 5 分钟线往前补到更早的日期。

<b>为什么要补</b>：本地 5 分钟数据原本只有 52 个交易日（2026-09-29 起），
限制了特征面板的盘中结构特征与尾盘类信号的样本量。
新浪 5 分钟接口实测硬上限 5002 根（约 104 个交易日），可回溯到 2026-07-15。

<b>三条铁律（都是踩过坑总结的，务必遵守）</b>
  1. <b>追加式</b>：只补缺失的 bar，绝不重写现有表。
     东财 update_min5.py 用「先 table.remove() 再重写」，而东财接口只给
     1488 根窗口，会把 2064 根的历史静默截断 —— 已在 12-05/12-08/12-10/12-13
     连续造成历史丢失事故。本脚本采用追加式，从根上避免。
  2. <b>前复权换算</b>：新浪返回<b>不复权</b>价，必须除以 qfq 因子换算到前复权，
     才能与本地 H5 的口径一致。因子取「d <= 该 bar 日期」的最大 d 的 f 值。
     <b>方向是「除」不是「乘」</b>，且因子表最早条目在 1991 年（值上百），
     取错方向的价会整体偏离几个百分点，与日线对不上。
  3. <b>单位换算</b>：价格 ×1000（存元×1000）；成交量 ÷10000（新浪给股，
     本地 5 分钟 transCount 单位是股/10000）；成交额 = close × volume（千元）。

<b>数据源</b>
  5 分钟 K 线  新浪 CN_MarketData.getKLineData（scale=5，datalen=5000）
  前复权因子  新浪 finance.sina.com.cn/realstock/company/{code}/qfq.js
               <b>URL 的市场前缀必须小写</b>（sz000001 有效，SZ000001 返回 404）

用法：
    # 补全部（先跑 dry-run 看计划）
    python3 fetch_min5_history.py --dry-run
    python3 fetch_min5_history.py --workers 8

    # 只补某一段
    python3 fetch_min5_history.py --start 20260715 --end 20260928
"""
import argparse
import json
import os
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import h5py

BASE = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
SINA_KLINE = ('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/'
              'CN_MarketData.getKLineData')
QFQ_URL = 'https://finance.sina.com.cn/realstock/company/%s/qfq.js'

H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}

PRICE_SCALE = 1000.0     # 价格：元 → 存储值
VOL_DIV = 10000.0        # 成交量：股 → 存储值（本地 5min transCount 单位是股/10000）
MARKET_ID = {'sh': 1, 'sz': 2, 'bj': 3}   # stock.db 的 marketid

# HDF5 同一文件的写操作必须串行（并发写会冲突）
write_lock = threading.Lock()
DATALEN = 5000           # 新浪 5 分钟硬上限 5002 根

# convert_bars 产出的元组顺序：(dt, open, high, low, close, vol, amt)
# 与 H5 表字段的对应（注意 rows 的第 0 项是 datetime，不在 ROW_FIELDS 里）
ROW_FIELDS = ['openPrice', 'highPrice', 'lowPrice', 'closePrice',
              'transCount', 'transAmount']


def sina_symbol(code):
    """新浪代码前缀（仅作兜底；能确定市场时应显式传 market）。

    沪市 6 开头为 sh；北交所 8/4 开头为 bj；92 开头也是北交所；
    其余为 sz。<b>沪市 B 股 900xxx 也以 9 开头，会被误判成 sh</b>，
    故 92 单独判给 bj。
    """
    if code.startswith('92') or code[0] in ('4', '8'):
        return 'bj' + code
    if code[0] in ('6', '9'):
        return 'sh' + code
    return 'sz' + code


def _get(url, tries=3, timeout=20):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=H_SINA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode('utf-8', 'ignore')
        except Exception:
            time.sleep(0.6 * (i + 1))
    return None


def fetch_qfq(code, market=None):
    """取前复权因子表。

    返回 [(日期字符串, 因子)]，按日期倒序（最新在前）。
    因子语义：取「d <= bar 日期」的最大 d 的 f 值；该条目自其日期起向前生效。
    <b>方向</b>：该因子是「原始价 / 前复权价」的比值，换算时<b>除以</b>它。

    返回格式是 JS 变量声明 + JSON + 尾部注释：
        var sz000001qfq={"total":33,"data":[...]} /* 注释 */
    故用「从第一个 { 到最后一个 }」截取，再用 json.loads 解析。
    """
    sym = sina_symbol(code) if market is None else market.lower() + code
    txt = _get(QFQ_URL % sym)
    if not txt:
        return []
    i = txt.find('{')
    j = txt.rfind('}')
    if i < 0 or j <= i:
        return []
    try:
        obj = json.loads(txt[i:j + 1])
    except Exception:
        return []
    out = []
    for it in obj.get('data') or []:
        try:
            out.append((it['d'], float(it['f'])))
        except (KeyError, TypeError, ValueError):
            continue
    out.sort(key=lambda x: x[0], reverse=True)
    return out


def factor_for(qfq, date_str):
    """取该日期生效的因子（d <= date 的最大 d）。"""
    for d, f in qfq:
        if d <= date_str:
            return f
    return qfq[-1][1] if qfq else 1.0


def dt14_to_date(dt):
    """14 位 YYYYMMDDHHMMSS → 'YYYY-MM-DD'。

    <b>坑</b>：datetime 是 14 位，日期是<b>前 8 位</b>，
    写成 <code>dt // 100000000</code> 会得到 202607（错），
    必须 <code>dt // 10000000000</code>。
    """
    return '%04d-%02d-%02d' % (dt // 10000000000, (dt // 100000000) % 100,
                               (dt // 1000000) % 100)


def fetch_min5(code, datalen=DATALEN, market=None):
    """取新浪 5 分钟 K 线，返回 [(dt14, o,h,l,c, vol_share)]。

    <b>market 优先</b>：代码首字符不足以区分市场 ——
    北交所新代码段是 920xxx（以 9 开头），而沪市 B 股是 900xxx（也以 9 开头）。
    所以显式传市场；不传时才按代码首字符猜。
    """
    sym = sina_symbol(code) if market is None else market.lower() + code
    url = ('%s?symbol=%s&scale=5&ma=no&datalen=%d'
           % (SINA_KLINE, sym, datalen))
    txt = _get(url)
    if not txt or txt.strip() in ('null', '[]'):
        return []
    try:
        data = json.loads(txt)
    except Exception:
        return []
    out = []
    for it in data:
        try:
            day, hm = it['day'].split(' ')
            dt = int(day.replace('-', '') + hm.replace(':', ''))
            o, h, l, c = (float(it[k]) for k in ('open', 'high', 'low', 'close'))
            v = float(it.get('volume') or 0)
            if o <= 0 or c <= 0:
                continue
            out.append((dt, o, h, l, c, v))
        except Exception:
            continue
    return out


def read_existing(path, key):
    """读现有表，返回 (datetime 列表, 表对象)。

    只读，不修改。
    """
    with h5py.File(path, 'r') as f:
        g = f['data']
        if key not in g:
            return [], None
        d = g[key]
        return d['datetime'].astype('int64').tolist(), d


def plan_for_code(code, market, start, end):
    """占位：实际逻辑在 work() 里内联（避免重复打开 H5）。"""
    return None


def convert_bars(bars, qfq, adjusted=True):
    """把新浪不复权 bar 换算成本地 H5 的口径。

    <b>adjusted</b>：
      True  → 前复权（除以因子），与沪深本地日线的口径一致
      False → 不复权（直接用新浪 raw），用于本地日线本身不复权的市场

    <b>复权方向：除以因子</b>（不是乘）。实测（2026-12-17 校验）：
    新浪 qfq 因子表最旧条目是 1991 年的 154.03，最新条目恒为 1.0，
    说明该因子是「原始价 / 前复权价」的比值。
    本地日线 `apply_qfq_factor.py` 也是<b>除以</b>因子（见其 :113-118），
    且实测 2026-06-24 新浪日线 raw 收盘 10.510 ÷ 1.02194 = 10.284
    = 本地日线收盘 10.284，完全吻合。
    写成乘法会把 7 月段的价整体抬高 2%~5%，与日线对不上。

    价格 ×1000；成交量 ÷10000；成交额 = 收盘价(元) × 成交量(股) / 1000 → 千元。
    """
    out = []
    for dt, o, h, l, c, v in bars:
        f = factor_for(qfq, dt14_to_date(dt)) if adjusted else 1.0
        out.append((dt,
                    int(round(o / f * PRICE_SCALE)),
                    int(round(h / f * PRICE_SCALE)),
                    int(round(l / f * PRICE_SCALE)),
                    int(round(c / f * PRICE_SCALE)),
                    int(round(v / VOL_DIV)),
                    int(round(c / f * v / 1000.0))))
    return out


def append_to_table(path, key, rows):
    """把新 bar 并入表（<b>保持 datetime 严格递增</b>）。

    <b>关键</b>：补的是<b>更早</b>的历史段（2026-07~09），直接 resize 到末尾会
    造成 datetime 非递增 —— 实测踩过：末根变成 0、2504 处非递增。

    实现方式：<b>新建临时表 → 写全量 → 删原表 → 重命名</b>。
    不用 resize 截断（resize 到更小会直接丢数据），不用 remove 后原地写
    （一旦中途出错表就空了）。

    保留原表的 dtype / chunks / 压缩设置（但 chunk 不得大于最终行数）。

    <b>线程安全</b>：本函数会「建临时表 → 删原表 → 重命名」，
    对同一 H5 文件的并发调用会互相干扰。调用方须自行串行化写操作。
    """
    with h5py.File(path, 'a') as f:
        g = f['data']
        if key not in g:
            raise KeyError('%s 不在 %s 中，不新建表（避免口径不一致）' % (key, path))
        tbl = g[key]
        dtype = tbl.dtype
        chunks = tbl.chunks
        compression = tbl.compression
        compression_opts = tbl.compression_opts

        # 旧数据（按字段名取，避免顺序错位）
        old = {name: tbl[name].tolist() for name in dtype.names}

        # 合并：旧数据优先（去重时保留旧行，避免覆盖已有数据）
        merged = {}
        for name in dtype.names:
            if name == 'datetime':
                merged[name] = old['datetime'] + [r[0] for r in rows]
            else:
                # rows = (dt, open, high, low, close, vol, amt)
                # ROW_FIELDS 存的是 rows 里除 datetime 外的字段顺序，
                # 故取值下标要 +1（<b>漏了这个 +1 会把 datetime 写进 openPrice</b>，
                # 实测踩过：openPrice 被写成 20260716113000，uint32 溢出报错）
                idx = ROW_FIELDS.index(name) + 1
                merged[name] = old[name] + [r[idx] for r in rows]

        # 按 datetime 排序 + 去重（保留先出现的，即旧数据优先）
        idx = sorted(range(len(merged['datetime'])),
                     key=lambda i: merged['datetime'][i])
        seen = set()
        keep = []
        for i in idx:
            dt = merged['datetime'][i]
            if dt in seen:
                continue
            seen.add(dt)
            keep.append(i)

        tmp_key = key + '__tmp'
        if tmp_key in g:
            del g[tmp_key]
        # <b>chunk 不能大于数据行数</b>：原表 chunks=(1638,)，而小盘股
        # 补刷后总行数可能不到 1638，h5py 会直接报错
        # （实测 BJ 920309 补完只有 1104 行）。
        if chunks and chunks[0] > len(keep):
            chunks = (len(keep),)
        tmp = g.create_dataset(tmp_key, shape=(len(keep),), dtype=dtype,
                               chunks=chunks, compression=compression,
                               compression_opts=compression_opts)
        # 逐字段整体赋值在 h5py 里对复合 dtype 会按整行解析而报错，
        # 故用「建空表 → 逐行写入」，最稳
        cols = {name: [merged[name][i] for i in keep] for name in dtype.names}
        for j in range(len(keep)):
            tmp[j] = tuple(cols[name][j] for name in dtype.names)
        # 用 h5py 的 move 做真正的重命名（g[name] = obj 只是加链接，会撞名）
        del g[key]
        g.move(tmp_key, key)
    return len(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description='5 分钟历史补刷（追加式）')
    ap.add_argument('--markets', nargs='+', default=['sz', 'sh'])
    ap.add_argument('--workers', type=int, default=8)
    ap.add_argument('--start', default='', help='只补该日期之后的（YYYYMMDD）')
    ap.add_argument('--end', default='', help='只补该日期之前的（YYYYMMDD）')
    ap.add_argument('--limit', type=int, default=0, help='只处理前 N 只（调试用）')
    ap.add_argument('--dry-run', action='store_true', help='只统计不写入')
    args = ap.parse_args(argv)

    import sqlite3
    conn = sqlite3.connect(os.path.join(BASE, 'stock.db'))
    stocks = {}
    for mk in args.markets:
        # <b>必须按 marketid 过滤</b>：不按市场过滤会让每个市场都拿到全市场代码，
        # 绝大多数以「表不存在」被跳过，白跑一遍全量请求。
        # type 1/8/9 覆盖主板/创业板/科创板；北交所的 type 也是 1（实测 356 只），
        # 指数是 type 2，必须排除。
        rows = conn.execute(
            'select code from Stock where marketid=? and valid=1 and type in (1,8,9)',
            (MARKET_ID[mk],)).fetchall()
        for (code,) in rows:
            stocks.setdefault(mk, []).append(code)
    conn.close()

    t0 = time.time()
    total_added = 0
    total_failed = 0
    total_skip = 0

    for mk in args.markets:
        codes = stocks.get(mk) or []
        if args.limit:
            codes = codes[:args.limit]
        path = '%s/%s_5min.h5' % (BASE, mk)
        if not os.path.exists(path):
            print('%s: 文件不存在，跳过' % path)
            continue
        print('=== %s: %d 只 ===' % (mk, len(codes)))

        def work(code):
            """只做网络抓取（并发安全，不碰 H5）。

            <b>抓取与写盘分离</b>：抓取并发，写盘串行。
            混在一起时 H5 的只读句柄与写句柄会打架
            （报 "file is already open for read-only"）。
            """
            bars = fetch_min5(code, market=mk)
            if not bars:
                return ('fail', code, 0, '新浪5分钟无数据')
            qfq = fetch_qfq(code, market=mk)
            conv = convert_bars(bars, qfq)
            return ('ok', code, 0, None, conv)

        def write_one(code, conv):
            """写盘（必须串行）。"""
            key = mk.upper() + code
            try:
                with h5py.File(path, 'r') as f:
                    g = f['data']
                    if key not in g:
                        return ('skip', code, 0, '表不存在')
                    existing = set(g[key]['datetime'].astype('int64').tolist())
            except Exception as e:
                return ('fail', code, 0, '读表 %s' % e)
            new = []
            for r in conv:
                dt = r[0]
                if dt in existing:
                    continue
                d = dt // 1000000
                if args.start and d < int(args.start):
                    continue
                if args.end and d > int(args.end):
                    continue
                new.append(r)
            if not new:
                return ('skip', code, 0, None)
            new.sort(key=lambda x: x[0])
            if args.dry_run:
                return ('dry', code, len(new), None)
            try:
                with write_lock:
                    append_to_table(path, key, new)
            except Exception as e:
                return ('fail', code, 0, '写入 %s' % e)
            return ('ok', code, len(new), None)

        stats = {'ok': 0, 'skip': 0, 'fail': 0, 'dry': 0}
        errors = []
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            for i, (st, code, n, err, conv) in enumerate(ex.map(work, codes), 1):
                if st == 'fail':
                    stats['fail'] += 1
                    total_failed += 1
                    if len(errors) < 8:
                        errors.append('%s: %s' % (code, err))
                else:
                    # 写盘（串行）
                    st2, code2, n2, err2 = write_one(code, conv)
                    stats[st2] += 1
                    if st2 in ('ok', 'dry'):
                        total_added += n2
                    elif st2 == 'fail':
                        total_failed += 1
                        if len(errors) < 8:
                            errors.append('%s: %s' % (code2, err2))
                    elif st2 == 'skip':
                        total_skip += 1
                if i % 500 == 0:
                    print('  %d/%d 已处理，新增 %d 条，失败 %d，耗时 %.0f 秒'
                          % (i, len(codes), total_added, total_failed,
                             time.time() - t0))
        print('  %s 完成：成功 %d / 跳过 %d / 失败 %d'
              % (mk, stats['ok'], stats['skip'], stats['fail']))
        for e in errors:
            print('  失败样例 %s' % e)

    print()
    print('总耗时 %.1f 秒' % (time.time() - t0))
    if args.dry_run:
        print('dry-run：计划新增 %d 条，未写入' % total_added)
    else:
        print('新增 %d 条，失败 %d 只，跳过 %d 只'
              % (total_added, total_failed, total_skip))
    return 0


if __name__ == '__main__':
    sys.exit(main())
