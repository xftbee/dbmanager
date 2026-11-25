"""MongoDB 原生层指标（M6）

为什么不能靠「有没有连接数」这几个通用指标
------------------------------------------
M6 之前 MongoDB 在指标目录里只有 1 项语义适用（连接数），页面上等于空白。MongoDB 的
失效模式和关系库完全不同，几个最关键的信号在标准层里根本没有对应物：

1. **WiredTiger 缓存打满**。MongoDB 把热数据放在 WiredTiger cache（默认
   `(RAM-1GB)/2` 或 256MB 起）。cache 满了之后不是「变慢」，是**写入进入
   eviction 抖动**：dirty bytes 反复刷盘，QPS 断崖式下跌，而 CPU 和连接数都正常。
   所以 `dbm_cache_used_bytes` + `dbm_mongo_wt_cache_used_pct` +
   `dbm_mongo_wt_cache_dirty_pct` 是本层核心。
2. **连接上限是「当前可用数」而不是固定 max**。MongoDB 没有
   `max_connections` 这类静态上限（`maxIncomingConnections` 默认无限），
   `serverStatus().connections.available` 是实时余量。硬套
   `dbm_connections_limit`=某个常量会让「连接使用率」永远算不对，
   因此这里只给 `available` 与自算的使用率，不声明 `dbm_connections_limit`。
3. **oplog 窗口**。副本集的 oplog 是固定大小的 capped collection，
   窗口（最早一条与最新一条的时间差）一旦小于「一次全量备份 + 恢复」的耗时，
   新加节点/灾备恢复就必然失败。这是 MongoDB 运维的第一巡检项，关系库没有对应概念。
4. **`scanAndOrder` 就是「内存装不下排序」**。MongoDB 排序超过 100MB 会报错
   （或 `allowDiskUse` 落盘），`metrics.operation.scanAndOrder` 统计的正是
   「排序没走索引」的次数 —— 它对应标准层的 `dbm_sort_disk_pct`。

关于 `replSetGetStatus`
-----------------------
单机部署上该命令返回 `NoReplicationEnabled(76)` / `NotYetInitialized(94)`，
不是错误。所以复制相关指标在单机上**不输出**，由 adapter 识别并跳过，
不能补 0 —— 补 0 会让「复制延迟 0 秒」这种结论进到告警里。

命名约定：`dbm_mongo_<语义>`，`native=True`，只支持 mongodb。
"""
from services.metrics.spec import MetricSpec

#: WiredTiger 缓存使用率告警参考（与告警模板阈值对齐）
WT_CACHE_WARN = 85.0
#: oplog 窗口低于该值（小时）即视为风险：小于一次全量备份耗时就无法恢复
OPLOG_WINDOW_MIN_HOURS = 24.0

MONGODB_METRICS = (
    MetricSpec(
        name="dbm_mongo_connections_available",
        category="connection",
        layer="L2",
        unit="count",
        kind="gauge",
        help="MongoDB 当前还能接受的连接数（serverStatus.connections.available）",
        db_types=("mongodb",),
        native=True,
        note="MongoDB 没有静态 max_connections，available 是实时余量。"
             "它与 dbm_connections_current 相加才是「此刻的连接容量上限」，"
             "所以不要用某个常量去当 dbm_connections_limit",
    ),
    MetricSpec(
        name="dbm_mongo_connections_used_pct",
        category="connection",
        layer="L2",
        unit="%",
        kind="gauge",
        help="连接使用率（current / (current + available)）",
        db_types=("mongodb",),
        native=True,
        derived=True,
        note="分母是 current+available 而不是配置上限：MongoDB 的 available 由"
             "ulimit/maxIncomingConnections 动态决定。分母为 0 时不输出",
    ),
    MetricSpec(
        name="dbm_mongo_queue_depth",
        category="connection",
        layer="L2",
        unit="count",
        kind="gauge",
        help="全局锁等待队列深度（globalLock.currentQueue.total）",
        db_types=("mongodb",),
        native=True,
        note="一直大于 0 说明有长事务/长查询压着全局锁；该值瞬时抖动大，"
             "告警要看持续 1 分钟以上",
    ),
    MetricSpec(
        name="dbm_mongo_wt_cache_used_pct",
        category="cache",
        layer="L3",
        unit="%",
        kind="gauge",
        help="WiredTiger 缓存使用率（当前占用 / 配置上限）",
        db_types=("mongodb",),
        native=True,
        derived=True,
        note=f"超过 {WT_CACHE_WARN}% 后进入 eviction 抖动：写入变慢但 CPU 不高。"
             "上限取 cache['maximum bytes configured']，为 0 时不输出",
    ),
    MetricSpec(
        name="dbm_mongo_wt_cache_dirty_pct",
        category="cache",
        layer="L3",
        unit="%",
        kind="gauge",
        help="WiredTiger 脏页占比（dirty bytes / 缓存上限）",
        db_types=("mongodb",),
        native=True,
        derived=True,
        note="MongoDB 默认 eviction_dirty_target=5%、trigger=20%。"
             "长期高于 20% 说明刷盘跟不上写入，是「写延迟突然变高」的直接原因",
    ),
    MetricSpec(
        name="dbm_mongo_wt_cache_max_bytes",
        category="cache",
        layer="L3",
        unit="bytes",
        kind="gauge",
        help="WiredTiger 缓存配置上限（字节）",
        db_types=("mongodb",),
        native=True,
        note="默认 min(可用内存-1GB, 256MB) 的一半；容器里常因 cgroup 限制被压低，"
             "「为什么内存没用满却频繁刷盘」多半是这里",
    ),
    MetricSpec(
        name="dbm_mongo_cursors_open",
        category="resource",
        layer="L2",
        unit="count",
        kind="gauge",
        help="当前打开的游标数（metrics.cursor.open.total）",
        db_types=("mongodb",),
        native=True,
        note="持续上涨通常意味着应用没关闭游标（或用了 noTimeout）；"
             "超过 1 万会触发 cursorNotFound 与内存上涨",
    ),
    MetricSpec(
        name="dbm_mongo_asserts_total",
        category="error",
        layer="L2",
        unit="count",
        kind="counter",
        help="断言/告警类错误累计数（asserts 各档之和）",
        db_types=("mongodb",),
        native=True,
        note="包含 regular / warning / msg / user 四档。"
             "rate>0 就该看日志：user 档一般是应用写入非法数据导致",
    ),
    MetricSpec(
        name="dbm_mongo_page_faults_total",
        category="resource",
        layer="L1",
        unit="count",
        kind="counter",
        help="缺页中断累计次数（extra_info.page_faults）",
        db_types=("mongodb",),
        native=True,
        note="突然飙升说明工作集超出物理内存，缓存已被操作系统换出 —— "
             "此时 WiredTiger 缓存使用率可能仍很低，只看缓存会误判为健康",
    ),
    MetricSpec(
        name="dbm_mongo_net_in_bytes_total",
        category="resource",
        layer="L2",
        unit="bytes",
        kind="counter",
        help="网络入流量累计字节（network.bytesIn）",
        db_types=("mongodb",),
        native=True,
        note="用 rate() 看带宽。与 dbm_host_net_* 对照可判断流量是否被其他进程占用",
    ),
    MetricSpec(
        name="dbm_mongo_net_out_bytes_total",
        category="resource",
        layer="L2",
        unit="bytes",
        kind="counter",
        help="网络出流量累计字节（network.bytesOut）",
        db_types=("mongodb",),
        native=True,
        note="出流量远大于入流量通常是一次全集合扫描（没走索引）带出来的结果集",
    ),
    MetricSpec(
        name="dbm_mongo_oplog_window_seconds",
        category="replication",
        layer="L2",
        unit="s",
        kind="gauge",
        help="oplog 可回溯时间窗口（最早与最新一条的时间差）",
        db_types=("mongodb",),
        native=True,
        note=f"低于 {OPLOG_WINDOW_MIN_HOURS:.0f} 小时即高危：窗口小于「一次全量备份 + "
             "恢复」耗时时，新节点加入或灾备恢复必然失败（需要重新全量同步）。"
             "单机/未启用 oplog 时不输出",
    ),
    MetricSpec(
        name="dbm_mongo_index_size_bytes",
        category="capacity",
        layer="L3",
        unit="bytes",
        kind="gauge",
        help="所有库索引占用空间合计（dbStats.indexSize）",
        db_types=("mongodb",),
        native=True,
        note="索引大于数据本身通常意味着有冗余索引；该查询要遍历全部库，"
             "按 disk_ttl 缓存（默认 300s），不要每 15s 采一次",
    ),
)

__all__ = ["MONGODB_METRICS", "WT_CACHE_WARN", "OPLOG_WINDOW_MIN_HOURS"]
