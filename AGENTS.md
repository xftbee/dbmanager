# DBManager — 项目功能总览

> 企业级数据库管理平台，类似阿里云 DMS / 华为云 DAS。
> 技术栈：Vue 3 + TypeScript + Tailwind CSS / FastAPI + MySQL（元数据库）

---

## 目录

1. [快速启动](#快速启动)
2. [项目结构](#项目结构)
3. [支持的数据库类型](#支持的数据库类型)
4. [功能模块详解](#功能模块详解)
5. [数据库表结构](#数据库表结构)
6. [API 端点列表](#api-端点列表)
7. [前端页面路由](#前端页面路由)
8. [默认账号](#默认账号)
9. [部署说明](#部署说明)

---

## 快速启动

### 后端（端口 8000）

```bash
cd dbmanager/backend
source venv/bin/activate
uvicorn main:app --host 0.0.0.0 --port 8000
```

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

---

## 项目结构

```
dbmanager/
├── backend/
│   ├── api/v1/endpoints/       # 20 个 API 路由文件
│   ├── services/               # 业务逻辑层（30+ 服务文件）
│   ├── models/                 # SQLAlchemy ORM 模型（14 个文件）
│   ├── core/                   # 配置 / 日志 / 安全
│   ├── db/                     # 数据库连接 / 初始化
│   ├── init_db.sql             # 完整建表脚本（22 张表）
│   ├── main.py                 # FastAPI 入口
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── views/              # 30+ 页面组件
│   │   ├── api/                # Axios API 封装
│   │   ├── router/             # Vue Router
│   │   └── stores/             # Pinia 状态管理
│   └── package.json
├── docker-compose.yml
└── README.md
```

---

## 支持的数据库类型

| 数据库 | 连接协议 | 备注 |
|--------|----------|------|
| MySQL | aiomysql | 5.7 / 8.0 / 9.0 |
| PostgreSQL | asyncpg | 含 Greenplum（复用 PG 驱动） |
| MongoDB | motor | 副本集 / 分片集群 |
| Redis | aioredis | 单机 / 集群 |
| TiDB | aiomysql | 复用 MySQL 驱动 |
| OceanBase | aiomysql | 复用 MySQL 驱动 |
| openGauss | asyncpg | 复用 PG 驱动 |
| ClickHouse | aiohttp | HTTP 协议，端口 8123 |
| StarRocks | aiomysql | 复用 MySQL 驱动，端口 9030 |
| Doris | aiomysql | 复用 MySQL 驱动，端口 9030 |
| Greenplum | asyncpg | 复用 PG 驱动，端口 5432 |
| 达梦 DM8 | dmPython | 端口 5236，需安装 dmPython |

---

## 功能模块详解

### 1. 认证与用户管理

- **JWT 登录认证**：HS256 Token，access_token 有效期可配置
- **用户角色**：`admin`（管理员）/ `user`（普通用户）/ `readonly`（只读用户）
- **密码哈希**：hashlib.pbkdf2_hmac（兼容 Python 3.9，避免 passlib/bcrypt 兼容性问题）
- **用户 CRUD**：管理员可创建、编辑、删除、重置密码

---

### 2. 实例管理

路由：`/instances`

- 添加 / 编辑 / 删除数据库实例（12 种数据库类型）
- 测试连接（在线状态检测）
- 一键加载元数据（自动同步库名、表名）
- 每个实例可设置默认返回记录数限制（默认 200 条）
- 实例信息：主机 / 端口 / 用户名 / 密码（AES 加密存储）/ 标签 / 描述

---

### 3. SQL 查询编辑器

路由：`/query`

- Monaco Editor 集成（语法高亮 / 智能补全）
- 多标签页支持（同时打开多个查询）
- 实例 + 数据库切换
- 查询结果分页展示
- SQL 格式化
- 高危 SQL 拦截（EXPLAIN 预估影响行数超阈值 → 强制走工单审批）
- SQL 执行历史

---

### 4. SQL 收藏夹

- 后端持久化存储
- 侧边栏快速访问
- 分组管理（按标签/描述）

---

### 5. 数据可视化浏览

路由：`/data-browser`

- 数据视图（表格展示）
- 结构视图（字段 / 类型 / 默认值 / 约束）
- 索引视图
- 行级在线编辑（INSERT / UPDATE / DELETE，主键检测）

---

### 6. 数据导入导出

路由：`/import`、`/export`

- 支持格式：CSV、JSON
- 导出：自定义分隔符、编码、字段选择
- 导入：预览前 N 行、列映射、错误报告

---

### 7. SQL 工单审批流

路由：`/workflow`

- 高危 SQL 自动识别（DROP / TRUNCATE / DELETE 全表 / ALTER 等）
- 提交审批 → 审批人审核 → 执行 / 拒绝
- 工单状态跟踪（pending / approved / rejected / executed）
- 工单详情页（SQL 内容 / 审批记录 / 执行结果）

---

### 8. 数据脱敏

路由：`/masking`

| 脱敏类型 | 规则示例 |
|----------|----------|
| 手机号 | 保留前 3 后 4，中间替换为 `****` |
| 邮箱 | 用户名保留首字符，其余替换为 `***` |
| 身份证 | 保留前 6 后 4 |
| 银行卡 | 保留后 4 位 |
| 自定义正则 | 支持自定义匹配规则和替换格式 |

- 查询结果自动脱敏（按字段名和规则匹配）
- 脱敏规则管理（启用 / 禁用 / 编辑）
- 敏感数据发现（自动扫描库中疑似敏感字段）

---

### 9. 监控大盘

路由：`/monitor`、`/monitor-dashboard`

- ECharts 实时折线图：QPS / 连接数 / 缓冲池命中率 / 锁等待
- 监控指标：InnoDB 行锁等待 / 慢查询数 / 线程数 / 内存使用
- 告警规则配置（阈值告警 / 邮件通知）
- 告警历史查询

---

### 10. 运维管理（OpsLayout）

路由：`/ops`（多 Tab 页面）

| Tab | 功能 |
|-----|------|
| DDL 工具 | 在线 DDL 执行（ALTER TABLE / CREATE INDEX） |
| 归档 | 数据归档（按条件迁移历史数据） |
| Binlog 解析 | MySQL Binlog 实时解析（pymysqlreplication） |
| 主从复制 | 主从状态查看 / 延迟监控 |
| 表空间分析 | Top-N 大表 / 碎片率 / 优化建议 |
| 锁分析 | InnoDB 锁等待链 / 死锁检测 / KILL 会话 |

---

### 11. 备份恢复

路由：`/backup`（4 Tab 页面）

| Tab | 功能 |
|-----|------|
| 创建备份 | 手动触发全库 / 单库备份 |
| 备份历史 | 所有备份任务记录（分页） |
| 备份文件 | 按实例浏览备份文件，支持恢复和删除 |
| 定时备份 | Cron 表达式定时备份，支持保留策略自动清理 |

**多数据库备份工具支持：**

| 数据库 | 备份工具 | 恢复工具 |
|--------|----------|----------|
| MySQL / TiDB / MariaDB | mysqldump | mysql |
| PostgreSQL / Greenplum | pg_dump | psql |
| MongoDB | mongodump | mongorestore |
| Redis | redis-cli BGSAVE | redis-cli --pipe |
| ClickHouse | clickhouse-client | clickhouse-client |
| DM8 | dexp | dimp |

**定时备份特性：**
- APScheduler Cron 驱动，服务启动自动加载
- 按 `retention_days` 自动清理过期备份文件
- 支持立即执行（调试 / 手动触发）

---

### 12. 任务调度

路由：`/scheduler`

- APScheduler 后端驱动
- Cron 表达式定时 SQL 任务
- 任务执行历史（成功 / 失败 / 耗时 / 影响行数）
- 任务启用 / 禁用 / 立即执行

---

### 13. AI SQL 助手

路由：`/ai-assistant`

- 多轮对话生成 SQL
- 支持 Ollama 本地模型
- 支持 OpenAI 兼容 API（可自定义 Base URL）
- 上下文感知（可引用当前数据库 Schema）

---

### 14. SQL 执行计划可视化

路由：`/explain`

- EXPLAIN 树形节点展示
- 颜色标注全表扫描 / 危险操作
- 估算行数 / 过滤率 / 使用索引
- AI 自动分析（输出索引建议 / SQL 改写方案）

---

### 15. SQL 优化器

路由：`/sql-optimizer`

- EXPLAIN + AI 联合分析
- 输出索引建议（CREATE INDEX 语句）
- SQL 改写建议
- 执行计划对比

---

### 16. 慢查询分析

- 慢查询记录（自动收集）
- 按耗时 / 频次排序
- SQL 指纹归并
- 一键跳转到执行计划分析

---

### 17. SQL 审计日志

路由：`/audit`

- 所有 SQL 执行记录（用户 / 实例 / 数据库 / 耗时 / 影响行数）
- 统计卡片（今日查询数 / 慢查询数 / 错误数）
- 分页查询 + 多条件过滤

---

### 18. 权限管理

路由：`/permissions`

- 用户申请时选择实例 + 多选数据库
- 管理员审批工作流（批准 / 拒绝）
- 权限撤销
- 有效权限查询（`user_instance_access` 表）

---

### 19. 数据库知识库

路由：`/knowledge`

- **66 篇内置文档**，覆盖 14 种数据库
- 4 大分类：安装部署 / 日常管理 / SQL 参考 / 监控巡检
- 全文搜索

**文档覆盖：**

| 数据库 | 文档数 |
|--------|--------|
| MySQL | 10 篇（5.7/8.0/9.0 安装、MGR、主从GTID、版本差异、Prometheus监控） |
| PostgreSQL | 4 篇 |
| MongoDB | 14 篇（安装/管理/SQL/监控全覆盖） |
| Redis | 4 篇 |
| ClickHouse | 4 篇 |
| TiDB | 4 篇 |
| OceanBase | 4 篇 |
| openGauss | 4 篇 |
| Oracle | 4 篇（含 RAC/DataGuard/RMAN/PDB） |
| SQL Server | 4 篇 |
| StarRocks | 4 篇 |
| Doris | 4 篇 |
| Greenplum | 4 篇 |
| 达梦 DM8 | 4 篇 |

---

### 20. 智能诊断

路由：`/diagnostics`

- MySQL 性能一键诊断
- 问题分类建议（连接数 / 锁 / 缓存 / 慢查询）
- 诊断报告导出

---

## 数据库表结构

共 **22 张表**，详细建表语句见 `backend/init_db.sql`。

| 表名 | 说明 |
|------|------|
| `users` | 用户（admin/user/readonly 角色） |
| `db_instances` | 数据库实例（12 种数据库类型） |
| `instance_databases` | 实例中的数据库 |
| `instance_tables` | 数据库中的表（元数据缓存） |
| `db_connections` | 连接管理（旧版，保持兼容） |
| `audit_logs` | SQL 审计日志 |
| `query_favorites` | SQL 收藏夹 |
| `slow_queries` | 慢查询记录 |
| `sql_workflows` | SQL 工单审批流 |
| `masking_rules` | 数据脱敏规则 |
| `scheduled_tasks` | 定时任务 |
| `task_executions` | 任务执行历史 |
| `alert_rules` | 告警规则 |
| `alert_channels` | 告警渠道配置 |
| `alert_history` | 告警触发历史 |
| `backup_tasks` | 备份任务记录 |
| `scheduled_backups` | 定时备份计划 |
| `kb_categories` | 知识库分类 |
| `kb_sections` | 知识库章节 |
| `kb_articles` | 知识库文章 |
| `instance_permissions` | 权限申请记录 |
| `user_instance_access` | 用户有效访问权限 |

---

## API 端点列表

后端共 **93+ 条路由**，以下为模块级汇总：

| 模块 | 前缀 | 端点数 | 说明 |
|------|------|--------|------|
| 认证 | `/api/v1/auth` | 3 | 登录 / 刷新 Token / 获取当前用户 |
| 用户 | `/api/v1/users` | 6 | 用户 CRUD + 角色管理 |
| 实例 | `/api/v1/instances` | 8 | 实例 CRUD / 测试连接 / 加载元数据 |
| 连接（旧版） | `/api/v1/connections` | 6 | 兼容旧版连接管理 |
| 查询 | `/api/v1/query` | 5 | 执行 SQL / 历史 / 收藏 |
| 审计 | `/api/v1/audit` | 4 | 日志列表 / 统计 |
| 监控 | `/api/v1/monitor` | 7 | 实时指标 / 告警配置 |
| 仪表盘 | `/api/v1/dashboard` | 4 | 概览统计 |
| 运维 | `/api/v1/ops` | 17 | DDL/归档/Binlog/主从/表空间/锁分析 |
| 备份 | `/api/v1/backup` | 10 | 备份 CRUD + 定时备份 + 恢复 |
| 工单 | `/api/v1/workflow` | 6 | 工单提交 / 审批 / 执行 |
| 脱敏 | `/api/v1/masking` | 5 | 规则管理 + 敏感数据发现 |
| 权限 | `/api/v1/permissions` | 6 | 申请 / 审批 / 撤销 |
| 任务调度 | `/api/v1/scheduler` | 7 | 定时任务 CRUD + 历史 |
| AI 助手 | `/api/v1/ai` | 3 | 对话 / SQL 生成 / 优化 |
| 知识库 | `/api/v1/knowledge` | 5 | 文章列表 / 搜索 / 详情 |
| 执行计划 | `/api/v1/explain` | 2 | EXPLAIN 解析 / AI 分析 |
| 告警 | `/api/v1/alert` | 6 | 规则 / 渠道 / 历史 |

---

## 前端页面路由

| 路径 | 页面 | 说明 |
|------|------|------|
| `/login` | LoginView | 登录页 |
| `/query` | QueryView | SQL 查询编辑器（默认首页） |
| `/instances` | InstancesView | 实例管理 |
| `/data-browser` | DataBrowserView | 数据可视化浏览 |
| `/export` | ExportView | 数据导出 |
| `/import` | ImportView | 数据导入 |
| `/audit` | AuditView | SQL 审计日志 |
| `/permissions` | PermissionsView | 权限申请与审批 |
| `/users` | UsersView | 用户管理 |
| `/monitor` | MonitorView | 监控指标 |
| `/monitor-dashboard` | DashboardView | 监控大盘（ECharts） |
| `/ops` | OpsLayout | 运维管理（DDL/归档/Binlog/主从/表空间/锁分析） |
| `/backup` | BackupView | 备份恢复（含定时备份） |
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
# 元数据库（MySQL）
DATABASE_URL=mysql+aiomysql://root:@127.0.0.1:3306/dbmanager

# JWT
SECRET_KEY=your-secret-key-here
ACCESS_TOKEN_EXPIRE_MINUTES=1440

# CORS
BACKEND_CORS_ORIGINS=["http://localhost:5173","http://localhost:3000"]

# 备份文件存储目录
BACKUP_DIR=/tmp/dbmanager_backups
```

### 技术注意事项

- **密码哈希**：使用 `hashlib.pbkdf2_hmac`，不使用 passlib/bcrypt（Python 3.9 兼容性问题）
- **Pydantic v2**：使用 `Optional[Any]`，`pattern=` 替代 `regex=`
- **Tailwind CSS v4**：使用 `@import "tailwindcss"` 替代旧 directives
- **JWT**：前端使用 `jwtDecode`（jwt-decode 4.x 命名导出）
- **ClickHouse**：使用 aiohttp HTTP 协议（FORMAT JSONCompact 解析）
- **DM8**：依赖 dmPython，未安装时返回友好错误提示

---

*最后更新：2026-05-23*
