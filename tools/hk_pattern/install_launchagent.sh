#!/bin/bash
# 注册盘中实时监控的开机自启（launchd LaunchAgent）
#
# 用法：bash tools/hk_pattern/install_launchagent.sh
# 卸载：bash tools/hk_pattern/install_launchagent.sh uninstall

LABEL=com.hikyuu.monitors
PLIST=~/Library/LaunchAgents/$LABEL.plist
SCRIPT=/Users/whyszsy/hikyuu/tools/hk_pattern/start_monitors.py

# 必须用 Homebrew 的 python3（3.14）：系统自带的 /usr/bin/python3 是 3.9，
# 装不上 requests 等依赖，监控脚本一启动就 ImportError。
PY=$(command -v python3)
if [ -z "$PY" ]; then
  echo "找不到 python3，请先安装 Homebrew python"
  exit 1
fi
echo "使用解释器：$PY（$($PY -V 2>&1)）"

if [ "$1" = "uninstall" ]; then
  launchctl bootout gui/$(id -u)/$LABEL 2>/dev/null
  rm -f "$PLIST"
  echo "已卸载 $LABEL"
  exit 0
fi

mkdir -p ~/Library/LaunchAgents

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string>
    <string>$SCRIPT</string>
    <string>--supervise</string>
  </array>
  <key>WorkingDirectory</key>
  <string>/Users/whyszsy/hikyuu</string>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <false/>
  <!-- 启动脚本以 --supervise 常驻，launchd 的 job 不退出就不会清理子进程组；
       AbandonProcessGroup 再兜一层，防止 job 异常退出时误杀监控进程 -->
  <key>AbandonProcessGroup</key>
  <true/>
  <key>StandardOutPath</key>
  <string>/Users/whyszsy/hikyuu/monitor_snapshots/launchagent.out.log</string>
  <key>StandardErrorPath</key>
  <string>/Users/whyszsy/hikyuu/monitor_snapshots/launchagent.err.log</string>
</dict>
</plist>
EOF

launchctl bootout gui/$(id -u)/$LABEL 2>/dev/null
launchctl bootstrap gui/$(id -u) "$PLIST" && echo "已注册并启动 $LABEL" || echo "注册失败：$PLIST"
echo "查看状态：launchctl list | grep $LABEL"
echo "卸载：bash $0 uninstall"
