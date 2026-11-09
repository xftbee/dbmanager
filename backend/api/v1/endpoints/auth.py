from fastapi import APIRouter, Depends, HTTPException, status, Request, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession
from datetime import timedelta
from db.database import get_db
from schemas.user import LoginRequest, Token, TokenRefresh
from services.user_service import UserService
from services.audit_service import AuditService
from core.security import (
    create_access_token, create_refresh_token, decode_token,
    get_current_user, add_token_to_blacklist, is_token_blacklisted,
    check_login_rate_limit, record_login_failure, clear_login_failures,
    validate_password_strength,
)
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
    client_ip = request.client.host if request.client else None

    # P1 修复：登录频率限制（按 IP + 用户名双维度，防反代后全站锁死与定向撞库）
    rate_key = f"{client_ip or 'unknown'}|{body.username}"  # IP 维度
    rate_limit_err = check_login_rate_limit(rate_key)
    if rate_limit_err:
        await AuditService.log_action(
            db=db,
            user_id=None, username=body.username,
            action_type="login", status="blocked",
            client_ip=client_ip, detail=f"登录限流: {rate_limit_err}"
        )
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=rate_limit_err)

    user = await UserService.authenticate_user(db, body.username, body.password)
    if not user:
        # P1 修复：记录失败次数（IP + 用户名双维度）
        record_login_failure(rate_key)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误")
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="账户已被禁用")

    # 登录成功 - 清除失败计数
    clear_login_failures(rate_key)

    # 登录成功 - 先写审计日志（同步方式，确保 session 还在）
    await AuditService.log_action(
        db=db,
        user_id=user.id, username=user.username,
        action_type="login", status="success",
        client_ip=client_ip, detail="登录成功"
    )

    access_token = create_access_token({"sub": str(user.id)})
    refresh_token = create_refresh_token({"sub": str(user.id)})

    from schemas.user import UserResponse
    return Token(
        access_token=access_token,
        refresh_token=refresh_token,
        token_type="bearer",
        user=UserResponse.model_validate(user)
    )


@router.post("/logout")
async def logout(
    request: Request,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """P1 修复：登出时将当前 token 加入黑名单"""
    client_ip = request.client.host if request.client else None
    # 将当前 access token 加入黑名单
    auth_header = request.headers.get("authorization", "")
    if auth_header.startswith("Bearer "):
        add_token_to_blacklist(auth_header[7:])
    await AuditService.log_action(
        db=db,
        user_id=current_user.id, username=current_user.username,
        action_type="logout", status="success",
        client_ip=client_ip, detail="用户登出"
    )
    return {"message": "已登出"}


@router.post("/refresh", response_model=Token)
async def refresh_token(body: TokenRefresh, db: AsyncSession = Depends(get_db)):
    """P1 修复：refresh 时将旧 refresh token 加入黑名单（token rotation，一次性使用）"""
    old_token = body.refresh_token
    payload = decode_token(old_token)
    if payload.get("type") != "refresh":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="无效的刷新令牌")
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="无效的刷新令牌")

    # P0 修复（2026-11-03）：refresh token 一次性使用——重放立即拒绝
    if is_token_blacklisted(old_token):
        # 审计失败不能影响安全拒绝本身（audit_logs.user_id 非空，此处无合法身份）
        try:
            await AuditService.log_action(
                db=db, user_id=int(user_id), username=None,
                action_type="refresh", status="blocked",
                detail="检测到 refresh token 重放，已拒绝"
            )
        except Exception:
            pass
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="刷新令牌已使用，请重新登录")

    user = await UserService.get_user_by_id(db, int(user_id))
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户不存在")

    # Token rotation：旧 refresh token 立即失效
    add_token_to_blacklist(old_token)

    access_token = create_access_token({"sub": str(user.id)})
    new_refresh_token = create_refresh_token({"sub": str(user.id)})
    from schemas.user import UserResponse
    return Token(
        access_token=access_token,
        refresh_token=new_refresh_token,
        token_type="bearer",
        user=UserResponse.model_validate(user)
    )
