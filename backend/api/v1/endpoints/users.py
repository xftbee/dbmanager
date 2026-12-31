from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List
from db.database import get_db
from schemas.user import UserCreate, UserUpdate, UserResponse, UserPasswordChange
from services.user_service import UserService
from services.audit_service import AuditService
from core.security import get_current_user, get_current_admin, validate_password_strength
from models.user import User

router = APIRouter(prefix="/users", tags=["用户管理"])


@router.get("/me", response_model=UserResponse)
async def get_me(current_user: User = Depends(get_current_user)):
    return current_user


@router.put("/me", response_model=UserResponse)
async def update_me(
    body: UserUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    # Non-admin cannot change role
    if body.role and current_user.role != "admin":
        body.role = None
    updated = await UserService.update_user(db, current_user.id, body)
    return updated


@router.put("/me/password")
async def change_my_password(
    body: UserPasswordChange,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    # P1+P2 修复：密码复杂度校验
    pwd_err = validate_password_strength(body.new_password)
    if pwd_err:
        raise HTTPException(status_code=400, detail=pwd_err)
    success = await UserService.change_password(db, current_user.id, body.old_password, body.new_password)
    if not success:
        raise HTTPException(status_code=400, detail="原密码错误")
    return {"message": "密码修改成功"}


@router.get("", response_model=List[UserResponse])
async def list_users(
    current_user: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    return await UserService.get_all_users(db)


# ── API Token（个人长期凭据）────────────────────────────────────────────
@router.get("/me/tokens")
async def list_my_tokens(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """我的 Token 列表。只回前缀，不回明文 —— 明文只在创建时出现一次。"""
    from services import token_service
    return await token_service.list_tokens(db, current_user.id)


@router.post("/me/tokens", status_code=201)
async def create_my_token(
    body: dict,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """新建 Token。`token` 字段**只在这次响应里出现**，之后无法再取回。"""
    from services import token_service
    if token_service.get_context(db) is not None:
        raise HTTPException(status_code=403, detail="API Token 不能用于签发新 Token")

    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="请给 Token 起个名字，便于日后辨认")

    scopes = body.get("scopes")
    expires_days = body.get("expires_days")
    if expires_days is not None:
        try:
            expires_days = int(expires_days)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="expires_days 必须是整数")
        if expires_days <= 0 or expires_days > 3650:
            raise HTTPException(status_code=400, detail="expires_days 需在 1~3650 之间")

    # 普通用户不能给自己签发 write/admin 范围以外的越权 token：
    # scope 的上限不能超过本人角色，否则「readonly 角色发一个 admin token」
    # 就成了给自己提权的后门。
    if current_user.role == "readonly":
        raw = scopes if isinstance(scopes, list) else ["read"]
        if any(str(s) in ("write", "admin") for s in raw):
            raise HTTPException(status_code=403,
                                detail="只读账号不能签发 write/admin 范围的 Token")

    plain, row = await token_service.create_token(
        db, current_user.id, name, scopes=scopes, expires_days=expires_days)

    await AuditService.log_action(
        db=db, user_id=current_user.id, username=current_user.username,
        action_type="token_create", status="success",
        detail=f"签发 API Token #{row.id} {name}（前缀 {row.prefix}）",
    )
    return {
        "id": row.id, "name": row.name, "token": plain, "prefix": row.prefix,
        "scopes": token_service._normalize_scopes(row.scopes),
        "expires_at": row.expires_at,
        "warning": "请立即保存，此 token 不会再次显示",
    }


@router.delete("/me/tokens/{token_id}")
async def revoke_my_token(
    token_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from services import token_service
    ok = await token_service.revoke_token(db, current_user.id, token_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Token 不存在或不属于你")
    await AuditService.log_action(
        db=db, user_id=current_user.id, username=current_user.username,
        action_type="token_revoke", status="success",
        detail=f"吊销 API Token #{token_id}",
    )
    return {"message": "已吊销"}


@router.post("", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def create_user(
    body: UserCreate,
    current_user: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    existing = await UserService.get_user_by_username(db, body.username)
    if existing:
        raise HTTPException(status_code=400, detail="用户名已存在")
    existing_email = await UserService.get_user_by_email(db, body.email)
    if existing_email:
        raise HTTPException(status_code=400, detail="邮箱已存在")
    # P1+P2 修复：密码复杂度校验
    pwd_err = validate_password_strength(body.password)
    if pwd_err:
        raise HTTPException(status_code=400, detail=pwd_err)
    return await UserService.create_user(db, body)


@router.put("/{user_id}", response_model=UserResponse)
async def update_user(
    user_id: int,
    body: UserUpdate,
    current_user: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    user = await UserService.update_user(db, user_id, body)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    return user


@router.delete("/{user_id}")
async def delete_user(
    user_id: int,
    current_user: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    if user_id == current_user.id:
        raise HTTPException(status_code=400, detail="不能删除自己")
    ok, reason = await UserService.delete_user(db, user_id)
    if not ok:
        # 关联数据（审计日志/工单）阻止物理删除时返回 409，而不是静默假成功
        raise HTTPException(status_code=404 if reason == "用户不存在" else 409, detail=reason)
    return {"message": "删除成功"}
