# -*- coding: utf-8 -*-
"""异动清单汇总推送：每 5 分钟把五路监控的榜单汇成一份，推送给你。

<b>汇总的五路榜单</b>
  1. 全市场异动   monitor_realtime   放量+资金+涨幅同时满足（detect_alerts）
  2. 5分钟量占昨量 turnover_ratio_top 最近一根已完成 5min bar 量 ÷ 昨日全天量
  3. 资金流入     flow_inflow_top    全单净额 TOP N
  4. 量能四指标   vr_four_top        四指标各 TOP N，命中 ≥2 个
  5. 板块资金流   sector_flow_top    板块主力净流入/流出

<b>实现方式</b>：不自己取数，而是读各监控已落盘的时间戳快照 CSV——
各监控的数据源与刷新节奏各不相同（新浪快照 1.2 秒一轮、腾讯 7 秒一轮），
直接读快照能保证与各看板口径完全一致，且不会给数据源增加额外压力。
快照文件名带时间戳，取每个目录里最新的那一份即可。

<b>去重</b>：同一只股票会出现在多路榜单里（如 002432 九安医疗同时是全市场异动与
资金流入榜首），清单内按代码合并并标注它命中了哪几路，跨轮次则只推「新进榜」的，
避免每 5 分钟把同样的内容重复刷一遍。

用法：
    # 单轮
    python3 alert_digest.py --once

    # 每 5 分钟一轮
    python3 alert_digest.py --interval 300 --notify

    # 只看某几路
    python3 alert_digest.py --sources alerts,turnover,flow --interval 300
"""
import argparse
import csv
import glob
import os
import subprocess
import sys
import time
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import monitor_realtime as mr  # noqa: E402  （复用其交易时段判断）

SNAP_DIR = '/Users/whyszsy/hikyuu/monitor_snapshots'

# 行级颜色标记（与 hk_notify.swift 保持一致，渲染时会被去掉）：
# MARK_BLACK 该行强制黑色 —— 板块是背景信息，不随个股的新增一起变红
MARK_BLACK = '\u0001'
MARK_RED = '\u0002'

# 源 → (中文名, 快照文件名前缀, 每路取几行)
SOURCES = {
    'alerts': ('全市场异动', 'realtime/realtime_monitor', 12),
    'turnover': ('5分钟量占昨量', 'turnover/turnover_ratio_top', 10),
    'flow': ('资金流入', 'flow/flow_inflow_top', 10),
    'vr_four': ('量能四指标', 'vr_four/vr_four_top', 10),
    'sector': ('板块资金流', 'sector/sector_flow_top', 8),
}

# 各源在推送正文里的行格式：(字段取值方式)
SOURCE_ROWS = {
    'alerts': lambda r: '%-7s %-9s %-4s %+6.2f%%  换手%5.1f%%  量比%5.2f  净额%+8.0f万  额%6.2f亿' % (
        r.get('代码', ''), (r.get('名称') or '')[:8], r.get('板块', ''),
        _f(r.get('涨跌幅%')), _f(r.get('换手%')), _f(r.get('量比(分时口径)')),
        _f(r.get('全单净额(万)')), _f(r.get('成交额(亿)'))),
    'turnover': lambda r: '%-7s %-9s %-4s 占昨量%6.2f%%  5分钟%8.0f手  昨%9.0f手  %+6.2f%%' % (
        r.get('代码', ''), (r.get('名称') or '')[:8], r.get('板块', ''),
        _f(r.get('5分钟量占昨量%')), _f(r.get('5分钟量(手)')),
        _f(r.get('昨日全天量(手)')), _f(r.get('涨跌幅%'))),
    'flow': lambda r: '%-7s %-9s %-4s 净额%+9.0f万 占成交额%6.1f%%  超大单%+8.0f万  %+6.2f%%  %6.2f亿' % (
        r.get('代码', ''), (r.get('名称') or '')[:8], r.get('板块', ''),
        _f(r.get('全单净额(万)')), _f(r.get('净额占成交额%')),
        _f(r.get('超大单净额(万)')), _f(r.get('涨跌幅%')), _f(r.get('成交额(亿)'))),
    'vr_four': lambda r: '%-7s %-9s %-4s 命中%d 放量%6.2f 量占昨量%8.1f%% 换手%5.2f%% 进度%7.1f%%  %+6.2f%%' % (
        r.get('代码', ''), (r.get('名称') or '')[:8], r.get('板块', ''),
        int(_f(r.get('命中指标数'))), _f(r.get('放量倍数')), _f(r.get('量占昨量比%')),
        _f(r.get('换手率%')), _f(r.get('换手进度%')), _f(r.get('涨跌幅%'))),
    'sector': lambda r: '%-10s %-4s %+6.2f%%  成交额%8.1f亿  主力净流入%+8.2f亿  占成交额%6.2f%%' % (
        r.get('板块', ''), r.get('类别', '')[:2], _f(r.get('涨跌幅%')),
        _f(r.get('成交额(亿)')), _f(r.get('主力净流入(亿)')),
        _f(r.get('净流入占成交额%'))),
}

# 板块流榜单要区分流入/流出两段，单独处理
SECTOR_SPLIT = True


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def latest_snapshot(prefix):
    """取该源最新的一份时间戳快照 CSV。"""
    files = glob.glob(os.path.join(SNAP_DIR, prefix + '*.csv'))
    files = [f for f in files if 'rows_' not in os.path.basename(f)]
    if not files:
        return None, None
    latest = max(files, key=os.path.getmtime)
    return latest, datetime.fromtimestamp(os.path.getmtime(latest))


def read_csv(path):
    if not path or not os.path.exists(path):
        return []
    with open(path, encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def collect(sources):
    """读各源的最新快照，返回 [(源, 快照时间, 行列表)]。"""
    out = []
    for key in sources:
        label, prefix, limit = SOURCES[key]
        path, mtime = latest_snapshot(prefix)
        rows = read_csv(path)
        if not rows:
            print('  %s: 无快照' % label)
            continue
        if key == 'sector':
            # 板块流分「净流入」「净流出」两段，各自取 limit 条。
            # 不能拼在一起再截断——那样会把流出板块截进流入榜单里。
            rows = [r for r in rows if r.get('类别') == '行业板块']
            inflow = [r for r in rows if _f(r.get('主力净流入(亿)')) > 0][:limit]
            outflow = sorted([r for r in rows if _f(r.get('主力净流入(亿)')) < 0],
                             key=lambda r: _f(r.get('主力净流入(亿)')))[:limit]
            out.append((key, label, mtime, inflow + outflow))
            print('  %s: %d 行（快照 %s）'
                  % (label, len(inflow) + len(outflow),
                     mtime.strftime('%H:%M:%S') if mtime else '-'))
            continue
        out.append((key, label, mtime, rows[:limit]))
        print('  %s: %d 行（快照 %s）'
              % (label, len(rows[:limit]), mtime.strftime('%H:%M:%S') if mtime else '-'))
    return out


def build_text(collected, show_all=True):
    """生成推送正文。

    板块段落加「强制黑色」标记：板块是背景信息，不随个股的新增一起变红。
    """
    lines = []
    for key, label, mtime, rows in collected:
        lines.append('【%s】%s' % (label, mtime.strftime('%H:%M') if mtime else ''))
        if not rows:
            lines.append('  （无数据）')
            continue
        fmt = SOURCE_ROWS[key]
        if key == 'sector':
            # 分段标注，读者才知道哪几行是流入、哪几行是流出
            idx = 0
            cur = None
            for r in rows:
                s = '流入' if _f(r.get('主力净流入(亿)')) > 0 else '流出'
                if s != cur:
                    cur = s
                    lines.append(MARK_BLACK + '  ── 主力净%s ──' % s)
                idx += 1
                try:
                    lines.append(MARK_BLACK + '%2d. %s' % (idx, fmt(r)))
                except Exception:
                    pass
            lines.append('')
            continue
        for i, r in enumerate(rows, 1):
            try:
                lines.append('%2d. %s' % (i, fmt(r)))
            except Exception:
                pass
        lines.append('')
    return '\n'.join(lines)


def build_summary(collected):
    """一行摘要（用于 macOS 通知栏）。"""
    parts = []
    for key, label, mtime, rows in collected:
        if not rows:
            continue
        head = rows[0]
        if key == 'sector':
            parts.append('%s %s 净流入%.0f亿' % (
                label, head.get('板块', ''), _f(head.get('主力净流入(亿)'))))
        else:
            parts.append('%s %s' % (label, head.get('代码', '')))
    return ' | '.join(parts)


def merge_codes(collected):
    """跨源合并代码 → 命中了哪几路。"""
    hit = {}
    for key, label, mtime, rows in collected:
        for r in rows:
            code = r.get('代码')
            if not code:
                continue
            hit.setdefault(code, {'name': r.get('名称'), 'sources': []})
            hit[code]['sources'].append(label)
    return hit


def notify(title, subtitle, message):
    """macOS 通知栏（复用 monitor_realtime 的实现，优先走 hk_notify）。"""
    mr.notify(title, subtitle, message, group='异动汇总')


def show_dialog(title, message):
    """弹 macOS 对话框（承载完整清单）。

    用 Popen 异步执行，否则模态对话框会阻塞主循环（实测阻塞 30 秒超时），
    且下一轮再弹会堆叠多个窗口。
    """
    try:
        script = ('display dialog "%s" with title "%s" buttons {"好"} default button "好"'
                  % (message.replace('\\', '\\\\').replace('"', '\\"'),
                     title.replace('"', '\\"')))
        subprocess.Popen(['osascript', '-e', script],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    except Exception:
        pass


def write_digest(path, text):
    """把完整清单落盘（按时间戳命名）。"""
    try:
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
        return path
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser(description='异动清单汇总推送')
    ap.add_argument('--sources', default='alerts,turnover,flow,vr_four,sector',
                    help='要汇总的源，逗号分隔：alerts/turnover/flow/vr_four/sector')
    ap.add_argument('--interval', type=int, default=300, help='轮询间隔（秒）')
    ap.add_argument('--notify', action='store_true', help='推送（通知栏+对话框）')
    ap.add_argument('--once', action='store_true', help='只跑一轮')
    ap.add_argument('--dialog', action='store_true', help='弹对话框（默认只发通知栏）')
    ap.add_argument('--out-dir', default='', help='完整清单落盘目录（按时间戳命名）')
    ap.add_argument('--no-dedup', action='store_true', help='不做跨轮次去重')
    ap.add_argument('--session-only', action='store_true',
                    help='只在交易时段推送（休市时静默等待，与各路监控一致）')
    args = ap.parse_args()

    sources = [s.strip() for s in args.sources.split(',') if s.strip()]
    for s in sources:
        if s not in SOURCES:
            print('未知的源：%s（可选 %s）' % (s, ','.join(SOURCES)))
            return

    seen = set()
    idle_since = None   # 进入休市等待的时刻

    # 推送去重：榜单无变化时不重复推送（实测一天推了 186 次）
    sig_path = os.path.join(args.out_dir or '.', 'digest_push_signatures.json')
    pushed_sigs = mr.load_push_signatures(sig_path)
    sig_date = datetime.now().strftime('%Y%m%d')

    while True:
        # 交易时段守卫：休市期间快照已冻结，重复汇总只是重复推送同一份内容
        if args.session_only:
            state, wait = mr.session_status()
            if state not in ('am', 'pm'):
                if args.once:
                    print('%s 非交易时段（%s），单轮模式直接退出'
                          % (datetime.now().strftime('%H:%M:%S'), state))
                    break
                if idle_since is None:
                    idle_since = datetime.now()
                    print('%s %s，等待开盘（下一时段还有 %.0f 秒）' % (
                        idle_since.strftime('%H:%M:%S'),
                        {'pre': '盘前', 'lunch': '午间休市',
                         'closed': '已收盘', 'weekend': '非交易日'}[state],
                        wait))
                time.sleep(min(args.interval, max(1.0, wait)) if wait else args.interval)
                continue
            idle_since = None

        print('\n[%s] 汇总异动清单…' % datetime.now().strftime('%H:%M:%S'))
        collected = collect(sources)
        if not collected:
            print('  暂无可用快照')
            if args.once:
                break
            time.sleep(args.interval)
            continue

        text = build_text(collected)
        print('\n' + text)

        # 跨轮次去重：只把「新进榜」的代码放进推送正文
        now_codes = merge_codes(collected)
        fresh = {c: v for c, v in now_codes.items() if c not in seen}
        seen = set(now_codes.keys())
        if args.no_dedup:
            fresh = now_codes
        if fresh:
            lines = ['新进榜 %d 只：' % len(fresh)]
            for code, v in list(fresh.items())[:20]:
                lines.append('  %s %s ← %s' % (
                    code, v['name'] or '', '/'.join(v['sources'])))
            payload = '\n'.join(lines)
        else:
            payload = '榜单无新进榜标的（与上一轮相同）'

        if args.notify:
            summary = build_summary(collected)
            # 汇总推送去重：各路榜单都没变化时不再重复推送完整清单
            # （实测一天推了 186 次，内容几乎完全相同）
            sig = mr.push_signature([c for c, _ in sorted(now_codes.items())])
            today_str = datetime.now().strftime('%Y%m%d')
            if today_str != sig_date:
                pushed_sigs = set()
                sig_date = today_str
            if sig in pushed_sigs:
                print('榜单无变化，跳过推送')
            else:
                pushed_sigs.add(sig)
                mr.save_push_signatures(sig_path, pushed_sigs, today=sig_date)
                # 落盘/弹窗用无标记版本：控制字符会污染可读文本
                plain_text = text.replace(MARK_BLACK, '').replace(MARK_RED, '')
                if args.out_dir:
                    p = os.path.join(
                        args.out_dir,
                        'alert_digest_%s.txt'
                        % datetime.now().strftime('%Y%m%d_%H%M%S'))
                    write_digest(p, '%s\n\n%s' % (payload, plain_text))
                    print('完整清单已写入 %s' % p)
                # 面板正文给完整清单（摘要只够一行，看不到各路榜单）
                notify('异动清单 %d 路 · 新进 %d 只' % (len(collected), len(fresh)),
                       datetime.now().strftime('%H:%M:%S'),
                       '%s\n\n%s' % (summary, text))
                print('已推送通知：%s' % summary)
                if args.dialog:
                    show_dialog('异动清单 %s' % datetime.now().strftime('%H:%M:%S'),
                                '%s\n\n%s' % (payload, plain_text))
                    print('已弹对话框')

        if args.once:
            break
        time.sleep(args.interval)


if __name__ == '__main__':
    main()
