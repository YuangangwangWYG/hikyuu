#!/bin/bash
# 构建 hk_notify 通知器（.app bundle）。
#
# 必须是 .app bundle 才有独立的 bundle id —— UserNotifications 只对
# 真正的应用进程授权，裸命令行程序拿不到通知权限。
#
# 用法：
#     bash tools/hk_pattern/build_hk_notify.sh
set -euo pipefail

BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$BASE/hk_notify.swift"
BUILD_DIR="$BASE/_build/hk_notify"
APP="$BUILD_DIR/hk_notify.app"
# bundle id 可覆盖：macOS 一旦把某个 bundle id 记为「拒绝通知」，
# 之后不再弹授权框。改 id 即可让系统重新询问。
BUNDLE_ID="${HK_NOTIFY_BUNDLE_ID:-com.hikyuu.hk-notify}"

if ! command -v swiftc >/dev/null 2>&1; then
    echo "错误：未找到 swiftc，请安装 Xcode Command Line Tools" >&2
    exit 1
fi

rm -rf "$BUILD_DIR"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

echo "编译 Swift 源码…"
swiftc -O -o "$APP/Contents/MacOS/hk_notify" "$SRC"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>hk_notify</string>
    <key>CFBundleDisplayName</key>
    <string>HK 监控通知</string>
    <key>CFBundleIdentifier</key>
    <string>$BUNDLE_ID</string>
    <key>CFBundleExecutable</key>
    <string>hk_notify</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>1.0</string>
    <key>CFBundleVersion</key>
    <string>1</string>
    <key>LSMinimumSystemVersion</key>
    <string>12.0</string>
    <!-- 后台工具：不在 Dock 与菜单栏显示 -->
    <key>LSUIElement</key>
    <true/>
</dict>
</plist>
PLIST

# 临时签名：通知授权与 bundle id 绑定，未签名的 bundle 无法稳定授权
codesign --force --deep --sign - "$APP" 2>/dev/null || \
    echo "警告：临时签名失败（不影响本地运行）" >&2

# 注册到 LaunchServices：未注册的 bundle id 会被通知系统判为
# 「Failed to find or validate client」而直接拒绝，连授权框都不弹。
LSREGISTER=/System/Library/Frameworks/CoreServices.framework/Frameworks/\
LaunchServices.framework/Support/lsregister
if [ -x "$LSREGISTER" ]; then
    "$LSREGISTER" -f "$APP" && echo "已注册到 LaunchServices"
fi

echo "构建完成：$APP"
echo "bundle id: $BUNDLE_ID"
echo "运行：$APP/Contents/MacOS/hk_notify <标题> [副标题] [正文]"
