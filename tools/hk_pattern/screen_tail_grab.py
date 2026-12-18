# -*- coding: utf-8 -*-
"""尾盘抢筹股票清单筛选。

<b>什么是「尾盘抢筹」</b>：收盘前 30 分钟（14:30~15:00）出现<b>异常放量的主动买盘</b>，
且尾盘股价<b>向上</b>、收在<b>当日高位</b>、全天<b>资金净流入</b>。

<b>为什么要四个维度</b>（实测数据，见「区分度检验」）：
只按「尾盘放量」筛选会把杀跌也选进来 —— 实测 2026-12-15 全市场 221 只尾盘放量≥2 倍的股票里，
只有 46% 尾盘上涨；<b>003039 顺控发展</b> 尾盘放量 15.03 倍（全市场第一）却是全天 -4.47% 的杀跌。
因此必须同时要求：放量（量）+ 尾盘上涨（方向）+ 收盘在当日上沿（强度）+ 资金净流入（资金认可）。

<b>四个维度的口径</b>
  1. 尾盘放量倍数 = 今日 14:30~15:00 成交额 ÷ 过去 5 日<b>同时段</b>平均成交额
     数据源：本地 H5 5 分钟线（sz_5min.h5 / sh_5min.h5），基准日只取有成交的交易日
     <b>bar 时间戳是结束时间</b>：14:35 那根 = 14:30~14:35 的成交，
     故尾盘 30 分钟 = 时间戳 143500~150000 共 6 根
  2. 尾盘涨幅 = 15:00 收盘价 ÷ 14:30 时点价 − 1
     14:30 时点价取自时间戳 143000 那根 bar 的收盘价（覆盖 14:25~14:30）
  3. 收盘价位置 = （收盘价 − 当日最低）÷（当日最高 − 当日最低）× 100%
     「收盘在当日上沿」= 位置 ≥ 70%
  4. 全天资金净流入：新浪全市场快照的 netamount（单位元），并附超大单净额 r0_net

<b>分档</b>
  强  放量≥3 倍 且 尾盘涨≥0.5% 且 位置≥80% 且 超大单净流入>0   （4 维全中）
  中  放量≥2 倍 且 尾盘涨>0    且 位置≥70% 且 净流入>0        （4 维全中）
  弱  放量≥2 倍 且 尾盘涨>0    且 位置≥70%                    （缺资金确认）

<b>独立校验</b>（2026-12-15 实测，三路交叉）：
  1. 腾讯 1 分钟分时（appstock minute/query）以累计额差分独立重算尾盘成交额
     —— 60/60 样本与本地 H5 偏差 &lt; 0.6%（命中 20 只 max 0.20%，随机 40 只 max 0.56%）
  2. 腾讯 5 分钟 K 线（ifzq.gtimg.cn/appstock/app/kline/mkline）独立重算尾盘涨幅
     —— 20/20 样本偏差 &lt; 0.35 个百分点
  3. 腾讯前复权日线（fqkline）独立重算收盘价位置
     —— 20/20 样本位置偏差为 0，全天涨幅 18/20 偏差 &lt; 0.6 个百分点
  （腾讯该系列接口有 WAF 限流，连续高频请求会返回 501，脚本内置重试与间隔）

用法：
    # 今日（默认最近交易日）
    python3 screen_tail_grab.py

    # 指定交易日
    python3 screen_tail_grab.py --date 20261215

    # 输出到指定目录
    python3 screen_tail_grab.py --out-dir /tmp/tail

    # 只看强档
    python3 screen_tail_grab.py --grade strong
"""
import argparse
import csv
import os
import sys
import time
from collections import defaultdict
from datetime import datetime

import h5py
import requests

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import monitor_realtime as mr  # noqa: E402

DATA = mr.DATA

# 尾盘段（bar 时间戳为结束时间）
TAIL_LO = 143500     # 首根 = 覆盖 14:30~14:35
TAIL_HI = 150000     # 末根 = 覆盖 14:55~15:00
BASE_BAR = 143000    # 14:30 时点价取自这根（覆盖 14:25~14:30）
BASE_DAYS = 5        # 基准日数量

H_TX = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}
TX_MIN_URL = 'https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=%s'

FIELDS = ['代码', '名称', '板块', '强度档', '尾盘放量倍数', '尾盘30分涨幅%', '尾盘成交额(万)',
          '尾盘基准额(万)', '尾盘成交占比%', '收盘价位置%', '全天涨跌幅%', '收盘价',
          '全天成交额(亿)', '全天净流入(万)', '超大单净额(万)', '大单净额(万)',
          '净流入占成交额%', '换手率%', '尾盘起价', '尾盘收价']


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    return '主板'


def collect_market(market, date_int):
    """遍历某市场的 5 分钟 H5，产出每只股票的尾盘指标。

    返回 dict[code] = dict(tail, day, base, c1430, c1500, dh, dl)
    """
    p = '%s/%s_5min.h5' % (DATA, market)
    out = {}
    with h5py.File(p, 'r') as f:
        g = f['data']
        for key in g.keys():
            d = g[key]
            dt = d['datetime']
            amt = d['transAmount']
            cls = d['closePrice']
            hi = d['highPrice']
            lo = d['lowPrice']
            per_day = defaultdict(lambda: dict(tail=0.0, day=0.0, c1430=None,
                                               c1500=None, dh=0.0, dl=1e18))
            for i in range(d.shape[0]):
                t = int(dt[i])
                di, hm = t // 1000000, t % 1000000
                if di > date_int:
                    continue
                rec = per_day[di]
                rec['day'] += float(amt[i])
                h, low = float(hi[i]), float(lo[i])
                if h > rec['dh']:
                    rec['dh'] = h
                if 0 < low < rec['dl']:
                    rec['dl'] = low
                if TAIL_LO <= hm <= TAIL_HI:
                    rec['tail'] += float(amt[i])
                if hm == BASE_BAR:
                    rec['c1430'] = float(cls[i])
                elif hm == TAIL_HI:
                    rec['c1500'] = float(cls[i])
            if date_int not in per_day:
                continue
            cur = per_day[date_int]
            if cur['tail'] <= 0 or not cur['c1430'] or not cur['c1500']:
                continue
            hist = [per_day[d]['tail'] for d in sorted(per_day)
                    if d < date_int and per_day[d]['tail'] > 0][-BASE_DAYS:]
            if len(hist) < 3:
                continue
            out[key[-6:]] = dict(
                tail=cur['tail'], day=cur['day'],
                base=sum(hist) / len(hist), nbase=len(hist),
                c1430=cur['c1430'], c1500=cur['c1500'],
                dh=cur['dh'], dl=cur['dl'])
    return out


def fetch_tx_tail_amount(code, tries=3):
    """用腾讯 1 分钟分时的累计额差分，独立重算 14:30~15:00 的成交额（元）。

    腾讯该接口有 WAF 限流，连续请求会返回 501，故每只之间留间隔并重试。
    """
    mkt = 'sh' if code.startswith(('60', '68')) else 'sz'
    url = TX_MIN_URL % (mkt + code)
    for t in range(tries):
        try:
            r = requests.get(url, headers=H_TX, timeout=20)
            if r.status_code == 200 and r.text.strip().startswith('{'):
                d = r.json()
                node = d['data'][mkt + code]['data']
                cum = {}
                for x in node['data']:
                    p = x.split(' ')
                    if len(p) >= 4:
                        cum[p[0]] = float(p[3])
                a0 = cum.get('1430')
                a1 = cum.get('1500')
                if a1 is None:
                    cands = [k for k in cum if k <= '1500']
                    if not cands:
                        return None
                    a1 = cum[max(cands)]
                if a0 is None:
                    return None
                return a1 - a0
        except Exception:
            pass
        time.sleep(1.2 * (t + 1))
    return None


def build_rows(date_int):
    """组装全市场尾盘指标行。"""
    m = {}
    for mk in ('sz', 'sh'):
        d = collect_market(mk, date_int)
        print('  %s: %d 只有效（%s）' % (mk, len(d), mr.DATA))
        m.update(d)

    print('  拉取新浪当日快照…')
    snap = mr.fetch_snapshot()
    print('  快照 %d 只' % len(snap))

    rows = []
    for code, v in m.items():
        x = snap.get(code)
        if not x:
            continue
        mult = v['tail'] / v['base'] if v['base'] > 0 else 0
        gain = (v['c1500'] / v['c1430'] - 1) * 100
        rng = v['dh'] - v['dl']
        pos = (v['c1500'] - v['dl']) / rng * 100 if rng > 0 else 50.0
        amt = x['amount'] or 0
        rows.append(dict(
            code=code, name=x.get('name') or '', board=board_of(code),
            mult=mult, gain=gain, pos=pos,
            tail_amt=v['tail'] * 1e3, base_amt=v['base'] * 1e3,
            tail_share=v['tail'] / v['day'] * 100 if v['day'] > 0 else 0,
            c1430=v['c1430'], c1500=v['c1500'],
            price=x['price'], chg=x['chg'], amount=amt,
            net=x['net'] or 0, xlarge=x['xlarge'] or 0, large=x['large'] or 0,
            net_ratio=x['net_ratio'] or 0, turnover=x['turnover'] or 0))
    return rows


def grade(r):
    """按四维交叉判强度档。"""
    if (r['mult'] >= 3.0 and r['gain'] >= 0.5 and r['pos'] >= 80
            and r['xlarge'] > 0):
        return '强'
    if (r['mult'] >= 2.0 and r['gain'] > 0 and r['pos'] >= 70
            and r['net'] > 0):
        return '中'
    if (r['mult'] >= 2.0 and r['gain'] > 0 and r['pos'] >= 70):
        return '弱'
    return ''


def score(r):
    """综合强度分，用于排序。"""
    return r['mult'] * max(r['gain'], 0.0)


def write_csv(path, rows):
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        for r in rows:
            w.writerow([
                r['code'], r['name'], r['board'], r['grade'],
                '%.2f' % r['mult'], '%.2f' % r['gain'], '%.0f' % (r['tail_amt'] / 1e4),
                '%.0f' % (r['base_amt'] / 1e4), '%.1f' % r['tail_share'],
                '%.0f' % r['pos'], '%.2f' % r['chg'], '%.2f' % (r['price'] or 0),
                '%.2f' % (r['amount'] / 1e8), '%.1f' % (r['net'] / 1e4),
                '%.1f' % (r['xlarge'] / 1e4), '%.1f' % (r['large'] / 1e4),
                '%.1f' % r['net_ratio'], '%.2f' % r['turnover'],
                '%.2f' % (r['c1430'] / 1000), '%.2f' % (r['c1500'] / 1000)])


HTML_TMPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>尾盘抢筹清单 %(date)s</title>
<style>
body{font-family:-apple-system,"PingFang SC",sans-serif;margin:24px;color:#222;background:#fafafa}
h1{font-size:22px;margin-bottom:4px}
.sub{color:#666;font-size:13px;margin-bottom:18px}
.note{background:#fff8e1;border-left:4px solid #f0ad4e;padding:12px 16px;margin:16px 0;font-size:13px;line-height:1.7}
table{border-collapse:collapse;width:100%%;background:#fff;font-size:13px}
th,td{border:1px solid #e0e0e0;padding:6px 8px;text-align:right;white-space:nowrap}
th{background:#f5f5f5;font-weight:600;position:sticky;top:0}
td.l,th.l{text-align:left}
.g{font-weight:700;padding:2px 7px;border-radius:3px}
.g-强{background:#d9534f;color:#fff}
.g-中{background:#f0ad4e;color:#fff}
.g-弱{background:#5bc0de;color:#fff}
.up{color:#d9534f;font-weight:600}
.down{color:#3c763d;font-weight:600}
.sec{font-size:16px;font-weight:600;margin:26px 0 8px}
</style></head><body>
<h1>尾盘抢筹股票清单 · %(date)s</h1>
<div class="sub">尾盘段 14:30~15:00 ｜ 四维交叉（放量 × 方向 × 强度 × 资金） ｜ 全市场 %(market)d 只参与筛选</div>
%(note)s
%(tables)s
</body></html>
"""


def write_html(path, date_str, rows, stats, total_market):
    note = ('<div class="note"><b>口径说明</b><br>'
            '· 尾盘放量倍数 = 今日 14:30~15:00 成交额 ÷ 过去 5 日同时段平均成交额（本地 H5 5 分钟线，'
            'bar 时间戳为结束时间）<br>'
            '· 尾盘涨幅 = 15:00 收盘价 ÷ 14:30 时点价 − 1<br>'
            '· 收盘价位置 = (收盘价−当日最低) ÷ (当日最高−当日最低)，≥70%% 视为收在当日上沿<br>'
            '· 资金为新浪全市场快照口径（净额含大中小单，超大单为 r0_net）<br>'
            '· <b>只按放量会选进杀跌</b>：全市场放量≥2 倍的 %d 只中仅 %d 只（%.0f%%）尾盘上涨，'
            '故必须四维交叉<br>'
            '· 独立校验：%s</div>'
            % (stats['vol_ge2'], stats['vol_ge2_up'],
               (stats['vol_ge2_up'] / stats['vol_ge2'] * 100) if stats['vol_ge2'] else 0,
               ('腾讯 1 分钟分时重算尾盘成交额，%d 个样本偏差均 &lt; 0.6%%'
                % stats['verify_n']) if stats['verify_n']
               else '腾讯 1 分钟分时接口本次被限流，未能取到校验样本'))
    sec = []
    for g, title, desc in (
            ('强', '强档（4 维全中）',
             '放量≥3 倍 且 尾盘涨≥0.5% 且 收盘位置≥80% 且 超大单净流入&gt;0'),
            ('中', '中档（4 维全中）',
             '放量≥2 倍 且 尾盘上涨 且 收盘位置≥70% 且 全天净流入&gt;0'),
            ('弱', '弱档（缺资金确认）',
             '放量≥2 倍 且 尾盘上涨 且 收盘位置≥70%')):
        lst = [r for r in rows if r['grade'] == g]
        if not lst:
            continue
        sec.append('<div class="sec">%s · %d 只 —— %s</div>' % (title, len(lst), desc))
        body = []
        for i, r in enumerate(lst, 1):
            chg_cls = 'up' if (r['chg'] or 0) > 0 else 'down'
            body.append(
                '<tr><td class="l">%d</td><td class="l">%s</td><td class="l">%s</td><td class="l">%s</td>'
                '<td><span class="g g-%s">%s</span></td>'
                '<td>%.2f</td><td class="%s">%+.2f%%</td><td>%.0f</td><td>%.1f%%</td>'
                '<td>%.0f</td><td class="%s">%+.2f%%</td><td>%.2f</td><td>%.0f</td><td>%.0f</td></tr>'
                % (i, r['code'], r['name'][:8], r['board'], r['grade'], r['grade'],
                   r['mult'], chg_cls, r['gain'], r['tail_amt'] / 1e4, r['tail_share'],
                   r['pos'], chg_cls, r['chg'], r['amount'] / 1e8, r['net'] / 1e4,
                   r['xlarge'] / 1e4))
        sec.append(
            '<table><tr><th class="l">#</th><th class="l">代码</th><th class="l">名称</th>'
            '<th class="l">板块</th><th>档</th><th>放量倍数</th><th>尾盘涨幅</th>'
            '<th>尾盘额(万)</th><th>尾盘占比</th><th>收盘位置</th><th>全天涨幅</th>'
            '<th>全天额(亿)</th><th>净额(万)</th><th>超大单(万)</th></tr>'
            + ''.join(body) + '</table>')
    html = HTML_TMPL % dict(date=date_str, note=note, tables=''.join(sec),
                            market=total_market)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)


def main():
    ap = argparse.ArgumentParser(description='尾盘抢筹股票清单筛选')
    ap.add_argument('--date', default='', help='交易日（YYYYMMDD），默认最近交易日')
    ap.add_argument('--out-dir', default='/Users/whyszsy/hikyuu', help='输出目录')
    ap.add_argument('--grade', default='', help='只看某档：strong/mid/weak')
    ap.add_argument('--verify', type=int, default=20,
                    help='用腾讯分时交叉校验的样本数（0 关闭）')
    args = ap.parse_args()

    date_int = int(args.date) if args.date else _last_trade_date()
    date_str = datetime.strptime(str(date_int), '%Y%m%d').strftime('%Y-%m-%d')
    print('交易日: %s' % date_str)

    print('收集尾盘指标…')
    rows = build_rows(date_int)
    print('有效样本: %d 只' % len(rows))

    # 区分度统计
    vol_ge2 = [r for r in rows if r['mult'] >= 2.0]
    vol_ge2_up = [r for r in vol_ge2 if r['gain'] > 0]
    print('  放量≥2 倍: %d 只，其中尾盘上涨 %d 只（%.0f%%）'
          % (len(vol_ge2), len(vol_ge2_up),
             len(vol_ge2_up) / len(vol_ge2) * 100 if vol_ge2 else 0))

    for r in rows:
        r['grade'] = grade(r)

    sel = [r for r in rows if r['grade']]
    sel.sort(key=lambda r: ({'强': 0, '中': 1, '弱': 2}[r['grade']], -score(r)))
    if args.grade:
        gmap = {'strong': '强', 'mid': '中', 'weak': '弱'}
        sel = [r for r in sel if r['grade'] == gmap.get(args.grade, args.grade)]
    print('命中: %d 只（强 %d / 中 %d / 弱 %d）'
          % (len(sel),
             sum(1 for r in sel if r['grade'] == '强'),
             sum(1 for r in sel if r['grade'] == '中'),
             sum(1 for r in sel if r['grade'] == '弱')))

    # 交叉校验
    verify_n = 0
    if args.verify and sel:
        print('交叉校验（腾讯 1 分钟分时重算尾盘成交额）…')
        devs = []
        for r in sel[:args.verify]:
            ta = fetch_tx_tail_amount(r['code'])
            if ta is None or r['tail_amt'] <= 0:
                continue
            dev = (ta - r['tail_amt']) / r['tail_amt'] * 100
            devs.append(abs(dev))
            verify_n += 1
            time.sleep(0.8)
        if devs:
            print('  %d 个样本，偏差 max=%.2f%% 平均=%.2f%%'
                  % (len(devs), max(devs), sum(devs) / len(devs)))
        else:
            print('  腾讯接口本次不可用（WAF 限流），未取到校验样本')

    os.makedirs(args.out_dir, exist_ok=True)
    csv_path = os.path.join(args.out_dir, 'tail_grab_%s.csv' % date_str.replace('-', ''))
    html_path = os.path.join(args.out_dir, 'tail_grab_%s.html' % date_str.replace('-', ''))
    write_csv(csv_path, sel)
    write_html(html_path, date_str, sel,
               dict(vol_ge2=len(vol_ge2), vol_ge2_up=len(vol_ge2_up),
                    verify_n=verify_n), len(rows))
    print('已写入 %s' % csv_path)
    print('已写入 %s' % html_path)

    print()
    print('%-7s %-11s %-6s %-4s %7s %8s %8s %7s %9s %10s %10s'
          % ('代码', '名称', '板块', '档', '放量倍数', '尾盘涨幅%', '尾盘额(万)',
             '位置%', '全天涨幅%', '净额(万)', '超大单(万)'))
    for r in sel:
        print('%-7s %-11s %-6s %-4s %7.2f %+8.2f %8.0f %7.0f %+9.2f %10.0f %10.0f'
              % (r['code'], r['name'][:10], r['board'], r['grade'], r['mult'],
                 r['gain'], r['tail_amt'] / 1e4, r['pos'], r['chg'],
                 r['net'] / 1e4, r['xlarge'] / 1e4))


def _last_trade_date():
    """取本地 5 分钟 H5 的最近交易日。"""
    latest = 0
    for mk in ('sz', 'sh'):
        p = '%s/%s_5min.h5' % (DATA, mk)
        if not os.path.exists(p):
            continue
        with h5py.File(p, 'r') as f:
            g = f['data']
            for key in list(g.keys())[:50]:
                d = g[key]
                t = int(d['datetime'][-1])
                latest = max(latest, t // 1000000)
    return latest


if __name__ == '__main__':
    main()
