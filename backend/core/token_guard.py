"""API Token 的全局 scope 守卫。

修复背景（GitHub issue #10）：`read` / `write` / `admin` 三档 scope 与
`instance_ids` 限制原先只在 `POST /query/execute` 里判过一次，其它接口
只要 token 认证通过就等价于完整 JWT 会话 —— 一个 `read` token 可以建用户、
发 token、执行工单，限定实例 1 的 token 可以读实例 2 的导出数据。

这里挂成 `/api/v1` 路由级依赖（在请求进入具体端点前执行）：

1. **只读 token（无 write/admin）**：只允许 `GET/HEAD/OPTIONS`，外加
   三个明确只读的 POST 端点（`/query/execute`、`/query/export`、`/query/explain`，
   它们内部还会再做只读 SQL 与写权限判定）；其余写方法一律 403。
2. **Token 管理接口禁用**：任何 API Token 都不能调用 `/users/me/tokens*`
   （读 token 会被上一条拦，写 token 再被这里拦），避免 token 给自己提权、
   续期或生成新 token。
3. **`instance_ids` 限制**：从路径（`/instances/{id}/...`）、查询参数
   （`instance_id` / `connection_id`）与 JSON 请求体（同名字段）提取目标实例，
   不在白名单内即 403。旧连接（`connection_id` 指向 db_connections）在
   带实例限制的 token 下也会被拒 —— 无法证明它对应允许的实例，默认拒绝。

注意：这里用独立短会话再次认证 token（只对 `dbm_` 前缀的 Authorization 生效，
JWT 与匿名请求零开销）。端点里的 `get_current_user` 仍会正常认证，二者
共享同一份认证语义；遇到无效 token 本守卫直接放行，由端点返回统一的 401。
"""
from __future__ import annotations

import json
import re

from fastapi import HTTPException, Request

from services import token_service

_AUTH_PREFIX = "bearer "
_INSTANCE_PATH_RE = re.compile(r"^/api/v1/instances/(\d+)(?:/|$)")
_MODIFY_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# 只读 token 允许调用的 POST 端点（只读 SQL 由端点自身校验）
_READONLY_POST_PATHS = {
    "/api/v1/query/execute",
    "/api/v1/query/explain",
    "/api/v1/query/export",
    # CI 只读审核：只做规则判定，不执行 SQL、不写业务数据
    "/api/v1/sql-rules/audit",
}
_TOKEN_MANAGEMENT_PREFIX = "/api/v1/users/me/tokens"
_MAX_JSON_SNIFF = 256 * 1024


def _extract_bearer(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith(_AUTH_PREFIX):
        return ""
    return auth[len(_AUTH_PREFIX):].strip()


def _extract_body_instance_ids(body: object) -> set:
    out = set()
    if isinstance(body, dict):
        for key in ("instance_id", "connection_id"):
            val = body.get(key)
            if isinstance(val, bool):
                continue
            if isinstance(val, int):
                out.add(val)
            elif isinstance(val, str) and val.strip().isdigit():
                out.add(int(val.strip()))
    return out


async def enforce_token_scope(request: Request) -> None:
    token = _extract_bearer(request)
    if not token_service.looks_like_token(token):
        return

    # 独立短会话认证，拿到 scope 快照；认证失败交给端点返回 401
    from db.database import AsyncSessionLocal
    try:
        async with AsyncSessionLocal() as db:
            user = await token_service.authenticate(db, token)
            if user is None:
                return
            ctx = token_service.get_context(db) or {}
            scopes = dict(ctx.get("scopes") or {})
            try:
                await db.commit()
            except Exception:
                await db.rollback()
    except Exception:
        # 数据库不可用时让端点自行报错，不在守卫里吞掉或误判为已授权
        raise

    method = request.method.upper()
    path = request.url.path
    write_allowed = bool(scopes.get("write") or scopes.get("admin"))

    # 1) Token 管理接口：任何 API Token 都不得调用
    if path.startswith(_TOKEN_MANAGEMENT_PREFIX):
        raise HTTPException(
            status_code=403,
            detail={"code": "TOKEN_CANNOT_MANAGE_TOKENS",
                    "message": "API Token 不能用于查看、签发或吊销 Token，请使用登录会话"},
        )

    # 2) 只读 token 的写方法限制
    if not write_allowed and method not in ("GET", "HEAD", "OPTIONS"):
        if not (method == "POST" and path in _READONLY_POST_PATHS):
            raise HTTPException(
                status_code=403,
                detail={"code": "TOKEN_READONLY",
                        "message": "该 API Token 仅有读取范围，不能调用写/管理接口"},
            )

    # 3) instance_ids 实例范围
    instance_ids = scopes.get("instance_ids")
    if not instance_ids:
        return
    allowed = {int(i) for i in instance_ids}

    candidates = set()
    m = _INSTANCE_PATH_RE.match(path)
    if m:
        candidates.add(int(m.group(1)))
    for key in ("instance_id", "connection_id"):
        for raw in request.query_params.getlist(key):
            if raw.strip().isdigit():
                candidates.add(int(raw.strip()))

    if method in _MODIFY_METHODS:
        ctype = (request.headers.get("content-type") or "").lower()
        if "application/json" in ctype:
            clen = request.headers.get("content-length")
            if clen and clen.isdigit() and int(clen) <= _MAX_JSON_SNIFF:
                try:
                    raw_body = await request.body()
                    if raw_body:
                        candidates |= _extract_body_instance_ids(json.loads(raw_body))
                except Exception:
                    # 非法 JSON 交给端点报 422；这里不因解析失败放行已识别的路径/查询参数
                    pass

    for cid in candidates:
        if cid not in allowed:
            raise HTTPException(
                status_code=403,
                detail={"code": "TOKEN_INSTANCE_SCOPE",
                        "message": f"该 API Token 未被授权访问实例 #{cid}"},
            )
