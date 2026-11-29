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
    # ── MGR（组复制）──
    # MGR 节点上上面的 replication_delay / repl_thread 都是空的（SHOW REPLICA STATUS
    # 返回空集），所以这一组不是补充，而是 MGR 场景下唯一可用的复制健康信号。
    "mgr_members_online": {
        "promql": 'dbm_mysql_mgr_members_online{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "MGR 在线成员数",
        "spec": "dbm_mysql_mgr_members_online",
        "category": "replication",
        "note": "3 节点组降到 1 = 已失去多数派；降到 2 仍可写但已无冗余",
    },
    "mgr_majority_ok": {
        "promql": 'dbm_mysql_mgr_majority_ok{{instance_id="{iid}"}}',
        "unit": "bool",
        "title": "MGR 是否达到多数派",
        "spec": "dbm_mysql_mgr_majority_ok",
        "category": "replication",
        "note": "0 = 组已冻结全部写入（block all updates）。这是 MGR 最致命的状态，"
                "比延迟严重一个数量级",
    },
    "mgr_applier_queue": {
        "promql": 'dbm_mysql_mgr_applier_queue{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "MGR 待 apply 事务数",
        "spec": "dbm_mysql_mgr_applier_queue",
        "category": "replication",
        "note": "MGR 里最接近「复制延迟」的信号 —— 组复制没有 Seconds_Behind_Source",
    },
    "mgr_queue_transactions": {
        "promql": 'dbm_mysql_mgr_queue_transactions{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "MGR 认证队列积压",
        "spec": "dbm_mysql_mgr_queue_transactions",
        "category": "replication",
        "note": "持续 >0 会通过 flow_control 反压 primary，表现为业务写入变慢而不是报错",
    },
    "mgr_orphan_writable": {
        # 两个条件必须同时成立：不在组内(is_member=0) 且 没开超级只读(super_read_only=0)。
        # 这是「脱离集群却仍可写」——写入的数据永远进不了组，是最危险的分叉来源。
        # 单看 is_member=0 会误伤正常停机；单看 super_read_only=0 会误伤正常主库。
        "promql": '(dbm_mysql_mgr_is_member{{instance_id="{iid}"}} == 0) '
                  'and (dbm_mysql_super_read_only{{instance_id="{iid}"}} == 0)',
        "unit": "bool",
        "title": "MGR 游离节点仍可写",
        "spec": "dbm_mysql_mgr_is_member",
        "category": "replication",
        "note": "1 = 该节点已脱离组但未置只读。MGR 的 exit_state_action=READ_ONLY "
                "只在「运行中被踢出」时生效，重启后插件未启动则保护消失，"
                "节点会以可写状态裸奔",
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
    # ── MongoDB 原生（M6）：MongoDB 的故障几乎都在 WiredTiger 缓存与 oplog 上 ──
    "mongo_wt_cache_pct": {
        "promql": 'dbm_mongo_wt_cache_used_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "WiredTiger 缓存使用率",
        "spec": "dbm_mongo_wt_cache_used_pct",
        "category": "cache",
        "note": "85% 以上进入 eviction 抖动：写入变慢但 CPU 不高，最容易误判为「磁盘慢」",
    },
    "mongo_wt_dirty_pct": {
        "promql": 'dbm_mongo_wt_cache_dirty_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "WiredTiger 脏页占比",
        "spec": "dbm_mongo_wt_cache_dirty_pct",
        "category": "cache",
        "note": "默认 eviction_dirty_trigger=20%；长期高于它就说明刷盘跟不上写入",
    },
    "mongo_wt_cache_max": {
        "promql": 'dbm_mongo_wt_cache_max_bytes{{instance_id="{iid}"}} / 1024 / 1024',
        "unit": "MB",
        "title": "WiredTiger 缓存上限",
        "spec": "dbm_mongo_wt_cache_max_bytes",
        "category": "cache",
        "note": "容器里常因 cgroup 限制被压到几百 MB：「内存没用满却频繁刷盘」看这里",
    },
    "mongo_conn_used_pct": {
        "promql": 'dbm_mongo_connections_used_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "连接使用率（按实时余量）",
        "spec": "dbm_mongo_connections_used_pct",
        "category": "connection",
        "note": "MongoDB 没有静态 max_connections，分母是 current+available",
    },
    "mongo_queue": {
        "promql": 'dbm_mongo_queue_depth{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "全局锁等待队列",
        "spec": "dbm_mongo_queue_depth",
        "category": "lock",
        "note": "持续大于 0 = 有长事务/长查询压着全局锁；瞬时抖动不必处理",
    },
    "mongo_cursors": {
        "promql": 'dbm_mongo_cursors_open{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "打开游标数",
        "spec": "dbm_mongo_cursors_open",
        "category": "resource",
        "note": "只涨不降说明应用没关游标（或用了 noTimeout），过万会内存上涨",
    },
    "mongo_oplog_window": {
        "promql": 'dbm_mongo_oplog_window_seconds{{instance_id="{iid}"}} / 3600',
        "unit": "h",
        "title": "oplog 窗口",
        "spec": "dbm_mongo_oplog_window_seconds",
        "category": "replication",
        "note": "小于「一次全量备份+恢复」耗时 → 新节点/灾备恢复必然失败，需扩 oplog",
    },
    "mongo_index_size": {
        "promql": 'dbm_mongo_index_size_bytes{{instance_id="{iid}"}} / 1024 / 1024',
        "unit": "MB",
        "title": "索引占用（默认库）",
        "spec": "dbm_mongo_index_size_bytes",
        "category": "capacity",
        "note": "只统计实例配置的默认库（未配置时取最大业务库），按 300s 缓存",
    },
    "mongo_page_faults": {
        "promql": 'rate(dbm_mongo_page_faults_total{{instance_id="{iid}"}}[5m])',
        "unit": "次/s",
        "title": "缺页中断速率",
        "spec": "dbm_mongo_page_faults_total",
        "category": "resource",
        "note": "飙升说明工作集超出物理内存，此时缓存使用率可能仍很低",
    },
    "mongo_net_out": {
        "promql": 'rate(dbm_mongo_net_out_bytes_total{{instance_id="{iid}"}}[5m]) / 1024 / 1024',
        "unit": "MB/s",
        "title": "网络出流量",
        "spec": "dbm_mongo_net_out_bytes_total",
        "category": "resource",
        "note": "出流量远大于入流量通常意味着一次没走索引的全集合扫描",
    },
    # ── Redis 原生（M6）：单线程，内存与阻塞就是全部 ──
    "redis_used_memory": {
        "promql": 'dbm_redis_used_memory_bytes{{instance_id="{iid}"}} / 1024 / 1024',
        "unit": "MB",
        "title": "逻辑内存占用",
        "spec": "dbm_redis_used_memory_bytes",
        "category": "resource",
        "note": "不含碎片；判容器 OOM 要看 RSS（另一条曲线）",
    },
    "redis_memory_pct": {
        "promql": 'dbm_redis_memory_used_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "内存使用率（对 maxmemory）",
        "spec": "dbm_redis_memory_used_pct",
        "category": "resource",
        "note": "maxmemory=0（不限）时没有曲线：没有分母就不该有百分比",
    },
    "redis_rss": {
        "promql": 'dbm_redis_used_memory_rss_bytes{{instance_id="{iid}"}} / 1024 / 1024',
        "unit": "MB",
        "title": "物理内存（RSS）",
        "spec": "dbm_redis_used_memory_rss_bytes",
        "category": "resource",
        "note": "容器限额看这个：RSS 超限会被 OOM Killer 杀掉，而逻辑内存可能只有 70%",
    },
    "redis_frag": {
        "promql": 'dbm_redis_mem_fragmentation_ratio{{instance_id="{iid}"}}',
        "unit": "ratio",
        "title": "内存碎片率",
        "spec": "dbm_redis_mem_fragmentation_ratio",
        "category": "resource",
        "note": ">1.5 碎片严重；<1 已被 swap，延迟会抖动数倍。jemalloc 下天生偏高",
    },
    "redis_ops": {
        "promql": 'dbm_redis_ops_per_sec{{instance_id="{iid}"}}',
        "unit": "ops/s",
        "title": "瞬时 OPS",
        "spec": "dbm_redis_ops_per_sec",
        "category": "throughput",
        "note": "单线程约 10 万到顶；OPS 掉而 CPU 满 = 有慢命令（KEYS / 大 key）",
    },
    "redis_evicted_rate": {
        "promql": 'rate(dbm_redis_evicted_keys_total{{instance_id="{iid}"}}[5m])',
        "unit": "keys/s",
        "title": "淘汰速率",
        "spec": "dbm_redis_evicted_keys_total",
        "category": "cache",
        "note": ">0 就是在丢数据。很多团队只看内存百分比，看不到这个计数器",
    },
    "redis_expired_rate": {
        "promql": 'rate(dbm_redis_expired_keys_total{{instance_id="{iid}"}}[5m])',
        "unit": "keys/s",
        "title": "过期删除速率",
        "spec": "dbm_redis_expired_keys_total",
        "category": "cache",
        "note": "突然飙升通常是批量写入时 TTL 设成同一个值",
    },
    "redis_rejected_rate": {
        "promql": 'rate(dbm_redis_rejected_connections_total{{instance_id="{iid}"}}[5m])',
        "unit": "conn/s",
        "title": "被拒绝连接速率",
        "spec": "dbm_redis_rejected_connections_total",
        "category": "error",
        "note": ">0 就是 maxclients 打满：客户端报 timeout，而 Redis 自身毫无日志",
    },
    "redis_keys": {
        "promql": 'dbm_redis_keys{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "key 总数",
        "spec": "dbm_redis_keys",
        "category": "capacity",
        "note": "暴涨通常是没设 TTL，或按用户 ID 拼了无限增长的 key",
    },
    "redis_blocked": {
        "promql": 'dbm_redis_blocked_clients{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "阻塞客户端数",
        "spec": "dbm_redis_blocked_clients",
        "category": "lock",
        "note": "BLPOP/BRPOP/WAIT 会一直挂着；持续增长说明阻塞队列占满了连接",
    },
    "redis_slowlog": {
        "promql": 'dbm_redis_slowlog_len{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "慢日志条数",
        "spec": "dbm_redis_slowlog_len",
        "category": "latency",
        "note": "定长环形缓冲（默认 128），等于上限说明慢命令一直没停",
    },
    "redis_connected_slaves": {
        "promql": 'dbm_redis_connected_slaves{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "已连接从节点数",
        "spec": "dbm_redis_connected_slaves",
        "category": "replication",
        "note": "从预期数量掉下来 = 复制断了，但主节点仍可写（最危险的一种「正常」）",
    },
    "redis_fork_seconds": {
        "promql": 'dbm_redis_latest_fork_seconds{{instance_id="{iid}"}}',
        "unit": "s",
        "title": "最近一次 fork 耗时",
        "spec": "dbm_redis_latest_fork_seconds",
        "category": "latency",
        "note": "fork 期间主线程阻塞；超过 1 秒就是「准点卡顿」的来源",
    },
    # ── ClickHouse 原生（M6）：too many parts 与副本只读 ──
    "ck_parts": {
        "promql": 'dbm_ck_parts_count{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "active part 数",
        "spec": "dbm_ck_parts_count",
        "category": "capacity",
        "note": "单分区过 300 就接近 too many parts 拒绝写入：写入批次太小",
    },
    "ck_merges": {
        "promql": 'dbm_ck_merges_running{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "正在合并数",
        "spec": "dbm_ck_merges_running",
        "category": "resource",
        "note": "长期打满 background_pool_size 且 parts 仍在涨 = 合并能力不足",
    },
    "ck_mutations": {
        "promql": 'dbm_ck_mutations_running{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "正在执行的 mutation 数",
        "spec": "dbm_ck_mutations_running",
        "category": "resource",
        "note": "ALTER UPDATE/DELETE 会重写 part；用它做数据清理应改成分区 DROP",
    },
    "ck_delayed_inserts": {
        "promql": 'dbm_ck_delayed_inserts{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "被延迟的 INSERT 数",
        "spec": "dbm_ck_delayed_inserts",
        "category": "throughput",
        "note": ">0 已进入限流写入，是 too many parts 的前兆（瞬时值，看持续 1 分钟）",
    },
    "ck_replicas_readonly": {
        "promql": 'dbm_ck_replicas_readonly{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "只读副本数",
        "spec": "dbm_ck_replicas_readonly",
        "category": "replication",
        "note": ">0 时该副本仍能查询但无法写入，且读请求不会报错 —— 最易漏的故障",
    },
    "ck_replicas_queue": {
        "promql": 'dbm_ck_replicas_queue{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "副本复制队列积压",
        "spec": "dbm_ck_replicas_queue",
        "category": "replication",
        "note": "取 max 而非 sum：一台积压不会因为另一台健康被稀释",
    },
    "ck_mark_hit": {
        "promql": 'dbm_ck_mark_cache_hit_ratio{{instance_id="{iid}"}} * 100',
        "unit": "%",
        "title": "Mark Cache 命中率",
        "spec": "dbm_ck_mark_cache_hit_ratio",
        "category": "cache",
        "note": "缓存的是索引标记（.mrk），不是数据块；低 = 每次都要读盘找偏移",
    },
    "ck_memory": {
        "promql": 'dbm_ck_memory_used_bytes{{instance_id="{iid}"}} / 1024 / 1024',
        "unit": "MB",
        "title": "进程跟踪内存",
        "spec": "dbm_ck_memory_used_bytes",
        "category": "resource",
        "note": "ClickHouse 自己统计的分配量，不含 jemalloc 碎片",
    },
    "ck_data_size": {
        "promql": 'dbm_ck_data_size_bytes{{instance_id="{iid}"}} / 1024 / 1024 / 1024',
        "unit": "GB",
        "title": "数据占用（active part）",
        "spec": "dbm_ck_data_size_bytes",
        "category": "capacity",
        "note": "不含合并中的临时 part（那部分会双份占盘）",
    },
    "ck_slow_recent": {
        "promql": 'dbm_ck_slow_queries_recent{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "近 5 分钟慢查询数",
        "spec": "dbm_ck_slow_queries_recent",
        "category": "latency",
        "note": "来自 system.query_log 窗口；query_log 关闭时没有曲线",
    },
    "ck_query_err_ratio": {
        "promql": 'dbm_ck_query_error_ratio{{instance_id="{iid}"}} * 100',
        "unit": "%",
        "title": "查询失败占比",
        "spec": "dbm_ck_query_error_ratio",
        "category": "error",
        "note": "窗口内无完成查询时不输出：0% 会被读成「正常」，真相是「没数据」",
    },
    "ck_longest_query": {
        "promql": 'dbm_ck_longest_query_seconds{{instance_id="{iid}"}}',
        "unit": "s",
        "title": "最久运行查询",
        "spec": "dbm_ck_longest_query_seconds",
        "category": "latency",
        "note": "ClickHouse 默认不限单查询时长；持续很大说明有失控的大查询",
    },
    # ── 达梦 DM8 原生（M6）：归档模式与表空间是国产化项目验收重点 ──
    "dm_tablespace_max": {
        "promql": 'dbm_dm_tablespace_max_used_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "最满表空间使用率",
        "spec": "dbm_dm_tablespace_max_used_pct",
        "category": "capacity",
        "note": "取最大值：一个表空间满了就会写入失败，被平均值掩盖就发现不了",
    },
    "dm_session_waiting": {
        "promql": 'dbm_dm_session_waiting{{instance_id="{iid}"}}',
        "unit": "count",
        "title": "等待中会话数",
        "spec": "dbm_dm_session_waiting",
        "category": "lock",
        "note": "含锁/IO/网络等待；V$LOCK 读不到时的兜底信号",
    },
    "dm_arch_mode": {
        "promql": 'dbm_dm_arch_mode_on{{instance_id="{iid}"}}',
        "unit": "bool",
        "title": "归档模式",
        "spec": "dbm_dm_arch_mode_on",
        "category": "availability",
        "note": "达梦默认不开归档：不开就无法时间点恢复、无法搭实时主备",
    },
    "dm_instance_ok": {
        "promql": 'dbm_dm_instance_ok{{instance_id="{iid}"}}',
        "unit": "bool",
        "title": "实例 OPEN 状态",
        "spec": "dbm_dm_instance_ok",
        "category": "availability",
        "note": "与 dbm_up 不同：能连上但停在 MOUNT 时，业务表不可读写",
    },
    # ── M7：TiDB 原生（复制靠 Raft，看的是 region/peer 而不是主从线程）──
    "tidb_store_down": {
        "promql": 'dbm_tidb_store_down{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "TiKV store 掉线数",
        "spec": "dbm_tidb_store_down",
        "category": "availability",
        "note": "多副本下服务可能仍可用，但冗余已失去；再掉一个就会丢 region",
    },
    "tidb_store_used": {
        "promql": 'dbm_tidb_store_used_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "TiKV 集群容量水位",
        "spec": "dbm_tidb_store_used_pct",
        "category": "capacity",
        "note": "集群级数据盘水位，不是宿主机磁盘（TiKV 常驻另一台机器）",
    },
    "tidb_region_no_leader": {
        "promql": 'dbm_tidb_region_no_leader{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "无 LEADER 的 region 数",
        "spec": "dbm_tidb_region_no_leader",
        "category": "replication",
        "note": "无主 region 上的读写直接失败或长时间重试，QPS/连接数看不出来",
    },
    "tidb_region_down": {
        "promql": 'dbm_tidb_region_peer_down{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "异常副本（peer）数",
        "spec": "dbm_tidb_region_peer_down",
        "category": "replication",
        "note": "副本维度不是 region 维度：一个 region 3 副本挂 2 个会算 2",
    },
    "tidb_region_count": {
        "promql": 'dbm_tidb_store_region_count{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "region 总数",
        "spec": "dbm_tidb_store_region_count",
        "category": "capacity",
        "note": "持续增长说明表/分区拆得太细，会推高 PD 调度压力",
    },
    "tidb_gc_age": {
        "promql": 'dbm_tidb_gc_safe_point_age_seconds{{instance_id="{iid}"}} / 3600',
        "unit": "小时",
        "title": "GC safe point 落后时长",
        "spec": "dbm_tidb_gc_safe_point_age_seconds",
        "category": "transaction",
        "note": "正常是分钟级；停住 → MVCC 历史版本只增不减 → TiKV 磁盘只涨不降",
    },
    "tidb_ddl_pending": {
        "promql": 'dbm_tidb_ddl_jobs_pending{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "未完成 DDL 任务数",
        "spec": "dbm_tidb_ddl_jobs_pending",
        "category": "lock",
        "note": "DDL 是串行的：一个 job 卡住会阻塞后面所有 DDL，业务侧表现为发布卡住",
    },
    "tidb_ddl_max_age": {
        "promql": 'dbm_tidb_ddl_job_max_age_seconds{{instance_id="{iid}"}} / 60',
        "unit": "分钟",
        "title": "最老 DDL 已运行时长",
        "spec": "dbm_tidb_ddl_job_max_age_seconds",
        "category": "lock",
        "note": "「3 个 job 在跑」和「1 个跑了 30 分钟没动」是两件事，后者才是卡住",
    },
    "tidb_trx_lock_waiting": {
        "promql": 'dbm_tidb_trx_lock_waiting{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "锁等待事务数",
        "spec": "dbm_tidb_trx_lock_waiting",
        "category": "lock",
        "note": "TIDB_TRX 里 state=LockWaiting；TiDB 没有 Innodb_row_lock_current_waits",
    },
    "tidb_trx_mem": {
        "promql": 'dbm_tidb_trx_max_mem_bytes{{instance_id="{iid}"}} / 1048576',
        "unit": "MB",
        "title": "单事务最大内存缓冲",
        "spec": "dbm_tidb_trx_max_mem_bytes",
        "category": "resource",
        "note": "大事务会拖慢整个 TiKV，而慢查询里每条 SQL 都很快，看不出来",
    },
    "tidb_slow_query": {
        "promql": 'dbm_tidb_slow_query_recent{{instance_id="{iid}"}}',
        "unit": "条/5min",
        "title": "慢查询数（5 分钟窗口）",
        "spec": "dbm_tidb_slow_query_recent",
        "category": "latency",
        "note": "来自 SLOW_QUERY，慢日志关闭时没有数据（不是 0）",
    },
    "tidb_cop_wait": {
        "promql": 'dbm_tidb_coprocessor_wait_avg_seconds{{instance_id="{iid}"}} * 1000',
        "unit": "ms",
        "title": "Coprocessor 平均等待",
        "spec": "dbm_tidb_coprocessor_wait_avg_seconds",
        "category": "latency",
        "note": "高说明慢在等 TiKV（锁冲突/热点），加索引无用",
    },
    # ── M7：StarRocks 原生（BE / tablet / 导入）──
    "sr_backend_down": {
        "promql": 'dbm_sr_backend_down{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "BE 掉线数",
        "spec": "dbm_sr_backend_down",
        "category": "availability",
        "note": "BE 是数据落盘节点：副本不足时查询直接失败而不是变慢",
    },
    "sr_fe_down": {
        "promql": 'dbm_sr_fe_down{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "FE 异常节点数",
        "spec": "dbm_sr_fe_down",
        "category": "availability",
        "note": "Master FE 挂掉且无 follower 时，所有 DDL 与导入失败",
    },
    "sr_backend_used": {
        "promql": 'dbm_sr_backend_used_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "最满 BE 的磁盘使用率",
        "spec": "dbm_sr_backend_used_pct",
        "category": "capacity",
        "note": "取最大值不取平均：一个 BE 打满就足以让导入失败",
    },
    "sr_disk_skew": {
        "promql": 'dbm_sr_disk_skew_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "BE 之间磁盘差异",
        "spec": "dbm_sr_disk_skew_pct",
        "category": "capacity",
        "note": "持续偏高说明分区/桶没打散，或下线节点后重分布未完成",
    },
    "sr_tablet_count": {
        "promql": 'dbm_sr_tablet_count{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "tablet 总数",
        "spec": "dbm_sr_tablet_count",
        "category": "capacity",
    },
    "sr_tablet_skew": {
        "promql": 'dbm_sr_tablet_skew_ratio{{instance_id="{iid}"}}',
        "unit": "倍",
        "title": "tablet 分布倾斜度",
        "spec": "dbm_sr_tablet_skew_ratio",
        "category": "capacity",
        "note": "最多 / 平均。倾斜时该节点先成瓶颈，而整体 CPU 看起来并不高",
    },
    "sr_partition_count": {
        "promql": 'dbm_sr_partition_count{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "分区总数",
        "spec": "dbm_sr_partition_count",
        "category": "capacity",
    },
    "sr_unhealthy_tablet": {
        "promql": 'dbm_sr_unhealthy_tablet{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "待修复 tablet 数",
        "spec": "dbm_sr_unhealthy_tablet",
        "category": "availability",
        "note": "持续 > 0 说明副本自愈跟不上，查询仍成功但随时可能失败",
    },
    "sr_load_pending": {
        "promql": 'dbm_sr_load_pending{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "导入积压任务数",
        "spec": "dbm_sr_load_pending",
        "category": "throughput",
        "note": "监控全绿但报表数据不再更新的典型原因",
    },
    "sr_load_failed": {
        "promql": 'dbm_sr_load_failed_recent{{instance_id="{iid}"}}',
        "unit": "个/小时",
        "title": "导入失败数（1 小时窗口）",
        "spec": "dbm_sr_load_failed_recent",
        "category": "error",
        "note": "批量失败先看 BE 磁盘水位；窗口内无导入任务时不输出",
    },
    # ── M7：Doris 原生（无导入指标：没有 information_schema.loads）──
    "doris_backend_down": {
        "promql": 'dbm_doris_backend_down{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "BE 掉线数",
        "spec": "dbm_doris_backend_down",
        "category": "availability",
        "note": "BE 是数据落盘节点：副本不足时查询直接失败而不是变慢",
    },
    "doris_fe_down": {
        "promql": 'dbm_doris_fe_down{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "FE 异常节点数",
        "spec": "dbm_doris_fe_down",
        "category": "availability",
    },
    "doris_backend_used": {
        "promql": 'dbm_doris_backend_used_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "最满 BE 的磁盘使用率",
        "spec": "dbm_doris_backend_used_pct",
        "category": "capacity",
        "note": "取最大值不取平均：一个 BE 打满就足以让导入失败",
    },
    "doris_disk_skew": {
        "promql": 'dbm_doris_disk_skew_pct{{instance_id="{iid}"}}',
        "unit": "%",
        "title": "BE 之间磁盘差异",
        "spec": "dbm_doris_disk_skew_pct",
        "category": "capacity",
    },
    "doris_tablet_count": {
        "promql": 'dbm_doris_tablet_count{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "tablet 总数",
        "spec": "dbm_doris_tablet_count",
        "category": "capacity",
    },
    "doris_tablet_skew": {
        "promql": 'dbm_doris_tablet_skew_ratio{{instance_id="{iid}"}}',
        "unit": "倍",
        "title": "tablet 分布倾斜度",
        "spec": "dbm_doris_tablet_skew_ratio",
        "category": "capacity",
    },
    "doris_partition_count": {
        "promql": 'dbm_doris_partition_count{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "分区总数",
        "spec": "dbm_doris_partition_count",
        "category": "capacity",
    },
    "doris_unhealthy_tablet": {
        "promql": 'dbm_doris_unhealthy_tablet{{instance_id="{iid}"}}',
        "unit": "个",
        "title": "待修复 tablet 数",
        "spec": "dbm_doris_unhealthy_tablet",
        "category": "availability",
        "note": "持续 > 0 说明副本自愈跟不上，查询仍成功但随时可能失败",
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
