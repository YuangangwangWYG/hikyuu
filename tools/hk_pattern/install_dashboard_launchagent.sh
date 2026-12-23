#!/bin/bash
# 注册盘中监控看板的常驻服务（launchd LaunchAgent）
#
# 一个任务：
#   com.hikyuu.dashboard    盘中监控实时看板（HTTP，0.0.0.0:8877）
#
# 监听 0.0.0.0 意味着同网段的任何设备都能访问，故<b>强制要求账号密码</b>：
# 凭据文件 ~/.hikyuu/dashboard_auth.json（权限 600）里只存哈希不存明文，
# 服务端用 HTTP Basic Auth 校验，连续 5 次失败锁定该 IP 5 分钟。
#
# 用法：
#   bash tools/hk_pattern/install_dashboard_launchagent.sh
#   bash tools/hk_pattern/install_dashboard_launchagent.sh uninstall
#   bash tools/hk_pattern/install_dashboard_launchagent.sh rotate   # 换密码
set -e

BASE=/Users/whyszsy/hikyuu
P=$BASE/tools/hk_pattern
LOG=$BASE/monitor_snapshots
AGENTS=~/Library/LaunchAgents
LABEL=com.hikyuu.dashboard
PORT=8877
HOST=0.0.0.0
AUTH_FILE=$HOME/.hikyuu/dashboard_auth.json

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

# 换密码（会打印新密码）
if [ "$1" = "rotate" ]; then
  "$PY" -u "$P/monitor_dashboard.py" --init-auth --auth "$AUTH_FILE" \
    --user "${2:-hikyuu}"
  launchctl kickstart -k "gui/$(id -u)/$LABEL" 2>/dev/null || true
  echo "已重启服务"
  exit 0
fi

# 首次安装要先生成凭据（否则服务会拒绝以 0.0.0.0 启动）
# 凭据文件只存哈希，明文只在生成时打印一次 —— 故这里把它抓下来备用
USER_NAME=${1:-hikyuu}
PASSWORD_PLAIN=""
if [ ! -f "$AUTH_FILE" ]; then
  echo "首次安装：生成账号密码…"
  OUT=$("$PY" -u "$P/monitor_dashboard.py" --init-auth --auth "$AUTH_FILE" \
    --user "$USER_NAME")
  echo "$OUT"
  PASSWORD_PLAIN=$(echo "$OUT" | sed -n 's/^  密码：  //p')
  USER_NAME=$(echo "$OUT" | sed -n 's/^  用户名：//p')
  echo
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
        <string>$P/monitor_dashboard.py</string>
        <string>--host</string>
        <string>$HOST</string>
        <string>--port</string>
        <string>$PORT</string>
        <string>--auth</string>
        <string>$AUTH_FILE</string>
    </array>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PYTHONUNBUFFERED</key>
        <string>1</string>
    </dict>
    <key>WorkingDirectory</key>
    <string>$BASE</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>$LOG/dashboard.log</string>
    <key>StandardErrorPath</key>
    <string>$LOG/dashboard.err.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$AGENTS/$LABEL.plist"
sleep 3

# 取本机局域网 IP，供手机访问
LAN_IP=$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || echo '')

echo "已注册 $LABEL（监听 $HOST:$PORT，已启用账号密码）"
echo
echo "本机访问： http://127.0.0.1:$PORT"
if [ -n "$LAN_IP" ]; then
  echo "手机访问： http://$LAN_IP:$PORT"
  if [ -n "$PASSWORD_PLAIN" ]; then
    echo "  用户名： $USER_NAME"
    echo "  密码：   $PASSWORD_PLAIN"
    echo "  免弹框地址（登录一次后 7 天免密）："
    echo "    http://$LAN_IP:$PORT/?u=$USER_NAME&p=$PASSWORD_PLAIN"
  else
    echo "  浏览器会弹出登录框，输入账号密码即可"
    echo "  免弹框地址：http://$LAN_IP:$PORT/?u=用户名&p=密码"
  fi
else
  echo "  （未取到局域网 IP，请用 ifconfig 查看 en0 的地址）"
fi
echo "凭据文件： $AUTH_FILE（仅存哈希，权限 600）"
echo "换密码：   bash $P/install_dashboard_launchagent.sh rotate [用户名]"
echo "日志：     $LOG/dashboard.log"
echo
echo "查看状态： launchctl list | grep hikyuu.dashboard"
echo "停止：     launchctl bootout gui/$(id -u)/$LABEL"
