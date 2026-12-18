# -*- coding: utf-8 -*-
"""隔夜挂单 / 盘口五档 / 集合竞价明细抓取。

<b>回答「能不能拿到隔夜挂单」</b>：能，但要看清<b>分时段</b> ——
A 股的挂单生命周期决定了「隔夜挂单」在不同时间的可见程度完全不同。

<table>
<tr><th>时段</th><th>能拿到什么</th><th>数据源</th></tr>
<tr><td>隔夜（收盘后 ~ 隔夜）</td>
    <td><b>收盘价、成交量额、五档收盘挂单</b>；<b>无隔夜委托明细</b></td>
    <td>腾讯 qt / 东财 push2</td></tr>
<tr><td>09:15 ~ 09:20（可撤单）</td>
    <td><b>虚拟竞价价 + 匹配量快照</b>（每 9 秒一条）；五档为虚拟撮合价</td>
    <td>东财 details <code>iscca=1</code></td></tr>
<tr><td>09:20 ~ 09:25（不可撤单）</td>
    <td>同上，<b>这是真实意愿，参考价值最高</b></td>
    <td>同上</td></tr>
<tr><td>09:25 撮合后</td>
    <td>开盘价 + 开盘量</td><td>—</td></tr>
<tr><td>盘中</td>
    <td><b>实时五档</b>（买一~买五 / 卖一~卖五）、委比委差</td>
    <td>腾讯 qt（可批量）</td></tr>
</table>

<b>关键限制（实测 2026-12-18）</b>：
  1. <b>没有真正的「隔夜委托明细」</b>。A 股的委托在 09:15 前不公开，
     交易所也不提供盘后委托队列接口。能拿到的是<b>收盘时的五档挂单残留</b>。
  2. 东财的 <code>details</code> 接口在竞价期返回 <b>type=4</b> 的记录，
     每 9 秒一条，格式 <code>时间,虚拟价,匹配量,成交额,类型</code> ——
     <b>第 3 字段是累计匹配量（不是增量），第 4 字段恒为 0</b>（未实际成交）。
  3. <code>pos=0</code> 才是<b>从竞价开始</b>拉全部（实测返回 4096 条上限），
     <code>pos=-N</code> 只返回最近 N 条。
  4. 五档挂单量的单位是<b>手</b>（腾讯 qt），东财的委比委差字段
     <code>f191/f192</code> 是<b>百分比</b>与<b>手数</b>。

用法：
    # 抓全市场五档（最快，一次请求 500 只）
    python3 orderbook_fetch.py --mode depth --top 30

    # 抓单只的竞价明细（含 09:15~09:25 的虚拟匹配量轨迹）
    python3 orderbook_fetch.py --mode auction --codes 002268,300050

    # 隔夜状态：收盘五档 + 盘口委比
    python3 orderbook_fetch.py --mode depth --codes 002268,300050
"""
import argparse
import csv
import os
import sys
import time

import requests

try:
    import h5py
except ImportError:
    h5py = None

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import monitor_realtime as mr  # noqa: E402

H_TX = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'}
H_EM = {'User-Agent': 'Mozilla/5.0',
        'Referer': 'https://quote.eastmoney.com/center/gridlist.html'}

TX_URL = 'https://qt.gtimg.cn/q=%s'
EM_DETAILS = ('https://push2.eastmoney.com/api/qt/stock/details/get'
              '?secid=%s&fields1=f1,f2,f3,f4&fields2=f51,f52,f53,f54,f55'
              '&pos=0&iscca=1')
EM_STOCK = ('https://push2.eastmoney.com/api/qt/stock/get'
            '?ut=fa5fd1943c7b386f172d6893dbfba10b&invt=2&fltt=2'
            '&secid=%s&fields=%s')

DEPTH_FIELDS = ['代码', '名称', '板块', '现价', '昨收', '涨跌%', '成交额(亿)',
                '成交量(手)', '换手%', '买一价', '买一量(手)', '买二价', '买二量(手)',
                '买三价', '买三量(手)', '买四价', '买四量(手)', '买五价', '买五量(手)',
                '卖一价', '卖一量(手)', '卖二价', '卖二量(手)', '卖三价', '卖三量(手)',
                '卖四价', '卖四量(手)', '卖五价', '卖五量(手)',
                '委比%', '委差(手)', '买盘合计(手)', '卖盘合计(手)',
                '买卖盘手数比', '数据时间']
AUCTION_FIELDS = ['代码', '名称', '时间', '虚拟价', '累计匹配量(手)', '成交额', '类型']


def sym_of(code):
    """腾讯/深沪代码前缀。"""
    if code.startswith(('60', '68')):
        return 'sh' + code
    if code.startswith(('4', '8', '92')):
        return 'bj' + code
    return 'sz' + code


def em_secid(code):
    return ('1.' if code.startswith(('60', '68')) else '0.') + code


def fetch_depth(codes):
    """腾讯 qt 五档（可批量，一次 500 只，实测 0.13 秒）。

    <b>字段位置</b>（实测）：
      [3] 现价 [4] 昨收 [5] 今开 [6] 成交量(手) [9..18] 买一~买五(价,量)
      [19..28] 卖一~卖五(价,量) [30] 时间 [31] 涨跌 [32] 涨跌% [37] 成交额(万)
      [38] 换手率 [45] 流通市值(亿)
    """
    out = []
    for i in range(0, len(codes), 500):
        chunk = codes[i:i + 500]
        syms = ','.join(sym_of(c) for c in chunk)
        for _ in range(3):
            try:
                r = requests.get(TX_URL % syms, headers=H_TX, timeout=20)
                r.encoding = 'gbk'
                break
            except Exception:
                time.sleep(0.5)
        else:
            continue
        for line in r.text.strip().split('\n'):
            if not line.strip() or '"' not in line:
                continue
            p = line.split('"')[1].split('~')
            if len(p) < 46:
                continue
            code = p[2]
            try:
                bid = [(float(p[9 + k * 2]), float(p[10 + k * 2])) for k in range(5)]
                ask = [(float(p[19 + k * 2]), float(p[20 + k * 2])) for k in range(5)]
                out.append(dict(
                    code=code, name=p[1], board=mr.board_of(code),
                    price=float(p[3]), prev=float(p[4]), open=float(p[5]),
                    vol=float(p[6]), amount=float(p[37]) / 1e4,
                    turnover=float(p[38]) if p[38] else None,
                    bid=bid, ask=ask,
                    mcap=float(p[45]) if p[45] else None,
                    ts=p[30]))
            except (ValueError, IndexError):
                continue
    return out


def calc_wei_ratio(rows):
    """用五档自算委比/委差（不依赖东财 stock/get，该端点容易被限流）。

    委比 = (买盘五档合计 - 卖盘五档合计) ÷ (买盘合计 + 卖盘合计) × 100%
    委差 = 买盘合计 - 卖盘合计（手）
    """
    for r in rows:
        bid_sum = sum(v for _, v in r['bid'])
        ask_sum = sum(v for _, v in r['ask'])
        total = bid_sum + ask_sum
        r['bid_sum'] = bid_sum
        r['ask_sum'] = ask_sum
        r['wei_diff'] = bid_sum - ask_sum
        r['wei_ratio'] = (r['wei_diff'] / total * 100) if total else None
    return rows


def fetch_wei_ratio(codes):
    """东财委比/委差（f191=委比%, f192=委差手数）—— 作为可选的补充校验。

    <b>坑</b>：<code>push2.eastmoney.com/api/qt/stock/get</code> 在高频请求下
    会直接断开连接（实测连续取几只后开始 RemoteDisconnected），
    所以<b>不把它作为主路径</b>，委比一律用五档自算。
    """
    out = {}
    for code in codes:
        u = EM_STOCK % (em_secid(code), 'f191,f192')
        try:
            r = requests.get(u, headers=H_EM, timeout=6)
            d = (r.json().get('data') or {})
            out[code] = dict(wei_ratio=d.get('f191'),
                             wei_diff=d.get('f192'))
        except Exception:
            out[code] = dict(wei_ratio=None, wei_diff=None)
    return out


def fetch_auction(code, pos=0, tries=3):
    """东财竞价明细（type=4 段 = 集合竞价的虚拟撮合轨迹）。

    <b>格式</b>：<code>时间,虚拟价,累计匹配量(手),成交额,类型</code>
    类型：4=集合竞价，1=买成交，2=卖成交。

    <b>坑</b>：第 3 字段是<b>累计匹配量</b>（单调变化），不是增量；
    第 4 字段在竞价期<b>恒为 0</b>（未实际成交），金额只能用「累计量 × 虚拟价」估算。

    <b>坑</b>：东财对高频请求会直接断开连接（RemoteDisconnected），
    并发抓全市场时必然触发，故<b>必须有重试 + 退避</b>，
    否则会把「被限流」误判成「该票没有竞价数据」。
    """
    u = EM_DETAILS % em_secid(code)
    data = None
    for i in range(tries):
        try:
            r = requests.get(u, headers=H_EM, timeout=20)
            data = (r.json().get('data') or {})
            break
        except Exception:
            if i < tries - 1:
                time.sleep(0.8 * (i + 1))
    if data is None:
        return [], None
    prev = data.get('prePrice')
    rows = []
    for x in (data.get('details') or []):
        p = x.split(',')
        if len(p) < 5:
            continue
        if p[4] != '4':
            continue
        try:
            rows.append(dict(time=p[0], price=float(p[1]),
                             cum_vol=float(p[2]), amount=float(p[3]),
                             kind=p[4]))
        except ValueError:
            continue
    return rows, prev


def parse_auction(rows, prev, name=''):
    """把竞价明细整理成可读的轨迹表。"""
    out = []
    for i, r in enumerate(rows):
        vol = r['cum_vol']
        price = r['price']
        prev_vol = rows[i - 1]['cum_vol'] if i else 0
        delta = vol - prev_vol
        out.append(dict(
            time=r['time'], price=price, cum_vol=vol, delta_vol=delta,
            # 竞价期成交额恒为 0，用「累计量 × 虚拟价」估算虚拟金额
            virtual_amount=vol * price * 100,
            chg=(price / prev - 1) * 100 if prev else None,
            kind=r.get('kind', '4'), name=name))
    return out


def render_depth(rows, wei):
    """盘口五档的文本表格。"""
    lines = []
    lines.append('%-4s %-8s %-10s %-6s %8s %8s %9s %7s %9s'
                 % ('#', '代码', '名称', '板块', '现价', '涨跌%', '额(亿)',
                    '换手%', '委比%'))
    for i, r in enumerate(rows, 1):
        w = wei.get(r['code'], {})
        wr = w.get('wei_ratio')
        lines.append('%-4d %-8s %-10s %-6s %8.2f %+8.2f %9.2f %7s %9s'
                     % (i, r['code'], (r['name'] or '')[:9], r['board'],
                        r['price'], (r['price'] / r['prev'] - 1) * 100
                        if r['prev'] else 0,
                        r['amount'], '%.2f' % r['turnover'] if r['turnover'] else '-',
                        '%.2f' % wr if wr is not None else '-'))
    lines.append('')
    lines.append('五档明细（挂单量单位：手）：')
    for i, r in enumerate(rows, 1):
        bid_sum = sum(v for _, v in r['bid'])
        ask_sum = sum(v for _, v in r['ask'])
        lines.append('%d. %s %s  现价 %.2f  委比 %s'
                     % (i, r['code'], r['name'], r['price'],
                        ('%.2f%%' % wei[r['code']]['wei_ratio'])
                        if r['code'] in wei and wei[r['code']]['wei_ratio'] is not None
                        else '-'))
        for k in range(4, -1, -1):
            lines.append('     买%d  %.2f  %8.0f' % (k + 1, r['bid'][k][0], r['bid'][k][1]))
        lines.append('     ---- 买盘合计 %8.0f 手 / 卖盘合计 %8.0f 手 ----'
                     % (bid_sum, ask_sum))
        for k in range(5):
            lines.append('     卖%d  %.2f  %8.0f' % (k + 1, r['ask'][k][0], r['ask'][k][1]))
    return '\n'.join(lines)


def main():
    ap = argparse.ArgumentParser(description='隔夜挂单 / 盘口五档 / 竞价明细')
    ap.add_argument('--mode', default='depth',
                    choices=['depth', 'auction'], help='depth=盘口五档，auction=竞价明细')
    ap.add_argument('--codes', default='', help='逗号分隔的代码；留空=全市场')
    ap.add_argument('--top', type=int, default=30, help='depth 模式输出条数')
    ap.add_argument('--sort', default='amount',
                    choices=['amount', 'turnover', 'wei', 'price'], help='排序口径')
    ap.add_argument('--csv', default='')
    args = ap.parse_args()

    t0 = time.time()
    meta = mr.load_meta()
    if args.codes:
        codes = [c.strip() for c in args.codes.split(',') if c.strip()]
    else:
        codes = sorted(meta.keys())

    if args.mode == 'depth':
        rows = calc_wei_ratio(fetch_depth(codes))
        # 委比用五档自算，可直接参与排序
        if args.sort == 'amount':
            rows.sort(key=lambda r: -r['amount'])
        elif args.sort == 'turnover':
            rows.sort(key=lambda r: -(r['turnover'] or 0))
        elif args.sort == 'wei':
            rows.sort(key=lambda r: -(r['wei_ratio'] if r['wei_ratio'] is not None else -999))
        else:
            rows.sort(key=lambda r: -r['price'])
        top = rows[:args.top]
        wei = {r['code']: dict(wei_ratio=r['wei_ratio'],
                               wei_diff=r['wei_diff']) for r in top}
        print('抓取 %d 只，耗时 %.1f 秒' % (len(rows), time.time() - t0))
        print()
        print(render_depth(top, wei))
        if args.csv:
            with open(args.csv, 'w', newline='', encoding='utf-8-sig') as f:
                w = csv.writer(f)
                w.writerow(DEPTH_FIELDS)
                for r in top:
                    row = [r['code'], r['name'], r['board'], '%.2f' % r['price'],
                           '%.2f' % r['prev'],
                           '%.2f' % ((r['price'] / r['prev'] - 1) * 100 if r['prev'] else 0),
                           '%.3f' % r['amount'], '%.0f' % r['vol'],
                           '%.2f' % r['turnover'] if r['turnover'] else '']
                    for pr, vo in r['bid']:
                        row += ['%.2f' % pr, '%.0f' % vo]
                    for pr, vo in r['ask']:
                        row += ['%.2f' % pr, '%.0f' % vo]
                    bsum = sum(v for _, v in r['bid'])
                    asum = sum(v for _, v in r['ask'])
                    row += ['%.2f' % r['wei_ratio'] if r['wei_ratio'] is not None else '',
                            '%.0f' % r['wei_diff'] if r['wei_diff'] is not None else '',
                            '%.0f' % bsum, '%.0f' % asum,
                            ('%.2f' % (bsum / asum)) if asum else '',
                            r['ts']]
                    w.writerow(row)
            print('\nCSV 已写入 %s' % args.csv)
        return 0

    # auction 模式
    for code in codes:
        rows, prev = fetch_auction(code)
        if not rows:
            print('%s：无竞价明细（可能非交易时段或该接口不返回）' % code)
            continue
        name = meta.get(code, '')
        prev_vol = None
        if h5py is not None:
            try:
                mkt = 'sh' if code.startswith(('60', '68')) else 'sz'
                with h5py.File('%s/%s_day.h5' % (mr.DATA, mkt), 'r') as f:
                    a = f['data'][mkt.upper() + code][:]
                    if len(a):
                        # <b>transCount 单位已是「手」</b>（实测 12-17：249879 手 × 5.45
                        # = 13.6 亿，与 transAmount 一致），不要再乘 100
                        prev_vol = float(a['transCount'][-1])
            except Exception:
                prev_vol = None
        tr = parse_auction(rows, prev, name)
        print('=' * 90)
        print('%s %s  昨收 %s  竞价记录 %d 条' % (code, name, prev, len(tr)))
        print('=' * 90)
        print('%-10s %9s %8s %14s %12s %12s %10s'
              % ('时间', '虚拟价', '涨跌%', '累计匹配量(手)', '增量(手)',
                 '虚拟金额(万)', '占昨量%'))
        for r in tr:
            print('%-10s %9.2f %+8.2f%% %14.0f %12.0f %12.0f %10s'
                  % (r['time'], r['price'], r['chg'] or 0, r['cum_vol'],
                     r['delta_vol'], r['virtual_amount'] / 1e4,
                     ('%.1f%%' % (r['cum_vol'] * 100 / prev_vol))
                      if prev_vol else '-'))
        if args.csv:
            with open(args.csv, 'w', newline='', encoding='utf-8-sig') as f:
                w = csv.writer(f)
                w.writerow(AUCTION_FIELDS)
                for r in tr:
                    w.writerow([code, name, r['time'], '%.2f' % r['price'],
                                '%.0f' % r['cum_vol'], '%.0f' % r['virtual_amount'],
                                r.get('kind', '4')])
            print('CSV 已写入 %s' % args.csv)
    return 0


if __name__ == '__main__':
    sys.exit(main())
