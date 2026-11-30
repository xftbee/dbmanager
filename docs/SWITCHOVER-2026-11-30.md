# 切换编排（Step 30）

> 2026-11-30 交付。主从切换与 MGR 主节点转移的**受控执行入口**：
> 预检 → 二次确认 → 分步执行 → 变更留痕 → 事后校验 → 有限回滚。

## 一、为什么现在做这一项

在这之前，平台把「看」的能力做齐了：实例注册、指标采集、健康分、告警、变更时间轴、
巡检报告。但**处置动作一个都没有**——发现主库有问题，用户还是得自己开终端敲
`group_replication_set_as_primary` 或 `CHANGE REPLICATION SOURCE TO`。

切换动作正好挂在这条已经打通的链上：

```
告警/健康分发现主库异常
        ↓
切换编排（预检 → 执行 → 校验）
        ↓
change_events（source=replication）→ RCA 能看到「刚才谁切过」
        ↓
instance_topology 更新 → 爆炸半径与告警收敛自动跟着新主走
```

## 二、支持范围

| 动作 | 支持 | 说明 |
|---|---|---|
| `mysql_switchover` | ✅ | MySQL 8.0 异步主从，GTID 与位点式两种模式都实现了 |
| `mgr_set_primary` | ✅ | MGR 单主模式，走 `group_replication_set_as_primary()` |
| `oracle_dg_switchover` | ❌ | **显式拒绝**，预检直接给 `block` 并说明原因 |

Oracle DG 不做不是偷懒：实验环境是单实例 19c、没有备库，broker 流程写出来无法验证。
给出一个「看起来能用」的按钮比不给按钮危险得多，所以选择显式声明不支持，
把需求落到「已知缺口」。

## 三、状态机

```
pending → running → succeeded
                  → failed           （不可逆点之前：已自动回滚）
                  → rolled_back
                  → manual_required  （不可逆点之后：只给人工清单）
```

`manual_required` 与 `failed` **必须分开**：前者意味着两端都可能可写，
「重试」会制造双写；后者才是可以放心重来的。

## 四、预检：不通过就不生成任务

预检是只读的，逐项读实时状态。`block` 一项都不能执行（服务端也会再拦一次）。

### MySQL 主从

| 项 | 级别 | 判据 |
|---|---|---|
| `instance_type` | block | 两端都是 `mysql` |
| `connectivity` | block | 两端可连 + 耗时 |
| `role_verify` | block | 目标确实是源的从库（见下文「身份判定」） |
| `replica_running` | block | `Replica_IO_Running` / `SQL_Running` 均为 Yes |
| `replica_lag` | block/warn | > 60s 阻断；10–60s 警告；NULL 警告 |
| `target_binlog` | block | `log_bin=ON`、`server_id≠0` 且 ≠ 源的 `server_id` |
| `gtid_mode` | block/info | 两端模式必须一致；OFF 走位点，ON 走 `AUTO_POSITION` |
| `log_slave_updates` | block | **GTID 关闭时目标必须开启**，否则位点式交接必然 1236 |
| `source_writable` | warn | 源已只读说明可能已在一次切换中 |
| `long_trx` | warn | 源上 > 5s 的活动事务（会让切换卡在等追平） |
| `repl_account` | block/warn | 源配置的账号在目标上存在，且具备 `REPLICATION SLAVE` |
| `siblings` | warn | 源上还有其他从库在拉 binlog → 切换后需人工改挂 |
| `repl_path` | info | 实际使用的改挂地址（见下文） |
| `topology` | ok/info | 拓扑登记是否与实时一致 |

### MGR 主节点转移

`connectivity` / `group_member` / `single_primary` / `majority` / `all_online` /
`primary_unique` / `target_online` / `target_not_primary` / `version`。

多数派口径 `floor(n/2)+1`；**先判「在不在组内」再判多数派**——
游离节点的 `majority_ok` 也是 0，顺序反了会把「掉队一台」误报成「全组停写」。

## 五、两个踩过的坑（都已写进代码）

### 1. 位点方向：两个不同的坐标

第一版把 `Relay_Master_Log_File` / `Exec_Master_Log_Pos` 当作交接位点，
在实验机上直接炸了：

```
Last_IO_Error: Got fatal error 1236 ... 'binlog truncated in the middle of event;
the first event 'binlog.000004' at 906, the last event read from './binlog.000004' at 126,
the last byte read from './binlog.000004' at 922.'
```

原因是这两个值是**旧主 binlog 里的坐标**，而「旧主改挂新主」要的是
**新主自己 binlog 里的坐标**。文件号凑巧相同，是最难查的那类错。

正确做法（`_step_capture_position`）：

| 用途 | 取什么 | 为什么 |
|---|---|---|
| 正向交接（旧主 → 新主） | 目标 `SHOW MASTER STATUS`（file/pos） | 旧主要从新主 binlog 末尾续读 |
| 回滚（新主 → 旧主） | 目标 `Relay_Master_Log_File` / `Exec_Master_Log_Pos` | 目标重新挂回旧主，按它在旧主 binlog 里已执行到的位置继续 |

顺带把 `stop_replica` 提到 `capture_position` 之前——先停线程再取位点，
否则取完位点又被复制推进，位点就旧了。

正向交接的硬前提是**新主开启 `log_slave_updates`**：它必须把从旧主收到的事件
也写进自己的 binlog，否则那段历史在新主上根本不存在。这条已升级为 `block` 级预检项。

### 2. 改挂地址：登记地址不是数据面地址

实验机是 Docker，实例登记的是 `106.15.47.173:3307`（宿主机映射端口）。
容器里的 MySQL 连不上这个地址（hairpin NAT 不成），但能连对端容器 `172.18.0.5:3306`。

如果按登记地址改挂，结果是**源端已冻结写入 → 改挂连不上**：
把一个可写集群变成只读集群，比不切换严重得多。

所以默认取两个值的组合（`detect_replication_endpoint`）：

- **host**：目标此刻正连着源拉 binlog，源上 `PROCESSLIST` 里记录的那个 IP
  ——这条连接真实存在，反向可达性基本成立；
- **port**：目标自己的 `@@port`（容器内监听端口），不是映射端口。

源上观测到多个从库、无法确定对应哪一个时，回落到登记地址并在预检里说明。
界面「高级」里还可以显式指定，优先于自动推断。

## 六、执行步骤

### MySQL 主从（9 步）

```
1  freeze_source       SET GLOBAL read_only=ON / super_read_only=ON
2  wait_catchup        轮询至 lag=0 且 read_pos==exec_pos（上限 90s）
3  stop_replica        STOP REPLICA
4  capture_position    正向 / 回滚 两个位点
5  reset_replica       RESET REPLICA ALL
6  promote_target      super_read_only=OFF / read_only=OFF   ← 不可逆点
7  repoint_source      CHANGE REPLICATION SOURCE TO ...
8  start_replica       START REPLICA
9  verify              双线程 Yes + 延迟归零 + 读写角色正确
```

顺序不能换的理由都写在 `build_mysql_plan()` 的注释里：先冻结再等追平（反过来永远追不上）、
先 `RESET REPLICA ALL` 再提升（残留配置会让新主继续连旧主，日志全是 1593）、
先提升再改挂（否则改挂能成功但复制线程起不来）。

### MGR（5 步）

```
1 snapshot_members  记录切换前成员视图
2 set_primary       group_replication_set_as_primary(目标 UUID)
3 wait_role         轮询至目标 PRIMARY + ONLINE（上限 90s）
4 check_read_only   目标可写、原主只读
5 verify            全组 ONLINE + 单一 PRIMARY
```

实例 → 成员的映射用 **`@@server_uuid`**，不用名字也不用端口：
容器里三个成员的 `MEMBER_PORT` 都是 3306，靠端口根本分不开。

## 七、回滚门禁

| 动作 | 允许条件 | 依据 |
|---|---|---|
| MySQL | `promote_target` **未完成** | 一旦目标被提升，两端都可写，自动回滚必然双写 |
| MGR | 原主仍在组内且有多数派 | `set_as_primary` 是干净的组内角色翻转，反向再调一次即可 |

过了不可逆点返回 `manual_required`，附人工处置清单，并把 `done_steps`、
交接位点留在 `steps` 里，人工续做时不用重新查。

## 八、拓扑自动登记

切换成功后会更新 `instance_topology`：

- MySQL：`source → target`（`replica_of`），target 变根节点；
- MGR：所有其它成员的父指向新主（`cluster_member_of`）。

MGR 组内本来没有固定父子，但爆炸半径和告警收敛需要一个「当前主」，
所以用当前主当父节点，切换时跟着改。

另外提供 `POST /switchover/topology/sync`：按**实时状态**把发现的复制关系批量补登记
（已存在的不动）。这条顺手补上了「MGR 三节点一直没登记拓扑」的老缺口。

## 九、验证记录（实验机 106.15.47.173）

| 场景 | 结果 |
|---|---|
| MGR 454(3308) → 455(3309) | 成功，< 1s；mgr2 变 PRIMARY，拓扑自动登记 454/456 → 455 |
| MGR 455 → 454（回切） | 成功，原拓扑恢复 |
| MySQL 357(3306) → 358(3307) | 成功；3307 可写、3306 变只读从库，lag=0 |
| 数据一致性 | 新主写入后旧主 2s 内可见，行数一致 |
| 旧主写保护 | `ERROR 1290 ... --super-read-only`，符合预期 |
| MySQL 358 → 357（回切） | 修复位点方向后成功，原拓扑恢复 |
| 变更留痕 | `change_events` 出现 `source=replication`，`trace_id=switchover#N` |

回归：`tests/switchover_regression.py` 68 项（`DBM_SWITCHOVER_LIVE=1` 时 76 项），
`tests/run_all.py` 23 套件全绿。

## 十、已知缺口

1. **Oracle Data Guard 切换**：无真实备库，未实现（显式拒绝）。
2. **多种从库**：源上有多个从库时，只处理选定的目标；其余需要人工改挂，
   预检会列出来并警告（源 `log_slave_updates=OFF` 时会额外提示无法级联）。
3. **MGR 多主模式**：直接 `block`，要求先 `group_replication_switch_to_single_primary_mode()`。
4. **切换后旧主保留 `super_read_only=ON`**：作为从库这是更安全的状态，
   但运维要手工改数据时必须先显式关闭；已在本文件记录，未在界面提示。
5. **无截图回归**：前端仅做了类型检查与模块编译验证，未接浏览器自动化。
