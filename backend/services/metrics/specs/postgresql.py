"""PostgreSQL 原生层指标（M3）

放这里的只有**其他库没有对应物**的信号。凡是能跨库比较的概念（连接数、TPS、
缓存命中率、主备延迟）都放 `canonical.py` 的标准层，前端与告警只依赖标准名。

为什么 PG 的原生层比 MySQL 更值得建
-----------------------------------
PG 有两个 MySQL 完全没有的失效模式，且都不会体现在「慢查询 / 连接数」上：

1. **事务 ID 回卷（xid wraparound）**。PG 用 32 位事务 ID，累计 20 亿次写事务后
   必须 VACUUM FREEZE，否则数据库**直接停止接受写入**（不是变慢，是拒绝服务）。
   云上叫「事务ID年龄」，是 PG 最必须盯的单一指标。
2. **空闲事务（idle in transaction）**。会话开了事务却挂在那里，会长期持有
   snapshot，直接阻塞 autovacuum 回收死元组 → 表膨胀 → 磁盘涨。MySQL 的
   `SHOW PROCESSLIST` 里没有等价状态。

所以 `dbm_pg_xid_age` / `dbm_pg_idle_in_transaction` 不是「锦上添花的细节」，
它们是 PG 运维的第一类指标。

命名约定：`dbm_pg_<语义>`。`native=True` 表示不进标准层、不参与跨库对比，
但**参与**健康分与告警（值本身是可判定的）。
"""
from services.metrics.spec import MetricSpec

#: 阈值参考（写进 note 方便告警规则与文档对齐）
XID_WARN = 1_000_000_000      # 10 亿：约剩一半，必须开始安排 freeze
XID_CRIT = 1_500_000_000      # 15 亿：再不动就要停库

POSTGRESQL_METRICS = (
    MetricSpec(
        name="dbm_pg_xid_age",
        category="transaction",
        layer="L3",
        unit="count",
        kind="gauge",
        help="最老数据库的事务 ID 年龄（已消耗的 xid 数量）",
        db_types=("postgresql",),
        native=True,
        cloud_name="事务ID年龄",
        note=f"取 max(age(datfrozenxid))。超过 {XID_WARN:,} 必须安排 VACUUM FREEZE，"
             f"接近 {XID_CRIT:,} 会拒绝写入（不是变慢，是停库）。"
             "PG 最容易致命的单一指标，MySQL 无此概念",
    ),
    MetricSpec(
        name="dbm_pg_idle_in_transaction",
        category="lock",
        layer="L2",
        unit="count",
        kind="gauge",
        help="处于 idle in transaction 状态的会话数",
        db_types=("postgresql",),
        native=True,
        cloud_name="空闲事务数",
        note="会话开了事务却挂起，长期持有 snapshot，阻塞 autovacuum 回收死元组，"
             "是 PG 表膨胀与磁盘暴涨的常见根因。连接池未正确 commit/rollback 时高发",
    ),
    MetricSpec(
        name="dbm_pg_long_transactions",
        category="transaction",
        layer="L2",
        unit="count",
        kind="gauge",
        help="运行超过 5 分钟的事务数",
        db_types=("postgresql",),
        native=True,
        cloud_name="长事务数",
        note="长事务同样持有 snapshot。DDL 被它阻塞时会表现为「ALTER TABLE 卡住」，"
             "实际是排队等锁",
    ),
    MetricSpec(
        name="dbm_pg_wal_bytes_total",
        category="transaction",
        layer="L3",
        unit="bytes",
        kind="counter",
        help="累计 WAL 生成字节数",
        db_types=("postgresql",),
        native=True,
        cloud_name="WAL日志生成量",
        note="PG14+ 取 pg_stat_wal.wal_bytes。突增通常意味着大批量写入或 autovacuum 全表扫描，"
             "配合 dbm_pg_long_transactions 可定位；PG13 及以下不输出",
    ),
    MetricSpec(
        name="dbm_pg_temp_bytes_total",
        category="capacity",
        layer="L3",
        unit="bytes",
        kind="counter",
        help="累计临时文件写入字节数",
        db_types=("postgresql",),
        native=True,
        cloud_name="临时文件大小",
        note="pg_stat_database.temp_bytes。持续增长说明 work_mem 不足导致排序/哈希落盘 —— "
             "这是磁盘打满的常见原因，且不会体现在慢查询日志里",
    ),
    MetricSpec(
        name="dbm_pg_index_hit_ratio",
        category="cache",
        layer="L3",
        unit="ratio",
        kind="gauge",
        help="索引缓存命中率（idx_blks_hit /(hit+read)）",
        db_types=("postgresql",),
        native=True,
        derived=True,
        cloud_name="索引缓存命中率",
        note="与表缓存命中率分开看：索引命中率骤降通常是新增索引未被缓存预热，"
             "或 shared_buffers 相对索引集太小",
    ),
    MetricSpec(
        name="dbm_pg_repl_lag_bytes",
        category="replication",
        layer="L3",
        unit="bytes",
        kind="gauge",
        help="备库/下游落后主库的 WAL 字节数",
        db_types=("postgresql",),
        native=True,
        cloud_name="复制延迟（字节）",
        note="比「延迟秒数」更准确：秒数是采样瞬时值，字节差能反映真实积压；"
             "无复制关系时不输出。从备库视角取 receive 与 replay 的差",
    ),
)

__all__ = ["POSTGRESQL_METRICS", "XID_WARN", "XID_CRIT"]
