"""MySQL 原生层指标（`dbm_mysql_*`）。

为什么单独一层
--------------
标准层回答「这台库健康吗」，原生层回答「为什么」。前者跨库统一、可配告警、可进健康分；
后者带强烈的引擎特征（InnoDB 页状态、handler 计数器、Com_* 命令分布），
换成 PG 完全没有对应物 —— 硬塞进标准层会让标准层长出一堆只有 MySQL 才有意义的字段。

按已确认的决策（只放原生层，不硬映射），OceanBase 的合并状态、Oracle 的 AAS 这类
独有指标将来也走同一层，命名 `dbm_<dbtype>_<native>`。

与官方 mysqld_exporter 的关系
-----------------------------
名字刻意**不与 mysqld_exporter 对齐**（它是 `mysql_global_status_*` 一套预聚合），
因为这里要的是少量高价值指标，而不是把 500 个状态变量全抖出来。
需要全量时仍然建议挂官方 exporter，两套可以并存（实例维度不同）。

口径提醒
--------
原生层的 counter 一律输出**引擎原始累计值**，不在采集端做 rate —— 采集间隔不固定
（Prometheus 抓取 + 手动刷新并存），在采集端算速率必然出现零点漂移。
"""
from services.metrics.spec import MetricSpec

MYSQL_ONLY = ("mysql",)

MYSQL_METRICS = (
    MetricSpec(
        name="dbm_mysql_innodb_data_read_bytes_total",
        category="resource",
        layer="L3",
        unit="bytes",
        kind="counter",
        help="InnoDB 累计物理读字节数",
        db_types=MYSQL_ONLY,
        native=True,
        note="Innodb_data_read；与 buffer_pool_reads（次数）配合可算出平均每次读多少字节。"
             "远大于 buffer pool 大小时说明缓存装不下热数据",
    ),
    MetricSpec(
        name="dbm_mysql_innodb_data_written_bytes_total",
        category="resource",
        layer="L3",
        unit="bytes",
        kind="counter",
        help="InnoDB 累计物理写字节数",
        db_types=MYSQL_ONLY,
        native=True,
        note="Innodb_data_written；含 doublewrite 与 redo，通常明显大于业务写入量",
    ),
    MetricSpec(
        name="dbm_mysql_innodb_buffer_pages_free",
        category="cache",
        layer="L3",
        unit="count",
        kind="gauge",
        help="缓冲池空闲页数",
        db_types=MYSQL_ONLY,
        native=True,
        note="长期接近 0 说明缓冲池已被占满（工作集 ≥ 缓冲池），此时命中率再高也只是"
             "「热数据刚好装得下」，一旦数据增长就会断崖下跌",
    ),
    MetricSpec(
        name="dbm_mysql_innodb_buffer_pages_dirty",
        category="cache",
        layer="L3",
        unit="count",
        kind="gauge",
        help="缓冲池脏页数",
        db_types=MYSQL_ONLY,
        native=True,
        note="绝对页数。判阈值要用 dbm_cache_dirty_pct，这里用于核对刷盘是否在进行",
    ),
    MetricSpec(
        name="dbm_mysql_handler_read_rnd_next_total",
        category="throughput",
        layer="L3",
        unit="count",
        kind="counter",
        help="累计全表/索引顺序扫描读取行数（handler_read_rnd_next）",
        db_types=MYSQL_ONLY,
        native=True,
        note="比 Select_scan 更能反映代价：它数的是**行**不是次数，"
             "一次大表全扫能让它涨几千万",
    ),
    MetricSpec(
        name="dbm_mysql_com_select_total",
        category="throughput",
        layer="L3",
        unit="count",
        kind="counter",
        help="累计 Com_select 次数",
        db_types=MYSQL_ONLY,
        native=True,
        note="与 dbm_queries_read_total 同源，保留原生名是为了和官方文档、"
             "DBA 的既有报表对得上",
    ),
    MetricSpec(
        name="dbm_mysql_com_insert_total",
        category="throughput",
        layer="L3",
        unit="count",
        kind="counter",
        help="累计 Com_insert 次数",
        db_types=MYSQL_ONLY,
        native=True,
        note="含 INSERT ... ON DUPLICATE KEY UPDATE（这类语句同时会算一次 update）",
    ),
    MetricSpec(
        name="dbm_mysql_com_update_total",
        category="throughput",
        layer="L3",
        unit="count",
        kind="counter",
        help="累计 Com_update 次数",
        db_types=MYSQL_ONLY,
        native=True,
    ),
    MetricSpec(
        name="dbm_mysql_com_delete_total",
        category="throughput",
        layer="L3",
        unit="count",
        kind="counter",
        help="累计 Com_delete 次数",
        db_types=MYSQL_ONLY,
        native=True,
        note="DELETE 次数突增常与「归档任务跑偏」或「业务逻辑误删」同时出现",
    ),
    MetricSpec(
        name="dbm_mysql_table_locks_waited_total",
        category="lock",
        layer="L2",
        unit="count",
        kind="counter",
        help="累计表锁等待次数",
        db_types=MYSQL_ONLY,
        native=True,
        note="MyISAM / MEMORY 引擎的表级锁；InnoDB 表上出现说明有 LOCK TABLES 或 DDL 在跑",
    ),
    MetricSpec(
        name="dbm_mysql_open_files",
        category="capacity",
        layer="L2",
        unit="count",
        kind="gauge",
        help="当前打开的文件描述符数",
        db_types=MYSQL_ONLY,
        native=True,
        note="贴近 open_files_limit 时新连接会失败，但错误信息是「Too many open files」，"
             "很容易被误判成连接数问题",
    ),
    MetricSpec(
        name="dbm_mysql_innodb_history_list_length",
        category="transaction",
        layer="L3",
        unit="count",
        kind="gauge",
        help="InnoDB history list 长度（未 purge 的 undo 版本数）",
        db_types=MYSQL_ONLY,
        native=True,
        note="持续增长 = 有长事务/未提交事务卡住 purge，undo 表空间会一直涨；"
             "单纯加 purge 线程治不了根因",
    ),
)
