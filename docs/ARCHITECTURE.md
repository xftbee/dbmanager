# 系统架构

> 面向要改这个项目的人（以及 AI Agent）：一张图看懂请求怎么走、数据存在哪、
> 每一层为什么这么切。功能清单在 [README](../README.md)，逐轮施工记录在
> `AIOPS-DEV-PLAN.md` 与各专题文档。

---

## 一、规模（2027-01-02 实测，非估算）

| 维度 | 数值 | 口径 |
|---|---|---|
| 后端 API | **331 条**（275 个不同路径） | `main.app.routes` 中 `/api/*` |
| 后端模块 | **41 个** endpoint 模块 | `api/v1/router.py` |
| Service | **92 个**顶层文件 | `services/*.py` |
| ORM 表 | **65 张** | `models/*.py` 的 `__tablename__` |
| 指标规格 | **167 个** `dbm_*` 指标 | `services/metrics/specs/` |
| 支持数据库 | **13 种** | 连接表单下拉，见第五节 |
| 前端路由 | **42 条**（38 业务页 + 登录 + SSO 回调 + 2 条兼容旧链接） | `frontend/src/router/index.ts` |
| 外部进程依赖 | **1 个**（VictoriaMetrics） | 无 Docker / vmalert / Milvus |

---

## 二、分层架构

```mermaid
flowchart TB
    subgraph L1["① 接入层"]
        direction LR
        SPA["Vue 3 SPA<br/>42 条页面路由"]
        MCP["MCP Server<br/>stdio JSON-RPC · 9 工具"]
        BOT["ChatOps<br/>飞书 / 企微 / 钉钉"]
        TOK["API Token<br/>脚本 / CI 调用"]
    end

    subgraph L2["② 接口层 · FastAPI :8000（331 条路由 / 41 模块）"]
        direction LR
        G1["认证域<br/>auth · users · sso · approval"]
        G2["数据域<br/>query · instances · schema_diff · export"]
        G3["治理域<br/>permissions · masking · audit · workflow"]
        G4["运维域<br/>ops · backup · scheduler · switchover"]
        G5["AIOps 域<br/>aiops · alert · slo · cases · triage"]
    end

    subgraph L3["③ 服务层（92 个 service）"]
        direction LR
        POL["DataAccessPolicy<br/>表列 + 行过滤 + 脱敏"]
        EXEC["db_executor<br/>13 种库适配"]
        COLL["metrics 采集<br/>167 指标 = 原始 + 派生"]
        AI["diagnosis_agent / rca<br/>capacity / inspection"]
        RAG["RAG 检索<br/>进程内余弦 · 1024 维"]
        SCH2["APScheduler<br/>Cron SQL · 备份 · 巡检"]
    end

    subgraph L4["④ 存储层"]
        direction LR
        META[("元数据库 MySQL<br/>65 张表")]
        BIZ[("业务库 13 种<br/>被管实例")]
        TSDB[("VictoriaMetrics :8428<br/>时序指标")]
    end

    L1 --> L2 --> L3 --> L4
    L3 -.->|"PromQL 回查"| TSDB
    EXEC -.->|"采集 / 执行"| BIZ
```

**为什么这样切**：接口层只做参数校验、鉴权、响应组装；任何「一条 SQL 该不该放行」
「这次采集该取哪些指标」的判断都在服务层，前端与 MCP / ChatOps 共用同一套，
不会出现「网页拦住了、机器人没拦」的缝。

---

## 三、分层职责

| 层 | 目录 | 只负责 | 绝不做 |
|---|---|---|---|
| 接入 | `frontend/src`、`backend/mcp_server.py` | 展示、交互、协议适配 | 自己拼权限判断 |
| 接口 | `backend/api/v1/` | 参数校验、依赖注入、状态码 | 写业务规则、直接拼 SQL |
| 服务 | `backend/services/` | 业务规则、SQL 构造与判定、外部调用 | 处理 HTTP 语义 |
| 模型 | `backend/models/`、`schemas/` | 表结构、序列化契约 | 业务判断 |
| 执行 | `services/db_executor.py` | 按库类型分派连接与驱动 | 权限判定 |

---

## 四、一次查询要过几道关

```mermaid
sequenceDiagram
    autonumber
    participant U as 用户
    participant Q as QueryView
    participant E as /query/execute
    participant P as DataAccessPolicy
    participant R as db_executor
    participant D as 业务库

    U->>Q: F5 执行
    Q->>E: POST sql + connection_id
    E->>P: resolve(user, instance, db)
    Note over P: 一次查授权表<br/>得到 level / scope / row_filter
    P-->>E: 策略对象（内存判定，后续不再查库）
    E->>P: require_read + check(sql)
    alt 越权（表 / 列 / 条件列 / star / 多表）
        P-->>E: SCOPE_DENIED + 原因
        E-->>Q: 403 + code/message/tables
    else 放行
        P->>P: 注入行过滤 → WHERE (原条件) AND (谓词)
        P-->>E: 改写后的 SQL
        E->>R: execute(改写后 SQL)
        R->>D: 驱动执行
        D-->>R: 结果集
        R-->>E: columns / rows
        E->>P: mask(rows, tables)
        alt 脱敏覆盖不全
            P-->>E: MaskingUnavailable
            E-->>Q: 403（失败闭合，不降级明文）
        else 正常
            E-->>Q: rows + masked_columns + row_filters
        end
        E->>E: audit_logs 写盘（含策略摘要）
    end
```

关卡顺序是**故意的**，不能调换：

| 顺序 | 关卡 | 反了会怎样 |
|---|---|---|
| 1 | 环境门禁（prod 写操作必须走工单） | 高危语句先执行再补审批 |
| 2 | 读/写权限（`read` 不能写） | 只读用户能改数据 |
| 3 | 表级授权 | 越权表被当「解析失败」放过 |
| 4 | 列级授权（投影 + 条件列） | 条件侧信道绕过列控 |
| 5 | 行过滤注入 | 看到别人的行 |
| 6 | 脱敏 | 脱敏掩盖越权：查询成功，用户以为只是看不到明文 |

---

## 五、数据权限模型

```mermaid
flowchart LR
    subgraph ID["身份"]
        USER["users.role<br/>admin / user"]
        ACC["user_instance_access<br/>databases + permission_type"]
    end

    subgraph SCOPE["范围（三层叠加）"]
        T["表级<br/>table_scope 键"]
        C["列级<br/>table_scope 值"]
        R["行级<br/>row_filter"]
    end

    subgraph APPLY["执行期"]
        CHK["check_scope<br/>表 → 列 → 条件列"]
        RW["apply_row_filters<br/>注入 WHERE"]
        MSK["masking_rules<br/>按表+列脱敏"]
    end

    USER --> ACC --> SCOPE --> APPLY
    ACC -.->|"多条授权取并集"| SCOPE
```

| 层 | 存哪 | 语义 | 文档 |
|---|---|---|---|
| 库 / 表 | `user_instance_access.databases` + `table_scope` | 能碰哪些表 | [COLUMN-PERMISSION](COLUMN-PERMISSION-2026-12-01.md) |
| 列 | `table_scope` 的列清单 | 投影列**和** WHERE/ORDER BY 列都要授权 | [IMPLICIT-COLUMN](IMPLICIT-COLUMN-2026-12-01.md) |
| 行 | `row_filter` | 服务端改写 SQL，不靠用户自觉 | [ROW-LEVEL-FILTER](ROW-LEVEL-FILTER-2026-12-01.md) |
| 统一对象 | 运行时 `DataAccessPolicy` | 一个对象回答「这个人能看到什么」 | [DATA-ACCESS-POLICY](DATA-ACCESS-POLICY-2026-12-01.md) |

**并集不是交集**：多条授权取并集（范围取并、行过滤之间是 OR）；任一条对某表不限行，
该表就不过滤。用交集会变成「多申请一次反而少看」。

---

## 六、AIOps 闭环

```mermaid
flowchart LR
    A["① 采集<br/>167 指标<br/>/metrics?target=N"] --> B[("② 存储<br/>VictoriaMetrics")]
    B --> C["③ 分析<br/>阈值 + 动态基线<br/>健康分 / 容量预测"]
    C --> D["④ 告警<br/>去重 · 风暴合并<br/>拓扑收敛"]
    D --> E["⑤ 初诊<br/>自动跑 RCA<br/>z-score 偏离排序"]
    E --> F["⑥ 诊断<br/>Agent 多步工具调用<br/>RAG 召回"]
    F --> G["⑦ 处置<br/>建议 → 审批 → 执行"]
    G --> H["⑧ 验证<br/>回采同一指标"]
    H --> I["⑨ 沉淀<br/>案例库（指纹召回）"]
    I -.->|"下次相似故障"| E
    H --> J["⑩ 巡检报告<br/>每日 9 点 / 手动"]
```

前五步是**纯规则**的：LLM 不可用只影响 ⑥ 的措辞，不影响告警是否发出。
这是刻意的降级设计 —— 运维链路不能因为模型超时就静默。

| 环节 | 实现 | 关键约束 |
|---|---|---|
| 采集 | `metrics_exporter` + `services/metrics/` 适配层 | multi-target，Token + IP 白名单 |
| 基线 | `anomaly_detector` | 7 天同时段 μ/σ，EWMA 平滑，>3σ |
| 健康分 | `health_score` | 5 维加权；缺失维度**不补 0**，标「未覆盖」 |
| 初诊 | `triage_service` | firing 才跑，冷却期内不重复 |
| 诊断 | `diagnosis_agent` + `aiops_tools` | 最多 6 轮，答案必须引用工具证据 |
| 处置 | `remediation_service` | 高危强制工单，状态机留痕 |
| 验证 | `verification_service` | 执行后回采同一指标，判「有效/无效/待观察」 |
| 案例 | `case_service` | 指纹 = 库类型 + 指标 + 偏离方向 |

---

## 七、部署拓扑

```mermaid
flowchart TB
    subgraph DEV["开发（本机，默认）"]
        direction LR
        FE1["Vite :5173"]
        BE1["uvicorn :8000"]
        DB1[("MySQL :3306<br/>元数据")]
        VM1["VictoriaMetrics :8428<br/>LaunchAgent 常驻"]
    end

    subgraph PROD["生产（docker-compose）"]
        direction LR
        NG["nginx :80<br/>静态 + 反代"]
        BE2["backend 容器"]
        DB2[("MySQL<br/>外部或容器")]
        VM2["VictoriaMetrics<br/>需自行追加，compose 不含"]
    end

    subgraph TARGET["被管实例（示例：实验环境）"]
        direction LR
        MYSQL["MySQL 主从 3306/3307"]
        MGR["MGR 三节点 3308-3310"]
        OLAP["Doris 9030<br/>StarRocks 19030"]
        PG["PostgreSQL 5432"]
    end

    FE1 --> BE1 --> DB1
    BE1 --> VM1
    NG --> BE2 --> DB2
    BE1 -.->|"驱动直连"| TARGET
    BE2 -.->|"驱动直连"| TARGET
    BE1 -.->|"PromQL"| VM1
```

**注意**：`docker-compose.yml` 只编排 `backend + frontend(nginx)`，**不含 VictoriaMetrics**。
容器里要把 `VM_BASE_URL` 指到 `host.docker.internal:8428` 或自行追加服务，
否则趋势图、告警、健康分、容量预测全为空（核心查询不受影响）。

---

## 八、数据模型（65 张表）分组

| 组 | 张数 | 表 |
|---|---|---|
| 身份与权限 | 11 | `users` `api_tokens` `user_totp` `sso_providers` `instance_permissions` `user_instance_access` `approval_templates` `token_revocations` `login_attempts` `sso_auth_states` `sso_login_codes` |
| 资产与元数据 | 5 | `db_instances` `db_connections` `instance_databases` `instance_tables` `instance_topology` |
| 查询与审计 | 4 | `audit_logs` `slow_queries` `query_favorites` `sql_audit_rules` |
| 工单与审批 | 6 | `sql_workflows` `workflow_approvals` `workflow_execution_attempts` `workflow_rollback_plans` `instance_execution_leases` `scheduler_leases` |
| 数据安全 | 2 | `masking_rules` `data_classifications` |
| 运维任务 | 8 | `scheduled_tasks` `task_executions` `scheduled_backups` `backup_tasks` `switchover_tasks` `change_events` `tablespace_snapshots` `ops_tasks` |
| 告警与 SLO | 6 | `alert_channels` `alert_rules` `alert_events` `alert_rule_templates` `alert_triage_reports` `maintenance_windows` |
| 值班与升级 | 4 | `oncall_schedules` `oncall_overrides` `escalation_policies` `alert_escalation_logs` |
| 剧本编排 | 3 | `playbooks` `playbook_runs` `playbook_step_runs` |
| AIOps 诊断 | 8 | `ai_diagnosis_reports` `ai_remediation_actions` `ai_action_verifications` `ai_inspection_reports` `ai_conversations` `ai_messages` `incident_cases` `slow_log_imports` |
| 知识库 | 4 | `kb_articles` `kb_categories` `kb_sections` `kb_embeddings` |
| 指标与 SLO | 2 | `metric_targets` `slo_definitions` |
| ChatOps | 2 | `chatops_users` `chatops_confirmations` |

---

## 九、支持的数据库（13 种）

| 类型 | `db_type` | 驱动 / 协议 | 指标适配 |
|---|---|---|---|
| MySQL / TiDB / OceanBase | `mysql` `tidb` `oceanbase` | aiomysql | 独立 spec |
| PostgreSQL / openGauss / Greenplum | `postgresql` `opengauss` `greenplum` | asyncpg | PG spec 复用 |
| Oracle | `oracle` | python-oracledb（thin） | `dbm_ora_*` |
| 达梦 DM8 | `dm8` | dmPython | `dbm_dm_*` |
| ClickHouse | `clickhouse` | asynch | `dbm_ck_*` |
| Doris / StarRocks | `doris` `starrocks` | aiomysql + SHOW 降级 | OLAP 共用 |
| MongoDB | `mongodb` | motor | `dbm_mongo_*` |
| Redis | `redis` | redis-py | `dbm_redis_*` |

**Oracle 的 service name 与 schema(owner) 是两个概念**，混用会报 `DPY-6001`。
**Doris/StarRocks 内存紧张时** `information_schema.TABLES` 抛 `MEM_ALLOC_FAILED`，
采集器走 `SHOW` 降级通路并显式声明缺失维度。

---

## 十、关键设计取舍（都有代价，写清楚便于后人推翻）

| 取舍 | 选了什么 | 放弃什么 |
|---|---|---|
| 权限判定位置 | 服务端改写 SQL（行过滤注入） | 放弃「提示用户自己带条件」——那是提示不是控制 |
| 列判定口径 | 「读了就判」，含条件/排序列 | 放弃「按某列筛选但不授权该列」的用法 |
| 多表 JOIN | 直接拒绝 | 放弃多表查询体验，换取「不猜列归属」 |
| SQL 解析 | 手写 + 宁严不松（认不出即拒） | 放弃复杂 SQL 的兼容性，不引入 sqlglot 可选依赖 |
| 失败方向 | 脱敏失败整次失败；行过滤配置坏抛错 | 放弃「能跑就行」，不给静默降级留口 |
| AIOps 分析 | 规则优先，LLM 只做措辞与诊断 | 放弃「全靠模型」的灵活性，换取告警不依赖模型 |
| 向量检索 | 进程内余弦（bge-m3 1024 维） | 放弃百万级规模，换取零外部组件 |
| 健康分缺失维度 | 不补 0，标「未覆盖」 | 放弃分数好看，换取不被误读为「健康」 |
| 时序存储 | 单独 VictoriaMetrics 二进制 | 放弃「一个 MySQL 全搞定」，换取 PromQL 与长期存储 |
| 前端样式 | Tailwind v4 直写 | 放弃组件库（Element Plus），换取视觉一致 |

---

## 十一、文档索引

| 想了解 | 看这篇 |
|---|---|
| 功能清单与快速启动 | [README](../README.md) |
| 完整项目上下文（表结构 / API / 踩坑） | [AGENTS](../AGENTS.md) |
| 环境分级 + 多级审批 + SSO + Token | [ACCESS-CONTROL](ACCESS-CONTROL-2026-12-01.md) |
| 表级 / 列级授权 | [COLUMN-PERMISSION](COLUMN-PERMISSION-2026-12-01.md) |
| 条件与排序列判定（侧信道） | [IMPLICIT-COLUMN](IMPLICIT-COLUMN-2026-12-01.md) |
| 行级过滤（SQL 改写） | [ROW-LEVEL-FILTER](ROW-LEVEL-FILTER-2026-12-01.md) |
| 统一数据访问策略对象 | [DATA-ACCESS-POLICY](DATA-ACCESS-POLICY-2026-12-01.md) |
| 本地账号 TOTP 二次验证 | [TOTP-2FA](TOTP-2FA-2027-01-02.md) |
| 云 RDS 慢日志文本导入 | [SLOW-LOG-IMPORT](SLOW-LOG-IMPORT-2027-01-02.md) |
| 切换编排（主从 / MGR / DG） | [SWITCHOVER](SWITCHOVER-2026-11-30.md) |
| 环境迁移与一键部署 | [ENV-MIGRATION](ENV-MIGRATION-2026-11-30.md) |
| 表结构对比 | [SCHEMA-DIFF](SCHEMA-DIFF-2026-11-28.md) |
| SQL 审核规则 | [SQL-RULE](SQL-RULE-2026-11-28.md) |
| Doris / StarRocks 巡检 | [PATROL-DORIS-SR](PATROL-DORIS-SR-2026-11-28.md) |
| MGR 巡检 | [PATROL-MGR](PATROL-MGR-2026-11-29.md) |
| AIOps 施工手册 / 演进规划 | [AIOPS-DEV-PLAN](AIOPS-DEV-PLAN.md) / [AIOPS-ROADMAP](AIOPS-ROADMAP.md) |
