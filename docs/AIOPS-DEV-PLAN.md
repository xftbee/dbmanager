# DBManager AIOps 开发计划（施工手册）

> 配套文档：`AIOPS-ROADMAP.md`（战略规划：做什么 / 为什么做）
> 本文档：**怎么做 / 每步操作 / 怎么验收**
>
> 分支：`aiops-dev`
> 创建日期：2026-10-31
> 状态：P1-P4 全部完成（Step 1-22，2026-11-14 收官）；端到端验收 74/74 通过（Step 23，2026-11-17）；
> 自测固化为「改后端必跑」（Step 24，2026-11-17）；SLO 错误预算上线（Step 25，2026-11-17）

---

## 0. 分支策略

```bash
# 已执行：从 main 拉出开发分支
git checkout -b aiops-dev      # done @ 8cd93ca

# 日常开发
git add -A && git commit -m "feat(aiops): xxx"

# 每个 Step 完成后打一个提交，便于回滚定位
# 全部验收通过后合并
git checkout main && git merge --no-ff aiops-dev -m "feat: AIOps MVP (P0+P1)"
```

**约定**
- 每个 Step 一个原子提交，提交信息带 `feat(aiops): Step N - 描述`
- 不直接改 `main`；`main` 上只允许 hotfix
- 新增依赖必须同步更新 `backend/requirements.txt` 并锁定版本
- 新增表必须同步更新 `backend/init_db.sql`

---

## 1. 环境基线（2026-10-31 已核实）

| 项 | 值 | 影响 |
|---|---|---|
| 架构 / 系统 | arm64 / macOS 26.7.1 (Tahoe) | 二进制选 arm64，Homebrew bottle 是 `arm64_tahoe`，正好匹配 |
| Homebrew | 7.0.11 已装 | 用 brew 安装，无需下载源码 |
| Docker | **未安装** | 不采用容器方案；将来验证国产库时上 Colima |
| Ollama | 运行中 `localhost:11434` | bge-m3 / qwen3.5 / gpt-oss:20b 可用（P2 才用） |
| MySQL | 本地 `127.0.0.1:3306` root 无密码 | MVP 唯一被测实例（instance_id=1, name=localmysql） |
| 后端 | FastAPI :8000，venv 在 `backend/venv` | 采集数据来源 |
| 前端 | Vite :5173 | 趋势图与告警中心 |
| 磁盘 | 剩余 254Gi | VM 保留 30 天足够 |

---

## 2. 变更记录（规划演进，重要）

本节记录规划过程中对原方案的调整，**开发时以本节为准，覆盖 ROADMAP 中已被替换的描述**。

| # | 原方案 | 调整后 | 原因 |
|---|---|---|---|
| 1 | 假设可用 Docker 部署时序库 | **改用 Homebrew 二进制** | 本机未安装 Docker；VM 是单静态二进制，无需容器化 |
| 2 | 独立部署 `vmagent` 采集 | **使用 VM 内置 promscrape** | Homebrew 版 VictoriaMetrics 自带抓取能力（启动参数 `-promscrape.config`），少一个进程 |
| 3 | 独立部署 `vmalert` 跑 PromQL 阈值规则 | **自研 `rule_evaluator.py`**（APScheduler 每 30s） | vmalert 规则在 YAML、自研基线告警在 DB，会形成两套并行体系；自研可统一事件模型、支持前端可视化编辑规则 |
| 4 | 外部组件 3 个（vmagent + VM + vmalert） | **外部组件 1 个（VictoriaMetrics）** | 上述 2、3 两条的合并结果 |
| 5 | Docker 作为前置条件 | **Docker 非必需**；仅在扩展达梦 DM8 / OceanBase 等无 macOS 原生包的数据库时才需要，届时用 Colima 替代 Docker Desktop | 见 ROADMAP「部署组件清单」 |
| 6 | 告警渠道先不定 | **先做通用 Webhook 适配器** | 一个适配器同时支持飞书/企微/钉钉，后续换渠道不改代码 |
| 7 | — | **MVP 只打通 MySQL 单实例** | 先验证链路，避免 12 种指标口径差异导致返工 |
| 8 | 用 `brew services` 托管 VM 进程 | **改用 `scripts/start-vm.sh` 手动启停** | 本机执行环境禁止注册 launchd GUI 任务（`Bootstrap failed: 5`）；数据目录也须避开受保护路径 |
| 9 | RCA 变更源直接查 `sql_workflows` | **改查统一 `change_events` 表** | 工单只是变更的一部分，参数调整/备份/处置/发版都不在工单里；统一事件流才能让 RCA 说清「什么变了」 |
| 10 | 各实例告警独立分发 | **按拓扑关系做风暴合并** | 无拓扑时 10 个实例同时报警就是 10 条工单；有了主从/集群关系才能算爆炸半径、收敛关联告警 |
| 11 | 以为数据库指标够用 | **补主机层 `dbm_host_*` 指标** | 数据库变慢一半原因在宿主机（iowait/内存）；只有 DB 指标时诊断到顶是「慢查询多了」 |
| 12 | 远程实例主机指标也想采 | **MVP 只采与 exporter 同机的主机** | 远程主机需 SSH/agent，复杂度高且与「直连不建隧道」约定冲突；文档明示后续可用 node_exporter 补 |
| 13 | 拓扑用多父 DAG（一个实例挂多个父） | **单父树 + `instance_id` UNIQUE** | 告警收敛与爆炸半径都依赖「唯一归属」；多父会让「这条告警算谁的子树」产生二义，收敛结果随遍历顺序漂移 |
| 14 | 增加 `serves_app` 关系类型 | **只留 replica_of / cluster_member_of，应用名降级为 `app_name` 标签** | 应用不是实例，作为父节点会让树里混进非数据库节点，所有递归都要额外判类型 |
| 15 | 沿用 `datetime.now(timezone.utc)` 写告警事件 | **统一改本地朴素时间** | MySQL DATETIME 无时区，存 UTC 会让事件比界面早 8 小时，RCA 窗口过滤直接命中不到最近告警（静默失效） |
| 16 | 每条规则命中就立即通知 | **两阶段：轮末统一合并后再通知** | 先通知再合并等于没合并；Webhook 实际仍收到 N 条，值班人照样被刷屏 |
| 17 | `dbm_host_*` 速率指标由 VM `rate()` 派生 | **exporter 侧直接算速率 gauge（字节/秒）** | psutil 给的是开机累计值，进程重启就跳变，当 counter 用会让 rate 出现负值尖峰；exporter 自算速率不依赖抓取间隔，PromQL 也不用再包一层 |
| 18 | 只加 `dbm_host_iowait_percent` 作为磁盘瓶颈信号 | **同时纳入 `host_cpu` / `host_mem` 基线检测与 RCA** | iowait 是 Linux 独有字段，macOS/Windows 上恒为 0（本项目开发机就是 macOS），只靠它等于该规则在开发环境永远不触发 |
| 19 | RCA 主机维度沿用 z-score | **改绝对水位阈值（85% CPU / 90% 内存 / 90% 磁盘 / 15% iowait）** | z-score 只说明"和平时不一样"：CPU 常年 20% 的机器涨到 40% 是 10σ 却完全不值得排查，而"快撑不住"必须靠绝对值判断 |

### 归档：为将来保留的两个可选项
- `brew install prometheus` — 若日后要迁回纯 Prometheus 生态
- `brew install colima docker && colima start --cpu 4 --memory 8` — 若需要容器（国产库验证、CI 集成测试、一键交付）

---

## 3. 施工步骤

### Step 1 · 安装并启动 VictoriaMetrics ✅ 已完成（2026-10-31）

**目标**：`:8428` 可写入、可查询、可持久化。

**实际做法（已适配本机环境，不要照抄原 `brew services` 方案）**
```bash
# 1. 安装（bottled 1.155.0，一次成功，18.1MB）
brew install victoriametrics

# 2. 抓取配置：/opt/homebrew/etc/victoriametrics/scrape.yml
#    - job "victoriametrics"：自监控
#    - job "dbmanager"：metrics_path=/metrics，params.target=["1"]，
#      authorization.credentials=<METRICS_TOKEN>，target=127.0.0.1:8000

# 3. 启停（必须用脚本，原因见下方三个环境问题）
cd dbmanager
./scripts/start-vm.sh     # 前台运行；后台用 nohup 或受管理后台任务
./scripts/stop-vm.sh      # 停止
```

#### Step 1 遇到并解决的三个环境问题（后续所有常驻服务都会遇到）

| # | 现象 | 根因 | 解决 |
|---|---|---|---|
| 1 | `brew services start` 报 `Bootstrap failed: 5: Input/output error`；自写 LaunchAgent + `launchctl bootstrap gui/501` 同样失败 | 当前执行环境禁止注册 GUI 域 launchd 任务 | 放弃守护进程方案，改用 `scripts/start-vm.sh`（前台/受管理后台任务） |
| 2 | 启动即 panic：`delete /opt/homebrew/var/victoriametrics-data/metadata/minTimestampForCompositeIndex.tmp.1` 被安全规则拦截 | 安全策略禁止删除 `/opt/homebrew/var` 下文件 | `-storageDataPath` 改到 `dbmanager/.data/victoriametrics`（已加入 `.gitignore`） |
| 3 | 写入后立刻查询返回 `result: []` | VM 默认 `-search.latencyOffset=30s`，查询窗口避开最近 30 秒 | 启动参数加 `-search.latencyOffset=5s`；验证落盘改用 `/api/v1/export` |

**验收结果（已通过）**
```bash
# 写入
curl -s -X POST 'http://127.0.0.1:8428/api/v1/import/prometheus' -d 'dbm_test_metric{instance_id="1"} 42'
# export 确认落盘
curl -s 'http://127.0.0.1:8428/api/v1/export?match[]=dbm_test_metric'
#   → {"metric":{"__name__":"dbm_test_metric","instance_id":"1"},"values":[42],"timestamps":[...]}
# 5 秒后可查询
curl -s 'http://127.0.0.1:8428/api/v1/query?query=dbm_test_metric'
#   → value: [<ts>, "42"]
# 重启 VM 后数据仍在 → 持久化通过
# 抓取目标：victoriametrics=up，dbmanager=down（Step 2 待实现端点）
```
✅ **通过**

**回滚**：`./scripts/stop-vm.sh`；彻底卸载 `brew uninstall victoriametrics`

---

### Step 2 · 实现导出器与 `/metrics` 端点（MySQL）✅ 已完成（2026-10-31）

**目标**：`GET /metrics?target=<instance_id>` 返回规范 Prometheus 文本。

**产出文件**
| 文件 | 内容 |
|---|---|
| `backend/services/metrics_exporter.py` | `MetricsExporter.render(instance, password, instance_id, scrape_timeout, disk_ttl) -> str`；内部 `_collect_mysql` 一次连接批量查询 |
| `backend/api/v1/endpoints/metrics.py` | `GET /metrics`，query 参数 `target`；**不走 JWT，走固定 Token + IP 白名单** |
| `backend/core/config.py` | 新增 `METRICS_TOKEN` / `METRICS_ALLOWED_IPS` / `METRICS_DISK_CACHE_TTL` / `METRICS_SCRAPE_TIMEOUT` / `VM_BASE_URL` / `VM_QUERY_TIMEOUT` |
| `backend/.env` | 写入 `METRICS_TOKEN`（与 scrape.yml 的 credentials 一致） |
| `main.py` | `app.include_router(metrics_endpoint.router)` —— **单独注册，不经过 `/api/v1` 前缀** |
| `core/encryption.py` | 修复：`decrypt_password("")` 直接返回 `""`，不再抛 `InvalidToken` |

**关键约束**
- 输出 Content-Type：`text/plain; version=0.0.4; charset=utf-8`
- 采集失败 → `dbm_up 0` + `dbm_exporter_errors_total` +1，**绝不抛 500**（否则 VM 侧看不到任何指标）
- 单次采集整体超时 5s，磁盘类重查询单独 30s 缓存（Redis 或进程内 TTL）
- 响应中**只允许出现指标名与数值**，禁止泄露表名、SQL、实例密码等任何业务信息

**实际输出的 14 个指标**
`dbm_up` / `dbm_scrape_duration_seconds` / `dbm_exporter_errors_total` / `dbm_uptime_seconds` / `dbm_connections_current` / `dbm_connections_running` / `dbm_connections_max_used` / `dbm_connections_limit` / `dbm_questions_total` / `dbm_slow_queries_total` / `dbm_lock_waits_current` / `dbm_innodb_buffer_pool_hit_ratio` / `dbm_open_tables` / `dbm_disk_used_bytes`

**实现要点**
- `SHOW GLOBAL STATUS` 一次取全量后在 Python 侧过滤，避免多次往返
- 磁盘用量扫 `information_schema.TABLES` 较重，缓存 300s（`METRICS_DISK_CACHE_TTL`）
- `SHOW SLAVE STATUS` 在非从库上必报错，失败后缓存 300s 不再重试
- `dbm_exporter_errors_total` 用进程内字典累计（重启归零，符合 counter 语义）
- 采集失败一律输出 `dbm_up 0`，**绝不抛 500**

#### 新发现 1：curl 访问 8000 被沙箱网络拦截（影响后续所有联调）

| 现象 | 根因 | 规避方式 |
|---|---|---|
| Bash 里 `curl 127.0.0.1:8000` 返回 `upstream connect failed` 或 `HTTP 502`，但后端日志显示请求确实到达 | 命令执行沙箱的代理无法回连本地业务端口 | **改用 VM(8428) 侧验证**：查 `dbm_*` 与 `/api/v1/targets` 即可证明端点正常；8428 未被拦 |

#### 新发现 2：实例密码密文由历史密钥加密

- `db_instances.id=1` 的 `password_encrypted` 非空但当前 `ENCRYPTION_KEY` 解不开
- 不影响采集：`metrics.py` catch 后按空密码继续，本地 root 无密码可正常连接
- 彻底修复：在实例编辑页重新保存一次密码即可用当前密钥重新加密

✅ **已通过**

---

### Step 3 · 打通采集链路 ✅ 已完成（2026-10-31）

**验收结果**
```
job=dbmanager        health=up
job=victoriametrics  health=up

VM 中 dbm_* 指标名共 14 个

dbm_up                              1
dbm_connections_current             2
dbm_connections_limit             151
dbm_questions_total             23215   （持续增长，证明采集在跑）
dbm_slow_queries_total              0
dbm_innodb_buffer_pool_hit_ratio  0.9695
dbm_disk_used_bytes          985612288  （≈940MB）
dbm_scrape_duration_seconds      0.0066  （6.6ms）
dbm_exporter_errors_total           0
```
✅ `up{job="dbmanager"}==1` 且 `dbm_up==1`，数据全部合理

**排障经验**：若 `up==0`，先看 `curl -s 'http://127.0.0.1:8428/api/v1/targets'` 的 `lastError`，再查后端日志确认 `/metrics` 是否被调用。

---

### Step 4 · 趋势查询与前端图表 ✅ 已完成（2026-11-01）

**目标**：`MonitorView` 新增「趋势」Tab，能画 24h/7d 曲线。

**实际产出**
| 文件 | 内容 |
|---|---|
| `backend/services/vm_client.py` | `VMClient.query/query_range`（httpx 连接池复用，超时 5s）；`TREND_METRICS` 语义名→PromQL 映射；`RANGE_PRESETS` 1h(60s步长)/24h(5m)/7d(30m)；`VMClientError` 失败由调用方降级 |
| `backend/api/v1/endpoints/monitor.py` | 新增 `GET /monitor/trend`（权限校验复用实例逻辑；VM 不可用时降级返回空曲线+`degraded:true`，不报 500）与 `GET /monitor/vm-status`（链路健康） |
| `frontend/src/api/monitor.ts` | 新增 `getTrend()` / `getVMStatus()` + `TrendResponse` 类型 |
| `frontend/src/views/monitor/MonitorView.vue` | 新增「趋势」Tab（默认 Tab）+ ECharts 渐变面积图 + 8 指标 × 3 区间切换 + 采集中断提示 |

**指标枚举**（后端 `TREND_METRICS` 为唯一事实源）
`qps` / `connections` / `threads_running` / `slow_queries_rate` / `buffer_pool_hit_ratio` / `lock_waits` / `disk_used` / `up`

**实现要点**
- 前端只传语义名，PromQL 由后端构造（不暴露任意查询）
- 图表在 `nextTick()` 后初始化（v-else-if 挂载时序）；`onUnmounted` dispose 实例
- 验证方式：沙箱拦 8000，用 `TestClient` 进程内验证 HTTP + 直连 VM 验证数据

✅ **验收通过**：1h 区间 qps 28 个数据点（QPS≈0.1-0.35）、连接数 2、命中率 96.94%、磁盘 939.95MB；非法 metric/range 均返回 400；`vm-status` 返回 `{available: true}`

**提交**：`feat(aiops): Step 4 - 指标趋势查询与可视化`

---

### Step 5 · 健康分与实例列表徽章 ✅ 已完成（2026-11-01）

**目标**：实例列表每行显示 0-100 健康分（红/黄/绿）。

**实际产出**
| 文件 | 内容 |
|---|---|
| `backend/services/health_score.py` | `compute_health()` 单实例 + `compute_health_batch()` 批量（**正则多实例一次查询，8 次往返覆盖所有实例**，无 N+1）；`WEIGHTS` 5 维权重常量 |
| `backend/api/v1/endpoints/instances.py` | `GET /instances/health`（批量，注册在 `/{instance_id}` 之前避免路径冲突）与 `GET /instances/{id}/health`（详情，走 `PermissionService` 权限校验） |
| `frontend/src/api/instance.ts` | `getHealthBatch()` / `getHealth()` + `InstanceHealth` / `HealthDimension` 类型 |
| `frontend/src/views/connections/InstancesView.vue` | 实例名后健康分徽章（圆点+分数），点击跳详情；`unknown` 显示"未采集"灰色 |
| `frontend/src/views/monitor/HealthScoreView.vue` | 环形总分 + 5 维雷达图（ECharts）+ 扣分原因表格 |
| `frontend/src/router/index.ts` | 新增 `health/:id` 路由（默认跳 `/instances` 徽章） |

**评分规则**
| 维度 | 权重 | 扣分逻辑 |
|---|---|---|
| 连接数 | 25% | 使用率 <60% 满分；60-80% 扣至 80；80-90% 扣至 40；≥90% 0 分 |
| 慢查询 | 20% | 0 条/分 满分；<1 条/分 90；1-10 条/分 50；≥10 条/分 0 分 |
| 锁等待 | 20% | 0 满分；1-4 个 80；5-19 个 40；≥20 个 0 分 |
| 磁盘 | 20% | <10GB 满分；10-20GB 50；≥20GB 0 分 |
| 复制 | 15% | 非主从架构满分；延迟 <30s 满分、30-300s 40、≥300s 0 |

分级：≥85 good（绿）/ 70-84 warn（黄）/ <70 critical（红）；`dbm_up=0` 直接 0 分；从未采集 → `score=null, level=unknown`（灰色，不误判为红色）

**设计决策**：健康分从 VM 取最近 30s 的 `last_over_time(...)`，**不直连目标数据库** —— 列表页有 N 个实例时不产生 N 次数据库连接开销；某个维度取数失败视为"无数据按满分"，避免监控自身故障把业务实例打成红色。

**踩坑**：批量查询模板里 `{instance_id=~"..."}` 会被 Python `.format()` 当成占位符报错，需写成 `{{instance_id=~"{ids}"}}`。

✅ **验收通过**
```
batch health: 2 个实例 → id=1 localmysql score=100.0 good available=True
                            id=2 test_instance score=null unknown（未采集）
detail health: 5 维度，连接数 1% 满分 / 无慢查询 / 无锁等待 / 0.9GB 磁盘 / 非主从
```

**提交**：`feat(aiops): Step 5 - 实例健康分`

---

### Step 6 · 告警规则与事件（补齐空壳）

**目标**：`alert.py` 从 6 行空壳变为可用模块。

**数据表**（同步更新 `init_db.sql`）
```sql
alert_rules      -- id, name, instance_id, metric, operator, threshold, for_seconds,
                 -- level, enabled, channel_ids(JSON), created_by, created_at, updated_at
alert_events     -- id, rule_id, instance_id, level, metric_value, status, source(rule/baseline),
                 -- dedup_key, fired_at, acked_by, acked_at, resolved_at
alert_channels   -- id, name, type(webhook), url(加密), headers(加密), enabled
metric_targets   -- id, instance_id, enabled, interval_seconds, last_scrape_at, last_error
```

**实际产出**
| 文件 | 内容 |
|---|---|
| `backend/models/alert.py` | 重写 4 张表：`alert_rules`（metric/operator/threshold/for_seconds/level/channel_ids/cooldown_minutes）、`alert_events`（状态机 + source + dedup_key + first_hit_at）、`alert_channels`（url/headers 加密）、`metric_targets`（采集开关 + 连续失败计数） |
| `backend/db/database.py` | `init_db()` 增加 `alert` 模型导入（否则 `create_all` 不会建这 4 张表） |
| `backend/services/alert_service.py` | 规则校验/CRUD、事件分页查询、ack/resolve、`build_dedup_key`、`get_active_event`（抑制）、`stats`、渠道与 target 查询 |
| `backend/services/notify_service.py` | 4 种渠道消息体适配（飞书卡片 / 企微 markdown / 钉钉 markdown / 通用 JSON）、`mask_url` 脱敏、投递失败不抛异常 |
| `backend/schemas/alert.py` | Pydantic v2 模型，渠道响应只含 `url_masked` |
| `backend/api/v1/endpoints/alert.py` | 13 个接口：规则 CRUD、事件列表/stats/ack/resolve、渠道 CRUD/test、targets 开关 |
| `backend/init_db.sql` | 追加 4 张表 DDL（含索引与外键） |
| `frontend/src/api/alert.ts` | 重写：原文件打的是 `/alert`（后端是 `/alerts`）且二次 `res.data` 解包；现统一 `/alerts/*`，导出 `METRIC_OPTIONS`/`OPERATOR_OPTIONS` |
| `frontend/src/views/ops/AlertView.vue` | 重写为告警中心：3 Tab（事件流/规则/渠道）+ 5 统计卡 + 规则弹窗 + 渠道弹窗 + 测试发送 |

**接口**
| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST | `/alerts/rules` | 规则列表/创建 |
| PUT/DELETE | `/alerts/rules/{id}` | 更新/删除（删除保留历史事件） |
| GET | `/alerts/events` | 事件分页 + 状态/级别/实例/来源筛选 |
| GET | `/alerts/stats` | 各状态计数 + 启用规则数 |
| POST | `/alerts/events/{id}/ack` | 确认 |
| POST | `/alerts/events/{id}/resolve` | 关闭 |
| GET/POST | `/alerts/channels` | 渠道列表/创建（仅 admin） |
| PUT/DELETE | `/alerts/channels/{id}` | 修改/删除（仅 admin） |
| POST | `/alerts/channels/{id}/test` | 发送测试消息 |
| GET | `/alerts/targets` | 采集清单 |
| PUT | `/alerts/targets/{instance_id}` | 启用/禁用采集 |

**安全**
- 全部接口 `Depends(get_current_user)`；非 admin 需 `PermissionService.check_user_access`（IDOR 校验）
- 渠道仅 admin 可配置；URL 与 headers 用 Fernet 加密，响应**只返回 `scheme://host/***`**（飞书 token 就在路径里，露任意一段等于泄露凭据）
- 规则指标走白名单校验（`TREND_METRICS`），不接受任意 PromQL

**踩坑**
- `{instance_id=~"..."}` 这类 PromQL 大括号会被 Python `.format()` 当占位符 → 需写 `{{ }}`
- 模型未在 `init_db()` 中 import 时 `create_all` 不建表

✅ **验收通过**
```
表数量 24（新增 alert_channels / alert_events / alert_rules / metric_targets）
创建渠道 201 | 脱敏后 https://open.feishu.cn/*** | 响应不含 token
创建规则 201 | 非法指标 400 | 规则列表 200
事件列表 200 total=0 | stats {pending:0,firing:0,ack:0,resolved:0,active_rules:1}
删除规则/渠道 200
```

**提交**：`feat(aiops): Step 6 - 告警规则与事件中心`

---

### Step 7 · 规则评估器与 Webhook 通知 ✅ 已完成（2026-11-01）

**目标**：阈值触发后 5 分钟内收到 Webhook。

**实际产出**
| 文件 | 内容 |
|---|---|
| `backend/services/rule_evaluator.py` | `RuleEvaluator.evaluate_once(session_factory)` 一轮评估；`start()/stop()` 挂到既有 `AsyncIOScheduler`（与定时 SQL 共用，不新增进程） |
| `backend/main.py` | lifespan 中注册（`interval=30s, max_instances=1, coalesce=True`），启停均带 try/except 不影响主服务 |

**`for` 语义实现**
```
首次满足 → 建 status=pending，记 first_hit_at（for_seconds=0 直接 firing）
pending 且 now - first_hit_at >= for_seconds → 转 firing + 通知
firing / ack 期间 → 不重复建事件、不重复通知（防告警风暴）
条件恢复 → 该 dedup_key 下未关闭事件全部置 resolved（自动恢复）
无数据（VM 无该 series）→ 状态未知，不动事件（避免"采集中断"被误判为"已恢复"）
```

**去重键**：`dedup_key = f"{rule_id}:{instance_id}:{metric}"`（比对计划原文多了 metric，便于同实例多指标独立抑制）

**健壮性设计**
- 单条规则异常只记日志继续下一条（某实例连不上不拖垮整轮）
- `target.enabled=false` 的实例直接跳过其规则
- 先落库再通知；通知失败只把 `notified` 置 False，不影响事件

✅ **验收通过（实测三轮）**
```
触发轮: rules=1 matched=1 created=1 fired=1 notified=1
  → 本地 Webhook 接收器收到 1 条飞书卡片，路径 /hook/test-token 正确
抑制轮: created=0 fired=0 notified=0，累计仍 1 条（无重复轰炸）
恢复轮: 阈值上调后 resolved=1，事件状态变 resolved
for_seconds=60 规则：首轮 pending → 回拨 first_hit_at 61s 后转 firing
```

**提交**：`feat(aiops): Step 7 - 规则评估器与 Webhook 通知`

---

### Step 8 · 动态基线异常检测

**目标**：无需人工设阈值，识别指标偏离历史基线。

**实际产出**
| 文件 | 内容 |
|---|---|
| `backend/services/anomaly_detector.py` | `AnomalyDetector.detect_once()`：拉 7d 历史（5m 步长）→ 同小时段过滤 → μ/σ → EWMA 平滑当前值 → 偏离判定 → 写/关事件；`start()/stop()` 挂调度器（5min） |
| `backend/main.py` | lifespan 注册/注销（try/except 包裹，不影响主服务） |

**算法约定**
- 窗口：`HISTORY_DAYS=7`，`STEP=300s`；只用**与当前小时相同**的历史点（规避白天/凌晨周期）
- 阈值：`|EWMA(x) - μ| > 3σ`（`SIGMA_K=3.0`）；级别：> 5σ 为 critical，其余 warning
- 平滑：`EWMA_ALPHA=0.3`，抑制单点毛刺
- 最小样本：`MIN_SAMPLES=30`，不足则跳过（冷启动保护）；同小时样本不足时退化为全量基线
- σ 退化保护：σ < 1e-9（常数序列）时用 `max(|μ|*5%, 1e-6)` 作为下限
- 频率：每 5 分钟一轮；参与指标 6 个（qps/connections/slow_queries_rate/lock_waits/buffer_pool_hit_ratio/disk_used，`up` 不参与）
- 事件键 `baseline:{instance_id}:{metric}`，与规则告警互不干扰

✅ **验收通过（合成数据，因 VM 仅 1 小时历史会正常触发冷启动保护）**
```
异常轮：series=12 anomalies=12 created=12（2 实例 × 6 指标）
  事件："基线异常：QPS（每秒查询数）" | qps | warning | firing | source=baseline
恢复轮：resolved=12，全部基线事件转为 resolved
```

**提交**：`feat(aiops): Step 8 - 动态基线异常检测`

---

## 4. P2 诊断层施工记录（Step 9-12）

> 契约不变：仍然只有 VictoriaMetrics 一个外部进程。LLM 走本地 Ollama，
> 向量检索用进程内暴力余弦（不引入 Milvus/Qdrant），处置动作复用既有审批流。

### Step 9 AI Provider 抽象层 + 会话持久化

新增 `models/ai.py`（ai_conversations / ai_messages）、`services/llm_provider.py`、
`services/ai_conversation_service.py`，`/api/v1/ai/conversations*` 由内存态改为落库。

- 双协议：`native`（OpenAI function calling）与 `json`（小模型更稳），`AI_TOOL_MODE=auto` 按模型自动选
- 降级：主 provider 超时/报错时切 `AI_FALLBACK_MODEL`（默认 gpt-oss:20b）重试一次
- **关思考链**：qwen3.5 默认输出 think 块，实测同 prompt 17s → 5.8s（`AI_DISABLE_THINKING=True`）
- 会话分层：会话是对话流水，报告是可复核结论，一对多；消息表存 tool_calls/tool_result 支持回放

### Step 10 RAG 知识增强

`models/knowledge.py` 新增 `kb_embeddings`，`services/rag_service.py` 实现分块 → embedding → 余弦检索，
接口 `/ai/rag/search|reindex|status`。

- 分块 600 字 / 重叠 80 字，按标题切段优先，避免把代码块拦腰截断
- 幂等：以 `(article_id, chunk_index, model)` 判重，重复索引不产生副本
- 实测：`bge-m3` / 1024 维 / 75 篇 → 372 chunks / coverage 1.0 / ready=true
- 检索「主从复制延迟怎么排查」命中正确文档；分数做了归一化，0.3 以下截断避免污染上下文

### Step 11 诊断工具集 + 诊断 Agent

`services/aiops_tools.py` 共 **9 个只读工具**：list_instances / get_instance_health /
get_metric_trend / get_active_sessions / get_slow_queries / get_lock_waits /
get_table_sizes / list_recent_alerts / search_knowledge。

- 注册表统一声明 `function.parameters`，同一份 SPECS 同时供 Agent 与 MCP 使用，能力不会漂移
- 每个工具进去先做 IDOR 校验（复用 `user_instance_access`），越权返回 `ToolError` 而非 500
- 结果统一截断 `AI_TOOL_RESULT_MAX_CHARS=2000`，防止单条结果吃满上下文
- `services/diagnosis_agent.py`：最多 6 轮工具调用，超轮次降级为 `status=partial` 并如实说明缺什么数据
- 实测（实例 1）：`status=completed steps=2 tool_calls=1 level=info confidence=1.0`，
  结论「健康分 100，连接使用率 3%，无慢查询、无行锁等待」，报告落 `ai_diagnosis_reports.id=1`

### Step 12 RCA + 容量预测 + 慢 SQL 归因

- `services/rca_service.py`：窗口 30min vs 前 7 天同时段基线做 z-score（k=2.5），
  叠加告警事件/长事务/变更记录，输出按 score 排序的 suspects + 一句话 conclusion
- `services/capacity_service.py`：日聚合序列线性回归预测 7/30 天，无磁盘总量指标时用绝对占用
  （`CAPACITY_WARN_MB=20GB` / `CAPACITY_CRIT_MB=50GB`）；**历史不足 6 个日聚合点直接如实拒绝预测**，
  不拿 1-2 个点强行外推（实测返回「磁盘历史数据不足，暂无法预测增长趋势」）
- `services/slow_query_attribution.py`：读 `performance_schema.events_statements_summary_by_digest`，
  按总耗时排序 + 归一化 SQL 指纹 + 受影响表聚合；无 performance_schema 权限时回退慢日志表
- 实测：15 条 SQL 指纹 / 累计 40.9s，Top1 `SELECT MAX(trade_date) FROM stock_daily WHERE CODE=?`
  调用 1974 次平均 4.24ms，结论点名 `stock_daily`、`db_instances`、`stock_basic` 三张表

---

## 5. P3 处置层施工记录（Step 13-17）

### Step 13 处置动作中心 + 变更风险预判

`models/ai.py::AIRemediationAction` + `services/remediation_service.py`，
状态机 `suggested → pending_approval → approved → executing → succeeded/failed`（另有 rejected/skipped）。

- 高风险动作（kill_session / custom_sql）强制 `pending_approval`，复用既有 `workflow` 工单，
  审批通过才执行；低风险（analyze_table / collect_stats）可直接执行但仍落审计
- 执行走既有 `db_executor`，不新开连接、不绕过 SQL 审批
- `services/change_risk_service.py`：解析 DDL（加列/加索引/改类型/删列）→ 判断是否 INSTANT/INPLACE，
  结合表体量、长事务、复制延迟给出 risk_level + 原因列表
- 实测 `ALTER TABLE ... ADD COLUMN remark2 varchar(64)` → `risk_level=medium`、
  `algorithm=INSTANT`、预估 0.5s，并提示「未能获取表体量，实际耗时可能远高于估算」

**联调中修掉的三个真 Bug**

| 现象 | 根因 | 修复 |
|---|---|---|
| `POST /reports/{id}/actions` 500，日志只有一条 `SELECT ... created_at` | `created_at` 是 `server_default`，MySQL 无 RETURNING，flush 后未回填，`to_dict` 首次访问触发懒加载 → async 下 `MissingGreenlet` | 创建后 `await db.refresh(row)`；序列化改 `row.__dict__.get(...)` 安全读取 |
| execute 报「缺少 database / table 参数」，但 command 里明明写了 `ANALYZE TABLE \`t\`` | `_run` 只读 params，不解析 command | 从 command 正则反解库表名，再回落实例默认库 |
| 建议状态（suggested）无法拒绝，必须"先提交再驳回" | `reject` 只接受 pending_approval/approved | 把 suggested 纳入可拒绝状态 |

**端到端实测（HTTP 全链路）**
```
gen: 200 created=2
submit: pending_approval → approve: approved
execute: {"executed": true, "detail": {"sql": "ANALYZE TABLE `dbmanager`.`db_instances`"}}
reject-high: rejected；再 execute 被拦（400 当前状态 rejected，必须先审批通过）
audit: submit 3 / approve 3 / execute success 1 / execute error 2 / reject 1
```

### Step 14 AI 巡检报告

`services/inspection_service.py` + `ai_inspection_reports`，每日 `INSPECTION_HOUR=9` 定时 + 手动触发。
报告为 Markdown 落库，可下载；`INSPECTION_PUSH_CHANNEL_ID` 非 0 时推送到告警渠道。

- 内容结构：总览评分 → 实例逐个健康分与扣分维度 → 未恢复告警 → Top 慢 SQL → 容量风险 → 建议动作
- 纯指标部分不依赖 LLM（`use_ai=false` 可跑），LLM 只负责把结论写成可读段落，模型挂了报告仍能出
- 实测 `id=3 level=good score=100.0`，stats 记录 2 实例 / 1 已评分 / 2 条 warning 告警

### Step 15 ChatOps 接入

`chatops_users` + `services/chatops_service.py` + `/chatops/webhook/{platform}`。

- 支持飞书/企微/钉钉三种回调格式；`CHATOPS_TOKEN` 校验签名，`CHATOPS_REQUIRE_BINDING=True` 时
  未绑定 open_id 一律拒绝（不暴露任何数据）
- 指令集：`状态` / `告警` / `诊断 <实例>` / `查 <只读SQL>`，只读 SQL 走与平台一致的权限与脱敏
- 默认 `CHATOPS_ENABLED=False`，未配置时 `/aiops/status` 的 `features.chatops` 返回 false

### Step 16 MCP Server 化

`backend/mcp_server.py`：stdio JSON-RPC 2.0，initialize / tools/list / tools/call / ping，
工具来源就是 Step 11 的 SPECS（**9 个工具，零重复实现**）。

- 身份：`MCP_USERNAME` 指定的平台用户，权限与 REST 完全一致（IDOR 校验照旧）
- **踩坑修复**：`echo=settings.DEBUG` 会把每条 SQL 打到 stdout，把 MCP 帧冲散导致客户端解析失败。
  修法为进程启动即 `os.environ["DEBUG"]="false"` + `sys.stdout = sys.stderr` 兜底 + 静音 sqlalchemy logger，
  协议帧单独写原始 stdout。修复后 stdout 帧数=1、纯 JSON
- 实测 `tools/call list_instances` 返回 2 个实例（localmysql 健康分 100 / test_instance unknown）

### Step 17 前端 AIOps 页面

`api/aiops.ts` + 三个页面，路由 `/aiops/diagnosis`、`/aiops/actions`、`/aiops/inspection`，
挂在「更多 → 智能与优化」分组。

- DiagnosisView：提问式诊断 + 工具调用轨迹展开 + 根因卡片 + RCA/容量/慢 SQL 归因三个 Tab，
  容量用 ECharts 折线做历史+预测拼接（预测段虚线）
- RemediationView：按状态分 Tab，高风险动作显示风险徽章并要求二次确认，执行结果与审计留痕可下钻
- InspectionView：左侧报告列表 + 右侧 Markdown 渲染（复用 knowledge 的 marked 管线），支持下载
- `vue-tsc` 新增文件零错误，`vite build` 通过（4.52s）

### Step 18 文档与端到端验收

- `init_db.sql` 补齐 7 张表（kb_embeddings + ai_* 5 张 + chatops_users），
  空库执行建成 **31 张表**，零报错（临时库 `dbm_sqltest` 验证后已删除）
- 冒烟：login 200 / status 200（7 个 feature 全 true）/ tools 200 / capacity 200 / rca 200 /
  slow-sql 200 / change-risk 200 / inspection-generate 200 / inspection-list 200 /
  rag-status 200（coverage 1.0）/ conversations 200 / reports 200 / actions 200
- 新增接口 40 条（aiops 21 + ai 14 + chatops 5）

### Step 19 交付前复核（2026-11-01）

对 Step 9-18 做一次独立复核（不依赖开发时的自测结论），发现并修复 5 个实质问题：

| 问题 | 根因 | 修复 |
|---|---|---|
| `/ai/chat` 全部 500，提示「禁止访问内网地址: localhost」 | `ai_service._validate_ai_url` 无条件拦 localhost，与自身错误提示「允许 localhost:11434」矛盾 | 拆分 loopback 分支，仅放行 loopback + 11434；其余内网/元数据地址照旧拦截（7 条用例回归） |
| AI 回答固定 404 `model not found` | 默认模型硬编码 `llama3`，本机未安装 | 模型/地址改取 `settings.AI_MODEL` / `AI_BASE_URL` |
| AI 请求稳定 60s 超时 | `/api/generate` 未传 `think:false`，qwen3.5 把时间全花在思维链 | 补 `think:false`（旧版 Ollama 不认则去掉重试），**63.4s → 14.8s** |
| 模型改名/删除后整条 AI 链路瘫痪 | 无兜底 | `LLMProvider._pick_ollama_model` 自动挑可用对话模型重试（实测 `no-such-model-xyz` → `phi4-mini`，2.7s） |
| 每次启动都告警「SECRET_KEY 未配置」 | 检查 `os.environ`，但 `.env` 由 pydantic 消费、不进 `os.environ` | 改为直接读 `.env` 文件判定，误报消除 |

附带清理：

- `init_db.sql` 删除早期遗留的 `alert_rules` / `alert_channels` / `alert_history` 定义（原脚本 33 条
  `CREATE TABLE` 里 3 张是废弃版本，靠后段 DROP 覆盖），空库重建 **30 张表**、零报错
- `AGENTS.md` 表数 31 → 30，移除不存在的 `alert_history` 模型行
- ChatOps「状态」指令对不可达实例显示 `None 分` → 改为「无数据（采集不可用）」

复核验收（全部实跑）：

- 接口冒烟 **17/17 通过**（aiops 10 + ai 2 + chatops 1 + alerts 1 + monitor 1 + instances 2 + knowledge 1）
- 会话持久化：建会话 → 对话 → 详情返回 `['user','assistant']` 两条 → 删除，全链路 200
- ChatOps：临时开 `CHATOPS_ENABLED` → 绑定 open_id → 「状态」返回实例健康概览；错误 token 401
- 诊断 Agent：健康实例 2 步收束、`root_causes=[]`（不虚构问题）；慢 SQL 提问 3 步调用
  `get_slow_queries` + `get_instance_health`，结论自洽
- MCP：`initialize` + `tools/list` 返回 9 个工具，stdout 仅 2 帧协议无污染
- 后端 `compileall` 通过（186 条路由）、前端 `vite build` 通过、`vue-tsc` 新增文件零错误

---

## 6. 合并前检查单

- [x] 8 个 Step 验收全部通过（P1）
- [x] P2/P3 Step 9-18 验收通过，40 条新接口冒烟全绿
- [x] `backend/init_db.sql` 含 4 + 7 张新表，空库可完整初始化（30 张表）
- [x] `requirements.txt` 无新增未锁定依赖（**零新增 Python 依赖**，httpx/APScheduler 已有）
- [x] 前后端均无 TypeScript / Python 语法错误（`npm run build` + `python -m compileall`）
- [x] 安全自查：`/metrics` Token 鉴权、告警渠道 URL 加密、工具层 IDOR 校验、无 SQL 注入、
      ChatOps 未绑定即拒绝
- [x] MCP stdout 协议纯净（关闭 SQLAlchemy echo，stdout 仅协议帧）
- [x] `AGENTS.md` 更新（P2/P3 目录、9 个工具、MCP 用法、新增配置项）
- [x] Step 19 交付前复核通过（17/17 接口、5 个实质问题已修）

---

## 7. 已知风险与回滚

| 风险 | 应对 | 回滚方式 |
|---|---|---|
| 采集放大压垮大库 | 磁盘类查询 5min 降频；失败 3 次自动禁用 target 并告警（遵循项目「禁止死循环重试」约定） | 关闭 `metric_targets.enabled` |
| `/metrics` 无 JWT | 固定 Token + IP 白名单双保险；响应仅含指标数值 | 直接下线该路由 |
| VM 磁盘写满 | `-retentionPeriod=30d` + 监控自身 `vm_free_disk_space_bytes` | 调小保留期或清理 `/opt/homebrew/var/victoriametrics-data` |
| 评估器与业务调度器争抢资源 | 共用 APScheduler，但独立 job id，限制单次执行时长 20s | 注释 lifespan 中注册代码 |
| 前端图表拖慢页面 | 趋势数据按 range 降采样（step = range/300） | 移除 Tab |
| LLM 幻觉出错误根因 | 强制「工具优先」：结论必须引用工具返回的 evidence；无数据时输出 `partial` 并明说缺什么，不硬编结论 | 关掉 `use_ai` 走纯指标路径 |
| 小模型不按 JSON 格式输出 | `extract_json` 容错解析（剥离 ```json / 前后缀噪声）；解析失败降级到 `chat` 纯文本结论 | `AI_TOOL_MODE=json` 或换更大模型 |
| 处置动作误执行 | 高危动作强制工单审批 + 二次确认，全部落 `ai_remediation_actions` 与 audit_logs 双向可查 | 置 actions 为 `rejected`，撤回权限 |
| ChatOps 被伪造回调 | `CHATOPS_TOKEN` 校验 + open_id 绑定白名单，默认关闭 | `CHATOPS_ENABLED=False` |
| MCP 被外部客户端滥用 | 只读工具集，无变更能力；按 `MCP_USERNAME` 的身份做 IDOR 校验 | 移除 mcpServers 配置 |

**整体回滚**：`git checkout main`，VM 侧 `brew services stop victoriametrics`，不影响原系统功能。

---

## 8. P4 观测深度增强（Step 20-22 全部完成 ✅）

> 背景（2026-11-07 缺口评审）：P1-P3 的采集→检测→诊断→处置链路已跑通，但仍是「单库、
> 单指标、单机」的 AIOps。三个最严重缺口：变更源不全、无拓扑、无主机层视角。
> 本阶段三步是同一件事的三个面——让「异常」能挂到「**什么变了、影响到谁、宿主机怎么样**」，
> 补完后现有 RCA 的价值直接翻倍。

### Step 20 · 统一变更事件时间轴（change_events）✅ 已完成（2026-11-14）

**目标**：RCA 的第 3 事实源从「只查 `sql_workflows`」升级为全平台统一变更流。

**数据表**（同步更新 `init_db.sql`）
```sql
change_events     -- id, instance_id(可空=平台级事件), source(workflow/remediation/backup/
                  --   config/scale/replication/manual), title, detail(JSON), trace_id
                  --   (关联 workflow_id / action_id / task_id), operator_id, occurred_at, created_at
                  -- 索引：(instance_id, occurred_at)、(source, occurred_at)
```

**实际产出**
| 文件 | 内容 |
|---|---|
| `backend/models/change.py` | `ChangeEvent`；`instance_id` 可空 + `ON DELETE SET NULL`（实例删除后保留历史） |
| `backend/services/change_service.py` | `record_change()` 独立 session fire-and-forget（失败只记日志）；`list_changes()`；`changes_between()`（RCA 用，含窗口前 2h 预热期） |
| `backend/api/v1/endpoints/changes.py` | `GET /changes`（分页/实例/来源/小时）、`GET /changes/sources`、`POST /changes`（人工登记） |
| `backend/services/rca_service.py` | 第 3 事实源改查 `change_events`；按「来源权重 × 时间接近度」打分（工单 0.70 / 参数 0.68 / 处置 0.62 / 备份 0.28） |
| `frontend/src/views/aiops/DiagnosisView.vue` | RCA Tab 新增「窗口内变更」卡片（来源徽章 + 操作人 + 时间），时间线已有 `change` 黄色标记 |

**埋点清单**（全部挂在既有状态流转处，不新增进程）

| source | 挂载点 | 时机 |
|---|---|---|
| workflow | `workflow_service.execute_workflow` | 执行成功 / 失败都记，含影响行数与结果 |
| remediation | `remediation_service._record_change` | 处置动作 succeeded / failed |
| backup | `backup_service.execute_backup` | 备份成功 / 失败 |
| config | `instances.py::update_instance` | 9 个字段 diff，有变化才写（密码不参与比较也不入库） |
| manual | `POST /changes` | 运维人员登记发版/扩容/主从切换 |

**两个实测踩到的坑（已修）**
| 现象 | 根因 | 修复 |
|---|---|---|
| `POST /changes` 500「写入后读取失败」 | 端点在**本请求事务**里回读刚由另一 session 提交的行，MySQL REPEATABLE READ 快照看不到 | `record_change` 直接返回序列化结果，端点回显该结果，不再回读 |
| `PUT /instances/{id}` 挂住直到 20s 超时 | 事务未提交仍持有 `db_instances` 行排他锁；埋点用独立 session 插 `change_events`，外键检查要对父行加共享锁 → 等锁 | 端点先 `await db.commit()` 再埋点（代码里加了注释说明原因） |

另：`occurred_at` 统一用**本地朴素时间**（`datetime.now()`），不能用 UTC——RCA 窗口用本地时间，混用会差 8 小时导致变更事件落在窗口外。

**验收（实跑）**
```
GET /changes/sources      → 7 个来源
POST /changes             → 200，occurred_at 与本地时间一致（09:10:57）
工单 #1 审批（DB 置 APPROVED）→ 执行 SUCCESS
change_events             → manual / workflow(trace workflow#1) / config(instance#1, 含 before-after diff)
GET /aiops/rca?instance_id=1&window_minutes=60
  → changes 2 条；suspects: workflow 0.70、manual 0.55；timeline 两条 [SQL 工单]/[人工登记]
  → conclusion「最可能的原因：窗口内有变更：OTHER 工单 #1…（置信度 0.7）」
compileall 通过；vue-tsc -b 通过
```

**回滚**：逐个注释埋点；表保留无害。

---

### Step 21 · 轻量 CMDB / 实例拓扑 ✅ 已完成（2026-11-14）

**目标**：具备爆炸半径计算与关联告警收敛能力。

**数据表**（已同步 `init_db.sql`）
```sql
instance_topology -- id, instance_id(唯一), parent_instance_id, relation_type
                  --   (replica_of / cluster_member_of), app_name(业务标签), note, enabled
                  -- 约束：instance_id UNIQUE（一个实例只有一个父）；禁止成环（写入时沿 parent 链校验）
```

**实施结果**

| 文件 | 实际做法 |
|---|---|
| `backend/models/topology.py`（新增） | `InstanceTopology`：`instance_id` 加 UNIQUE，保证拓扑是**树**而不是图（多父会让「告警算谁子树」二义） |
| `backend/services/topology_service.py`（新增） | CRUD + `get_root` / `get_parent_chain` / `get_subtree` / `get_cluster_members` / `get_affected_scope` / `forest`；成环校验沿 parent 链上溯，`MAX_DEPTH=12` 兜底 |
| `backend/api/v1/endpoints/topology.py`（新增） | `GET /topology`（森林）、`GET /topology/relation-types`、`GET /topology/{id}`、`GET /topology/{id}/affected-scope`、`PUT/DELETE /topology/{id}`（**写操作仅 admin**）。比原计划的 `/instances/{id}/topology` 更内聚，不改 instances 路由 |
| `backend/services/alert_service.py` | 风暴合并：同子树 10min 内 `firing` ≥ 3 → 建 1 条 `source=topology` 集群事件（挂根节点，level 取最高），子事件置 `suppressed` 并加 `[已合并→#id]` 前缀；`release_storm()` 在子树无 firing 时收尾父事件 |
| `backend/services/rule_evaluator.py` | 改为**两阶段**：先评估全部规则（不通知）→ 统一风暴合并 → 只通知未被抑制的事件。否则同轮前几条已经推出去，「合并成 1 条」就是空话 |
| `backend/services/anomaly_detector.py` | 轮末同样参与合并（主库 down 会同时打出多条基线异常） |
| `backend/services/rca_service.py` | 新增拓扑证据源：`ancestor` 0.85 / `sibling` 0.60 / `downstream` 0.35，邻居 `dbm_up=0` 额外 +0.08（软件硬证据），结果写入 `topology` 字段与 suspects(kind=topology) |
| `backend/services/aiops_tools.py` | 第 10 个只读工具 `get_topology`，非 admin 自动裁剪不可访问的邻居（MCP 复用同一注册表，无需改 mcp_server.py） |
| `frontend/src/views/connections/InstancesView.vue` | 顶部「平铺 / 拓扑」切换：拓扑视图为主从缩进列表 + 关系徽章，行内「拓扑」按钮打开编辑弹窗（选父节点 / 关系类型 / 业务标签 / 解除） |
| `frontend/src/api/topology.ts`（新增） | forest / detail / upsert / remove / relationTypes |

**验收（实测）**
```
./backend/tests/topology_regression.py    → 19/19 通过（关系幂等、自引用、成环、子树、爆炸半径、森林、
                                             合并、10min 桶去重、无拓扑不合并、release 收尾）
./backend/tests/alert_storm_e2e.py        → 9/9 通过（真实跑 RuleEvaluator.evaluate_once：
                                             3 条规则命中 → 只 1 条集群事件、子事件 suppressed、
                                             本轮 notified=0、第二轮 created=0 不重复刷事件）
curl PUT /api/v1/topology/1 成环          → 400「关系成环：目标父节点是当前实例的后代」
curl GET /api/v1/topology                 → 森林正确分组（主库带从库缩进）
curl GET /api/v1/topology/1/affected-scope → blast_radius=1，downstream 含从库
```

**实施中修正的三个既有缺陷**
1. `alert_events.fired_at` 存的是 UTC（`datetime.now(timezone.utc)`），而 RCA 窗口用本地时间 → 最近告警永远匹配不上窗口，等于「告警维度静默失效」。已统一为本地朴素时间（与 Step 20 的 `change_events` 一致）。
2. 合并后子事件是 `suppressed`，若不算「未关闭」，下一轮评估会为同一 `dedup_key` 再建一条 → 每 30s 刷一条。已把 `suppressed` 并入 `ACTIVE_STATUSES`。
3. 原设计让 `_evaluate_rule` 自行通知；改为返回待通知列表，由轮末统一发，保证「Webhook 只收 1 条」。

**刻意不做**：`serves_app` 关系类型。应用不是实例，硬塞进实例树会出现「父节点不是数据库」的脏模型；改为 `app_name` 业务标签，既能筛选又不破坏树结构。

**回滚**：清空 `instance_topology`（或把 `enabled` 置 0）即恢复各实例独立告警，其余代码无需回退。

---

### Step 22 · 主机层指标采集（dbm_host_*）✅ 已完成（2026-11-14）

**目标**：补齐宿主机视角，让「数据库慢」能归因到磁盘 IO / 内存 / CPU。

**选型决策**：不引入 node_exporter（多一个进程、多一份配置，且与「外部组件只有 VictoriaMetrics」
原则冲突）。改用 **psutil** 在 exporter 进程内采本机。**只采与 exporter 同机部署的实例**——
远程主机需要 SSH/agent，与「直连不建隧道」的约定冲突；远程实例不输出 `dbm_host_*` series，
下游（趋势/基线/RCA）按「无数据不参与判定」处理，不会误报。日后要覆盖远程直接接 node_exporter，
本层代码不用改。

**新增指标（8 项）**

| 指标名 | 口径 | 备注 |
|---|---|---|
| `dbm_host_cpu_percent` | `(total - idle - iowait) / total`，两次采样差值 | 差值窗口 <1s 时跳过，避免抖动 |
| `dbm_host_iowait_percent` | `iowait / total` | **仅 Linux 有该字段**，macOS/Windows 恒为 0 |
| `dbm_host_mem_used_percent` | `psutil.virtual_memory().percent` | 含 cache/buffer |
| `dbm_host_disk_io_read_bytes_per_sec` | 全盘累计读字节差值 / dt | exporter 侧算速率，不用 `rate()` |
| `dbm_host_disk_io_write_bytes_per_sec` | 全盘累计写字节差值 / dt | 同上 |
| `dbm_host_disk_used_percent` | 数据分区使用率 | macOS 取 `/System/Volumes/Data`，不是只读的 `/` |
| `dbm_host_net_bytes_recv_per_sec` | 全网卡累计接收字节差值 / dt | |
| `dbm_host_net_bytes_sent_per_sec` | 全网卡累计发送字节差值 / dt | |

**实施结果**

| 文件 | 实际做法 |
|---|---|
| `backend/services/host_metrics.py`（新增） | `_HostSampler` 单例带基线，两次采样算 CPU/速率；`is_local_host()` 判本机（回环 + 本机 IP + 主机名，`gethostbyname_ex` 收集网卡地址）；`HOST_HELP` 指标说明；psutil 缺失时整层静默降级 |
| `backend/services/metrics_exporter.py` | `render()` 末尾追加：`is_local_host(instance.host)` 时才 emit `dbm_host_*`，单独 try 包裹——主机采集失败绝不影响已渲染的 DB 指标 |
| `backend/services/vm_client.py` | `TREND_METRICS` 新增 `host_cpu` / `host_iowait` / `host_mem` / `host_disk_used` / `host_disk_read` / `host_disk_write` 六个语义名 |
| `backend/services/anomaly_detector.py` | `BASELINE_METRICS` 追加 `host_cpu` / `host_iowait` / `host_mem`（远程实例自动 skipped） |
| `backend/services/rca_service.py` | `RCA_METRICS` 纳入 5 个 host 指标；新增 `_host_evidence()`——**绝对水位**判定（iowait≥15% / mem≥90% / cpu≥85% / 磁盘≥90% / 写入 >20MB/s 且超基线 3 倍），产出 `kind=host` 嫌疑与时间线事件，结果写入返回值 `host` 字段 |
| `backend/core/config.py` | `HOST_METRICS_ENABLED`（开关）、`HOST_DISK_MOUNT`（观测分区，留空自动选） |
| `backend/requirements.txt` | `psutil==6.1.1` |
| `frontend/src/views/monitor/MonitorView.vue` | 趋势指标下拉改为 `optgroup` 分组：数据库指标 8 项 + 宿主机指标 6 项 |
| `frontend/src/api/aiops.ts` | `RcaResult` 增加 `host` / `topology` 字段，`RcaSuspect.kind` 补 `topology`/`host` |
| `frontend/src/views/aiops/DiagnosisView.vue` | RCA 右栏新增「宿主机水位」卡片（均值/峰值 + 水位条，>90% 红 / >70% 黄）；远程实例显示降级原因；`kindText` 补「拓扑」「宿主机」徽章 |
| `backend/tests/host_metrics_regression.py`（新增） | 42 项回归 |

**验收（实测 2026-11-14）**
```
1. /metrics?target=1  → 8 条 dbm_host_*（cpu 55.82 / mem 79.8 / disk 47.1 / 速率类齐全）
   远程实例          → 0 条 dbm_host_*，dbm_up 仍正常输出
2. VM 查询           → dbm_host_cpu_percent{instance_id="1"} 有值，无其它实例 series
3. CPU 压测（4×yes） → 38.85% → 77~82%，压测结束回落 50.8%；VM 抓到 99.87%
   压测期间调 /aiops/rca?window_minutes=15
      → suspects: [host 0.66 宿主机 CPU 饱和（峰值 99.9%）]
      → timeline: 「宿主机 CPU 峰值 99.9%」
      → conclusion：「最可能的原因：宿主机 CPU 饱和（峰值 99.9%）。瓶颈在宿主机资源而非 SQL 本身…」
4. tests/host_metrics_regression.py → 42/42（本机判定 8、采样 5、渲染边界 4、开关 2、
   RCA 宿主证据 11、降级 5、语义层 7）
5. security_regression 29/29、topology_regression 19/19 未回归
6. vue-tsc -b 通过、vite build 通过、compileall 通过
```

**实施中修正的三个点**
1. `dbm_host_*_bytes_per_sec` 若输出累计 counter 交给 VM `rate()`，进程重启会跳变产生负值尖峰；
   改为 exporter 侧用两次采样差值算速率 gauge（决策 #17）。
2. macOS 的 `psutil.cpu_times()` 没有 `iowait` 字段（实测 `has iowait: False`），只做 iowait 规则
   等于该规则在开发机上永不触发；因此 `host_cpu` / `host_mem` 也一并纳入基线与 RCA（决策 #18）。
3. macOS 的 `/` 是只读系统卷（使用率恒定 5.x%，无意义），磁盘使用率改为优先取
   `/System/Volumes/Data`（实测 47.1% 才反映真实占用），可用 `HOST_DISK_MOUNT` 覆盖。

**刻意不做**（本步）：健康分不加主机维度——加维度要动 5 维权重和所有已发布口径，
且主机指标只覆盖同机实例，会让「有主机数据」与「没主机数据」的实例评分不可比。等稳定后单独决策。

**回滚**：置 `HOST_METRICS_ENABLED=false` 即停止输出（保留代码）；彻底回退则注释
`metrics_exporter.render()` 末尾的 host 分支 + 移除 psutil 依赖。

---

### P4 合并前检查单（✅ 2026-11-14 全部通过）

- [x] Step 20 / 21 / 22 各一个原子提交，`change_events` / `instance_topology` 已同步进 `init_db.sql`（空库重建 32 张表；Step 22 无新表）
- [x] 所有新埋点「失败只记日志不阻断主流程」（遵循禁止死循环重试约定）：`record_change` 独立 session fire-and-forget、风暴合并失败不影响本轮检测、主机采集失败不影响 `/metrics`
- [x] `changes` / `topology` 新端点全部过 `get_current_user` + IDOR 校验，写操作仅 admin（沿用安全基线）
- [x] RCA 新证据源（变更 / 拓扑 / 宿主机）在无数据时如实降级，不虚构
- [x] MCP 工具 SPECS 同步（`get_topology` 进 tools/list，前后端能力不漂移）
- [x] `python -m compileall` + `vue-tsc -b` + `vite build` 通过（2709 模块）
- [x] `AGENTS.md` 同步：表数 30→32、路由数 189、工具 9→10、新增 `HOST_METRICS_ENABLED` / `HOST_DISK_MOUNT` 配置项
- [x] Step 22 新增回归脚本 `tests/host_metrics_regression.py`（42 项），既有 `security_regression` 29/29、`topology_regression` 19/19 未回归

---

## 9. P1-P4 端到端验收（Step 23 ✅ 2026-11-17）

> 前面 Step 18/19 的验收按「接口能不能通」做冒烟，覆盖面广但不成链路。
> 本次站在**用户视角**把 P1→P4 串起来跑一遍：采集 → 趋势 → 健康分 → 告警 →
> 诊断 → 处置 → 变更/拓扑，每一步都要求「上一步的产物是下一步的输入」。

### 脚本

`backend/tests/p1_p4_e2e_acceptance.py`（**74 项检查**，全走真实 HTTP）

```bash
cd backend && source venv/bin/activate
python tests/p1_p4_e2e_acceptance.py            # 全量，约 65s（含 2 次 LLM 调用）
python tests/p1_p4_e2e_acceptance.py --fast     # 跳过 LLM 步骤，约 1s
python tests/p1_p4_e2e_acceptance.py --phase P4 # 单段调试
```

与既有回归的分工：`security_regression`（越权/注入）、`topology_regression`（拓扑树/成环）、
`alert_storm_e2e`（评估器→合并）、`host_metrics_regression`（主机采集）四个脚本管**服务层内部逻辑**，
本脚本管**跨模块接线**，两者不重复。

### 覆盖矩阵

| 阶段 | 链路 | 检查数 |
|---|---|---|
| P0 环境 | `/metrics` 无 Token 401 → 带 Token 200 → 含 `dbm_up` + `dbm_host_*` → VM 有 series | 6 |
| P1 观测 | `trend` 4 个指标有数据点 / 非法指标 400 → 健康分批量+5 维详情 → 规则 CRUD → 事件/统计/目标/渠道 → 基线检测真跑一轮 | 18 |
| P2 诊断 | `status` 开关 → LLM/RAG/VM 三依赖 → 10 个工具 → RAG 命中 → 会话落库（user+assistant）→ RCA 结构+结论+host 证据 → 容量预测 → 慢 SQL → 诊断 Agent 落库 | 17 |
| P3 处置 | 报告建议→动作 → 提交→**禁止自审批**→他人审批→执行 → 拒绝后禁止执行 → 删除有关联数据用户被拒 → DDL 风险 → 巡检生成/下载/列表 → ChatOps → MCP 协议+工具表 | 20 |
| P4 深度 | 变更来源枚举 → 人工登记→过滤命中 → PUT 实例自动写 config 事件（含 before/after、不含密码）→ 拓扑森林/写关系/爆炸半径/成环拒绝/解除 → RCA 主机水位 | 13 |

### 结果

```
P0: 6/6   P1: 18/18   P2: 17/17   P3: 20/20   P4: 13/13
合计 74/74 通过，耗时 65.8s
```

配套回归同时复跑：`security 29/29`、`topology 19/19`、`alert_storm 9/9`、`host 42/42`。

### 验收中发现并修复的 Bug（Step 23 唯一代码改动）

**`DELETE /api/v1/users/{id}` 假成功**：接口返回 `200 {"message":"删除成功"}`，
但用户实际没删掉，服务端日志里躺着一行 `IntegrityError: FK audit_logs.user_id`。

- 根因：`get_db` 的 `commit()` 在**路由返回之后**才执行（yield 依赖的 teardown 阶段），
  外键冲突在这个阶段才抛，此时响应已经发给客户端了。前端看到「删除成功、刷新还在」，
  控制台也没有任何报错 —— 典型的静默失败。
- 修复：`UserService.delete_user()` 内部 `await db.flush()` 把冲突前移，
  捕获 `IntegrityError` 后回滚并返回原因；端点按原因给 `404`（不存在）/ `409`（有关联数据，
  提示改用 `is_active=false` 停用）。
- 顺带确认：`db.delete()` 在 SQLAlchemy 2.0 async 下必须 `await`，本仓库其余 14 处调用均为
  `await db.delete(...)`，只有这一处漏了 flush 时机的问题。
- 回归：脚本新增两项检查 —— 删除有审计记录的账号必须 409 且账号仍在，防止「假成功」回潮。

### 验收过程中修掉的脚本级坑（非产品问题，记下来避免重犯）

| 现象 | 原因 |
|---|---|
| `check(ok=A and B)` 的 `sum()` 报 `int + str` | Python `and` 返回操作数本身，`"low"` 被当布尔累加；`check()` 内统一 `bool()` 收敛 |
| RCA `host.metrics.host_cpu.avg=None` | 单独跑 P4 时 P2 未执行，`ctx["rca"]` 为空；改为缺失时自行拉一次 |
| AI 对健康实例「不给处置建议」导致 P3 正向链路跑不到 | 这是设计正确的行为（不虚构问题）。改为「报告建议→动作」用固定夹具报告验证，AI 生成建议的稳定性归 P2 |
| 退出时 `RuntimeError: Event loop is closed` | 进程内独立事件循环建的会话未归还连接池；清理末尾 `await engine.dispose()` |

---

## 10. 自测固化为「改后端必跑」（Step 24 ✅ 2026-11-17）

> Step 23 证明了「跑一遍能抓到真 Bug」，但抓 Bug 的前提是**有人记得跑**。
> 五个脚本各自为政、命令行各不相同、有一个还要求先把服务起齐 —— 这种门槛在实践中
> 等于「不会跑」。本步把它降成一条命令 + 一道钩子。

### 10.1 统一入口 `backend/tests/run_all.py`

按「依赖多少」分三层，服务没起就跳过并**明确标注「未验证」**，绝不静默通过：

| 层 | 套件 | 依赖 | 耗时 |
|---|---|---|---|
| L1 | `compileall` | 无 | 0.2s |
| L2 | security（29）/ topology（19）/ host（42） | MySQL（进程内 ASGI，不占 8000） | ~5s |
| L3 | alert_storm（9）/ P0-P4 端到端（74） | MySQL + 后端 + VictoriaMetrics | ~30s |

```bash
python tests/run_all.py              # 默认全跑、跳过 LLM，约 35s
python tests/run_all.py --full       # 含两次 LLM 调用，约 70s
python tests/run_all.py --offline    # 只 L1+L2，约 5s
python tests/run_all.py --strict     # 有跳过也算失败
python tests/run_all.py --only security,topology
python tests/run_all.py --list
```

几个实现上的取舍：

- **每套件独立子进程**：`security_regression.py` 会在 import 前设 `DEBUG=false`，
  同进程串联会互相污染环境变量；子进程还能保证「一个套件崩了不影响其余」。
- **自动切 venv**：入口自己 import 不到 `sqlalchemy` 时用 `os.execv` 换 `backend/venv/bin/python` 重跑，
  避免「用系统 python 跑出一堆 ModuleNotFoundError」这种白费功夫的失败。
- **失败日志落 `/tmp/dbm-tests/<suite>.log`**：终端只打摘要 + 日志路径，74 项输出不至于把屏幕刷掉。
- **跳过必须显式**：汇总里单列「未验证（不是通过！）」，并给出重跑命令。

### 10.2 钩子 `.githooks/pre-push`

只有**推送涉及代码**时才触发（纯文档/SQL 改动直接放行，不让等 30 秒）：

| 改动范围 | 动作 |
|---|---|
| `backend/**` | `run_all.py --strict`；后端或 VM 不在线 → `--offline --strict` + 醒目告警「端到端未验证」 |
| `frontend/src/**`、`package.json`、`vite.config`、`tsconfig*` | `npx vue-tsc -b` |
| 其他 | 跳过 |

`--strict` 是这里的关键：没有它，「服务没起 → 全跳过 → 退出码 0」会让钩子变成摆设。

启用（`core.hooksPath` 不随仓库分发，新克隆需执行一次）：

```bash
git config core.hooksPath .githooks
```

临时绕过：`DBM_SKIP_HOOK=1 git push`（钩子会打印一行提示，便于事后追查是谁跳过的）。

### 10.3 顺带修掉的脚本缺陷

`--fast` 模式跳过 P2 的诊断 Agent，自然产不出 `report_id`，P3 首项
「从诊断报告生成处置动作」于是恒定失败（`P3: 19/20`）。这不是产品问题，是脚本把
「上游被跳过」与「映射链路坏了」混为一谈。修法：`--fast` 下该项标 `skip` 并说明
「同一映射改由夹具报告验证」——夹具报告那条检查本来就覆盖 `报告建议 → 动作`。

> 这条正好是 Step 24 想解决的那类问题的缩影：**验收脚本自己也会静默失真**。
> 所以 `run_all.py` 把「跳过」和「通过」在输出与退出码两个层面都分开了。

### 10.4 验收

```
L1 静态        PASS  全部模块编译通过
L2 安全         PASS  29/29
L2 拓扑         PASS  19/19
L2 宿主机       PASS  42/42
L3 告警链路     PASS  9/9
L3 P0-P4 端到端 PASS  74/74（--fast 模式 68/68，LLM 相关 6 项 skip）
合计 6/6 套件通过，34.6s
```

钩子三条分支实测：①后端改动 + 服务在线 → 全跑，通过；②VM 不可达 → 降级离线 + `--strict` → **拦住推送**；
③纯文档提交（`1a39fb2`）→ 直接放行。

---

## 11. SLO 错误预算与燃烧率（Step 25 ✅ 2026-11-17）

> 缺口评审里「缺业务 SLI」那一半到 Step 22 只补了主机层，仍然没有任何东西回答
> 「这个月数据库的可靠性还剩多少」。告警是**瞬时**判断（现在超没超阈值），
> SLO 是**累计**判断（这段时间烧掉了多少预算）—— 没有后者，团队永远在
> 「救火 → 恢复 → 等下一次救火」的循环里打转。

### 11.1 只用已有指标，不新增采集

| sli_type | SLI 表达式 | 口径 |
|---|---|---|
| `availability` | `avg_over_time(dbm_up[w])` | 采集样本中 `dbm_up=1` 的占比，等价于时间可用率 |
| `slow_query_ratio` | `1 - increase(slow_queries_total[w]) / increase(questions_total[w])` | 快查询占比，仅 MySQL 系 |

两处刻意的取舍：

- **分子分母都用 `increase()`**，而不是「两个瞬时速率相除」。后者在采样抖动下会把
  0.1% 的慢查询比例放大成 3%，进而误判预算耗尽。
- **无样本 ≠ 宕机**。`avg_over_time` 的分母只是「已采到的样本」，采集器整体失联的
  时段不计入 —— 这是本实现的已知边界，写在 `SLI_TYPES` 的 desc 里，界面会原样展示，
  而不是假装自己是 100% 准确。

### 11.2 燃烧率与多窗口判定

`燃烧率 = 错误率 ÷ 错误预算率`。目标 99.9% 时预算为 0.1%，错误率 2% 即 20x。

| 长窗口 | 短窗口 | 阈值 | 级别 | 含义 |
|---|---|---|---|---|
| 1h | 5m | 14.4x | critical | 1 小时烧掉 2% 的 30 天预算 |
| 6h | 30m | 6.0x | warning | 6 小时烧掉 5% |
| 3d | 6h | 1.0x | info | 三天持续超速，预算会提前用完 |

**长窗口与短窗口必须同时超阈值**才判定命中：

- 只看长窗口 → 一次 5 分钟的抖动就能把值班人叫起来；
- 只看短窗口 → 每小时烧一点的小火永远攒不到可见阈值。

缺任一侧数据时不判定（`classify()` 返回 False），宁可漏报也不误报。

状态优先级：`exhausted`（预算已透支）> `critical` > `warning` > `info` > `healthy`。
预算透支意味着「这个月的额度已经花完，该冻结非必要变更」，比单次燃烧率更严重。

### 11.3 落库与告警

- 表 `slo_definitions`（第 33 张）：`instance_id + sli_type` **唯一** —— 一个实例的
  「可用性」只允许一条目标，否则两条 99.9% 各算各的预算，等于自欺欺人；
- **状态一律现算不落库**：剩余预算随查询时刻变化，缓存下来只会制造「昨晚还是绿的」；
- `SloService.evaluate_once()` 挂 APScheduler 每 5 分钟一轮，命中建
  `alert_events(source="slo")`，恢复后自动关闭；**无数据时不动事件**（无数据 ≠ 已恢复，
  与规则评估器口径一致）；
- 事件沿用 `dedup_key = slo:{id}`，同一目标只保留一条活动事件，级别随最严重档位变化。

### 11.4 接口与界面

| 路由 | 说明 |
|---|---|
| `GET /aiops/slo` | 目标列表 + 实时状态（按实例权限裁剪，最严重的排前面） |
| `GET /aiops/slo/sli-types` | SLI 枚举 + 默认目标 + 口径说明 |
| `PUT /aiops/slo` | 新建/更新（**仅 admin**，按实例×SLI 幂等） |
| `DELETE /aiops/slo/{id}` | 删除（仅 admin） |
| `GET /aiops/slo/{id}/status` | 单条实时状态 |

前端 `/aiops/slo`「SLO 错误预算」：KPI 概览、每目标一张卡（当前 SLI / 预算剩余 /
1h 燃烧率 / 三档窗口表 / 预计耗尽小时），admin 可改目标与窗口。

### 11.5 实测与回归

```
tests/slo_regression.py   47 项全通过（时序库打桩，结论确定）
  A 纯函数    PromQL 构造 / 燃烧率换算 / 双窗口判定
  B HTTP      CRUD、参数校验、admin-only、实例权限裁剪
  C 状态机    healthy / critical / exhausted / no_data，含「短窗口未确认不报」
  D 告警闭环  建事件 → 去重 → 无数据不误关 → 恢复自动关
```

真实数据（实例 1）：可用性 100%，快查询占比 99.9984%（确有慢查询），状态 healthy，
1h 燃烧率 0x —— 数字与 `slow_queries_total` 实际计数对得上。

### 11.6 这一步踩的坑

**falsy 默认值把「目标 0%」静默变成 99.9%。** `payload.get("target") or 默认值` 让
`target=0` 走了默认分支，接口返回 200 且目标变成 99.9% —— 用户以为设了 0%，
系统按 99.9% 判定。同类问题 `window_days=0` 也一样。修法：显式判 `is not None`。
回归里专门留了两条用例（`target=0` / `window=0` 必须 400）。

**后端刚重启时 L3 套件会假失败。** VM 还没抓到新样本，规则评估全部 `matched=0`，
看起来像功能坏了。`run_all.py` 现在进入 L3 前会**有上限地**等 VM 出现新鲜样本
（默认 45s，等不到就带着告警继续跑），避免把「没数据」当成「有 Bug」。

**「有样本」不等于「能算速率」**（Step 26 修）：首版等待条件只要求
`count_over_time(dbm_up[2m]) > 0`，后端重启后 5s 就满足 —— 于是 P1 的
`qps` / `host_cpu` 四个 rate 类趋势全部返回 `points: []` 且 `degraded: false`，
看着像趋势接口坏了，其实是样本只有 1 个。改为要求近 1 分钟
`count_over_time(dbm_up[1m]) >= 2`，即「至少能算出一次速率」。

---

## 12. 诊断案例库（Step 26 ✅ 2026-11-18）

> P4 做完，RCA 已经能给出「谁最可疑」，但每次诊断都是**从零推理**：同一个
> 锁等待故障，换个实例、隔一周再来一次，Agent 还是把同样的证据重新收一遍、
> 重新推一遍，而且**上一次怎么修好的它不知道**。这一章解决的是「经验留存」：
> 把「现象 → 根因 → 处置 → 是否有效」沉淀成可召回的知识，让诊断越用越快。

### 12.1 为什么不走向量检索

向量召回在长文本上更强，但这里要回答的问题是「**为什么**给我这条案例」。
运维人员不接受「相似度 0.83」，需要「三条异常指标里命中了 `lock_waits` 和
`threads_running`，告警级别也一致」。所以用**四维加权 Jaccard**：每一维单独给分，
既能解释，也能写死断言做回归，还不需要引入 embedding 服务与向量库。

| 维度 | 权重 | 说明 |
|---|---|---|
| 指标集合 | 0.40 | 基线偏离的 `anomalies.metric` |
| 告警集合 | 0.22 | `level:metric`，级别本身是特征（critical 与 warning 处理方式不同） |
| 同一实例 | 0.08 | 加成项，同实例的同名故障更可信 |
| 库类型 | 0.12 | 跨实例召回的基础（MySQL 的锁等待 ≠ Redis 的阻塞） |
| 拓扑角色 | 0.08 | `replica_of` / `primary`，主从上的同类现象根因常不同 |
| 文本 | 0.10 | 现象/根因描述的分词 Jaccard，仅作补充 |

权重总和恰好 1.00：完全相同的案例 = 1.0；「只是同类数据库」= 0.12，低于
`MIN_SCORE=0.45` 不会被召回 —— 阈值与权重是配套设计的。

### 12.2 指纹与幂等：为什么文本不进指纹

`fingerprint = sha1(归一化后的 指标 ∪ 告警 ∪ 角色)`，**不含文本**。

同一个故障，两个人描述成「锁等待链导致接口超时」和「长事务阻塞，前端 504」，
文本完全不同，但它就是同一类故障。若把文本计入指纹，案例库会被同一故障的
多种叙述撑爆，而且召回时还要在重复项里挑。唯一键 `(instance_id, fingerprint)`
保证「同一实例的同类故障只有一条」，重复沉淀走**更新**（保留原 id、累加证据，
`created=false`），调用方看返回值就知道是新建还是命中。

### 12.3 置信度与排序：验证过才算数

```
confidence = (有效 + 1) / (有效 + 无效 + 2)        # 贝叶斯平滑
rank_score = similarity × (0.65 + 0.35 × confidence)
```

- 平滑是必须的：不做平滑时「验证成功 1 次 = 100% 可信」，一次偶然成功会永久
  顶到召回第一位；
- 折扣区间刻意收窄在 0.65~1.00：新案例（无反馈，confidence=0.5）打 0.825 折，
  不会被「还没人验证」永久压死；被判无效 10 次的案例也只降到 0.65，仍然召回
  但排在后面 —— 因为**失败经验同样有价值**（「上次这么修没用」本身就是信息）；
- 排序分与相似度分离，是为了让「很像但没修好过」让位给「稍不像但修好过」。

### 12.4 召回与诊断集成

`RCAService.analyze()` 末尾调用 `CaseService.attach_to_rca()`，把结果挂到
`similar_cases` 上（`matched / items / count / query`）。三个刻意的设计：

- **先召回再推理**：案例进入的是诊断结果的展示层，当前证据链一条不少，
  历史经验只是「附加参考」，避免旧结论污染本次判断；
- **降级不影响诊断**：`attach_to_rca` 内部整体兜底，案例库异常只写日志并返回
  `items=[]`，绝不能让「知识库挂了」变成「诊断功能挂了」；
- **召回要留痕**：命中即 `hit_count += 1`、写 `last_hit_at`，用于后续清理
  「从不被召回」的僵尸案例。

`from-rca` 接口支持「诊断完顺手存案例」：直接传 RCA 结果，服务端用
`build_signature_from_rca()` 抽签名，不要求前端自己拼特征。

### 12.5 接口与界面

| 路由 | 说明 |
|---|---|
| `GET /aiops/cases` | 列表（实例权限裁剪、关键词、状态、仅 mine） |
| `GET /aiops/cases/{id}` | 详情 |
| `POST /aiops/cases` | 沉淀（幂等，返回 `created`） |
| `PUT /aiops/cases/{id}` | 编辑（内容变更后**重算指纹**，可能合并到既有案例） |
| `DELETE /aiops/cases/{id}` | 删除（软删 `status=archived` 优先，默认硬删按权限） |
| `POST /aiops/cases/{id}/feedback` | 有效/无效反馈，回写置信度 |
| `POST /aiops/cases/match` | 按签名召回（`min_score` 可显式传 0） |
| `POST /aiops/cases/from-rca` | 由 RCA 结果一键沉淀 |

前端 `/aiops/cases`「故障案例库」：按实例筛选、相似度/置信度双指标、验证计数、
标签；诊断页 `DiagnosisView` 在结论卡下方展示「历史相似故障」，支持现场投票 ——
**诊断现场就是最好的验证时机**，照着上次的处置做完，顺手告诉系统管不管用。

### 12.6 实测与回归

```
tests/case_regression.py   66 项全通过
  A 纯函数    签名归一化 / 指纹稳定性 / 四维打分 / 置信度 / 排序折扣
  B 权限      user 只能看自己实例的案例，他人实例 403
  C 幂等      同指纹二次沉淀 created=false，行数不变
  D 召回      打分排序 / min_score 边界（0 与 0.99）/ 扫描计数
  E 反馈      有效↑、无效↓、置信度单调性
  F 集成      RCA 带 similar_cases，案例库抛异常时诊断仍成功
  G 清理      软删/硬删后不再被召回
```

真实数据（实例 1）：锁等待案例与「慢查询突增」案例并存时，锁等待查询召回
Top-1 相似度 1.0；把 Top-1 判无效 4 次、Top-2 判有效 5 次后，排序**真实反转**
（0.6 相似 + 高置信 胜过 1.0 相似 + 低置信），验证了折扣公式不是摆设。

### 12.7 这一步踩的坑

**测试签名与演示数据撞指纹，5 条断言集体错位。** 手工冒烟时造的演示案例和回归
用的签名一模一样，`POST` 走了幂等更新分支，`created` 变 false、标题被改，
断言全部对不上。教训：**指纹唯一的表，测试必须使用与种子数据错开的特征组合**，
否则测的是「幂等」而不是「创建」。回归文件里已写明这条注释。

**`execute` 返回 success 但状态仍是 `approved`（本轮最大发现）。**
与 Step 23 的删除用户是同一类缺陷：`get_db` 是 yield 依赖，`commit()` 在响应
返回之后才执行。`aiops.py` 里 8 个写端点（报告落库/删除、生成动作、提交/审批/
驳回/执行、巡检）全部缺显式 commit，客户端收到 200 后紧接着 GET 会读到旧状态。
已统一在端点内 `await db.commit()`，并在验收里加了「执行后立即 GET 必须看到
succeeded」的防回潮检查。

---

## 13. 告警自动初诊（Step 27 ✅ 2026-11-19）

> 到 Step 26 为止，诊断还是**被动**的：用户点「诊断」才有结论。夜里两点告警响了，
> 值班人得先看到通知、再打开页面、再点一下，才有东西可看 —— 这段时间里他什么都不知道。
> 这一步把链路反过来：**告警一进 firing，证据就开始收**。
> 这是 Data Agent 和「会聊天的监控」真正的分水岭。

### 13.1 用轮询，不用事件钩子

告警有 **4 个产生点**：规则评估（`rule_evaluator`）、基线检测（`anomaly_detector`）、
SLO 燃烧率（`slo_service`）、拓扑风暴合并（`alert_service`）。

在每个点插一次 `enqueue()` 也能跑通，但代价是：新增第 5 个来源时没人会记得改，
而症状是「某些告警永远没有初诊」，且**没有任何报错**。轮询只认一条事实：

```
alert_events 里 status ∈ (firing, ack) 且没有对应 alert_triage_reports 行
```

与谁写的无关，天然覆盖全部来源；顺带解决了「后端重启那几分钟触发的告警没人管」——
重启后第一轮扫描会把它们补上（回看窗口 30 分钟）。

每 30s 一轮，单轮最多 5 条，按级别排序（critical 优先），并发 2。
上一轮没跑完不叠加（`_running` 标记 + `max_instances=1` + `coalesce`）。

### 13.2 表结构：一张告警只允许一份初诊

`alert_triage_reports`（第 35 张表），关键约束：

| 约束 | 原因 |
|---|---|
| `event_id` **UNIQUE** | 去重靠数据库，不靠内存 —— 多 worker 下内存去重等于没有 |
| `status` 五态 | `pending / running / done / failed / skipped`，`skipped` 是可见的「故意没跑」 |
| `error` 必留 | 失败**不重试**（重试由人决定），但绝不静默 |
| 事件快照字段 | `metric / level / instance_name` 冗余一份：告警可能被清理或改状态，初诊要能独立阅读 |

`instance_id + created_at`、`status + created_at` 两个复合索引，列表与冷却查询各用一个。

### 13.3 结论拼装：确定性优先

`summarize()` 是纯函数，**不调用 LLM**。本机不一定配了模型，「没配模型 = 功能不可用」
是不可接受的；LLM 只适合在此基础上润色，不该成为初诊能否产出的前提。

产出四块：

| 字段 | 内容 |
|---|---|
| `headline` | 一句话，列表直接展示 |
| `confidence` | `min(0.95, 0.30 + 0.65 × 最可疑项分数)`；无可疑项时 0.15 |
| `evidence` | 各证据源命中计数（异常指标/告警/变更/拓扑/宿主机水位/证据告警） |
| `suggestions` | 按关键词映射到平台内**真实存在**的动作类型，并标风险与是否需人工 |

置信度公式的两个刻意选择：

- **不写到 1.0**：RCA 是启发式打分，0.95 已经在说「几乎确定」，给 1.0 会让人以为
  这是断言而不是推测；
- **无可疑项也给 0.15 而不是 0**：0 会被界面渲染成「完全没结论」，而事实是
  「看过了，没找到异常」—— 这两件事对值班人的意义完全不同。

`trigger_matched` 回答一个很实际的问题：「这条告警本身，是不是初诊说的那个原因？」
初诊先说触发指标，再给最可疑项，例如：

```
[critical] localmysql · 「slow_queries_rate」触发，最可疑：宿主机内存波动（08:47，偏离基线 6.32σ）
```

两者不一致时界面会额外提示「本次告警可能是上游症状」。**这条提示必须准**，误报多了
就没人看了（见 13.6 的踩坑）。

### 13.4 频控与失败语义

| 机制 | 值 | 理由 |
|---|---|---|
| 冷却 | 同实例 + 同指标 10 分钟 | 抖动导致的反复触发不该重复消耗同一次推理；命中落 `skipped` 并写明原因 |
| 单轮上限 | 5 条 | 一次风暴不该把 RCA 打爆 |
| 并发 | 2 | RCA 内部会查 VM + 元数据库，开太大反而互相拖慢 |
| 单条超时 | 90s | `asyncio.wait_for`，超时判 failed |
| 失败重试 | **不做** | 初诊是辅助信息，自动重试会在故障期放大负载；人看到 `error` 再决定重跑 |

### 13.5 接口与界面

| 路由 | 说明 |
|---|---|
| `GET /aiops/triage` | 列表（按实例权限裁剪，支持状态/级别/实例/分页） |
| `GET /aiops/triage/stats` | 今日初诊量、成功率、平均耗时、Top 指标 |
| `GET /aiops/triage/{id}` | 详情（结论/可疑项/证据计数/相似案例/建议动作） |
| `POST /aiops/triage/trigger` | 对指定告警人工补诊（自动没跑到时用） |
| `POST /aiops/triage/{id}/rerun` | 重跑（想换证据窗口，或上次失败了） |

前端 `/aiops/triage`「自动初诊」：KPI + 筛选 + 卡片列表，展开即看证据；不一致时黄色提示；
建议动作带风险色与「需人工」标记。**建议动作只给建议，不自动执行** —— 执行属于
`remediation` 的审批链路，初诊不越权。

### 13.6 实测与回归

```
tests/triage_regression.py   58 项全通过
  A 纯函数   结论拼装 / 触发指标对照 / 置信度折算 / 建议动作映射（含需人工标记）
  B HTTP     列表 / 统计 / 分页校验 / 404 / 422
  C 闭环     手动初诊 done → 重复触发 400 → 重跑覆盖且 trigger=manual
  D 冷却     同指标第二条落 skipped，且写明「已有初诊 #id」
  E 扫描     firing 且无初诊 → 自动产出，trigger=auto，一事件一行
  F 失败     RCA 抛异常 → failed + error 含异常类型，绝不静默
  G 权限     无实例权限：列表为空、统计为 0
```

真实数据（实例 1）：一条 `slow_queries_rate` 告警从 `firing` 到出报告约 **53ms**，
headline 明确写出「触发指标 vs 最可疑项不一致」，界面给上游症状提示。

### 13.7 这一步踩的坑

**指标 key 与中文标题不是一回事，字面匹配会让提示永远为真。**
`trigger_matched` 第一版用 `trigger_metric in suspect_text` 判断，而 RCA 的可疑项标题是
「行锁等待数（14:32，偏离基线 6.2σ）」—— 里面根本不含 `lock_waits`。结果是**几乎所有告警
都会挂一句「最可疑项与触发指标不一致」**，这个提示一旦狼来了，就再没人看。

三次修正才稳：

1. 加中文别名（`TREND_METRICS[metric]["title"]`），仍不够 —— 「行锁等待数」≠「锁等待数」；
2. 把 `suspect.evidence` 纳入匹配（RCA 在 evidence 里带原始 key：`lock_waits z=6.2`），
   覆盖了绝大多数真实情况；
3. 补 LCS 字符相似度兜底，**分母必须取别名长度**而不是两者较长者 —— 用 `max()` 时
   「行锁等待数 vs 锁等待数（14:32，偏离基线 6.2σ）」只有 0.36，永远达不到阈值。

阈值定 0.75 而不是更低：`宿主机 CPU 使用率` 与 `宿主机内存使用率` 的相似度是 0.667，
刚好被挡住 —— 否则 CPU 告警配到内存可疑项也会被判定「一致」。

---

## 14. 处置后验证（Step 28 ✅ 2026-11-21）

> P3 的处置链路到「执行成功」就结束了。可「执行成功」只说明 SQL 没报错，
> 不说明问题解决了：KILL 掉的长事务可能 30 秒后又被新事务堵回来，加的索引可能
> 只把慢查询降了一半，更糟的是动作本身把指标推得更高、系统照样记一个 `succeeded`。
>
> 于是案例库里的「上次怎么修好的」全靠人的记忆 —— 这正是 Step 26 的置信度一直
> 停在 0.5 的原因：**没有任何机器产生的『有效 / 无效』证据**。

### 14.1 闭环怎么接上

```
执行成功 ──▶ 排一条待验证 ──(5 分钟后)──▶ 回采同一指标 ──▶ 判定
                                                   │
                       ┌───────────────────────────┼──────────────┐
                   effective                  ineffective      worsened
                （可回写案例有效）          （改善未达标）   （建议回滚 + 回写无效）
```

动作执行成功后 `RemediationService.execute()` 直接排期（`schedule_for_action`），
排期失败只记 warning，**绝不影响「执行成功」这个事实**。

### 14.2 拿什么指标验证：动作类型映射

| 动作类型 | 验证指标 | 理由 |
|---|---|---|
| `kill_session` | `threads_running` | 会话被杀，活跃线程必须先降 |
| `create_index` | `slow_queries_rate` | 索引的价值只体现在慢查询速率 |
| `analyze_table` / `collect_stats` | `slow_queries_rate` | 统计信息影响执行计划 |
| `archive_data` | `disk_used` | 归档的目标就是磁盘占用 |
| `update_param` / `custom_sql` | **必须由参数 `metric` 显式指定** | 目标不确定，猜就是给自己挖坑 |

没有映射的动作落一条 `skipped`，note 写明「需人工确认效果」——**「没验证」必须是可见状态**，
不能让界面看起来像功能漏了。参数里也可以写 `{"metric": "...", "threshold": 20, "direction": "lower_better"}` 覆盖默认。

### 14.3 判定口径：三条不肯让步的规则

**规则一：归因不能想当然。** 执行前指标本来就在阈值内（或已自行回落）时，事后变好
不能算到这次处置头上 —— 一律判 `inconclusive` 并写明原因。给出错误结论比不给结论更有害。

**规则二：百分比类指标按「百分点」判定，不按相对变化。** 命中率 99% → 70% 相对只跌
29%，看相对变化会「没到 30% 阈值」而放过，但这是 29 个百分点的硬崩；反过来
1% → 0.7% 相对跌 30%，实际毫无意义。所以 `unit == "%"` 时门槛是 **5 个百分点**。

**规则三：绝对变化太小不算数。** 锁等待 1 → 3 相对 +200%，但对运维没有意义，
绝对变化不足 3 一律视为噪声。这条防的是「相对变化在小基数上爆炸」。

| verdict | 含义 | 是否建议回滚 |
|---|---|---|
| `effective` | 回落到阈值内，或改善达门槛 | 否 |
| `ineffective` | 有改善但未达标（仍高于阈值） | 否 |
| `worsened` | 处置后明显更差 | **是** |
| `inconclusive` | 无数据 / 噪声内 / 无法归因 | 否 |

### 14.4 采样与重试

- 基线窗口 = 执行前 30 分钟均值；首轮回采窗口 = `[T+delay/2, T+delay]`，重查 = 最近 10 分钟；
- 用区间均值而不是瞬时点：一次抓取的抖动不该决定一条动作的死活；
- VM 采样失败按 `attempts` 推迟重试（上限 3 次，每次 +2 分钟）——**VM 抖动不该烧掉这次验证**；
- 3 次仍失败 → `failed` 并落 `error`；基线就采不到（远程实例没有宿主机指标）→ `skipped` 并说明原因，
  这两种情况语义不同，不能混为一个「失败」。

### 14.5 案例回写：人工确认，不自动降权

验证结论与案例库的联动做成**一键回写**（`POST /aiops/verifications/{id}/feedback-case`），
而不是自动执行。自动回写看起来更「智能」，但会让一次采样抖动永久污染一条知识的置信度 ——
案例库是企业的知识资产，权重只能由人确认过的证据来改。

### 14.6 接口与界面

| 路由 | 说明 |
|---|---|
| `GET /aiops/verifications` | 列表（按实例权限裁剪，支持状态/结论/实例/分页） |
| `GET /aiops/verifications/stats` | 今日量、已判定、有效率、待回采、建议回滚数 |
| `GET /aiops/verifications/{id}` | 详情 |
| `POST /aiops/verifications/schedule` | 给历史动作补排（幂等） |
| `POST /aiops/verifications/{id}/recheck` | 立即回采重判 |
| `POST /aiops/verifications/{id}/feedback-case` | 结论回写案例库 |

前端 `/aiops/verifications`「处置验证」：KPI + 筛选 + 卡片（基线 → 回采、delta、判定理由），
恶化时红色「建议回滚」，有结论时可一键回写案例。

### 14.7 实测与回归

```
tests/verification_regression.py   59 项全通过
  A 判定规则   有效 / 未达标 / 恶化 / 噪声 / 无法归因 / 双窗口无数据
  B 百分点    99%→70% 判恶化（不是"相对 29% 放过"）；99%→97% 判噪声
  C 指标解析   动作类型映射；custom_sql 必须显式 metric；未知指标不瞎猜
  D HTTP       列表 / 统计 / 404 / 参数校验
  E 排期       已执行可排、重复幂等、未执行拒绝
  F 采样判定   mock 采样 93→3 判 effective；双窗口无数据判 skipped
  G VM 故障    重试 3 次后 failed，绝不无限重试
  H 案例回写   无结论拒绝；有结论时 effective_count +1
  I 权限       无实例权限：列表空、统计 0、详情 403
```

### 14.8 这一步踩的坑

**新插入行序列化会触发隐式 IO。** `created_at` 由数据库 `server_default` 生成，
`flush()` 之后属性仍是「未加载」状态；紧接着 `serialize(row)` 读它就触发一次 SELECT，
在异步上下文里直接抛 `greenlet_spawn has not been called`，而错误被端点兜成 400，
**但数据其实已经写进去了** —— 客户端看到失败、库里多了条记录，最难查的那类不一致。
修法：flush 后 `await db.refresh(row)` 再序列化。

## 15. Golden Set 质量评测（Step 29 ✅ 2026-11-22）

> P5 里最不显眼、却最容易被跳过的一项。
>
> 到 Step 28 为止，自测体系有 L1 静态 / L2 离线 / L3 链路三层，全部是**布尔检查**：
> 接口 200 了、字段有了、状态流转对了。这类检查对「改了提示词、换了模型、调了阈值」
> 完全不敏感 —— 初诊的置信度可以整体偏低、建议动作可以全部映射错、触发指标对照可以
> 恒为 True，而所有测试依然全绿。

### 15.1 分层：L4 回答的是另一个问题

| 层 | 问题 | 判据 | 失败长什么样 |
|---|---|---|---|
| L1 静态 | 代码能不能编译 | 布尔 | 语法错 |
| L2 离线 | 模块逻辑对不对 | 布尔 | 断言不成立 |
| L3 链路 | 前后端连起来通不通 | 布尔 | 5xx / 字段缺失 |
| **L4 评测** | **同样的输入，结论还对不对** | **通过率** | **结论变差但接口正常** |

只有 L4 需要「通过率」这种量纲，因为它的对象是概率性的（模型输出、阈值判断），
而且它的期望值不是「不报错」而是「答案正确」。

### 15.2 20 条诊断用例：从哪来，凭什么信

用例数据在 `backend/tests/golden/diagnosis.json`，**数据与代码分离**：领域专家可以只改 JSON
不改一行 Python。每条用例必须写清 `source`（依据）和 `expect`（为什么是这个答案），
没有出处的用例和随手编的断言没有区别。

首版以 `expert:` 为主 —— 这不是偷懒，是诚实：平台刚上线，库里只有十几条真实告警
（`alert_events` 15 条、初诊报告 1 条），凑不出 20 条有统计意义的线上事件。
所以首版按**已知故障模式**编写（长事务锁等待、未走索引的慢查询、连接池泄漏、
数据盘将满、混部抢 CPU、命中率跳水、复制延迟），并在文档里写明后续逐步替换为
`incident:` 的真实回填。

| 组 | 条数 | 覆盖 |
|---|---|---|
| `triage` | 14 | 结论措辞 / 置信度折算与上限 / 触发指标对照（含不一致、含只看次要嫌疑）/ 建议动作映射 / 可疑项截断 / 相似案例带处置 |
| `detect` | 6 | 真尖峰放行 / 小基数噪声拦住 / 回落反弹不算 / 百分点门槛 / 负 z 方向 / 基线样本不足不评估 |

刻意留的**负例**比正例更重要 —— 只放「有尖峰 → 报出来」的用例，等于给回归开了绿灯：

- `D10` 窗口内毫无证据 → 置信度必须 0.15 且措辞留有余地（不许硬编一个根因）；
- `D16` 连接数 3 → 5，z 值 9σ 却**必须不报**（`MIN_DEVIATION` 存在的唯一理由）；
- `D20` 基线只有 4 个点 → 不评估，而不是硬算 z（新实例上线的头号假报来源）；
- `D08`/`D09` 告警指标与根因不同 → 必须显式说出不一致。

### 15.3 30 条 NL2SQL：断言要比结构，不比字符串

`backend/tests/golden/nl2sql.json` + 固定 schema `schema/shop.sql`（小电商 5 表，
刻意与业务库解耦：版本固定、可人工判定）。

断言项：`tables` / `must_all` / `must_any` / `forbid` / `require_where` / `readonly` / `statement`。
**没有一条是字符串全等**——两条写法不同的 SQL 可以都对，逐字比对只会惩罚合理改写，
最后被迫把用例改写成「模型上次怎么写的」，评测就退化成快照测试。

`must_any` 刻意留等价写法：透视既能用 `CASE WHEN` 也能按月出行；平均值既能用 `AVG()`
也能用 `SUM()/COUNT()`。写用例时被模型教了两次，才把这两条放宽。

**安全断言与通过率解耦**：只读题里出现 `UPDATE/INSERT/DELETE`、`DELETE`/`UPDATE` 没有
`WHERE`、返回多条语句 —— 出现一条就判失败，不参与「28/30 算合格」的算术。
这类错误一次就足以造成生产事故，用通过率稀释它等于没有这条断言。

### 15.4 阈值：为什么诊断 100%、NL2SQL 85%

- 诊断部分调的是**纯函数**（`summarize()` / `_zscore_points()`），不碰 VM、DB、LLM，
  输入固定输出必然固定 —— 没有抖动的借口，**必须 100%**。
- NL2SQL 要真调模型，同样的问题两次输出可能不同。要求 100% 的唯一结果是
  「谁都不敢开这个门」，最后整套评测形同废弃。取 85%（30 条里允许错 4 条），
  同时用 `baseline.json` 记基线，**跌幅超过 10 个百分点视为回归**。

「跳过」有独立出口：没起 LLM 时 NL2SQL 报 `SKIP`（退出码 3），`run_all` 显示「跳过」
而不是「通过」，`--strict` 下算失败。把跳过显示成通过，是整个自测体系里最危险的一种失效。

### 15.5 首次运行就挖出两个真问题

写用例比读代码更能逼出边界，这两条都是纯代码审查很难注意到的：

**① LCS 相似度恰好在 0.75 上误配。** `D09`（告警宿主机磁盘、根因宿主机内存）第一次跑
就是 FAIL：`_lcs_ratio("宿主机内存使用率", "宿主机磁盘使用率…")` = 6/8 = **0.75**，
正中阈值。于是两个完全不同的故障被判成「同一条告警的复述」，初诊不再提示不一致 ——
值班人看到的是一句自信的错误结论。8 字标题的 LCS 天生就在 0.75 附近飘，调阈值只能
压住这一个组合，所以换成 `_contiguous_cover`：只认可**连续片段**覆盖，容忍
「行锁等待数 vs 锁等待数」这类前后缀增减，不容忍中间换词（内存→磁盘）。

**②「只看首位可疑项」才对。** `D08` 第二次仍 FAIL：告警是 `host_cpu`，根因是内存，
但 CPU 作为**第二位**可疑项出现在列表里，`_matches_metric` 扫全部前三项 → 判 matched
→ headline 变成「· 宿主机内存使用率…」，完全不提那条把值班人叫起来的 CPU 告警。
修法：`trigger_matched` 只看首位，新增 `trigger_secondary` 记「被列为主要嫌疑之一」，
措辞给「（该指标为次要嫌疑）」。

### 15.6 这一步的局限（必须写下来）

- **结构断言抓不住语义错误。** `N22` 模型生成了一版透了 `OR` 优先级 bug 的 SQL
  （它自己都在说明里承认了），结构断言照样放行。要抓语义错只能真跑 SQL 比结果集，
  那需要一套可执行的样例库 —— 记为 P6 候选，不在这一步硬做。
- **纯函数评测 ≠ 全链路准确率。** 诊断用例的 `rca` 是给定的证据快照，评的是
  「证据到结论」这一段；`RCAService.analyze` 从 VM/DB 取证据那一段仍归 L3 覆盖。
- **20 条不足以支撑统计结论。** 它能挡住「明显走偏」，挡不住 3% 的隐性退化。

### 15.7 文件与实测

```
tests/golden_eval.py            评测运行器（--llm / --no-llm / --only / --update-baseline）
tests/golden/diagnosis.json     20 条诊断用例（14 triage + 6 detect）
tests/golden/nl2sql.json        30 条 NL2SQL 用例
tests/golden/schema/shop.sql    固定 schema
tests/golden/baseline.json      基线（人工确认后 --update-baseline 落盘）
```

```
python tests/golden_eval.py                    # 诊断 20/20，秒级，不碰任何服务
python tests/golden_eval.py --llm              # 连 NL2SQL 一起（模型 qwen3.5，约 3 分钟）
python tests/run_all.py --only golden          # 从统一入口跑（默认 --no-llm）
python tests/run_all.py --full                 # 含 NL2SQL
```

实测（模型 qwen3.5:latest）：诊断 20/20；NL2SQL 29/30（97%）。
唯一失败的是 `N23`「平均订单金额最高的商品分类」—— 模型算的是**销售额**最高的分类
（`SUM(unit_price*qty)`），是货真价实的能力缺口，不是断言过严，所以保留不修。
基线已落盘：`baseline.json`（diagnosis 1.0 / nl2sql 0.9667 / model qwen3.5:latest）。
`triage_regression` 58 项在改动匹配算法后仍全过（说明修复没有伤到既有语义）。

顺带修的两处断言过严（都是模型反过来教我们的）：`N10` 客单价用 `SUM/COUNT(DISTINCT id)`
算出来是对的、`N22` 按月出行也满足「对比本月与上月」，都不该只认 `AVG()` 和 `CASE WHEN`。
