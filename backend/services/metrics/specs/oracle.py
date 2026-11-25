"""Oracle 原生层指标（M5）

为什么 Oracle 必须有原生层，而不是把一切塞进标准层
--------------------------------------------------
Oracle 有两个概念在其他库里**根本没有对应物**：

1. **DB Time / AAS（Average Active Sessions）**。Oracle 把「数据库到底有多忙」
   定义为 `DB Time`（所有前台会话消耗的时间总和），除以经过时间就是 AAS。
   AAS = 4 意味着「平均有 4 个会话在干活」，可以直接和 CPU 核数比 ——
   CPU 8 核而 AAS 长期 > 8 就说明在排队。MySQL/PG 都没有这个口径，
   硬映射到「活跃连接数」会失真：活跃连接可能都在等锁，一秒活都没干。
2. **SGA / PGA 双层内存**。Oracle 的内存分成共享池（SGA）与进程私有（PGA），
   两者调优方向相反（SGA 不足 → 硬解析飙升；PGA 不足 → 排序落盘）。
   MySQL 只有一个 buffer pool，PG 只有 shared_buffers + work_mem，都不成对。

所以 `dbm_ora_aas` / `dbm_ora_sga_bytes` / `dbm_ora_pga_allocated_bytes` 是本层核心。

与标准层的关系
--------------
本层只放「Oracle 独有语义」；凡是能诚实折算成标准指标的（连接数、TPS、
命中率、锁等待、表空间、DataGuard 延迟）都**不放这里**，一律写进 adapter 的
标准层映射，让前端与告警不用记两套名字。重复声明会导致同一个量出现两个名字，
告警模板与健康分各自引用其中一个 —— 这是 M1 在 StarRocks 上踩过的坑。

命名约定：`dbm_ora_<语义>`，`native=True`，只支持 oracle。
"""
from services.metrics.spec import MetricSpec

#: 表空间使用率告警参考（与 alert_rule_templates 的 Oracle 模板阈值对齐）
TABLESPACE_WARN = 80.0
TABLESPACE_CRIT = 90.0
#: open_cursors / processes 使用率告警参考
CURSOR_WARN = 80.0
PROCESS_WARN = 85.0

ORACLE_METRICS = (
    # ── 可用性 ──────────────────────────────────────────────────────────
    MetricSpec(
        name="dbm_ora_instance_open",
        category="availability",
        layer="L0",
        unit="bool",
        kind="gauge",
        help="实例是否处于 OPEN 状态（1=可读写，0=未打开）",
        db_types=("oracle",),
        native=True,
        note="V$INSTANCE.STATUS='OPEN' 为 1。**MOUNTED/STARTED 也算 0**：此时实例进程活着、"
             "监听也通，但任何业务 SQL 都会 ORA-01034 —— 只看端口通不通会误判为「实例正常」。"
             "12c+ 还有 READ ONLY 的 PDB，那种情况业务 SQL 能跑、写入会失败，"
             "需结合 dbm_ora_outstanding_alerts 判断",
    ),
    # ── 连接与会话 ──────────────────────────────────────────────────────
    MetricSpec(
        name="dbm_ora_open_cursors_used_pct",
        category="connection",
        layer="L2",
        unit="%",
        kind="gauge",
        help="游标（open cursors）使用率",
        db_types=("oracle",),
        native=True,
        derived=True,
        cloud_name="游标使用率",
        note=f"V$SYSSTAT 'opened cursors current' / open_cursors 参数。超过 {CURSOR_WARN}% 后"
             "应用会开始收 ORA-01000（maximum open cursors exceeded），"
             "典型原因是连接池复用但代码没关游标；调大参数只是把问题推后",
    ),
    MetricSpec(
        name="dbm_ora_process_usage_pct",
        category="connection",
        layer="L2",
        unit="%",
        kind="gauge",
        help="进程数使用率（processes 参数）",
        db_types=("oracle",),
        native=True,
        derived=True,
        cloud_name="进程使用率",
        note=f"V$RESOURCE_LIMIT 的 PROCESSES current/max。Oracle 是**多进程**模型，"
             f"每个会话至少一个服务进程；超过 {PROCESS_WARN}% 后新建连接直接 ORA-00020，"
             "此时不是「慢」而是「连不上」，且已有连接不受影响，监控图上看不到任何抖动",
    ),
    # ── 锁与并发 ────────────────────────────────────────────────────────
    MetricSpec(
        name="dbm_ora_blocked_sessions",
        category="lock",
        layer="L3",
        unit="count",
        kind="gauge",
        help="正在被阻塞的会话数",
        db_types=("oracle",),
        native=True,
        cloud_name="阻塞会话数",
        note="V$SESSION 中 blocking_session 非空的会话数。与标准层 dbm_lock_waits_current 同源，"
             "区别是这里只数「有人在等」的会话（不含等待资源的空闲会话）；"
             "两者一起看能区分「锁竞争」与「锁排队已经形成链」",
    ),
    MetricSpec(
        name="dbm_ora_max_block_seconds",
        category="lock",
        layer="L3",
        unit="s",
        kind="gauge",
        help="最长阻塞时长（秒）",
        db_types=("oracle",),
        native=True,
        cloud_name="最长阻塞时长",
        note="被阻塞会话里 seconds_in_wait 的最大值。数量（blocked_sessions）大但时长短是"
             "「热点行竞争」，数量小但时长持续增长是「有人持锁不放手」—— 后者必须立刻找人，"
             "否则会连锁拖垮连接池",
    ),
    # ── 吞吐与解析 ──────────────────────────────────────────────────────
    MetricSpec(
        name="dbm_ora_hard_parse_ratio",
        category="throughput",
        layer="L2",
        unit="ratio",
        kind="gauge",
        help="硬解析占比（0-1）",
        db_types=("oracle",),
        native=True,
        derived=True,
        cloud_name="硬解析比例",
        note="'parse count (hard)' / 'parse count (total)'。硬解析要在共享池里做语法分析与"
             "执行计划生成，还持有 library cache latch；占比长期 > 0.1 说明应用没绑变量或"
             "SQL 文本带常量，表现为 CPU 高、共享池碎片化、并发上不去",
    ),
    MetricSpec(
        name="dbm_ora_redo_bytes_total",
        category="transaction",
        layer="L3",
        unit="bytes",
        kind="counter",
        help="累计生成的 Redo 字节数",
        db_types=("oracle",),
        native=True,
        cloud_name="Redo生成量",
        note="V$SYSSTAT 'redo size'。redo 生成速率直接决定归档量与 DataGuard 带宽；"
             "突增往往来自大批量 DML 或索引维护。注意它是**累计值**，重启实例会归零，"
             "下游用 rate() 并接受一次断点",
    ),
    MetricSpec(
        name="dbm_ora_aas",
        category="latency",
        layer="L1",
        unit="count",
        kind="gauge",
        help="平均活跃会话数（AAS，DB Time / 经过时间）",
        db_types=("oracle",),
        native=True,
        cloud_name="平均活跃会话数",
        note="取 V$SYSMETRIC 的 'Average Active Sessions'（60 秒分组）。**这是 Oracle 最核心的"
             "容量指标**：AAS 与 CPU 核数直接可比，AAS 明显大于核数即为排队。"
             "它和「活跃会话数」不是一回事 —— 后者含在等锁/等 IO 却未产生 DB Time 的会话",
    ),
    MetricSpec(
        name="dbm_ora_db_cpu_pct",
        category="resource",
        layer="L2",
        unit="%",
        kind="gauge",
        help="数据库 CPU 时间占 DB Time 的比例（%）",
        db_types=("oracle",),
        native=True,
        derived=True,
        cloud_name="数据库CPU占比",
        note="V$SYSMETRIC 的 'Database CPU Time Ratio'。这个比例高说明瓶颈在计算（CPU 密集 SQL），"
             "低说明时间花在等待（IO / 锁 / 网络）。它回答的是「该优化 SQL 还是该扩容」",
    ),
    # ── 内存 ────────────────────────────────────────────────────────────
    MetricSpec(
        name="dbm_ora_sga_bytes",
        category="resource",
        layer="L2",
        unit="bytes",
        kind="gauge",
        help="SGA 总大小（字节）",
        db_types=("oracle",),
        native=True,
        cloud_name="SGA大小",
        note="V$SGA 的 Total（或 V$SGASTAT 汇总）。SGA 含 buffer cache / shared pool / redo buffer，"
             "由 sga_target 或 memory_target 管理；与标准层 dbm_cache_used_bytes 的区别是"
             "后者只算 buffer cache 那一段",
    ),
    MetricSpec(
        name="dbm_ora_pga_allocated_bytes",
        category="resource",
        layer="L2",
        unit="bytes",
        kind="gauge",
        help="PGA 已分配内存（字节）",
        db_types=("oracle",),
        native=True,
        cloud_name="PGA分配内存",
        note="V$PGASTAT 的 'total PGA allocated'。PGA 是会话私有内存，排序/哈希连接都在这里；"
             "接近 pga_aggregate_limit 时会出现 ORA-04036，表现为「大查询突然全失败」",
    ),
    MetricSpec(
        name="dbm_ora_library_cache_hit_ratio",
        category="cache",
        layer="L2",
        unit="ratio",
        kind="gauge",
        help="Library Cache 命中率（0-1）",
        db_types=("oracle",),
        native=True,
        derived=True,
        cloud_name="共享池命中率",
        note="V$LIBRARYCACHE 的 gethits / gets。命中率低 + 硬解析高 → 共享池不足或没绑变量；"
             "它与 buffer cache 命中率是两件事，后者看的是数据块而不是 SQL 执行计划",
    ),
    # ── 事务与容量 ──────────────────────────────────────────────────────
    MetricSpec(
        name="dbm_ora_undo_used_pct",
        category="transaction",
        layer="L3",
        unit="%",
        kind="gauge",
        help="UNDO 表空间使用率",
        db_types=("oracle",),
        native=True,
        derived=True,
        cloud_name="UNDO使用率",
        note="UNDO 表空间（名字以 UNDO 开头）的 used_percent 取最大值。用满会导致"
             "ORA-30036（unable to extend segment in undo tablespace），"
             "长事务与大批量 DML 是主因；此时只读查询也开始报 ORA-01555",
    ),
    MetricSpec(
        name="dbm_ora_tablespace_max_used_pct",
        category="capacity",
        layer="L2",
        unit="%",
        kind="gauge",
        help="最满的表空间使用率（含 UNDO，不含 TEMP）",
        db_types=("oracle",),
        native=True,
        derived=True,
        cloud_name="表空间最大使用率",
        note=f"DBA_TABLESPACE_USAGE_METRICS 的 used_percent 取最大值（{TABLESPACE_WARN}% 预警 / "
             f"{TABLESPACE_CRIT}% 危险）。比标准层 dbm_disk_used_pct（全库合计）更能暴露"
             "「某一个表空间快满了」——合计 40% 而其中一个 95% 是常见形态",
    ),
    # ── 复制与高可用 ────────────────────────────────────────────────────
    MetricSpec(
        name="dbm_ora_dg_transport_lag_seconds",
        category="replication",
        layer="L3",
        unit="s",
        kind="gauge",
        help="DataGuard 日志传输延迟（秒）",
        db_types=("oracle",),
        native=True,
        cloud_name="日志传输延迟",
        note="V$DATAGUARD_STATS 的 'transport lag'。标准层 dbm_replication_delay_seconds 取的是"
             "apply lag（备库应用延迟），两者要分开看：transport 大说明网络/带宽不足，"
             "apply 大说明备库回放跟不上（CPU 或并行度不够）。非 DG 环境不输出",
    ),
    # ── 错误 ────────────────────────────────────────────────────────────
    MetricSpec(
        name="dbm_ora_invalid_objects",
        category="error",
        layer="L2",
        unit="count",
        kind="gauge",
        help="失效（INVALID）对象数量",
        db_types=("oracle",),
        native=True,
        cloud_name="失效对象数",
        note="DBA_OBJECTS 中 status='INVALID' 的对象数（排除 SYNONYM 与系统 schema）。"
             "DDL 或依赖变更后会出现，多数会在首次访问时自动重编译；"
             "持续不降的对象要人工编译，否则应用随机报 ORA-04063/04098",
    ),
    MetricSpec(
        name="dbm_ora_outstanding_alerts",
        category="error",
        layer="L2",
        unit="count",
        kind="gauge",
        help="未处理告警数量（DBA_OUTSTANDING_ALERTS）",
        db_types=("oracle",),
        native=True,
        cloud_name="告警数",
        note="Oracle 自身告警视图的记录数，含归档区满、快照过旧、表空间不足等。"
             "它比 `ORA-` 错误码更早暴露问题，是 Oracle 巡检的第一入口，"
             "但需要 SELECT_CATALOG_ROLE 权限（普通业务用户读不到，此时不输出）",
    ),
)

__all__ = [
    "ORACLE_METRICS",
    "TABLESPACE_WARN",
    "TABLESPACE_CRIT",
    "CURSOR_WARN",
    "PROCESS_WARN",
]
