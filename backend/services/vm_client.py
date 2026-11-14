"""
VictoriaMetrics 查询客户端

封装 VM 的 /api/v1/query 与 /api/v1/query_range，
供前端趋势图（Step 4）、规则评估器（Step 7）、动态基线（Step 8）复用。

要点
----
1. 全部为短超时只读查询（VM_QUERY_TIMEOUT，默认 5s），失败抛 VMClientError，
   由调用方决定降级策略（趋势图降级为空曲线，评估器跳过本轮）。
2. PromQL 由后端构造，前端只传指标语义名（qps/connections/...），
   避免把任意 PromQL 暴露给客户端。
"""
import logging
import time
from typing import Any, Dict, List, Optional

import httpx

from core.config import settings

logger = logging.getLogger(__name__)


class VMClientError(Exception):
    """VM 查询失败"""


class VMClient:
    """VictoriaMetrics HTTP API 客户端（单例复用连接池）"""

    _client: Optional[httpx.AsyncClient] = None

    @classmethod
    def _get_client(cls) -> httpx.AsyncClient:
        if cls._client is None or cls._client.is_closed:
            cls._client = httpx.AsyncClient(
                base_url=settings.VM_BASE_URL,
                timeout=settings.VM_QUERY_TIMEOUT,
            )
        return cls._client

    @classmethod
    async def close(cls) -> None:
        if cls._client is not None and not cls._client.is_closed:
            await cls._client.aclose()
            cls._client = None

    # ── 底层 API ──────────────────────────────────────────────────

    @staticmethod
    def _parse_series(raw: Dict[str, Any]) -> List[Dict[str, Any]]:
        """把 VM 返回的 result 数组规范为 [{metric, values|value}]"""
        return raw.get("data", {}).get("result", [])

    @classmethod
    async def query(cls, promql: str, at: Optional[float] = None) -> List[Dict[str, Any]]:
        """即时查询，返回当前时刻的 series 列表"""
        params: Dict[str, Any] = {"query": promql}
        if at is not None:
            params["time"] = at
        try:
            resp = await cls._get_client().get("/api/v1/query", params=params)
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as e:
            raise VMClientError(f"VM 即时查询失败: {e}") from e
        if data.get("status") != "success":
            raise VMClientError(f"VM 返回异常: {data.get('errorType')}")
        return cls._parse_series(data)

    @classmethod
    async def query_range(
        cls,
        promql: str,
        start: Optional[float] = None,
        end: Optional[float] = None,
        step: str = "60s",
    ) -> List[Dict[str, Any]]:
        """区间查询，返回 [{metric: {...}, values: [[ts, 'val'], ...]}]"""
        now = time.time()
        params: Dict[str, Any] = {
            "query": promql,
            "start": start if start is not None else now - 3600,
            "end": end if end is not None else now,
            "step": step,
        }
        try:
            resp = await cls._get_client().get("/api/v1/query_range", params=params)
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as e:
            raise VMClientError(f"VM 区间查询失败: {e}") from e
        if data.get("status") != "success":
            raise VMClientError(f"VM 返回异常: {data.get('errorType')}")
        return cls._parse_series(data)

    @classmethod
    async def is_available(cls) -> bool:
        """健康检查（供前端展示采集链路状态）"""
        try:
            resp = await cls._get_client().get("/health", timeout=2.0)
            return resp.status_code == 200
        except httpx.HTTPError:
            return False


# ── 指标语义层：前端语义名 → PromQL ──────────────────────────────

# 每个语义名的取值函数接收 instance_id，返回 PromQL 字符串
TREND_METRICS: Dict[str, Dict[str, str]] = {
    # name: {promql, unit, title}
    "qps": {
        "promql": 'rate(dbm_questions_total{{instance_id="{iid}"}}[5m])',
        "unit": "queries/s",
        "title": "QPS（每秒查询数）",
    },
    "connections": {
        "promql": 'dbm_connections_current{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "当前连接数",
    },
    "connection_usage_pct": {
        "promql": 'dbm_connections_current{{instance_id="{iid}"}} / clamp_min(dbm_connections_limit{{instance_id="{iid}"}}, 1) * 100',
        "unit": "%",
        "title": "连接使用率",
    },
    "threads_running": {
        "promql": 'dbm_connections_running{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "活跃线程数",
    },
    "slow_queries_rate": {
        "promql": 'rate(dbm_slow_queries_total{{instance_id="{iid}"}}[5m])',
        "unit": "queries/s",
        "title": "慢查询速率",
    },
    "buffer_pool_hit_ratio": {
        "promql": 'dbm_innodb_buffer_pool_hit_ratio{{instance_id="{iid}"}} * 100',
        "unit": "%",
        "title": "缓冲池命中率",
    },
    "lock_waits": {
        "promql": 'dbm_lock_waits_current{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "行锁等待数",
    },
    "disk_used": {
        "promql": 'dbm_disk_used_bytes{{instance_id="{iid}"}} / 1024 / 1024',
        "unit": "MB",
        "title": "数据磁盘占用",
    },
    "up": {
        "promql": 'dbm_up{{instance_id="{iid}"}}',
        "unit": "bool",
        "title": "实例连通性",
    },
    # ── 宿主机层（仅本机部署的实例有数据，远程实例返回空曲线）──
    "host_cpu": {
        "promql": 'dbm_host_cpu_percent{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "宿主机 CPU 使用率",
    },
    "host_iowait": {
        "promql": 'dbm_host_iowait_percent{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "宿主机 iowait 占比",
    },
    "host_mem": {
        "promql": 'dbm_host_mem_used_percent{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "宿主机内存使用率",
    },
    "host_disk_used": {
        "promql": 'dbm_host_disk_used_percent{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "宿主机磁盘使用率",
    },
    "host_disk_write": {
        "promql": 'dbm_host_disk_io_write_bytes_per_sec{{instance_id="{iid}"}}',
        "unit": "B/s",
        "title": "宿主机磁盘写入吞吐",
    },
    "host_disk_read": {
        "promql": 'dbm_host_disk_io_read_bytes_per_sec{{instance_id="{iid}"}}',
        "unit": "B/s",
        "title": "宿主机磁盘读取吞吐",
    },
}

# 区间范围 → (start_offset 秒, step)
RANGE_PRESETS: Dict[str, Any] = {
    "1h": (3600, "60s"),
    "24h": (86400, "5m"),
    "7d": (7 * 86400, "30m"),
}


def build_trend_promql(metric: str, instance_id: int) -> str:
    """按语义名构造 PromQL；未知指标抛 KeyError 由调用方转 400"""
    tpl = TREND_METRICS[metric]["promql"]
    return tpl.format(iid=instance_id)
