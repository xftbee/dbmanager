#!/bin/bash
# DBManager 生产启动脚本
# 用法: ./start_prod.sh [worker数量]
# 示例: ./start_prod.sh 4

set -e

BACKEND_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$BACKEND_DIR"

# 加载 .env（如果存在）
if [ -f .env ]; then
    export $(grep -v '^#' .env | xargs)
fi

# Worker 数量：命令行参数 > 环境变量 > 默认 1
# 默认 1：以前按 CPU 核数起多 worker，每个 worker 的 lifespan 都会启动一套后台任务
# （告警评估/升级/巡检/剧本/工单执行扫描…）→ 告警被重复评估、重复通知。
# 现在多 worker 下由 scheduler_leases 选主只让一个 worker 跑后台任务，
# 但每个 worker 仍各自持有连接池与规则内存快照，除非明确需要否则保持 1。
WORKERS=${1:-${WORKERS_COUNT:-1}}

PORT=${PORT:-8000}
HOST=${HOST:-0.0.0.0}

echo "=========================================="
echo "  DBManager Production Server"
echo "  Host: ${HOST}"
echo "  Port: ${PORT}"
echo "  Workers: ${WORKERS}"
echo "  Pid: $$"
echo "=========================================="

exec uvicorn main:app \
    --host "$HOST" \
    --port "$PORT" \
    --workers "$WORKERS" \
    --log-level info \
    --access-log \
    --proxy-headers \
    --forwarded-allow-ips '*'
