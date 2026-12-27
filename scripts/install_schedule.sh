#!/usr/bin/env bash
# 用法：bash scripts/install_schedule.sh install|uninstall|run-now|status
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
action="${1:-status}"
case "$action" in
  run-now) exec "$root/.venv/bin/python" "$root/scripts/run_batch.py" ;;
  install|uninstall|status) exec "$root/.venv/bin/python" "$root/scripts/dashboard/scheduler.py" "$action" ;;
  *) echo "请选择 install、uninstall、run-now 或 status"; exit 1 ;;
esac
