"""Redis 原生层指标（M6）

Redis 只有 `INFO` 一个数据源，但「怎么读 INFO」本身就是一堆坑
-------------------------------------------------------------
1. **`INFO` 是单线程阻塞的**。Redis 命令串行执行，`INFO all` 在 key 多（千万级
   的 `dbN:keys=` 统计）时会占住主线程几十毫秒，采得越勤越明显。所以这里只取
   `INFO`（默认段）而不是 `INFO all`，并在 note 里标明。
2. **`maxmemory` 默认是 0（不限制）**。此时「内存使用率」没有分母，必须**不输出**
   而不是输出 0% —— 0% 会让「内存告急」类告警永远不会触发。
3. **`used_memory` 是逻辑内存，`used_memory_rss` 是操作系统看到的**。两者比值
   （`mem_fragmentation_ratio`）大于 1.5 说明碎片严重，小于 1 说明正在被 swap ——
   后者比内存打满更危险（延迟抖动数倍），但容器里 mem_allocator 为 jemalloc 时
   这个比值参考价值下降。
4. **`master_last_io_seconds_ago` 才是真正的复制延迟信号**。复制链路的 offset 差
   只能说明「差多少字节」，而 IO 线程多久没收到 master 的数据才反映链路是否还活着。
   用它做 `dbm_replication_delay_seconds`，在从节点上才输出。

为什么 `keyspace_hits` 要当缓存命中率
-------------------------------------
Redis 的「命中率」= keyspace_hits / (hits + misses)，是整个业务缓存有效性的唯一
度量（缓存穿透、key 设计问题的第一指标）。这不是「缓冲池」，但语义上就是
「缓存命中率」，所以映射到标准层 `dbm_cache_hit_ratio`，跨库可比。

命名约定：`dbm_redis_<语义>`，`native=True`，只支持 redis。
"""
from services.metrics.spec import MetricSpec

#: 内存使用率告警参考（与告警模板阈值对齐）。分母为 maxmemory，0 表示不限制
MEM_WARN = 80.0
#: 碎片率区间：>1.5 碎片严重，<1 已被 swap
FRAG_WARN = 1.5

REDIS_METRICS = (
    MetricSpec(
        name="dbm_redis_used_memory_bytes",
        category="resource",
        layer="L2",
        unit="bytes",
        kind="gauge",
        help="Redis 逻辑内存占用（used_memory）",
        db_types=("redis",),
        native=True,
        note="不含内存碎片与进程开销，判断容量要看 dbm_redis_memory_used_pct"
             "（有 maxmemory 时）或 dbm_redis_used_memory_rss_bytes",
    ),
    MetricSpec(
        name="dbm_redis_used_memory_rss_bytes",
        category="resource",
        layer="L1",
        unit="bytes",
        kind="gauge",
        help="操作系统视角的 Redis 物理内存占用（used_memory_rss）",
        db_types=("redis",),
        native=True,
        note="容器内存限额看这个而不是 used_memory：RSS 超限会被 OOM Killer 杀掉，"
             "而 used_memory 可能只到限额的 70%",
    ),
    MetricSpec(
        name="dbm_redis_memory_used_pct",
        category="resource",
        layer="L2",
        unit="%",
        kind="gauge",
        help="内存使用率（used_memory / maxmemory）",
        db_types=("redis",),
        native=True,
        derived=True,
        note=f"maxmemory=0（默认不限制）时**不输出**：没有分母就不该给百分比。"
             f"超过 {MEM_WARN}% 后写入开始触发淘汰，超过 100% 会直接 OOM 拒绝写入",
    ),
    MetricSpec(
        name="dbm_redis_mem_fragmentation_ratio",
        category="resource",
        layer="L1",
        unit="ratio",
        kind="gauge",
        help="内存碎片率（used_memory_rss / used_memory）",
        db_types=("redis",),
        native=True,
        derived=True,
        note=f"大于 {FRAG_WARN} 说明碎片多（可开 activedefrag）；小于 1 说明部分内存"
             "已被 swap，延迟会抖动数倍。jemalloc 下该值天生偏高，不要单独据此告警",
    ),
    MetricSpec(
        name="dbm_redis_blocked_clients",
        category="lock",
        layer="L2",
        unit="count",
        kind="gauge",
        help="被阻塞的客户端数（BLPOP/BRPOP/WAIT 等阻塞命令）",
        db_types=("redis",),
        native=True,
        note="这些客户端不是故障，但会占住连接；持续增长说明有业务在用阻塞式队列"
             "而连接池又不够",
    ),
    MetricSpec(
        name="dbm_redis_evicted_keys_total",
        category="cache",
        layer="L2",
        unit="count",
        kind="counter",
        help="因内存达到 maxmemory 被淘汰的 key 累计数",
        db_types=("redis",),
        native=True,
        note="rate>0 说明内存不够、正在丢数据。这是「业务偶发缓存未命中」最常见的原因，"
             "但很多团队只看内存百分比，看不到这个计数器",
    ),
    MetricSpec(
        name="dbm_redis_expired_keys_total",
        category="cache",
        layer="L2",
        unit="count",
        kind="counter",
        help="因过期被删除的 key 累计数",
        db_types=("redis",),
        native=True,
        note="正常业务也会有；突然飙升通常是某个 key 的 TTL 设错（如批量写入统一过期）",
    ),
    MetricSpec(
        name="dbm_redis_rejected_connections_total",
        category="error",
        layer="L2",
        unit="count",
        kind="counter",
        help="因超过 maxclients 被拒绝的连接累计数",
        db_types=("redis",),
        native=True,
        note="rate>0 就是连接打满：应用侧会看到 connection refused/timeout，"
             "而 Redis 自身毫无异常日志",
    ),
    MetricSpec(
        name="dbm_redis_ops_per_sec",
        category="throughput",
        layer="L2",
        unit="count",
        kind="gauge",
        help="瞬时每秒命令数（instantaneous_ops_per_sec）",
        db_types=("redis",),
        native=True,
        note="Redis 单线程，单实例 10 万 OPS 左右就到顶。它与 CPU 使用率一起看："
             "OPS 掉而 CPU 满通常是慢命令（KEYS/大 key HGETALL）",
    ),
    MetricSpec(
        name="dbm_redis_keys",
        category="capacity",
        layer="L2",
        unit="count",
        kind="gauge",
        help="所有 db 的 key 总数（INFO keyspace 各 db 的 keys 之和）",
        db_types=("redis",),
        native=True,
        note="只统计 keys，不含 expires（带 TTL 的 key 数）。"
             "keys 数暴涨通常意味着缓存没设 TTL 或按用户 ID 拼了无限增长的 key",
    ),
    MetricSpec(
        name="dbm_redis_connected_slaves",
        category="replication",
        layer="L2",
        unit="count",
        kind="gauge",
        help="已连接的从节点数（connected_slaves）",
        db_types=("redis",),
        native=True,
        note="主节点上才有意义。从预期数量掉下来说明复制链路断了，但主节点仍可写 —— "
             "最危险的一种「看起来正常」",
    ),
    MetricSpec(
        name="dbm_redis_slowlog_len",
        category="latency",
        layer="L2",
        unit="count",
        kind="gauge",
        help="慢查询日志条数（SLOWLOG LEN）",
        db_types=("redis",),
        native=True,
        note="慢日志是定长环形缓冲（默认 128 条），条数会下降，所以是 gauge 不是 "
             "counter。持续等于上限说明慢命令一直没停过",
    ),
    MetricSpec(
        name="dbm_redis_rdb_last_bgsave_ok",
        category="availability",
        layer="L2",
        unit="bool",
        kind="gauge",
        help="最近一次 RDB 后台保存是否成功（1=成功）",
        db_types=("redis",),
        native=True,
        note="为 0 时持久化已失效：此时重启会丢数据到上一次成功快照。"
             "常见原因是磁盘满或 fork 失败（内存不足）",
    ),
    MetricSpec(
        name="dbm_redis_aof_enabled",
        category="availability",
        layer="L2",
        unit="bool",
        kind="gauge",
        help="是否开启 AOF（1=开启）",
        db_types=("redis",),
        native=True,
        note="配置事实而非健康信号，放在这里是为了让「这个实例到底靠什么持久化」"
             "在监控里可见，巡检报告要用",
    ),
    MetricSpec(
        name="dbm_redis_latest_fork_seconds",
        category="latency",
        layer="L2",
        unit="s",
        kind="gauge",
        help="最近一次 fork 耗时（latest_fork_usec / 1e6）",
        db_types=("redis",),
        native=True,
        derived=True,
        note="fork 期间主线程被阻塞，超过 1 秒就是明显的周期性卡顿来源"
             "（对应「每小时准点超时」这类现象）",
    ),
    MetricSpec(
        name="dbm_redis_cluster_state_ok",
        category="availability",
        layer="L2",
        unit="bool",
        kind="gauge",
        help="集群状态是否可用（cluster_state:ok → 1）",
        db_types=("redis",),
        native=True,
        note="只在开启了 cluster 的实例上输出；非集群实例查询 INFO cluster "
             "会得到 cluster_enabled:0，此时不输出（不是「不可用」）",
    ),
)

__all__ = ["REDIS_METRICS", "MEM_WARN", "FRAG_WARN"]
