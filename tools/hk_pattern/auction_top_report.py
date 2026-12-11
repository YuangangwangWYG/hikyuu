# -*- coding: utf-8 -*-
"""生成集合竞价 TOP30 清单（CSV + HTML）。

用法：
    python3 auction_top_report.py --rows /tmp/hk_auction_rows.pkl \
            --csv /Users/whyszsy/hikyuu/auction_top30_20261209.csv \
            --html /Users/whyszsy/hikyuu/auction_top30_20261209.html
"""
import argparse
import csv
import pickle
from datetime import datetime

FIELDS = ['代码', '名称', '板块', '竞价价', '昨收', '竞价涨幅%', '竞价量(手)',
          '竞价额(万)', '竞价量占昨量%', '收盘价', '收盘涨幅%', '最高', '最低']

CALIBERS = [
    ('A', '竞价涨幅 TOP30', lambda r: -r['chg']),
    ('B', '竞价量 TOP30', lambda r: -r['a_vol']),
    ('C', '竞价量占昨日成交量比 TOP30', lambda r: -(r['vr_prev'] or 0)),
    ('D', '竞价金额 TOP30', lambda r: -r['a_amt']),
]


def _cls(v):
    if v is None:
        return ''
    return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>集合竞价 TOP30 清单</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:20px;font:13px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 4px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:10px 14px;margin-bottom:12px;font-size:12px}
.meta b{color:#57606a;font-weight:600;margin-right:5px}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:10px}
h2{font-size:15px;margin:16px 0 8px}
table{border-collapse:collapse;width:100%;min-width:1200px}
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
<h1>集合竞价 TOP30 清单</h1>
<div class="meta">
<span><b>交易日</b>__DATE__</span>
<span><b>数据源</b>腾讯分时首条（竞价撮合 bar）+ 新浪 hq（今开/昨收）</span>
<span><b>样本</b>__NSAMPLE__ 只</span>
<span><b>生成时间</b>__TIME__</span>
</div>
__TABLES__
<div class="note">
<b>口径说明</b><br>
1. <b>竞价价</b> = 集合竞价撮合价（等于当日开盘价），竞价涨幅 = 竞价价 ÷ 昨收 − 1；<br>
2. <b>竞价量/额</b> = 09:25 撮合产生的成交量与成交额（腾讯分时接口首条 bar）；<br>
3. <b>竞价量占昨量%</b> = 竞价量 ÷ 上一交易日全天成交量 × 100%（衡量竞价的相对放量程度）；<br>
4. 腾讯分时的量字段在主板/创业板为「手」、科创板为「股」，已统一换算为「手」
（用「额÷价」反推股数自洽判定）；<br>
5. 收盘价/涨跌幅为当日收盘结果，仅作事后对照。
</div>
<div class="warn">
<b>解读提醒</b><br>
1. <b>竞价高开 ≠ 一定上涨</b>：竞价量小的高开多为<b>无量虚高</b>，开盘后常回落；
   需结合「竞价量占昨量%」判断承接力度。<br>
2. <b>竞价量占昨量高但低开</b>（如 *ST开元、华映科技）：属<b>抛压释放</b>信号，不是买入信号。<br>
3. <b>竞价量能反映的只是开盘瞬间的多空博弈</b>，不能单独作为买卖依据。<br>
4. 科创板无涨跌幅限制，波动幅度天然更大，需结合流动性判断。<br>
5. 未计交易成本，仅供参考，不构成投资建议。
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
    print('样本 %d 只' % len(rows))

    if args.csv:
        with open(args.csv, 'w', newline='', encoding='utf-8-sig') as f:
            w = csv.writer(f)
            w.writerow(['口径', '排名'] + FIELDS)
            for tag, label, keyfn in CALIBERS:
                top = sorted(rows, key=keyfn)[:args.top]
                for i, r in enumerate(top, 1):
                    w.writerow([label, i, r['code'], r['name'], r['board'],
                                round(r['auction_price'], 3), round(r['prev'], 3),
                                round(r['chg'], 2), round(r['a_vol'], 0),
                                round(r['a_amt'] / 1e4, 1),
                                round(r['vr_prev'], 2) if r['vr_prev'] else '',
                                round(r['close'], 3),
                                round((r['close'] / r['prev'] - 1) * 100, 2),
                                round(r['high'], 3), round(r['low'], 3)])
        print('CSV 已写入 %s' % args.csv)

    if args.html:
        parts = []
        for tag, label, keyfn in CALIBERS:
            top = sorted(rows, key=keyfn)[:args.top]
            body = ''
            for i, r in enumerate(top, 1):
                body += ('<tr><td class="num">%d</td><td class="mono">%s</td><td>%s</td>'
                         '<td>%s</td><td class="num">%.3f</td><td class="num">%.3f</td>'
                         '<td class="num %s">%+.2f</td><td class="num">%.0f</td>'
                         '<td class="num">%.0f</td><td class="num">%.2f</td>'
                         '<td class="num">%.3f</td><td class="num %s">%+.2f</td>'
                         '<td class="num">%.3f</td><td class="num">%.3f</td></tr>'
                         % (i, r['code'], r['name'], r['board'],
                            r['auction_price'], r['prev'], _cls(r['chg']), r['chg'],
                            r['a_vol'], r['a_amt'] / 1e4, r['vr_prev'] or 0,
                            r['close'], _cls((r['close'] / r['prev'] - 1) * 100),
                            (r['close'] / r['prev'] - 1) * 100,
                            r['high'], r['low']))
            parts.append('<h2>%s</h2><div class="tbl"><table><thead><tr>'
                         '<th>#</th><th>代码</th><th>名称</th><th>板块</th>'
                         '<th>竞价价</th><th>昨收</th><th>竞价涨幅%%</th>'
                         '<th>竞价量(手)</th><th>竞价额(万)</th><th>量占昨量%%</th>'
                         '<th>收盘价</th><th>收盘涨幅%%</th><th>最高</th><th>最低</th>'
                         '</tr></thead><tbody>%s</tbody></table></div>'
                         % (label, body))
        h = HTML_TPL
        h = h.replace('__TABLES__', '\n'.join(parts))
        h = h.replace('__DATE__', str(datetime.now().strftime('%Y-%m-%d')))
        h = h.replace('__TIME__', datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
        h = h.replace('__NSAMPLE__', '{:,}'.format(len(rows)))
        with open(args.html, 'w', encoding='utf-8') as f:
            f.write(h)
        print('HTML 已写入 %s' % args.html)


if __name__ == '__main__':
    main()
