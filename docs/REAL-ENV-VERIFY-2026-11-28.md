# 真机采集验证（2026-11-28）

用阿里云 ECS `101.132.100.253` 上的实验环境（8 个实例）对已实现的采集器做了一次
端到端核对：**让真实 adapter 连真实库跑一遍**，对照 `EMITS` 与 `KNOWN_GAPS`，
检查字段名、单位、以及「声明了但采不到」。

不是离线回归的替代：`tests/m2~m7` 证明的是**逻辑**对（假游标、假 INFO 字典、
假 serverStatus），本文证明的是**字段名与语义**对（真库真版本）。

## 一、环境

| 库 | 版本 | 端口 | 结果 |
|---|---|---:|---|
| MySQL（主） | 8.0.42 | 3306 | ✅ 验证 |
| MySQL（从，复制） | 8.0.42 | 3307 | ✅ 第二轮验证（`repl_thread_up` / 延迟） |
| PostgreSQL | 18.7 | 5432 | ✅ 验证 |
| Redis | 7.4.1 | 6379 | ✅ 验证 |
| MongoDB | 8.0.9 | 27017 | ✅ 验证（修驱动后） |
| TiDB | 8.5.8 | 4000 | ✅ 验证（原实现大面积失效） |
| OceanBase CE | 4.4.2.1 | 2881 | ✅ 验证（原实现大面积失效） |
| Oracle | 19.3.0.0 | 1521 | ✅ 第二轮验证（原实现 11 项采不到） |
| DM8 | 社区镜像 V8 | 5236 | ✅ 第二轮验证（就地编译 `dmPython`，原实现 19 项全丢） |
| ClickHouse / StarRocks / Doris | — | — | 该环境未部署，未验证 |

第一轮（上午，6 个库）用 `tests/real_env_verify.py`；第二轮（下午，Oracle /
MySQL 从库 / DM8）见第六节，其中 DM8 走 `tests/real_env_verify_dm8.py`。

复跑方式（凭据只走环境变量，不落仓库）：

```bash
export DBM_REAL_ENVS='{"mysql":{"host":"...","port":3306,"username":"root","password":"***","database":"labdb"}, ...}'
./venv/bin/python tests/real_env_verify.py            # 全部
./venv/bin/python tests/real_env_verify.py tidb redis # 指定库
```

同一个 `db_type` 要验多台（主库 / 从库）时，在配置里加 `"db_type"` 覆盖路由：

```bash
export DBM_REAL_ENVS='{"mysql-slave":{"db_type":"mysql","host":"...","port":3307,...}}'
./venv/bin/python tests/real_env_verify.py mysql-slave
```

DM8 单独跑（`dmPython` 需就地编译，见第五节）：

```bash
export DBM_DM_HOST=... DBM_DM_PORT=5236 DBM_DM_USER=labuser DBM_DM_PASSWORD='***'
./venv/bin/python tests/real_env_verify_dm8.py
```

退出码 1 的条件是「声明了却采不到，且既不在 `_CONDITIONAL` 也不在 `KNOWN_GAPS`」——
**未解释的缺失必须变红**，这是脚本的核心断言。

## 二、结果对照

| 库 | 声明 | 能力覆盖 | 本次实采 | 未采到的解释 |
|---|---:|---|---:|---|
| MySQL | 48 | 48 / 48（100%） | 44 | 无从库（2）+ 非同机磁盘（1）+ 分母为 0（1） |
| PostgreSQL | 24 | 24 / 24（100%） | 17 | 未装 `pg_stat_statements`（2）+ 单机无复制（3）+ 非同机（1）+ 分母 0（1） |
| Redis | 23 | 23 / 23（100%） | 20 | 单节点无复制（2）+ 非集群（1） |
| MongoDB | 24 | 24 / 24（100%） | 22 | 单节点无 oplog（2） |
| TiDB | 19 | 19 / 33（57.6%） | 16 | 条件性 3 项；14 项进 `KNOWN_GAPS` |
| OceanBase | 19 | 19 / 37（51.4%） | 11 | 需 sys 租户 / sql_audit（7）；18 项进 `KNOWN_GAPS` |
| Oracle 19c | 38 | 38 / 38（100%） | 32 | 无 DG（2）+ PDB 无 SYSMETRIC/RESOURCE_LIMIT/UNDO 行（3）+ 无阻塞（1） |
| MySQL 主从（从库） | 48 | 48 / 48（100%） | 47 | 非同机磁盘（1） |
| DM8 | 19 | 19 / 20（95%） | 18 | 无排序样本（1）；复制延迟进 `KNOWN_GAPS` |

> **「能力覆盖」不等于「本次实采」**。`coverage()` 是静态能力口径（按 `EMITS` 算），
> 条件性缺失（无从库、无慢查询样本、需 sys 租户）会让两者差一截。M7 当时报
> TiDB 97.0%，真机只采到 9 项，差的就是这个口径差 —— 现在两者都打印出来。

## 三、抓到的问题（离线回归 100% 测不出）

### 1. MongoDB 整体不可用：`motor` 与 `pymongo` 版本冲突

`requirements.txt` 只钉了 `motor==3.4.0`，没钉 `pymongo`。全新安装时 pip 解到
`pymongo 4.17.0`，而 motor 3.4 只兼容 `<4.9`：

```
ImportError: cannot import name '_QUERY_OPTIONS' from 'pymongo.cursor'
```

后果不是「少几个指标」：`services/db_executor.py`、`monitor_service.py` 也走 motor，
**MongoDB 查询页、监控、采集同时失效**，而 `db_executor` 是在函数内导入的，
应用启动不报错，只在真正用时炸。离线回归喂假客户端，永远碰不到这条路径。

修复：`motor==3.7.1` + `pymongo>=4.9,<5.0`（已实测 3.7.1 与 4.17.0 共存可用）。

### 2. 回滚率 / 慢查询占比被乘了两次 100

声明层 `unit="ratio"` 是 0~1，趋势层 promql 已经写了 `dbm_rollback_ratio * 100`，
但 PostgreSQL 与 Oracle 的 adapter **又乘了一次**：

```python
values["dbm_rollback_ratio"] = round(ratio * 100.0, 2)   # ← 多余
```

真机证据：PG 18.7 上造了 30 次回滚，adapter 输出 `dbm_rollback_ratio = 6.32`，
而声明单位是 0~1（真实值 0.0632）。再经 promql ×100 变成 632，模板阈值 `gt 20`
**必然永久触发**；反方向的 `cache_hit_ratio lt 99` 则会因为值乘到 9950 而**永不触发**
—— 后者更危险：它看起来「一直很健康」。

修复 3 处：PG 回滚率、PG 慢查询占比、Oracle 回滚率。同时把
`pg_regression` / `oracle_regression` 里断言 `0.99` / `9.09` 的用例改正 ——
那几个断言此前一直「绿」，是把错误口径固化成了预期。

### 3. Redis `dbm_redis_keys` 永远采不到

`redis-py` 4+ 在 `decode_responses=True` 下把 `INFO` 的 keyspace 段解析成
**嵌套字典**：

```python
{'db0': {'keys': 102, 'expires': 0, 'avg_ttl': 0}}   # 实际
{'db0': 'keys=102,expires=0,avg_ttl=0'}              # 代码假设
```

代码只处理字符串形态，于是 `isinstance(raw, str)` 恒为假，键数整条缺失。
真机实测 `dbsize=102`，指标却没有。修复后三种形态（dict / str / bytes）都认。

### 4. TiDB 8.5 已经没有 MySQL 那套状态变量

```
SHOW GLOBAL STATUS                        → 16 行（Ssl_*、Uptime、ddl_schema_version、server_id、tidb_gc_*）
SHOW GLOBAL STATUS LIKE 'Questions'        → 0 行（空集，不是报错）
SHOW VARIABLES LIKE 'max_connections'      → 0
```

M7 的 32 项声明里有 18 项依赖 `Threads_connected` / `Questions` / `Com_commit` /
`Open_tables` 等变量，在 8.5 上**一个都不存在**，真机只采到 9 项。
最坑的是 `LIKE` 返回空集而非错误，降级链把它当成「这条没数据」，
`EMITS` 又照旧声明「已实现」，覆盖率继续显示正常。

修复：
- 连接数改走 `information_schema.PROCESSLIST`（总行数 / `COMMAND != 'Sleep'`）；
- `max_connections=0` 表示**不限制**，不再输出 `dbm_connections_limit`（输出 0 会让
  `current / clamp_min(limit,1) * 100` 炸成几万 %）；
- 14 项移入 `KNOWN_GAPS`，覆盖率从虚报的 97.0% 落到真实的 57.6%。

### 5. TiDB 容量是带单位的字符串

`TIKV_STORE_STATUS.CAPACITY = '20GiB'`、`AVAILABLE = '18.71GiB'`。原代码 `float()` 拿到
`None`，于是 `dbm_tidb_store_used_pct`、`dbm_disk_used_pct` 整组静默缺失。
修复：`parse_size_bytes()` 支持 KiB/MiB/GiB/TiB 与纯数字，实测 `20GiB/19GiB → 5%`。

### 6. TiDB 空表与「测到的 0」被一起吞掉

- `TIDB_TRX` 空表时 `SUM`/`MAX` 返回 `NULL` → `dbm_tidb_trx_lock_waiting`、
  `dbm_tidb_trx_max_mem_bytes` 在空闲集群上永久缺失。修：`COALESCE(..., 0)`。
- 慢日志窗口内 0 条时，`COUNT(*)` 是**测到的 0**，原代码直接 `return`，
  导致 `dbm_tidb_slow_query_recent` 常年不存在。修：区分「查询失败」与「查到 0 条」。

### 7. OceanBase 的假零与两张「空表」

- `information_schema.TABLES.data_length` 在 OB 4.4 上**恒为 0**（labdb 有 1 张表 100 行）。
  原代码输出 `dbm_disk_used_bytes = 0`，等于宣称「库是空的」。修：有表却算出 0 字节时跳过。
- `SHOW GLOBAL STATUS` 只有 2 行（`Threads_connected`、`Uptime`），与 TiDB 同款问题。
  11 项移入 `KNOWN_GAPS`，覆盖率 81.1% → 51.4%。对应的 3 条告警模板
  （活跃线程数、慢查询速率、事务回滚率）随之标为不可用，不装死规则。

### 8. MySQL 8.0.42 的 `SHOW SLAVE STATUS` 已弃用

真机每条采集都回一条 `Warning: 'SHOW SLAVE STATUS' is deprecated`。修：优先
`SHOW REPLICA STATUS`（列名 `Replica_IO_Running`），失败回落到旧语法，5.7 与
MariaDB 不受影响。

## 四、这次验证暴露的方法论问题

1. **`EMITS` 是手写常量，不是事实**。它和真实采集越脱节，覆盖率越好看。
   本次新增的 `real_env_verify.py` 把「声明 - 实采 = 未解释缺失」做成红灯。
2. **离线回归会把错误口径固化成预期**。PG 回滚率的 `0.99`、OB 的 `30/37=81.1%`
   都是这样绿了一年。真机结论变了，旧断言必须跟着改，不能改回让它变绿的值。
3. **协议兼容 ≠ 指标同源**（M7 的结论在 OB/TiDB 上再次被证实）。StarRocks/Doris 是
   `SHOW GLOBAL STATUS` 不支持，TiDB/OB 是支持但只剩个壳 —— 后者更难发现，
   因为语句不报错。

## 五、第二轮：Oracle 19c / MySQL 主从 / DM8

第一轮之后环境里补了 Oracle 19c（CDB+PDB）与 MySQL 一主一从，DM8 的 5236 也通了。
这一轮新增 3 个库、抓到 7 处字段名/口径错误，全部是离线回归测不出来的。

### 1. Oracle：11 项「声明了却采不到」，覆盖率却报 100%

初跑 `real_env_verify.py oracle`：

```
实采 26 条 / 26 个指标名（声明 38）
✗ 声明了却采不到（且未解释）: ['dbm_cache_used_bytes', 'dbm_connections_max_used',
  'dbm_lock_wait_avg_seconds', 'dbm_lock_wait_seconds_total', 'dbm_ora_aas',
  'dbm_ora_dg_transport_lag_seconds', 'dbm_ora_instance_open', 'dbm_ora_max_block_seconds',
  'dbm_ora_process_usage_pct', 'dbm_ora_undo_used_pct', 'dbm_uptime_seconds']
能力覆盖: 38/38 = 100.0%
```

逐条查下去是四个独立原因：

**(1) `V$INSTANCE` 在 19c 的 PDB 里没有 `OPEN_MODE` 列**

```sql
select open_mode from v$instance;
-- ORA-00904: "OPEN_MODE": invalid identifier
```

原代码把 `status, open_mode, uptime` 写在一条 SQL 里，一个列名错 → **整条失败**，
连本来能拿到的 `STATUS` 和 uptime 一起没了。修：`v$instance` 只取 `status` 与
`SYSDATE - startup_time`，`open_mode` 单独从 `v$database` 取（那里一定是 `READ WRITE`）。

**(2) `V$SGASTAT` 的列是 `BYTES`，不是 `VALUE`**

```sql
select value from v$sgastat where pool is null and name = 'buffer_cache';
-- ORA-00904: "VALUE": invalid identifier
select bytes from v$sgastat where pool is null and name = 'buffer_cache';
-- buffer_cache  717225984
```

**(3) 19c 没有 `enqueue time` 这个统计项**

真机 `V$SYSSTAT` 里只有 `enqueue requests/waits/deadlocks/conversions/releases/timeouts`，
**没有累计等待时间**；`V$SYSTEM_EVENT` 里也没有独立的 `enqueue` 事件行。Oracle 自己把
enqueue 等待归在 `wait_class='Concurrency'` 下：

```sql
select sum(total_waits), sum(time_waited_micro) from v$system_event where wait_class='Concurrency';
-- 459  828214   → 0.828s，平均 1.8ms
```

修：锁等待改从 `V$SYSTEM_EVENT` 的 `Concurrency` 类取，`time_waited_micro / 1e6`。

**(4) DB CPU 占比的降级公式算的是另一个量**

原降级用 `CPU used by this session / DB time`。前者是**本采集会话**的 CPU
（单位 1/100 秒），后者是**实例级** DB time（微秒）—— 既不是同一时间窗，
量纲也差 10000 倍，再被 `_pct()` 的 `min(..., 100)` 一截，稳定输出 **100%**：

```
dbm_ora_db_cpu_pct   100.0000  %
```

这比缺失更糟：曲线恒定在 100%，告警天天响、值班的人很快学会忽略它。
修：用 `V$SYS_TIME_MODEL` 的 `DB CPU / DB time`（两者同为微秒，AWR 就是这个口径），
真机实测 68.36%。

**(5) 磁盘使用率的分母是 autoextend 上限，不是已分配空间**

`DBA_TABLESPACE_USAGE_METRICS.TABLESPACE_SIZE` 是表空间**能涨到的上限**：
真机上 4 个表空间各 32GB、合计 128GB，而 `DBA_DATA_FILES` 实际只分配了 715MB。
拿前者当分母算出 `0.45%` —— 图上永远是绿的。修：分母改用 `SUM(dba_data_files.bytes)`，
同一份数据算出 **81.7%**。`dbm_ora_tablespace_max_used_pct` 保留 Oracle 自己的
`used_percent`（按上限算，用于「某个表空间会不会撑爆 autoextend」），两个口径分开写在 note 里。

**(6) PDB 里 `V$RESOURCE_LIMIT` 返回 0 行**（不报错，所以更难发现）→
`dbm_ora_process_usage_pct` 缺。修：进程数降级取 `V$PROCESS` 现数 + `V$PARAMETER.processes`，
实测 78/300 = 25.67%。

修复后：26 → **32 项**，其余 6 项都有条件性解释（无 DG、无阻塞、PDB 无
`V$SYSMETRIC`/`V$RESOURCE_LIMIT`/UNDO 行）。

### 2. MySQL 主从：一套 48 项指标全部命中，零缺陷

从库（3307，`read_only=ON`，`server-id=2`）跑同一份 `MySQLAdapter`，47/48 项采到，
唯一缺的是 `dbm_disk_used_pct`（只在与 exporter 同机时输出）。

复制相关的三项都对：

```
dbm_repl_thread_up{thread=io}      1.0000  bool
dbm_repl_thread_up{thread=sql}     1.0000  bool
dbm_replication_delay_seconds      0.0000  s
```

这一项验证了第一轮修的那个问题确实有效：8.0.42 上 `SHOW SLAVE STATUS` 已被弃用，
现在优先走 `SHOW REPLICA STATUS`（列名 `Replica_IO_Running`），从库上回来的
线程状态是 1/1 而不是「查不到就不输出」。

主库（3306）同跑：44/48，缺的 4 项是「无从库」+「无样本」，属条件性。

### 3. DM8：19 项里 18 项原本会全丢，因为三个字段名都写错了

`dmPython` 不在 PyPI，PyPI 上搜不到、`pip install` 直接失败。做法是拿 DM 安装包
自带的 C 源码在**能连到库的机器上**就地编译：

```bash
docker cp dblab-dameng:/dm8/include                 /tmp/dm8c/include
docker cp dblab-dameng:/dm8/bin                     /tmp/dm8c/bin
docker cp dblab-dameng:/dm8/drivers/python/dmPython /tmp/dmPython
cd /tmp/dmPython && DM_HOME=/tmp/dm8c python3 setup.py build_ext --inplace
```

编译只差 `Python.h`（`python36-devel`，宿主已装）；跑的时候要 `LD_LIBRARY_PATH=$DM_HOME/bin`，
否则 `libdmdpi.so` 找不到。验证脚本 `tests/real_env_verify_dm8.py` **不允许跳过**：
驱动不可用直接红，避免「跳过 = 通过」。

抓到的问题：

| # | 原写法 | 真机 | 后果 |
|---|---|---|---|
| 1 | `select STATUS from V$INSTANCE` | `[-2111] Invalid column name [STATUS]`，实际列名是 **`STATUS$`** | `dbm_dm_instance_ok` + `dbm_uptime_seconds` 全丢 |
| 2 | `from V$SESSION` | `[-2106] Invalid table or view name`，实际是 **`V$SESSIONS`**（复数），且无 `STATUS` 列、活跃判定用 `STATE='ACTIVE'`、运行态在 `RUN_STATUS` | 连接数 / 活跃 / 等待全丢 |
| 3 | `select STAT_NAME, STAT_VAL from V$SYSSTAT` | 列是 **`NAME` + `STAT_VAL`**；回落分支的 `NAME/VALUE` 也不存在 | questions / commit / rollback / 命中率 / 全表扫描 / 排序占比全丢 |
| 4 | 统计项名 `enqueue time` / `execute count` / `logical reads` | DM 自己一套：`sql executed count`、`logic read count`、`transaction commit count`、`transaction deadlock count`、`multi-way sort count` | 别名全不匹配，静默 None |
| 5 | `V$DATABASE.LOG_MODE` | 只有 `ARCH_MODE`（`'Y'`/`'N'`） | 回落分支必然失败（无害，但说明名称是照 Oracle 抄的） |

第 4 条值得单独说：DM 的排序没有「磁盘排序次数」这一项，只有
`optimized sort count` / `one-way sort count` / `multi-way sort count`。
分母必须是三者之和 —— 只拿 `multi-way` 当分母会恒等于 100%。

修复后真机实采 18/19：

```
dbm_uptime_seconds         6,284.0 s       (12:13 启动，13:57 采集)
dbm_questions_total        3,000.0 count   (sql executed count)
dbm_commit_total              56.0 count
dbm_rollback_ratio          0.0968 ratio   (6/(56+6))
dbm_cache_hit_ratio         0.9974 ratio   (1 - 10460/3954660)
dbm_disk_used_bytes   36,675,584.0 bytes   (621MB 分配 - 587MB 空闲)
dbm_disk_used_pct            5.83 %
dbm_dm_tablespace_max_used_pct 32.98 %
dbm_dm_instance_ok           1.0000 bool   (STATUS$='OPEN')
dbm_dm_arch_mode_on          1.0000 bool   (ARCH_MODE='Y')
```

唯一没采到的 `dbm_sort_disk_pct`：实例还没发生过排序，分子分母都是 0，
比例无定义 —— 不补 0。

### 4. 对回归的连带修改

真机结论变了，离线断言必须跟着改，而且是**改成真机算出来的值**，不是改回让它变绿：

- `oracle_regression.py`：假游标按真机形态重建（`v$instance` 去掉 `open_mode`、
  新增 `v$database`/`v$system_event`/`v$sys_time_model`/`dba_data_files`、
  `v$sgastat` 用 `bytes`）；锁等待断言从 `12345cs` 改为
  `Concurrency 123.45e6µs`；新增「`V$RESOURCE_LIMIT` 空 → 用 `V$PROCESS` 降级」。
- `m6_regression.py`：DM8 假游标改成真机形态（`STATUS$` / `V$SESSIONS` /
  `NAME+STAT_VAL` / DM 的统计项名），老形态留作降级用例。

## 六、仍未验证 / 未解决

| 项 | 状态 | 需要的条件 |
|---|---|---|
| ClickHouse / StarRocks / Doris | 未验证 | 该环境未部署 |
| MySQL 主从**延迟 > 0** | 代码就绪，未出数 | 当前延迟恒 0，`dbm_replication_delay_seconds` 只验到「输出 0」这一条路径 |
| Oracle DataGuard | 代码就绪，未出数 | 需一主一备；当前单实例，`dbm_ora_dg_transport_lag_seconds` 走不到 |
| Oracle RAC / CDB 级指标 | 代码就绪，未出数 | 需 CDB 级或 DBA 账号；PDB + 普通账号下 `V$SYSMETRIC`、`V$RESOURCE_LIMIT`、UNDO 行都拿不到 |
| TiDB 慢查询 / Cop 等待 | 代码就绪，未出数 | 需制造 >1s 的慢 SQL 才能在窗口内取到样本 |
| OB `sql_audit` 相关 3 项 | 代码就绪，未出数 | 需 `ob_enable_sql_audit=1` 且产生流量 |
| OB 服务器级指标（server_down / 磁盘水位） | 代码就绪，未出数 | 需 sys 租户凭据（`root@sys`） |
| TiDB `dbm_questions_total` 等 14 项 | 已判为缺口 | 无 SQL 层累计计数源；只能用 Prometheus 侧的 `tidb_server_*`，属另一条数据通路 |
| DM8 复制延迟 | 已判为缺口 | DM 主备走 DMHS/数据守护，SQL 层没有等价视图 |
| DM8 的 `dbm_sort_disk_pct` | 条件性 | 需实例上发生过排序（含落盘）才有分母 |
