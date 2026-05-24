# DBManager - AGENTS.md

> 企业级数据库管理平台（类似阿里云 DMS / 华为云 DAS）
> 给 AI Agent 和开发者的完整项目上下文

---

## 项目概况

| 指标 | 数值 |
|------|------|
| 技术栈 | Vue 3 + TypeScript + Tailwind CSS v4 / FastAPI + SQLAlchemy 2.0 + MySQL |
| Python | 3.9.6（系统） |
| Node | 22.16.0（系统） |
| 后端 API 路由 | 125 条（21 个 endpoint 模块） |
| ORM 模型 | 22 个（14 个模型文件） |
| Service 服务 | 30 个文件 |
| 前端页面 | 40 个 Vue 组件 |
| 前端 API 层 | 13 个 TypeScript 文件 |
| 数据库表 | 22 张（元数据库 MySQL） |
| 支持数据库类型 | 12 种 |
| 知识库文档 | 66+ 篇（14 种数据库） |
| 后端端口 | 8000 |
| 前端端口 | 5173（开发） |
| API 文档 | http://localhost:8000/api/docs |
| ReDoc | http://localhost:8000/api/redoc |

---

## 目录

1. [快速启动](#快速启动)
2. [项目结构](#项目结构)
3. [Agent 协作指南](#agent-协作指南)
4. [代码规范与约定](#代码规范与约定)
5. [支持的数据库类型](#支持的数据库类型)
6. [功能模块详解](#功能模块详解)
7. [数据库表结构](#数据库表结构)
8. [API 端点列表](#api-端点列表)
9. [前端页面路由](#前端页面路由)
10. [默认账号](#默认账号)
11. [部署说明](#部署说明)
12. [已知问题与踩坑记录](#已知问题与踩坑记录)

---

## 快速启动

### 后端（端口 8000）

```bash
cd dbmanager/backend
source venv/bin/activate
uvicorn main:app --host 0.0.0.0 --port 8000
```

> **重要**：后端启动必须从 `dbmanager/backend/` 目录运行（`main.py` 会自动注入该目录到 `sys.path`）。

### 前端（开发模式，端口 5173）

```bash
cd dbmanager/frontend
npm run dev -- --port 5173
```

### 初始化数据库

```bash
# 1. 创建数据库
mysql -u root -p -e "CREATE DATABASE dbmanager DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"

# 2. 导入建表脚本
mysql -u root -p dbmanager < dbmanager/backend/init_db.sql
```

### 健康检查

```bash
curl http://localhost:8000/api/health
# 返回: {"status":"ok","version":"1.0.0"}
```

---

## 项目结构

```
dbmanager/
├── AGENTS.md                      # 本文件（Agent 上下文）
├── README.md                      # 项目说明
├── docker-compose.yml             # Docker 部署
├── .gitignore
│
├── backend/
│   ├── main.py                    # FastAPI 入口（含 sys.path 注入）
│   ├── requirements.txt           # Python 依赖
│   ├── init_db.sql                # 完整建表脚本（22 张表）
│   ├── Dockerfile                 # 后端 Docker 镜像
│   ├── .env.example               # 环境变量模板
│   │
│   ├── api/v1/                    # API 路由层
│   │   ├── router.py              # 路由注册（21 个模块）
│   │   └── endpoints/             # 21 个 endpoint 文件
│   │       ├── auth.py            # 认证（3 路由）
│   │       ├── users.py           # 用户管理（7 路由）
│   │       ├── instances.py       # 实例管理（10 路由）
│   │       ├── connections.py     # 连接管理旧版（10 路由）
│   │       ├── query.py           # SQL 查询（8 路由）
│   │       ├── audit.py           # SQL 审计（3 路由）
│   │       ├── permissions.py     # 权限管理（6 路由）
│   │       ├── monitor.py         # 数据库监控（8 路由）
│   │       ├── dashboard.py       # 监控大盘（3 路由）
│   │       ├── knowledge.py       # 知识库（8 路由）
│   │       ├── ops.py             # 运维管理（19 路由）
│   │       ├── workflow.py        # SQL 工单（6 路由）
│   │       ├── masking.py         # 数据脱敏（5 路由）
│   │       ├── tablespace.py      # 表空间分析（2 路由）
│   │       ├── lock.py            # 锁分析（2 路由）
│   │       ├── scheduler.py       # 定时任务（7 路由）
│   │       ├── ai.py              # AI SQL 助手（4 路由）
│   │       ├── sensitive_data.py  # 敏感数据发现（2 路由）
│   │       ├── backup.py          # 备份恢复（12 路由）
│   │       └── alert.py           # 告警管理（占位路由）
│   │
│   ├── models/                    # SQLAlchemy ORM（22 个模型）
│   │   ├── user.py                # User
│   │   ├── instance.py            # DbInstance, InstanceDatabase, InstanceTable
│   │   ├── connection.py          # DbConnection
│   │   ├── audit_log.py           # AuditLog
│   │   ├── query_favorite.py      # QueryFavorite
│   │   ├── slow_query.py          # SlowQuery
│   │   ├── workflow.py            # SqlWorkflow
│   │   ├── masking_rule.py        # MaskingRule
│   │   ├── scheduled_task.py      # ScheduledTask, TaskExecution
│   │   ├── alert.py               # AlertRule, AlertChannel, AlertHistory
│   │   ├── backup.py              # BackupTask, ScheduledBackup
│   │   ├── knowledge.py           # KbCategory, KbSection, KbArticle
│   │   └── permission.py          # InstancePermission, UserInstanceAccess
│   │
│   ├── schemas/                   # Pydantic 请求/响应模型
│   │   ├── user.py, instance.py, connection.py, query.py
│   │   ├── audit.py, monitor.py, ops.py, dashboard.py
│   │   ├── masking.py, workflow.py, permission.py
│   │
│   ├── services/                  # 业务逻辑层（30 个服务）
│   │   ├── user_service.py        # 用户服务
│   │   ├── instance_service.py    # 实例服务（含密码加密/解密）
│   │   ├── connection_service.py  # 连接服务
│   │   ├── knowledge_service.py   # 知识库服务
│   │   ├── knowledge_seed_*.py    # 知识库种子数据（6 个数据库类型）
│   │   ├── db_executor.py         # 多数据库执行器
│   │   ├── scheduler_service.py   # APScheduler 定时任务
│   │   ├── backup_service.py      # 备份恢复
│   │   ├── masking_service.py     # 数据脱敏
│   │   ├── sensitive_data_discovery.py  # 敏感数据扫描
│   │   ├── ai_service.py          # AI SQL 生成
│   │   ├── explain_service.py     # 执行计划分析
│   │   ├── monitoring_service.py  # 监控数据采集
│   │   ├── lock_service.py        # 锁分析
│   │   ├── tablespace_service.py  # 表空间分析
│   │   ├── ddl_service.py         # DDL 工具
│   │   ├── archive_service.py     # 数据归档
│   │   ├── binlog_service.py      # Binlog 解析
│   │   ├── replication_service.py # 主从复制
│   │   ├── workflow_service.py    # 工单审批
│   │   ├── permission_service.py  # 权限管理
│   │   ├── alert_service.py       # 告警服务
│   │   ├── mysql_diagnostics.py   # MySQL 诊断
│   │   └── ...
│   │
│   ├── core/                      # 核心配置
│   │   ├── config.py              # Pydantic Settings
│   │   ├── security.py            # JWT Token 生成/验证
│   │   ├── encryption.py          # AES 密码加密/解密
│   │   └── logger.py              # Loguru 日志配置
│   │
│   ├── db/
│   │   └── database.py            # SQLAlchemy async engine + session
│   │
│   └── venv/                      # Python 虚拟环境
│
├── frontend/
│   ├── src/
│   │   ├── main.ts                # Vue 入口
│   │   ├── App.vue                # 根组件
│   │   ├── index.css              # Tailwind CSS 入口
│   │   │
│   │   ├── router/index.ts        # Vue Router（24 条路由）
│   │   │
│   │   ├── stores/                # Pinia 状态管理
│   │   │   ├── auth.ts            # 认证状态（JWT）
│   │   │   ├── connections.ts     # 连接/实例状态
│   │   │   ├── instances.ts       # 实例列表
│   │   │   └── tabs.ts            # 标签页管理
│   │   │
│   │   ├── api/                   # Axios API 封装（13 个文件）
│   │   │   ├── http.ts            # Axios 实例 + interceptor
│   │   │   ├── index.ts           # 聚合导出
│   │   │   ├── instance.ts        # 实例 API
│   │   │   ├── dashboard.ts       # 监控大盘 API
│   │   │   ├── ops.ts             # 运维 API（17 个函数）
│   │   │   ├── tablespace.ts      # 表空间 API
│   │   │   ├── monitor.ts         # 监控 API（7 个函数）
│   │   │   ├── workflow.ts        # 工单 API
│   │   │   ├── knowledge.ts       # 知识库 API
│   │   │   ├── backup.ts          # 备份 API
│   │   │   ├── alert.ts           # 告警 API
│   │   │   ├── explain.ts         # 执行计划 API
│   │   │   └── sensitiveData.ts   # 敏感数据 API
│   │   │
│   │   ├── views/                 # 页面组件（40 个 .vue 文件）
│   │   │   ├── auth/LoginView.vue
│   │   │   ├── workspace/WorkspaceLayout.vue    # 主布局（含导航栏）
│   │   │   ├── query/QueryView.vue, ExplainView.vue, FavoritesSidebar.vue, SaveFavoriteModal.vue
│   │   │   ├── connections/InstancesView.vue, ConnectionsView.vue, InstanceFormModal.vue, ConnectionFormModal.vue
│   │   │   ├── data-browser/DataBrowserView.vue, DataEditModal.vue
│   │   │   ├── import-export/ImportView.vue, ExportView.vue, ImportExportView.vue
│   │   │   ├── audit/AuditView.vue
│   │   │   ├── users/UsersView.vue, PermissionsView.vue, ApplyPermissionModal.vue
│   │   │   ├── monitor/MonitorView.vue, DashboardView.vue
│   │   │   ├── ops/OpsLayout.vue, DDLView.vue, ArchiveView.vue, BinlogView.vue
│   │   │   │       ReplicationView.vue, TablespaceView.vue, LockAnalysisView.vue
│   │   │   │       BackupView.vue, DiagnosticsView.vue, AlertView.vue
│   │   │   ├── knowledge/KnowledgeView.vue
│   │   │   ├── workflow/WorkflowView.vue, WorkflowDetail.vue
│   │   │   ├── masking/MaskingRulesView.vue, SensitiveDataDiscoveryView.vue
│   │   │   ├── scheduler/SchedulerView.vue
│   │   │   ├── ai/AIAssistantView.vue, SQLOptimizerView.vue
│   │   │   └── common/ConfirmModal.vue
│   │   │
│   │   ├── components/            # 可复用组件
│   │   │   ├── editor/MonacoSQLEditor.vue   # Monaco SQL 编辑器
│   │   │   ├── data/QueryResultTable.vue     # 查询结果表格
│   │   │   ├── layout/ConnectionSidebar.vue  # 连接侧边栏
│   │   │   └── common/                        # 通用组件
│   │   │
│   │   ├── composables/           # Vue Composables
│   │   ├── types/index.ts         # TypeScript 类型定义
│   │   └── utils/                 # 工具函数
│   │
│   └── package.json
│
└── .git/
```

---

## Agent 协作指南

### 给 AI Agent 的快速上下文

当你（AI Agent）被要求修改此项目时，请遵循以下规则：

#### 1. 后端开发规则

- **入口文件**：`backend/main.py`，使用 `uvicorn main:app` 启动
- **工作目录**：必须从 `dbmanager/backend/` 目录运行（`main.py` 自动注入 `sys.path`）
- **导入方式**：使用绝对导入 `from api.v1.endpoints.xxx import ...`，`main.py` 已通过 `sys.path.insert` 确保 `backend/` 在搜索路径中
- **包结构**：`api/`、`services/`、`models/`、`schemas/`、`core/`、`db/` 均为 Python 包（含 `__init__.py`）
- **密码加密/解密**：使用 `InstanceService.get_decrypted_password(instance)` 获取实例密码，不要直接读取 `instance.password`
- **数据库依赖注入**：使用 `get_db()` 获取 async session，使用 `get_current_user()` 获取当前用户
- **新增 API**：在 `api/v1/endpoints/` 下创建文件，然后在 `api/v1/router.py` 中注册

#### 2. 前端开发规则

- **UI 框架**：Tailwind CSS v4（不要使用 Element Plus 或其他 UI 库）
- **CSS 入口**：使用 `@import "tailwindcss"` 而非旧版 `@tailwind` directives
- **状态管理**：Pinia（`stores/auth.ts` 等）
- **HTTP 请求**：Axios（`api/http.ts`），interceptor 已将 `response.data` 解包
  - **重要**：API 文件中返回的是 `axios response`，视图层直接使用 `res` 而非 `res.data`
  - 例如：`const res = await opsApi.getDDL(instance_id)` → `res` 已经是数据对象
- **JWT Token**：前端使用 `jwtDecode`（jwt-decode 4.x 命名导出：`import { jwtDecode } from 'jwt-decode'`）
- **路由守卫**：`router/index.ts` 中的 `beforeEach` 检查 `auth.isLoggedIn`
- **导航栏**：`WorkspaceLayout.vue` 使用 `<Teleport to="body">` 解决 `overflow-hidden` 裁切问题
- **新增页面**：在 `views/` 下创建组件，在 `router/index.ts` 注册路由

#### 3. 多数据库执行器（db_executor.py）

- `MySQLExecutor`：使用 aiomysql，支持 MySQL/TiDB/OceanBase/StarRocks/Doris
- `PostgreSQLExecutor`：使用 asyncpg，支持 PostgreSQL/Greenplum/openGauss
- `MongoDBExecutor`：使用 motor
- `RedisExecutor`：使用 aioredis
- `ClickHouseExecutor`：使用 aiohttp HTTP 协议（FORMAT JSONCompact）
- `DM8Executor`：使用 dmPython（可选依赖，未安装返回友好错误）

#### 4. 测试规则

- 后端测试脚本：`backend/run_api_test.py`（50 个用例覆盖 24 个模块）
- 测试前确保后端服务运行于 `localhost:8000`
- 默认账号 `admin/Admin@123456` 获取 JWT Token
- 部分模块（运维/备份/锁分析等）需要真实数据库实例，测试环境可能失败

#### 5. Git 提交规范

- 远程仓库：`git@gitee.com:xftmfbee/dbmanager.git`（main 分支）
- 提交前确保后端可正常启动（`python -m py_compile main.py` 验证语法）
- 前端确保 `npm run build` 无 TypeScript 错误

### 常见修改场景

| 场景 | 涉及文件 |
|------|---------|
| 新增 API 端点 | `api/v1/endpoints/xxx.py` + `api/v1/router.py` + `schemas/xxx.py` |
| 新增前端页面 | `views/xxx/XxxView.vue` + `router/index.ts` + `api/xxx.ts` |
| 新增数据库表 | `models/xxx.py` + `init_db.sql`（手动同步） |
| 新增知识库文档 | `services/knowledge_seed_xxx.py`（直接 SQL INSERT） |
| 新增 ORM 模型 | `models/xxx.py`（继承 `Base`） |
| 新增定时任务功能 | `services/scheduler_service.py`（APScheduler） |
| 新增数据脱敏规则 | `schemas/masking.py` + `services/masking_service.py` |
| 新增监控指标 | `services/monitor_service.py` + `schemas/monitor.py` |

---

## 代码规范与约定

### 后端（Python）

| 规范 | 说明 |
|------|------|
| 密码哈希 | `hashlib.pbkdf2_hmac`（不用 passlib/bcrypt，Python 3.9 不兼容） |
| Pydantic v2 | `Optional[Any]` 替代 `Optional[Union[...]]`，`pattern=` 替代 `regex=` |
| SQLAlchemy 2.0 | 使用 `select()` 替代旧版 `Query`，async session |
| 异步 ORM | 对象转 Pydantic 前先 `await db.refresh(obj)` |
| JWT | `python-jose[cryptography]`，Token 必须包含 `sub` 字段（用户ID） |
| 邮箱校验 | `pydantic[email]`，默认管理员邮箱 `admin@dbmanager.com` |
| 日志 | `loguru`，日志目录 `backend/logs/` |
| 密码加密存储 | `core/encryption.py`，AES 加密，密钥从 `settings.ENCRYPTION_KEY` 读取 |

### 前端（TypeScript + Vue 3）

| 规范 | 说明 |
|------|------|
| Tailwind CSS v4 | `@import "tailwindcss"` 替代旧 directives |
| JWT 解码 | `import { jwtDecode } from 'jwt-decode'`（4.x 命名导出） |
| API 层 | Axios interceptor 已解包 `response.data`，视图直接用 `res` |
| 图标 | `lucide-vue-next` |
| 图表 | `echarts` + `vue-echarts` |
| 编辑器 | `@monaco-editor/react` → 实际使用 `@guolao/vue-monaco-editor` |
| 路由模式 | `createWebHistory()`（HTML5 History 模式） |

### 关键字段名（容易混淆）

| 位置 | 正确字段 | 错误字段 |
|------|---------|---------|
| orders 表（美容美发） | `paid_amount`, `order_status` | ~~actual_amount~~, ~~status~~ |
| appointments 表 | `appointment_date` | ~~scheduled_at~~ |
| 系统配置表 | `system_configs`（键 `config_key`） | ~~system_settings~~ |
| order_items 表 | `item_id` | ~~service_id~~ |
| ORM 模型类 | `DbInstance`（导入为 `DBInstance`） | ~~DBInstance~~ 直接使用 |
| User 模型状态 | `deleted_at`（TIMESTAMP）+ `status`（字符串） | ~~is_deleted~~, ~~is_active~~ |

---

## 支持的数据库类型

| 数据库 | 连接协议 | 默认端口 | 备注 |
|--------|----------|---------|------|
| MySQL | aiomysql | 3306 | 5.7 / 8.0 / 9.0 |
| PostgreSQL | asyncpg | 5432 | 标准连接 |
| MongoDB | motor | 27017 | 副本集 / 分片集群 |
| Redis | aioredis | 6379 | 单机 / 集群 |
| TiDB | aiomysql | 4000 | 复用 MySQL 驱动 |
| OceanBase | aiomysql | 2881 | 复用 MySQL 驱动 |
| openGauss | asyncpg | 5432 | 复用 PG 驱动 |
| ClickHouse | aiohttp | 8123 | HTTP 协议，FORMAT JSONCompact |
| StarRocks | aiomysql | 9030 | 复用 MySQL 驱动 |
| Doris | aiomysql | 9030 | 复用 MySQL 驱动 |
| Greenplum | asyncpg | 5432 | 复用 PG 驱动 |
| 达梦 DM8 | dmPython | 5236 | 需安装 dmPython，未安装返回友好错误 |

---

## 功能模块详解

### 1. 认证与用户管理

- **JWT 登录认证**：HS256 Token，access_token 有效期 24h（可配置）
- **用户角色**：`admin`（管理员）/ `user`（普通用户）/ `readonly`（只读用户）
- **密码哈希**：hashlib.pbkdf2_hmac（兼容 Python 3.9）
- **用户 CRUD**：管理员可创建、编辑、删除、重置密码

### 2. 实例管理

路由：`/instances`

- 添加 / 编辑 / 删除数据库实例（12 种数据库类型）
- 测试连接（在线状态检测）
- 一键加载元数据（自动同步库名、表名）
- 每个实例可设置默认返回记录数限制（默认 200 条）
- 实例信息：主机 / 端口 / 用户名 / 密码（AES 加密存储）/ 标签 / 描述

### 3. SQL 查询编辑器

路由：`/query`

- Monaco Editor 集成（语法高亮 / 智能补全）
- 多标签页支持
- 实例 + 数据库切换
- 查询结果分页展示
- 高危 SQL 拦截（EXPLAIN 预估影响行数超阈值 -> 强制走工单审批）
- SQL 收藏夹（后端持久化 + 侧边栏）

### 4. 数据可视化浏览

路由：`/data-browser`

- 数据视图（表格展示）+ 结构视图（字段/类型/约束）+ 索引视图
- 行级在线编辑（INSERT / UPDATE / DELETE，主键检测）

### 5. 数据导入导出

路由：`/import`、`/export`

- 支持格式：CSV、JSON
- 导出：自定义分隔符、编码、字段选择
- 导入：预览前 N 行、列映射、错误报告

### 6. SQL 工单审批流

路由：`/workflow`

- 高危 SQL 自动识别（DROP / TRUNCATE / DELETE 全表 / ALTER 等）
- 提交审批 -> 审批人审核 -> 执行 / 拒绝
- 工单状态跟踪（pending / approved / rejected / executed）

### 7. 数据脱敏

路由：`/masking`

- 内置规则：手机号 / 邮箱 / 身份证 / 银行卡 / 自定义正则
- 查询结果自动脱敏
- 敏感数据发现（自动扫描库中疑似敏感字段）

### 8. 监控大盘

路由：`/monitor`、`/monitor-dashboard`

- ECharts 实时折线图：QPS / 连接数 / 缓冲池命中率 / 锁等待
- 告警规则配置（阈值告警）
- 告警历史查询

### 9. 运维管理（OpsLayout）

路由：`/ops`（多 Tab）

| Tab | 功能 |
|-----|------|
| DDL 工具 | 在线 DDL 执行（ALTER TABLE / CREATE INDEX） |
| 归档 | 数据归档（按条件迁移历史数据） |
| Binlog 解析 | MySQL Binlog 实时解析（pymysqlreplication） |
| 主从复制 | 主从状态查看 / 延迟监控 |
| 表空间分析 | Top-N 大表 / 碎片率 / 优化建议 |
| 锁分析 | InnoDB 锁等待链 / 死锁检测 / KILL 会话 |

### 10. 备份恢复

路由：`/backup`

- 手动备份（全库 / 单库）
- 备份历史 + 备份文件管理
- 定时备份（Cron + APScheduler + 自动清理）
- 多数据库支持：MySQL/PG/MongoDB/Redis/ClickHouse/DM8

### 11. 任务调度

路由：`/scheduler`

- APScheduler 后端驱动
- Cron 表达式定时 SQL 任务
- 任务执行历史（成功/失败/耗时/影响行数）

### 12. AI SQL 助手

路由：`/ai-assistant`、`/sql-optimizer`

- 多轮对话生成 SQL
- 支持 Ollama 本地模型 + OpenAI 兼容 API
- SQL 执行计划可视化（EXPLAIN 树形 + 颜色标注）
- AI 自动分析（索引建议 / SQL 改写）

### 13. SQL 审计日志

路由：`/audit`

- 所有 SQL 执行记录 + 统计卡片 + 多条件过滤

### 14. 权限管理

路由：`/permissions`

- 用户申请（实例 + 多选数据库）
- 管理员审批工作流
- 权限撤销

### 15. 数据库知识库

路由：`/knowledge`

- **66+ 篇内置文档**，覆盖 14 种数据库
- 4 大分类：安装部署 / 日常管理 / SQL 参考 / 监控巡检
- 全文搜索

| 数据库 | 文档数 | 说明 |
|--------|--------|------|
| MySQL | 10 篇 | 5.7/8.0/9.0 安装、MGR、主从GTID、版本差异、Prometheus监控 |
| PostgreSQL | 7 篇 | 安装/管理/SQL/监控 + 高可用/复制/常用插件 |
| MongoDB | 14 篇 | 安装/管理/SQL/监控全覆盖 |
| Redis | 4 篇 | |
| ClickHouse | 4 篇 | |
| TiDB | 4 篇 | |
| OceanBase | 4 篇 | |
| openGauss | 4 篇 | |
| Oracle | 4 篇 | 含 RAC/DataGuard/RMAN/PDB |
| SQL Server | 4 篇 | |
| StarRocks | 4 篇 | |
| Doris | 4 篇 | |
| Greenplum | 4 篇 | |
| 达梦 DM8 | 4 篇 | |

### 16. 智能诊断

路由：`/diagnostics`

- MySQL 性能一键诊断
- 问题分类建议（连接数 / 锁 / 缓存 / 慢查询）

---

## 数据库表结构

共 **22 张表**，详细建表语句见 `backend/init_db.sql`。

| 表名 | ORM 模型 | 说明 |
|------|---------|------|
| `users` | User | 用户（admin/user/readonly 角色） |
| `db_instances` | DbInstance | 数据库实例（12 种类型） |
| `instance_databases` | InstanceDatabase | 实例中的数据库 |
| `instance_tables` | InstanceTable | 数据库中的表（元数据缓存） |
| `db_connections` | DbConnection | 连接管理（旧版兼容） |
| `audit_logs` | AuditLog | SQL 审计日志 |
| `query_favorites` | QueryFavorite | SQL 收藏夹 |
| `slow_queries` | SlowQuery | 慢查询记录 |
| `sql_workflows` | SqlWorkflow | SQL 工单审批流 |
| `masking_rules` | MaskingRule | 数据脱敏规则 |
| `scheduled_tasks` | ScheduledTask | 定时任务 |
| `task_executions` | TaskExecution | 任务执行历史 |
| `alert_rules` | AlertRule | 告警规则 |
| `alert_channels` | AlertChannel | 告警渠道配置 |
| `alert_history` | AlertHistory | 告警触发历史 |
| `backup_tasks` | BackupTask | 备份任务记录 |
| `scheduled_backups` | ScheduledBackup | 定时备份计划 |
| `kb_categories` | KbCategory | 知识库分类（14 种数据库） |
| `kb_sections` | KbSection | 知识库章节（安装/管理/SQL/监控） |
| `kb_articles` | KbArticle | 知识库文章（66+ 篇） |
| `instance_permissions` | InstancePermission | 权限申请记录 |
| `user_instance_access` | UserInstanceAccess | 用户有效访问权限 |

---

## API 端点列表

后端共 **125 条路由**（21 个模块），统一前缀 `/api/v1`。

| 模块 | 前缀 | 端点数 | 说明 |
|------|------|--------|------|
| 认证 | `/auth` | 3 | 登录 / 刷新 Token / 获取当前用户 |
| 用户 | `/users` | 7 | 用户 CRUD + 角色管理 |
| 实例 | `/instances` | 10 | 实例 CRUD / 测试连接 / 加载元数据 |
| 连接（旧版） | `/connections` | 10 | 兼容旧版连接管理 |
| 查询 | `/query` | 8 | 执行 SQL / 历史 / 收藏 |
| 审计 | `/audit` | 3 | 日志列表 / 统计 |
| 监控 | `/monitor` | 8 | 实时指标 / 告警配置 |
| 仪表盘 | `/dashboard` | 3 | 概览统计 |
| 运维 | `/ops` | 19 | DDL/归档/Binlog/主从/表空间/锁分析 |
| 备份 | `/backup` | 12 | 备份 CRUD + 定时备份 + 恢复 |
| 工单 | `/workflow` | 6 | 工单提交 / 审批 / 执行 |
| 脱敏 | `/masking` | 5 | 规则管理 + 敏感数据发现 |
| 权限 | `/permissions` | 6 | 申请 / 审批 / 撤销 |
| 任务调度 | `/scheduler` | 7 | 定时任务 CRUD + 历史 |
| AI 助手 | `/ai` | 4 | 对话 / SQL 生成 / 优化 |
| 知识库 | `/knowledge` | 8 | 分类/文章/搜索/详情 |
| 表空间 | `/tablespace` | 2 | 表空间分析 |
| 锁分析 | `/lock` | 2 | 锁等待链 / 死锁 |
| 敏感数据 | `/sensitive-data` | 2 | 敏感数据扫描 |
| 告警 | `/alert` | - | 占位路由 |
| 健康检查 | `/health`（根级） | 1 | 服务状态检查 |

---

## 前端页面路由

共 **24 条路由**，默认首页 `/query`。

| 路径 | 页面 | 说明 |
|------|------|------|
| `/login` | LoginView | 登录页 |
| `/query` | QueryView | SQL 查询编辑器（默认首页） |
| `/instances` | InstancesView | 实例管理 |
| `/connections` | ConnectionsView | 连接管理（旧版兼容） |
| `/data-browser` | DataBrowserView | 数据可视化浏览 |
| `/export` | ExportView | 数据导出 |
| `/import` | ImportView | 数据导入 |
| `/audit` | AuditView | SQL 审计日志 |
| `/permissions` | PermissionsView | 权限申请与审批 |
| `/users` | UsersView | 用户管理 |
| `/monitor` | MonitorView | 监控指标 |
| `/monitor-dashboard` | DashboardView | 监控大盘（ECharts） |
| `/ops` | OpsLayout | 运维管理（6 个 Tab） |
| `/backup` | BackupView | 备份恢复 |
| `/diagnostics` | DiagnosticsView | 智能诊断 |
| `/knowledge` | KnowledgeView | 数据库知识库 |
| `/workflow` | WorkflowView | SQL 工单审批流 |
| `/masking` | MaskingRulesView | 数据脱敏规则 |
| `/sensitive-data` | SensitiveDataDiscoveryView | 敏感数据发现 |
| `/explain` | ExplainView | 执行计划可视化 |
| `/scheduler` | SchedulerView | 定时任务调度 |
| `/ai-assistant` | AIAssistantView | AI SQL 助手 |
| `/sql-optimizer` | SQLOptimizerView | SQL 优化器 |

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

### Docker Compose 一键部署

```bash
cd dbmanager
docker-compose up -d
```

### 环境变量配置（`backend/.env`）

```env
DATABASE_URL=mysql+aiomysql://root:@127.0.0.1:3306/dbmanager
SECRET_KEY=your-secret-key-here
ACCESS_TOKEN_EXPIRE_MINUTES=1440
BACKEND_CORS_ORIGINS=["http://localhost:5173","http://localhost:3000"]
BACKUP_DIR=/tmp/dbmanager_backups
```

---

## 已知问题与踩坑记录

### 1. venv 路径硬编码

目录重组后 venv 中的 shebang 路径和 `VIRTUAL_ENV` 环境变量会指向旧路径，导致 `pip`/`uvicorn` 等命令无法工作。

**解决**：删除旧 venv，重建 `python3 -m venv venv`，再 `pip install -r requirements.txt`。

### 2. apscheduler 未在 requirements.txt 中

`scheduler_service.py` 依赖 `apscheduler`，但未写入 `requirements.txt`。

**解决**：手动 `pip install apscheduler`，并添加到 `requirements.txt`。

### 3. 前端 API 层 res.data 双重解包

Axios interceptor 已将 `response.data` 解包，如果 API 文件再 `.then(res => res.data)` 会导致 `undefined`。

**解决**：API 文件使用 `.then(res => res.data)` 显式解包 axios response，视图层直接使用 `res`。

### 4. alert.py 变成目录

文件名含特殊字符（`<`）会被解释为目录。

**解决**：删除异常目录，重建为正常文件。

### 5. 导航栏下拉菜单被裁切

`<nav class="overflow-hidden">` 裁切了 `absolute` 定位的下拉菜单。

**解决**：使用 `<Teleport to="body">` + `fixed` 定位 + `getBoundingClientRect()` 动态计算位置。

---

*最后更新：2026-05-24*
