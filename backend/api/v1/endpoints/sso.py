"""SSO 端点：LDAP 直接登录、OIDC 授权码流程、提供方管理。"""

import json
import secrets
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import (check_login_rate_limit, clear_login_failures,
                           create_access_token, create_refresh_token,
                           get_current_admin, get_current_user,
                           record_login_failure)
from db.database import get_db
from models.access import SsoProvider
from models.user import User
from schemas.user import Token, UserResponse
from services import sso_service
from services.audit_service import AuditService

router = APIRouter(prefix="/sso", tags=["SSO 单点登录"])


# ── 请求模型 ────────────────────────────────────────────────────────────
class LdapLoginRequest(BaseModel):
    provider_id: int
    username: str
    password: str


class ProviderCreate(BaseModel):
    name: str
    type: str                      # ldap / oidc
    config: Dict[str, Any]
    enabled: bool = True
    auto_create_user: bool = False
    default_role: str = "user"
    group_role_map: Optional[Dict[str, str]] = None


class ProviderUpdate(BaseModel):
    name: Optional[str] = None
    config: Optional[Dict[str, Any]] = None
    enabled: Optional[bool] = None
    auto_create_user: Optional[bool] = None
    default_role: Optional[str] = None
    group_role_map: Optional[Dict[str, str]] = None


# ── 内部辅助 ────────────────────────────────────────────────────────────
def _issue_token(user: User) -> Token:
    from datetime import datetime, timezone
    user.last_login = datetime.now(timezone.utc)
    return Token(
        access_token=create_access_token({"sub": str(user.id)}),
        refresh_token=create_refresh_token({"sub": str(user.id)}),
        token_type="bearer",
        user=UserResponse.model_validate(user),
    )


async def _get_provider(db: AsyncSession, provider_id: int) -> SsoProvider:
    p = (await db.execute(
        select(SsoProvider).where(SsoProvider.id == provider_id)
    )).scalar_one_or_none()
    if not p:
        raise HTTPException(404, "SSO 提供方不存在")
    if not p.enabled:
        raise HTTPException(403, "该 SSO 提供方已停用")
    return p


def _provider_view(p: SsoProvider) -> Dict[str, Any]:
    cfg = sso_service.load_config(p)
    return {
        "id": p.id,
        "name": p.name,
        "type": p.type,
        "enabled": bool(p.enabled),
        "auto_create_user": bool(p.auto_create_user),
        "default_role": p.default_role,
        "group_role_map": json.loads(p.group_role_map) if p.group_role_map else {},
        "config": sso_service.mask_config(cfg),
    }


# ── 公开：列出可用的登录方式 ──────────────────────────────────────────────
@router.get("/providers")
async def list_enabled_providers(db: AsyncSession = Depends(get_db)):
    """登录页据此渲染「用 XX 登录」按钮。只暴露 id/name/type，不泄露任何配置。"""
    rows = (await db.execute(
        select(SsoProvider).where(SsoProvider.enabled.is_(True))
    )).scalars().all()
    return [{"id": p.id, "name": p.name, "type": p.type} for p in rows]


# ── LDAP 登录 ──────────────────────────────────────────────────────────
@router.post("/ldap/login", response_model=Token)
async def ldap_login(
    request: Request,
    body: LdapLoginRequest,
    db: AsyncSession = Depends(get_db),
):
    """LDAP 直接校验（用户名密码走 LDAP，不再查本地密码）。"""
    client_ip = request.client.host if request.client else None
    rate_key = f"{client_ip or 'unknown'}|ldap:{body.username}"
    err = check_login_rate_limit(rate_key)
    if err:
        await AuditService.log_action(
            db=db, user_id=None, username=body.username,
            action_type="login", status="blocked", client_ip=client_ip,
            detail=f"SSO-LDAP 登录限流: {err}",
        )
        raise HTTPException(429, err)

    provider = await _get_provider(db, body.provider_id)
    if provider.type != "ldap":
        raise HTTPException(400, "该提供方不是 LDAP 类型")

    cfg = sso_service.load_config(provider)
    try:
        identity = sso_service.ldap_authenticate(cfg, body.username, body.password)
        user = await sso_service.map_user(db, provider, identity)
        await db.commit()
    except ValueError as e:
        record_login_failure(rate_key)
        await AuditService.log_action(
            db=db, user_id=None, username=body.username,
            action_type="login", status="fail", client_ip=client_ip,
            detail=f"SSO-LDAP 失败: {e}",
        )
        raise HTTPException(401, str(e))

    clear_login_failures(rate_key)
    token = _issue_token(user)
    await db.commit()
    await AuditService.log_action(
        db=db, user_id=user.id, username=user.username,
        action_type="login", status="success", client_ip=client_ip,
        detail=f"SSO-LDAP 登录成功（provider #{provider.id}）",
    )
    return token


# ── OIDC 授权码流程 ────────────────────────────────────────────────────
@router.get("/oidc/{provider_id}/authorize")
async def oidc_authorize(
    provider_id: int,
    db: AsyncSession = Depends(get_db),
):
    """返回授权地址。前端拿到后自行跳转（优于后端 302：SPA 能保留来源页）。"""
    provider = await _get_provider(db, provider_id)
    if provider.type != "oidc":
        raise HTTPException(400, "该提供方不是 OIDC 类型")

    cfg = sso_service.load_config(provider)
    state = secrets.token_urlsafe(24)
    nonce = secrets.token_urlsafe(24)
    sso_service.put_pending(state, {
        "provider_id": provider.id, "nonce": nonce, "type": "oidc",
    })
    try:
        url = sso_service.oidc_authorize_url(cfg, state, nonce)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"authorize_url": url, "state": state}


@router.get("/oidc/{provider_id}/callback")
async def oidc_callback(
    provider_id: int,
    code: Optional[str] = Query(None),
    state: Optional[str] = Query(None),
    error: Optional[str] = Query(None),
    format: str = Query("json"),
    db: AsyncSession = Depends(get_db),
):
    """授权码回调。

    `format=redirect` 时 302 到提供方配置的 `post_login_redirect`（把 token 拼在
    query 上）；默认返回 JSON，供前端 popup 模式或自动化测试使用。
    """
    if error:
        raise HTTPException(400, f"提供方返回错误：{error}")
    if not code or not state:
        raise HTTPException(400, "缺少 code 或 state")

    pending = sso_service.pop_pending(state)
    if not pending:
        # 一次性：拿不到就是过期或重放
        raise HTTPException(400, "state 无效或已过期，请重新发起登录")
    if int(pending.get("provider_id")) != int(provider_id):
        raise HTTPException(400, "state 与提供方不匹配")

    provider = await _get_provider(db, provider_id)
    if provider.type != "oidc":
        raise HTTPException(400, "该提供方不是 OIDC 类型")

    cfg = sso_service.load_config(provider)
    try:
        tokens = sso_service.oidc_exchange(cfg, code)
        id_token = tokens.get("id_token")
        if not id_token:
            raise ValueError("提供方未返回 id_token")
        claims = sso_service.verify_id_token(id_token, cfg, nonce=pending.get("nonce"))
        identity = sso_service.oidc_identity(cfg, claims)
        user = await sso_service.map_user(db, provider, identity)
        await db.commit()
    except ValueError as e:
        await AuditService.log_action(
            db=db, user_id=None, username=None,
            action_type="login", status="fail",
            detail=f"SSO-OIDC 失败: {e}",
        )
        raise HTTPException(401, str(e))

    token = _issue_token(user)
    await db.commit()
    await AuditService.log_action(
        db=db, user_id=user.id, username=user.username,
        action_type="login", status="success",
        detail=f"SSO-OIDC 登录成功（provider #{provider.id}）",
    )

    if format == "redirect":
        target = cfg.get("post_login_redirect")
        if not target:
            raise HTTPException(400, "未配置 post_login_redirect，无法重定向")
        sep = "&" if "?" in target else "?"
        return RedirectResponse(
            f"{target}{sep}access_token={token.access_token}"
            f"&refresh_token={token.refresh_token}")
    return token


# ── 管理：提供方 CRUD ───────────────────────────────────────────────────
@router.get("/admin/providers")
async def admin_list(db: AsyncSession = Depends(get_db),
                     current_user: User = Depends(get_current_admin)):
    rows = (await db.execute(select(SsoProvider).order_by(SsoProvider.id))).scalars().all()
    return [_provider_view(p) for p in rows]


@router.post("/admin/providers", status_code=201)
async def admin_create(body: ProviderCreate, db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(get_current_admin)):
    if body.type not in ("ldap", "oidc"):
        raise HTTPException(400, "type 必须是 ldap 或 oidc")
    if (await db.execute(select(SsoProvider).where(
            SsoProvider.name == body.name))).scalar_one_or_none():
        raise HTTPException(400, "同名提供方已存在")

    p = SsoProvider(
        name=body.name,
        type=body.type,
        config=sso_service.dump_config(body.config),
        enabled=body.enabled,
        auto_create_user=body.auto_create_user,
        default_role=body.default_role,
        group_role_map=(json.dumps(body.group_role_map, ensure_ascii=False)
                        if body.group_role_map else None),
    )
    db.add(p)
    await db.flush()
    await AuditService.log_action(
        db=db, user_id=current_user.id, username=current_user.username,
        action_type="sso_provider_create", status="success",
        detail=f"新建 SSO 提供方 #{p.id} {p.name}（{p.type}）",
    )
    return _provider_view(p)


@router.put("/admin/providers/{provider_id}")
async def admin_update(provider_id: int, body: ProviderUpdate,
                       db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(get_current_admin)):
    p = (await db.execute(select(SsoProvider).where(
        SsoProvider.id == provider_id))).scalar_one_or_none()
    if not p:
        raise HTTPException(404, "SSO 提供方不存在")

    if body.name is not None:
        p.name = body.name
    if body.config is not None:
        # 前端回显的是打码后的配置，用户没改密钥时提交回来的还是 "******"，
        # 这里要保留原值，否则一次保存就把真实 secret 覆盖成了六个星号。
        old = sso_service.load_config(p)
        merged = dict(old)
        for k, v in body.config.items():
            if v == "******" and k in old:
                continue
            merged[k] = v
        p.config = sso_service.dump_config(merged)
    if body.enabled is not None:
        p.enabled = body.enabled
    if body.auto_create_user is not None:
        p.auto_create_user = body.auto_create_user
    if body.default_role is not None:
        p.default_role = body.default_role
    if body.group_role_map is not None:
        p.group_role_map = json.dumps(body.group_role_map, ensure_ascii=False)

    await db.flush()
    await AuditService.log_action(
        db=db, user_id=current_user.id, username=current_user.username,
        action_type="sso_provider_update", status="success",
        detail=f"修改 SSO 提供方 #{p.id} {p.name}",
    )
    return _provider_view(p)


@router.delete("/admin/providers/{provider_id}")
async def admin_delete(provider_id: int, db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(get_current_admin)):
    p = (await db.execute(select(SsoProvider).where(
        SsoProvider.id == provider_id))).scalar_one_or_none()
    if not p:
        raise HTTPException(404, "SSO 提供方不存在")
    name = p.name
    await db.delete(p)
    await AuditService.log_action(
        db=db, user_id=current_user.id, username=current_user.username,
        action_type="sso_provider_delete", status="success",
        detail=f"删除 SSO 提供方 #{provider_id} {name}",
    )
    return {"message": "已删除"}
