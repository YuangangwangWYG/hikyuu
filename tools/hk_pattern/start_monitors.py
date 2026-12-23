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
MONITORS = [
    ('monitor_realtime',
     ['monitor_realtime.py', '--interval', '15', '--notify',
      '--alert-turn-prog', '300', '--notify-daily-max', '30',
      '--push-dir', PUSH, '--alert-db', DB, '--session-only',
      '--csv-dir', os.path.join(MS, 'realtime'),
      '--html-dir', os.path.join(MS, 'realtime_html')],
     'realtime/realtime.log'),
    ('surge_5min_top',
     ['surge_5min_top.py', '--interval', '30', '--top', '20', '--notify',
      '--session-only', '--push-dir', PUSH,
      '--snapshot-dir', os.path.join(MS, 'surge')],
     'surge/surge.log'),
    ('turnover_ratio_top',
     ['turnover_ratio_top.py', '--interval', '300', '--top', '20', '--notify',
      '--session-only', '--push-dir', PUSH, '--alert-db', DB,
      '--csv-dir', os.path.join(MS, 'turnover'),
      '--html-dir', os.path.join(MS, 'turnover_html')],
     'turnover/turnover.log'),
    ('flow_inflow_top',
     ['flow_inflow_top.py', '--interval', '300', '--top', '20', '--notify',
      '--session-only', '--push-dir', PUSH, '--alert-db', DB,
      '--csv-dir', os.path.join(MS, 'flow'),
      '--html-dir', os.path.join(MS, 'flow_html')],
     'flow/flow.log'),
    ('vr_four_top',
     ['vr_four_top.py', '--mode', 'live', '--interval', '60', '--top', '20',
      '--min-hit', '2', '--notify', '--push-dir', PUSH, '--alert-db', DB,
      '--snapshot-dir', os.path.join(MS, 'vr_four')],
     'vr_four/vr_four.log'),
    ('sector_flow_top',
     ['sector_flow_top.py', '--boards', 'hy,gn,dy', '--interval', '60',
      '--top', '20', '--notify', '--session-only', '--push-dir', PUSH,
      '--alert-db', DB, '--snapshot-dir', os.path.join(MS, 'sector')],
     'sector/sector_flow.log'),
    ('alert_digest',
     ['alert_digest.py', '--interval', '300', '--notify', '--session-only',
      '--out-dir', os.path.join(MS, 'digest')],
     'digest/digest.log'),
]

# 常驻通知面板（不是 Python 监控，故单独登记）：
# 监控的推送正文较长，横幅只显示一两行，面板才能看到完整明细。
NOTIFY_APP = os.path.join(P, '_build/hk_notify/hk_notify.app/Contents/MacOS/hk_notify')


def kill_old():
    """停掉同名旧进程，避免同一份监控跑两份。"""
    for name, _, _ in MONITORS:
        subprocess.run(['pkill', '-f', 'tools/hk_pattern/' + name + '.py'],
                       check=False, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    # 通知面板
    subprocess.run(['pkill', '-f', 'hk_notify daemon'],
                   check=False, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
    # 等待其真正退出
    subprocess.run(['sleep', '2'], check=False)


def start_notify_panel():
    """启动常驻通知面板。

    面板进程负责把推送正文以大窗口展示（横幅只显示一两行，看不到明细）。
    未构建时跳过 —— 此时监控会降级回横幅方式，不会丢消息。
    """
    if not os.path.exists(NOTIFY_APP):
        print('通知面板未构建（跳过）: %s' % NOTIFY_APP)
        return None
    log_path = os.path.join(MS, 'notify_panel.log')
    log = open(log_path, 'a')
    p = subprocess.Popen([NOTIFY_APP, 'daemon'],
                         cwd=BASE, stdout=log, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    # 等面板写入 pid 文件，否则先启动的监控会误判 daemon 未运行而降级成横幅
    pid_file = '/tmp/hk_notify_inbox/daemon.pid'
    for _ in range(50):
        time.sleep(0.1)
        if os.path.exists(pid_file):
            break
    print('%-20s pid=%-6d log=%s' % ('notify_panel', p.pid, log_path), flush=True)
    return p


def main():
    for d in ('realtime', 'realtime_html', 'surge', 'turnover', 'turnover_html', 'flow',
              'flow_html', 'vr_four', 'vr_four_html', 'sector', 'digest',
              'push_logs'):
        os.makedirs(os.path.join(MS, d), exist_ok=True)

    kill_old()

    # 面板先起：监控一旦推送就要求有面板可用，否则会降级成只有一行的横幅
    panel = start_notify_panel()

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

    if panel is not None:
        procs.append(('notify_panel', panel))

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
            if name == 'notify_panel':
                np = start_notify_panel()
                if np is None:
                    continue
            else:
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
