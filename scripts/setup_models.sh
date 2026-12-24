#!/usr/bin/env bash
# Apple Silicon Mac 一键初始化环境、离线 ONNX 语音模型与本地配置模板
set -euo pipefail

VAULT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$VAULT_ROOT"

echo "1️⃣ 检查 FFmpeg..."
if ! command -v ffmpeg >/dev/null 2>&1 && [[ ! -x /opt/homebrew/bin/ffmpeg ]]; then
  echo "❌ 未检测到 ffmpeg，请先运行: brew install ffmpeg"
  exit 1
fi

echo "2️⃣ 初始化 Python 虚拟环境 (.venv)..."
if [[ ! -d ".venv" ]]; then
  python3 -m venv .venv
fi
if command -v uv >/dev/null 2>&1; then
  uv pip install --python .venv/bin/python -r requirements.txt
else
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt
fi

echo "3️⃣ 下载本机离线 VAD / 帧级换人切分 / 中文声纹 ONNX 模型..."
mkdir -p models
if [[ ! -f "models/silero_vad.onnx" ]]; then
  curl -L --fail -o models/silero_vad.onnx \
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"
fi

if [[ ! -f "models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx" ]]; then
  curl -L --fail -o models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx \
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
fi

if [[ ! -f "models/sherpa-onnx-pyannote-segmentation-3-0/model.onnx" ]]; then
  TMP_TAR="models/pyannote-seg3.tar.bz2"
  curl -L --fail -o "$TMP_TAR" \
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
  tar -xjf "$TMP_TAR" -C models/
  rm -f "$TMP_TAR"
fi

echo "4️⃣ 初始化本地私有配置目录 (config/，已设为 Git 忽略且仅当前用户可读写)..."
mkdir -p config inbox archive_audio episodes meetings ramblings clips logs
chmod 700 config
for tpl in settings hotwords voiceprints; do
  if [[ ! -f "config/${tpl}.json" ]]; then
    cp "config/${tpl}.example.json" "config/${tpl}.json"
    chmod 600 "config/${tpl}.json"
    echo "   已生成 config/${tpl}.json"
  fi
done
if [[ ! -f "config/pending_speakers.json" ]]; then
  printf '{\n  "pending": []\n}\n' > config/pending_speakers.json
  chmod 600 config/pending_speakers.json
fi

echo "✅ 初始化完成！下一步："
echo "   1) 用手机或电脑录 10 秒自己的声音入库： bash scripts/enroll_me.sh mic   （或 latest-memo）"
echo "   2) 编辑 config/settings.json 填入你的 Obsidian voice-inbox 路径（可选）"
echo "   3) 手动试跑一次批处理：               .venv/bin/python scripts/run_batch.py"
echo "   4) 开启每天 13:00 & 20:30 定时处理：  bash scripts/install_schedule.sh install"
