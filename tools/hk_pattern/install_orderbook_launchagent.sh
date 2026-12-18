#!/bin/bash
# 注册盘口/竞价快照采集的定时任务（launchd LaunchAgent）
#
# 三个任务：
#   com.hikyuu.orderbook.depth    盘中五档快照（每 5 分钟）
#   com.hikyuu.orderbook.auction  集合竞价明细（09:15~09:30，每 30 秒）
#
# 用法：
#   bash tools/hk_pattern/install_orderbook_launchagent.sh
#   bash tools/hk_pattern/install_orderbook_launchagent.sh uninstall
set -e

BASE=/Users/whyszsy/hikyuu
P=$BASE/tools/hk_pattern
LOG=$BASE/monitor_snapshots/orderbook_logs
AGENTS=~/Library/LaunchAgents

# 必须用 Homebrew 的 python3：系统自带的 3.9 缺 h5py/requests
PY=$(command -v python3)
if [ -z "$PY" ]; then
  echo "找不到 python3，请先安装 Homebrew python"
  exit 1
fi
echo "使用解释器：$PY（$($PY -V 2>&1)）"

mkdir -p "$LOG" "$AGENTS"

if [ "$1" = "uninstall" ]; then
  for L in com.hikyuu.orderbook.depth com.hikyuu.orderbook.auction; do
    launchctl bootout "gui/$(id -u)/$L" 2>/dev/null || true
    rm -f "$AGENTS/$L.plist"
    echo "已卸载 $L"
  done
  exit 0
fi

make_plist() {
  local LABEL=$1 MODE=$2 INTERVAL=$3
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
        <string>$P/collect_orderbook.py</string>
        <string>--mode</string>
        <string>$MODE</string>
        <string>--interval</string>
        <string>$INTERVAL</string>
        <string>--workers</string>
        <string>4</string>
    </array>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PYTHONUNBUFFERED</key>
        <string>1</string>
        <key>HDF5_USE_FILE_LOCKING</key>
        <string>FALSE</string>
    </dict>
    <key>WorkingDirectory</key>
    <string>$BASE</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>$LOG/$LABEL.log</string>
    <key>StandardErrorPath</key>
    <string>$LOG/$LABEL.err.log</string>
</dict>
</plist>
EOF
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$AGENTS/$LABEL.plist"
  echo "已注册 $LABEL（$MODE，每 ${INTERVAL} 秒）"
}

make_plist com.hikyuu.orderbook.depth   depth   300
make_plist com.hikyuu.orderbook.auction auction 30

echo
echo "数据库：$BASE/monitor_snapshots/orderbook.db"
echo "日志：  $LOG"
echo
echo "查看状态：launchctl list | grep hikyuu.orderbook"
echo "查询撤单榜：python3 $P/orderbook_store.py --withdraw"
