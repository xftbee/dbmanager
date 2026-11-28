# Doris 4.1.3 / StarRocks 4.1.8 集群巡查（1FE + 2BE）

- **时间**：2026-11-28
- **目标**：实验机 `101.132.100.253`，Doris `:9030`、StarRocks `:19030`
- **触发**：两个集群从「all-in-one 单 BE」改为「1FE + 2BE」后重新巡查
- **结论**：**StarRocks 的 2BE 是真的；Doris 的 2BE 只有 1 台能用**，第二台是
  「心跳活着、数据面死了」的僵尸节点。巡查同时发现产品侧两个指标缺陷（已修）。

---

## 一、结论摘要

| 集群 | 版本 | 拓扑（进程） | 拓扑（数据面） | 指标实测 | 结论 |
| --- | --- | --- | --- | --- | --- |
| Doris | `doris-4.1.3-rc02` | 1 FE + 2 BE | **1 FE + 1 BE** | 13 项（1 项条件性不出） | ⚠️ BE2 僵尸，表副本数 = 1，无冗余 |
| StarRocks | `4.1.8-b16342f` | 1 FE + 2 BE | 1 FE + 2 BE | 16 项 | ✅ 分布均衡、无坏副本 |

两个集群的**产品侧采集**都已跑通（`m7_regression.py` E 组 307 项全绿，含真机）；
真正的问题不在采集代码，而在 Doris 的部署配置。

---

## 二、Doris：BE2 是僵尸节点

### 2.1 现象

`SHOW PROC '/backends'` 两行，`Alive` 都是 `true`：

| BackendId | Host | TabletNum | DataUsedCapacity | TotalCapacity | MaxDiskUsedPct | Cpu/Mem |
| --- | --- | --- | --- | --- | --- | --- |
| 1795847318170 | 127.0.0.1 | 42 | 95.009 KB | 299.891 GB | 26.80 % | 8 核 / 3 GB |
| 1795847318369 | 172.17.0.7 | **0** | **0.000** | **0.000** | **0.00 %** | 1 核 / 2 GB |

第二行有三处不对劲：tablet 为 0、磁盘总量为 0、可用容量 `1.000 B`（哨兵值）。
`ErrMsg` 却是空的，`HeartbeatFailureCounter` 也是 0 —— 所以从监控面板看，
**这台 BE 完全健康**。

### 2.2 证据链

1. **BE2 日志**：20 分钟内 178 次
   `Unable to connect to 127.0.0.1:9020`，来自 `report_task_callback` —— 上报线程
   （磁盘、tablet 数都走这条 RPC）全在失败，只有心跳活着。
2. **FE 配置**：`fe.conf` 里 `priority_networks = 127.0.0.1/32`。FE 认为自己就住在
   回环地址上，于是对外宣告「master 是 127.0.0.1:9020」。
   - BE1 与 FE 在同一个容器里 → 它眼里 127.0.0.1 就是 FE → 一切正常。
   - BE2 在另一个容器里 → 127.0.0.1 是它自己 → 连接被拒。
3. **可达性对照**（在 BE2 容器内测）：

   ```
   127.0.0.1:9020  CLOSED      ← FE 宣告的地址
   172.17.0.4:9020 open        ← FE 的真实地址
   ```

   即 BE2 的网络没问题，是 FE 把自己地址说错了。

### 2.3 影响

- `labdb.lab_user`、`labdb2.repl_test` 的 `replication_allocation = tag.location.default: 1`，
  **单副本**。BE2 接不了数据，等于所有 tablet 都压在 BE1 上 —— BE1 一挂，数据直接不可用。
- Doris 的负载均衡不会报警：`SHOW PROC '/cluster_balance'` 里 pending/running 都是 0，
  因为没有副本需要修复（副本本来就是 1 份），也没有可用的第二块盘可挪。

### 2.4 建议

1. FE 改 `priority_networks = 172.17.0.0/16`（或该 bridge 的实际网段）后重启 FE，
   让 FE 宣告 `172.17.0.4`；BE1（同容器）与 BE2（跨容器）都能到达。
2. 改完确认 BE2 的 `TotalCapacity` 不再为 0、`TabletNum` 开始增长。
3. 生产环境应把副本数设为 ≥ 2，否则「多 BE」只是多花内存，不带来任何冗余。

> 本次未动实验环境：重启单 FE 会有短暂不可用，等确认后再执行。

### 2.5 一处待解释的口径差异

`SHOW PROC '/statistic'` 汇总 30 个 tablet / 30 个副本，而 BE 侧 `TabletNum` 加起来是 42。
差 12 个。Doris 的 `TabletNum` 含回收站或元数据 tablet，与统计视图不是同一口径 ——
本版仍按 BE 侧求和（和「最满 BE 先打满」的容量判断一致），差异记录在此，不当作缺陷。

---

## 三、StarRocks：健康

| 项 | 值 |
| --- | --- |
| FE | 1 台，`LEADER`，`172.21.0.10`，运行 10269 s |
| BE | `10002`（64 tablet，69 KB）、`10003`（65 tablet，134 KB），均 `Alive` |
| 磁盘 | 两台均 26.80 %（300 GB 盘中已用 81 GB，含系统占用） |
| 内存 / CPU | 4.14 % / 0.1 %、4.15 % / 0.0 % |
| 副本 | `labdb.lab_user` `replication_num = 2`，4 分桶 × 2 = 8 副本 ✅ |
| 坏副本 | `UnhealthyTabletNum = 0`、`InconsistentTabletNum = 0`、`CloningTabletNum = 0` |
| 均衡 | tablet 倾斜 `1.008`、磁盘倾斜 `0 %`（64 : 65，几乎完美） |
| 待修复队列 | pending 0 / running 0 |

这是标准的 1FE+2BE 形态：数据确实分散在两台上，副本数 2，坏副本为 0。
`history_tablets = 408` 是历史调度记录累计值，不是积压。

---

## 四、巡查发现的产品侧缺陷（已修）

### 4.1 分区数翻倍：`/statistic` 的汇总行被重复计入

`SHOW PROC '/statistic'` 是**按库一行**，但最后还有一行 `DbId = 'Total'`，
`DbName` 存的是库的个数（不是库名）。两个 adapter 都是无条件逐行求和，
于是这一行（等于前面各行之和）又被加了一遍：

| 集群 | 真实分区数 | 修复前采集 | 修复后 |
| --- | --- | --- | --- |
| Doris | 8（6 + 1 + 1） | **16** | 8 |
| StarRocks | 16（15 + 1） | **32** | 16 |

这个错很难被「出数」验证发现：数字本身不离谱，量级也不荒谬，只有拿 Total 行
对一下才知道是两倍。上一轮真机验证只验了「有没有出数、在不在 EMITS 里」，
所以漏掉了 —— 本次补的回归断言直接钉住 `Total` 行。

修法：有 `Total` 行就取它的值（FE 算的，口径与我们一致），没有才逐库累加。

### 4.2 磁盘倾斜 100 %：无盘 BE 被当成「最空的盘」

`MaxDiskUsedPct` 取 `max - min` 算倾斜。Doris 的 BE2 因为没有可用存储，
`MaxDiskUsedPct` 恒为 `0.00 %`，于是：

```
(26.80 - 0) / 26.80 × 100 = 100 %   → 「磁盘严重倾斜」
```

而真实原因是「这台机器没有盘」。按倾斜去排查，永远查不到根因。

修法：只有 `TotalCapacity > 0` 的 BE 参与磁盘倾斜比较；视图没有 `TotalCapacity` 列
的老版本保持原口径（看不到容量就不擅自把节点踢出统计）。
Doris 现在只剩 1 块真盘，**分母不存在，该项不输出**（不补 0）。
tablet 倾斜保留原语义 —— `42 : 0` 确实是「数据全压在一台」，这条必须留着。

---

## 五、指标口径变化

| 指标 | 变化 | 影响 |
| --- | --- | --- |
| `dbm_doris_partition_count` | 16 → 8 | 数值修正。历史曲线会出现一次台阶，属于修正而非异常 |
| `dbm_sr_partition_count` | 32 → 16 | 同上 |
| `dbm_doris_disk_skew_pct` | 100 → 不输出 | 只剩 1 块真盘时无分母；若按 100 % 建过告警规则，会从「持续告警」变成「无数据」 |
| `dbm_doris_tablet_skew_ratio` | 2.0（不变） | 语义保持 |
| `dbm_sr_*` | 无变化 | 两台都有盘，倾斜照常计算 |

覆盖率（EMITS 口径）不变：Doris 14/15（93.3 %）、StarRocks 16/17（94.1 %），
缺口仍是 `dbm_slow_queries_total`。

---

## 六、复现方式

```bash
# 1. 集群拓扑与副本状态
mysql -h101.132.100.253 -P9030  -uroot -e "SHOW PROC '/backends'; SHOW PROC '/statistic'"
mysql -h101.132.100.253 -P19030 -uroot -e "SHOW PROC '/backends'; SHOW PROC '/statistic'"

# 2. 产品侧采集（含真机）
cd backend && source venv/bin/activate
DBM_DORIS_HOST=101.132.100.253 DBM_DORIS_PORT=9030 \
DBM_SR_HOST=101.132.100.253   DBM_SR_PORT=19030 \
python3 tests/m7_regression.py          # 307 项，1 项跳过（TiDB 未配）

# 3. 看 BE2 的上报失败
ssh root@101.132.100.253 'docker logs --since 20m dblab-doris-be2 | grep -c "fail to get master client"'
```

## 七、本次改动

- `backend/services/metrics/adapters/doris.py`：`_is_total_row()`、`_collect_statistic()` 取汇总行、
  `_has_disk()` 过滤无盘 BE
- `backend/services/metrics/adapters/starrocks.py`：同上
- `backend/tests/m7_regression.py`：294 → **307 项**（+13），新增 Total 行、无盘 BE、
  缺 `TotalCapacity` 列三类断言
- `backend/tests/run_all.py`：无改动；全量 20 套件 56.2 s 全绿

## 八、仍未覆盖

- **两集群未在 DBManager 里注册为实例**，因此监控大盘 / 健康分 / AI 巡检报告
  这三个消费侧功能还没有对它们跑过（本次巡查走的是 adapter 直采）。需要时
  可以补注册并接上 VictoriaMetrics 抓取。
- Doris 的 `dbm_slow_queries_total` 仍是已知缺口（`audit_log` 是按时间分区的滚动表，
  不是累计计数器，硬喂会让 `rate()` 时正时负）。
- BE2 修复后需重跑一次本条巡查，确认 `TotalCapacity` 与 tablet 分布恢复正常。
