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

# 每个语义名对应一段 PromQL 模板（{iid} 会被替换成实例 ID）。
#
# `spec` 指向注册表里的指标名，有两个用途：
#   1. 按库类型过滤 —— PG 实例的下拉里不该出现「缓冲池脏页」（它没有 InnoDB）；
#   2. 让「趋势图能画哪些」与「采集了哪些」由同一份声明驱动，不再两边各写一遍。
# `category` 用注册表同一套语义类别，前端按它分组，加指标不用改前端。
#
# 需要标签的指标一律在这里聚合成单条曲线（min/sum）。前端趋势图目前是单曲线，
# 多系列要等画布支持多 y 轴/图例，到时候把 by() 加回来即可，不要为此改指标名。
TREND_METRICS: Dict[str, Dict[str, Any]] = {
    # ── 吞吐 ──
    "qps": {
        "promql": 'rate(dbm_questions_total{{instance_id="{iid}"}}[5m])',
        "unit": "queries/s",
        "title": "QPS（每秒查询数）",
        "spec": "dbm_questions_total",
        "category": "throughput",
    },
    "tps": {
        "promql": 'rate(dbm_commit_total{{instance_id="{iid}"}}[5m]) + rate(dbm_rollback_total{{instance_id="{iid}"}}[5m])',
        "unit": "tps",
        "title": "TPS（提交+回滚）",
        "spec": "dbm_commit_total",
        "category": "throughput",
        "note": "回滚也算事务，只统计 commit 会把「大量回滚」误读成业务量下降",
    },
    "read_qps": {
        "promql": 'rate(dbm_queries_read_total{{instance_id="{iid}"}}[5m])',
        "unit": "queries/s",
        "title": "读 QPS",
        "spec": "dbm_queries_read_total",
        "category": "throughput",
    },
    "write_qps": {
        "promql": 'rate(dbm_queries_write_total{{instance_id="{iid}"}}[5m])',
        "unit": "queries/s",
        "title": "写 QPS",
        "spec": "dbm_queries_write_total",
        "category": "throughput",
    },
    "full_scan_rate": {
        "promql": 'rate(dbm_full_scan_total{{instance_id="{iid}"}}[5m])',
        "unit": "次/s",
        "title": "全表扫描速率",
        "spec": "dbm_full_scan_total",
        "category": "throughput",
    },
    # ── 连接 ──
    "connections": {
        "promql": 'dbm_connections_current{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "当前连接数",
        "spec": "dbm_connections_current",
        "category": "connection",
    },
    "connection_usage_pct": {
        "promql": 'dbm_connections_current{{instance_id="{iid}"}} / clamp_min(dbm_connections_limit{{instance_id="{iid}"}}, 1) * 100',
        "unit": "%",
        "title": "连接使用率",
        "spec": "dbm_connections_current",
        "category": "connection",
    },
    "threads_running": {
        "promql": 'dbm_connections_running{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "活跃线程数",
        "spec": "dbm_connections_running",
        "category": "connection",
    },
    "threads_cached": {
        "promql": 'dbm_threads_cached{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "线程缓存空闲数",
        "spec": "dbm_threads_cached",
        "category": "connection",
    },
    # ── 延迟 ──
    "slow_queries_rate": {
        "promql": 'rate(dbm_slow_queries_total{{instance_id="{iid}"}}[5m])',
        "unit": "queries/s",
        "title": "慢查询速率",
        "spec": "dbm_slow_queries_total",
        "category": "latency",
    },
    "slow_query_ratio": {
        "promql": 'dbm_slow_query_ratio{{instance_id="{iid}"}} * 100',
        "unit": "%",
        "title": "慢查询占比",
        "spec": "dbm_slow_query_ratio",
        "category": "latency",
        "note": "slow_query_log 关闭时恒为 0，这个 0 是「没测」不是「没问题」",
    },
    "query_latency_ms": {
        "promql": 'dbm_query_latency_avg_seconds{{instance_id="{iid}"}} * 1000',
        "unit": "ms",
        "title": "语句平均耗时",
        "spec": "dbm_query_latency_avg_seconds",
        "category": "latency",
        "note": "自实例启动至今的累计平均，钝化严重，只看长期漂移",
    },
    # ── 缓存 ──
    "buffer_pool_hit_ratio": {
        "promql": 'dbm_innodb_buffer_pool_hit_ratio{{instance_id="{iid}"}} * 100',
        "unit": "%",
        "title": "缓冲池命中率",
        "spec": "dbm_innodb_buffer_pool_hit_ratio",
        "category": "cache",
    },
    "cache_hit_ratio": {
        "promql": 'dbm_cache_hit_ratio{{instance_id="{iid}"}} * 100',
        "unit": "%",
        "title": "缓存命中率",
        "spec": "dbm_cache_hit_ratio",
        "category": "cache",
        # MySQL 系同时采了 dbm_innodb_buffer_pool_hit_ratio（同一个量的历史名），
        # 不排除的话 MySQL 实例上会出现两张几乎一样的图 —— 读者会以为是两个指标
        "exclude_db_types": ("mysql", "tidb", "starrocks", "doris"),
        "note": "PostgreSQL / Oracle / OceanBase 的缓冲命中率；MySQL 系请看「缓冲池命中率」",
    },
    "cache_dirty_pct": {
        "promql": 'dbm_cache_dirty_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "缓冲池脏页占比",
        "spec": "dbm_cache_dirty_pct",
        "category": "cache",
    },
    "cache_used": {
        "promql": 'dbm_cache_used_bytes{{instance_id="{iid}"}} / 1024 / 1024',
        "unit": "MB",
        "title": "缓冲池使用量",
        "spec": "dbm_cache_used_bytes",
        "category": "cache",
    },
    "tmp_disk_pct": {
        "promql": 'dbm_tmp_disk_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "磁盘临时表占比",
        "spec": "dbm_tmp_disk_pct",
        "category": "cache",
    },
    "sort_disk_pct": {
        "promql": 'dbm_sort_disk_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "磁盘排序占比",
        "spec": "dbm_sort_disk_pct",
        "category": "cache",
    },
    "table_cache_hit": {
        "promql": 'dbm_table_cache_hit_ratio{{instance_id="{iid}"}} * 100',
        "unit": "%",
        "title": "表缓存命中率",
        "spec": "dbm_table_cache_hit_ratio",
        "category": "cache",
    },
    # ── 锁与事务 ──
    "lock_waits": {
        "promql": 'dbm_lock_waits_current{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "行锁等待数",
        "spec": "dbm_lock_waits_current",
        "category": "lock",
    },
    "lock_wait_time": {
        "promql": 'rate(dbm_lock_wait_seconds_total{{instance_id="{iid}"}}[5m])',
        "unit": "s/s",
        "title": "行锁等待时长速率",
        "spec": "dbm_lock_wait_seconds_total",
        "category": "lock",
    },
    "lock_wait_avg": {
        "promql": 'dbm_lock_wait_avg_seconds{{instance_id="{iid}"}} * 1000',
        "unit": "ms",
        "title": "行锁平均等待时长",
        "spec": "dbm_lock_wait_avg_seconds",
        "category": "lock",
    },
    "deadlock_rate": {
        "promql": 'increase(dbm_deadlocks_total{{instance_id="{iid}"}}[5m])',
        "unit": "次/5m",
        "title": "死锁次数（5 分钟增量）",
        "spec": "dbm_deadlocks_total",
        "category": "lock",
        "note": "用 increase 而不是 rate：死锁是稀疏事件，rate 会把一次死锁摊成一条永远不为 0 的细线",
    },
    "log_waits_rate": {
        "promql": 'rate(dbm_log_waits_total{{instance_id="{iid}"}}[5m])',
        "unit": "次/s",
        "title": "InnoDB 日志等待速率",
        "spec": "dbm_log_waits_total",
        "category": "transaction",
    },
    "rollback_ratio": {
        "promql": 'dbm_rollback_ratio{{instance_id="{iid}"}} * 100',
        "unit": "%",
        "title": "事务回滚率",
        "spec": "dbm_rollback_ratio",
        "category": "transaction",
    },
    # ── 错误 ──
    "conn_errors_rate": {
        "promql": 'sum(rate(dbm_conn_errors_total{{instance_id="{iid}"}}[5m]))',
        "unit": "次/s",
        "title": "连接失败速率（合计）",
        "spec": "dbm_conn_errors_total",
        "category": "error",
        "note": "max_connect 与 aborted 合计。要分因由时用 by (type) 查原始指标",
    },
    # ── 复制 ──
    "replication_delay": {
        "promql": 'dbm_replication_delay_seconds{{instance_id="{iid}"}}',
        "unit": "s",
        "title": "主备延迟",
        "spec": "dbm_replication_delay_seconds",
        "category": "replication",
        "note": "Seconds_Behind_Master；主库不输出该 series。M1 漏了这一项，"
                "健康分一直在用但它不在趋势可选清单里",
    },
    "repl_thread": {
        "promql": 'min(dbm_repl_thread_up{{instance_id="{iid}"}})',
        "unit": "bool",
        "title": "复制线程状态（io/sql 取低）",
        "spec": "dbm_repl_thread_up",
        "category": "replication",
        "note": "取 min：io 或 sql 任一停摆都算异常；主库无此 series，曲线为空",
    },
    # ── 容量 ──
    "disk_used": {
        "promql": 'dbm_disk_used_bytes{{instance_id="{iid}"}} / 1024 / 1024',
        "unit": "MB",
        "title": "数据磁盘占用",
        "spec": "dbm_disk_used_bytes",
        "category": "capacity",
    },
    "disk_used_pct": {
        "promql": 'dbm_disk_used_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "数据盘使用率",
        "spec": "dbm_disk_used_pct",
        "category": "capacity",
        "note": "判容量用这个，不是「数据磁盘占用」—— 后者是数据量绝对值",
    },
    "binlog_size": {
        "promql": 'dbm_binlog_bytes{{instance_id="{iid}"}} / 1024 / 1024',
        "unit": "MB",
        "title": "binlog 占用",
        "spec": "dbm_binlog_bytes",
        "category": "capacity",
    },
    # ── 可用性 ──
    "up": {
        "promql": 'dbm_up{{instance_id="{iid}"}}',
        "unit": "bool",
        "title": "实例连通性",
        "spec": "dbm_up",
        "category": "availability",
    },
    # ── 宿主机层（仅与采集器同机的实例有数据，远程实例曲线为空）──
    "host_cpu": {
        "promql": 'dbm_host_cpu_percent{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "宿主机 CPU 使用率",
        "spec": "dbm_host_cpu_percent",
        "category": "resource",
    },
    "host_iowait": {
        "promql": 'dbm_host_iowait_percent{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "宿主机 iowait 占比",
        "spec": "dbm_host_iowait_percent",
        "category": "resource",
    },
    "host_mem": {
        "promql": 'dbm_host_mem_used_percent{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "宿主机内存使用率",
        "spec": "dbm_host_mem_used_percent",
        "category": "resource",
    },
    "host_disk_used": {
        "promql": 'dbm_host_disk_used_percent{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "宿主机磁盘使用率",
        "spec": "dbm_host_disk_used_percent",
        "category": "resource",
    },
    "host_disk_write": {
        "promql": 'dbm_host_disk_io_write_bytes_per_sec{{instance_id="{iid}"}}',
        "unit": "B/s",
        "title": "宿主机磁盘写入吞吐",
        "spec": "dbm_host_disk_io_write_bytes_per_sec",
        "category": "resource",
    },
    "host_disk_read": {
        "promql": 'dbm_host_disk_io_read_bytes_per_sec{{instance_id="{iid}"}}',
        "unit": "B/s",
        "title": "宿主机磁盘读取吞吐",
        "spec": "dbm_host_disk_io_read_bytes_per_sec",
        "category": "resource",
    },
    # ── PostgreSQL 原生（M3）：只有 PG 才有的失效模式 ─────────────────────
    "pg_xid_age": {
        "promql": 'dbm_pg_xid_age{{instance_id="{iid}"}}',
        "unit": "xid",
        "title": "事务ID年龄（回卷风险）",
        "spec": "dbm_pg_xid_age",
        "category": "transaction",
        "note": "超过 10 亿必须安排 VACUUM FREEZE；接近 20 亿 PG 会直接拒绝写入，是停库级故障",
    },
    "pg_idle_in_transaction": {
        "promql": 'dbm_pg_idle_in_transaction{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "空闲事务会话数",
        "spec": "dbm_pg_idle_in_transaction",
        "category": "lock",
        "note": "持续 > 0 会阻塞 autovacuum 回收死元组，最终表现为表膨胀与磁盘暴涨",
    },
    "pg_long_transactions": {
        "promql": 'dbm_pg_long_transactions{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "长事务数（>5 分钟）",
        "spec": "dbm_pg_long_transactions",
        "category": "transaction",
        "note": "长事务持有 snapshot；DDL 被它阻塞时表现为「ALTER 卡住」，实际在等锁",
    },
    "pg_wal_rate": {
        "promql": 'rate(dbm_pg_wal_bytes_total{{instance_id="{iid}"}}[5m])',
        "unit": "B/s",
        "title": "WAL 生成速率",
        "spec": "dbm_pg_wal_bytes_total",
        "category": "transaction",
        "note": "突增多为大批量写入或 autovacuum 全表扫描；PG13 及以下没有该指标",
    },
    "pg_temp_rate": {
        "promql": 'rate(dbm_pg_temp_bytes_total{{instance_id="{iid}"}}[5m])',
        "unit": "B/s",
        "title": "临时文件写入速率",
        "spec": "dbm_pg_temp_bytes_total",
        "category": "capacity",
        "note": "持续不为 0 说明 work_mem 不足导致排序/哈希落盘，是磁盘打满的常见原因",
    },
    "pg_index_hit_ratio": {
        "promql": 'dbm_pg_index_hit_ratio{{instance_id="{iid}"}}',
        "unit": "ratio",
        "title": "索引缓存命中率",
        "spec": "dbm_pg_index_hit_ratio",
        "category": "cache",
        "note": "与表缓存命中率分开看：索引命中率骤降多为新增索引未预热或 shared_buffers 偏小",
    },
    "pg_repl_lag_bytes": {
        "promql": 'dbm_pg_repl_lag_bytes{{instance_id="{iid}"}}',
        "unit": "bytes",
        "title": "复制延迟（WAL 字节）",
        "spec": "dbm_pg_repl_lag_bytes",
        "category": "replication",
        "note": "比「延迟秒数」更准：秒数是瞬时采样，字节差反映真实积压",
    },
    # ── OceanBase 原生（M4）：MySQL 里根本没有的失效模式 ─────────────────
    "ob_memstore_pct": {
        "promql": 'dbm_ob_memstore_used_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "MemStore 使用率",
        "spec": "dbm_ob_memstore_used_pct",
        "category": "resource",
        "note": "接近 85% 会冻结写入：SQL 全超时但 CPU/连接数正常，最易误判为网络问题",
    },
    "ob_memstore_used": {
        "promql": 'dbm_ob_memstore_used_bytes{{instance_id="{iid}"}} / 1024 / 1024',
        "unit": "MB",
        "title": "MemStore 已用内存",
        "spec": "dbm_ob_memstore_used_bytes",
        "category": "resource",
        "note": "写入先落 MemStore，这条曲线决定触发转储的频率",
    },
    "ob_freeze_rate": {
        "promql": 'rate(dbm_ob_freeze_total{{instance_id="{iid}"}}[5m])',
        "unit": "次/s",
        "title": "MemStore 冻结速率",
        "spec": "dbm_ob_freeze_total",
        "category": "resource",
        "note": "转储频率突增 = 写入量突增或 MemStore 配额偏小；长期为 0 反而要确认写入是否真落在这个租户",
    },
    "ob_tenant_mem_pct": {
        "promql": 'dbm_ob_tenant_mem_used_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "租户内存水位",
        "spec": "dbm_ob_tenant_mem_used_pct",
        "category": "resource",
        "note": "含 SQL 执行、计划缓存等全部内存上下文；与 MemStore 是两个口径",
    },
    "ob_unit_cpu": {
        "promql": 'dbm_ob_unit_cpu_cores{{instance_id="{iid}"}}',
        "unit": "核",
        "title": "租户 CPU 配额",
        "spec": "dbm_ob_unit_cpu_cores",
        "category": "resource",
        "note": "OB 的 CPU 是租户配额，不是整机核数；判「CPU 打满」需要这个分母",
    },
    "ob_unit_mem": {
        "promql": 'dbm_ob_unit_mem_bytes{{instance_id="{iid}"}} / 1024 / 1024 / 1024',
        "unit": "GB",
        "title": "租户内存配额",
        "spec": "dbm_ob_unit_mem_bytes",
        "category": "resource",
    },
    "ob_ls_no_leader": {
        "promql": 'dbm_ob_ls_leader_missing{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "无主日志流（LS）数",
        "spec": "dbm_ob_ls_leader_missing",
        "category": "replication",
        "note": "无主 LS 上的分区直接不可写（不是变慢），且不体现在连接数与慢查询里",
    },
    "ob_server_disk_pct": {
        "promql": 'dbm_ob_server_disk_used_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "observer 数据盘使用率",
        "spec": "dbm_ob_server_disk_used_pct",
        "category": "capacity",
        "note": "需 sys 租户连接才能读到集群磁盘视图；业务租户下为空是正常的",
    },
    "ob_server_down": {
        "promql": 'dbm_ob_server_down{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "非 ACTIVE 的 observer 数",
        "spec": "dbm_ob_server_down",
        "category": "availability",
        "note": "单节点故障时服务可能仍可用（多副本），但已失去冗余",
    },
    "ob_compaction_pending": {
        "promql": 'dbm_ob_compaction_pending{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "未完成合并任务数",
        "spec": "dbm_ob_compaction_pending",
        "category": "capacity",
        "note": "合并是 OB 回收多版本的唯一途径，长期卡住会让磁盘只增不减；日常应接近 0",
    },
    "ob_slow_sql": {
        "promql": 'dbm_ob_slow_sql_recent{{instance_id="{iid}"}}',
        "unit": "条/5m",
        "title": "慢 SQL 数（近 5 分钟）",
        "spec": "dbm_ob_slow_sql_recent",
        "category": "latency",
        "note": "窗口计数不是 counter：审计表是环形缓冲，条数会下降，不能用 rate()",
    },
    "ob_sql_error_ratio": {
        "promql": 'dbm_ob_sql_error_ratio{{instance_id="{iid}"}} * 100',
        "unit": "%",
        "title": "SQL 执行失败占比",
        "spec": "dbm_ob_sql_error_ratio",
        "category": "error",
        "note": "含超时（-4012/-4013）与队列满（-4040）；窗口内无样本时不输出",
    },
    "ob_queue_time": {
        "promql": 'dbm_ob_queue_time_avg_seconds{{instance_id="{iid}"}} * 1000',
        "unit": "ms",
        "title": "SQL 平均排队耗时",
        "spec": "dbm_ob_queue_time_avg_seconds",
        "category": "latency",
        "note": "排队涨而执行不涨 = 租户 CPU/线程配额被打满，此时加索引无用",
    },
    # ── Oracle 原生（M5）：AAS / SGA·PGA / 游标 是 Oracle 独有的故障入口 ──
    "ora_instance_open": {
        "promql": 'dbm_ora_instance_open{{instance_id="{iid}"}}',
        "unit": "bool",
        "title": "实例 OPEN 状态",
        "spec": "dbm_ora_instance_open",
        "category": "availability",
        "note": "0 表示 MOUNTED/STARTED：进程活着、监听通，但业务 SQL 全报 ORA-01034",
    },
    "ora_aas": {
        "promql": 'dbm_ora_aas{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "平均活跃会话数（AAS）",
        "spec": "dbm_ora_aas",
        "category": "latency",
        "note": "与 CPU 核数直接可比：AAS 持续大于核数即排队；取自 V$SYSMETRIC 60 秒窗口",
    },
    "ora_db_cpu_pct": {
        "promql": 'dbm_ora_db_cpu_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "数据库 CPU 占比（CPU/DB Time）",
        "spec": "dbm_ora_db_cpu_pct",
        "category": "resource",
        "note": "比例高说明瓶颈在计算（该优化 SQL）；低说明时间花在等待（该看 IO/锁）",
    },
    "ora_sga": {
        "promql": 'dbm_ora_sga_bytes{{instance_id="{iid}"}} / 1024 / 1024',
        "unit": "MB",
        "title": "SGA 大小",
        "spec": "dbm_ora_sga_bytes",
        "category": "resource",
        "note": "含 buffer cache / shared pool / redo buffer；由 sga_target 或 memory_target 管理",
    },
    "ora_pga": {
        "promql": 'dbm_ora_pga_allocated_bytes{{instance_id="{iid}"}} / 1024 / 1024',
        "unit": "MB",
        "title": "PGA 已分配",
        "spec": "dbm_ora_pga_allocated_bytes",
        "category": "resource",
        "note": "接近 pga_aggregate_limit 会出 ORA-04036，表现为大查询集体失败",
    },
    "ora_open_cursors": {
        "promql": 'dbm_ora_open_cursors_used_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "游标使用率",
        "spec": "dbm_ora_open_cursors_used_pct",
        "category": "connection",
        "note": "超过 80% 后应用开始收 ORA-01000；调大 open_cursors 只是把问题推后",
    },
    "ora_process_pct": {
        "promql": 'dbm_ora_process_usage_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "进程数使用率",
        "spec": "dbm_ora_process_usage_pct",
        "category": "connection",
        "note": "Oracle 是多进程模型，打满后新连接直接 ORA-00020，已有连接不受影响",
    },
    "ora_blocked": {
        "promql": 'dbm_ora_blocked_sessions{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "被阻塞会话数",
        "spec": "dbm_ora_blocked_sessions",
        "category": "lock",
        "note": "V$SESSION.blocking_session 非空计数，与「锁等待次数」区分：这里只数有人在等",
    },
    "ora_max_block": {
        "promql": 'dbm_ora_max_block_seconds{{instance_id="{iid}"}}',
        "unit": "s",
        "title": "最长阻塞时长",
        "spec": "dbm_ora_max_block_seconds",
        "category": "lock",
        "note": "数量少但时长持续增长 = 有人持锁不放手，必须立刻定位，否则连锁拖垮连接池",
    },
    "ora_hard_parse": {
        "promql": 'dbm_ora_hard_parse_ratio{{instance_id="{iid}"}} * 100',
        "unit": "%",
        "title": "硬解析占比",
        "spec": "dbm_ora_hard_parse_ratio",
        "category": "throughput",
        "note": "长期 > 10% 说明没绑变量：CPU 高、共享池碎片化、并发上不去",
    },
    "ora_library_hit": {
        "promql": 'dbm_ora_library_cache_hit_ratio{{instance_id="{iid}"}} * 100',
        "unit": "%",
        "title": "Library Cache 命中率",
        "spec": "dbm_ora_library_cache_hit_ratio",
        "category": "cache",
        "note": "看的是 SQL 执行计划缓存，不是数据块；与 buffer cache 命中率是两件事",
    },
    "ora_tablespace_max": {
        "promql": 'dbm_ora_tablespace_max_used_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "最满表空间使用率",
        "spec": "dbm_ora_tablespace_max_used_pct",
        "category": "capacity",
        "note": "合计 40% 而其中某个 95% 是常见形态，所以要看最大值而不是全库合计",
    },
    "ora_undo": {
        "promql": 'dbm_ora_undo_used_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "UNDO 表空间使用率",
        "spec": "dbm_ora_undo_used_pct",
        "category": "transaction",
        "note": "用满会 ORA-30036；伴随长事务时只读查询也开始报 ORA-01555",
    },
    "ora_redo_rate": {
        "promql": 'rate(dbm_ora_redo_bytes_total{{instance_id="{iid}"}}[5m]) / 1024 / 1024',
        "unit": "MB/s",
        "title": "Redo 生成速率",
        "spec": "dbm_ora_redo_bytes_total",
        "category": "transaction",
        "note": "直接决定归档量与 DataGuard 带宽；突增多来自批量 DML 或索引维护",
    },
    "ora_dg_transport": {
        "promql": 'dbm_ora_dg_transport_lag_seconds{{instance_id="{iid}"}}',
        "unit": "s",
        "title": "DG 日志传输延迟",
        "spec": "dbm_ora_dg_transport_lag_seconds",
        "category": "replication",
        "note": "传输延迟大 = 网络/带宽；应用延迟（标准层 replication_delay）大 = 备库回放跟不上",
    },
    "ora_invalid_objects": {
        "promql": 'dbm_ora_invalid_objects{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "失效对象数",
        "spec": "dbm_ora_invalid_objects",
        "category": "error",
        "note": "多数会在首次访问时自动重编译；持续不降的对象要人工编译，否则随机 ORA-04063",
    },
    "ora_alerts": {
        "promql": 'dbm_ora_outstanding_alerts{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "未处理告警数",
        "spec": "dbm_ora_outstanding_alerts",
        "category": "error",
        "note": "DBA_OUTSTANDING_ALERTS，含归档区满/快照过旧/表空间不足，比 ORA- 错误码更早暴露",
    },
}

#: 宿主机指标只在实例与采集器同机时才有数据。趋势下拉里单独分组并标注，
#: 避免运维在远程实例上选到一条永远空白的曲线然后怀疑采集坏了。
HOST_TREND_PREFIX = "host_"


def available_trends(db_type: Optional[str] = None) -> List[Dict[str, Any]]:
    """按库类型过滤 + 按语义类别分组，供前端趋势下拉直接渲染。

    过滤依据是 `spec` 在注册表里是否适用该库类型：PG 实例不会列出
    「缓冲池脏页占比」，MySQL 实例会。没有 `spec` 的项（理论上不该有）一律保留，
    宁可多显示一个空曲线，也不要因为漏字段把整组指标藏起来。
    """
    from services.metrics import supports
    from services.metrics.spec import CATEGORIES

    groups: Dict[str, List[Dict[str, Any]]] = {}
    for key, meta in TREND_METRICS.items():
        spec_name = meta.get("spec")
        if db_type and spec_name and not supports(str(spec_name), db_type):
            continue
        # 同一个量在两个库上有两个名字时（MySQL 的 innodb_buffer_pool_hit_ratio vs
        # 标准层 cache_hit_ratio），用白名单排掉重复的那一侧，避免画出两张一样的图
        excluded = meta.get("exclude_db_types") or ()
        if db_type and db_type.lower() in excluded:
            continue
        cat = str(meta.get("category") or "meta")
        groups.setdefault(cat, []).append({
            "key": key,
            "label": meta.get("title") or key,
            "unit": meta.get("unit"),
            "note": meta.get("note", ""),
            "host_only": key.startswith(HOST_TREND_PREFIX),
        })

    # 按 CATEGORIES 的定义顺序输出：从「能不能用」到「用得怎么样」，
    # 与指标目录页保持一致，读者不用记两套顺序。
    ordered: List[Dict[str, Any]] = []
    for ckey, clabel in CATEGORIES.items():
        items = groups.get(ckey)
        if items:
            ordered.append({"category": ckey, "label": clabel, "items": items})
    return ordered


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
