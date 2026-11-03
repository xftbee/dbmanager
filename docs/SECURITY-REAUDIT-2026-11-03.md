# DBManager 安全复扫报告

**复扫时间**：2026-11-03  
**复扫范围**：`dbmanager/` 当前工作区（`aiops-dev`，HEAD `6b06212` + 未提交修改）  
**方法**：静态代码审计 + FastAPI 路由鉴权反射扫描 + 实际接口请求验证（ASGI）+ OSV 依赖比对  
**结论**：**没有全部修复**。上次 3 个高危项在当前工作区已修复，但 9 个中危项、多数低危项仍存在；另新发现 2 个 P0 级问题、4 个高/中危越权问题。

> **重要状态说明**：H-1/H-2/H-3 的修复目前只存在于工作区，`git status` 显示 10 个已修改文件 + 3 个未跟踪文件，**尚未提交到 HEAD**。若直接从当前提交部署，这 3 个高危修复不会生效。

---

## 一、上次问题的修复状态

| 编号 | 问题 | 状态 | 验证证据 |
|---|---|---|---|
| H-1 | DDL 表信息 SQL 注入 | ✅ **已修** | 注入载荷返回 400「表名只能包含字母、数字和下划线」；服务层同时做了 `validate_identifier + quote_ident` |
| H-2 | 归档条件/目标表 SQL 注入 | ✅ **核心已修** | 源表名、目标表名、条件注入载荷均返回 422；正常条件返回 200 |
| H-3 | 巡检报告存储型 XSS | ✅ **已修（代码层）** | `sanitizeHtml()` 已接入 `InspectionView` 与 `KnowledgeView`；`v-html` 只剩这两处且均已消毒；`vue-tsc`、`vite build` 通过 |
| M-1 | refresh token 可重放 | ❌ **未修** | 同一个 refresh token 连续调用两次 `/auth/refresh`，两次均返回 200 |
| M-2 | ChatOps/MCP 绕过账号禁用 | ❌ **未修** | `chatops_service.resolve_user()` 不检查 `user.is_active`；`mcp_server._resolve_user()` 同样不检查 |
| M-3 | 处置动作可自审批 | ❌ **未修** | `remediation_service.approve()` 没有 `applicant_id != approver_id` 判断 |
| M-4 | 诊断工具跨实例泄露告警 | ❌ **未修** | `aiops_tools.list_recent_alerts()` 在 `instance_id` 为空时不加任何用户实例过滤 |
| M-5 | 巡检报告 IDOR | ❌ **未修** | 普通用户 `GET /aiops/inspection/1` 与 `/download` 实测均返回 200 |
| M-6 | CSV 导入列名 SQL 注入 | ❌ **未修** | `query.py` 的 `col_names = ", ".join(f"`{c}`" ...)` 仍未校验/转义列名 |
| M-7 | 知识库 5 个端点免认证 | ❌ **未修** | 未登录 `GET /api/v1/knowledge/categories` 返回 200 |
| M-8 | 登录限流仅按 IP | ❌ **未修** | 仍使用 `request.client.host`，无反代可信配置、无「IP + 用户名」维度 |
| M-9 | 上传先读入内存再校验大小 | ❌ **未修** | `await file.read()` 后才判断 10MB |
| L-1～L-8 | 上次低危项 | ❌ **基本未动** | 见第三节 |

**结论**：上次选择的「只修 3 个高危」确实完成了 3 个高危；但若目标是「所有安全问题都已修复」，答案是否定的。

---

## 二、P0：当前最严重问题（新发现）

### P0-1　`/query/export` 可执行任意 SQL，完全绕过工单审批

**位置**：`api/v1/endpoints/query.py:205-245`

`/query/execute` 在 `query.py:104-115` 会调用 `WorkflowService.analyze_sql()`，拦截 `DROP/TRUNCATE/ALTER/无 WHERE DELETE` 等高风险语句；但同一文件的 `/export`：

- 没有调用 `analyze_sql()`
- 没有 `needs_approval()` 判断
- 直接把 `body.sql` 传给 `MySQLExecutor.execute_query()`（`query.py:238`）
- 执行器对非 `SELECT/SHOW/DESCRIBE/EXPLAIN` 语句会 **`await connection.commit()`**（`services/db_executor.py:48-79`）

因此，只要用户具备某个实例的数据库访问权限，就可以向 `/api/v1/query/export` 发送：

```json
{"connection_id": 1, "database": "dbmanager", "sql": "DROP TABLE audit_logs", "format": "csv"}
```

语句会先执行并提交，随后才因结果没有列而报错。`DROP`、`TRUNCATE`、`ALTER`、`UPDATE`、`DELETE` 全部绕过审批流。

**影响**：这是当前最高风险项，属于「审批机制旁路 + 任意 SQL 执行」，直接破坏数据完整性和工单控制。

**修复**：
1. `/export` 复用 `/execute` 的高危 SQL 检测，且限制为只读语句；
2. 执行器层面为导出单独提供 `read_only=True` 参数，禁止非查询语句；
3. 旧版 `connection` 分支补权限校验（见 P0-2）。

---

### P0-2　旧版连接接口全面 IDOR + 表结构接口 SQL 注入

**位置**：
- `api/v1/endpoints/connections.py:56-110`（get/update/delete/test）
- `api/v1/endpoints/connections.py:145-213`（databases/tables/schema）
- `api/v1/endpoints/query.py:94-100`（旧连接查询分支）
- `api/v1/endpoints/query.py:230-234`（旧连接导出分支）
- `services/db_executor.py:104-116`（`DESCRIBE` / `SHOW INDEX` 拼接）

**问题 1：连接对象没有归属校验。**  
`get_connection / update_connection / delete_connection / test_connection` 只判断连接是否存在，不判断 `created_by == current_user.id` 或 admin。任何登录用户只要猜到自增 `conn_id`，就可以：

- 读取他人连接信息（host、port、username、database）
- 修改/删除他人连接
- 用 stored credentials 发起连接测试
- 读取任意数据库列表、表列表、表结构

**问题 2：`table` 直接拼入 SQL。**  
`MySQLExecutor.get_table_schema()` 第 114 行：

```python
await cursor.execute(f"DESCRIBE `{table}`")
await cursor.execute(f"SHOW INDEX FROM `{table}`")
```

`table` 来自 URL 路径，未做白名单校验，也没有反引号转义；结合上面的连接 IDOR，任何登录用户都可以对任意旧连接发起 SQL 注入。

**问题 3：旧版连接查询/导出没有权限检查。**  
`query.py:94-100` 与 `230-234` 在 `connection` 分支只取连接和密码，没有 `created_by` 或 `PermissionService` 校验。因此旧连接可以绕过实例/数据库级权限模型读取数据。

**修复**：
1. 所有 `/{conn_id}` 接口统一走 `get_connection_or_403()`，admin 或 `created_by == user.id` 才可访问；
2. `get_table_schema` 使用 `validate_identifier` + `quote_ident`；
3. 旧连接查询/导出要么下线，要么接入与实例相同的权限校验；
4. 连接创建应限制为 admin，或至少禁止任意内网 host/port（见 P1-3）。

---

### P0-3　权限模型只校验「能否访问」，不校验「read/write」

**位置**：
- `services/permission_service.py:120-135`
- `api/v1/endpoints/query.py:87-96`
- `services/workflow_service.py:45-73`

`UserInstanceAccess` 保存了 `permission_type`（read / write / admin），但 `check_user_access()` **完全没有读取 `permission_type`**，只判断数据库名是否在 `databases` 列表里。

同时 `/query/execute` 对 `UPDATE`、`INSERT`、`DELETE ... WHERE` 的风险等级分别是 `MEDIUM` / `LOW`，`needs_approval()` 只拦截 `HIGH/CRITICAL`。结果是：

- 只读用户可以对有访问权限的库执行 `UPDATE` / `INSERT` / 带 WHERE 的 `DELETE`
- 只读用户可以通过 `/query/import` 的 `replace` 模式执行 `TRUNCATE`
- 只读用户可以通过 `/query/export` 执行任意 DDL（见 P0-1）

**影响**：read/write 权限形同虚设，违反最小权限原则。

**修复**：
1. `check_user_access()` 增加 `required_type="read|write"` 参数并真正判断；
2. 所有写操作、导入、导出、DML 一律要求 `write`；
3. `permission_type` 为空或未知时默认拒绝，而不是放行。

---

## 三、P1：高危/中危越权与信息泄露

### P1-1　备份接口 IDOR：可读他人实例备份记录，可触发任意实例备份

**位置**：`api/v1/endpoints/backup.py:53-85`、`117-124`、`145-152`

- `POST /backup/create` 没有实例归属/权限校验，任何登录用户可触发任意实例备份（后台执行外部命令）
- `GET /backup/list` 没有按用户/实例过滤，实测普通用户可看到实例 1 的备份记录
- `GET /backup/files?instance_id=1` 没有校验，普通用户可读取备份文件清单
- `GET /backup/schedules` 返回所有实例的定时备份计划

**实测**：使用 `sub=2` 的普通用户 token 请求 `/api/v1/backup/list` 返回 200，并返回了实例 1 的备份记录。

**修复**：所有接口先校验实例访问权；`list` 按可访问实例集合过滤；`create` 要求 `write` 权限；`schedules` 非 admin 只返回自己的实例。

### P1-2　实例元数据 IDOR

**位置**：`api/v1/endpoints/instances.py:257-262`、`279-284`

`load_instance_metadata` 与 `get_instance_databases` 没有 `_check_instance_ownership` 或 PermissionService 校验。普通用户直接请求：

```http
GET /api/v1/instances/1/databases
```

实测返回 200，并返回实例 1 的数据库列表（如 `beauty_salon`）。`load-metadata` 还会用实例凭据主动连接目标库，属于未授权网络访问。

**修复**：补 `_check_instance_ownership(instance, current_user)`，并为已授权用户增加 `PermissionService` 分支。

### P1-3　任意用户可创建实例/连接并让服务端访问任意内网地址

**位置**：`api/v1/endpoints/instances.py:49-55`、`api/v1/endpoints/connections.py:43-53`、`schemas/instance.py:5-16`

`POST /instances` 与 `POST /connections` 对任何登录用户开放，`host`/`port` 没有白名单或内网限制。随后 `/instances/{id}/test`、`/connections/{id}/test` 会让后端主动连接用户指定的 `host:port`。

**影响**：已登录用户可以把平台当作内网端口扫描器，甚至访问未授权的内网 MySQL/Redis/Mongo 服务。

**修复**：
1. 实例/连接创建限制为 admin，或引入「允许的网段」配置；
2. `test` 接口单独做 SSRF 校验（禁止 loopback、RFC1918、云元数据地址，除非白名单）；
3. 对 host/port 建立审计记录。

### P1-4　AI 接口的 schema 越权与 SSRF

**位置**：
- `api/v1/endpoints/ai.py:334-365`（`_fetch_schema_info` 无权限校验）
- `api/v1/endpoints/ai.py:174-187`（`/ai/probe` 接受任意 `config.base_url`）
- `services/llm_provider.py:56-73`（`_validate_url` 仅拦截部分内网 IPv4，允许任意 loopback 端口）
- `services/ai_service.py:293-324`（`list_ollama_models` / `test_connection` 完全没有 URL 校验）

`/ai/chat` 传入任意 `instance_id/database` 时，`_fetch_schema_info` 会连接对应实例并读取最多 20 张表的结构，不检查当前用户是否可访问该实例。

`/ai/probe`、`/aiops/diagnose` 的 `config.base_url` 可被普通用户覆盖；实测：

```text
llm_provider  ALLOW http://127.0.0.1:8000
ai_service    BLOCK http://127.0.0.1:8000
```

说明 `llm_provider` 的校验比 `ai_service` 宽松，允许服务端访问本机任意端口；`list_ollama_models` 和 `test_connection` 则连最基本的 URL 校验都没有。

**修复**：
1. `_fetch_schema_info` 增加实例访问权校验；
2. 统一使用一个 SSRF 校验器，禁止所有回环/私网/元数据地址，并限制端口；
3. 对 `base_url` 做 DNS 解析后校验实际 IP，防 DNS rebinding；
4. 删除或收紧 `/ai/ollama/models` 的 `base_url` 参数。

### P1-5　refresh token 重放（M-1 仍未修）

**位置**：`api/v1/endpoints/auth.py:93-106`

`/auth/refresh` 只把旧 token 加入黑名单，**没有先检查 `is_token_blacklisted(old_token)`**。实测同一个 refresh token 连续两次调用均返回 200，token rotation 实际失效。

**修复**：`decode_token` 后立即检查黑名单；首次刷新后旧 token 必须拒绝。

### P1-6　ChatOps / MCP 绕过禁用账号（M-2 仍未修）

**位置**：`services/chatops_service.py:143-159`、`mcp_server.py:93-100`

两处都只判断用户存在，不判断 `user.is_active`。管理员禁用账号后，已绑定的飞书/企微/钉钉用户仍可通过机器人查库；MCP 同样以 `MCP_USERNAME` 身份继续工作。

**修复**：两处补 `if not user.is_active: return None / raise`。

### P1-7　处置动作自审批（M-3 仍未修）

**位置**：`services/remediation_service.py:250-268`

`approve()` 只校验 `user.role == "admin"`，没有检查 `row.created_by == user.id`，并且直接把关联 `SqlWorkflow` 置为 `APPROVED`。唯一管理员可以 `submit → approve → execute` 一条龙执行 `kill_session` / `custom_sql`，绕过双人复核。

**修复**：`approve()` 增加申请人校验；ChatOps 的「审批」命令同样复用该判断。

### P1-8　巡检报告 IDOR（M-5 仍未修）

**位置**：`api/v1/endpoints/aiops.py:453-489`

`get_inspection` / `download_inspection` 只 `db.get()`，没有归属或实例访问校验。实测普通用户 `GET /api/v1/aiops/inspection/1` 返回 200，`/download` 也返回完整 Markdown 报告。

**修复**：按 `instance_id` 走 PermissionService；全局报告仅 admin 可读。

### P1-9　诊断工具跨实例泄露告警（M-4 仍未修）

**位置**：`services/aiops_tools.py:489-499`

`iid = args.get("instance_id") or ctx.default_instance_id`；`iid` 为空时完全不追加实例过滤，返回所有用户实例的告警（实例 ID、指标、message）。

**修复**：`else` 分支按当前用户可访问实例集合 `.in_(ids)` 过滤；无任何可访问实例时返回空。

### P1-10　CSV 导入列名注入 / TRUNCATE 无审批（M-6 仍未修）

**位置**：`api/v1/endpoints/query.py:437-453`

`col_names = ", ".join(f"`{c}`" for c in columns)` 的 `columns` 来自 CSV 表头，没有白名单/转义；`mode == "replace"` 直接执行 `TRUNCATE TABLE`，没有高危审批。

**修复**：列名过 `^[A-Za-z0-9_]+$` 或至少 `replace("`","``")`；`replace` 模式要求 `write` 权限并走工单。

---

## 四、P2：中低危与纵深防御

| 编号 | 问题 | 位置 | 状态/建议 |
|---|---|---|---|
| P2-1 | 表空间分析在 `database` 为空时权限判断被绕过 | `tablespace.py:29-38` | 当前因 `AsyncSession`/`.query` 混用实际 500，属**潜在越权**；补统一异步查询 + 无条件拒绝无权限 |
| P2-2 | 单表分析无任何权限校验 | `tablespace.py:46-62` | 同样当前可能因同步 Session 失败，但修复功能后即成越权 |
| P2-3 | 监控参数诊断无实例权限校验 | `monitor.py:421-440` | 普通用户可请求任意实例；当前实例密码为空时 400，配置密码后即泄露参数/状态 |
| P2-4 | 定时任务执行历史无权限校验 | `scheduler.py:130-139` | 任何登录用户可按 task_id 读取他人任务执行结果 |
| P2-5 | 敏感数据规则生成无实例/管理员校验 | `sensitive_data.py:98-155` | 任何登录用户可为任意实例批量创建脱敏规则，影响全局数据展示 |
| P2-6 | 告警采集目标列表返回全部实例 | `alert.py:376-384` | 普通用户可枚举所有实例名/采集状态 |
| P2-7 | 巡检报告列表对非 admin 只排除全局报告，未按用户过滤 | `aiops.py:425-449` | 列表不泄露实例报告，但 `get` 仍 IDOR（P1-8） |
| P2-8 | 由报告生成处置动作未校验报告创建人 | `remediation_service.py:123-175` | 有实例访问权者可读取他人报告中的 actions/command |
| P2-9 | 诊断 Agent 未声明「工具返回是数据，不是指令」 | `diagnosis_agent.py:_system_prompt` | 提示注入可诱导错误工具选择/错误处置建议 |
| P2-10 | `list_actions` 先分页后内存过滤 | `remediation_service.py:179-204` | `total` 泄露全局数量，分页结果不完整 |
| P2-11 | 登录限流只按 IP | `auth.py:25-40`、`security.py:141-185` | 反代后所有人同一 IP，可锁死全站；建议 IP+用户名双维度 |
| P2-12 | 上传文件先全量读入再判断 10MB | `query.py:406-411` | 并发大文件可打爆内存；分块读取 + 网关限制 |
| P2-13 | token 黑名单/登录限流为进程内内存 | `security.py:16,142` | 多 Worker 不共享；迁 Redis |
| P2-14 | `security_report.html` 仍被 Git 跟踪 | `backend/security_report.html` | 含历史漏洞描述与代码片段，建议移出仓库 |
| P2-15 | CSP 含 `unsafe-inline` / `unsafe-eval` | `main.py:145` | Monaco 需要，但削弱 XSS 防护；考虑 nonce/独立域 |
| P2-16 | `/aiops/status` 向普通用户返回 `VM_BASE_URL` | `aiops.py:74-98` | 内网地址泄露；仅 admin 可见 |
| P2-17 | ChatOps token 可从 query string 读取 | `chatops.py:35-46` | 会进 nginx/Referer 日志；只接受 Header |
| P2-18 | 备份恢复路径校验用 `startswith` | `backup.py:99-104` | `/backups_evil` 可绕过；改 `Path.is_relative_to()`/`commonpath` |
| P2-19 | 知识库 5 个端点免认证 | `knowledge.py:106-150` | 未登录实测 200；与「除登录/健康检查外全部 JWT」的声明矛盾 |
| P2-20 | 当前 `DEBUG=true` | `backend/.env` | `/api/docs`、`/api/openapi.json` 暴露；500 返回真实异常；SQLAlchemy echo 泄露 SQL |
| P2-21 | 前端 token 存 localStorage | `frontend/src/stores/auth.ts` | XSS 一旦成功即可窃取；HttpOnly Cookie 更稳 |
| P2-22 | `security.py` 黑名单随机清理最近一半 | `security.py:70-79` | 可能误删未过期 token，且无过期时间清理 |

---

## 五、依赖漏洞（OSV 复核）

| 包 | 当前 | OSV 命中数 | 评估与建议 |
|---|---|---|---|
| `python-multipart` | 0.0.9 | **16** | 项目有文件上传，multipart DoS 可直接触发；升级 ≥0.0.31 |
| `starlette` | 0.37.2 | **14** | multipart/Host 校验等；随 FastAPI 升级到 ≥0.47.2 |
| `aiohttp` | `requirements.txt` 为 **3.9.5**，venv 为 3.13.5 | **76（3.9.5）** | 干净部署会装 3.9.5，漏洞面远大于当前 venv；升级 ≥3.14.4 并锁版本 |
| `cryptography` | 42.0.7 | **11** | 升级 ≥46.0.6；当前仅用 Fernet，实际影响中低 |
| `python-jose` | 3.3.0 | **7** | 当前只用 HS256 + 固定算法，算法混淆影响低；仍建议升 3.4.0 |
| `requests` | 2.32.5 | **2** | 项目未调用相关接口，低；可升 2.33.0 |

> OSV 命中数不代表全部可利用；但 `python-multipart`、`starlette`、`aiohttp` 与项目上传/HTTP 服务直接相关，应优先升级。

---

## 六、本次验证记录

| 验证项 | 结果 |
|---|---|
| 后端 `compileall`（core/services/schemas/api/main/mcp） | ✅ 通过 |
| 前端 `vue-tsc --noEmit` | ✅ 通过 |
| 前端 `vite build` | ✅ 通过（5.51s，chunk 过大警告非安全） |
| H-1 注入载荷 | ✅ 400 拦截 |
| H-2 源表/条件/目标表注入 | ✅ 422 拦截 |
| H-2 正常归档条件 | ✅ 200 |
| refresh token 重放 | ❌ 连续两次均 200 |
| 未登录知识库 | ❌ 200 |
| 普通用户读取实例 1 数据库列表 | ❌ 200 |
| 普通用户读取实例 1 备份列表 | ❌ 200 |
| 普通用户读取巡检报告 1 与下载 | ❌ 200 |
| 普通用户访问运维归档 | ✅ 403（admin-only） |
| SSRF 校验对比 | ❌ `llm_provider` 允许 `127.0.0.1:8000` / `localhost:6379`；`ai_service` 拒绝 |

---

## 七、修复优先级

### P0（立即）

1. **P0-1** `/query/export` 任意 SQL 执行：加只读约束 + 高危审批
2. **P0-2** 旧版 `connections`/`query` 连接 IDOR + 表结构 SQL 注入
3. **P0-3** `permission_type` 真正参与鉴权（read 不得写）

### P1（本周）

4. P1-1 备份接口 IDOR
5. P1-2 实例元数据 IDOR
6. P1-3 实例/连接创建的网络访问控制
7. P1-4 AI schema 越权 + SSRF 统一校验
8. P1-5 refresh 重放
9. P1-6 禁用账号绕过
10. P1-7 处置自审批
11. P1-8 巡检报告 IDOR
12. P1-9 告警跨实例泄露
13. P1-10 CSV 列名注入 / TRUNCATE 审批

### P2（排期）

14. P2-1～P2-22 纵深防御与依赖升级

---

## 八、最终判断

- **不能认为「所有安全问题都已修复」**。
- 上次的 3 个高危项在当前工作区已修复，但 **未提交**；当前 HEAD 仍是旧版本。
- 当前代码中仍存在 **1 个 P0 任意 SQL 执行旁路、1 个 P0 旧连接全面 IDOR、1 个 P0 读写权限失效**，以及多个可直接读取他人实例元数据/备份/巡检报告的中危越权。
- 建议先处理 P0-1～P0-3，再统一修复所有「实例/连接 IDOR」入口，最后升级依赖并将 `DEBUG=false`。

---

*报告生成：2026-11-03*
