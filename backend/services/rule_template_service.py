"""告警规则模板：按库类型的默认规则集

## 为什么需要模板

M2 开工时实测：`alert_rules` 表 0 条记录。规则评估器每 30 秒跑一轮，
每轮 `select(AlertRule).where(enabled)` 拿到空列表就 return —— 不报错、不打日志、
不告警。整条「采集 → 评估 → 通知」链路是通的，但因为没有规则，它什么都没做。

这不是 bug，是**缺内容**：阈值该配多少，只有懂这批实例的人知道。模板把这部分
经验固化下来：新实例接入后一键获得 18 条经过校准的 MySQL 规则，而不是让每个
使用者从零想「连接使用率该配 80 还是 90」。

## 阈值从哪来

- 与阿里云 RDS 的推荐告警值对齐（连接使用率 80/90、磁盘 70/90、复制延迟 30s）
- `for_seconds` 按指标噪声水平配：连接数、磁盘这类慢变量 300-600s；
  死锁、实例不可用这类确定性事件 0s（立即）
- 严重度分两档而不是三档：critical 只留给「现在就影响业务」的项
  （实例不可用、磁盘 90%、复制线程停摆），其余 warning。
  级别通胀会让值班人对所有告警一视同仁，等于没有分级。

## apply 语义

模板 → 实例规则的实例化，**只装该实例真正能出数的规则**：

    PG 实例应用 PG 模板时，`dbm_lock_waits_current` 那几条会被跳过，
    因为 PG adapter 还没实现（M3）。装进去的规则永远不会触发 ——
    它不会产生假告警，但会让人误以为「PG 锁等待已经在监控了」。

跳过项连同原因一起返回，前端展示「装了 6 条、跳过 8 条」比「装了 6 条」有用得多。
"""
import logging
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select

from models.alert import AlertRule, AlertRuleTemplate
from services.metrics import registry as metric_registry
from services.vm_client import TREND_METRICS

logger = logging.getLogger(__name__)

#: 平台层指标：任何库类型都有（exporter 直接产出），不依赖 adapter
_PLATFORM_SPECS = {
    "dbm_up",
    "dbm_scrape_duration_seconds",
    "dbm_exporter_errors_total",
}


def _t(
    name: str,
    metric: str,
    operator: str,
    threshold: float,
    *,
    for_seconds: int = 0,
    level: str = "warning",
    description: str = "",
) -> Dict[str, Any]:
    return {
        "name": name,
        "metric": metric,
        "operator": operator,
        "threshold": threshold,
        "for_seconds": for_seconds,
        "level": level,
        "description": description,
    }


#: 各库类型的默认规则集。
#:
#: MySQL 21 条全部落在 M1/MGR 已采集的指标上（唯一全绿的一套）。
#: PG / OB / Oracle 的库内指标要等 M3/M4/M5 的 adapter，这里先声明 ——
#: 它们是 roadmap 也是配置知识，apply 时会跳过并说明原因，不会装成死规则。
SEEDS: Dict[str, List[Dict[str, Any]]] = {
    "mysql": [
        _t("实例不可用", "up", "lt", 0.5, level="critical",
           description="dbm_up=0：连不上实例，或采集器自身故障"),
        _t("连接使用率偏高", "connection_usage_pct", "gt", 85, for_seconds=300,
           description="当前连接 / max_connections ≥ 85%，持续 5 分钟"),
        _t("连接使用率接近上限", "connection_usage_pct", "gt", 95, for_seconds=60,
           level="critical", description="连接池即将打满，新连接会被拒绝"),
        _t("活跃线程数偏高", "threads_running", "gt", 100, for_seconds=120,
           description="并发执行线程数持续偏高，通常伴随 CPU 或锁竞争"),
        _t("慢查询速率偏高", "slow_queries_rate", "gt", 0.1, for_seconds=300,
           description="约 6 条/分钟；Slow_queries 计数器差分"),
        _t("慢查询速率严重", "slow_queries_rate", "gt", 1, for_seconds=120,
           level="critical", description="约 60 条/分钟，业务响应明显受影响"),
        _t("慢 SQL 占比偏高", "slow_query_ratio", "gt", 5, for_seconds=600,
           description="慢查询 / 总查询 ≥ 5%；需 long_query_time 配置合理才可信"),
        _t("全表扫描过多", "full_scan_rate", "gt", 10, for_seconds=600, level="info",
           description="Select_scan 速率 ≥ 10 次/秒，通常意味着索引缺失"),
        _t("行锁等待", "lock_waits", "gt", 5, for_seconds=60,
           description="InnoDB 行锁当前等待数 ≥ 5"),
        _t("行锁等待风暴", "lock_waits", "gt", 20, for_seconds=0, level="critical",
           description="等待数 ≥ 20，事务链可能已经堵死"),
        _t("出现死锁", "deadlock_rate", "gt", 0.99, level="critical",
           description="近 5 分钟死锁次数 ≥ 1；单位是「次/5m」"),
        _t("缓冲池命中率下降", "buffer_pool_hit_ratio", "lt", 99, for_seconds=600,
           description="低于 99% 说明热点数据放不进内存，磁盘读放大"),
        _t("脏页占比偏高", "cache_dirty_pct", "gt", 80, for_seconds=600, level="info",
           description="脏页堆积，刷盘跟不上写入"),
        _t("磁盘使用率预警", "disk_used_pct", "gt", 70, for_seconds=600,
           description="数据目录所在磁盘 ≥ 70%"),
        _t("磁盘使用率危险", "disk_used_pct", "gt", 90, for_seconds=300, level="critical",
           description="≥ 90%：写入可能失败，需立即扩容或归档"),
        _t("主备延迟", "replication_delay", "gt", 30, for_seconds=120,
           description="Seconds_Behind_Master > 30s；主库无此 series"),
        _t("复制线程异常", "repl_thread", "lt", 1, for_seconds=60, level="critical",
           description="io 或 sql 线程任一停摆；主库无此 series"),
        _t("事务回滚率偏高", "rollback_ratio", "gt", 20, for_seconds=600,
           description="回滚 / 提交 ≥ 20%，通常是应用侧异常或锁冲突"),
        # ── MGR（组复制）──
        # 这三条只在真正输出 MGR series 的实例上会命中。普通 MySQL 不输出
        # dbm_mysql_mgr_*，规则装着也不会触发 —— 不会误报，但也意味着
        # 「装了这条规则」不等于「这个实例是 MGR」。要确认看监控页有没有 MGR 图。
        _t("MGR 失去多数派", "mgr_majority_ok", "lt", 0.5, level="critical",
           description="组内 ONLINE 成员数不足多数派，MGR 已冻结全部写入。"
                       "这是组复制最致命的状态：延迟只是慢，这里是完全写不进去。"
                       "需在存活节点上 force_members 收敛视图后逐个 rejoin"),
        _t("MGR 游离节点仍可写", "mgr_orphan_writable", "gt", 0.5, for_seconds=60,
           level="critical",
           description="该节点已不在组内，但 super_read_only=0 仍可写 —— "
                       "写入的数据永远进不了组，是分叉的直接来源。"
                       "exit_state_action=READ_ONLY 对「重启后插件未启动」这种情形不生效"),
        _t("MGR 认证队列积压", "mgr_queue_transactions", "gt", 100, for_seconds=300,
           description="本地认证队列持续 >100，说明认证跟不上。"
                       "flow_control 会反压 primary，表现为业务写入变慢而不是报错，"
                       "容易被误判成应用侧问题"),
    ],
    "postgresql": [
        _t("实例不可用", "up", "lt", 0.5, level="critical",
           description="dbm_up=0：连不上实例"),
        _t("主机 CPU 偏高", "host_cpu", "gt", 85, for_seconds=300,
           description="与采集器同机的实例才有此指标"),
        _t("主机 CPU 饱和", "host_cpu", "gt", 95, for_seconds=120, level="critical"),
        _t("主机内存偏高", "host_mem", "gt", 90, for_seconds=300),
        _t("主机 IO 等待偏高", "host_iowait", "gt", 20, for_seconds=300,
           description="iowait 高通常意味着 shared_buffers 不足或 checkpoint 压力"),
        _t("磁盘使用率预警", "host_disk_used", "gt", 70, for_seconds=600),
        _t("磁盘使用率危险", "host_disk_used", "gt", 90, for_seconds=300, level="critical"),
        _t("连接使用率偏高", "connection_usage_pct", "gt", 85, for_seconds=300,
           description="PG adapter 待接入（M3），当前会跳过"),
        _t("慢查询速率偏高", "slow_queries_rate", "gt", 0.1, for_seconds=300,
           description="PG adapter 待接入（M3）"),
        _t("行锁等待", "lock_waits", "gt", 5, for_seconds=60,
           description="PG adapter 待接入（M3）"),
        _t("缓冲命中率下降", "cache_hit_ratio", "lt", 99, for_seconds=600,
           description="shared_buffers 命中率；原指向 dbm_innodb_* 所以在 PG 上永远跳过"),
        _t("复制延迟", "replication_delay", "gt", 30, for_seconds=120,
           description="pg_stat_replication 推算，PG adapter 待接入（M3）"),
        _t("事务回滚率偏高", "rollback_ratio", "gt", 20, for_seconds=600,
           description="PG adapter 待接入（M3）"),
        _t("出现死锁", "deadlock_rate", "gt", 0.99, level="critical",
           description="pg_stat_database.deadlocks，adapter 待接入（M3）"),
    ],
    # OceanBase：M4 起有独立 adapter，所以除了「MySQL 兼容层语义成立」的通用规则，
    # 还装上了 OB 真正会出事的那几项（MemStore 冻结、无主日志流、合并卡住、
    # observer 掉线）。这四项的共同点是**不会体现在连接数/慢查询上**，
    # 没有专属指标时只能靠人盯着，装成规则才有意义。
    "oceanbase": [
        _t("实例不可用", "up", "lt", 0.5, level="critical"),
        _t("主机 CPU 偏高", "host_cpu", "gt", 85, for_seconds=300),
        _t("主机内存偏高", "host_mem", "gt", 90, for_seconds=300),
        _t("磁盘使用率预警", "host_disk_used", "gt", 70, for_seconds=600),
        _t("磁盘使用率危险", "host_disk_used", "gt", 90, for_seconds=300, level="critical"),
        _t("连接使用率偏高", "connection_usage_pct", "gt", 85, for_seconds=300,
           description="实例级连接数 / max_connections；租户维度需 GV$OB_PROCESSLIST（未采）"),
        _t("活跃线程数偏高", "threads_running", "gt", 100, for_seconds=120),
        _t("慢查询速率偏高", "slow_queries_rate", "gt", 0.1, for_seconds=300,
           description="Slow_queries 计数器差分；租户维度的 queue_time 见「SQL 排队时间」"),
        _t("行锁等待", "lock_waits", "gt", 5, for_seconds=60,
           description="V$OB_LOCKS 中 block=1 的会话数"),
        _t("事务回滚率偏高", "rollback_ratio", "gt", 20, for_seconds=600),
        _t("MemStore 使用率偏高", "ob_memstore_pct", "gt", 70, for_seconds=300,
           description="超过 70% 开始频繁转储，写入延迟会被放大"),
        _t("MemStore 接近冻结", "ob_memstore_pct", "gt", 85, for_seconds=0, level="critical",
           description="85% 以上会冻结写入：SQL 全超时但 CPU/连接数正常，需立刻扩容或限流"),
        _t("日志流无 LEADER", "ob_ls_no_leader", "gt", 0.5, for_seconds=0, level="critical",
           description="无主 LS 上的分区直接不可写（部分业务报错、部分正常），不会变慢而是直接失败"),
        _t("合并未完成", "ob_compaction_pending", "gt", 0, for_seconds=1800,
           description="合并是回收多版本的唯一途径，长时间未完成会让磁盘只增不减"),
        _t("observer 非 ACTIVE", "ob_server_down", "gt", 0.5, for_seconds=0, level="critical",
           description="多副本下服务可能仍可用，但已失去冗余，再挂一个节点就会丢数据"),
        _t("SQL 排队时间偏高", "ob_queue_time", "gt", 100, for_seconds=300,
           description="排队涨而执行不涨说明租户 CPU/线程配额被打满，加索引无用"),
        _t("SQL 错误率偏高", "ob_sql_error_ratio", "gt", 5, for_seconds=300,
           description="ret_code<>0 占比 ≥ 5%；含超时（-4012/-4013）与队列满（-4040）"),
    ],
    # Oracle：M5 起有独立 adapter（21 项标准 + 17 项原生），模板里每条都能出数。
    # 选的规则以「Oracle 实际会死人」的形态为准，不是把 MySQL 那套照搬：
    #   - 进程数 / 游标打满：报错是 ORA-00020 / ORA-01000，此时不是慢而是连不上
    #   - AAS 超过核数：排队已经形成，与「活跃会话数」不是一回事
    #   - 单表空间打满：全库合计 40% 而某个表空间 95% 是常见形态，看合计会漏
    #   - 最长阻塞时长：量少但时长涨 = 有人持锁不放手，必须立刻定位
    "oracle": [
        _t("实例不可用", "up", "lt", 0.5, level="critical",
           description="dbm_up=0：连不上实例，或采集器自身故障"),
        _t("实例未 OPEN", "ora_instance_open", "lt", 0.5, level="critical",
           description="MOUNTED/STARTED：进程活着、监听通，但业务 SQL 全报 ORA-01034"),
        _t("主机 CPU 偏高", "host_cpu", "gt", 85, for_seconds=300,
           description="与采集器同机的实例才有此指标"),
        _t("主机 CPU 饱和", "host_cpu", "gt", 95, for_seconds=120, level="critical"),
        _t("主机内存偏高", "host_mem", "gt", 90, for_seconds=300),
        _t("主机 IO 等待偏高", "host_iowait", "gt", 20, for_seconds=300),
        _t("磁盘使用率预警", "host_disk_used", "gt", 70, for_seconds=600),
        _t("磁盘使用率危险", "host_disk_used", "gt", 90, for_seconds=300, level="critical"),
        _t("会话使用率偏高", "connection_usage_pct", "gt", 85, for_seconds=300,
           description="V$RESOURCE_LIMIT.sessions 当前值 / 上限"),
        _t("会话使用率接近上限", "connection_usage_pct", "gt", 95, for_seconds=60,
           level="critical", description="即将 ORA-00020，新连接会被直接拒绝"),
        _t("进程数使用率偏高", "ora_process_pct", "gt", 85, for_seconds=300,
           description="Oracle 是多进程模型，打满后新建连接失败但已有连接不受影响"),
        _t("游标使用率偏高", "ora_open_cursors", "gt", 80, for_seconds=300,
           description="超过后应用开始收 ORA-01000；典型原因是连接池复用但代码没关游标"),
        _t("活跃会话数超核数", "ora_aas", "gt", 8, for_seconds=600,
           description="AAS 即 DB Time/经过时间，超过本机 CPU 核数说明在排队；"
                       "阈值 8 是示例，请按实际核数调整"),
        _t("数据库 CPU 占比过高", "ora_db_cpu_pct", "gt", 90, for_seconds=600, level="info",
           description="CPU 时间占 DB Time ≥ 90%：瓶颈在计算，优化方向是 SQL 而不是扩容"),
        _t("硬解析占比偏高", "ora_hard_parse", "gt", 10, for_seconds=900,
           description="长期 > 10% 说明应用没绑变量：CPU 高、共享池碎片化、并发上不去"),
        _t("阻塞会话数偏高", "ora_blocked", "gt", 5, for_seconds=120,
           description="V$SESSION.blocking_session 非空的会话数 ≥ 5"),
        _t("阻塞时长过长", "ora_max_block", "gt", 60, for_seconds=60, level="critical",
           description="有会话被阻塞超过 60 秒：多半是有人持锁不放手，会连锁拖垮连接池"),
        _t("Library Cache 命中率下降", "ora_library_hit", "lt", 95, for_seconds=900,
           description="低于 95% 且硬解析高 → 共享池不足或没绑变量"),
        _t("Buffer Cache 命中率下降", "cache_hit_ratio", "lt", 95, for_seconds=600,
           description="低于 95% 说明热点数据放不进内存，物理读放大"),
        _t("表空间使用率预警", "ora_tablespace_max", "gt", 80, for_seconds=600,
           description="最满的表空间 ≥ 80%；看最大值而不是全库合计，否则会漏掉单个撑满的表空间"),
        _t("表空间使用率危险", "ora_tablespace_max", "gt", 90, for_seconds=300,
           level="critical", description="≥ 90%：ORA-01653/01654 就在眼前，需立即扩容"),
        _t("UNDO 表空间告急", "ora_undo", "gt", 85, for_seconds=600, level="critical",
           description="用满会 ORA-30036；随后只读查询也开始报 ORA-01555"),
        _t("Redo 生成速率异常", "ora_redo_rate", "gt", 50, for_seconds=600, level="info",
           description="≥ 50MB/s：归档量与 DataGuard 带宽都会吃紧，多来自批量 DML"),
        _t("DataGuard 应用延迟", "replication_delay", "gt", 30, for_seconds=120,
           description="apply lag：备库回放跟不上（CPU 或并行度不足）；非 DG 环境无此指标"),
        _t("DataGuard 传输延迟", "ora_dg_transport", "gt", 30, for_seconds=120,
           description="transport lag：网络或带宽不足，与 apply lag 要分开判断"),
        _t("事务回滚率偏高", "rollback_ratio", "gt", 20, for_seconds=600,
           description="回滚 / 提交 ≥ 20%，通常是应用侧异常或锁冲突"),
        _t("出现死锁", "deadlock_rate", "gt", 0.99, level="critical",
           description="enqueue deadlocks 近 5 分钟增量 ≥ 1；单位是「次/5m」"),
        _t("失效对象增多", "ora_invalid_objects", "gt", 20, for_seconds=3600, level="info",
           description="长期不降的 INVALID 对象要人工编译，否则应用随机报 ORA-04063/04098"),
        _t("Oracle 自身存在未处理告警", "ora_alerts", "gt", 0, for_seconds=300,
           description="DBA_OUTSTANDING_ALERTS 非空：归档区满/快照过旧/表空间不足都会在这里"),
    ],
    # ── M6：MongoDB ──────────────────────────────────────────────
    # 只放「已采集 + 语义成立」的项。MongoDB 没有连接上限、没有 InnoDB，
    # 所以不复制 MySQL 那套连接使用率/缓冲池规则 —— 装进去也永远不会触发。
    "mongodb": [
        _t("实例不可用", "up", "lt", 0.5, level="critical",
           description="dbm_up=0：连不上实例，或采集器自身故障"),
        _t("主机 CPU 偏高", "host_cpu", "gt", 85, for_seconds=300,
           description="与采集器同机的实例才有此指标"),
        _t("主机内存偏高", "host_mem", "gt", 90, for_seconds=300),
        _t("主机 IO 等待偏高", "host_iowait", "gt", 20, for_seconds=300),
        _t("磁盘使用率预警", "host_disk_used", "gt", 70, for_seconds=600),
        _t("磁盘使用率危险", "host_disk_used", "gt", 90, for_seconds=300, level="critical"),
        _t("WiredTiger 缓存压力", "mongo_wt_cache_pct", "gt", 85, for_seconds=300,
           description="缓存用满后进入 eviction 抖动：写入变慢但 CPU/连接数都正常"),
        _t("WiredTiger 脏页积压", "mongo_wt_dirty_pct", "gt", 20, for_seconds=600,
           description="超过 eviction_dirty_trigger（默认 20%）说明刷盘跟不上写入"),
        _t("连接使用率偏高", "mongo_conn_used_pct", "gt", 85, for_seconds=300,
           description="按 current/(current+available) 算；MongoDB 没有静态连接上限"),
        _t("全局锁队列积压", "mongo_queue", "gt", 5, for_seconds=120,
           description="globalLock.currentQueue.total ≥ 5 持续 2 分钟：有长事务压着全局锁"),
        _t("游标泄漏", "mongo_cursors", "gt", 5000, for_seconds=900, level="info",
           description="只涨不降说明应用没关游标（或用了 noTimeout）"),
        _t("oplog 窗口过小", "mongo_oplog_window", "lt", 24, for_seconds=900, level="critical",
           description="窗口小于一次全量备份+恢复耗时时，新节点加入/灾备恢复必然失败"),
        _t("复制延迟", "replication_delay", "gt", 30, for_seconds=120,
           description="副本集成员 optimeDate 与主节点之差；单机部署无此 series"),
        _t("缺页中断飙升", "mongo_page_faults", "gt", 500, for_seconds=600, level="info",
           description="工作集超出物理内存的信号，此时缓存使用率可能仍很低"),
    ],
    # ── M6：Redis ────────────────────────────────────────────────
    "redis": [
        _t("实例不可用", "up", "lt", 0.5, level="critical",
           description="dbm_up=0：连不上实例"),
        _t("主机 CPU 偏高", "host_cpu", "gt", 85, for_seconds=300),
        _t("主机内存偏高", "host_mem", "gt", 90, for_seconds=300),
        _t("磁盘使用率预警", "host_disk_used", "gt", 70, for_seconds=600,
           description="RDB/AOF 落盘失败多半从这里开始"),
        _t("磁盘使用率危险", "host_disk_used", "gt", 90, for_seconds=300, level="critical"),
        _t("内存使用率偏高", "redis_memory_pct", "gt", 80, for_seconds=300,
           description="相对 maxmemory；maxmemory=0（不限制）时没有这条曲线"),
        _t("内存使用率危险", "redis_memory_pct", "gt", 95, for_seconds=120, level="critical",
           description="写入即将被拒绝（noeviction）或开始大量淘汰（allkeys-*）"),
        _t("key 被淘汰", "redis_evicted_rate", "gt", 0, for_seconds=300,
           description=">0 就是在丢数据；只看内存百分比是看不到这个计数器的"),
        _t("连接被拒绝", "redis_rejected_rate", "gt", 0, for_seconds=0, level="critical",
           description="maxclients 打满：客户端报 timeout，而 Redis 自身毫无日志"),
        _t("阻塞客户端过多", "redis_blocked", "gt", 100, for_seconds=600, level="info",
           description="BLPOP/BRPOP/WAIT 占住连接；持续增长说明阻塞队列把连接吃掉了"),
        _t("内存碎片严重", "redis_frag", "gt", 1.5, for_seconds=1800, level="info",
           description=">1.5 可开 activedefrag；<1 表示已被 swap（更危险，见下一条）"),
        _t("内存已被 swap", "redis_frag", "lt", 0.9, for_seconds=600, level="critical",
           description="RSS 小于逻辑内存：部分数据被换出，延迟会抖动数倍"),
        _t("慢日志堆积", "redis_slowlog", "gt", 100, for_seconds=900, level="info",
           description="定长环形缓冲（默认 128）；接近上限说明慢命令一直没停"),
        _t("fork 耗时过长", "redis_fork_seconds", "gt", 1, for_seconds=0, level="info",
           description="fork 期间主线程阻塞，是「准点卡顿」的常见来源"),
        _t("复制延迟", "replication_delay", "gt", 30, for_seconds=120),
        _t("复制链路断开", "repl_thread", "lt", 1, for_seconds=60, level="critical",
           description="从节点 master_link_status != up；主节点无此 series"),
    ],
    # ── M6：ClickHouse ───────────────────────────────────────────
    "clickhouse": [
        _t("实例不可用", "up", "lt", 0.5, level="critical",
           description="dbm_up=0：HTTP 接口连不上（注意端口是 8123 而不是 9000）"),
        _t("主机 CPU 偏高", "host_cpu", "gt", 85, for_seconds=300),
        _t("主机内存偏高", "host_mem", "gt", 90, for_seconds=300),
        _t("磁盘使用率预警", "disk_used_pct", "gt", 70, for_seconds=600,
           description="取所有磁盘中最满的一块（按 path 去重）"),
        _t("磁盘使用率危险", "disk_used_pct", "gt", 90, for_seconds=300, level="critical"),
        _t("parts 数量过多", "ck_parts", "gt", 300, for_seconds=900,
           description="接近 too many parts：写入批次太小，应批量写或开 async_insert"),
        _t("写入被延迟", "ck_delayed_inserts", "gt", 0, for_seconds=300,
           description="已进入限流写入阶段，是 parts 爆炸的前兆"),
        _t("mutation 长时间运行", "ck_mutations", "gt", 0, for_seconds=1800, level="info",
           description="ALTER UPDATE/DELETE 会重写 part；清理数据应改用分区 DROP"),
        _t("副本只读", "ck_replicas_readonly", "gt", 0, for_seconds=0, level="critical",
           description="副本仍能查询但无法写入，读请求不报错 —— 最易漏的故障（多为 Keeper 会话丢失）"),
        _t("副本复制积压", "ck_replicas_queue", "gt", 1000, for_seconds=600,
           description="取所有副本的最大值；持续增长说明拉取跟不上写入"),
        _t("Mark Cache 命中率下降", "ck_mark_hit", "lt", 80, for_seconds=900, level="info",
           description="索引标记缓存不足：每次都要读盘找数据块偏移"),
        _t("慢查询增多", "ck_slow_recent", "gt", 10, for_seconds=300,
           description="近 5 分钟执行超过 1s 的查询数；query_log 关闭时无此曲线"),
        _t("查询失败占比偏高", "ck_query_err_ratio", "gt", 1, for_seconds=300,
           description="窗口内 exception_code != 0 的占比 ≥ 1%"),
        _t("存在超长查询", "ck_longest_query", "gt", 60, for_seconds=300, level="info",
           description="ClickHouse 默认不限单查询时长；持续很大说明有失控的大查询"),
        _t("复制延迟", "replication_delay", "gt", 60, for_seconds=300),
    ],
    # ── M6：达梦 DM8 ─────────────────────────────────────────────
    "dm8": [
        _t("实例不可用", "up", "lt", 0.5, level="critical",
           description="dbm_up=0：连不上实例（或采集机未安装 dmPython 驱动）"),
        _t("实例未处于 OPEN", "dm_instance_ok", "lt", 0.5, level="critical",
           description="能连上但停在 MOUNT：通常归档恢复未完成，业务表不可读写"),
        _t("未开启归档模式", "dm_arch_mode", "lt", 0.5, level="critical",
           description="达梦默认不开归档：不开就无法时间点恢复、不能搭实时主备、不能在线备份"),
        _t("主机 CPU 偏高", "host_cpu", "gt", 85, for_seconds=300),
        _t("主机内存偏高", "host_mem", "gt", 90, for_seconds=300),
        _t("磁盘使用率预警", "disk_used_pct", "gt", 70, for_seconds=600),
        _t("磁盘使用率危险", "disk_used_pct", "gt", 90, for_seconds=300, level="critical"),
        _t("表空间使用率预警", "dm_tablespace_max", "gt", 80, for_seconds=600,
           description="最满的表空间 ≥ 80%；看最大值而不是合计"),
        _t("表空间使用率危险", "dm_tablespace_max", "gt", 90, for_seconds=300, level="critical",
           description="≥ 90%：写入即将失败，需 ALTER TABLESPACE ... ADD DATAFILE 扩容"),
        _t("等待会话数偏高", "dm_session_waiting", "gt", 20, for_seconds=300,
           description="含锁/IO/网络等待；比 V$LOCK 更宽，但权限不足时也能读到"),
        _t("行锁等待", "lock_waits", "gt", 5, for_seconds=60,
           description="V$LOCK 中处于阻塞状态的会话数 ≥ 5"),
        _t("连接使用率偏高", "connection_usage_pct", "gt", 85, for_seconds=300,
           description="当前会话 / MAX_SESSIONS ≥ 85%，持续 5 分钟"),
        _t("出现死锁", "deadlock_rate", "gt", 0.99, level="critical",
           description="近 5 分钟死锁增量 ≥ 1；DM 取 V$SYSSTAT 的死锁计数"),
        _t("事务回滚率偏高", "rollback_ratio", "gt", 20, for_seconds=600,
           description="回滚 / (提交+回滚) ≥ 20%，通常是应用侧异常或锁冲突"),
        _t("缓存命中率下降", "cache_hit_ratio", "lt", 95, for_seconds=600,
           description="1 - 物理读/逻辑读；低于 95% 说明热点数据放不进内存"),
    ],
    # TiDB：M7 起有独立 adapter（20 项标准 + 12 项原生）。规则的重点不是「像不像
    # MySQL」，而是 TiDB 真正会出事的形态：
    #   - region 无主 / 副本异常：读写直接失败，QPS/连接数全正常
    #   - DDL 卡住：发布卡住，且会阻塞后面所有 DDL
    #   - GC safepoint 停住：TiKV 磁盘只涨不降，最后写不进去
    #   - 大事务：一个跑批把整个集群拖慢，而慢查询里每条 SQL 都很快
    "tidb": [
        _t("实例不可用", "up", "lt", 0.5, level="critical",
           description="dbm_up=0：连不上实例，或采集器自身故障"),
        _t("主机 CPU 偏高", "host_cpu", "gt", 85, for_seconds=300,
           description="与采集器同机的实例才有此指标"),
        _t("主机 CPU 饱和", "host_cpu", "gt", 95, for_seconds=120, level="critical"),
        _t("主机内存偏高", "host_mem", "gt", 90, for_seconds=300),
        _t("磁盘使用率预警", "host_disk_used", "gt", 70, for_seconds=600),
        _t("磁盘使用率危险", "host_disk_used", "gt", 90, for_seconds=300, level="critical"),
        _t("TiKV 容量水位偏高", "tidb_store_used", "gt", 70, for_seconds=600,
           description="集群级数据盘（不是宿主机磁盘）：到 85% 后 region 调度会被抑制"),
        _t("TiKV 容量水位危险", "tidb_store_used", "gt", 85, for_seconds=300,
           level="critical", description="PD 会停止平衡调度，写入随时可能失败"),
        _t("TiKV store 掉线", "tidb_store_down", "gt", 0.5, level="critical",
           description="多副本下服务可能仍可用，但已失去冗余：再掉一个就丢 region"),
        _t("region 无 LEADER", "tidb_region_no_leader", "gt", 0.5, level="critical",
           description="无主 region 上的读写直接失败或长时间重试，不会体现在 QPS 上"),
        _t("region 副本异常", "tidb_region_down", "gt", 0.5, for_seconds=300,
           description="副本处于 DOWN/PENDING 状态，超过 5 分钟说明修复跟不上"),
        _t("GC safepoint 落后", "tidb_gc_age", "gt", 1, for_seconds=900,
           description="超过 1 小时说明 GC 推进异常（长事务阻塞或 worker 挂了）"),
        _t("GC 停摆", "tidb_gc_age", "gt", 6, for_seconds=0, level="critical",
           description="MVCC 历史版本只增不减 → TiKV 磁盘只涨不降，需立刻查长事务"),
        _t("DDL 卡住", "tidb_ddl_max_age", "gt", 30, for_seconds=0, level="critical",
           description="最老未完成 DDL 已跑 30 分钟；DDL 串行，会阻塞后续所有变更"),
        _t("DDL 任务积压", "tidb_ddl_pending", "gt", 3, for_seconds=600,
           description="同时有多个未完成 job，通常是前一个卡住了而不是并发多"),
        _t("大事务占用内存", "tidb_trx_mem", "gt", 512, for_seconds=300, level="info",
           description="单事务内存缓冲 ≥ 512MB：批量写入会把整个 TiKV 拖慢"),
        _t("Coprocessor 等待偏高", "tidb_cop_wait", "gt", 500, for_seconds=600,
           description="慢在等 TiKV（锁冲突/热点 region），此时加索引没有用"),
        _t("锁等待事务数偏高", "tidb_trx_lock_waiting", "gt", 5, for_seconds=120,
           description="TIDB_TRX 里 state=LockWaiting 的事务数"),
    ],
    # StarRocks：M7 起有独立 adapter（4 项标准 + 11 项原生）。
    # 注意这里**没有**连接使用率、慢查询、复制延迟这些规则：StarRocks 不支持
    # SHOW GLOBAL STATUS、也没有主从线程，装了只会是永远不触发的死规则。
    "starrocks": [
        _t("实例不可用", "up", "lt", 0.5, level="critical",
           description="dbm_up=0：连不上实例，或采集器自身故障"),
        _t("主机 CPU 偏高", "host_cpu", "gt", 85, for_seconds=300),
        _t("主机 CPU 饱和", "host_cpu", "gt", 95, for_seconds=120, level="critical"),
        _t("主机内存偏高", "host_mem", "gt", 90, for_seconds=300),
        _t("主机 IO 等待偏高", "host_iowait", "gt", 20, for_seconds=300,
           description="OLAP 场景 iowait 高通常是 compaction 与查询抢 IO"),
        _t("磁盘使用率预警", "host_disk_used", "gt", 70, for_seconds=600),
        _t("磁盘使用率危险", "host_disk_used", "gt", 90, for_seconds=300, level="critical"),
        _t("BE 掉线", "sr_backend_down", "gt", 0.5, level="critical",
           description="BE 是数据落盘节点：副本不足时查询直接失败而不是变慢"),
        _t("FE 异常", "sr_fe_down", "gt", 0.5, level="critical",
           description="Master FE 挂掉且无 follower 时，所有 DDL 与导入失败"),
        _t("BE 磁盘水位偏高", "sr_backend_used", "gt", 70, for_seconds=600,
           description="取最满的那个 BE：一个节点打满就足以让导入失败"),
        _t("BE 磁盘即将写满", "sr_backend_used", "gt", 85, for_seconds=300, level="critical",
           description="85% 以上导入失败、compaction 停摆，后续读放大"),
        _t("BE 磁盘不均衡", "sr_disk_skew", "gt", 20, for_seconds=1800, level="info",
           description="节点间差异 ≥ 20%：分区/桶没打散，最满的节点会先到顶"),
        _t("tablet 分布倾斜", "sr_tablet_skew", "gt", 2, for_seconds=1800,
           description="最多/平均 ≥ 2 倍：该节点先成瓶颈，而整体 CPU 看起来并不高"),
        _t("tablet 待修复", "sr_unhealthy_tablet", "gt", 0, for_seconds=1800,
           description="副本修复跟不上（BE 重启/磁盘满/网络分区），查询仍成功但随时可能失败"),
        _t("导入任务积压", "sr_load_pending", "gt", 5, for_seconds=600,
           description="监控全绿但报表数据不再更新的典型原因"),
        _t("导入失败", "sr_load_failed", "gt", 0.5, for_seconds=0, level="critical",
           description="近 1 小时有导入被 CANCELLED；批量失败先看 BE 磁盘水位"),
        _t("连接数偏高", "connections", "gt", 500, for_seconds=600, level="info",
           description="StarRocks 没有静态连接上限，这里按经验值提示（按实际规模调整）"),
    ],
    # Doris：与 StarRocks 同一套 SHOW PROC 形态，规则基本相同。
    # 差异：没有 information_schema.loads，所以没有导入相关两条规则。
    "doris": [
        _t("实例不可用", "up", "lt", 0.5, level="critical",
           description="dbm_up=0：连不上实例，或采集器自身故障"),
        _t("主机 CPU 偏高", "host_cpu", "gt", 85, for_seconds=300),
        _t("主机 CPU 饱和", "host_cpu", "gt", 95, for_seconds=120, level="critical"),
        _t("主机内存偏高", "host_mem", "gt", 90, for_seconds=300),
        _t("主机 IO 等待偏高", "host_iowait", "gt", 20, for_seconds=300),
        _t("磁盘使用率预警", "host_disk_used", "gt", 70, for_seconds=600),
        _t("磁盘使用率危险", "host_disk_used", "gt", 90, for_seconds=300, level="critical"),
        _t("BE 掉线", "doris_backend_down", "gt", 0.5, level="critical",
           description="BE 是数据落盘节点：副本不足时查询直接失败而不是变慢"),
        _t("FE 异常", "doris_fe_down", "gt", 0.5, level="critical",
           description="Master FE 挂掉且无 follower 时，所有 DDL 与导入失败"),
        _t("BE 磁盘水位偏高", "doris_backend_used", "gt", 70, for_seconds=600,
           description="取最满的那个 BE：一个节点打满就足以让导入失败"),
        _t("BE 磁盘即将写满", "doris_backend_used", "gt", 85, for_seconds=300,
           level="critical", description="85% 以上导入失败、compaction 停摆，后续读放大"),
        _t("BE 磁盘不均衡", "doris_disk_skew", "gt", 20, for_seconds=1800, level="info",
           description="节点间差异 ≥ 20%：分区/桶没打散，最满的节点会先到顶"),
        _t("tablet 分布倾斜", "doris_tablet_skew", "gt", 2, for_seconds=1800,
           description="最多/平均 ≥ 2 倍：该节点先成瓶颈，而整体 CPU 看起来并不高"),
        _t("tablet 待修复", "doris_unhealthy_tablet", "gt", 0, for_seconds=1800,
           description="副本修复跟不上，查询仍成功但随时可能失败"),
        _t("连接数偏高", "connections", "gt", 500, for_seconds=600, level="info",
           description="Doris 没有静态连接上限，这里按经验值提示（按实际规模调整）"),
    ],
}


# ── 指标可用性判定 ───────────────────────────────────────────────


def metric_available(
    metric_key: str, db_type: Optional[str], host: Optional[str] = None
) -> Tuple[bool, str]:
    """该库类型下这条规则能不能出数。返回 (可用, 不可用原因)

    `host` 只用来判断宿主机类指标：`dbm_host_*` 由平台侧的 psutil 采集器
    产出，只能测到采集器自己所在的那台机器。给远程实例装「主机 CPU 偏高」
    这类规则，装进去也永远不会触发 —— 而界面上显示「已装 15 条规则」，
    读者会以为宿主机也在监控。实测 452(Doris)/453(StarRocks) 上
    `dbm_host_cpu_percent` 一条 series 都没有。
    """
    meta = TREND_METRICS.get(metric_key)
    if not meta:
        return False, f"指标 {metric_key} 不在趋势清单中，无法构造查询"
    spec_name = meta.get("spec")
    if not spec_name:
        return True, ""
    if spec_name.startswith("dbm_host_") and host:
        from services.host_metrics import is_local_host

        if not is_local_host(host):
            return False, f"实例 {host} 与采集器不同机，宿主机指标采不到"
    if spec_name in _PLATFORM_SPECS or spec_name.startswith("dbm_host_"):
        return True, ""
    if not db_type:
        return True, ""
    emitted = set(metric_registry.collected_metrics(db_type))
    if spec_name in emitted:
        return True, ""
    return False, f"{db_type} 尚未采集 {spec_name}（adapter 待接入）"


# ── seed ────────────────────────────────────────────────────────


async def seed_templates(db, db_types: Optional[List[str]] = None) -> Dict[str, int]:
    """幂等写入模板。已存在（同 db_type + name）则更新阈值，不存在则插入。

    不用「表空才 seed」：阈值是会调整的（例如磁盘从 80% 收紧到 70%），
    只插一次会让代码里的 SEEDS 与库里的数据静默漂移，改代码不生效且无感知。
    """
    keys = db_types or list(SEEDS.keys())
    stats = {"inserted": 0, "updated": 0, "skipped": 0}
    for db_type in keys:
        rows = SEEDS.get(db_type) or []
        # 按名称大小写无关匹配。原因：唯一键在 MySQL 默认 collation
        # （utf8mb4_general_ci）下是**大小写不敏感**的，把模板名从
        # 「Undo 表空间告急」改成「UNDO 表空间告急」时，Python 侧的字符串比较
        # 认为「不存在 → 插入」，数据库却认为「重复 → 1062」。M5 就是这么炸的。
        existing = {
            r.name.casefold(): r
            for r in (
                await db.execute(
                    select(AlertRuleTemplate).where(AlertRuleTemplate.db_type == db_type)
                )
            ).scalars().all()
        }
        for i, row in enumerate(rows):
            tpl = existing.get(row["name"].casefold())
            if tpl is None:
                db.add(
                    AlertRuleTemplate(
                        db_type=db_type,
                        sort_order=i,
                        enabled=True,
                        **row,
                    )
                )
                stats["inserted"] += 1
                continue
            changed = False
            for field in ("metric", "operator", "threshold", "for_seconds", "level", "description"):
                if getattr(tpl, field) != row[field]:
                    setattr(tpl, field, row[field])
                    changed = True
            if tpl.sort_order != i:
                tpl.sort_order = i
                changed = True
            stats["updated" if changed else "skipped"] += 1
    await db.flush()
    return stats


# ── 查询 / 应用 ──────────────────────────────────────────────────


async def list_templates(db, db_type: Optional[str] = None) -> List[AlertRuleTemplate]:
    stmt = select(AlertRuleTemplate).order_by(
        AlertRuleTemplate.db_type, AlertRuleTemplate.sort_order, AlertRuleTemplate.id
    )
    if db_type:
        stmt = stmt.where(AlertRuleTemplate.db_type == db_type)
    return list((await db.execute(stmt)).scalars().all())


def template_dict(
    tpl: AlertRuleTemplate,
    db_type_hint: Optional[str] = None,
    host: Optional[str] = None,
) -> Dict[str, Any]:
    ok, why = metric_available(tpl.metric, db_type_hint or tpl.db_type, host)
    meta = TREND_METRICS.get(tpl.metric) or {}
    return {
        "id": tpl.id,
        "db_type": tpl.db_type,
        "name": tpl.name,
        "metric": tpl.metric,
        "metric_title": meta.get("title", tpl.metric),
        "unit": meta.get("unit", ""),
        "operator": tpl.operator,
        "threshold": tpl.threshold,
        "for_seconds": tpl.for_seconds,
        "level": tpl.level,
        "description": tpl.description,
        "enabled": tpl.enabled,
        "sort_order": tpl.sort_order,
        # 前端据此把「待接入」的模板灰显：它们装进去也不会触发
        "available": ok,
        "unavailable_reason": why,
    }


async def apply_to_instance(
    db,
    instance,
    *,
    overwrite: bool = False,
    channel_ids: str = "[]",
    created_by: Optional[int] = None,
    only_available: bool = True,
) -> Dict[str, Any]:
    """把该库类型的模板实例化为该实例的告警规则。

    Args:
        overwrite: 已存在同名规则时是否覆盖阈值（默认跳过，避免冲掉手工调过的值）
        only_available: 跳过当前采集不到的指标（默认 True）。

    返回统计 + 明细，跳过原因逐条给出。
    """
    db_type = (instance.db_type or "").lower()
    templates = await list_templates(db, db_type)
    if not templates:
        return {
            "instance_id": instance.id,
            "db_type": db_type,
            "created": 0,
            "updated": 0,
            "skipped": 0,
            "details": [],
            "message": f"没有 {db_type} 的规则模板，先用 /alerts/templates/seed 初始化",
        }

    existing = {
        r.name: r
        for r in (
            await db.execute(select(AlertRule).where(AlertRule.instance_id == instance.id))
        ).scalars().all()
    }

    created = updated = skipped = 0
    details: List[Dict[str, Any]] = []

    for tpl in templates:
        if not tpl.enabled:
            skipped += 1
            details.append({"name": tpl.name, "action": "skip", "reason": "模板已禁用"})
            continue
        if only_available:
            ok, why = metric_available(tpl.metric, db_type, getattr(instance, "host", None))
            if not ok:
                skipped += 1
                details.append({"name": tpl.name, "action": "skip", "reason": why})
                continue

        rule = existing.get(tpl.name)
        if rule is not None:
            if not overwrite:
                skipped += 1
                details.append({"name": tpl.name, "action": "skip", "reason": "实例上已有同名规则"})
                continue
            rule.metric = tpl.metric
            rule.operator = tpl.operator
            rule.threshold = tpl.threshold
            rule.for_seconds = tpl.for_seconds
            rule.level = tpl.level
            updated += 1
            details.append({"name": tpl.name, "action": "update"})
            continue

        db.add(
            AlertRule(
                name=tpl.name,
                instance_id=instance.id,
                metric=tpl.metric,
                operator=tpl.operator,
                threshold=tpl.threshold,
                for_seconds=tpl.for_seconds,
                level=tpl.level,
                enabled=True,
                channel_ids=channel_ids,
                cooldown_minutes=30,
                created_by=created_by,
            )
        )
        created += 1
        details.append({"name": tpl.name, "action": "create"})

    await db.flush()
    return {
        "instance_id": instance.id,
        "instance_name": instance.name,
        "db_type": db_type,
        "template_total": len(templates),
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "details": details,
        "message": (
            f"已应用 {created + updated} 条规则"
            + (f"，跳过 {skipped} 条（指标尚未采集或已存在）" if skipped else "")
        ),
    }
