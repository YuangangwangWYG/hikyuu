# -*- coding: utf-8 -*-
"""导出全市场资金流入流出清单（CSV + HTML）。

与 moneyflow_realtime.py 的区别：
  - moneyflow_realtime.py：监控用，输出 TOP 榜的 HTML 摘要
  - export_moneyflow.py：导出用，输出**全市场**每只股票的完整资金流明细
    （含流入/流出排名、五档净额与占比、板块、涨跌停标记）

用法:
    # 导出全市场（推荐）
    python3 export_moneyflow.py --out /Users/whyszsy/hikyuu

    # 只导出 TOP N
    python3 export_moneyflow.py --top 100 --out /Users/whyszsy/hikyuu
"""
import argparse
import csv
import os
import time

import moneyflow_realtime as mr

BASE = os.path.dirname(os.path.abspath(__file__))
TPL = os.path.join(BASE, 'tpl_moneyflow_export.html')

FIELDS = ['排名', '代码', '名称', '板块', '现价', '涨跌幅%', '主力净额(万)', '主力净占比%',
          '超大单(万)', '超大单占比%', '大单(万)', '大单占比%',
          '中单(万)', '中单占比%', '小单(万)', '小单占比%',
          '成交额(万)', '换手%', '涨停幅度%', '是否涨停', '快照时间', '数据源']


def build_rows(rows, snapshot_time, source):
    """按主力净额排序，生成带排名与标记的行。"""
    nz = [r for r in rows if r.get('main_net') is not None]
    nz.sort(key=lambda x: x['main_net'], reverse=True)
    out = []
    for i, r in enumerate(nz, 1):
        chg = r.get('chg')
        lp = r.get('limit_pct') or 10
        is_zt = '是' if (chg is not None and chg >= lp - 0.5) else ''
        main = r.get('main_net') or 0
        ratio = r.get('main_ratio')
        # ulist 接口不返回成交额(f6)，用恒等式反推：成交额 = 主力净额 / 主力占比
        amount = r.get('amount')
        if not amount and ratio:
            amount = abs(main / (ratio / 100.0))
        out.append({
            '排名': i, '代码': r['code'], '名称': r.get('name'), '板块': r.get('board'),
            '现价': r.get('price'), '涨跌幅%': chg,
            '主力净额(万)': round(main / 1e4, 1),
            '主力净占比%': ratio,
            '超大单(万)': round((r.get('xlarge_net') or 0) / 1e4, 1),
            '超大单占比%': r.get('xlarge_ratio'),
            '大单(万)': round((r.get('large_net') or 0) / 1e4, 1),
            '大单占比%': r.get('large_ratio'),
            '中单(万)': round((r.get('medium_net') or 0) / 1e4, 1),
            '中单占比%': r.get('medium_ratio'),
            '小单(万)': round((r.get('small_net') or 0) / 1e4, 1),
            '小单占比%': r.get('small_ratio'),
            '成交额(万)': round((amount or 0) / 1e4, 1),
            '换手%': r.get('turnover'), '涨停幅度%': lp, '是否涨停': is_zt,
            '快照时间': snapshot_time, '数据源': source,
        })
    return out


def write_csv(path, rows):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, restval='', extrasaction='ignore')
        w.writeheader()
        for r in rows:
            w.writerow(r)


def split_by_direction(rows):
    """按资金流向拆成流入榜与流出榜，各自按净额排序并重新编号。"""
    inflow = [r for r in rows if r['主力净额(万)'] > 0]
    outflow = [r for r in rows if r['主力净额(万)'] < 0]
    inflow.sort(key=lambda x: -x['主力净额(万)'])
    outflow.sort(key=lambda x: x['主力净额(万)'])
    for i, r in enumerate(inflow, 1):
        r['排名'] = i
    for i, r in enumerate(outflow, 1):
        r['排名'] = i
    return (inflow, outflow)


def write_html(path, rows, source, elapsed, snapshot_time, realtime):
    if not os.path.exists(TPL):
        print('未找到模板 %s，跳过 HTML 输出' % TPL)
        return

    def tr(r):
        net = r['主力净额(万)']
        # 零值不加正负号；小额（绝对值 < 0.05 万）视为零
        if abs(net) < 0.05:
            cls, net_txt = 'flat', '0.0'
        elif net > 0:
            cls, net_txt = 'pos', '+%.1f' % net
        else:
            cls, net_txt = 'neg', '%.1f' % net
        zt = ('<span class="zt">涨停</span>' if r['是否涨停'] == '是' else '')
        return ('<tr><td class="num">%d</td><td class="mono">%s</td><td>%s%s</td>'
                '<td class="tag">%s</td><td class="num">%s</td><td class="num">%s</td>'
                '<td class="num %s">%s</td><td class="num">%s</td>'
                '<td class="num">%s</td><td class="num">%s</td><td class="num">%s</td>'
                '<td class="num">%s</td><td class="num">%s</td><td class="num">%s</td>'
                '</tr>') % (
            r['排名'], r['代码'], r['名称'] or '', zt, r['板块'],
            r['现价'], r['涨跌幅%'], cls, net_txt, r['主力净占比%'],
            r['超大单(万)'], r['大单(万)'], r['中单(万)'], r['小单(万)'],
            r['成交额(万)'], r['换手%'])

    body = ''.join(tr(r) for r in rows)
    inflow_n = sum(1 for r in rows if r['主力净额(万)'] > 0)
    outflow_n = sum(1 for r in rows if r['主力净额(万)'] < 0)
    zt_n = sum(1 for r in rows if r['是否涨停'] == '是')

    html = open(TPL, encoding='utf-8').read()
    rep = {
        'SNAPSHOT_TIME': snapshot_time,
        'SOURCE': source,
        'REALTIME': realtime,
        'TOTAL': str(len(rows)),
        'ELAPSED': '%.2f' % elapsed,
        'IN_N': str(inflow_n),
        'OUT_N': str(outflow_n),
        'ZT_N': str(zt_n),
        'ROWS': body,
    }
    for k, v in rep.items():
        html = html.replace('{{' + k + '}}', v)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='/Users/whyszsy/hikyuu', help='输出目录')
    ap.add_argument('--top', type=int, default=0, help='只导出 TOP N（0 = 全量）')
    ap.add_argument('--workers', type=int, default=10)
    ap.add_argument('--prefix', default='moneyflow_full', help='输出文件名前缀')
    args = ap.parse_args()

    whitelist = mr.load_a_share_codes()
    print('A 股白名单 %s 只' % (len(whitelist) if whitelist else '未加载'))

    t0 = time.time()
    rows, source, _ = mr.scan_market(workers=args.workers, top=100,
                                     whitelist=whitelist, full=True)
    el = time.time() - t0
    snapshot_time = mr.ts()
    realtime = '盘中实时' if source == 'eastmoney' else '非实时（东财限流，已回退新浪昨收快照）'

    if not rows:
        print('未取到数据')
        return

    built = build_rows(rows, snapshot_time, source)
    if args.top:
        built = built[:args.top]

    csv_path = os.path.join(args.out, args.prefix + '.csv')
    html_path = os.path.join(args.out, args.prefix + '.html')
    write_csv(csv_path, built)
    write_html(html_path, built, source, el, snapshot_time, realtime)

    # 拆分流入/流出两个独立清单，便于分别使用
    inflow, outflow = split_by_direction(built)
    in_csv = os.path.join(args.out, args.prefix + '_inflow.csv')
    out_csv = os.path.join(args.out, args.prefix + '_outflow.csv')
    write_csv(in_csv, inflow)
    write_csv(out_csv, outflow)

    print('%s 全市场 %d 只 | 源=%s | %s | 耗时 %.2f 秒' % (
        snapshot_time, len(built), source, realtime, el))
    print('  净流入 %d 只 / 净流出 %d 只 / 涨停 %d 只' % (
        len(inflow), len(outflow),
        sum(1 for r in built if r['是否涨停'] == '是')))
    print('  全量 CSV : %s' % csv_path)
    print('  流入 CSV : %s' % in_csv)
    print('  流出 CSV : %s' % out_csv)
    print('  HTML     : %s' % html_path)


if __name__ == '__main__':
    main()
