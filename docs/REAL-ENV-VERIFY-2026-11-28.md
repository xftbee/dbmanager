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
| Oracle 物理备库（Data Guard） | 19.3.0.0 | 1522 | ⚠️ 备库侧 `transport/apply lag = 0`；主库 `V$DATAGUARD_STATS` 为空（见第七节 5） |
| DM8 | 社区镜像 V8 | 5236 | ✅ 第二轮验证（就地编译 `dmPython`，原实现 19 项全丢） |
| ClickHouse | 26.11.4.11 | 8123 | ✅ 第三轮验证（4 个计数器已改名/移除） |
| Apache Doris | 4.1.3 | 9030 | ✅ 第三轮验证（零缺陷，单 BE 故倾斜度不出） |
| StarRocks | allin1-ubuntu | 19030 | ✅ 第三轮验证（零缺陷，同上） |

第一轮（上午，6 个库）用 `tests/real_env_verify.py`；第二轮（下午，Oracle /
MySQL 从库 / DM8）见第五节，其中 DM8 走 `tests/real_env_verify_dm8.py`；
第三轮（15:00 后，三个 OLAP 库 + 真实延迟/慢查询/审计）见第七节。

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
| TiDB | 19 | 19 / 33（57.6%） | 17 | 条件性 2 项；14 项进 `KNOWN_GAPS` |
| OceanBase | 19 | 19 / 37（51.4%） | 14 | 需 sys 租户（2 + 磁盘 2）；18 项进 `KNOWN_GAPS` |
| Oracle 19c | 38 | 38 / 38（100%） | 32 | DG 统计为空（2）+ PDB 无 SYSMETRIC/RESOURCE_LIMIT/UNDO 行（3）+ 无阻塞（1） |
| MySQL 主从（从库） | 48 | 48 / 48（100%） | 47 | 非同机磁盘（1）；延迟真实存在时 47 |
| DM8 | 19 | 19 / 20（95%） | 18 | 无排序样本（1）；复制延迟进 `KNOWN_GAPS` |
| ClickHouse 26.11 | 26 | 26 / 27（96.3%） | 23 | 无副本表（2）+ `replication_delay`（1）+ `query_log` 未采到 0 样本 |
| Doris 4.1.3 | 13 | 13 / 15（86.7%） | 11 | 单 BE 无倾斜度（2） |
| StarRocks | 13 | 13 / 15（88.2%） | 13 | 单 BE 无倾斜度（2） |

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
| Oracle RAC / CDB 级指标 | 代码就绪，未出数 | 环境只做 Data Guard；RAC 需共享块存储 + Grid Infrastructure，单机 Docker 无解（见实验环境笔记 9.2） |
| Oracle 主库侧 `dbm_ora_dg_transport_lag_seconds` | 代码就绪，未出数 | 备库已部署且实时应用正常，但主库 `V$DATAGUARD_STATS` 返回 0 行（`SYNCHRONIZED=NO`），见第七节 5 |
| OB 服务器级指标（server_down / 磁盘水位） | 已验证（需 sys 凭据） | 用 `root@sys` 可采到 18/19；业务租户 `root@test` 读不到 `DBA_OB_SERVERS`，属权限边界不是实现缺陷 |
| TiDB `dbm_questions_total` 等 14 项 | 已判为缺口 | 无 SQL 层累计计数源；只能用 Prometheus 侧的 `tidb_server_*`，属另一条数据通路 |
| DM8 复制延迟 | 已判为缺口 | DM 主备走 DMHS/数据守护，SQL 层没有等价视图 |
| DM8 的 `dbm_sort_disk_pct` | 条件性 | 需实例上发生过排序（含落盘）才有分母 |
| ClickHouse 副本项（`replicas_readonly` / `queue`） | 条件性 | 需 `ReplicatedMergeTree` 表；单节点实验环境没有 |
| Doris / StarRocks 倾斜度 | 条件性 | 需 ≥2 个 BE；当前各 1 个 BE，拿不到分母 |

## 七、第三轮：三个 OLAP 库 + 真实延迟 / 慢查询 / 审计

环境在 14:40~15:00 补齐了 ClickHouse 26.11、Doris 4.1.3、StarRocks、
Oracle 物理备库（1522）、MySQL 从库（3307）。这一轮不只看「能不能采到」，
还**主动制造了异常状态**（延迟、慢 SQL、错误 SQL），因为条件性指标只有在这个
时候才会暴露口径错误。

### 1. ClickHouse 26.11：4 个计数器改名/移除，覆盖率虚报 100%

| 指标 | 现象 | 处理 |
|---|---|---|
| `dbm_ck_memory_used_bytes` | 恒缺 | `MemoryTracking` 25 起从 `asynchronous_metrics` 挪到 `system.metrics`，两个都查 |
| `dbm_open_tables` | 恒缺 | `OpenTable` 已移除，回落 `AttachedTable`（已挂载到内存的表对象数） |
| `dbm_ck_failed_queries_total` | 恒缺 | `system.events` 里**整个 Failed\* 家族都没了**（`LIKE '%fail%'` 返回空集不报错），改从 `system.errors` 求和 |
| `dbm_ck_uncompressed_cache_hit_ratio` | 采集不到且**以后也采不到** | 未压缩缓存被废弃，`UncompressedCacheHits/Misses` 一并移除（26.11 只剩 `use_uncompressed_cache` 设置项）；从 `EMITS` 撤出、进 `KNOWN_GAPS` |
| `dbm_ck_mark_cache_hit_ratio` | 首轮缺 | 不是缺陷：mark cache 尚未被访问过（hits+misses 均为 0），造 2 次命中后即出数 0.6667 |

结果：实采 19 → **23**，覆盖率从「27/27 = 100%」的假象变成 **26/27 = 96.3%**。
这 3.7% 就是原来被藏起来的那一项。

### 2. OceanBase 4.4.2.1：两个字段错，3 项审计指标 + 1 项内存指标恒缺

**（1）`V$OB_SQL_AUDIT.REQUEST_TIME` 是 bigint 微秒 epoch，不是 datetime**

原谓词 `request_time > NOW() - INTERVAL 300 SECOND`，OB 会把 datetime 隐式转成
数字 `20261128152037` 去和 `1795850437913702` 比 —— **不报错、恒为假、恒 0 行**。
于是慢 SQL 数 / 错误率 / 排队时间三项静默消失，而 `EMITS` 仍宣称已采集。
真机取证：`SELECT request_time FROM V$OB_SQL_AUDIT` 返回 `1795850437913702`。

修法：先用 `DESCRIBE` 判 `REQUEST_TIME` 的类型（4.x=bigint 微秒、3.x=datetime），
再生成对应谓词；微秒口径用 `(UNIX_TIMESTAMP(NOW()) - 300) * 1000000` 在库内换算，
不依赖采集机时钟。修后真机：`slow=1`、`error_ratio=0.1449`、`queue_avg=17.88µs`。

**（2）`V$OB_TENANT_MEMORY` 的列是 `HOLD` / `FREE`，没有 `used`**

按 Oracle 那套取 `used` → `_sum` 得 `None` → 占比恒缺。真机：业务租户
`HOLD=1480167424, FREE=667316224` → `(HOLD-FREE)/HOLD = 54.9%`。
另外 sys 租户下这个视图返回**所有租户**，meta 租户的 `FREE` 接近 `INT64_MAX`，
求和后相减为负 —— 必须按 `effective_tenant_id()` 过滤，且 `used<=0` 时不输出。

**（3）`max_connections = 2147483647` 是「不限制」，不是「上限 21 亿」**

原样输出会让「连接使用率 = 当前/上限」永远 0%，是典型假绿。改成 >= 2e9 就不输出
（与 TiDB `max_connections=0` 的处理一致）。

结果：实采 11 → **14**。`root@sys` 另测 18/19（只差连接上限这一项），
证明 `DBA_OB_SERVERS` / `__all_virtual_disk_stat` 的查询本身是对的，
业务租户采不到是权限边界。

> 顺带确认一条**不是我们的 bug**：`SELECT * FROM V$OB_UNITS` 会带出
> `Warning 1292 Truncated incorrect DECIMAL value: 'FULL'`，来自 OB 自己的视图定义
> （`GV$OB_UNITS` 最后一列值为 `'FULL'`），不影响取到的数值。

### 3. MySQL 主从：真实延迟验到了

`STOP REPLICA SQL_THREAD` 时 `Seconds_Behind_Source` 是 **NULL**（不是 0），
所以拿不到延迟。改用 `SOURCE_DELAY=120`：从库正常应用但延后，
`Seconds_Behind_Source = 10 → 13`，adapter 采到 `dbm_replication_delay_seconds = 13.0`，
`repl_thread_up{io,sql} = 1`，验完复位 `SOURCE_DELAY=0`。
这是第一次在**延迟 > 0** 的状态下验证这条指标（此前只验过「输出 0」）。

### 4. TiDB 8.5：慢查询与 Cop 等待出数

`tidb_enable_slow_log` 默认开、阈值 300ms。造了 300 万行 `lab_big`，
单线程扫描 + REGEXP 跑出 **5.35s** 的慢查询（`Cop_time=5.35s`）。
修前 `dbm_tidb_slow_query_recent` / `dbm_tidb_coprocessor_wait_avg_seconds` 因窗口内
无样本而不输出；修后 `slow_recent=1`、`cop_wait_avg=0.0001s`。

后者的口径要写清：它是**窗口内所有查询的 `AVG(Cop_wait_avg)`**（每条查询的
「每次 cop task 平均等待」再取均值），不是「慢查询的总 cop 时间」。
本次大扫描是**在算**而不是在等（`Cop_time` 高、`Cop_wait_avg` 低），
所以 0.0001s 是真实值而不是采错了。

### 5. Oracle Data Guard：修好了一个环境缺陷，但主库统计仍是空的

真机第一眼：主库 `V$ARCHIVE_DEST_STATUS.SYNCHRONIZED = NO`、
`V$DATAGUARD_STATS` 返回 **0 行**，而备库侧 `transport lag / apply lag = 0`。

查备库 alert log 找到根因：

```
ORA-19527: physical standby redo log must be renamed
ORA-00312: online log 4 thread 1: '/opt/oracle/oradata/ORCLCDB/stdby_redo04.log'
rfs (PID:173): No SRLs available for T-1
```

四组 standby redo log 全部不可用，RFS 只能退化成「收归档文件」，MRP 再从归档文件
应用 —— 数据是同步的（`APPLIED=YES` 一直追到最新），但**实时应用链路是断的**。
在备库上 `drop standby logfile group 4..7` 后按同路径重建，alert 立刻变成：

```
rfs (PID:490): Selected LNO:5 for T-1.S-21
Recovery of Online Redo Log: Thread 1 Group 4 Seq 22 Reading mem 0
```

实时应用恢复（SRL 生效）。但主库 `V$DATAGUARD_STATS` **依然 0 行**、
`SYNCHRONIZED` 仍是 `NO`；`ARCHIVED_SEQ# = APPLIED_SEQ#`、`GAP_STATUS = NO GAP`，
说明备库已追平。

判断：这套 DG 是**手工配置、未启用 broker（DGMGRL）**，主库拿不到备库回传的
apply 反馈，因此 `V$DATAGUARD_STATS` 不填充。所以：

- `dbm_ora_dg_transport_lag_seconds` 的解析逻辑离线已覆盖（`+00 00:00:05 → 5s`、
  负值夹 0、空视图不输出）；
- 真机上它只能判为**条件性缺失**，不能拿 `ARCHIVED_SEQ# - APPLIED_SEQ#` 去
  伪造秒数 —— 那需要「日志切换频率」这种假设，等于造数据。

### 6. Doris / StarRocks：零缺陷

两个库各 13 项 `EMITS` 全部命中（含 `SHOW PROC '/backends'` 的 BE 状态、
tablet 数、分区数、导入积压），只缺倾斜度 —— 单 BE 没有分母，属条件性。
StarRocks 走 19030（内部 9030 与 Doris 冲突），adapter 不关心端口，配置即用。

### 7. 第三轮对回归的连带修改

- `m6_regression.py`：ClickHouse `EMITS` 27→26、覆盖率 100%→96.3%、
  `catalog(clickhouse)` 唯一未采集项断言、HTTP 套件按新缺口改；
- `metrics_catalog_regression.py`：`/metrics/unsupported` 对 clickhouse 返回 1 项
  （此前断言所有库都为 0）；
- `real_env_verify.py`：`_CONDITIONAL` 补 ClickHouse 的 query_log 4 项与
  Doris/StarRocks 的倾斜度 4 项，每项都写了「为什么可以缺」。

---

## 八、第四轮：补采「SQL 层没有的计数器」

前三轮把「声明了却采不到」清零后，剩下最大的两块是 TiDB 14 项、OceanBase 18 项。
这一轮专门解决它们，结论是：**大部分不是没实现，是找错了数据源**。

| 库 | 缺口（前） | 缺口（后） | 覆盖率 | 补的项 | 数据源 |
|---|---:|---:|---|---:|---|
| TiDB 8.5.8 | 14 | **5** | 57.6% → **84.8%** | 9 | TiDB 自身 `:10080/metrics` |
| OceanBase 4.4.2.1 | 18 | **14** | 51.4% → **62.2%** | 4 | `oceanbase.GV$SYSSTAT` / `GV$OB_PROCESSLIST` |
| Doris 2.1 | 2 | **1** | 86.7% → **93.3%** | 1 | `SHOW PROC '/frontends'.LastStartTime` |
| StarRocks 3.x | 2 | **1** | 88.2% → **94.1%** | 1 | `SHOW PROC '/frontends'.StartTime` |

### 8.1 TiDB：SQL 层确实没有，但它自己一直在暴露

`SHOW GLOBAL STATUS` 只剩 16 个变量，这批计数器真的没了；但 TiDB 的
`:10080/metrics` 从没断过。所以 adapter 加了**第二条通路**：HTTP 抓
Prometheus 文本，解析后映射到标准层。

| 标准指标 | 取哪个 tidb 指标 |
|---|---|
| `dbm_questions_total` | `tidb_server_query_total{type=Query\|StmtExecute}`（排除 Ping/Quit/InitDB） |
| `dbm_queries_read_total` | `tidb_executor_statement_total{type=Select}` |
| `dbm_queries_write_total` | `tidb_executor_statement_total{type=Insert/Update/Delete/Replace}` |
| `dbm_commit_total` / `_rollback_total` / `_rollback_ratio` | `tidb_executor_statement_total{type=Commit/Rollback}` |
| `dbm_conn_errors_total` | `tidb_server_handshake_error_total`（= MySQL Aborted_connects 语义） |
| `dbm_slow_queries_total` | `tidb_server_slow_query_process_duration_seconds_count{sql_type=general}` |
| `dbm_slow_query_ratio` | 上面两项相除 |

三条工程约束都写进了代码注释：

1. **两条通路并发跑**（`asyncio.create_task` + 结果先写独立 dict 再合并），
   顺序执行会把 5s 抓取超时吃掉一半；
2. **第二条通路失败不影响第一条**：端口没开/被安全组挡/返回非 200/解析异常，
   都只让这 9 项消失，`dbm_up` 仍是 1；
3. **状态端口默认 10080，可用 `extra_options.status_port` 覆盖**
   （多实例同机部署必然要覆盖；`extra_options` 在模型上是 JSON 字符串，
   两种形态都解析）。

真机实测（8.5.8）：

```
dbm_commit_total 6   dbm_rollback_total 2   dbm_rollback_ratio 0.25
dbm_questions_total 438   dbm_slow_queries_total 156   dbm_slow_query_ratio 0.3562
```

`slow_query_ratio` 35.6% 看着吓人，是因为这台实验库把
`tidb_slow_log_threshold` 调成了 **100ms**（默认 300ms）。口径本身没问题。

> 一个容易出假绿的点在这里被证实：`Commit`/`Rollback` 标签**存在但只在显式事务后出现**。
> 所以「家族在、标签组合不在」必须输出 0，「家族根本不在」才不输出 ——
> 两者混为一谈，要么让空闲集群永久缺数，要么给个假的 0。

### 8.2 OceanBase：看一眼 `GV$SYSSTAT` 就够了

上一轮的判断是「累计量只能读 sys 租户」，**这个判断是错的**。真机复核：
普通租户 `root@test` 就能读 `oceanbase.GV$SYSSTAT`，只是每个 `name` 会返回
多行（每台 OBServer 一行），必须 `GROUP BY name` 求和。

补了 4 项：`questions_total`（select+insert+update+delete+replace+other）、
`queries_read_total`、`queries_write_total`、`connections_running`
（`GV$OB_PROCESSLIST.STATE='ACTIVE'`）。

**两项查到了但故意不补**，这是这一轮最重要的判断：

| 项 | 查到的值 | 为什么不用 |
|---|---|---|
| `dbm_commit_total` ← `trans commit count` | 66002 | 受控实验：10 条 autocommit 语句 + 1 次显式提交，只增加 **4**。它混了内部事务（GTS/日志/元数据），量级比用户语句大两个数量级。当 `Com_commit` 用会让回滚率恒等于 **0.003%**，曲线永远漂亮 |
| `dbm_lock_wait_avg_seconds` ← `AVG(CONCURRENCY_WAIT_TIME)` | 0（10664 行全 0） | 造了真实行锁争用（持锁 6s + 并发 UPDATE），该列**全程仍为 0**。4.4.2.1 不填这一列，补进去就是永久「锁等待 0 秒」 |

「能查到」不等于「口径对」—— 这两个都是查得到、但语义不对的典型。

### 8.3 Doris / StarRocks：FE 启动时间

`SHOW PROC '/frontends'` 里 Doris 的列叫 **`LastStartTime`**（不是 `StartTime`），
StarRocks 是 `StartTime`。两个时间都用**数据库自己的 `NOW()`** 相减：

容器里 FE 常跑 UTC 而采集机在东八区，用本机时间去减会固定差 8 小时
（Oracle 的 `startup_time` 已经踩过同一个坑）。真机出来 8263s / 7774s，
与 `SHOW PROC` 的时间戳吻合。

`dbm_slow_queries_total` **没有补**：Doris 的 `__internal_schema.audit_log`
确实能查（103 行、`query_time>1` 有 78 行），但它是**按时间分区滚动**的表，
统计出来是「保留期内有多少条」，不是单调累计。喂给 counter 型声明会让
`rate()` 时正时负。

### 8.4 回归

| 套件 | 变化 |
|---|---|
| `m7_regression.py` | TiDB 19→28 项 / 57.6%→84.8% / 缺口 14→5；SR 15→16、94.1%；Doris 13→14、93.3%；新增 `test_second_source()`（26 项）：Prometheus 文本解析、标签过滤、家族缺失 vs 标签缺失的三分法、`status_port` 四种输入形态、OB 计数映射与「不映射 commit」、FE uptime 与负值拦截 |
| `ob_regression.py` | 缺口 18→14、已采 19→23、覆盖率 51.4%→62.2%、目录未采集项清单、规则模板「不可用」3→2 条（活跃线程数已可用） |
| `run_all --offline` | 16 套件全绿，27.6s |

真机复跑（`real_env_verify.py`，4 个库）全部无解释缺失：

```
tidb       实采 24 / 声明 28   覆盖 84.8%   缺口 5
oceanbase  实采 18 / 声明 23   覆盖 62.2%   缺口 14
doris      实采 12 / 声明 14   覆盖 93.3%   缺口 1
starrocks  实采 14 / 声明 16   覆盖 94.1%   缺口 1
```
