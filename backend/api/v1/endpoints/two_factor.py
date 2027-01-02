"""本地账号 TOTP 二次验证（2FA）端点（issue #17）。

路由前缀 `/auth/2fa`：
- GET  /status                         我的 2FA 状态（是否开启/是否要求/剩余备份码）
- POST /setup                          生成绑定密钥、otpauth URI 与二维码 SVG
- POST /bind                           提交验证码完成绑定，返回一次性备份码（仅此一次）
- POST /disable                        密码登录会话 + 二次验证通过后关闭
- POST /backup-codes/regenerate        校验后重新生成备份码（旧码全部失效）
- POST /reset/{user_id}                管理员重置指定用户 2FA（使其现有会话失效）

认证口径：
- 普通请求走当前登录会话（Bearer JWT）；API Token 不允许管理 2FA（与 Token 管理
  接口同口径，避免长期凭据给自己换绑第二因素）。
- 严格模式下管理员未绑定 2FA 登录会被 403 拦下并拿到短期 `setup_token`，
  该票据只能用于 `/auth/2fa/setup`、`/auth/2fa/bind`、`/auth/2fa/status`。
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import decode_token, get_client_ip, get_current_admin, get_current_user
from db.database import get_db
from models.user import User
from schemas.totp import (
    TOTPBindRequest,
    TOTPCodeRequest,
    TOTPDisableRequest,
    TOTPRegenerateBackupRequest,
    TOTPResetResponse,
    TOTPStatusResponse,
)
from services import totp_service, token_service
from services.totp_service import TotpError
from services.user_service import UserService

router = APIRouter(prefix="/auth/2fa", tags=["二次验证"])


def _err(e: TotpError) -> HTTPException:
    return HTTPException(status_code=e.status_code, detail={"code": e.code, "message": e.message})


async def _resolve_actor(
    request: Request,
    db: AsyncSession,
    *,
    allow_setup_token: bool = True,
) -> User:
    setup_token = request.headers.get("x-2fa-setup-token")
    if setup_token:
        if not allow_setup_token:
            raise HTTPException(
                status_code=403,
                detail={"code": "TOTP_SETUP_TOKEN_ONLY_FOR_BIND",
                        "message": "绑定票据仅可用于获取密钥与完成绑定"},
            )
        payload = decode_token(setup_token)
        if payload.get("type") != "totp_setup":
            raise HTTPException(
                status_code=401,
                detail={"code": "TOTP_SETUP_TOKEN_INVALID", "message": "无效的绑定票据"},
            )
        sub = payload.get("sub")
        if not sub:
            raise HTTPException(status_code=401, detail="无效的绑定票据")
        user = await UserService.get_user_by_id(db, int(sub))
        if not user or not user.is_active:
            raise HTTPException(status_code=401, detail="用户不存在或已禁用")
        if int(payload.get("ver", 0) or 0) != int(getattr(user, "token_version", 0) or 0):
            raise HTTPException(status_code=401, detail="绑定票据已失效，请重新登录")
        return user

    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="未认证")
    token = auth[7:].strip()
    if token_service.looks_like_token(token):
        raise HTTPException(
            status_code=403,
            detail={"code": "TOKEN_CANNOT_MANAGE_2FA",
                    "message": "API Token 不能查看或修改 2FA，请使用登录会话"},
        )
    return await get_current_user(
        HTTPAuthorizationCredentials(scheme="Bearer", credentials=token), db
    )


@router.get("/status", response_model=TOTPStatusResponse)
async def two_factor_status(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    actor = await _resolve_actor(request, db)
    return await totp_service.get_status(db, actor)


@router.post("/setup")
async def two_factor_setup(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """生成（或覆盖未完成的）TOTP 绑定密钥，返回密钥 / otpauth URI / 二维码 SVG。"""
    actor = await _resolve_actor(request, db)
    client_ip = get_client_ip(request)
    try:
        return await totp_service.start_setup(db, actor, client_ip)
    except TotpError as e:
        await db.commit()
        raise _err(e)


@router.post("/bind")
async def two_factor_bind(
    body: TOTPBindRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """用验证器当前 6 位码确认绑定；响应里的备份码只出现这一次。"""
    actor = await _resolve_actor(request, db)
    client_ip = get_client_ip(request)
    try:
        data = await totp_service.bind(db, actor, body.code, client_ip)
    except TotpError as e:
        await db.commit()
        raise _err(e)
    return data


@router.post("/disable")
async def two_factor_disable(
    body: TOTPDisableRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    actor = await _resolve_actor(request, db, allow_setup_token=False)
    client_ip = get_client_ip(request)
    try:
        return await totp_service.disable(db, actor, body.code, client_ip)
    except TotpError as e:
        await db.commit()
        raise _err(e)


@router.post("/backup-codes/regenerate")
async def two_factor_regenerate_backup_codes(
    body: TOTPRegenerateBackupRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    actor = await _resolve_actor(request, db, allow_setup_token=False)
    client_ip = get_client_ip(request)
    try:
        return await totp_service.regenerate_backup_codes(db, actor, body.code, client_ip)
    except TotpError as e:
        await db.commit()
        raise _err(e)


@router.post("/reset/{user_id}", response_model=TOTPResetResponse)
async def two_factor_admin_reset(
    user_id: int,
    request: Request,
    current_user: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """管理员重置他人 2FA；重置同时递增目标用户 token_version 使其现有会话失效。"""
    if token_service.get_context(db) is not None:
        raise HTTPException(
            status_code=403,
            detail={"code": "TOKEN_CANNOT_MANAGE_2FA",
                    "message": "API Token 不能重置 2FA，请使用登录会话"},
        )
    target: Optional[User] = await UserService.get_user_by_id(db, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    data = await totp_service.admin_reset(db, current_user, target, get_client_ip(request))
    if data.get("reset"):
        # 目标用户会话版本号已 +1，提交以确保旧 token 立即失效（避免异常回滚）
        await db.commit()
    return data
