# 容量预测与 Doris·StarRocks 可观测性（2026-12-01）

本轮补两个「数据已经在，但没人算」的缺口：

1. **表空间只报当前值，不报趋势** —— 运维要决策的是「什么时候扩容」，
   而原来只能看到「现在多大」。
2. **Doris / StarRocks 能采指标，但看不到查询与锁** —— 这两类实例刚注册进来
   （452 / 453），监控大盘有曲线，出问题却查不到「哪条 SQL 慢、谁在等锁」。

---

## 一、表空间增长预测

### 1.1 为什么必须落库

指标侧已有 `dbm_disk_used_bytes`（整盘）与 `dbm_disk_used_pct`（使用率），
但它们都是**实例级**口径，回答不了「哪张表在膨胀」。表级占用是「每张表一个标签」的
维度，塞进 VictoriaMetrics 会让序列基数按「实例 × 库 × 表」膨胀；而增长预测只需要
日粒度，一天一个点就够。

所以新增 `tablespace_snapshots` 表，唯一键
`(instance_id, schema_name, table_name, captured_on)`：**一天一行，同日覆盖**。

### 1.2 采样入口（三个，都能写快照）

| 入口 | 说明 |
|---|---|
| `GET /tablespace/analyze` | 打开分析页顺手记一条（分析本身就是一次测量） |
| `POST /tablespace/snapshot` | 显式采集，默认采 500 张表，供「换库前先打一针」 |
| 每日后台任务 | `TABLESPACE_SNAPSHOT_HOUR:MINUTE`（默认 03:30），逐实例采集 |

只打开页面才采样的话，一个三个月没人看的库永远是「采样不足」——
历史不会自己出现，所以定时任务是必需的，不是锦上添花。

> 口径变化：`/analyze` 内部按 `max(top_n, 100)` 取表（趋势需要足够多的表），
> 返回的 `tables` 仍按请求的 `top_n` 截断，但 `summary.total_tables` 现在是
> **扫描到的表数（上限 100）**，不是「全库总表数」。想拿准确总数请直接
> `SELECT COUNT(*) FROM information_schema.TABLES`。


后台任务的克制点：只连**能给出表级占用**的库类型（`TablespaceService.SUPPORTED_TYPES`）、
单实例 90 秒超时、连续 3 次失败即中止本轮（那是共性原因，继续试只是把同一段错误刷十遍）。

### 1.3 算法

`services/tablespace_trend.py`

| 项 | 做法 | 为什么 |
|---|---|---|
| 斜率 | 最小二乘，x = 距首日的天数 | 首尾相减只看两个端点，最后一天灌一次大批量导入斜率就翻倍 |
| 天数 | `days_to_full = 磁盘余量 / 日增速` | 表没有「上限」，写满的是盘；同一实例上所有表共用一个分母 |
| 磁盘余量 | `used / (pct/100) - used` | 不用 `1 - pct` 反推：pct 只有两位小数，TB 级盘上误差会被放大成几十 GB |
| 分档 | 7 / 30 / 90 天 → critical / warning / notice / ok | 与告警阈值同构，看图不用换算 |

### 1.4 三条不变量（都写进了代码注释与回归用例）

1. **采样缺失不插值**。只用真实采样点算斜率，缺口照实报（`samples` / `span_days`）。
   补点会让「中间三天没采到」看起来像稳定增长。
2. **样本不足不给预测**。少于 3 个不同日期、或跨度不足 2 天，只报当前值。
   两个点算出来的是「这两天之差」，拿它推 60 天等于编数。
3. **分母不明不给天数**。拿不到磁盘余量时只报增速，`days_to_full` 置空并说明原因。
   凭一个假设的容量算出「还有 12 天」，比不给结论危险得多。

实测样例（本地 MySQL，造 5 天历史，300MB/天）：

```
current_bytes: 3.17 GB   growth: 300 MB/天   free: 1.05 GB
days_to_full: 3.3 天   level: critical
```

### 1.5 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/tablespace/trend` | 按增速/写满时间返回排行，附 `free_source` 说明余量来源 |
| GET | `/tablespace/history` | 单表历史曲线（只含真实采样点） |
| POST | `/tablespace/snapshot` | 立即采集一次 |

`trend` 的返回里 `level=unknown` 的表会排在最后但仍然返回 ——
只给「有结论的几张表」会让人以为其余表没在增长。

前端：表空间页新增「增长预测」页签，含采集按钮、四张统计卡与排行表；
每行显示 `采样点数/跨度天数`，让读者自己判断结论有多可靠。

---

## 二、Doris / StarRocks 慢查询与锁

### 2.1 为什么不能照抄 MySQL 那套

这两个库没有 `performance_schema`，没有 InnoDB 锁表，慢日志也不在 SQL 层：

| 库 | 历史慢查询来源 | 默认状态 |
|---|---|---|
| Doris | `__internal_schema.audit_log`（FE 审计插件建表并写入） | 表已建好，**插件未开启**（0 行） |
| StarRocks | `starrocks_audit_db__.starrocks_audit_tbl__`（audit loader） | **库不存在**（需单独部署） |
| 两者 | `SHOW PROC '/current_queries'`：正在执行的查询 | 直接可用 |

### 2.2 两路取数，缺一路说实话

```
历史审计表可用 → 返回历史慢查询（source=audit_log / audit_loader）
              ↓ 不可用
退回运行中查询（source=current_queries），并在 note + history_reason 里写明原因
```

**绝不静默返回空列表**：空列表会被读成「最近没有慢查询」，而真相是「根本没在记」。
前端在表格上方固定显示来源条，空状态文案也随之切换成
「这只是『此刻没有』，不代表历史上没有」。

实测（实验环境）：

| 实例 | source | 说明 |
|---|---|---|
| Doris 452 | `current_queries` | 审计表存在但没有记录：需 `enable_audit_plugin=true` 并重启 FE |
| StarRocks 453 | `current_queries` | 未找到 `starrocks_audit_tbl__`：需部署 audit loader |

### 2.3 单位陷阱（实测，不是猜）

同一列名，两种类型：

| 库 | `ExecTime` 实测值 | 解析 |
|---|---|---|
| Doris | `1902`（查询跑了约 2 秒时读到） | 数字按**毫秒** |
| StarRocks | `"2.015 s"` | 带单位字符串 |

按空格切分的朴素实现会把 `2.015 s` 读成 2.015 毫秒 —— 差三个数量级，而排序
看起来仍然「正常」。所以统一走 `parse_duration_ms` / `parse_size_bytes`，
并且**去掉数字+单位后若仍有残留文本就返回 None**（避免 `700 rows` 被当成 700ms）。

StarRocks 的 `current_queries` 不返回 SQL 文本，只有 `query_id` 与耗时指标；
前端会把这一点写进来源说明，而不是留一列空白让人猜。

### 2.4 锁

| 库 | 锁视图 | 说明 |
|---|---|---|
| StarRocks | `sys.fe_locks`（lock_type / lock_object） | 0 行 = 此刻没有 FE 级锁对象 |
| Doris | 无 | `SHOW PROC '/transaction_locks'` 不存在，`sys.fe_locks` 也没有 |

Doris 走的是 `available=false` + 原因，而不是返回 0 条把「没有锁」和「看不了」
混为一谈 —— 后者会让人在故障时误判为「无锁竞争」。

---

## 三、验证

| 项 | 结果 |
|---|---|
| 新增回归 `capacity_regression.py` | **41/41**（斜率 4 + 预测分支 8 + 分档 1 + 分组 2 + 单位解析 12 + 行数 3 + 快照幂等 6 + 实际 5） |
| 真实采集 | Doris/SR 长查询各抓到 1 条（2.0s / 1.9s），字段与单位正确 |
| 快照幂等 | 同日连采两次均 200，库里仍是 1 行 |
| 后台日任务 | 12 实例一轮：335 行落库 / 5 跳过 / 0 失败 |

---

## 四、已知边界

1. **Doris 历史慢查询依赖 FE 插件**：本仓库不改被管实例的配置，开启方式写在返回的
   `history_reason` 里，由 DBA 决定何时开。
2. **StarRocks 无 SQL 文本**：`current_queries` 不返回 statement，只能定位到
   `query_id`，进一步分析需 `SHOW QUERY PROFILE`（未做自动展开）。
3. **`days_to_full` 的分母是整盘**：多实例共用一块盘时，每个实例都会各自算出
   相近的天数，不能相加。集群型数据库（Doris/SR）没有整盘口径，因此不参与预测。
4. **趋势只到表级**：分区表的各分区不单独记录，膨胀定位仍需
   `/tablespace/table-analyze` 或库侧视图。
5. **快照保留 180 天**：更久的历史对「何时扩容」没有决策价值，只会让表变大。

---

## 五、库表汇总（快照按库 + 表合并）：2026-12-02 追加

快照粒度是「实例 × 库 × 表 × 日」，一次采集落几百行；而要看的是「哪张表最大、哪个库最重」。
新增 `GET /tablespace/summary` 把每个实例的最新一条拍平后按 **(库, 表)** 合并成一张表，
页面在 `/ops` → 表空间 → 「库表汇总」。

| 项 | 做法 | 为什么 |
|---|---|---|
| 取最新 | `row_number() over (partition by 实例,库,表 order by 日期 desc)` | 按全局 `max(captured_on)` 过滤会把「昨天采过、今天没采」的实例整批丢掉 |
| 合并 | 字节/行数**相加**，输出 `instance_count`、`duplicate_tables` | 主从、镜像、实验环境同名库表各有一份快照，重复计入是合并口径的必然结果 |
| 兜底 | `total_bytes` 缺失才回退 `data + index` | `total = 0` 是真的空表；回退会把「空表」读成「有数据」 |
| 占比 | 表 / 库两级都按全平台总量算 | 一级占比看单表权重，库级占比看谁占大头 |
| 权限 | 管理员跨库；普通用户必须给 `database` 且实例收敛到有权限的 | 汇总行本身就是越权面 |
| 导出 | 前端 CSV（带 BOM，Excel 直开不乱码） | 166 行要能直接拿去开会 |

实测（12 实例 / 335 行快照）：合并后 **166 张表 / 9 个库 / 7 个实例**，总 1.87 GB，
其中 `stock_platform` 占 98%（镜像实例重复计入所致）。`duplicate_tables = 166` 说明
当前每个库表都至少出现在两个实例上 —— 这也正是必须把 `instance_count` 打到界面上的原因。

验证：`capacity_regression.py` 追加 D1（合并口径 11 项）+ D2（逐实例取最新 5 项），共 **57/57**。
