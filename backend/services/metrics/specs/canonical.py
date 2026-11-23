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

CANONICAL_METRICS = (
    MetricSpec(
        name="dbm_uptime_seconds",
        category="availability",
        layer="L2",
        unit="s",
        kind="gauge",
        help="数据库已运行时长（秒）",
        db_types=SQL_LIKE,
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
        db_types=SQL_LIKE + ("postgresql", "oracle", "greenplum", "opengauss", "dm8", "redis", "mongodb"),
        cloud_name="连接数",
    ),
    MetricSpec(
        name="dbm_connections_running",
        category="connection",
        layer="L2",
        unit="count",
        kind="gauge",
        help="当前活跃（执行中）线程数",
        db_types=("mysql", "tidb", "oceanbase", "starrocks", "doris"),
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
        db_types=("mysql", "tidb", "oceanbase"),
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
        db_types=SQL_LIKE + ("postgresql", "oracle", "greenplum", "opengauss", "dm8"),
        cloud_name="最大连接数",
    ),
    MetricSpec(
        name="dbm_questions_total",
        category="throughput",
        layer="L2",
        unit="count",
        kind="counter",
        help="累计查询请求数",
        db_types=SQL_LIKE,
        cloud_name="QPS",
        note="MySQL 的 Questions（不含 COM_PING 等内部命令）；下游用 rate() 换算 QPS",
    ),
    MetricSpec(
        name="dbm_slow_queries_total",
        category="latency",
        layer="L2",
        unit="count",
        kind="counter",
        help="累计慢查询数",
        db_types=SQL_LIKE,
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
        db_types=("mysql", "tidb", "oceanbase"),
        cloud_name="InnoDB行锁等待次数",
        note="Innodb_row_lock_current_waits 是瞬时值；累计次数与等待时长见 M1 的 lock_waits_total / lock_wait_seconds",
    ),
    MetricSpec(
        name="dbm_innodb_buffer_pool_hit_ratio",
        category="cache",
        layer="L3",
        unit="ratio",
        kind="gauge",
        help="InnoDB 缓冲池命中率（0-1）",
        db_types=("mysql", "tidb"),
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
        db_types=("mysql", "tidb", "oceanbase"),
        cloud_name="打开表数",
        note="持续接近 table_open_cache 会触发反复开关表，表现为 SQL 变慢但 CPU 不高",
    ),
    MetricSpec(
        name="dbm_disk_used_bytes",
        category="capacity",
        layer="L2",
        unit="bytes",
        kind="gauge",
        help="用户库数据+索引占用字节数",
        db_types=SQL_LIKE + ("postgresql", "oracle", "greenplum", "opengauss", "dm8"),
        cloud_name="表空间使用量",
        note="**这是数据量绝对值，不是磁盘使用率**。小库永远不会被打低分、大库永远满分，"
             "健康分不能直接用它判容量（M1 新增 dbm_disk_used_pct 修口径）",
    ),
    MetricSpec(
        name="dbm_replication_delay_seconds",
        category="replication",
        layer="L3",
        unit="s",
        kind="gauge",
        help="主从复制延迟（秒）",
        db_types=SQL_LIKE + ("postgresql", "oracle", "greenplum", "opengauss", "dm8"),
        cloud_name="主备延迟",
        note="非从库不输出该 series（而不是输出 0）；下游必须按「无数据不参与判定」处理",
    ),
)
