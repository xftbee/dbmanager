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
    # ── MGR（组复制）──
    # 为什么单独一组而不是复用 dbm_repl_thread_up / dbm_replication_delay_seconds：
    # MGR 节点上 `SHOW REPLICA STATUS` 返回空集，传统主从口径完全采不到东西，
    # 而 MGR 真正的健康信号（成员状态、多数派、认证队列）在另一套视图里。
    # 两套口径混用会让「复制正常」与「没有数据」无法区分。
    MetricSpec(
        name="dbm_mysql_mgr_is_member",
        category="replication",
        layer="L2",
        unit="bool",
        kind="gauge",
        help="本节点是否以 ONLINE 状态处于组内（1/0）",
        db_types=MYSQL_ONLY,
        native=True,
        note="0 有两种含义：被踢出组（RECOVERING/ERROR/UNREACHABLE）或组复制根本没启动。"
             "配合 dbm_mysql_super_read_only 才能分出危险的那一种 —— 不在组内却仍可写",
    ),
    MetricSpec(
        name="dbm_mysql_mgr_members_online",
        category="replication",
        layer="L2",
        unit="count",
        kind="gauge",
        help="当前视图内处于 ONLINE 状态的成员数",
        db_types=MYSQL_ONLY,
        native=True,
        note="3 节点组降到 1 说明已失去多数派；降 2 虽然还能写但已无冗余",
    ),
    MetricSpec(
        name="dbm_mysql_mgr_view_size",
        category="replication",
        layer="L2",
        unit="count",
        kind="gauge",
        help="当前视图内的成员总数（含 RECOVERING/UNREACHABLE 等非 ONLINE 成员）",
        db_types=MYSQL_ONLY,
        native=True,
        note="与 members_online 的差值即「在视图里但没起来」的成员数。"
             "UNREACHABLE 的成员会一直占着坑，导致它自己无法 rejoin（旧 incarnation 未清理）",
    ),
    MetricSpec(
        name="dbm_mysql_mgr_majority_ok",
        category="replication",
        layer="L2",
        unit="bool",
        kind="gauge",
        help="是否达到多数派（ONLINE 成员数 >= floor(视图成员数/2)+1）",
        db_types=MYSQL_ONLY,
        native=True,
        note="0 = MGR 已冻结全部写入（block all updates）。这是组复制最致命的状态，"
             "比复制延迟严重一个数量级：延迟只是变慢，这里是完全写不进去",
    ),
    MetricSpec(
        name="dbm_mysql_mgr_member_up",
        category="replication",
        layer="L2",
        unit="bool",
        kind="gauge",
        help="按成员维度标记是否 ONLINE（标签 member / role）",
        db_types=MYSQL_ONLY,
        native=True,
        note="谁能从视图里看见谁取决于节点自身视角，所以同一时刻各节点输出的 series 可能不同；"
             "跨节点对比时以 primary 的为准",
    ),
    MetricSpec(
        name="dbm_mysql_mgr_queue_transactions",
        category="replication",
        layer="L2",
        unit="count",
        kind="gauge",
        help="本地认证队列中待处理的事务数",
        db_types=MYSQL_ONLY,
        native=True,
        note="持续 >0 说明本节点认证跟不上，通常是 CPU 饱和或大事务；"
             "flow_control 会因此反压 primary，表现为业务写入变慢而不是报错",
    ),
    MetricSpec(
        name="dbm_mysql_mgr_applier_queue",
        category="replication",
        layer="L2",
        unit="count",
        kind="gauge",
        help="已认证待 apply 的远程事务数",
        db_types=MYSQL_ONLY,
        native=True,
        note="这是 MGR 里最接近「复制延迟」的信号 —— MGR 没有 Seconds_Behind_Source",
    ),
    MetricSpec(
        name="dbm_mysql_mgr_conflicts_total",
        category="replication",
        layer="L2",
        unit="count",
        kind="counter",
        help="累计认证冲突数",
        db_types=MYSQL_ONLY,
        native=True,
        note="单主模式正常应为 0；非 0 说明有节点在组外写入了数据后又加入，"
             "或发生了主角色切换期间的双写",
    ),
    MetricSpec(
        name="dbm_mysql_mgr_local_rollback_total",
        category="replication",
        layer="L2",
        unit="count",
        kind="counter",
        help="累计因认证冲突被本地回滚的事务数",
        db_types=MYSQL_ONLY,
        native=True,
        note="COUNT_TRANSACTIONS_LOCAL_ROLLBACK。与 conflicts_total 一起看能区分"
             "「本节点是牺牲品」还是「冲突发生在别处」",
    ),
    MetricSpec(
        name="dbm_mysql_mgr_view_id",
        category="replication",
        layer="L2",
        unit="count",
        kind="gauge",
        help="当前组视图号",
        db_types=MYSQL_ONLY,
        native=True,
        note="视图号单调递增。频繁跳变说明成员反复进出；"
             "长期不变而成员数在变，说明视图没有收敛（GCS 层卡住）",
    ),
    MetricSpec(
        name="dbm_mysql_super_read_only",
        category="availability",
        layer="L2",
        unit="bool",
        kind="gauge",
        help="super_read_only 是否开启（1/0）",
        db_types=MYSQL_ONLY,
        native=True,
        note="MGR 单主模式下 secondary 会被自动置 1。若某节点 super_read_only=0 且不在组内，"
             "说明它脱离了集群却仍然可写 —— 写入的数据永远进不了组，是最危险的分叉来源",
    ),
)
