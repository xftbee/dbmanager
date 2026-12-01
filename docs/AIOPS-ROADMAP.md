# DBManager AIOps 演进规划

> 文档状态：讨论稿（2026-10-31 定稿第一版）
> 定位：从「人操作的数据库工具箱」演进为「AI 是运维主体、人是审批者」的 AI 原生数据库 SRE 平台
>
> **施工手册见 [`AIOPS-DEV-PLAN.md`](./AIOPS-DEV-PLAN.md)** —— 含分支策略、8 段施工步骤、每步验收命令、决策变更记录。
> 本文档只回答「做什么、为什么」；具体「怎么做、怎么验收」一律以 DEV-PLAN 为准。

---

## 一、现状诊断：三道断层

> **现状（2026-12-01）**：本节描述的是 2026-10-31 的起点，三道断层**已全部补上** ——
> 时序存储（VictoriaMetrics + 167 个指标）、RAG（75 篇 → 372 分块 → 1024 维）、
> 告警与事件通道（阈值 + 动态基线 + 风暴合并 + 拓扑收敛）、诊断 Agent、处置闭环、
> 处置后验证、案例库、ChatOps、MCP 均已上线。
> 下文保留当时的诊断与推演作为**决策依据**；当前能力清单看 [README](../README.md)，
> 分层与链路看 [ARCHITECTURE](./ARCHITECTURE.md)。

当前产品的 AI 能力只有两个点状场景：自然语言生成 SQL、EXPLAIN 结果给优化建议。本质是"人操作的数据库工具箱，AI 是写 SQL 的小气泡"。

| 断层 | 具体表现 | 后果 |
|---|---|---|
| **数据断层** | 监控全部是实时拉 `SHOW GLOBAL STATUS` 快照，无任何历史留存 | 没有基线就做不了异常检测、容量预测、趋势回溯，所有 AIOps 都是空中楼阁 |
| **智能断层** | AI 只有 2 个 prompt 场景，全部一次性问答；无 RAG、无工具调用、无记忆 | 66 篇知识库文章 AI 完全不知道；AI 进不了运维决策闭环 |
| **闭环断层** | `backend/api/v1/endpoints/alert.py` 仅 6 行，只有空 router 定义 | 发现问题无处通知、无人响应、无法处置 |

**核心结论：没有「数据留存」和「事件通道」，AIOps 无从谈起。必须先补地基。**

---

## 二、目标架构：四层演进

| 层级 | 目标 | 关键能力 |
|---|---|---|
| **P0 底座** | 数据可留存 | 指标时序存储、RAG 知识检索、AI Provider 抽象层、AI 会话持久化 |
| **P1 感知** | 异常能发现 | 告警引擎（阈值+动态基线）、异常检测模型、可观测时间轴、实例健康分 |
| **P2 诊断** | 原因能说清 | 诊断 Agent（Function Calling）、根因分析 RCA、慢 SQL 智能归因、容量预测、NL2Ops 问答 |
| **P3 处置** | 问题能闭环 | 智能处置建议+一键执行、ChatOps、变更风险预判、AI 巡检报告、MCP Server 化 |

**实施原则：不从 P2 开始。** 没有 P0 的时序数据，诊断 Agent 只能看到"当前这一刻"，回答不了"为什么变慢"这类必须看历史的问题，做出来会很空洞。

---

## 三、技术选型决策记录

| 决策项 | 选择 | 理由 |
|---|---|---|
| 演进切入 | **P0 + P1 并行** | 先出「健康分 + 趋势 + 告警」可演示闭环 |
| 时序存储 | **VictoriaMetrics 1.155.0**（Homebrew bottle） | 单静态二进制、零依赖、arm64_tahoe 预编译瓶；**不需要 Docker** |
| 采集方式 | **VM 内置 promscrape**（不装独立 vmagent） | Homebrew 版 VM 自带抓取能力，pull 15s，少一个进程 |
| 阈值告警 | **自研规则评估器**（APScheduler + PromQL） | 规则存 MySQL、前端可视化编辑；避免与动态基线告警形成两套并行体系 |
| Metrics 暴露 | **DBManager 后端自建 multi-target exporter** | 12 种数据库里达梦/OceanBase/StarRocks 无官方 exporter，自建可一次覆盖全部，复用现有 `monitor_service` 适配层 |
| AI 模型 | **本地 Ollama 为主 + 云端 API 兜底** | 诊断 Agent 需多次工具调用，本地免费可无限试错；复杂场景降级云端 |
| 通知渠道 | **通用 Webhook 优先** | 一个适配器同时支持飞书/企微/钉钉，换渠道不改代码 |
| MVP 范围 | **先只打通 MySQL 全链路** | 链路验证优先，避免 12 种指标口径差异导致的反复返工 |

### 部署组件清单（仅 1 个外部进程）

| 组件 | 端口 | 作用 | 安装方式 |
|---|---|---|---|
| victoria-metrics | 8428 | 时序存储 + 内置 promscrape 采集 | `brew install victoriametrics` |

**不需要 vmagent、不需要 vmalert、不需要 Docker。**

> 尚未安装但需要时（非 MVP 范围）：
> - `brew install prometheus` — 若要改用纯 Prometheus 生态
> - 国产数据库（达梦 DM8 / OceanBase）的验证环境在 macOS 上几乎只能靠 Docker 起，属于**后续扩展 12 种数据库时**才需要，MVP 阶段不受影响

### 本机已有环境（2026-10-31 核实）
```
Docker           未安装 → 全部采用二进制单机版
Ollama           运行中 (localhost:11434)
  bge-m3                   1.2GB   → RAG embedding 首选
  qwen3-embedding          4.7GB
  nomic-embed-text-v2-moe  1.0GB
  qwen3.5                  6.6GB   → 诊断 Agent 候选
  gpt-oss:20b             13.8GB   → 复杂推理兜底
  deepseek-r1              5.2GB
  qwen2.5:3b               1.9GB   → 轻量任务
  phi4-mini                2.5GB
  gemma4:e4b               9.6GB
```

---

## 四、采集链路架构

```
┌──────────────┐
│ 12 种数据库   │  现有 adapters (monitor_service)
└──────┬───────┘
       │ 查询
┌──────▼─────────────────┐
│ DBManager 导出器        │  GET /metrics?target=<instance_id>
│ (multi-target pattern) │  输出 Prometheus 文本格式
└──────┬─────────────────┘
       │ scrape 15s（VM 内置 promscrape，无独立 vmagent）
┌──────▼──────────────────────────┐
│ VictoriaMetrics  :8428          │
│ 采集 + 存储（保留期 30d）        │
└───┬─────────────────────────┬───┘
    │ PromQL 查询              │ PromQL 查询
┌───▼──────────┐   ┌──────────▼──────────────┐
│ 前端趋势图    │   │ 自研规则评估器            │
│ (ECharts)    │   │ APScheduler 每 30s 评估   │
└──────────────┘   └──────────┬──────────────┘
                              │ 告警
                   ┌──────────▼──────────┐
                   │ 通用 Webhook         │ → 飞书 / 企微 / 钉钉
                   └─────────────────────┘
```

---

## 五、指标规范（MVP：MySQL）

### 命名约定
`dbm_<语义>_<单位>`，所有指标带统一标签：`instance_id`、`instance_name`、`db_type`。

| 指标名 | 类型 | 含义 | 数据来源 |
|---|---|---|---|
| `dbm_up` | gauge | 实例连通性 1/0 | 连接测试 |
| `dbm_scrape_duration_seconds` | gauge | 单次采集耗时 | 内部计时 |
| `dbm_exporter_errors_total` | counter | 采集失败次数 | 内部计数 |
| `dbm_uptime_seconds` | gauge | 数据库运行时长 | `Uptime` |
| `dbm_connections_current` | gauge | 当前连接数 | `Threads_connected` |
| `dbm_connections_running` | gauge | 活跃线程数 | `Threads_running` |
| `dbm_connections_max_used` | gauge | 历史峰值连接 | `Max_used_connections` |
| `dbm_connections_limit` | gauge | 最大连接数 | `max_connections` |
| `dbm_questions_total` | counter | 累计查询数 | `Questions` |
| `dbm_slow_queries_total` | counter | 累计慢查询数 | `Slow_queries` |
| `dbm_lock_waits_current` | gauge | 当前锁等待数 | `INNODB_LOCK_WAITS` |
| `dbm_innodb_buffer_pool_hit_ratio` | gauge | 缓冲池命中率 0-1 | `Innodb_buffer_pool_read_*` |
| `dbm_open_tables` | gauge | 打开表数量 | `Open_tables` |
| `dbm_disk_used_bytes` | gauge | 数据目录占用 | `information_schema.TABLES` 汇总 |
| `dbm_replication_delay_seconds` | gauge | 主从延迟 | `SHOW SLAVE STATUS`（无则为 NaN） |

### 派生查询示例
```promql
# QPS
rate(dbm_questions_total{instance_id="1"}[5m])

# 连接使用率
dbm_connections_current{instance_id="1"} / dbm_connections_limit{instance_id="1"}

# 慢查询速率（每分钟新增）
rate(dbm_slow_queries_total{instance_id="1"}[5m]) * 60
```

---

## 六、后端模块设计

| 文件 | 职责 |
|---|---|
| `services/metrics_exporter.py` | 调用 `monitor_service` 取数 → 渲染 Prometheus 文本格式（text/plain; version=0.0.4） |
| `api/v1/endpoints/metrics.py` | `GET /metrics?target=N`；multi-target 模式；**IP 白名单免 JWT**；仅暴露指标不暴露任何业务数据 |
| `services/vm_client.py` | 封装 `/api/v1/query` 与 `/api/v1/query_range`；超时/重试/结果归一化 |
| `services/anomaly_detector.py` | EWMA + Z-score 基线；对关键指标扫描偏离；生成"虚拟告警"写入 `alert_events` |
| `services/alert_service.py` | 规则 CRUD、事件生命周期（pending→firing→ack→resolved）、**同规则 30min 抑制**、多渠道分发 |
| `services/rule_evaluator.py` | APScheduler 每 30s 拉取启用规则 → 执行 PromQL → 按 `for` 持续时长判定 → 生成事件；与动态基线检测共用同一事件模型 |
| `api/v1/endpoints/alert.py` | **当前 6 行空壳，需完整实现**：规则管理、事件列表、ack/关闭、渠道测试 |
| `services/health_score.py` | 5 维度加权计算实例健康分 |

### 健康分算法
| 维度 | 权重 | 扣分依据 |
|---|---|---|
| 连接数使用率 | 25% | `current / limit`，>80% 起扣 |
| 慢查询率 | 20% | `rate(slow_queries[5m])`，>1/s 起扣 |
| 锁等待 | 20% | `lock_waits_current`，>0 起扣 |
| 磁盘使用率 | 20% | `used / total`，>75% 起扣 |
| 复制延迟 | 15% | `replication_delay > 10s` 起扣 |

输出 0-100 分 + 红/黄/绿三级；每项扣分需说明原因，前端可点击下钻。

---

## 七、数据表设计（新增 4 张）

```sql
alert_rules        -- 告警规则：name, instance_id, metric, operator, threshold,
                   --   duration_sec, level, enabled, channel_ids(JSON), expr(PromQL)
alert_events       -- 告警事件：rule_id, instance_id, level, value, status(firing/ack/resolved),
                   --   fired_at, acked_by, acked_at, resolved_at, dedup_key
alert_channels     -- 通知渠道：name, type(webhook/feishu/email), url(加密), headers(加密), enabled
metric_targets     -- 采集目标：instance_id, enabled, interval_sec, last_scrape_at, last_error
```

---

## 八、前端改动

| 页面 | 改动 |
|---|---|
| 实例列表 `InstancesView.vue` | 每行新增健康分徽章（0-100，红/黄/绿），异常实例行高亮 |
| `MonitorView.vue` | 新增「趋势」Tab：24h/7d 曲线（QPS/连接数/慢查询/缓冲池/锁等待），ECharts + PromQL |
| `ops/AlertView.vue` | 重写为**告警中心**：规则管理（表单 + PromQL 校验）、事件流、一键 ack/关闭、批量操作 |
| 新增 `HealthScoreView.vue` | 单实例健康分详情：5 维雷达图 + 每项扣分原因 + 历史趋势 |
| 新增 `AlertRuleModal.vue` | 规则编辑弹窗，内置常用规则模板（一键创建） |

---

## 九、实施顺序（8 步）

| 步骤 | 内容 | 产出验证 |
|---|---|---|
| 1 | `brew install victoriametrics` 并启动，确认 `:8428` 可写可查 | curl 写入一条测试指标并查回 |
| 2 | 实现 `metrics_exporter.py` + `/metrics` 端点（先 MySQL） | 浏览器访问能看到规范文本 |
| 3 | 配置 VM 内置 promscrape 抓取 `/metrics` | VM 里出现 `dbm_*` 指标 |
| 4 | 实现 `vm_client.py` + 前端趋势 Tab | 页面画出 24h 曲线 |
| 5 | 实现 `health_score.py` + 实例列表徽章 | 列表显示健康分 |
| 6 | 建 4 张表 + 实现 `alert_service.py` + 补全 `alert.py` | 接口可 CRUD 规则与事件 |
| 7 | 实现 `rule_evaluator.py`（APScheduler + PromQL + for 语义）+ 通用 Webhook 适配器 | 人为触发阈值，收到 Webhook |
| 8 | 实现 `anomaly_detector.py`（静态基线告警 → 动态基线） | 基线偏离能生成事件 |

---

## 十、验收标准

1. VM 中连续 24h 数据，任意时间点 PromQL 可查回
2. 前端能渲染 24h / 7d 趋势曲线，切换实例无报错
3. 规则触发后 5 分钟内收到 Webhook 通知
4. 实例列表健康分实时更新，异常实例红色高亮
5. 告警事件可 ack/关闭，同规则 30 分钟内不重复推送
6. 采集失败时 `dbm_up=0` 且 `dbm_exporter_errors_total` 增长，不阻塞主服务

---

## 十一、风险与注意事项

| 风险 | 应对 |
|---|---|
| `/metrics` 端点免 JWT 有暴露风险 | 强制 IP 白名单（仅允许 vmagent 所在 IP），且响应中绝不含表名/数据内容，仅指标数值 |
| 采集放大：每 15s 查一次 `information_schema` 可能压垮大库 | 磁盘类重查询降频（5min），失败 3 次自动禁用该 target 并告警（遵循项目"禁止死循环重试"约定） |
| 12 种数据库指标口径不一致 | MVP 只做 MySQL；后续扩展时先定义统一语义层，各适配器映射到同一指标名 |
| 自研评估器需正确实现 `for` 持续时长语义 | 用「首次触发时间戳 + status=pending」实现，仅当持续满足才转 firing，避免瞬时抖动误报 |
| Ollama 小模型做 Agent 多步推理不稳 | 诊断 Agent 放在 P2，MVP 阶段不启用；届时采用 qwen3.5 为主、gpt-oss:20b 兜底 |

---

## 十二、P2 / P3 后续（待 MVP 完成后启动）

### P2 诊断层
- **诊断 Agent**：LLM + Function Calling，工具集 = 现有 monitor/ops API（查进程、查锁、查慢SQL、查执行计划、查指标趋势），输出结构化诊断报告
- **根因分析 RCA**：多维下钻 实例→库→表→SQL→锁，关联同一时间窗的告警与变更事件
- **慢 SQL 智能归因**：影响哪些表、高峰期占比、历史变化趋势
- **容量预测**：线性回归 / ARIMA 预测磁盘增长与连接数峰值
- **NL2Ops 问答**："昨天 3 点 CPU 为什么飙高" → 自动定位时间窗 + 关联事件 + 生成结论

### P3 处置层
- **智能处置建议**：建议 kill session → 生成工单 → 审批 → 执行（复用现有工单流）
- **ChatOps**：飞书/企微机器人直接查监控、审批工单、执行只读查询
- **变更风险预判**：DDL 上线前预测锁表时长、影响行数、从库延迟
- **AI 巡检报告**：每日自动生成健康巡检报告
- **MCP Server 化**：把平台能力暴露为 MCP，供外部 AI Agent 调用

### 横向能力（贯穿 P0-P3）
- **RAG 知识增强**：知识库 66 篇文章向量化（bge-m3），AI 对话前自动召回；后续可扩展到工单历史、故障复盘记录
- **AI Provider 抽象层**：多 provider 路由、成本统计、失败降级、流式输出
- **AI 会话持久化**：会话表 + 上下文压缩，跨设备可续
