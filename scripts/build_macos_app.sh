#!/usr/bin/env bash
# 日常安装直接使用项目中的界面和 Python 程序。只有原生组件更新需要替换应用。
# --build-only 在 macos/build 中打包完整界面，不安装应用。
# --replace-native 在原生代码变更后显式安装新版本，macOS 可能重新询问权限。

set -euo pipefail
case "${1:-}" in
  ""|--build-only|--replace-native) action="${1:-install}" ;;
  *) echo "用法为 bash scripts/build_macos_app.sh [--build-only|--replace-native]" >&2; exit 2 ;;
esac
if (( $# > 1 )); then echo "请只选择一种构建方式。" >&2; exit 2; fi
if [[ "$action" == --build-only ]]; then
  project_ui="${VOICE_MEMORY_PROJECT_UI:-0}"
else
  project_ui="${VOICE_MEMORY_PROJECT_UI:-1}"
fi
case "$project_ui" in
  0|1) ;;
  *) echo "VOICE_MEMORY_PROJECT_UI 仅支持 0 或 1。" >&2; exit 2 ;;
esac
identity="${VOICE_MEMORY_SIGN_IDENTITY:--}"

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
for asset in index.html styles.css app.js; do
  if [[ ! -s "${SRC_DIR}/web/${asset}" ]]; then
    echo "界面文件不完整，请检查 macos/VoiceMemory/web/${asset}。" >&2
    exit 1
  fi
done
mkdir -p "${BUILD_DIR}"
receipt="${BUILD_DIR}/installed-native.txt"

# 收据只用于判断能否跳过构建。已安装应用仍要通过系统签名验证并属于当前项目。
native_inputs() {
  (
    cd "${SRC_DIR}"
    /usr/bin/shasum -a 256 main.swift Info.plist Entitlements.plist
    printf '%s\n' "${VAULT_ROOT}" "${identity}" "${project_ui}"
  ) | /usr/bin/shasum -a 256 | /usr/bin/awk '{print $1}'
}

app_hash() {
  /usr/bin/codesign -dv --verbose=4 "$1" 2>&1 | /usr/bin/awk -F= '/^CDHash=/{print $2}'
}

verified_install() {
  [[ -d "$TARGET_APP" && ! -L "$TARGET_APP" &&
    -f "$TARGET_APP/Contents/Resources/vault_root.txt" &&
    "$(cat "$TARGET_APP/Contents/Resources/vault_root.txt")" == "$VAULT_ROOT" ]] &&
    /usr/bin/codesign --verify --deep --strict "$TARGET_APP" &&
    [[ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$TARGET_APP/Contents/Info.plist")" == com.antigravity.voice-memory ]]
}

save_receipt() {
  printf '%s %s\n' "$inputs" "$1" > "$receipt.$$.tmp"
  mv -f "$receipt.$$.tmp" "$receipt"
}

reuse_install() {
  save_receipt "$current_hash"
  echo "已保留现有应用和签名。退出并重新打开 Voice Memory 即可使用本次更新。"
  exit 0
}

inputs="$(native_inputs)"
current_hash=""
if [[ "$action" != --build-only && ( -e "$TARGET_APP" || -L "$TARGET_APP" ) ]]; then
  if ! verified_install; then
    echo "已安装的应用未通过签名或项目路径检查，已保留原应用。" >&2
    exit 1
  fi
  current_hash="$(app_hash "$TARGET_APP")"
  [[ -n "$current_hash" ]] || { echo "无法读取现有签名。" >&2; exit 1; }
  if [[ "$action" == install && "$project_ui" == 1 &&
    ! -e "$TARGET_APP/Contents/Resources/web/index.html" &&
    -f "$receipt" && "$(cat "$receipt")" == "$inputs $current_hash" ]]; then
    reuse_install
  fi
fi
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
if [[ "$project_ui" == 0 ]]; then
  cp "${SRC_DIR}/web/"{index.html,styles.css,app.js} "${STAGED_APP}/Contents/Resources/web/"
fi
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

echo "3/4 正在签名和验证应用…"
/usr/bin/codesign --force --sign "$identity" \
  --identifier "com.antigravity.voice-memory" \
  --entitlements "${SRC_DIR}/Entitlements.plist" "$STAGED_APP"
/usr/bin/codesign --verify --strict --deep "$STAGED_APP"
if [[ "$action" == --build-only ]]; then
  echo "应用已生成，位置为 $STAGED_APP"
  exit 0
fi
candidate_hash="$(app_hash "$STAGED_APP")"
[[ -n "$candidate_hash" ]] || { echo "无法读取新版本签名。" >&2; exit 1; }
if [[ "$candidate_hash" == "$current_hash" ]]; then
  reuse_install
fi
if [[ -n "$current_hash" && "$action" != --replace-native ]]; then
  echo "原生应用签名已变化，已保留当前授权版本。新版本位于 $STAGED_APP。" >&2
  echo "如需替换，请先退出应用，再运行 bash scripts/build_macos_app.sh --replace-native。macOS 可能重新询问权限。" >&2
  exit 1
fi
if [[ -n "$current_hash" ]] && /usr/bin/pgrep -x VoiceMemory >/dev/null; then
  echo "请先退出 Voice Memory，以免中断正在处理的录音。" >&2
  exit 1
fi
echo "4/4 正在安装至 $TARGET_APP…"
# 先完整复制并验证新版本，替换过程中保留可还原的旧版本。
tmp="$(mktemp -d "/Applications/.VoiceMemory.XXXXXXXX")"
rollback() {
  if [[ -e "$tmp/previous.app" && ! -e "$TARGET_APP" ]]; then
    mv "$tmp/previous.app" "$TARGET_APP" || return
  fi
  if [[ ! -e "$tmp/previous.app" ]]; then rm -rf "$tmp"; fi
}
trap rollback EXIT
/usr/bin/ditto "$STAGED_APP" "$tmp/new.app"
/usr/bin/codesign --verify --strict --deep "$tmp/new.app"
if [[ -n "$current_hash" ]]; then
  [[ "$(app_hash "$TARGET_APP")" == "$current_hash" ]] || exit 1
  mv "$TARGET_APP" "$tmp/previous.app"
fi
[[ ! -e "$TARGET_APP" ]] || exit 1
mv "$tmp/new.app" "$TARGET_APP"
if ! verified_install || [[ "$(app_hash "$TARGET_APP")" != "$candidate_hash" ]]; then
  mv "$TARGET_APP" "$tmp/failed.app"
  exit 1
fi
save_receipt "$candidate_hash"
rm -rf "$tmp/previous.app"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f -R -trusted "$TARGET_APP" 2>/dev/null || true
echo "已安装 $TARGET_APP"
