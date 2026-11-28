"""OceanBase 采集适配器（M4）

与 MySQL adapter 的关系
-----------------------
协议相同（aiomysql 直连 2881/2883 端口），但**语义不同**：OB 没有 InnoDB、没有
`SHOW SLAVE STATUS`、没有 binlog，MySQL 那套状态变量在 OB 上大多不存在。M0~M3
一直复用 MySQLAdapter，代价是 OB 实例的页面「几乎全空」而没有任何提示。

所以本文件**不复用 MySQL 的采集函数**，只复用 `_flt/_ratio/_pct` 这类纯工具：
标准层每个指标都显式写出「在 OB 上取哪个源」，这样「目录里声明的」与
「代码里采的」不会因为一次复用而悄悄分叉。共享采集函数会让
`dbm_full_scan_total` 这类 MySQL 专属指标被顺带输出到 OB 上，
指标名里的语义从此不再成立（M1 在 StarRocks 上踩过同样的坑）。

三条设计约定
------------
1. **视图可能不存在**。OB 的系统视图按版本、按租户类型（sys / 业务租户）可用性
   差异很大：`V$OB_*` 是本租户视角，`GV$OB_*`/`CDB_OB_*` 是集群视角（通常只有
   sys 租户可读），`__all_virtual_*` 是内部表。所以每条查询都带**候选链**：
   依次尝试，全部失败就跳过该组指标，不影响其他组。
2. **列名可能不同**。4.x 各版本之间同一个视图的列名有过调整（`memstore_used` /
   `memstore_size`、`used_size` / `data_used_size`）。取值统一走 `_pick()` 做
   大小写无关的别名匹配 —— 少一列只丢一个指标，不会让整条 SQL 报错后静默丢一片
   （M3 在 PG 上正是被 `idx_blks_hit` 不在 `pg_stat_database` 坑掉 5 个指标）。
3. **窗口型数据不是 counter**。`V$OB_SQL_AUDIT` 是环形缓冲，条数会下降，
   所以慢 SQL / 错误率 / 排队时间都是 gauge，只反映最近 N 分钟。

关于租户维度
------------
`GV$` 视图含所有租户的数据，直接 SUM 会把其他租户的量算进来。所以 `GV$` 变体
一律带 `tenant_id = effective_tenant_id()` —— 连不上这个函数的版本直接跳过该
变体，而不是返回一个「看起来正常但口径错了」的数。
"""
import logging
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import aiomysql

from services.metrics.adapters.base import BaseAdapter, SeriesKey
from services.metrics.specs.oceanbase import (
    SLOW_SQL_THRESHOLD_US,
    SQL_AUDIT_WINDOW_SECONDS,
)

logger = logging.getLogger(__name__)

#: 业务数据量缓存 {instance_id: (timestamp, bytes)}
_disk_cache: Dict[int, Tuple[float, int]] = {}
_CACHE_TTL = 300.0

#: 视图名 -> request_time 是否是「微秒 epoch」（4.x 是，3.x 是 datetime）。
#: 每个实例只判一次：这是 schema 常量，不是采样值。
_audit_time_micro: Dict[str, bool] = {}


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
    """按别名取值（大小写无关）。

    OB 各版本/各模式下列名大小写不一致（MySQL 模式返回小写、Oracle 模式返回大写），
    4.x 之间还改过 `used` / `used_size` 这类名字。固定写一个列名等于把适配器绑死在
    某一个版本上。
    """
    lowered = {str(k).lower(): v for k, v in row.items()}
    for name in names:
        if name.lower() in lowered:
            return _flt(lowered[name.lower()])
    return None


def _sum(rows: Sequence[Dict[str, Any]], *names: str) -> Optional[float]:
    """多行求和；一列都取不到返回 None（不返回 0，0 会被当成「确定是 0」）。"""
    total: Optional[float] = None
    for row in rows or ():
        v = _pick(row, *names)
        if v is None:
            continue
        total = (total or 0.0) + v
    return total


async def _rows(cursor: Any, sql: str, args: Any = None) -> List[Dict[str, Any]]:
    await cursor.execute(sql, args)
    fetched = await cursor.fetchall()
    return [dict(r) for r in (fetched or ())]


async def _try_rows(cursor: Any, candidates: Sequence[Tuple[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    """按顺序尝试候选查询，返回第一个成功的结果；全部失败返回 None。

    失败只记 debug：业务租户连不上集群视图是**正常状态**，不是故障，
    每个采集周期打一条 warning 会把日志淹掉。
    """
    last: Optional[Exception] = None
    for sql, args in candidates:
        try:
            return await _rows(cursor, sql, args)
        except Exception as e:  # noqa: BLE001
            last = e
    if last is not None:
        logger.debug("OB 候选查询全部失败（%s）：%s", candidates[0][0].split("\n")[0][:60], last)
    return None


#: 追加到 GV$ 视图的条件：只看当前租户。`effective_tenant_id()` 不可用时整条失败，
#: 由候选链自动降级，绝不退化成「把所有租户加起来」。
_TENANT_FILTER = " AND tenant_id = effective_tenant_id()"


class OceanBaseAdapter(BaseAdapter):
    db_type = "oceanbase"

    EMITS: Tuple[str, ...] = (
        # ── 标准层：OB 的 MySQL 兼容层 + 本适配器的 OB 原生换算 ──
        "dbm_uptime_seconds",
        "dbm_connections_current",
        "dbm_connections_running",
        "dbm_connections_limit",
        "dbm_lock_waits_current",
        "dbm_disk_used_bytes",
        "dbm_disk_used_pct",
        # ── 标准层：来自 oceanbase.GV$SYSSTAT（SQL 层没有这批计数器）──
        "dbm_questions_total",
        "dbm_queries_read_total",
        "dbm_queries_write_total",
        # ── OB 原生层 ──
        "dbm_ob_memstore_used_bytes",
        "dbm_ob_memstore_used_pct",
        "dbm_ob_freeze_total",
        "dbm_ob_tenant_mem_used_pct",
        "dbm_ob_unit_cpu_cores",
        "dbm_ob_unit_mem_bytes",
        "dbm_ob_ls_leader_missing",
        "dbm_ob_server_disk_used_pct",
        "dbm_ob_server_down",
        "dbm_ob_compaction_pending",
        "dbm_ob_slow_sql_recent",
        "dbm_ob_sql_error_ratio",
        "dbm_ob_queue_time_avg_seconds",
    )

    #: 语义上适用但**这个库上确实没有数据源**的标准指标。
    #: 列在这里是为了让 `coverage("oceanbase").pct` 的分母诚实：既算进「应该采」，
    #: 又不在 EMITS 里假装「已实现」。
    #:
    #: 2026-11-28 在 OB CE 4.4.2.1 上用真机逐项核对（普通租户 root@test）：
    #: `SHOW GLOBAL STATUS` 只剩 2 行，但 `oceanbase.GV$SYSSTAT` 一直可读，
    #: 语句/事务计数从那取（**不需要 sys 租户**，之前判断有误）。
    #: 下面 11 项是真没有源的，不是「没权限」。
    KNOWN_GAPS: Tuple[str, ...] = (
        "dbm_slow_queries_total",       # 只有窗口型 sql_audit，没有单调累计量
        "dbm_slow_query_ratio",         # 分母（总语句数）是累计量，分子是窗口量，不能相除
        # 受控实验证明 `trans commit count` 含内部事务（10 条语句只 +4），
        # 当 Com_commit 用会让回滚率恒为 0.003% —— 假绿，所以宁可不补
        "dbm_commit_total",
        "dbm_rollback_total",
        "dbm_rollback_ratio",
        "dbm_open_tables",              # OB 无「打开表句柄」概念
        "dbm_connections_max_used",     # 只有当前值，历史峰值要靠 VM 的 max_over_time
        "dbm_deadlocks_total",          # 4.4.2.1 无 __all_virtual_deadlock / DBA_OB_DEADLOCK
        "dbm_tmp_disk_pct",             # 无 Created_tmp_disk_tables 计数器
        "dbm_sort_disk_pct",            # 无 Sort_merge_passes 计数器
        "dbm_lock_wait_seconds_total",  # 无 Innodb_row_lock_time 累计量
        # 真机做了行锁争用（持锁 6s + 并发 UPDATE），GV$OB_SQL_AUDIT 的
        # CONCURRENCY_WAIT_TIME 全程为 0 —— 该列在 4.4.2.1 上不填，
        # 补进去就是永久的「锁等待 0 秒」假绿，所以宁可不补
        "dbm_lock_wait_avg_seconds",
        "dbm_replication_delay_seconds",  # 需 GV$OB_LOG_STAT 的 scn 差换算成秒，口径待定
        "dbm_repl_thread_up",           # OB 无 io/sql 线程；用 dbm_ob_ls_leader_missing 表达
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
            port=int(getattr(instance, "port", None) or 2881),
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
                await _collect_tenant_counters(cursor, values)
                await _collect_processlist_running(cursor, values)
                await _collect_lock_waits(cursor, values)
                await _collect_capacity(cursor, values, instance_id, disk_ttl)
                await _collect_memstore(cursor, values)
                await _collect_tenant_memory(cursor, values)
                await _collect_units(cursor, values)
                await _collect_ls_leader(cursor, values)
                await _collect_servers(cursor, values)
                await _collect_compaction(cursor, values)
                await _collect_sql_audit(cursor, values)
            return values
        finally:
            try:
                connection.close()
            except Exception:  # noqa: BLE001
                pass


# ── 状态与变量（OB 的 MySQL 兼容层） ─────────────────────────────────────
async def _fetch_status_vars(cursor: Any) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """取全局状态与变量。

    优先 `SHOW GLOBAL STATUS`（MySQL 系通用），失败再用
    `information_schema.GLOBAL_STATUS`：OB 对 SHOW 系列的支持随版本有差异，
    但两张 information_schema 表一直在。
    """
    async def _kv(cursor: Any, sqls: Sequence[str]) -> Dict[str, Any]:
        """按候选链取「两列」结果集，转成 {name: value}。"""
        out: Dict[str, Any] = {}
        for sql in sqls:
            try:
                rows = await _rows(cursor, sql)
            except Exception as e:  # noqa: BLE001
                logger.debug("OB 查询失败（%s）: %s", sql.split()[0], e)
                continue
            for row in rows:
                vals = list(row.values())
                if len(vals) >= 2:
                    out[str(vals[0])] = vals[1]
            if out:
                return out
        return out

    status = await _kv(cursor, (
        "SHOW GLOBAL STATUS",
        "SELECT VARIABLE_NAME, VARIABLE_VALUE FROM information_schema.GLOBAL_STATUS",
    ))
    variables = await _kv(cursor, (
        "SHOW GLOBAL VARIABLES",
        "SELECT VARIABLE_NAME, VARIABLE_VALUE FROM information_schema.GLOBAL_VARIABLES",
    ))
    return status, variables


def _s(status: Dict[str, Any], key: str) -> Optional[float]:
    return _flt(status.get(key))


def _collect_status(values: Dict[SeriesKey, float], status: Dict[str, Any],
                    variables: Dict[str, Any]) -> None:
    """标准层里能由 OB 兼容变量直接折算的部分。

    只放 **OB 上语义成立** 的项：`dbm_full_scan_total`（Select_scan）、
    `dbm_log_waits_total`（Innodb_log_waits）、`dbm_tmp_disk_pct` 这类
    InnoDB 计数器在 OB 上不存在，硬映射会让「没有」伪装成「是 0」。
    """
    direct = {
        "dbm_uptime_seconds": "Uptime",
        "dbm_connections_current": "Threads_connected",
        "dbm_connections_running": "Threads_running",
        "dbm_connections_max_used": "Max_used_connections",
        "dbm_questions_total": "Questions",
        "dbm_slow_queries_total": "Slow_queries",
        "dbm_open_tables": "Open_tables",
        "dbm_commit_total": "Com_commit",
        "dbm_rollback_total": "Com_rollback",
        "dbm_queries_read_total": "Com_select",
    }
    for name, key in direct.items():
        v = _s(status, key)
        if v is not None:
            values[name] = v

    # 连接上限：OB 用 max_connections（部分版本叫 max_user_connections）。
    # 默认值是 2147483647 —— 这是「不限制」，不是「上限 21 亿」。
    # 原样输出会让「连接使用率 = 当前/上限」永远等于 0%，是典型的假绿。
    limit = _flt(variables.get("max_connections") or variables.get("max_user_connections"))
    if limit is not None and limit < 2_000_000_000:
        values["dbm_connections_limit"] = limit

    # 写类语句 = insert + update + delete + replace（与 MySQL adapter 口径一致）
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


# ── 租户级累计计数（oceanbase.GV$SYSSTAT） ───────────────────────────────
#: OB 把「语句数/事务数」记在自己的虚拟表 `GV$SYSSTAT` 里，**不在** MySQL 兼容层的
#: `SHOW GLOBAL STATUS` 里（后者在 4.4.2.1 上只剩 2 行）。真机核对过的名字如下，
#: 与 MySQL 的 Com_* / Questions 只是语义相近，不是同名同义。
_SYSSTAT_SQL = {
    "select": "sql select count",
    "insert": "sql insert count",
    "update": "sql update count",
    "delete": "sql delete count",
    "replace": "sql replace count",
    "other": "sql other count",
}
_SYSSTAT_COMMIT = "trans commit count"
_SYSSTAT_ROLLBACK = "trans rollback count"
#: 这两个名字保留在文件里只是为了说明「查到了但不用」的原因（见下方 docstring），
#: 不要在映射里引用它们。


async def _collect_tenant_counters(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """补上 `SHOW GLOBAL STATUS` 已经不报的那批累计计数器。

    真机（4.4.2.1，普通租户 root@test 即可，**不需要 sys 租户**）验证：
    `oceanbase.GV$SYSSTAT` 每个 name 会有多行（每台 OBServer 一行），
    所以必须 `GROUP BY name` 求和 —— 直接取值只会拿到某一台的分片。

    只映射**增量可解释**的项：做 10 条语句 +1 次显式提交的受控实验，
    `sql select count` 与 `sql other count` 的增量与语句数一一对应，
    所以 select/insert/update/delete/replace/other 可信。

    **`trans commit count` 不可信**：同一实验里只增加 4，而语句有 10 条 ——
    它混进了内部事务（GTS/日志/元数据），量级比用户语句大两个数量级。
    用它当 `Com_commit` 会让回滚率恒等于 0.003%，是典型的假绿，
    所以 commit/rollback 仍留在 KNOWN_GAPS。
    """
    names = list(_SYSSTAT_SQL.values())
    placeholders = ",".join(["%s"] * len(names))
    rows = await _try_rows(cursor, (
        (f"SELECT name, SUM(value) AS v FROM oceanbase.GV$SYSSTAT "
         f"WHERE name IN ({placeholders}) GROUP BY name", tuple(names)),
        (f"SELECT name, SUM(value) AS v FROM oceanbase.V$SYSSTAT "
         f"WHERE name IN ({placeholders}) GROUP BY name", tuple(names)),
    ))
    if not rows:
        return
    stats: Dict[str, float] = {}
    for row in rows:
        name = row.get("name")
        value = _flt(row.get("v"))
        if name is not None and value is not None:
            stats[str(name)] = value
    if not stats:
        return

    def get(kind: str) -> Optional[float]:
        return stats.get(_SYSSTAT_SQL[kind])

    read = get("select")
    if read is not None:
        values.setdefault("dbm_queries_read_total", read)

    known_write = [p for p in (get(k) for k in ("insert", "update", "delete", "replace"))
                   if p is not None]
    if known_write:
        values.setdefault("dbm_queries_write_total", sum(known_write))

    # Questions 在 MySQL 里是「客户端发来的语句数」。这里用 select+insert+update+
    # delete+replace+other 求和 —— `sql other count` 含 DDL 与事务控制语句，
    # 不算进来的话，纯 DDL 负载会显示 QPS=0。
    present = [p for p in (get(k) for k in ("select", "insert", "update", "delete",
                                            "replace", "other")) if p is not None]
    if present:
        values.setdefault("dbm_questions_total", sum(present))


async def _collect_processlist_running(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """活跃连接数走 `GV$OB_PROCESSLIST`。

    `Threads_running` 在 4.4.2.1 的 `SHOW GLOBAL STATUS` 里已经不报，
    而「当前有多少会话在真正干活」是连接水位告警的核心分母。
    STATE='ACTIVE' 是 OB 自己的取值（MySQL 是 COMMAND<>'Sleep'）。
    """
    if "dbm_connections_running" in values:
        return
    rows = await _try_rows(cursor, (
        ("SELECT COUNT(*) AS running FROM oceanbase.GV$OB_PROCESSLIST "
         "WHERE STATE = 'ACTIVE'" + _TENANT_FILTER, None),
        ("SELECT COUNT(*) AS running FROM oceanbase.V$OB_PROCESSLIST "
         "WHERE STATE = 'ACTIVE'", None),
        ("SELECT COUNT(*) AS running FROM oceanbase.GV$OB_PROCESSLIST "
         "WHERE COMMAND <> 'Sleep'" + _TENANT_FILTER, None),
    ))
    if not rows:
        return
    v = _pick(rows[0], "running")
    if v is not None:
        values.setdefault("dbm_connections_running", v)


# ── 锁等待：OB 用自己的锁视图，不用 Innodb_row_lock_current_waits ─────────
async def _collect_lock_waits(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """`V$OB_LOCKS` 里 block=1 的会话数。

    MySQL 的 `Innodb_row_lock_current_waits` 在 OB 上不存在，若照抄，锁等待
    这一项永远静默为空 —— 而「锁等待」是 OB 上最常见的业务抖动原因。
    """
    rows = await _try_rows(cursor, (
        ("SELECT COUNT(*) AS waiting FROM oceanbase.V$OB_LOCKS WHERE block = 1", None),
        ("SELECT COUNT(*) AS waiting FROM oceanbase.GV$OB_LOCKS "
         "WHERE block = 1" + _TENANT_FILTER, None),
    ))
    if not rows:
        return
    v = _pick(rows[0], "waiting")
    if v is not None:
        values.setdefault("dbm_lock_waits_current", v)


# ── 容量：业务数据量 + 数据盘 ────────────────────────────────────────────
async def _collect_capacity(cursor: Any, values: Dict[SeriesKey, float],
                            instance_id: int, disk_ttl: int) -> None:
    """`dbm_disk_used_bytes` 只算业务库数据量。

    OB 的系统库在 `oceanbase` schema 下（内部表），必须排除；否则 5 个业务表
    的租户会显示几十 GB 的「数据量」，容量趋势完全失真。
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
            SELECT COALESCE(SUM(COALESCE(data_length, 0) + COALESCE(index_length, 0)), 0) AS bytes,
                   COUNT(*) AS tables
            FROM information_schema.TABLES
            WHERE table_schema NOT IN
                  ('information_schema', 'mysql', 'performance_schema', 'sys', 'oceanbase')
            """,
        )
    except Exception as e:  # noqa: BLE001
        logger.debug("OB 数据量查询失败 instance=%s: %s", instance_id, e)
        if cached:
            values["dbm_disk_used_bytes"] = float(cached[1])
        return

    v = _pick(rows[0], "bytes") if rows else None
    tables = _pick(rows[0], "tables") if rows else None
    if v is not None:
        # OB 4.x 的 information_schema.TABLES 不填 data_length/index_length（恒为 0）。
        # 有表却算出 0 字节不是「空库」，是「这个字段不可用」—— 输出 0 会让容量
        # 趋势画出跌到零的断崖，也会让「库快满了」的判断永远不成立。
        # 2026-11-28 在 OB CE 4.4.2.1 上用 labdb(1 张表, 100 行) 实测到 0。
        if v == 0 and tables not in (None, 0):
            logger.debug("OB 数据量不可用（data_length 恒 0，%s 张表）：不输出 disk_used_bytes", tables)
            return
        values["dbm_disk_used_bytes"] = v
        _disk_cache[instance_id] = (now, int(v))


# ── MemStore：OB 的核心失效模式 ──────────────────────────────────────────
async def _collect_memstore(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """MemStore 已用 / 上限 / 冻结次数。

    `SELECT *` 而不是点名取列：这些视图只有几行（每 observer 一行），
    多取几列的成本可以忽略，换来的是列名改版时不至于整条 SQL 报错。
    """
    rows = await _try_rows(cursor, (
        ("SELECT * FROM oceanbase.V$OB_MEMSTORE", None),
        ("SELECT * FROM oceanbase.GV$OB_MEMSTORE WHERE 1 = 1" + _TENANT_FILTER, None),
    ))
    if not rows:
        return

    used = _sum(rows, "memstore_used", "memstore_size")
    limit = _sum(rows, "memstore_limit", "memstore_limit_size")
    frozen = _sum(rows, "freeze_cnt", "freeze_count")

    if used is not None:
        values["dbm_ob_memstore_used_bytes"] = used
    pct = _pct(used, limit)
    if pct is not None:
        values["dbm_ob_memstore_used_pct"] = pct
    if frozen is not None:
        values["dbm_ob_freeze_total"] = frozen


# ── 租户内存与 UNIT 配额 ─────────────────────────────────────────────────
async def _collect_tenant_memory(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """租户内存占用率。

    `V$OB_TENANT_MEMORY` 的列是 **HOLD / FREE**（4.x 实测：TENANT_ID, SVR_IP,
    SVR_PORT, HOLD, FREE），**没有 `used`**。照 Oracle 那套取 `used` 会得到
    `_sum(...) = None`，于是这条指标在 4.x 上永久缺失 —— 而且不报错。
    实际占用 = HOLD - FREE，分母是 HOLD（租户已从内存池拿到的量）。

    必须先按 `effective_tenant_id()` 过滤：sys 租户下这个视图会返回**所有租户**
    （sys / meta / 业务），直接求和会把 meta 租户那个接近 INT64_MAX 的 FREE
    加进来，相减为负 —— 只能输出 0%，比缺失更容易误导。
    """
    rows = await _try_rows(cursor, (
        ("SELECT * FROM oceanbase.V$OB_TENANT_MEMORY "
         "WHERE tenant_id = effective_tenant_id()", None),
        ("SELECT * FROM oceanbase.V$OB_TENANT_MEMORY", None),
        ("SELECT * FROM oceanbase.GV$OB_TENANT_MEMORY WHERE 1 = 1" + _TENANT_FILTER, None),
    ))
    if not rows:
        return
    hold = _sum(rows, "hold")
    free = _sum(rows, "free")
    if hold is not None and free is not None:
        used = hold - free
    else:
        used = _sum(rows, "used")
    # used <= 0 说明 FREE 不是「空闲」而是「上限」（sys 与 meta 租户就是这样），
    # 相减没有意义 —— 宁可不输出，也不给一个恒 0 的使用率
    if used is None or used <= 0:
        return
    pct = _pct(used, hold)
    if pct is not None:
        values["dbm_ob_tenant_mem_used_pct"] = pct


async def _collect_units(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """UNIT 配额（CPU 核数 / 内存）。

    这两个是**分母**：CPU 打满、内存告急的判断都依赖「配额有多大」。
    没有它们，`dbm_ob_memstore_used_pct` 只能看出「用了多少」，看不出
    「还能不能撑住」。
    """
    rows = await _try_rows(cursor, (
        ("SELECT * FROM oceanbase.V$OB_UNITS", None),
        ("SELECT * FROM oceanbase.GV$OB_UNITS WHERE 1 = 1" + _TENANT_FILTER, None),
    ))
    if not rows:
        return
    cpu = _sum(rows, "max_cpu", "cpu_capacity")
    mem = _sum(rows, "memory_size", "mem_size")
    if cpu is not None:
        values["dbm_ob_unit_cpu_cores"] = cpu
    if mem is not None:
        values["dbm_ob_unit_mem_bytes"] = mem


# ── 日志流（LS）副本角色 ────────────────────────────────────────────────
async def _collect_ls_leader(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """统计无 LEADER 的日志流数量。

    只有 LEADER 副本接受写入，某个 LS 没有 LEADER 时其上的分区**直接不可写**，
    表现为部分业务报错、部分正常 —— 这是 OB 最难定位的一类故障，
    连接数/慢查询/CPU 全都正常。所以单独成一个指标。
    """
    rows = await _try_rows(cursor, (
        ("SELECT ls_id, role FROM oceanbase.V$OB_LS_LOCATIONS", None),
        ("SELECT ls_id, role FROM oceanbase.DBA_OB_LS_LOCATIONS", None),
        ("SELECT ls_id, role FROM oceanbase.CDB_OB_LS_LOCATIONS WHERE 1 = 1" + _TENANT_FILTER, None),
    ))
    if not rows:
        return

    leaders: Dict[str, int] = {}
    for row in rows:
        ls_id = row.get("ls_id", row.get("LS_ID"))
        if ls_id is None:
            continue
        key = str(ls_id)
        role = str(row.get("role", row.get("ROLE")) or "").upper()
        leaders[key] = leaders.get(key, 0) + (1 if role == "LEADER" else 0)
    if not leaders:
        return
    values["dbm_ob_ls_leader_missing"] = float(sum(1 for n in leaders.values() if n == 0))


# ── observer 存活与数据盘 ───────────────────────────────────────────────
async def _collect_servers(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    rows = await _try_rows(cursor, (
        ("SELECT * FROM oceanbase.DBA_OB_SERVERS", None),
        ("SELECT * FROM oceanbase.GV$OB_SERVERS", None),
    ))
    if rows:
        down = 0
        for row in rows:
            status = str(row.get("status", row.get("STATUS")) or "").upper()
            if status and status != "ACTIVE":
                down += 1
        values["dbm_ob_server_down"] = float(down)

    # 数据盘：集群级内部视图，通常只有 sys 租户可读。读不到就不输出 ——
    # 远程实例拿本机磁盘顶替会得到完全无关的数字（M1 已确认过这个错误）。
    disk_rows = await _try_rows(cursor, (
        ("SELECT * FROM oceanbase.__all_virtual_disk_stat", None),
        ("SELECT * FROM oceanbase.V$OB_DISK_STAT", None),
        ("SELECT * FROM oceanbase.GV$OB_DISK_STAT", None),
    ))
    if not disk_rows:
        return
    used = _sum(disk_rows, "used_size", "data_used_size")
    total = _sum(disk_rows, "total_size", "data_capacity")
    pct = _pct(used, total)
    if pct is not None:
        values["dbm_ob_server_disk_used_pct"] = pct
        # 同一件事的标准名：数据盘水位就是「磁盘使用率」，不必再让前端自己换算
        values.setdefault("dbm_disk_used_pct", pct)


# ── 合并（compaction） ──────────────────────────────────────────────────
#: 视为「已完成/空闲」的状态。除此之外都算未完成 —— 未知状态算异常而不是算正常，
#: 否则版本新增一个中间态（如 MERGING/COMPACTING）就会被静默当成 IDLE。
_IDLE_STATES = {"IDLE", "FINISH", "FINISHED", "SUCCESS", "SUCCEED"}


async def _collect_compaction(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    rows = await _try_rows(cursor, (
        ("SELECT * FROM oceanbase.V$OB_COMPACTION_PROGRESS", None),
        ("SELECT * FROM oceanbase.DBA_OB_MAJOR_COMPACTION", None),
        ("SELECT * FROM oceanbase.CDB_OB_MAJOR_COMPACTION WHERE 1 = 1" + _TENANT_FILTER, None),
    ))
    if rows is None:
        return
    pending = 0
    for row in rows:
        status = str(row.get("status", row.get("STATUS")) or "").upper()
        if status not in _IDLE_STATES:
            pending += 1
    # 查询成功但没有行：合并视图已就绪且当前无任务，0 是确定值
    values["dbm_ob_compaction_pending"] = float(pending)


# ── SQL 审计：慢 SQL / 错误率 / 排队时间 ────────────────────────────────
async def _audit_time_is_micro(cursor: Any, view: str) -> bool:
    """`REQUEST_TIME` 的单位在版本间不同，必须先判定再写谓词。

    OB 4.x 实测 `REQUEST_TIME` 是 **bigint 微秒 epoch**
    （如 1795850437913702）。若沿用 `request_time > NOW() - INTERVAL 300 SECOND`，
    OB 会把 datetime 隐式转成数字 20261128152037 再和 1.79e15 比 ——
    **不报错，恒为假**，于是三条审计指标静默消失，而覆盖率仍显示已采集。
    3.x 上该列是 datetime，反过来比微秒谓词同样恒假。所以只能二选一。
    """
    if view in _audit_time_micro:
        return _audit_time_micro[view]
    is_micro = True  # 判不出来时押 4.x（当前主流），但先尽力判
    rows = await _try_rows(cursor, ((f"DESCRIBE oceanbase.{view}", None),))
    for row in rows or ():
        field = str(row.get("field") or row.get("FIELD") or "").lower()
        if field == "request_time":
            typ = str(row.get("type") or row.get("TYPE") or "").lower()
            is_micro = not ("datetime" in typ or "timestamp" in typ)
            break
    _audit_time_micro[view] = is_micro
    return is_micro


async def _collect_sql_audit(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """窗口统计（gauge，不是 counter）。

    过滤内层 SQL（`is_inner_sql = 0`）：OB 自身的后台任务（合并、统计信息收集）
    也会进审计表，混进来会让「慢 SQL 数」在凌晨合并窗口固定飙高，
    这种「每天同一时间必然出现的告警」会训练值班人忽略它。

    带 `is_inner_sql` 的查询在个别版本上会因列不存在报错，所以保留无过滤的变体
    作为兜底（口径略宽，但总比整组指标消失好）。
    """
    window = SQL_AUDIT_WINDOW_SECONDS
    threshold = SLOW_SQL_THRESHOLD_US
    # 时间谓词按 REQUEST_TIME 的实际类型生成（见 _audit_time_is_micro）。
    # 微秒口径用 UNIX_TIMESTAMP(NOW()) 在库内换算，避免采集机与库的时钟/时区差。
    uses_micro = await _audit_time_is_micro(cursor, "V$OB_SQL_AUDIT")
    if uses_micro:
        window_cond = f"request_time > (UNIX_TIMESTAMP(NOW()) - {window}) * 1000000"
    else:
        window_cond = f"request_time > NOW() - INTERVAL {window} SECOND"
    base = f"""
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN elapsed_time > %s THEN 1 ELSE 0 END) AS slow,
               SUM(CASE WHEN ret_code <> 0 THEN 1 ELSE 0 END) AS errs,
               AVG(queue_time) AS queue_us
        FROM {{view}}
        WHERE {window_cond} {{extra}}
    """
    rows = await _try_rows(cursor, (
        (base.format(view="oceanbase.V$OB_SQL_AUDIT", extra="AND is_inner_sql = 0"), (threshold,)),
        (base.format(view="oceanbase.V$OB_SQL_AUDIT", extra=""), (threshold,)),
        (base.format(view="oceanbase.GV$OB_SQL_AUDIT",
                     extra="AND is_inner_sql = 0" + _TENANT_FILTER), (threshold,)),
        (base.format(view="oceanbase.GV$OB_SQL_AUDIT", extra=_TENANT_FILTER.lstrip()),
         (threshold,)),
    ))
    if not rows:
        return

    row = rows[0]
    total = _pick(row, "total")
    # 窗口内 0 条样本时，比例全是「无意义」，输出 0 会被当成「一切正常」
    if not total:
        return

    slow = _pick(row, "slow")
    if slow is not None:
        values["dbm_ob_slow_sql_recent"] = slow

    errs = _pick(row, "errs")
    ratio = _ratio(errs, total)
    if ratio is not None:
        values["dbm_ob_sql_error_ratio"] = ratio

    queue_us = _pick(row, "queue_us")
    if queue_us is not None:
        values["dbm_ob_queue_time_avg_seconds"] = round(queue_us / 1_000_000.0, 6)


def reset_caches() -> None:
    """清空进程内缓存（测试用）"""
    _disk_cache.clear()
    _audit_time_micro.clear()


__all__ = ["OceanBaseAdapter", "reset_caches"]
