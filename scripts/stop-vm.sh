#!/usr/bin/env bash
# 停止 VictoriaMetrics
set -uo pipefail

if pgrep -f "victoria-metrics -httpListenAddr" >/dev/null 2>&1; then
  pkill -f "victoria-metrics -httpListenAddr"
  echo "已发送停止信号"
else
  echo "VictoriaMetrics 未在运行"
fi

sleep 1
if lsof -nP -iTCP:8428 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "警告：8428 仍在监听"
  exit 1
fi
echo "8428 已释放"
