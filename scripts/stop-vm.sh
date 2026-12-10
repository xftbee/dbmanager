#!/usr/bin/env bash
# 停止 VictoriaMetrics（前台 / 后台 / launchd 拉起的都能停）
set -uo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PIDFILE="$ROOT_DIR/.data/vm.pid"

if [ -f "$PIDFILE" ]; then
  pid="$(cat "$PIDFILE" 2>/dev/null || true)"
  if [ -n "${pid:-}" ] && kill -0 "$pid" 2>/dev/null; then
    kill -TERM "$pid" 2>/dev/null && echo "已向 pid $pid 发送停止信号"
  fi
  rm -f "$PIDFILE"
fi

# 兜底：端口上还有进程就按端口停（覆盖 launchd 或无 pid 文件的情况）
pids="$(lsof -nP -tiTCP:8428 -sTCP:LISTEN 2>/dev/null || true)"
if [ -n "$pids" ]; then
  # shellcheck disable=SC2086
  kill -TERM $pids 2>/dev/null && echo "已停止监听 8428 的进程：$pids"
fi

for _ in 1 2 3 4 5 6 7 8 9 10; do
  lsof -nP -iTCP:8428 -sTCP:LISTEN >/dev/null 2>&1 || { echo "8428 已释放"; exit 0; }
  sleep 1
done
echo "警告：8428 仍在监听（若是 launchd 拉起，KeepAlive 会重新拉起，请用 launchctl bootout）" >&2
exit 1
