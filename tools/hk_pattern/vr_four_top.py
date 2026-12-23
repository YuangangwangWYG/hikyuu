# -*- coding: utf-8 -*-
"""量能四指标 TOP 榜监控：实时监控 + 竞价结束出清单。

<b>四个指标</b>（全时段同口径，竞价结束与盘中通用）：
  1. <b>放量倍数</b>   当日累计成交额 ÷ 过去 5 日全天均额
  2. <b>量占昨量比</b> 当日累计成交量 ÷ 上一交易日全天成交量
  3. <b>换手率</b>     当日累计成交量 ÷ 流通股本
  4. <b>换手进度</b>   当日换手率 ÷ 过去 5 日平均换手率

<b>选股规则</b>：四个指标各取全市场 TOP N，取「命中 ≥2 个指标」的标的。
  竞价结束（09:25 撮合完成）时当日累计 = 竞价成交额/量，故各指标即竞价口径；
  盘中则是实时累计口径。

<b>口径陷阱</b>
  腾讯的成交量在主板/创业板是「手」、科创板(688) 是「股」，混用会使换手率差 100 倍，
  榜单被科创板垄断，故统一换算为「手」。
  「换手进度」若以<b>昨日</b>换手率为分母，会退化成「量占昨量比」的同义式
  （秩相关 1.000、TOP20 完全重合），故分母取<b>过去 5 日平均换手率</b>。

数据源
  腾讯 qt.gtimg.cn      昨收、流通市值、累计量/额、最高最低、涨跌幅、<b>时间戳</b>
  腾讯分时接口首条 bar  竞价撮合记录（价格/量/额），仅竞价时段使用
  本地 H5 日线          过去 5 日均额/均量、上一交易日成交量

<b>关键</b>：盘前腾讯分时接口返回的仍是<b>上一交易日</b>的 bar，
故必须做「今日新鲜度」校验（bar 数与 date 字段），否则会拿到昨日数据当今日用。

用法：
    # 竞价结束后出清单
    python3 vr_four_top.py --mode auction --top 20 --min-hit 2 \
        --csv /tmp/vr_four.csv --html /tmp/vr_four.html

    # 盘中实时监控（每分钟一轮，命中≥2 指标即通知）
    python3 vr_four_top.py --mode live --interval 60 --top 20 --min-hit 2 --notify
"""
import argparse
import csv
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time as dtime

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import monitor_realtime as mr  # noqa: E402
from alert_store import AlertStore  # noqa: E402
from board_store import BoardStore  # noqa: E402

H_TX = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}
TX_HOSTS = ('ifzq.gtimg.cn', 'proxy.finance.qq.com/ifzqgtimg', 'web.ifzq.gtimg.cn')
MINUTE_URL = 'https://%s/appstock/app/minute/query?code=%s'
QUOTE_URL = 'https://qt.gtimg.cn/q=%s'

FIELDS = ['命中指标数', '代码', '名称', '板块', '放量倍数', '量占昨量比', '换手率%',
          '换手进度%', '现价', '涨跌幅%', '成交额(亿)', '成交量(手)',
          '流通市值(亿)', '命中的指标']

# 指标键 → (展示名, 列头简称)
INDICATORS = [
    ('vr_amt', '放量倍数', '放量'),
    ('vr_vol', '量占昨量比%', '昨量'),
    ('turnover', '换手率%', '换手'),
    ('turn_prog', '换手进度%', '进度'),
]


# ---------------------------------------------------------------- 行情抓取

def to_hands(vol, amount, price):
    """腾讯的成交量在主板/创业板为「手」、科创板(688) 为「股」，统一换算为「手」。

    用「额÷价」反推股数做自洽判定：量/隐含股数 ≈1 → 单位是股；≈0.01 → 单位是手。
    实测 2026-12-10 抽样 67 只（主板 32 / 创业板 14 / 科创板 21），
    无一例与「688=股、其余=手」规则不符。
    """
    if not price or not amount:
        return vol
    implied = amount / price
    return vol / 100.0 if implied and (vol / implied) > 0.5 else vol


def fetch_quote_batch(codes, batch=200, tries=3, today=None):
    """腾讯 qt.gtimg 批量行情。

    关键字段下标：3=现价 4=昨收 5=今开 6=成交量(手) 30=时间戳 32=涨跌%
                 33=最高 34=最低 37=成交额(万) 38=换手% 44=流通市值(亿)

    <b>注意</b>：盘前该接口返回的仍是<b>上一交易日</b>的行情（时间戳为昨日），
    故调用方需按时间戳做「今日新鲜度」判定，不可直接当作今日数据使用。
    """
    out = {}
    for i in range(0, len(codes), batch):
        group = codes[i:i + batch]
        syms = ','.join(('sh' if c.startswith(('60', '68')) else 'sz') + c for c in group)
        for t in range(tries):
            try:
                r = requests.get(QUOTE_URL % syms, headers=H_TX, timeout=20)
                r.encoding = 'gbk'
                got = {}
                for line in r.text.strip().split('\n'):
                    if '"' not in line:
                        continue
                    body = line.split('"')[1]
                    p = body.split('~')
                    if len(p) < 39:
                        continue
                    code = p[2]

                    def num(idx, scale=1.0):
                        try:
                            return float(p[idx]) * scale
                        except (ValueError, IndexError):
                            return None
                    stamp = p[30] if len(p) > 30 else ''
                    price = num(3)
                    amount = num(37, 1e4)
                    got[code] = dict(
                        name=p[1], price=price, prev=num(4), open_p=num(5),
                        vol_hand=to_hands(num(6), amount, price), stamp=stamp,
                        is_today=bool(today) and str(stamp).startswith(today),
                        chg=num(32), high=num(33), low=num(34),
                        amount=amount, turnover=num(38),
                        mcap=num(44))
                if got:
                    out.update(got)
                    break
            except Exception:
                pass
            time.sleep(0.4 * (t + 1))
    return out


def fetch_minute_first(code, tries=3):
    """取腾讯分时接口的首条 bar（竞价撮合记录）。

    返回 dict 或 None。同时返回是否为<b>今日</b>数据：
    盘前该接口返回上一交易日的完整 bar（数百条），今日竞价数据只有 0~2 条，
    故用 bar 数 + date 字段双重判定。
    """
    sym = ('sh' if code.startswith(('60', '68')) else 'sz') + code
    for i in range(tries):
        host = TX_HOSTS[i % len(TX_HOSTS)]
        try:
            r = requests.get(MINUTE_URL % (host, sym), headers=H_TX, timeout=12)
            txt = r.text.strip()
            if not txt.startswith('{'):
                continue
            node = (json.loads(txt).get('data') or {}).get(sym) or {}
            d = ((node.get('data') or {}).get('data')) or []
            # date 在 data 层内（不是顶层），实测格式 "20261209"
            date = (node.get('data') or {}).get('date')
            if not d:
                return None, date
            p = d[0].split()
            if len(p) < 4:
                return None, date
            price = float(p[1])
            amount = float(p[3])
            vol = to_hands(float(p[2]), amount, price)
            return dict(code=code, price=price, vol=vol,
                        amount=amount, bars=len(d), date=date), date
        except Exception:
            pass
        time.sleep(0.4 * (i + 1))
    return None, None


def is_today(date, bars, today):
    """判定分时数据是否为今日。

    盘前：该接口返回上一交易日的完整数据（bar 数 > 50，date 为上一交易日）。
    竞价时段：今日仅 0~2 条 bar，date 为今日。
    """
    if date and str(date) == today:
        return True
    # bar 数很少也可能是今日（尚未产生分时 bar），但要与 date 字段一致
    return bool(bars is not None and bars <= 3 and
                (not date or str(date) == today))


# ---------------------------------------------------------------- 历史基准

def load_h5_baseline(data_dir=mr.DATA, days=5):
    """本地 H5 日线：每只的过去 N 日均额/均量、上一交易日成交量与日期。"""
    import h5py
    out = {}
    for market in ('sz', 'sh'):
        path = '%s/%s_day.h5' % (data_dir, market)
        if not os.path.exists(path):
            continue
        try:
            with h5py.File(path, 'r') as f:
                g = f['data']
                for sym in g.keys():
                    d = g[sym][:]
                    if len(d) < days + 2:
                        continue
                    amt = d['transAmount'].astype(float) * 1e3
                    vol = d['transCount'].astype(float)
                    dt = d['datetime'].astype('int64')
                    out[sym[-6:]] = dict(
                        last_date=str(int(dt[-1]))[:8],
                        avg5_amt=float(amt[-days:].mean()),
                        avg5_vol=float(vol[-days:].mean()),
                        prev_vol=float(vol[-1]),
                        prev_amt=float(amt[-1]))
        except Exception:
            continue
    return out


# ---------------------------------------------------------------- 指标计算

def compute_rows(quotes, base, today, auction=None):
    """组装指标行。

    quotes  腾讯行情
    base    H5 基准
    auction 竞价记录 {code: dict(price, vol, amount)}，None 表示用实时累计
    """
    rows = []
    for code, q in quotes.items():
        b = base.get(code)
        if not b:
            continue
        # 当日累计量/额：竞价时段用撮合记录，否则用实时累计
        if auction is not None:
            a = auction.get(code)
            if not a:
                continue
            cum_vol = a['vol']
            cum_amt = a['amount']
            price = a['price'] or q['price']
        else:
            cum_vol = q['vol_hand'] or 0
            cum_amt = q['amount'] or 0
            price = q['price']
        if cum_vol <= 0 or cum_amt <= 0:
            continue
        # 流通股本（手）：由腾讯流通市值 ÷ 昨收价 反推（两者同为昨收口径）
        mcap = q['mcap']
        prev = q['prev']
        if not mcap or not prev or prev <= 0:
            continue
        free_hand = (mcap * 1e8) / prev / 100.0
        if free_hand <= 0:
            continue
        turn = cum_vol / free_hand * 100.0
        # 换手进度对比「过去 5 日平均换手率」而非「昨日换手率」：
        # 后者 (cum_vol/free)/(prev_vol/free) = cum_vol/prev_vol，与「量占昨量比」
        # 代数同构（实测秩相关 1.000、TOP20 完全重合），是完全冗余的重复指标。
        avg5_turn = b['avg5_vol'] / free_hand * 100.0
        rows.append(dict(
            code=code, name=q['name'], board=mr.board_of(code),
            price=price, chg=q['chg'], high=q['high'], low=q['low'],
            cum_vol=cum_vol, cum_amt=cum_amt, mcap=mcap,
            vr_amt=cum_amt / b['avg5_amt'] if b['avg5_amt'] > 0 else None,
            vr_vol=(cum_vol / b['prev_vol'] * 100.0) if b['prev_vol'] > 0 else None,
            turnover=turn,
            turn_prog=(turn / avg5_turn * 100.0) if avg5_turn > 0 else None,
            prev_vol=b['prev_vol'], prev_date=b['last_date']))
    return rows


def rank_and_intersect(rows, top, min_hit):
    """各指标取 TOP n，取命中 ≥min_hit 个指标的标的。"""
    tops = {}
    for key, label, _ in INDICATORS:
        vals = [r for r in rows if r.get(key) is not None]
        vals.sort(key=lambda r: -r[key])
        tops[key] = {r['code']: i for i, r in enumerate(vals[:top], 1)}
    from collections import Counter
    cnt = Counter()
    for key, _, _ in INDICATORS:
        for c in tops[key]:
            cnt[c] += 1
    hits = [c for c, n in cnt.items() if n >= min_hit]
    hits.sort(key=lambda c: (-cnt[c], tops['vr_amt'].get(c, 999)))
    return tops, cnt, hits


# ---------------------------------------------------------------- 输出

def _cls(v):
    if v is None:
        return ''
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


def write_csv(path, rows, tops, cnt, hits):
    by_code = {r['code']: r for r in rows}
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['命中指标数', '代码', '名称', '板块', '放量倍数', '量占昨量比%',
                    '换手率%', '换手进度%', '现价', '涨跌幅%', '成交额(亿)',
                    '成交量(手)', '流通市值(亿)', '命中的指标'])
        for c in hits:
            r = by_code[c]
            names = [label for key, label, _ in INDICATORS if c in tops[key]]
            w.writerow([cnt[c], c, r['name'], r['board'],
                        round(r['vr_amt'], 2) if r['vr_amt'] else '',
                        round(r['vr_vol'], 2) if r['vr_vol'] else '',
                        round(r['turnover'], 2),
                        round(r['turn_prog'], 1) if r['turn_prog'] else '',
                        round(r['price'], 2) if r['price'] else '',
                        round(r['chg'], 2) if r['chg'] is not None else '',
                        round(r['cum_amt'] / 1e8, 3),
                        round(r['cum_vol'], 0),
                        round(r['mcap'], 1) if r['mcap'] else '',
                        ' + '.join(names)])
    print('CSV 已写入 %s' % path)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>量能四指标命中清单 __DATE__</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:20px;font:13px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 4px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:10px 14px;margin-bottom:12px;font-size:12px}
.meta b{color:#57606a;font-weight:600;margin-right:5px}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-bottom:12px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px}
.kpi div{border-left:3px solid #d0d7de;padding-left:9px}
.kpi .k{font-size:11px;color:#57606a}
.kpi .v{font-size:16px;font-weight:600}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:10px}
h2{font-size:15px;margin:16px 0 8px}
table{border-collapse:collapse;width:100%;min-width:1300px}
th,td{padding:5px 8px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.tag{background:#eef4ff;color:#0969da;font-size:11px;padding:1px 6px;border-radius:9px}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#3d444d;line-height:1.9}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#4a3a00;line-height:1.9}
</style></head><body>
<h1>量能四指标命中清单 __DATE__</h1>
<div class="meta">
<span><b>模式</b>__MODE__</span>
<span><b>数据时点</b>__TIME__</span>
<span><b>状态</b>__STATUS__</span>
<span><b>全样本</b>__NSAMPLE__ 只</span>
<span><b>命中 ≥__MINHIT__ 个指标</b>__NHIT__ 只</span>
<span><b>昨量基准日</b>__PREVDATE__</span>
<span><b>耗时</b>__EL__ 秒</span>
</div>
<div class="kpi">
<div><div class="k">全市场成交额</div><div class="v">__AMT__ 亿</div></div>
<div><div class="k">放量倍数中位</div><div class="v">__MED1__</div></div>
<div><div class="k">量占昨量比中位</div><div class="v">__MED2__%</div></div>
<div><div class="k">换手率中位</div><div class="v">__MED3__%</div></div>
<div><div class="k">换手进度中位</div><div class="v">__MED4__%</div></div>
<div><div class="k">四指标全中</div><div class="v">__N4__ 只</div></div>
</div>
__TABLES__
<div class="note">
<b>四个指标</b><br>
1. <b>放量倍数</b> = 当日累计成交额 ÷ 过去 5 日全天均额；<br>
2. <b>量占昨量比%</b> = 当日累计成交量 ÷ 上一交易日全天成交量；<br>
3. <b>换手率%</b> = 当日累计成交量 ÷ 流通股本（流通市值 ÷ 昨收价反推）；<br>
4. <b>换手进度%</b> = 当日换手率 ÷ 过去 5 日平均换手率。<br>
各指标在全市场取 TOP __TOP__，取<b>命中 ≥__MINHIT__ 个指标</b>的标的。
竞价模式下「当日累计」= 09:25 撮合产生的竞价成交额/量。
</div>
<div class="warn">
<b>解读提醒</b><br>
1. <b>量能指标不预示方向</b>：命中多个指标只说明「量能突出」，涨跌方向需另行判断；<br>
2. 竞价模式下的四个指标衡量的是<b>开盘瞬间</b>的多空博弈，
   开盘后成交量会迅速放大，该快照很快失效；<br>
3. 换手率受流通股本反推精度影响（流通市值 ÷ 昨收价），约有 1% 量级误差；<br>
4. 命中 ≥2 个指标是<b>宽筛</b>，样本较多时需结合涨幅、资金流二次筛选；<br>
5. 腾讯成交量单位在主板/创业板为「手」、科创板为「股」，已统一换算为「手」；<br>
6. 未计交易成本，仅供参考，不构成投资建议。
</div>
</body></html>
"""


def write_html(path, rows, tops, cnt, hits, mode, status, elapsed, base, top=20, min_hit=2):
    by_code = {r['code']: r for r in rows}

    def ranks(c):
        return ''.join('<td class="rank">%s</td>' % (tops[k].get(c, '—') if c in tops[k] else '—')
                       for k, _, _ in INDICATORS)

    body = ''
    for i, c in enumerate(hits, 1):
        r = by_code[c]
        names = [label for k, label, _ in INDICATORS if c in tops[k]]
        body += ('<tr><td class="num">%d</td><td class="num">%d</td>'
                 '<td class="mono">%s</td><td>%s</td><td>%s</td>%s'
                 '<td class="num">%.2f</td><td class="num">%.2f</td>'
                 '<td class="num">%.2f</td><td class="num">%.1f</td>'
                 '<td class="num">%.2f</td><td class="num %s">%+.2f</td>'
                 '<td class="num">%.3f</td><td class="num">%.0f</td>'
                 '<td class="num">%.1f</td><td><span class="tag">%s</span></td></tr>'
                 % (i, cnt[c], c, r['name'], r['board'], ranks(c),
                    r['vr_amt'] or 0, r['vr_vol'] or 0, r['turnover'],
                    r['turn_prog'] or 0, r['price'] or 0, _cls(r['chg']),
                    r['chg'] or 0, r['cum_amt'] / 1e8, r['cum_vol'], r['mcap'] or 0,
                    ' + '.join(names)))

    head = ('<th>#</th><th>命中数</th><th>代码</th><th>名称</th><th>板块</th>'
            + ''.join('<th>%s名次</th>' % short for _, _, short in INDICATORS)
            + '<th>放量倍数</th><th>量占昨量比%</th><th>换手率%</th><th>换手进度%</th>'
              '<th>现价</th><th>涨跌%</th><th>成交额(亿)</th><th>成交量(手)</th>'
              '<th>流通市值(亿)</th><th>命中指标</th>')
    tables = ('<h2>命中 ≥%d 个指标的标的（%d 只）</h2><div class="tbl"><table>'
              '<thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>'
              % (min_hit, len(hits), head,
                 body or '<tr><td colspan="18" class="flat">无</td></tr>'))

    def med(key):
        vals = sorted(r[key] for r in rows if r.get(key) is not None)
        return '%.2f' % vals[len(vals) // 2] if vals else '-'

    h = HTML_TPL
    h = h.replace('__DATE__', datetime.now().strftime('%Y-%m-%d'))
    h = h.replace('__MODE__', mode)
    h = h.replace('__TOP__', str(top))
    h = h.replace('__MINHIT__', str(min_hit))
    h = h.replace('__TIME__', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    h = h.replace('__STATUS__', status)
    h = h.replace('__NSAMPLE__', '{:,}'.format(len(rows)))
    h = h.replace('__NHIT__', str(len(hits)))
    h = h.replace('__PREVDATE__', next((r.get('prev_date') for r in rows), '-') or '-')
    h = h.replace('__EL__', '%.2f' % elapsed)
    h = h.replace('__AMT__', '%.0f' % (sum(r['cum_amt'] for r in rows) / 1e8))
    h = h.replace('__MED1__', med('vr_amt'))
    h = h.replace('__MED2__', med('vr_vol'))
    h = h.replace('__MED3__', med('turnover'))
    h = h.replace('__MED4__', med('turn_prog'))
    h = h.replace('__N4__', str(sum(1 for c in cnt if cnt[c] == len(INDICATORS))))
    h = h.replace('__TABLES__', tables)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(h)
    print('HTML 已写入 %s' % path)


args_min_hit = 2


def notify(title, message):
    """macOS 通知（复用 monitor_realtime 的实现，优先走 hk_notify）。"""
    mr.notify(title, '量能四指标监控', message, group='量能四指标')


def get_auction_records(codes, today, workers=12):
    """抓全市场竞价撮合记录（腾讯分时首条），并校验是今日数据。"""
    out = {}
    stale = [0]
    done = [0]

    def work(c):
        r, date = fetch_minute_first(c)
        done[0] += 1
        if done[0] % 1000 == 0:
            print('  竞价 %d/%d' % (done[0], len(codes)), flush=True)
        if not r:
            return None
        if not is_today(date, r.get('bars'), today):
            stale[0] += 1
            return None
        return r

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for r in ex.map(work, codes):
            if r:
                out[r['code']] = r
    print('  竞价记录 %d 只（判定为非今日而丢弃 %d 只）' % (len(out), stale[0]))
    return out


def auction_ready(now=None):
    """竞价是否已撮合完成（09:25 之后）。

    09:25 前腾讯分时接口只有 1 条量额全 0 的占位 bar，撮合量尚未产生。
    """
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    return now.time() >= dtime(9, 25)


def main():
    global args_min_hit
    ap = argparse.ArgumentParser(description='量能四指标 TOP 榜')
    ap.add_argument('--mode', default='auction', choices=('auction', 'live'),
                    help='auction=竞价口径，live=实时累计口径')
    ap.add_argument('--top', type=int, default=20, help='各指标 TOP N')
    ap.add_argument('--min-hit', type=int, default=2, help='命中指标数下限')
    ap.add_argument('--csv', default='', help='CSV 输出')
    ap.add_argument('--html', default='', help='HTML 输出')
    ap.add_argument('--interval', type=int, default=60, help='live 模式轮询间隔（秒）')
    ap.add_argument('--notify', action='store_true', help='有命中时发通知')
    ap.add_argument('--once', action='store_true', help='只跑一轮')
    ap.add_argument('--workers', type=int, default=12, help='竞价抓取并发数')
    ap.add_argument('--snapshot-dir', default='', help='快照 CSV 目录（按时间戳命名）')
    ap.add_argument('--push-dir', default='', help='推送名单落盘目录（按时间戳命名）')
    ap.add_argument('--alert-db', default='/Users/whyszsy/hikyuu/monitor_snapshots/alerts.db',
                    help='告警落库路径（sqlite）')
    ap.add_argument('--snapshot-interval', type=int, default=300,
                    help='快照落盘间隔（秒），0 表示不落盘')
    ap.add_argument('--always', action='store_true',
                    help='忽略交易时段守卫（调试用）')
    ap.add_argument('--board-db', default='/Users/whyszsy/hikyuu/monitor_snapshots/boards.db',
                    help='榜单时序落库路径（sqlite，每轮留档）')
    args = ap.parse_args()
    args_min_hit = args.min_hit
    last_snap = [0.0]

    meta = mr.load_meta()
    codes = sorted(meta.keys())
    base = load_h5_baseline()
    today = datetime.now().strftime('%Y%m%d')
    print('白名单 %d 只，H5 基准 %d 只，昨量基准日 %s'
          % (len(codes), len(base),
             next(iter(base.values()))['last_date'] if base else '-'))
    store = AlertStore(args.alert_db)
    print('告警落库：%s（%s）' % (args.alert_db, '可用' if store.conn else '不可用'))
    board_store = BoardStore(args.board_db) if args.board_db else None
    if board_store and board_store.conn:
        print('榜单时序落库：%s（可用）' % args.board_db)
    elif args.board_db:
        print('榜单时序落库：%s（不可用）' % args.board_db)

    # 榜单去重：命中名单没变化就不重复推送（实测一天推了 503 次）
    sig_path = os.path.join(args.snapshot_dir, 'vr_four_push_signatures.json')
    pushed_sigs = mr.load_push_signatures(sig_path)
    sig_date = datetime.now().strftime('%Y%m%d')

    while True:
        # 交易时段守卫：竞价模式需等到 09:25 撮合完成；live 模式限盘中
        if not args.always:
            state, wait = mr.session_status()
            ok = state in ('am', 'pm')
            if args.mode == 'auction':
                ok = auction_ready()
                if not ok:
                    state = 'pre-auction'
            if not ok:
                print('%s 非取数时段（%s），等待…' % (
                    datetime.now().strftime('%H:%M:%S'), state))
                if args.once:
                    break
                time.sleep(min(args.interval, max(1.0, wait)) if wait else args.interval)
                continue

        t0 = time.time()
        quotes = fetch_quote_batch(codes, today=today)
        fresh = sum(1 for q in quotes.values() if q.get('is_today'))
        print('腾讯行情 %d 只（时间戳为今日 %d 只）' % (len(quotes), fresh))

        auction = None
        if args.mode == 'auction':
            # 竞价记录必须带今日校验：盘前该接口返回的是上一交易日的完整 bar
            auction = get_auction_records(codes, today, args.workers)
            if not auction:
                print('⚠ 未取到今日竞价数据（尚未撮合或数据源未更新）')
                if args.once:
                    break
                time.sleep(args.interval)
                continue
            # 行情也必须是今日的，否则「昨收」实为前天的收盘价
            quotes = {c: q for c, q in quotes.items() if q.get('is_today')}
            if not quotes:
                print('⚠ 行情时间戳均非今日，等待数据源更新…')
                if args.once:
                    break
                time.sleep(args.interval)
                continue

        rows = compute_rows(quotes, base, today, auction)
        tops, cnt, hits = rank_and_intersect(rows, args.top, args.min_hit)
        el = time.time() - t0
        status = mr.market_state()

        print('\n[%s] %s | 样本 %d 只 | 命中≥%d 个指标 %d 只 | 耗时 %.1f 秒'
              % (datetime.now().strftime('%H:%M:%S'), status, len(rows),
                 args.min_hit, len(hits), el))
        by_code = {r['code']: r for r in rows}
        for i, c in enumerate(hits[:15], 1):
            r = by_code[c]
            print('  %2d %-8s %-10s %-6s 放量%6.2f 量占昨量%7.2f%% 换手%6.2f%% 进度%8.1f%% %+6.2f%%'
                  % (i, c, (r['name'] or '')[:9], r['board'], r['vr_amt'] or 0,
                     r['vr_vol'] or 0, r['turnover'], r['turn_prog'] or 0, r['chg'] or 0))

        if args.csv:
            write_csv(args.csv, rows, tops, cnt, hits)
        if args.html:
            write_html(args.html, rows, tops, cnt, hits, args.mode, status, el, base,
                       args.top, args.min_hit)

        # 时间戳快照目录：每 N 秒落一份 CSV/HTML，与主轮询解耦
        if args.snapshot_interval and args.snapshot_dir:
            if t0 - last_snap[0] >= args.snapshot_interval:
                last_snap[0] = t0
                base_csv = os.path.join(args.snapshot_dir, 'vr_four_top')
                base_html = os.path.join(args.snapshot_dir + '_html', 'vr_four_top')
                write_csv(mr.timestamped_path(base_csv, '.csv'), rows, tops, cnt, hits)
                write_html(mr.timestamped_path(base_html, '.html'), rows, tops, cnt, hits,
                           args.mode, status, el, base, args.top, args.min_hit)

        # 时序落库：每轮都留档，供看板做迭代呈现与历史回看
        if args.board_db and hits:
            bid = board_store.write('vr_four', '量能四指标', [
                {'rank': i, 'code': c, 'name': by_code[c]['name'],
                 'board': by_code[c]['board'], 'price': by_code[c]['price'],
                 'chg': by_code[c]['chg'], 'turnover': by_code[c]['turnover'],
                 'amount': by_code[c]['cum_amt'],
                 'vr_amt': by_code[c]['vr_amt'], 'vr_vol': by_code[c]['vr_vol'],
                 'turn_prog': by_code[c]['turn_prog'],
                 'hit_count': cnt[c],
                 'hit_names': ' + '.join(lab for k, lab, _ in INDICATORS
                                         if c in tops[k])}
                for i, c in enumerate(hits, 1)])
            if bid:
                print('本轮已入库：%s' % bid)

        if args.notify and hits:
            # 榜单去重：命中名单与上一轮完全相同时不再重复推送
            today_str = datetime.now().strftime('%Y%m%d')
            if today_str != sig_date:
                pushed_sigs = set()
                sig_date = today_str
            sig = mr.push_signature(hits)
            if sig in pushed_sigs:
                print('  命中名单与上次相同，跳过推送（%d 只）' % len(hits))
            else:
                pushed_sigs.add(sig)
                mr.save_push_signatures(sig_path, pushed_sigs, today=sig_date)
                lines = ['量能四指标命中≥%d 个（%s）' % (
                    args.min_hit, datetime.now().strftime('%m-%d %H:%M')), '']
                for i, c in enumerate(hits, 1):
                    r = by_code[c]
                    names = [lab for k, lab, _ in INDICATORS if c in tops[k]]
                    lines.append('%2d. %s %s  命中%d  放量%6.2f  量占昨量%8.1f%%  '
                                 '换手%5.2f%%  进度%7.1f%%  %+6.2f%%' % (
                                     i, c, (r['name'] or '')[:8], cnt[c],
                                     r['vr_amt'] or 0, r['vr_vol'] or 0,
                                     r['turnover'], r['turn_prog'] or 0, r['chg'] or 0))
                    lines.append('      %s' % ' + '.join(names))
                # 面板正文给完整名单（摘要只够一行，看不到命中列表）
                notify('量能四指标命中 %d 只' % len(hits), '\n'.join(lines))
                p = mr.write_push_log(args.push_dir, 'vr_four_top_push',
                                      '量能四指标命中 %d 只' % len(hits), lines)
                if p:
                    print('  推送名单已写入 %s' % p)
            store.write('vr_four', '量能四指标',
                        [{'code': c, 'name': by_code[c]['name'],
                          'board': by_code[c]['board'], 'price': by_code[c]['price'],
                          'chg': by_code[c]['chg'], 'turnover': by_code[c]['turnover'],
                          'amount': by_code[c]['cum_amt'], 'net': None,
                          'turn_prog': by_code[c]['turn_prog'],
                          'vr_amt': by_code[c]['vr_amt'], 'vr_vol': by_code[c]['vr_vol'],
                          'hit_count': cnt[c],
                          'hit_names': ' + '.join(lab for k, lab, _ in INDICATORS
                                                  if c in tops[k])}
                         for c in hits],
                        list_type='top', reason='命中≥%d 个指标' % args.min_hit)

        if args.once:
            break
        time.sleep(args.interval)


if __name__ == '__main__':
    main()
