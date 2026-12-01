# Doris / StarRocks 集群巡查（1FE + 2BE）

- **时间**：2026-11-28
- **目标**：实验机 `101.132.100.253`，Doris `:9030`、StarRocks `:19030`
- **触发**：两个集群从「单 BE」改为「1FE + 2BE」后重新巡查
- **结论**：StarRocks 一开始就是健康的 2BE；Doris 的 2BE 只是进程层面的，
  数据面仍是 1BE，**已重建为标准 1FE + 2BE**（FE 与两个 BE 各自独立成容器）。
  巡查过程中还发现产品侧两个指标缺陷，已修。

---

## 一、结论摘要

| 集群 | 版本 | 拓扑 | 指标实测 | 结论 |
| --- | --- | --- | --- | --- |
| Doris | `doris-4.1.3-rc02` | 1 FE + 2 BE（重建后） | 14/14 项 | ✅ 两台都承载数据，副本 2，副本全 OK |
| StarRocks | `4.1.8-b16342f` | 1 FE + 2 BE | 16/16 项 | ✅ 分布均衡、无坏副本 |

产品侧采集两头都通：`m7_regression.py` **307 项**全绿（含两台真机）。

---

## 二、Doris：从「假 2BE」到真 2BE

### 2.1 巡查时的状态：BE2 是僵尸节点

`SHOW PROC '/backends'` 两行，`Alive` 都是 `true`：

| BackendId | Host | TabletNum | DataUsedCapacity | TotalCapacity | MaxDiskUsedPct |
| --- | --- | --- | --- | --- | --- |
| 1795847318170 | 127.0.0.1 | 42 | 95.009 KB | 299.891 GB | 26.80 % |
| 1795847318369 | 172.17.0.7 | **0** | **0.000** | **0.000** | **0.00 %** |

第二行三处不对：tablet 为 0、磁盘总量为 0、可用容量 `1.000 B`（哨兵值）。
但 `ErrMsg` 为空、`HeartbeatFailureCounter` 为 0 —— 从任何监控面板看都健康。

### 2.2 根因：镜像的 `all` 角色把自身地址写死成回环

证据链：

1. **BE2 日志**：20 分钟内 178 次
   `Unable to connect to 127.0.0.1:9020`，全部来自 `report_task_callback` ——
   上报线程（磁盘、tablet 数都走这条 RPC）在失败，只有心跳活着。
2. **FE 宣告的地址**：`SHOW PROC '/frontends'` 里 `Host = 127.0.0.1`。
3. **镜像入口脚本**：`my_ip()` 在 `DORIS_ROLE=all` 时**直接 `echo 127.0.0.1`**，
   于是 `priority_networks = 127.0.0.1/32`，FE 认为自己住在回环上。
   - BE1 与 FE 在同一个容器 → 它眼里 127.0.0.1 就是 FE，一切正常；
   - BE2 在另一个容器 → 127.0.0.1 是它自己 → 连接被拒。
4. **可达性对照**（BE2 容器内）：`127.0.0.1:9020` CLOSED、`172.17.0.4:9020` open。

同一段脚本还有两处硬编码，只对单节点成立：

```
force_olap_table_replication_num = 1   # 所有表强制单副本
disable_balance = true                 # 关掉副本均衡
```

所以这套「1FE + 2BE」在数据面永远只是 1BE：第二台既拿不到盘，也不会有数据搬过去。
`labdb.lab_user`、`labdb2.repl_test` 当时都是单副本，BE1 一挂数据直接不可用。

### 2.3 试过但无效的两条路

1. **改 `fe.conf` 的 `priority_networks` 后重启** —— 无效。FE 的自身地址在首次启动时
   写进了元数据，重启后仍按元数据里的 `127.0.0.1` 绑定。
2. **`ALTER SYSTEM MODIFY FRONTEND ... HOSTNAME`** —— 报
   `Could not determine master from helpers at [/172.17.0.4:9010]`：
   编辑日志端口 9010 只监听在回环上，换成可路由地址后 FE 连不上自己。
   重启后地址回退，集群本身无损。

结论：在这个镜像上，`role=all` 部署**不支持**再挂一个 BE，只能按角色拆容器。

### 2.4 重建结果（当前状态）

三个容器，各自独立：

| 容器 | 角色 | 内存 | 端口 | 关键参数 |
| --- | --- | --- | --- | --- |
| `dblab-doris` | FE | 3 GB（`FE_HEAP=2048m`） | 8030、9030 | `PRIORITY_NETWORKS=172.17.0.0/16` |
| `dblab-doris-be1` | BE | 3 GB（`BE_HEAP=512m`） | 8040、9050 | `BE_CONFIG_EXTRA="mem_limit = 70%"` |
| `dblab-doris-be2` | BE | 3 GB（`BE_HEAP=512m`） | 8041、9051 | 同上 |

两个 BE 都用 `--add-host fe:<FE_IP>` + `FE_MASTER=fe` 指向 FE。

现状：

| 项 | 值 |
| --- | --- |
| FE | 1 台，`172.17.0.4`，`FOLLOWER / IsMaster` |
| BE | `172.17.0.5`（27 tablet）、`172.17.0.7`（18 tablet），均 `Alive`、容量 299.891 GB |
| 副本 | `labdb.lab_user`、`labdb2.repl_test` 均 `replication_allocation = 2` |
| 副本健康 | `ADMIN SHOW REPLICA STATUS` 8/8 `OK`，`UnhealthyTabletNum = 0` |
| 数据 | `lab_user` 100 行（原数据完整回填）、`repl_test` 空表 |
| 倾斜 | tablet `1.2`、磁盘 `0 %`（新集群仍在均衡，正常） |
| 均衡 | 不再设置 `disable_balance`，`cluster_balance` pending/running 均为 0 |

### 2.5 重建过程中踩到的两个坑（值得记）

1. **BE 内存上限 40 % 太小**：镜像 `be.conf` 写死 `mem_limit = 40%`，
   2 GB 容器只有 819 MB 可用，而 BE 基线就占 730 MB。批量插 100 行直接触发
   `MEM_LIMIT_EXCEEDED: process memory used 929.29 MB, limit 819.20 MB`。
   修法：`BE_CONFIG_EXTRA="mem_limit = 70%"` + 容器内存 3 GB。
2. **重建 BE 后旧表副本全变 `isBad`**：表的副本指向旧容器的 backendId，
   新 BE 起来后这些副本找不到宿主，插入报
   `alive replica num 0 < load required replica num 2`。
   修法：删表重建（数据本来就没插进去）。

另注：`DataUsedCapacity` 在上报周期内会短暂为 `0.000`，约 1 分钟后才变成真实值
（9.305 KB / 6.702 KB）。这是上报延迟，不是缺数据 —— 不要为此补 0 或改口径。

---

## 三、StarRocks：一直是健康的

| 项 | 值 |
| --- | --- |
| FE | 1 台，`LEADER`，`172.21.0.10` |
| BE | `10002`（64 tablet，69 KB）、`10003`（65 tablet，134 KB），均 `Alive` |
| 磁盘 | 两台均 26.80 % |
| 副本 | `labdb.lab_user` `replication_num = 2`，4 分桶 × 2 = 8 副本 ✅ |
| 坏副本 | `Unhealthy` / `Inconsistent` / `Cloning` 均为 0 |
| 均衡 | tablet `1.008`、磁盘 `0 %` |

`history_tablets = 408` 是历史调度累计值，不是积压。

---

## 四、巡查发现的产品侧缺陷（已修）

### 4.1 分区数翻倍：`/statistic` 的汇总行被重复计入

`SHOW PROC '/statistic'` 按库一行，末尾还有一行 `DbId = 'Total'`，
`DbName` 存的是**库的个数**（不是库名）。两个 adapter 都无条件逐行求和，
于是这行（等于前面各行之和）又被加了一遍：

| 集群 | 真实分区数 | 修复前 | 修复后 |
| --- | --- | --- | --- |
| Doris | 8（6 + 1 + 1） | **16** | 8 |
| StarRocks | 16（15 + 1） | **32** | 16 |

这个错很难靠「出数」验证发现：数字不离谱、量级也正常，只有和 `Total` 行对账才知道
是两倍。上一轮真机验证只验了「有没有出数、在不在 EMITS 里」，所以漏过去了。

修法：有 `Total` 行就取它的值（FE 算的，口径一致），没有才逐库累加。

### 4.2 磁盘倾斜 100 %：无盘 BE 被当成「最空的盘」

倾斜度按 `(max - min) / max` 算。僵尸 BE 的 `MaxDiskUsedPct` 恒为 `0.00 %`，
于是 `(26.80 - 0) / 26.80 = 100 %` —— 报警说「磁盘严重倾斜」，
而真因是「这台机器没有可用存储」。照倾斜去排查，永远查不到根因。

修法：只有 `TotalCapacity > 0` 的 BE 参与磁盘倾斜比较；视图没有该列的老版本
保持原口径（看不到容量就不擅自把节点踢出统计）。
tablet 倾斜保留原语义 —— `27 : 0` 确实意味着数据全压在一台上，这个信号要留着。

---

## 五、指标口径变化

| 指标 | 变化 | 影响 |
| --- | --- | --- |
| `dbm_doris_partition_count` | 16 → 8 | 数值修正，历史曲线会出现一次台阶 |
| `dbm_sr_partition_count` | 32 → 16 | 同上 |
| `dbm_doris_disk_skew_pct` | 100 → 0 | 修复前是假报警，现在反映两台的真实偏差 |
| `dbm_doris_tablet_skew_ratio` | 2.0 → 1.2 | 重建后数据分散在两台 |
| `dbm_sr_*` | 无变化 | — |

覆盖率口径（EMITS）不变：Doris 14/15（93.3 %）、StarRocks 16/17（94.1 %），
缺口仍是 `dbm_slow_queries_total`。

---

## 六、复现方式

```bash
# 1. 拓扑与副本
mysql -h101.132.100.253 -P9030  -uroot -e "SHOW PROC '/backends'; SHOW PROC '/statistic';
                                            ADMIN SHOW REPLICA STATUS FROM labdb.lab_user"
mysql -h101.132.100.253 -P19030 -uroot -e "SHOW PROC '/backends'; SHOW PROC '/statistic'"

# 2. 产品侧采集（含真机）
cd backend && source venv/bin/activate
DBM_DORIS_HOST=101.132.100.253 DBM_DORIS_PORT=9030 \
DBM_SR_HOST=101.132.100.253   DBM_SR_PORT=19030 \
python3 tests/m7_regression.py          # 307 项，1 项跳过（TiDB 未配）
```

---

## 七、本次改动

**产品代码**（提交 `fd62ca8`）

- `backend/services/metrics/adapters/doris.py`：`_is_total_row()` / `_collect_statistic()`
  取汇总行、`_has_disk()` 过滤无盘 BE
- `backend/services/metrics/adapters/starrocks.py`：同上
- `backend/tests/m7_regression.py`：294 → **307 项**（+13），新增 Total 行、无盘 BE、
  缺 `TotalCapacity` 列三类断言

**实验环境**（不在仓库里）

- `dblab-doris` 重建为纯 FE（`DORIS_ROLE=fe`），新增 `dblab-doris-be1`，
  `dblab-doris-be2` 重建；三者都设 `PRIORITY_NETWORKS=172.17.0.0/16`
- 两个 BE 加 `mem_limit = 70%`、容器内存 3 GB
- `labdb.lab_user`（100 行）与 `labdb2.repl_test` 以 `replication_allocation=2` 重建

---

## 八、仍未覆盖

- 两集群**已注册为实例**（Doris `452` / StarRocks `453`，2026-12-01 核实），
  监控大盘与健康分可按实例查看；巡检报告尚未对两者单独出过
- Doris `dbm_slow_queries_total` 仍是已知缺口（`audit_log` 是按时间分区的滚动表，
  不是累计计数器）
- 容器无数据卷，`docker rm` 即丢数据；如需长期保留应挂载 `fe/meta` 与 `be/storage`
