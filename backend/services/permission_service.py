from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete
from typing import Optional, List
import json
from datetime import datetime

from models.permission import InstancePermission, UserInstanceAccess
from models.user import User
from schemas.permission import PermissionCreate, PermissionUpdate


class PermissionService:
    @staticmethod
    async def create_permission(db: AsyncSession, data: PermissionCreate, user_id: int) -> InstancePermission:
        """创建权限申请"""
        permission = InstancePermission(
            user_id=user_id,
            instance_id=data.instance_id,
            databases=json.dumps(data.databases),
            permission_type=data.permission_type,
            reason=data.reason,
            status="pending"
        )
        db.add(permission)
        await db.flush()
        await db.refresh(permission)
        return permission

    @staticmethod
    async def get_pending_permissions(db: AsyncSession) -> List[InstancePermission]:
        """获取待审批的权限申请"""
        result = await db.execute(
            select(InstancePermission)
            .where(InstancePermission.status == "pending")
            .order_by(InstancePermission.created_at.desc())
        )
        return list(result.scalars().all())

    @staticmethod
    async def get_user_permissions(db: AsyncSession, user_id: int) -> List[InstancePermission]:
        """获取用户自己的权限申请"""
        result = await db.execute(
            select(InstancePermission)
            .where(InstancePermission.user_id == user_id)
            .order_by(InstancePermission.created_at.desc())
        )
        return list(result.scalars().all())

    @staticmethod
    async def approve_permission(
        db: AsyncSession, 
        permission_id: int, 
        approver_id: int,
        update_data: PermissionUpdate
    ) -> Optional[InstancePermission]:
        """审批权限申请"""
        result = await db.execute(
            select(InstancePermission).where(InstancePermission.id == permission_id)
        )
        permission = result.scalar_one_or_none()
        
        if not permission:
            return None
        
        permission.status = update_data.status
        permission.approved_by = approver_id
        permission.approved_at = datetime.utcnow()
        
        if update_data.status == "rejected" and update_data.reject_reason:
            permission.reject_reason = update_data.reject_reason
        elif update_data.status == "approved":
            # 创建用户访问权限
            access = UserInstanceAccess(
                user_id=permission.user_id,
                instance_id=permission.instance_id,
                databases=permission.databases,
                permission_type=permission.permission_type,
                from_permission_id=permission.id,
                granted_by=approver_id
            )
            db.add(access)
        
        await db.flush()
        await db.refresh(permission)
        return permission

    @staticmethod
    async def get_user_access_list(db: AsyncSession, user_id: int) -> List[UserInstanceAccess]:
        """获取用户已获得的权限列表"""
        result = await db.execute(
            select(UserInstanceAccess)
            .where(UserInstanceAccess.user_id == user_id)
            .order_by(UserInstanceAccess.granted_at.desc())
        )
        return list(result.scalars().all())

    @staticmethod
    async def get_all_access(db: AsyncSession) -> List[UserInstanceAccess]:
        """获取所有用户权限（管理员用）"""
        result = await db.execute(
            select(UserInstanceAccess).order_by(UserInstanceAccess.granted_at.desc())
        )
        return list(result.scalars().all())

    @staticmethod
    async def revoke_access(db: AsyncSession, access_id: int, revoker_id: int) -> bool:
        """撤销用户访问权限"""
        result = await db.execute(
            select(UserInstanceAccess).where(UserInstanceAccess.id == access_id)
        )
        access = result.scalar_one_or_none()
        
        if not access:
            return False
        
        await db.delete(access)
        return True

    @staticmethod
    async def check_user_access(db: AsyncSession, user_id: int, instance_id: int, database: Optional[str] = None) -> bool:
        """
        检查用户是否有访问某个数据库的权限。

        `database` 省略时退化为实例级校验（该实例下任一库有权限即通过），
        用于 RCA / 容量 / 告警等只到实例粒度的场景。
        """
        result = await db.execute(
            select(UserInstanceAccess).where(
                UserInstanceAccess.user_id == user_id,
                UserInstanceAccess.instance_id == instance_id
            )
        )
        accesses = result.scalars().all()

        for access in accesses:
            dbs = json.loads(access.databases)
            if database is None or database in dbs:
                return True

        return False

    @staticmethod
    async def check_instance_access(db: AsyncSession, user_id: int, instance_id: int) -> bool:
        """检查用户对某实例是否有任意库的访问权限（不限定 database）"""
        result = await db.execute(
            select(UserInstanceAccess.id).where(
                UserInstanceAccess.user_id == user_id,
                UserInstanceAccess.instance_id == instance_id,
            ).limit(1)
        )
        return result.first() is not None

    @staticmethod
    async def get_accessible_instance_ids(db: AsyncSession, user_id: int) -> List[int]:
        """获取用户有权限的全部实例 ID（用于列表过滤）"""
        result = await db.execute(
            select(UserInstanceAccess.instance_id).where(UserInstanceAccess.user_id == user_id)
        )
        return sorted({int(r) for r in result.scalars().all()})

    @staticmethod
    async def check_user_write_access(db: AsyncSession, user_id: int, instance_id: int, database: str) -> bool:
        """
        检查用户是否有对某个数据库的**写**权限。

        read 权限只能读，write 权限才能执行 INSERT/UPDATE/DELETE/DDL。
        """
        result = await db.execute(
            select(UserInstanceAccess).where(
                UserInstanceAccess.user_id == user_id,
                UserInstanceAccess.instance_id == instance_id
            )
        )
        accesses = result.scalars().all()

        for access in accesses:
            dbs = json.loads(access.databases)
            if database in dbs and str(access.permission_type or "read").lower() == "write":
                return True

        return False

    @staticmethod
    async def delete_user_access(db: AsyncSession, user_id: int, instance_id: int) -> bool:
        """删除用户对某个实例的所有权限"""
        await db.execute(
            delete(UserInstanceAccess).where(
                UserInstanceAccess.user_id == user_id,
                UserInstanceAccess.instance_id == instance_id
            )
        )
        return True
