"""MongoDB 采集适配器（M6）。

三条与关系库不同的实现决定
--------------------------
1. **只开一条连接、只跑 3~4 个命令**。`serverStatus` 一次拿到 90% 的指标
   （连接、opcounters、WiredTiger、网络、断言），不需要逐项查询。MongoDB 的命令
   开销不大，但 `dbStats` 要扫集合元数据，所以按 `disk_ttl` 缓存。
2. **副本集命令失败不是错误**。单机部署上 `replSetGetStatus` 返回
   `NoReplicationEnabled(76)` / `NotYetInitialized(94)`，直接跳过复制相关指标，
   不补 0。
3. **权限不足时降级而不是整轮失败**。云上 MongoDB（Atlas / 阿里云）的只读账号
   常常没有 `clusterMonitor` 角色，`serverStatus` 会直接报错。此时本 adapter
   仍然尝试复制与容量部分，能采多少算多少；只有「连不上」才向上抛。

连接串与平台其它 MongoDB 链路保持一致
------------------------------------
`services/db_executor.MongoDBExecutor` 用的是 `mongodb://user:pass@host:port`
（不带 path、不带 authSource，驱动默认对 `admin` 认证）。这里**照抄同一套拼法** ——
如果监控用另一套连接参数，就会出现「查询页能连、监控一直是 0」这种最难查的状态。
"""
import logging
import time
from typing import Any, Dict, Optional, Tuple

from services.metrics.adapters.base import BaseAdapter, SeriesKey

logger = logging.getLogger(__name__)

#: dbStats / listDatabases 缓存 {instance_id: (ts, data_bytes, index_bytes)}
_capacity_cache: Dict[int, Tuple[float, float, float]] = {}

#: 认为「不是业务库」的系统库
_SYSTEM_DBS = ("admin", "local", "config")

#: opcounters 的六项。questions_total 取全和，读写两个标准指标分别取子集
_OP_ALL = ("insert", "query", "update", "delete", "getmore", "command")


def _build_uri(instance: Any, password: str) -> str:
    host = getattr(instance, "host", None) or "127.0.0.1"
    port = int(getattr(instance, "port", None) or 27017)
    user = getattr(instance, "username", None)
    if user and password:
        # 密码里可能有 @ / : / % ，不转义会把 URI 解析坏（表现为「认证失败」而非拼装错误）
        from urllib.parse import quote_plus

        return f"mongodb://{quote_plus(str(user))}:{quote_plus(password)}@{host}:{port}"
    return f"mongodb://{host}:{port}"


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _dig(data: Any, *path: str) -> Optional[float]:
    """按路径取嵌套字段，任意一层缺失返回 None。

    MongoDB 的字段名带空格（`"bytes currently in the cache"`），所以不能用
    `getattr` 链；也不能用 `.get(k, {}).get(k2, 0)` —— 缺字段补 0 会让
    「缓存使用率 0%」这种结论进到告警里。
    """
    cur = data
    for key in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
        if cur is None:
            return None
    return _num(cur)


def _pct(numerator: Optional[float], denominator: Optional[float]) -> Optional[float]:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    value = numerator / denominator * 100.0
    return round(max(0.0, min(value, 100.0)), 2)


class MongoDBAdapter(BaseAdapter):
    db_type = "mongodb"

    EMITS: Tuple[str, ...] = (
        # 标准层
        "dbm_uptime_seconds",
        "dbm_connections_current",
        "dbm_connections_running",
        "dbm_questions_total",
        "dbm_queries_read_total",
        "dbm_queries_write_total",
        "dbm_cache_hit_ratio",
        "dbm_cache_used_bytes",
        "dbm_sort_disk_pct",
        "dbm_disk_used_bytes",
        "dbm_replication_delay_seconds",
        # 原生层
        "dbm_mongo_connections_available",
        "dbm_mongo_connections_used_pct",
        "dbm_mongo_queue_depth",
        "dbm_mongo_wt_cache_used_pct",
        "dbm_mongo_wt_cache_dirty_pct",
        "dbm_mongo_wt_cache_max_bytes",
        "dbm_mongo_cursors_open",
        "dbm_mongo_asserts_total",
        "dbm_mongo_page_faults_total",
        "dbm_mongo_net_in_bytes_total",
        "dbm_mongo_net_out_bytes_total",
        "dbm_mongo_oplog_window_seconds",
        "dbm_mongo_index_size_bytes",
    )

    @classmethod
    async def collect(
        cls,
        instance: Any,
        password: str,
        instance_id: int = 0,
        disk_ttl: int = 300,
    ) -> Dict[SeriesKey, float]:
        from motor.motor_asyncio import AsyncIOMotorClient

        client = AsyncIOMotorClient(
            _build_uri(instance, password),
            serverSelectionTimeoutMS=5000,
            connectTimeoutMS=5000,
            socketTimeoutMS=10000,
        )
        try:
            # 先 ping：连不上要立刻抛（这是唯一允许向上抛的情况），
            # 后面的命令失败只降级，不整轮失败
            await client.admin.command("ping")
            values: Dict[SeriesKey, float] = {}
            await _collect_server_status(values, client.admin)
            await _collect_replication(values, client, instance, instance_id)
            await _collect_capacity(values, client, instance, instance_id, disk_ttl)
            return values
        finally:
            client.close()


async def _collect_server_status(values: Dict[SeriesKey, float], admin: Any) -> None:
    try:
        status = await admin.command("serverStatus")
    except Exception as e:  # noqa: BLE001  只读账号常缺 clusterMonitor
        logger.debug("MongoDB serverStatus 失败（多为权限不足）: %s", e)
        return

    _put(values, "dbm_uptime_seconds", _dig(status, "uptime"))
    current = _dig(status, "connections", "current")
    available = _dig(status, "connections", "available")
    _put(values, "dbm_connections_current", current)
    _put(values, "dbm_connections_running", _dig(status, "connections", "active"))
    _put(values, "dbm_mongo_connections_available", available)
    _put(values, "dbm_mongo_connections_used_pct", _pct(current, (current or 0) + (available or 0)))

    _put(values, "dbm_mongo_queue_depth", _dig(status, "globalLock", "currentQueue", "total"))

    cache = status.get("wiredTiger", {}).get("cache") if isinstance(status, dict) else None
    if isinstance(cache, dict):
        used = _dig(cache, "bytes currently in the cache")
        limit = _dig(cache, "maximum bytes configured")
        dirty = _dig(cache, "tracked dirty bytes in the cache")
        _put(values, "dbm_cache_used_bytes", used)
        _put(values, "dbm_mongo_wt_cache_max_bytes", limit)
        _put(values, "dbm_mongo_wt_cache_used_pct", _pct(used, limit))
        _put(values, "dbm_mongo_wt_cache_dirty_pct", _pct(dirty, limit))
        requested = _dig(cache, "pages requested from the cache")
        read_in = _dig(cache, "pages read into cache")
        if requested is not None and requested > 0 and read_in is not None:
            hit = 1.0 - read_in / requested
            values["dbm_cache_hit_ratio"] = round(max(0.0, min(hit, 1.0)), 4)

    _put(values, "dbm_mongo_cursors_open", _dig(status, "metrics", "cursor", "open", "total"))
    asserts = status.get("asserts") if isinstance(status, dict) else None
    if isinstance(asserts, dict):
        total = 0.0
        found = False
        for key, raw in asserts.items():
            if key == "rollovers":  # 不是错误计数
                continue
            num = _num(raw)
            if num is not None:
                total += num
                found = True
        if found:
            values["dbm_mongo_asserts_total"] = total
    _put(values, "dbm_mongo_page_faults_total", _dig(status, "extra_info", "page_faults"))
    _put(values, "dbm_mongo_net_in_bytes_total", _dig(status, "network", "bytesIn"))
    _put(values, "dbm_mongo_net_out_bytes_total", _dig(status, "network", "bytesOut"))

    op = status.get("opcounters") if isinstance(status, dict) else None
    if isinstance(op, dict):
        parts = {k: _num(op.get(k)) for k in _OP_ALL}
        if any(v is not None for v in parts.values()):
            values["dbm_questions_total"] = float(sum(v or 0.0 for v in parts.values()))
        read = (parts.get("query") or 0.0) + (parts.get("getmore") or 0.0)
        if parts.get("query") is not None:
            values["dbm_queries_read_total"] = read
        writes = sum(parts.get(k) or 0.0 for k in ("insert", "update", "delete"))
        if any(parts.get(k) is not None for k in ("insert", "update", "delete")):
            values["dbm_queries_write_total"] = writes

        # scanAndOrder = 排序超出内存上限（要么报错、要么走 allowDiskUse）
        scan_order = _dig(status, "metrics", "operation", "scanAndOrder")
        queries = parts.get("query")
        if scan_order is not None and queries:
            values["dbm_sort_disk_pct"] = _pct(scan_order, queries) or 0.0


async def _collect_replication(
    values: Dict[SeriesKey, float], client: Any, instance: Any, instance_id: int
) -> None:
    try:
        rs = await client.admin.command("replSetGetStatus")
    except Exception as e:  # noqa: BLE001  单机部署返回 76/94，不是错误
        logger.debug("MongoDB 非副本集（跳过复制指标）: %s", e)
        return

    members = rs.get("members") if isinstance(rs, dict) else None
    if not isinstance(members, list):
        return

    primary_optime = None
    for m in members:
        if not isinstance(m, dict):
            continue
        if str(m.get("stateStr", "")).upper() == "PRIMARY":
            primary_optime = m.get("optimeDate")
            break

    if primary_optime is not None:
        worst = None
        for m in members:
            if not isinstance(m, dict):
                continue
            if str(m.get("stateStr", "")).upper() in ("PRIMARY", "ARBITER"):
                continue
            optime = m.get("optimeDate")
            if optime is None:
                continue
            try:
                lag = (primary_optime - optime).total_seconds()
            except TypeError:  # 类型不是 datetime（JSON 化的 str）
                continue
            # 负延迟来自时钟漂移，夹到 0：输出负数会让「延迟 > 30s」的告警逻辑失效
            lag = max(0.0, float(lag))
            worst = lag if worst is None else max(worst, lag)
        if worst is not None:
            values["dbm_replication_delay_seconds"] = round(worst, 3)

    # oplog 窗口：capped collection 的第一条与最后一条时间差
    try:
        oplog = client["local"]["oplog.rs"]
        first = await oplog.find({}, {"ts": 1}).sort("$natural", 1).limit(1).to_list(1)
        last = await oplog.find({}, {"ts": 1}).sort("$natural", -1).limit(1).to_list(1)
        if first and last:
            t0 = getattr(first[0].get("ts"), "time", None)
            t1 = getattr(last[0].get("ts"), "time", None)
            if t0 and t1 and t1 > t0:
                values["dbm_mongo_oplog_window_seconds"] = float(t1 - t0)
    except Exception as e:  # noqa: BLE001  读 local 库需要 clusterMonitor
        logger.debug("MongoDB oplog 窗口不可读: %s", e)


async def _collect_capacity(
    values: Dict[SeriesKey, float], client: Any, instance: Any, instance_id: int, disk_ttl: int
) -> None:
    """数据量 + 索引量（缓存）。

    `listDatabases` 一次拿到所有库的 sizeOnDisk；索引大小只能逐库 `dbStats`，
    所以只查一个库：实例配置了 `database` 就用它，否则用最大的业务库。
    这样每轮最多两次命令，且结果稳定可解释（不是「随机挑一个库」）。
    """
    cached = _capacity_cache.get(instance_id)
    if cached and time.time() - cached[0] < disk_ttl:
        if cached[1] > 0:
            values["dbm_disk_used_bytes"] = cached[1]
        if cached[2] >= 0:
            values["dbm_mongo_index_size_bytes"] = cached[2]
        return

    data_bytes = 0.0
    biggest: Optional[str] = None
    biggest_size = -1.0
    try:
        listing = await client.admin.command("listDatabases")
        for db in listing.get("databases", []) if isinstance(listing, dict) else []:
            name = str(db.get("name") or "")
            size = _num(db.get("sizeOnDisk")) or 0.0
            if name in _SYSTEM_DBS:
                continue
            data_bytes += size
            if size > biggest_size:
                biggest_size, biggest = size, name
    except Exception as e:  # noqa: BLE001
        logger.debug("MongoDB listDatabases 失败: %s", e)
        return

    index_bytes = -1.0
    target = getattr(instance, "database", None) or biggest
    if target:
        try:
            stats = await client[str(target)].command("dbStats")
            index_bytes = _num(stats.get("indexSize")) or 0.0
            if data_bytes <= 0:
                data_bytes = (_num(stats.get("dataSize")) or 0.0)
        except Exception as e:  # noqa: BLE001
            logger.debug("MongoDB dbStats(%s) 失败: %s", target, e)

    if data_bytes > 0:
        values["dbm_disk_used_bytes"] = data_bytes
    if index_bytes >= 0:
        values["dbm_mongo_index_size_bytes"] = index_bytes
    _capacity_cache[instance_id] = (time.time(), data_bytes, index_bytes)


def _put(values: Dict[SeriesKey, float], name: str, value: Optional[float]) -> None:
    """取到才写。None 表示「没测到」，输出 0 会被下游当成真实值。"""
    if value is not None:
        values[name] = float(value)
