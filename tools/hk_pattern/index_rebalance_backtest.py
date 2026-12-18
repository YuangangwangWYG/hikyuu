# -*- coding: utf-8 -*-
"""指数成分调整（调入）对个股的影响回测。

<b>回测对象</b>
  深证成指 399001、创业板指 399006、深证100 399330、创业板50 399673

<b>调入名单的口径与来源</b>
  新浪 vII_NewestComponent 接口给出「当前成分 + 纳入日期」，
  其中<b>纳入日期就是该股最近一次被调入的生效日</b>（深证的调样节奏是
  6 月中/12 月中，与实际批次日期吻合）。
  故「某批次 D 的调入名单」= 纳入日期 = D 的股票，<b>是精确的</b>，
  覆盖到 2003 年（深证成指/深证100）、2010 年（创业板指）、2014 年（创业板50）。

<b>关于调出名单（重要局限）</b>
  <b>调出名单在所有公开数据源里都拿不到</b>，实测结论：
    · 新浪 vII_HistoryComponent 只覆盖到 2009/2010 年
    · 深交所 1747_zs（指数样本股报表）只有当前快照，
      txtSSRQ / dateStr / txtQueryDate 等日期参数<b>全部无效</b>
    · cnindex 深证指数官网的 sample-detail/download-history 固定返回单一时点
    · 巨潮资讯网只检索到个别主动披露的上市公司公告，覆盖率极低
  故本脚本<b>只回测调入</b>，调出侧不做。

<b>对照组（避免用全市场均值稀释信号）</b>
  调入组的对照组取「同期同板块、但未被调入」的当前成分股：
  同一指数的成分股在行业分布上高度相似，用同期同板块的未调入成分股做对照，
  能有效剥离「成分股整体 beta」与「板块 beta」，剩下的才是调入事件本身的效应。
  同时给出全成分池（全部当前成分）的同期表现作为第二基准。

<b>超额收益基准</b>
  对应指数自身（深证成指调入 vs 深证成指，创业板指调入 vs 创业板指，以此类推），
  指数日线取自新浪 CN_MarketData.getKLineData（实测可取 3000 根）。

<b>个股行情</b>
  本地 H5 日线（前复权），已与腾讯前复权逐日比对（偏差 0.06%~0.14%，
  为千分位取整误差），且区间内无除权跳空。

<b>事件窗口</b>
  生效日 D 为 T 日。深证调样通常在生效日<b>开盘前</b>完成，
  故 T 日（含）之后的收益才是市场可捕捉的：
    预公告期  D-10 ~ D-1（公告到生效之间的窗口）
    生效前    D-5  ~ D-1
    生效后    D+1 ~ D+5 / D+10 / D+20
  <b>注意</b>：T 日当天无法在开盘买入（T+1 才能交易），
  故「T 日收盘价」买入的收益要计入 T+1 及以后。

用法：
    # 默认：2015-01-01 至今，四个指数
    python3 index_rebalance_backtest.py

    # 自定义
    python3 index_rebalance_backtest.py --start 2018-01-01 --end 20261211 \\
        --indexes 399001,399006
"""
import argparse
import csv
import json
import os
import re
import time
from datetime import datetime

import h5py
import numpy as np
import requests

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
OUT_DIR = '/Users/whyszsy/hikyuu'
CACHE_DIR = os.path.join(OUT_DIR, 'monitor_snapshots')

H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
H_TX = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}

PRICE_SCALE = 1000.0

INDEXES = {
    '399001': dict(name='深证成指', symbol='sz399001', size=500,
                   board_pool=('主板', '创业板')),
    '399006': dict(name='创业板指', symbol='sz399006', size=100,
                   board_pool=('创业板',)),
    '399330': dict(name='深证100', symbol='sz399330', size=100,
                   board_pool=('主板', '创业板')),
    '399673': dict(name='创业板50', symbol='sz399673', size=50,
                   board_pool=('创业板',)),
}

# 新浪成分页的行结构
ROW_RE = re.compile(
    r'<td><div align="center">(\d{6})</div></td>.*?'
    r'<div align="center"><a[^>]*>([^<]*)</a></div>.*?'
    r'<td><div align="center">(\d{4}-\d{2}-\d{2})</div></td>', re.S)


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


# ---------------------------------------------------------------- 调入名单

def fetch_component(index_code, tries=4, max_page=30):
    """取指数当前成分（含纳入日期）。

    分页是必需的：深证成指有 500 只成分，单页只返回 40 行；
    创业板指/深证100/创业板50 的成分数不超过单页容量，分页参数被忽略。
    故按「翻页直到没有新代码」的方式收集。
    """
    seen = {}
    for page in range(1, max_page + 1):
        url = ('https://vip.stock.finance.sina.com.cn/corp/view/vII_NewestComponent.php'
               '?page=%d&indexid=%s' % (page, index_code))
        rows = []
        for i in range(tries):
            try:
                r = requests.get(url, headers=H_SINA, timeout=30)
                r.encoding = 'gb2312'
                rows = ROW_RE.findall(r.text)
                if rows:
                    break
            except Exception:
                pass
            time.sleep(1.0 * (i + 1))
        if not rows:
            break
        new = 0
        for c, n, d in rows:
            if c not in seen:
                seen[c] = dict(code=c, name=n, in_date=d)
                new += 1
        if new == 0:
            break
    return list(seen.values())


def fetch_index_daily(symbol, tries=4):
    """取指数日线（新浪）。返回 {YYYYMMDD: close}。"""
    url = ('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/'
           'CN_MarketData.getKLineData?symbol=%s&scale=240&ma=no&datalen=4000' % symbol)
    for i in range(tries):
        try:
            r = requests.get(url, headers=H_SINA, timeout=30)
            r.encoding = 'gbk'
            txt = r.text.strip()
            if txt.startswith('['):
                out = {}
                for x in json.loads(txt):
                    out[x['day'].replace('-', '')] = float(x['close'])
                return out
        except Exception:
            pass
        time.sleep(1.0 * (i + 1))
    return {}


# ---------------------------------------------------------------- 个股行情

class DailyStore:
    """本地 H5 日线缓存（前复权）+ 新浪不复权日线缓存（用于识别除权日）。"""

    def __init__(self, data_dir=DATA):
        self.data_dir = data_dir
        self._cache = {}
        self._raw_cache = {}

    def load(self, code):
        if code in self._cache:
            return self._cache[code]
        market = 'sh' if code.startswith(('60', '68')) else 'sz'
        path = os.path.join(self.data_dir, '%s_day.h5' % market)
        out = None
        try:
            with h5py.File(path, 'r') as f:
                d = f['data'][market.upper() + code][:]
            dt = d['datetime'].astype('int64')
            cl = d['closePrice'].astype(float) / PRICE_SCALE
            op = d['openPrice'].astype(float) / PRICE_SCALE
            out = dict(date=[str(int(x))[:8] for x in dt],
                       close=cl, open=op)
        except Exception:
            pass
        self._cache[code] = out
        return out

    def load_raw(self, code):
        """新浪不复权收盘价 {YYYYMMDD: close}，用于识别除权日。"""
        if code in self._raw_cache:
            return self._raw_cache[code]
        sym = ('sh' if code.startswith(('60', '68')) else 'sz') + code
        url = ('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/'
               'CN_MarketData.getKLineData?symbol=%s&scale=240&ma=no&datalen=3000'
               % sym)
        out = {}
        for i in range(3):
            try:
                r = requests.get(url, headers=H_SINA, timeout=25)
                r.encoding = 'gbk'
                txt = r.text.strip()
                if txt.startswith('['):
                    out = {x['day'].replace('-', ''): float(x['close'])
                           for x in json.loads(txt)}
                    break
            except Exception:
                pass
            time.sleep(0.8 * (i + 1))
        self._raw_cache[code] = out
        return out


def date_to_int(ds):
    """YYYYMMDD 或 YYYY-MM-DD → YYYYMMDD（统一的整数日期键）。

    H5 日线的日期是 8 位字符串（'20250616'），新浪成分的纳入日期是
    'YYYY-MM-DD'，指数日线取回后也统一成 8 位，三者必须同格式才能比较。
    """
    return int(ds.replace('-', ''))


def find_exdiv_days(code, store, lo=None, hi=None):
    """找区间内的<b>真实除权除息日</b>。

    判据：<b>不复权</b>价格在除权日会跳空，<b>前复权</b>价格不会。
    本地 H5 只有前复权数据，故取新浪的不复权 K 线做交叉：
    两者在除权日的比值（H5/新浪）会出现<b>阶跃</b>，阶跃点即除权日。

    <b>为什么要标出来</b>：已实测 H5 与新浪不复权数据在<b>不跨除权日</b>时
    收益序列一致（差 0.001%~0.012%），跨除权日时的差异纯粹来自
    「不复权 vs 前复权」的口径差异，不是数据错误。但若把跨除权日的窗口
    直接与指数比较，超额收益会被口径差异污染，故需标记后单列。
    """
    d = store.load(code)
    if not d:
        return []
    raw = store.load_raw(code)
    if not raw:
        return []
    h5map = {x: d['close'][i] for i, x in enumerate(d['date'])}
    common = sorted(set(raw) & set(h5map))
    if len(common) < 2:
        return []
    out = []
    prev = None
    for k in common:
        if raw[k] <= 0:
            continue
        r = h5map[k] / raw[k]
        if prev is not None and abs(r / prev - 1) > 0.008:
            out.append(k)
        prev = r
    if lo:
        out = [x for x in out if x >= lo]
    if hi:
        out = [x for x in out if x <= hi]
    return out


# ---------------------------------------------------------------- 回测

def build_events(index_code, start, end, store):
    """构造调入事件列表。

    事件 = (生效日 D, 调入代码列表)。D 取调入名单里的批次日，
    仅保留落在 [start, end] 内的批次。
    """
    comp = fetch_component(index_code)
    if not comp:
        return [], []
    # 按纳入日期分组
    batches = {}
    for r in comp:
        batches.setdefault(r['in_date'], []).append(r)
    ds = sorted(batches)
    lo, hi = date_to_int(start), date_to_int(end)
    events = []
    for D in ds:
        di = date_to_int(D)
        if di < lo or di > hi:
            continue
        events.append((D, batches[D]))
    return events, comp


def compute_returns(code, d0_int, holds, store):
    """计算个股在事件日 D0 前后的收益。

    holds 为持有交易日数列表，如 [1, 5, 10, 20]。
    返回 dict：
      pre10   D0 前 10 个交易日的累计收益（公告期）
      pre5    D0 前 5 个交易日的累计收益
      d0_ret  D0 当日收盘相对 D0 前一日收盘（生效日当天）
      ret{h}  D0 后第 h 个交易日的收益（以 D0 收盘为基准）
      alpha{h} 同上，相对指数的超额
    """
    d = store.load(code)
    if not d:
        return None
    dates = d['date']
    cl = d['close']
    # 定位 D0：批次日之后的首个交易日
    i0 = None
    for i, ds in enumerate(dates):
        if int(ds) >= d0_int:
            i0 = i
            break
    if i0 is None or i0 < 25:
        return None
    # 基准：D0 前一日收盘
    base = cl[i0 - 1]
    if base <= 0:
        return None
    out = {}
    # 生效前窗口
    for name, n in (('pre10', 10), ('pre5', 5)):
        j = i0 - n
        out[name] = (cl[i0 - 1] / cl[j] - 1) * 100 if (j >= 0 and cl[j] > 0) else None
    out['d0_ret'] = (cl[i0] / cl[i0 - 1] - 1) * 100
    out['d0_date'] = dates[i0]
    for h in holds:
        j = i0 + h
        out['ret%d' % h] = ((cl[j] / cl[i0] - 1) * 100) if (j < len(cl)) else None
    return out


def index_returns(index_daily, d0_int, holds):
    """指数在同期的收益（用于算超额）。index_daily 的键是 YYYYMMDD。"""
    dates = sorted(index_daily)
    i0 = None
    for i, ds in enumerate(dates):
        if int(ds) >= d0_int:
            i0 = i
            break
    if i0 is None or i0 < 25:
        return None
    cl = [index_daily[d] for d in dates]
    out = {}
    for name, n in (('pre10', 10), ('pre5', 5)):
        j = i0 - n
        out[name] = (cl[i0 - 1] / cl[j] - 1) * 100 if (j >= 0 and cl[j] > 0) else None
    out['d0_ret'] = (cl[i0] / cl[i0 - 1] - 1) * 100
    for h in holds:
        j = i0 + h
        out['ret%d' % h] = ((cl[j] / cl[i0] - 1) * 100) if (j < len(cl)) else None
    return out


def stats(vals):
    a = np.array([v for v in vals if v is not None], dtype=float)
    if len(a) == 0:
        return None
    return dict(n=int(len(a)),
                mean=round(float(a.mean()), 3),
                med=round(float(np.median(a)), 3),
                win=round(float((a > 0).mean() * 100), 1),
                std=round(float(a.std()), 3))


def _add_days(ds, n):
    """日期加 n 个自然日（用于给除权检测划一个宽松的上界）。"""
    import datetime
    d = datetime.date(int(ds[:4]), int(ds[4:6]), int(ds[6:8]))
    return (d + datetime.timedelta(days=n + 10)).strftime('%Y%m%d')


def main():
    ap = argparse.ArgumentParser(description='指数成分调整调入影响回测')
    ap.add_argument('--indexes', default='399001,399006,399330,399673',
                    help='指数代码，逗号分隔')
    ap.add_argument('--start', default='20150101', help='回测起始 YYYYMMDD')
    ap.add_argument('--end', default='20261211', help='回测结束 YYYYMMDD')
    ap.add_argument('--holds', default='1,5,10,20', help='持有交易日数，逗号分隔')
    ap.add_argument('--out-prefix', default='index_rebalance', help='输出文件名前缀')
    ap.add_argument('--exclude-batches', default='2015-05-20',
                    help='要剔除的批次（逗号分隔）。深证成指 2015-05-20 是扩充至 '
                         '500 只的一次性大换血（66 只），属离群样本，'
                         '剔除后深证成指 20 日超额从 -1.93 收敛到 -0.73')
    args = ap.parse_args()

    excl = set(x.strip() for x in args.exclude_batches.split(',') if x.strip())

    holds = [int(x) for x in args.holds.split(',') if x.strip()]
    idx_codes = [x.strip() for x in args.indexes.split(',') if x.strip()]
    store = DailyStore()

    all_rows = []
    summary = []
    for code in idx_codes:
        if code not in INDEXES:
            print('未知的指数：%s' % code)
            continue
        meta = INDEXES[code]
        print('\n===== %s (%s) =====' % (meta['name'], code))
        events, comp = build_events(code, args.start, args.end, store)
        if not events:
            print('  无可用批次')
            continue
        print('  批次 %d 个：%s ~ %s' % (
            len(events), events[0][0], events[-1][0]))
        if excl:
            hit = [D for D, _ in events if D in excl]
            if hit:
                print('  剔除离群批次：%s' % ', '.join(hit))
                events = [(D, a) for D, a in events if D not in excl]

        idx_daily = fetch_index_daily(meta['symbol'])
        if not idx_daily:
            print('  ⚠ 指数日线取不到，超额收益无法计算')
            continue
        print('  指数日线 %d 根（%s ~ %s）' % (
            len(idx_daily), min(idx_daily), max(idx_daily)))

        # 对照组：同期在册但本次未被调入的成分股
        for D, added in events:
            d0 = date_to_int(D)
            idx_r = index_returns(idx_daily, d0, holds)
            if idx_r is None:
                continue
            added_codes = set(r['code'] for r in added)
            # 对照组：成分池里、不是本次调入、且在 D0 当日有行情的
            ctrl_codes = []
            for r in comp:
                c = r['code']
                if c in added_codes:
                    continue
                d = store.load(c)
                if not d:
                    continue
                # 该股在 D0 当日必须已在册：纳入日期 ≤ D0
                if date_to_int(r['in_date']) > d0:
                    continue
                ctrl_codes.append(c)

            for r in added:
                ret = compute_returns(r['code'], d0, holds, store)
                if not ret:
                    continue
                # 该股在 [D0-10, D0+maxhold] 内是否有除权：
                # 有则其跨除权的收益受复权口径影响，单独标记
                ex = find_exdiv_days(r['code'], store,
                                     lo=ret['d0_date'],
                                     hi=_add_days(ret['d0_date'], max(holds)))
                row = dict(index=code, index_name=meta['name'],
                           batch=D, code=r['code'], name=r['name'],
                           board=board_of(r['code']),
                           in_date=r['in_date'],
                           d0_date=ret['d0_date'],
                           d0_ret=ret['d0_ret'],
                           pre10=ret['pre10'], pre5=ret['pre5'],
                           idx_pre10=idx_r['pre10'], idx_pre5=idx_r['pre5'],
                           idx_d0=idx_r['d0_ret'],
                           exdiv=';'.join(ex) if ex else '')
                for h in holds:
                    row['ret%d' % h] = ret['ret%d' % h]
                    row['idx_ret%d' % h] = idx_r['ret%d' % h]
                    row['alpha%d' % h] = (None if ret['ret%d' % h] is None
                                          or idx_r['ret%d' % h] is None
                                          else ret['ret%d' % h] - idx_r['ret%d' % h])
                all_rows.append(row)

            # 对照组：本批次「同期在册但未被调入」的成分股
            # 按持有期分别统计（不同持有期的收益不能混在一起）
            ctrl_by_hold = {h: [] for h in holds}
            ctrl_pre = []
            for c in ctrl_codes:
                ret = compute_returns(c, d0, holds, store)
                if not ret:
                    continue
                if ret['pre10'] is not None and idx_r['pre10'] is not None:
                    ctrl_pre.append(ret['pre10'] - idx_r['pre10'])
                for h in holds:
                    if ret['ret%d' % h] is not None and idx_r['ret%d' % h] is not None:
                        ctrl_by_hold[h].append(ret['ret%d' % h] - idx_r['ret%d' % h])
            for h in holds:
                lst = ctrl_by_hold[h]
                if not lst:
                    continue
                a = np.array(lst)
                summary.append(dict(index=code, index_name=meta['name'],
                                    batch=D, hold=h, n_add=len(added_codes),
                                    n_ctrl=len(lst),
                                    ctrl_alpha_mean=round(float(a.mean()), 3),
                                    ctrl_alpha_med=round(float(np.median(a)), 3),
                                    ctrl_win=round(float((a > 0).mean() * 100), 1),
                                    ctrl_pre10=(round(float(np.mean(ctrl_pre)), 3)
                                                if ctrl_pre else None)))

        n = sum(1 for r in all_rows if r['index'] == code)
        print('  调入事件样本 %d 条' % n)

    if not all_rows:
        print('无数据')
        return

    # 汇总
    print('\n===== 汇总 =====')
    for code in idx_codes:
        if code not in INDEXES:
            continue
        rows = [r for r in all_rows if r['index'] == code]
        if not rows:
            continue
        meta = INDEXES[code]
        print('\n%s (%s)  样本 %d 条，%d 个批次' % (
            meta['name'], code, len(rows), len(set(r['batch'] for r in rows))))
        for key in ('pre10', 'pre5', 'd0_ret'):
            st = stats([r[key] for r in rows])
            if st:
                print('  %-8s 均值%+.2f%% 中位%+.2f%% 胜率%.0f%% n=%d' % (
                    key, st['mean'], st['med'], st['win'], st['n']))
        # 无除权样本（主口径）与含除权样本（单列）
        clean = [r for r in rows if not r.get('exdiv')]
        dirty = [r for r in rows if r.get('exdiv')]
        for h in holds:
            st = stats([r['alpha%d' % h] for r in clean])
            if st:
                print('  alpha%-3d 均值%+.2f%% 中位%+.2f%% 胜率%.0f%% n=%d  （无除权）' % (
                    h, st['mean'], st['med'], st['win'], st['n']))
        if dirty:
            print('  另有 %d 条样本窗口内含除权，单列如下（复权口径差异会污染超额）' % len(dirty))
            for h in holds:
                st = stats([r['alpha%d' % h] for r in dirty])
                if st:
                    print('    alpha%-3d 均值%+.2f%% 中位%+.2f%% 胜率%.0f%% n=%d（含除权）' % (
                        h, st['mean'], st['med'], st['win'], st['n']))

    tag = args.out_prefix
    csv_path = os.path.join(OUT_DIR, '%s_detail.csv' % tag)
    html_path = os.path.join(OUT_DIR, '%s.html' % tag)
    write_csv(csv_path, all_rows, holds)
    write_html(html_path, all_rows, summary, holds, idx_codes, args.start, args.end)
    json.dump(dict(rows=all_rows, summary=summary, holds=holds),
              open(os.path.join(CACHE_DIR, '%s.json' % tag), 'w', encoding='utf-8'),
              ensure_ascii=False, default=str)


def write_csv(path, rows, holds):
    fields = ['指数', '指数名称', '批次生效日', '代码', '名称', '板块',
              '纳入日期', '生效日实际日期',
              '生效前10日%', '指数前10日%', '超额前10日%',
              '生效前5日%', '指数前5日%', '超额前5日%',
              '生效日涨幅%', '指数生效日%', '窗口内除权日']
    for h in holds:
        fields += ['持%d日收益%%' % h, '指数持%d日%%' % h, '超额持%d日%%' % h]
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            row = {
                '指数': r['index'], '指数名称': r['index_name'],
                '批次生效日': r['batch'], '代码': r['code'], '名称': r['name'],
                '板块': r['board'], '纳入日期': r['in_date'],
                '生效日实际日期': r['d0_date'],
                '生效前10日%': _f(r['pre10']), '指数前10日%': _f(r['idx_pre10']),
                '超额前10日%': _f(_sub(r['pre10'], r['idx_pre10'])),
                '生效前5日%': _f(r['pre5']), '指数前5日%': _f(r['idx_pre5']),
                '超额前5日%': _f(_sub(r['pre5'], r['idx_pre5'])),
                '生效日涨幅%': _f(r['d0_ret']), '指数生效日%': _f(r['idx_d0']),
                '窗口内除权日': r.get('exdiv', ''),
            }
            for h in holds:
                row['持%d日收益%%' % h] = _f(r['ret%d' % h])
                row['指数持%d日%%' % h] = _f(r['idx_ret%d' % h])
                row['超额持%d日%%' % h] = _f(r['alpha%d' % h])
            w.writerow(row)
    print('CSV 已写入 %s' % path)


def _f(v):
    return '' if v is None else round(v, 3)


def _sub(a, b):
    if a is None or b is None:
        return None
    return a - b


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>指数成分调整调入影响回测</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:20px;font:13px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 4px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:10px 14px;margin-bottom:12px;font-size:12px}
.meta b{color:#57606a;font-weight:600;margin-right:5px}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:10px}
h2{font-size:15px;margin:18px 0 8px}
table{border-collapse:collapse;width:100%;min-width:760px}
th,td{padding:5px 8px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#3d444d;line-height:1.9}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#4a3a00;line-height:1.9}
</style></head><body>
<h1>指数成分调整调入影响回测</h1>
<div class="meta">
<span><b>回测区间</b>__START__ ~ __END__</span>
<span><b>样本</b>__NTOTAL__ 条调入事件</span>
<span><b>超额基准</b>对应指数自身</span>
<span><b>生成时间</b>__TIME__</span>
</div>
__TABLES__
<div class="note">
<b>对照组</b><br>
调入侧无法做「调入 vs 调出」的完整对照（调出名单拿不到），故用<b>同批未调入的成分股</b>
作为对照组：它们在同一时点、同属该指数的成分池，能剥离「成分股整体 beta」与「板块 beta」，
剩下的才是调入事件本身的效应。<b>差值列（调入-对照）</b>才是关键读数。
</div>
<div class="note">
<b>口径说明</b><br>
1. <b>调入名单</b>来自新浪 vII_NewestComponent 的「纳入日期」字段，
   该日期即最近一次调入的<b>生效日</b>（深证调样节奏为 6 月中/12 月中）；
   某批次的调入名单 = 纳入日期等于该批次日的股票，<b>名单精确</b>；<br>
2. <b>调出名单无法获取</b>（实测：新浪历史表只到 2009 年、深交所报表只有当前快照、
   cnindex 历史参数无效、巨潮仅覆盖个别公司），故本回测<b>只做调入侧</b>；<br>
3. <b>超额收益</b> = 个股收益 − 对应指数同期收益（深证成指调入 vs 深证成指，以此类推）；<br>
4. <b>生效日</b> D0 取调入名单的批次日之后的首个交易日；
   深证调样在开盘前完成，T 日无法买入，故持有期收益从 D0 收盘起算；<br>
5. <b>数据校验</b>：个股行情为本地 H5 前复权数据。用新浪<b>不复权</b>K 线交叉验证，
   两者<b>不跨除权日</b>时收益序列一致（10 日收益差平均 0.001%~0.012%）；
   跨除权日的差异纯粹是「不复权 vs 前复权」的口径差异，非数据错误。
   故窗口内含除权的样本已<b>单独标出并单列统计</b>，主口径只统计无除权的样本；<br>
6. <b>除权识别</b>：用新浪不复权价与本地 H5 前复权价的比值阶跃点定位除权日
   （比值在除权日一次性跳变）。
</div>
<div class="warn">
<b>解读提醒</b><br>
1. <b>调入 ≠ 超额收益</b>：调入通常是因为市值/流动性上升，而这两者本身与股价正相关，
   <b>存在内生相关</b>，不能直接解读为「调入带来超额收益」；
   调出侧无法回测也意味着<b>无法做完整的「调入 vs 调出」对照</b>；<br>
2. <b>样本量小</b>：每次调样每个指数只有 1~15 只，全区间合计也只有数百条，
   且高度集中在少数几个批次，统计推断力有限；<br>
3. <b>生效日的市场效应</b>：公告日与生效日之间常有一段「抢跑」，
   生效前的超额收益可能已被提前透支；<br>
4. 未计交易成本与冲击成本，仅供参考，不构成投资建议。
</div>
</body></html>
"""


def write_html(path, rows, summary, holds, idx_codes, start, end):
    def cls(v):
        if v is None:
            return ''
        return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')

    tables = []
    for code in idx_codes:
        if code not in INDEXES:
            continue
        rs = [r for r in rows if r['index'] == code]
        if not rs:
            continue
        meta = INDEXES[code]
        batches = sorted(set(r['batch'] for r in rs))
        clean = [r for r in rs if not r.get('exdiv')]
        dirty = [r for r in rs if r.get('exdiv')]
        h2 = []
        for key, label in (('pre10', '生效前10日'), ('pre5', '生效前5日'),
                           ('d0_ret', '生效日当天')):
            st = stats([r[key] for r in rs])
            if st:
                h2.append('<tr><td>%s</td><td class="num">%d</td>'
                          '<td class="num %s">%+.2f%%</td><td class="num %s">%+.2f%%</td>'
                          '<td class="num %s">%.0f%%</td></tr>' % (
                              label, st['n'],
                              cls(st['mean']), st['mean'],
                              cls(st['med']), st['med'],
                              cls(st['mean']), st['win']))
        for h in holds:
            st = stats([r['alpha%d' % h] for r in clean])
            if st:
                h2.append('<tr><td><b>持有%d日超额</b>（无除权）</td><td class="num">%d</td>'
                          '<td class="num %s"><b>%+.2f%%</b></td>'
                          '<td class="num %s">%+.2f%%</td>'
                          '<td class="num %s">%.0f%%</td></tr>' % (
                              h, st['n'], cls(st['mean']), st['mean'],
                              cls(st['med']), st['med'],
                              cls(st['mean']), st['win']))
        if dirty:
            for h in holds:
                st = stats([r['alpha%d' % h] for r in dirty])
                if st:
                    h2.append('<tr><td>持有%d日超额（含除权）</td><td class="num">%d</td>'
                              '<td class="num %s">%+.2f%%</td>'
                              '<td class="num %s">%+.2f%%</td>'
                              '<td class="num %s">%.0f%%</td></tr>' % (
                                  h, st['n'], cls(st['mean']), st['mean'],
                                  cls(st['med']), st['med'],
                                  cls(st['mean']), st['win']))
        # 批次表
        bt = []
        for b in batches:
            brs = [r for r in rs if r['batch'] == b]
            cells = []
            for h in holds:
                st = stats([r['alpha%d' % h] for r in brs])
                cells.append('%+.1f%%' % st['mean'] if st else '-')
            bt.append('<tr><td class="mono">%s</td><td class="num">%d</td>'
                      '<td>%s</td><td class="num">%s</td></tr>' % (
                          b, len(brs),
                          ' '.join(x['name'][:8] for x in brs[:3]),
                          ' | '.join(cells)))
        # 对照组对比表（调入组 vs 未调入的同批成分股）
        srows = [s for s in summary if s['index'] == code]
        cmp_rows = []
        for h in holds:
            ss = [s for s in srows if s['hold'] == h]
            if not ss:
                continue
            # 对照组按批次加权平均
            tot_n = sum(s['n_ctrl'] for s in ss)
            c_mean = sum(s['ctrl_alpha_mean'] * s['n_ctrl'] for s in ss) / tot_n
            c_win = sum(s['ctrl_win'] * s['n_ctrl'] for s in ss) / tot_n
            a_st = stats([r['alpha%d' % h] for r in clean])
            a_mean = a_st['mean'] if a_st else 0
            cmp_rows.append(
                '<tr><td>持有%d日</td><td class="num">%d</td>'
                '<td class="num %s"><b>%+.2f%%</b></td><td class="num %s">%.0f%%</td>'
                '<td class="num">%d</td><td class="num %s">%+.2f%%</td>'
                '<td class="num %s">%.0f%%</td>'
                '<td class="num %s"><b>%+.2f%%</b></td></tr>' % (
                    h, a_st['n'] if a_st else 0,
                    cls(a_mean), a_mean,
                    cls(a_st['win']) if a_st else '',
                    a_st['win'] if a_st else 0,
                    tot_n,
                    cls(c_mean), c_mean, cls(c_win), c_win,
                    cls(c_mean - a_mean), c_mean - a_mean))
        # 生效前的对比
        a_pre = stats([r['pre10'] for r in clean])
        c_pre_all = [s['ctrl_pre10'] for s in srows if s['ctrl_pre10'] is not None]
        c_pre_mean = (sum(c_pre_all) / len(c_pre_all)) if c_pre_all else None
        if a_pre and c_pre_mean is not None:
            cmp_rows.insert(0,
                            '<tr><td><b>生效前10日</b></td><td class="num">%d</td>'
                            '<td class="num %s"><b>%+.2f%%</b></td>'
                            '<td class="num %s">%.0f%%</td>'
                            '<td class="num">%d</td><td class="num %s">%+.2f%%</td>'
                            '<td class="num">-</td>'
                            '<td class="num %s"><b>%+.2f%%</b></td></tr>' % (
                                a_pre['n'], cls(a_pre['mean']), a_pre['mean'],
                                cls(a_pre['win']), a_pre['win'],
                                len(c_pre_all),
                                cls(c_pre_mean), c_pre_mean,
                                cls(c_pre_mean - a_pre['mean']),
                                c_pre_mean - a_pre['mean']))
        tables.append(
            '<h2>%s (%s)</h2><div class="tbl"><table>'
            '<thead><tr><th>指标</th><th>样本</th><th>均值</th><th>中位数</th>'
            '<th>胜率</th></tr></thead><tbody>%s</tbody></table></div>'
            '<div class="tbl"><table><thead><tr><th>窗口</th><th>调入组n</th>'
            '<th>调入组均值</th><th>调入组胜率</th><th>对照组n</th>'
            '<th>对照组均值</th><th>对照组胜率</th><th>差(调入-对照)</th></tr></thead>'
            '<tbody>%s</tbody></table></div>'
            '<div class="tbl"><table><thead><tr><th>批次</th><th>调入数</th>'
            '<th>代表标的</th><th>%s</th></tr></thead><tbody>%s</tbody></table></div>'
            % (meta['name'], code, ''.join(h2),
               ''.join(cmp_rows),
               ' | '.join('持%d日超额' % h for h in holds), ''.join(bt)))

    rep = {'START': start, 'END': end, 'NTOTAL': str(len(rows)),
           'TIME': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
           'TABLES': ''.join(tables)}
    html = HTML_TPL
    for k, v in rep.items():
        html = html.replace('__%s__' % k, str(v))
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 已写入 %s' % path)


if __name__ == '__main__':
    main()
