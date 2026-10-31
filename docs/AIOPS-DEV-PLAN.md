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

### 归档：为将来保留的两个可选项
- `brew install prometheus` — 若日后要迁回纯 Prometheus 生态
- `brew install colima docker && colima start --cpu 4 --memory 8` — 若需要容器（国产库验证、CI 集成测试、一键交付）

---

## 3. 施工步骤

### Step 1 · 安装并启动 VictoriaMetrics

**目标**：`:8428` 可写入、可查询、可持久化。

**操作**
```bash
# 1. 安装（bottled，无需编译）
brew install victoriametrics

# 2. 首次配置抓取文件
#    /opt/homebrew/etc/victoriametrics/scrape.yml
cat > /opt/homebrew/etc/victoriametrics/scrape.yml <<'EOF'
global:
  scrape_interval: 15s

scrape_configs:
  - job_name: dbmanager
    metrics_path: /metrics
    params:
      target: ["1"]          # MVP 只有 instance_id=1
    authorization:
      credentials: "CHANGE_ME_SCRAPE_TOKEN"   # 与后端 .env 中 METRICS_TOKEN 一致
    static_configs:
      - targets: ["127.0.0.1:8000"]
EOF

# 3. 启动（后台常驻；开发期也可用下方的前台命令）
brew services start victoriametrics

# 前台调试备用（不带 promscrape 配置，仅验证存储）
# /opt/homebrew/opt/victoriametrics/bin/victoria-metrics \
#   -httpListenAddr=127.0.0.1:8428 \
#   -storageDataPath=/opt/homebrew/var/victoriametrics-data \
#   -retentionPeriod=30d \
#   -promscrape.config=/opt/homebrew/etc/victoriametrics/scrape.yml \
#   -promscrape.configCheckInterval=10s    # 配置变更自动重载
```

**验收**
```bash
# 写一条测试指标
curl -s -X POST 'http://127.0.0.1:8428/api/v1/import/prometheus' \
  -d 'dbm_test_metric{instance_id="1"} 42'

# 查回来
curl -s 'http://127.0.0.1:8428/api/v1/query?query=dbm_test_metric' | python3 -m json.tool

# 查 VM 自身健康
curl -s 'http://127.0.0.1:8428/api/v1/query?query=vm_app_uptime_seconds' | head -c 200
```
✅ 通过标准：第一条能查回 `value: ["<ts>", "42"]`

**回滚**：`brew services stop victoriametrics && brew uninstall victoriametrics`

---

### Step 2 · 实现导出器与 `/metrics` 端点（MySQL）

**目标**：浏览器/curl 访问 `/metrics?target=1` 返回规范 Prometheus 文本。

**产出文件**
| 文件 | 内容 |
|---|---|
| `backend/services/metrics_exporter.py` | 取数 + 渲染。核心函数 `async def render_metrics(instance_id: int) -> str` |
| `backend/api/v1/endpoints/metrics.py` | `GET /metrics`，query 参数 `target`；**不走 JWT，走固定 Token + IP 白名单** |
| `backend/core/config.py` | 新增 `METRICS_TOKEN`、`METRICS_ALLOWED_IPS` |
| `backend/.env` | 写入 `METRICS_TOKEN=<随机串>` |
| `backend/api/v1/router.py` | 注册 metrics 路由（**注意：不要挂在 `/api/v1` 前缀下**，VM 抓取路径是 `/metrics`） |

**关键约束**
- 输出 Content-Type：`text/plain; version=0.0.4; charset=utf-8`
- 采集失败 → `dbm_up 0` + `dbm_exporter_errors_total` +1，**绝不抛 500**（否则 VM 侧看不到任何指标）
- 单次采集整体超时 5s，磁盘类重查询单独 30s 缓存（Redis 或进程内 TTL）
- 响应中**只允许出现指标名与数值**，禁止泄露表名、SQL、实例密码等任何业务信息

**验收**
```bash
curl -s -H "Authorization: Bearer $METRICS_TOKEN" \
  'http://127.0.0.1:8000/metrics?target=1' | head -30

# 应看到：
# HELP dbm_up 实例连通性
# TYPE dbm_up gauge
# dbm_up{instance_id="1",instance_name="localmysql",db_type="mysql"} 1
```
✅ 通过标准：至少出现 `dbm_up`、`dbm_connections_current`、`dbm_questions_total`、`dbm_slow_queries_total` 四个指标

**提交**：`feat(aiops): Step 2 - 实现 multi-target metrics exporter`

---

### Step 3 · 打通采集链路

**目标**：VM 中出现 `dbm_*` 指标，且每 15s 有新数据点。

**操作**
1. 确认 `scrape.yml` 中 token 与后端 `.env` 一致
2. `brew services restart victoriametrics`
3. 观察 VM 抓取状态

**验收**
```bash
# 抓取目标健康（up=1 表示成功）
curl -s 'http://127.0.0.1:8428/api/v1/query?query=up{job="dbmanager"}'

# 业务指标
curl -s 'http://127.0.0.1:8428/api/v1/query?query=dbm_up'

# 连续两次间隔 20s 查询，时间戳应变化
curl -s 'http://127.0.0.1:8428/api/v1/query?query=dbm_questions_total'
```
✅ 通过标准：`up{job="dbmanager"} == 1` 且 `dbm_up == 1`

**排障**：若 `up==0`，看 `curl -s 'http://127.0.0.1:8428/targets'` 的错误信息

---

### Step 4 · 趋势查询与前端图表

**目标**：`MonitorView` 新增「趋势」Tab，能画 24h/7d 曲线。

**产出**
| 文件 | 内容 |
|---|---|
| `backend/services/vm_client.py` | `query(promql)` / `query_range(promql, start, end, step)`，超时 10s，结果归一化为 `{timestamps: [], values: []}` |
| `backend/api/v1/endpoints/monitor.py` | 新增 `GET /monitor/trend`，参数 `instance_id`、`metric`（枚举）、`range`（1h/24h/7d） |
| `frontend/src/api/monitor.ts` | 新增 `getTrend()` |
| `frontend/src/views/monitor/MonitorView.vue` | 新增「趋势」Tab + ECharts 折线图 + 时间范围切换 |

**指标枚举**（前后端共用常量）
`qps` / `connections` / `slow_queries_rate` / `buffer_pool_hit_ratio` / `lock_waits` / `disk_used`

**验收**：页面切换 1h/24h/7d 均有曲线，无数据时有空态提示而非报错。

**提交**：`feat(aiops): Step 4 - 指标趋势查询与可视化`

---

### Step 5 · 健康分与实例列表徽章

**目标**：实例列表每行显示 0-100 健康分（红/黄/绿）。

**产出**
| 文件 | 内容 |
|---|---|
| `backend/services/health_score.py` | 5 维度加权，输出 `{score, level, dimensions: [{name, score, weight, reason}]}` |
| `backend/api/v1/endpoints/instances.py` | 列表接口附加 `health_score` 字段（**批量查询，禁止 N+1**） |
| `frontend/src/views/connections/InstancesView.vue` | 健康分徽章 + 点击进详情 |
| `frontend/src/views/monitor/HealthScoreView.vue` | 5 维雷达图 + 扣分原因列表 |

**权重**：连接数 25% / 慢查询 20% / 锁等待 20% / 磁盘 20% / 复制延迟 15%
**分级**：≥85 绿、70-84 黄、<70 红

**验收**：人为把某实例连接数打高（如开大量连接），健康分应下降且颜色变化。

**提交**：`feat(aiops): Step 5 - 实例健康分**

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

**接口**（`api/v1/endpoints/alert.py`）
| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST | `/alerts/rules` | 规则列表/创建 |
| PUT/DELETE | `/alerts/rules/{id}` | 更新/删除 |
| GET | `/alerts/events` | 事件列表（分页 + 状态筛选） |
| POST | `/alerts/events/{id}/ack` | 确认 |
| POST | `/alerts/events/{id}/resolve` | 关闭 |
| GET/POST | `/alerts/channels` | 渠道管理 |
| POST | `/alerts/channels/{id}/test` | 发送测试消息 |

**安全**（沿用既有约定）
- 全部接口 `Depends(get_current_user)`
- 非 admin 只能操作自己创建实例的规则（IDOR 校验，参考 `instances.py` 的 `_check_instance_ownership`）
- `alert_channels.url` 用 `core/encryption.py` 的 Fernet 加密存储

**验收**：接口可 CRUD；事件状态机 `pending → firing → ack → resolved` 流转正确。

**提交**：`feat(aiops): Step 6 - 告警规则与事件中心`

---

### Step 7 · 规则评估器与 Webhook 通知

**目标**：阈值触发后 5 分钟内收到 Webhook。

**产出**
| 文件 | 内容 |
|---|---|
| `backend/services/rule_evaluator.py` | APScheduler 每 30s：取启用规则 → `vm_client.query` → 比较阈值 → `for` 时长判定 → 写事件 |
| `backend/services/notify_service.py` | 通用 Webhook 发送器；支持 `type=feishu/wecom/dingtalk/generic` 的消息体适配 |
| `backend/main.py` | lifespan 中注册评估器任务（参考现有 `SchedulerService.start`） |
| `frontend/src/views/ops/AlertView.vue` | 重写为告警中心：规则管理 + 事件流 + ack + 渠道配置 |

**`for` 语义实现**（关键，防止抖动误报）
```
首次满足阈值 → 插入 status=pending, 记录 first_hit_at
持续满足且 now - first_hit_at >= for_seconds → 转 firing 并通知
中途不满足 → 删除 pending 记录（或标记 resolved）
firing 后不再重复通知，除非超过 30min 抑制窗口
```

**去重键**：`dedup_key = f"{rule_id}:{instance_id}"`

**验收**
1. 建规则「连接数使用率 > 0.8 持续 1 分钟」
2. 人为压高连接数
3. 5 分钟内收到 Webhook，事件状态为 `firing`
4. 恢复后事件自动 `resolved` 或手动关闭

**提交**：`feat(aiops): Step 7 - 规则评估器与 Webhook 通知`

---

### Step 8 · 动态基线异常检测

**目标**：无需人工设阈值，识别指标偏离历史基线。

**产出**
| 文件 | 内容 |
|---|---|
| `backend/services/anomaly_detector.py` | 从 VM 取 7d 历史 → 计算均值和标准差 → 当前值偏离 > 3σ 判定异常；EWMA 平滑短期波动 |
| 事件写入 | `alert_events` 表，`source='baseline'` 与规则告警区分 |

**算法约定**
- 窗口：同时段（同一小时）7 天历史，规避业务周期影响
- 阈值：`|x - μ| > 3σ`（可配置）
- 最小样本：历史点 < 30 个不判定（避免冷启动误报）
- 频率：每 5 分钟一次，避免频繁查询 VM

**验收**：人为制造尖峰（如批量建连），应在规则未覆盖的情况下产生 `source=baseline` 事件。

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
