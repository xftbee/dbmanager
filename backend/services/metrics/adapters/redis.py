"""Redis 采集适配器（M6）。

只读 `INFO`（默认段），不读 `INFO all`
--------------------------------------
`INFO all` 会额外算 commandstats / latencystats / errorstats，在千万级 key 的实例上
能占住主线程几十毫秒 —— 而 Redis 是单线程的，采集本身会变成业务抖动源。
默认段已经包含 clients / memory / stats / replication / keyspace / persistence，
够用。

把「解析」与「取数」拆开
------------------------
`_collect_from_info()` 只吃一个 dict，不碰连接。这样离线测试可以直接喂一段
真实的 INFO 字典（包括缺字段、maxmemory=0、从节点、集群开/关等形态），
不需要起 Redis。

三个「不能补 0」的地方
----------------------
- `maxmemory=0`（默认不限）时内存使用率**没有分母** → 不输出；
- 主节点的 `master_link_status` 不存在 → 不输出复制线程状态；
- 非集群实例的 `cluster_state` 不存在 → 不输出集群状态（不是「不可用」）。
"""
import logging
from typing import Any, Dict, Optional, Tuple

from services.metrics.adapters.base import BaseAdapter, SeriesKey, labeled

logger = logging.getLogger(__name__)


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _pct(numerator: Optional[float], denominator: Optional[float]) -> Optional[float]:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return round(max(0.0, min(numerator / denominator * 100.0, 100.0)), 2)


def _ratio(numerator: Optional[float], denominator: Optional[float]) -> Optional[float]:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return round(numerator / denominator, 4)


def parse_cluster_state(text: Any) -> Optional[float]:
    """把 `CLUSTER INFO` 的文本解析成 1/0。

    `cluster_state:ok` → 1；其他（fail / 未知）→ 0。文本里没有这一行时返回 None ——
    命令被 rename 或权限不足时不能报「集群不可用」。
    """
    if not isinstance(text, str):
        return None
    for line in text.splitlines():
        if line.startswith("cluster_state:"):
            return 1.0 if line.split(":", 1)[1].strip() == "ok" else 0.0
    return None


class RedisAdapter(BaseAdapter):
    db_type = "redis"

    EMITS: Tuple[str, ...] = (
        # 标准层
        "dbm_uptime_seconds",
        "dbm_connections_current",
        "dbm_connections_limit",
        "dbm_questions_total",
        "dbm_cache_hit_ratio",
        "dbm_replication_delay_seconds",
        "dbm_repl_thread_up",
        # 原生层
        "dbm_redis_used_memory_bytes",
        "dbm_redis_used_memory_rss_bytes",
        "dbm_redis_memory_used_pct",
        "dbm_redis_mem_fragmentation_ratio",
        "dbm_redis_blocked_clients",
        "dbm_redis_evicted_keys_total",
        "dbm_redis_expired_keys_total",
        "dbm_redis_rejected_connections_total",
        "dbm_redis_ops_per_sec",
        "dbm_redis_keys",
        "dbm_redis_connected_slaves",
        "dbm_redis_slowlog_len",
        "dbm_redis_rdb_last_bgsave_ok",
        "dbm_redis_aof_enabled",
        "dbm_redis_latest_fork_seconds",
        "dbm_redis_cluster_state_ok",
    )

    @classmethod
    async def collect(
        cls,
        instance: Any,
        password: str,
        instance_id: int = 0,
        disk_ttl: int = 300,
    ) -> Dict[SeriesKey, float]:
        import redis.asyncio as aioredis

        client = aioredis.Redis(
            host=getattr(instance, "host", None) or "127.0.0.1",
            port=int(getattr(instance, "port", None) or 6379),
            password=password or None,
            username=getattr(instance, "username", None) or None,
            socket_connect_timeout=5,
            socket_timeout=5,
            decode_responses=True,
        )
        try:
            info = await client.info()
            values = _collect_from_info(info)

            # SLOWLOG LEN：慢日志是定长环形缓冲，只能问长度，不能当累计计数器
            try:
                slowlog_len = await client.execute_command("SLOWLOG", "LEN")
                num = _num(slowlog_len)
                if num is not None:
                    values["dbm_redis_slowlog_len"] = num
            except Exception as e:  # noqa: BLE001  命令可能被 rename 或无权限
                logger.debug("Redis SLOWLOG LEN 失败: %s", e)

            # 集群状态下发：只有 cluster_enabled=1 才问，避免每次多一次往返
            if str(info.get("cluster_enabled", "0")) == "1":
                try:
                    text = await client.execute_command("CLUSTER", "INFO")
                    state = parse_cluster_state(text)
                    if state is not None:
                        values["dbm_redis_cluster_state_ok"] = state
                except Exception as e:  # noqa: BLE001
                    logger.debug("Redis CLUSTER INFO 失败: %s", e)
            return values
        finally:
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001
                pass


def _collect_from_info(info: Dict[str, Any]) -> Dict[SeriesKey, float]:
    """把 INFO 字典折算成指标。纯函数，便于离线构造各种实例形态。"""
    values: Dict[SeriesKey, float] = {}
    if not isinstance(info, dict):
        return values

    def put(name: str, value: Optional[float]) -> None:
        if value is not None:
            values[name] = float(value)

    put("dbm_uptime_seconds", _num(info.get("uptime_in_seconds")))
    put("dbm_connections_current", _num(info.get("connected_clients")))
    put("dbm_connections_limit", _num(info.get("maxclients")))
    put("dbm_questions_total", _num(info.get("total_commands_processed")))

    hits = _num(info.get("keyspace_hits"))
    misses = _num(info.get("keyspace_misses"))
    if hits is not None and misses is not None and hits + misses > 0:
        values["dbm_cache_hit_ratio"] = _ratio(hits, hits + misses)

    used = _num(info.get("used_memory"))
    put("dbm_redis_used_memory_bytes", used)
    put("dbm_redis_used_memory_rss_bytes", _num(info.get("used_memory_rss")))
    # maxmemory=0 表示不限制：没有分母，不能给百分比
    put("dbm_redis_memory_used_pct", _pct(used, _num(info.get("maxmemory"))))
    put("dbm_redis_mem_fragmentation_ratio", _num(info.get("mem_fragmentation_ratio")))
    put("dbm_redis_blocked_clients", _num(info.get("blocked_clients")))
    put("dbm_redis_evicted_keys_total", _num(info.get("evicted_keys")))
    put("dbm_redis_expired_keys_total", _num(info.get("expired_keys")))
    put("dbm_redis_rejected_connections_total", _num(info.get("rejected_connections")))
    put("dbm_redis_ops_per_sec", _num(info.get("instantaneous_ops_per_sec")))
    put("dbm_redis_connected_slaves", _num(info.get("connected_slaves")))

    # keyspace 段有两种形态，必须都认：
    #   原始协议：{'db0': 'keys=12,expires=3,avg_ttl=0'}
    #   redis-py 4+（decode_responses=True）：{'db0': {'keys': 12, 'expires': 3, ...}}
    # 只处理字符串形态时，`dbm_redis_keys` 在 redis-py 5.x 上**永远采不到** ——
    # 2026-11-28 在真机 Redis 7.4.1 上撞到：dbsize=102，指标却整条缺失。
    keys_total = 0.0
    found_keys = False
    for key, raw in info.items():
        name = key.decode("utf-8", "ignore") if isinstance(key, bytes) else str(key)
        if not name.startswith("db") or not name[2:].isdigit():
            continue
        if isinstance(raw, dict):
            num = _num(raw.get("keys"))
        elif isinstance(raw, str):
            num = None
            for part in raw.split(","):
                if part.startswith("keys="):
                    num = _num(part.split("=", 1)[1])
                    break
        elif isinstance(raw, bytes):
            num = None
            for part in raw.decode("utf-8", "ignore").split(","):
                if part.startswith("keys="):
                    num = _num(part.split("=", 1)[1])
                    break
        else:
            num = None
        if num is not None:
            keys_total += num
            found_keys = True
    if found_keys:
        values["dbm_redis_keys"] = keys_total

    status = info.get("rdb_last_bgsave_status")
    if isinstance(status, str):
        values["dbm_redis_rdb_last_bgsave_ok"] = 1.0 if status.lower() == "ok" else 0.0
    aof = _num(info.get("aof_enabled"))
    if aof is not None:
        values["dbm_redis_aof_enabled"] = 1.0 if aof > 0 else 0.0
    fork_us = _num(info.get("latest_fork_usec"))
    if fork_us is not None:
        values["dbm_redis_latest_fork_seconds"] = round(fork_us / 1e6, 4)

    # 复制：只有从节点才有 master_link_status
    link = info.get("master_link_status")
    if isinstance(link, str):
        values[labeled("dbm_repl_thread_up", thread="link")] = 1.0 if link.lower() == "up" else 0.0
        # 延迟只在链路 up 时才有意义：断了的时候「多久没收到数据」会一直涨，
        # 与「延迟 3600 秒」混在一起会掩盖真正的原因
        if link.lower() == "up":
            put("dbm_replication_delay_seconds", _num(info.get("master_last_io_seconds_ago")))
    return values
