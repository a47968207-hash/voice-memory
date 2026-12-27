#!/usr/bin/env bash
# 编译并安装原生离线统一仪表盘 /Applications/Voice Memory.app
# 用法：
#   bash scripts/build_macos_app.sh           # 编译并安装至 /Applications/Voice Memory.app
#   bash scripts/build_macos_app.sh --build-only  # 仅编译到 macos/build/Voice Memory.app

set -euo pipefail

VAULT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC_DIR="${VAULT_ROOT}/macos/VoiceMemory"
BUILD_DIR="${VAULT_ROOT}/macos/build"
APP_NAME="Voice Memory.app"
STAGED_APP="${BUILD_DIR}/${APP_NAME}"
TARGET_APP="/Applications/${APP_NAME}"

if [[ ! -x "${VAULT_ROOT}/.venv/bin/python" ]] ||
   ! "${VAULT_ROOT}/.venv/bin/python" -c 'import bleak, cryptography, websockets.asyncio.server' 2>/dev/null; then
  echo "请先运行 bash scripts/setup_models.sh --console 安装控制台依赖。" >&2
  exit 1
fi
mkdir -p "${BUILD_DIR}"
rm -rf "${STAGED_APP}"
mkdir -p "${STAGED_APP}/Contents/MacOS"
mkdir -p "${STAGED_APP}/Contents/Resources/web"

echo "1/4 正在编译原生 Swift 应用壳层 (arm64-apple-macos14.0)…"
/usr/bin/swiftc \
  -O \
  -target arm64-apple-macos14.0 \
  -framework AppKit \
  -framework WebKit \
  -framework AVFoundation \
  "${SRC_DIR}/main.swift" \
  -o "${STAGED_APP}/Contents/MacOS/VoiceMemory"

echo "2/4 正在打包离线前端资源与配置…"
cp "${SRC_DIR}/Info.plist" "${STAGED_APP}/Contents/Info.plist"
cp "${SRC_DIR}/web/index.html" "${STAGED_APP}/Contents/Resources/web/index.html"
cp "${SRC_DIR}/web/styles.css" "${STAGED_APP}/Contents/Resources/web/styles.css"
cp "${SRC_DIR}/web/app.js" "${STAGED_APP}/Contents/Resources/web/app.js"
printf "%s\n" "${VAULT_ROOT}" > "${STAGED_APP}/Contents/Resources/vault_root.txt"

# 生成简洁高辨识度的原生 AppIcon.icns
ICONSET_DIR="${BUILD_DIR}/AppIcon.iconset"
rm -rf "${ICONSET_DIR}"
mkdir -p "${ICONSET_DIR}"
"${VAULT_ROOT}/.venv/bin/python" - "${ICONSET_DIR}" <<'PY'
import sys, subprocess
from pathlib import Path

iconset = Path(sys.argv[1])
swift_icon = iconset.parent / "gen_icon.swift"
swift_icon.write_text('''
import AppKit
let outPath = CommandLine.arguments[1]
let size = NSSize(width: 1024, height: 1024)
let img = NSImage(size: size)
img.lockFocus()
let rect = NSRect(origin: .zero, size: size)
let path = NSBezierPath(roundedRect: rect.insetBy(dx: 64, dy: 64), xRadius: 210, yRadius: 210)
let grad = NSGradient(colors: [
    NSColor(calibratedRed: 0.10, green: 0.16, blue: 0.32, alpha: 1.0),
    NSColor(calibratedRed: 0.08, green: 0.48, blue: 0.52, alpha: 1.0)
])!
grad.draw(in: path, angle: -45)

// Draw soundwave bars
let barColor = NSColor.white
barColor.setFill()
let heights: [CGFloat] = [200, 360, 520, 380, 460, 280, 180]
let barW: CGFloat = 54
let gap: CGFloat = 36
let totalW = CGFloat(heights.count) * barW + CGFloat(heights.count - 1) * gap
var x = (1024 - totalW) / 2
for h in heights {
    let bRect = NSRect(x: x, y: (1024 - h) / 2, width: barW, height: h)
    NSBezierPath(roundedRect: bRect, xRadius: 27, yRadius: 27).fill()
    x += barW + gap
}
img.unlockFocus()
if let tiff = img.tiffRepresentation,
   let rep = NSBitmapImageRep(data: tiff),
   let png = rep.representation(using: .png, properties: [:]) {
    try! png.write(to: URL(fileURLWithPath: outPath))
}
''', encoding="utf-8")
master_png = iconset.parent / "icon_1024.png"
subprocess.run(["/usr/bin/swift", str(swift_icon), str(master_png)], check=True)
for px, name in [
    (16, "icon_16x16.png"), (32, "icon_16x16@2x.png"),
    (32, "icon_32x32.png"), (64, "icon_32x32@2x.png"),
    (128, "icon_128x128.png"), (256, "icon_128x128@2x.png"),
    (256, "icon_256x256.png"), (512, "icon_256x256@2x.png"),
    (512, "icon_512x512.png"), (1024, "icon_512x512@2x.png"),
]:
    subprocess.run(["/usr/bin/sips", "-z", str(px), str(px), str(master_png), "--out", str(iconset / name)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
PY
/usr/bin/iconutil -c icns "${ICONSET_DIR}" -o "${STAGED_APP}/Contents/Resources/AppIcon.icns"

echo "3/4 正在按固定 Bundle ID (com.antigravity.voice-memory) 签名蓝牙与麦克风权限…"
/usr/bin/codesign \
  --force \
  --deep \
  --sign - \
  --identifier "com.antigravity.voice-memory" \
  --entitlements "${SRC_DIR}/Entitlements.plist" \
  "${STAGED_APP}"

if [[ "${1:-}" == "--build-only" ]]; then
  echo "✅ 编译完成：${STAGED_APP}"
  exit 0
fi

echo "4/4 正在安装至 ${TARGET_APP}…"
rm -rf "${TARGET_APP}"
cp -R "${STAGED_APP}" "${TARGET_APP}"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f -R -trusted "${TARGET_APP}" 2>/dev/null || true
echo "✅ 已成功安装：${TARGET_APP}"
