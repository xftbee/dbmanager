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

# Worker 数量：命令行参数 > 环境变量 > 默认(CPU核数*2+1，最少2)
WORKERS=${1:-${WORKERS_COUNT:-}}
if [ -z "$WORKERS" ]; then
    CPU_CORES=$(python3 -c "import os; print(os.cpu_count() or 2)")
    WORKERS=$((CPU_CORES * 2 + 1))
    if [ "$WORKERS" -lt 2 ]; then WORKERS=2; fi
fi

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
