# 真机采集验证（2026-11-28）

用阿里云 ECS `101.132.100.253` 上的实验环境（8 个实例）对已实现的采集器做了一次
端到端核对：**让真实 adapter 连真实库跑一遍**，对照 `EMITS` 与 `KNOWN_GAPS`，
检查字段名、单位、以及「声明了但采不到」。

不是离线回归的替代：`tests/m2~m7` 证明的是**逻辑**对（假游标、假 INFO 字典、
假 serverStatus），本文证明的是**字段名与语义**对（真库真版本）。

## 一、环境

| 库 | 版本 | 端口 | 结果 |
|---|---|---:|---|
| MySQL | 8.0.42 | 3306 | ✅ 验证 |
| PostgreSQL | 18.7 | 5432 | ✅ 验证 |
| Redis | 7.4.1 | 6379 | ✅ 验证 |
| MongoDB | 8.0.9 | 27017 | ✅ 验证（修驱动后） |
| TiDB | 8.5.8 | 4000 | ✅ 验证（原实现大面积失效） |
| OceanBase CE | 4.4.2.1 | 2881 | ✅ 验证（原实现大面积失效） |
| DM8 | 社区镜像 | 5236 | ⚠️ **端口未开放，未验证** |
| ClickHouse / StarRocks / Doris / Oracle | — | — | 该环境未部署，未验证 |

复跑方式（凭据只走环境变量，不落仓库）：

```bash
export DBM_REAL_ENVS='{"mysql":{"host":"...","port":3306,"username":"root","password":"***","database":"labdb"}, ...}'
./venv/bin/python tests/real_env_verify.py            # 全部
./venv/bin/python tests/real_env_verify.py tidb redis # 指定库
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

## 五、仍未验证 / 未解决

| 项 | 状态 | 需要的条件 |
|---|---|---|
| DM8 全量指标 | 未验证 | 5236 未开放；且 `dmPython` 不在 PyPI，需从达梦安装包取 |
| ClickHouse / StarRocks / Doris / Oracle | 未验证 | 该环境未部署 |
| MySQL 主从复制 | 未验证 | 需一主一从；当前是单机，`repl_thread_up` 走不到 |
| TiDB 慢查询 / Cop 等待 | 代码就绪，未出数 | 需制造 >1s 的慢 SQL 才能在窗口内取到样本 |
| OB `sql_audit` 相关 3 项 | 代码就绪，未出数 | 需 `ob_enable_sql_audit=1` 且产生流量 |
| OB 服务器级指标（server_down / 磁盘水位） | 代码就绪，未出数 | 需 sys 租户凭据（`root@sys`） |
| TiDB `dbm_questions_total` 等 14 项 | 已判为缺口 | 无 SQL 层累计计数源；只能用 Prometheus 侧的 `tidb_server_*`，属另一条数据通路 |
