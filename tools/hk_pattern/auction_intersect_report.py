# -*- coding: utf-8 -*-
"""生成集合竞价四口径交集清单（CSV + HTML）。

四口径：竞价涨幅 / 竞价量 / 竞价量占昨量比 / 竞价金额，各取 TOP30。

用法：
    python3 auction_intersect_report.py --rows /tmp/hk_auction_rows.pkl \
            --csv /Users/whyszsy/hikyuu/auction_intersect_20261209.csv \
            --html /Users/whyszsy/hikyuu/auction_intersect_20261209.html
"""
import argparse
import csv
import pickle
from datetime import datetime

FIELDS = ['命中口径数', '代码', '名称', '板块', '竞价价', '昨收', '竞价涨幅%',
          '竞价量(手)', '竞价额(万)', '竞价量占昨量%', '收盘价', '收盘涨幅%', '最高', '最低']

CALIBERS = [
    ('A', '竞价涨幅', lambda r: -r['chg']),
    ('B', '竞价量', lambda r: -r['a_vol']),
    ('C', '竞价量占昨量比', lambda r: -(r['vr_prev'] or 0)),
    ('D', '竞价金额', lambda r: -r['a_amt']),
]


def _cls(v):
    if v is None:
        return ''
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>集合竞价四口径交集清单</title>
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
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#3d444d;line-height:1.9}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#4a3a00;line-height:1.9}
</style></head><body>
<h1>集合竞价四口径交集清单</h1>
<div class="meta">
<span><b>交易日</b>__DATE__</span>
<span><b>数据源</b>腾讯分时首条（竞价撮合 bar）+ 新浪 hq（今开/昨收）</span>
<span><b>全样本</b>__NSAMPLE__ 只</span>
<span><b>生成时间</b>__TIME__</span>
</div>
<div class="kpi">
<div><div class="k">四口径全中</div><div class="v">__N4__ 只</div></div>
<div><div class="k">命中 ≥3 个口径</div><div class="v">__N3__ 只</div></div>
<div><div class="k">命中 ≥2 个口径</div><div class="v">__N2__ 只</div></div>
<div><div class="k">四口径并集</div><div class="v">__NUNION__ 只</div></div>
<div><div class="k">两两最大交集</div><div class="v">B∩D = __NBD__ 只</div></div>
</div>
<h2>四口径全部命中（交集）</h2>
<div class="tbl"><table>
<thead><tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>竞价价</th><th>昨收</th>
<th>竞价涨幅%</th><th>竞价量(手)</th><th>竞价额(万)</th><th>量占昨量%</th>
<th>收盘价</th><th>收盘涨幅%</th><th>最高</th><th>最低</th></tr></thead>
<tbody>__INTER__</tbody></table></div>
<h2>命中 ≥2 个口径（共 __NMULTI__ 只）</h2>
<div class="tbl"><table>
<thead><tr><th>#</th><th>命中数</th><th>代码</th><th>名称</th><th>板块</th>
<th>涨幅名次</th><th>量名次</th><th>占昨量名次</th><th>额名次</th>
<th>竞价涨幅%</th><th>竞价量(手)</th><th>竞价额(万)</th><th>量占昨量%</th>
<th>收盘涨幅%</th></tr></thead>
<tbody>__MULTI__</tbody></table></div>
<div class="note">
<b>口径说明</b><br>
1. 四个口径各取全市场 TOP30：<b>A 竞价涨幅</b>、<b>B 竞价量</b>、
<b>C 竞价量占昨日成交量比</b>、<b>D 竞价金额</b>；<br>
2. <b>交集</b> = 同时进入四个 TOP30 的标的 —— 竞价「涨幅、量能、相对放量、金额」
四个维度都得到资金认可；<br>
3. 竞价价 = 集合竞价撮合价（等于当日开盘价）；竞价量/额为 09:25 撮合产生；<br>
4. 量占昨量% = 竞价量 ÷ 上一交易日全天成交量 × 100%。
</div>
<div class="warn">
<b>解读提醒</b><br>
1. <b>交集是「严格筛选」而非「胜率保证」</b>：今日交集 3 只中，
   1 只封板、1 只冲高回落，说明交集仍需结合开盘后的承接确认。<br>
2. <b>竞价四维度齐备仍可能失败</b>：高开幅度过大（接近涨停）时，
   后续买盘反而不足（今日 002843 即为此例）。<br>
3. 量占昨量% 高但低开者属<b>抛压释放</b>，不是买入信号。<br>
4. 收盘涨幅仅作事后对照，不构成投资建议。
</div>
</body></html>
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--rows', default='/tmp/hk_auction_rows.pkl')
    ap.add_argument('--csv', default='')
    ap.add_argument('--html', default='')
    ap.add_argument('--top', type=int, default=30)
    args = ap.parse_args()

    rows = pickle.load(open(args.rows, 'rb'))
    by_code = {r['code']: r for r in rows}

    # 各口径 TOP30 及其名次
    tops = {}
    for tag, label, keyfn in CALIBERS:
        ordered = sorted(rows, key=keyfn)[:args.top]
        tops[tag] = {r['code']: i for i, r in enumerate(ordered, 1)}

    inter = set(tops['A'])
    for tag in ('B', 'C', 'D'):
        inter &= set(tops[tag])

    from collections import Counter
    cnt = Counter()
    for tag in ('A', 'B', 'C', 'D'):
        for c in tops[tag]:
            cnt[c] += 1
    multi = sorted([c for c, n in cnt.items() if n >= 2],
                   key=lambda c: (-cnt[c], tops['A'].get(c, 999)))
    n3 = sum(1 for c in cnt if cnt[c] >= 3)
    union = len(cnt)
    nbd = len(set(tops['B']) & set(tops['D']))

    def close_chg(r):
        return (r['close'] / r['prev'] - 1) * 100

    if args.csv:
        with open(args.csv, 'w', newline='', encoding='utf-8-sig') as f:
            w = csv.writer(f)
            w.writerow(['分组'] + FIELDS)
            for c in sorted(inter, key=lambda c: tops['A'][c]):
                r = by_code[c]
                w.writerow(['四口径全中', 4, c, r['name'], r['board'],
                            round(r['auction_price'], 3), round(r['prev'], 3),
                            round(r['chg'], 2), round(r['a_vol'], 0),
                            round(r['a_amt'] / 1e4, 1),
                            round(r['vr_prev'], 2) if r['vr_prev'] else '',
                            round(r['close'], 3), round(close_chg(r), 2),
                            round(r['high'], 3), round(r['low'], 3)])
            for c in multi:
                if c in inter:
                    continue
                r = by_code[c]
                w.writerow(['命中%d个口径' % cnt[c], cnt[c], c, r['name'], r['board'],
                            round(r['auction_price'], 3), round(r['prev'], 3),
                            round(r['chg'], 2), round(r['a_vol'], 0),
                            round(r['a_amt'] / 1e4, 1),
                            round(r['vr_prev'], 2) if r['vr_prev'] else '',
                            round(r['close'], 3), round(close_chg(r), 2),
                            round(r['high'], 3), round(r['low'], 3)])
        print('CSV 已写入 %s' % args.csv)

    if args.html:
        inter_html = ''
        for i, c in enumerate(sorted(inter, key=lambda c: tops['A'][c]), 1):
            r = by_code[c]
            inter_html += ('<tr><td class="num">%d</td><td class="mono">%s</td><td>%s</td>'
                           '<td>%s</td><td class="num">%.3f</td><td class="num">%.3f</td>'
                           '<td class="num %s">%+.2f</td><td class="num">%.0f</td>'
                           '<td class="num">%.0f</td><td class="num">%.2f</td>'
                           '<td class="num">%.3f</td><td class="num %s">%+.2f</td>'
                           '<td class="num">%.3f</td><td class="num">%.3f</td></tr>'
                           % (i, c, r['name'], r['board'], r['auction_price'], r['prev'],
                              _cls(r['chg']), r['chg'], r['a_vol'], r['a_amt'] / 1e4,
                              r['vr_prev'] or 0, r['close'], _cls(close_chg(r)),
                              close_chg(r), r['high'], r['low']))

        multi_html = ''
        for i, c in enumerate(multi, 1):
            r = by_code[c]
            cells = ''
            for tag in ('A', 'B', 'C', 'D'):
                rk = tops[tag].get(c)
                cells += '<td class="rank">%s</td>' % (rk if rk else '—')
            multi_html += ('<tr><td class="num">%d</td><td class="num">%d</td>'
                           '<td class="mono">%s</td><td>%s</td><td>%s</td>%s'
                           '<td class="num %s">%+.2f</td><td class="num">%.0f</td>'
                           '<td class="num">%.0f</td><td class="num">%.2f</td>'
                           '<td class="num %s">%+.2f</td></tr>'
                           % (i, cnt[c], c, r['name'], r['board'], cells,
                              _cls(r['chg']), r['chg'], r['a_vol'], r['a_amt'] / 1e4,
                              r['vr_prev'] or 0, _cls(close_chg(r)), close_chg(r)))

        h = HTML_TPL
        h = h.replace('__INTER__', inter_html or
                      '<tr><td colspan="14" class="flat">无</td></tr>')
        h = h.replace('__MULTI__', multi_html)
        h = h.replace('__DATE__', datetime.now().strftime('%Y-%m-%d'))
        h = h.replace('__TIME__', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
        h = h.replace('__NSAMPLE__', '{:,}'.format(len(rows)))
        h = h.replace('__N4__', str(len(inter)))
        h = h.replace('__N3__', str(n3))
        h = h.replace('__N2__', str(len(multi)))
        h = h.replace('__NUNION__', str(union))
        h = h.replace('__NBD__', str(nbd))
        h = h.replace('__NMULTI__', str(len(multi)))
        with open(args.html, 'w', encoding='utf-8') as f:
            f.write(h)
        print('HTML 已写入 %s' % args.html)

    print('四口径交集 %d 只；命中≥2 个 %d 只；命中≥3 个 %d 只；并集 %d 只'
          % (len(inter), len(multi), n3, union))


if __name__ == '__main__':
    main()
