# DBManager — 企业级数据库管理平台

> 类似阿里云 DMS / 华为云 DAS：SQL 开发、数据浏览、工单审批、监控告警、AI 运维诊断一体化。
> 支持 **12 种数据库**，内置 **AIOps 智能运维**（异常检测 · 根因分析 · 自动处置 · 巡检报告）。

![License](https://img.shields.io/badge/license-MIT-blue)
![Backend](https://img.shields.io/badge/backend-FastAPI%20%2B%20SQLAlchemy%202.0-009688)
![Frontend](https://img.shields.io/badge/frontend-Vue%203%20%2B%20TypeScript-4FC08D)
![AIOps](https://img.shields.io/badge/AIOps-VictoriaMetrics%20%2B%20Ollama-5B4B8A)

---

## 核心亮点

| 亮点 | 说明 |
|---|---|
| **12 种数据库统一纳管** | MySQL / PostgreSQL / MongoDB / Redis / TiDB / OceanBase / openGauss / ClickHouse / StarRocks / Doris / Greenplum / 达梦 DM8 |
| **AIOps 全链路** | 指标采集 → 时序库 → 规则 + 动态基线告警 → 健康分 → 容量预测 → AI 根因诊断 → 处置审批 → 巡检报告 |
| **不依赖重型组件** | 只要一个 VictoriaMetrics 二进制；告警引擎与基线检测自研，向量检索走进程内余弦，**无需 Docker / vmalert / Milvus** |
| **LLM 可选可降级** | 本地 Ollama 或任意 OpenAI 兼容 API；模型不可用时诊断/巡检自动回退纯规则路径 |
| **安全内建** | SSRF 防护、IDOR 校验、高危 SQL 拦截、工单自审批禁止、数据脱敏、审计留痕 |

---

## 功能特性

### 一、数据库开发与运维

| 功能 | 说明 |
|---|---|
| 实例管理 | 12 种数据库接入，密码 Fernet 加密存储，一键加载元数据 |
| SQL 查询编辑器 | Monaco Editor，语法高亮补全，多标签页，F5 执行 |
| 数据可视化浏览 | 树形 DB/表导航，数据/结构/索引三视图，行级 INSERT/UPDATE/DELETE |
| 导入导出 | CSV / JSON 双向导入导出 |
| 执行计划可视化 | EXPLAIN 树形节点，全表扫描高亮标注 |
| SQL 优化器 | EXPLAIN + AI 联合分析，输出索引建议与 SQL 改写 |
| 表空间 / 锁分析 | Top-N 大表、碎片率、InnoDB 锁等待链、死锁检测、KILL 会话 |
| Binlog / 复制 / 归档 | Binlog 解析、主从延迟监控、条件归档 |
| 备份恢复 | 全库/单库备份 + 定时备份 + 恢复，路径遍历与命令注入防护 |
| 任务调度 | APScheduler Cron 定时 SQL，执行历史可追溯 |

### 二、智能运维（AIOps）

| 层级 | 功能 | 实现要点 |
|---|---|---|
| 采集 | 指标导出 | 15 个 `dbm_*` 指标（12 业务 + 3 采集状态），multi-target 模式，`GET /metrics?target=N`（Token + IP 白名单） |
| 存储 | 时序库 | VictoriaMetrics `:8428`，PromQL 回查（1h / 24h / 7d） |
| 分析 | 阈值告警 | 每 30s 评估，支持 `for_seconds` 持续时长语义 |
| 分析 | 动态基线 | 每 5min，对比 7 天同时段 μ/σ，EWMA 平滑，>3σ 判定异常 |
| 分析 | 健康分 | 连接 25 / 慢查询 20 / 锁等待 20 / 磁盘 20 / 复制 15，5 维雷达图 |
| 分析 | 容量预测 | 日聚合线性回归，预测增长速率与耗尽日期 |
| 诊断 | 自然语言诊断 | 多步工具调用 Agent（最多 6 轮），答案必须引用工具证据 |
| 诊断 | 根因分析 | 当前窗口 vs 历史基线的 z-score 偏离排序 |
| 诊断 | 慢 SQL 归因 | 按 digest 聚合，定位具体 SQL 指纹 |
| 诊断 | 变更风险预判 | 解析 DDL 判断 INSTANT / INPLACE / 重建表，评估锁表风险 |
| 处置 | 动作状态机 | 建议 → 审批 → 执行 → 审计；高危动作强制工单，低危可直执行但仍留痕 |
| 巡检 | AI 巡检报告 | 每日 9 点 + 手动触发，Markdown 落库可下载，纯指标部分不依赖 LLM |
| 接入 | ChatOps | 飞书 / 企微 / 钉钉回调，`open_id` 绑定白名单，指令：状态 / 告警 / 诊断 / 查 SQL |
| 接入 | MCP Server | stdio JSON-RPC 2.0，暴露 9 个只读工具，可接 Claude Desktop / Cursor |

**RAG 知识增强**：75 篇知识库文档 → 372 分块 → `bge-m3` 1024 维向量，进程内余弦检索，
诊断时自动召回相关运维文档作为上下文。

### 三、安全与协作

| 功能 | 说明 |
|---|---|
| 认证授权 | JWT（access + refresh），管理员 / 普通用户 / 只读用户三级角色 |
| 权限申请 | 按实例 + 库粒度申请，管理员审批，支持撤销 |
| SQL 工单审批 | 高危 SQL 自动识别（DROP / TRUNCATE / 全表 DELETE / ALTER），提交 → 审批 → 执行 |
| 高危拦截 | EXPLAIN 预估影响行数超阈值时强制走工单 |
| 数据脱敏 | 手机 / 邮箱 / 身份证 / 银行卡 / 自定义正则，查询结果自动脱敏 |
| 敏感数据发现 | 全库扫描敏感字段并给出分类建议 |
| SQL 审计 | 全量 SQL 留痕 + 统计卡片 + 慢查询分析 |
| 数据库知识库 | 14 种数据库 × 4 分类（安装/管理/SQL/监控），共 75 篇内置文档 |

---

## 架构

```
┌──────────────┐   HTTP/JWT   ┌──────────────────────────────┐
│ Vue 3 + TS   │ ───────────► │ FastAPI (180 条 /api/v1)      │
│ 44 页面       │ ◄─────────── │ SQLAlchemy 2.0 async         │
└──────────────┘              └───────┬──────────────┬────────┘
                                      │              │
                          ┌───────────▼──┐    ┌──────▼─────────┐
                          │ 元数据库 MySQL│    │ 业务库 12 种类型 │
                          └──────────────┘    └──────┬─────────┘
                                                     │ /metrics
                              ┌──────────────────────▼────────────┐
                              │  VictoriaMetrics :8428（时序）      │
                              └──────────────────┬────────────────┘
                                                 │ PromQL
                              ┌──────────────────▼────────────────┐
                              │ 告警 / 基线 / 健康分 / 容量预测      │
                              │        ↓                          │
                              │ AI 诊断 Agent ⇄ 9 个只读工具        │
                              │        ↓                          │
                              │ 处置审批 · 巡检报告 · ChatOps · MCP │
                              └───────────────────────────────────┘
```

细节见 [`AGENTS.md`](./AGENTS.md)（完整项目上下文、180 条 API 清单、30 张表结构、踩坑记录）。

---

## 快速启动

### 前置依赖

| 组件 | 是否必需 | 说明 |
|---|---|---|
| MySQL 5.7+ | 必需 | 元数据库 |
| Python 3.9+ | 必需 | 后端运行时 |
| Node.js 18+ | 必需 | 前端构建 |
| VictoriaMetrics | **AIOps 必需** | 不启动则趋势图/告警/健康分/容量预测为空，核心功能不受影响 |
| Ollama（或 OpenAI 兼容 API） | 可选 | 不配置则诊断/巡检走纯规则路径 |

### 1. 元数据库与配置

```bash
mysql -u root -p -e "CREATE DATABASE dbmanager DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
mysql -u root -p dbmanager < backend/init_db.sql

cp backend/.env.example backend/.env
# 必填：SECRET_KEY、ENCRYPTION_KEY（Fernet），否则每次重启已存密码无法解密
```

### 2. 后端（:8000）

```bash
cd backend
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000
```

### 3. 前端（:5173）

```bash
cd frontend
npm install
npm run dev -- --port 5173
```

### 4. AIOps 组件（可选）

```bash
./scripts/start-vm.sh                 # VictoriaMetrics :8428，数据落 .data/
ollama serve && ollama pull qwen3.5:latest && ollama pull bge-m3:latest
curl -X POST localhost:8000/api/v1/ai/rag/reindex -H "Authorization: Bearer <token>"
```

> 除 VictoriaMetrics 外不需要任何 Docker / vmalert / Milvus。

### Docker 部署（生产）

```bash
docker-compose up -d --build
docker-compose logs -f
```

> compose 只编排 backend + frontend(nginx)，**不含 VictoriaMetrics**；容器环境下把
> `VM_BASE_URL` 指向 `host.docker.internal:8428` 或自行追加 VM 服务。

---

## 默认账户

| 账号 | 密码 | 角色 |
|---|---|---|
| `admin` | `Admin@123456` | 管理员 |

> 首次登录后请立即修改密码。

---

## 技术栈

**后端**：Python 3.9 · FastAPI · SQLAlchemy 2.0（async）· aiomysql / asyncpg / motor / redis-py · APScheduler · Fernet · Loguru

**前端**：Vue 3 · TypeScript · Vite 5 · Tailwind CSS v4 · Pinia · ECharts · Monaco Editor · lucide-vue-next

**AIOps**：VictoriaMetrics · Prometheus 指标协议 · Ollama（bge-m3 / qwen3.5）· 进程内向量检索 · MCP（JSON-RPC 2.0）

---

## 项目结构

```
dbmanager/
├── backend/            # FastAPI 后端（22 模块 / 180 路由 / 30 表）
│   ├── api/v1/         # 路由层
│   ├── services/       # 业务逻辑（50 个，含 AIOps 全链路）
│   ├── models/         # ORM 模型
│   ├── mcp_server.py   # MCP Server（stdio）
│   └── init_db.sql     # 完整建表脚本
├── frontend/           # Vue 3 前端（44 页面）
├── scripts/            # start-vm.sh / stop-vm.sh
├── docs/               # AIOPS-DEV-PLAN.md / AIOPS-ROADMAP.md
└── docker-compose.yml
```

---

## License

MIT
