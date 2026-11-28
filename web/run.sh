#!/usr/bin/env bash
# 彩票台 · Web 服务启动器
#
#   web/run.sh                  # 127.0.0.1:8767
#   web/run.sh 0.0.0.0 8080     # 局域网
#
# 用仓库根目录的 .venv（或用 LOTTERY_VENV 指定其它虚拟环境）。
# 首次使用：
#   python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
#
# PYTHONPATH 清空：某些发行版（如装过 ROS）全局的 numpy/yaml 会把 venv 里的顶掉。
#
# 改了 python 代码不用手动重启：默认开着 --reload。
# 历史数据变了不用重启——服务每次请求都重读 data/。
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT=$(pwd)

VENV="${LOTTERY_VENV:-$ROOT/.venv}"
HOST="${1:-127.0.0.1}"
PORT="${2:-8767}"

if [ ! -x "$VENV/bin/python" ]; then
  echo "❌ 找不到虚拟环境: $VENV" >&2
  echo "   先建一个: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
  echo "   或用 LOTTERY_VENV=/path/to/venv 指定已有环境" >&2
  exit 1
fi

unset PYTHONPATH

echo "▶ 彩票台: http://$HOST:$PORT"
echo "  (Ctrl-C 停止)"
exec "$VENV/bin/python" -m uvicorn server:app \
  --app-dir "$ROOT/web" --host "$HOST" --port "$PORT" \
  --log-level info --reload --reload-dir "$ROOT/web" --reload-dir "$ROOT/tools"
