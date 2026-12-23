#!/bin/bash
# 注册缠论背驰监控的定时任务（launchd LaunchAgent）
#
# 用法：
#   bash tools/hk_pattern/install_chanlun_launchagent.sh
#   bash tools/hk_pattern/install_chanlun_launchagent.sh uninstall
set -e

BASE=/Users/whyszsy/hikyuu
P=$BASE/tools/hk_pattern
LOG=$BASE/monitor_snapshots/chanlun_logs
AGENTS=~/Library/LaunchAgents
LABEL=com.hikyuu.chanlun

# 必须用 Homebrew 的 python3：系统自带的 3.9 缺 h5py/requests
PY=$(command -v python3)
if [ -z "$PY" ]; then
  echo "找不到 python3，请先安装 Homebrew python"
  exit 1
fi
echo "使用解释器：$PY（$($PY -V 2>&1)）"

mkdir -p "$LOG" "$AGENTS"

if [ "$1" = "uninstall" ]; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$AGENTS/$LABEL.plist"
  echo "已卸载 $LABEL"
  exit 0
fi

cat > "$AGENTS/$LABEL.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$PY</string>
        <string>-u</string>
        <string>$P/chanlun_monitor.py</string>
        <string>serve</string>
        <string>--interval</string>
        <string>300</string>
        <string>--periods</string>
        <string>5m,15m,m30,m60,day</string>
        <string>--no-notify</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$BASE</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PYTHONUNBUFFERED</key>
        <string>1</string>
        <key>HDF5_USE_FILE_LOCKING</key>
        <string>FALSE</string>
    </dict>
    <key>StandardOutPath</key>
    <string>$LOG/$LABEL.log</string>
    <key>StandardErrorPath</key>
    <string>$LOG/$LABEL.err.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$AGENTS/$LABEL.plist"
echo "已注册 $LABEL（每 300 秒一轮，5m/15m/m30/m60/day 五周期）"
echo "提醒只在网页上看（--no-notify），不弹 macOS 通知"
echo
echo "数据库：$BASE/monitor_snapshots/chanlun.db"
echo "日志：  $LOG"
echo
echo "查看状态：launchctl list | grep hikyuu.chanlun"
echo "手动扫描：python3 $P/chanlun_monitor.py scan"
echo "单只详情：python3 $P/chanlun_monitor.py watch 300050"
