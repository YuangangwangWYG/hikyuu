# -*- coding: utf-8 -*-
"""启动全部盘中实时监控进程（五路监控 + 汇总推送）。

用 subprocess 的 start_new_session 让子进程脱离当前会话，
这样在终端关闭或调用方退出后进程仍存活（实测用 nohup 启动的版本会被一并杀掉）。

用法：
    python3 tools/hk_pattern/start_monitors.py              # 启动后退出
    python3 tools/hk_pattern/start_monitors.py --supervise  # 启动并常驻监督（launchd 用）
"""
import os
import subprocess
import sys
import time
from datetime import datetime

BASE = '/Users/whyszsy/hikyuu'
P = os.path.join(BASE, 'tools/hk_pattern')
MS = os.path.join(BASE, 'monitor_snapshots')
DB = os.path.join(MS, 'alerts.db')
PUSH = os.path.join(MS, 'push_logs')

# 必须用绝对路径：launchd 启动的进程 PATH 不含 Homebrew，
# 子进程里的 "python3" 会解析到系统 3.9（缺 h5py/requests），一启动就崩。
PYTHON = sys.executable or '/opt/homebrew/bin/python3'

# 进程名 → (参数, 日志相对路径)
#
# <b>不带 --notify</b>：所有提醒都改到网页上看（http://<本机IP>:8877/），
# 不再弹 macOS 通知栏与对话框。常驻通知面板也不启动了 ——
# 它只是为了展示推送正文，网页上已有同样的内容且更完整。
MONITORS = [
    ('monitor_realtime',
     ['monitor_realtime.py', '--interval', '15',
      '--alert-turn-prog', '300',
      '--push-dir', PUSH, '--alert-db', DB, '--session-only',
      '--csv-dir', os.path.join(MS, 'realtime'),
      '--html-dir', os.path.join(MS, 'realtime_html')],
     'realtime/realtime.log'),
    ('surge_5min_top',
     ['surge_5min_top.py', '--interval', '30', '--top', '20',
      '--session-only', '--push-dir', PUSH,
      '--snapshot-dir', os.path.join(MS, 'surge')],
     'surge/surge.log'),
    ('turnover_ratio_top',
     ['turnover_ratio_top.py', '--interval', '300', '--top', '20',
      '--session-only', '--push-dir', PUSH, '--alert-db', DB,
      '--csv-dir', os.path.join(MS, 'turnover'),
      '--html-dir', os.path.join(MS, 'turnover_html')],
     'turnover/turnover.log'),
    ('flow_inflow_top',
     ['flow_inflow_top.py', '--interval', '300', '--top', '20',
      '--session-only', '--push-dir', PUSH, '--alert-db', DB,
      '--csv-dir', os.path.join(MS, 'flow'),
      '--html-dir', os.path.join(MS, 'flow_html')],
     'flow/flow.log'),
    ('vr_four_top',
     ['vr_four_top.py', '--mode', 'live', '--interval', '60', '--top', '20',
      '--min-hit', '2', '--push-dir', PUSH, '--alert-db', DB,
      '--snapshot-dir', os.path.join(MS, 'vr_four')],
     'vr_four/vr_four.log'),
    ('sector_flow_top',
     ['sector_flow_top.py', '--boards', 'hy,gn,dy', '--interval', '60',
      '--top', '20', '--session-only', '--push-dir', PUSH,
      '--alert-db', DB, '--snapshot-dir', os.path.join(MS, 'sector')],
     'sector/sector_flow.log'),
    ('alert_digest',
     ['alert_digest.py', '--interval', '300', '--session-only',
      '--out-dir', os.path.join(MS, 'digest')],
     'digest/digest.log'),
    # 涨停炸板：基于日线，收盘后数据才到，故每 10 分钟探一次，
    # 数据日期变了才落库（模块内部有守卫）
    ('zb_limitup_monitor',
     ['zb_limitup_monitor.py', '--interval', '600', '--top', '50',
      '--board-db', os.path.join(MS, 'boards.db'),
      '--snapshot-dir', os.path.join(MS, 'zb')],
     'zb/zb.log'),
]

# 常驻通知面板已停用：所有提醒改到网页上看，不再弹 macOS 通知。
# 保留这个常量是为了能一键把旧的 panel 进程清掉。
NOTIFY_APP = os.path.join(P, '_build/hk_notify/hk_notify.app/Contents/MacOS/hk_notify')


def kill_old():
    """停掉同名旧进程，避免同一份监控跑两份。"""
    for name, _, _ in MONITORS:
        subprocess.run(['pkill', '-f', 'tools/hk_pattern/' + name + '.py'],
                       check=False, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    # 通知面板（已停用，这里清掉可能残留的旧进程）
    subprocess.run(['pkill', '-f', 'hk_notify daemon'],
                   check=False, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
    # 等待其真正退出
    subprocess.run(['sleep', '2'], check=False)


def main():
    for d in ('realtime', 'realtime_html', 'surge', 'turnover', 'turnover_html', 'flow',
              'flow_html', 'vr_four', 'vr_four_html', 'sector', 'digest',
              'zb', 'push_logs'):
        os.makedirs(os.path.join(MS, d), exist_ok=True)

    kill_old()

    procs = []
    for name, args, log_rel in MONITORS:
        log_path = os.path.join(MS, log_rel)
        log = open(log_path, 'a')
        p = subprocess.Popen(
            [PYTHON, '-u', os.path.join(P, args[0])] + args[1:],
            cwd=BASE, stdout=log, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, start_new_session=True)
        print('%-20s pid=%-6d log=%s' % (name, p.pid, log_path), flush=True)
        procs.append((name, p))

    print()
    print('已启动 %d 个进程。' % len(procs))
    print('查看状态：ps -ww -eo pid=,etime=,command= | grep hk_pattern')
    print('停止全部：pkill -f tools/hk_pattern/')
    return procs


def supervise(procs):
    """常驻监督：任一监控进程退出即重启它。

    作为 launchd 的常驻主体时，launchd 不会清理子进程组；
    若作为一次性脚本运行，加 --supervise 常驻也可避免调用方退出后进程被杀。
    """
    while True:
        for i, (name, p) in enumerate(list(procs)):
            rc = p.poll()
            if rc is None:
                continue
            print('[%s] %s 意外退出(rc=%s)，3 秒后重启'
                  % (datetime.now().strftime('%H:%M:%S'), name, rc),
                  flush=True)
            time.sleep(3)
            args = next(a for n, a, _ in MONITORS if n == name)
            log_rel = next(l for n, _, l in MONITORS if n == name)
            log = open(os.path.join(MS, log_rel), 'a')
            np = subprocess.Popen(
                [PYTHON, '-u', os.path.join(P, args[0])] + args[1:],
                cwd=BASE, stdout=log, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, start_new_session=True)
            print('  → 重启 %s pid=%d' % (name, np.pid), flush=True)
            procs[i] = (name, np)
        time.sleep(10)


if __name__ == '__main__':
    procs = main()
    if '--supervise' in sys.argv:
        try:
            supervise(procs)
        except KeyboardInterrupt:
            print('已停止')
    sys.exit(0)
