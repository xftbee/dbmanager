from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import List
from db.database import get_db
from schemas.permission import PermissionCreate, PermissionUpdate, PermissionResponse, UserAccessResponse
from services.permission_service import PermissionService
from services.instance_service import InstanceService
from services import data_access_policy as dap
from core.security import get_current_user
from models.user import User
from models.instance import DbInstance

router = APIRouter(prefix="/permissions", tags=["权限管理"])


@router.post("/apply", status_code=status.HTTP_201_CREATED)
async def apply_permission(
    body: PermissionCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """申请实例权限"""
    # 检查实例是否存在
    instance = await InstanceService.get_instance(db, body.instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")
    
    # 检查数据库是否在实例中存在
    instance_dbs = await InstanceService.get_instance_databases(db, body.instance_id)
    instance_db_names = {db.name for db in instance_dbs}
    
    # 过滤掉不存在的数据库
    valid_dbs = [db for db in body.databases if db in instance_db_names]
    if not valid_dbs:
        raise HTTPException(status_code=400, detail="所选数据库在实例中不存在")
    
    # 创建权限申请
    body.databases = valid_dbs
    # 范围/行过滤写错是「提交时就该知道」的错误，返回 400 而不是 500：
    # 前端要能把具体哪一个字段不合法显示给申请人。
    try:
        permission = await PermissionService.create_permission(db, body, current_user.id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await db.commit()
    
    return {"message": "申请已提交", "id": permission.id}


@router.get("/pending", response_model=List[PermissionResponse])
async def get_pending_permissions(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """获取待审批的权限申请（管理员）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    
    permissions = await PermissionService.get_pending_permissions(db)
    
    # 填充关联信息
    result = []
    for p in permissions:
        # 获取用户名
        user_result = await db.execute(select(User).where(User.id == p.user_id))
        user = user_result.scalar_one_or_none()
        
        # 获取实例名
        instance_result = await db.execute(select(DbInstance).where(DbInstance.id == p.instance_id))
        instance = instance_result.scalar_one_or_none()
        
        p_dict = {
            "id": p.id,
            "user_id": p.user_id,
            "instance_id": p.instance_id,
            "databases": p.databases,
            "permission_type": p.permission_type,
            "reason": p.reason,
            "status": p.status,
            "approved_by": p.approved_by,
            "approved_at": p.approved_at,
            "reject_reason": p.reject_reason,
            "created_at": p.created_at,
            "updated_at": p.updated_at,
            "username": user.username if user else None,
            "instance_name": instance.name if instance else None
        }
        result.append(PermissionResponse(**p_dict))
    
    return result


@router.post("/{permission_id}/approve")
async def approve_permission(
    permission_id: int,
    body: PermissionUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """审批权限申请"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")

    # P1 修复：禁止自审批
    from models.permission import InstancePermission as Permission
    perm_result = await db.execute(select(Permission).where(Permission.id == permission_id))
    perm = perm_result.scalar_one_or_none()
    if not perm:
        raise HTTPException(status_code=404, detail="权限申请不存在")
    if perm.user_id == current_user.id:
        raise HTTPException(status_code=400, detail="不能审批自己的权限申请")

    try:
        permission = await PermissionService.approve_permission(db, permission_id, current_user.id, body)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not permission:
        raise HTTPException(status_code=404, detail="权限申请不存在")

    await db.commit()
    return {"message": f"已{body.status}"}


@router.get("/my", response_model=List[PermissionResponse])
async def get_my_permissions(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """获取我的权限申请"""
    permissions = await PermissionService.get_user_permissions(db, current_user.id)
    
    # 填充实例名
    result = []
    for p in permissions:
        instance_result = await db.execute(select(DbInstance).where(DbInstance.id == p.instance_id))
        instance = instance_result.scalar_one_or_none()
        
        p_dict = {
            "id": p.id,
            "user_id": p.user_id,
            "instance_id": p.instance_id,
            "databases": p.databases,
            "permission_type": p.permission_type,
            "reason": p.reason,
            "status": p.status,
            "approved_by": p.approved_by,
            "approved_at": p.approved_at,
            "reject_reason": p.reject_reason,
            "created_at": p.created_at,
            "updated_at": p.updated_at,
            "username": current_user.username,
            "instance_name": instance.name if instance else None
        }
        result.append(PermissionResponse(**p_dict))
    
    return result


@router.get("/access", response_model=List[UserAccessResponse])
async def get_user_access(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """获取我的有效权限（已通过的）"""
    if current_user.role == "admin":
        accesses = await PermissionService.get_all_access(db)
    else:
        accesses = await PermissionService.get_user_access_list(db, current_user.id)
    
    # 填充实例名
    result = []
    for a in accesses:
        instance_result = await db.execute(select(DbInstance).where(DbInstance.id == a.instance_id))
        instance = instance_result.scalar_one_or_none()
        
        a_dict = {
            "id": a.id,
            "user_id": a.user_id,
            "instance_id": a.instance_id,
            "databases": a.databases,
            "permission_type": a.permission_type,
            "granted_by": a.granted_by,
            "granted_at": a.granted_at,
            "expires_at": a.expires_at,
            "instance_name": instance.name if instance else None
        }
        result.append(UserAccessResponse(**a_dict))
    
    return result


@router.delete("/access/{access_id}")
async def revoke_access(
    access_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """撤销用户访问权限"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    
    success = await PermissionService.revoke_access(db, access_id, current_user.id)
    if not success:
        raise HTTPException(status_code=404, detail="权限不存在")
    
    await db.commit()
    return {"message": "已撤销"}


@router.get("/effective")
async def get_effective_policy(
    instance_id: int,
    database: str = "",
    user_id: int = 0,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """某个用户在某实例某库上**实际生效**的访问策略。

    存在的理由：范围、行过滤、脱敏分散在三张表（`user_instance_access`、
    `instance_permissions`、`masking_rules`），要回答「小王到底能看到什么」
    得同时读三处并按业务规则脑内合并 —— 每个人的合并结果都可能不一样。
    这里返回的是判定时真正用的那个对象，不是重新拼一份描述。

    默认查自己；查别人需要管理员。
    """
    target_id = int(user_id or current_user.id)
    if target_id != current_user.id and current_user.role != "admin":
        raise HTTPException(status_code=403, detail="只有管理员可以查看他人的生效策略")

    target = current_user
    if target_id != current_user.id:
        target = (await db.execute(
            select(User).where(User.id == target_id)
        )).scalar_one_or_none()
        if not target:
            raise HTTPException(status_code=404, detail="用户不存在")

    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    try:
        policy = await dap.resolve(
            db, instance.id, database or None,
            user_id=target.id, role=target.role, username=target.username,
        )
    except Exception as e:  # noqa: BLE001  配置损坏要说清是哪一条，不是 500
        raise HTTPException(
            status_code=409,
            detail={"code": "POLICY_CONFIG", "message": f"该用户授权配置不可用：{e}"},
        )

    data = policy.summary()
    data["instance_name"] = instance.name
    return data
