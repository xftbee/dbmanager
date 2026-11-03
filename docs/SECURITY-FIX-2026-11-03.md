# 安全修复报告（2026-11-03）

对应复扫报告：`docs/SECURITY-REAUDIT-2026-11-03.md`
回归脚本：`backend/tests/security_regression.py`（29 项断言，全部通过）

## 一、修复清单

### P0（可导致越权/数据破坏/凭据窃取）

| ID | 问题 | 修复方式 | 涉及文件 |
|---|---|---|---|
| P0-1 | `/query/export` 可执行任意 SQL，绕过工单审批 | 新增 `ensure_readonly_sql()`：去注释后必须以 SELECT/SHOW/DESC/EXPLAIN/WITH 开头，禁多语句、禁 `INTO OUTFILE`；旧连接导出补归属校验 | `core/sql_safety.py`、`api/v1/endpoints/query.py` |
| P0-2 | 旧版 `/connections` 全面 IDOR + `DESCRIBE` 表名注入 | 统一 `_get_owned_connection()`（仅创建者/管理员）；`get_table_schema` 路径参数走 `validate_identifier`，执行器内再用 `quote_ident` 兜底 | `api/v1/endpoints/connections.py`、`services/db_executor.py` |
| P0-3 | read/write 权限未生效，只读用户可写 | 新增 `check_user_write_access()`；`/query/execute`、`/query/import` 写语句强制写权限，`readonly` 角色全局禁写；Redis 用只读命令白名单单独判定 | `services/permission_service.py`、`api/v1/endpoints/query.py` |

### P1（越权读取、认证缺陷、注入面）

| 问题 | 修复方式 | 涉及文件 |
|---|---|---|
| refresh token 可无限重放 | `/auth/refresh` 先查黑名单，重放直接 401；审计写入失败不影响拒绝 | `api/v1/endpoints/auth.py` |
| ChatOps / MCP 绕过禁用账号 | 两处均增加 `user.is_active` 校验 | `services/chatops_service.py`、`mcp_server.py` |
| 处置动作可自审批 | `approve()` 增加 `created_by == approver` 拒绝 | `services/remediation_service.py` |
| 巡检报告 IDOR（详情/下载） | 新增 `_guard_inspection_access()`，非管理员需实例授权；列表按可访问实例过滤，无实例归属的全局报告仅管理员可见 | `api/v1/endpoints/aiops.py` |
| 诊断告警跨实例泄露 | `list_recent_alerts` 强制 `instance_id`（工具 schema 同步改为 required） | `services/aiops_tools.py` |
| CSV/JSON 导入列名注入 | 列名 `^[A-Za-z0-9_$]+$` 白名单校验 | `api/v1/endpoints/query.py` |
| 知识库 5 个读接口免认证 | 路由级 `dependencies=[Depends(get_current_user)]` | `api/v1/endpoints/knowledge.py` |
| 登录限流仅按 IP（反代可锁全站） | 限流键改为 `IP|username` | `api/v1/endpoints/auth.py` |
| 上传先读内存再校验大小 | 先查 `Content-Length`，超限直接 413 | `api/v1/endpoints/query.py` |
| `/ai/probe` 可探测本机任意端口 | 回环地址仅放行 AI 端口（11434 及自定义 AI_BASE_URL 端口）；`probe` 仅管理员可用，且先校验地址再调用，避免降级重试掩盖拒绝 | `services/llm_provider.py`、`api/v1/endpoints/ai.py` |
| 实例库列表 / 备份 / 诊断 / 表空间越权读 | 分别补实例归属或库级权限校验；表空间对非管理员强制指定 `database`，禁止跨库汇总 | `instances.py`、`backup.py`、`monitor.py`、`tablespace.py` |
| 3 参 `check_user_access` 调用导致 TypeError | `database` 参数改为可选，省略时退化为实例级校验（RCA/容量/告警等场景） | `services/permission_service.py` |

### 依赖与运行配置

| 项 | 变化 |
|---|---|
| fastapi | 0.111.0 → 0.128.8（带来 starlette 0.37.2 → 0.49.3） |
| python-multipart | 0.0.9 → 0.0.20 |
| aiohttp | 3.9.5（requirements）→ 3.13.5（与 venv 一致） |
| cryptography | 42.0.7 → 50.0.2 |
| JWT 库 | python-jose 3.5.0（含未修复的算法混淆 CVE-2024-33663）→ **PyJWT 2.15.1**，仅 HS256 用法完全兼容 |
| `.env` | `DEBUG=true` → `false`：关闭 `/api/docs`、`/openapi.json`、500 异常详情、SQLAlchemy SQL echo |

## 二、回归结果

`backend/tests/security_regression.py`：**29/29 通过**

覆盖：登录/refresh 重放、H-1/H-2 注入、导出只读、旧连接 IDOR、表结构注入、读写权限、实例/备份/监控/表空间/巡检越权、知识库认证、probe SSRF、自审批、告警实例必填。

运行中服务抽查（`DEBUG=false`）：

```
knowledge-anon      401
refresh-1           200
refresh-replay      401
export-DROP         400
tableinfo-inject    400
/api/docs           404
```

## 三、遗留与说明

1. **依赖仍存在 OSV 告警的版本上限**：本机 PyPI 源可获取的最新版本为
   `starlette 0.49.3` / `python-multipart 0.0.20` / `aiohttp 3.13.5`；
   OSV 显示的修复版本（starlette 1.x、multipart 0.0.31、aiohttp 3.14.4）尚不可安装。
   已升级到可用最新版，并在上传入口加 10MB 硬限制降低 multipart DoS 影响面。
   后续源更新后建议再执行 `pip install -U fastapi starlette python-multipart aiohttp`。
2. **token 黑名单仍是进程内存**：多 worker 部署时需换 Redis，否则跨进程不共享。
3. **旧连接（`/connections`）无权限体系**：本次收敛为「仅创建者/管理员」，
   长期应推动前端全面迁移到实例 + 权限申请模型后下线该模块。
4. **`.env` 已关闭 DEBUG**：如需临时查看接口文档，把 `DEBUG=true` 改回并重启即可，
   但不要在生产环境开启。
