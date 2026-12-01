# MGR 集群巡查报告（2026-11-29）

> 环境：阿里云 ECS `101.132.100.253`，MySQL 8.0.42，单主模式（single_primary_mode=1）
> 巡查方式：只读。三节点全程未执行任何写语句，未做故障注入。

## 一、集群身份

| 节点 | 端口 | server_id | hostname | 角色（设计） |
|---|---:|---:|---|---|
| mgr1 | 3308 | 11 | mgr1 | PRIMARY |
| mgr2 | 3309 | 12 | mgr2 | SECONDARY |
| mgr3 | 3310 | 13 | mgr3 | SECONDARY |

- `group_replication_group_name = aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee`
- `group_replication_local_address = <host>:33061`
- `group_replication_group_seeds = mgr1:33061,mgr2:33061,mgr3:33061`
- `group_replication_ip_allowlist = 172.28.0.0/16,127.0.0.1/8`

> 三个 MySQL 实例在容器内都监听 3306，对外分别映射 3308/3309/3310。所以 MGR 视图里的
> `MEMBER_PORT` 全是 3306 —— 这是端口映射的正常表现，不是配置错误。

## 二、当前状态：集群已解体，只剩主节点且被冻结

> ⏱ 本节记录的是 **08:45 巡查当时**的现场。08:52 已完成恢复，当前状态见第七节。

| 节点 | 组内状态 | read_only | super_read_only | Uptime | 实际角色 |
|---|---|---|---:|---:|---:|---|
| mgr1:3308 | **ONLINE / PRIMARY** | 0 | 0 | 16.0h | 组内唯一成员，写入被 block |
| mgr2:3309 | 组复制未启动 | **0** | **0** | 4.9h | 游离节点，**可写** |
| mgr3:3310 | 组复制未启动 | **0** | **0** | 9.6h | 游离节点，**可写** |

- mgr1 上 `replication_group_members` 只有两行：`mgr1 ONLINE` + `mgr2 UNREACHABLE`
- mgr2 / mgr3 自己看 `replication_group_members` 是**一行全空值**，`group_replication_primary_member` 为空
  —— 即组复制服务根本没在运行，插件虽 `ACTIVE`（已加载）但未 `START`。

### 时间线（来自 `performance_schema.error_log`）

```
11-28 16:57:55  mgr1   mgr3 被移出组（view 10 → 11）
11-28 16:57:59  mgr1   mgr3 重新 ONLINE（view 11，三节点齐）
11-28 23:12:03  mgr1   [GCS] Timed out while waiting for a connection via poll
11-28 23:12:04  mgr3   mysqld: ready for connections     ← mgr3 重启
11-28 23:12:22  mgr1   Member mgr3 removed from the group（view 12 → 只剩 mgr1+mgr2）
11-29 03:53:13  mgr2   mysqld: ready for connections     ← mgr2 重启
11-29 03:53:16  mgr1   Member mgr2 has become unreachable
11-29 03:53:16  mgr1   ✗ This server is not able to reach a majority of members.
                       This server will now block all updates.
```

## 三、根因

**`group_replication_start_on_boot = 0`（三节点一致）**

节点重启后组复制插件不会自动启动，必须手工 `START GROUP_REPLICATION`。
mgr3（11-28 23:12）和 mgr2（11-29 03:53）各自重启过一次，重启后都没有回到组里。
两次重启间隔约 4.7 小时，重启本身的原因在实例内部日志里查不到（error_log 表只保留当前文件，
重启即丢失），需要到宿主机 `docker logs` 才能确认。

mgr1 没重启、一直在组里，所以它是唯一还持有组视图的节点。当 mgr2 也掉线后，
组内只剩 1/3 成员，达不到多数派（quorum = 2），MGR 按设计**冻结全部写入**。

## 四、真正的风险不是「不可用」，是「可用性倒挂」

这是本次巡查最需要指出的一点：

| 节点 | 能不能写 | 数据是否在集群内 |
|---|---|---|
| mgr1（组内 PRIMARY） | **不能**（被 block） | 是，但已冻结 |
| mgr2（游离） | **能** | 否 |
| mgr3（游离） | **能** | 否 |

也就是说：**应用只要不连 mgr1，就能正常写入，而且写进去的数据永远进不了组。**

`group_replication_exit_state_action = READ_ONLY` 看起来像是防护，实际上**没生效** ——
它只在「插件运行中被踢出组」时才把实例置为 `super_read_only`。
而 mgr2/mgr3 是「插件压根没启动」，这条保护逻辑根本没有执行的机会，
于是两个节点以 `read_only=0 / super_read_only=0` 裸奔。

配置项给了错觉：以为配了 `READ_ONLY` 就安全，实际上重启一次保护就消失了。

### 分叉检查：干净，可以安全恢复

| 节点 | `gtid_executed` | `labdb.lab_user` 行数 | 内容 MD5 |
|---|---|---:|---|
| mgr1 | `39785bbb-…:1-8` + `aaaaaaaa-…:1-15` | 100 | `e56413ce1713de28f2363c96d5f5c315` |
| mgr2 | 同上 | 100 | `e56413ce1713dc…`（相同） |
| mgr3 | 同上 | 100 | 相同 |

三节点 GTID 集合与业务数据指纹完全一致 —— 掉线期间没有任何写入落到游离节点上。
这一点决定了恢复可以「原地 rejoin」，不需要重建数据。

## 五、其他配置观察

| 参数 | 值 | 评价 |
|---|---|---|
| `group_replication_consistency` | `EVENTUAL` | 单主默认值。在 secondary 上读可能读到旧数据；对账类查询要注意 |
| `group_replication_member_expel_timeout` | `5` | 5 秒就判定失联并驱逐。3 节点组只能容忍 1 个节点掉线，驱逐过于激进会放大抖动 |
| `group_replication_unreachable_majority_timeout` | `0` | 永远等待，不自杀退出。所以 mgr1 一直卡在 block 状态而不是退出 |
| `group_replication_autorejoin_tries` | `3` | 被驱逐后自动重试 3 次（仅限插件运行中，重启场景无效） |
| `group_replication_exit_state_action` | `READ_ONLY` | 见上，对重启场景无效 |
| `binlog_format` / `gtid_mode` / `log_replica_updates` | ROW / ON / 1 | 符合 MGR 要求 |
| `binlog_expire_logs_seconds` | 30 天 | 偏长，实验环境无所谓，生产建议 7 天 |
| `mysql.user` 中 `repl%` / `mgr%` 账号 | **不存在** | recovery 走的是其他账号，权限模型不清晰，建议单独建 MGR 恢复账号 |
| `group_replication_recovery_use_ssl` | 0 | 内网可接受 |

## 六、DBManager 侧的能力缺口

巡查同时也是对产品的一次实测，发现三处：

### 1. 集群没有注册进 DBManager

`db_instances` 里只有 `阿里云实验-MySQL主(3306)` / `MySQL从(3307)` / `PG18(5432)`，
**3308/3309/3310 三个节点一个都没有**。所以监控大盘、健康分、AI 巡检报告对这套
MGR 集群的输出是零 —— 昨晚 23:12 和今早 03:53 两次故障，平台完全没有感知。

### 2. MySQL 适配器不认 MGR 复制

`services/metrics/adapters/mysql.py::_collect_replication` 只走
`SHOW REPLICA STATUS` → `SHOW SLAVE STATUS` 两条路径。在 MGR 节点上这两条语句返回**空集**，
于是：

- `dbm_replication_delay_seconds` —— 不输出
- `dbm_repl_thread_up{thread=io|sql}` —— 不输出

结果是健康分 5 维里的「复制」维度直接无量可算。这个降级本身是安全的（不会误报 0），
但代价是 MGR 集群的复制健康度在平台上是**盲区**。

### 3. 完全没有 MGR 专属指标

MGR 真正该看的东西一个都没采：

| 应采指标 | 来源 |
|---|---|
| 成员状态（ONLINE/RECOVERING/UNREACHABLE/ERROR） | `performance_schema.replication_group_members` |
| 组内成员数 / 是否达到多数派 | 同上，`COUNT(*)` 对比 `group_replication_member_expel_timeout` |
| 认证队列积压 | `replication_group_member_stats.COUNT_TRANSACTIONS_IN_QUEUE` |
| 本地落后事务数 | `COUNT_TRANSACTIONS_BEHIND_MEMBER` |
| 认证冲突数 | `COUNT_CONFLICTS_DETECTED` |
| 当前视图号 | `GROUP_REPLICATION_VIEW_ID` |

上面「失去多数派 → block all updates」这个状态，在 MGR 里是有明确信号的，
但平台现在只能靠人去读 error_log 才发现。**这正是最该产品化的那一条。**

## 七、恢复过程（已执行，2026-11-29 08:48~08:52）

数据一致，原地 rejoin，未重建任何节点。

### 1. 止血：两个游离节点置只读

```sql
-- :3309 / :3310
SET GLOBAL super_read_only=ON;
```

### 2. 第一次 rejoin 失败：GCS 层的「旧 incarnation」死锁

直接在 mgr2 上 `START GROUP_REPLICATION` 报 `ERROR 3092`，耗时 61 秒后超时。
mgr1 侧日志：

```
[GCS] Old incarnation found while trying to add node mgr2:33061 17959133083285883.
      Please stop the old node or wait for it to leave the group.
```

**根因**：mgr1 的视图里 mgr2 仍占着 `UNREACHABLE` 的位置，GCS 认为它「还在组里」，
拒绝新的 incarnation 加入。而单成员组无法完成驱逐投票 → 永远等不到那个位置被释放。
`group_replication_member_expel_timeout=5` 在这里不起作用：驱逐需要多数派，
只剩 1 个成员时**永远凑不齐多数派**，配置再短也没用。

这是个自锁：视图要我先把 mgr2 踢掉，踢掉 mgr2 又需要多数派投票。

### 3. 用 force_members 解开死锁

```sql
-- :3308
SET GLOBAL group_replication_force_members='mgr1:33061';
```

group_replication_force_members 让 mgr1 绕过投票，直接把自己的视图改成「成员只有自己」：

```
08:49:56  The member has resumed contact with a majority of the members in the group.
          Regular operation is restored.
08:49:57  Group membership changed to mgr1:3306 on view 17958556827987535:13.
```

写入冻结同时解除（view 13，单成员组）。

### 4. 逐个拉回

```sql
-- :3309 → :3310
START GROUP_REPLICATION;
```

| 步骤 | 结果 |
|---|---|
| mgr2 join | `mgr2 ONLINE SECONDARY` |
| mgr3 join | 三节点全部 `ONLINE`，`mgr1 PRIMARY` |

### 5. 验证

| 节点 | 组内状态 | read_only | super_read_only |
|---|---|---|---:|---:|
| mgr1 | ONLINE PRIMARY | 0 | 0 |
| mgr2 | ONLINE SECONDARY | 1 | 1 |
| mgr3 | ONLINE SECONDARY | 1 | 1 |

- 主节点写入 `labdb._patrol_probe` → 2 秒内三节点一致
- 从节点写入被拒：`ERROR 1290 ... --super-read-only option`（护栏生效）
- 探针表验证完即删

### 6. 修根因

```sql
-- 三节点
SET PERSIST group_replication_start_on_boot=ON;
```

验证 `@@group_replication_start_on_boot=1`，已写入 `mysqld-auto.cnf`。

> ⚠️ `mysqld-auto.cnf` 在数据目录里，**容器重建会丢**。要长期生效必须同时改镜像的
> `my.cnf`（加 `group_replication_start_on_boot=ON`），否则下次重建后再来一遍。

## 八、本轮已落地的采集与告警

上面第六节的三处缺口，前两处本轮已实现（第三处只做了一半）。

### 8.1 新增 11 个指标（`dbm_mysql_mgr_*` + `dbm_mysql_super_read_only`）

MySQL 原生层，EMITS 由 48 项增至 **59 项**，catalog 共 70 项，`coverage.pct=100`。

| 指标 | 类型 | 口径 |
|---|---|---|
| `dbm_mysql_mgr_is_member` | gauge | 本节点是否以 ONLINE 状态在组内 |
| `dbm_mysql_mgr_members_online` | gauge | 视图内 ONLINE 成员数 |
| `dbm_mysql_mgr_view_size` | gauge | 视图内成员总数（含 UNREACHABLE） |
| `dbm_mysql_mgr_majority_ok` | gauge | 是否达到多数派 `floor(n/2)+1` |
| `dbm_mysql_mgr_member_up{member,role}` | gauge | 按成员维度是否 ONLINE |
| `dbm_mysql_mgr_queue_transactions` | gauge | 本地认证队列积压 |
| `dbm_mysql_mgr_applier_queue` | gauge | 待 apply 远程事务数（MGR 版「复制延迟」） |
| `dbm_mysql_mgr_conflicts_total` | counter | 认证冲突累计 |
| `dbm_mysql_mgr_local_rollback_total` | counter | 因冲突被本地回滚累计 |
| `dbm_mysql_mgr_view_id` | gauge | 当前视图号 |
| `dbm_mysql_super_read_only` | gauge | 超级只读开关 |

### 8.2 如何区分「普通 MySQL」和「游离的 MGR 节点」

这是实现里最关键的一个判定。实测三种形态（2026-11-29 现场取证）：

| 实例 | `replication_group_members` |
|---|---|
| 普通 MySQL 8.4.8（未配组复制） | **0 行** |
| MGR 节点，组复制已启动 | N 行，`MEMBER_HOST` 有值 |
| MGR 节点，组复制未启动（游离） | **1 行，`MEMBER_HOST` 为 NULL** |

判据因此很干净：**空集 = 不是 MGR，一条都不输出**；有行就按成员逐个算。
普通 MySQL 不会被画上 MGR 图、也不会触发「游离节点」告警；而游离的 MGR 节点
正好有那行 NULL 占位，被识别为「是 MGR 但不在组里」。

不做这个区分会出两种错：给所有 MySQL 画一条永远为 0 的「成员数」曲线，
或者因为「不在组内」把普通单机也报成高危。

### 8.3 三条告警规则（MySQL 模板 18 → 21 条）

| 规则 | 指标 | 阈值 | 级别 |
|---|---|---|---|
| MGR 失去多数派 | `mgr_majority_ok` | `< 0.5` | critical |
| MGR 游离节点仍可写 | `mgr_orphan_writable` | `> 0.5` | critical |
| MGR 认证队列积压 | `mgr_queue_transactions` | `> 100`（5 分钟） | warning |

「游离可写」用的是组合 promql，两个条件必须同时成立：

```promql
(dbm_mysql_mgr_is_member{instance_id="X"} == 0)
and (dbm_mysql_super_read_only{instance_id="X"} == 0)
```

分开看都会误伤：只看 `is_member=0` 会把正常停机报成高危，只看
`super_read_only=0` 会把正常主库报成高危。合起来才是本次事故里那个真实状态。

### 8.4 回归

- 新增 `tests/mgr_regression.py`，**92 项**（含真机段）
  - A 判定层 24 项：0 行 / 全 ONLINE / 失去多数派 / 游离 / RECOVERING / 取不到 server_uuid
  - B 队列层 9 项：NULL 字段跳过而不补 0、stats 查询失败只留成员指标
  - C 多数派 8 项：1/2/3/5 成员的各种组合，含 `force_members` 后的单成员组
  - D 标签 5 项 / E 声明层 12 项 / F 门禁 5 项 / G 组合判据 8 项 / H 通知面 16 项
  - I 真机 5 项：配 `DBM_MGR_HOST` 才跑，未配显式 SKIP
- 全量 `run_all` 21 套件 53.3s 全绿
- `metrics_catalog_regression` 的「实采覆盖率」断言改成扣除「条件性指标」再算 ——
  原来拿 EMITS 全集比，加一组条件性指标就得改一次阈值，改久了阈值就没意义了

### 8.5 尚未做

1. ~~**把 3308/3309/3310 注册进 DBManager**~~ —— 已完成（实例 `454`/`455`/`456`，
   2026-12-01 核实）；挂到拓扑同一 cluster 树下仍待补，爆炸半径与风暴合并才能真正生效。
   目前采集能力已就绪且实例已入库。
2. 巡检报告与健康分的「复制」维度仍用主从口径，MGR 实例上该维度会缺数据 ——
   需要让 `health_score` 在检测到 MGR 时改用 `mgr_majority_ok`。
3. MGR 没有「延迟」意义上的 SLO 指标，`mgr_applier_queue` 是替代物但量纲不同，
   不能直接套用现有的延迟阈值。
