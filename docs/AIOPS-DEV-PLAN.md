# DBManager AIOps 开发计划（施工手册）

> 配套文档：`AIOPS-ROADMAP.md`（战略规划：做什么 / 为什么做）
> 本文档：**怎么做 / 每步操作 / 怎么验收**
>
> 分支：`aiops-dev`
> 创建日期：2026-10-31
> 状态：待开工（Step 1 未开始）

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

## 4. 合并前检查单

- [ ] 8 个 Step 验收全部通过
- [ ] `backend/init_db.sql` 含 4 张新表，且可在空库完整初始化
- [ ] `requirements.txt` 无新增未锁定依赖（本方案应**零新增 Python 依赖**，httpx 已有）
- [ ] 前后端均无 TypeScript / Python 语法错误（`npm run build` + `python -m compileall`）
- [ ] 安全自查：`/metrics` Token 鉴权生效、告警渠道 URL 加密、IDOR 校验、无 SQL 注入
- [ ] `AGENTS.md` 更新：新增 aiops 目录结构、新表、`/metrics` 端点、启动方式（含 VM）
- [ ] 后端健康检查 `/api/health` 正常，采集失败不影响主服务
- [ ] 前端 `npm run build` 通过

---

## 5. 已知风险与回滚

| 风险 | 应对 | 回滚方式 |
|---|---|---|
| 采集放大压垮大库 | 磁盘类查询 5min 降频；失败 3 次自动禁用 target 并告警（遵循项目「禁止死循环重试」约定） | 关闭 `metric_targets.enabled` |
| `/metrics` 无 JWT | 固定 Token + IP 白名单双保险；响应仅含指标数值 | 直接下线该路由 |
| VM 磁盘写满 | `-retentionPeriod=30d` + 监控自身 `vm_free_disk_space_bytes` | 调小保留期或清理 `/opt/homebrew/var/victoriametrics-data` |
| 评估器与业务调度器争抢资源 | 共用 APScheduler，但独立 job id，限制单次执行时长 20s | 注释 lifespan 中注册代码 |
| 前端图表拖慢页面 | 趋势数据按 range 降采样（step = range/300） | 移除 Tab |

**整体回滚**：`git checkout main`，VM 侧 `brew services stop victoriametrics`，不影响原系统功能。
