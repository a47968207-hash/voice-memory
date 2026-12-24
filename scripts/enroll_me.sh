#!/usr/bin/env bash
# 本人声纹 10 秒一键录入工具 (enroll_me.sh)
# 用法 1（直接用当前耳机/电脑麦克风录 10 秒自动入库）：
#   bash scripts/enroll_me.sh mic
# 用法 2（你在手机或 Mac“语音备忘录”刚录了一条 10 秒语音后，自动抓最新一条入库）：
#   bash scripts/enroll_me.sh latest-memo
# 用法 3（你在 NotePin S 录了一段独白并通过 OpenPin 同步回 Mac 后，自动抓最新一条入库补充胶囊麦克风原型）：
#   bash scripts/enroll_me.sh latest-openpin
# 用法 4（传入任意一段只有你说话的音频文件）：
#   bash scripts/enroll_me.sh file "/path/to/my_voice.m4a"

set -euo pipefail

VAULT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON_BIN="${VAULT_ROOT}/.venv/bin/python"
FFMPEG="/opt/homebrew/bin/ffmpeg"
MODE="${1:-help}"

DEFAULT_SELF_NAME=$(
  "$PYTHON_BIN" -c '
import json, pathlib, sys
p = pathlib.Path(sys.argv[1]) / "config" / "voiceprints.json"
if p.exists():
    for k in (json.loads(p.read_text(encoding="utf-8")).get("speakers") or {}):
        if k == "我" or "（我）" in str(k):
            print(k); raise SystemExit(0)
print("我")
' "$VAULT_ROOT"
)
SPEAKER_NAME="${3:-$DEFAULT_SELF_NAME}"

case "$MODE" in
  mic)
    TMP_WAV="${VAULT_ROOT}/config/speaker_samples/enroll_me_mic.wav"
    mkdir -p "$(dirname "$TMP_WAV")"
    # 优先选 MacBook Air 内置麦克风或当前默认输入设备 (:default)
    DEV_IDX=$( "$FFMPEG" -f avfoundation -list_devices true -i "" 2>&1 | awk -F'[][]' '/AVFoundation audio devices/{flag=1;next} flag && /EarPods|MacBook/{print $2; exit}' )
    DEV_IDX="${DEV_IDX:-0}"
    echo "🎙️ 准备使用麦克风 [:${DEV_IDX}] 录制 10 秒你的声音..."
    echo "👉 请在看到【开始说话】后，用平时开会的自然音量随便说两句话（例如介绍自己负责的业务）："
    sleep 1
    echo "🔴 【开始说话】（倒计时 10 秒）..."
    "$FFMPEG" -y -v error -f avfoundation -i ":${DEV_IDX}" -t 10 -ac 1 -ar 16000 "$TMP_WAV"
    echo "✅ 录制完成，正在提取 192 维中文声纹写入档案..."
    "$PYTHON_BIN" "${VAULT_ROOT}/scripts/speaker_cli.py" enroll "$DEFAULT_SELF_NAME" "$TMP_WAV"
    ;;
  latest-memo)
    MEMO_DIR="$HOME/Library/Group Containers/group.com.apple.VoiceMemos.shared/Recordings"
    LATEST=$(ls -t "$MEMO_DIR"/*.m4a 2>/dev/null | head -n 1 || true)
    if [[ -z "$LATEST" ]]; then
      echo "❌ 未在系统语音备忘录目录找到 .m4a 录音文件。"
      exit 1
    fi
    echo "📂 找到最新一条语音备忘录：$LATEST"
    "$PYTHON_BIN" "${VAULT_ROOT}/scripts/speaker_cli.py" enroll "$DEFAULT_SELF_NAME" "$LATEST"
    ;;
  latest-openpin)
    OPENPIN_DIR="${OPENPIN_DATA_DIR:-$HOME/Library/Application Support/Plaud V2}/recordings"
    LATEST=$(ls -t "$OPENPIN_DIR"/*.ogg "$OPENPIN_DIR"/*.opus 2>/dev/null | grep -Ev '(_uncropped|_crop_tmp|_partial)\.' | head -n 1 || true)
    if [[ -z "$LATEST" ]]; then
      echo "❌ 未在 OpenPin 录音目录 ($OPENPIN_DIR) 找到已解密的 .ogg/.opus 录音。"
      exit 1
    fi
    echo "📌 找到最新一条 OpenPin 胶囊录音：$LATEST"
    "$PYTHON_BIN" "${VAULT_ROOT}/scripts/speaker_cli.py" enroll "$DEFAULT_SELF_NAME" "$LATEST"
    ;;
  file)
    AUDIO_PATH="${2:-}"
    if [[ -z "$AUDIO_PATH" || ! -f "$AUDIO_PATH" ]]; then
      echo "用法: bash scripts/enroll_me.sh file <音频路径> [姓名，默认'我']"
      exit 1
    fi
    "$PYTHON_BIN" "${VAULT_ROOT}/scripts/speaker_cli.py" enroll "$SPEAKER_NAME" "$AUDIO_PATH"
    ;;
  *)
    echo "本人声纹 10 秒录入方式（任选一种，建议手机 + 胶囊各录一段实现双麦高分直认）："
    echo "  1) 直接用当前耳机/Mac 麦克风录 10 秒：  bash scripts/enroll_me.sh mic"
    echo "  2) 取系统【语音备忘录】最新一条录音：    bash scripts/enroll_me.sh latest-memo"
    echo "  3) 取本机【OpenPin 胶囊】最新一条录音：  bash scripts/enroll_me.sh latest-openpin"
    echo "  4) 指定任意现成单人录音文件：            bash scripts/enroll_me.sh file /path/to/voice.m4a"
    ;;
esac
