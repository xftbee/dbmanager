#!/usr/bin/env bash
# 启动 VictoriaMetrics（AIOps 指标时序库）
#
# 为什么不用 brew services / launchctl：
#   本机执行环境下 launchctl bootstrap 会报 "Bootstrap failed: 5: Input/output error"，
#   brew services 无法注册守护进程，因此改为脚本手动启停。
#
# 用法：
#   ./scripts/start-vm.sh          # 前台运行（Ctrl+C 停止）
#   ./scripts/stop-vm.sh           # 停止后台实例
#   nohup ./scripts/start-vm.sh > /tmp/victoriametrics.log 2>&1 &   # 后台
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VMDATA="$ROOT_DIR/.data/victoriametrics"
CONFIG="/opt/homebrew/etc/victoriametrics/scrape.yml"
BIN="/opt/homebrew/opt/victoriametrics/bin/victoria-metrics"

if [ ! -x "$BIN" ]; then
  echo "未找到 victoria-metrics，请先执行: brew install victoriametrics" >&2
  exit 1
fi

if lsof -nP -iTCP:8428 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "8428 端口已被占用，VictoriaMetrics 可能已在运行。"
  exit 0
fi

mkdir -p "$VMDATA"

exec "$BIN" \
  -httpListenAddr=127.0.0.1:8428 \
  -storageDataPath="$VMDATA" \
  -retentionPeriod=30d \
  -promscrape.config="$CONFIG" \
  -promscrape.configCheckInterval=10s \
  -search.latencyOffset=5s \
  -loggerLevel=WARN
