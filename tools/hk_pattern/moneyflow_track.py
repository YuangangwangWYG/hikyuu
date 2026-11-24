# -*- coding: utf-8 -*-
"""盘中资金流持续性追踪：多轮扫描，识别主力资金的持续流入/流出。

与 moneyflow_realtime.py 的区别：
  - moneyflow_realtime.py：单轮快照，看「此刻」谁在流入/流出
  - moneyflow_track.py：多轮对比，看「谁在持续吸筹/持续出货」

持续性比单轮排名更能识别真实意图：一次大额流入可能是对倒或被动成交，
而连续多轮同向放大则是主动建仓的信号。

用法：
    # 盘中跑 12 轮（每 30 秒一轮 = 6 分钟），输出持续流入/流出榜
    python3 moneyflow_track.py --rounds 12 --interval 30 --top 30

    # 快速验证（30 秒内跑完 5 轮）
    python3 moneyflow_track.py --rounds 5 --interval 5 --top 20
"""
import argparse
import csv
import os
import time
from collections import defaultdict

import moneyflow_realtime as mr

OUT_CSV = '/Users/whyszsy/hikyuu/moneyflow_track.csv'
OUT_HTML = '/Users/whyszsy/hikyuu/moneyflow_track.html'
TPL = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'tpl_moneyflow_track.html')


def run_rounds(rounds, interval, workers, whitelist, top, full=False):
    """跑多轮扫描，返回 (history, times)。history 为 list[dict[code] = row]。"""
    history = []
    times = []
    for i in range(rounds):
        t0 = time.time()
        try:
            rows, source, _ = mr.scan_market(workers=workers, top=top,
                                             whitelist=whitelist, full=full)
        except Exception as e:
            print('  [第 %d 轮异常] %s' % (i + 1, e))
            rows, source = [], 'failed'
        el = time.time() - t0
        snap = {r['code']: r for r in rows}
        history.append(snap)
        times.append((mr.ts(), el, len(rows), source))
        print('%s 第 %d/%d 轮: %d 只, %.2f 秒, 源=%s' % (
            times[-1][0], i + 1, rounds, len(rows), el, source))
        if i < rounds - 1:
            time.sleep(interval)
    return (history, times)


def analyze(history, top=30):
    """按多轮一致性排序，识别持续流入/流出。"""
    if len(history) < 2:
        return ([], [])

    # 每只标的的净流入轮次占比与净额变化
    stats = {}
    all_codes = set()
    for snap in history:
        all_codes |= set(snap.keys())

    for code in all_codes:
        nets = []
        for snap in history:
            r = snap.get(code)
            nets.append((r.get('main_net') or 0) if r else None)
        valid = [n for n in nets if n is not None]
        if len(valid) < 2:
            continue
        pos = sum(1 for n in valid if n > 0)
        neg = sum(1 for n in valid if n < 0)
        first, last = valid[0], valid[-1]
        stats[code] = {
            'code': code,
            'name': (history[0].get(code) or history[-1].get(code) or {}).get('name'),
            'board': (history[0].get(code) or history[-1].get(code) or {}).get('board'),
            'rounds': len(valid),
            'pos_rounds': pos,
            'neg_rounds': neg,
            'consistency': pos / len(valid) if valid else 0,
            'first_net': first,
            'last_net': last,
            'net_change': last - first,
            'net_sum': sum(valid),
            'net_max': max(valid),
            'net_min': min(valid),
            'chg': (history[-1].get(code) or {}).get('chg'),
            'price': (history[-1].get(code) or {}).get('price'),
            'turnover': (history[-1].get(code) or {}).get('turnover'),
            'main_ratio': (history[-1].get(code) or {}).get('main_ratio'),
            'amount': (history[-1].get(code) or {}).get('amount'),
        }

    # 判定阈值按「被观测到的轮次」计，而非总轮数：
    # 榜单每轮都在变动，某只票可能只出现在其中几轮；
    # 若按总轮数算门槛，会把只在几轮里出现、但方向一致的票全部误杀。
    # 规则：被观测轮次 ≥2，且其中同向占比 ≥80%，且累计净额同向。
    inflow = [s for s in stats.values()
              if s['rounds'] >= 2 and s['pos_rounds'] / s['rounds'] >= 0.8
              and s['net_sum'] > 0]
    inflow.sort(key=lambda s: (s['consistency'], s['net_sum']), reverse=True)

    outflow = [s for s in stats.values()
               if s['rounds'] >= 2 and s['neg_rounds'] / s['rounds'] >= 0.8
               and s['net_sum'] < 0]
    outflow.sort(key=lambda s: (s['neg_rounds'] / s['rounds'], -s['net_sum']), reverse=True)

    return (inflow[:top], outflow[:top])


def write_csv(path, inflow, outflow, rounds):
    fields = ['类型', '代码', '名称', '板块', '轮数', '净流入轮数', '一致性%',
              '首轮主力净额(万)', '末轮主力净额(万)', '净额变化(万)', '累计净额(万)',
              '最大(万)', '最小(万)', '现价', '涨跌幅%', '换手%', '主力净占比%']
    exists = os.path.exists(path)
    f = open(path, 'a', newline='', encoding='utf-8-sig')
    w = csv.DictWriter(f, fieldnames=fields, restval='', extrasaction='ignore')
    if not exists:
        w.writeheader()
    for tag, lst, direction in (('持续流入', inflow, 'pos'), ('持续流出', outflow, 'neg')):
        for s in lst:
            same = s['pos_rounds'] if direction == 'pos' else s['neg_rounds']
            w.writerow({
                '类型': tag, '代码': s['code'], '名称': s['name'], '板块': s['board'],
                '轮数': s['rounds'], '净流入轮数': s['pos_rounds'],
                '一致性%': round(same / s['rounds'] * 100, 1) if s['rounds'] else 0,
                '首轮主力净额(万)': round(s['first_net'] / 1e4, 1),
                '末轮主力净额(万)': round(s['last_net'] / 1e4, 1),
                '净额变化(万)': round(s['net_change'] / 1e4, 1),
                '累计净额(万)': round(s['net_sum'] / 1e4, 1),
                '最大(万)': round(s['net_max'] / 1e4, 1),
                '最小(万)': round(s['net_min'] / 1e4, 1),
                '现价': s['price'], '涨跌幅%': s['chg'], '换手%': s['turnover'],
                '主力净占比%': s['main_ratio'],
            })
    f.close()


def write_html(path, inflow, outflow, times):
    if not os.path.exists(TPL):
        print('未找到模板 %s，跳过 HTML 输出' % TPL)
        return

    def row(s, idx, tag):
        net = s['net_sum'] / 1e4
        change = s['net_change'] / 1e4
        cls = 'pos' if net > 0 else 'neg'
        # 变化量为 0 时用中性色，避免「+0」被染成涨跌色
        chg_cls = 'flat' if abs(change) < 0.5 else ('pos' if change > 0 else 'neg')
        # 一致性按各自方向统计：流入看净流入轮次，流出看净流出轮次
        same = s['pos_rounds'] if tag == 'in' else s['neg_rounds']
        return ('<tr><td class="num">%d</td><td class="mono">%s</td><td>%s</td>'
                '<td class="tag">%s</td><td class="num">%d/%d</td><td class="num">%.0f%%</td>'
                '<td class="num %s">%+.0f</td><td class="num %s">%+.0f</td>'
                '<td class="num">%s</td><td class="num">%s</td></tr>') % (
            idx, s['code'], s['name'] or '', s['board'] or '',
            same, s['rounds'], same / s['rounds'] * 100 if s['rounds'] else 0,
            cls, net, chg_cls, change, s['chg'], s['turnover'])

    html = open(TPL, encoding='utf-8').read()
    rep = {
        'ROUNDS': str(len(times)),
        'TIMES': ' ｜ '.join('%s（%d 只 / %.2f 秒）' % (t[0][11:], t[2], t[1]) for t in times),
        'IN_ROWS': ''.join(row(s, i, 'in') for i, s in enumerate(inflow, 1)),
        'OUT_ROWS': ''.join(row(s, i, 'out') for i, s in enumerate(outflow, 1)),
        'IN_N': str(len(inflow)),
        'OUT_N': str(len(outflow)),
        'GEN_TIME': time.strftime('%Y-%m-%d %H:%M:%S'),
    }
    for k, v in rep.items():
        html = html.replace('{{' + k + '}}', v)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(html)
    print('HTML 报告已写入 %s' % path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--rounds', type=int, default=10, help='扫描轮数')
    ap.add_argument('--interval', type=int, default=30, help='轮次间隔秒数')
    ap.add_argument('--top', type=int, default=30, help='输出 TOP N')
    ap.add_argument('--workers', type=int, default=10, help='并发线程数')
    ap.add_argument('--full', action='store_true',
                    help='全量模式：每轮拉取全部 A 股的资金流（慢）；'
                         '默认只取 TOP 榜（快，盘中实时）')
    ap.add_argument('--out', default=OUT_CSV)
    ap.add_argument('--html', default=OUT_HTML)
    args = ap.parse_args()

    whitelist = mr.load_a_share_codes()
    print('资金流持续性追踪 | %d 轮 x %d 秒 | 白名单 %s'
          % (args.rounds, args.interval, len(whitelist) if whitelist else '无'))

    history, times = run_rounds(args.rounds, args.interval, args.workers,
                                whitelist, args.top, full=args.full)
    inflow, outflow = analyze(history, args.top)
    print('\n=== 持续主力流入 TOP%d ===' % len(inflow))
    print('%-3s %-7s %-9s %-6s %7s %8s %12s %12s %8s' %
          ('#', '代码', '名称', '板块', '流入轮', '一致性', '累计(万)', '变化(万)', '涨跌%'))
    for i, s in enumerate(inflow, 1):
        print('%-3d %-7s %-9s %-6s %3d/%-3d %7.0f%% %+12.0f %+12.0f %8s' % (
            i, s['code'], (s['name'] or '')[:9], s['board'], s['pos_rounds'], s['rounds'],
            s['pos_rounds'] / s['rounds'] * 100, s['net_sum'] / 1e4, s['net_change'] / 1e4, s['chg']))

    print('\n=== 持续主力流出 TOP%d ===' % len(outflow))
    print('%-3s %-7s %-9s %-6s %7s %8s %12s %12s %8s' %
          ('#', '代码', '名称', '板块', '流出轮', '一致性', '累计(万)', '变化(万)', '涨跌%'))
    for i, s in enumerate(outflow, 1):
        print('%-3d %-7s %-9s %-6s %3d/%-3d %7.0f%% %+12.0f %+12.0f %8s' % (
            i, s['code'], (s['name'] or '')[:9], s['board'], s['neg_rounds'], s['rounds'],
            s['neg_rounds'] / s['rounds'] * 100, s['net_sum'] / 1e4, s['net_change'] / 1e4, s['chg']))

    write_csv(args.out, inflow, outflow, args.rounds)
    write_html(args.html, inflow, outflow, times)


if __name__ == '__main__':
    main()
