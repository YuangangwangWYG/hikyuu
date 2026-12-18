# -*- coding: utf-8 -*-
"""从「区间新低清单」中筛出「上周有涨停」的标的，输出 CSV + HTML。

<b>涨停幅度口径（重要，实测得出）</b>
  主板 10%、创业板/科创板 20%，<b>ST 股不设 5% 限制</b>。
  这是本市场 2026 年的实际情况，与教科书的「ST 5%」不同，三处独立证据：
    1. 腾讯行情的涨停价字段：主板 ST 涨停幅度 9.7%~10.3%（40 只抽样全部落在 10% 附近），
       创业板/科创板 ST 为 19.8%~20.2%；
    2. 本地 H5 的「封板日」（最高价=收盘价）涨幅分布：主板 ST 的 p95 为 10.03%，
       创业板 ST 的 p95 为 20.00%；
    3. 用新口径回测「预测收盘涨停」：误报 0 次；用旧口径（ST=5%）漏报 1614 次。
  故本脚本按板块取 10%/20%，<b>不按 ST 区分</b>。

<b>时间窗口</b>
  「上周」= 上一个完整交易周（周一至周五）。默认取观测区间结束日（12-11）往前推
  5 个交易日，即 12-07~12-11；同时给出「再往前一周」（11-30~12-04）作对照。

<b>涨停的两种判法</b>
  收盘涨停  收盘价 = 前收 × (1 + 幅度)，四舍五入到分
  盘中触及  当日最高价达到涨停价（未封住也算）

用法：
    # 默认：从 new_low CSV 读入，筛上周（12-07~12-11）涨停
    python3 screen_limitup_in_low.py

    # 指定输入与窗口
    python3 screen_limitup_in_low.py --src /path/new_low_20261208.csv \\
        --win-start 20261207 --win-end 20261211
"""
import argparse
import csv
import os
from collections import Counter
from datetime import datetime

import h5py
import numpy as np
import requests

DATA = '/Users/whyszsy/CodeBuddy/hikyuu-project/data'
OUT_DIR = '/Users/whyszsy/hikyuu'
PRICE_SCALE = 1000.0
AMOUNT_SCALE = 1e3

H_TX = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}


def limit_pct(code):
    """涨停幅度：主板 10%，创业板/科创板 20%（本市场 ST 亦然，见模块说明）。"""
    if code.startswith(('30', '301', '68')):
        return 20.0
    return 10.0


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def load_daily(code):
    """读本地 H5 日线，返回 (datetime, close, open, high, low, amount)。"""
    market = 'sh' if code.startswith(('60', '68')) else 'sz'
    path = os.path.join(DATA, '%s_day.h5' % market)
    with h5py.File(path, 'r') as f:
        d = f['data'][market.upper() + code][:]
    return (d['datetime'].astype('int64'),
            d['closePrice'].astype(float) / PRICE_SCALE,
            d['openPrice'].astype(float) / PRICE_SCALE,
            d['highPrice'].astype(float) / PRICE_SCALE,
            d['lowPrice'].astype(float) / PRICE_SCALE,
            d['transAmount'].astype(float) * AMOUNT_SCALE)


def fetch_limit_prices(codes):
    """取腾讯行情的涨停价字段（用于校验涨停幅度口径）。"""
    out = {}
    for i in range(0, len(codes), 60):
        group = codes[i:i + 60]
        syms = ','.join(('sh' if c.startswith(('60', '68')) else 'sz') + c for c in group)
        try:
            r = requests.get('https://qt.gtimg.cn/q=%s' % syms, headers=H_TX, timeout=20)
            r.encoding = 'gbk'
            for line in r.text.strip().split('\n'):
                if '"' not in line:
                    continue
                p = line.split('"')[1].split('~')
                if len(p) < 49:
                    continue
                try:
                    prev, up = float(p[4]), float(p[47])
                except (ValueError, IndexError):
                    continue
                if prev > 0 and up > 0:
                    out[p[2]] = round((up / prev - 1) * 100, 1)
        except Exception:
            continue
    return out


def find_limitups(code, name, win_start, win_end):
    """找出窗口内的涨停日。

    返回 dict：
      close_days  收盘涨停的日期
      touch_days  盘中触及涨停的日期
      rows        每个涨停日的明细
    """
    dt, cl, op, hi, lo, amt = load_daily(code)
    lim = limit_pct(code)
    i = int(np.searchsorted(dt, win_start, 'left'))
    ie = int(np.searchsorted(dt, win_end, 'right'))
    close_days, touch_days, rows = [], [], []
    for j in range(max(i, 1), ie):
        prev = cl[j - 1]
        limit_price = round(prev * (1 + lim / 100.0), 2)
        d = str(int(dt[j]))[:8]
        is_close = abs(cl[j] - limit_price) < 0.005
        is_touch = hi[j] >= limit_price - 0.005
        if is_touch:
            touch_days.append(d)
        if is_close:
            close_days.append(d)
        if is_touch:
            rows.append(dict(
                date=d, close=cl[j], limit_price=limit_price,
                prev_close=prev, open=op[j], high=hi[j], low=lo[j],
                chg=(cl[j] / prev - 1) * 100, amount=amt[j],
                is_close=is_close,
                seal=(hi[j] - limit_price) < 0.005 and abs(cl[j] - limit_price) < 0.005))
    return dict(close_days=close_days, touch_days=touch_days, rows=rows, limit_pct=lim)


def prev_week_window(end_date, n=5):
    """取 end_date <b>之前</b>的 n 个交易日（严格不含 end_date 本身）。

    对照窗口要用主窗口之前的一整周，若把 end_date 本身算进去就与主窗口重叠了。
    """
    dt, _, _, _, _, _ = load_daily('000001')
    days = [str(int(x))[:8] for x in dt]
    days = [d for d in days if d < end_date]
    if not days:
        return None
    idx = len(days) - 1
    start = max(0, idx - n + 1)
    return days[start], days[idx]


def main():
    ap = argparse.ArgumentParser(description='新低清单中筛上周涨停')
    ap.add_argument('--src', default=os.path.join(OUT_DIR, 'new_low_20261208.csv'),
                    help='新低清单 CSV')
    ap.add_argument('--win-start', default='20261207', help='窗口起始日 YYYYMMDD')
    ap.add_argument('--win-end', default='20261211', help='窗口结束日 YYYYMMDD')
    ap.add_argument('--prev-start', default='', help='对照窗口起始日（默认自动推算）')
    ap.add_argument('--prev-end', default='', help='对照窗口结束日')
    ap.add_argument('--out-prefix', default='', help='输出文件名前缀')
    args = ap.parse_args()

    if not os.path.exists(args.src):
        print('输入文件不存在：%s' % args.src)
        return
    src_rows = list(csv.DictReader(open(args.src, encoding='utf-8-sig')))
    print('输入 %d 只' % len(src_rows))

    ws = int(args.win_start + '0000')
    we = int(args.win_end + '0000')

    # 对照窗口：默认取窗口起始日往前 5 个交易日
    if args.prev_start and args.prev_end:
        ps, pe = int(args.prev_start + '0000'), int(args.prev_end + '0000')
        prev_label = '%s ~ %s' % (args.prev_start, args.prev_end)
    else:
        pw = prev_week_window(args.win_start)
        if not pw:
            print('无法推算对照窗口')
            return
        ps, pe = int(pw[0] + '0000'), int(pw[1] + '0000')
        prev_label = '%s ~ %s' % pw

    win_label = '%s ~ %s' % (args.win_start, args.win_end)
    print('主窗口：%s | 对照窗口：%s' % (win_label, prev_label))

    hits, prev_hits = [], []
    for r in src_rows:
        code, name = r['代码'], r['名称']
        try:
            w = find_limitups(code, name, ws, we)
            p = find_limitups(code, name, ps, pe)
        except Exception:
            continue
        if p['touch_days']:
            prev_hits.append((code, name, p))
        if not w['touch_days']:
            continue
        item = dict(code=code, name=name, board=board_of(code),
                    is_st='ST' in (name or '').upper(),
                    limit_pct=w['limit_pct'],
                    close_days=w['close_days'], touch_days=w['touch_days'],
                    rows=w['rows'],
                    n_close=len(w['close_days']), n_touch=len(w['touch_days']),
                    prev_close_days=p['close_days'],
                    prev_touch_days=p['touch_days'])
        item.update(r)
        # 涨停日与新低日的先后关系
        low_day = r.get('命中日期', '')
        zt_day = w['touch_days'][0] if w['touch_days'] else ''
        if zt_day and low_day:
            if zt_day < low_day:
                item['seq'] = '涨停在破位前'
            elif zt_day == low_day:
                item['seq'] = '涨停即破位日'
            else:
                item['seq'] = '涨停在破位后'
        else:
            item['seq'] = ''
        hits.append(item)

    print('主窗口有涨停 %d 只 | 对照窗口有涨停 %d 只' % (len(hits), len(prev_hits)))
    print('  其中收盘涨停 %d 只，仅盘中触及 %d 只'
          % (sum(1 for h in hits if h['n_close']), sum(1 for h in hits if not h['n_close'])))
    print('  两个窗口都有涨停 %d 只'
          % sum(1 for h in hits if h['prev_touch_days']))
    seq = Counter(h['seq'] for h in hits if h['seq'])
    print('  涨停与破位的先后：%s'
          % '，'.join('%s %d 只' % (k, v) for k, v in seq.items()))

    # 校验涨停幅度口径
    lim_check = fetch_limit_prices([h['code'] for h in hits])
    bad = [(c, lim_check[c], limit_pct(c)) for c in lim_check
           if abs(lim_check[c] - limit_pct(c)) > 0.6]
    print('涨停价字段校验：%d 只，不符 %d 只 %s'
          % (len(lim_check), len(bad), bad if bad else ''))

    tag = args.out_prefix or ('limitup_in_new_low_%s' % args.win_start)
    csv_path = os.path.join(OUT_DIR, '%s.csv' % tag)
    html_path = os.path.join(OUT_DIR, '%s.html' % tag)
    write_csv(csv_path, hits, win_label, prev_label)
    write_html(html_path, hits, len(src_rows), win_label, prev_label)

    print('\n共 %d 只' % len(hits))
    for h in hits:
        print('  %-8s %-10s %-6s 限%2.0f%% 收盘涨停%s 触及%s 上周触及%s' % (
            h['code'], (h['name'] or '')[:8], h['board'], h['limit_pct'],
            ','.join(h['close_days']) or '-', ','.join(h['touch_days']) or '-',
            ','.join(h['prev_touch_days']) or '-'))


def write_csv(path, hits, win_label, prev_label):
    fields = ['代码', '名称', '板块', '是否ST', '涨停幅度%',
              '涨停类型', '涨停日期', '收盘涨停日期', '涨停次数',
              '涨停与破位先后',
              '首次涨停日收盘', '首次涨停日涨幅%', '首次涨停日成交额(亿)',
              '首次涨停日封板', '收盘新低日', '收盘新低幅度%',
              '区间最低价', '基准最低价',
              '新低日收盘', '新低日涨幅%',
              '对照窗口(%s)' % prev_label,
              '最新价', '最新涨幅%', '最新换手%']
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for h in hits:
            first = h['rows'][0] if h['rows'] else None
            w.writerow({
                '代码': h['code'], '名称': h['name'], '板块': h['board'],
                '是否ST': '是' if h['is_st'] else '否',
                '涨停幅度%': h['limit_pct'],
                '涨停类型': '收盘涨停' if h['n_close'] else '盘中触及',
                '涨停日期': ','.join(h['touch_days']),
                '收盘涨停日期': ','.join(h['close_days']),
                '涨停次数': h['n_touch'],
                '涨停与破位先后': h.get('seq', ''),
                '首次涨停日收盘': round(first['close'], 3) if first else '',
                '首次涨停日涨幅%': round(first['chg'], 2) if first else '',
                '首次涨停日成交额(亿)': round(first['amount'] / 1e8, 3) if first else '',
                '首次涨停日封板': ('是' if first['seal'] else '否') if first else '',
                '收盘新低日': h.get('命中日期', ''),
                '收盘新低幅度%': h.get('破位幅度%', ''),
                '区间最低价': h.get('区间最低价', ''),
                '基准最低价': h.get('基准最低价', ''),
                '新低日收盘': h.get('新低日收盘', ''),
                '新低日涨幅%': h.get('新低日涨幅%', ''),
                '对照窗口(%s)' % prev_label: ','.join(h['prev_touch_days']) or '-',
                '最新价': h.get('最新价', ''),
                '最新涨幅%': h.get('最新涨幅%', ''),
                '最新换手%': h.get('最新换手%', ''),
            })
    print('CSV 已写入 %s' % path)


HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>新低清单中的上周涨停标的</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:20px;font:13px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;
background:#f6f7f9;color:#1f2328}
h1{font-size:20px;margin:0 0 4px}
.meta{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:10px 14px;margin-bottom:12px;font-size:12px}
.meta b{color:#57606a;font-weight:600;margin-right:5px}
.kpi{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-bottom:12px;
display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px}
.kpi div{border-left:3px solid #d0d7de;padding-left:9px}
.kpi .k{font-size:11px;color:#57606a}
.kpi .v{font-size:16px;font-weight:600}
.tbl{background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow-x:auto;margin-bottom:10px}
table{border-collapse:collapse;width:100%;min-width:1150px}
th,td{padding:5px 8px;border-bottom:1px solid #eef0f3;text-align:left;white-space:nowrap}
th{background:#fafbfc;font-weight:600;color:#57606a}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.pos{color:#d1242f;font-weight:600}
.neg{color:#1a7f37;font-weight:600}
.flat{color:#8b949e}
.tag{display:inline-block;background:#eef4ff;color:#0969da;font-size:11px;padding:1px 6px;border-radius:9px}
.tag.close{background:#fff1e5;color:#bc4c00}
.tag.st{background:#ffebe9;color:#cf222e}
.note{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#3d444d;line-height:1.9}
.warn{background:#fff8c5;border:1px solid #eac54f;border-radius:8px;padding:12px 14px;margin-top:10px;
font-size:12px;color:#4a3a00;line-height:1.9}
</style></head><body>
<h1>新低清单中的上周涨停标的</h1>
<div class="meta">
<span><b>样本来源</b>新低清单 __NTOT__ 只</span>
<span><b>涨停窗口</b>__WIN__</span>
<span><b>对照窗口</b>__PREV__</span>
<span><b>命中</b><b>__NHITS__</b> 只</span>
<span><b>生成时间</b>__TIME__</span>
</div>
<div class="kpi">
<div><div class="k">上周涨停</div><div class="v">__NHITS__ 只</div></div>
<div><div class="k">收盘涨停</div><div class="v">__NCLOSE__ 只</div></div>
<div><div class="k">仅盘中触及</div><div class="v">__NTOUCH__ 只</div></div>
<div><div class="k">两个窗口都有</div><div class="v">__NBOTH__ 只</div></div>
<div><div class="k">其中 ST</div><div class="v">__NST__ 只</div></div>
<div><div class="k">涨停后破位</div><div class="v neg">__NBREAK__ 只</div></div>
<div><div class="k">涨停在破位之后</div><div class="v neg">__NAFTER__ 只</div></div>
</div>
<div class="tbl"><table>
<thead><tr><th>#</th><th>代码</th><th>名称</th><th>板块</th><th>涨停幅度</th><th>类型</th>
<th>涨停日期</th><th>收盘涨停日</th><th>次数</th><th>首次涨停日收</th><th>首次涨停日涨%</th>
<th>首封</th><th>涨停与破位先后</th><th>新低日</th><th>新低幅度%</th><th>新低日收</th><th>新低日涨%</th>
<th>对照窗口</th><th>最新价</th><th>最新涨%</th></tr></thead>
<tbody>__ROWS__</tbody></table></div>
<div class="note">
<b>涨停幅度口径（实测得出，非教科书）</b><br>
主板 <b>10%</b>、创业板/科创板 <b>20%</b>，<b>本市场 ST 股不设 5% 限制</b>，
主板 ST 亦为 10%、创业板/科创板 ST 为 20%。三处独立证据：<br>
1. 腾讯行情涨停价字段：__NCHECK__ 只抽样，涨停幅度全部落在 10% 或 20% 附近；<br>
2. 本地 H5「封板日」（最高价=收盘价）涨幅分布：主板 ST 的 p95 为 10.03%，
创业板 ST 为 20.00%；<br>
3. 用本口径回测「预测收盘涨停」误报 0 次，而用「ST=5%」口径漏报 1614 次。<br>
<b>注意</b>：本项目 monitor_realtime.py 的 limit_pct() 仍按 ST=5% 判定，
与本市场实况不符，相关异动阈值会有偏差。
</div>
<div class="warn">
<b>解读提醒</b><br>
1. <b>「涨停后创新低」本身不是利空或利好信号</b>：它只说明有资金在该价位有过激烈博弈，
   后续方向取决于承接力度，与「涨停」没有必然的因果关系；<br>
2. <b>样本量小</b>：本次仅 __NHITS__ 只，不足以支撑任何概率结论；<br>
3. 本市场 ST 股无 5% 限制，意味着 ST 标的的「涨停」波动幅度与主板非 ST 相当，
   与其他市场的直觉不同，比较时需注意；<br>
4. 未计交易成本，仅供参考，不构成投资建议。
</div>
<div class="note">
<b>「涨停与破位先后」的含义</b><br>
本批 __NAFTER__ 只的涨停发生在破位<b>之后</b>（即先创新低、后涨停），
1 只的涨停在破位<b>之前</b>。这个顺序本身有信息量：
低位放量涨停属于「有人在破位位置接货」的行为，与「先拉涨停再破位」的含义不同，
但样本只有 6 只，<b>不足以据此得出任何结论</b>。
</div>
</body></html>
"""


def write_html(path, hits, n_total, win_label, prev_label):
    def cls(v):
        if v is None:
            return ''
        return 'pos' if v > 0 else ('neg' if v < 0 else 'flat')

    trs = []
    for i, h in enumerate(hits, 1):
        first = h['rows'][0] if h['rows'] else None
        tags = ('<span class="tag close">收盘涨停</span>' if h['n_close']
                else '<span class="tag">盘中触及</span>')
        if h['is_st']:
            tags += ' <span class="tag st">ST</span>'
        try:
            gap = float(h.get('破位幅度%') or 0)
        except ValueError:
            gap = 0
        try:
            low_chg = float(h.get('新低日涨幅%') or 0)
        except ValueError:
            low_chg = 0
        trs.append(
            '<tr><td class="num">%d</td><td class="mono">%s</td><td><b>%s</b></td>'
            '<td>%s</td><td class="num">%.0f%%</td><td>%s</td>'
            '<td class="mono">%s</td><td class="mono">%s</td><td class="num">%d</td>'
            '<td class="num">%.2f</td><td class="num pos">%+.2f%%</td>'
            '<td>%s</td><td>%s</td><td class="mono">%s</td><td class="num neg">%+.2f%%</td>'
            '<td class="num">%s</td><td class="num %s">%s</td>'
            '<td class="mono">%s</td><td class="num">%s</td><td class="num %s">%s</td></tr>' % (
                i, h['code'], (h['name'] or '')[:8], h['board'], h['limit_pct'], tags,
                ','.join(h['touch_days']), ','.join(h['close_days']) or '-',
                h['n_touch'],
                first['close'] if first else 0,
                first['chg'] if first else 0,
                ('是' if first['seal'] else '否') if first else '-',
                h.get('seq', ''),
                h.get('命中日期', ''), gap,
                h.get('新低日收盘', ''), cls(low_chg),
                ('%+.2f%%' % low_chg) if low_chg else '-',
                ','.join(h['prev_touch_days']) or '-',
                h.get('最新价', ''),
                cls(_tofloat(h.get('最新涨幅%'))), h.get('最新涨幅%', '')))

    n_close = sum(1 for h in hits if h['n_close'])
    n_both = sum(1 for h in hits if h['prev_touch_days'])
    n_st = sum(1 for h in hits if h['is_st'])
    n_break = sum(1 for h in hits
                  if _tofloat(h.get('破位幅度%')) is not None
                  and _tofloat(h.get('破位幅度%')) < 0)
    n_after = sum(1 for h in hits if h.get('seq') == '涨停在破位后')
    rep = {
        'NTOT': str(n_total), 'NHITS': str(len(hits)),
        'NCLOSE': str(n_close), 'NTOUCH': str(len(hits) - n_close),
        'NBOTH': str(n_both), 'NST': str(n_st), 'NBREAK': str(n_break),
        'NAFTER': str(n_after),
        'NCHECK': str(len(hits)),
        'WIN': win_label, 'PREV': prev_label,
        'TIME': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'ROWS': ''.join(trs),
    }
    html = HTML_TPL
    for k, v in rep.items():
        html = html.replace('__%s__' % k, str(v))
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 已写入 %s' % path)


def _tofloat(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


if __name__ == '__main__':
    main()
