"""TiDB 原生层指标（M7）

为什么 TiDB 必须独立 adapter
----------------------------
TiDB 说 MySQL 协议、`SHOW GLOBAL STATUS` 也能返回一大半同名变量，所以 M0~M6 一直
复用 MySQLAdapter。但「协议兼容」不等于「引擎相同」：TiDB 没有 InnoDB，而 MySQL
adapter 里那批 InnoDB 指标（缓冲池命中率、`Innodb_row_lock_time`、`Innodb_log_waits`、
`Created_tmp_disk_tables`）在 TiDB 上**没有任何计数器可读**。表现是目录页写着
「已采集」，页面上却永远是一条平线 —— 和 M4 给 OceanBase 独立 adapter 的理由完全一样。

TiDB 真正的失效模式，MySQL 一条都没有：

1. **Region 无 LEADER / 副本 DOWN**。数据按 region 分片，某个 region 没有 leader 时
   落在它上面的读写会**直接报错或长时间重试**，而这在 TiDB 的 SQL 层表现为
   「偶发 region unavailable」，连接数、QPS、慢查询指标全都正常。
2. **DDL 卡住**。`ADD INDEX` / `MODIFY COLUMN` 这类 online DDL 走 job 队列，某个 job
   卡在 `running` 时会**阻塞后续所有 DDL**，业务侧看到的是「发布卡住了」而不是
   「数据库慢」。这是 TiDB 最高频的线上问题之一。
3. **GC safepoint 不再推进**。GC 是回收 MVCC 历史版本的唯一途径，safe point 停住
   → 历史版本只增不减 → TiKV 磁盘持续上涨，最后写不进去。这个信号在
   `mysql.tidb` 里，与任何 MySQL 指标无关。
4. **大事务撑爆 TiKV 内存**。单个事务的 `mem_buffer_bytes` 上涨会拖慢整个 TiKV 节点，
   典型表现是「一个跑批任务把集群搞慢」，MySQL 的主从视角完全无法表达。
5. **Coprocessor 回退（backoff）**。TiDB 把计算下推到 TiKV，遇到锁冲突/region 分裂
   会 backoff 重试；`Cop_wait_time` 高说明「SQL 慢在等 TiKV」，此时加索引没有用。
   这一项只有慢查询表里有。

命名约定：`dbm_tidb_<语义>`，`native=True`，只支持 tidb。

关于「窗口型」指标（非 counter）
-------------------------------
`dbm_tidb_slow_query_recent` / `dbm_tidb_coprocessor_wait_avg_seconds` 来自
`information_schema.slow_query`，那是**按窗口过滤的行集**而不是累计计数器：
慢日志可以关闭、可以被 truncate、条数会下降。所以它们是 gauge，名字不带 `_total`
—— 否则下游 `rate()` 会在清理日志时算出负值。

关于 `dbm_deadlocks_total` 的缺口
--------------------------------
TiDB 确实会检测死锁（`ERROR 1213`），但**没有与 MySQL `Innodb_deadlocks` 对应的
累计视图**；`information_schema.deadlocks` 在 6.x 才出现且只保留最近若干条。
在没确认版本下限之前不猜，放进 `KNOWN_GAPS` 由 `coverage().missing` 显式返回。
"""
from services.metrics.spec import MetricSpec

#: TiKV 磁盘水位告警参考（写进 note，与告警模板阈值对齐）
STORE_USED_WARN = 70.0
STORE_USED_CRIT = 85.0
#: GC safe point 落后告警参考（秒）。正常值应在分钟级
GC_SAFE_POINT_WARN_SECONDS = 3600.0
#: DDL job 运行超过这个时长按「卡住」处理（秒）
DDL_STUCK_SECONDS = 1800.0
#: 慢查询窗口与阈值（与 OceanBase 保持一致，便于跨库对比同一张图）
SLOW_QUERY_WINDOW_SECONDS = 300
SLOW_QUERY_THRESHOLD_SECONDS = 1.0

TIDB_METRICS = (
    # ── TiKV 存储层：region 与副本 ──────────────────────────────────────
    MetricSpec(
        name="dbm_tidb_store_down",
        category="availability",
        layer="L3",
        unit="count",
        kind="gauge",
        help="状态不是 Up 的 TiKV store 数量",
        db_types=("tidb",),
        native=True,
        note="information_schema.TIKV_STORE_STATUS 的 store_state_name != 'Up' 计数。"
             "store 是数据副本的落点：单个 store 挂掉时多副本仍可服务，但已经失去冗余，"
             "再挂一个就会丢 region。没有这条指标时，store 掉线在 SQL 层表现为"
             "「偶发 region unavailable」而连接数/QPS 一切正常",
    ),
    MetricSpec(
        name="dbm_tidb_store_used_pct",
        category="capacity",
        layer="L3",
        unit="%",
        kind="gauge",
        help="TiKV 集群容量水位（已用 / 总容量）",
        db_types=("tidb",),
        native=True,
        derived=True,
        cloud_name="磁盘使用率",
        note="1 - sum(available)/sum(capacity)，按 store 汇总。这是**集群级**数据盘水位，"
             "与宿主机磁盘不是一回事（TiKV 可能跑在另一台机器上）。"
             "总容量为 0 时不输出，不补 0%。同时映射为标准层 dbm_disk_used_pct",
    ),
    MetricSpec(
        name="dbm_tidb_store_region_count",
        category="capacity",
        layer="L3",
        unit="count",
        kind="gauge",
        help="集群 region 总数",
        db_types=("tidb",),
        native=True,
        note="sum(region_count)。region 数持续增长是「小表多、写入分散」的信号，"
             "会让 PD 调度压力上升；作为 tablet 数量级的基线，配合"
             "dbm_tidb_region_no_leader 判断影响面",
    ),
    MetricSpec(
        name="dbm_tidb_region_peer_down",
        category="replication",
        layer="L3",
        unit="count",
        kind="gauge",
        help="状态异常的 region 副本（peer）数量",
        db_types=("tidb",),
        native=True,
        cloud_name="副本状态异常数",
        note="information_schema.TIKV_REGION_PEERS 中 status 不是 NORMAL 的 peer 数。"
             "peers 视图需要 PROCESS 权限，读不到时不输出。"
             "注意这里是**副本**维度不是 region 维度：一个 region 3 副本挂了 2 个会算 2",
    ),
    MetricSpec(
        name="dbm_tidb_region_no_leader",
        category="replication",
        layer="L3",
        unit="count",
        kind="gauge",
        help="没有 LEADER 副本的 region 数量",
        db_types=("tidb",),
        native=True,
        cloud_name="无主 region 数",
        note="按 region_id 分组统计 is_leader=1 的副本数为 0 的 region。"
             "无主 region 上的读写**直接失败或长时间重试**（不是变慢），"
             "且不会体现在 QPS/连接数/慢查询里 —— 这是 TiDB 最容易误判为「网络抖动」的故障",
    ),
    # ── GC：TiKV 磁盘只增不减的根因 ────────────────────────────────────
    MetricSpec(
        name="dbm_tidb_gc_safe_point_age_seconds",
        category="transaction",
        layer="L2",
        unit="s",
        kind="gauge",
        help="GC safe point 落后当前时间的秒数",
        db_types=("tidb",),
        native=True,
        note="now() - tikv_gc_safe_point（来自 mysql.tidb）。GC 每 10 分钟推进一次，"
             "正常值是分钟级；停住说明 GC 被长事务阻塞或 worker 挂了，"
             "后果是 MVCC 历史版本只增不减 → TiKV 磁盘持续上涨 → 最终写不进去。"
             "取不到时不输出（旧版本变量名可能不同）",
    ),
    # ── DDL：发布卡住的直接原因 ────────────────────────────────────────
    MetricSpec(
        name="dbm_tidb_ddl_jobs_pending",
        category="lock",
        layer="L2",
        unit="count",
        kind="gauge",
        help="未完成（排队 / 执行中 / 回滚中）的 DDL 任务数",
        db_types=("tidb",),
        native=True,
        note="information_schema.DDL_JOBS 中 state 不在终态（synced/cancelled/rollback done）"
             "的记录数。DDL 是**串行**的：一个 job 卡住会阻塞后面所有 DDL，"
             "业务侧表现为「发布卡住」而不是「数据库慢」。日常应为 0",
    ),
    MetricSpec(
        name="dbm_tidb_ddl_job_max_age_seconds",
        category="lock",
        layer="L2",
        unit="s",
        kind="gauge",
        help="最老的未完成 DDL 任务已运行时长",
        db_types=("tidb",),
        native=True,
        note=f"now() - min(start_time)，只看未完成的 job。"
             f"「有 3 个 job 在跑」和「有 1 个 job 跑了 {int(DDL_STUCK_SECONDS)} 秒没动」"
             "是两种完全不同的情况：后者才是卡住，需要 kill 或处理锁冲突。"
             "这个区分只有本指标能给出",
    ),
    # ── 事务：锁等待与大事务 ────────────────────────────────────────────
    MetricSpec(
        name="dbm_tidb_trx_lock_waiting",
        category="lock",
        layer="L2",
        unit="count",
        kind="gauge",
        help="处于锁等待状态的事务数",
        db_types=("tidb",),
        native=True,
        note="information_schema.TIDB_TRX 中 state = 'LockWaiting' 的事务数。"
             "映射到标准层 dbm_lock_waits_current —— TiDB 没有 "
             "Innodb_row_lock_current_waits，不映射的话锁等待这一项永远静默为空。"
             "视图在 4.0.7 之前不存在，读不到时整组跳过",
    ),
    MetricSpec(
        name="dbm_tidb_trx_max_mem_bytes",
        category="resource",
        layer="L2",
        unit="bytes",
        kind="gauge",
        help="单个事务占用内存缓冲的最大值",
        db_types=("tidb",),
        native=True,
        note="max(mem_buffer_bytes)。大事务（批量 UPDATE / DELETE 上百万行）会把 TiKV "
             "的写缓冲撑爆，表现为「一个跑批任务把整个集群拖慢」。"
             "这类问题在慢查询里看不出来（每条 SQL 都很快），只有事务内存能定位",
    ),
    # ── 慢查询与 Coprocessor 回退 ──────────────────────────────────────
    MetricSpec(
        name="dbm_tidb_slow_query_recent",
        category="latency",
        layer="L2",
        unit="count",
        kind="gauge",
        help=f"近 {SLOW_QUERY_WINDOW_SECONDS // 60} 分钟慢查询条数（> {SLOW_QUERY_THRESHOLD_SECONDS}s）",
        db_types=("tidb",),
        native=True,
        cloud_name="慢SQL数",
        note="information_schema.SLOW_QUERY 的窗口计数。**不是 counter**：慢日志可关闭、"
             "可 truncate，条数会下降，用 rate() 会算出负值。"
             "慢日志未开启（tidb_enable_slow_log=off）时该表为空，此时不输出而不是报 0",
    ),
    MetricSpec(
        name="dbm_tidb_coprocessor_wait_avg_seconds",
        category="latency",
        layer="L3",
        unit="s",
        kind="gauge",
        help="Coprocessor 平均等待时长（TiKV 侧回退重试）",
        db_types=("tidb",),
        native=True,
        cloud_name="Coprocessor等待时间",
        note="窗口内 avg(Cop_wait_time)。TiDB 把计算下推到 TiKV，遇到锁冲突 / region 分裂 / "
             "热点会 backoff 重试，时间就花在这里。"
             "这一项高说明「SQL 慢在等 TiKV」，加索引没有用，要看锁冲突与热点 region。"
             "窗口内无样本时不输出",
    ),
)

__all__ = [
    "TIDB_METRICS",
    "STORE_USED_WARN",
    "STORE_USED_CRIT",
    "GC_SAFE_POINT_WARN_SECONDS",
    "DDL_STUCK_SECONDS",
    "SLOW_QUERY_WINDOW_SECONDS",
    "SLOW_QUERY_THRESHOLD_SECONDS",
]
