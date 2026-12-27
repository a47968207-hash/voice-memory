#!/usr/bin/env bash
# Apple Silicon Mac 一键初始化环境、离线 ONNX 语音模型与本地配置模板
set -euo pipefail

VAULT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$VAULT_ROOT"

requirements=(-r requirements.txt)
case "${1:-}" in
  "") ;;
  --notepin) requirements+=(-r requirements-notepin.txt) ;;
  --console) requirements+=(-r requirements-console.txt) ;;
  *) echo "用法  bash scripts/setup_models.sh [--notepin|--console]" >&2; exit 2 ;;
esac

echo "1. 检查 FFmpeg"
if ! command -v ffmpeg >/dev/null 2>&1 && [[ ! -x /opt/homebrew/bin/ffmpeg ]]; then
  echo "❌ 未检测到 ffmpeg，请先运行: brew install ffmpeg"
  exit 1
fi

echo "2. 初始化 Python 虚拟环境"
if [[ ! -d ".venv" ]]; then
  python3.12 -m venv .venv
fi
if command -v uv >/dev/null 2>&1; then
  uv pip install --python .venv/bin/python "${requirements[@]}"
else
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install "${requirements[@]}"
fi

echo "3. 下载语音活动检测、说话人分离与声纹识别模型"
mkdir -p models
work_dir=$(mktemp -d models/.download.XXXXXXXX)
trap 'rm -rf "$work_dir"' EXIT
model_base="https://github.com/k2-fsa/sherpa-onnx/releases/download"

verify_file() {
  test -f "$1" && test "$(shasum -a 256 "$1" | awk '{print $1}')" = "$2"
}

download_model() {
  local file="$1" url="$2" digest="$3" attempt
  if verify_file "$file" "$digest"; then return 0; fi
  for attempt in 1 2 3; do
    if curl --http1.1 --connect-timeout 15 --speed-time 30 --speed-limit 1024 \
       --max-time 600 --fail --location --output "$work_dir/part" "$url" &&
       verify_file "$work_dir/part" "$digest"; then
      mv "$work_dir/part" "$file"
      return 0
    fi
    echo "第 $attempt 次下载或校验失败，原文件已保留。" >&2
    sleep "$attempt"
  done
  echo "无法取得完整模型 $file。请检查网络或上游版本后重试。" >&2
  return 1
}

download_model models/silero_vad.onnx "$model_base/asr-models/silero_vad.onnx" \
  9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6
speaker=3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx
download_model "models/$speaker" "$model_base/speaker-recongition-models/$speaker" \
  e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25
segment=sherpa-onnx-pyannote-segmentation-3-0
segment_sha=220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079
if ! verify_file "models/$segment/model.onnx" "$segment_sha"; then
  download_model "$work_dir/model.tar.bz2" "$model_base/speaker-segmentation-models/$segment.tar.bz2" \
    24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488
  tar -xjf "$work_dir/model.tar.bz2" -C "$work_dir" "$segment/model.onnx" "$segment/LICENSE"
  verify_file "$work_dir/$segment/model.onnx" "$segment_sha"
  mkdir -p "models/$segment"
  mv "$work_dir/$segment/model.onnx" "$work_dir/$segment/LICENSE" "models/$segment/"
fi

echo "4. 初始化本地配置目录"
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

echo "5. 准备语音识别模型"
.venv/bin/python - <<'PYTHON'
import json
from pathlib import Path
from huggingface_hub import snapshot_download

model = json.loads(Path("config/settings.json").read_text())["asr"]["model"]
path = Path(model).expanduser()
if not path.is_dir():
    cache = Path.home() / ".cache/huggingface/hub"
    path = Path(snapshot_download(repo_id=model, cache_dir=cache))
if not (path / "config.json").is_file() or not any(p.is_file() for p in path.glob("*.safetensors")):
    raise SystemExit("没有找到完整的语音识别模型，请检查 config/settings.json 中的 asr.model")
PYTHON

echo "环境已就绪。"
echo "先用合成语音测试，无需读取个人录音。"
echo ".venv/bin/python scripts/demo.py"
echo "如需同步，请设置 obsidian_sync.enabled 并指定 voice_inbox_dir。"
