# DBManager — 企业级数据库管理平台

> 类似阿里云 DMS / 华为云 DAS：SQL 开发、数据治理、工单审批、监控告警、AIOps 一体化。
> 支持 **13 种数据库**，**331 条 API**、**42 条页面路由**，内置数据权限（表 / 列 / 行 / 脱敏）与
> 智能运维闭环（采集 · 告警 · 初诊 · 诊断 · 处置 · 验证 · 沉淀）。

![License](https://img.shields.io/badge/license-MIT-blue)
![Backend](https://img.shields.io/badge/backend-FastAPI%20%2B%20SQLAlchemy%202.0-009688)
![Frontend](https://img.shields.io/badge/frontend-Vue%203%20%2B%20TypeScript-4FC08D)
![AIOps](https://img.shields.io/badge/AIOps-VictoriaMetrics%20%2B%20Ollama-5B4B8A)

---

## 规模（实测）

| 维度 | 数值 |
|---|---|
| 后端 API | 331 条（275 个路径 / 41 个模块） |
| ORM 表 | 65 张 |
| Service | 92 个 |
| 采集指标 | 167 个 `dbm_*` |
| 支持数据库 | 13 种 |
| 前端 | 42 条页面路由（38 业务页 + 登录 + SSO 回调 + 2 条兼容旧链接） |
| 外部进程依赖 | 1 个（VictoriaMetrics） |

---

## 核心亮点

| 亮点 | 说明 |
|---|---|
| **13 种数据库统一纳管** | MySQL / PostgreSQL / MongoDB / Redis / TiDB / OceanBase / openGauss / ClickHouse / StarRocks / Doris / Greenplum / 达梦 DM8 / Oracle |
| **数据权限四层** | 表 → 列（含 WHERE/ORDER BY 条件列）→ 行（服务端改写 SQL）→ 脱敏，收在一个 `DataAccessPolicy` 对象里，一次查库后纯内存判定 |
| **AIOps 全链路** | 167 指标采集 → 时序库 → 阈值 + 动态基线 → 健康分 → 容量预测 → 自动初诊 → 根因 → 处置审批 → 处置后验证 → 案例沉淀 |
| **不依赖重型组件** | 只要一个 VictoriaMetrics 二进制；告警引擎、基线检测、向量检索自研，**无需 Docker / vmalert / Milvus** |
| **LLM 可选可降级** | 本地 Ollama 或任意 OpenAI 兼容 API；模型不可用时告警/初诊/巡检照常走纯规则路径 |
| **安全内建** | SSRF 防护、IDOR 校验、高危 SQL 拦截、工单自审批禁止、环境分级门禁、审计留痕 |

---

## 功能全景

### 一、数据开发

| 功能 | 说明 |
|---|---|
| 实例纳管 | 13 种数据库，密码 Fernet 加密，一键加载元数据（库/表/列） |
| SQL 编辑器 | Monaco，语法高亮补全，多标签页，F5 执行，SQL 收藏夹 |
| 数据浏览 | 树形 DB/表导航，数据 / 结构 / 索引三视图，行级 INSERT/UPDATE/DELETE |
| 导入导出 | CSV / JSON 双向，导出走与查询同一套权限与脱敏 |
| 执行计划 | EXPLAIN 树形节点，全表扫描高亮；`EXPLAIN` 也过权限判定 |
| SQL 优化器 | EXPLAIN + AI 联合分析，输出索引建议与改写 |
| 表结构对比 | 两侧快照归一化、差异分级（兼容 / 需人工 / 破坏性）、目标端 DDL 生成 |
| 数据字典 | 全库表/列/索引/注释导出 Markdown / CSV |
| 表空间 · 锁 | Top-N 大表、碎片率、**增长趋势与写满预测**（每日快照 + 最小二乘）、**库表汇总**（快照按库+表合并）、InnoDB 锁等待链、死锁检测、KILL 会话 |
| Binlog · 复制 | Binlog 解析、主从延迟、条件归档、MGR 组复制状态 |
| 备份恢复 | 全库/单库 + 定时备份 + 恢复，路径遍历与命令注入防护 |
| 任务调度 | APScheduler Cron SQL，执行历史可追溯 |
| 切换编排 | MySQL 主从 switchover / MGR primary transfer / Oracle DG，含前置校验、位点方向、回滚门禁 |

### 二、数据安全与治理

| 功能 | 说明 |
|---|---|
| 表级 / 列级授权 | `table_scope` 收窄到表或列；列级下 `SELECT *` 直接拒（无法证明不涉受限列） |
| 条件列同权 | `WHERE` / `ORDER BY` / `GROUP BY` / `HAVING` / `SET` 右值里的列也要授权——否则能靠筛选结果反推取值 |
| 行级过滤 | 服务端把谓词注入 `WHERE (原条件) AND (过滤)`，用户写 `1=1 OR 1=1` 也绕不过 |
| 统一策略对象 | `GET /permissions/effective` 一次答完：级别、表列范围、行过滤、待脱敏列、能否写 |
| 动态脱敏 | 手机 / 邮箱 / 身份证 / 银行卡 / 自定义正则，按表+列匹配；失败闭合（不降级明文） |
| 敏感数据发现 | 全库扫描敏感字段并给分类建议，结果可一键生成脱敏规则 |
| 分类分级 | L1–L4 分级元数据 + 分级模板；未分级按 L3 保守，L3+ 导出必须脱敏，L4 禁止直接查询（管理员同样受限），人工调级留痕 |
| SQL 审核规则 | 语句分类留代码、处置动作全交规则表；动作取最严，可用 `applies_to_type` 限作用对象 |
| 高危拦截 | DROP / TRUNCATE / 全表 DELETE / ALTER，或 EXPLAIN 预估行数超阈值 → 强制工单 |
| 环境分级 | `prod` 写操作必须走工单，`staging` / `dev` 直执行但仍留痕 |
| 审计 | 全量 SQL 留痕 + 策略摘要 + 统计卡片 + 慢查询分析 |

### 三、身份与协作

| 功能 | 说明 |
|---|---|
| 认证 | JWT（access + refresh），admin / user 角色；本地账号可选 TOTP 二次验证（管理员默认要求，一次性备份码，管理员可重置） |
| 权限申请 | 按实例 + 库申请，可同时申请表列范围与行过滤条件，管理员审批时可再收紧 |
| 多级审批 | 按环境与权限级别算级数，支持会签，**计划快照**固定审批时的执行内容 |
| SSO | LDAP / OIDC，组→角色映射，凭据加密存储；OIDC state 与浏览器 Cookie 绑定、一次消费，回调只下发一次性 `login_code` 再由前端换取 Token |
| API Token | 脚本 / CI 调用，可限库与有效期，撤销即失效；全局守卫限制只读 Token 的能力范围与实例范围，Token 不能签发 Token |
| 工单 | 提交 → 审批 → 执行，禁止自审批，计划快照防「批的和跑的不一样」；执行走 **CAS 抢单 + 内容哈希复核 + 实例租约 + attempt 留痕**，中断超时转 `RESULT_UNKNOWN` 等人工核对（不自动重试）；执行成功自动留**回滚预案**（DDL 结构快照 diff / DML binlog 反向语句），回滚同样走规则评估与审批，执行后原单置 `ROLLED_BACK`；建单固化**审核证据快照**（规则集摘要 / 结论 / 命中明细），详情页可回答「当时为什么这样判」 |
| ChatOps | 飞书 / 企微 / 钉钉回调，`open_id` 白名单，指令：状态 / 告警 / 诊断 / 查 SQL / 工单查询与待我审批 / 审批与驳回（二次确认落库） |
| MCP Server | stdio JSON-RPC 2.0，9 个只读工具，可接 Claude Desktop / Cursor |

### 四、AIOps

| 层级 | 功能 | 实现要点 |
|---|---|---|
| 采集 | 指标导出 | 167 个 `dbm_*`（通用 + 各库专属 + 主机），multi-target `GET /metrics?target=N`（Token + IP 白名单） |
| 存储 | 时序库 | VictoriaMetrics `:8428`，PromQL 回查 1h / 24h / 7d |
| 分析 | 阈值告警 | 每 30s 评估，支持 `for_seconds` 持续时长语义 |
| 分析 | 动态基线 | 每 5min，对比 7 天同时段 μ/σ，EWMA 平滑，>3σ 判异常 |
| 分析 | 健康分 | 连接 25 / 慢查询 20 / 锁等待 20 / 磁盘 20 / 复制 15；缺失维度标「未覆盖」，**不补 0** |
| 分析 | 容量预测 | 表空间日快照 → 最小二乘斜率 → 按**磁盘余量**算写满天数；样本不足/无余量时只报增速不给天数 |
| 分析 | 库表汇总 | 快照按**库 + 表**合并成一张表（跨实例相加、标实例数），可搜索/排序/导出 CSV |
| 分析 | SLO | 错误预算、多窗口燃烧率、告警闭环 |
| 告警 | 去重与收敛 | 指纹去重、风暴合并、按拓扑收敛到根因实例 |
| 告警 | 变更同轴 | 变更与告警叠在同一条时间轴；变更后 30 分钟内同实例告警标「其后 N 条告警」，只提示因果、不断言 |
| 告警 | 质量看板 | 检出/确认/恢复时延（P50/P90 + 样本覆盖率）、误报率（分母只算已判定）、按规则/级别/来源分组、基于误报样本反推阈值建议并可一键应用 |
| 告警 | 维护窗口 | 按实例/指标/级别圈定静默范围，支持单次与每日/每周重复；静默期事件**照常落库**、不推送，窗口结束后对仍在 firing 的补发一次 |
| 告警 | 值班与升级 | 按每日/每周/固定顺序轮转，临时顶班优先；多级升级按 `started_at` 绝对时刻算应处级别，停机跨级只发最新一级（中间记 `missed` 不补发），同目标不重复打扰，ack/resolve 即停 |
| 告警 | 处置剧本 | 事件上手动触发多步编排（诊断 → 处置 → 等待 → 验证 → 通知）；等待型步骤由 10s 定时器续跑，失败策略 stop/continue/abort，处置动作仍走审批流，支持干跑预演 |
| 初诊 | 自动初诊 | firing 后自动跑 RCA，冷却期内不重复；失败留痕 |
| 诊断 | 自然语言诊断 | 多步工具调用 Agent（≤6 轮），答案必须引用工具证据 |
| 诊断 | 根因分析 | 当前窗口 vs 历史基线 z-score 偏离排序 |
| 诊断 | 慢 SQL 归因 | 按 digest 聚合定位 SQL 指纹；支持导入阿里云 RDS / 腾讯云 CDB / MySQL slow log 文本（幂等、脱敏、坏行统计） |
| 诊断 | 变更风险预判 | 解析 DDL 判断 INSTANT / INPLACE / 重建表与锁表风险 |
| 处置 | 动作状态机 | 建议 → 审批 → 执行 → 审计；高危强制工单 |
| 验证 | 处置后验证 | 执行后回采同一指标，判有效 / 无效 / 待观察 |
| 沉淀 | 案例库 | 指纹 = 库类型 + 指标 + 偏离方向，相似故障召回 |
| 巡检 | 报告 | 每日 9 点 + 手动，Markdown 落库可下载，纯指标部分不依赖 LLM |
| 治理 | 指标目录 | 分类、覆盖度、云厂商口径对齐 |
| 治理 | 告警模板 | 按库类型下发默认规则集，幂等 |

**AI 能力**：NL2SQL 助手、SQL 优化、RAG 知识增强（93 篇文档，含 11 篇行业分片键设计案例 → RAG 分块 → `bge-m3` 1024 维，
进程内余弦检索，诊断时自动召回运维文档；新增文档后调索引接口增量向量化）。

---

## 架构

```mermaid
flowchart LR
    subgraph IN["接入"]
        direction TB
        SPA["Vue 3 SPA<br/>42 条路由"]
        MCP["MCP / ChatOps<br/>Token 调用"]
    end

    subgraph API["FastAPI :8000 · 331 路由"]
        direction TB
        A["数据开发"]
        B["数据治理<br/>权限 / 脱敏 / 审计"]
        C["运维<br/>备份 / 调度 / 切换"]
        D["AIOps"]
    end

    subgraph SVC["服务层 · 92 service"]
        direction TB
        P["DataAccessPolicy"]
        X["db_executor<br/>13 种库"]
        M["指标采集 167"]
        L["Agent / RCA / RAG"]
    end

    subgraph ST["存储"]
        direction TB
        META[("MySQL<br/>44 表")]
        BIZ[("业务库 13 种")]
        VM[("VictoriaMetrics")]
    end

    IN --> API --> SVC --> ST
    SVC -.->|PromQL| VM
```

分层职责、一次查询要过的六道关、AIOps 闭环、部署拓扑与 44 表分组见
**[docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md)**。

---

## 快速启动

### 前置依赖

| 组件 | 是否必需 | 说明 |
|---|---|---|
| MySQL 5.7+ | 必需 | 元数据库 |
| Python 3.9+ | 必需 | 后端运行时 |
| Node.js 18+ | 必需 | 前端构建 |
| VictoriaMetrics | **AIOps 必需** | 不启动则趋势图/告警/健康分/容量预测为空，核心查询不受影响 |
| Ollama（或 OpenAI 兼容 API） | 可选 | 不配置则诊断/巡检/初诊走纯规则路径 |

### 1. 元数据库与配置

```bash
mysql -u root -p -e "CREATE DATABASE dbmanager DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
# 建表以启动时的 create_all 为准；init_db.sql 为按当前库导出的全量脚本（65 张表），可离线初始化
mysql -u root -p dbmanager < backend/init_db.sql   # 可选

cp backend/.env.example backend/.env
# 必填：SECRET_KEY、ENCRYPTION_KEY（Fernet），否则每次重启已存密码无法解密
```

> 后端启动时 `init_db` 会补建缺失的表与列（含权限表的 `table_scope` / `row_filter`），
> 老库不必手工 ALTER。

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
./scripts/start-vm.sh -d              # VictoriaMetrics :8428，后台运行（-d 省略则前台）
ollama serve && ollama pull bge-m3:latest
curl -X POST localhost:8000/api/v1/ai/rag/reindex -H "Authorization: Bearer <token>"
```

> 除 VictoriaMetrics 外不需要任何 Docker / vmalert / Milvus。

### 自测

```bash
cd backend && source venv/bin/activate
python tests/run_all.py              # 41 套件，全量回归
python tests/run_all.py --offline    # 不连外部实例（CI / 无实验环境）
python tests/scope_http_smoke.py     # 权限链路真实 HTTP 冒烟（需后端已启动）
```

改后端必跑 `run_all.py`；pre-push 钩子会强制执行。

### Docker 部署（生产）

compose 不再内置任何密钥默认值，启动前必须先生成并导出：
```bash
export SECRET_KEY=$(python3 -c "import secrets; print(secrets.token_urlsafe(48))")
export ENCRYPTION_KEY=$(python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
# 可选：允许跨域的前端来源（JSON 数组）
export BACKEND_CORS_ORIGINS='["https://dbmanager.example.com"]'
docker-compose up -d --build
docker-compose logs -f
```
> 两个密钥都**必须固定保存**（如写入部署平台的 secret / `.env`）：`SECRET_KEY` 变了所有
> 已签发 JWT 失效；`ENCRYPTION_KEY` 变了已加密存储的实例密码无法解密。`SECRET_KEY`
> 缺失或被写成公开示例值时，compose 与运行时会直接拒绝启动。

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

**后端**：Python 3.9 · FastAPI · SQLAlchemy 2.0（async）· aiomysql / asyncpg / motor / redis-py /
python-oracledb / dmPython · APScheduler · Fernet · Loguru

**前端**：Vue 3 · TypeScript · Vite 5 · Tailwind CSS v4 · Pinia · ECharts · Monaco Editor · lucide-vue-next

**AIOps**：VictoriaMetrics · Prometheus 指标协议 · Ollama（bge-m3 / qwen）· 进程内向量检索 · MCP（JSON-RPC 2.0）

---

## 项目结构

```
dbmanager/
├── backend/                 # FastAPI（41 路由模块 / 331 路由 / 65 表 / 92 service）
│   ├── api/v1/              # 路由层
│   ├── services/            # 业务逻辑（含 metrics/ 指标适配 13 种库）
│   ├── models/ schemas/     # ORM（23 文件）与序列化契约（23 文件）
│   ├── tests/               # 32 套回归 + HTTP 冒烟
│   ├── mcp_server.py        # MCP Server（stdio）
│   └── init_db.sql
├── frontend/                # Vue 3（42 条路由 / 29 个 API 模块 / 4 store）
├── scripts/                 # start-vm.sh / stop-vm.sh
├── docs/                    # 架构与各专题（见下）
└── docker-compose.yml
```

---

## 文档

| 想了解 | 看这篇 |
|---|---|
| **系统架构（分层 / 请求链路 / 拓扑 / 44 表分组）** | [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) |
| 完整项目上下文（API 清单 / 表结构 / 踩坑） | [AGENTS.md](./AGENTS.md) |
| 环境分级 · 多级审批 · SSO · API Token | [ACCESS-CONTROL](./docs/ACCESS-CONTROL-2026-12-01.md) |
| 表级 / 列级授权 | [COLUMN-PERMISSION](./docs/COLUMN-PERMISSION-2026-12-01.md) |
| 条件与排序列（侧信道） | [IMPLICIT-COLUMN](./docs/IMPLICIT-COLUMN-2026-12-01.md) |
| 行级过滤（SQL 改写） | [ROW-LEVEL-FILTER](./docs/ROW-LEVEL-FILTER-2026-12-01.md) |
| 统一数据访问策略 | [DATA-ACCESS-POLICY](./docs/DATA-ACCESS-POLICY-2026-12-01.md) |
| 切换编排 | [SWITCHOVER](./docs/SWITCHOVER-2026-11-30.md) |
| 环境迁移与一键部署 | [ENV-MIGRATION](./docs/ENV-MIGRATION-2026-11-30.md) |
| 表结构对比 / 数据字典 | [SCHEMA-DIFF](./docs/SCHEMA-DIFF-2026-11-28.md) |
| SQL 审核规则 | [SQL-RULE](./docs/SQL-RULE-2026-11-28.md) |
| 巡检（Doris/SR · MGR） | [PATROL-DORIS-SR](./docs/PATROL-DORIS-SR-2026-11-28.md) · [PATROL-MGR](./docs/PATROL-MGR-2026-11-29.md) |
| 容量预测 / Doris·SR 查询观测 | [CAPACITY-FORECAST](./docs/CAPACITY-FORECAST-2026-12-01.md) |
| AIOps 施工手册 / 演进规划 | [AIOPS-DEV-PLAN](./docs/AIOPS-DEV-PLAN.md) · [AIOPS-ROADMAP](./docs/AIOPS-ROADMAP.md) |

---

## License

MIT
