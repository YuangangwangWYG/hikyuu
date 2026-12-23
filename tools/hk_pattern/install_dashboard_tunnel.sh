#!/bin/bash
# 让手机在「不在同一个 Wi-Fi」时也能访问盘中监控看板。
#
# <b>为什么需要隧道</b>
# 本机在 CGNAT 后面：内网地址 7.249.83.189（网关 7.249.83.1），
# 出口公网地址 139.159.170.78 属于华为云/联通的 NAT 出口。
# 该出口没有放行 8877 端口（实测 4 个海外探测节点全部连接超时），
# 所以「用公网 IP 直接访问」这条路走不通 —— 必须由客户端主动向外建立隧道。
#
# <b>三种方案</b>
#   1. Tailscale（推荐）：手机与本机进同一个 mesh 网络，
#      用本机的 Tailscale IP 直接访问。不需要任何公网服务器，
#      也不需要端口转发（NAT 后面正是 Tailscale 的典型场景）。
#   2. cloudflared 命名隧道：需要一个 Cloudflare 账号 + 域名，
#      隧道地址固定，适合长期使用。
#   3. frp：需要一台公网 frps 服务端（本机已装 frpc/frps 二进制）。
#
# <b>安全提醒</b>：三种方案都是把盘口数据暴露到公网，
# 故看板自身的账号密码<b>必须保留</b>，不能关掉认证。
#
# 用法：
#   bash tools/hk_pattern/install_dashboard_tunnel.sh status     # 查看现状
#   bash tools/hk_pattern/install_dashboard_tunnel.sh tailscale  # 装并启用 Tailscale
#   bash tools/hk_pattern/install_dashboard_tunnel.sh cloudflare # 配置 cloudflared 命名隧道
#   bash tools/hk_pattern/install_dashboard_tunnel.sh frp        # 配置 frpc
set -e

BASE=/Users/whyszsy/hikyuu
P=$BASE/tools/hk_pattern
LOG=$BASE/monitor_snapshots
AGENTS=~/Library/LaunchAgents
PORT=8877
LABEL=com.hikyuu.dashboard.tunnel

show_status() {
  echo "=== 看板服务 ==="
  if lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1; then
    lsof -nP -iTCP:$PORT -sTCP:LISTEN 2>/dev/null | tail -1
  else
    echo "  未监听 $PORT（先跑 install_dashboard_launchagent.sh）"
  fi
  LAN_IP=$(ipconfig getifaddr en0 2>/dev/null || echo '')
  echo "  局域网地址： ${LAN_IP:-无}（同一 Wi-Fi 可直接访问）"

  echo
  echo "=== 隧道 ==="
  if pgrep -x cloudflared >/dev/null 2>&1; then
    echo "  cloudflared：运行中"
    pgrep -x cloudflared | head -1 | while read p; do
      ps -ww -o command= -p "$p" | head -1
    done
  else
    echo "  cloudflared：未运行"
  fi
  if pgrep -f 'frpc ' >/dev/null 2>&1; then
    echo "  frpc：运行中"
  else
    echo "  frpc：未运行"
  fi
  if command -v tailscale >/dev/null 2>&1; then
    if pgrep -x tailscaled >/dev/null 2>&1; then
      echo "  tailscale：运行中"
      tailscale ip -4 2>/dev/null | sed 's/^/    本机 Tailscale IP: /'
    else
      echo "  tailscale：已安装但未运行"
    fi
  else
    echo "  tailscale：未安装"
  fi

  echo
  echo "=== 公网可达性 ==="
  PUB=$(curl -s --max-time 8 https://ifconfig.me/ip 2>/dev/null || echo '')
  if [ -n "$PUB" ]; then
    echo "  出口公网 IP： $PUB"
    if nc -z -w 3 "$PUB" $PORT >/dev/null 2>&1; then
      echo "  公网 $PUB:$PORT 可达（直连可用，无需隧道）"
    else
      echo "  公网 $PUB:$PORT 不可达 —— 在 NAT 后面，必须用隧道"
    fi
  else
    echo "  取不到出口公网 IP"
  fi
}

case "${1:-status}" in
  status)
    show_status
    ;;

  tailscale)
    if ! command -v tailscale >/dev/null 2>&1; then
      echo "安装 Tailscale…"
      brew install --cask tailscale-app
    fi
    echo
    echo "接下来需要你手动完成（涉及账号与系统授权）："
    echo "  1. 打开 macOS 的「Tailscale」App，登录你的账号"
    echo "  2. 手机上装 Tailscale，登录<b>同一个账号</b>"
    echo "  3. 回到本机运行本脚本的 status，看到 Tailscale IP 后即可用手机访问"
    echo
    echo "手机访问地址（把 <TS_IP> 换成本机的 Tailscale IP）："
    echo "  http://<TS_IP>:$PORT/"
    echo
    echo "看板上已有账号密码，照常输入即可（隧道不改变认证）。"
    ;;

  cloudflare)
    if ! command -v cloudflared >/dev/null 2>&1; then
      echo "安装 cloudflared…"
      brew install cloudflared
    fi
    echo
    echo "配置命名隧道（需要 Cloudflare 账号 + 一个托管在 CF 的域名）："
    echo "  1. 登录：  cloudflared tunnel login"
    echo "  2. 创建：  cloudflared tunnel create hikyuu-dashboard"
    echo "  3. 绑定域名到本机："
    echo "     cloudflared tunnel route dns hikyuu-dashboard <你的子域名>.<域名>"
    echo "  4. 写配置 ~/.cloudflared/config.yml："
    echo "     tunnel: hikyuu-dashboard"
    echo "     credentials-file: ~/.cloudflared/<隧道ID>.json"
    echo "     ingress:"
    echo "       - hostname: <你的子域名>.<域名>"
    echo "         service: http://127.0.0.1:$PORT"
    echo "       - service: http_status:404"
    echo "  5. 本脚本会自动注册为 launchd 常驻服务"
    echo
    echo "若只想临时用（地址每次都会变），可用快速隧道："
    echo "  cloudflared tunnel --url http://127.0.0.1:$PORT"
    echo "  （注意：实测该接口对本机所在出口 IP 返回 429 限流，需换网络或用命名隧道）"
    ;;

  frp)
    if ! command -v frpc >/dev/null 2>&1; then
      echo "安装 frp…"
      brew install frp
    fi
    echo
    echo "配置 frpc（需要一台公网 frps 服务端的地址与 token）："
    echo "  写 ~/.hikyuu/frpc.toml："
    echo "    serverAddr = \"<frps 的域名或 IP>\""
    echo "    serverPort = 7000"
    echo "    auth.token = \"<与 frps 一致的 token>\""
    echo ""
    echo "    [[proxies]]"
    echo "    name = \"hikyuu-dashboard\""
    echo "    type = \"tcp\""
    echo "    localIP = \"127.0.0.1\""
    echo "    localPort = $PORT"
    echo "    remotePort = <frps 上开放的端口>"
    echo ""
    echo "然后运行本脚本的 install 子命令注册为 launchd 常驻服务。"
    ;;

  install)
    # 由上面的 cloudflare / frp 步骤准备好配置后，用它注册常驻服务
    if [ ! -f "$HOME/.cloudflared/config.yml" ] && [ ! -f "$HOME/.hikyuu/frpc.toml" ]; then
      echo "找不到隧道配置（~/.cloudflared/config.yml 或 ~/.hikyuu/frpc.toml）"
      echo "请先按 cloudflare / frp 子命令的说明准备好配置。"
      exit 1
    fi
    mkdir -p "$LOG" "$AGENTS"
    if [ -f "$HOME/.cloudflared/config.yml" ]; then
      cat > "$AGENTS/$LABEL.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>/usr/local/bin/cloudflared</string>
        <string>tunnel</string>
        <string>run</string>
        <string>hikyuu-dashboard</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>$LOG/tunnel.log</string>
    <key>StandardErrorPath</key>
    <string>$LOG/tunnel.err.log</string>
</dict>
</plist>
EOF
    else
      cat > "$AGENTS/$LABEL.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>/usr/local/bin/frpc</string>
        <string>-c</string>
        <string>$HOME/.hikyuu/frpc.toml</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>$LOG/tunnel.log</string>
    <key>StandardErrorPath</key>
    <string>$LOG/tunnel.err.log</string>
</dict>
</plist>
EOF
    fi
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$AGENTS/$LABEL.plist"
    sleep 3
    echo "已注册 $LABEL"
    launchctl list | grep "$LABEL" || true
    ;;

  uninstall)
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    rm -f "$AGENTS/$LABEL.plist"
    echo "已卸载 $LABEL"
    ;;

  *)
    echo "用法： bash $0 {status|tailscale|cloudflare|frp|install|uninstall}"
    exit 1
    ;;
esac
