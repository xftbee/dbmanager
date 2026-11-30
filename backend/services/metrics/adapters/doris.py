"""Doris 采集适配器（M7）

为什么不能继续复用 MySQLAdapter
--------------------------------
与 StarRocks 完全同一个原因：MySQLAdapter 依赖 `SHOW GLOBAL STATUS`，
**Doris 不支持它**，所以 M0~M6 期间 doris 实例的监控一直是「目录显示覆盖、
实际一条也采不到」。Doris 的真实指标在 `SHOW PROC` 里。

与 StarRocks 的差异（仅三处）
-----------------------------
1. **没有 `information_schema.loads`**。导入任务只能逐库 `SHOW LOAD`，
   库多时开销不可控，本版不实现，因此也**不声明** `dbm_doris_load_*`
   （声明了永远不出数，就是 M7 要修的那类假覆盖）。
2. `SHOW PROC '/backends'` 在 1.x 把小版本号放在 `Version` 列尾部，不影响取数。
3. `/cluster_balance` 的键名历史上用过 `<total>/<pending>/<running>` 与
   `PendingTabletNum` 两种，解析按「键名含 pending」模糊匹配。

采集代码**与 StarRocks 分开**：两个产品已经分叉，共用一份函数会让
「改一个库、静默影响另一个库」。共用的只有 `specs/_olap.py` 的声明构造器。

两个取值陷阱（与 StarRocks 相同，各写一次是因为回归要各自断言）
---------------------------------------------------------------
`Alive` 是字符串 `"true"/"false"`（`bool("false")` 为真），
`UsedPct` 是 `"8.23 %"` 带百分号的字符串（`float()` 会抛异常）。
"""
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

import aiomysql

from services.metrics.adapters.base import BaseAdapter, SeriesKey

logger = logging.getLogger(__name__)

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
    """`"8.23 %"` → 8.23。"""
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
    """`"false"` 必须判成 False —— `bool("false")` 是 True。"""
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
    """这个 BE 是否真的报了可用容量。

    什么时候为 False：BE 已注册、心跳正常（`Alive=true`），但 `TotalCapacity=0.000`。
    真机上它是「FE 拿不到磁盘上报」的形态 —— BE 连不上 master 的 rpc_port
    （`Unable to connect to <fe>:9020`），心跳能过所以 `Alive` 是 true，
    磁盘与 tablet 数却一直报不上来。

    这种节点 `MaxDiskUsedPct` 恒为 `0.00 %`。如果把它当成「最空的 BE」参与
    倾斜度计算：(26.8 - 0) / 26.8 = 100 % —— 报警说「磁盘严重倾斜」，
    实际原因是这台机器没有可用存储。查倾斜查不到根因，真正的问题被带偏。

    判断取「列缺失 ⇒ 视为有盘」：老版本没有 TotalCapacity 列时不能据此排除，
    宁可保留旧口径，也不要在看不到容量的情况下擅自把节点踢出统计。
    """
    total = parse_size(_raw(row, "totalcapacity", "total_capacity"))
    return total is None or total > 0


async def _rows(cursor: Any, sql: str, args: Any = None) -> List[Dict[str, Any]]:
    await cursor.execute(sql, args)
    fetched = await cursor.fetchall()
    return [dict(r) for r in (fetched or ())]


async def _try_rows(cursor: Any, candidates: Sequence[Tuple[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    last: Optional[Exception] = None
    for sql, args in candidates:
        try:
            return await _rows(cursor, sql, args)
        except Exception as e:  # noqa: BLE001
            last = e
    if last is not None:
        logger.debug("Doris 候选查询全部失败（%s）：%s",
                     candidates[0][0].split("\n")[0][:60], last)
    return None


class DorisAdapter(BaseAdapter):
    db_type = "doris"

    EMITS: Tuple[str, ...] = (
        # ── 标准层 ──
        "dbm_uptime_seconds",
        "dbm_connections_current",
        "dbm_connections_running",
        "dbm_connections_limit",
        "dbm_disk_used_bytes",
        "dbm_disk_used_pct",
        # ── Doris 原生层 ──
        "dbm_doris_fe_down",
        "dbm_doris_backend_down",
        "dbm_doris_backend_count",
        "dbm_doris_backend_used_pct",
        "dbm_doris_disk_skew_pct",
        "dbm_doris_tablet_count",
        "dbm_doris_tablet_skew_ratio",
        "dbm_doris_partition_count",
        "dbm_doris_unhealthy_tablet",
    )

    #: 语义适用但本版未实现。
    #:
    #: 慢查询：Doris 的 `__internal_schema.audit_log` 确实存在且可读
    #: （真机 103 行、query_time>1 的有 78 行），但它是**按时间分区滚动**的表 ——
    #: 统计出来的是「保留期内有多少条慢查询」，不是单调累计计数器。
    #: 声明层 `dbm_slow_queries_total` 是 counter，喂窗口值会让 `rate()` 时正时负，
    #: 所以宁可不补，等有了「累计慢查询数」的源再说。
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

    values["dbm_doris_backend_count"] = float(len(rows))
    if counted:
        values["dbm_doris_backend_down"] = float(down)

    if tablets:
        values["dbm_doris_tablet_count"] = float(sum(tablets))
        avg = sum(tablets) / len(tablets)
        if len(tablets) > 1 and avg > 0:
            values["dbm_doris_tablet_skew_ratio"] = round(max(tablets) / avg, 3)

    if used:
        worst = max(used)
        values["dbm_doris_backend_used_pct"] = round(worst, 2)
        values.setdefault("dbm_disk_used_pct", round(worst, 2))
        if len(used) > 1 and worst > 0:
            values["dbm_doris_disk_skew_pct"] = round((worst - min(used)) / worst * 100, 2)

    if data_bytes is not None:
        values["dbm_disk_used_bytes"] = data_bytes


# ── 分区数 ─────────────────────────────────────────────────────────────
def _is_total_row(row: Dict[str, Any]) -> bool:
    """识别 `SHOW PROC '/statistic'` 末尾的汇总行。

    这个视图按库一行，最后一行的 `DbId` 是字符串 `Total`、`DbName` 存的是
    **库的个数**（数字）而不是库名。它不是「又一个库」，而是 FE 已经算好的总和。

    早先无条件逐行求和，于是汇总行被再加一遍 —— 分区数恰好翻倍（真机
    labdb 8 个分区时报出 16，StarRocks 16 报 32）。这个错很隐蔽：
    数字本身看着正常，量级也没离谱，只有和 Total 行对一下才会发现是两倍。
    """
    raw = _raw(row, "dbid", "db_id")
    return raw is not None and str(raw).strip().lower() == "total"


async def _collect_statistic(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    rows = await _try_rows(cursor, (("SHOW PROC '/statistic'", None),))
    if not rows:
        return
    # 有汇总行就直接用它（FE 算的，口径与我们一致）；没有才逐库累加。
    for row in rows:
        if _is_total_row(row):
            num = _pick(row, "partitionnum", "partition_num")
            if num is not None:
                values["dbm_doris_partition_count"] = num
                return
    total: Optional[float] = None
    for row in rows:
        num = _pick(row, "partitionnum", "partition_num")
        if num is not None:
            total = (total or 0.0) + num
    if total is not None:
        values["dbm_doris_partition_count"] = total


# ── 副本修复队列 ───────────────────────────────────────────────────────
async def _collect_balance(cursor: Any, values: Dict[SeriesKey, float]) -> None:
    """三种形态都真实存在过：列名是 `<pending>`、两列表 `{Item, Count}`、
    下划线键 `pending_tablet`。先看列名含 pending，再看第一列的值含 pending。"""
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
            values["dbm_doris_unhealthy_tablet"] = value
            return


# ── FE 存活 ────────────────────────────────────────────────────────────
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
        values["dbm_doris_fe_down"] = float(down)
    await _collect_uptime(cursor, rows, values)


def _as_datetime(value: Any) -> Optional[datetime]:
    """把 FE 的启动时间列转成 datetime。

    aiomysql 一般直接给 datetime；但 `SHOW PROC` 走的是文本协议，
    部分版本给字符串。两种都接，解析不了返回 None（不猜）。
    """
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
    """FE 运行时长 = 库内 NOW() - 启动时间。

    两个时间都取**数据库自己的时钟**：容器里 FE 常跑在 UTC 而采集机在东八区，
    用本机时间去减会差 8 小时（Oracle 的 startup_time 已经踩过同一个坑）。
    Doris 的列叫 `LastStartTime`（不是 StartTime），另有 `LiveSince` 可兜底。
    """
    if "dbm_uptime_seconds" in values or not rows:
        return
    start = None
    for row in rows:
        start = (_as_datetime(_raw(row, "laststarttime", "starttime", "livesince"))
                 or start)
    if start is None:
        return
    now_rows = await _try_rows(cursor, (("SELECT NOW() AS now_ts", None),))
    now = _as_datetime(_raw(now_rows[0], "now_ts")) if now_rows else None
    if now is None:
        return
    uptime = (now - start).total_seconds()
    if uptime >= 0:
        values["dbm_uptime_seconds"] = round(uptime, 1)


# ── 连接数 ─────────────────────────────────────────────────────────────
async def _collect_processlist(cursor: Any, values: Dict[SeriesKey, float]) -> None:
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
    """连接上限。

    Doris 没有 MySQL 那种 `max_connections` 会话变量（`SHOW VARIABLES` 里查不到），
    上限在 FE 配置 `qe_max_connection` 里，只能走 `ADMIN SHOW FRONTEND CONFIG`。

    没有这一项，健康分的连接维度就永远算不出来：`_score_connections` 要的是
    「已用 / 上限」，只有分子没有分母时会判定「未覆盖」—— 界面上表现为
    「采集不到」，而实际上连接数一直都采到了，缺的只是分母。
    """
    rows = await _try_rows(cursor, (
        ("ADMIN SHOW FRONTEND CONFIG LIKE 'qe_max_connection'", None),
    ))
    if not rows:
        return
    # 列名 Key/Value；StarRocks 同一条语句多一列 AliasNames，按名取值不受影响
    raw = _raw(rows[0], "value")
    try:
        limit = float(str(raw).strip())
    except (TypeError, ValueError):
        return
    if limit > 0:
        values["dbm_connections_limit"] = limit


__all__ = ["DorisAdapter", "parse_percent", "parse_size"]
