from fastapi import APIRouter, Depends, HTTPException, status, Request, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession
from datetime import timedelta
from db.database import get_db
from schemas.user import LoginRequest, Token, TokenRefresh
from services.user_service import UserService
from services.audit_service import AuditService
from core.security import (
    create_access_token, create_refresh_token, decode_token,
    get_current_user, get_client_ip, validate_password_strength,
)
from services import login_guard, token_revocation, totp_service
from core.config import settings
from models.user import User

router = APIRouter(prefix="/auth", tags=["认证"])


@router.post("/login", response_model=Token)
async def login(
    request: Request,
    body: LoginRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db)
):
    client_ip = get_client_ip(request)

    # 登录频率限制（按 IP + 用户名双维度，落库跨 worker / 重启生效）
    rate_key = f"{client_ip or 'unknown'}|{body.username}"
    rate_limit_err = await login_guard.check_login_rate_limit(db, rate_key)
    if rate_limit_err:
        await AuditService.log_action(
            db=db,
            user_id=None, username=body.username,
            action_type="login", status="blocked",
            client_ip=client_ip, detail=f"登录限流: {rate_limit_err}"
        )
        # 审计后必须提交：随后抛 429 会让 get_db 回滚整个事务，日志与计数丢失
        await db.commit()
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=rate_limit_err)

    user = await UserService.authenticate_user(db, body.username, body.password)
    if not user:
        # 失败计数要落库：先提交再抛 401，否则异常触发回滚计数为 0
        await login_guard.record_login_failure(db, rate_key)
        await db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误")
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="账户已被禁用")

    # ── 本地账号 TOTP 二次验证（issue #17）─────────────────────────────
    # 失败计数与密码共用同一 `login_attempts` 键（IP|用户名）与窗口口径：
    # 密码对了但第二因素没过，不会清除失败计数；第二因素通过才清零。
    local_account = totp_service.is_local_account(user)
    totp_record = await totp_service.get_record(db, user.id) if local_account else None
    totp_enabled = bool(totp_record and totp_record.enabled)
    setup_required = False
    detail = "登录成功"

    if local_account and totp_enabled:
        supplied = (body.totp_code or body.backup_code or "").strip()
        if not supplied:
            # 第一步通过：不签发任何 token，也不计为失败，等客户端带验证码再来
            await AuditService.log_action(
                db=db, user_id=user.id, username=user.username,
                action_type="login", status="pending", client_ip=client_ip,
                detail="密码校验通过，等待 2FA 第二因素",
            )
            await db.commit()
            return Token(
                two_factor_required=True,
                two_factor_methods=["totp", "backup_code"],
            )
        ok, method, reason = await totp_service.verify_second_factor(db, user, supplied)
        if not ok:
            await totp_service.record_verify_failure(db, user, reason, client_ip)
            await login_guard.record_login_failure(db, rate_key)
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "TOTP_INVALID", "message": reason},
            )
        await totp_service.record_login_verify(db, user, method or "totp", client_ip)
        await login_guard.clear_login_failures(db, rate_key)
        detail = "登录成功（2FA 校验通过：" + ("TOTP" if method == "totp" else "一次性备份码") + "）"
    elif local_account:
        setup_required = totp_service.is_required_for_role(user)
        if setup_required and getattr(settings, "TOTP_ENFORCE_ADMIN_BINDING", False):
            await AuditService.log_action(
                db=db, user_id=user.id, username=user.username,
                action_type="login", status="blocked", client_ip=client_ip,
                detail="管理员未绑定 2FA，严格模式拒绝登录",
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "TOTP_SETUP_REQUIRED",
                    "message": "管理员账号必须先绑定 2FA 才能登录",
                    "setup_token": totp_service.issue_setup_token(user),
                },
            )
        if setup_required:
            detail = "登录成功（管理员未绑定 2FA，需尽快在「二次验证」中绑定）"
        await login_guard.clear_login_failures(db, rate_key)
    else:
        # SSO/LDAP/OIDC 账号由外部 IdP 管理认证，不启用本地 2FA
        await login_guard.clear_login_failures(db, rate_key)

    # 登录成功 - 先写审计日志（同步方式，确保 session 还在）
    await AuditService.log_action(
        db=db,
        user_id=user.id, username=user.username,
        action_type="login", status="success",
        client_ip=client_ip, detail=detail,
    )

    access_token = create_access_token({"sub": str(user.id)},
                                       token_version=user.token_version)
    refresh_token = create_refresh_token({"sub": str(user.id)},
                                         token_version=user.token_version)

    from schemas.user import UserResponse
    return Token(
        access_token=access_token,
        refresh_token=refresh_token,
        token_type="bearer",
        user=UserResponse.model_validate(user),
        two_factor_setup_required=setup_required,
    )


@router.post("/logout")
async def logout(
    request: Request,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """登出：递增会话版本号（该用户全部 access/refresh token 立即失效），并吊销当前 token。"""
    client_ip = get_client_ip(request)
    # 1) 版本号 +1：旧 token 的 ver 落后，access 与 refresh 全部失效（跨设备）
    current_user.token_version = int(current_user.token_version or 0) + 1
    # 2) 当前 access token 落吊销表：即便版本号机制调整也仍是明确失效
    auth_header = request.headers.get("authorization", "")
    if auth_header.startswith("Bearer "):
        await token_revocation.revoke(db, auth_header[7:], reason="logout")
    await db.flush()
    await AuditService.log_action(
        db=db,
        user_id=current_user.id, username=current_user.username,
        action_type="logout", status="success",
        client_ip=client_ip, detail="用户登出（会话版本号递增，全部会话失效）"
    )
    return {"message": "已登出"}


@router.post("/refresh", response_model=Token)
async def refresh_token(body: TokenRefresh, db: AsyncSession = Depends(get_db)):
    """refresh：旧 refresh token 一次性使用（rotation），吊销记录落库跨 worker 生效。"""
    old_token = body.refresh_token
    payload = decode_token(old_token)
    if payload.get("type") != "refresh":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="无效的刷新令牌")
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="无效的刷新令牌")

    user = await UserService.get_user_by_id(db, int(user_id))
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户不存在")

    # 登出（版本号递增）后，旧 refresh token 立即失效
    if int(payload.get("ver", 0) or 0) != int(getattr(user, "token_version", 0) or 0):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="会话已失效，请重新登录")

    # refresh token 一次性使用——重放立即拒绝（记录持久化，多 worker 可见）
    if await token_revocation.is_revoked(db, old_token):
        try:
            await AuditService.log_action(
                db=db, user_id=int(user_id), username=None,
                action_type="refresh", status="blocked",
                detail="检测到 refresh token 重放，已拒绝"
            )
            await db.commit()
        except Exception:
            await db.rollback()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="刷新令牌已使用，请重新登录")

    # Token rotation：旧 refresh token 立即失效
    await token_revocation.revoke(db, old_token, reason="refresh_rotation")

    access_token = create_access_token({"sub": str(user.id)},
                                       token_version=user.token_version)
    new_refresh_token = create_refresh_token({"sub": str(user.id)},
                                             token_version=user.token_version)
    from schemas.user import UserResponse
    return Token(
        access_token=access_token,
        refresh_token=new_refresh_token,
        token_type="bearer",
        user=UserResponse.model_validate(user)
    )
