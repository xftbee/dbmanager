# 指标目录重构计划（Metric Catalog Plan）

> 目标：把「一套 MySQL 指标打天下」改成分库类型、分层次的指标目录，MySQL 优先与云厂商对齐，
> 再逐个补 Oracle / PostgreSQL / OceanBase。

## 决策记录（2026-11-23）

| 决策项 | 结论 | 影响 |
|---|---|---|
| 对齐基准 | **阿里云 RDS** | 只按阿里云监控项清单核对，不取腾讯云并集；`MetricSpec.cloud_name` 填阿里云控制台名称 |
| 实施顺序 | MySQL → PostgreSQL → OceanBase → Oracle | Oracle 需要新驱动 + 新连接层，放在框架稳定后 |
| 独有指标 | **只放原生层**，不硬映射 | OB 的合并/租户、Oracle 的 AAS 不塞进标准层，避免语义失真 |
| 采集方式 | **继续直连 SQL** | 不部署 mysqld_exporter 等外部组件，保持「外部组件只有 VictoriaMetrics」的约定 |

## 进度

| 阶段 | 状态 | 实测数据 |
|---|---|---|
| M0 指标框架 | ✅ 2026-11-23 | 23 项指标声明 / 4 个目录 API / 77 项回归 / `/metrics` 输出零变更 |
| M1 MySQL 对齐 | ✅ 2026-11-24 | 59 项指标（24 标准新增 + 12 原生）/ **云厂商对齐 40/43 = 93.0%** / 47 项真实出数 / 128 项回归 |
| M2 前端与消费侧 | ✅ 2026-11-24 | 指标目录页 + 健康分覆盖度改造 + 规则模板落库（MySQL 18 / PG 14 / OB 17 / Oracle 13）/ 74 项新回归 |
| M3 PostgreSQL | ✅ 2026-11-24 真机验证 | 35 项语义适用 / 24 项已采集（7 项 PG 原生）/ 真机 19 项出数 / 91 项回归 |
| M4 OceanBase | ✅ 2026-11-25 代码完成（⚠️ 未真机验证） | 37 项语义适用 / 30 项已采集（13 项 OB 原生）/ 覆盖率 81.1% / 139 项回归 |
| M5 Oracle | ✅ 2026-11-25 代码完成（⚠️ 未真机验证） | 49 项语义适用 / 38 项已采集（21 标准 + 17 原生）/ 覆盖率 100% / 185 项回归 / 新增 `OracleExecutor` 与前端类型 |
| M6 MongoDB / Redis / ClickHouse / DM8 | ✅ 2026-11-25 代码完成（⚠️ 未真机验证） | 注册表 144 项 / 四类库 93 项已采集（48 原生）/ MongoDB·Redis·ClickHouse 覆盖率 100%、DM8 95% / 238 项回归 / greenplum·opengauss 复用 PG adapter |
| M7 TiDB / StarRocks / Doris | ✅ 2026-11-25 代码完成（⚠️ 未真机验证） | 注册表 176 项 / 三类库 60 项已采集（32 原生）/ TiDB 97.0%、StarRocks 88.2%、Doris 86.7% / 252 项回归 / **拆掉 SQL_LIKE 哨兵，修掉 3 类库的假覆盖** |
| M7.5 真机验证 | ✅ 2026-11-28（6 个库验证 / DM8 端口未开） | 新增 `tests/real_env_verify.py` / 修 6 个离线测不出的缺陷（motor 冲突、双重 ×100、Redis 键数、TiDB 8.5 无 STATUS、TiDB 容量字符串、OB 假零）/ TiDB 97.0%→57.6%、OB 81.1%→51.4% 为**纠偏后的真实值** / 全量回归 16 套件 27.2s |
| M7.6 缺口补采 | ✅ 2026-11-28（11 个实例真机） | TiDB 加**第二条通路**（自身 `:10080/metrics`）补 9 项 → 84.8%；OB 走 `GV$SYSSTAT` 补 4 项 → 62.2%；Doris/StarRocks 补 FE uptime → 93.3% / 94.1% / 「查得到但口径不对」的 2 项（OB commit 计数含内部事务、锁等待列恒 0）**明确不补** / m7 290 项、ob 139 项、全量 16 套件 |

---

## 一、现状与真实问题

当前 `services/metrics_exporter.py` 只有一个 `_collect_mysql()`，MySQL / TiDB / StarRocks / Doris /
OceanBase 全部走同一个函数，输出 23 个 `dbm_*`。这带来三个结构性缺陷：

| # | 问题 | 后果 |
|---|---|---|
| 1 | **没有库类型维度** | OceanBase 走 MySQL 协议但指标完全不同（合并、memstore、副本），用 MySQL 的 `information_schema` 查出来全是空/错值 |
| 2 | **没有指标元数据** | 指标是散落在 f-string 里的字符串，无法回答「这个实例支持哪些指标」「这个指标属于哪一类」「阈值该配多少」 |
| 3 | **采集与展示强耦合** | `TREND_METRICS` 硬编码 15 项，前端对所有库都渲染这 15 张图；非 MySQL 库 13 张是空图，健康分把「无数据」当「满分」 |

根因不是指标少，是**指标没有目录（catalog）**。所以第 0 步不是加指标，是先把指标变成可声明的数据。

---

## 二、分类法：两个正交轴

### 轴 1：语义类别（跨库统一，11 类）

| 类别 | 含义 | 典型指标 |
|---|---|---|
| `availability` | 能不能连上 | up、ping 延迟、角色（主/从） |
| `resource` | 主机/容器资源 | CPU、iowait、内存、磁盘使用率、IOPS、网络 |
| `connection` | 连接与会话 | 当前连接、使用率、活跃会话、阻塞会话、连接错误 |
| `throughput` | 吞吐量 | QPS、TPS、读写拆分、行操作速率 |
| `latency` | 响应耗时 | 平均执行耗时、锁等待时长、队列时间 |
| `cache` | 缓存与内存池 | 命中率、脏页比例、缓冲池占用、临时表落盘 |
| `lock` | 锁与并发 | 锁等待数、死锁、最长等待 |
| `transaction` | 事务与日志 | 提交/回滚、长事务、redo/WAL/binlog 生成量 |
| `replication` | 复制与高可用 | 延迟、线程状态、副本/leader 分布 |
| `capacity` | 容量与增长 | 数据量、表空间使用率、增长速率、Top-N 大表 |
| `error` | 错误与失败 | 错误日志数、SQL 失败率、告警视图 |

### 轴 2：层级（4 层）

| 层 | 内容 | 采集来源 |
|---|---|---|
| L0 可用性 | 端口连通、认证、`SELECT 1` | 直连探活 |
| L1 资源 | CPU/内存/磁盘/网络 | psutil（同机）或远程 agent |
| L2 服务层 | 连接、QPS/TPS、慢查询、错误 | `SHOW GLOBAL STATUS` / `pg_stat_*` / `v$sysstat` |
| L3 引擎层 | 缓存、锁、事务、复制、合并 | `INNODB_*` / `pg_stat_*` / `v$*` / `gv$ob_*` |

**L1 与库类型无关**，一次实现全库复用；L2 大部分可标准化；L3 是各库差异最大的地方，也是「分开梳理」的重点。

### 命名规范（只对新指标生效，不追溯改名）

```
dbm_<语义>                    标准化层，跨库可映射 → 前端/告警/健康分只依赖这一层
  dbm_tps  dbm_active_sessions  dbm_cache_hit_ratio  dbm_disk_used_pct
dbm_<dbtype>_<原生指标>       原生层，仅特定库存在 → 深度诊断用
  dbm_mysql_innodb_deadlocks_total   dbm_pg_wal_bytes_total   dbm_ob_memstore_used_pct
```

> **不改名理由**：`dbm_connections_current` 这类名字已经在 `TREND_METRICS`、`health_score`、
> `anomaly_detector`、`slo_service`、前端 5 处硬编码里，改名零功能收益、破坏面却覆盖整条链路。
> 规范从新增指标开始执行，老指标保留。

---

## 三、代码架构改造（M0）

```
backend/services/metrics/
├── __init__.py
├── spec.py          # MetricSpec: name/category/layer/unit/kind/db_types/help/labels
├── registry.py      # 声明式注册表 + db_type → adapter 路由
├── adapters/
│   ├── base.py      # BaseAdapter.collect() -> list[Sample]
│   ├── mysql.py     # 从现有 _collect_mysql 平移，行为不变
│   ├── postgresql.py
│   ├── oceanbase.py
│   └── oracle.py
└── catalog.py       # 导出目录（API/文档/前端共用）
```

关键点：

1. `MetricSpec` 声明式定义，`/metrics` 的 `# HELP` / `# TYPE` 自动生成，不再手写字面量；
2. `registry.catalog(db_type)` 返回该库支持的指标清单 → 新增 `GET /api/v1/metrics/catalog?db_type=mysql`；
3. 未实现的库返回「语义适用但未采集」而不是伪造 0 —— 健康分改成「无指标即不评分」
   放在 M2 落地（M0 只提供 `collected` 事实，不动评分逻辑）；
4. adapter 内部复用各库已有 executor 连接方式，不引入新的连接管理。

### M0 实测（2026-11-23）

```
services/metrics/
├── spec.py                  MetricSpec + 11 类别 + 4 层级 + 构造期校验
├── registry.py              注册表 / adapter 路由 / catalog / coverage
├── specs/common.py          3 个采集自身指标 + 8 个宿主机指标
├── specs/canonical.py       12 个标准层指标（均标注阿里云监控项名称）
└── adapters/mysql.py        MySQL/TiDB/StarRocks/Doris 采集（从 exporter 原样平移）
api/v1/endpoints/metric_catalog.py   4 条路由
tests/metrics_catalog_regression.py   77 项
```

**零行为变更验证**：改造前抓一份 `/metrics` 快照，改造后逐行比对
HELP 文本、TYPE、指标名顺序 —— 66 行（22 指标）完全一致，只有
`scrape_duration` 的数值不同。这比「测试都过了」更可靠：自测只能证明
被断言的行为没坏，逐行 diff 才能证明没被断言的行为也没坏。

首次采集时宿主机速率类指标（CPU / IO / 网络）为空是**设计如此**：速率依赖两次
采样，进程刚起来没有前一帧。第二次抓取即补齐 8 项 —— 这条在文档里写清楚，
否则运维会以为指标丢了。

三个实现中的判断：

1. **`collected` 不能只看 adapter 的 EMITS**。`dbm_up` / `dbm_host_*` 由 exporter
   直接产出，不在任何 adapter 里。第一版目录把 `dbm_up` 标成「未采集」，
   实际它每秒都在抓 —— 这是「用实现细节冒充事实」的典型错误。
2. **`coverage().collected` 只统计 adapter 范围**，平台指标单列 `collected_platform`。
   混在一起时 PG 会显示「已采集 11 项」，读者会以为 PG 已经接了一半。
3. **云厂商对齐率按监控项去重**。磁盘读写吞吐两个指标对应同一个「磁盘吞吐量」，
   按指标数算会把对齐率虚高。MySQL 当前 12/19 项 = 63.2%，这就是 M1 的起点。

---

## 四、MySQL 与云厂商对齐（M1）

以阿里云 RDS MySQL「标准监控」+ 腾讯云 CDB 监控项为基准。✅ 已有 ／ ⭕ 新增 ／ ⚠ 口径需修正。

### 4.1 资源与可用性

| 云厂商监控项 | 本地指标 | 状态 |
|---|---|---|
| CPU 利用率 / 内存利用率 / 磁盘使用率 | `dbm_host_cpu_percent` / `host_mem_used_percent` / `host_disk_used_percent` | ✅（仅同机） |
| 磁盘 IOPS / 吞吐量 | `host_disk_io_read/write_bytes_per_sec` | ✅（缺 iops 计数）⭕ `dbm_host_disk_iops` |
| 网络入/出带宽 | `host_net_bytes_recv/sent_per_sec` | ✅ |
| 实例状态 | `dbm_up` | ✅ |
| **数据盘使用率（DB 视角）** | 现 `disk_used_bytes` 是**数据量绝对值** | ⚠ 必须新增 `dbm_disk_used_pct`（见第七节） |

### 4.2 连接

| 云厂商监控项 | 本地指标 | 状态 |
|---|---|---|
| 当前连接数 / 连接使用率 | `dbm_connections_current` / `connection_usage_pct` | ✅ |
| 活跃连接数 | `dbm_connections_running` | ✅ |
| 最大历史连接数 | 已采集未输出 | ⭕ `dbm_connections_max_used` |
| 连接失败数 | — | ⭕ `dbm_conn_errors_total{type=max_connect/aborted}` |
| 线程缓存命中 | — | ⭕ `dbm_threads_cached`、`dbm_threads_created_rate` |

### 4.3 吞吐与延迟

| 云厂商监控项 | 本地指标 | 状态 |
|---|---|---|
| QPS | `dbm_questions_total` → `qps` | ✅ |
| **TPS** | 完全没有 | ⭕ `dbm_tps`（`Com_commit + Com_rollback` 速率） |
| 读写 QPS 拆分 | — | ⭕ `dbm_qps_read` / `dbm_qps_write` |
| 慢查询数/速率 | `dbm_slow_queries_total` → `slow_queries_rate` | ✅ |
| 慢查询占比 | — | ⭕ `dbm_slow_query_ratio` |
| 全表扫描次数 | 完全没有（云厂商核心项） | ⭕ `dbm_full_scan_rate`（`Select_scan`） |
| 平均响应耗时 | 无（需 performance_schema） | ⭕ `dbm_avg_query_latency`（P95 from `events_statements_summary_by_digest`） |

### 4.4 缓存与临时表

| 云厂商监控项 | 本地指标 | 状态 |
|---|---|---|
| 缓冲池命中率 | `dbm_innodb_buffer_pool_hit_ratio` | ✅ |
| 缓冲池脏页比例 | — | ⭕ `dbm_cache_dirty_pct` |
| 缓冲池使用量 | — | ⭕ `dbm_cache_used_bytes` |
| 临时表 / 磁盘临时表 | — | ⭕ `dbm_tmp_disk_pct`（`Created_tmp_disk_tables / Created_tmp_tables`） |
| 排序 / 磁盘排序 | — | ⭕ `dbm_sort_disk_pct` |
| 表缓存命中 | `open_tables` 已采集未输出 | ⭕ `dbm_open_tables`、`dbm_table_cache_hit_ratio` |

### 4.5 锁与事务

| 云厂商监控项 | 本地指标 | 状态 |
|---|---|---|
| 行锁等待数 | `dbm_lock_waits_current` | ✅ |
| 行锁等待时间 | — | ⭕ `dbm_lock_wait_seconds_rate`（`Innodb_row_lock_time`） |
| 死锁次数 | — | ⭕ `dbm_deadlocks_rate`（`Innodb_deadlocks`） |
| InnoDB 日志等待 | — | ⭕ `dbm_log_waits_rate` |
| 事务回滚率 | — | ⭕ `dbm_rollback_ratio` |

### 4.6 复制与日志

| 云厂商监控项 | 本地指标 | 状态 |
|---|---|---|
| 主从延迟 | `dbm_replication_delay_seconds` | ✅ |
| 复制线程状态 | — | ⭕ `dbm_repl_thread_up{thread=io/sql}` |
| Binlog 生成量 / 磁盘占用 | 完全没有 | ⭕ `dbm_binlog_bytes`、`dbm_binlog_gen_rate` |

### 4.7 原生层（MySQL 专属，不进标准层）

`dbm_mysql_innodb_data_read_bytes_total`、`innodb_data_written_bytes_total`、
`innodb_buffer_pool_pages_free/dirty`、`handler_read_rnd_next_total`、
`com_select/insert/update/delete_total`、`table_locks_waited_total`、
`open_files`、`qcache_*`（仅 5.7）、`innodb_history_list_length`。

**M1 汇总：新增标准指标 22 项、原生指标 12 项，MySQL 与云厂商监控项对齐度从约 55% → 95%**
（剩余差异只有云厂商专有项：线程池队列、代理层指标、备份进度）。

---

## 五、PostgreSQL（M3）

| 类别 | 指标（来源） |
|---|---|
| availability | `pg_up`、`pg_postmaster_start_seconds`、`pg_is_in_recovery`（`pg_controldata`/`pg_is_in_recovery()`） |
| connection | 按 state 分会话数（`pg_stat_activity`：active / idle / idle in transaction / aborted）、`max_connections` 使用率、最长会话年龄 |
| throughput | TPS（`xact_commit` / `xact_rollback` 速率）、元组增删改查速率（`tup_inserted/updated/deleted/fetched`）、QPS（`pg_stat_statements.calls`） |
| latency | `mean_exec_time` / `p95`、锁等待时长、`temp_bytes` 速率 |
| cache | `blks_hit_ratio`（全局 + 分库）、`shared_buffers` 占用、`buffers_backend`（后端自己写脏页比例 = 缓存不足信号） |
| lock | 等待锁的会话数、最长锁等待、`deadlocks` 速率（`pg_stat_database`） |
| transaction | 长事务数（>N 分钟）、`idle in transaction` >N、事务回滚率 |
| transaction/WAL | `wal_bytes` / `wal_records` 速率、`wal_buffers_full`、checkpoint 请求数（timed vs requested） |
| replication | `pg_stat_replication` 的 sent/write/flush/replay LSN 差值 → 复制延迟秒数、复制槽保留 WAL 字节、`pg_stat_wal_receiver` 状态 |
| capacity | `pg_database_size`、Top-N 表大小、索引大小、日增长 |
| error | `pg_stat_archiver.failed_count`、`conflicts`、连接被拒数 |

外加 **vacuum/膨胀**（PG 特有且必看）：`n_dead_tup` 比例、`last_autovacuum` 距今时长、
`age(datfrozenxid)`（防 XID 回卷）、表/索引膨胀率。

---

## 六、OceanBase（M4）

> **实施情况见「八之三、OceanBase 接入（M4）」**。下面这张表是设计初稿，
> 实际落地时按「能否确认列语义」做了裁剪：租户状态、`GV$OB_UNITS` 的实际使用量、
> RPC 延迟这几项本轮没有实现（见缺口清单），不为凑数去猜视图。

OceanBase 不能复用 MySQL 采集，必须独立 adapter，且**所有查询要带租户维度**。

| 类别 | 指标（来源视图） |
|---|---|
| availability | observer 存活、租户状态（`DBA_OB_TENANTS`）、副本角色 |
| resource | 租户 CPU/内存配额与实际使用（`GV$OB_UNITS`）、`memstore` 使用率、数据盘使用率（`GV$OB_SERVERS`） |
| connection | 会话数、活跃会话、租户 `max_session_num` 使用率（`GV$OB_PROCESSLIST`） |
| throughput | QPS、TPS（`GV$OB_SQL_AUDIT` / `GV$SYSSTAT`） |
| latency | SQL 平均耗时、**队列时间 `queue_time`**（OB 特有瓶颈信号）、RPC 延迟 |
| cache | 计划缓存命中率（`GV$PLAN_CACHE_STAT`）、block cache 命中率、memstore freeze 次数与耗时 |
| lock | 锁等待（`GV$OB_LOCKS`）、最长等待、死锁数 |
| transaction | 活跃事务数、回滚率、clog 同步状态 |
| **compaction（合并）** | 合并状态（IDLE/MERGING）、上次合并耗时与结果、转储（minor freeze）次数、未完成分区数 —— **OB 最核心的健康指标，其他库没有对应物** |
| replication | 日志流同步延迟、leader 分布是否均衡、副本异常数（`GV$OB_LS_INFO`） |
| capacity | 租户已用空间、unit 使用率、分区数/副本数增长 |
| error | `ret_code != 0` 的 SQL 占比、超时数、`obdiag` 告警视图 |

---

## 七、Oracle（M5）✅ 已完成

改造前 Oracle **完全未接入**（无 executor、无采集、前端类型列表里也没有）。所以 M5 包含三件事：
新增 `OracleExecutor`（`python-oracledb` thin 模式，无需 Instant Client）、前端类型项、采集 adapter。

| 类别 | 指标（来源视图） |
|---|---|
| availability | 实例状态与 open_mode（`V$INSTANCE`）、监听可用性 |
| resource | 主机 CPU 利用率（`V$SYSMETRIC` / `V$OSSTAT`）、SGA/PGA 使用（`V$SGA`、`V$PGASTAT`）、进程数 vs `processes` 参数 |
| connection | 会话数按 status/type（`V$SESSION`）、会话使用率 vs `sessions` 参数、open cursors 使用率（`V$OPEN_CURSOR` vs `open_cursors`） |
| throughput | Execute Count、User Commits/Rollbacks → TPS、解析次数（soft/hard）、逻辑读（`V$SYSSTAT`） |
| latency | **DB Time / DB CPU / Average Active Sessions**（`V$SYSMETRIC`）、SQL 响应时间、buffer busy waits |
| cache | Buffer Cache 命中率、Library Cache 命中率、Dictionary Cache 命中率 |
| lock | 阻塞会话数（`V$SESSION.blocking_session`）、`enq: TX - row lock contention` 等待时长、最长阻塞时长 |
| transaction | Undo 表空间使用率、`ORA-01555` 快照过旧次数、活跃事务数 |
| redo/归档 | Redo 生成速率、`log file sync` 平均等待、日志切换频率、归档生成速率、FRA 使用率、归档失败 |
| capacity | 表空间使用率（`DBA_TABLESPACE_USAGE_METRICS`）、Top-N 段增长、临时表空间使用 |
| replication | DataGuard `apply lag` / `transport lag`、MRP 进程状态 |
| error | `DBA_OUTSTANDING_ALERTS`（按 severity）、ORA- 错误计数、失效对象/索引数 |

Oracle 指标全部是 `dbm_ora_*` 原生指标 + 少量映射到标准层（连接、TPS、命中率、复制延迟），
不做全面标准化 —— Oracle 的 AAS/DB Time 语义在其他库里没有对应物，硬映射只会误导。

### 实际交付（2026-11-25）

| 项 | 结果 |
|---|---|
| 驱动与连接层 | `python-oracledb==2.5.1` **thin 模式**（不需 Instant Client）。thin 只认 `host:port/service_name`，**不支持 SID** —— 所以实例的 `database` 字段在 Oracle 上是 service_name，前端加了独立提示与保存前校验 |
| `OracleExecutor` | 同步驱动整轮丢进线程池；`WITH` 开头的 CTE 必须当查询（判成写操作会 commit 并把结果集丢掉，界面显示「影响 0 行」）；LOB/RAW/DATE 统一转字符串；`ORA-12514/1017/28000/00942`、`DPY-6005` 逐个翻成「下一步该改什么」 |
| 标准层 | 21 项（新增 16 项 Oracle 归属：uptime / 活跃会话 / 峰值连接 / execute count / commits·rollbacks·回滚率 / 死锁 / 锁等待时长·均值 / 全表扫描 / 磁盘排序 / 命中率 / 缓冲池用量 / 平均响应时间） |
| 原生层 | 17 项 `dbm_ora_*`：实例 OPEN 状态、游标使用率、进程使用率、阻塞会话数、最长阻塞时长、硬解析占比、Redo 生成量、**AAS**、DB CPU 占比、SGA / PGA、Library Cache 命中率、UNDO 使用率、最满表空间、DG 传输延迟、失效对象、未处理告警 |
| 覆盖度 | 语义适用 49（38 adapter + 11 平台）/ 已采 38 / **覆盖率 100%** / 缺口清单为空 / 云对齐率 `null`（未建 Oracle 云基准） |
| 趋势图 | 新增 17 条 `ora_*`；顺带补了标准层 `cache_hit_ratio` 的趋势入口（原来只指向 MySQL 专属的 `dbm_innodb_*`，PG/Oracle 都画不出来），并用 `exclude_db_types` 避免 MySQL 上出现两张重复图 |
| 告警模板 | 13 → **29 条，全部可出数**。新增项按「Oracle 实际会死人」的形态选：AAS 超核数、进程数打满（ORA-00020）、游标打满（ORA-01000）、单个表空间打满、最长阻塞时长、DG 传输延迟、未处理告警 |
| 已知边界 | `DBA_TABLESPACE_USAGE_METRICS` / `DBA_OUTSTANDING_ALERTS` 要 `SELECT_CATALOG_ROLE`，云上常不给 → **读不到就不输出**；`V$SYSMETRIC` 不可读时命中率与 DB CPU 从 `V$SYSSTAT` 折算、AAS 不输出（单次采样拿不到速率）；`DBA_TABLESPACE_USAGE_METRICS` 不含 TEMP 表空间 |
| 回归 | `tests/oracle_regression.py` **185 项**（12 组折算边界：视图全缺 / SYSMETRIC 缺失降级 / 非 DG / DG 值为 NULL 或为 0 / 负延迟 / `limit_value=UNLIMITED` / 分母为 0 / MOUNTED / 表空间缓存）；`run_all` 16 套件全绿 23.9s |

**⚠️ 未真机验证**：本机无 Oracle 环境。以下 5 项须在真实库核对，已列入待办：
`V$SYSMETRIC` 的 `Database CPU Time Ratio` 是否直接给百分比（代码按百分比直取，不再 ×100）、
`V$SGASTAT` 中 `name='buffer_cache'` 在 11g/19c/23ai 是否都存在、
`V$DATAGUARD_STATS.value` 在 19c 上的实际返回形态、
`DBA_TABLESPACE_USAGE_METRICS.used_space` 的块单位与 `db_block_size` 是否恒等、
`oracle_maintained` 列在 11g 上不存在时的降级路径。

---

## 八、前端与消费侧改造（M2）✅ 已完成

1. **指标目录页** `/aiops/metric-catalog`：按库类型 → 类别 → 指标展开，显示是否已采集、最近一次采集值、单位、是否可配告警。数据来自 `GET /api/v1/metrics/catalog`。
2. **趋势图按可用性渲染**：`MonitorView` / `ExplorerView` 不再硬编码 15 张图，改为「该实例支持的指标」动态生成。
3. **健康分改造**：维度从 5 个改为「按库类型配置的维度集」，且**无指标维度不计入分母**（改造前按满分计入，是「看起来 100 分其实没测」的根源）；`disk` 维度口径从「数据量绝对值 10/20GB」改为「数据盘使用率 70%/90%」。
4. **告警规则模板**：按库类型各一套默认规则，落库到 `alert_rules`（改造前 0 条，规则链路实际未工作）。

### 实际交付

| 项 | 结果 |
|---|---|
| 指标目录页 | 12 种库类型切换（未接入显式标「未接入」）；语义适用 / 已采集 / 覆盖率 / 云对齐率 / 待接入 五张卡片；14 个类别分组 + 层级/类型/云对齐项/最近值/状态列；「不显示实时值」开关（关闭时不打 VM） |
| 实时值 | 新增 `GET /metrics/live?instance_id=`，一次 VM 查询取该实例全部 `dbm_*` 即时值；VM 不可用返回 `degraded=true` 而不是 500 |
| 健康分 | 分母只算已覆盖维度，权重按覆盖维度归一化（`coverage_ratio` 一并返回）；磁盘改 `dbm_disk_used_pct`（70% 预警 / 90% 危险）；页面显示「已覆盖 4/5 维（85%）」+ 未覆盖维度原因条 + 雷达图只画已覆盖维度 |
| 规则模板 | 新表 `alert_rule_templates`（seed 幂等，改阈值重启即生效）；`/alerts/templates`、`/templates/status`、`/templates/seed`、`/templates/apply` 四条路由；apply 默认跳过「已有同名规则」与「当前采集不到」的指标并逐条给出原因，`overwrite=true` 才覆盖阈值 |
| 模板数量 | MySQL 18 / PostgreSQL 14 / OceanBase 17 / Oracle 29 —— **四套全部可出数**（`metric_available` 逐条校验，回归断言不可用项为空）。Oracle 新增 AAS 超核数、游标/进程打满、表单空间打满、最长阻塞、DG 传输延迟、未处理告警 |
| 回归 | 新增 `tests/m2_regression.py` 74 项；`run_all` 13 套件全绿 31.9s |

### M2 挖出的两个真实缺陷

1. **`last_over_time(rate(x[5m])[30s])` 在 VictoriaMetrics 上返回空向量**（不报错）。
   健康分因此把「慢查询率」判成「未采集」，5 维恒少 1 维。派生指标必须直接查询，不能套
   `last_over_time` —— 修复方式是给取数函数加 `derived=True`，并在回归里断言不再出现子查询。
2. **健康分雷达图一直是空白**：`load()` 里先 `health=res` 再 `nextTick` 后画图，但
   `v-if="loading"` 优先级高于 `v-else-if="health"`，此时雷达容器还没进 DOM，
   `radarEl` 为 null，`renderRadar` 静默 return。控制台无任何报错，右侧只剩一块空卡片。
   修复：先关 `loading` 再 `nextTick` + 画图。


---

## 八之二、PostgreSQL 接入（M3）✅ 已完成

### 采集能力

| 层 | 指标 | 来源 |
|---|---|---|
| 标准层（13） | uptime / 连接数 / 活跃连接 / 最大连接 / QPS / 慢查询数 / 慢SQL占比 / 提交 / 回滚 / 回滚率 / 缓存命中率 / 死锁 / 行锁等待 / 主备延迟 / 复制线程 / 数据量 / 磁盘使用率 | `pg_stat_database`、`pg_stat_activity`、`pg_locks`、`pg_settings`、`pg_stat_replication` |
| PG 原生层（7） | 事务ID年龄 / 空闲事务 / 长事务 / WAL 生成量 / 临时文件写入 / 索引缓存命中率 / 复制延迟（字节） | `pg_database`、`pg_stat_activity`、`pg_stat_wal`、`pg_stat_database` |

**QPS 与慢查询只在 `pg_stat_statements` 可用时输出**。该扩展需要
`shared_preload_libraries` + `CREATE EXTENSION`，云上常被关闭；没有就**不输出**，
不用 `tup_returned` 之类的行数冒充「查询数」——那会让 QPS 曲线看着正常但量纲全错。

### PG 独有的三个失效模式（MySQL 没有）

1. **事务 ID 回卷**：PG 用 32 位 xid，累计约 20 亿次写事务后必须 VACUUM FREEZE，
   否则数据库**停止接受写入**。`dbm_pg_xid_age` 是 PG 最该盯的单一指标。
2. **空闲事务**：`idle in transaction` 会话长期持有 snapshot，阻塞 autovacuum 回收死元组
   → 表膨胀 → 磁盘暴涨。MySQL 的 `SHOW PROCESSLIST` 里没有等价状态。
3. **WAL 字节积压**：比「延迟秒数」准确 —— 秒数是瞬时采样，字节差反映真实积压。

### 已修的坑

- `blks_hit=0, blks_read=0`（刚启动无访问）时分母为 0：**不输出**而不是输出 1.0/0.0。
  这正是 M1 在 StarRocks 上踩过的坑（命中率恒 100%），PG 上同样存在。
- 备库长时间无新事务时 `pg_last_xact_replay_timestamp()` 是「很久以前」，
  直接算会报「延迟 3 小时」；**字节差为 0 时延迟归 0**。
- `pg_stat_wal` 在 PG13 及以下不存在 → 捕获后跳过，不影响其他指标。
- `pg_stat_statements` 未 preload 时查询报错 → 标记不可用并缓存 5 分钟，避免日志刷屏。

### 真机验证（阿里云 RDS PostgreSQL 18.6，2026-11-24）

| 项 | 结果 |
|---|---|
| 直连采集 | 19 项出数（24 项声明中：3 项因「无下游复制」不输出、1 项因「远程实例无本地磁盘」不输出、1 项因 `calls=0` 不算比例） |
| `/metrics?target=` 抓取 | HTTP 200，`dbm_up 1`、`dbm_exporter_errors_total 0`，无任何 MySQL 指标串味 |
| 目录页 | 语义适用 35 / 已采集 24 / 覆盖率 100% / 云对齐率 `null`（未建 PG 基准） |
| 健康分 | 3/5 维覆盖：连接、慢查询、行锁；磁盘（远程）、复制（单实例）显式未覆盖 |
| 回归 | `tests/pg_regression.py` 91 项，真机段 8 项全部跑通，0 跳过 |

真机一上来就抓出两个**假连接永远测不出**的缺陷，都是「视图/列名想当然」：

1. `idx_blks_hit` / `idx_blks_read` **不属于** `pg_stat_database`（它们在
   `pg_statio_all_indexes`）。写进同一条 SQL 后整条查询报 `column does not exist`，
   被 `except` 吞掉 → 一次丢掉提交数、回滚数、死锁、缓存命中、临时文件 5 个指标，
   页面表现是「PG 什么都没采到」。
2. `datallowconn` 属于 `pg_database`，不在 `pg_stat_database`。过滤条件写错视图，
   同样整条查询失败。改成 join 后 `xact_commit` 才开始出数。

教训：**假连接只能验证「给定行怎么折算」，验证不了「这个列到底存不存在」**。
列名/视图名必须真机核对，或用 `information_schema.columns` 建断言。

### 回归

`tests/pg_regression.py` 91 项：声明一致性（EMITS ↔ 注册表 ↔ 目录无静默缺口）、
14 组折算边界（假连接精确构造分母为 0 / NULL / 查询报错 / 备库空闲 / uptime 缺失）、
SQL 视图正确性（不得把 `idx_blks_*` 写进 `pg_stat_database`、库过滤走 join）、
HTTP 三接口、真机可选（未配 `DBM_PG_HOST` 时显式 SKIP，不算通过）。

---

## 八之三、OceanBase 接入（M4）✅ 代码完成 / ⚠️ 未真机验证

### 为什么必须独立 adapter

OB 是 MySQL 协议，但**不是 MySQL**：没有 InnoDB、没有 `SHOW SLAVE STATUS`、没有 binlog。
M0~M3 期间 OB 一直复用 `MySQLAdapter`，结果是 OB 实例的页面「几乎全空」而没有任何提示 ——
`SHOW GLOBAL STATUS` 里那几个兼容变量能取到，其余全部静默为空，
界面上分不清「没采到」和「值就是 0」。

所以 M4 的做法是：**不复用 MySQL 的采集函数**，只复用 `_flt/_ratio/_pct` 纯工具，
标准层每一项都显式写出「在 OB 上取哪个源」。复用会顺带把
`dbm_full_scan_total`（`Select_scan`）、`dbm_log_waits_total`（`Innodb_log_waits`）
这类 MySQL 专属指标输出到 OB 上，指标名里的语义从此不再成立
（M1 在 StarRocks 上踩过同一个坑）。

### 采集能力（30 项）

| 层 | 指标 | 来源 |
|---|---|---|
| 标准层（17） | uptime / 连接数 / 活跃连接 / 最大连接（当前·峰值）/ QPS / 慢查询数 / 慢SQL占比 / 提交 / 回滚 / 回滚率 / 读·写QPS / 打开表数 / 行锁等待 / 数据量 / 磁盘使用率 | `SHOW GLOBAL STATUS`（失败退 `information_schema.GLOBAL_STATUS`）、`V$OB_LOCKS`、`information_schema.TABLES` |
| OB 原生层（13） | MemStore 已用·使用率·冻结次数 / 租户内存水位 / UNIT CPU·内存配额 / 无主日志流数 / observer 数据盘 / 非 ACTIVE 节点 / 合并未完成数 / 慢SQL数·错误率·排队耗时 | `V$OB_MEMSTORE`、`V$OB_TENANT_MEMORY`、`V$OB_UNITS`、`V$OB_LS_LOCATIONS`、`DBA_OB_SERVERS`、`__all_virtual_disk_stat`、`DBA_OB_MAJOR_COMPACTION`、`V$OB_SQL_AUDIT` |

**OB 独有的三个失效模式（MySQL 一条都没有）**

1. **MemStore 冻结**：写入先进内存 memstore，超过上限触发转储并**冻结写入**。
   表现为「SQL 突然全部超时」而连接数、QPS、CPU 全部正常 —— 最容易被误判成网络问题。
2. **合并（major compaction）卡住**：合并是 OB 回收多版本的唯一途径，长期不完成会让
   磁盘只增不减，最终写不进去。日常应接近 0，只在合并窗口内短暂 > 0。
3. **日志流（LS）无 LEADER**：4.x 用日志流承载分区，某个 LS 没有 LEADER 时其上的分区
   **直接不可写**（不是变慢），且不会体现在连接数与慢查询里。

### 三个实现决定

| 决定 | 理由 |
|---|---|
| **候选视图链**：`V$OB_*` → `GV$OB_*` → `CDB_OB_*` → `DBA_OB_*`，逐条 try | 系统视图的可用性随版本与租户类型差异极大（业务租户通常读不到集群级视图）。全部失败只跳过该组指标，不影响其他组 |
| **列名别名匹配**（`_pick`，大小写无关） | 4.x 各版本改过 `memstore_used`/`memstore_size`、`used_size`/`data_used_size` 这类列名。少一列只丢一个指标，不会整条 SQL 报错后静默丢一片（M3 在 PG 上正是被 `idx_blks_hit` 坑掉 5 个指标） |
| **窗口型数据声明为 gauge** | `V$OB_SQL_AUDIT` 是环形缓冲，条数会**下降**。慢 SQL 数 / 错误率 / 排队时间必须是「近 5 分钟窗口」，名字不能带 `_total`，否则 `rate()` 会在审计表被清理时算出负值 |

`GV$` 变体一律带 `tenant_id = effective_tenant_id()`：直接 SUM 会把其他租户的量算进来，
而「口径错了但看起来正常」的数字比没有数据更糟。连不上该函数的版本直接跳过该变体。

### 明确未实现的 7 项（`OceanBaseAdapter.KNOWN_GAPS`）

| 指标 | 原因 |
|---|---|
| `dbm_deadlocks_total` | OB 没有 `Innodb_deadlocks`；死锁需读内部表 `__all_virtual_deadlock`，语义待核对 |
| `dbm_tmp_disk_pct` / `dbm_sort_disk_pct` | 没有 `Created_tmp_disk_tables` / `Sort_merge_passes` 计数器 |
| `dbm_lock_wait_seconds_total` / `dbm_lock_wait_avg_seconds` | 没有 `Innodb_row_lock_time` 累计量（`V$OB_LOCKS` 只有当前等待） |
| `dbm_replication_delay_seconds` | 需 `GV$OB_LOG_STAT` 的 scn 差换算成秒，换算口径未定，不猜 |
| `dbm_repl_thread_up` | OB 无 io/sql 线程；用 `dbm_ob_ls_leader_missing` 表达同一件事 |

覆盖度口径：adapter 范围 37 项（24 标准 + 13 原生）、已采 30 项 → **81.1%**；
云对齐率 `null`（未建 OB 基准）。`coverage()` 新增 `missing` 字段返回缺口名单，
回归断言它与 `KNOWN_GAPS` **逐项相等** —— 补上了或又漏一项都会变红。

### ⚠️ 尚未在真实集群上验证

本机没有 OB（无 Docker、无可连集群），所以这 13 项原生指标**只做了离线验证**。
已知风险按严重度排序（真机第一步就该核对）：

1. `__all_virtual_disk_stat` 的列名（`used_size`/`total_size`）与可读性（通常仅 sys 租户）；
2. `V$OB_COMPACTION_PROGRESS` / `DBA_OB_MAJOR_COMPACTION` 的 `status` 取值集合；
3. `V$OB_LS_LOCATIONS` 在 4.2 的列名（`ls_id`/`role`）；
4. `V$OB_SQL_AUDIT.is_inner_sql` 列是否存在（没有会降级到不过滤的变体，口径略宽）；
5. `V$OB_MEMSTORE` 的 `memstore_used`/`memstore_limit`。

验证命令（连不上就显式 SKIP，不算通过）：

```bash
cd backend && source venv/bin/activate
DBM_OB_HOST=... DBM_OB_PORT=2881 DBM_OB_USER=root@sys DBM_OB_PASSWORD=... \
  DBM_OB_DB=oceanbase python tests/ob_regression.py
```

**用哪个租户连很关键**：业务租户只能拿到本租户的 MemStore / UNIT / 审计数据
（这是大多数场景想要的）；集群级指标（observer 状态、数据盘、合并）需要 sys 租户。

### 回归

`tests/ob_regression.py` 139 项：

- **A 声明层**：EMITS ↔ 注册表 ↔ 目录一致、13 项原生指标只支持 oceanbase、
  「EMITS 每项在源码出现 ≥2 次」（抓「声明了但没写采集」）、缺口清单与 `coverage.missing` 相等、
  无 `dbm_mysql_*` 赋值；
- **B 折算**：12 组边界 —— 分母为 0 不输出百分比但保留 0 值、视图缺失只丢该组、
  `GV$` 必须带租户过滤、小写/改名别名都能取到、未知合并状态算异常、
  审计零样本不输出、`is_inner_sql` 列缺失时降级、`SHOW STATUS` 不可用退到 information_schema、
  数据量缓存命中不回表；
- **C HTTP**：catalog / coverage / trends / 模板四接口（OB 模板 17 条全部可出数）；
- **D 真机**：可选，未配 `DBM_OB_HOST` 时 SKIP。

---

## 八之四、MongoDB / Redis / ClickHouse / DM8 接入（M6）✅ 代码完成 / ⚠️ 未真机验证

M6 之前这四类库在指标目录里的「语义适用」分别是 12 / 12 / 11 / 16 项，其中 11 项是平台
指标（up / 宿主机），真正与库有关的最多 1 项（连接数）。页面上等于空白，而实例列表里
它们都是「已支持」的类型 —— 这是比缺功能更糟的状态：用户以为在监控，其实什么都没采。

### 为什么不能互相复用

| 库 | 如果复用 MySQL adapter 会怎样 |
|---|---|
| MongoDB | 只有一个 `ping`。`serverStatus` 的 WiredTiger 缓存、oplog 窗口、opcounters 全都拿不到 —— 而这三样正是 MongoDB 的全部失效模式 |
| Redis | `INFO` 与 `SHOW GLOBAL STATUS` 毫无关系。内存、淘汰、阻塞、复制链路全在 INFO 里 |
| ClickHouse | 走的是 HTTP 而不是 MySQL 协议；`system.metrics`（瞬时）与 `system.events`（累计）语义相反 |
| DM8 | Oracle 兼容视图，但参数表是 `V$DM_INI` 而不是 `V$PARAMETER`，驱动是 `dmPython` |

### 采集能力（93 项 = 45 标准 + 48 原生）

| 库 | 标准层 | 原生层 | 覆盖率 |
|---|---|---|---|
| MongoDB | 11 | 13：`connections_available` / `wt_cache_used_pct` / `wt_cache_dirty_pct` / `wt_cache_max_bytes` / `queue_depth` / `cursors_open` / `asserts_total` / `page_faults_total` / `net_in·out_total` / `oplog_window_seconds` / `index_size_bytes` | 24/24 = 100% |
| Redis | 7 | 16：`used_memory` / `used_memory_rss` / `memory_used_pct` / `mem_fragmentation_ratio` / `blocked_clients` / `evicted_keys` / `expired_keys` / `rejected_connections` / `ops_per_sec` / `keys` / `connected_slaves` / `slowlog_len` / `rdb_last_bgsave_ok` / `aof_enabled` / `latest_fork_seconds` / `cluster_state_ok` | 23/23 = 100% |
| ClickHouse | 12 | 15：`memory_used` / `data_size` / `rows` / `parts_count` / `merges` / `mutations` / `replicas_readonly` / `replicas_queue` / `mark_cache_hit` / `uncompressed_cache_hit` / `failed_queries` / `slow_queries_recent` / `query_error_ratio` / `longest_query` / `delayed_inserts` | 27/27 = 100% |
| DM8 | 15 | 4：`instance_ok` / `arch_mode_on` / `tablespace_max_used_pct` / `session_waiting` | 19/20 = 95%（复制延迟进缺口） |

顺带补了两个「支持了但采不到」的库类型：**greenplum / openGauss 复用 PG adapter**
（之前 `adapter_for()` 返回 None，目录恒为 0%，而它们跑的就是 PG 协议、
`pg_stat_database` 等视图都在）。语义归属同步展开到 16 项标准指标。

### 五个「补 0 就会误导」的地方

1. **MongoDB 没有静态连接上限**。`maxIncomingConnections` 默认无限，容量由
   `connections.available` 实时决定。硬塞一个常量当 `dbm_connections_limit`
   会让「连接使用率」永远算错，所以 mongodb **不声明**该标准指标，
   改用 `dbm_mongo_connections_used_pct`（分母 current+available）。
2. **Redis `maxmemory=0` 是不限制**。没有分母就不输出使用率 —— 输出 0% 会让
   「内存告急」类告警永远不触发。
3. **Redis 链路断开时不算延迟**。`master_last_io_seconds_ago` 在断链后会一直涨，
   与「延迟 3600 秒」混在一起会掩盖真正原因，所以只在 `master_link_status=up` 时输出。
4. **ClickHouse `system.metrics` 是瞬时值**。`Query` 是「正在跑的查询数」，
   当 counter 算 `rate()` 会得到负值；吞吐必须取 `system.events`。
5. **ClickHouse `query_log` 可关闭**。关闭时慢查询与错误率整组不输出；
   窗口内零样本也不输出比例 —— 0% 会被读成「一切正常」。

### 驱动与降级

- **MongoDB** 走 `motor`（已是依赖），`serverStatus` 需要 `clusterMonitor` 角色；
  云上只读账号常没有 → 该组降级，复制与容量部分继续采。
- **Redis** 只读 `INFO`（默认段），不读 `INFO all`：后者要算 commandstats/latencystats，
  在千万级 key 上会占住单线程几十毫秒，采集本身变成抖动源。
- **ClickHouse** 走 HTTP 8123；实例端口填成 **9000 / 9440（原生协议）时自动映射**到
  8123 / 8443（后者 https）—— 这是最常见的「填对了主机连不上」。
- **DM8** 的 `dmPython` 由达梦随安装包分发、**不在 PyPI**。缺驱动时 `adapter_for()`
  返回 None，实例 `dbm_up` 保持 1、只是没有业务指标；不抛异常，否则「驱动没装」
  会表现成「数据库挂了」。装上驱动后覆盖度自动从 0% 变为 95%。

### 回归

`tests/m6_regression.py` **238 项**：

- **A 声明层**：4 类原生指标声明数、EMITS ↔ 注册表 ↔ 目录一致、
  「EMITS 每项在源码出现 ≥2 次」、目录里不出现语义不成立的指标（mongodb 不含
  `dbm_connections_limit`、redis 不含 `dbm_lock_waits_current`、clickhouse 不含 `dbm_binlog_bytes`）；
- **B 折算**：Redis 25 组（`maxmemory=0`、主/从、断链、空 INFO、多 db 求和、cluster 解析）、
  MongoDB 29 组（`serverStatus` 无权限、单机无副本、时钟漂移负延迟、容量缓存、系统库排除）、
  ClickHouse 32 组（端口映射、磁盘按 path 去重、无副本表、`query_log` 关闭、单条 SQL 失败）、
  DM8 30 组（视图全无权限、两套列名、统计项别名、表空间合并、MOUNT、NOARCHIVELOG）；
- **C 注册路由**：缺驱动 / 有驱动两分支、greenplum·opengauss 复用 PG；
- **D HTTP**：catalog / coverage / trends / 模板四接口 × 四类库；
- **E 真机**：`DBM_MONGO_URI` / `DBM_REDIS_HOST` / `DBM_CK_HOST` / `DBM_DM_HOST`，未配显式 SKIP。

### ⚠️ 尚未在真实实例上验证

本机没有这四类实例，以下须在真实环境核对（已列入待办）：

| 库 | 待核对 |
|---|---|
| MongoDB | `metrics.operation.scanAndOrder` 在各版本是否都在（4.4 之后字段名有调整）；`listDatabases` 是否需要 `listDatabases` 权限（Atlas 只读账号可能只给 `clusterMonitor`） |
| Redis | `INFO` 的 `connected_slaves` 在 Cluster 模式下是否为主节点视角；`SLOWLOG LEN` 被 ACL 限制时的降级 |
| ClickHouse | `system.metrics.ContextLockWait` 在 22.x 之前是否存在；`system.query_log` 各版本的 `type` 取值（`QueryFinish` / `ExceptionWhileProcessing`） |
| DM8 | `V$SYSSTAT` 的统计项真名（`execute count` 还是 `EXECUTE_COUNT`）；`V$SESSION` 是 `STATE` 还是 `STATUS`；`V$DM_INI` 的 `MAX_SESSIONS` 是否存在（参数名可能是 `MAX_SESSIONS` 大小写差异） |

---

## 八之五、TiDB / StarRocks / Doris 接入（M7）✅ 代码完成 / ⚠️ 未真机验证

### M7 修的是一类「假覆盖」，不是「缺功能」

M6 结束时 12 种库类型都有 adapter 了，但其中三种是**借来**的：

| 库 | M7 前实际输出 | 原生指标 | 借的 adapter |
|---|---|---|---|
| MySQL | 48 | 12 | MySQLAdapter |
| TiDB | 29 | **0** | MySQLAdapter |
| StarRocks | 18 | **0** | MySQLAdapter |
| Doris | 18 | **0** | MySQLAdapter |

更糟的是 StarRocks / Doris：MySQLAdapter 的第一条 SQL 是 `SHOW GLOBAL STATUS`，
而这两个库**不支持这条语句**，`information_schema` 里也没有 `GLOBAL_STATUS` 表。
也就是说它们从接入至今，除了 `dbm_up` 之外几乎采不到任何东西，
而目录页按 `EMITS` 判断「已采集」，一直显示覆盖正常 —— 页面上是一条平线，
没人能看出「没采到」和「值就是 0」的区别。

这正是 M4 给 OceanBase 拆 adapter 的同一个理由，只是 M6 收尾时没往这三家看。

### 顺带修掉的语义错配

`canonical.py` 原本只用一个哨兵 `SQL_LIKE`（mysql/tidb/starrocks/doris/oceanbase），
等于假设「说得上 MySQL 话的库，MySQL 的指标都成立」。M7 把它拆成三组：

| 常量 | 含义 | 成员 |
|---|---|---|
| `INNODB_LIKE` | 有 InnoDB 存储引擎 | mysql、oceanbase |
| `STATUS_COUNTER_LIKE` | 有 `SHOW GLOBAL STATUS` 全局累计计数器 | mysql、tidb、oceanbase |
| `MASTER_SLAVE_LIKE` | 有主从复制语义（延迟可表达） | mysql、oceanbase、PG 家族、oracle、dm8、mongodb、redis、clickhouse |
| `REPL_THREAD_LIKE` | 有 IO/SQL **线程状态**（比上一行更窄） | mysql、oceanbase、postgresql、redis |

被摘掉的项（现在不会出现在这三类库的目录里）：
TiDB 的 `innodb_buffer_pool_hit_ratio` / `tmp_disk_pct` / `sort_disk_pct` /
`log_waits_total` / `lock_wait_seconds_total` / `lock_wait_avg_seconds` /
`repl_thread_up` / `replication_delay_seconds`；
StarRocks / Doris 再额外摘掉 `questions_total` / `commit_total` / `rollback_total` /
`queries_read_total` / `queries_write_total` / `slow_query_ratio` / `connections_limit`。

> 教训：`dbm_repl_thread_up` 第一版误用了 `MASTER_SLAVE_LIKE`，把 oracle / mongodb /
> clickhouse / dm8 又卷了回来，三套旧回归立刻变红（oracle 覆盖率 100% → 97.4%、
> m6 缺口多出 1 项）。所以拆出了更窄的 `REPL_THREAD_LIKE`。
> **「能表达延迟」不等于「有线程状态」**。

### 采集能力（64 项 = 31 标准 + 33 原生）

| 库 | adapter 范围 | 已采集 | 原生 | 覆盖率 | 缺口 |
|---|---|---|---|---|---|
| TiDB | 33 | 32 | 12 | 97.0% | 1：死锁 |
| StarRocks | 17 | 15 | 11 | 88.2% | 2：uptime、慢查询 |
| Doris | 15 | 13 | 9 | 86.7% | 2：同上 |

**TiDB 原生（12 项）** —— 关键不是「像不像 MySQL」，而是 TiDB 真正会出事的形态：

| 指标 | 为什么必须有 |
|---|---|
| `store_down` / `store_used_pct` / `store_region_count` | store 是副本落点，掉线时多副本仍可服务但**已失去冗余** |
| `region_no_leader` / `region_peer_down` | 无主 region 的读写**直接失败或长时间重试**，QPS/连接数全正常 |
| `gc_safe_point_age_seconds` | GC 停住 → MVCC 历史版本只增不减 → TiKV 磁盘只涨不降 |
| `ddl_jobs_pending` / `ddl_job_max_age_seconds` | DDL 是串行的，一个 job 卡住会阻塞后面**所有** DDL，业务侧表现为「发布卡住」 |
| `trx_lock_waiting` / `trx_max_mem_bytes` | 前者映射成 `dbm_lock_waits_current`（TiDB 没有 Innodb 行锁计数）；后者抓「一个跑批把集群拖慢」 |
| `slow_query_recent` / `coprocessor_wait_avg_seconds` | Cop 等待高说明慢在等 TiKV，**加索引没用** |

**StarRocks 原生（11 项）**：`fe_down`、`backend_down`、`backend_count`、
`backend_used_pct`、`disk_skew_pct`、`tablet_count`、`tablet_skew_ratio`、
`partition_count`、`unhealthy_tablet`、`load_pending`、`load_failed_recent`。
**Doris 原生（9 项）**：同上减去两条导入指标。

### 四个「补 0 就误导」的地方

| 场景 | 处理 | 为什么 |
|---|---|---|
| StarRocks / Doris 只有一个 BE | 不输出 `tablet_skew_ratio` / `disk_skew_pct` | 单节点没有分布可言，输出 1.0 或 0% 会让人以为「分布很均匀」 |
| `information_schema.loads` 窗口内 0 条 | 不输出 `load_failed_recent` | 0 是「这段时间没有导入」，不是「导入都成功了」 |
| TiDB `SLOW_QUERY` 窗口内 0 条 | 慢查询数与 Cop 等待都不输出 | 慢日志关闭时表是空的，报 0 会变成「今天一条慢查询都没有」 |
| TiKV `capacity` 合计为 0 | 不输出 `store_used_pct` | 没有分母，不补 0% |

另外两个纯取值陷阱，各写了一次、各有一条断言：

- `Alive` 返回字符串 `"true"` / `"false"`，`bool("false")` 是 `True` ——
  直接 `if alive` 会把「BE 全挂」显示成 0 个 down。
- `UsedPct` / `MaxDiskUsedPct` 返回 `"8.23 %"`（带空格和百分号的字符串），
  `float()` 抛异常 → 被兜底吞掉 → 静默没有这个指标。

### 为什么 StarRocks 与 Doris 共用声明、不共用采集

两者同源，SHOW PROC 协议与列名一致，所以声明由 `specs/_olap.py` 的
`build_olap_metrics(prefix, db_type, engine, load=)` 生成；
**采集仍分别写在 `adapters/starrocks.py` 与 `adapters/doris.py`**。
两个产品的版本已经分叉（Doris 没有 `information_schema.loads`），
共用采集函数会让「改一个库、静默影响另一个库」。

`/cluster_balance` 的解析也做成三形态兼容：列名含 `pending`（`<pending>` / `pending_tablet`）、
或「键名在值里、数字在第二列」（`{"Item": "PendingTabletNum", "Count": 5}`）。
写死行号或列名会在版本升级后静默取到别的数字。

### 回归（`tests/m7_regression.py`，252 项）

- **A 声明层**：原生数量、EMITS 双向一致、EMITS 每项有采集代码、缺口清单 == `coverage().missing`、
  目录**不含**语义不成立的项（8 项 × tidb / 9 项 × sr,doris）、mysql 目录未被误削；
- **B 折算**：解析器（百分号 / 容量单位 / Alive 真假 20 组）、
  SR 10 组（双 BE、单 BE、无 Alive 列、视图无权限、分区无列、两形态 balance、FE、PROCESSLIST 三种、导入三种）、
  Doris 6 组、TiDB 12 组（safepoint 三种格式 + 非法、DDL 零积压、TIDB_TRX 缺失、
  慢日志为空、region 无主、store 两套列名、容量为 0）；
- **C 注册路由**：三类库各自路由、mysql 仍是 MySQLAdapter、未知类型 None、EMITS 不串名前缀；
- **D HTTP**：catalog / coverage / trends / templates × 三类库 + 趋势不串库 + `/unsupported` == KNOWN_GAPS；
- **E 真机**：`DBM_TIDB_HOST` / `DBM_SR_HOST` / `DBM_DORIS_HOST`，未配显式 SKIP。

### ⚠️ 尚未在真实实例上验证

| 库 | 待核对 |
|---|---|
| TiDB | `TIKV_STORE_STATUS` / `TIKV_REGION_PEERS` 是否都需要 `PROCESS` 权限；`mysql.tidb` 的 `tikv_gc_safe_point` 格式在 5.x/6.x/7.x 是否一致（当前兼容 `%Y%m%d-…%z` 与 `%Y-%m-%d …%z` 两种）；`TIDB_TRX` 需 4.0.7+；`DDL_JOBS.start_time` 在极老 job 上是否为 NULL |
| StarRocks | `SHOW PROC '/backends'` 的 `MaxDiskUsedPct` 在 2.x / 3.x 是否都带 `%`；`/cluster_balance` 的实际形态（三形态兼容已覆盖，但没见过 3.x 真实输出）；`information_schema.loads` 需 2.4+ |
| Doris | `SHOW PROC '/backends'` 在 1.2 / 2.0 的列名差异；`SHOW PROCESSLIST` 是否有 `Command` 列（无此列时只出连接总数）；`/cluster_balance` 的实际形态 |

---

## 八之五、真机验证（2026-11-28）：M1~M7 的第一次端到端核对

上面的「待核对」清单，2026-11-28 用阿里云 ECS 实验环境的 8 个实例核掉了一部分。
完整报告见 **`docs/REAL-ENV-VERIFY-2026-11-28.md`**，这里只留结论与影响。

验证方式是让**真实 adapter 连真库**跑一遍，对照 `EMITS` / `KNOWN_GAPS`，
新增 `tests/real_env_verify.py`（凭据走 `DBM_REAL_ENVS` 环境变量，不落仓库）。
退出码 1 的条件是「声明了却采不到，且既不在条件性清单也不在 `KNOWN_GAPS`」。

| 库 | 版本 | 声明 | 能力覆盖 | 本次实采 | 结论 |
|---|---|---:|---|---:|---|
| MySQL | 8.0.42 | 48 | 100% | 44 | 通过（4 项条件性） |
| PostgreSQL | 18.7 | 24 | 100% | 17 | 通过，但修掉回滚率双重换算 |
| Redis | 7.4.1 | 23 | 100% | 20 | 通过，但修掉键数永久缺失 |
| MongoDB | 8.0.9 | 24 | 100% | 22 | 通过，但先修掉 motor/pymongo 冲突 |
| TiDB | 8.5.8 | 32 → **19** | 97.0% → **57.6%** | 16 | **8.5 已无 MySQL 兼容计数器** |
| OceanBase | 4.4.2.1 | 30 → **19** | 81.1% → **51.4%** | 11 | **SHOW GLOBAL STATUS 只剩 2 行** |
| DM8 | 社区镜像 | 19 | — | — | 5236 未开放，未验证 |

> 上表是 M7.5 首次真机验证的**当时**结论。TiDB / OB 的覆盖率在 M7.6 补采后
> 分别升到 84.8% / 62.2%（见里程碑表的 M7.6 行与
> `docs/REAL-ENV-VERIFY-2026-11-28.md` 第八节）—— 那次下降是纠偏，这次上升是真补。

六个用离线回归测不出来的缺陷：

1. `motor==3.4.0` 与 `pymongo 4.17` 不兼容 → MongoDB 查询页 / 监控 / 采集**同时失效**，
   且应用启动不报错（`db_executor` 在函数内导入）。修：`motor==3.7.1` + 钉住 pymongo。
2. PG / Oracle 的 `rollback_ratio`、PG 的 `slow_query_ratio` 在 adapter 里乘了 100，
   而 promql 也乘 100 → 回滚率告警永久触发、命中率告警永不触发。修 3 处。
3. Redis 键数：`redis-py` 5.x 把 `INFO` keyspace 解析成嵌套字典，代码只认字符串 →
   真机 `dbsize=102` 而指标缺失。
4. TiDB 8.5：`SHOW GLOBAL STATUS` 只剩 16 项，且 `LIKE 'X'` 返回**空集而非报错**，
   18 项声明永远采不到而覆盖率仍显示正常。修：连接数走 `PROCESSLIST`，14 项进缺口。
5. TiDB 容量是 `'20GiB'` 字符串；`TIDB_TRX` 空表 `SUM` 为 NULL；慢日志 0 条被当成
   「没采到」—— 三者都让指标静默消失。
6. OB 的 `information_schema.TABLES.data_length` 恒为 0，输出 0 等于宣称「库是空的」。

结论写在方法论层面：**`EMITS` 是手写常量，不是事实**；离线回归会把错误口径固化成
预期（PG 的 `0.99`、OB 的 `30/37` 都这样绿过）；协议兼容 ≠ 指标同源，而
「语句支持但只剩个壳」比「语句不支持」更难发现。

---

## 九、里程碑与验收

| 阶段 | 内容 | 改动面 | 验收 |
|---|---|---|---|
| **M0** | MetricSpec + registry + adapter 骨架，现有 23 指标平移 | 后端 4 文件新增、1 文件改写 | `/metrics` 输出与改造前一致；10 套自测全绿 |
| **M1** | MySQL 对齐云厂商：24 标准 + 12 原生；趋势指标 15 → 36 项且按库类型下发 | 后端 adapter + TREND_METRICS + `/metrics/trends` + 前端动态下拉 | 真实实例 47 项出数；新增回归 51 项；云对齐 93.0% |
| **M2** | 指标目录页 + 动态趋势图 + 健康分改造 + 规则模板落库 | 前端 3 页 + 后端 catalog/live/模板 6 条路由 | ✅ 非 MySQL 实例不再出现空图；健康分显式「已覆盖 4/5 维」；MySQL 实例一键写入 18 条规则 |
| **M3** | PostgreSQL adapter + 7 项 PG 原生指标 | 后端 adapter + specs + 趋势 7 项 | ✅ 云上 PG 18.6 真机出数 19 项、`/metrics` 抓取 200；91 项回归（真机段 8 项已跑通，不再 SKIP） |
| **M4** | OceanBase adapter（租户维度） | 后端 adapter + specs + 趋势 13 项 + OB 告警模板 7 条 | ✅ 30 项已采集（13 原生：MemStore/合并/无主 LS/审计）；7 项缺口显式列出；139 项回归。**真机未验证**（无 OB 环境），列出 5 项须核对项 |
| **M5** | Oracle：executor + 前端类型 + adapter | 新增 `oracledb` 依赖 + `OracleExecutor` + 3 处映射 + specs/adapter/趋势 17 项 + 模板 29 条 | ✅ 38 项已采集（17 原生：AAS / SGA·PGA / 游标 / 进程 / 阻塞链 / 表空间 / DG 传输延迟）；185 项回归。**真机未验证**，5 项须在真实库核对 |
| **M6** | MongoDB / Redis / ClickHouse / DM8 adapter + greenplum·opengauss 复用 PG | 后端 4 个 specs + 4 个 adapter + 趋势 39 项 + 模板 59 条 + 3 处断言修正 | ✅ 93 项已采集（48 原生：WT 缓存/oplog、内存与阻塞、parts 与副本只读、表空间与归档）；238 项回归。**真机未验证**（本机无这四类实例，DM8 还缺 dmPython） |
| **M7** | TiDB / StarRocks / Doris 独立 adapter + 拆掉 `SQL_LIKE` 哨兵 | 后端 3 个 specs（+1 个共用构造器）+ 3 个 adapter + 趋势 30 项 + 模板 50 条 + canonical 12 处语义归属修正 | ✅ 60 项已采集（32 原生：region/peer、GC safepoint、DDL 卡住、大事务、BE/tablet/导入）；252 项回归。三类库的「假覆盖」清零，缺口全部进 `KNOWN_GAPS`。**真机未验证** |

顺序说明：**PG 先于 Oracle**，因为已有 `PostgreSQLExecutor`、无新依赖、指标视图成熟，
可以先把「多库 adapter 框架」在低风险环境跑通；Oracle 需要新驱动 + 新连接层，放在框架稳定后。

---

## 十、已确认的四个决策（2026-11-24）

| 决策 | 结论 |
|---|---|
| 对齐基准 | **阿里云 RDS 标准监控**为准（腾讯云 CDB 独有项不并集，那是云产品自身组件指标） |
| 库类型优先级 | **PG → OB → Oracle**（PG 已有 executor、零新依赖，先把多库框架跑通） |
| 标准化程度 | 独有指标**只放原生层**（OB 合并/租户、Oracle AAS 不硬映射进标准层） |
| 采集方式 | **继续直连 SQL 采集**（不引入 mysqld_exporter / postgres_exporter） |
