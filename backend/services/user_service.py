from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from datetime import datetime
from typing import Optional, List, Tuple
from models.user import User
from schemas.user import UserCreate, UserUpdate
from core.security import get_password_hash, verify_password


class UserService:
    @staticmethod
    async def create_user(db: AsyncSession, user_data: UserCreate) -> User:
        hashed_password = get_password_hash(user_data.password)
        user = User(
            username=user_data.username,
            email=user_data.email,
            hashed_password=hashed_password,
            full_name=user_data.full_name,
            role=user_data.role,
        )
        db.add(user)
        await db.flush()
        await db.refresh(user)
        return user

    @staticmethod
    async def get_user_by_id(db: AsyncSession, user_id: int) -> Optional[User]:
        result = await db.execute(select(User).where(User.id == user_id))
        return result.scalar_one_or_none()

    @staticmethod
    async def get_user_by_username(db: AsyncSession, username: str) -> Optional[User]:
        result = await db.execute(select(User).where(User.username == username))
        return result.scalar_one_or_none()

    @staticmethod
    async def get_user_by_email(db: AsyncSession, email: str) -> Optional[User]:
        result = await db.execute(select(User).where(User.email == email))
        return result.scalar_one_or_none()

    @staticmethod
    async def authenticate_user(db: AsyncSession, username: str, password: str) -> Optional[User]:
        user = await UserService.get_user_by_username(db, username)
        if not user:
            return None
        if not verify_password(password, user.hashed_password):
            return None
        # Update last login
        user.last_login = datetime.utcnow()
        await db.flush()
        return user

    @staticmethod
    async def get_all_users(db: AsyncSession) -> List[User]:
        result = await db.execute(select(User).order_by(User.created_at.desc()))
        return list(result.scalars().all())

    @staticmethod
    async def update_user(db: AsyncSession, user_id: int, user_data: UserUpdate) -> Optional[User]:
        user = await UserService.get_user_by_id(db, user_id)
        if not user:
            return None
        update_data = user_data.model_dump(exclude_none=True)
        for key, value in update_data.items():
            setattr(user, key, value)
        await db.flush()
        await db.refresh(user)
        return user

    @staticmethod
    async def change_password(db: AsyncSession, user_id: int, old_password: str, new_password: str) -> bool:
        user = await UserService.get_user_by_id(db, user_id)
        if not user or not verify_password(old_password, user.hashed_password):
            return False
        user.hashed_password = get_password_hash(new_password)
        await db.flush()
        return True

    @staticmethod
    async def delete_user(db: AsyncSession, user_id: int) -> Tuple[bool, str]:
        """删除用户，返回 (是否成功, 失败原因)。

        **必须在本层 flush**：`get_db` 是在路由返回之后才 commit 的，
        外键冲突（audit_logs.user_id / 工单申请人等引用了该用户）会延迟到
        commit 阶段才抛，此时客户端早已拿到 200「删除成功」，实际却已回滚。
        P1-P4 端到端验收就撞上了这个"假成功"。
        """
        user = await UserService.get_user_by_id(db, user_id)
        if not user:
            return False, "用户不存在"
        await db.delete(user)
        try:
            await db.flush()
        except IntegrityError:
            await db.rollback()
            return False, "该用户存在审计日志或关联业务数据，不能物理删除；请改为停用账号（is_active=false）"
        return True, ""

    @staticmethod
    async def ensure_admin_exists(db: AsyncSession):
        """Create default admin if no users exist"""
        result = await db.execute(select(User))
        users = result.scalars().first()
        if not users:
            admin = UserCreate(
                username="admin",
                email="admin@dbmanager.com",
                password="Admin@123456",
                full_name="系统管理员",
                role="admin"
            )
            await UserService.create_user(db, admin)
