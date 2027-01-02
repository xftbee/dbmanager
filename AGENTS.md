# DBManager - AGENTS.md

> 企业级数据库管理平台（类似阿里云 DMS / 华为云 DAS）
> 给 AI Agent 和开发者的完整项目上下文

---

## 项目概况

| 指标 | 数值 |
|------|------|
| 技术栈 | Vue 3 + TypeScript + Tailwind CSS v4 / FastAPI + SQLAlchemy 2.0 (async) + MySQL |
| Python | 3.9.6（backend/venv，系统 python3 为 3.13） |
| Node | 22.x |
| 后端 API 路由 | 331 条 /api/v1（41 个 endpoint 模块）+ /metrics + /api/health |
| Service 服务 | 92 个顶层文件（`services/` 含 metrics 子目录共 124 个 .py） |
| ORM 模型 | 65 张表（32 个模型文件） |
| Pydantic Schema | 28 个文件 |
| 前端页面 | 42 条页面路由（69 个 .vue：views 63 + components 5 + App.vue） |
| 前端 API 层 | 29 个 TypeScript 文件 |
| Pinia Store | 4 个 |
| 采集指标 | 167 个 `dbm_*`（通用 + 各库专属 + 主机） |
| 回归套件 | 41 套（`tests/run_all.py`）+ 3 个冒烟/实环境脚本 |
| 支持数据库类型 | 13 种（M5 新增 Oracle，thin 模式无需 Instant Client） |
| 知识库文档 | 93 篇（14 种数据库 82 篇 + 分片键设计专题 11 篇） |
| 外部依赖进程 | 1 个（VictoriaMetrics:8428，本地二进制）；Docker 仅用于生产容器化 |
| 后端端口 | 8000 |
| 前端端口 | 5173（开发） |
| API 文档 | http://localhost:8000/api/docs（仅 DEBUG 模式） |

---

## 目录

1. [快速启动](#快速启动)
2. [架构总览](#架构总览)
3. [项目结构](#项目结构)
4. [Agent 协作指南](#agent-协作指南)
5. [代码规范与约定](#代码规范与约定)
6. [支持的数据库类型](#支持的数据库类型)
7. [功能模块详解](#功能模块详解)
8. [数据库表结构](#数据库表结构)
9. [API 端点列表](#api-端点列表)
10. [前端页面路由](#前端页面路由)
11. [安全体系](#安全体系)
12. [默认账号](#默认账号)
13. [部署说明](#部署说明)
14. [踩坑记录](#踩坑记录)

---

## 快速启动

### 环境准备

```bash
# 1. 创建元数据库
mysql -u root -p -e "CREATE DATABASE dbmanager DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"

# 2. 导入建表脚本（可选，后端启动时 init_db 会自动建表）
mysql -u root -p dbmanager < dbmanager/backend/init_db.sql

# 3. 创建 .env 文件（重要！固定密钥，否则每次重启密码解密失败）
cp dbmanager/backend/.env.example dbmanager/backend/.env
# 编辑 .env，设置 SECRET_KEY 和 ENCRYPTION_KEY
```

### AIOps 组件（P1/P2/P3 必需）

```bash
# 1. 时序库（趋势图/告警/健康分/容量预测都依赖它，不启动则该部分数据为空）
./scripts/start-vm.sh -d       # VictoriaMetrics :8428，后台运行（-d 省略则前台）
                               # 数据目录默认 /opt/homebrew/var/victoriametrics-data，
                               # 可用 VM_DATA_PATH=... 覆盖；保留期 12 个月

# 2. 本地 LLM（可选，不装则诊断/巡检走纯规则路径）
ollama serve
ollama pull qwen3.5:latest     # 诊断对话
ollama pull bge-m3:latest      # RAG embedding（1024 维）

# 3. 知识库向量索引（首次或新增文档后执行）
curl -X POST localhost:8000/api/v1/ai/rag/reindex -H "Authorization: Bearer <token>"
```

> 除 VictoriaMetrics 外**不需要任何 Docker / Milvus / vmalert**：告警评估与基线检测是自研 APScheduler 任务，
> 向量检索用进程内余弦计算。

### 后端（端口 8000）

```bash
cd dbmanager/backend
source venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000
```

> **重要**：`main.py` 使用 `Path(__file__).resolve().parent` 动态注入 `sys.path`，可以从任意目录启动。但推荐从 `backend/` 目录运行。

### 前端（开发模式，端口 5173）

```bash
cd dbmanager/frontend
npm install
npm run dev -- --port 5173
```

### 生产启动

```bash
cd dbmanager/backend
bash start_prod.sh   # 多 Worker 模式
cd ../frontend
npm run build        # 构建到 dist/
```

### 自测（改完代码推之前跑）

```bash
cd dbmanager/backend && source venv/bin/activate
python tests/run_all.py            # 全量 41 个套件，约 120s（详见「踩坑记录」第 17 条）

# 一次性启用 pre-push 钩子（新克隆必做，钩子文件本身随仓库分发）
git config core.hooksPath .githooks
```

### 健康检查

```bash
curl http://localhost:8000/api/health
# {"status":"ok","version":"1.0.0"}
```

---

## 架构总览

```mermaid
flowchart TB
    subgraph FE["前端 Vue 3 + TS（42 条页面路由）"]
        direction LR
        LAYOUT["WorkspaceLayout<br/>主框架 + 导航"]
        VIEWS["views 59 个 .vue<br/>42 条路由"]
        STORES["stores 4 Pinia"]
        APIC["api 26 模块<br/>http.ts 已解包 data"]
    end

    subgraph BE["后端 FastAPI :8000"]
        direction TB
        MAIN["main.py<br/>lifespan: init_db → admin → knowledge → scheduler<br/>middleware: GZip / CORS / Security Headers"]
        ROUTER["api/v1/router.py<br/>41 模块 · 331 路由"]
        SVC["services 92 个<br/>+ metrics/ 13 库适配"]
        MODEL["models 32 文件 · 65 表<br/>schemas 28 文件"]
        DB["db/database.py<br/>SQLAlchemy 2.0 async"]
        CORE["core: config / security / encryption / logger"]
    end

    subgraph DATA["存储与外部"]
        META[("元数据库 MySQL")]
        BIZ[("业务库 13 种")]
        VM[("VictoriaMetrics :8428")]
        LLM["Ollama / OpenAI 兼容"]
    end

    FE -->|"HTTP Bearer"| MAIN
    MAIN --> ROUTER --> SVC --> MODEL --> DB --> META
    SVC -.->|"db_executor 直连"| BIZ
    SVC -.->|"PromQL 回查"| VM
    SVC -.->|"可选，失败降级"| LLM
```

> 更细的分层职责、一次查询的六道关、AIOps 闭环、部署拓扑、65 表分组见
> [`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md)。

ASCII 版（含启动流程与横切关注点）：

```
┌──────────────────────────────────────────────────────────┐
│                    前端 (Vue 3 + TS)                      │
│                                                           │
│  WorkspaceLayout (主框架 + 导航栏)                         │
│      │                                                    │
│  views/ (38 页面)  ←→  stores/ (4 Pinia)  ←→  api/ (26)   │
│      │                          │                  │      │
│  components/ (4 组件)   auth.ts (JWT)     http.ts (Axios) │
└──────────────────────────┬───────────────────────────────┘
                           │ HTTP (Axios, Bearer Token)
                           │ interceptor 已解包 response.data
┌──────────────────────────▼───────────────────────────────┐
│                    后端 (FastAPI)                          │
│                                                           │
│  main.py                                                  │
│  ├── lifespan: init_db → admin → knowledge → scheduler    │
│  ├── middleware: GZip + CORS + Security Headers           │
│  ├── exception_handler: 生产环境隐藏内部错误               │
│  └── GET /api/health                                      │
│                                                           │
│  api/v1/router.py (prefix=/api/v1)                        │
│      │                                                    │
│  api/v1/endpoints/ (41 模块, 331 路由)                    │
│      │                                                    │
│  services/ (80 服务 + metrics/ 指标框架)                  │
│      │                                                    │
│  models/ (32 文件, 65 张 ORM 表)                          │
│      │                                                    │
│  db/database.py (SQLAlchemy 2.0 async, aiomysql)          │
│                                                           │
│  横切关注点:                                               │
│  ├── core/config.py       Pydantic Settings + .env        │
│  ├── core/security.py     JWT + 密码哈希 + 会话校验         │
│  ├── core/token_guard.py  API Token 作用域守卫               │
│  ├── core/net_guard.py    数据库地址 SSRF 校验               │
│  ├── core/encryption.py   Fernet 对称加密（数据库密码）     │
│  └── core/logger.py       Loguru 日志                      │
│                                                           │
│  schemas/ (28 Pydantic 请求/响应模型)                     │
└──────────────────────────────────────────────────────────┘
```

### 后端分层架构

```
endpoints/    → HTTP 层（参数校验、调用 service、返回响应）
   ↓
services/     → 业务逻辑层（事务编排、跨模型协调、外部调用）
   ↓
models/       → 数据层（ORM 模型定义，SQLAlchemy 2.0 async）
   ↓
db/           → 基础设施层（async engine、session factory、连接池）
```

### 请求生命周期

```
HTTP Request
  → GZipMiddleware → CORSMiddleware → security_headers_middleware
  → api_router 路由匹配
  → endpoint 函数（Depends 注入 db session + current_user）
  → service 业务逻辑
  → ORM 操作 → 数据库
  ← JSON Response
```

### AIOps 子系统架构

```
【采集层】
  metrics_exporter（167 个 dbm_* 指标：通用 + 各库专属 + 采集状态 + 宿主机，multi-target）
    └─ dbm_host_* 只对「与 exporter 同机」的实例输出（psutil 采本机，远程不采不伪造）
        │  GET /metrics?target=<instance_id>   ← METRICS_TOKEN + IP 白名单
        ▼
  VictoriaMetrics :8428  ←── vm_client.py 走 PromQL 回查（TREND_METRICS 语义映射）

【分析层】APScheduler 常驻 + 按需
  ├── rule_evaluator     每 30s   阈值规则 + for_seconds 状态机 → alert_events
  │                              （两阶段：评估 → 风暴合并 → 只通知未被抑制的事件）
  ├── anomaly_detector   每 5min  7d 同时段 μ/σ 基线 → alert_events(source=baseline)
  │                              （9 指标 = 6 DB + host_cpu/host_iowait/host_mem；轮末同样参与风暴合并）
  ├── slo_service        每 5min  错误预算燃烧率（多窗口多燃烧率）→ alert_events(source=slo)
  │                              长窗口 1h/6h/3d + 短窗口 5m/30m/6h 双确认才告警；无数据不动事件
  ├── 风暴合并（alert_service）    同拓扑子树 10min 内 firing ≥3 → 1 条 source=topology
  │                              集群事件（level 取最高），子事件 status=suppressed
  ├── health_score       按需     5 维加权（连接/慢查询/锁/磁盘/复制）→ 实例徽章
  └── capacity_service   按需     日聚合线性回归 → 容量预测与耗尽日

【处置后验证】ai_action_verifications（action_id 唯一）
  执行成功即排期（默认 +5min）→ 回采同一指标 → 基线 vs 当前窗口均值
  effective / ineffective / worsened / inconclusive；百分比类按百分点判定

【告警自动初诊】alert_triage_reports（event_id 唯一）
  每 30s 扫 firing 且无初诊的告警 → RCA → 结论（不依赖 LLM）
  confidence = min(0.95, 0.30+0.65×最可疑项分数)；同实例同指标 10min 冷却

【故障案例库】incident_cases（实例 + 指纹唯一）
  fingerprint = sha1(指标 ∪ 告警 ∪ 拓扑角色)，刻意不含叙述文本
  confidence = (有效+1)/(有效+无效+2)，rank = similarity × (0.65+0.35×conf)

【SLO 错误预算】slo_definitions（实例 × SLI 唯一）
  SLI 只用已有指标：availability=avg_over_time(dbm_up[w])、
  slow_query_ratio=1-increase(slow)/increase(questions)；状态现算不落库，
  燃烧率=错误率÷错误预算率，exhausted 优先级高于单次燃烧率档位

【实例拓扑】instance_topology（轻量 CMDB，单父树）
  replica_of / cluster_member_of + app_name 业务标签；写入沿 parent 链校验成环
  → 爆炸半径（get_affected_scope），告警收敛，RCA 父实例证据源（ancestor .85/sibling .60）

【变更时间轴】change_events（RCA 的第三事实源）
  埋点（独立 session 写入，失败只记日志、不阻断主流程）：
    workflow_service.execute  → source=workflow   （工单执行成功/失败）
    remediation_service.execute → source=remediation
    backup_service.execute    → source=backup     （成功/失败）
    instances.update          → source=config     （字段 diff，密码不参与）
    POST /changes             → source=manual     （发版/扩容/主从切换等平台外动作）
  → rca_service 按「来源权重 × 时间接近度」打分，越近越可疑

【宿主机视角】dbm_host_*（RCA 的第五事实源）
  只采同机实例：host_metrics.py 用 psutil 两次采样差值算 CPU/iowait/内存/磁盘/网络
  → rca_service._host_evidence 用**绝对水位**判定（不是 z-score）：
     iowait≥15% → 磁盘 IO 瓶颈(.70/.78)   mem≥90% → swap 风险(.64/.72)
     cpu≥85% → CPU 饱和(.66)              disk≥90% → 空间不足(.70/.80)
     写入 >20MB/s 且超自身基线 3 倍 → 写入突增(.58)
  远程实例 supported=False + reason，如实降级不虚构

【智能层】P2 诊断 / P3 处置
  llm_provider ──→ Ollama / OpenAI 兼容（超时降级 + 模型改名自动回退）
        │
        ▼
  diagnosis_agent ──tool_calls──→ aiops_tools（9 个只读工具，逐个 IDOR 校验）
        │                                   │
        │                          VictoriaMetrics / performance_schema / kb_embeddings(RAG)
        ▼
  ai_diagnosis_reports（根因 + evidence + 时间线）
        │
  ┌─────┴──────────────────────────────┐
  ▼                                    ▼
  remediation_service                  inspection_service
  建议→审批→执行→审计状态机            每日 9 点 + 手动触发
  → ai_remediation_actions            → ai_inspection_reports（Markdown）

【对外出口】
  chatops_service  ← 飞书/企微/钉钉 webhook（open_id 绑定白名单）
  mcp_server.py    ← stdio JSON-RPC 2.0，复用同一份 aiops_tools.SPECS
```

> 设计约束：采集与分析**不依赖 LLM**（VM 不可用则降级空曲线 + `degraded:true`）；
> 智能层**不虚构结论**（工具取不到数据即返回 `status=partial` 并说明缺口）。

---

## 项目结构

```
dbmanager/
├── AGENTS.md                    # 本文件
├── README.md
├── docker-compose.yml           # Docker 部署
├── .gitignore
├── .githooks/pre-push           # ★ 改后端必跑（需一次性 git config core.hooksPath .githooks）
│
├── backend/
│   ├── main.py                  # ★ FastAPI 入口（sys.path 注入 + lifespan + 中间件）
│   ├── mcp_server.py            # ★ MCP Server（stdio JSON-RPC，复用只读工具集）
│   ├── requirements.txt         # Python 依赖（版本已锁定）
│   ├── init_db.sql              # 全量建表脚本（2027-01-02 按当前库导出，65 张表）
│   ├── start_prod.sh            # 生产启动脚本（多 Worker）
│   ├── Dockerfile               # 后端 Docker
│   ├── .env                     # 环境变量（不提交 git）
│   ├── .env.example             # 环境变量模板
│   ├── tests/                   # ★ 自测（run_all.py 为唯一入口，L1/L2/L3/L4 分层）
│   │   ├── run_all.py           # 统一入口：compileall + 回归 + 端到端 + 质量评测
│   │   ├── real_env_verify.py   # 真机验证：真实 adapter 连真库，查「声明了却采不到」
│   │   ├── p1_p4_e2e_acceptance.py   # 74 项跨模块端到端（全真实 HTTP）
│   │   ├── security_regression.py    # 越权/注入/重放
│   │   ├── topology_regression.py    # 拓扑树/成环/风暴合并
│   │   ├── slo_regression.py         # SLO 燃烧率/多窗口/告警闭环
│   │   ├── case_regression.py        # 案例库指纹/召回/反馈闭环
│   │   ├── triage_regression.py      # 自动初诊结论/冷却/失败留痕
│   │   ├── verification_regression.py # 处置后验证判定/采样/重试/回写
│   │   ├── alert_storm_e2e.py        # 真实评估器 → 合并接线
│   │   └── host_metrics_regression.py # 宿主机指标采样与降级
│   │
│   ├── api/v1/                  # API 路由层
│   │   ├── router.py            # ★ 路由注册中心（28 个模块）
│   │   └── endpoints/           # 29 个 endpoint 文件（28 个已注册 + metrics 根级）
│   │       ├── auth.py          # 认证（3 路由）
│   │       ├── users.py         # 用户管理（7 路由）
│   │       ├── instances.py     # 实例管理（12 路由）
│   │       ├── connections.py   # 连接管理旧版（10 路由，兼容保留）
│   │       ├── query.py         # SQL 查询 + 收藏 + 导入导出（8 路由）
│   │       ├── audit.py         # SQL 审计日志（3 路由）
│   │       ├── permissions.py   # 权限管理（6 路由）
│   │       ├── monitor.py       # 数据库监控 + 趋势/VM 状态（10 路由）
│   │       ├── metrics.py       # Prometheus 抓取端点（根级 /metrics，Token+IP 白名单）
│   │       ├── dashboard.py     # 监控大盘 ECharts（3 路由）
│   │       ├── knowledge.py     # 知识库（8 路由）
│   │       ├── ops.py           # 运维管理 DDL/归档/Binlog/复制/诊断（19 路由）
│   │       ├── workflow.py      # SQL 工单审批（10 路由）
│   │       ├── masking.py       # 数据脱敏（5 路由）
│   │       ├── tablespace.py    # 表空间分析 + 快照 + 增长预测 + 库表汇总（6 路由）
│   │       ├── lock.py          # 锁分析（2 路由）
│   │       ├── scheduler.py     # 定时任务（7 路由）
│   │       ├── ai.py            # AI SQL 助手 + RAG 检索/重建/状态（14 路由）
│   │       ├── sensitive_data.py # 敏感数据发现（2 路由）
│   │       ├── backup.py        # 备份恢复（12 路由）
│   │       ├── alert.py         # 告警中心：规则/事件/渠道（15 路由）
│   │       ├── aiops.py         # ★ AIOps：诊断/RCA/容量/慢SQL归因/变更风险/处置/巡检（21 路由）
│   │       ├── chatops.py       # ChatOps 回调与身份绑定（5 路由）
│   │       ├── changes.py       # ★ 变更时间轴：列表/来源枚举/人工登记（3 路由）
│   │       └── topology.py      # ★ 实例拓扑：森林/详情/爆炸半径/关系编辑（6 路由）
│   │
│   ├── services/                # ★ 业务逻辑层（51 个文件）
│   │   ├── db_executor.py       # ★ 多数据库执行器（MySQL/PG/MongoDB/Redis/CK/DM8）
│   │   ├── user_service.py     # 用户服务
│   │   ├── instance_service.py  # 实例管理（含密码加密/解密）
│   │   ├── connection_service.py # 连接服务
│   │   ├── monitor_service.py   # 监控数据采集（连接数/线程/缓冲池/慢查询/锁）
│   │   ├── dashboard_service.py # 监控大盘聚合数据
│   │   ├── knowledge_service.py # 知识库管理 + 启动时幂等差量同步（GET_LOCK 防并发重复）
│   │   ├── knowledge_seed_mysql.py    # MySQL 知识种子（10 篇）
│   │   ├── knowledge_seed_pg.py       # PostgreSQL 8 篇 + Greenplum 2 篇
│   │   ├── knowledge_seed_mongo.py    # MongoDB 知识种子（12 篇）
│   │   ├── knowledge_seed_oracle.py   # Oracle 知识种子（7 篇）
│   │   ├── knowledge_seed_sqlserver.py # SQL Server 知识种子（5 篇）
│   │   ├── knowledge_seed_others.py   # Redis/CH/SR/Doris/TiDB/OB/openGauss/DM8
│   │   ├── knowledge_seed_sharding.py # 分片键设计专题（8 章节 11 篇行业案例）
│   │   ├── ai_service.py       # AI SQL 生成（Ollama/OpenAI 兼容 + SSRF 防护）
│   │   ├── explain_service.py  # 执行计划分析
│   │   ├── workflow_service.py # 工单审批 + SQL 高危检测
│   │   ├── masking_service.py  # 数据脱敏（内置规则 + 自定义正则 + ReDoS 防护）
│   │   ├── scheduler_service.py # APScheduler 定时任务调度
│   │   ├── backup_service.py   # 备份恢复（多数据库 + 路径遍历防护）
│   │   ├── lock_service.py     # InnoDB 锁分析
│   │   ├── tablespace_service.py # 表空间分析
│   │   ├── tablespace_trend.py  # 增长预测（最小二乘斜率 / 写满天数 / 快照落库）
│   │   ├── tablespace_summary.py # 快照按「库+表」合并（跨实例相加，标实例数）
│   │   ├── tablespace_snapshot_job.py # 表空间日快照（每日 03:30，单实例 90s 超时）
│   │   ├── doris_sr_monitor.py  # Doris/StarRocks 运行中查询·审计慢查询·FE 锁
│   │   ├── ddl_service.py      # DDL 工具
│   │   ├── archive_service.py  # 数据归档
│   │   ├── binlog_service.py   # Binlog 解析
│   │   ├── replication_service.py # 主从复制
│   │   ├── permission_service.py # 权限管理（禁止自审批）
│   │   ├── sensitive_data_discovery.py # 敏感数据扫描
│   │   ├── audit_service.py    # 审计日志
│   │   ├── favorite_service.py # 收藏夹
│   │   ├── mysql_diagnostics.py # MySQL 诊断
│   │   ├── alert_service.py    # 告警服务
│   │   ├── metrics_exporter.py # ★ 167 个 dbm_* 指标导出（multi-target）
│   │   ├── vm_client.py        # ★ VictoriaMetrics 查询客户端（TREND_METRICS 语义映射）
│   │   ├── health_score.py     # ★ 5 维健康分（批量查询避免 N+1）
│   │   ├── rule_evaluator.py   # 告警规则评估（30s，for_seconds 状态机）
│   │   ├── anomaly_detector.py # 动态基线异常检测（5min，7d 同时段 μ/σ）
│   │   ├── notify_service.py   # 飞书/企微/钉钉/Webhook 通知
│   │   ├── llm_provider.py     # ★ LLM 抽象层（Ollama/OpenAI 兼容 + 降级 + JSON 容错）
│   │   ├── ai_conversation_service.py # AI 会话持久化
│   │   ├── rag_service.py      # RAG：分块 + embedding + 余弦检索
│   │   ├── aiops_tools.py      # ★ 9 个只读工具注册表（Agent 与 MCP 共用）
│   │   ├── diagnosis_agent.py  # ★ 多步工具调用诊断 Agent
│   │   ├── rca_service.py      # 根因分析（窗口 vs 基线 z-score + 宿主机绝对水位）
│   │   ├── host_metrics.py     # ★ 宿主机层指标（psutil，仅同机实例）
│   │   ├── capacity_service.py # 容量预测（日聚合线性回归）
│   │   ├── slow_query_attribution.py # 慢 SQL 归因（by digest）
│   │   ├── remediation_service.py    # 处置动作状态机 + 审批 + 审计
│   │   ├── change_risk_service.py    # 变更风险预判（DDL 算法判定）
│   │   ├── inspection_service.py     # AI 巡检报告生成
│   │   ├── chatops_service.py  # ChatOps 指令处理
│   │   └── ...
│   │
│   ├── models/                  # SQLAlchemy ORM（32 文件, 65 张表）
│   │   ├── user.py             # User
│   │   ├── instance.py         # DbInstance, InstanceDatabase, InstanceTable
│   │   ├── connection.py       # DbConnection
│   │   ├── audit_log.py        # AuditLog
│   │   ├── query_favorite.py   # QueryFavorite
│   │   ├── slow_query.py       # SlowQuery
│   │   ├── workflow.py         # SqlWorkflow
│   │   ├── masking_rule.py     # MaskingRule
│   │   ├── scheduled_task.py   # ScheduledTask, TaskExecution
│   │   ├── alert.py            # AlertRule, AlertEvent, AlertChannel, MetricTarget
│   │   ├── backup.py           # BackupTask, ScheduledBackup
│   │   ├── knowledge.py        # KbCategory, KbSection, KbArticle, KbEmbedding
│   │   ├── ai.py               # ★ AIConversation/AIMessage/AIDiagnosisReport/
│   │   │                       #   AIRemediationAction/AIInspectionReport/ChatOpsUser
│   │   └── permission.py       # InstancePermission, UserInstanceAccess
│   │
│   ├── schemas/                 # Pydantic 请求/响应模型（28 文件）
│   │   ├── user.py             # UserCreate/Update/Response/Token/LoginRequest
│   │   ├── instance.py         # InstanceCreate/Update/Response
│   │   ├── connection.py       # ConnectionCreate/Update/Response/TestResult
│   │   ├── query.py            # QueryRequest/Response
│   │   ├── monitor.py          # MonitorOverview/Process/Session/SlowQuery/...
│   │   ├── ops.py              # DDL/Binlog/Replication/Diagnostics schemas
│   │   ├── dashboard.py        # DashboardStats
│   │   ├── masking.py          # MaskingRuleCreate/Update/Response
│   │   ├── workflow.py         # WorkflowCreate/Update/Response
│   │   ├── permission.py       # PermissionApply/Approve/Response
│   │   ├── audit.py            # AuditLogResponse
│   │   ├── alert.py            # 告警规则/事件/渠道 schema（渠道仅回 url_masked）
│   │   └── aiops.py            # 诊断/处置/巡检请求响应模型
│   │
│   ├── core/                    # 核心基础设施
│   │   ├── config.py           # ★ Pydantic Settings（.env + 默认值 + 启动检查）
│   │   ├── security.py         # ★ JWT 生成/验证 + 密码哈希 + token_version 校验 + 客户端 IP
│   │   ├── token_guard.py      # ★ API Token 全局作用域守卫
│   │   ├── net_guard.py        # ★ 数据库连接地址校验（SSRF）+ 错误归类
│   │   ├── sql_safety.py       # ★ 只读 SQL 判定（掩码字面量后检测）
│   │   ├── encryption.py       # Fernet 对称加密（数据库密码加密存储）
│   │   └── logger.py           # Loguru 日志配置
│   │
│   ├── db/
│   │   └── database.py         # ★ SQLAlchemy async engine（连接池 20+30）+ session + init_db
│   │
│   └── logs/                    # 运行日志目录
│
├── frontend/
│   ├── src/
│   │   ├── main.ts             # Vue 3 入口（Pinia + Router + FontAwesome）
│   │   ├── App.vue             # 根组件（<router-view />）
│   │   ├── index.css           # ★ Tailwind CSS v4 入口（@import "tailwindcss"）
│   │   │
│   │   ├── router/
│   │   │   └── index.ts        # ★ Vue Router（28 条业务路由 + beforeEach 守卫）
│   │   │
│   │   ├── stores/             # Pinia 状态管理
│   │   │   ├── auth.ts         # 认证（login/logout/loadFromStorage + isLoggedIn）
│   │   │   ├── connections.ts  # 连接列表状态
│   │   │   ├── instances.ts    # 实例列表状态
│   │   │   └── tabs.ts         # 查询标签页管理
│   │   │
│   │   ├── api/                # ★ API 请求层（14 文件）
│   │   │   ├── http.ts         # ★ Axios 实例（baseURL=/api/v1, interceptor 解包 response.data）
│   │   │   ├── index.ts        # 聚合导出（auth、connection、query、audit、user）
│   │   │   ├── instance.ts     # 实例 CRUD + 测试 + 元数据加载
│   │   │   ├── ops.ts          # 运维 API（DDL/归档/Binlog/复制/诊断/锁/表空间）
│   │   │   ├── monitor.ts      # 监控 API（概览/进程/会话/慢查询/锁/死锁/诊断）
│   │   │   ├── dashboard.ts    # 大盘实时数据
│   │   │   ├── tablespace.ts   # 表空间分析
│   │   │   ├── workflow.ts     # 工单审批
│   │   │   ├── knowledge.ts    # 知识库
│   │   │   ├── backup.ts       # 备份恢复
│   │   │   ├── alert.ts        # 告警
│   │   │   ├── explain.ts      # 执行计划
│   │   │   ├── sensitiveData.ts # 敏感数据发现
│   │   │   ├── aiops.ts        # ★ AIOps（诊断/RCA/容量/慢SQL/变更风险/处置/巡检）
│   │   │   ├── slo.ts          # SLO 目标与实时状态
│   │   │   ├── cases.ts        # 故障案例库（召回/反馈/from-rca）
│   │   │   ├── triage.ts       # 告警自动初诊（列表/统计/触发/重跑）
│   │   │   └── verifications.ts # 处置后验证（排期/重采/案例回写）
│   │   │
│   │   ├── views/              # 页面组件（48 个 .vue, 17 子目录）
│   │   │   ├── workspace/WorkspaceLayout.vue   # ★ 主布局（导航栏 + <router-view />）
│   │   │   ├── auth/LoginView.vue              # 登录页
│   │   │   ├── query/                          # SQL 查询（核心功能）
│   │   │   │   ├── QueryView.vue               # ★ 查询编辑器（Monaco + 多标签 + 高危拦截）
│   │   │   │   ├── ExplainView.vue             # 执行计划可视化
│   │   │   │   ├── FavoritesSidebar.vue        # 收藏夹侧边栏
│   │   │   │   └── SaveFavoriteModal.vue       # 保存收藏弹窗
│   │   │   ├── connections/                     # 实例/连接管理
│   │   │   │   ├── InstancesView.vue           # 实例列表（13 种数据库）
│   │   │   │   ├── InstanceFormModal.vue       # 实例表单弹窗
│   │   │   │   ├── ConnectionsView.vue         # 连接管理（旧版兼容）
│   │   │   │   └── ConnectionFormModal.vue     # 连接表单弹窗
│   │   │   ├── data-browser/                    # 数据浏览
│   │   │   │   ├── DataBrowserView.vue         # 数据/结构/索引三视图 + 行级编辑
│   │   │   │   └── DataEditModal.vue           # 数据编辑弹窗
│   │   │   ├── import-export/                   # 导入导出
│   │   │   │   ├── ImportView.vue              # CSV/JSON 导入
│   │   │   │   ├── ExportView.vue              # CSV/JSON 导出
│   │   │   │   └── ImportExportView.vue        # 兼容旧链接
│   │   │   ├── monitor/                         # 监控
│   │   │   │   ├── MonitorView.vue             # 数据库实时监控（进程/会话/慢查询/锁）
│   │   │   │   └── DashboardView.vue           # 监控大盘（ECharts 实时折线图）
│   │   │   ├── ops/                             # 运维管理（10 个页面）
│   │   │   │   ├── OpsLayout.vue               # 运维布局容器（Tab 切换）
│   │   │   │   ├── DDLView.vue                 # DDL 工具
│   │   │   │   ├── ArchiveView.vue             # 数据归档
│   │   │   │   ├── BinlogView.vue              # Binlog 解析
│   │   │   │   ├── ReplicationView.vue         # 主从复制
│   │   │   │   ├── TablespaceView.vue          # 表空间分析
│   │   │   │   ├── LockAnalysisView.vue        # 锁分析
│   │   │   │   ├── BackupView.vue              # 备份恢复
│   │   │   │   ├── DiagnosticsView.vue         # 智能诊断
│   │   │   │   └── AlertView.vue               # 告警管理
│   │   │   ├── ai/                              # AI 功能
│   │   │   │   ├── AIAssistantView.vue         # AI SQL 助手（多轮对话）
│   │   │   │   └── SQLOptimizerView.vue        # SQL 优化器（AI + EXPLAIN）
│   │   │   ├── aiops/                           # ★ AIOps（P2/P3）
│   │   │   │   ├── DiagnosisView.vue           # AI 诊断 + 根因 + 容量 + 慢SQL归因
│   │   │   │   ├── RemediationView.vue         # 处置中心（审批→执行→审计）
│   │   │   │   └── InspectionView.vue          # 巡检报告（Markdown 渲染 + 下载）
│   │   │   ├── workflow/                        # 工单审批
│   │   │   │   ├── WorkflowView.vue            # 工单列表
│   │   │   │   └── WorkflowDetail.vue          # 工单详情
│   │   │   ├── masking/                         # 数据脱敏
│   │   │   │   ├── MaskingRulesView.vue        # 脱敏规则
│   │   │   │   └── SensitiveDataDiscoveryView.vue # 敏感数据发现
│   │   │   ├── scheduler/SchedulerView.vue     # 定时任务
│   │   │   ├── knowledge/KnowledgeView.vue     # 知识库（数据库 + 分片键专题）
│   │   │   ├── audit/AuditView.vue             # SQL 审计日志
│   │   │   ├── users/                           # 用户权限
│   │   │   │   ├── UsersView.vue               # 用户管理
│   │   │   │   ├── PermissionsView.vue         # 权限管理
│   │   │   │   └── ApplyPermissionModal.vue    # 权限申请弹窗
│   │   │   └── common/ConfirmModal.vue         # 通用确认弹窗
│   │   │
│   │   ├── components/         # 可复用组件
│   │   │   ├── editor/MonacoSQLEditor.vue      # Monaco SQL 编辑器（语法高亮 + 补全）
│   │   │   ├── data/QueryResultTable.vue       # 查询结果表格
│   │   │   └── layout/ConnectionSidebar.vue    # 连接侧边栏
│   │   │
│   │   └── types/index.ts     # TypeScript 类型定义
│   │
│   ├── vite.config.ts
│   ├── tsconfig.json
│   ├── package.json
│   └── Dockerfile
│
└── .git/
```

---

## Agent 协作指南

### 给 AI Agent 的快速上下文

当你（AI Agent）被要求修改此项目时，请遵循以下规则：

#### 1. 后端开发规则

- **入口文件**：`backend/main.py`，使用 `uvicorn main:app` 启动
- **sys.path 注入**：`main.py` 第 6-8 行动态将 `backend/` 加入 `sys.path`，可以从任意目录启动
- **导入方式**：endpoints 中使用绝对导入 `from services.xxx import ...`，router.py 使用相对导入 `from .endpoints import xxx`
- **密码解密**：使用 `InstanceService.get_decrypted_password(instance)` 获取实例密码，**不要**直接读取 `instance.password`
- **依赖注入**：
  - `db: AsyncSession = Depends(get_db)` 获取数据库 session
  - `current_user = Depends(get_current_user)` 获取当前用户
  - `current_admin = Depends(get_current_admin)` 获取管理员用户
- **新增 API 流程**：`endpoints/xxx.py` → `router.py` 注册 → `schemas/xxx.py` 定义请求/响应模型 → `services/xxx_service.py` 编写逻辑
- **新增 ORM 模型**：在 `models/xxx.py` 中定义并继承 `db.database.Base`，再在 `db/database.py` 的 `init_db()` 里 import 一次。
  建表由启动时 `Base.metadata.create_all` 完成（`init_db.sql` 为离线初始化脚本，新增表/列后需同步重新导出）

#### 2. 前端开发规则

- **UI 框架**：Tailwind CSS v4（**禁止**使用 Element Plus）
- **CSS 入口**：`@import "tailwindcss"`（v4 语法，不用旧版 `@tailwind` directives）
- **HTTP 请求**：`api/http.ts` 封装 Axios，**interceptor 已自动解包 `response.data`**
  - API 文件返回的是**已解包的数据**（即后端 JSON 对象），视图层直接用 `res`，**不要**再用 `res.data`
  - **反面教材**：`.then((res: any) => res.data)` 会导致取到 `undefined`
- **JWT Token**：`jwt-decode` 4.x 命名导出 `import { jwtDecode } from 'jwt-decode'`
- **路由守卫**：`router/index.ts` 的 `beforeEach` 检查 `auth.isLoggedIn`
- **导航栏**：`WorkspaceLayout.vue` 使用 `<Teleport to="body">` 解决 `overflow-hidden` 裁切问题
- **新增页面**：`views/xxx/XxxView.vue` + `router/index.ts` 注册 + `api/xxx.ts`（如需后端接口）

#### 3. 多数据库执行器（db_executor.py）

| 执行器 | 驱动 | 适用数据库 |
|--------|------|-----------|
| `MySQLExecutor` | aiomysql | MySQL, TiDB, OceanBase, StarRocks, Doris |
| `PostgreSQLExecutor` | asyncpg | PostgreSQL, Greenplum, openGauss |
| `MongoDBExecutor` | motor | MongoDB |
| `RedisExecutor` | redis-py | Redis |
| `ClickHouseExecutor` | aiohttp | ClickHouse（HTTP 协议, FORMAT JSONCompact） |
| `DM8Executor` | dmPython | 达梦 DM8（可选依赖） |

#### 4. 安全规则（重要）

- **认证**：所有 API 都需要 JWT Bearer Token（除 `/auth/login` 和 `/api/health`）
- **IDOR 防护**：非 admin 用户操作实例时，必须校验 `instance.created_by == current_user.id`
- **SQL 审批**：高危 SQL（DROP/TRUNCATE/DELETE 全表/ALTER）必须走工单审批
- **自审批防护**：工单审批和权限审批中，禁止 `applicant_id == current_user.id`
- **Redis 危险命令**：`query.py` 中会过滤 FLUSHDB/FLUSHALL/CONFIG/EVAL 等命令
- **SSRF 防护**：`ai_service.py` 中校验 AI 接口 URL，禁止内网地址
- **登录限流**：基于 IP 的 5 次/5 分钟限流，超限锁定 15 分钟
- **密码复杂度**：至少 8 位 + 大小写 + 数字 + 特殊字符
- **错误脱敏**：生产环境隐藏内部错误详情，统一返回 "服务器内部错误"

#### 5. Git 提交规范

- 远程仓库：`git@gitee.com:xftmfbee/dbmanager.git`（main 分支）
- 提交前验证：`python -m py_compile main.py`（后端语法）+ `npm run build`（前端编译）
- 提交格式：`feat:` / `fix:` / `refactor:` / `docs:` + 简要描述

### 常见修改场景

| 场景 | 涉及文件 |
|------|---------|
| 新增 API 端点 | `endpoints/xxx.py` + `router.py` + `schemas/xxx.py` + `services/xxx_service.py` |
| 新增前端页面 | `views/xxx/XxxView.vue` + `router/index.ts` + `api/xxx.ts` |
| 新增数据库表 | `models/xxx.py`（继承 Base）+ `init_db()` 导入；老库补列用 `_ADD_COLUMNS` |
| 新增知识库文档 | `services/knowledge_seed_xxx.py` 加文章列表，登记到 `knowledge_service._article_groups()`；重启自动差量补齐（无需手工 INSERT） |
| 新增脱敏规则 | `schemas/masking.py` + `services/masking_service.py` |
| 新增监控指标 | `services/monitor_service.py` + `schemas/monitor.py` + `endpoints/monitor.py` |
| 新增定时任务 | `services/scheduler_service.py`（APScheduler） |
| 修改连接池参数 | `db/database.py`（create_async_engine 参数） |
| 修改 CORS 域名 | `.env` 中 `BACKEND_CORS_ORIGINS` |
| 修改 AI 接口 | `services/ai_service.py`（URL/并发/超时/SSRF） |
| **新增 AI 工具** | `services/aiops_tools.py` 的 `SPECS`（Agent 与 MCP 自动同步）+ 在 `diagnosis_agent.py` 系统提示里登记 |
| **新增处置动作** | `services/remediation_service.py`（`MANUAL_ONLY` / 风险分级 / 执行分支） |
| **新增巡检项** | `services/inspection_service.py`（指标采集段，勿依赖 LLM） |
| **新增 ChatOps 指令** | `services/chatops_service.py` 的 `_dispatch()` 分支 |
| **调整时序指标** | `services/metrics_exporter.py`（导出）+ `vm_client.py` 的 `TREND_METRICS`（语义映射）+ `MonitorView.vue` 的 `trendMetricGroups`（前端下拉） |
| **新增宿主机指标** | `services/host_metrics.py`（psutil 采集 + `HOST_HELP`）+ `vm_client.py` 语义名 + `rca_service._host_evidence` 阈值 |

---

## 代码规范与约定

### 后端（Python）

| 规范 | 说明 |
|------|------|
| 密码哈希 | `hashlib.pbkdf2_hmac('sha256', ..., 260000)` — **不用** passlib/bcrypt（Python 3.9 不兼容） |
| 密码加密存储 | `core/encryption.py` — Fernet 对称加密，密钥从 `settings.ENCRYPTION_KEY` |
| Pydantic v2 | `Optional[Any]` 替代 `Optional[Union[...]]`，`pattern=` 替代 `regex=` |
| SQLAlchemy 2.0 | 使用 `select()` 替代旧版 `Query`，`async session` |
| 异步 ORM | 对象转 Pydantic 前先 `await db.refresh(obj)` |
| JWT | `python-jose[cryptography]`，Token **必须包含 `sub` 字段**（用户 ID）+ `type` 字段（access/refresh） |
| 日志 | `loguru`，日志目录 `backend/logs/` |
| 依赖版本 | `requirements.txt` 中所有版本已锁定（无 `>=`），pymysql 必须 `<2.0` |

### 前端（TypeScript + Vue 3）

| 规范 | 说明 |
|------|------|
| Tailwind CSS v4 | `@import "tailwindcss"` 替代旧 directives |
| JWT 解码 | `import { jwtDecode } from 'jwt-decode'`（4.x 命名导出） |
| API 层 | ** interceptor 已解包**，视图直接用 `res`，**不要** `res.data` |
| 图标 | `lucide-vue-next` |
| 图表 | `echarts` + `vue-echarts` |
| 编辑器 | `@guolao/vue-monaco-editor` |
| 路由模式 | `createWebHistory()`（HTML5 History） |
| 状态管理 | Pinia（`stores/auth.ts` 为核心） |

### 易混淆字段

| 位置 | 正确字段 | 错误字段 |
|------|---------|---------|
| ORM 模型类 | `DbInstance` | 直接用 `DBInstance` |
| User 模型状态 | `deleted_at`（TIMESTAMP）+ `status`（字符串） | ~~is_deleted~~, ~~is_active~~ |
| User 模型属性 | `is_active`（计算属性，非数据库列） | 数据库中无此列 |

---

## 支持的数据库类型

| 数据库 | 驱动 | 默认端口 | 备注 |
|--------|------|---------|------|
| MySQL | aiomysql | 3306 | 5.7 / 8.0 / 9.0 |
| PostgreSQL | asyncpg | 5432 | |
| MongoDB | motor | 27017 | 副本集 / 分片集群 |
| Redis | redis-py | 6379 | 单机 / 集群 |
| TiDB | aiomysql | 4000 | 复用 MySQL 驱动 |
| OceanBase | aiomysql | 2881 | 复用 MySQL 驱动 |
| openGauss | asyncpg | 5432 | 复用 PG 驱动 |
| ClickHouse | aiohttp | 8123 | HTTP 协议，FORMAT JSONCompact |
| StarRocks | aiomysql | 9030 | 复用 MySQL 驱动 |
| Doris | aiomysql | 9030 | 复用 MySQL 驱动 |
| Greenplum | asyncpg | 5432 | 复用 PG 驱动 |
| 达梦 DM8 | dmPython | 5236 | 可选依赖，未安装返回友好错误 |

---

## 功能模块详解

### 1. 认证与安全

- JWT 认证：HS256 签名，access_token（24h）+ refresh_token（7d）
- Token 吊销：登出递增 `users.token_version`（一次登出全部 access/refresh 失效），Token 哈希写入 `token_revocations`（持久化，重启/多 worker 共享）
- Token Rotation：刷新时旧 refresh_token 写入黑名单立即失效，新 Token 带当前 `token_version`
- 登录限流：5 次/5 分钟，超限锁定 15 分钟（计数落 `login_attempts`，key = IP|用户名）
- API Token 守卫：`dbm_` 前缀 Token 全局受 `enforce_token_scope` 限制（只读 Token 只能 GET 与查询/导出/EXPLAIN，限定实例越界 403，不能管理或签发 Token）
- 密码策略：PBKDF2-SHA256（260000 次迭代），复杂度校验
- 用户角色：`admin`（管理员）/ `user`（普通用户）/ `readonly`（只读）

### 2. 实例管理

路由：`/instances`

- 13 种数据库类型，CRUD + 连接测试 + 元数据加载（Oracle 走 `oracledb` thin 模式，service_name 非 SID）
- 密码 Fernet 加密存储，运行时解密
- 每个实例可设置默认返回记录数限制（默认 200）
- IDOR 防护：非 admin 只能操作自己创建的实例

### 3. SQL 查询编辑器

路由：`/query`

- Monaco Editor（语法高亮 / 智能补全 / 多标签页）
- 高危 SQL 拦截（EXPLAIN 预估影响行数 > 阈值 → 强制走工单）
- SQL 收藏夹（后端持久化 + 侧边栏）
- 查询结果分页 + 导出 CSV/JSON
- Redis 危险命令过滤（FLUSHDB/FLUSHALL/CONFIG/EVAL 等）
- 错误信息脱敏（生产环境隐藏 SQL 详情和数据库错误）

### 4. 数据浏览

路由：`/data-browser`

- 三视图：数据（表格）/ 结构（字段信息）/ 索引
- 行级在线编辑（INSERT / UPDATE / DELETE，主键检测）

### 5. 导入导出

路由：`/import`、`/export`

- CSV / JSON 格式
- 导出：自定义分隔符、编码、字段选择
- 导入：预览前 N 行、列映射
- 导入表名/数据库名正则校验，文件大小 10MB 限制

### 6. SQL 工单审批

路由：`/workflow`

- 高危 SQL 自动识别（DROP / TRUNCATE / DELETE 全表 / ALTER）
- SQL 规范化检测（去注释/大小写），绕过审批防护
- 禁止自审批（applicant_id == current_user.id 拒绝）
- 状态流转：pending → approved → executing → success / failed（执行加固详见 23.6）
- 执行闭环：CAS 抢单 / `sql_hash` 复核 / 实例级租约 / attempt 留痕 / 超时转 `RESULT_UNKNOWN` 人工核对

### 7. 数据脱敏

路由：`/masking`、`/sensitive-data`

- 内置规则：手机号 / 邮箱 / 身份证 / 银行卡 / 自定义正则
- 查询结果自动脱敏
- 敏感数据发现（扫描库中疑似敏感字段）
- ReDoS 防护（嵌套量词检测 + 输入长度限制）

### 8. 监控体系

| 页面 | 路由 | 说明 |
|------|------|------|
| 数据库监控 | `/monitor` | **趋势 Tab**（VictoriaMetrics 1h/24h/7d 曲线）+ 实时进程/会话/慢查询/锁/死锁/MySQL 诊断 |
| 监控大盘 | `/monitor-dashboard` | ECharts 实时 QPS/连接数/缓冲池/锁等待 |
| 实例健康分 | `/health/:id` | 5 维加权评分 + 雷达图 + 扣分原因（实例列表有徽章） |
| 智能诊断 | `/diagnostics` | MySQL 性能一键诊断 + 问题分类建议 |
| 表空间 | `/ops` (Tab) | Top-N 大表/碎片率/优化建议；**增长预测页签**：日快照 → 日增速 → 写满天数；**库表汇总页签**：快照按库+表合并成一张表（可排序/搜索/导出 CSV） |
| 锁分析 | `/ops` (Tab) | InnoDB 锁等待链/死锁检测/KILL 会话 |

#### AIOps 采集链路（2026-11 新增）

```
monitor_service / metrics_exporter  →  GET /metrics?target=N  →  VictoriaMetrics(:8428)
                                                                      ↓ PromQL
                                        trend API / health_score / rule_evaluator / anomaly_detector
```

| 组件 | 位置 | 说明 |
|------|------|------|
| 指标导出器 | `services/metrics_exporter.py` | multi-target 模式，167 个指标按 `services/metrics/specs/` 的规格输出（通用 + 各库专属 + 采集状态 `dbm_up`/`dbm_scrape_duration_seconds`/`dbm_exporter_errors_total` + 同机实例的 `dbm_host_*`）；采集失败只输出 `dbm_up 0` 不抛 500 |
| 宿主机采集 | `services/host_metrics.py` | psutil 采本机，`_HostSampler` 单例带基线算差值；`is_local_host()` 判同机；`HOST_METRICS_ENABLED` 可整层关闭；psutil 缺失静默降级 |
| 采集端点 | `api/v1/endpoints/metrics.py` | `GET /metrics`（**注册在 `main.py`，不走 `/api/v1` 前缀**），IP 白名单 + `METRICS_TOKEN` |
| 时序查询 | `services/vm_client.py` | `TREND_METRICS` 语义名→PromQL 映射（15 个：9 数据库 + 6 宿主机），`RANGE_PRESETS` 1h/24h/7d |
| 趋势 API | `GET /monitor/trend` | VM 不可用时降级空曲线 + `degraded:true` |
| 健康分 | `services/health_score.py` | 连接 25/慢查询 20/锁等待 20/磁盘 20/复制 15，批量查询避免 N+1 |
| 规则评估 | `services/rule_evaluator.py` | 每 30s；`for_seconds` 语义用 `first_hit_at` + `pending` 实现 |
| 基线检测 | `services/anomaly_detector.py` | 每 5min；7d 同时段 μ/σ，EWMA 平滑，>3σ 异常 |
| SLO 错误预算 | `services/slo_service.py` | 每 5min；燃烧率 = 错误率 ÷ 预算率，长/短窗口双确认（1h+5m / 6h+30m / 3d+6h）；状态现算不落库 |
| 案例召回 | `services/case_service.py` | 非定时：`RCAService.analyze()` 末尾按签名召回 Top-3 历史案例，四维加权 Jaccard，异常时静默降级 |
| 自动初诊 | `services/triage_service.py` | 每 30s 扫描「firing 且无初诊」的告警（回看 30min），单轮≤5、并发 2、90s 超时、同实例同指标 10min 冷却；失败不重试但落 error |
| 处置后验证 | `services/verification_service.py` | 每 60s 扫到期验证；动作成功即排期（默认 +5min），回采基线 vs 当前窗口均值判定；VM 失败重试 3 次 |
| 通知 | `services/notify_service.py` | 飞书/企微/钉钉/通用 Webhook，URL 加密存储 |

**VictoriaMetrics 启停**（必需，否则趋势图与告警全空）：
```bash
./scripts/start-vm.sh     # 8428 端口，数据在 .data/victoriametrics
./scripts/stop-vm.sh
```


### 9. 运维管理（OpsLayout）

路由：`/ops`（多 Tab 容器）

| Tab | 说明 |
|-----|------|
| DDL 工具 | 在线 DDL 执行（gh-ost）：任务落 `ops_tasks`；**prod/staging 禁止运维区直连**（必须走工单），发起/取消写审计与变更时间轴 |
| 归档 | 按条件归档历史数据：后台执行 + 任务落 `ops_tasks`；**prod/staging 禁止直连**；`delete_after` 删源数据同样受门禁 |
| Binlog 解析 | MySQL Binlog 实时解析 |
| 主从复制 | 主从状态 + 延迟监控 |
| 表空间 | Top-N 大表 + 碎片率 + 增长预测（写满天数）+ 库表汇总（跨实例合并） |
| 锁分析 | 锁等待链 + 死锁 + KILL |
| 备份 | 备份恢复（独立页面 `/backup`） |
| 诊断 | MySQL 诊断（独立页面 `/diagnostics`） |
| 告警 | 告警中心：事件流（ack/关闭）+ 规则管理 + 通知渠道 |

### 10. 备份恢复

路由：`/backup`

- 手动备份（全库 / 单库）+ 恢复
- 定时备份（Cron + 自动清理）
- 多数据库：MySQL / PG / MongoDB / Redis / ClickHouse / DM8
- 路径遍历防护 + 命令注入防护（全部 `subprocess.run([...])` 列表参数）

### 11. 任务调度

路由：`/scheduler`

- APScheduler 后端驱动
- Cron 表达式定时 SQL 任务
- 执行历史（成功/失败/耗时/影响行数）
- 高危 SQL 拦截（定时任务也需通过审批）

### 12. AI SQL 助手

路由：`/ai-assistant`、`/sql-optimizer`

- 多轮对话生成 SQL
- 支持 Ollama 本地模型 + OpenAI 兼容 API
- SSRF 防护（禁止内网地址，端口白名单）
- 并发控制（Semaphore 限制，默认 5 并发）
- 请求超时（默认 60s）+ 前端 AbortController 90s 超时
- SQL 执行计划可视化 + AI 自动分析（索引建议 / SQL 改写）

### 13. 知识库

路由：`/knowledge`

- 93 篇内置文档：14 种数据库 82 篇 + 分片键设计专题 11 篇
- 14 种数据库分类：每类 4 章（安装部署 / 管理维护 / 常用 SQL / 监控巡查）
- 专题分类「分片键设计」（`db_type=sharding`，排在首位）：8 个行业章节
  选型方法论 / 电商交易 / 金融支付 / 社交与 IM / SaaS 多租户 / 物联网与日志 / 物流与出行 / 反模式与迁移
- 启动时 `init_knowledge_data()` **幂等差量同步**：按 (分类, 章节, 标题) 补缺，不覆盖已有内容；
  多 worker 用 MySQL `GET_LOCK('dbm_kb_seed')` 串行化，避免并发插重复
- 全文搜索（标题/正文/标签/摘要）；RAG 索引按需增量处理新文章（`POST /ai/rag/reindex`）
- 内置文章不可编辑/删除；自定义文章按管理员权限增删改

| 分类 | 文档数 | 说明 |
|------|--------|------|
| 分片键设计（专题） | 11 篇 | 方法论 2、电商 2、金融支付 1、社交与 IM 2、SaaS 1、IoT 与日志 1、物流出行 1、反模式与迁移 1 |
| MySQL | 10 篇 | 5.7/8.0/9.0 安装、MGR、主从 GTID、版本差异、Prometheus |
| PostgreSQL / Greenplum | 8 / 2 篇 | 安装/管理/SQL/监控 + 高可用/复制/插件 |
| MongoDB | 12 篇 | 安装/管理/SQL/监控 + 集群 |
| Redis | 10 篇 | 单机 + Cluster |
| Oracle | 7 篇 | 含 RAC/DataGuard/RMAN/PDB |
| SQL Server | 5 篇 | |
| ClickHouse/TiDB/OceanBase/openGauss/StarRocks/Doris/DM8 | 各 4 篇 | |

### 14. 数据权限（四层）

路由：`/permissions`，判定入口 `services/data_access_policy.py`

| 层 | 存哪 | 语义 | 边界 |
|---|---|---|---|
| 库 / 表 | `user_instance_access.databases` + `table_scope` 键 | 能碰哪些表 | 列级授权下 `SELECT *` 直接拒（无法证明不涉受限列） |
| 列 | `table_scope` 的列清单 | 投影列 **和** `WHERE`/`ORDER BY`/`GROUP BY`/`HAVING`/`ON`/`SET` 右值 | 别名：ORDER BY 可引别名，WHERE 不能（按真实列算） |
| 行 | `row_filter` | 服务端把谓词注入 `WHERE (原条件) AND (过滤)` | 多表 / 派生表 / 同名表子查询 / INSERT 直接拒 |
| 脱敏 | `masking_rules` | 按表 + 列匹配，同名不同表不牵连 | 必须在列判定**之后**；覆盖不全整次失败 |

- `resolve()` 一次查库得到 `DataAccessPolicy`，之后同请求内纯内存判定（原实现查四次）
- 查询 / 导出 / EXPLAIN 三个通道共用同一策略；审计 `detail` 写策略摘要
- `GET /permissions/effective` 一次答完：级别、表列范围、行过滤、待脱敏列、能否写
- 多条授权取**并集**（范围并、行过滤 OR）；任一条对某表不限行则该表不过滤
- 坏配置的方向是反的：`table_scope` 坏 → 收紧成空表；`row_filter` 坏 → 抛错（不返回 `{}`，那等于不过滤）
- 文档：`COLUMN-PERMISSION` / `IMPLICIT-COLUMN` / `ROW-LEVEL-FILTER` / `DATA-ACCESS-POLICY`

### 15. 审计日志

路由：`/audit`

- 所有 SQL 执行记录
- 统计卡片 + 多条件过滤 + 分页

### 16. AI 运维诊断（P2）

路由：`/aiops/diagnosis`

| 能力 | 接口 | 实现 |
|------|------|------|
| 自然语言诊断 | `POST /aiops/diagnose` | `services/diagnosis_agent.py`，最多 6 轮工具调用 |
| 根因分析 | `GET /aiops/rca` | `services/rca_service.py`，窗口 vs 7d 同时段 z-score；第 5 证据源 `_host_evidence` 用绝对水位判宿主瓶颈 |
| 容量预测 | `GET /aiops/capacity/{id}` | `services/capacity_service.py`，日聚合线性回归 |
| 慢 SQL 归因 | `GET /aiops/slow-sql` | `services/slow_query_attribution.py`，performance_schema by digest |
| 变更风险 | `POST /aiops/change-risk` | `services/change_risk_service.py`，DDL 算法判定 + 表体量 + 长事务 |
| 工具体系 | `GET /aiops/tools` | `services/aiops_tools.py`，10 个只读工具，统一供 Agent 与 MCP 使用 |
| SLO 目标 | `GET/PUT /aiops/slo` | `services/slo_service.py`；`instance_id + sli_type` 唯一，PUT 幂等；配额与窗口改仅 admin |
| SLO 状态 | `GET /aiops/slo/{id}/status` | 现算，含 SLI / 预算剩余 / 三档燃烧率 / 预计耗尽小时 |
| 案例召回 | `POST /aiops/cases/match` | `services/case_service.py`；四维加权 Jaccard（指标0.4/告警0.22/库类型0.12/角色0.08/实例0.08/文本0.1），`min_score` 默认 0.45 |
| 案例沉淀 | `POST /aiops/cases`、`POST /aiops/cases/from-rca` | `(instance_id, fingerprint)` 唯一 → 重复沉淀走更新并返回 `created=false`；指纹只含指标/告警/角色，不含叙述文本 |
| 自动初诊 | `GET /aiops/triage`、`POST /aiops/triage/trigger` | `services/triage_service.py`；轮询而非事件钩子，天然覆盖 4 个告警产生点；结论由确定性规则拼装，不依赖 LLM |
| 处置验证 | `GET /aiops/verifications`、`POST /aiops/verifications/{id}/recheck` | `services/verification_service.py`；判定四态 effective/ineffective/worsened/inconclusive；百分比类指标按百分点判定 |

#### 只读工具集（10 个，Agent 与 MCP 共用同一份 SPECS）

```
list_instances        get_instance_health   get_metric_trend     get_active_sessions
get_slow_queries      get_lock_waits        get_table_sizes      get_topology
list_recent_alerts    search_knowledge
```

- 每个工具入口先做 **IDOR 校验**（复用 `user_instance_access`），越权抛 `ToolError` 而非 500
- 结果截断 `AI_TOOL_RESULT_MAX_CHARS=2000`，避免单条吃掉整个上下文
- 结论必须引用工具 evidence；数据不足时输出 `status=partial` 并说明缺什么，**不允许硬编结论**

#### LLM 接入（`services/llm_provider.py`）

- `AI_PROVIDER`：ollama / openai / deepseek / zhipu / qwen / custom，OpenAI 兼容协议统一处理
- `AI_TOOL_MODE`：`native`（function calling）/ `json`（小模型更稳）/ `auto`
- 降级：主 provider 超时即切 `AI_FALLBACK_MODEL` 重试一次
- **qwen3.5 必须关思考链**（`AI_DISABLE_THINKING=True`），实测同 prompt 17s → 5.8s

#### RAG 知识增强（`services/rag_service.py`）

- 不引入向量库：93 篇按 600 字/重叠 80 分块，`bge-m3` 1024 维存 `kb_embeddings.embedding`(JSON)；新增文档后调索引接口增量处理
- 进程内暴力余弦，毫秒级；文档量上万再换 pgvector/Milvus
- 幂等重建：以 `(article_id, chunk_index, model)` 判重
- 接口：`GET /ai/rag/status`、`POST /ai/rag/search`、`POST /ai/rag/reindex`（仅 admin）

### 17. 处置与巡检（P3）

| 页面 | 路由 | 说明 |
|------|------|------|
| 处置中心 | `/aiops/actions` | 建议 → 审批 → 执行 → 审计的状态机 |
| 巡检报告 | `/aiops/inspection` | 每日 9 点定时 + 手动触发，Markdown 落库可下载 |
| SLO 错误预算 | `/aiops/slo` | 每实例每 SLI 的目标、预算剩余、三档燃烧率 |
| 故障案例库 | `/aiops/cases` | 历史故障沉淀与召回，相似度/置信度双指标，诊断页可就地投票 |
| 自动初诊 | `/aiops/triage` | 告警 firing 后自动产出初诊：最可疑项 / 证据计数 / 历史案例 / 建议动作 |
| 处置验证 | `/aiops/verifications` | 处置后回采同一指标，判有效/无效/恶化/无法归因，恶化提示回滚 |
| 指标目录 | `/aiops/metric-catalog` | 「有哪些指标 / 采到了吗 / 对齐云厂商哪一项」的唯一事实来源，灰显即待接入 |

- 状态机：`suggested → pending_approval → approved → executing → succeeded/failed`（+ rejected/skipped）
- 高风险动作（`kill_session` / `custom_sql`）强制走工单审批；低风险（`analyze_table` / `collect_stats`）可直执行但仍落审计
- 执行复用 `db_executor`，不绕过 SQL 审批
- 巡检报告**纯指标部分不依赖 LLM**，模型不可用时仍能出报告

### 18. ChatOps 与 MCP（对外接入）

| 能力 | 位置 | 说明 |
|------|------|------|
| ChatOps 回调 | `POST /chatops/webhook/{platform}` | 飞书/企微/钉钉；`CHATOPS_TOKEN` 校验 + open_id 绑定白名单 |
| 身份绑定 | `/chatops/bindings` | 平台 open_id → 平台用户 |
| MCP Server | `backend/mcp_server.py` | stdio JSON-RPC 2.0，暴露同一份 9 个只读工具 |

ChatOps 指令：`状态` / `告警` / `诊断 <实例>` / `查 <只读SQL>`。默认 `CHATOPS_ENABLED=False`。

MCP 对接（Claude Desktop / Cursor）：
```json
{
  "mcpServers": {
    "dbmanager": {
      "command": "/abs/path/dbmanager/backend/venv/bin/python",
      "args": ["/abs/path/dbmanager/backend/mcp_server.py"],
      "env": {"MCP_USERNAME": "admin"}
    }
  }
}
```

---

### 19. 环境分级 · 多级审批 · SSO · API Token

路由：`/approval` `/sso` `/users/tokens`，实例字段 `db_instances.env`

| 能力 | 要点 |
|---|---|
| 环境分级 | `env ∈ prod/staging/dev/test`；`prod` 的写操作必须走工单（`require_workflow`），未知环境按 prod 处理 |
| 多级审批 | 按环境 + 权限级别算级数（1/2/3 级），支持会签；模板存 `approval_templates` |
| 计划快照 | 审批通过时把「要执行的 SQL / 参数」整体快照进工单，防「批的和跑的不一样」 |
| SSO | LDAP / OIDC，`sso_providers` 存加密凭据；组 → 角色映射，`external_id` 复用账号；OIDC 走 state+Cookie 绑定 + 一次性 `login_code` 换取 Token（`POST /sso/oidc/exchange`），redirect 仅允许站内相对路径或 `SSO_ALLOWED_REDIRECT_ORIGINS` |
| API Token | `api_tokens` 存哈希，可限库与有效期；撤销即失效；独立短会话认证，由 `core/token_guard.py::enforce_token_scope` 全局兜底（不能管 Token、只读 Token 仅允许 GET 与 `/query/execute\|explain\|export`、限定实例越界 403），且 Token 不能签发新 Token |
| 会话吊销 | 登出递增 `users.token_version`（JWT 带 `ver`），一次登出使该用户全部 access/refresh 失效；已吊销 Token 哈希落 `token_revocations` 表（重启不丢） |
| 登录限流 | 失败计数落 `login_attempts` 表（key = IP\|用户名，原子累加；5 次/5 分钟锁 15 分钟）；客户端 IP 仅在 `TRUST_PROXY_HEADERS` 且直连对端命中 `TRUSTED_PROXIES` 时取 XFF |
| 审计补齐 | 审批、权限变更、Token 签发与撤销全部落 `audit_logs` |

文档：`ACCESS-CONTROL-2026-12-01.md`。已知缺口：OIDC 未对接真实 IdP 联调、无 MFA、无变更窗口。

### 20. 表结构对比与数据字典

路由：`/schema/diff` `/schema/dictionary`，前端 `/schema-diff` `/data-dictionary`

| 能力 | 要点 |
|---|---|
| 快照 | 源 / 目标各自采集表、列、索引，归一化成统一结构（跨库类型映射） |
| 差异分级 | 兼容（可直接执行）/ 需人工（可能要锁表）/ 破坏性（丢列丢数据） |
| DDL 生成 | 目标端方言，PK 与索引一并生成 |
| 数据字典 | 全库表/列/索引/注释，导出 Markdown 或 CSV |

坑：Doris/StarRocks 内存紧张时 `information_schema.TABLES` 抛 `MEM_ALLOC_FAILED`，需 SHOW 降级并显式声明缺失维度。

### 21. SQL 审核规则

路由：`/sql-rules`，前端 `/sql-rules`

- **语句分类留在代码**（`classify()`），**处置动作全交规则表**（`sql_audit_rules`）
- 动作：`allow` / `warn` / `reject` / `require_workflow`，命中多条时**取最严**
- 因「取最严」，必须用 `applies_to_type` 限定作用对象，否则一条 SELECT 规则会误伤 DDL
- 正则类规则防 ReDoS（长度上限 + 超时）

文档：`SQL-RULE-2026-11-28.md`。

### 22. 切换编排

路由：`/switchover`，前端 `/switchover`，表 `switchover_tasks`

| 库 | 动作 | 关键点 |
|---|---|---|
| MySQL 主从 | `switchover` | 先校验延迟与 GTID 位点，再降主 → 等 relay 追平 → 提升 → 重定向 |
| MGR | `primary transfer` | 用 `group_replication_set_as_primary`，不手工改 `read_only` |
| Oracle DG | `switchover` | 校验 `v$dataguard_stats` 传输/应用延迟 |

- 前置校验不过直接拒，不进入执行态；每步留痕，失败保留「回滚门禁」信息
- 方向（谁升谁降）由位点决定，不按用户输入猜

文档：`SWITCHOVER-2026-11-30.md`。

### 23. 变更时间轴与实例拓扑

| 能力 | 路由 | 要点 |
|---|---|---|
| 变更时间轴 | `/changes` | 记录 DDL / 切换 / 备份 / 配置变更；RCA 的**事实源**（「故障前 30 分钟改了什么」） |
| 实例拓扑 | `/topology` | 轻量 CMDB，边类型 = 主从 / 集群 / 依赖；用于告警收敛（子节点告警合并到根） |

拓扑注意：父节点要按实例 ID 而非坐标推断，否则风暴合并会把集群根算错实例。

#### 23.1 变更 × 告警同轴（`include_alerts`）

`GET /changes?include_alerts=true` 额外返回同窗口告警（`alerts`，上限 500 条），
并给每条变更算 `related_alert_count` / `related_alerts`。时间轴页把两类事件按时间合并渲染：
变更圆点、告警菱形，级别决定告警颜色。

| 项 | 做法 | 为什么 |
|---|---|---|
| 方向 | 只往后看：`occurred_at <= fired_at <= occurred_at + 30min` | 变更**之前**的告警常常正是「这块出事了，才去改配置」的证据；算成诱因等于把因果讲反 |
| 范围 | 同 `instance_id`；平台级变更（`instance_id` 为空）不关联 | 归不到实例，硬猜一个就是编故事 |
| 计数 | `related_alert_count` 是全部命中数，`related_alerts` 只留最近 2 条 | 卡片放得下，也够判断「是不是同一件事」 |
| 口径 | 文案写「其后 30 分钟 N 条告警」，不写「由此导致」 | 时间相邻不等于因果，页面只提供事实，不替人下结论 |
| 降级 | 超 500 条截断并置 `alerts_truncated`，页面显式提示 | 截断还装作完整，等于让「关联数偏小」看不出来 |
| 空变更 | 只有告警时时间轴顶部直接说「这段时间没有任何变更记录」 | 否则 0 条变更 + 6 条告警会被读成「没人动过东西」，恰恰相反 |

实现：`services/change_service.attach_related_alerts()` 是纯函数，用例在
`tests/changes_timeline_regression.py`（25 项，含窗口端点、乱序摘要、naive/aware 混比）。

#### 23.2 告警质量看板（时延 / 误报率 / 阈值回灌）

路由：`/ops` → 告警管理 → 「质量看板」页签；接口 `GET /alerts/quality`、
`POST /alerts/events/{id}/feedback`

判「告警好不好」这件事，每个数字都能算错而不报错，所以口径写死：

| 项 | 做法 | 为什么 |
|---|---|---|
| 检出时延 | `fired_at - first_hit_at`，**剔除 0 秒样本**单独计数 | `for_seconds=0` 的事件两者同刻，混进分母会让 MTTD 完美等于 0，看起来「实时检出」 |
| 确认时延 | `acked_at - fired_at`，`acked_at >= resolved_at` 的补点确认单独计数 | 先自愈再有人点确认，算进响应速度就是虚高 |
| 恢复时延 | `resolved_at - fired_at`，只认 `status=resolved` | 挂在那没关的事件没有「恢复」可言 |
| 统计量 | P50 + P90，均值一并返回但不据此下结论 | 一个卡了 3 天的事件能把均值从 5 分钟拉到 40 分钟，中位数不会 |
| 负时间差 | 丢弃并计入 `invalid_timestamp_samples` | 取绝对值会让统计漂亮，但掩盖写入侧时钟/顺序问题 |
| 误报率 | 分母 = **已判定数**（`false_positive IS NOT NULL`），未判定单列 | 拿总数当分母，没人看的告警会显得「全判准了」 |
| 三态字段 | `NULL` 未判定 / `True` 误报 / `False` 真实 | 给 `DEFAULT 0` 会让历史事件瞬间全变「已判定且真实」 |
| 阈值建议 | `gt` 取误报值 `max × 1.05`、`lt` 取 `min × 0.95`，且只往放宽方向；样本 < 3 不出建议 | 误报值本来必然越过阈值，所以锚点只能是「越过的幅度」；3 条样本的 P95 是噪声不是结论 |
| 权限 | 非 admin 收敛 `get_accessible_instance_ids`；无权限 → 空看板 | 统计数字本身就是越权面（别实例有几条告警也是信息） |

**边界（页面「口径说明」里照实写）**：检出时延不等于教科书 MTTD —— 它从「指标被看到越界」
算起，相对故障真实发生还有 0~45s 的固定盲区（采样 15s + 评估周期 30s）。要精确 MTTD
必须有业务侧故障时间戳，当前不覆盖。

阈值建议只是建议：应用走 `PUT /alerts/rules/{id}` 的人工动作，不自动改规则 ——
自动调阈值等于让系统自己决定什么算故障。

用例：`tests/alert_quality_regression.py`（64 项，含分位插值、立即触发剔除、负时间差、
误报率分母、阈值方向、规则删除后的降级、真库阈值建议链路）。

#### 23.3 维护窗口静默（不丢数据、不撒谎、窗口后补发）

路由：`/ops` → 告警管理 → 「维护窗口」页签；接口 `GET/POST/PUT/DELETE
/alerts/maintenance-windows`、`POST /{id}/end`、`GET /active`（顶部横幅）。

静默的实现位置是**评估链路**，不是通知层：`rule_evaluator` / `anomaly_detector`
每轮先加载一次窗口快照，事件照常落库（`status=firing`），只是不发通知。
放通知层做「先发再吞」等于每条告警都真发了一次，事后没法解释「为什么没人知道」。

| 项 | 做法 | 为什么 |
|---|---|---|
| 事件落库 | 静默事件照常建，置 `silenced=True` + `silence_window_id` + `silence_reason`（窗口名快照） | 「静默期间发生了什么」本身是最常被追问的问题；删掉证据等于让维护窗口变成黑洞。窗口删除后 `silence_window_id` 被 `SET NULL`，但 `silence_reason` 仍在 |
| 通知 | `silenced` 时不推送，`notified` 保持 `False` | `notified` 复用来表示「已补发」，避免再加一个只有一种取值的字段 |
| 补发 | `dispatch_backlogged()`：窗口结束后对仍 `firing` 且 `silenced & !notified` 的事件补发一次 | 静默期内真炸了的故障，不该随着窗口一起「消失」 |
| 重复窗口 | `recurrence=none/daily/weekly` + `recur_weekday` + `recur_until`；**禁止跨零点** | 跨零点的「每天 23:00-01:00」要么算两天要么算一天，两种解释都能把人坑死，直接拒绝并让用户拆成两个窗口 |
| 匹配优先级 | 实例 ⊂ > 指标 ⊂ > 级别 ⊂；同具体度取**最早结束**的 | 越具体的窗口越像「这个人正在做这件事」；同级并列时先结束的说明更紧急 |
| 提前结束 | 单次窗口收 `end_at` 到当前整秒；重复窗口**停用**（`enabled=False`），不改时长 | 重复窗口的时长由 `start_at/end_at` 差值定义，改 `end_at` 会把所有未来场次一起改短 —— 那是另一个操作 |
| 全实例窗口 | 仅 admin 可建；非 admin 列表**可见**但不可管 | 普通用户正被这个窗口影响，藏起来只会让他以为「告警坏了」 |
| 风暴合并 | 父事件判定静默；子事件全静默时父事件也不推 | 否则「合并成 1 条」正好绕过了静默，静默期反而必推 1 条 |
| 指标校验 | 创建/修改时校验 `metrics` 必须命中 `TREND_METRICS` | 指标名写错不会报错，只会让窗口「看起来配了但什么都没压住」 |

用例：`tests/maintenance_window_regression.py`（79 项，含端点边界 `end_at` 当刻是否命中、
每日/每周展开、跨零点拒绝、级别过滤、最具体优先、并列取早结束、权限收敛、
补发只发一次、resolved 不补发、风暴父事件静默）。

#### 23.4 值班排班与多级升级

路由：`/ops` → 告警管理 → 「值班升级」页签；接口 `GET/POST/PUT/DELETE
/alerts/oncall/schedules`、`/overrides`、`/policies`，`GET /alerts/oncall/current`，
`GET /alerts/events/{id}/escalations`、`POST /alerts/events/{id}/escalate`。

排班用 `members`（有序数组）+ `rotation` + `anchor_at` 表达，不预生成班次表：**排班是规则，
班次是规则的求值结果**，落表就必然要处理「改了规则旧班次怎么办」。

| 项 | 做法 | 为什么 |
|---|---|---|
| 轮转求值 | `rotation_index = floor((now - anchor_at) / 周期)`，`slot = index % len(members)` | 纯函数，任意时刻都能算，不依赖有没有跑过定时任务 |
| anchor 未到 | `anchor_at > now` 返回 `None`（无人在班）而非回退到第 0 人 | 回退等于凭空宣布「未来的值班表已经生效」 |
| 顶班 | `OncallOverride` 按 `[start_at, end_at)` 命中即覆盖轮转结果 | 请假/换班的真实频率远高于改排班表，改表会让历史无法复盘 |
| 实例专属 | `instance_ids` 非空的排班优先于全局排班 | 「谁最懂这套库」比「谁这周轮值」更能决定叫醒谁 |
| 升级时钟 | 按 `started_at` 的**绝对时刻**算应处级别，不是按「扫描时发现该升级了」 | 进程重启/机器休眠后按增量推进会导致级别永久落后，恢复瞬间连发 |
| 停机跨级 | 只发**最新一级**，中间各级记 `missed` 日志（不补发） | 停 40 分钟后补发 4 条「该升级了」是噪音，人只需要知道「现在到第几级」 |
| 重复打扰 | 同一目标（`_last_target_label` 记录上次解析结果）不重发，标 `duplicate_target` | 渠道发失败不代表该换人 —— 靠升级解决渠道问题只会把同一条消息发给更多人 |
| 停止条件 | ack → `stopped_ack`；resolve → `stopped_resolved`；静默 → `stopped_silenced` | 告警已经有人接管，继续升级就是在惩罚先响应的人 |
| 静默 × 升级 | 静默事件不升级；补发时重置 `escalation_started_at` 重新起算 | 否则窗口结束时第一秒就把整条升级链一次走完 |
| 策略缺失 | `attach` 时策略已被删除 → 清空 `escalation_policy_id` + 标 `policy_unavailable` | 留悬空外键会让扫描器每 30s 抛一次，且没人知道为什么这条告警不升级 |
| 延迟校验 | 步骤 `delay_seconds` 必须**严格递增** | 相等会在同一轮里被判成「同时到点」，直接跳级 |
| 权限 | 排班/顶班/策略写操作限 admin；读（含当前值班人）对全员开放 | 「今天谁值班」是全员都要查的信息，不是管理动作 |
| 覆盖范围 | 升级只挂在**阈值规则**上（`alert_rules.escalation_policy_id`）；基线异常 `rule_id=None`，不升级 | 基线异常是「趋势偏离」而非「越红线」，且当前本就不走通知；给它配升级会先暴露「发了才想起没配渠道」 |

升级尝试逐次落 `alert_escalation_logs`（`outcome` = `sent` / `no_channel` / `send_failed` /
`duplicate_target` / `unresolved_target` / `missed`），`notified_channels` 与 `target_label`
一并快照 —— 「当时到底发给了谁」不能靠事后重算。

用例：`tests/oncall_escalation_regression.py`（73 项，含轮转边界、顶班优先、anchor 未到、
实例专属优先、绝对时刻与 missed、真库三级升级链路、权限收敛）。

#### 23.5 处置剧本（Playbook 多步编排）

路由：`/ops` → 告警管理 → 「剧本编排」页签；事件行「剧本」按钮带 `event_id` 跳转并预填。
接口 `GET /playbooks`、`POST/PUT/DELETE /playbooks/{id}`、`GET /playbooks/step-types`、
`POST /playbooks/validate`、`POST /playbooks/{id}/dry-run`、`POST /playbooks/{id}/runs`、
`GET /playbooks/runs`、`GET /playbooks/runs/{id}`、`POST /playbooks/runs/{id}/resume|cancel`、
`GET /playbooks/by-event/{event_id}/runs`。

**剧本是模板，运行是实例**：`playbooks.steps` 存定义（JSON），`playbook_runs` 只存状态机
（`status` / `current_step` / `next_due_at` / `context`），`playbook_step_runs` 逐步留痕。
`create_run` 把步骤定义**快照**写进 `run.context["_steps"]`，`_steps_of()` 优先读快照、
旧数据才回落读当前定义 —— **同一条 run 不会中途换脚本**，否则「第 3 步突然变成另一个动作」
的现场无法复盘，干跑看到的与实际执行的也不是同一份东西。快照键以下划线开头，
`serialize_run` 会过滤掉，不下发前端。副作用是剧本删除后已在跑的 run 仍能跑完（有快照即可）。

步骤类型全部复用既有能力，不新写执行器：

| 步骤 | 复用 | 要点 |
|---|---|---|
| `diagnose` | `TriageService.trigger` | 必须有 `event_id`；产出 `report_id` 写进 run.context 供后续步骤取 |
| `remediate` | `RemediationService.create_from_report` + `submit` | 从诊断报告取第 `action_index` 条建议（0~2）；`auto_submit=false` 只生成待审批动作 |
| `wait` | 无（纯计时） | 1~3600 秒；到期由定时器续跑 |
| `verify` | `VerificationService` | `wait_for_execution=true` 时先等动作执行完；`max_wait_minutes` 1~1440 |
| `notify` | `notify_service.notify_event` | 至少一个渠道 |

关键取舍：

| 项 | 做法 | 为什么 |
|---|---|---|
| 触发方式 | **只允许从事件手动触发**，不做自动触发 | 自动跑处置动作需要前置校验与熔断，当前没有；先把「人工确认后可复用」这条路走通 |
| 等待型步骤 | 立刻返回 `waiting` + `next_due_at`，由 10s 定时器续跑 | `await asyncio.sleep()` 会占住事件循环，且进程重启后进度直接丢 |
| 审批不绕过 | `remediate` 走 `submit` 进审批流，剧本没有「跳过审批」开关 | 剧本是省手工，不是省管控；否则它就成了绕过风险的快捷方式 |
| 失败策略 | `stop`（默认）/ `continue` / `abort` 三态 | `continue` 用于「这步失败不影响后面的验证」；`abort` 用「已经确定方向错了，后面的别跑」 |
| `abort` 语义 | 除改 run 状态外，**必须把后续步骤标 `skipped`** | 只改 run 状态时页面剩下的步骤一直显示「待执行」，看起来像还会自己跑下去 |
| `continue` 跑到最后 | run 标 `succeeded`，`error` 清空；失败事实留在那一步的 `step_runs` | run 的状态只回答「有没有被拦住」，不回答「有几处瑕疵」；否则「成功但有告警」的状态无处可读 |
| 上下文缺失 | 无 `report_id` 就执行 `remediate` → 抛 `PlaybookError`，按该步 `on_fail` 处理 | 「静默降级成随便挑一条建议」比直接失败危险得多 |
| 步骤上限 | 20 步；`validate_steps` **整组**校验而非逐行 | 步骤有顺序依赖（先诊断才有报告可处置），允许半截非法组合入库等于把错误推迟到执行时 |
| 步骤快照 | 启动时把 steps 存进 `run.context["_steps"]`，`_steps_of` 优先读它 | 剧本运行中被编辑，在跑的 run 若读新定义会「中途换脚本」，现场无法复盘，且与干跑看到的不一致 |
| 自环防御 | `advance` 内 `guard > MAX_STEPS + 2` 即中止并标 `failed` | 状态机写错时不能把定时器转死 |
| 干跑 | `dry-run` 列出每步将做什么、涉及实例、风险级别，不真正执行 | 高危剧本先让人看一眼再按下去 |

运行状态 `pending/running/waiting/succeeded/failed/aborted/cancelled`；
步骤状态 `pending/running/waiting/done/failed/skipped`。`resume` 只能对 `waiting` 用
（人工确认型暂停），`cancel` 对 `pending/running/waiting` 可用，未执行的步骤标 `skipped`。

用例：`tests/playbook_regression.py`（48 项，含步骤校验边界、等待续跑、三种失败策略、
上下文缺失、干跑、权限收敛、真库端到端）。

#### 23.6 工单执行加固 + 多 worker 调度选主

对应 `docs/WORKFLOW-HARDENING-CHANGE-2026-12-18.md` 的 4.1 / 4.2 / 4.4（4.3 审核快照见 23.8）。
接口：`POST /workflow/{id}/execute`（新增 409：执行中 / 哈希不一致 / 实例被占）、
`POST /workflow/{id}/reconcile`（仅 `RESULT_UNKNOWN`）、`GET /workflow/{id}` 增 `sql_hash` 与最近 10 条 `attempts`。

| 项 | 做法 | 为什么 |
|---|---|---|
| 抢单 | `UPDATE sql_workflows SET status='EXECUTING' WHERE id=? AND status='APPROVED'`，`rowcount != 1` → 409 | 原先「读状态 → 改状态」两次执行可同时通过，双击/重试就双跑 |
| 内容指纹 | `sql_hash = sha256(sql \x00 instance_id \x00 database_name)` 建单时落库、执行前复核；不一致直接 `FAILED` + 409 | 审批人批的 SQL 与真正跑的 SQL 必须是同一份；老工单 NULL 不校验也不补造 |
| 实例租约 | `instance_execution_leases`（`instance_id` 主键一行）+ 单条 `INSERT ... ON DUPLICATE KEY UPDATE` 原子抢占；TTL 30min + 60s 心跳续租；终态按 token 释放 | 同实例两张已批准工单并发跑 DDL 会互相锁表；先 INSERT IGNORE 再 UPDATE 在并发下会 S→X 死锁（1213） |
| 租约被占 | 状态回退 `APPROVED`，409 带占用工单号/到期时间；未执行任何 SQL | 租约失败发生在执行前，不能让工单卡在 EXECUTING |
| attempt | 调执行器**之前**落 `workflow_execution_attempts(outcome=running)` 并 commit | 进程被杀时 DB 里必须已有「这次开始了」的记录，否则只能看到 EXECUTING，分不清跑没跑 |
| 未知态 | 60s 扫描器：running attempt 超过 `EXECUTION_STALE_SECONDS` → attempt `result_unknown` + 工单 `RESULT_UNKNOWN`；**保留租约**、不自动重试 | 未知态只回答「不知道」；自动重放 SQL 可能造成双写 |
| 人工对账 | `POST /reconcile {outcome, note}`：仅执行人或 admin、说明必填、仅 `RESULT_UNKNOWN`；确认后释放租约 + 写审计；同结论重复调用幂等，不同结论 409 | 核对只改结论标签，不执行 SQL；结果串带「人工核对：」标记供幂等识别 |
| 协议族分发 | `workflow_executor_for(db_type)`：MySQL 系 6 种走 `MySQLExecutor`，PG 系（postgresql/postgres/opengauss/greenplum）走对应 PG 执行器；其余库显式 400「暂未开放工单自动执行」+ 留 failed attempt | 原先一律丢给 MySQLExecutor，报的是协议怪错；PG 族无 binlog 等价物，DML 回滚预案标 unavailable，DDL 仍走结构快照反向 |
| 处置收口 | `remediation_service` 的 `SQL_ACTIONS` 不再直接 `_exec_sql` 改状态，改调 `WorkflowService.execute_workflow(record_change=False)`；已 SUCCESS 的工单不再重跑 | 否则 CAS/哈希/租约/attempt 可被「AI 处置动作」整条绕过 |
| 多 worker 选主 | `scheduler_leases` + `LeaderGuard`：lifespan 只在抢到租约的 worker 启动调度器/评估/升级/剧本/巡检/表空间/工单超时扫描；follower 每 15s 重试；Dockerfile 与 `start_prod.sh` 默认 `--workers 1` | 原来每个 worker 各启一套后台任务 → 告警评估 N 次、升级推进 N 次、同事件通知 N 次；进程内 `max_instances` 只在单进程内有效 |

配置：`EXECUTION_STALE_SECONDS=900` / `EXECUTION_LEASE_TTL_SECONDS=1800` /
`EXECUTION_LEASE_HEARTBEAT_SECONDS=60` / `EXECUTION_WATCHDOG_INTERVAL_SECONDS=60` /
`LEADER_LEASE_TTL_SECONDS=60` / `LEADER_RENEW_SECONDS=15`（`LEADER_ELECTION_ENABLED=false` 时退回每 worker 启动）。

用例：`tests/workflow_hardening_regression.py`（233 项：指纹 / 建单落 hash / 正常链路 / 并发单跑 /
哈希不一致 / 租约被占回退·过期抢占·并发唯一 / 非 MySQL 拒绝 / 超时扫描与对账权限·幂等 /
老单 NULL / 处置收口 / 选主与 leader 退出后接管 / 回滚解析与真库 DDL·DML 回滚端到端（见 23.7） /
审核快照纯函数·摘要·截断·真库落库·老单不补造·语句上限（见 23.8））。

#### 23.7 回滚单：反向 SQL 留证 + 回滚也走审批

对应变更单 4.2。接口：`POST /workflow/{id}/rollback`（201 生成回滚工单）、
`GET /workflow/{id}` 增 `kind / parent_id / rollback_workflow_id / rollback_override / rollback_plan`。
新表 `workflow_rollback_plans`（一张原单一份预案），`sql_workflows` 加 4 列
（`kind/parent_id/rollback_workflow_id/rollback_override`）。

| 项 | 做法 | 为什么 |
|---|---|---|
| 何时采集 | 执行前 `capture_before` 采证据，成功后 `build_plan` 生成反向 SQL，随终态同一事务落 `workflow_rollback_plans`；失败/异常只写 `unavailable` + `reason`，**不阻断主执行** | 证据必须在 SQL 跑之前拿；预案生成抛异常不能把已成功的执行改判 FAILED |
| DDL | 执行前后各采一次结构快照，`schema_diff.compare_snapshots(source=前, target=后)` 生成「把结构改回去」的 DDL（复用结构对比引擎，不另写 diff） | 反向 ALTER / CREATE\|DROP INDEX 同一口径生成；排序沿用「先删索引 → 改列 → 加列 → 加索引」 |
| DDL 拒绝面 | `DROP TABLE` / `TRUNCATE` / `RENAME`（含 `ALTER ... RENAME`）、DDL+DML 混合、跨库引用 → `unavailable` + 原因；`CREATE TABLE` 反向是 `DROP TABLE`，带警示 | 删数据不可逆；重命名的反向不是重建表（重建会丢行）；混合脚本无法保证一致 |
| DML | 要求 ROW 格式 + `binlog_row_image=FULL` + 目标表有主键：执行前记 binlog 位点，执行后按 (file,pos) 区间回读行事件，**逆序**生成反向语句（INSERT→DELETE、UPDATE 用 before 镜像、DELETE→INSERT）；生成列不进 SET/INSERT；无主键 / 非 FULL / 位点未变 / 事件为空 → `unavailable` | 拿不到整行镜像就还原不了旧值；主键定位 + `LIMIT 1` 防误伤；未记录 binlog 时不能假装能回滚 |
| 行事件与影响行数不一致 | 不拒，把「事件数 N ≠ 影响行数 M」写进 `evidence.warnings` | 区间内其他会话写同一张表会混进来，让人看到再决定 |
| 回滚工单 | 原单必须 `SUCCESS` 且预案 `available`、无在途回滚单（PENDING/APPROVED/EXECUTING）；新单 `kind=rollback / parent_id=原单`，`sql_hash` 重新计算，照常 `evaluate_rules` + `build_approval_plan`（env 取原单） | 回滚不是「撤销接口」，而是另一张走完审批链的工单；哈希复核与实例租约照样生效 |
| 规则 block | 回滚语句被判 `block` 时不拒绝：标 `rollback_override=true`，风险级至少 HIGH，靠审批兜底 | 回滚语句常是 `DROP INDEX` 这类会被拦的语句；事故恢复优先但必须让人看见 |
| 消费 | 回滚单执行成功：原单 `ROLLED_BACK` + `rollback_workflow_id`，预案 `consumed` + `consumed_by_workflow_id`；执行前再校验原单仍 `SUCCESS`；回滚单自身不再生成预案 | 防止两张在途回滚单各跑一次把原变更反转两遍；避免预案无限递归 |
| 上限 | `ROLLBACK_MAX_STATEMENTS=500` 超过即不可用；`evidence` 落 TEXT，超长时丢掉结构原文只留告警 | 一次大 UPDATE 能生成上万条语句，撑爆审批页与规则评估 |

配置：`ROLLBACK_MAX_STATEMENTS=500`。用例：`tests/workflow_hardening_regression.py` L 组
（解析口径 / 反向语句逆序·转义·排除生成列 / 真库 DDL 与 DML 端到端 / 回滚单 409 面 / block override）。

#### 23.8 审核证据快照（对应变更单 4.3）

`sql_workflows.review_snapshot`（TEXT NULL）建单时落库，`GET /workflow/{id}` 返回 `review_snapshot`
（**列表接口故意不返回**：命中明细可能几百条，列表页会被拖大；前端打开详情时补拉完整详情）。

| 项 | 做法 | 为什么 |
|---|---|---|
| 快照内容 | `version / evaluated_at / db_type / instance_id / ruleset_digest / rules_count / action / risk_level / statement_count / fallback_used / hit_total / hits_truncated / hits[]` | 回答「这一单当时按什么规则、判成什么、命中哪几条」，不用回查历史规则表 |
| `ruleset_digest` | 对**本次生效的整张规则集**（code/severity/action/statement_type/scope/applies_to_type/match_type/正则/priority）排序后 sha256，带 `sha256:` 前缀 | 只哈希命中规则的话，新增一条会命中但这次没命中的规则摘要不变，事后无法证明当时规则集不同；排序后与规则读取顺序无关 |
| 截断 | `hits` 最多 `REVIEW_SNAPSHOT_MAX_HITS=200` 条，超出 `hits_truncated=true` 并保留 `hit_total`；单字段截 500 字符；**不存 SQL 原文**（已在 `sql_content`） | 截断只省空间，**不得改变 `risk_level` / `action`**（两值来自完整评估）；截图式的「截后重算」会让高危单看起来温和 |
| 语句上限 | 建单与回滚单都先数语句，`> SQL_MAX_STATEMENTS=1000` → 400，并说明上限；不落库 | 上万条语句的脚本会把评估和快照一起拖垮；超限拒绝在最入口 |
| 失败方向 | 快照生成/序列化异常只记 warning，**不阻断建单**；但测试钉住正常路径必须落库 | 不能因为一份留痕把合法变更挡在系统外 |
| 老工单 | `review_snapshot` NULL = 无留痕，**不补造**；执行成功也不补 | 当年用的哪套规则已还原不了，补出来的快照比没有更危险；前端按 `created_at` 区分「2026-12-18 前创建」与「未经评估/生成失败」 |
| 回滚单 | 照样落快照，记录的是**原始规则判定**；`risk` 因 block 被上提到 HIGH 的写在 `rollback_override`，两者不混 | 审计要看规则本来的结论，与特例上提分开才解释得清 |

配置：`REVIEW_SNAPSHOT_MAX_HITS=200` / `SQL_MAX_STATEMENTS=1000`。
用例：`tests/workflow_hardening_regression.py` M 组（快照结构 / 摘要稳定与变更敏感 / 截断不改结论 / 真库落库与详情返回 / 列表不含 / 老单不补造 / 超限 400 与边界值 / 回滚单快照）。

### 24. 巡检专项（Doris / StarRocks / MGR）

| 对象 | 采集口径 | 坑 |
|---|---|---|
| Doris / StarRocks | `SHOW PROC '/statistic'`、`SHOW BACKENDS`、FE 配置 | 尾部有 `DbId='Total'` 汇总行，无条件求和会**翻倍**；`TotalCapacity=0` 的 BE 不能参与倾斜比较 |
| MGR | `replication_group_members` + 性能库 | 普通 MySQL 查该视图返 0 行；游离 MGR 节点返 1 行全 NULL —— 用这个区分「不是 MGR」和「MGR 但脱组」 |

文档：`PATROL-DORIS-SR-2026-11-28.md`、`PATROL-MGR-2026-11-29.md`。

### 25. 容量预测（表空间增长）

路由：`/ops` → 表空间 → 「增长预测」页签；接口 `GET /tablespace/trend`

| 项 | 做法 | 为什么 |
|---|---|---|
| 历史来源 | `tablespace_snapshots` 日快照（唯一键 实例+库+表+日期） | 表级占用是「每表一个标签」的维度，进 VictoriaMetrics 会让序列基数按表数膨胀 |
| 采样 | 分析页自动记 + `POST /tablespace/snapshot` + 每日 03:30 后台任务 | 只在打开页面时采样，没人看的库永远「样本不足」 |
| 斜率 | 最小二乘（bytes/天） | 首尾相减只看两个端点，最后一次批量导入就能把斜率拉翻倍 |
| 写满天数 | `磁盘余量 / 日增速` | 表没有上限，写满的是盘；余量 = `used/(pct/100) - used`，不用 `1-pct` 反推（TB 级盘上两位小数误差会被放大成几十 GB） |
| 分档 | ≤7 / ≤30 / ≤90 天 → critical / warning / notice | 与告警阈值同构 |

三条不变量（都写进了回归用例）：**采样缺失不插值**、**样本不足（<3 个日期或跨度 <2 天）不预测**、
**拿不到磁盘余量只报增速不给天数**。`days_to_full` 的分母是整盘，多实例共用一块盘时不可相加。

文档：`docs/CAPACITY-FORECAST-2026-12-01.md`。

#### 25.1 库表汇总（快照按「库 + 表」合并）

路由：`/ops` → 表空间 → 「库表汇总」页签；接口 `GET /tablespace/summary`

| 项 | 做法 | 为什么 |
|---|---|---|
| 取数 | `row_number() over (partition by 实例,库,表 order by 日期 desc)` 取每实例最新一条 | 用 `captured_on = max(...)` 会把「昨天采过、今天没采」的实例整批丢掉 —— 汇总里凭空少一个库，看起来只是「表变少了」 |
| 合并 | 按 (库, 表) **相加**，同时输出 `instance_count` / `duplicate_tables` | 主从/镜像环境同一张表有两份快照，合并必然重复计入；标出来比藏起来好 |
| 兜底 | `total_bytes` 缺失才回退 `data + index`；`total = 0` 视为真空表 | 有 total 但为 0 是真的空表，回退填空会把「空表」和「没采到」混成一件事 |
| 权限 | 管理员可跨库；普通用户必须指定 `database`，实例范围收敛到 `get_accessible_instance_ids` | 跨实例汇总等于跨实例读数据，汇总行本身就是越权面 |
| 交互 | 前端按列排序（复制后排序，不改原数组）、库级小计可点选筛明细、CSV 带 BOM | 166 行要能直接拿去开会；原地排序会让「在已排序结果上再排」看起来像丢行 |

合并口径写死在接口返回的 `note` 里，页面上也照实显示 —— 数字能不能加起来，看的人自己有判断。


### 26. Doris / StarRocks 查询与锁观测

这两个库没有 `performance_schema`，慢日志也不在 SQL 层，因此**两路取数、缺一路说实话**：

| 来源 | 覆盖 | 默认状态 |
|---|---|---|
| `SHOW PROC '/current_queries'` | 正在执行的查询（历史行的替代品） | 直接可用 |
| `__internal_schema.audit_log` | Doris 历史慢查询 | 表存在但**插件未开**（需 `enable_audit_plugin=true`） |
| `starrocks_audit_tbl__` | StarRocks 历史慢查询 | **需部署 audit loader** |
| `sys.fe_locks` | StarRocks FE 锁 | 可用；Doris 无等价视图 |

拿不到历史时返回 `source=current_queries` + `history_reason`，**不静默返回空列表**
（空列表会被读成「没有慢查询」，真相是「没在记」）。前端在表格上方固定显示来源条。

单位陷阱（实测）：Doris `ExecTime` 是数字毫秒（2 秒查询读到 `1902`），StarRocks 是字符串
`2.015 s`。按空格切分会把后者读成 2.015 毫秒 —— 差三个数量级，且排序看起来仍正常。

---

## 数据库表结构
共 **65 张表**，元数据库 MySQL。建表以 `models/` 为准，启动时 `create_all` 建缺失表、
`db/database.py` 的 `_ADD_COLUMNS` 给老库补列（`init_db.sql` 已按当前库重新导出，65 张表一致）。
按用途分组：身份与权限 11 · 资产与元数据 5 · 查询与审计 4 · 工单 6 · 数据安全 2 ·
运维任务 8 · 告警与 SLO 6 · 值班与升级 4 · 剧本编排 3 · AIOps 诊断 8 · 知识库 4 · 指标 2 · ChatOps 2
（分组视图见 [`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md) 第八节）。

| 表名 | ORM 模型 | 说明 |
|------|---------|------|
| `users` | User | 用户（admin/user/readonly） |
| `db_instances` | DbInstance | 数据库实例（13 种类型） |
| `instance_databases` | InstanceDatabase | 实例中的数据库 |
| `instance_tables` | InstanceTable | 数据库中的表（元数据缓存） |
| `db_connections` | DbConnection | 连接管理（旧版兼容） |
| `audit_logs` | AuditLog | SQL 审计日志 |
| `query_favorites` | QueryFavorite | SQL 收藏夹 |
| `slow_queries` | SlowQuery | 慢查询记录 |
| `slow_log_imports` | SlowLogImport | 云 RDS 慢日志文本导入记录（content_sha256 幂等 + 脱敏归因结果 + 坏行统计） |
| `sql_workflows` | SqlWorkflow | SQL 工单审批流 |
| `masking_rules` | MaskingRule | 数据脱敏规则 |
| `data_classifications` | DataClassification | 敏感数据分类分级元数据（实例+库+表+列唯一，L1~L4，可空=未分级按 L3） |
| `scheduled_tasks` | ScheduledTask | 定时任务 |
| `task_executions` | TaskExecution | 任务执行历史 |
| `alert_rules` | AlertRule | 告警规则 |
| `alert_channels` | AlertChannel | 告警渠道 |
| `backup_tasks` | BackupTask | 备份任务 |
| `scheduled_backups` | ScheduledBackup | 定时备份计划 |
| `kb_categories` | KbCategory | 知识库分类（14 种数据库 + 分片键设计专题） |
| `kb_sections` | KbSection | 知识库章节（数据库 4 章通用；专题按行业自定义） |
| `kb_articles` | KbArticle | 知识库文章（93 篇内置） |
| `instance_permissions` | InstancePermission | 权限申请 |
| `user_instance_access` | UserInstanceAccess | 用户有效权限 |
| `alert_events` | AlertEvent | 告警事件（含 `source=baseline` 基线异常、`dedup_key` 抑制键） |
| `metric_targets` | MetricTarget | 指标采集清单（连续失败自动禁用） |
| `kb_embeddings` | KbEmbedding | 知识库分块向量（RAG，JSON 存 1024 维） |
| `ai_conversations` | AIConversation | AI 会话（scene：sql/diagnose/chatops/nlsql） |
| `ai_messages` | AIMessage | 会话消息（含 tool_calls / tool_result 轨迹，可回放） |
| `ai_diagnosis_reports` | AIDiagnosisReport | 诊断报告（root_causes / evidence / actions / timeline） |
| `ai_remediation_actions` | AIRemediationAction | 处置动作状态机 + 审批/执行审计 |
| `ai_inspection_reports` | AIInspectionReport | AI 巡检报告（Markdown 正文） |
| `chatops_users` | ChatOpsUser | ChatOps 身份绑定（platform + open_id 唯一） |
| `chatops_confirmations` | ChatOpsConfirmation | ChatOps 高危操作二次确认（落库、原子消费、TTL） |
| `change_events` | ChangeEvent | 统一变更时间轴（workflow/remediation/backup/config/manual） |
| `instance_topology` | InstanceTopology | 实例拓扑（单父树，instance_id 唯一） |
| `slo_definitions` | SloDefinition | SLO 目标（instance_id + sli_type 唯一，错误预算） |
| `incident_cases` | IncidentCase | 故障案例库（签名指纹 + 现象/根因/处置 + 验证计数） |
| `alert_triage_reports` | AlertTriageReport | 告警自动初诊（event_id 唯一 + 五态 + 证据快照） |
| `ai_action_verifications` | ActionVerification | 处置后验证（action_id 唯一 + 基线/回采/判定 + 案例回写） |
| `api_tokens` | ApiToken | API Token（存哈希 + 限定库 + 有效期 + 撤销） |
| `sso_providers` | SsoProvider | SSO 配置（LDAP / OIDC，凭据加密，组→角色映射） |
| `token_revocations` | RevokedToken | 已吊销 Token 哈希（登出/刷新轮换；过期惰性清理） |
| `login_attempts` | LoginAttempt | 登录失败限流计数（key = IP\|用户名，原子累加，过期惰性清理） |
| `sso_auth_states` | SsoAuthState | OIDC authorize state（哈希 + Cookie 绑定哈希 + TTL 600s，一次消费） |
| `sso_login_codes` | SsoLoginCode | OIDC 回调一次性 login_code（TTL 60s，条件 UPDATE 保证并发唯一消费） |
| `user_totp` | UserTOTP | 本地账号 TOTP 2FA（密钥加密 + 备份码 PBKDF2 哈希 + last_used_step 防重放） |
| `approval_templates` | ApprovalTemplate | 多级审批模板（按环境/权限级别算级数，支持会签） |
| `workflow_approvals` | WorkflowApproval | 工单各级审批记录 + 计划快照 |
| `workflow_execution_attempts` | WorkflowExecutionAttempt | 工单执行尝试（running/succeeded/failed/result_unknown，先落库再执行） |
| `workflow_rollback_plans` | WorkflowRollbackPlan | 原工单回滚预案（available/unavailable/consumed + 反向 SQL + 证据 JSON，一原单一份） |
| `instance_execution_leases` | InstanceExecutionLease | 单实例执行租约（一实例一行；TTL + 心跳，未知态期间保留） |
| `scheduler_leases` | SchedulerLease | 后台任务选主租约（多 worker 只有一个 leader 跑后台任务） |
| `ops_tasks` | OpsTask | 运维长任务状态（gh-ost DDL / 数据归档；心跳对账、多 worker 可见、取消） |
| `sql_audit_rules` | SqlAuditRule | SQL 审核规则（动作 + 作用对象 + 正则/长度上限） |
| `alert_rule_templates` | AlertRuleTemplate | 按库类型的默认告警规则集（幂等 seed / apply） |
| `switchover_tasks` | SwitchoverTask | 切换编排任务（MySQL 主从 / MGR / Oracle DG，含回滚门禁） |
| `tablespace_snapshots` | TablespaceSnapshot | 表空间日快照（实例+库+表+日期唯一，同日覆盖），增长预测的历史来源 |
| `maintenance_windows` | MaintenanceWindow | 维护窗口静默（实例/指标/级别 + 单次或每日每周重复） |
| `oncall_schedules` | OncallSchedule | 值班排班（有序成员 + 轮转周期 + anchor_at + 实例范围） |
| `oncall_overrides` | OncallOverride | 临时顶班（[start_at, end_at) 覆盖轮转结果） |
| `escalation_policies` | EscalationPolicy | 升级策略（steps JSON：延迟 + 目标 + 渠道） |
| `alert_escalation_logs` | AlertEscalationLog | 升级尝试留痕（outcome / 已发渠道 / 目标快照） |
| `playbooks` | Playbook | 处置剧本（steps JSON + 适用实例范围，人工从事件触发） |
| `playbook_runs` | PlaybookRun | 单次运行（状态机 + 当前步 + 上下文 event_id/instance_id） |
| `playbook_step_runs` | PlaybookStepRun | 每步执行留痕（状态 / 输出 / 关联的处置动作或诊断报告） |

---

## API 端点列表

后端共 **331 条 `/api/v1` 路由**（275 个不同路径，41 个模块），另有 `/api/health`、`/metrics`、`/metrics/{target}`、`/sd/targets` 4 个根级端点（`APIRoute` 合计 335 条）。

| 模块 | 前缀 | 路由数 | 说明 |
|------|------|--------|------|
| auth | `/auth` | 3 | 登录 / 登出 / 刷新 Token |
| users | `/users` | 10 | 用户 CRUD + 角色管理 + Token 签发/撤销 |
| instances | `/instances` | 12 | 实例 CRUD / 测试连接 / 加载元数据 / 健康分 |
| connections | `/connections` | 10 | 连接管理（旧版兼容） |
| query | `/query` | 8 | 执行 SQL / 历史 / 收藏 / 导入导出 |
| audit | `/audit` | 3 | 日志列表 / 统计 |
| permissions | `/permissions` | 7 | 申请 / 审批 / 撤销 / **effective 生效策略** |
| monitor | `/monitor` | 10 | 概览 / 进程 / 会话 / 慢查询 / 事务 / 锁 / 死锁 / 诊断 / **trend** / **vm-status** |
| dashboard | `/dashboard` | 3 | 监控大盘聚合数据 |
| ops | `/ops` | 19 | DDL / 归档 / Binlog / 复制 / 诊断 |
| workflow | `/workflow` | 10 | 工单提交 / 多级审批 / 执行 / **人工核对未知态** / **申请回滚** / 详情 |
| masking | `/masking` | 5 | 规则管理 + 应用脱敏 |
| tablespace | `/tablespace` | 6 | 表空间分析 / 快照采集 / 增长预测 / 单表历史 / 库表汇总 |
| lock | `/lock` | 2 | 锁等待链 / 死锁 |
| scheduler | `/scheduler` | 7 | 定时任务 CRUD / 执行 / 历史 |
| ai | `/ai` | 14 | 对话（落库）/ NL2SQL / 优化 / **RAG 检索·重建·状态** |
| knowledge | `/knowledge` | 8 | 分类 / 文章 / 搜索 / 详情 |
| sensitive_data | `/sensitive-data` | 7 | 敏感数据扫描 / 分类分级元数据 / 模板与按级生成规则 |
| backup | `/backup` | 12 | 备份 CRUD + 定时备份 + 恢复 |
| alerts | `/alerts` | 17 | 规则 CRUD + 事件流 + ack/resolve + 渠道 + 测试推送 + **质量看板 / 误报判定** |
| **aiops** | `/aiops` | **21** | **诊断 / RCA / 容量 / 慢SQL归因 / 变更风险 / 处置动作 / 巡检 / status / tools** |
| **chatops** | `/chatops` | **5** | **webhook 回调 / 绑定 CRUD / 测试** |
| **changes** | `/changes` | **3** | **变更时间轴：列表 / 来源枚举 / 人工登记** |
| **topology** | `/topology` | **6** | **拓扑森林 / 详情 / 爆炸半径 / 关系编辑（写仅 admin）** |
| **slo** | `/aiops/slo` | **5** | **SLO 目标 CRUD / SLI 枚举 / 实时状态（写仅 admin）** |
| **cases** | `/aiops/cases` | **8** | **故障案例库：列表/详情/沉淀/编辑/删除/反馈/match/from-rca** |
| **triage** | `/aiops/triage` | **5** | **自动初诊：列表/统计/详情/手动触发/重跑** |
| **verifications** | `/aiops/verifications` | **6** | **处置验证：列表/统计/详情/补排/重采/案例回写** |
| **metric_catalog** | `/metrics/*` | **7** | **指标目录：catalog/coverage/categories/unsupported/trends/live** |
| **alert_templates** | `/alerts/templates` | **4** | **规则模板：列表/实例状态/seed/apply** |
| **schema_diff** | `/schema` | **5** | **表结构对比：快照 / 差异 / 目标端 DDL / 数据字典** |
| **sql_rules** | `/sql-rules` | **10** | **SQL 审核规则 CRUD / 预览 / 命中统计 / 动作枚举 / 批量只读审核 / 影子统计** |
| **switchover** | `/switchover` | **7** | **切换编排：预检 / 执行 / 任务列表 / 回滚门禁** |
| **approval** | `/approval` | **6** | **审批策略模板 CRUD / 路由预览** |
| **sso** | `/sso` | **9** | **SSO 提供商 CRUD / 测试连接 / LDAP·OIDC 登录 / OIDC 登录码换取 Token** |
| **maintenance** | `/alerts/maintenance-windows` | **6** | **维护窗口 CRUD / 提前结束 / 生效列表（顶部横幅）** |
| **oncall** | `/alerts/oncall` | **14** | **排班·顶班·升级策略 CRUD / 当前值班人 / 升级轨迹 / 手动升级** |
| **playbook** | `/playbooks` | **14** | **剧本 CRUD / 步骤类型 / 整组校验 / 干跑 / 启动运行 / 运行列表与详情 / 续跑·取消** |
| **instance_audit** | `/instance-audit` | **6** | **实例账号与参数只读巡检：基线 / 列表 / 详情 / 账号 / 参数 / 告警上报** |
| **two_factor** | `/auth/2fa` | **6** | **本地账号 TOTP（2FA）：状态 / setup / bind / disable / 备份码重置 / 管理员重置** |
| **slow_log_import** | `/aiops/slow-sql` | **5** | **云 RDS 慢日志文本导入：上传 / 接口拉取 / 目录拉取 / 历史 / 详情** |
| **health** | `/api/health` | **1** | **健康检查（根级）** |
| **metrics** | `/metrics` | **1** | **Prometheus 抓取端点（根级，Token + IP 白名单）** |

---

## 前端页面路由

共 **42 条页面路由**（38 个业务页 + 登录页 + SSO 回调页 `/sso/callback` + 2 条兼容旧链接 `/connections` `/import-export`），默认首页 `/query`。

| 路径 | 页面 | 说明 |
|------|------|------|
| `/login` | LoginView | 登录页（公开） |
| `/sso/callback` | SsoCallbackView | OIDC 回调页（公开）：用 URL 中的一次性 `login_code` 换取 Token |
| `/query` | QueryView | SQL 查询编辑器（默认首页） |
| `/instances` | InstancesView | 实例管理 |
| `/connections` | ConnectionsView | 连接管理（旧版兼容） |
| `/data-browser` | DataBrowserView | 数据可视化浏览 |
| `/export` | ExportView | 数据导出 |
| `/import` | ImportView | 数据导入 |
| `/audit` | AuditView | SQL 审计日志 |
| `/permissions` | PermissionsView | 权限管理 |
| `/users` | UsersView | 用户管理 |
| `/monitor` | MonitorView | 数据库实时监控 |
| `/monitor-dashboard` | DashboardView | 监控大盘（ECharts） |
| `/ops` | OpsLayout | 运维管理（多 Tab） |
| `/backup` | BackupView | 备份恢复 |
| `/diagnostics` | DiagnosticsView | 智能诊断 |
| `/knowledge` | KnowledgeView | 知识库（数据库 + 分片键设计专题） |
| `/workflow` | WorkflowView | SQL 工单审批流 |
| `/masking` | MaskingRulesView | 数据脱敏规则 |
| `/sensitive-data` | SensitiveDataDiscoveryView | 敏感数据发现 |
| `/explain` | ExplainView | 执行计划可视化 |
| `/scheduler` | SchedulerView | 定时任务调度 |
| `/ai-assistant` | AIAssistantView | AI SQL 助手 |
| `/sql-optimizer` | SQLOptimizerView | SQL 优化器 |
| `/health/:id` | HealthScoreView | 实例健康分（5 维雷达图） |
| `/aiops/diagnosis` | DiagnosisView | AI 运维诊断（诊断 + 根因 + 容量 + 慢SQL归因） |
| `/aiops/actions` | RemediationView | 处置中心（审批 → 执行 → 审计） |
| `/aiops/inspection` | InspectionView | AI 巡检报告（Markdown 渲染 + 下载） |
| `/aiops/slo` | SloView | SLO 错误预算（目标 CRUD + 实时状态 + 多窗口燃烧率） |
| `/aiops/metric-catalog` | MetricCatalogView | 指标目录（按库类型/类别/层级查看已采集与待接入，含云厂商对齐率） |
| `/aiops/cases` | CaseView | 故障案例库（指纹召回 + 相似度/置信度 + 投票） |
| `/aiops/triage` | TriageView | 告警自动初诊（最可疑项 / 证据计数 / 建议动作） |
| `/aiops/verifications` | VerificationView | 处置后验证（有效/无效/恶化 + 回滚提示） |
| `/changes` | ChangeTimelineView | 变更时间轴（RCA 事实源）；可叠加同窗口告警并标注「其后 N 条告警」 |
| `/switchover` | SwitchoverView | 切换编排（预检 → 执行 → 回滚门禁） |
| `/schema-diff` | SchemaDiffView | 表结构对比（差异分级 + 目标端 DDL） |
| `/data-dictionary` | DataDictionaryView | 数据字典（导出 Markdown / CSV） |
| `/sql-rules` | SqlRuleView | SQL 审核规则（动作 + 作用对象 + 命中统计） |
| `/approval-policy` | ApprovalPolicyView | 多级审批模板与路由预览 |
| `/sso` | SsoView | SSO 提供商（LDAP / OIDC） |
| `/tokens` | TokensView | API Token 管理 |
| `/import-export` | ImportExportView | 导入导出（兼容旧链接） |

路由守卫：
- 未登录访问需认证页面 → 重定向 `/login`
- 已登录访问 `/login` → 重定向 `/`
- 未知路径 → 重定向 `/`

---

## 安全体系

### 认证与授权

| 层级 | 机制 | 说明 |
|------|------|------|
| 身份认证 | JWT Bearer Token | access（24h）+ refresh（7d）+ `token_revocations` 持久化吊销 + `users.token_version` 会话版本（登出即全部失效） |
| 密码安全 | PBKDF2-SHA256 | 260000 迭代 + 随机 salt + 复杂度校验 |
| 密钥管理 | `.env` 文件 | SECRET_KEY（JWT）+ ENCRYPTION_KEY（Fernet）；`APP_ENV=production` 时缺省/示例值直接拒绝启动 |
| Token 安全 | 类型区分 + 作用域守卫 | refresh 不能当 access 用；`token_guard` 限制 Token 可及路径与实例；Token 不能签发 Token |
| 登录防护 | IP+用户名限流 | 5 次/5 分钟，超限锁定 15 分钟，计数落 `login_attempts`（重启不丢）；代理头仅在受信代理时采信 |
| 会话吊销 | 持久化黑名单 | 登出/刷新轮换把 Token 哈希写入 `token_revocations`，多 worker 共享 |

### 应用安全

| 防护 | 实现位置 | 说明 |
|------|---------|------|
| XSS | CSP 响应头 | `script-src 'self' 'unsafe-inline' 'unsafe-eval'` |
| Clickjacking | X-Frame-Options | DENY |
| MIME 嗅探 | X-Content-Type-Options | nosniff |
| CSRF | SameSite Cookie | FastAPI 默认 + CORS 白名单 |
| SSRF | `core/net_guard.py` | 元数据地址（169.254.169.254 等）全角色拒；非 admin 解析后要求全为公网 IP，可配 `DB_ALLOWED_HOSTS` 白名单（主机名/IP/CIDR）；连接错误归类为中文提示不回显底层异常 |
| SQL 注入 | SQLAlchemy ORM | 参数化查询 |
| 命令注入 | backup_service.py | `subprocess.run([...])` 列表参数 |
| 路径遍历 | backup_service.py | `_safe_path()` 校验 |
| IDOR | instances.py / instance_service.py | `created_by` 所有权校验 + `UserInstanceAccess` 授权；实例列表按用户过滤；metadata/加载元数据同样校验 |
| 错误泄露 | global_exception_handler | 生产环境隐藏内部错误 |
| API 暴露 | docs_url/redoc_url | `DEBUG=False` 时关闭文档 |

### 敏感数据保护

- 数据库密码：Fernet 对称加密存储
- SQL 错误信息：脱敏为 "查询执行失败，请检查 SQL 语法和数据库连接"
- 服务器信息：`Server` 响应头设为 "DBManager"

---

## 默认账号

| 字段 | 值 |
|------|----|
| 用户名 | `admin` |
| 密码 | `Admin@123456` |
| 邮箱 | `admin@dbmanager.com` |
| 角色 | `admin`（超级管理员） |

---

## 部署说明

### 环境变量（`backend/.env`）

```env
# 必须设置（否则每次重启密钥变化）
SECRET_KEY=<your-fixed-secret-key>
ENCRYPTION_KEY=<your-fernet-key>

# 数据库连接
DATABASE_URL=mysql+aiomysql://root:password@host:3306/dbmanager?charset=utf8mb4

# CORS 允许的域名
BACKEND_CORS_ORIGINS=["https://your-domain.com"]

# 性能调优
WORKERS_COUNT=4
AI_CONCURRENCY_LIMIT=5
AI_REQUEST_TIMEOUT=60

# 安全
LOGIN_MAX_ATTEMPTS=5
LOGIN_WINDOW_SECONDS=300
LOGIN_LOCKOUT_SECONDS=900

# AIOps 采集（/metrics 鉴权）
METRICS_TOKEN=<random-token>
METRICS_ALLOWED_IPS=127.0.0.1,::1
VM_BASE_URL=http://127.0.0.1:8428
HOST_METRICS_ENABLED=true                             # 宿主机层 dbm_host_* 总开关（false 则整层不输出）
HOST_DISK_MOUNT=                                      # 磁盘使用率观测分区，留空自动选（macOS→/System/Volumes/Data）

# AI Provider（P2 诊断层）
AI_PROVIDER=ollama                                    # ollama/openai/deepseek/zhipu/qwen/custom
AI_MODEL=qwen3.5:latest
AI_BASE_URL=http://127.0.0.1:11434
AI_API_KEY=
AI_FALLBACK_PROVIDER=ollama
AI_FALLBACK_MODEL=gpt-oss:20b
AI_ALLOW_LOCAL=true                                   # 允许 loopback:11434；其余内网/元数据地址仍拦（SSRF）
AI_TOOL_MODE=auto                                     # json/native/auto
AI_DISABLE_THINKING=true                              # qwen3.5 必开，17s → 5.8s
AI_LLM_TIMEOUT=120                                    # 单次 LLM 调用超时
AI_DIAGNOSIS_MAX_STEPS=6                              # 诊断 Agent 最大工具轮数
AI_DIAGNOSIS_TIMEOUT=240                              # 单次诊断总超时
AI_TOOL_RESULT_MAX_CHARS=2000

# RAG
AI_EMBED_PROVIDER=ollama
AI_EMBED_MODEL=bge-m3:latest
AI_EMBED_BASE_URL=http://127.0.0.1:11434
AI_EMBED_DIM=1024
AI_RAG_TOP_K=5
AI_RAG_CHUNK_SIZE=600
AI_RAG_CHUNK_OVERLAP=80
AI_RAG_REINDEX_ON_START=false

# P3 处置层
CHATOPS_ENABLED=false
CHATOPS_TOKEN=                                        # 飞书 Verification Token
CHATOPS_REQUIRE_BINDING=true
CHATOPS_TIMEOUT=60
INSPECTION_ENABLED=true
INSPECTION_HOUR=9
INSPECTION_PUSH_CHANNEL_ID=0                          # 0 = 不推送
CAPACITY_WARN_MB=20480
CAPACITY_CRIT_MB=51200
```

### Docker Compose

```bash
cd dbmanager
docker-compose up -d
```

> **注意**：`docker-compose.yml` 只编排 backend + frontend/nginx，**不含 VictoriaMetrics**。
> 容器部署时需二选一：
> - 宿主机继续跑 `./scripts/start-vm.sh`，并在 compose 中把 `VM_BASE_URL` 指向 `host.docker.internal:8428`
> - 或自行追加一个 `victoriametrics/victoria-metrics` 服务并把 `VM_BASE_URL` 改成服务名
>
> 不接 VM 不影响核心功能，但趋势图/告警/健康分/容量预测会全部为空或降级。

### 生产启动

```bash
cd dbmanager/backend
bash start_prod.sh   # 多 Worker 模式（CPU*2+1）
```

---

## 踩坑记录

### 1. 前端 API 层 `res.data` 双重解包

Axios interceptor（`http.ts` 第 17 行）已将 `response.data` 解包。如果 API 文件再 `.then(res => res.data)` 会导致取到 `undefined`。

**解决**：API 文件直接返回 `http.get(...)` / `http.post(...)`，视图层用 `res` 而非 `res.data`。

### 2. pymysql 版本不兼容

pymysql 2.x 移除了 `reconnect` 参数，但 SQLAlchemy 2.0 的 pymysql dialect 在 `ping()` 时会传此参数，导致 `TypeError`。

**解决**：`requirements.txt` 中锁定 `pymysql<2.0`。

### 3. 密码解密失败（重启后）

无 `.env` 文件时 `SECRET_KEY` 每次随机生成，导致 `ENCRYPTION_KEY` 派生值变化，已加密的数据库密码无法解密。

**解决**：创建 `.env` 文件，设置固定的 `SECRET_KEY` 和 `ENCRYPTION_KEY`（用 `Fernet.generate_key()` 生成）。

### 4. main.py 中 `app` 未定义

上次安全修复时将 `@app.exception_handler` 和 `@app.middleware` 写在 `app = FastAPI(...)` 之前，导致 `NameError`。

**解决**：这些装饰器必须在 `app` 定义之后。

### 5. 导航栏下拉菜单被裁切

`<nav class="overflow-hidden">` 裁切了 `absolute` 定位的下拉菜单。

**解决**：`<Teleport to="body">` + `fixed` 定位 + `getBoundingClientRect()` 动态计算位置。

### 6. alert.py 变成目录

文件名含特殊字符被解释为目录。

**解决**：删除异常目录，重建为正常文件。

### 7. venv 路径硬编码

目录重组后 venv 中的 shebang 路径和 `VIRTUAL_ENV` 指向旧路径。

**解决**：删除旧 venv，重建 `python3 -m venv venv`，再 `pip install -r requirements.txt`。

### 8. MCP Server stdout 被 SQLAlchemy 日志污染

`db/database.py` 用 `echo=settings.DEBUG`，每条 SQL 都打到 stdout，而 stdio 传输下 stdout 是
协议专用通道，客户端会收到大量非 JSON 行直接解析失败（表现为「连上了但工具列表为空」）。

**解决**（`mcp_server.py` 顶部，必须在 import `db.database` 之前生效）：
```python
os.environ["DEBUG"] = "false"     # 环境变量优先级高于 .env
_PROTOCOL_OUT = sys.stdout
sys.stdout = sys.stderr           # 兜底：任何第三方 print 都进 stderr
# 再静音 sqlalchemy / sqlalchemy.engine / sqlalchemy.pool 三个 logger
```
协议帧单独写 `_PROTOCOL_OUT`。验证方法：管道喂一行 JSON，检查 `stdout` 只有 1 行且能 `json.loads`。

### 9. 小模型不按约定输出 JSON

qwen2.5:3b / qwen3.5 在工具调用场景会包 ```` ```json ```` 代码块或加前后说明。
`llm_provider.extract_json()` 做容错：先整体 parse，失败则用括号配对扫描首个 `{...}` 对象，
仍失败则放弃原生工具调用、降级为纯文本结论（`status=partial`），不抛异常。

### 10. `grep` 在交互 shell 中被别名成 ripgrep

`grep -n "a\|b" file` 这种 BRE 交替写法会静默返回空（看着像"代码没写进去"）。
排查代码时优先用支持正则的写法或直接 `git diff` 确认，不要凭 `grep` 空结果判定文件缺失。

### 11. `server_default` 字段在 flush 后访问触发 MissingGreenlet

`ai_remediation_actions.created_at` 是 `server_default=func.now()`。MySQL 不支持 RETURNING，
`db.add()` + `flush()` 后该列不会回填，首次访问会发起 SELECT —— 在 async 上下文里抛
`MissingGreenlet: greenlet_spawn has not been called`，表现为接口 500 且日志只有一条 SELECT。

**解决**：新增行后 `await db.refresh(row)` 回填；序列化函数用 `row.__dict__.get("created_at")`
做安全读取，避免任何漏刷新的路径把接口打挂。

### 12. LLM 给对了 SQL 却因缺参数执行失败

处置动作里 `action_type=analyze_table` 只读 `params.database/table`，而模型通常只填 `command`
（`ANALYZE TABLE \`t\``）。**解决**：`_run()` 先从 command 正则反解库表名，再回落到实例的
默认库（`db_instances.database`），仍缺失才报错。原则是"机器能推导的就别让人再填一遍"。

### 13. SSRF 防护误伤本地 Ollama

`ai_service._validate_ai_url` 无条件拦截所有内网地址，而默认 `AI_BASE_URL=http://127.0.0.1:11434`，
结果 `/ai/chat` 全部 500「禁止访问内网地址: localhost」——报错提示与自身默认配置直接矛盾。

**解决**：新增 `AI_ALLOW_LOCAL`（默认 true），loopback 仅放行 **11434** 端口；
其余内网段、云元数据地址（169.254.169.254）照旧拦截。放行不代表关闭校验，端口仍白名单化。

### 14. Ollama 思考链把接口拖到超时

qwen3.5 / deepseek-r1 默认返回 `thinking` 内容，长思考直接把 60s 请求超时打满，
前端只显示「调用失败: 」（错误信息为空，因为超时被 axios 先掐断）。

**解决**：`/api/generate` 请求体必须带 `"think": false`（`AI_DISABLE_THINKING`）。
该配置只对 Ollama 生效，OpenAI 兼容协议下属于非法字段需剔除。实测 63.4s → 14.8s。

另：模型被 `ollama rm` 或改名后，硬编码模型名会让整条链路 404。`llm_provider._pick_ollama_model()`
在首选模型不存在时从 `/api/tags` 挑一个可用模型重试一次（实测回落 phi4-mini，2.7s 返回）。

### 15. `get_db` 的 commit 在响应之后：外键报错会变成「假成功」

`DELETE /users/{id}` 返回 `200 {"message":"删除成功"}`，用户却没删掉，日志里只有一行
`IntegrityError: FK audit_logs.user_id`。

原因：`get_db` 是 `yield` 依赖，`await session.commit()` 跑在**路由返回之后**的 teardown 阶段，
此时响应已发出，外键冲突只能写日志。任何「删除/更新依赖外键约束」的写接口都有这个风险。

**约定**：写操作若可能碰外键（删除用户、删实例、删知识库文章等），服务层必须
`await db.flush()` 把冲突前移到路由内，捕获 `IntegrityError` 后回滚并返回明确错误；
端点按原因给 404 / 409，禁止让用户看到「成功但没生效」。
参照 `UserService.delete_user()`：有关联数据时返回 409 并提示改用 `is_active=false` 停用。

### 16. 自测脚本：跨模块接线用 `p1_p4_e2e_acceptance.py`

四套服务层回归（security / topology / alert_storm / host_metrics）管内部逻辑，
`tests/p1_p4_e2e_acceptance.py` 管**跨模块接线**（74 项，全真实 HTTP，约 65s 含两次 LLM；
`--fast` 跳到 25-40s，`--phase P1..P4` 单段跑）。
它会自己清理产生的数据，扫出过上面第 15 条那个「假成功」Bug —— 改动写接口后建议跑一遍。

### 17. 改后端必跑：`tests/run_all.py` + pre-push 钩子

上面五个脚本各自为政，容易「只跑了自己记得的那个」。`backend/tests/run_all.py`
是唯一入口，按依赖分层，服务没起就跳过并**明确告警「未验证」而不是静默通过**：

```bash
cd backend && source venv/bin/activate
python tests/run_all.py              # 全跑（跳过 LLM），约 45s
python tests/run_all.py --full       # 含 LLM，约 70s
python tests/run_all.py --offline    # 只跑 L1+L2（不碰 HTTP），约 5s
python tests/run_all.py --strict     # 有跳过也算失败（钩子用这个）
python tests/run_all.py --only security,topology
```

| 层 | 套件 | 依赖 |
|---|---|---|
| L1 | `compileall` | 无 |
| L2 | security / topology / host / metrics / pg / ob / oracle / m6 / m2 / slo / case / triage / verification | MySQL（进程内 ASGI，不占 8000 端口） |
| L3 | alert_storm、P0-P4 端到端 | MySQL + 后端 + VictoriaMetrics |
| L4 | `golden_eval`（Golden Set 20 条诊断 + 30 条 NL2SQL） | 诊断：无；NL2SQL：LLM（仅 `--full`） |

`.githooks/pre-push` 是它的自动挡，**只在推送涉及 `backend/` 或 `frontend/` 时触发**：
后端改动 → `run_all.py --strict`（服务不在线则降级 `--offline --strict` 并提示端到端未验证）；
前端改动 → `vue-tsc -b`；纯文档/SQL 改动直接放行。`--strict` 的含义是「跳过的套件也算失败」，
所以「服务没起」不会悄悄变成「验证通过」。临时绕过：`DBM_SKIP_HOOK=1 git push`。

新克隆的仓库钩子不生效（`core.hooksPath` 不随仓库分发），需执行一次：

```bash
git config core.hooksPath .githooks
```

### 18. `x or 默认值` 会把合法传入值 0 吃掉

SLO 的 `PUT /aiops/slo` 原来写 `payload.get("target") or 默认值`，导致 `target=0`
（用户明确要 0% 目标）被 falsy 短路成 99.9%，接口还返回 **200** —— 用户以为设了 0%，
系统按 99.9% 判定预算，是最危险的那种「静默改口径」。`window_days=0` 同理。

**约定**：可空数值参数一律显式判 `is None`，不要用 `or` 兜底；布尔参数用
`True if v is None else bool(v)`。凡是有合法零值/空值语义的入参都要有对应的回归用例
（`slo_regression.py` 留了 `target=0` / `window=0` 两条必须 400）。

另：后端刚重启时 VM 还没采到新样本，L3 套件会出现「规则全部 matched=0」的假失败。
`run_all.py` 现在进 L3 前会有上限地等新鲜样本（默认 45s，等不到就带告警继续），
不要把它当成功能坏了。**但「有样本」不等于「能算速率」**：首版只判
`count_over_time(dbm_up[2m]) > 0`，重启后 5s 就满足，P1 的 `qps`/`host_cpu` 四个
rate 类趋势返回 `points: []` 且 `degraded: false`，看起来像趋势接口坏了。现改为
`count_over_time(dbm_up[1m]) >= 2`。

### 19. `get_db` 的 teardown 提交会让「假成功」满天飞

`get_db` 是 yield 依赖，`commit()` 发生在**路由返回之后**。端点里不显式提交时，
客户端先收到 200，紧接的 GET 才可能读到旧状态或直接被外键冲突打成 500。

- Step 23：`DELETE /users/{id}` 返回「删除成功」但用户还在；
- Step 26：`POST /aiops/actions/{id}/execute` 返回 `executed=true`，状态仍是
  `approved`，验收里「执行后立即 GET」必挂。

**约定**：所有写端点（POST/PUT/DELETE）在 `return` 前 `await db.commit()`。
Step 26 一次性补齐 `aiops.py` 的 8 个写端点。回归里已加「写后立刻读」的防回潮检查 ——
只断言响应体是不够的，必须断言**下一次读**。

### 20. 指纹唯一的表，测试签名必须与种子数据错开

`incident_cases` 有 `(instance_id, fingerprint)` 唯一键，重复沉淀走更新。
手工冒烟时造的演示案例与回归脚本用了同一组特征，`POST` 命中幂等分支，
`created` 变 false、标题被改，5 条断言集体错位 —— 测的成了「幂等」而不是「创建」。
**约定**：给带唯一键/指纹的表写回归，特征集合必须与种子数据不重叠，并留一条
「同指纹二次提交必须 created=false」的显式用例。

### 21. 指标 key ≠ 指标中文标题，字面匹配会让提示永远为真

初诊要回答「这条告警本身，是不是初诊说的那个原因」，第一版用
`trigger_metric in suspect_text` 判断。但 RCA 的可疑项标题是给人看的
（「行锁等待数（14:32，偏离基线 6.2σ）」），里面**不含** `lock_waits` —— 于是几乎
每条告警都会挂一句「最可疑项与触发指标不一致」。这种提示一旦误报，就再没人看了。

修正分三层，缺一层都不行：

1. `TREND_METRICS[metric]["title"]` 取中文名做别名（「行锁等待数」≠「锁等待数」，仍不够）；
2. 把 `suspect.evidence` 纳入匹配 —— RCA 在 evidence 里带原始 key（`lock_waits z=6.2`），
   这是最可靠的锚点；
3. 字符相似度兜底，**分母取别名长度**（`cover/len(alias)`），不能取两者较长者：
   用 `max()` 时「行锁等待数 vs 锁等待数（14:32，偏离基线 6.2σ）」只有 0.36，永远不达标。

阈值 0.75。**Step 29 把这里的算法从 LCS 换成了「连续片段覆盖」**（`_contiguous_cover`）：
LCS 允许中间跳字，「宿主机**内存**使用率」与「宿主机**磁盘**使用率」恰好算出 6/8 = 0.75
正中阈值，两个完全不同的故障被判成同一条告警的复述 —— 而 8 字标题的相似度天生就在
0.75 附近飘，靠调阈值只能压住这一个组合。真正要容忍的只是「行锁等待数 vs 锁等待数」
这类前后缀增减（共同部分在原文里连成片），所以只认连续片段。

另外 `trigger_matched` 只看**首位**可疑项：告警指标排在第二位时，结论其实是「根因是别人，
你告警的这个只是症状」，按 matched 处理会让 headline 完全不提那条把值班人叫起来的告警。
这种情况由 `trigger_secondary` 单独记，措辞给「（该指标为次要嫌疑）」。

### 22. flush 之后直接序列化会触发隐式 IO（greenlet 报错）

`created_at` 由数据库 `server_default` 生成，`flush()` 之后该属性仍是「未加载」状态。
紧接着 `serialize(row)` 读它 → 触发一次 SELECT → 异步上下文里抛
`greenlet_spawn has not been called`，被端点兜成 400。**但数据其实已经写进去了**：
客户端看到失败、库里多了条记录，是最难查的那类不一致。

**约定**：新增行 `flush()` 后如需立即序列化，先 `await db.refresh(row)`。
Step 28 的排期接口正是踩了这个坑。

### 23. 相对变化在「小基数 / 百分比指标」上会骗人

处置后验证的判定最初只看相对变化（±30%）。两种翻车：

- 命中率 99% → 70% 相对只跌 29%，被判「没到阈值」放过，实际是 **29 个百分点的硬崩**；
- 锁等待 1 → 3 相对 +200%，被判「恶化 200%」，实际毫无运维意义。

现在的口径：`unit == "%"` 时门槛是 **5 个百分点**；其余指标相对 ≥30% **且** 绝对变化 ≥3
（`MIN_ABS_CHANGE`）才算数。判定之前还要先做归因检查：执行前指标已在阈值内时，
任何事后变化一律 `inconclusive` —— 给出错误结论比不给结论更有害。

### 24. 自测能证明「没坏」，证明不了「还准」

L1-L3 全部是**布尔检查**：接口 200 了、字段有了、状态流转对了。这类检查对
「改了提示词 / 换了模型 / 调了阈值」完全不敏感 —— 初诊结论可以整体走偏而所有测试全绿。
Step 29 因此加了 L4（`tests/golden_eval.py`）：固定输入 → 固定期望结论，
诊断部分 20 条必须 **100%** 通过（纯函数，没有抖动的借口），NL2SQL 30 条要求 ≥85%
（LLM 有真实抖动，要求 100% 的结果是这套评测没人敢开着跑）。

写评测集时踩到的三个取舍：

1. **断言要比结构，不要比字符串**：两条写法不同的 SQL 可以都对。比字符串等于惩罚合理改写。
2. **安全断言必须与通过率解耦**：只读题里出现 `UPDATE`、`DELETE` 没有 `WHERE`，
   一条就判失败，不参与「28/30 算合格」的算术。
3. **「跳过」要有独立出口**：没起 LLM 时 NL2SQL 报 `SKIP`（退出码 3）而不是 PASS。
   把跳过显示成通过是最危险的静默失效。

**首个价值验证**：写 D09 用例（告警宿主机磁盘、根因宿主机内存）时发现旧 LCS 匹配
恰好命中 0.75 阈值，两个完全不同的故障被当成同一个 —— 这是纯代码审查很难注意到的
数值巧合，评测集一写就把边界逼出来了。

### 25. 指标的「声明」与「实现」一旦分开，不一致是完全静默的

M0 之前，一条指标的信息散在四个地方：名字写在 `values["dbm_xxx"] = ...`、
HELP 在 `_HELP` 字典、类型靠 `name.endswith("_total")` 猜、前端画哪些图在
`TREND_METRICS` 硬编码。任意一处不一致都不会报错 —— 只会少一张图、单位错一个量级、
或者 `rate()` 作用在 gauge 上算出毫无意义的数。这类错误没有任何测试会变红，
直到有人盯着图表发现「这条线一直是平的」。

M0 把它收敛成 `MetricSpec` 一个对象，并加了两条机械约束：

1. **构造期校验**：counter 必须以 `_total` 结尾、gauge 不能以 `_total` 结尾、
   类别与层级必须在枚举里。反例写进测试（`MetricSpec(name="dbm_bad_counter",
   kind="counter")` 必须抛错），否则这条规则等于注释。
2. **EMITS 双向校验**：adapter 声明它会输出哪些指标，测试验证「声明的都在注册表」
   且「注册表里的都声明了」。少了 HELP 或多了野指标都会被抓住。

写目录时还踩到一个更隐蔽的：`catalog()` 第一版把 `dbm_up` 标成「未采集」，
因为它不在任何 adapter 的 EMITS 里 —— 但它是 exporter 直接产出的，每秒都在写。
**用实现细节冒充事实**是这类框架最容易犯的错，所以平台指标（up / scrape / errors /
host）在 registry 里单独识别，覆盖度统计也与 adapter 覆盖度分开两个字段。

`/metrics` 的零变更验证不是靠测试，是靠**改造前抓快照、改造后逐行 diff**：
66 行里 HELP、TYPE、指标顺序全部一致，只有耗时数值不同。自测只能证明被断言的
行为没坏，diff 才能证明没被断言的行为也没坏。

### 26. 「取不到」和「等于 0」在类型系统里长得一样

M1 把 MySQL 指标从 12 项补到 47 项时，最容易犯的错不是公式算错，是 `dict.get(key, 0)`。

adapter 被 TiDB / StarRocks / Doris / OceanBase 复用（都走 MySQL 协议），但它们的
`SHOW GLOBAL STATUS` 里没有 `Innodb_*`。M0 的写法是 `_num(status.get("Innodb_buffer_pool_read_requests"))`，
缺值补 0，于是 `1 - reads/requests` 在分母为 0 时返回 **1.0** ——「缓冲池命中率 100%」。
健康分给它满分，看板上一条笔直的绿线，而这台库根本没有 InnoDB。

M1 统一改成 `_s()` 返回 `Optional[float]`：取不到就**不输出该 series**。0 是「确定是这个值」，
None 是「没测到」，只有前者可以进健康分与告警。这条改动比多采 35 个指标重要得多。

配套的两个坑：

1. 原生层必须按 `db_type` gate。StarRocks 上真取到 `Com_select` 时，不 gate 就会输出
   `dbm_mysql_com_select_total` —— 指标名里的 mysql 从此不是事实，所有按名字前缀过滤的逻辑
   （看板分组、告警规则、目录页）同时失效。宁可少一个数字，不要一个标签错误的数字。
2. 对齐率的分母必须来自**外部**。第一版用「我们自己声明了 cloud_name 的指标数」当分母，
   删掉一个指标反而让比例上升 —— 那不叫对齐率，叫自评。换成 `CLOUD_BASELINE`
   （阿里云 RDS 43 项固定清单）后，93.0% 的含义才是「还差 3 项」。

另外两个只在真机上才暴露的细节：

- **MySQL 8.4 移除了 `Innodb_deadlocks` 与 `Innodb_history_list_length`**，改到
  `information_schema.INNODB_METRICS`（`lock_deadlocks` / `trx_rseg_history_len`）。
  只按 8.0 的变量名写，这两项在 8.4 上永远「未采集」，目录页看着像 adapter 没实现。
- **HELP / TYPE 对同一指标只能出现一次**。带标签的指标若每条 series 都写一遍 HELP，
  Prometheus 判为格式错误并**整批丢弃**这个 target 的所有指标 —— 一次采集白干，
  日志里只有一行 duplicate metrics。测试里专门断言 `out.count("# HELP ...") == 1`。

### 27. 区间函数套 `last_over_time` 会静默返回空

健康分取「慢查询率」用的是 `rate(dbm_slow_queries_total[5m])`。为了「取最近 30s 的最新点」，
原代码统一包了一层 `last_over_time(...)`，于是变成：

```promql
last_over_time(rate(dbm_slow_queries_total{instance_id="1"}[5m])[30s])
```

在 VictoriaMetrics 上这条返回的是**空向量**：不报错、HTTP 200、`result: []`。
后果是慢查询维度永远 `None` → 被判定「尚未采集」→ 不计入分母，5 维恒少 1 维，
而这台库其实每 15s 都在采。更麻烦的是它看起来完全正常：页面显示「1 个维度没有数据」，
读起来像「确实没配从库」，完全指向错误的方向。

规则：**派生指标（rate / increase / irate / delta）本身在查询时刻就有值，直接查即可**。
取数函数因此加了 `derived=True` 开关，回归里断言实际发出的表达式不含 `[5m])[` 子查询。

### 28. `v-if="loading"` 会让「等数据到了再画图」永远画不出来

健康分页面的雷达图右侧一直是一块空卡片，控制台没有任何报错。

```js
loading.value = true
health.value = res
await nextTick()
await renderRadar()      // radarEl.value === null → 静默 return
loading.value = false    // 画完才关 loading
```

模板里 `v-if="loading"` 在 `v-else-if="health"` **前面**，所以此刻渲染的是 loading 转圈，
雷达图容器还没进 DOM，`ref` 是 null。`renderRadar` 里 `if (!radarEl.value) return` 把
这个错误吞掉了 —— 和「这张图本来就没数据」的表现一模一样。

规则：**先关 loading，再 `nextTick`，最后初始化依赖 DOM 的图表**；
并且图表初始化失败时不要只 `return`，至少在 dev 下 `console.warn`，
否则「容器不存在」和「没有数据」永远分不清。

### 29. PG 备库「延迟 3 小时」多半是假象

PostgreSQL 备库的延迟秒数来自 `now() - pg_last_xact_replay_timestamp()`。这个函数返回的是
**最后一次应用事务的时间**，不是「落后多久」。备库空闲（业务低峰、只读实例没流量）时它
可能停在几小时前，直接相减就会报「延迟 10800 秒」，而 `pg_wal_lsn_diff(receive, replay)` 是 0
—— 数据其实是完全同步的。

所以 M3 的判定是：**字节差为 0 时延迟归 0**，字节差才是真相。反过来，只看秒数也会漏掉
「积压了几百 MB 但刚好没有新事务」的情况。

另外 `pg_stat_wal` 是 PG14 才有的视图，PG13 上查它会直接报 `relation does not exist`。
按版本探测而不是按版本号猜：查一次、失败就跳过，跨版本都能跑。

### 30. 假连接测不出「这个列到底存不存在」

PG adapter 的离线回归有 78 项、覆盖了分母为 0、NULL、查询报错、备库空闲各种折算边界，
全绿。连上云上真实实例（PG 18.6）后，**一条指标都没出**。

原因有两条，都是「视图/列名想当然」：

```sql
SELECT SUM(idx_blks_hit) FROM pg_stat_database WHERE datallowconn
--                    ^^^^^^^^^^^^   ^^^^^^^^^^^^
--    pg_stat_database 没有这个列   它在 pg_database 里
```

`idx_blks_hit` / `idx_blks_read` 在 `pg_statio_all_indexes`；`datallowconn` / `datistemplate`
在 `pg_database`。两处都让整条 SQL 报 `column does not exist`，而代码里 `except` 只打了
一条 debug 日志就 `return`，于是**一次丢掉提交数、回滚数、死锁、缓存命中、临时文件 5 个指标**，
页面表现是「这个库什么都没采到」——很容易被误判成连接失败或权限问题。

规则：
1. **假连接只能验证「给定一行怎么折算」，验证不了「列存不存在」**。列名、视图名、函数签名
   必须真机核对，或用 `information_schema.columns` 写断言。
2. 一个 `try` 里塞多个不相关指标 = 一个列名写错，五个指标一起消失。**同源字段合并成一条 SQL
   是为了少往返，但要把「为什么失败」写进日志**（现在是 debug，排查时默认看不到，应该 warn
   或计数）。
3. 真机验证段不要设成「配了环境变量才跑」就完事 —— 它如果从来没跑过，等于没有验收。

### 31. `supports()` 是「目录里声明过」，不是「这个库有没有这个概念」

健康分的未覆盖文案原来这样写：

```python
if not registry.supports(metric, db_type):
    return "该维度不适用"        # ← Oracle 显示「不需要行锁」
```

`supports()` 的实现是「该指标 spec 的 `db_types` 里有没有这个库类型」。Oracle 还没接入
（M5），`db_types` 里自然没有它，于是界面告诉运维「Oracle 不需要行锁」——**把待办说成了结论**。
Oracle 有 `v$lock`、有慢 SQL、有会话，这些概念一个都不缺。

现在的判定分三层，文案各自指向正确的下一步：

| 情况 | 判断依据 | 文案 | 运维该做什么 |
|---|---|---|---|
| 概念不存在 | 显式白名单（MongoDB/Redis 无 SQL 行锁） | 「没有『锁等待』这个概念」 | 什么都不用做 |
| 已接入但没数据 | adapter 的 `EMITS` 含该指标 | 「已接入，但本次未采集到数据」 | 去库里开扩展 / 查流量与权限 |
| 还没接入 | 该库类型无 adapter 或不 EMITS | 「尚未采集（adapter 待接入）」 | 排期写 adapter |

顺带修掉一个真机暴露的静默缺口：`dbm_uptime_seconds` 写在 `EMITS` 里，但 adapter 里
**根本没有采集代码**。离线测试只校验「EMITS ⊂ 注册表」，不校验「EMITS 里每一项都真的有
采集路径」，所以永远是绿的。现在补上 `pg_postmaster_start_time()`，并让真机段断言它出数。

### 32. 没有真机时，「视图名/列名不确定」要设计成降级而不是猜

OceanBase 适配器是本项目第一个**没有真机环境**就交付的 adapter（本机无 Docker、无可连集群）。
OB 的系统视图有三个叠加的不确定性：同一版本内 `V$`（本租户）/ `GV$`（集群）/ `CDB_` /
`__all_virtual_`（内部表）权限不同；4.x 之间改过列名；业务租户通常读不到集群级视图。

如果按「选定一个视图、写死列名」来写，真机上大概率是**整组指标静默消失**（就是第 30 条）。
所以改成两个机制：

| 机制 | 具体做法 | 失败时的表现 |
|---|---|---|
| 候选视图链 | `V$OB_MEMSTORE` → `GV$OB_MEMSTORE`（带 `tenant_id = effective_tenant_id()`）→ 放弃 | 只丢这一组指标 |
| 列名别名 | `_pick(row, "memstore_used", "memstore_size")`，大小写无关 | 只丢这一列对应的指标 |

两条都被假游标精确构造测过（视图抛错 / 列名改小写 / 只有 `GV$` 变体 / 内部表无权限）。
**但这只能保证「不崩、不串味」，保证不了「列语义对不对」** —— 所以文档里显式列了 5 项
必须真机核对的视图/列，并把真机验证写成 `DBM_OB_HOST=... python tests/ob_regression.py`
（未设置时 SKIP，不算通过）。

约定：**没有真机验证的 adapter，交付时必须同时交付「缺口清单」与「须核对项清单」**，
两者都要能被测试断言（`KNOWN_GAPS` ↔ `coverage().missing` 逐项相等）。

### 33. 窗口型数据不能声明成 counter —— 审计表是环形缓冲

`V$OB_SQL_AUDIT` 看着像日志（一条一条追加），很容易顺手写成
`dbm_ob_slow_sql_total` + `rate(...)`。但它是**环形缓冲**：记录会被覆盖、能被
`TRUNCATE`、能被 `alter system set enable_sql_audit=false` 清空 —— 条数会**下降**。

counter 的语义是单调递增，一旦下降：
- `rate()` 算出负值，图表出现向下跳变；
- `increase()` 在 Prometheus 里会当作「counter reset」把整段丢弃，慢 SQL 数直接归 0；
- 告警规则 `> 阈值` 在跳变窗口内随机触发或不触发。

所以这三项（慢 SQL 数 / 错误率 / 排队时间）都是 **gauge + 显式窗口**（近 5 分钟），
名字不带 `_total`。`MetricSpec` 的构造期校验会在 `kind="counter"` 但名字不带 `_total` 时
直接抛错，反过来 gauge 带 `_total` 也抛错 —— 这条约束当初就是为了拦住这类错误。

同理：**窗口内 0 条样本时不输出比例**。审计关闭的实例上，`0%` 错误率会被读成
「一切正常」，而真相是「没有数据」。

### 34. 采集字典的 key 与指标名大小写不一致，等于这个指标永远采不到

Oracle 的 `V$SYSSTAT.NAME` 实际值是 `'DB time'`（混合大小写）。adapter 里为了方便
按名字取值，统一 `name.lower()` 存进字典，但取值处写的是 `stats.get("DB time")` ——
**字典里根本不存在这个 key**，`dbm_query_latency_avg_seconds` 与
`dbm_ora_db_cpu_pct` 的降级路径因此在生产上静默消失，`/metrics` 里只是少两条线，
没有任何报错。

这不是 Oracle 独有的：任何「先规范化 key 再取值」的地方都有这个风险（PG 的
`pg_stat_database` 列名、OB 的 `_pick()` 别名表同理）。所以：
- 取值入口统一收敛成一个 `s(name)`，它内部做 `name.lower()`；
- 回归里**必须有一条断言真的拿到值**（本套件断言「DB CPU 折算 = 8%」），
  光断言「声明了且在 EMITS 里」抓不到这个。

### 35. 唯一键的大小写敏感性不由 Python 决定

`alert_rule_templates` 的唯一键是 `(db_type, name)`，MySQL 默认 collation
（`utf8mb4_general_ci`）**大小写不敏感**。M5 把模板名从 `Undo 表空间告急` 改成
`UNDO 表空间告急` 后，seed 的 Python 侧匹配认为「不存在 → 插入」，数据库却认为
「重复 → 1062 Duplicate entry」，启动直接失败。

修法是把匹配**两侧都 casefold**，而不是改回名字：只要比对规则与数据库的
collation 不一致，任何一次「只改大小写」的编辑都会再炸一次。同类风险在所有
`uq_*` 约束上都存在（用户名、实例名、指标名前缀）。

---

### 36. gauge 不能以 `_total` 结尾，counter 不能不带

`MetricSpec.__post_init__` 会拦两种错：gauge 带 `_total`、counter 不带。
M6 写 Redis 的 key 总数时顺手命名成 `dbm_redis_keys_total` —— 导入期直接抛
`ValueError`，整个后端起不来。

这不是「命名洁癖」：以 `_total` 结尾的值会被下游当成**单调递增**，`rate()`
作用在瞬时值上算出来的数毫无意义（例如 `dbm_redis_keys_total` 上下波动时，
`rate()` 会给出负数，告警「key 增长过快」永远不会触发）。命名错了比少一个
指标更危险，所以校验放在 dataclass 里、导入即失败。

### 37. 采集器的「瞬时值 / 累计值」不能凭印象选

ClickHouse 有两张很像的表：

- `system.metrics`：**瞬时值**（`Query` = 此刻正在跑的查询数）
- `system.events`：**累计计数器**（`Query` = 启动至今的总查询数）

名字完全一样，语义相反。把前者当吞吐算 `rate()` 会得到负值，把后者当瞬时值
画图会画出一条永远上涨的斜线 —— 两者都不会报错，只会让看板变成错的。

同类陷阱：MongoDB 的 `asserts.rollovers`（不是错误计数，求和时要排除）、
Redis 的 `SLOWLOG LEN`（环形缓冲，条数会下降 → 必须 gauge）。

判据只有一条：**这个名字回答的是「现在是多少」还是「总共多少」**，
回答不了就别猜，去找官方文档的字段说明。

### 38. 库自己的「上限」是动态的，别用常量去当分母

MongoDB 的 `connections.available` 是实时余量（`maxIncomingConnections` 默认无限），
Redis 的 `maxmemory=0` 表示不限制。给它们套一个「连接使用率 = 当前/常量」会得到
永远算错的百分比；`maxmemory=0` 时算出来的 0% 更糟 —— 它让「内存告急」告警
永远不会触发。

所以这两处**不声明** `dbm_connections_limit` / 不输出 `memory_used_pct`，
由 adapter 各自给一个诚实的替代（`mongo_connections_used_pct` 用
current+available 做分母）。**分母不存在就不给百分比**，是 M1 立下的规矩。

### 39. 「协议兼容」不等于「引擎相同」—— 哨兵常量会静默制造假覆盖

`canonical.py` 原来只有 `SQL_LIKE`（mysql/tidb/starrocks/doris/oceanbase）一个哨兵，
等于假设「说 MySQL 协议的库，MySQL 的指标都成立」。M7 实测三处塌陷：

- TiDB **没有 InnoDB** → `Innodb_*` 计数器不存在；
- StarRocks / Doris **不支持 `SHOW GLOBAL STATUS`** → MySQLAdapter 第一条 SQL 就失败，
  这两个库从接入至今几乎什么都没采到；
- 三者都没有主从线程 → `repl_thread_up` 是永远的空白 series。

而这一切**都是静默的**：目录页按 `EMITS` 判「已采集」、`coverage` 按 `db_types` 判「适用」，
两者一致就显示 100% 覆盖，图上只是没有线。

修法不是删指标，而是把哨兵拆细：`INNODB_LIKE` / `STATUS_COUNTER_LIKE` /
`MASTER_SLAVE_LIKE` / `REPL_THREAD_LIKE`。**「能表达延迟」不等于「有线程状态」** ——
把 `repl_thread_up` 挂到 `MASTER_SLAVE_LIKE` 会把 oracle/mongodb/clickhouse/dm8
又卷回来，三套旧回归立刻变红（oracle 100% → 97.4%）。

**判断标准**：新增库类型时，不要问「它像不像 MySQL」，要问「这条指标的分母/计数器
在这个库上叫什么」。答不上来就别声明，放进 `KNOWN_GAPS`。

### 40. `bool("false")` 是 `True` —— 字符串布尔值必须显式解析

StarRocks / Doris 的 `SHOW PROC '/backends'` 里 `Alive` 是字符串 `"true"` / `"false"`。
`if row["Alive"]:` 会把 `"false"` 判成真，于是「BE 全挂了」显示成 0 个 down ——
故障被解析成健康。M6 的 Redis `aof_enabled` 是同一类坑。

`"8.23 %"` 这种带百分号的字符串同理：`float()` 抛异常 → 被 `_flt` 的兜底吞掉 →
静默没有这个指标。**凡是「人类可读视图」的返回值，都要先过专门的解析器**
（`parse_percent` / `parse_size` / `_truthy`），并且各写一条断言。

### 41. 同一张视图的多种形态，只能按语义模糊匹配

`SHOW PROC '/cluster_balance'` 见过三种真实形态：
列名就是键（`{"<pending>": 3}`）、两列表（`{"Item": "PendingTabletNum", "Count": 5}`）、
下划线键（`pending_tablet`）。写死行号或列名，会在版本升级后**静默取到别的数字**
（不是报错，是取错）。所以先看列名含不含 `pending`，再看第一列的**值**含不含 `pending`，
两条都不中就不输出 —— 宁可缺一个指标，不可给一个错的值。

### 42. `EMITS` 是手写常量，不是事实 —— 覆盖率会替它撒谎

`coverage()` 按 `EMITS` 算，而 `EMITS` 是人手抄的。字段名写错时，查询报错被降级链
吞掉，`EMITS` 照旧声明「已实现」，覆盖率继续显示 100%。2026-11-28 真机核对时，
TiDB 的 32 项声明里 18 项依赖 `SHOW GLOBAL STATUS` 的变量，而 8.5 上这些变量
**整体不存在**（`LIKE 'X'` 返回空集而非报错），真机只采到 9 项，覆盖率却一直是 97%。

规矩：
- 新增 adapter 必须跑一次真机（`tests/real_env_verify.py`），只看离线回归会长期骗自己；
- 该库拿不到的指标放 `KNOWN_GAPS`，不要留在 `EMITS` 里「先占个位」；
- 报告里分开写「能力覆盖」与「本次实采」，两者差一截是正常的（条件性缺失）。

### 43. 单位换算只能有一处：adapter 输出 0~1，promql 负责 ×100

`unit="ratio"` 的语义是 0~1。趋势层 promql 统一写了 `dbm_xxx * 100`，模板阈值也就
按百分比写（`gt 20`、`lt 99`）。如果 adapter 里再乘一次：

- 回滚率 0.0632 → 6.32 → promql → 632 → `gt 20` **永久触发**；
- 命中率 0.99 → 99 → promql → 9900 → `lt 99` **永不触发**（看起来一直很健康）。

PG / Oracle 的 `rollback_ratio` 就这样错了很久，而 `pg_regression` 里断言的是
`0.99`、`oracle_regression` 断的是 `9.09` —— 离线回归把错误口径固化成了预期。
新增比率类指标时，先搜 `grep '* 100' adapters/`，确认没有第二处换算。

### 44. 驱动版本没钉住传递依赖，等于没钉

`requirements.txt` 写了 `motor==3.4.0`，但没写 `pymongo`。pip 解析到 `pymongo 4.17`
后 motor 3.4 直接 `ImportError: cannot import name '_QUERY_OPTIONS'`，MongoDB 的
查询页、监控、采集**同时失效**；又因为 `db_executor` 是在函数内 `import motor`，
应用启动完全正常。

- 钉库时把它的**主要传递依赖范围**一起写上（`pymongo>=4.9,<5.0`）；
- 驱动缺失/版本冲突要在 `adapter_for()` 里降级，别让它变成 `dbm_up=0`；
- 这类问题离线回归永远测不出（测试喂假客户端），只能靠真机跑一次。

### 45. 「查询返回 0 行」和「查询不支持」在 SQL 层长得一模一样

TiDB 8.5 的 `SHOW GLOBAL STATUS LIKE 'Questions'` 返回**空集**而不是报错；OB 4.4 的
`information_schema.TABLES.data_length` **恒为 0**。两种情况都不会抛异常，代码会
把它们当成「这次没采到」或「值是 0」，于是：

- TiDB 的 QPS 类指标静默消失，覆盖率仍 97%；
- OB 的 `dbm_disk_used_bytes = 0`，等于宣称「库是空的」，容量趋势画出断崖。

规矩：**「测到的 0」要输出，「取不到」不输出，「不支持」要进缺口清单**。
判据不是值本身，而是「查询是否成功 + 语义上该字段是否被这个版本填充」
（OB 的判法是「有表却算出 0 字节」）。

### 46. 局部导入遮蔽同名变量：策略失效，报错却是「请检查 SQL 语法」

`query.py` 里已经有 `policy = await _resolve_policy(...)`，函数内又写了
`from core import access_policy as policy` —— 后者把**策略对象**换成了**模块**，
下一行 `policy.check(sql)` 直接 `AttributeError: module has no attribute 'check'`，
被兜底 `except` 转成「请检查 SQL 语法和数据库连接」。

- 局部导入用带前缀的别名（`env_policy`），别撞已有变量名；
- 兜底 `except` 必须 `logger.exception`，否则真实异常永远藏在 400 后面；
- 这个 bug 是新加的日志才暴露的 —— **异常被吞是排查成本的放大器**。

### 47. 验收用例泄漏状态，会让不相关套件连环红

`p1_p4_e2e_acceptance` 的拓扑段失败后留下一条 (2→1) 关系，第二次跑时拓扑已存在、
断言按「新建」预期写，于是**次次失败**；残留关系还让告警风暴合并把集群根算成实例 2，
另外两个套件跟着红。

- 用例自己造的数据，开跑前先清一遍（幂等起点），结束 `try/finally` 收尾；
- 只删自己造的那部分（按两点之间的边删），别 `TRUNCATE` 整表；
- 「一次失败 → 永远失败」是测试最坏的形态，比不稳定更误导人。

### 48. `except: pass` 会把「脱敏失败」变成「返回明文」

`apply_masking_to_result` 原来对列位越界 `continue`，外层再 `except Exception: pass`，
结果是：规则命中、明文返回、接口 200、审计记「已脱敏」。**这比不脱敏更危险**，
因为没人会去查。

规矩：安全相关处理失败必须**整次失败**（抛 `MaskingUnavailable` → 403），
不允许降级成「原样返回」。

### 49. VictoriaMetrics 会被系统悄悄回收（brew services 没有 KeepAlive）

`brew services` 生成的 plist 没有 `KeepAlive`，进程被回收后不会自愈；而每次
`brew services start/restart` 都会**重写 plist**，手加的 `KeepAlive` 会被冲掉。

改成独立 LaunchAgent（`~/Library/LaunchAgents/local.dbm.victoriametrics.plist`，
`KeepAlive=true` + `ThrottleInterval=10`），先 `brew services stop victoriametrics`
再 bootstrap。验证方式：`kill -9` 后 10s 内新 PID 起来且 `/health` 200。
**以后不要再用 brew services 管 VM。**

### 50. MySQL 8.4 直接删了 `SHOW MASTER STATUS`，不是「废弃」是「不认」

8.2 标废弃、8.4 移除，换成了 `SHOW BINARY LOG STATUS`。升级到 8.4 的实例上再发旧语句，
拿到的是 `(1064, ... near 'MASTER STATUS')` —— 一个看着像 SQL 写错了的语法错误，
排查方向很容易拐到拼接字符串上去。

统一走 `services/mysql_compat.py`：**先新后旧、谁成功用谁**，不按版本号猜
（云托管、Percona、MariaDB 报的版本和实际语法并不总对得上）。两条都不认时返回 `None`
由调用方降级 —— binlog 位点只是附带信息，不该让「列文件」整个 500。
同类注意：`SHOW SLAVE STATUS` 在 8.4 里也已被 `SHOW REPLICA STATUS` 取代。

### 51. `aiomysql.connect` 是协程，写进同步 `_get_version` 等于「永远走兜底值」

`replication_service._get_version` 原来是同步函数：`connection = aiomysql.connect(...)`
配 `with connection.cursor():`。协程没有 `cursor`，`with` 立刻抛 AttributeError，
被 `except` 吞成 `return "5.7.0"`。后果不是报错而是**静默降级**：

- 所有实例都被当成 5.7 → `is_8plus` 永远 False → 8.0 才有的分支（`SHOW REPLICA STATUS`、
  `performance_schema.replication_connection_configuration` 拉从库）一次都没跑过；
- 接口 200、字段齐全，只有「复制拓扑永远没有从库」这一条对不上。

同一处还有 `SELECT VERSION() as version` 却取 `row.get("Version")` 的大小写不匹配，
两个坑叠在一起，谁都看不出根因。**异步客户端不许出现在同步函数里**；
`except` 兜底返回默认值时，至少把默认值写进日志。

### 52. 「这个功能还没做」不能凭记忆说，先 ls 一遍

本轮被要求「从 `/changes` 前端开始做」，而记忆里的待办写着「后端完整但无前端页」。
实际 `ChangeTimelineView.vue` 已有 508 行、菜单入口也早就在 `WorkspaceLayout` 里挂好。
按旧结论动手，最可能的结局是把一个能用的页面重写一遍，顺手丢掉原有交互
（补录时间、人工来源白名单、加载更多这些细节都是有过思考的）。

**待办清单会过期，代码不会。** 动手前先 `ls` + 读文件确认，成本 10 秒；
凭一句记忆重写，成本是一下午加一轮回归。

### 53. 时间轴只画变更，等于只给了一半事实

变更表本身没错，问题是「值班人看到 17:02 发版」和「17:05 开始告警」是两屏内容，
得自己在脑子里对齐。所以把告警并到同一条轴上是必要的，但**口径比实现更容易错**：

- 变更**之前**的告警不算关联 —— 那往往正是「出事了才去改配置」的证据，算成诱因等于把因果讲反；
- 平台级变更（`instance_id` 为空）不关联 —— 归不到实例，硬猜一个就是编故事；
- 文案只写「其后 30 分钟 N 条告警」，不写「由此导致」—— 时间相邻 ≠ 因果，页面给事实，不替人下结论；
- 只有告警、没有变更时必须显式说一句「这段时间没有任何变更记录」——
  否则「0 条变更 + 6 条告警」会被读成「没人动过东西」，恰好相反。

同时：`include_alerts` 关闭时关联计数必须一并归零。只关渲染不关数字，
是那种「看起来坏了一半」的 bug —— 界面干净了，徽标还在。

### 54. VictoriaMetrics 的保留期默认只有 1 个月，而且它「静默地删」

`-retentionPeriod` 默认值是 `1`（月），且**每过一次保留期就自动删除过期分区**，
日志只在 debug 级别留一句。后果不是报错，是三个月后打开容量预测，
发现所有实例都显示「历史数据不足，无法预测」—— 而人会以为是指标没在采。

同时它**删文件删得很凶**：分区过期时 rename 成 `<dir>.delete-this-dir` 再整棵删除，
启动时还会清空 `tmp/searchResults`。在受限环境里跑，这些 unlink/rename 会被拒，
表现是启动几秒后 `panic: FATAL: cannot remove ...`，看起来像存储损坏，其实数据完好
（本机实测：同样的 data 目录，放开权限后 `rowsCount: 91660466` 正常打开）。

现行口径（2026-12-10 定）：

| 项 | 值 | 理由 |
|---|---|---|
| 数据目录 | `/opt/homebrew/var/victoriametrics-data` | 12-01 以来的活数据都在这里（含 2026_11/2026_12）；`dbmanager/.data/victoriametrics` 是 10—11 月的旧目录，已停用 |
| 保留期 | `12` 个月 | 容量预测看 30/90 天，季节性检测要 3-6 个月同环比；按当前量级约 400MB/年 |
| 去重 | `-dedup.minScrapeInterval=15s` | 必须与 `scrape.yml` 的抓取间隔一致，否则重复抓取被当两个样本，`rate()` 直接翻倍 |
| 启动 | `./scripts/start-vm.sh -d`（或 LaunchAgent 登录拉起） | 见下 |

**为什么保留脚本启停、没有只靠 brew services / launchd**：
本机 `launchctl bootstrap` 对**任何** plist 都返回
`Bootstrap failed: 5: Input/output error`（拿系统自带的 `com.apple.screencapture.plist`
试过，同样失败），是整套 gui domain 拒绝新注册，与配置写法无关；`brew services`
走同一条路径，必然同错。所以：`~/Library/LaunchAgents/local.dbm.victoriametrics.plist`
负责下次登录自动拉起，脚本负责「现在就起来」。

**排查时先看这三处，别急着重建存储**：`/health` 是否有响应 → `curl :8428/flags`
确认 `retentionPeriod` 实际值 → `data/small` 下的分区月份是否覆盖你要的时间范围。
数据在 `small` 里，`data/big` 常常是空的合并产物，别有「big 是空的就等于数据没了」的误判。

### 55. 「误报率 0%」和「误报率算不出来」在报表上长得一模一样

做质量看板时，最容易的错是把误报率写成 `误报数 / 总事件数`。没人判过的告警会全部落进
分母，于是「100 条告警一条都没人看过」显示成 0% 误报 —— 一个恰恰相反的好成绩。

修法是两层，缺一层都不够：

1. **字段三态**。`false_positive` 是 `NULL / True / False`，不是 `DEFAULT 0`。
   给默认值 0 会让迁移那一刻的历史事件全部变成「已判定且真实」，之后所有统计都建立在假前提上。
2. **分母只算已判定**，未判定单列 `unjudged`，并且把 `judged_coverage_pct` 一起返回 ——
   「40% 误报率」建立在 5 条还是 500 条样本上，性质完全不同。

对应的空样本约定：算不出来返回 `None`，前端显示「未判定」，**不返回 0**。0 会被读成
「表现很好」，`None` 只会被读成「还没数据」。

### 56. `for_seconds = 0` 会让 MTTD 恒等于 0 秒

事件创建时 `first_hit_at = fired_at = now`，所以「触发 - 首次越界」直接是 0。
把这类样本混进检出时延的分母，一个全是立即触发规则的实例会得到「MTTD = 0 秒」——
报表上看起来检测能力完美，实际只是规则没设抖动门限。

现行做法：0 秒样本单独计 `immediate_triggers`，不进均值/P50/P90 的分母，页面在
「口径说明」里写明总数。同时把话说全：这个指标相对故障真实发生还有 0~45s 的固定盲区，
它**不是**教科书 MTTD，精确值需要业务侧故障时间戳。

同理，负的时间差（`fired_at < first_hit_at`，时钟回拨或写入顺序错）直接丢弃并计数
`invalid_timestamp_samples`。取绝对值能把统计修好看，代价是把写入侧的缺陷永久藏起来。

### 57. 静默做在通知层，等于每条告警都真发过一次

需求写的是「维护窗口内不打扰」，最省事的实现是在 webhook 前加个 if：查到有生效窗口
就把这一条吞掉。问题是**事件和通知是两条独立的路**——吞掉通知，事件照样是 `firing`，
于是窗口结束后「有哪些告警被压住了」无从查证，只能凭记忆回答。

正确位置是评估器：`RuleEvaluator.evaluate_once()` 每轮开头把窗口快照读一次，
转 `firing` 时判定并写 `silenced / silence_window_id / silence_window_name`，
事件照常落库，只是 `to_notify` 里不放它。这样「静默了什么」是一条 SQL 的事。

配套的两件事同样不能省：①窗口结束后对仍 `firing` 的静默事件补发一次（故障不会因为
你关着门就消失）；②风暴合并的父事件也要判定静默——只静默子事件，一次「合并成 1 条」
就把静默绕过去了，窗口期反而必收到 1 条推送。

### 58. `LIKE '__%'` 里的下划线是通配符，不是字面量

清理自测数据时用 `where name like '__mw%'` 想匹配 `__mw_live__` 这类临时名，
结果 `_` 匹配任意单字符、`__%` 等于「至少 2 个字符」—— 查出来是全表。
先按这个数确认「已清理干净」，会得到一个「61 条残留」的假警报（或反过来，
用 `like '__%'` 判定「已清空」时刚好 0 行，掩盖真实残留）。

要么写 `LIKE '\_\_mw%'`，要么直接按业务字段过滤（这次的 `%自测%`）。
这类错在清理脚本里最危险：它只影响「验证清理」这一步，不影响清理本身，
所以看到的数字永远像是环境问题。

### 59. 升级按「发现该升级了」推进，会让级别永久落后

第一版扫描器是增量的：每 30s 看一次 `escalation_step`，到点就 +1 并发消息。
机器休眠 40 分钟再醒来，这一轮只会从第 1 级走到第 2 级——**告警已经烧了 40 分钟，
值班人收到的却是「第一级：提醒一下」**。进程重启同理，`due_at` 早就过了，
但没人知道它过了多久。

修法是把升级定义成**绝对时刻的函数**：`due(step) = started_at + step.delay`，
每轮扫到就把「按现在该在第几级」算出来，与已执行级数取差。这样休眠、重启、
时钟跳变都只是「本轮差得多一点」，不会累积成永久偏移。

跨多级时只发**最新一级**，中间各级写 `outcome=missed` 日志。停机 40 分钟醒来补发
4 条「该升级了」是纯噪音——用户需要的唯一信息是「现在到第几级、该谁处理」。

### 60. 「同一目标」的判定不能用「上次发送成功」

重复打扰保护最初写成「如果上次 `outcome=sent` 且目标相同，则跳过」。看起来合理，
实际上把渠道故障和人员重复混成了一件：webhook 超时（`send_failed`）时上次不算成功，
于是下一级继续发给**同一个**值班人，只是换了个渠道。

判定基准应该是「上次有没有解析到目标」，`sent / send_failed / no_channel` 都算解析到了；
只有 `unresolved_target`（策略指向的用户被删了、排班当期无人）才允许下一级接手。
渠道问题要靠渠道解决，靠升级解决只会把同一条消息推给更多无关的人。

### 61. 只 import 单个模型模块，跑测试会 `NoReferencedTableError: users`

`models/alert.py` 里的 `ForeignKey("users.id")` 需要 `User` 这个模型先被导入注册，
否则 SQLAlchemy 在 `mapper` 配置阶段找不到 `users` 表，报的不是「缺外键」而是
`NoReferencedTableError`，且堆栈指向完全无关的行。

以前各测试都是 `import models` 顺带把整包加载了，所以从没暴露。写
`oncall_escalation_regression.py` 时为了少加载，只 `from models.alert import AlertEvent`，
立刻炸。修法是让 `models/__init__.py` 显式导入全部模型（顺带解决 `create_all` 漏表）。
测试里请一律 `import models`，不要图快只导子模块。

### 62. `on_fail=continue` 里 `return` 早了，下一步永远不跑

失败策略分支最初写成「处理完当前步 → `return run`」：`stop`/`abort` 这样收尾没问题，
但 `continue` 的本意是「记下失败继续往下」，`return` 之后 `advance()` 的 `while` 循环
再也进不去 —— 页面表现是运行卡在 `running`、`current_step` 已经加一、下一步一直 `pending`。
修法是把 `_apply_on_fail` 改成返回 `bool`（是否继续），调用点按 `if keep_going: continue` 分流。

同一个函数里还有第二处：`abort` 只改了 run 的状态，没把后续步骤标 `skipped`，
于是界面剩下的步骤全显示「待执行」，看起来随时会自己跑起来。
**状态机里「终止」这个词必须落到两个层面：run 停 + 剩余步骤有终态**，只做一半等于骗人。

### 63. 剧本的等待步骤不能用 `asyncio.sleep`

最直观的写法是 `await asyncio.sleep(300)`，代价是：占住事件循环（同一进程的接口全部变慢）、
进程重启后计时归零（等 300 秒的步骤永远等不完）、无法取消。
做法是把等待拆成「状态 + 下次到期时间」：`step_runs.status=waiting` +
`runs.next_due_at`，`await` 立刻返回，由 10s 一次的扫描器 `scan_once()` 续跑。
`wait` 和 `verify` 都要走这条路径，`verify` 的续跑里再复查条件（`_resume_waiting`）。

### 64. 并发抢租约不能「INSERT IGNORE 再 UPDATE」——直接死锁 1213

第一版 `acquire_instance_lease`：先 `INSERT IGNORE`（撞唯一键时持 S 锁），没插进去再
条件 `UPDATE`（要 S→X 升级）。两个请求同时抢同一行实例：互相持有 S 锁又都要 X 锁，
MySQL 直接回 `1213 Deadlock found`。
改成单条 `INSERT ... ON DUPLICATE KEY UPDATE`，条件写在每列的 `IF(expires_at <= :now OR workflow_id = :wid, 新值, 旧值)` 里。
**赋值顺序有讲究**：MySQL 从左到右求值，改过的列后续 `IF` 会读到新值 ——
- 实例租约：条件里出现 `workflow_id`，所以先改 `lease_token`（不在条件里），`workflow_id` 之后改不会出错；
- 选主租约（`leader_service._SQL_ACQUIRE`）：条件里出现 `owner_token`，就必须**先**改 `owner_token`，
  后面的 `IF(owner_token = :owner …)` 才能对自己为真、对别人为假。
判「是否抢到」不看 rowcount，而是更新后 `SELECT` 回来比对 token/owner。

### 65. 人工对账的幂等标记，写和查必须是同一句话

服务写进 `execution_result` 的是 `执行成功（人工核对：…；操作人 admin）`，而幂等判断最初查的是
`"[人工核对]"` —— 字面不一致，于是「同结论重复核对」永远进 409 分支，幂等形同虚设，测试直接抓出来。
教训：凡是靠字符串标记做状态判定的地方，抽成常量或至少让写和查共用同一个片段；否则改文案就坏逻辑。

### 66. 多 worker 下「进程内锁 + 唯一键」兜不住后台任务

`Dockerfile` 原来 `--workers 2`，`start_prod.sh` 按 `CPU核数*2+1` 起 worker；每个 worker 的 lifespan
都会 `RuleEvaluator.start / EscalationService.start / PlaybookRunner.start / …` 全套注册一遍。
APScheduler 的 `max_instances=1` 只是**进程内**限制，跨进程无效；唯一键也只保佑少数表 ——
告警评估会跑 N 遍、升级会被 N 个进程各推一步、同一事件可能通知 N 次。
做法：`scheduler_leases` 表 + `LeaderGuard` 选主，只有 leader 调 `_start_background_jobs()`；
follower 定期重试抢，leader 挂了（TTL 60s 过期）follower 接管。部署默认同时改成单 worker 兜底。
边界写明：租约丢失时不自动停掉已在跑的任务（丢租约通常意味着数据库不可达），日志报错要重启确认。

### 67. binlog 回读的两个「想当然」：列名与行镜像

- `BinLogStreamReader` 不传 `use_column_name_cache=True` 时，`rows` 里的键是
  `UNKNOWN_COL0 / UNKNOWN_COL1 …` 而不是列名；开了缓存若账号缺控制连接权限也会失败 ——
  做法：先开缓存，失败退回并用 `information_schema.COLUMNS` 的 `ORDINAL_POSITION`
  把 `UNKNOWN_COL<n>` 映回列名。
- `binlog_row_image=MINIMAL` 时 UPDATE/DELETE 只带主键与变更列：DELETE 无法还原整行，
  UPDATE 的 before 缺未变更列。必须校验 `binlog_row_image=FULL`，否则直接 `unavailable`。
- 生成列（`EXTRA` 含 `GENERATED`）也会出现在行事件里，写进 `UPDATE ... SET` 会 3105 报错，
  须按元数据排除。
- `SHOW MASTER STATUS` 在 8.4 已移除（走 `mysql_compat.fetch_binlog_status`）；
  事件位点在 `event.packet.log_pos`（`event.log_pos` 属性不存在）。

### 68. 选主测试别和运行中的后端抢同一行租约

`scheduler_leases` 只有一行（`name='aiops_background'`）。测试用例去抢/续/接管这一行时，
正在跑的后端（或测试进程内另一个 Guard）会持续续租，于是「follower 接管」用例偶发失败，
而且**单独跑通过、全量跑失败**。做法：`try_acquire / release / LeaderGuard` 都带
`lease_name`（默认 `LEASE_NAME`），测试用独立租约名，结束后按自己的名字清理，不碰生产行。

### 69. 快照类字段的三个边界：截断、大字段、老数据

- **截断不能改结论**：`review_snapshot.hits` 截到 200 条，但 `risk_level` / `action` 必须取
  完整评估结果。若「先截断再算结论」，高危单会因为截断看起来变温和。
- **大字段不进列表**：`review_snapshot` 只在详情/创建/回滚响应返回；列表接口带上了，
  一页 20 张单就是几 MB JSON。前端列表点开详情时补拉一次完整详情。
- **老数据不补造**：`review_snapshot IS NULL` 的工单不靠「现在重跑一遍评估」补快照 ——
  规则早改了，补出来的是今天规则的判定，冒充当年留痕比没有更危险。前端按创建时间分文案。
- `ruleset_digest` 覆盖整张生效规则集，不只命中项；否则新增一条规则时旧单摘要不变，
  「当时规则集是否不同」答不上来。

### 70. 知识库种子「分类非空就跳过」让老库永远缺新文档

`init_knowledge_data` 最初只有 `COUNT(categories) > 0 → return`：新库正常，**已初始化的老库再也不会导入**
后续新增的文章。实测种子 82 篇而库里只有 75 篇，差 7 篇静默缺失；这次加「分片键设计专题」若沿用旧逻辑，
线上老库根本看不到新模块。
做法：改为每次启动按 `(category_id, section_id, title)` 差量补齐（已有内容原样保留、不覆盖），
并加 MySQL `GET_LOCK('dbm_kb_seed', 30)` 串行化——多 worker 的 lifespan 会同时进入，先查后插在并发下会插两份。
**锁要用独立连接持有**（`bind.connect()` 开的 `lock_conn`）：`session.commit()` 会把连接还回池，
之后在同 session 上 `RELEASE_LOCK` 可能落到另一条连接，而 MySQL 只认持有锁的那条连接 → 锁泄漏。
`finally` 里先 `RELEASE_LOCK` 再关 `lock_conn`（关连接本身也会释放锁）；非 MySQL 场景捕获异常退回无锁执行。
专题分类的章节与数据库分类不同（行业章节 vs 通用四章），用 `CATEGORY_SECTION_DEFS` 按分类覆盖。

### 71. Token 作用域要靠「全局守卫」而不是各接口自觉

只在个别端点里判断 Token 权限，漏一个接口就全开。做法：路由层 `api_router` 挂一次
`Depends(enforce_token_scope)`，只对 `dbm_` 前缀的 Authorization 生效（浏览器会话 JWT 不受影响），
统一处理三件事：禁止管理 Token（否则只读 Token 能给自己提权）、只读 Token 只放行 GET/HEAD/OPTIONS
与 `/query/execute|explain|export` 三个只读 POST、带 `instance_ids` 时从路径/query/JSON body 提取实例越界即拒。
签发端再加一道「Token 不能签发 Token」，导出与 EXPLAIN 补 `allowed_instance` 校验。
别把 token 的 scope 挂在 ORM `user` 对象上（session 内共享，会污染其他代码），挂 `request.state`。

### 72. 限流/失败计数「先抛异常再提交」等于没记

登录失败分支里若直接 `raise HTTPException(401)` 而不先 `await db.commit()`，`get_db` 依赖退出时回滚，
刚写入的失败计数随事务一起消失 —— 表现是限流永不触发、第 6 次依然 401。
做法：计数写入后显式 `commit` 再抛错；并发下用 `INSERT ... ON DUPLICATE KEY UPDATE` 原子累加，
不要「先查再写」。吊销表写入用 `begin_nested()` 保存点，避免并发 `IntegrityError` 回滚掉同请求的其它修改。
匿名失败写审计时 `user_id` 为 NULL，所以 `audit_logs.user_id` 必须可空、用户名缺省写 `anonymous`，
否则审计写入失败把 401 变成 500。客户端 IP 仅在 `TRUST_PROXY_HEADERS` 且直连对端在 `TRUSTED_PROXIES`
时采信 XFF，否则任何人伪造 `X-Forwarded-For` 都能绕过限流。

### 73. 登出只黑名单当前 access token 挡不住 refresh

只把 access token 加黑名单，攻击者拿 refresh 仍能换新 token。做法：`users.token_version` + JWT 写 `ver`，
登出递增版本号，`get_current_user` 与 `/auth/refresh` 都校验 `ver == user.token_version`，一次登出全部失效；
refresh 轮换时把旧 refresh 写入黑名单防重放。黑名单存库（`token_revocations`）而不是进程内 set，
多 worker / 重启都不失忆。

### 74. OIDC 的 state 与「回调直接发 token」都不该无状态

- state 必须与浏览器绑定：authorize 时把 `state` 哈希与 HttpOnly Cookie 的绑定值哈希一起落库，
  回调先用 `hmac.compare_digest` 比对 Cookie，再原子 DELETE 消费（`rowcount==1` 才算有效），消费后立即 commit；
  否则 state 可被重放 / 攻击者能把自己的 state 塞给受害者。
- 重定向跳回前端时不能在 URL 上直接带 JWT（会进日志/Referer）：改为签发 60 秒一次性 `login_code`，
  前端拿 code 调 `POST /sso/oidc/exchange` 换 Token；消费用条件 UPDATE `WHERE consumed_at IS NULL` 保证并发唯一。
- 跳转目标只能是站内相对路径（拒绝 `//host`），外域必须显式配置 `SSO_ALLOWED_REDIRECT_ORIGINS`。

### 75. 数据库连接 SSRF 防护要区分「谁能连内网」

用户填的实例地址会真的发起连接，只拦 `127.0.0.1` 挡不住 `169.254.169.254` 云元数据、私网段和 DNS 解析到内网。
做法：`core/net_guard.py::validate_db_host` —— 元数据地址所有角色拒；非 admin 用 `getaddrinfo` 解析后要求
每个 IP 都是公网（`is_global` 且非 private/loopback/link_local/multicast/reserved/unspecified）；admin 可连私网但拒链路本地。
白名单 `DB_ALLOWED_HOSTS` 支持下主机名/IP/CIDR 供内网部署放开。前端看到的错误统一映射成中文提示，
底层异常只进 `logger.warning`（原样回显会泄露内网拓扑）。DNS rebinding 属已知残余风险。

### 76. 「只读 SQL」不能只看开头是不是 SELECT

ChatOps 查 SQL 原来用 `startswith("select")` 之类判断，被 `SELECT ... INTO OUTFILE`、`LOAD_FILE()`、
`SLEEP()/BENCHMARK()`、`FOR UPDATE`、`WITH ... DELETE` 轻松绕过。做法：统一走
`core/sql_safety.py::ensure_readonly_sql`（掩码字符串/注释后再检测上述模式），并叠加
`data_access_policy.resolve` → `policy.check`（表列范围 + 行过滤改写）→ 执行改写后 SQL → `policy.mask`（脱敏），
策略判断失败即拒，审计 detail 记录策略描述。


### 77. 管理员直连运维区 = 「prod 写操作必须走工单」被绕过

`/ops/{id}/ddl/start`（gh-ost）和 `/ops/{id}/archive/run`（归档，`delete_after` 会真的 DELETE 源数据）
都是**管理员专属**，不是「任何人能点」——但正因为是管理员，反而绕开了 `require_workflow(env)`
这条 prod/staging 门禁：不进工单、不过审核规则、不留审计、不进变更时间轴。修复三件事：
1. 两个写入口统一 `ensure_direct_ops_allowed(instance)`：staging/prod（含未知/空 env，按 prod 处理）403
   并提示走工单；dev/test 才允许直连。
2. 发起/取消都写 `audit_logs`（`action_type=ddl|archive`）与 `change_events`（完成/失败也在后台补一条）；
   审计写入失败只记日志不阻断主流程，但必须先 commit 再返回。
3. `--alter` 片段走 `core/sql_safety.validate_ghost_alter`（剥掉可选 `ALTER TABLE t` 前缀，禁分号/注释/
   控制字符/`DROP TABLE`/`TRUNCATE TABLE` 等整对象语句，起始词必须在允许子句表内）；`gh_ost_path`
   只接受白名单路径（`GH_OST_PATH` 或 `/usr/local/bin`、`/usr/bin`、`/opt/gh-ost`），否则等于让请求指定任意二进制。
注意 `archive/run` 原来在请求内同步跑完才返回：长归档占着 HTTP 连接、失败重试还会因 `archived` 不增而死循环；
现在改为后台 asyncio 任务立即返回 running，进度/结果走状态接口。

### 78. 长任务状态别放进程内字典（DDL / 归档重演限流旧坑）

`DDLService._tasks` / `ArchiveService._tasks` 与登录限流曾是同一个毛病：重启状态全丢、多 worker
互相看不见也取消不了。统一落 `ops_tasks`（`kind=ddl|archive`，`params/state` 存 JSON，**不存密码**），
约定：
- 执行方每 ~1 秒（DDL）或每批（归档）刷新 `heartbeat_at`；启动时 `reconcile_stale_tasks()` 把心跳超时
  （默认 300s）的任务标 `unknown`（DDL）/ `interrupted`（归档），心跳新鲜的（别的 worker 在跑）绝不动。
- 终态/进度写入带 `only_if_active`（WHERE status 仍为活动态）：避免「刚取消，后台进程退出又把状态写回 failed」。
- 取消是写库：DDL 同机杀 pid；归档本进程无 runner 直接置 `cancelled`，有 runner 置 `cancelling`，
  归档循环在**每个批次边界读库**感知取消，所以跨 worker 也生效。
- 心跳/进度更新失败只记日志，不让「状态写不进去」把正在跑的任务打断。

### 79. PG 工单：异步驱动返回串与 DDL 限定符

- `asyncpg` 的 `connection.execute()` 对 DML 返回 `"INSERT 0 1"` / `"UPDATE 3"`，对 DDL 只返回
  `"ALTER TABLE"` 这类无行数文本；直接 `int(result.split()[-1])` 会在 DDL 上抛 `ValueError`，
  把**已经执行成功**的 DDL 误报成失败。只有末段是纯数字时才取影响行数，否则为 0。
- PG 没有与 MySQL binlog 等价的「前后行镜像」变更捕获：DML 回滚预案明确 `unavailable`
  并在 reason 里说明；DDL 仍用执行前后结构快照对比生成反向 DDL。
- `schema_diff._qual` 对 postgres 家族不能拿 `TableSnap.database`（PG 采集里存的是**库名**）
  拼 `db.table` —— PG 的库名不能当 schema 限定符，SQL 会报 relation does not exist；
  统一落到默认 schema `"public"`。回滚解析同样要认双引号标识符、`schema.table` 与
  `ALTER TABLE ONLY` / `CREATE INDEX IF NOT EXISTS`。

### 80. CI 只读审核：Token 守卫的大请求体盲区与「抽取失败≠通过」

- `core/token_guard.py` 的实例范围校验只嗅探 `Content-Length <= 256KB` 的 JSON 请求体
  （避免为每个写请求读大 body）。新增 `/sql-rules/audit` 这类可接收 MB 级脚本的端点
  时，必须在端点内用 `db.info["token_ctx"]` 的 `instance_ids` 再校验一次，否则大 body
  能绕过实例范围限制。
- 只读 Token 允许调用该 POST：加到 `_READONLY_POST_PATHS`；端点本身只做规则判定，
  不执行 SQL、不碰业务库。
- 批量审核里「没命中规则」不等于通过：空文件/纯注释、未闭合引号/注释、括号不平衡、
  未知语句起始词、MyBatis XML 解析失败或找不到语句块，都要落 `action="error"`，
  再由汇总把 error 视为阻断（不能静默算 pass）。
- MyBatis 抽取：`<where>`→`WHERE`、`<set>`→`SET`、`<trim prefix>`、`<include refid>`
  内联同文件 `<sql>`、`<foreach open/close>` 展开、`<choose>` 各分支全部展开；否则
  `DELETE FROM t <where>...` 会被误判成「无 WHERE 删除」。
- 审计 `action_type="sql_audit"`，detail 只存文件名/计数/结论（JSON 截断），`sql_text`
  留空；响应里的语句只回截断预览（200 字符）。

### 81. sqlglot 只能当影子，不能当放行依据

- `services/sql_shadow.py`：sqlglot 是可选依赖（`requirements.txt` 已列但允许缺失），
  惰性导入；缺失/解析异常只计数（`shadow_unavailable` / `shadow_parse_error`），
  绝不让异常冒到主链路。
- 契约是**失败闭合**：`extract_refs()` 仅在 sqlglot 可用且解析成功时 `unparsed=False`；
  失败/缺依赖一律 `unparsed=True`。当前阶段只做影子：`record()` 对比语句类型 /
  表集合 / 列集合，差异只进日志与内存统计（`GET /sql-rules/shadow-stats`），
  **不改变任何现有放行/拒绝判定**。
- 影子挂在 `/sql-rules/test` 与 `/sql-rules/audit`（规则分类先覆盖）；列权限 / 行过滤 /
  导出链路暂不接，别把影子结果直接拿去判定。
- sqlglot AST 口径要对齐现有 `classify`：`WITH ... SELECT` 里的 CTE 名要从表集合里
  剔除（否则把 CTE 当真实表）；`EXPLAIN SELECT` 需下钻 `Describe/Explain.this` 取内层
  类型；`REPLACE` 会回落 `Command`（legacy 也归 OTHER，不算差异）。

### 82. ChatOps 工单审批：指令歧义、确认落库与单次消费

- `审批 <arg>` 必须按前缀分流：`审批 WF123` 是工单审批，`审批 12` 仍是 AI 处置动作审批
  （`chatops_workflow.is_prefixed_wf_ref`）。合并成一个分支会把原有的处置动作审批
  静默改成"工单 12"或反之。
- 二次确认状态落 `chatops_confirmations`（不放进程内 dict：多 worker 下第一步记在 A
  进程、第二步落到 B 进程会让确认永远失效）。消费用 `UPDATE ... WHERE status='pending'`
  的原子占坑看 `rowcount`，并发两次「确认」只有一次成功。
- 预检只用于提前给可读原因与"无资格者连确认令牌都拿不到"；真正表态一律走
  `WorkflowService.approve_workflow`（多级进 `approval_service.decide`，老单级管理员
  校验在 ChatOps 侧补，因为原 `/approve` 端点的单级校验不在 service 里）。
- 会签 `mode=all` 下第一人通过后 `_advance` 仍停在原级次，回复不能写成"流转至第 X 级"
  （同级），要单独说"会签尚未完成 + 剩余审批人"。
- 测试清理：临时测试账号写出的审计日志外键指向 `users`，删测试用户前要先删它们的
  审计行，否则 `Cannot delete or update a parent row`。

### 83. 分类分级模板：未分级按 L3 保守，表级「已纳入管理」才套用

- 元数据表 `data_classifications`（实例+库+表+列唯一）；`level` 允许为空 = 未分级，
  `effective_level()` 一律按 `L3`，导出模板与校验都按 L3 要求脱敏。
- 保守策略的适用范围只在**已出现在分级元数据里的表**（`classified_tables`）：表上有
  任一分级记录时，该表没分级的列也按 L3 处理（导出必须脱敏）；从未收过分级记录的表
  不套用 —— 否则存量库的所有导出都会在功能上线瞬间被拦。
- `DataAccessPolicy` 现在加载分级元数据（`resolve` 多一次查询），`check()` 在表列/行
  判定后加了一道 `L4 禁止直接查询`（含条件/排序列这种侧信道、`SELECT *` 命中含 L4
  列的表）；**管理员同样受限**（`verify_export` 也如此）。
- `verify_export()` 必须在 `mask()` 之后调用：检查结果里 L3/L4 列是否都出现在
  `masked_columns`。管理员默认的 `plaintext_roles="admin"` 会让规则不生效，于是
  L3 导出会被 403 `SENSITIVE_EXPORT_BLOCKED` —— 这是刻意的（「导出必须脱敏」不看角色白名单）。
- 调整分级（PUT）仅管理员或实例创建者；只读授权用户只能查看 —— 否则只读用户能把
  L4 降成 L1 绕过「禁止直接查询」。调整写 `audit_logs`（`data_classification`，
  detail 含旧级别 → 新级别与原因）。
- 扫描同步（discover 内）只新增不覆盖：已有记录（尤其 `source=manual`）不动。

### 84. 实例账号巡检：可见实例不能用 get_instances，权限不足要降级不冒充正常

- `InstanceService.get_instances(db, user_id, role)` 对非管理员只过滤 `created_by == user_id`，
  **不含 UserInstanceAccess 授权**；账号巡检若照搬会出现「有授权却 403」。可见实例要用
  `created_by == self OR id IN (user_instance_access.instance_id)`（同 `get_instances_with_databases`）。
- 账号巡检只发 `SELECT` / `SHOW`（`mysql.user` / `information_schema.USER_PRIVILEGES` /
  `SHOW VARIABLES` / `pg_roles` / `pg_settings`）；不取 `authentication_string` 本身，只取
  「是否为空」的布尔列；结果与日志里不得出现密码。
- 某维度因权限不足失败只标该维度 `available=False` + 原因，另一维度照常返回；没采到
  不等于「没问题」。
- `mysql.user` 无权限（没给 SELECT）时应明确提示需要权限，而不是把账号清单报成 0 个。
- 巡检报告里采集账号/参数用并发 + 单实例 6s 超时（`inspect_instance` 直接连库，串行遇
  不可达实例会把整份报告拖住）；`run_with_timeout` 把超时降级成「不可用」。
- 告警上报走 `AlertEvent(source="baseline", dedup_key="audit:{iid}:{code}:{target}")`，
  按同 dedup_key 活跃事件去重；只生成告警，不做任何在线改密/改参。

### 85. TOTP 二次验证：管理员强制别把存量升级锁死，重放/一次性要靠状态

- 仅 `auth_source == "local"` 启用本地 2FA；SSO/LDAP/OIDC 账号 setup 直接 400
  `TOTP_SSO_NOT_SUPPORTED`，登录路径也不要求本地 2FA（认证在 IdP）。
- 管理员默认要求 2FA：`is_required_for_role(admin)=True`。默认只在登录响应标
  `two_factor_setup_required=true` 提示（不拦截），因为存量部署升级后若直接拦截会
  把全体管理员锁死；需要硬拦时开 `TOTP_ENFORCE_ADMIN_BINDING=True`，首次登录返回 403
  + 10 分钟 `setup_token`（JWT type=`totp_setup`，只能用于 setup/bind/status，不能解绑）。
- 登录第二因素复用 `login_attempts`（键仍是 `IP|用户名`）：密码通过但等待/未通过
  第二因素**不清零**失败计数；错误 TOTP / 重放 / 错误备份码都 `record_login_failure`，
  5 次后与密码错误同一把锁（429）。第一因素通过但缺验证码时返回 200
  `two_factor_required=true` 且不签发任何 token（不记失败、不审计为 success）。
- 防重放靠 `user_totp.last_used_step`：成功登录记下命中步号，`step <= last_used_step`
  直接拒（窗口 ±1 仍允许，但同一码只能用一次）。**bind 不要记 last_used_step** ——
  否则用户「刚输完当前码绑定，立刻用同一个码登录」会被判重放（实测踩到）。
- 备份码 PBKDF2 + 每人独立 salt 存哈希 JSON 列表，校验成功就移除该哈希（一次性，
  并发靠 `SELECT ... FOR UPDATE` 串行化）；明文只在 bind/regenerate 响应出现一次。
  TOTP 密钥 Fernet 加密落库（复用 core/encryption）。
- 管理员重置 = 删 `user_totp` 行 + 目标 `token_version + 1`（旧会话立即失效）；审计
  `2fa_reset` 记在**操作者**名下、detail 写目标用户；解绑/绑定/校验失败分别写
  `2fa_unbind/2fa_bind/2fa_verify`。
- 二维码用 `qrcode` 的 SVG 工厂（纯标准库 XML，不依赖 Pillow）；缺包时降级只回密钥与
  otpauth URI，不能因此让 setup 500。前端 axios 拦截器对 `/auth/login` 的 401 不能再
  自动拿旧 refresh 重试（否则第二因素输错会被刷新逻辑吞掉）。

### 86. 慢日志文本导入：解析、幂等与 rollback 后的对象过期

- 三种格式：`mysql_slow`（`# Time` / `# Query_time` / SQL 块，`use db` 影响后续条目，
  `# administrator command` 不是慢 SQL）、`aliyun_rds` / `tencent_cdb`（带表头 CSV/TSV，
  中英文列名别名识别，耗时列按表头单位换算，裸列名按毫秒；腾讯云「原生格式」就是
  MySQL slow log，自动按 `mysql_slow` 解析）。
- 归因不另写一套：`SlowQueryAttributionService.build_attribution()` 是唯一聚合入口
  （补 `digest` = 指纹 sha1 前 16 位、建议、表维度、结论），实时采集与导入共用。
- 幂等键 `(instance_id, content_sha256)` 唯一：重复上传返回历史 `result_json` 并标
  `duplicate=true`、`duplicate_of`；并发重复导入靠唯一键兜底。**捕获 IntegrityError
  后 `rollback()` 会让 session 里所有 ORM 对象过期**，再访问 `inst.name` / `user.id`
  同步懒加载直接 `MissingGreenlet` —— 必须在可能 rollback 前把标量取成局部变量，
  目录导入这一层同理。
- 脱敏在入库前完成：`mask_sql_literals()` 把字符串/数字/十六进制换 `?`（保留 `'?'`
  形态），预览/指纹/结果 JSON/审计 detail 全用脱敏后的文本；原始 SQL 与字面量不落库。
- 失败要显式：超大小/行数 413（`FILE_TOO_LARGE` / `LINE_LIMIT_EXCEEDED`）；表头缺列、
  格式不识别、全部坏行 400（`NO_VALID_ENTRIES` 带 `bad_lines` 与 `bad_samples`），
  失败不落 `slow_log_imports` 记录（只写 fail 审计）。
- 目录拉取默认禁用（`SLOW_LOG_IMPORT_DIR` 为空即 400）；路径 `resolve()` 后必须仍在
  根目录之下（防 `../` 与符号链接逃逸），单次文件数上限 `SLOW_LOG_IMPORT_DIR_MAX_FILES`。

---

*最后更新：2027-01-02（issue #14–#18 全部修复：ChatOps 工单查询/审批/驳回（二次确认落库）；
敏感数据分类分级 L1–L4 与模板（策略联动 L4 禁查 + L3 导出必脱敏）；实例账号与参数只读巡检；
本地账号 TOTP 2FA（备份码/管理员重置/严格模式/限流）；云 RDS 慢日志文本导入（三格式解析 +
digest 归因复用 + 幂等 + 脱敏 + 坏行统计）；新增 4 表共 65 张 / 5 服务 / 3 路由模块 / 5 套件，
回归套件 41 套 / 331 路由 / 92 service / 32 模型文件，init_db.sql 已重新导出）*
