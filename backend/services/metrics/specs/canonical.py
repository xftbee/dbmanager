"""标准层（canonical）指标：跨库同义，前端 / 告警 / 健康分只依赖这一层。

命名约定：`dbm_<语义>`，不带库类型前缀。各库 adapter 负责把自己的原生计数器
折算成这里的语义，换了数据库不用改规则、不用改健康分、不用改前端。

M0 阶段这里只登记**已经采集**的 12 项（含 1 项 MySQL 专属名的历史包袱）。
M1 起按《METRIC-CATALOG-PLAN.md》第四节补齐；新增项一律遵守本文件的分类与口径。

历史包袱说明
------------
`dbm_innodb_buffer_pool_hit_ratio` 名字里带 innodb，本应是原生层，但它早于本规范
存在且已被 health_score / TREND_METRICS / 前端引用。M0 不改名（改名零收益、
破坏五处链路），M1 会新增语义等价的 `dbm_cache_hit_ratio` 作为标准名，
旧名保留一个版本后下线。
"""
from services.metrics.spec import MetricSpec

#: 能用 SQL 拿到「服务层」通用指标的库。M0 只实现了前两者（tidb 复用 MySQL 协议）。
SQL_LIKE = (
    "mysql",
    "tidb",
    "starrocks",
    "doris",
    "oceanbase",
)

# ── M7：把「MySQL 协议」与「MySQL 引擎」区分开 ──────────────────────────
#
# M0~M6 一直在用 SQL_LIKE 这一个哨兵，等于假设「说得上 MySQL 话的库，MySQL 的指标
# 都成立」。M7 实测发现这个假设有三处塌陷，而且塌陷方式是**静默的**：
# 目录页按 db_types 判断「适用」，adapter 按 EMITS 声称「已采集」，两者一致就显示
# 100% 覆盖；但真实采集时那条 SQL 取不到值，series 根本不出现 —— 页面上是一条平线，
# 谁也看不出「没采到」和「值就是 0」的区别。这正是 M4 给 OceanBase 拆 adapter 的理由，
# 只是 tidb / starrocks / doris 一直被漏掉。

#: 有 InnoDB 存储引擎的库。**tidb / starrocks / doris 都说 MySQL 协议，但没有 InnoDB**：
#: `Innodb_buffer_pool_read_requests`、`Innodb_row_lock_time`、`Innodb_log_waits`、
#: `Created_tmp_disk_tables` 这些计数器在它们身上一律不存在。
INNODB_LIKE = ("mysql", "oceanbase")

#: 有 MySQL 兼容 `SHOW GLOBAL STATUS` 全局累计计数器的库。
#: StarRocks / Doris **不支持**这条语句（information_schema 里也没有 GLOBAL_STATUS 表），
#: 所以「累计事务数 / 累计查询数 / 线程数」在它们身上没有数据源 ——
#: 它们的真实指标在 SHOW PROC 与 information_schema 的其它表里（见 specs/_olap.py）。
STATUS_COUNTER_LIKE = ("mysql", "tidb", "oceanbase")

#: 有传统「主从复制 + IO/SQL 线程」语义的库。
#: TiDB 的复制是 Raft（用 region/peer 状态表达，见 specs/tidb.py）；
#: StarRocks / Doris 存算分离，多副本由 BE 之间的 tablet 保证。
#: 三者都没有 `Seconds_Behind_Master`，也没有 relay 线程，硬映射只会得到空 series。
MASTER_SLAVE_LIKE = (
    "mysql",
    "oceanbase",
    "postgresql",
    "greenplum",
    "opengauss",
    "oracle",
    "dm8",
    "mongodb",
    "redis",
    "clickhouse",
)

#: 有 **IO/SQL 线程状态** 的库。比 MASTER_SLAVE_LIKE 更窄：
#: Oracle DataGuard、MongoDB oplog、ClickHouse 副本、DM8 主备都能表达「延迟」，
#: 但没有「复制线程 up/down」这个概念 —— 把它们算进来只会得到一条永远缺失的 series
#: （M5/M6 就是因为这个才把 repl_thread_up 从这几个库上摘掉的，别再放回去）。
REPL_THREAD_LIKE = ("mysql", "oceanbase", "postgresql", "redis")

CANONICAL_METRICS = (
    MetricSpec(
        name="dbm_uptime_seconds",
        category="availability",
        layer="L2",
        unit="s",
        kind="gauge",
        help="数据库已运行时长（秒）",
        db_types=SQL_LIKE + ("postgresql", "greenplum", "opengauss", "oracle", "clickhouse", "mongodb", "redis", "dm8"),
        cloud_name="运行时长",
        note="变小说明实例重启过；短时间反复重置是「自动重启」类故障的核心判据",
    ),
    MetricSpec(
        name="dbm_connections_current",
        category="connection",
        layer="L2",
        unit="count",
        kind="gauge",
        help="当前连接数",
        db_types=SQL_LIKE + ("postgresql", "oracle", "greenplum", "opengauss", "dm8", "redis", "mongodb", "clickhouse"),
        cloud_name="连接数",
    ),
    MetricSpec(
        name="dbm_connections_running",
        category="connection",
        layer="L2",
        unit="count",
        kind="gauge",
        help="当前活跃（执行中）线程数",
        db_types=("mysql", "tidb", "oceanbase", "starrocks", "doris", "postgresql", "greenplum", "opengauss", "oracle", "mongodb", "clickhouse", "dm8"),
        cloud_name="活跃连接数",
        note="MySQL 的 Threads_running；含被阻塞的线程，不是「正在跑 CPU」的线程数",
    ),
    MetricSpec(
        name="dbm_connections_max_used",
        category="connection",
        layer="L2",
        unit="count",
        kind="gauge",
        help="历史最大同时连接数",
        db_types=("mysql", "tidb", "oceanbase", "oracle"),
        cloud_name="最大连接数（历史峰值）",
        note="判断连接池是否够用的关键：峰值贴近上限时扩池，而不是等报错",
    ),
    MetricSpec(
        name="dbm_connections_limit",
        category="connection",
        layer="L2",
        unit="count",
        kind="gauge",
        help="最大允许连接数",
        db_types=STATUS_COUNTER_LIKE + ("postgresql", "oracle", "greenplum", "opengauss", "dm8", "redis",
                                        "doris", "starrocks"),
        cloud_name="最大连接数",
        note="Redis 取 maxclients（默认 10000）。Doris/StarRocks 取 FE 配置 `qe_max_connection`"
             "（`ADMIN SHOW FRONTEND CONFIG`，SHOW VARIABLES 里没有）。MongoDB **没有**这一项：它的连接上限由 "
             "ulimit / maxIncomingConnections 动态决定，硬塞一个常量会让「连接使用率」永远算错，"
             "所以 mongodb 不声明本指标，改用 dbm_mongo_connections_used_pct",
    ),
    MetricSpec(
        name="dbm_questions_total",
        category="throughput",
        layer="L2",
        unit="count",
        kind="counter",
        help="累计查询请求数",
        db_types=STATUS_COUNTER_LIKE + ("postgresql", "greenplum", "opengauss", "oracle", "mongodb", "redis", "clickhouse", "dm8"),
        cloud_name="QPS",
        note="MySQL 的 Questions（不含 COM_PING 等内部命令）；PostgreSQL 取 "
             "pg_stat_statements.calls —— 未装该扩展时不输出，而不是拿别的计数冒充 QPS。"
             "MongoDB 取 opcounters 六项之和，Redis 取 total_commands_processed，"
             "ClickHouse 取 system.events.Query，DM8 取 V$SYSSTAT 的 execute count。"
             "下游用 rate() 换算 QPS",
    ),
    MetricSpec(
        name="dbm_slow_queries_total",
        category="latency",
        layer="L2",
        unit="count",
        kind="counter",
        help="累计慢查询数",
        db_types=SQL_LIKE + ("postgresql", "greenplum", "opengauss"),
        cloud_name="慢查询数",
        note="依赖 slow_query_log + long_query_time 配置；未开启时恒为 0，不能据此认为无慢查询",
    ),
    MetricSpec(
        name="dbm_lock_waits_current",
        category="lock",
        layer="L3",
        unit="count",
        kind="gauge",
        help="当前行锁等待数",
        db_types=("mysql", "tidb", "oceanbase", "postgresql", "greenplum", "opengauss", "oracle", "clickhouse", "dm8"),
        cloud_name="InnoDB行锁等待次数",
        note="Innodb_row_lock_current_waits 是瞬时值；累计次数与等待时长见 M1 的 "
             "lock_waits_total / lock_wait_seconds。ClickHouse 取 system.metrics.ContextLockWait"
             "（等锁的查询数），DM8 取 V$LOCK 中处于阻塞的会话数，"
             "TiDB 取 information_schema.TIDB_TRX 里 state='LockWaiting' 的事务数"
             "（它没有 Innodb_row_lock_current_waits）",
    ),
    MetricSpec(
        name="dbm_innodb_buffer_pool_hit_ratio",
        category="cache",
        layer="L3",
        unit="ratio",
        kind="gauge",
        help="InnoDB 缓冲池命中率（0-1）",
        db_types=("mysql",),
        derived=True,
        cloud_name="InnoDB缓冲池命中率",
        note="1 - Innodb_buffer_pool_reads / read_requests；冷启动后前几分钟偏低属正常",
    ),
    MetricSpec(
        name="dbm_open_tables",
        category="capacity",
        layer="L2",
        unit="count",
        kind="gauge",
        help="当前打开的表数量",
        db_types=("mysql", "tidb", "oceanbase", "clickhouse"),
        cloud_name="打开表数",
        note="持续接近 table_open_cache 会触发反复开关表，表现为 SQL 变慢但 CPU 不高。"
             "ClickHouse 取 system.metrics.OpenTable（已打开的表描述符数）",
    ),
    MetricSpec(
        name="dbm_disk_used_bytes",
        category="capacity",
        layer="L2",
        unit="bytes",
        kind="gauge",
        help="用户库数据+索引占用字节数",
        db_types=SQL_LIKE + ("postgresql", "oracle", "greenplum", "opengauss", "dm8",
                            "mongodb", "clickhouse"),
        cloud_name="表空间使用量",
        note="**这是数据量绝对值，不是磁盘使用率**。小库永远不会被打低分、大库永远满分，"
             "健康分不能直接用它判容量（M1 新增 dbm_disk_used_pct 修口径）。"
             "MongoDB 取 dbStats 的 dataSize+indexSize，ClickHouse 取 system.parts 的 "
             "bytes_on_disk（只算 active part）",
    ),
    MetricSpec(
        name="dbm_replication_delay_seconds",
        category="replication",
        layer="L3",
        unit="s",
        kind="gauge",
        help="主从复制延迟（秒）",
        db_types=MASTER_SLAVE_LIKE,
        cloud_name="主备延迟",
        note="非从库不输出该 series（而不是输出 0）；下游必须按「无数据不参与判定」处理。"
             "MongoDB 取副本集成员 optimeDate 与主节点之差；Redis 取 "
             "master_last_io_seconds_ago（链路是否还活着，比 offset 差更可靠）；"
             "ClickHouse 取 system.replicas.absolute_delay",
    ),
    # ── M1：连接 ────────────────────────────────────────────────────────
    MetricSpec(
        name="dbm_conn_errors_total",
        category="error",
        layer="L2",
        unit="count",
        kind="counter",
        help="累计连接失败次数",
        db_types=("mysql", "tidb"),
        labels=("type",),
        cloud_name="连接失败数",
        note="type=max_connect 是超过 max_connect_errors 被拒（多半是客户端重试风暴）；"
             "type=aborted 是握手阶段断开（密码错、网络闪断、被中间件探活打断）。"
             "两者都要涨才说明是服务端问题，只有一个涨通常是对端行为",
    ),
    MetricSpec(
        name="dbm_threads_cached",
        category="connection",
        layer="L2",
        unit="count",
        kind="gauge",
        help="线程缓存中空闲线程数",
        db_types=("mysql", "tidb"),
        cloud_name="线程池中线程数",
        note="长期为 0 说明 thread_cache_size 太小，每个连接都要新建线程",
    ),
    MetricSpec(
        name="dbm_threads_created_total",
        category="connection",
        layer="L2",
        unit="count",
        kind="counter",
        help="累计创建线程数",
        db_types=("mysql", "tidb"),
        cloud_name="创建线程数",
        note="与 queries 的比值突然升高 = 短连接风暴；下游用 rate() 换算每秒创建数",
    ),
    # ── M1：吞吐 ────────────────────────────────────────────────────────
    MetricSpec(
        name="dbm_commit_total",
        category="transaction",
        layer="L2",
        unit="count",
        kind="counter",
        help="累计提交事务数",
        db_types=STATUS_COUNTER_LIKE + ("postgresql", "greenplum", "opengauss", "oracle", "dm8"),
        cloud_name="TPS",
        note="`rate(commit_total) + rate(rollback_total)` 才是 TPS。"
             "只看 commit 会把「大量回滚」误判成业务量低",
    ),
    MetricSpec(
        name="dbm_rollback_total",
        category="transaction",
        layer="L2",
        unit="count",
        kind="counter",
        help="累计回滚事务数",
        db_types=STATUS_COUNTER_LIKE + ("postgresql", "greenplum", "opengauss", "oracle", "dm8"),
        cloud_name="TPS",
        note="与 commit_total 共享同一云监控项，对齐率统计按监控项去重不会重复计数",
    ),
    MetricSpec(
        name="dbm_queries_read_total",
        category="throughput",
        layer="L2",
        unit="count",
        kind="counter",
        help="累计读类语句数（Com_select）",
        db_types=STATUS_COUNTER_LIKE + ("mongodb", "clickhouse"),
        cloud_name="读QPS",
        note="MySQL 的 Com_select；不含 SELECT 走存储过程内部执行的次数。"
             "MongoDB 取 opcounters 的 query+getmore，ClickHouse 取 SelectQuery",
    ),
    MetricSpec(
        name="dbm_queries_write_total",
        category="throughput",
        layer="L2",
        unit="count",
        kind="counter",
        help="累计写类语句数（insert/update/delete/replace）",
        db_types=STATUS_COUNTER_LIKE + ("mongodb", "clickhouse"),
        cloud_name="写QPS",
        note="四项相加，不包含 DDL —— 建表删表跟写入压力不是一回事。"
             "MongoDB 取 opcounters 的 insert+update+delete，ClickHouse 取 InsertQuery",
    ),
    MetricSpec(
        name="dbm_full_scan_total",
        category="throughput",
        layer="L2",
        unit="count",
        kind="counter",
        help="累计全表扫描次数",
        db_types=("mysql","oracle", "dm8"),
        cloud_name="全表扫描",
        note="Select_scan；上层用 rate() 看趋势。绝对值大不代表有问题（小表全扫更快），"
             "突增才是信号",
    ),
    MetricSpec(
        name="dbm_query_latency_avg_seconds",
        category="latency",
        layer="L2",
        unit="s",
        kind="gauge",
        help="语句平均响应耗时（秒，自实例启动累计平均）",
        db_types=("mysql","oracle", "clickhouse"),
        derived=True,
        cloud_name="平均响应时间",
        note="ClickHouse 用 system.events 的 QueryTimeMicroseconds / Query 折算。"
             "来自 performance_schema 的累计平均，不是分位数；P_S 未开启时不输出该 series。"
             "它是「从启动至今」的均值，钝化严重，只能看长期漂移，不能看分钟级抖动",
    ),
    MetricSpec(
        name="dbm_slow_query_ratio",
        category="latency",
        layer="L2",
        unit="ratio",
        kind="gauge",
        help="慢查询占比（0-1）",
        db_types=STATUS_COUNTER_LIKE + ("postgresql", "greenplum", "opengauss"),
        derived=True,
        cloud_name="慢SQL占比",
        note="Slow_queries / Questions。slow_query_log 关闭时分子恒为 0，"
             "比值恒为 0 —— 这个 0 是「没测」而不是「没问题」",
    ),
    # ── M1：缓存与临时表 ────────────────────────────────────────────────
    MetricSpec(
        name="dbm_cache_hit_ratio",
        category="cache",
        layer="L2",
        unit="ratio",
        kind="gauge",
        help="缓存命中率（0-1）",
        db_types=("mysql", "postgresql", "greenplum", "opengauss", "oracle", "mongodb", "redis", "dm8"),
        derived=True,
        cloud_name="InnoDB缓冲池命中率",
        note="标准名。MySQL 取 InnoDB 缓冲池命中率（与历史指标 "
             "dbm_innodb_buffer_pool_hit_ratio 同值并存一个版本，迁移完成后旧名下线）；"
             "PostgreSQL 取 shared_buffers 命中率 blks_hit/(blks_hit+blks_read)；"
             "MongoDB 取 WiredTiger 缓存 1 - pages_read_into_cache/pages_requested；"
             "Redis 取 keyspace_hits/(hits+misses)（这是业务缓存有效性，不是引擎缓存）；"
             "DM8 取 1 - 物理读/逻辑读。都是「逻辑读命中内存的比例」，可跨库比较",
    ),
    MetricSpec(
        name="dbm_cache_dirty_pct",
        category="cache",
        layer="L3",
        unit="%",
        kind="gauge",
        help="缓冲池脏页占比（%）",
        db_types=("mysql",),
        derived=True,
        cloud_name="脏页占比",
        note="脏页高 + 刷盘跟不上 → 查询被 checkpoint 阻塞，表现为「偶发卡顿但 CPU 不高」",
    ),
    MetricSpec(
        name="dbm_cache_used_bytes",
        category="cache",
        layer="L3",
        unit="bytes",
        kind="gauge",
        help="缓冲池已用字节数",
        db_types=("mysql","oracle", "mongodb"),
        derived=True,
        cloud_name="缓冲池使用量",
        note="页数 × 页大小；与 buffer_pool_size 的差值才是真正的余量",
    ),
    MetricSpec(
        name="dbm_tmp_disk_pct",
        category="cache",
        layer="L2",
        unit="%",
        kind="gauge",
        help="磁盘临时表占比（%）",
        db_types=INNODB_LIKE,
        derived=True,
        cloud_name="磁盘临时表占比",
        note="磁盘临时表 / 全部临时表。占比升高多半是 GROUP BY / ORDER BY 的字段没索引，"
             "或 tmp_table_size 太小",
    ),
    MetricSpec(
        name="dbm_sort_disk_pct",
        category="cache",
        layer="L2",
        unit="%",
        kind="gauge",
        help="磁盘排序占比（%）",
        db_types=INNODB_LIKE + ("oracle", "mongodb", "dm8"),
        derived=True,
        cloud_name="磁盘排序占比",
        note="Sort_merge_passes / (Sort_scan + Sort_range)。MySQL 没有「磁盘排序次数」计数器，"
             "这是近似口径：每一轮归并意味着落了一次盘。别拿它和云厂商数值逐位对比",
    ),
    MetricSpec(
        name="dbm_table_cache_hit_ratio",
        category="cache",
        layer="L2",
        unit="ratio",
        kind="gauge",
        help="表缓存命中率（0-1）",
        db_types=("mysql",),
        derived=True,
        cloud_name="表缓存命中率",
        note="Table_open_cache_hits / (hits + misses)。命中率低会反复开关表文件，"
             "表现为 SQL 变慢但 CPU 与 IO 都不高",
    ),
    # ── M1：锁与事务 ────────────────────────────────────────────────────
    MetricSpec(
        name="dbm_lock_wait_seconds_total",
        category="lock",
        layer="L3",
        unit="s",
        kind="counter",
        help="累计行锁等待时长（秒）",
        db_types=("mysql", "oceanbase", "oracle"),
        cloud_name="InnoDB行锁等待时间",
        note="Innodb_row_lock_time 单位是毫秒，这里已折算成秒。"
             "与「当前等待数」不同：等待数看当下，时长看历史总代价",
    ),
    MetricSpec(
        name="dbm_lock_wait_avg_seconds",
        category="lock",
        layer="L3",
        unit="s",
        kind="gauge",
        help="平均行锁等待时长（秒）",
        db_types=("mysql", "oceanbase", "oracle"),
        derived=True,
        cloud_name="行锁平均等待时间",
        note="总等待时长 / 总等待次数。比总量更能反映「锁是不是变重了」",
    ),
    MetricSpec(
        name="dbm_deadlocks_total",
        category="lock",
        layer="L3",
        unit="count",
        kind="counter",
        help="累计死锁次数",
        db_types=("mysql", "tidb", "oceanbase", "postgresql", "greenplum", "opengauss", "oracle", "dm8"),
        cloud_name="死锁次数",
        note="正常应为 0；非 0 说明业务存在交叉更新顺序，改 SQL 比调参有效。"
             "MySQL 取 Innodb_deadlocks，PostgreSQL 取 pg_stat_database.deadlocks（按库求和）",
    ),
    MetricSpec(
        name="dbm_log_waits_total",
        category="transaction",
        layer="L3",
        unit="count",
        kind="counter",
        help="累计 InnoDB 日志等待次数",
        db_types=("mysql",),
        cloud_name="InnoDB日志等待次数",
        note="redo log 写满被迫等待刷盘；与 innodb_log_file_size、"
             "innodb_io_capacity 直接相关",
    ),
    MetricSpec(
        name="dbm_rollback_ratio",
        category="transaction",
        layer="L2",
        unit="ratio",
        kind="gauge",
        help="事务回滚率（0-1）",
        db_types=STATUS_COUNTER_LIKE + ("postgresql", "greenplum", "opengauss", "oracle", "dm8"),
        derived=True,
        cloud_name="事务回滚率",
        note="rollback / (commit + rollback)。死锁与唯一键冲突都会推高它",
    ),
    # ── M1：复制与日志 ──────────────────────────────────────────────────
    MetricSpec(
        name="dbm_repl_thread_up",
        category="replication",
        layer="L3",
        unit="bool",
        kind="gauge",
        help="复制线程是否运行（1=运行）",
        db_types=REPL_THREAD_LIKE,
        labels=("thread",),
        cloud_name="复制线程状态",
        note="thread=io/sql。主库不输出该 series；"
             "io 停了延迟还不会涨（延迟由 sql 线程落后才体现），所以必须分开看",
    ),
    MetricSpec(
        name="dbm_binlog_bytes",
        category="capacity",
        layer="L2",
        unit="bytes",
        kind="gauge",
        help="binlog 磁盘占用字节数",
        db_types=("mysql",),
        cloud_name="binlog日志占用量",
        note="需 SHOW BINARY LOGS 权限；未开 binlog 或权限不足时不输出。"
             "生成量无法作为 counter 提供（purge 会让总量下降），"
             "只能在查询侧用 delta 估算",
    ),
    # ── M1：容量口径修正 ────────────────────────────────────────────────
    MetricSpec(
        name="dbm_disk_used_pct",
        category="capacity",
        layer="L1",
        unit="%",
        kind="gauge",
        help="数据目录所在磁盘使用率（%）",
        db_types=SQL_LIKE + ("postgresql", "oracle", "greenplum", "opengauss", "dm8", "clickhouse"),
        derived=True,
        cloud_name="磁盘使用率",
        note="与 dbm_disk_used_bytes（数据量绝对值）是两个口径，健康分必须用这个。"
             "远程实例采不到 data_dir 的磁盘总量，不输出 —— 不猜。"
             "Oracle 的分母是 SUM(dba_data_files.bytes)（实际已分配），"
             "不是 dba_tablespace_usage_metrics.tablespace_size（autoextend 上限）："
             "真机上后者是前者的 180 倍，用它算会得到 0.45% 的假绿",
    ),
)
