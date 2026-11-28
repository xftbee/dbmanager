"""PostgreSQL 采集适配器（M3）

设计原则与 MySQL adapter 一致：
- **取不到就不输出**，绝不补 0（0 是「确定是这个值」，None 是「没测到」）；
- 单条查询失败只跳过该条，不抛异常；只有连不上才抛，由 exporter 记 up=0；
- 需要标签的指标用 `labeled(name, k=v)`。

与 MySQL 的三个关键差异
-----------------------
1. **连接**：用 asyncpg 直连（已随 PostgreSQLExecutor 引入）。不走 SQLAlchemy 池，
   理由同 MySQL：采集是 15~30s 的短任务，需要 `timeout` 快速失败，且不能继承业务池
   的重试语义。
2. **计数器来源**：MySQL 是 `SHOW GLOBAL STATUS` 一次取全量；PG 没有等价物，只能
   查 `pg_stat_database` / `pg_stat_activity` 等视图。为了少往返，把同源字段合并成
   一条聚合 SQL（按库求和）。
3. **扩展依赖**：QPS 与慢查询数只能来自 `pg_stat_statements`。该扩展需要
   `shared_preload_libraries` + `CREATE EXTENSION`，云上常被关闭。**没有就不输出**，
   不用 `tup_returned` 之类的行数冒充「查询数」—— 那会让 QPS 曲线看起来正常但
   量纲完全错。

pg_stat_statements 的判定只做一次（进程内缓存），失败后 5 分钟内不再重试，
避免每个采集周期都打一条「扩展不存在」的日志。
"""
import logging
import time
from typing import Any, Dict, Optional, Tuple

import asyncpg

from services.metrics.adapters.base import BaseAdapter, SeriesKey, labeled

logger = logging.getLogger(__name__)

#: 数据量汇总（pg_database_size 对每个库都要 stat 一次，库多时明显变慢）
_dbsize_cache: Dict[int, Tuple[float, int]] = {}
#: pg_stat_statements 可用性 {instance_id: (检查时间, 是否可用)}
_pgss_cache: Dict[int, Tuple[float, bool]] = {}
#: 慢查询阈值（毫秒）。log_min_duration_statement=-1 时用这个兜底
_DEFAULT_SLOW_MS = 1000.0
_CACHE_TTL = 300.0
_PGSS_RETRY = 300.0


def _flt(value: Any) -> Optional[float]:
    """转 float，失败返回 None（不补 0）。"""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _ratio(num: Optional[float], den: Optional[float], digits: int = 4) -> Optional[float]:
    if num is None or den is None or den <= 0:
        return None
    return round(num / den, digits)


class PostgreSQLAdapter(BaseAdapter):
    db_type = "postgresql"

    EMITS: Tuple[str, ...] = (
        # ── 标准层（跨库可比） ──
        "dbm_uptime_seconds",
        "dbm_connections_current",
        "dbm_connections_running",
        "dbm_connections_limit",
        "dbm_questions_total",
        "dbm_slow_queries_total",
        "dbm_slow_query_ratio",
        "dbm_commit_total",
        "dbm_rollback_total",
        "dbm_rollback_ratio",
        "dbm_cache_hit_ratio",
        "dbm_deadlocks_total",
        "dbm_lock_waits_current",
        "dbm_replication_delay_seconds",
        "dbm_repl_thread_up",
        "dbm_disk_used_bytes",
        "dbm_disk_used_pct",
        # ── PG 原生层 ──
        "dbm_pg_xid_age",
        "dbm_pg_idle_in_transaction",
        "dbm_pg_long_transactions",
        "dbm_pg_wal_bytes_total",
        "dbm_pg_temp_bytes_total",
        "dbm_pg_index_hit_ratio",
        "dbm_pg_repl_lag_bytes",
    )

    @classmethod
    async def collect(
        cls,
        instance: Any,
        password: str,
        instance_id: int = 0,
        disk_ttl: int = 300,
    ) -> Dict[SeriesKey, float]:
        conn = await asyncpg.connect(
            host=getattr(instance, "host", None) or "127.0.0.1",
            port=int(getattr(instance, "port", None) or 5432),
            user=getattr(instance, "username", None) or "postgres",
            password=password or "",
            database=getattr(instance, "database", None) or "postgres",
            timeout=5,
            command_timeout=10,
            server_settings={"application_name": "dbmanager-metrics"},
        )
        try:
            values: Dict[SeriesKey, float] = {}
            await _collect_database(values, conn)
            await _collect_activity(values, conn)
            slow_ms = await _collect_settings(values, conn)
            await _collect_statements(values, conn, instance_id, slow_ms)
            await _collect_replication(values, conn)
            await _collect_native(values, conn)
            await _collect_disk(values, conn, instance, instance_id, disk_ttl)
            return values
        finally:
            try:
                await conn.close()
            except Exception:  # noqa: BLE001  关闭失败不影响本次结果
                pass


# ── 从 pg_stat_database 聚合（一次查询带出 6 个指标） ────────────────────
async def _collect_database(values: Dict[SeriesKey, float], conn: Any) -> None:
    """pg_stat_database 按库求和。

    不含模板库与 template0（datallowconn=false），避免把它们的计数器混进业务统计。
    **但 xid age 必须包含所有库** —— 任何一个库没冻结都会让整个集群停写，
    所以那条查询单独写（见 `_collect_native`）。

    注意：`idx_blks_hit` / `idx_blks_read` **不属于** `pg_stat_database`，
    它们在 `pg_statio_all_indexes` 里。把两者写进同一条 SQL 会让整条查询报
    `column does not exist`，然后 except 吞掉，一次丢掉提交数/回滚数/死锁/
    缓存命中/临时文件 5 个指标 —— 页面表现为「PG 什么都没采到」。
    （2026-11-24 在阿里云 RDS PG 18.6 上就是这么踩到的，见 AGENTS.md 踩坑第 30 条）
    """
    try:
        row = await conn.fetchrow(
            """
            SELECT COALESCE(SUM(d.xact_commit), 0)::float8   AS commit,
                   COALESCE(SUM(d.xact_rollback), 0)::float8 AS rollback,
                   COALESCE(SUM(d.blks_hit), 0)::float8      AS hit,
                   COALESCE(SUM(d.blks_read), 0)::float8     AS read,
                   COALESCE(SUM(d.temp_bytes), 0)::float8    AS temp_bytes,
                   COALESCE(SUM(d.deadlocks), 0)::float8     AS deadlocks
            FROM pg_stat_database d
            JOIN pg_database g ON g.datname = d.datname
            WHERE g.datallowconn AND NOT g.datistemplate
            """
        )
    except Exception as e:  # noqa: BLE001
        logger.debug("pg_stat_database 查询失败: %s", e)
        return
    if row is None:
        return

    commit = _flt(row["commit"])
    rollback = _flt(row["rollback"])
    if commit is not None:
        values["dbm_commit_total"] = commit
    if rollback is not None:
        values["dbm_rollback_total"] = rollback

    total_xact = None if commit is None or rollback is None else commit + rollback
    # 声明层的 unit="ratio" 就是 0~1。这里不能乘 100：趋势层的 promql 已经写了
    # `dbm_rollback_ratio * 100`，adapter 再乘一次就变成 0~10000，模板阈值 20 会
    # 被任何 1% 以上的回滚率击穿。2026-11-28 在真机 PG 18.7 上实测到 6.32（应为 0.0632）。
    ratio = _ratio(rollback, total_xact, 6)
    if ratio is not None:
        values["dbm_rollback_ratio"] = round(ratio, 6)

    hit, read = _flt(row["hit"]), _flt(row["read"])
    cache = _ratio(hit, None if hit is None or read is None else hit + read)
    if cache is not None:
        values["dbm_cache_hit_ratio"] = cache

    deadlocks = _flt(row["deadlocks"])
    if deadlocks is not None:
        values["dbm_deadlocks_total"] = deadlocks

    temp = _flt(row["temp_bytes"])
    if temp is not None:
        values["dbm_pg_temp_bytes_total"] = temp

    await _collect_index_ratio(values, conn)


async def _collect_index_ratio(values: Dict[SeriesKey, float], conn: Any) -> None:
    """索引缓存命中率（`pg_statio_all_indexes`）。

    与 `dbm_cache_hit_ratio`（表数据页）分开：索引访问走独立缓存路径，
    数据页很热但索引全盘扫的场景真实存在（缺索引），合并看会互相掩盖。

    `pg_statio_all_indexes` 只统计**当前库**的索引 —— 跨库汇总需要逐库连，
    代价大于收益，所以口径是「本库视图」，note 里已写明。
    """
    try:
        row = await conn.fetchrow(
            """
            SELECT COALESCE(SUM(idx_blks_hit), 0)::float8  AS idx_hit,
                   COALESCE(SUM(idx_blks_read), 0)::float8 AS idx_read
            FROM pg_statio_all_indexes
            """
        )
    except Exception as e:  # noqa: BLE001
        logger.debug("pg_statio_all_indexes 查询失败: %s", e)
        return
    if row is None:
        return

    idx_hit, idx_read = _flt(row["idx_hit"]), _flt(row["idx_read"])
    # 分母为 0（刚启动、索引还没被访问）时不输出，绝不补 0 算成 100%/0%
    ratio = _ratio(idx_hit, None if idx_hit is None or idx_read is None else idx_hit + idx_read)
    if ratio is not None:
        values["dbm_pg_index_hit_ratio"] = ratio


# ── 会话与锁 ────────────────────────────────────────────────────────────
async def _collect_activity(values: Dict[SeriesKey, float], conn: Any) -> None:
    """连接数 / 活跃数 / 空闲事务 / 长事务 / 未授予锁。

    用 FILTER 而不是多条 SQL：pg_stat_activity 每采集一次都要扫一遍，多扫三次
    在会话数上千的实例上很贵。
    """
    try:
        row = await conn.fetchrow(
            """
            SELECT COUNT(*)::float8 AS total,
                   COUNT(*) FILTER (WHERE state = 'active')::float8 AS active,
                   COUNT(*) FILTER (WHERE state LIKE 'idle in transaction%')::float8
                       AS idle_in_tx,
                   COUNT(*) FILTER (
                       WHERE xact_start IS NOT NULL
                         AND now() - xact_start > interval '5 minutes'
                   )::float8 AS long_tx
            FROM pg_stat_activity
            WHERE pid <> pg_backend_pid()
            """
        )
    except Exception as e:  # noqa: BLE001
        logger.debug("pg_stat_activity 查询失败: %s", e)
        return

    for key, col in (
        ("dbm_connections_current", "total"),
        ("dbm_connections_running", "active"),
        ("dbm_pg_idle_in_transaction", "idle_in_tx"),
        ("dbm_pg_long_transactions", "long_tx"),
    ):
        v = _flt(row[col])
        if v is not None:
            values[key] = v

    try:
        waiting = await conn.fetchval(
            "SELECT COUNT(*)::float8 FROM pg_locks WHERE NOT granted"
        )
        w = _flt(waiting)
        if w is not None:
            values["dbm_lock_waits_current"] = w
    except Exception as e:  # noqa: BLE001
        logger.debug("pg_locks 查询失败: %s", e)


# ── 参数：max_connections / 慢查询阈值 / uptime ───────────────────────────
async def _collect_settings(values: Dict[SeriesKey, float], conn: Any) -> float:
    """返回本实例的「慢查询」阈值（毫秒），供 `_collect_statements` 使用。

    用库自己的 `log_min_duration_statement`：DBA 在库里调过阈值，监控却按写死的
    1000ms 统计，两边口径不一致时「DBA 说慢查询很多、监控说没有」就会互相扯皮。
    `-1`（不记录）与 `0`（记录全部）都不是有意义的慢阈值，回退默认值。
    """
    slow_ms = _DEFAULT_SLOW_MS
    try:
        rows = await conn.fetch(
            "SELECT name, setting FROM pg_settings "
            "WHERE name IN ('max_connections', 'log_min_duration_statement')"
        )
        cfg = {r["name"]: r["setting"] for r in rows}
    except Exception as e:  # noqa: BLE001
        logger.debug("pg_settings 查询失败: %s", e)
        cfg = {}

    limit = _flt(cfg.get("max_connections"))
    if limit is not None:
        values["dbm_connections_limit"] = limit

    configured = _flt(cfg.get("log_min_duration_statement"))
    if configured is not None and configured > 0:
        slow_ms = configured

    # uptime：PG 没有 MySQL 的 Uptime 状态变量，只能从 postmaster 启动时间倒推。
    # 它的用途是「刚重启过」的判据 —— 重启后所有计数器归零，速率类指标会失真，
    # 没有这个信号就分不清「QPS 掉到 0」是业务停了还是实例刚重启。
    try:
        up = await conn.fetchval(
            "SELECT EXTRACT(EPOCH FROM now() - pg_postmaster_start_time())::float8"
        )
        v = _flt(up)
        if v is not None:
            values["dbm_uptime_seconds"] = max(v, 0.0)
    except Exception as e:  # noqa: BLE001
        logger.debug("pg_postmaster_start_time 查询失败: %s", e)

    return slow_ms


# ── pg_stat_statements：QPS 与慢查询（可选扩展） ──────────────────────────
async def _pgss_ready(conn: Any, instance_id: int) -> bool:
    now = time.time()
    cached = _pgss_cache.get(instance_id)
    if cached and now - cached[0] < _PGSS_RETRY:
        return cached[1]
    ok = False
    try:
        # 只看扩展是否创建；真正能不能查还要看 shared_preload_libraries，
        # 所以下一步的聚合查询仍要单独 try。
        ok = bool(await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements')"
        ))
    except Exception as e:  # noqa: BLE001
        logger.debug("pg_stat_statements 可用性检查失败: %s", e)
    _pgss_cache[instance_id] = (now, ok)
    return ok


async def _collect_statements(values: Dict[SeriesKey, float], conn: Any,
                              instance_id: int, slow_ms: float = _DEFAULT_SLOW_MS) -> None:
    if not await _pgss_ready(conn, instance_id):
        return
    try:
        row = await conn.fetchrow(
            """
            SELECT COALESCE(SUM(calls), 0)::float8 AS calls,
                   COUNT(*) FILTER (WHERE mean_exec_time > $1)::float8 AS slow,
                   COALESCE(SUM(total_exec_time), 0)::float8 AS total_ms
            FROM pg_stat_statements
            """,
            slow_ms,
        )
    except Exception as e:  # noqa: BLE001  扩展未 preload 时这里会报错，直接跳过
        logger.debug("pg_stat_statements 查询失败（可能未 preload）: %s", e)
        _pgss_cache[instance_id] = (time.time(), False)
        return
    if row is None:
        return

    calls = _flt(row["calls"])
    if calls is not None:
        values["dbm_questions_total"] = calls
    slow = _flt(row["slow"])
    if slow is not None:
        values["dbm_slow_queries_total"] = slow
        ratio = _ratio(slow, calls, 6)
        if ratio is not None:
            # 同上：保持 0~1，换算交给 promql，否则慢查询占比越过 100 被 clamp 成 100%
            values["dbm_slow_query_ratio"] = round(min(ratio, 1.0), 6)


# ── 复制：主库看下游、备库看回放 ──────────────────────────────────────────
async def _collect_replication(values: Dict[SeriesKey, float], conn: Any) -> None:
    """主备两个视角都要覆盖。

    主库上 `pg_last_xact_replay_timestamp()` 返回 NULL、`pg_stat_replication` 为空；
    备库上则相反。先按主库查，没有下游再按备库查 —— 用 `pg_is_in_recovery()`
    判断比 try/except 更明确。
    """
    try:
        in_recovery = bool(await conn.fetchval("SELECT pg_is_in_recovery()"))
    except Exception as e:  # noqa: BLE001
        logger.debug("pg_is_in_recovery 查询失败: %s", e)
        return

    if not in_recovery:
        try:
            row = await conn.fetchrow(
                """
                SELECT COUNT(*)::float8 AS streams,
                       MAX(EXTRACT(EPOCH FROM replay_lag))::float8 AS lag_s,
                       MAX(CASE WHEN replay_lsn IS NULL THEN NULL
                                ELSE pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn)
                           END)::float8 AS lag_bytes
                FROM pg_stat_replication
                """
            )
        except Exception as e:  # noqa: BLE001
            logger.debug("pg_stat_replication 查询失败: %s", e)
            return
        if _flt(row["streams"]):
            lag_s = _flt(row["lag_s"])
            if lag_s is not None:
                values["dbm_replication_delay_seconds"] = max(lag_s, 0.0)
            lag_bytes = _flt(row["lag_bytes"])
            if lag_bytes is not None:
                values["dbm_pg_repl_lag_bytes"] = max(lag_bytes, 0.0)
        return

    # 备库：接收与应用两段分别看
    try:
        row = await conn.fetchrow(
            """
            SELECT EXTRACT(EPOCH FROM (now() - pg_last_xact_replay_timestamp()))::float8
                       AS lag_s,
                   CASE WHEN pg_last_wal_receive_lsn() IS NULL THEN NULL
                        ELSE pg_wal_lsn_diff(pg_last_wal_receive_lsn(),
                                             pg_last_wal_replay_lsn())
                   END::float8 AS lag_bytes,
                   (SELECT COUNT(*) FROM pg_stat_wal_receiver)::float8 AS receiver
            """
        )
    except Exception as e:  # noqa: BLE001
        logger.debug("备库复制状态查询失败: %s", e)
        return

    lag_bytes = _flt(row["lag_bytes"])
    lag_s = _flt(row["lag_s"])
    # 长时间无新事务时 pg_last_xact_replay_timestamp 会「很久以前」，
    # 但若字节差为 0 说明已追平 —— 此时报「延迟 3 小时」是纯误报。
    if lag_s is not None and lag_bytes == 0:
        lag_s = 0.0
    if lag_s is not None:
        values["dbm_replication_delay_seconds"] = max(lag_s, 0.0)
    if lag_bytes is not None:
        values["dbm_pg_repl_lag_bytes"] = max(lag_bytes, 0.0)

    receiver = _flt(row["receiver"]) or 0.0
    values[labeled("dbm_repl_thread_up", thread="receiver")] = 1.0 if receiver > 0 else 0.0
    try:
        paused = await conn.fetchval("SELECT pg_get_wal_replay_pause_state()")
        values[labeled("dbm_repl_thread_up", thread="replay")] = (
            0.0 if str(paused).startswith("paused") else 1.0
        )
    except Exception as e:  # noqa: BLE001
        logger.debug("WAL replay 状态查询失败: %s", e)


# ── PG 原生层：只有 PG 才有的失效模式 ────────────────────────────────────
async def _collect_native(values: Dict[SeriesKey, float], conn: Any) -> None:
    # xid age 必须包含所有可连接的库（含 template1 的冻结状态不影响，
    # 但 datallowconn=false 的库不会涨 xid，可以排除）
    try:
        xid = await conn.fetchval(
            "SELECT COALESCE(MAX(age(datfrozenxid)), 0)::float8 "
            "FROM pg_database WHERE datallowconn"
        )
        v = _flt(xid)
        if v is not None:
            values["dbm_pg_xid_age"] = v
    except Exception as e:  # noqa: BLE001
        logger.debug("xid age 查询失败: %s", e)

    # WAL 生成量：PG14 才有 pg_stat_wal
    try:
        wal = await conn.fetchval("SELECT COALESCE(wal_bytes, 0)::float8 FROM pg_stat_wal")
        v = _flt(wal)
        if v is not None:
            values["dbm_pg_wal_bytes_total"] = v
    except Exception as e:  # noqa: BLE001  PG13 及以下没有该视图，跳过即可
        logger.debug("pg_stat_wal 不可用（PG14 以下）: %s", e)


# ── 容量 ────────────────────────────────────────────────────────────────
async def _collect_disk(values: Dict[SeriesKey, float], conn: Any, instance: Any,
                        instance_id: int, disk_ttl: int) -> None:
    """数据量（字节）与磁盘使用率（%）两个口径分开。

    `dbm_disk_used_bytes` 是「业务数据有多大」，判增长；
    `dbm_disk_used_pct` 是「盘还剩多少」，判容量。前者不能当健康分容量维度，
    否则 2GB 小库磁盘写满也满分（M2 已修正）。
    """
    now = time.time()
    cached = _dbsize_cache.get(instance_id)
    if cached and now - cached[0] < max(disk_ttl, 60):
        values["dbm_disk_used_bytes"] = float(cached[1])
    else:
        try:
            size = await conn.fetchval(
                "SELECT COALESCE(SUM(pg_database_size(datname)), 0)::float8 "
                "FROM pg_database WHERE datallowconn AND NOT datistemplate"
            )
            v = _flt(size)
            if v is not None:
                values["dbm_disk_used_bytes"] = v
                _dbsize_cache[instance_id] = (now, int(v))
        except Exception as e:  # noqa: BLE001
            logger.debug("pg_database_size 查询失败: %s", e)
            if cached:
                values["dbm_disk_used_bytes"] = float(cached[1])

    from services.host_metrics import is_local_host

    if not is_local_host(getattr(instance, "host", None)):
        # 远程实例的 data_directory 在本机不存在，拿本机磁盘算出来是无关数字
        return
    try:
        import os

        import psutil

        data_dir = await conn.fetchval(
            "SELECT setting FROM pg_settings WHERE name = 'data_directory'"
        )
        if not data_dir:
            return
        # PG 的 data_directory 是数据库服务器上的路径；只有同机时它在本机也存在
        probe = data_dir if os.path.isdir(data_dir) else os.path.dirname(data_dir)
        usage = psutil.disk_usage(probe)
        values["dbm_disk_used_pct"] = round(usage.percent, 2)
    except Exception as e:  # noqa: BLE001
        logger.debug("PG 磁盘使用率获取失败 instance=%s: %s", instance_id, e)


__all__ = ["PostgreSQLAdapter"]
