"""OceanBase 原生层指标（M4）

为什么 OB 必须独立 adapter
--------------------------
OB 虽然是 MySQL 协议，但它**不是 MySQL**：没有 InnoDB，没有 `SHOW SLAVE STATUS`，
没有 binlog。M0~M1 期间 OB 一直复用 MySQLAdapter，结果是在 OB 上
`SHOW GLOBAL STATUS` 能取到的那几个兼容变量之外，其他指标全部静默为空 ——
页面上看不出「没采到」和「值就是 0」的区别。

OB 真正的失效模式，MySQL 一条都没有：

1. **MemStore 写满冻结（memstore freeze）**。OB 写入先进内存 memstore，超过
   阈值后触发转储并**冻结写入**。表现为「SQL 突然全部超时」，但连接数、QPS、
   CPU 都正常。这是 OB 最典型的一次事故形态，云上叫「MemStore 使用率」。
2. **合并（major compaction）未完成**。合并是 OB 回收多版本数据的唯一途径，
   合并长期卡住 → 磁盘只增不减 → 最终写不进去。合并状态是 OB 的第一类巡检项。
3. **日志流（LS）无 LEADER**。OB 4.x 用日志流承载分区，某个 LS 没有 LEADER
   时对应分区**直接不可写**（不是变慢）。MySQL 的主从视角无法表达这件事。

所以 `dbm_ob_memstore_used_pct` / `dbm_ob_compaction_pending` /
`dbm_ob_ls_leader_missing` 是本层的核心，不是「锦上添花」。

命名约定：`dbm_ob_<语义>`，`native=True`，只支持 oceanbase。

关于「窗口型」指标（非 counter）
-------------------------------
`dbm_ob_slow_sql_recent` / `dbm_ob_sql_error_ratio` / `dbm_ob_queue_time_avg_seconds`
来自 `V$OB_SQL_AUDIT`，那是**环形缓冲**：老记录会被覆盖、可以手工清空，
条数会**下降**。所以它们必须是 gauge（近 N 分钟窗口），名字里不能带 `_total`
—— 否则下游 `rate()` 会在审计表被清理时算出负值。
"""
from services.metrics.spec import MetricSpec

#: MemStore 使用率告警参考（写进 note，与告警模板阈值对齐）
MEMSTORE_WARN = 70.0
MEMSTORE_CRIT = 85.0
#: SQL 审计窗口（秒）与慢 SQL 阈值（微秒）
SQL_AUDIT_WINDOW_SECONDS = 300
SLOW_SQL_THRESHOLD_US = 100_000

OCEANBASE_METRICS = (
    MetricSpec(
        name="dbm_ob_memstore_used_bytes",
        category="resource",
        layer="L3",
        unit="bytes",
        kind="gauge",
        help="租户 MemStore 已用内存（字节）",
        db_types=("oceanbase",),
        native=True,
        note="取 V$OB_MEMSTORE 全部 observer 的 memstore_used 之和。OB 的写入先进"
             "MemStore，超过 freeze_trigger 后触发转储；这里判「涨得多快」，"
             "要判「还剩多少」看 dbm_ob_memstore_used_pct",
    ),
    MetricSpec(
        name="dbm_ob_memstore_used_pct",
        category="resource",
        layer="L3",
        unit="%",
        kind="gauge",
        help="租户 MemStore 使用率（已用 / 上限）",
        db_types=("oceanbase",),
        native=True,
        derived=True,
        cloud_name="MemStore使用率",
        note=f"sum(memstore_used)/sum(memstore_limit)。超过 {MEMSTORE_WARN}% 开始频繁转储，"
             f"接近 {MEMSTORE_CRIT}% 会冻结写入 —— 此时 SQL 全超时但 CPU/连接数正常，"
             "是 OB 最容易误判为「网络问题」的故障。上限为 0 时不输出（不补 0%）",
    ),
    MetricSpec(
        name="dbm_ob_freeze_total",
        category="resource",
        layer="L3",
        unit="count",
        kind="counter",
        help="累计 MemStore 冻结（转储）次数",
        db_types=("oceanbase",),
        native=True,
        note="sum(freeze_cnt)。速率突然升高说明写入突增或 MemStore 配额偏小；"
             "长期为 0 反而要确认写入是否真的落到了这个租户",
    ),
    MetricSpec(
        name="dbm_ob_tenant_mem_used_pct",
        category="resource",
        layer="L2",
        unit="%",
        kind="gauge",
        help="租户内存水位（已用 / 持有量）",
        db_types=("oceanbase",),
        native=True,
        derived=True,
        cloud_name="内存使用率",
        note="V$OB_TENANT_MEMORY 的 (HOLD - FREE) / HOLD —— 4.x 该视图只有 HOLD / FREE "
             "两列，没有 used，4.4.2.1 实测按 used 取永远取不到（指标静默消失）。"
             "与 MemStore 使用率是两个口径：这个含 SQL 执行、计划缓存等全部内存上下文，"
             "用于判断 unit 规格是否偏小。sys 租户下 FREE 是「上限」语义（接近 INT64_MAX），"
             "相减无意义，此时不输出",
    ),
    MetricSpec(
        name="dbm_ob_unit_cpu_cores",
        category="resource",
        layer="L2",
        unit="count",
        kind="gauge",
        help="租户 UNIT 的 CPU 核数配额（max_cpu）",
        db_types=("oceanbase",),
        native=True,
        note="V$OB_UNITS 的 max_cpu 之和。OB 的 CPU 是「租户配额」而不是整机核数，"
             "没有这个分母就无法判断「CPU 100%」是业务涨了还是配额太小",
    ),
    MetricSpec(
        name="dbm_ob_unit_mem_bytes",
        category="resource",
        layer="L2",
        unit="bytes",
        kind="gauge",
        help="租户 UNIT 的内存配额（字节）",
        db_types=("oceanbase",),
        native=True,
        note="V$OB_UNITS 的 memory_size 之和。MemStore 上限通常是它的一个百分比，"
             "所以这条指标变化会让 dbm_ob_memstore_used_pct 整体平移",
    ),
    MetricSpec(
        name="dbm_ob_ls_leader_missing",
        category="replication",
        layer="L2",
        unit="count",
        kind="gauge",
        help="没有 LEADER 副本的日志流（LS）数量",
        db_types=("oceanbase",),
        native=True,
        cloud_name="无主副本数",
        note="按 ls_id 分组统计 role=LEADER 的副本数，为 0 即该 LS 无主。"
             "无主 LS 上的分区**直接不可写**（不是变慢），且不会体现在连接数与慢查询里。"
             "MySQL 的主从视角无法表达",
    ),
    MetricSpec(
        name="dbm_ob_server_disk_used_pct",
        category="capacity",
        layer="L3",
        unit="%",
        kind="gauge",
        help="observer 数据盘使用率",
        db_types=("oceanbase",),
        native=True,
        derived=True,
        cloud_name="数据盘使用率",
        note="sum(used_size)/sum(total_size)，来自集群级磁盘视图，需 sys 租户连接才能读到；"
             "读不到时不输出（而不是拿本机磁盘顶替）。同时映射为标准层 dbm_disk_used_pct",
    ),
    MetricSpec(
        name="dbm_ob_server_down",
        category="availability",
        layer="L0",
        unit="count",
        kind="gauge",
        help="状态非 ACTIVE 的 observer 数量",
        db_types=("oceanbase",),
        native=True,
        cloud_name="OBServer状态",
        note="DBA_OB_SERVERS.status 不等于 ACTIVE 的节点数。单节点故障时服务可能仍可用"
             "（多副本），但已经失去冗余，必须立刻处理",
    ),
    MetricSpec(
        name="dbm_ob_compaction_pending",
        category="capacity",
        layer="L3",
        unit="count",
        kind="gauge",
        help="未完成的合并（compaction）任务数",
        db_types=("oceanbase",),
        native=True,
        cloud_name="合并状态",
        note="状态非 IDLE/FINISH 的记录数。合并是 OB 回收多版本的唯一途径，"
             "长期卡住会让磁盘只增不减，最终写不进去；日常应接近 0，"
             "只在合并窗口内短暂 > 0",
    ),
    MetricSpec(
        name="dbm_ob_slow_sql_recent",
        category="latency",
        layer="L2",
        unit="count",
        kind="gauge",
        help=f"近 {SQL_AUDIT_WINDOW_SECONDS // 60} 分钟慢 SQL 条数（> {SLOW_SQL_THRESHOLD_US // 1000}ms）",
        db_types=("oceanbase",),
        native=True,
        cloud_name="慢SQL数",
        note="来自 V$OB_SQL_AUDIT 的窗口计数，**不是 counter**：审计表是环形缓冲，"
             "记录会被覆盖或清空，条数会下降，用 rate() 会算出负值。"
             "窗口内没有任何 SQL（审计关闭或刚启动）时不输出，不报 0",
    ),
    MetricSpec(
        name="dbm_ob_sql_error_ratio",
        category="error",
        layer="L2",
        unit="ratio",
        kind="gauge",
        help="SQL 执行失败占比（ret_code != 0）",
        db_types=("oceanbase",),
        native=True,
        derived=True,
        cloud_name="SQL错误率",
        note="窗口内 ret_code<>0 的条数 / 总条数。OB 的超时（-4012/-4013）与"
             "队列满（-4040）都会记在这里；窗口内无样本时不输出",
    ),
    MetricSpec(
        name="dbm_ob_queue_time_avg_seconds",
        category="latency",
        layer="L2",
        unit="s",
        kind="gauge",
        help="SQL 平均排队耗时（进入执行前的等待）",
        db_types=("oceanbase",),
        native=True,
        cloud_name="SQL排队时间",
        note="V$OB_SQL_AUDIT.queue_time 的窗口均值。这是 OB 特有的瓶颈信号："
             "排队时间涨而执行时间不涨，说明租户 CPU/线程配额被打满（或大查询挤占），"
             "此时加索引没有用，要调 unit 规格或限流",
    ),
)

__all__ = [
    "OCEANBASE_METRICS",
    "MEMSTORE_WARN",
    "MEMSTORE_CRIT",
    "SQL_AUDIT_WINDOW_SECONDS",
    "SLOW_SQL_THRESHOLD_US",
]
