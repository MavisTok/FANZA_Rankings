#!/usr/bin/env bash
# 补齐缺月、刷新上个月完整月榜，再聚合；任一月份失败时返回非零状态。
set -euo pipefail
cd "$(dirname "$0")"

if [ -f ".venv/bin/activate" ]; then
  source .venv/bin/activate
elif [ -f "../.venv/bin/activate" ]; then
  source ../.venv/bin/activate
fi

exec python3 update_rankings.py "$@"
