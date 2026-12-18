# -*- coding: utf-8 -*-
"""集合竞价日报：抓全市场竞价数据 → 出四口径 TOP30 与交集清单。

一条命令跑完（定时任务用）：

    python3 auction_daily_report.py --date 20261210 \
        --csv-dir /Users/whyszsy/hikyuu/auction_reports \
        --html-dir /Users/whyszsy/hikyuu/auction_reports

数据源
  竞价价/量/额  腾讯分时接口的<b>首条 bar</b>（即 09:25 集合竞价撮合记录）
  昨收/今开/昨量  新浪 hq（p1=今开=竞价价, p2=昨收, p8=当日累计量）
                昨量基准取<b>本地 H5 日线</b> transCount[-1]（末日=上一交易日）

<b>关键口径</b>：竞价时段的「量占昨量%」必须用 H5 的昨量作分母。
若误用新浪 hq 的 p8（竞价时段该值=竞价量本身），结果会系统性偏低
（实测 600255 鑫科材料 11.19% → 实际 80.26%）。
"""
import argparse
import csv
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import monitor_realtime as mr  # noqa: E402

H_TX = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}
H_SINA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'}
MINUTE_URL = 'https://%s/appstock/app/minute/query?code=%s'
# 腾讯分时的多个域名：实测 web.ifzq 会被限流（返回跳转 HTML），
# ifzq / proxy.finance.qq.com 可用，故轮转使用。
MINUTE_HOSTS = ('ifzq.gtimg.cn', 'proxy.finance.qq.com/ifzqgtimg',
                'web.ifzq.gtimg.cn')
HQ_URL = 'https://hq.sinajs.cn/list=%s'

CALIBERS = [
    ('A', '竞价涨幅', lambda r: -r['chg']),
    ('B', '竞价量', lambda r: -r['a_vol']),
    ('C', '竞价量占昨量比', lambda r: -(r['vr_prev'] or 0)),
    ('D', '竞价金额', lambda r: -r['a_amt']),
]

FIELDS = ['代码', '名称', '板块', '竞价价', '昨收', '竞价涨幅%', '竞价量(手)',
          '竞价额(万)', '竞价量占昨量%', '现价(快照)', '现价涨幅%', '最高', '最低']
RANK_FIELDS = ['A涨幅名次', 'B量名次', 'C占昨量名次', 'D额名次']


def reverse_signal(r):
    """竞价方向与收盘方向相反 → 反向信号。

    高开翻绿：竞价涨幅 > 0 而收盘涨幅 < 0；低开大涨：竞价涨幅 < 0 而收盘涨幅 > 0。
    """
    a = r['chg']
    c = (r['close'] / r['prev'] - 1) * 100
    if a > 0 and c < 0:
        return '高开翻绿'
    if a < 0 and c > 0:
        return '低开大涨'
    return ''


def _cls(v):
    if v is None:
        return ''
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


# ---------------------------------------------------------------- 数据抓取

def fetch_auction(code, tries=3):
    """取单只的竞价撮合 bar（腾讯分时首条）。

    同时返回该 bar 所属的交易日（分时接口的 data.date）。
    <b>盘前该接口返回的是上一交易日的完整 bar</b>，故调用方须按日期校验，
    否则会把昨日数据当成今日竞价。
    """
    sym = ('sh' if code.startswith(('60', '68')) else 'sz') + code
    for i in range(tries):
        host = MINUTE_HOSTS[i % len(MINUTE_HOSTS)]
        try:
            r = requests.get(MINUTE_URL % (host, sym), headers=H_TX, timeout=12)
            txt = r.text.strip()
            if not txt.startswith('{'):
                raise ValueError('非 JSON 响应（域名被限流）')
            node = (json.loads(txt).get('data') or {}).get(sym) or {}
            dd = node.get('data') or {}
            d = dd.get('data') or []
            date = dd.get('date')
            if not d:
                return None, date
            p = d[0].split()          # "0930 价格 量 额"
            if len(p) < 4:
                return None, date
            return dict(code=code, price=float(p[1]),
                        vol=float(p[2]), amount=float(p[3])), date
        except Exception:
            pass
        time.sleep(0.4 * (i + 1))
    return None, None


def fetch_hq_batch(codes, batch=200, tries=3):
    """新浪 hq 批量：取昨收(p2)、今开(p1)、当前价(p3)、最高(p4)、最低(p5)、累计量(p8)、额(p9)。"""
    out = {}
    for i in range(0, len(codes), batch):
        group = codes[i:i + batch]
        syms = ','.join(('sh' if c.startswith(('60', '68')) else 'sz') + c for c in group)
        for t in range(tries):
            try:
                r = requests.get(HQ_URL % syms, headers=H_SINA, timeout=20)
                r.encoding = 'gbk'
                got = {}
                for line in r.text.strip().split('\n'):
                    if '=' not in line:
                        continue
                    body = line.split('=', 1)[1].strip().strip('";')
                    p = body.split(',')
                    if len(p) < 10:
                        continue
                    code = line.split('=')[0].split('_')[-1][-6:]
                    try:
                        got[code] = dict(
                            name=p[0], open_p=float(p[1]), prev=float(p[2]),
                            price=float(p[3]), high=float(p[4]), low=float(p[5]),
                            day_vol=float(p[8]), day_amt=float(p[9]))
                    except ValueError:
                        continue
                if got:
                    out.update(got)
                    break
            except Exception:
                pass
            time.sleep(0.5 * (t + 1))
    return out


def load_h5_prev(data_dir=mr.DATA):
    """本地 H5 日线：{code: (昨量(手), 末日日期)}。

    竞价时段新浪 hq 的 p8 就是竞价量本身，不能当昨量用，
    故昨量一律取 H5 日线末日（=上一交易日）。
    """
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
                    d = g[sym][-1:]
                    if len(d) != 1:
                        continue
                    code = sym[-6:]
                    out[code] = (float(d['transCount'][0]),
                                 str(int(d['datetime'][0]))[:8])
        except Exception:
            continue
    return out


def to_hands(vol, amount, price):
    """腾讯分时的量在主板/创业板为「手」、科创板为「股」，统一换算为「手」。

    用「额÷价」反推股数做自洽判定：量/隐含股数 ≈1 → 单位是股；≈0.01 → 单位是手。
    """
    if not price or not amount:
        return vol
    implied = amount / price
    return vol / 100.0 if implied and (vol / implied) > 0.5 else vol


# ---------------------------------------------------------------- 组装

def build_rows(meta, workers=16, today=None):
    """抓取并组装全市场竞价行。

    today 为交易日（YYYYMMDD）；非该日期的 bar 一律丢弃
    （盘前接口返回的是上一交易日的数据）。
    """
    codes = sorted(meta.keys())
    print('待抓取 %d 只（并发 %d）' % (len(codes), workers))
    t0 = time.time()

    auction = {}
    stale = [0]
    done = [0]

    def work(c):
        r, date = fetch_auction(c)
        done[0] += 1
        if done[0] % 1000 == 0:
            print('  竞价 %d/%d  耗时 %.0f 秒' % (done[0], len(codes), time.time() - t0))
        if not r:
            return None
        if today and date and str(date) != today:
            stale[0] += 1
            return None
        return r

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for r in ex.map(work, codes):
            if r:
                auction[r['code']] = r

    # 补偿轮：高并发下偶发的限流/超时失败的代码，用较低并发重试一次。
    # 实测并发 64 的失败数与并发 16 相同（均为无数据的次新股等），
    # 但重试一轮可兜住真正的网络抖动，避免漏掉个股。
    failed = [c for c in codes if c not in auction]
    if failed:
        print('  补偿重试 %d 只…' % len(failed))

        def retry(c):
            r, date = fetch_auction(c, tries=3)
            if not r:
                return None
            if today and date and str(date) != today:
                return None
            return r

        with ThreadPoolExecutor(max_workers=8) as ex:
            for r in ex.map(retry, failed):
                if r:
                    auction[r['code']] = r
    print('竞价数据 %d 只（判定为非 %s 而丢弃 %d 只），耗时 %.0f 秒'
          % (len(auction), today or '当日', stale[0], time.time() - t0))

    print('拉取新浪 hq（昨收/昨量候选）…')
    hq = fetch_hq_batch(codes)
    print('  hq %d 只' % len(hq))

    print('读取本地 H5 昨量基准…')
    h5 = load_h5_prev()
    print('  H5 %d 只' % len(h5))

    rows = []
    for code, a in auction.items():
        q = hq.get(code)
        if not q or not q['prev']:
            continue
        pv = h5.get(code)
        if not pv or not pv[0]:
            continue
        vol_hand = to_hands(a['vol'], a['amount'], a['price'])
        rows.append(dict(
            code=code, name=meta.get(code) or q['name'], board=mr.board_of(code),
            auction_price=a['price'], prev=q['prev'],
            chg=(a['price'] / q['prev'] - 1) * 100,
            a_vol=vol_hand, a_amt=a['amount'],
            close=q['price'], high=q['high'], low=q['low'],
            day_vol=q['day_vol'], day_amt=q['day_amt'],
            vr_prev=vol_hand / pv[0] * 100,
            prev_vol=pv[0], h5_date=pv[1]))
    print('组装完成 %d 只' % len(rows))
    return rows


# ---------------------------------------------------------------- 输出

def refresh_quotes(rows):
    """就地刷新 rows 的行情快照（现价/最高/最低），用于收盘后复核反向信号。"""
    codes = [r['code'] for r in rows]
    hq = fetch_hq_batch(codes)
    n = 0
    for r in rows:
        q = hq.get(r['code'])
        if not q or not q['price']:
            continue
        r['close'] = q['price']
        r['high'] = q['high']
        r['low'] = q['low']
        r['day_vol'] = q['day_vol']
        r['day_amt'] = q['day_amt']
        n += 1
    print('行情快照刷新 %d 只' % n)
    return rows


def write_csv(path, rows, tops):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['分组', '命中口径数'] + FIELDS + RANK_FIELDS + ['反向信号'])
        order = []
        inter = set(tops['A']) & set(tops['B']) & set(tops['C']) & set(tops['D'])
        for c in sorted(inter, key=lambda c: tops['A'][c]):
            order.append(('四口径全中', 4, c))
        for c in sorted(tops['multi'], key=lambda c: (-tops['cnt'][c], tops['A'].get(c, 999))):
            if c in inter:
                continue
            order.append(('命中%d个口径' % tops['cnt'][c], tops['cnt'][c], c))
        by_code = {r['code']: r for r in rows}
        for group, n, c in order:
            r = by_code[c]
            w.writerow([group, n, c, r['name'], r['board'],
                        round(r['auction_price'], 3), round(r['prev'], 3),
                        round(r['chg'], 2), round(r['a_vol'], 0),
                        round(r['a_amt'] / 1e4, 1), round(r['vr_prev'], 2),
                        round(r['close'], 3),
                        round((r['close'] / r['prev'] - 1) * 100, 2),
                        round(r['high'], 3), round(r['low'], 3)]
                       + [tops[tag].get(c, '') for tag in ('A', 'B', 'C', 'D')]
                       + [reverse_signal(r)])
    print('CSV 已写入 %s' % path)


HTML_HEAD = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>集合竞价日报 __DATE__</title>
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
table{border-collapse:collapse;width:100%;min-width:1240px}
th,td{padding:5px 8px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.rank{background:#eef4ff;color:#0969da;font-weight:600;text-align:center}
.rev{background:#fff1f0;color:#cf222e;font-weight:600;text-align:center}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#3d444d;line-height:1.9}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#4a3a00;line-height:1.9}
</style></head><body>
<h1>集合竞价日报 __DATE__</h1>
<div class="meta">
<span><b>交易日</b>__DATE__</span>
<span><b>数据源</b>腾讯分时首条（竞价撮合 bar）+ 新浪 hq + 本地 H5 昨量</span>
<span><b>全样本</b>__NSAMPLE__ 只</span>
<span><b>生成时间</b>__TIME__</span>
<span><b>昨量基准日</b>__H5DATE__</span>
</div>
<div class="kpi">
<div><div class="k">四口径全中</div><div class="v">__N4__ 只</div></div>
<div><div class="k">命中 ≥3 个口径</div><div class="v">__N3__ 只</div></div>
<div><div class="k">命中 ≥2 个口径</div><div class="v">__N2__ 只</div></div>
<div><div class="k">四口径并集</div><div class="v">__NUNION__ 只</div></div>
<div><div class="k">两两最大交集</div><div class="v">B∩D = __NBD__ 只</div></div>
</div>
"""

HTML_TAIL = """<div class="note">
<b>口径说明</b><br>
1. 四个口径各取全市场 TOP30：<b>A 竞价涨幅</b>、<b>B 竞价量</b>、
<b>C 竞价量占昨日成交量比</b>、<b>D 竞价金额</b>；<br>
2. <b>竞价价</b> = 集合竞价撮合价（等于当日开盘价），竞价涨幅 = 竞价价 ÷ 昨收 − 1；<br>
3. <b>竞价量/额</b> = 09:25 撮合产生（腾讯分时接口首条 bar）；<br>
4. <b>量占昨量%</b> = 竞价量 ÷ <b>上一交易日全天成交量</b>（取自本地 H5 日线）× 100%；
竞价时段的实时累计量就是竞价量本身，不能用作分母；<br>
5. 腾讯分时的量在主板/创业板为「手」、科创板为「股」，已统一换算为「手」。<br>
6. <b>现价(快照)</b> = 报告生成时刻的新浪 hq 报价（竞价后盘中快照，<b>非当日收盘价</b>）；
「现价涨幅%」与「反向信号」按该快照计算，需以收盘数据复核。
</div>
<div class="warn">
<b>解读提醒</b><br>
1. <b>交集是「严格筛选」而非「胜率保证」</b>，仍需结合开盘后的承接确认。<br>
2. <b>竞价高开 ≠ 一定上涨</b>：竞价量小的高开多为无量虚高，开盘后常回落。<br>
3. <b>量占昨量高但低开</b>者属抛压释放，不是买入信号。<br>
4. 现价涨幅仅作事后对照，不构成投资建议。
</div>
</body></html>
"""


def write_html(path, rows, tops, date_str, h5_date):
    by_code = {r['code']: r for r in rows}
    inter = set(tops['A']) & set(tops['B']) & set(tops['C']) & set(tops['D'])

    def close_chg(r):
        return (r['close'] / r['prev'] - 1) * 100

    def row_html(c, with_rank=False):
        r = by_code[c]
        cells = ''
        if with_rank:
            for tag in ('A', 'B', 'C', 'D'):
                rk = tops[tag].get(c)
                cells += '<td class="rank">%s</td>' % (rk if rk else '—')
        rev = reverse_signal(r)
        rev_cell = ('<td class="rev">%s</td>' % rev) if rev else '<td class="flat">—</td>'
        return ('<tr><td class="mono">%s</td><td>%s</td><td>%s</td>'
                '<td class="num">%.3f</td><td class="num">%.3f</td>'
                '<td class="num %s">%+.2f</td><td class="num">%.0f</td>'
                '<td class="num">%.0f</td><td class="num">%.2f</td>'
                '<td class="num">%.3f</td><td class="num %s">%+.2f</td>'
                '<td class="num">%.3f</td><td class="num">%.3f</td>%s%s</tr>'
                % (c, r['name'], r['board'], r['auction_price'], r['prev'],
                   _cls(r['chg']), r['chg'], r['a_vol'], r['a_amt'] / 1e4,
                   r['vr_prev'] or 0, r['close'], _cls(close_chg(r)), close_chg(r),
                   r['high'], r['low'], cells, rev_cell))

    head = ('<th>代码</th><th>名称</th><th>板块</th><th>竞价价</th><th>昨收</th>'
            '<th>竞价涨幅%</th><th>竞价量(手)</th><th>竞价额(万)</th>'
            '<th>量占昨量%</th><th>现价(快照)</th><th>现价涨幅%</th><th>最高</th><th>最低</th>')
    inter_html = ''.join(row_html(c) for c in sorted(inter, key=lambda c: tops['A'][c]))
    multi_html = ''
    for c in sorted(tops['multi'], key=lambda c: (-tops['cnt'][c], tops['A'].get(c, 999))):
        multi_html += row_html(c, with_rank=True)

    h = HTML_HEAD
    h += ('<h2>四口径全部命中（交集 __N4__ 只）</h2><div class="tbl"><table><thead><tr>%s'
          '</tr></thead><tbody>%s</tbody></table></div>'
          % (head, inter_html or '<tr><td colspan="13" class="flat">无</td></tr>'))
    h += ('<h2>命中 ≥2 个口径（共 __N2__ 只）</h2><div class="tbl"><table><thead><tr>'
          '<th>代码</th><th>名称</th><th>板块</th><th>竞价价</th><th>昨收</th>'
          '<th>竞价涨幅%%</th><th>竞价量(手)</th><th>竞价额(万)</th><th>量占昨量%%</th>'
          '<th>现价(快照)</th><th>现价涨幅%%</th><th>最高</th><th>最低</th>'
          '<th>涨幅名次</th><th>量名次</th><th>占昨量名次</th><th>额名次</th>'
          '<th>反向信号</th>'
          '</tr></thead><tbody>%s</tbody></table></div>' % multi_html)
    h += HTML_TAIL

    # 占位符统一在此替换（表格标题在 HTML_HEAD 之后才拼接）
    h = h.replace('__DATE__', date_str)
    h = h.replace('__TIME__', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    h = h.replace('__NSAMPLE__', '{:,}'.format(len(rows)))
    h = h.replace('__H5DATE__', h5_date or '-')
    h = h.replace('__N4__', str(len(inter)))
    h = h.replace('__N3__', str(sum(1 for c in tops['cnt'] if tops['cnt'][c] >= 3)))
    h = h.replace('__N2__', str(len(tops['multi'])))
    h = h.replace('__NUNION__', str(len(tops['cnt'])))
    h = h.replace('__NBD__', str(len(set(tops['B']) & set(tops['D']))))

    with open(path, 'w', encoding='utf-8') as f:
        f.write(h)
    print('HTML 已写入 %s' % path)


def main():
    ap = argparse.ArgumentParser(description='集合竞价日报')
    ap.add_argument('--date', default='', help='交易日（YYYYMMDD），默认取今日')
    ap.add_argument('--csv-dir', default='', help='CSV 输出目录')
    ap.add_argument('--html-dir', default='', help='HTML 输出目录')
    ap.add_argument('--top', type=int, default=30, help='各口径 TOP N')
    ap.add_argument('--workers', type=int, default=64, help='并发数（实测 64 约 25 秒，16 约 92 秒）')
    ap.add_argument('--min-hit', type=int, default=2, help='输出命中数 ≥N 的清单')
    ap.add_argument('--rows-out', default='', help='把 rows 存成 pickle（供其他脚本复用）')
    ap.add_argument('--from-rows', default='', help='复用已有的 rows pickle（不重新抓竞价）')
    ap.add_argument('--refresh-quote', action='store_true',
                    help='刷新行情快照（收盘后复核反向信号用）')
    ap.add_argument('--capture-only', action='store_true',
                    help='只抓竞价数据并保存到 --rows-out，不出报告'
                         '（用于 09:25 撮合后预抓，09:28 再出报告）')
    args = ap.parse_args()

    date_str = args.date or datetime.now().strftime('%Y%m%d')
    meta = mr.load_meta()
    if not meta:
        print('白名单为空，无法继续')
        return

    if args.from_rows:
        import pickle
        with open(args.from_rows, 'rb') as f:
            rows = pickle.load(f)
        print('复用 rows %d 只（不重新抓竞价，行情快照来自 %s）' % (len(rows), args.from_rows))
    else:
        rows = build_rows(meta, args.workers, date_str)
    if args.refresh_quote:
        refresh_quotes(rows)
    if not rows:
        print('无有效样本（竞价尚未撮合完成，或数据源未更新）')
        return

    # 各口径 TOP N 与命中计数
    tops = {}
    for tag, label, keyfn in CALIBERS:
        ordered = sorted(rows, key=keyfn)[:args.top]
        tops[tag] = {r['code']: i for i, r in enumerate(ordered, 1)}
    from collections import Counter
    cnt = Counter()
    for tag in ('A', 'B', 'C', 'D'):
        for c in tops[tag]:
            cnt[c] += 1
    tops['cnt'] = cnt
    tops['multi'] = [c for c, n in cnt.items() if n >= args.min_hit]

    inter = set(tops['A']) & set(tops['B']) & set(tops['C']) & set(tops['D'])
    print('四口径交集 %d 只；命中≥%d 个 %d 只' % (len(inter), args.min_hit, len(tops['multi'])))

    if args.rows_out:
        import pickle
        d = os.path.dirname(args.rows_out)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(args.rows_out, 'wb') as f:
            pickle.dump(rows, f)
        print('rows 已保存 %s' % args.rows_out)

    if args.capture_only:
        print('仅抓取模式完成（未出报告）')
        return

    if args.csv_dir:
        os.makedirs(args.csv_dir, exist_ok=True)
        write_csv(os.path.join(args.csv_dir, 'auction_report_%s.csv' % date_str), rows, tops)
    if args.html_dir:
        os.makedirs(args.html_dir, exist_ok=True)
        write_html(os.path.join(args.html_dir, 'auction_report_%s.html' % date_str),
                   rows, tops, date_str,
                   next((r['h5_date'] for r in rows), ''))


if __name__ == '__main__':
    main()
