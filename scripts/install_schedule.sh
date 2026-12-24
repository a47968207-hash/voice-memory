#!/usr/bin/env bash
# 一键管理 macOS 系统级两点定时任务 (13:00 & 20:30，支持笔记本合盖休眠后掀盖自动补跑！)
# 用法：
#   bash scripts/install_schedule.sh install    # 开启每天 13:00 和 20:30 自动批处理
#   bash scripts/install_schedule.sh status     # 查看定时开关状态
#   bash scripts/install_schedule.sh run-now    # 立即手动触发跑一次
#   bash scripts/install_schedule.sh uninstall  # 关闭并移除定时任务

set -euo pipefail

VAULT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="com.antigravity.voice-memory.batch"
PLIST_PATH="$HOME/Library/LaunchAgents/${LABEL}.plist"
PYTHON_BIN="${VAULT_ROOT}/.venv/bin/python"
BATCH_SCRIPT="${VAULT_ROOT}/scripts/run_batch.py"
LOG_DIR="${VAULT_ROOT}/logs"
mkdir -p "$LOG_DIR"

cmd="${1:-status}"

case "$cmd" in
  install)
    mkdir -p "$HOME/Library/LaunchAgents"
    cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${BATCH_SCRIPT}</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>VOICE_MEMORY_HOME</key>
    <string>${VAULT_ROOT}</string>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:${HOME}/.local/bin</string>
  </dict>
  <key>WorkingDirectory</key>
  <string>${VAULT_ROOT}</string>
  <key>StartCalendarInterval</key>
  <array>
    <dict>
      <key>Hour</key>
      <integer>13</integer>
      <key>Minute</key>
      <integer>0</integer>
    </dict>
    <dict>
      <key>Hour</key>
      <integer>20</integer>
      <key>Minute</key>
      <integer>30</integer>
    </dict>
  </array>
  <key>ProcessType</key>
  <string>Background</string>
  <key>StandardOutPath</key>
  <string>${LOG_DIR}/batch.out.log</string>
  <key>StandardErrorPath</key>
  <string>${LOG_DIR}/batch.err.log</string>
</dict>
</plist>
EOF
    launchctl bootout "gui/$(id -u)/${LABEL}" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"
    echo "✅ 已启用定时批处理：每天 13:00 与 20:30 自动运行（合盖休眠期间错过的任务会在掀盖唤醒时自动补跑；无新录音 0.05s 即退）。"
    ;;
  uninstall)
    launchctl bootout "gui/$(id -u)/${LABEL}" 2>/dev/null || true
    rm -f "$PLIST_PATH"
    echo "🛑 已关闭并移除定时批处理任务。"
    ;;
  run-now)
    "$PYTHON_BIN" "$BATCH_SCRIPT"
    ;;
  status)
    if [[ -f "$PLIST_PATH" ]] && launchctl print "gui/$(id -u)/${LABEL}" >/dev/null 2>&1; then
      echo "🟢 定时任务已开启 (${PLIST_PATH})：每天 13:00 & 20:30 运行。"
    else
      echo "⚪ 定时任务当前未开启（执行 'bash scripts/install_schedule.sh install' 一键启用）。"
    fi
    ;;
  *)
    echo "用法: $0 {install|uninstall|status|run-now}"
    exit 1
    ;;
esac
