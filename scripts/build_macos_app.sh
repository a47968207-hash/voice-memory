#!/usr/bin/env bash
# 所有安装和更新共用同一个入口。
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd -P)"
python="$root/.venv/bin/python"
if [[ ! -x "$python" ]] || ! "$python" -c 'import bleak, cryptography, websockets.asyncio.server' 2>/dev/null; then
  echo "请先运行 bash scripts/setup_models.sh --console 安装控制台依赖。" >&2
  exit 1
fi
exec "$python" "$root/scripts/macos_install.py" "$@"
