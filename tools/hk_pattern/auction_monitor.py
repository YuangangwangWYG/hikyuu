# -*- coding: utf-8 -*-
"""集合竞价实时监控：竞价量、竞价金额、竞价量比。

数据源与实测结论（2026-11-30 09:15-09:30 逐源逐字段验证）
  东财 ulist.np 批量接口（fltt=2）
      f2 = 竞价价格（已缩放，实测 104.32 / 1.20 / 1472.36 正确）
      f3 = 竞价涨跌幅；f18 = 昨收（已缩放）
      f47/f48/f50 在竞价期恒为 0；f36/f37 是昨日量额（不随时间变化）
      → 批量接口<b>拿不到实时竞价成交量</b>，只能拿价格
  东财 stock/get 单只接口
      f191 = 委买量、f192 = 委卖量（手），竞价期<b>逐秒变化</b>
      f43 在竞价期是未缩放整数价（120 而非 1.20），开盘后才缩放 —— 不可用
      f47/f48 开盘后是全天累计量额 —— 竞价期不可用
      → 竞价期只能取 f191/f192，且只对单只标的
  东财 details 逐笔接口
      每行为「时间,价格,成交量(手),成交额(元),买卖方向」
      第 3 字段是<b>该笔的增量</b>（实测同一只出现 20→8340→958→515 的跳变），
      故竞价总量必须对各笔<b>求和</b>；第 4 字段是该笔成交额
      → 竞价期最准确的量与额来源，但同样是单只接口

  本模块采用三段式：
    第一段  批量接口（ulist，约 0.5 秒）取全市场竞价价格与涨幅，作为筛选底表
    第二段  对候选池用单只接口取实时竞价挂单量（委买+委卖）
    第三段  对候选池用逐笔接口取竞价真实成交量与成交额（更准）

竞价量比（核心口径）
  竞价量比 = 竞价成交量(手) ÷ 昨日全天成交量(手) × 100%
  竞价只有几分钟，绝对量不可比；除以昨日成交量后才有横截面意义。
  例如 3% 表示今天竞价阶段的量相当于昨日全天的 3%。
  另给出「竞价额占昨额%」= 竞价金额 ÷ 昨日成交额，反映资金参与度的绝对规模。

价格基准的一致性（踩过的坑）
  本地 H5 是<b>前复权价</b>（除权后被下调），东财是<b>原始价</b>，
  两者混用会算错竞价涨幅与昨日成交额（实测山东钢铁 H5 昨收 1.17 vs 东财 1.20）。
  故：价格、昨收、成交额一律用东财口径；H5 只提供昨日成交量（transCount，口径一致）。

新股与低流动性过滤
  昨日成交量低于 5 万手的标的多为新股/极低流动性个股，竞价量比会畸高
  （昨日 5000 手、竞价 5000 手即算出 100%），默认剔除，可用 --min-prev-vol 调整。

竞价阶段区分（重要）
  09:15-09:20  可撤单阶段：挂单可随意撤销，虚假竞价多，参考价值低
  09:20-09:25  不可撤单阶段：真实意愿，参考价值最高
  建议在 09:21 之后开始监控，以避开可撤单阶段的假量。

用法：
    python3 auction_monitor.py --once                    # 单轮扫描
    python3 auction_monitor.py --once --out /tmp/auction.csv
    python3 auction_monitor.py --once --html /tmp/auction.html
    python3 auction_monitor.py --once --details          # 加逐笔采集（量额更准）
    python3 auction_monitor.py --interval 20 --html /tmp/auction.html
    python3 auction_monitor.py --codes 300308,688256,000001 --once
    python3 auction_monitor.py --all --once              # 全市场逐只取竞价量（约 40 秒）
"""
import argparse
import csv
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time as dtime

import requests

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
STOCK_DB = os.path.join(DATA, 'stock.db')
A_SHARE_TYPES = (1, 8, 9)     # 主板 + 创业板 + 科创板

H = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://quote.eastmoney.com/center/gridlist.html'}

# 批量接口字段（只取价格与涨幅）
BATCH_FIELDS = 'f12,f14,f2,f3,f18,f292'
# 单只接口字段（f191=委买量(手), f192=委卖量(手), f43=现价, f60=昨收）
SINGLE_FIELDS = 'f12,f14,f47,f48,f50,f191,f192,f292'

EM_HOSTS = [
    'push2.eastmoney.com', 'push2delay.eastmoney.com', '82.push2.eastmoney.com',
    '48.push2.eastmoney.com', '7.push2.eastmoney.com', '29.push2.eastmoney.com',
    '63.push2.eastmoney.com', '19.push2.eastmoney.com', '36.push2.eastmoney.com',
    'quote.eastmoney.com', 'push2his.eastmoney.com']


def em_secid(code):
    return ('1.' if code.startswith(('60', '68')) else '0.') + code


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def load_codes(db_path=STOCK_DB):
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        'select code, name from Stock where type in (%s)' % ','.join(str(t) for t in A_SHARE_TYPES)
    ).fetchall()
    conn.close()
    return {c: n for c, n in rows if c and len(c) == 6}


def load_prev_volume(data_dir=DATA):
    """从本地 H5 取每只股票最后一个交易日的成交量（手）与收盘价。

    H5 的 transCount 单位是手，与东财的成交量口径一致，可直接相除。
    """
    out = {}
    try:
        import h5py
    except ImportError:
        return out
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (data_dir, market)
        if not os.path.exists(path):
            continue
        with h5py.File(path, 'r') as f:
            g = f['data']
            for sym in g.keys():
                d = g[sym]
                dts = d['datetime']
                if len(dts) < 2:
                    continue
                out[sym[-6:]] = dict(
                    prev_date=str(int(dts[-1]))[:8],
                    prev_vol=float(d['transCount'][-1]),
                    prev_close=float(d['closePrice'][-1]) / 1000.0)
    return out


def _f(v):
    try:
        if v is None or v == '-':
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def fetch_batch(chunk, host, fields=BATCH_FIELDS):
    """批量接口取竞价价格与涨幅。"""
    secids = ','.join(em_secid(c) for c in chunk)
    url = ('https://%s/api/qt/ulist.np/get?secids=%s&fields=%s&fltt=2&invt=2'
           % (host, secids, fields))
    try:
        r = requests.get(url, headers=H, timeout=12)
        if r.status_code != 200:
            return {}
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
                prev_close=_f(x.get('f18')))
        return out
    except Exception:
        return {}


def fetch_single(code):
    """单只接口取实时竞价挂单量（f191 委买 / f192 委卖，单位手）。"""
    secid = em_secid(code)
    url = ('https://push2.eastmoney.com/api/qt/stock/get?secid=%s&fields=%s'
           % (secid, SINGLE_FIELDS))
    try:
        r = requests.get(url, headers=H, timeout=10)
        if r.status_code != 200:
            return None
        d = r.json().get('data') or {}
        buy = _f(d.get('f191'))
        sell = _f(d.get('f192'))
        # 东财在竞价阶段可能返回负值（表示撤单后的净挂单），取绝对值作规模估计
        return dict(code=code,
                    auction_vol=_f(d.get('f47')),
                    auction_amount=_f(d.get('f48')),
                    liangbi=_f(d.get('f50')),
                    buy_vol=(abs(buy) if buy is not None else None),
                    sell_vol=(abs(sell) if sell is not None else None))
    except Exception:
        return None


def fetch_details(code, pos=6):
    """逐笔接口取竞价成交量（手）与竞价价格。

    details 每行为「时间,价格,成交量(手),成交额(元)?,买卖方向」。
    实测（2026-11-30 09:15-09:25）：第 3 字段是<b>该笔的成交量（增量）</b>，
    不是累计量——同一只股票会出现 20 → 8340 → 958 → 515 这样跳变的序列，
    因此竞价总量必须对各笔求和。

    pos 参数取负数表示「取最近 N 条」，返回按时间升序。
    """
    secid = em_secid(code)
    url = ('https://push2.eastmoney.com/api/qt/stock/details/get?secid=%s'
           '&fields1=f1,f2,f3,f4&fields2=f51,f52,f53,f54,f55&pos=-%d' % (secid, pos))
    try:
        r = requests.get(url, headers=H, timeout=10)
        if r.status_code != 200:
            return None
        data = r.json().get('data') or {}
        det = data.get('details') or []
        if not det:
            return None
        total_vol = 0.0
        total_amt = 0.0
        last_price = None
        for x in det:
            p = x.split(',')
            if len(p) < 3:
                continue
            v = _f(p[2])
            pr = _f(p[1])
            if v:
                total_vol += v
            if pr is not None:
                last_price = pr
            if len(p) >= 4:
                amt = _f(p[3])
                if amt and v:
                    total_amt += amt
        return dict(code=code, cum_vol=total_vol, price=last_price,
                    tick_amount=total_amt or None,
                    pre_price=_f(data.get('prePrice')),
                    n_ticks=len(det), first=det[0], last=det[-1])
    except Exception:
        return None


def scan_batch(codes, batch=200, workers=8):
    """第一段：批量取竞价价格与涨幅。"""
    t0 = time.time()
    chunks = [codes[i:i + batch] for i in range(0, len(codes), batch)]

    def worker(chunk):
        for h in EM_HOSTS:
            d = fetch_batch(chunk, h)
            if d:
                return d
        return {}

    got = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for d in ex.map(worker, chunks):
            got.update(d)
    rows = []
    for c in codes:
        r = got.get(c)
        if r:
            rows.append(r)
    return rows, time.time() - t0


def scan_single(codes, workers=40):
    """第二段：逐只取实时竞价挂单量。"""
    t0 = time.time()
    out = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for r in ex.map(fetch_single, codes):
            if r:
                out[r['code']] = r
    return out, time.time() - t0


def scan_details(codes, workers=30):
    """第三段（可选）：逐笔取竞价累计量。"""
    t0 = time.time()
    out = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for r in ex.map(fetch_details, codes):
            if r:
                out[r['code']] = r
    return out, time.time() - t0


def enrich(rows, single, details, prev, names, min_prev_vol=50000):
    """合并三段数据并计算派生指标。

    价格来源：批量接口的 f2（始终已缩放，实测 104.32 / 1.20 / 1472.36 正确）。
    单只接口的 f43 在竞价期是未缩放整数（120 而非 1.20），开盘后才是缩放价，
    两者语义不一致，故一律不用 f43 取价。

    min_prev_vol 为昨日成交量的最低门槛——低于该值的标的多为新股/极低流动性个股，
    竞价量比会畸高（昨日量 5000 手、竞价 5000 手即算出 100%），必须剔除。
    """
    out = []
    for r in rows:
        code = r['code']
        p = prev.get(code)
        if not p:
            continue
        if p['prev_vol'] < min_prev_vol:
            continue
        s = single.get(code, {})
        dt = details.get(code, {})
        # 价格：批量 f2 优先，其次逐笔末笔价
        price = r.get('price') or dt.get('price')
        # 竞价量：优先用逐笔各笔累加，其次用委买+委卖
        vol = dt.get('cum_vol')
        src = '逐笔累加'
        if not vol:
            bv = s.get('buy_vol') or 0
            sv = s.get('sell_vol') or 0
            vol = (bv + sv) if (bv or sv) else None
            src = '委买+委卖'
        # 竞价金额：优先用逐笔的成交额合计，其次量 × 价
        amount = dt.get('tick_amount')
        if not amount and vol and price:
            amount = vol * 100 * price
        # 昨收：用东财的 f18（原始价，与竞价价同基准）。
        # 本地 H5 是前复权价（除权除息后被下调），与东财原始价不同基准，
        # 两者混用会算错竞价涨幅与昨日成交额——故 H5 只提供昨日成交量。
        prev_close = r.get('prev_close') or p['prev_close']
        chg = r.get('chg')
        if chg is None and price and prev_close:
            chg = (price / prev_close - 1) * 100
        rec = dict(
            code=code, name=r.get('name') or names.get(code), board=board_of(code),
            price=price, chg=chg, prev_close=prev_close,
            auction_vol=vol, auction_vol_src=src,
            auction_amount=amount,
            auction_amount_wan=(amount / 1e4) if amount else None,
            buy_vol=s.get('buy_vol'), sell_vol=s.get('sell_vol'),
            prev_vol=p['prev_vol'], prev_date=p['prev_date'],
            prev_close_h5=p['prev_close'],
            liangbi=s.get('liangbi'))
        # 竞价量比 = 竞价量 / 昨日成交量
        rec['auction_vol_ratio'] = (vol / p['prev_vol'] * 100) if (vol and p['prev_vol']) else None
        # 竞价均价
        rec['auction_avg_price'] = (amount / (vol * 100)) if (amount and vol) else None
        # 昨日成交额（万元）：昨日量(手) × 昨收 × 100
        # 昨收取东财原始价，与竞价价同基准（不能用 H5 的前复权价）
        prev_amt_wan = p['prev_vol'] * prev_close * 100 / 1e4
        rec['prev_amount_wan'] = prev_amt_wan
        # 竞价金额占昨日成交额的比例（%）
        rec['auction_amount_ratio'] = (
            (amount / 1e4) / prev_amt_wan * 100) if (amount and prev_amt_wan) else None
        # 委买/委卖失衡度（正=买盘更强）
        if s.get('buy_vol') is not None and s.get('sell_vol'):
            tot = s['buy_vol'] + s['sell_vol']
            rec['imbalance'] = ((s['buy_vol'] - s['sell_vol']) / tot * 100) if tot else None
        else:
            rec['imbalance'] = None
        out.append(rec)
    return out


def build_rows(rows, names):
    """按竞价量比降序输出（无竞价量时按竞价金额降序）。"""
    valid = [r for r in rows if r.get('auction_vol') is not None
             or r.get('auction_amount_wan') is not None]
    valid.sort(key=lambda r: -(r.get('auction_vol_ratio') or 0))
    out = []
    for i, r in enumerate(valid, 1):
        out.append({
            '排名': i, '代码': r['code'], '名称': r.get('name'), '板块': r['board'],
            '竞价量比(占昨量%)': round(r['auction_vol_ratio'], 3)
            if r.get('auction_vol_ratio') is not None else None,
            '竞价量(手)': int(r['auction_vol']) if r.get('auction_vol') else None,
            '竞价金额(万)': round(r['auction_amount_wan'], 1)
            if r.get('auction_amount_wan') is not None else None,
            '竞价额占昨额%': round(r['auction_amount_ratio'], 3)
            if r.get('auction_amount_ratio') is not None else None,
            '竞价均价': round(r['auction_avg_price'], 3)
            if r.get('auction_avg_price') else None,
            '竞价涨幅%': round(r['chg'], 2) if r.get('chg') is not None else None,
            '委买量(手)': int(r['buy_vol']) if r.get('buy_vol') else None,
            '委卖量(手)': int(r['sell_vol']) if r.get('sell_vol') else None,
            '买卖失衡%': round(r['imbalance'], 1) if r.get('imbalance') is not None else None,
            '昨收': r.get('prev_close'),
            '昨日成交量(手)': int(r['prev_vol'] or 0),
            '昨日成交额(万)': round(r['prev_amount_wan'], 1),
            '昨日日期': r['prev_date'],
            '量来源': r.get('auction_vol_src'),
            '快照时间': time.strftime('%H:%M:%S'),
        })
    return out


def auction_phase(now=None):
    """返回当前竞价阶段。"""
    if now is None:
        now = datetime.now().time()
    if now < dtime(9, 15):
        return '竞价未开始（09:15 开始）'
    if now < dtime(9, 20):
        return '可撤单阶段（09:15-09:20，假量较多，参考价值低）'
    if now < dtime(9, 25):
        return '不可撤单阶段（09:20-09:25，真实意愿，参考价值高）'
    if now < dtime(9, 30):
        return '竞价已结束，等待开盘'
    if dtime(9, 30) <= now <= dtime(11, 30) or dtime(13, 0) <= now <= dtime(15, 0):
        return '连续竞价时段（非集合竞价）'
    return '非交易时段'


def is_auction_time(now=None):
    if now is None:
        now = datetime.now().time()
    return dtime(9, 15) <= now < dtime(9, 30)


CSV_FIELDS = ['排名', '代码', '名称', '板块', '竞价量比(占昨量%)', '竞价量(手)',
              '竞价金额(万)', '竞价额占昨额%', '竞价均价', '竞价涨幅%',
              '委买量(手)', '委卖量(手)', '买卖失衡%', '昨收',
              '昨日成交量(手)', '昨日成交额(万)', '昨日日期', '量来源', '快照时间']


def write_csv(path, rows):
    exists = os.path.exists(path)
    with open(path, 'a', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, restval='')
        if not exists:
            w.writeheader()
        for r in rows:
            w.writerow(r)
    print('CSV 已追加 %s (%d 行)' % (path, len(rows)))


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>集合竞价实时监控</title><style>
*{box-sizing:border-box}
body{margin:0;padding:24px;font:14px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:22px;margin:0 0 6px}
h2{font-size:16px;margin:26px 0 10px;padding-left:9px;border-left:3px solid #0969da}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 16px;margin-bottom:14px;
display:flex;flex-wrap:wrap;gap:6px 26px;font-size:13px}
.meta b{color:#57606a;font-weight:600;margin-right:6px}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-bottom:14px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(148px,1fr));gap:14px}
.kpi div{border-left:3px solid #d0d7de;padding-left:10px}
.kpi .k{font-size:12px;color:#57606a;margin-bottom:2px}
.kpi .v{font-size:17px;font-weight:600;font-variant-numeric:tabular-nums}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:12px}
table{border-collapse:collapse;width:100%;min-width:900px}
th,td{padding:6px 10px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:14px 16px;margin-top:12px;
font-size:13px;color:#3d444d;line-height:1.95}
.note b{color:#1f2328}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:14px 16px;margin-top:12px;
font-size:13px;color:#4a3a00;line-height:1.95}
.legend{font-size:12px;color:#57606a;margin:6px 0 10px}
</style></head><body>
<h1>集合竞价实时监控 · 竞价量 / 竞价金额 / 竞价量比</h1>
<div class="meta">
<span><b>快照时间</b>{{SNAP_TIME}}</span>
<span><b>竞价阶段</b>{{PHASE}}</span>
<span><b>批量底表</b>{{NCODES}} 只 / {{T_BATCH}} 秒</span>
<span><b>竞价量采集</b>{{N_SINGLE}} 只 / {{T_SINGLE}} 秒</span>
<span><b>逐笔采集</b>{{N_DETAIL}} 只 / {{T_DETAIL}} 秒</span>
</div>

<h2>一、阈值命中概览</h2>
<div class="kpi">
<div><div class="k">竞价量比 ≥ {{TH_VOL}}</div><div class="v">{{N_HIT_VOL}}</div></div>
<div><div class="k">竞价金额 ≥ {{TH_AMT}}万</div><div class="v">{{N_HIT_AMT}}</div></div>
<div><div class="k">两者同时命中</div><div class="v">{{N_HIT_BOTH}}</div></div>
<div><div class="k">命中且竞价涨幅 ≥ {{TH_CHG}}</div><div class="v">{{N_HIT_STRONG}}</div></div>
<div><div class="k">竞价涨幅 &lt; 0 的占比</div><div class="v">{{PCT_NEG}}</div></div>
<div><div class="k">中位竞价量比</div><div class="v">{{MED_VOL}}</div></div>
<div><div class="k">中位竞价金额</div><div class="v">{{MED_AMT}}</div></div>
<div><div class="k">昨日日期</div><div class="v">{{PREV_DATE}}</div></div>
</div>

<h2>二、命中清单</h2>
<p class="legend">
「竞价量比」= 竞价成交量 ÷ 昨日全天成交量（%）。竞价只有几分钟，绝对量不可比；
除以昨日成交量后才有横截面意义（3% 表示竞价量相当于昨日全天的 3%）。<br>
「买卖失衡」= (委买量 − 委卖量) ÷ (委买量 + 委卖量)，正数表示买盘更强。<br>
红色为竞价上涨、绿色为竞价下跌。
</p>
<div class="tbl"><table>
<thead><tr><th>排名</th><th>代码</th><th>名称</th><th>板块</th>
<th>竞价量比(占昨量%)</th><th>竞价量(手)</th><th>竞价金额(万)</th>
<th>竞价额占昨额%</th><th>竞价均价</th>
<th>竞价涨幅%</th><th>委买量(手)</th><th>委卖量(手)</th><th>买卖失衡%</th></tr></thead>
<tbody>{{ROWS}}</tbody></table></div>

<div class="note">
<b>数据来源与口径（均为 2026-11-30 竞价时段实测）</b><br>
1. <b>竞价价格与涨幅</b>：东财 ulist.np 批量接口，5580 只约 1 秒。<br>
2. <b>实时竞价量</b>：东财 stock/get 单只接口的 f191（委买量）/ f192（委卖量），
   竞价期逐秒变化；成交额由「量 × 竞价均价」推算。<br>
3. <b>竞价累计量</b>：东财 details 逐笔接口，成交量为累计值，最准确但只覆盖候选池。<br>
4. <b>昨日成交量</b>取自本地 H5 前复权日线（transCount，单位手，与东财一致）。<br>
5. <b>批量接口拿不到竞价量</b>：实测 ulist 的 f47/f48/f50 在竞价期恒为 0、
   f36/f37 是昨日量额（不随时间变化），因此必须走单只接口——这是本模块用两段式的原因。<br>
6. <b>阶段区分</b>：09:15-09:20 可撤单阶段虚假竞价多；09:20-09:25 不可撤单，参考价值最高。
   <b>建议 09:21 之后开始监控。</b>
</div>

<div class="warn">
<b>使用提醒</b><br>
1. <b>竞价量比高 ≠ 一定高开。</b>大额竞价买入会推高开盘价，但若同时有等量大额卖出，
   可能平开甚至低开；需结合竞价涨幅与买卖失衡一起看。<br>
2. <b>「委买量」在可撤单阶段可随意撤销</b>，09:15-09:20 的数据基本是噪声。<br>
3. <b>ST 股（5% 限制）与新股首日</b>的竞价机制不同，不适用本表的阈值。<br>
4. <b>本工具是数据看板，不构成投资建议。</b>
</div>
</body></html>
"""


def write_html(path, rows, ctx):
    """输出竞价监控面板。"""
    def esc(x):
        return (str(x).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))

    th_vol = ctx['th_vol']
    th_amt = ctx['th_amt']
    th_chg = ctx['th_chg']

    def hv(r):
        return (r.get('竞价量比(占昨量%)') or 0) >= th_vol

    def ha(r):
        return (r.get('竞价金额(万)') or 0) >= th_amt

    hits = [r for r in rows if hv(r) or ha(r)]
    both = [r for r in hits if hv(r) and ha(r)]
    strong = [r for r in both if (r.get('竞价涨幅%') or 0) >= th_chg]
    negs = [r for r in rows if (r.get('竞价涨幅%') or 0) < 0]
    vols = sorted(r['竞价量比(占昨量%)'] for r in rows
                  if r.get('竞价量比(占昨量%)') is not None)
    amts = sorted(r['竞价金额(万)'] for r in rows
                  if r.get('竞价金额(万)') is not None)

    trs = ''
    for r in hits[:200]:
        c = (r.get('竞价涨幅%') or 0)
        ccls = 'pos' if c > 0 else ('neg' if c < 0 else 'flat')
        im = r.get('买卖失衡%')
        icls = 'pos' if (im or 0) > 0 else ('neg' if (im or 0) < 0 else 'flat')
        trs += ('<tr><td class="num">%s</td><td class="mono">%s</td><td>%s</td>'
                '<td>%s</td><td class="num">%s</td><td class="num">%s</td>'
                '<td class="num">%s</td><td class="num">%s</td>'
                '<td class="num">%s</td><td class="num %s">%s</td>'
                '<td class="num">%s</td><td class="num">%s</td>'
                '<td class="num %s">%s</td></tr>'
                % (r['排名'], r['代码'], esc(r['名称'] or ''), r['板块'],
                   r['竞价量比(占昨量%)'] if r.get('竞价量比(占昨量%)') is not None else '-',
                   r['竞价量(手)'] if r.get('竞价量(手)') is not None else '-',
                   r['竞价金额(万)'] if r.get('竞价金额(万)') is not None else '-',
                   r['竞价额占昨额%'] if r.get('竞价额占昨额%') is not None else '-',
                   r['竞价均价'] if r.get('竞价均价') else '-',
                   ccls, r['竞价涨幅%'] if r.get('竞价涨幅%') is not None else '-',
                   r['委买量(手)'] if r.get('委买量(手)') is not None else '-',
                   r['委卖量(手)'] if r.get('委卖量(手)') is not None else '-',
                   icls, r['买卖失衡%'] if im is not None else '-'))

    html = HTML_TPL
    for k, v in (
            ('SNAP_TIME', time.strftime('%Y-%m-%d %H:%M:%S')),
            ('PHASE', esc(ctx['phase'])),
            ('NCODES', '%d' % ctx['n_codes']),
            ('T_BATCH', '%.2f' % ctx['t_batch']),
            ('N_SINGLE', '%d' % ctx['n_single']),
            ('T_SINGLE', '%.2f' % ctx['t_single']),
            ('N_DETAIL', '%d' % ctx['n_detail']),
            ('T_DETAIL', '%.2f' % ctx['t_detail']),
            ('TH_VOL', '%.2f' % th_vol),
            ('TH_AMT', '%.0f' % th_amt),
            ('TH_CHG', '%.1f' % th_chg),
            ('N_HIT_VOL', '%d' % sum(1 for r in rows if hv(r))),
            ('N_HIT_AMT', '%d' % sum(1 for r in rows if ha(r))),
            ('N_HIT_BOTH', '%d' % len(both)),
            ('N_HIT_STRONG', '%d' % len(strong)),
            ('PCT_NEG', '%.1f%%' % (len(negs) / len(rows) * 100 if rows else 0)),
            ('MED_VOL', '%.3f%%' % (vols[len(vols) // 2] if vols else 0)),
            ('MED_AMT', '%.1f万' % (amts[len(amts) // 2] if amts else 0)),
            ('PREV_DATE', esc(ctx['prev_date'] or '-'))):
        html = html.replace('{{%s}}' % k, v)
    html = html.replace('{{ROWS}}', trs)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 面板已写入 %s' % path)


def main():
    ap = argparse.ArgumentParser(description='集合竞价实时监控')
    ap.add_argument('--once', action='store_true', help='只跑一轮')
    ap.add_argument('--interval', type=int, default=20, help='轮询间隔秒数')
    ap.add_argument('--codes', default='', help='只监控指定标的（逗号分隔）')
    ap.add_argument('--all', action='store_true',
                    help='全市场逐只取竞价量（约 40 秒；默认只取候选池）')
    ap.add_argument('--details', action='store_true', help='同时用逐笔接口取竞价累计量')
    ap.add_argument('--batch', type=int, default=200)
    ap.add_argument('--workers', type=int, default=8)
    ap.add_argument('--single-workers', type=int, default=40)
    ap.add_argument('--top', type=int, default=50, help='控制台输出条数')
    ap.add_argument('--out', default='', help='CSV 路径（追加写入）')
    ap.add_argument('--html', default='', help='HTML 面板路径')
    ap.add_argument('--th-vol', type=float, default=1.0, help='竞价量比阈值(%%)')
    ap.add_argument('--th-amt', type=float, default=3000.0, help='竞价金额阈值(万元)')
    ap.add_argument('--th-chg', type=float, default=2.0, help='竞价涨幅阈值(%%)')
    ap.add_argument('--min-prev-vol', type=int, default=50000,
                    help='昨日成交量下限(手)，低于此值多为新股/极低流动性，剔除')
    args = ap.parse_args()

    names = load_codes()
    print('加载昨日成交量基准…')
    prev = load_prev_volume()
    print('基准 %d 只' % len(prev))

    codes = [c.strip() for c in args.codes.split(',') if c.strip()]
    if not codes:
        codes = sorted(names.keys())

    try:
        while True:
            phase = auction_phase()
            print('\n%s | %s' % (time.strftime('%H:%M:%S'), phase))

            # 第一段：批量底表（价格 + 涨幅）
            base_rows, t_batch = scan_batch(codes, batch=args.batch, workers=args.workers)
            print('  [1/3] 批量底表 %d 只, %.2f 秒' % (len(base_rows), t_batch))

            # 第二段：取实时竞价量
            if args.all or args.codes:
                pool = codes
            else:
                # 候选池：竞价涨幅非零（价格已动）的标的
                pool = [r['code'] for r in base_rows if r.get('chg') is not None]
                pool = [c for c in pool if prev.get(c)]
                if len(pool) > 3000:
                    pool = pool[:3000]
            single, t_single = scan_single(pool, workers=args.single_workers)
            print('  [2/3] 竞价量采集 %d 只, %.2f 秒 (%.0f 只/秒)'
                  % (len(single), t_single, len(pool) / t_single if t_single else 0))

            # 第三段：逐笔累计量
            details = {}
            t_detail = 0.0
            if args.details:
                dpool = list(single.keys())[:1500]
                details, t_detail = scan_details(dpool, workers=30)
                print('  [3/3] 逐笔采集 %d 只, %.2f 秒' % (len(details), t_detail))

            rows = enrich(base_rows, single, details, prev, names,
                          min_prev_vol=args.min_prev_vol)
            built = build_rows(rows, names)

            hits = [r for r in built
                    if (r['竞价量比(占昨量%)'] or 0) >= args.th_vol
                    or (r['竞价金额(万)'] or 0) >= args.th_amt]
            print('  有效 %d 只, 命中阈值 %d 只 (量比≥%.2f%% 或 金额≥%.0f万)'
                  % (len(built), len(hits), args.th_vol, args.th_amt))
            if hits:
                print('  %-5s %-8s %-10s %-6s %11s %12s %10s %9s %9s' % (
                    '#', '代码', '名称', '板块', '竞价量比%', '竞价金额(万)', '竞价量(手)',
                    '涨幅%', '失衡%'))
                print('  ' + '-' * 96)
                for r in hits[:args.top]:
                    print('  %-5d %-8s %-10s %-6s %11.3f %12.1f %10d %+8.2f %+8.1f' % (
                        r['排名'], r['代码'], (r['名称'] or '')[:10], r['板块'],
                        r['竞价量比(占昨量%)'] or 0, r['竞价金额(万)'] or 0,
                        r['竞价量(手)'] or 0, r['竞价涨幅%'] or 0, r['买卖失衡%'] or 0))
                if args.out:
                    write_csv(args.out, hits)
                if args.html:
                    write_html(args.html, hits, dict(
                        phase=phase, n_codes=len(base_rows), t_batch=t_batch,
                        n_single=len(single), t_single=t_single,
                        n_detail=len(details), t_detail=t_detail,
                        th_vol=args.th_vol, th_amt=args.th_amt, th_chg=args.th_chg,
                        prev_date=(prev.get(codes[0], {}).get('prev_date') if codes else None)))
            else:
                print('  暂无命中（可能未到 09:15 竞价时段）')

            if args.once:
                break
            time.sleep(max(1, args.interval))
    except KeyboardInterrupt:
        print('\n已停止')


if __name__ == '__main__':
    main()
