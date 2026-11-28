#!/usr/bin/env bash
# 停掉彩票台（只停这个服务，不碰别的进程）
#
#   web/stop.sh
#
# 找的是命令行里带本仓库 web 目录且跑着 uvicorn 的进程，
# 范围比 pkill -f uvicorn 窄得多——不会误伤别的 uvicorn。
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT=$(pwd)

found=0
for pid in $(pgrep -f "uvicorn server:app" 2>/dev/null || true); do
  cmd=$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)
  case "$cmd" in
    *"$ROOT/web"*)
      echo "▶ 停掉 $pid"
      kill "$pid" && found=1
      ;;
  esac
done

if [ "$found" = "0" ]; then
  echo "没有在跑的彩票台服务"
fi
