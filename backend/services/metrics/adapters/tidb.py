"""TiDB 采集适配器（M7）

与 MySQLAdapter 的关系
----------------------
协议相同（aiomysql 直连 4000 端口），但**没有 InnoDB**。M0~M6 一直复用
MySQLAdapter，结果是 TiDB 实例上那批 InnoDB 指标（缓冲池命中率、行锁累计时长、
log waits、磁盘临时表）永远拿不到值 —— 而目录页按 EMITS 判断「已采集」，
于是显示覆盖正常、图上一条平线。这与 M4 给 OceanBase 拆 adapter 是同一个判断。

所以本文件**不复用 MySQL 的采集函数**，只复用 `_flt/_ratio/_pct` 这类纯工具；
标准层每一项都显式写出「在 TiDB 上取哪个源」（见 `_collect_status` 的映射表）。

三条设计约定
------------
1. **视图可能不存在**。`TIDB_TRX` 要 4.0.7+，`TIKV_STORE_STATUS` 需要 PROCESS 权限，
   `SLOW_QUERY` 需要开启慢日志（`tidb_enable_slow_log`）。每条查询都带候选链，
   全部失败就跳过该组，不影响其他组 —— 一条 SQL 没权限不该让整轮采集变空。
2. **列名可能不同**。「Up 之外都算坏」这个判断依赖 `store_state_name`，
   而老版本只有数字 `store_state`（0=Up）。取值统一走 `_pick()` 做别名匹配，
   匹配不到就不输出该指标，而不是把「读不到」当成「全部正常」。
3. **窗口型数据不是 counter**。`SLOW_QUERY` 行集会随日志清理而减少，
   所以慢查询条数是 gauge，带窗口含义。

关于「协议相同」这件事的代价
----------------------------
`SHOW GLOBAL STATUS` 在 TiDB 上可用，但返回的变量集合与 MySQL 不同。
所以本 adapter 只取**确认存在**的那些（Uptime / Threads_* / Questions / Com_*），
取不到的（例如 `Innodb_deadlocks`）直接不映射 —— 宁可没有这一项，
也不要输出一个恒为 0 的假死锁计数，那会让「今天没死锁」变成不可证伪的结论。
"""
import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

import aiomysql

from services.metrics.adapters.base import BaseAdapter, SeriesKey, labeled
from services.metrics.specs.tidb import (
    SLOW_QUERY_THRESHOLD_SECONDS,
    SLOW_QUERY_WINDOW_SECONDS,
)

logger = logging.getLogger(__name__)

#: 业务数据量缓存 {instance_id: (timestamp, bytes)}
_disk_cache: Dict[int, Tuple[float, int]] = {}
_CACHE_TTL = 300.0

#: DDL job 的终态。不在这个集合里就算「未完成」——
#: 用**排除终态**而不是「包含 running」是因为版本新增中间态时，
#: 白名单会把新状态静默当成已完成。
_DDL_DONE_STATES = ("synced", "done", "cancelled", "rollback done", "complete")


# ── 小工具 ──────────────────────────────────────────────────────────────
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


def _pct(num: Optional[float], den: Optional[float]) -> Optional[float]:
    r = _ratio(num, den, 6)
    return None if r is None else round(min(r * 100.0, 100.0), 2)


def _pick(row: Dict[str, Any], *names: str) -> Optional[float]:
    """按别名取值（大小写无关）。"""
    lowered = {str(k).lower(): v for k, v in (row or {}).items()}
    for name in names:
        if name.lower() in lowered:
            return _flt(lowered[name.lower()])
    return None


def _pick_raw(row: Dict[str, Any], *names: str) -> Any:
    """按别名取原始值（不解成 float），用于状态字符串。"""
    lowered = {str(k).lower(): v for k, v in (row or {}).items()}
    for name in names:
        if name.lower() in lowered:
            return lowered[name.lower()]
    return None


async def _rows(cursor: Any, sql: str, args: Any = None) -> List[Dict[str, Any]]:
    await cursor.execute(sql, args)
    fetched = await cursor.fetchall()
    return [dict(r) for r in (fetched or ())]


async def _try_rows(cursor: Any, candidates: Sequence[Tuple[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    """按顺序尝试候选查询，返回第一个成功的结果；全部失败返回 None。

    失败只记 debug：业务账号没有 PROCESS 权限是**常态**，不是故障，
    每轮打 warning 会把日志淹掉（M6 的 DM8 缺驱动已踩过这个坑）。
    """
    last: Optional[Exception] = None
    for sql, args in candidates:
        try:
            return await _rows(cursor, sql, args)
        except Exception as e:  # noqa: BLE001
            last = e
    if last is not None:
        logger.debug("TiDB 候选查询全部失败（%s）：%s", candidates[0][0].split("\n")[0][:60], last)
    return None


def parse_safe_point(text: Any) -> Optional[float]:
    """把 `mysql.tidb` 里的 GC safe point 解析成 unix 秒。

    格式在不同版本/不同工具里出现过三种：
      - `20261125-10:00:00.000 +0800`（TiDB 原生格式，最常见）
      - `2026-11-25 10:00:00.000 +0800`
      - 纯数字（unix 秒）
    解析不了返回 None —— 猜一个时间会让「GC 停了 3 天」显示成「正常」。
    """
    if text is None:
        return None
    raw = str(text).strip()
    if not raw:
        return None
    num = _flt(raw)
    if num is not None:
        # 毫秒时间戳与秒时间戳都见过，用数量级区分
        return num / 1000.0 if num > 1e11 else num
    for fmt in ("%Y%m%d-%H:%M:%S.%f %z", "%Y-%m-%d %H:%M:%S.%f %z",
                "%Y%m%d-%H:%M:%S %z", "%Y-%m-%d %H:%M:%S %z",
                "%Y%m%d-%H:%M:%S.%f", "%Y-%m-%d %H:%M:%S.%f",
                "%Y%m%d-%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(raw, fmt)
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return None


class TiDBAdapter(BaseAdapter):
    db_type = "tidb"

    EMITS: Tuple[str, ...] = (
        # ── 标准层：TiDB 的 MySQL 兼容层 ──
        "dbm_uptime_seconds",
        "dbm_connections_current",
        "dbm_connections_running",
        "dbm_connections_max_used",
        "dbm_connections_limit",
        "dbm_questions_total",
        "dbm_slow_queries_total",
        "dbm_lock_waits_current",
        "dbm_open_tables",
        "dbm_conn_errors_total",
        "dbm_threads_cached",
        "dbm_threads_created_total",
        "dbm_commit_total",
        "dbm_rollback_total",
        "dbm_queries_read_total",
        "dbm_queries_write_total",
        "dbm_slow_query_ratio",
        "dbm_rollback_ratio",
        "dbm_disk_used_bytes",
        "dbm_disk_used_pct",
        # ── TiDB 原生层 ──
        "dbm_tidb_store_down",
        "dbm_tidb_store_used_pct",
        "dbm_tidb_store_region_count",
        "dbm_tidb_region_peer_down",
        "dbm_tidb_region_no_leader",
        "dbm_tidb_gc_safe_point_age_seconds",
        "dbm_tidb_ddl_jobs_pending",
        "dbm_tidb_ddl_job_max_age_seconds",
        "dbm_tidb_trx_lock_waiting",
        "dbm_tidb_trx_max_mem_bytes",
        "dbm_tidb_slow_query_recent",
        "dbm_tidb_coprocessor_wait_avg_seconds",
    )

    #: 语义上适用但本版**尚未实现**的标准指标。列在这里是为了让
    #: `coverage("tidb").pct` 的分母诚实，而不是从 canonical 里删掉 tidb
    #: 假装「TiDB 不需要死锁统计」。
    KNOWN_GAPS: Tuple[str, ...] = (
        # TiDB 确实检测死锁（ERROR 1213），但没有与 MySQL Innodb_deadlocks
        # 对应的累计视图；information_schema.deadlocks 是 6.x 才有且只保留最近若干条
        "dbm_deadlocks_total",
    )

    @classmethod
    async def collect(
        cls,
        instance: Any,
        password: str,
        instance_id: int = 0,
        disk_ttl: int = 300,
    ) -> Dict[SeriesKey, float]:
        connection = await aiomysql.connect(
            host=getattr(instance, "host", None) or "127.0.0.1",
            port=int(getattr(instance, "port", None) or 4000),
            user=getattr(instance, "username", None) or "root",
            password=password or "",
            db=getattr(instance, "database", None) or None,
            connect_timeout=5,
            charset="utf8mb4",
            autocommit=True,
        )
        try:
            values: Dict[SeriesKey, float] = {}
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                status, variables = await _fetch_status_vars(cursor)
                _collect_status(values, status, variables)
                await _collect_capacity(cursor, values, instance_id, disk_ttl)
                await _collect_tikv_stores(cursor, values)
                await _collect_region_peers(cursor, values)
                await _collect_gc(cursor, values)
                await _collect_ddl(cursor, values)
                await _collect_trx(cursor, values)
                await _collect_slow_query(cursor, values)
            return values
        finally:
            try:
                connection.close()
            except Exception:  # noqa: BLE001
                pass


# ── 状态与变量（TiDB 的 MySQL 兼容层） ───────────────────────────────────
async def _fetch_status_vars(cursor: Any) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    async def _kv(sqls: Sequence[str]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for sql in sqls:
            try:
                rows = await _rows(cursor, sql)
            except Exception as e:  # noqa: BLE001
                logger.debug("TiDB 查询失败（%s）: %s", sql.split()[0], e)
                continue
            for row in rows:
                vals = list(row.values())
                if len(vals) >= 2:
                    out[str(vals[0])] = vals[1]
            if out:
                return out
        return out

    status = await _kv((
        "SHOW GLOBAL STATUS",
        "SELECT VARIABLE_NAME, VARIABLE_VALUE FROM information_schema.GLOBAL_STATUS",
    ))
    variables = await _kv((
        "SHOW GLOBAL VARIABLES",
        "SELECT VARIABLE_NAME, VARIABLE_VALUE FROM information_schema.GLOBAL_VARIABLES",
    ))
    return status, variables


def _s(status: Dict[str, Any], key: str) -> Optional[float]:
    return _flt(status.get(key))


def _collect_status(values: Dict[SeriesKey, float], status: Dict[str, Any],
                    variables: Dict[str, Any]) -> None:
    """标准层里能由 TiDB 兼容变量直接折算的部分。

    只放**在 TiDB 上确实存在**的变量。`Innodb_*` 系列一个都不在这里 ——
    TiDB 没有 InnoDB，硬映射会让「没有」伪装成「是 0」。
    """
    direct = {
        "dbm_uptime_seconds": "Uptime",
        "dbm_connections_current": "Threads_connected",
        "dbm_connections_running": "Threads_running",
        "dbm_connections_max_used": "Max_used_connections",
        "dbm_questions_total": "Questions",
        "dbm_slow_queries_total": "Slow_queries",
        "dbm_open_tables": "Open_tables",
        "dbm_threads_cached": "Threads_cached",
        "dbm_threads_created_total": "Threads_created",
        "dbm_commit_total": "Com_commit",
        "dbm_rollback_total": "Com_rollback",
        "dbm_queries_read_total": "Com_select",
    }
    for name, key in direct.items():
        v = _s(status, key)
        if v is not None:
            values[name] = v

    limit = _flt(variables.get("max_connections"))
    if limit is not None:
        values["dbm_connections_limit"] = limit

    # 连接失败拆两类，口径与 MySQL adapter 一致，便于跨库对比
    rejected = _s(status, "Connection_errors_max_connections")
    if rejected is not None:
        values[labeled("dbm_conn_errors_total", type="max_connect")] = rejected
    aborted = _s(status, "Aborted_connects")
    if aborted is not None:
        values[labeled("dbm_conn_errors_total", type="aborted")] = aborted

    # 写类语句 = insert + update + delete + replace
    parts = [_s(status, "Com_insert"), _s(status, "Com_update"),
             _s(status, "Com_delete"), _s(status, "Com_replace")]
    present = [p for p in parts if p is not None]
    if present:
        values["dbm_queries_write_total"] = sum(present)

    slow_ratio = _ratio(_s(status, "Slow_queries"), _s(status, "Questions"))
    if slow_ratio is not None:
        values["dbm_slow_query_ratio"] = slow_ratio

    commit, rollback = _s(status, "Com_commit"), _s(status, "Com_rollback")
    if commit is not None and rollback is not None:
        ratio = _ratio(rollback, commit + rollback)
        if ratio is not None:
            values["dbm_rollback_ratio"] = ratio


# ── 容量：业务数据量（缓存，information_schema 扫描较重） ────────────────
async def _collect_capacity(cursor: Any, values: Dict[SeriesKey, float],
                            instance_id: int, disk_ttl: int) -> None:
    """`dbm_disk_used_bytes` 只算业务库数据量。

    TiDB 的系统表散在 `mysql` / `INFORMATION_SCHEMA` / `PERFORMANCE_SCHEMA` /
    `METRICS_SCHEMA` 里，不排除掉的话容量趋势会被元数据撑起来 ——
    尤其 `METRICS_SCHEMA` 的视图在小集群上可能比业务数据还大。
    """
    now = time.time()
    cached = _disk_cache.get(instance_id)
    if cached and now - cached[0] < max(disk_ttl, 60):
        values["dbm_disk_used_bytes"] = float(cached[1])
        return
    try:
        rows = await _rows(
            cursor,
            """
            SELECT COALESCE(SUM(COALESCE(data_length, 0) + COALESCE(index_length, 0)), 0) AS bytes
            FROM information_schema.TABLES
            WHERE table_schema NOT IN ('INFORMATION_SCHEMA', 'PERFORMANCE_SCHEMA',
                                       'MYSQL', 'METRICS_SCHEMA', 'SYS',
                                       'information_schema', 'performance_schema',
                                       'mysql', 'metrics_schema', 'sys')
            """,
        )
    except Exception as e:  # noqa: BLE001
        logger.debug("TiDB 数据量查询失败 instance=%s: %s", instance_id, e)
        if cached:
            values["dbm_disk_used_bytes"] = float(cached[1])
        return

    v = _pick(rows[0], "bytes") if rows else None
    if v is not None:
        values["dbm_disk_used_bytes"] = v
        _disk_cache[instance_id] = (now, int(v))


# ── TiKV store：掉线、容量水位、region 规模 ─────────────────────────────
async def _collect_tikv_stores(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """`TIKV_STORE_STATUS` 需要 PROCESS 权限；读不到就整组跳过。

    store 是副本的落点：单个 store 掉线时多副本仍可服务，但**冗余已经没了**，
    再掉一个就会丢 region —— 这个信号在任何 MySQL 指标里都看不到。
    """
    rows = await _try_rows(cursor, (
        ("SELECT * FROM information_schema.TIKV_STORE_STATUS", None),
        ("SELECT * FROM INFORMATION_SCHEMA.TIKV_STORE_STATUS", None),
    ))
    if not rows:
        return

    down = 0
    counted = False
    for row in rows:
        state_name = _pick_raw(row, "store_state_name", "store_status")
        if state_name is not None:
            counted = True
            if str(state_name).strip().lower() != "up":
                down += 1
            continue
        state = _pick(row, "store_state")
        if state is not None:
            # 老版本只有数字：0=Up，1=Offline，2=Tombstone
            counted = True
            if int(state) != 0:
                down += 1
    if counted:
        values["dbm_tidb_store_down"] = float(down)

    total = None
    available = None
    regions = None
    for row in rows:
        cap = _pick(row, "capacity")
        ava = _pick(row, "available", "available_size")
        if cap is not None:
            total = (total or 0.0) + cap
        if ava is not None:
            available = (available or 0.0) + ava
        reg = _pick(row, "region_count")
        if reg is not None:
            regions = (regions or 0.0) + reg

    if regions is not None:
        values["dbm_tidb_store_region_count"] = regions

    used_pct = _pct((total - available) if (total is not None and available is not None) else None,
                    total)
    if used_pct is not None:
        values["dbm_tidb_store_used_pct"] = used_pct
        # 同一件事的标准名：TiKV 集群容量水位就是「磁盘使用率」，
        # 不让前端自己去换算（与 OceanBase 的 dbm_ob_server_disk_used_pct 一致的用法）
        values.setdefault("dbm_disk_used_pct", used_pct)


# ── region 副本：DOWN 与无 LEADER ───────────────────────────────────────
async def _collect_region_peers(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """`TIKV_REGION_PEERS` 只有几行到几万行（取决于 region 数）。

    无主 region 上的读写**直接失败或长时间重试**，而这个信号不会出现在
    QPS / 连接数 / 慢查询里 —— 是 TiDB 最容易误判成「网络抖动」的故障。
    """
    rows = await _try_rows(cursor, (
        ("SELECT region_id, store_id, is_leader, status FROM information_schema.TIKV_REGION_PEERS", None),
        ("SELECT region_id, store_id, is_leader, status FROM INFORMATION_SCHEMA.TIKV_REGION_PEERS", None),
    ))
    if not rows:
        return

    peer_down = 0
    leaders: Dict[str, int] = {}
    for row in rows:
        region_id = _pick_raw(row, "region_id")
        status = _pick_raw(row, "status")
        if status is not None:
            text = str(status).strip().upper()
            # NORMAL 之外都算异常；未知状态算异常而不是算正常
            if text and text != "NORMAL":
                peer_down += 1
        if region_id is None:
            continue
        key = str(region_id)
        is_leader = _pick(row, "is_leader")
        leaders[key] = leaders.get(key, 0) + (1 if is_leader else 0)

    values["dbm_tidb_region_peer_down"] = float(peer_down)
    if leaders:
        values["dbm_tidb_region_no_leader"] = float(
            sum(1 for n in leaders.values() if n == 0)
        )


# ── GC safe point：TiKV 磁盘只增不减的根因 ──────────────────────────────
async def _collect_gc(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    rows = await _try_rows(cursor, (
        ("SELECT VARIABLE_VALUE FROM mysql.tidb WHERE VARIABLE_NAME = 'tikv_gc_safe_point'", None),
        ("SELECT VARIABLE_VALUE FROM MYSQL.TIDB WHERE VARIABLE_NAME = 'tikv_gc_safe_point'", None),
    ))
    if not rows:
        return
    raw = _pick_raw(rows[0], "variable_value")
    ts = parse_safe_point(raw)
    if ts is None:
        return
    age = time.time() - ts
    # GC 时钟与采集机时钟可能有秒级偏差，负值夹到 0 而不是输出负数
    values["dbm_tidb_gc_safe_point_age_seconds"] = round(max(age, 0.0), 1)


# ── DDL job：发布卡住的直接原因 ─────────────────────────────────────────
async def _collect_ddl(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    done = ",".join(f"'{s}'" for s in _DDL_DONE_STATES)
    rows = await _try_rows(cursor, (
        (f"SELECT COUNT(*) AS pending, TIMESTAMPDIFF(SECOND, MIN(start_time), NOW()) AS max_age "
         f"FROM information_schema.DDL_JOBS WHERE LOWER(state) NOT IN ({done})", None),
        (f"SELECT COUNT(*) AS pending, TIMESTAMPDIFF(SECOND, MIN(start_time), NOW()) AS max_age "
         f"FROM INFORMATION_SCHEMA.DDL_JOBS WHERE LOWER(state) NOT IN ({done})", None),
    ))
    if rows is None:
        return
    row = rows[0] if rows else {}
    pending = _pick(row, "pending")
    if pending is not None:
        # 查询成功且无未完成 job 时，0 是确定值（与 OB compaction 的处理一致）
        values["dbm_tidb_ddl_jobs_pending"] = pending
    max_age = _pick(row, "max_age")
    if max_age is not None:
        values["dbm_tidb_ddl_job_max_age_seconds"] = round(max(max_age, 0.0), 1)


# ── 事务：锁等待与大事务 ────────────────────────────────────────────────
async def _collect_trx(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """`TIDB_TRX` 需要 4.0.7+，老版本整组跳过。

    两条指标来自同一次扫描：
      - LockWaiting 事务数 → 映射为标准层 `dbm_lock_waits_current`
        （TiDB 没有 Innodb_row_lock_current_waits，不映射就永远静默为空）
      - mem_buffer_bytes 最大值 → 大事务。批量 UPDATE 会把 TiKV 写缓冲撑爆，
        表现为「一个跑批任务把集群拖慢」，而慢查询里每条 SQL 都很快，看不出来
    """
    rows = await _try_rows(cursor, (
        ("SELECT SUM(CASE WHEN state = 'LockWaiting' THEN 1 ELSE 0 END) AS waiting, "
         "MAX(mem_buffer_bytes) AS mem FROM information_schema.TIDB_TRX", None),
        ("SELECT SUM(CASE WHEN STATE = 'LockWaiting' THEN 1 ELSE 0 END) AS waiting, "
         "MAX(MEM_BUFFER_BYTES) AS mem FROM INFORMATION_SCHEMA.TIDB_TRX", None),
    ))
    if not rows:
        return
    row = rows[0]
    waiting = _pick(row, "waiting")
    if waiting is not None:
        values["dbm_tidb_trx_lock_waiting"] = waiting
        values.setdefault("dbm_lock_waits_current", waiting)
    mem = _pick(row, "mem")
    if mem is not None:
        values["dbm_tidb_trx_max_mem_bytes"] = mem


# ── 慢查询与 Coprocessor 回退（窗口型，不是 counter） ───────────────────
async def _collect_slow_query(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """过滤 `Is_internal = 0`：TiDB 自身的统计信息收集、GC 也会进慢日志，
    混进来会让「慢查询数」在凌晨固定飙高，这种「每天必然出现的告警」
    会训练值班人忽略它。

    带 `Is_internal` 的查询在部分版本因列不存在报错，所以保留无过滤的变体兜底
    （口径略宽，但总比整组指标消失好）。
    """
    window = SLOW_QUERY_WINDOW_SECONDS
    threshold = SLOW_QUERY_THRESHOLD_SECONDS
    base = (
        "SELECT COUNT(*) AS total, "
        "SUM(CASE WHEN Query_time > %s THEN 1 ELSE 0 END) AS slow, "
        "AVG(Cop_wait_avg) AS cop_wait "
        f"FROM {{view}} WHERE Time > NOW() - INTERVAL {window} SECOND {{extra}}"
    )
    rows = await _try_rows(cursor, (
        (base.format(view="information_schema.SLOW_QUERY", extra="AND Is_internal = 0"), (threshold,)),
        (base.format(view="information_schema.SLOW_QUERY", extra=""), (threshold,)),
        (base.format(view="INFORMATION_SCHEMA.SLOW_QUERY", extra="AND IS_INTERNAL = 0"), (threshold,)),
    ))
    if not rows:
        return
    row = rows[0]
    total = _pick(row, "total")
    # 窗口内 0 条样本时（慢日志未开启 / 刚启动），比例全是无意义，输出 0 会被当正常
    if not total:
        return

    slow = _pick(row, "slow")
    if slow is not None:
        values["dbm_tidb_slow_query_recent"] = slow

    cop = _pick(row, "cop_wait")
    if cop is not None:
        # Cop_wait_avg 单位是秒（TiDB 慢日志所有时间字段都是秒）
        values["dbm_tidb_coprocessor_wait_avg_seconds"] = round(cop, 6)


def reset_caches() -> None:
    """清空进程内缓存（测试用）"""
    _disk_cache.clear()


__all__ = ["TiDBAdapter", "parse_safe_point", "reset_caches"]
