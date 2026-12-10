#!/usr/bin/env bash
# 启动 VictoriaMetrics（AIOps 指标时序库）
#
# 为什么保留脚本启停、没有只靠 launchd：
#   本机执行环境下 `launchctl bootstrap` 一律返回
#   "Bootstrap failed: 5: Input/output error"，连系统自带 plist 也一样，
#   是整个 gui domain 拒绝新注册，不是配置写法问题。brew services 走同一条路，同样失败。
#   所以：LaunchAgent（local.dbm.victoriametrics.plist）负责「登录后自动拉起」，
#   本脚本负责「现在就起来」和「重启它」。
#
# 数据目录说明（2026-12-10 核实）：
#   - /opt/homebrew/var/victoriametrics-data  ← **活数据**，有 2026_11、2026_12，
#     约 9166 万行 / 19.6MB，12-01 以来一直用这套。LaunchAgent 也指向这里。
#   - dbmanager/.data/victoriametrics         ← 早期（10 月—11 月）用过的旧目录，
#     只有 2026_10 / 2026_11，已停用。别再往里启动，否则看起来「指标回到 11 月」。
#
# 用法：
#   ./scripts/start-vm.sh              # 前台运行（Ctrl+C 停止）
#   ./scripts/start-vm.sh -d           # 后台运行，日志 .data/vm.log
#   ./scripts/stop-vm.sh               # 停止（前后台都管）
#   VM_DATA_PATH=/path ./scripts/start-vm.sh   # 临时指定别的数据目录
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VMDATA="${VM_DATA_PATH:-/opt/homebrew/var/victoriametrics-data}"
CONFIG="/opt/homebrew/etc/victoriametrics/scrape.yml"
BIN="/opt/homebrew/opt/victoriametrics/bin/victoria-metrics"
LOG="$ROOT_DIR/.data/vm.log"
PIDFILE="$ROOT_DIR/.data/vm.pid"
DAEMON=0

for arg in "$@"; do
  case "$arg" in
    -d|--daemon) DAEMON=1 ;;
    *) echo "未知参数: $arg（可用：-d / --daemon）" >&2; exit 2 ;;
  esac
done

if [ ! -x "$BIN" ]; then
  echo "未找到 victoria-metrics，请先执行: brew install victoriametrics" >&2
  exit 1
fi

if lsof -nP -iTCP:8428 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "8428 已在监听，VictoriaMetrics 可能已在运行（查看：curl -s localhost:8428/health）"
  exit 0
fi

# 上次被强杀会留下这层「不干净退出」标记，VM 启动会 warn，
# 但不影响数据；这里不主动删，留着让人知道上次不是正常退出。
[ -d "$VMDATA" ] || { echo "数据目录不存在: $VMDATA" >&2; exit 1; }

ARGS=(
  -httpListenAddr=127.0.0.1:8428
  -storageDataPath="$VMDATA"
  -promscrape.config="$CONFIG"
  # 保留期单位是「月」。默认 1 个月会让容量预测在两个月后永久处于「历史不足」，
  # 而且没有任何提示。12 个月按当前量级约 400MB。
  -retentionPeriod=12
  # 与 scrape.yml 的 15s 抓取间隔对齐：不对齐时重复抓取会被当两个样本，rate() 直接翻倍。
  -dedup.minScrapeInterval=15s
  -promscrape.configCheckInterval=10s
  -search.latencyOffset=5s
  -loggerLevel=WARN
)

if [ "$DAEMON" -eq 1 ]; then
  mkdir -p "$ROOT_DIR/.data"
  nohup "$BIN" "${ARGS[@]}" >> "$LOG" 2>&1 &
  echo $! > "$PIDFILE"
  sleep 3
  if curl -s --max-time 3 http://127.0.0.1:8428/health >/dev/null 2>&1; then
    echo "已在后台启动（pid $(cat "$PIDFILE")），日志：$LOG"
  else
    echo "启动失败，最近日志：" >&2
    tail -5 "$LOG" >&2
    exit 1
  fi
else
  echo "前台运行中（数据目录 $VMDATA），Ctrl+C 停止"
  exec "$BIN" "${ARGS[@]}"
fi
