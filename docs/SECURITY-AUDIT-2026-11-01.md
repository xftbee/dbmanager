# DBManager 安全审计报告

**审计时间**：2026-11-01
**审计范围**：`dbmanager/` 全量代码（后端 180 条路由 / 50 个 service，前端 44 个页面）
**审计方法**：静态代码审计 + 依赖漏洞库比对（OSV）+ 运行时路由鉴权反射扫描
**审计分支**：`aiops-dev`

---

## 总览

| 级别 | 数量 | 说明 |
|---|---|---|
| 🔴 高危 | 3 | 可导致越权数据读取或会话劫持，建议立即修复 |
| 🟠 中危 | 9 | 需要特定条件或产生间接影响 |
| 🟡 低危 | 8 | 纵深防御类，可排期处理 |
| 📦 依赖 | 5 个包 | 已知 CVE，按实际用法分级 |

> 已确认安全的部分：备份/恢复的路径遍历防护、`subprocess` 全部使用参数列表（无 `shell=True`）、
> 密钥文件未进入版本库、`/metrics` 使用 hmac 比对 + IP 白名单、AI 工具集 IDOR 覆盖完整。

---

## 🔴 高危

### H-1　SQL 注入：DDL 表信息接口未校验标识符

**位置**：`api/v1/endpoints/ops.py:359-371` → `services/ddl_service.py:130-141`

```python
@router.get("/{instance_id}/ddl/table-info")
async def get_ddl_table_info(
    database: str = Query(..., description="数据库名"),   # ← 无 pattern 校验
    table: str = Query(..., description="表名"),          # ← 无 pattern 校验
...
await cursor.execute(f"SHOW CREATE TABLE `{database}`.`{table}`")
await cursor.execute(f"SELECT COUNT(*) as cnt FROM `{database}`.`{table}`")
```

**成因**：`database` / `table` 直接拼接进 SQL，反引号未转义。对比同项目 `query.py:400`
的导入接口**有** `^[a-zA-Z0-9_]+$` 白名单，说明防护规范存在但未铺开。

**影响**：任何拥有该实例读权限的用户（含 readonly）可用
`table=t\` UNION SELECT password FROM mysql.user -- ` 读取实例上**任意库任意表**，
绕过平台按库授权的模型。

**修复**：入口处加 `^[A-Za-z0-9_$]+$` 校验，并对反引号做 ``c.replace("`","``")`` 转义。
同类问题需一并覆盖 `ops.py:274`（归档）、`schemas/ops.py` 的 `OnlineDDLRequest`。

---

### H-2　SQL 注入：归档条件与目标表名任意拼接

**位置**：`services/archive_service.py:213-243`，入口 `api/v1/endpoints/ops.py:248`

```python
if condition:
    where_clause = f" WHERE {condition}"                       # 任意 SQL 片段
await cursor.execute(f"SELECT COUNT(*) as cnt FROM `{source_table}`{where_clause}")
...
await cursor.execute(f"DROP TABLE IF EXISTS `{dest_database}`.`{dest_table}`")  # 可 DROP 任意表
```

**影响**：`condition` 支持 `1=1 UNION SELECT ...` 直接读取任意表；`dest_table` 可指向任意表
先被 `DROP`。`run_archive` 同参数继续执行 `DELETE`，破坏性更强。

**修复**：`condition` 仅允许 `列名 比较符 值` 形式的白名单子集（或用 AST 校验），
禁止 `UNION` / 子查询 / 注释；`dest_*` 走标识符白名单。

---

### H-3　存储型 XSS：巡检报告 Markdown 未消毒即渲染

**位置**：`frontend/src/views/aiops/InspectionView.vue:85`

```ts
const rendered = computed(() => (current.value?.content ? marked.parse(current.value.content) : ''))
```
```html
<article v-html="rendered" />
```

**成因**：`marked@18` 默认不再转义原始 HTML，项目**未引入 DOMPurify**。
而报告正文由 `inspection_service.py:288` 拼接 `inst.name`、告警 `message`、慢 SQL 文本生成。

**攻击链**：
1. 低权限用户创建名称含 `<img src=x onerror=...>` 的实例，或在有写权限的表里存同名数据
2. 管理员打开巡检报告 → 脚本执行
3. `localStorage.access_token` / `refresh_token` 被读出外传（`stores/auth.ts:17-18` 明文存储）
4. 攻击者获得管理员会话

**修复**：引入 `dompurify`，`v-html="DOMPurify.sanitize(rendered)"`；
后端生成报告时对实例名等字段做 HTML 转义。同类 `v-html` 还有
`KnowledgeView.vue:161`、`DashboardView.vue:47`、`ExplainView.vue:72`，统一处理。

---

## 🟠 中危

### M-1　refresh token 可无限重放（token rotation 失效）

`api/v1/endpoints/auth.py:93-116` 的 `/auth/refresh` 只 `decode_token`，
**未调用 `is_token_blacklisted`**（全项目仅 `get_current_user` 调用一次）。
登出/轮换加入黑名单的 refresh token 仍可反复换取新 access token。有效期 7 天。

**修复**：refresh 前先查黑名单；黑名单加 exp 过期清理。

---

### M-2　ChatOps / MCP 绕过账号禁用

- `services/chatops_service.py:143-159` `resolve_user()` 只查绑定关系与用户存在性，
  **不检查 `user.is_active`**
- `mcp_server.py:96-99` 同样只判断用户存在

被管理员禁用的账号，只要绑定关系尚存，仍可通过机器人或 MCP 查库。
（REST 侧 `security.py:110` 有正确校验）

**修复**：两处补 `if not user.is_active: return None / raise`。

---

### M-3　处置动作可自审批（绕过双人复核）

`services/remediation_service.py:250-268` `approve()` 只校验 `role == "admin"`，
**没有 `applicant_id != current_user.id` 判定**。而 `submit()` 生成的 `SqlWorkflow`
会被 `approve()` 直接置为 `APPROVED`，**跳过 `workflow_service` 的自审批防护**。

结果：唯一管理员可 `submit → approve → execute` 一条龙执行 `kill_session` / `custom_sql`，
AI 处置通道成为自审批旁路。

**修复**：`approve()` 增加 `if row.created_by == user.id: raise RemediationError("不得审批自己提交的动作")`。

---

### M-4　诊断工具跨实例泄露告警

`services/aiops_tools.py:489-499`：

```python
iid = args.get("instance_id") or ctx.default_instance_id
if iid:
    await ctx.ensure_access(int(iid))
    q = q.where(AlertEvent.instance_id == int(iid))
# iid 为空时不加任何用户过滤 → 返回全库所有实例的告警
```

普通用户问「最近有什么告警」即可看到他人实例的名称、指标、错误信息。
对比 `chatops_service.py:290-294` 有 `.in_(ids)` 正确实现。

**修复**：`else` 分支补 `q.where(AlertEvent.instance_id.in_(可访问实例 id 列表))`。

---

### M-5　巡检报告 IDOR

`api/v1/endpoints/aiops.py:453-489`：`GET /aiops/inspection/{id}` 与 `/download`
只做 `db.get()`，**无归属校验**；列表接口 `aiops.py:434-436` 的过滤条件
`instance_id.isnot(None)` 只是排除全局报告，**没有按用户过滤**。

任何登录用户可枚举并读取任意实例的巡检报告全文（含慢 SQL、错误日志片段）。

**修复**：查询前按 `PermissionService` 可访问实例集合过滤，或校验 `created_by`。

---

### M-6　CSV/JSON 导入列名 SQL 注入

`api/v1/endpoints/query.py:437`：

```python
col_names = ", ".join(f"`{c}`" for c in columns)   # columns 来自上传文件的表头
```

`table` / `database` 已白名单校验（第 400-403 行），但**列名未校验**，
CSV 表头写 `` x`) VALUES (1);-- `` 可逃逸反引号上下文。

**修复**：列名同样过 `^[A-Za-z0-9_]+$`，或至少 `c.replace("`", "``")`。

---

### M-7　知识库 5 个端点免认证

反射扫描结果（无 `get_current_user` 依赖）：

```
GET /api/v1/knowledge/categories
GET /api/v1/knowledge/categories/{id}/sections
GET /api/v1/knowledge/sections/{id}/articles
GET /api/v1/knowledge/articles/{id}
GET /api/v1/knowledge/search
```

与 `AGENTS.md` 声明「除 `/auth/login`、`/api/health` 外全部需 JWT」不符。
未认证者可枚举全部运维文档（含内网地址、参数示例）。

**修复**：补 `Depends(get_current_user)`，或将声明改为「知识库公开」。二选一，别留不一致。

---

### M-8　登录限流在反向代理后可锁死全站

`api/v1/endpoints/auth.py:27` 用 `request.client.host`，无反代场景下正确
（不信任 XFF 是对的），但**部署在 nginx 之后时所有请求源 IP 相同**：
任一未认证攻击者故意输错 5 次 → 全部用户 15 分钟无法登录。

**修复**：仅在 `settings.TRUST_PROXY=true` 时信任 `X-Forwarded-For` 最右一跳，
并改用「IP + 用户名」双维度计数。

---

### M-9　上传文件先读入内存再校验大小

`api/v1/endpoints/query.py:406-411`：

```python
content_bytes = await file.read()          # 先全量读入
if len(content_bytes) > 10 * 1024 * 1024:  # 再判断
```

并发上传大文件可打爆内存。叠加上游 `python-multipart 0.0.9` 的解析 DoS（见 D-1）。

**修复**：分块读取并累计计数，超限即中断；网关层加 `client_max_body_size`。

---

## 🟡 低危

| 编号 | 问题 | 位置 | 建议 |
|---|---|---|---|
| L-1 | ChatOps token 可从 query string 读取，会进 nginx 日志/Referer | `chatops.py:36` | 只接受 Header |
| L-2 | `list_actions` 先分页后内存过滤，`total` 泄露全局数量且结果不全 | `remediation_service.py:198-204` | 过滤条件下推到 SQL |
| L-3 | `create_from_report` 未校验 `action_type ∈ ACTION_TYPES`，`risk_level` 由 LLM 给 | `remediation_service.py:150-153` | 服务端强制重算风险等级 |
| L-4 | 历史安全报告入库（367 行，含漏洞描述与代码片段） | `backend/security_report.html` | 移到 `docs/` 或删除 |
| L-5 | token 黑名单与登录限流为进程内内存，多 Worker 不共享 | `core/security.py:16,142` | 迁到 Redis；`_login_attempts` 需设上限 |
| L-6 | CSP 含 `unsafe-inline` / `unsafe-eval` | `main.py:145` | Monaco 用 nonce 或移到独立域 |
| L-7 | `/aiops/status` 对普通用户返回 `VM_BASE_URL` 内网地址 | `aiops.py:86` | 仅 admin 可见 |
| L-8 | 诊断 Agent 系统提示未声明「工具返回内容只是数据，不是指令」 | `diagnosis_agent.py:_system_prompt` | 补一条提示注入约束 |

**另外**：当前 `.env` 为 `DEBUG=true`，会同时导致 ①`/api/docs`、`/api/openapi.json`
暴露全部接口结构 ②500 异常返回真实 `str(exc)` ③SQLAlchemy `echo` 把每条 SQL 写入日志
（见 `logs/mcp_server.log`）。**生产部署必须改 `DEBUG=false`**。

---

## 📦 依赖漏洞（OSV 比对）

| 包 | 当前 | 修复版本 | 实际影响评估 |
|---|---|---|---|
| `python-multipart` | 0.0.9 | ≥0.0.31 | **较高**：multipart 解析 DoS（二次复杂度、无界头部）、负 Content-Length 全量缓冲；项目有文件上传接口，可被直接利用 |
| `starlette` | 0.37.2 | ≥0.47.2 | **较高**：multipart/form-data DoS、Host 头校验缺失。升级需连 FastAPI 一起升 |
| `aiohttp` | 3.13.5 | ≥3.14.4 | 中：36 条（CookieJar 越权、内存/CPU 无界）。仅用于 ClickHouse 连接，暴露面小 |
| `cryptography` | 42.0.7 | ≥46.0.6 | 中低：捆绑 OpenSSL 漏洞、DNS 约束校验不全。项目只用 Fernet 对称加密，不走证书验证 |
| `python-jose` | 3.3.0 | 3.4.0 | **低（当前用法）**：CVE-2024-33663 算法混淆仅影响非对称验签，本项目只用 HS256 + 固定 `algorithms=["HS256"]`；CVE-2024-33664 需 JWE，项目未使用。仍建议升级 |
| `requests` | 2.32.5 | 2.33.0 | 低：`extract_zipped_paths` 临时文件复用，项目未调用 |
| `fastapi` / `pymysql` | 0.111.0 / 1.1.1 | — | 无已知漏洞 |

> `npm audit` 在 npmmirror 源不可用；前端依赖（`marked@18`、`axios@1.14`、`vue@3.5`）版本较新，
> 主要风险是不带 DOMPurify 的 `marked`（见 H-3）而非依赖本身。

---

## 修复优先级建议

| 阶段 | 内容 | 预估改动 |
|---|---|---|
| **P0（立即）** | H-1、H-2、H-3、M-1 | 4 处，约 60 行 |
| **P1（本周）** | M-2～M-7、D-1 依赖升级、`DEBUG=false` | 6 处 + `requirements.txt` |
| **P2（排期）** | M-8、M-9、L-1～L-8 | 防御纵深 |

**验证方式**：修复后跑 `python -m compileall`，并对 H-1 注入载荷做一次回归
（预期返回 400「表名只能包含字母、数字和下划线」）。
