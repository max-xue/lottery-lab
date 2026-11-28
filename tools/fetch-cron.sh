#!/usr/bin/env bash
# 定期抓取开奖数据 —— 给 cron 调用
#
# 干什么：
#   跑 tools/fetch.py 把 8 个彩种的历史数据增量补齐，
#   输出写进 data/fetch.log，失败退出码非 0。
#
# 怎么装（用户级 cron，不用 sudo）：
#   crontab -e
#   # 每天 22:10 抓一次（各彩种 21:00-21:30 开奖，晚一点抓更稳）
#   10 22 * * * tools/fetch-cron.sh
#
# 也可以手动跑：tools/fetch-cron.sh

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
LOG_DIR="$ROOT/data"
LOG="$LOG_DIR/fetch.log"
LOCK="$LOG_DIR/.fetch.lock"

mkdir -p "$LOG_DIR"

# 防重入：上一次还在跑就跳过（抓取偶尔慢，两次叠在一起会写坏文件）
if [ -e "$LOCK" ]; then
  pid=$(cat "$LOCK" 2>/dev/null || echo "")
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] 上一次还在跑（pid $pid），本次跳过" >> "$LOG"
    exit 0
  fi
  # 锁是上次异常退出留下的，清掉
  rm -f "$LOCK"
fi
echo $$ > "$LOCK"
trap 'rm -f "$LOCK"' EXIT

{
  echo "════════════════════════════════════════"
  python3 "$HERE/fetch.py" --quiet
  rc=$?
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] 退出码 $rc"
} >> "$LOG" 2>&1

# 日志只留最近 2000 行，防止无限增长
if [ -f "$LOG" ]; then
  tail -n 2000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
fi

exit $rc