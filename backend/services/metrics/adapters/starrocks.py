"""StarRocks 采集适配器（M7）

为什么不能继续复用 MySQLAdapter
--------------------------------
MySQLAdapter 的第一条 SQL 是 `SHOW GLOBAL STATUS`，而 **StarRocks 不支持它**
（information_schema 里也没有 GLOBAL_STATUS 表）。也就是说 M0~M6 期间
starrocks 的监控一直是「目录显示覆盖率高、实际一条也采不到」。
StarRocks 的真实指标在 `SHOW PROC` 与 `information_schema` 的其它表里。

与 Doris 的关系
---------------
Doris 是 StarRocks 的前身，SHOW PROC 的协议与列名一致，所以**声明层**共用
`specs/_olap.py` 的构造器。**采集代码不共用**：两个产品的版本已经分叉
（Doris 没有 `information_schema.loads`），共用一份函数会让「改一个库、
静默影响另一个库」。

两个必须注意的取值陷阱
----------------------
1. `Alive` 是字符串 `"true"` / `"false"`。直接 `if alive:` 会把 `"false"` 判成真，
   于是 BE 全挂也显示 0 个 down。必须走 `_truthy()`。
2. `UsedPct` / `MaxDiskUsedPct` 是带百分号的字符串 `"8.23 %"`，
   `float()` 会抛异常；异常被 `_flt` 吞掉后就是「静默没有这个指标」。

两条设计约定
------------
- **每组查询独立降级**：`SHOW PROC '/cluster_balance'` 在不同版本返回结构不同
  （`<pending>` / `PendingTabletNum`），解析不出来只丢这一个指标。
- **取最大值而不是平均值**判磁盘：OLAP 写入量大，一个 BE 打满就足以让导入失败，
  平均值会把这个信号稀释掉。
"""
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

import aiomysql

from services.metrics.adapters.base import BaseAdapter, SeriesKey
from services.metrics.specs._olap import LOAD_WINDOW_SECONDS

logger = logging.getLogger(__name__)

#: 容量单位换算。SHOW PROC 返回的是 "1.945 TB" 这种人类可读字符串，
#: 不换算成字节就没法做趋势与阈值。
_UNITS = {
    "B": 1.0,
    "BYTES": 1.0,
    "KB": 1024.0,
    "MB": 1024.0 ** 2,
    "GB": 1024.0 ** 3,
    "TB": 1024.0 ** 4,
    "PB": 1024.0 ** 5,
}


# ── 小工具 ──────────────────────────────────────────────────────────────
def _flt(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _raw(row: Dict[str, Any], *names: str) -> Any:
    lowered = {str(k).lower(): v for k, v in (row or {}).items()}
    for name in names:
        if name.lower() in lowered:
            return lowered[name.lower()]
    return None


def _pick(row: Dict[str, Any], *names: str) -> Optional[float]:
    return _flt(_raw(row, *names))


def parse_percent(value: Any) -> Optional[float]:
    """`"8.23 %"` → 8.23。取不到或格式不符返回 None（不补 0）。"""
    if value is None:
        return None
    text = str(value).strip().replace("%", "").strip()
    if not text:
        return None
    return _flt(text)


def parse_size(value: Any) -> Optional[float]:
    """`"1.945 TB"` / `"0.000"` → 字节数。"""
    if value is None:
        return None
    parts = str(value).strip().split()
    if not parts:
        return None
    num = _flt(parts[0])
    if num is None:
        return None
    if len(parts) == 1:
        return num
    return num * _UNITS.get(parts[1].upper(), 1.0)


def _truthy(value: Any) -> Optional[bool]:
    """把 `"true"` / `"1"` / `True` 归一成 bool。

    注意 `bool("false")` 是 True —— 这里必须显式比较字符串，
    否则「BE 全挂了」会显示成 0 个 down（M6 在 Redis 的 aof_enabled 上踩过同类问题）。
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "up", "alive"):
        return True
    if text in ("0", "false", "no", "off", "down"):
        return False
    return None


def _has_disk(row: Dict[str, Any]) -> bool:
    """这个 BE 是否真的报了可用容量（`TotalCapacity > 0`）。

    为 False 的形态：BE 注册成功、`Alive=true`，但一块盘都没报上来，
    `MaxDiskUsedPct` 恒为 `0.00 %`。把它当成「最空的 BE」算倾斜度会得到 100 %，
    报警指向「数据严重倾斜」，而真正的原因是这个节点没有可用存储 ——
    按倾斜去查永远查不到根因。

    列缺失（老版本没有 TotalCapacity）时返回 True：看不到容量就不要擅自
    把节点踢出统计，保留旧口径。
    """
    total = parse_size(_raw(row, "totalcapacity", "total_capacity"))
    return total is None or total > 0


async def _rows(cursor: Any, sql: str, args: Any = None) -> List[Dict[str, Any]]:
    await cursor.execute(sql, args)
    fetched = await cursor.fetchall()
    return [dict(r) for r in (fetched or ())]


async def _try_rows(cursor: Any, candidates: Sequence[Tuple[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    """按顺序尝试候选语句；全部失败返回 None。失败只记 debug。"""
    last: Optional[Exception] = None
    for sql, args in candidates:
        try:
            return await _rows(cursor, sql, args)
        except Exception as e:  # noqa: BLE001
            last = e
    if last is not None:
        logger.debug("StarRocks 候选查询全部失败（%s）：%s",
                     candidates[0][0].split("\n")[0][:60], last)
    return None


class StarRocksAdapter(BaseAdapter):
    db_type = "starrocks"

    EMITS: Tuple[str, ...] = (
        # ── 标准层（StarRocks 能取到的少数通用语义）──
        "dbm_uptime_seconds",
        "dbm_connections_current",
        "dbm_connections_running",
        "dbm_connections_limit",
        "dbm_disk_used_bytes",
        "dbm_disk_used_pct",
        # ── StarRocks 原生层 ──
        "dbm_sr_fe_down",
        "dbm_sr_backend_down",
        "dbm_sr_backend_count",
        "dbm_sr_backend_used_pct",
        "dbm_sr_disk_skew_pct",
        "dbm_sr_tablet_count",
        "dbm_sr_tablet_skew_ratio",
        "dbm_sr_partition_count",
        "dbm_sr_unhealthy_tablet",
        "dbm_sr_load_pending",
        "dbm_sr_load_failed_recent",
    )

    #: 语义上适用但本版未实现。StarRocks 有慢查询日志（fe.audit.log / audit_log 表）
    #: 与 FE 启动时间，但都需要额外配置或解析文件，本版不做；
    #: `dbm_uptime_seconds` 在 SHOW PROC '/frontends' 里没有对应列。
    #: 慢查询：StarRocks 的审计日志需要单独开启（FE 配置 audit_log_enable），
    #: 且默认库 `starrocks_audit_db__` 在本次真机上**不存在**；即使开启了，
    #: 它也是按时间滚动的表而不是单调累计计数器，不能喂给 counter 型声明。
    #: FE 启动时间已经从 `SHOW PROC '/frontends'` 的 StartTime 取到（见 _collect_uptime）。
    KNOWN_GAPS: Tuple[str, ...] = (
        "dbm_slow_queries_total",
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
            port=int(getattr(instance, "port", None) or 9030),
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
                await _collect_backends(cursor, values)
                await _collect_statistic(cursor, values)
                await _collect_balance(cursor, values)
                await _collect_frontends(cursor, values)
                await _collect_processlist(cursor, values)
                await _collect_connections_limit(cursor, values)
                await _collect_loads(cursor, values)
            return values
        finally:
            try:
                connection.close()
            except Exception:  # noqa: BLE001
                pass


# ── BE：存活、容量、tablet 分布 ─────────────────────────────────────────
async def _collect_backends(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    rows = await _try_rows(cursor, (("SHOW PROC '/backends'", None),))
    if not rows:
        return

    down = 0
    counted = False
    tablets: List[float] = []
    used: List[float] = []
    data_bytes: Optional[float] = None

    for row in rows:
        alive = _truthy(_raw(row, "alive"))
        if alive is not None:
            counted = True
            if not alive:
                down += 1

        num = _pick(row, "tabletnum", "tablet_num")
        if num is not None:
            tablets.append(num)

        pct = parse_percent(_raw(row, "maxdiskusedpct", "max_disk_used_pct", "usedpct", "used_pct"))
        if pct is not None and _has_disk(row):
            used.append(pct)

        size = parse_size(_raw(row, "datausedcapacity", "data_used_capacity"))
        if size is not None:
            data_bytes = (data_bytes or 0.0) + size

    values["dbm_sr_backend_count"] = float(len(rows))
    if counted:
        values["dbm_sr_backend_down"] = float(down)

    if tablets:
        values["dbm_sr_tablet_count"] = float(sum(tablets))
        avg = sum(tablets) / len(tablets)
        if len(tablets) > 1 and avg > 0:
            values["dbm_sr_tablet_skew_ratio"] = round(max(tablets) / avg, 3)

    if used:
        worst = max(used)
        values["dbm_sr_backend_used_pct"] = round(worst, 2)
        # 标准层同一个量：磁盘使用率取「最满的那个 BE」，与健康分的口径一致
        values.setdefault("dbm_disk_used_pct", round(worst, 2))
        if len(used) > 1 and worst > 0:
            values["dbm_sr_disk_skew_pct"] = round((worst - min(used)) / worst * 100, 2)

    if data_bytes is not None:
        values["dbm_disk_used_bytes"] = data_bytes


# ── 分区数（/statistic） ────────────────────────────────────────────────
def _is_total_row(row: Dict[str, Any]) -> bool:
    """识别 `SHOW PROC '/statistic'` 末尾的汇总行（`DbId='Total'`）。

    这一行不是「又一个库」，是 FE 已经算好的总和；逐行求和会把它再加一遍，
    分区数于是恰好翻倍。数值本身看着不离谱，所以只能靠对账发现 ——
    真机上 StarRocks 16 个分区报成了 32。
    """
    raw = _raw(row, "dbid", "db_id")
    return raw is not None and str(raw).strip().lower() == "total"


async def _collect_statistic(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """`SHOW PROC '/statistic'` 按库一行。部分版本没有 PartitionNum 列，
    取不到就不输出（不拿 tablet 数顶替 —— 两者数量级差很多）。"""
    rows = await _try_rows(cursor, (("SHOW PROC '/statistic'", None),))
    if not rows:
        return
    for row in rows:
        if _is_total_row(row):
            num = _pick(row, "partitionnum", "partition_num")
            if num is not None:
                values["dbm_sr_partition_count"] = num
                return
    total: Optional[float] = None
    for row in rows:
        num = _pick(row, "partitionnum", "partition_num")
        if num is not None:
            total = (total or 0.0) + num
    if total is not None:
        values["dbm_sr_partition_count"] = total


# ── 副本修复队列（/cluster_balance） ────────────────────────────────────
async def _collect_balance(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """这个视图有三种形态，且都真实存在过：

      A `{"<total>": 10, "<pending>": 3}`            —— 列名就是键名
      B `[{"Item": "PendingTabletNum", "Count": 5}]` —— 两列表，键名在**值**里
      C 键名写成 `pending_tablet` 之类的下划线形式

    所以先看列名含 pending，再看第一列的值含 pending（数字取第二列），
    两条都不中就跳过。写死行号或写死列名都会在版本升级后静默取到别的数字。
    """
    rows = await _try_rows(cursor, (("SHOW PROC '/cluster_balance'", None),))
    if not rows:
        return
    for row in rows:
        items = list(row.items())
        if not items:
            continue
        key = str(items[0][0]).strip().lower().replace("<", "").replace(">", "")
        if "pending" in key:
            value = _flt(items[0][1])
        else:
            if "pending" not in str(items[0][1] or "").strip().lower():
                continue
            value = _flt(items[1][1]) if len(items) > 1 else None
        if value is not None:
            values["dbm_sr_unhealthy_tablet"] = value
            return


# ── FE 存活 ─────────────────────────────────────────────────────────────
async def _collect_frontends(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    rows = await _try_rows(cursor, (("SHOW PROC '/frontends'", None),))
    if not rows:
        return
    down = 0
    counted = False
    for row in rows:
        alive = _truthy(_raw(row, "alive"))
        if alive is not None:
            counted = True
            if not alive:
                down += 1
    if counted:
        values["dbm_sr_fe_down"] = float(down)
    await _collect_uptime(cursor, rows, values)


def _as_datetime(value: Any) -> Optional[datetime]:
    """启动时间列 → datetime（aiomysql 通常给 datetime，文本协议下是字符串）。"""
    if isinstance(value, datetime):
        return value
    if value is None:
        return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


async def _collect_uptime(cursor: Any, rows: List[Dict[str, Any]],
                          values: Dict[SeriesKey, float]) -> None:
    """FE 运行时长 = 库内 NOW() - StartTime。

    必须用**数据库自己的时钟**相减：FE 容器常跑在 UTC 而采集机在东八区，
    拿本机时间去减会固定差 8 小时。StarRocks 的列就是 `StartTime`。
    """
    if "dbm_uptime_seconds" in values or not rows:
        return
    start = None
    for row in rows:
        start = _as_datetime(_raw(row, "starttime", "laststarttime")) or start
    if start is None:
        return
    now_rows = await _try_rows(cursor, (("SELECT NOW() AS now_ts", None),))
    now = _as_datetime(_raw(now_rows[0], "now_ts")) if now_rows else None
    if now is None:
        return
    uptime = (now - start).total_seconds()
    if uptime >= 0:
        values["dbm_uptime_seconds"] = round(uptime, 1)


# ── 连接数（PROCESSLIST） ───────────────────────────────────────────────
async def _collect_processlist(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """StarRocks 没有 `Threads_connected` 状态变量，只能数 PROCESSLIST。

    活跃数按 `Command != 'Sleep'` 判断（与 MySQL 的 Threads_running 语义对齐）；
    部分版本没有 Command 列，此时只输出连接总数、不输出活跃数。
    """
    rows = await _try_rows(cursor, (
        ("SHOW PROCESSLIST", None),
        ("SELECT * FROM information_schema.PROCESSLIST", None),
    ))
    if rows is None:
        return
    values["dbm_connections_current"] = float(len(rows))
    if not rows:
        values["dbm_connections_running"] = 0.0
        return
    if _raw(rows[0], "command") is None:
        return
    running = 0
    for row in rows:
        cmd = str(_raw(row, "command") or "").strip().lower()
        if cmd and cmd != "sleep":
            running += 1
    values["dbm_connections_running"] = float(running)


# ── 连接上限 ───────────────────────────────────────────────────────────
async def _collect_connections_limit(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """连接上限，取自 FE 配置 `qe_max_connection`。

    StarRocks 的 `SHOW VARIABLES` 里没有 max_connections，上限只存在于 FE 配置。
    补这一项是为了让健康分的连接维度能算出「已用 / 上限」—— 只有分子时该维度
    会被判为「未覆盖」，看起来像采集失败，实际只是缺分母。

    注意 StarRocks 返回的列比 Doris 多一列 `AliasNames`，所以必须按列名取值，
    不能按下标（下标一挪就取到别名数组上，`float("[]")` 抛异常后静默丢失）。
    """
    rows = await _try_rows(cursor, (
        ("ADMIN SHOW FRONTEND CONFIG LIKE 'qe_max_connection'", None),
    ))
    if not rows:
        return
    raw = _raw(rows[0], "value")
    try:
        limit = float(str(raw).strip())
    except (TypeError, ValueError):
        return
    if limit > 0:
        values["dbm_connections_limit"] = limit


# ── 导入任务（information_schema.loads，StarRocks 2.4+） ────────────────
async def _collect_loads(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """导入积压是 OLAP 库最容易被忽略的故障：查询侧全绿、报表数据不再更新。"""
    window = LOAD_WINDOW_SECONDS
    rows = await _try_rows(cursor, (
        ("SELECT COUNT(*) AS total, "
         "SUM(CASE WHEN UPPER(STATE) IN ('PENDING', 'LOADING') THEN 1 ELSE 0 END) AS pending "
         "FROM information_schema.loads", None),
        ("SELECT COUNT(*) AS total, "
         "SUM(CASE WHEN UPPER(STATE) IN ('PENDING', 'LOADING') THEN 1 ELSE 0 END) AS pending "
         f"FROM information_schema.loads WHERE CREATE_TIME > NOW() - INTERVAL {window} SECOND", None),
    ))
    if not rows:
        return
    row = rows[0]
    total = _pick(row, "total")
    pending = _pick(row, "pending")
    if total is not None and pending is not None:
        # loads 表可读时，0 是确定值（没有积压）
        values["dbm_sr_load_pending"] = pending

    failed = await _try_rows(cursor, (
        ("SELECT COUNT(*) AS failed FROM information_schema.loads "
         f"WHERE UPPER(STATE) = 'CANCELLED' AND CREATE_TIME > NOW() - INTERVAL {window} SECOND", None),
    ))
    if not failed:
        return
    # 窗口内一条导入任务都没有时，失败数 0 是「无样本」而非「一切正常」
    if not total:
        return
    f = _pick(failed[0], "failed")
    if f is not None:
        values["dbm_sr_load_failed_recent"] = f


__all__ = ["StarRocksAdapter", "parse_percent", "parse_size"]
