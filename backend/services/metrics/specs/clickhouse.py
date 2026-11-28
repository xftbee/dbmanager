"""ClickHouse 原生层指标（M6）

ClickHouse 的三类指标源完全分开，混用会读到错的数
-------------------------------------------------
| 源 | 语义 | 举例 |
|---|---|---|
| `system.metrics` | **瞬时值**（gauge） | Query 正在执行的查询数、TCPConnection |
| `system.events` | **累计值**（counter） | Query / SelectQuery / FailedQuery |
| `system.asynchronous_metrics` | 后台定期算出来的值（gauge） | Uptime、MemoryTracking |

把 `system.metrics` 里的 `Query` 当吞吐（counter）算 `rate()` 会得到负值 —— 它
是「此刻正在跑的查询数」。反过来把 `system.events.Query` 当瞬时值画图，看到的是
一条永远在涨的斜线。这一层的价值有一半在于把这两类分清楚。

ClickHouse 最典型的两个故障形态
-------------------------------
1. **Merge 跟不上写入**（太多 too many parts）。每次 INSERT 生成一个 part，
   后台 Merge 线程合并。写入批次太小（每秒几十次 INSERT）时 part 数暴涨，
   触发 `Too many parts` 直接拒绝写入，而 CPU/内存/磁盘都正常。
   → `dbm_ck_parts_count` + `dbm_ck_merges_running` + `dbm_ck_delayed_inserts`。
2. **副本只读**（`is_readonly=1`）。ZooKeeper/Keeper 会话丢失后副本进入只读，
   查询照常返回旧数据，看起来完全健康。
   → `dbm_ck_replicas_readonly`。

关于 `system.query_log`
-----------------------
慢查询与错误率只能从 `system.query_log` 的**时间窗口**里数，而 query_log 是
可配置关闭的（`query_log.database` 为空即关闭），且默认只保留最近若干天。
所以：
- 关闭时**整组不输出**（不是输出 0，那会被读成「一切正常」）；
- 指标名不带 `_total`，因为窗口内的条数是会下降的。

命名约定：`dbm_ck_<语义>`，`native=True`，只支持 clickhouse。
"""
from services.metrics.spec import MetricSpec

#: parts 数量告警参考：单分区超过 300 个 active part 即接近 too many parts
PARTS_WARN = 300
#: 慢查询窗口（秒）与阈值（毫秒）
QUERY_LOG_WINDOW_SECONDS = 300
SLOW_QUERY_MS = 1000

CLICKHOUSE_METRICS = (
    MetricSpec(
        name="dbm_ck_memory_used_bytes",
        category="resource",
        layer="L2",
        unit="bytes",
        kind="gauge",
        help="ClickHouse 服务进程跟踪的内存占用（asynchronous_metrics.MemoryTracking）",
        db_types=("clickhouse",),
        native=True,
        note="这是 ClickHouse 自己统计的分配量，不含 jemalloc 碎片。"
             "与容器的 RSS 差异大时说明碎片或 page cache 占得多",
    ),
    MetricSpec(
        name="dbm_ck_data_size_bytes",
        category="capacity",
        layer="L3",
        unit="bytes",
        kind="gauge",
        help="所有表 active part 的磁盘占用合计（system.parts.bytes_on_disk）",
        db_types=("clickhouse",),
        native=True,
        note="只算 active part，不含正在合并的临时 part（那部分会双份占盘）。"
             "该查询要扫 system.parts，按 disk_ttl 缓存",
    ),
    MetricSpec(
        name="dbm_ck_rows",
        category="capacity",
        layer="L3",
        unit="count",
        kind="gauge",
        help="所有表的行数合计（active part 的 rows 之和）",
        db_types=("clickhouse",),
        native=True,
        note="与 dbm_ck_data_size_bytes 一起算「平均行宽」，行宽突然变大通常是"
             "加了 String 大字段或 JSON 列",
    ),
    MetricSpec(
        name="dbm_ck_parts_count",
        category="capacity",
        layer="L3",
        unit="count",
        kind="gauge",
        help="active part 总数（system.parts where active）",
        db_types=("clickhouse",),
        native=True,
        note=f"单表/单分区超过 {PARTS_WARN} 个 part 就接近「Too many parts」拒绝写入。"
             "增长快说明写入批次太小（每次 INSERT 只有几十行），"
             "应改为批量写或开 async_insert",
    ),
    MetricSpec(
        name="dbm_ck_merges_running",
        category="resource",
        layer="L3",
        unit="count",
        kind="gauge",
        help="正在执行的 merge 数（system.metrics.Merge）",
        db_types=("clickhouse",),
        native=True,
        note="长期打满 background_pool_size 说明合并能力不足；"
             "同时 parts 还在涨就是要扩后台线程或降低写入频率",
    ),
    MetricSpec(
        name="dbm_ck_mutations_running",
        category="resource",
        layer="L3",
        unit="count",
        kind="gauge",
        help="正在执行的 ALTER UPDATE/DELETE（mutation）数",
        db_types=("clickhouse",),
        native=True,
        note="mutation 是重写 part，非常重。持续有 mutation 说明有人在用 "
             "ALTER DELETE 做数据清理 —— 应该改用分区 DROP PARTITION",
    ),
    MetricSpec(
        name="dbm_ck_replicas_readonly",
        category="replication",
        layer="L2",
        unit="count",
        kind="gauge",
        help="处于只读状态的副本数（system.replicas.is_readonly=1）",
        db_types=("clickhouse",),
        native=True,
        note="大于 0 时该副本**仍能查询但无法写入**，且不会报错给读请求 —— "
             "最容易漏掉的一类故障。原因多为 Keeper 会话丢失",
    ),
    MetricSpec(
        name="dbm_ck_replicas_queue",
        category="replication",
        layer="L2",
        unit="count",
        kind="gauge",
        help="副本复制队列积压条目数（所有副本取最大值）",
        db_types=("clickhouse",),
        native=True,
        note="取 max 而非 sum：一台副本积压不会因为另一台健康而被稀释。"
             "持续增长说明副本拉取跟不上写入",
    ),
    MetricSpec(
        name="dbm_ck_mark_cache_hit_ratio",
        category="cache",
        layer="L3",
        unit="ratio",
        kind="gauge",
        help="索引标记缓存命中率（MarkCacheHits / (Hits+Misses)）",
        db_types=("clickhouse",),
        native=True,
        derived=True,
        note="mark cache 缓存的是 .mrk 索引标记，命中率低意味着每次都要读盘找"
             "数据块偏移。它**不是**数据缓存，不要与标准层 cache_hit_ratio 混谈",
    ),
    MetricSpec(
        name="dbm_ck_uncompressed_cache_hit_ratio",
        category="cache",
        layer="L3",
        unit="ratio",
        kind="gauge",
        help="未压缩数据缓存命中率（仅当 use_uncompressed_cache=1 时有意义）",
        db_types=("clickhouse",),
        native=True,
        derived=True,
        note="**已不可采集**：CH 25 起未压缩缓存被废弃，system.events 里的 "
             "UncompressedCacheHits/Misses 一并移除，26.11 只剩设置项没有计数器。"
             "保留定义是为了让「这一版没有」与「采漏了」区分开（adapter 的 KNOWN_GAPS）",
    ),
    MetricSpec(
        name="dbm_ck_failed_queries_total",
        category="error",
        layer="L2",
        unit="count",
        kind="counter",
        help="失败累计数（system.events.FailedQuery；CH 26 起改读 system.errors）",
        db_types=("clickhouse",),
        native=True,
        note="含语法错、权限错、超时、内存超限。CH 26 移除了 FailedQuery 事件，"
             "改用 system.errors 各错误码 value 之和 —— 口径略宽（也含后台合并/复制异常），"
             "所以只在 FailedQuery 不存在时才用。rate>0 时用 system.query_log 的 "
             "exception_code 定位具体原因",
    ),
    MetricSpec(
        name="dbm_ck_slow_queries_recent",
        category="latency",
        layer="L2",
        unit="count",
        kind="gauge",
        help=f"最近 {QUERY_LOG_WINDOW_SECONDS // 60} 分钟内执行超过 "
             f"{SLOW_QUERY_MS}ms 的查询数",
        db_types=("clickhouse",),
        native=True,
        note="来自 system.query_log 的时间窗口，条数会随时间滑出而下降，"
             "所以是 gauge。query_log 被关闭时整组不输出",
    ),
    MetricSpec(
        name="dbm_ck_query_error_ratio",
        category="error",
        layer="L2",
        unit="ratio",
        kind="gauge",
        help="窗口内查询失败占比（exception_code != 0 / 全部完成查询）",
        db_types=("clickhouse",),
        native=True,
        derived=True,
        note="窗口内没有完成查询时不输出：0% 会被读成「一切正常」，"
             "而真相是「没有数据」",
    ),
    MetricSpec(
        name="dbm_ck_longest_query_seconds",
        category="latency",
        layer="L2",
        unit="s",
        kind="gauge",
        help="当前运行最久的查询已执行秒数（system.processes.elapsed 最大值）",
        db_types=("clickhouse",),
        native=True,
        note="ClickHouse 默认不限制单查询时长。持续很大说明有失控的大查询在扫全表，"
             "会吃掉全部 IO",
    ),
    MetricSpec(
        name="dbm_ck_delayed_inserts",
        category="throughput",
        layer="L3",
        unit="count",
        kind="gauge",
        help="因 parts 过多被延迟的 INSERT 数（system.metrics.DelayedInserts）",
        db_types=("clickhouse",),
        native=True,
        note="大于 0 说明已经进入「限流写入」阶段，是 too many parts 的前兆。"
             "此值是瞬时值，会来回跳，看持续 1 分钟以上",
    ),
)

__all__ = ["CLICKHOUSE_METRICS", "PARTS_WARN", "QUERY_LOG_WINDOW_SECONDS", "SLOW_QUERY_MS"]
