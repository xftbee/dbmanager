from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List
from db.database import get_db
from schemas.user import UserCreate, UserUpdate, UserResponse, UserPasswordChange
from services.user_service import UserService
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
