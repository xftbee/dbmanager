FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y gcc g++ libffi-dev && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p logs

EXPOSE 8000

# 默认单 worker：平台是 IO 密集（AI 任务既有 asyncio 也会调外部库），单进程足够。
# 确需多 worker 时后台任务有 scheduler_leases 选主兜底（见 services/leader_service.py），
# 但每个 worker 仍各自启动连接池与规则内存快照，内存会翻倍。
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
