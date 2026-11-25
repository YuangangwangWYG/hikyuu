# -*- coding: utf-8 -*-
"""盘中实时资金流监控：定时遍历全市场，输出主力净流入/流出 TOP 清单。

实测（2026-11-24）：
  - 全市场 6455 只，新浪分页接口并发 10 线程遍历耗时 0.68 秒（约 9500 只/秒）
  - 单轮遍历的瓶颈是网络往返，并发后已可支撑 10 秒级轮询

数据源自动降级：东方财富 clist（字段更全） → 新浪全市场快照（稳定）。

用法：
    # 单轮扫描，输出 TOP50 到控制台 + CSV
    python3 moneyflow_realtime.py --once --top 50

    # 盘中持续监控（每 30 秒一轮），输出到 CSV + HTML 快照
    python3 moneyflow_realtime.py --interval 30 --top 50 --out /tmp/flow

    # 只监控指定标的
    python3 moneyflow_realtime.py --codes 600863,300945 --interval 30

    # 输出到 HTML 报告
    python3 moneyflow_realtime.py --once --top 100 --html /Users/whyszsy/hikyuu/flow_report.html
"""
import argparse
import csv
import os
import sqlite3
import time
from datetime import datetime, time as dtime

import moneyflow as mf

BASE = os.path.dirname(os.path.abspath(__file__))
TPL = os.path.join(BASE, 'tpl_moneyflow.html')
STOCK_DB = '/Users/whyszsy/CodeBuddy/hikyuu-project/data/stock.db'

# A 股类：主板(1) + 创业板(8) + 科创板(9) + 北交所(11)
A_SHARE_TYPES = (1, 8, 9, 11)


def load_a_share_codes(db_path=STOCK_DB):
    """从本地 stock.db 读取 A 股代码白名单。

    用于排除 ETF / 债券 / 基金等非个股标的（它们不在 stock.db 中）。
    失败时返回 None（不做过滤）。
    """
    if not os.path.exists(db_path):
        return None
    try:
        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            'select code from Stock where type in (%s)' % ','.join(str(t) for t in A_SHARE_TYPES)
        ).fetchall()
        conn.close()
        return set(r[0] for r in rows)
    except Exception:
        return None


def ts():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def is_trading_time(now=None):
    """是否处于 A 股交易时段（含集合竞价与尾盘）。"""
    now = now or datetime.now()
    t = now.time()
    if now.weekday() >= 5:
        return False
    for a, b in ((dtime(9, 15), dtime(11, 30)), (dtime(13, 0), dtime(15, 0))):
        if a <= t <= b:
            return True
    return False


def board_of(code):
    if code.startswith(('30', '301')):
        return '创业板'
    if code.startswith('68'):
        return '科创板'
    if code.startswith(('43', '83', '87', '88', '92')):
        return '北交所'
    return '主板'


def limit_pct(code, name):
    if name and 'ST' in name.upper():
        return 5.0
    if code.startswith(('30', '301', '68')):
        return 20.0
    return 10.0


def scan_market(workers=10, top=50, whitelist=None, full=False):
    """扫描全市场资金流，返回 (rows, source, elapsed)。

    两种模式：
      - 默认（TOP 榜）：东财 clist 的流入榜 + 流出榜各一次请求，
        实测 0.3~2.2 秒即可拿到盘中实时的主力净额，且天然按净额排序。
      - full=True：东财 ulist.np 批量拉全量（并发 8 / 每批 100），
        实测 4.9~15 秒覆盖 5000+ 只，但受限于东财的请求速率上限
        （约 2500 只/分钟），需多轮补齐。

    whitelist 用于排除 ETF/债券/基金（非个股）。
    """
    t0 = time.time()
    source = 'eastmoney'
    try:
        if full:
            codes = sorted(whitelist) if whitelist else None
            rows, source = mf.get_full_market_flow(workers=workers, codes=codes)
        else:
            pz = min(100, max(top, 50))
            inflow_rows, outflow_rows = mf.get_top_flow_both(pz=pz)
            rows = inflow_rows + outflow_rows
            if not rows:
                rows, source = mf.get_full_market_flow(workers=workers)
    except Exception as e:
        print('[扫描异常] %s' % e)
        rows, source = ([], 'failed')
    el = time.time() - t0
    rows = [r for r in rows if r.get('code') and r.get('main_net') is not None]
    if whitelist:
        rows = [r for r in rows if r['code'] in whitelist]
    # 去重（流入榜与流出榜可能有重叠）
    seen = set()
    uniq = []
    for r in rows:
        if r['code'] in seen:
            continue
        seen.add(r['code'])
        r['board'] = board_of(r['code'])
        r['limit_pct'] = limit_pct(r['code'], r.get('name'))
        uniq.append(r)
    return (uniq, source, el)


def rank(rows, top=50):
    """按净额排序，取流入 TOP 与流出 TOP。"""
    inflow = sorted(rows, key=lambda x: x['main_net'] or 0, reverse=True)[:top]
    outflow = sorted(rows, key=lambda x: x['main_net'] or 0)[:top]
    return (inflow, outflow)


def write_csv(path, rows, extra=None):
    fields = ['时间', '代码', '名称', '板块', '现价', '涨跌幅%', '主力净额(万)', '主力净占比%',
              '超大单(万)', '大单(万)', '中单(万)', '小单(万)', '成交额(万)', '换手%', '涨停幅度%',
              '口径', '数据源']
    exists = os.path.exists(path)
    # CSV 为追加模式：若已有文件的表头与当前字段不一致（历史文件无「口径」列），
    # 追加会造成混列，故此时改用带时间戳的新文件。
    if exists:
        with open(path, encoding='utf-8-sig') as f:
            head = f.readline().strip().lstrip('\ufeff')
        if head and head != ','.join(fields):
            base = path[:-4] if path.endswith('.csv') else path
            path = '%s_%s.csv' % (base, datetime.now().strftime('%Y%m%d_%H%M%S'))
            exists = False
            print('表头与现有文件不一致，改为写入 %s' % path)
    f = open(path, 'a', newline='', encoding='utf-8-sig')
    w = csv.DictWriter(f, fieldnames=fields, restval='', extrasaction='ignore')
    if not exists:
        w.writeheader()
    for r in rows:
        w.writerow({
            '时间': ts(), '代码': r['code'], '名称': r.get('name'), '板块': r.get('board'),
            '现价': r.get('price'), '涨跌幅%': r.get('chg'),
            '主力净额(万)': round((r.get('main_net') or 0) / 1e4, 1),
            '主力净占比%': r.get('main_ratio'),
            '超大单(万)': round((r.get('xlarge_net') or 0) / 1e4, 1),
            '大单(万)': round((r.get('large_net') or 0) / 1e4, 1),
            '中单(万)': round((r.get('medium_net') or 0) / 1e4, 1),
            '小单(万)': round((r.get('small_net') or 0) / 1e4, 1),
            '成交额(万)': round((r.get('amount') or 0) / 1e4, 1),
            '换手%': r.get('turnover'), '涨停幅度%': r.get('limit_pct'),
            '口径': r.get('caliber'), '数据源': r.get('src'),
        })
    f.close()
    return path


def print_top(title, rows, n=15):
    print('\n=== %s ===' % title)
    print('%-3s %-7s %-9s %-6s %9s %8s %8s %9s %-8s' %
          ('#', '代码', '名称', '板块', '净额(万)', '净占比%', '涨跌%', '换手%', '口径'))
    for i, r in enumerate(rows[:n], 1):
        print('%-3d %-7s %-9s %-6s %+9.0f %8s %8s %9s %-8s' % (
            i, r['code'], (r.get('name') or '')[:9], r.get('board'),
            (r.get('main_net') or 0) / 1e4, r.get('main_ratio') or '-',
            r.get('chg'), r.get('turnover'), r.get('caliber') or '主力'))


def write_html(path, inflow, outflow, source, elapsed, total, snapshot_time):
    """输出 HTML 报告。"""
    if not os.path.exists(TPL):
        print('未找到模板 %s，跳过 HTML 输出' % TPL)
        return

    def row(r, idx):
        net = (r.get('main_net') or 0) / 1e4
        # 零值不加正负号；小额视为零，用中性色
        if abs(net) < 0.05:
            cls, net_txt = 'flat', '0'
        elif net > 0:
            cls, net_txt = 'pos', '+%.0f' % net
        else:
            cls, net_txt = 'neg', '%.0f' % net
        return ('<tr><td class="num">%d</td><td class="mono">%s</td><td>%s</td>'
                '<td class="tag">%s</td><td class="num">%s</td><td class="num %s">%s</td>'
                '<td class="num">%s</td><td class="num">%s</td><td class="num">%s</td>'
                '<td class="num">%s</td></tr>') % (
            idx, r['code'], (r.get('name') or ''), r.get('board'),
            r.get('price'), cls, net_txt, r.get('main_ratio'), r.get('chg'),
            r.get('turnover'), round((r.get('amount') or 0) / 1e4, 0))

    in_rows = ''.join(row(r, i) for i, r in enumerate(inflow, 1))
    out_rows = ''.join(row(r, i) for i, r in enumerate(outflow, 1))
    html = open(TPL, encoding='utf-8').read()
    realtime = '盘中实时' if source == 'eastmoney' else '非实时（东财限流，已回退新浪昨收快照）'
    rep = {
        'SNAPSHOT_TIME': snapshot_time,
        'SOURCE': source,
        'REALTIME': realtime,
        'TOTAL': '%d' % total,
        'ELAPSED': '%.2f' % elapsed,
        'RATE': '%d' % (total / elapsed if elapsed else 0),
        'IN_ROWS': in_rows,
        'OUT_ROWS': out_rows,
        'IN_N': str(len(inflow)),
        'OUT_N': str(len(outflow)),
        'BOARD_CNT': '',
    }
    from collections import Counter
    cnt = Counter(r.get('board') for r in inflow + outflow)
    rep['BOARD_CNT'] = ' ｜ '.join('%s %d' % (k, v) for k, v in cnt.most_common())
    for k, v in rep.items():
        html = html.replace('{{' + k + '}}', v)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 报告已写入 %s' % path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--codes', default='', help='只监控指定标的（逗号分隔）')
    ap.add_argument('--interval', type=int, default=0, help='轮询间隔秒数，0 表示只跑一轮')
    ap.add_argument('--top', type=int, default=50, help='输出 TOP N')
    ap.add_argument('--workers', type=int, default=10, help='并发线程数')
    ap.add_argument('--full', action='store_true',
                    help='全量模式：拉取全部 A 股的资金流（较慢，受东财速率上限约束）；'
                         '默认只取 TOP 榜（快，盘中实时）')
    ap.add_argument('--out', default='/Users/whyszsy/hikyuu/moneyflow_realtime.csv', help='CSV 输出前缀')
    ap.add_argument('--html', default='', help='HTML 报告输出路径')
    ap.add_argument('--once', action='store_true', help='只跑一轮')
    ap.add_argument('--no-trading-check', action='store_true', help='忽略交易时段检查')
    ap.add_argument('--multi', action='store_true',
                    help='使用多源融合（东财/雪球/同花顺/新浪），自动降级并标注口径')
    ap.add_argument('--primary', default='eastmoney',
                    help='多源融合的主源: eastmoney/xueqiu/ths/sina')
    args = ap.parse_args()

    if not args.once and args.interval <= 0:
        args.interval = 30
    csv_path = args.out if args.out.endswith('.csv') else args.out + '.csv'

    print('资金流实时监控 | 数据目录: %s' % csv_path)
    whitelist = load_a_share_codes()
    if whitelist:
        print('已加载本地 A 股白名单 %d 只（自动排除 ETF/债券/基金）' % len(whitelist))
    else:
        print('警告：未加载到本地 stock.db，将包含 ETF/债券等非个股标的')
    if not args.no_trading_check and not is_trading_time():
        print('提示：当前不在交易时段（09:15-11:30 / 13:00-15:00），'
              '数据为最近一个交易日的收盘快照。')

    try:
        while True:
            t0 = time.time()
            if args.multi:
                import moneyflow_multi as mm
                codes = [c.strip() for c in args.codes.split(',') if c.strip()] or None
                res = mm.get_market_flow_multi(codes=codes, primary=args.primary)
                rows = res['rows']
                source = res['source']
                total = len(rows)
                for r in rows:
                    r['limit_pct'] = limit_pct(r['code'], r.get('name'))
                    # 统一到既有字段：主力口径优先，缺失时退回全单口径并标注
                    r['main_net'] = r.get('net_main') if r.get('net_main') is not None \
                        else r.get('net_all')
                    r['main_ratio'] = r.get('net_ratio')
                    r['caliber'] = r.get('caliber')
                el = time.time() - t0
                args.multi_ok = res['realtime']
                if res.get('warning'):
                    print('\n[多源融合警告] %s' % res['warning'])
                print('[多源融合] 各源贡献: %s | 熔断状态: %s'
                      % (res['sources'], mm.get_source_status()))
            elif args.codes:
                codes = [c.strip() for c in args.codes.split(',') if c.strip()]
                snap = mf.get_sina_snapshot_all_fast(workers=args.workers)
                rows = [snap[c] for c in codes if c in snap]
                source = 'sina'
                for r in rows:
                    r['board'] = board_of(r['code'])
                    r['limit_pct'] = limit_pct(r['code'], r.get('name'))
                total = len(rows)
                el = time.time() - t0
            else:
                rows, source, _ = scan_market(workers=args.workers, top=args.top,
                                              whitelist=whitelist, full=args.full)
                total = len(rows)
                el = time.time() - t0

            if not rows:
                print('%s 本轮无数据，跳过' % ts())
            else:
                inflow, outflow = rank(rows, args.top)
                if args.multi:
                    # 多源模式：实时性由各源的实时性决定，与主源名无关
                    rt = '盘中实时' if args.multi_ok else '非盘中实时（已退化为昨收快照）'
                    print('\n%s 全市场 %d 只 | 源=%s（%s） | 耗时 %.2f 秒 (%d 只/秒)'
                          % (ts(), total, source, rt, el, int(total / el) if el else 0))
                elif source != 'eastmoney':
                    print('\n%s 全市场 %d 只 | 源=%s（非盘中实时！东财被限流，已回退新浪昨收快照）'
                          ' | 耗时 %.2f 秒' % (ts(), total, source, el))
                else:
                    print('\n%s 全市场 %d 只 | 源=%s（盘中实时） | 耗时 %.2f 秒 (%d 只/秒)' % (
                        ts(), total, source, el, int(total / el) if el else 0))
                print_top('主力净流入 TOP%d' % len(inflow), inflow)
                print_top('主力净流出 TOP%d' % len(outflow), outflow)
                csv_path = write_csv(csv_path, inflow + outflow)
                if args.html:
                    write_html(args.html, inflow, outflow, source, el, total, ts())
                # 涨停且主力大幅流入的异动（事前可识别的强势信号）
                hot = [r for r in inflow
                       if (r.get('chg') or 0) >= (r.get('limit_pct') or 10) - 0.5
                       and (r.get('main_ratio') or 0) > 3]
                if hot:
                    print('\n=== 涨停 + 主力净流入占比>3%% 的异动（%d 只）===' % len(hot))
                    for r in hot[:10]:
                        print('  %-7s %-9s %s%% 主力%+.0f万(%.1f%%) 换手%s' % (
                            r['code'], (r.get('name') or '')[:9], r.get('chg'),
                            (r.get('main_net') or 0) / 1e4, r.get('main_ratio'), r.get('turnover')))

            if args.once or args.interval <= 0:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print('\n已停止')


if __name__ == '__main__':
    main()
