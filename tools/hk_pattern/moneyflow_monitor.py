# -*- coding: utf-8 -*-
"""资金流实时监控：盘中轮询指定标的的资金流入流出，输出到 CSV + 控制台。

用法：
    python3 moneyflow_monitor.py 600863 002242            # 监控指定标的
    python3 moneyflow_monitor.py --market 30              # 监控全市场主力净流入 TOP30
    python3 moneyflow_monitor.py 600863 --interval 60 --out /tmp/ff.csv
"""
import argparse
import csv
import os
import time
from datetime import datetime

import moneyflow as mf


def ts():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def fetch_flows(codes):
    """取一批标的的实时资金流：优先东财批量，失败回退新浪全市场快照。"""
    rows = mf.get_realtime_flow_batch(codes, tries=4)
    if rows and len(rows) >= min(1, len(codes)):
        got = {r['code']: r for r in rows}
        missing = [c for c in codes if c not in got]
        if missing:
            snap = mf.get_sina_snapshot_all(max_pages=70, num=100)
            for c in missing:
                if c in snap:
                    got[c] = snap[c]
        return [got[c] for c in codes if c in got]
    snap = mf.get_sina_snapshot_all(max_pages=70, num=100)
    return [snap[c] for c in codes if c in snap]


def monitor_stocks(codes, out_path, interval):
    fields = ['时间', '代码', '名称', '现价', '涨跌幅%', '主力净额(万)', '主力净占比%',
              '超大单(万)', '超大单占比%', '大单(万)', '大单占比%',
              '中单(万)', '中单占比%', '小单(万)', '小单占比%', '换手%']
    exists = os.path.exists(out_path)
    f = open(out_path, 'a', newline='', encoding='utf-8-sig')
    w = csv.DictWriter(f, fieldnames=fields, restval='', extrasaction='ignore')
    if not exists:
        w.writeheader()
        f.flush()
    print('监控 %d 只标的，间隔 %ds，输出 %s' % (len(codes), interval, out_path))
    try:
        while True:
            rows = fetch_flows(codes)
            for rt in rows:
                row = dict(时间=ts(), 代码=rt['code'], 名称=rt['name'],
                           **{'现价': rt['price'], '涨跌幅%': rt['chg'],
                              '主力净额(万)': round((rt['main_net'] or 0) / 1e4, 1),
                              '主力净占比%': rt['main_ratio'],
                              '超大单(万)': round((rt['xlarge_net'] or 0) / 1e4, 1),
                              '超大单占比%': rt['xlarge_ratio'],
                              '大单(万)': round((rt.get('large_net') or 0) / 1e4, 1),
                              '大单占比%': rt.get('large_ratio'),
                              '中单(万)': round((rt.get('medium_net') or 0) / 1e4, 1),
                              '中单占比%': rt.get('medium_ratio'),
                              '小单(万)': round((rt.get('small_net') or 0) / 1e4, 1),
                              '小单占比%': rt.get('small_ratio'),
                              '换手%': rt['turnover']})
                w.writerow(row)
                print('%s %s %-6s 价%-8s 涨%6s%% 主力%+9.1f万(%5s%%) 超大%+8.1f万 '
                      '换手%s' % (
                          row['时间'], row['代码'], row['名称'], row['现价'], row['涨跌幅%'],
                          row['主力净额(万)'], row['主力净占比%'], row['超大单(万)'], row['换手%']))
            f.flush()
            print('--- 本轮成功 %d/%d，%s 后继续 ---\n' % (len(rows), len(codes), interval))
            time.sleep(interval)
    except KeyboardInterrupt:
        print('\n已停止')
    finally:
        f.close()


def monitor_market(top, out_path, interval):
    fields = ['时间', '排名', '代码', '名称', '现价', '涨跌幅%', '主力净额(万)', '主力净占比%',
              '超大单(万)', '大单(万)', '中单(万)', '小单(万)', '换手%']
    exists = os.path.exists(out_path)
    f = open(out_path, 'a', newline='', encoding='utf-8-sig')
    w = csv.DictWriter(f, fieldnames=fields, restval='', extrasaction='ignore')
    if not exists:
        w.writeheader()
        f.flush()
    print('监控全市场主力净流入 TOP%d，间隔 %ds，输出 %s' % (top, interval, out_path))
    try:
        while True:
            rows = mf.get_market_flow(top)
            if not rows:
                # 东财限流时回退新浪全市场快照
                snap = mf.get_sina_snapshot_all(max_pages=70, num=100)
                rows = sorted(snap.values(),
                              key=lambda x: (x.get('main_net') or 0), reverse=True)[:top]
            for i, x in enumerate(rows, 1):
                w.writerow(dict(时间=ts(), 排名=i, 代码=x['code'], 名称=x['name'],
                                **{'现价': x['price'], '涨跌幅%': x['chg'],
                                   '主力净额(万)': round((x['main_net'] or 0) / 1e4, 1),
                                   '主力净占比%': x['main_ratio'],
                                   '超大单(万)': round((x.get('xlarge_net') or 0) / 1e4, 1),
                                   '大单(万)': round((x.get('large_net') or 0) / 1e4, 1),
                                   '中单(万)': round((x.get('medium_net') or 0) / 1e4, 1),
                                   '小单(万)': round((x.get('small_net') or 0) / 1e4, 1),
                                   '换手%': x['turnover']}))
            f.flush()
            print('%s 全市场主力净流入 TOP%d 已写入 %s' % (ts(), len(rows), out_path))
            for i, x in enumerate(rows[:10], 1):
                print('  %2d %-6s %-8s %+.0f万(%s%%) 涨%s%%' % (
                    i, x['code'], x['name'], x['main_net'] / 1e4,
                    x['main_ratio'], x['chg']))
            print('--- %ds 后继续 ---\n' % interval)
            time.sleep(interval)
    except KeyboardInterrupt:
        print('\n已停止')
    finally:
        f.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('codes', nargs='*', help='股票代码（不带前缀）')
    ap.add_argument('--market', type=int, default=0, help='改为监控全市场 TOP N')
    ap.add_argument('--interval', type=int, default=60, help='轮询间隔秒数')
    ap.add_argument('--out', default='/Users/whyszsy/hikyuu/moneyflow_monitor.csv')
    args = ap.parse_args()
    if args.market:
        monitor_market(args.market, args.out, args.interval)
    elif args.codes:
        monitor_stocks(args.codes, args.out, args.interval)
    else:
        ap.print_help()


if __name__ == '__main__':
    main()
