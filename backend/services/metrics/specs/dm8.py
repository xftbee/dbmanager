"""达梦 DM8 原生层指标（M6）

DM8 的采集是「Oracle 兼容视图 + 中文装机习惯」的组合
-----------------------------------------------------
DM8 提供了大量 Oracle 兼容的动态视图（`V$INSTANCE` / `V$SESSION` / `V$SYSSTAT` /
`V$LOCK` / `DBA_DATA_FILES` / `DBA_FREE_SPACE`），所以它的标准层指标大半直接从
Oracle 那一套口径搬过来：`V$SYSSTAT` 的累计计数器差分、`DBA_DATA_FILES` 算容量。

但有三处与 Oracle 不同，代码里必须分开处理：

1. **默认 schema 是 `SYSDBA`，不是 `SYS`**。`ALL_TABLES.OWNER` 里业务表在
   建库用户下；而 `V$` 视图需要 `DBA` 角色或 `SYSDBA`。用普通用户连上来时
   大部分 `V$` 视图会报「无权访问」，此时只输出能从 `SYSOBJECTS` /
   `ALL_TABLES` 拿到的部分，不要让整轮采集失败。
2. **`V$DM_INI` 才是参数表**。Oracle 用 `V$PARAMETER`，DM8 的参数在
   `V$DM_INI`（`PARA_NAME` / `PARA_VALUE`），`V$PARAMETER` 是兼容视图但不保证
   每个版本都有。所以参数读取按 `V$DM_INI` → `V$PARAMETER` 顺序降级。
3. **`SP_SET_PARA_VALUE` 改的参数需要重启**。监控侧只读，不涉及这一点，
   但「为什么 MAX_SESSIONS 改了没生效」在巡检报告里要能指出来。

关于「主备延迟」为什么留空
--------------------------
DM8 的数据守护（DM Data Watch）延迟在 `V$RAPPLY_STAT` / `V$ARCH_STATUS` 里，
不同主备模式（实时/异步、RAFT）字段差异大，且本机没有 DM8 环境可核对。
**宁可不采，也不猜一条 SQL**：猜错的表现是每 15 秒一次报错被吞掉，
页面上那根线永远空白，而没人知道它坏了。这一项进 `KNOWN_GAPS`，
在目录里显示为「本版尚未实现」，等有真机再补。

命名约定：`dbm_dm_<语义>`，`native=True`，只支持 dm8。
"""
from services.metrics.spec import MetricSpec

#: 表空间使用率告警参考（与告警模板阈值对齐）
TABLESPACE_WARN = 80.0

DM8_METRICS = (
    MetricSpec(
        name="dbm_dm_instance_ok",
        category="availability",
        layer="L2",
        unit="bool",
        kind="gauge",
        help="实例是否处于 OPEN 状态（V$INSTANCE.STATUS$ = 'OPEN' → 1）",
        db_types=("dm8",),
        native=True,
        note="与 dbm_up 不同：dbm_up 只证明「端口通、能执行 SQL」，"
             "而实例可能停在 MOUNT 状态（归档恢复未完成），此时能连上但不能读写业务表。"
             "列名带 `$`：DM8 的 V$INSTANCE 用 STATUS$，照 Oracle 写 STATUS 会整条 SQL 失败",
    ),
    MetricSpec(
        name="dbm_dm_arch_mode_on",
        category="availability",
        layer="L2",
        unit="bool",
        kind="gauge",
        help="是否开启归档模式（1=归档）",
        db_types=("dm8",),
        native=True,
        note="达梦默认**不开启**归档。没开归档 = 不能做时间点恢复、不能搭实时主备、"
             "不能在线备份 —— 这是国产化项目验收最容易被漏掉的一项，"
             "很多实例上线半年后才发现备份不可用",
    ),
    MetricSpec(
        name="dbm_dm_tablespace_max_used_pct",
        category="capacity",
        layer="L2",
        unit="%",
        kind="gauge",
        help="最满表空间的使用率（DBA_DATA_FILES 与 DBA_FREE_SPACE 折算）",
        db_types=("dm8",),
        native=True,
        derived=True,
        note=f"取所有表空间中的最大值而不是平均值：一个表空间满了就会「写入失败」，"
             f"被其他空闲表空间平均掉就永远发现不了。超过 {TABLESPACE_WARN}% 应扩容"
             "（DM 的数据文件可 `ALTER TABLESPACE ... ADD DATAFILE` 在线加）",
    ),
    MetricSpec(
        name="dbm_dm_session_waiting",
        category="lock",
        layer="L2",
        unit="count",
        kind="gauge",
        help="处于等待状态的会话数（V$SESSION.STATE = 'WAITING'）",
        db_types=("dm8",),
        native=True,
        note="DM 的等待包含锁等待、IO 等待、网络等待。单独看它不如看 "
             "dbm_lock_waits_current（V$LOCK 的被阻塞数）精确，"
             "但 V$LOCK 在权限不足时读不到，这一项作为兜底信号",
    ),
)

#: 本版明确未实现的语义适用指标。由 `coverage()['missing']` 返回，
#: 回归断言两者逐项相等（补上或偷偷少一项都要变红）
KNOWN_GAPS = ("dbm_replication_delay_seconds",)

__all__ = ["DM8_METRICS", "KNOWN_GAPS", "TABLESPACE_WARN"]
