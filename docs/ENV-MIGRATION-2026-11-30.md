# 实验环境迁移 + 采集闭环打通（2026-11-30 夜）

实验机由 `101.132.100.253` 迁移至 `106.15.47.173`。本轮做了三件事：
把环境修回可用、把「注册实例」和「接入采集」之间的手工断层补上、
顺带补掉 Doris / StarRocks 缺失的连接上限分母。

---

## 一、环境核对与修复

新机器全部容器在跑（MySQL 主从 / MGR×3 / PG / Doris / StarRocks / ClickHouse /
Oracle 19c / 向量库若干），但有两处是坏的：

### 1. MGR 三节点全部 OFFLINE，且三个都可写

| 节点 | 端口 | 迁移后状态 | read_only | super_read_only |
|---|---|---:|---:|---:|
| mgr1 | 3308 | OFFLINE | 0 | 0 |
| mgr2 | 3309 | OFFLINE | 0 | 0 |
| mgr3 | 3310 | OFFLINE | 0 | 0 |

三个节点数据完全一致（`lab_user` 100 行，内容 MD5 与 GTID 均相同），无分叉，
可以原地自举。做法：mgr1 `bootstrap_group=ON` 起组，然后 mgr2/mgr3 依次加入。

**恢复过程中暴露的真问题**：mgr2 加入时卡在 `RECOVERING`，日志报

```
Error connecting to source 'rpl_user@mgr1:3306'
Message: Authentication plugin 'caching_sha2_password' ...
```

复制账号 `rpl_user` 用的是 `caching_sha2_password`，而组复制恢复通道
`group_replication_recovery_use_ssl=0`、`get_public_key=0` —— 两者都不满足，
MySQL 8 默认认证插件在 MGR 恢复通道上直接失败。

处置：三个节点 `SET PERSIST group_replication_recovery_get_public_key=ON`
（不改密码，避免影响其他使用该账号的场景）。之后 mgr2/mgr3 均在 5 秒内 ONLINE。

> 这里**不是**改 `rpl_user` 的认证插件更"正规"。公钥交换同样是被官方支持的
> 路径，且不需要知道该账号当前密码；在实验环境里选侵入性最小的那条。
> 生产环境更推荐为复制通道单独配 SSL，或直接把 `rpl_user` 设为
> `mysql_native_password`。

最终状态：三节点 ONLINE，1 PRIMARY + 2 SECONDARY，从节点自动 `super_read_only=ON`。
主写 → 2 秒内三节点一致；从节点写入被 `ERROR 1290` 拒绝。

### 2. Doris 有两条僵尸 BE，且新旧容器 IP 重叠

`SHOW BACKENDS` 返回 4 条记录：

| Host | Alive | TabletNum | TotalCapacity | ErrMsg |
|---|---:|---:|---|---|
| 172.17.0.5 | false | 11 | 299.891 GB | ConnectException: Connection refused |
| 172.17.0.7 | false | 10 | 299.891 GB | NoRouteToHostException |
| 172.17.0.3 | true | 10 | 299.891 GB | — |
| 172.17.0.2 | true | 10 | 299.891 GB | — |

`.5` / `.7` 是上一代容器的 IP。机器重启后 Docker 重新分配了地址，
新 BE 拿到 `.2` / `.3`，而 FE 元数据里旧记录还在。

**死节点上的 `TabletNum=11/10` 是过期统计**：`ADMIN SHOW REPLICA STATUS`
逐表查下来，`labdb.lab_user` 与 `labdb2.repl_test` 的全部 16 个副本都在
`.2` / `.3` 上，状态 NORMAL / OK。所以直接清理不会丢数据。

清理用 `ALTER SYSTEM DROPP BACKEND`（`DROP` 会被拒，提示 "use DROPP instead"）。
清理后 `backend_count=2`、`backend_down=0`、tablet 倾斜 1.0。

> 顺带印证一个产品判断：**`Alive=true` 但 `TabletNum=0` 且 `TotalCapacity=0`
> 应判为异常**。这次是 `Alive=false` 所以能看见；上次巡查遇到的僵尸 BE 是
> `Alive=true` 且 `ErrMsg` 为空，从列表上看完全健康。

---

## 二、注册实例 ≠ 接入采集（本轮修复的核心缺陷）

上一轮把 5 个实例写进了 `db_instances`，但健康分全是「尚未采集到任何指标」。
根因不在采集器，而在**两条互不相干的人工路径**：

- 路径 A：DBManager 里注册实例 → 写 `db_instances`
- 路径 B：vmagent 的 `scrape.yml` 里手写一条 job → `params.target: ["<id>"]`

只做 A 不做 B，指标永远进不了 VM。而健康分把「没数据」渲染成「未覆盖」，
跟「真没问题」在界面上几乎一样 —— 这是最坏的一种失败：**静默**。

### 改法：服务发现

后端新增两个端点（`api/v1/endpoints/metrics.py`）：

| 端点 | 作用 |
|---|---|
| `GET /sd/targets` | 返回全部实例的抓取目标（`__metrics_path__` + `instance_id` + `db_type`） |
| `GET /metrics/{instance_id}` | 路径式指标导出，行为与 `/metrics?target=` 完全一致 |

`/metrics?target=` 保留，因为已部署的配置和 SLO 回归里的直连断言都还在用它。

vmagent 侧从「N 个 job」收敛为「1 个 job」：

```yaml
  - job_name: dbmanager
    authorization:            # 抓取请求用
      type: Bearer
      credentials: "<METRICS_TOKEN>"
    http_sd_configs:
      - url: http://127.0.0.1:8000/sd/targets
        authorization:        # 拉清单用
          type: Bearer
          credentials: "<METRICS_TOKEN>"
```

### 两个踩过的坑，都写进注释了

1. **`refresh_interval` 不被 VM 识别**，启动直接 fatal：
   `field refresh_interval not found in type http.SDConfig`。
   删掉即可，VM 默认 60 秒刷新。
2. **`authorization` 必须写两处**。只写在一处时两种表现完全不同：
   - 只写在 `http_sd_configs` 里 → 目标清单齐全，但抓取请求不带 token，
     **targets 全 down、全部 401**
   - 只写在 job 级 → 拉清单时没 token，**清单为空，targets 里只剩 VM 自己**

   这个"两处都要"不是冗余配置，是 VM 的两条独立请求链路。注释里写清楚了。

效果：12 个实例全部 up，注册新实例后 60 秒内自动纳入采集，不需要再改配置文件。

---

## 三、Doris / StarRocks 补连接上限

健康分的连接维度要的是「已用 / 上限」，而这两个库的适配器只采了分子
（`dbm_connections_current`），分母缺失 → 该维度永远判定「未覆盖」，
显示为「doris 已接入，但本次未采集到数据」，看起来像采集失败。

实际原因是：**Doris/StarRocks 没有 MySQL 那种 `max_connections` 会话变量**，
`SHOW VARIABLES` 里查不到；上限在 FE 配置 `qe_max_connection` 里，要走
`ADMIN SHOW FRONTEND CONFIG`。

真机取到的值：Doris `1024`、StarRocks `4096`。

补上后，两个实例的连接维度从「未覆盖」变为「连接使用率 0%（1/1024）」「1/4096」，
覆盖率 Doris 93.3% → 93.8%、StarRocks 94.1% → 94.4%。

> 实现细节：StarRocks 的返回比 Doris 多一列 `AliasNames`，所以必须**按列名取值**，
> 不能按下标 —— 下标一挪就取到别名数组 `[]` 上，`float("[]")` 抛异常后静默丢指标。

---

## 四、验证结果

### 采集（真机 12 实例，全部 up）

| 实例 | 关键指标 | 实测值 |
|---|---|---|
| Doris 452 | backend_count / tablet_count / partition_count / 磁盘 | 2 / 20 / 10 / 28.33% |
| StarRocks 453 | 同上 | 2 / 135 / 18 / 28.33% |
| MGR 454（主） | view_size / online / majority / super_read_only | 3 / 3 / 1 / 0 |
| MGR 455（从） | 同上 | 3 / 3 / 1 / **1** |

分区数 10 / 18 与 `SHOW PROC '/statistic'` 的 Total 行逐一对得上，
上一轮修掉的「分区数翻倍」没有复现。

### 健康分

12 个实例全部 100 分 / good。MGR 的复制维度输出「组内 3/3 成员在线，健康」
—— 上一轮新增的组复制口径在真实集群上成立。

### 巡检报告

Doris（452）与 MGR（454）均可生成，`level=good`、`score=100`。

### 回归

- `m7_regression.py`：**317 项带真机全绿**（新增服务发现段 10 项）
- `run_all.py`：**22 套件 42.3s 全绿**

---

## 五、仍然存在的缺口（本轮未处理）

| # | 缺口 | 说明 |
|---|---|---|
| 1 | Doris/StarRocks 慢查询未接入 | `audit_log` 是按时间分区滚动的表，统计出来是「保留期内有多少条」而不是单调累计计数器。声明层 `dbm_slow_queries_total` 是 counter，喂窗口值会让 `rate()` 时正时负，所以宁可空着 |
| 2 | Doris/StarRocks 锁等待未接入 | 两库没有 MySQL 那种行锁等待视图，语义不对应，不能拿别的数字凑 |
| 3 | MGR 磁盘维度未覆盖 | 远程实例读不到数据目录。可在远端部署 node_exporter 补 |
| 4 | `/statistic` tablet 数与 BE 侧合计有差 | Doris Total=34 vs BE 侧 20，口径含 `__internal_schema` 与回收站，文档已注明 |
| 5 | `rpl_user` 认证方式 | 现用 `get_public_key=ON` 绕过。生产建议改 `mysql_native_password` 或配 SSL |
| 6 | `group_replication_start_on_boot` 写的是 `mysqld-auto.cnf` | 容器重建会丢，要长期生效须改镜像 `my.cnf` |
| 7 | VictoriaMetrics 仍在 `/tmp/vm-mgr` | 迁移机器/清理 `/tmp` 会丢存储，应迁 `brew services` |

其余功能缺口（跨实例数据迁移、主从切换编排、ChatOps 等）见 `OPS-CLOSURE-2026-11-30.md`。
