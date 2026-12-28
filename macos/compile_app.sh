#!/usr/bin/env bash
# 安装程序提供独立的临时目录，编译过程不改动正式版。
set -euo pipefail
VAULT_ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
SRC_DIR="$VAULT_ROOT/macos/VoiceMemory"
BUILD_DIR="${1:?请使用 scripts/build_macos_app.sh}"
project_ui="${2:?}"
identity="${3:?}"
STAGED_APP="$BUILD_DIR/Voice Memory.app"
[[ -d "$BUILD_DIR" && ! -e "$STAGED_APP" && ! -L "$STAGED_APP" ]] || exit 1
mkdir -p "${STAGED_APP}/Contents/MacOS"
mkdir -p "${STAGED_APP}/Contents/Resources/web"

echo "正在编译 macOS 应用…"
/usr/bin/swiftc \
  -O \
  -target arm64-apple-macos14.0 \
  -framework AppKit \
  -framework WebKit \
  -framework AVFoundation \
  "${SRC_DIR}/main.swift" \
  -o "${STAGED_APP}/Contents/MacOS/VoiceMemory"

echo "正在打包应用资源…"
cp "${SRC_DIR}/Info.plist" "${STAGED_APP}/Contents/Info.plist"
if [[ "$project_ui" == 0 ]]; then
  cp "${SRC_DIR}/web/"{index.html,styles.css,app.js} "${STAGED_APP}/Contents/Resources/web/"
fi
printf "%s\n" "${VAULT_ROOT}" > "${STAGED_APP}/Contents/Resources/vault_root.txt"

# 生成应用图标。
ICONSET_DIR="${BUILD_DIR}/AppIcon.iconset"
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

echo "正在签名和验证应用…"
/usr/bin/codesign --force --sign "$identity" \
  --identifier "com.antigravity.voice-memory" \
  --entitlements "${SRC_DIR}/Entitlements.plist" "$STAGED_APP"
/usr/bin/codesign --verify --strict --deep "$STAGED_APP"
