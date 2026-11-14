"""
实例拓扑 API（轻量 CMDB）

    GET    /topology                    拓扑森林（前端按主从/集群分组展示）
    GET    /topology/{instance_id}      单实例的关系 + 爆炸半径
    PUT    /topology/{instance_id}      建立/更新「子 → 父」关系（仅 admin）
    DELETE /topology/{instance_id}      解除关系（仅 admin）
    GET    /topology/{instance_id}/affected-scope  爆炸半径详情

安全约束
--------
- 全部接口需登录；读取按 `PermissionService` 过滤可访问实例，
  非 admin 看不到未授权实例的节点名称（森林里直接剪掉）。
- 写入仅 admin：拓扑决定了告警收敛与 RCA 归因，普通用户改拓扑等于
  改告警语义，属配置类操作。
- 关系成环、自引用、实例不存在统一 400/404，不泄露内部堆栈。
"""
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import get_current_admin, get_current_user
from db.database import get_db
from models.topology import RELATION_LABELS, RELATION_TYPES
from models.user import User
from schemas.topology import AffectedScope, TopologyForest, TopologyRelation, TopologyUpsert
from services.permission_service import PermissionService
from services.topology_service import TopologyError, TopologyService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/topology", tags=["实例拓扑"])


async def _accessible_ids(db: AsyncSession, user: User) -> Optional[List[int]]:
    if user.role == "admin":
        return None
    return await PermissionService.get_accessible_instance_ids(db, user.id)


async def _guard_read(db: AsyncSession, user: User, instance_id: int) -> None:
    if user.role == "admin":
        return
    if not await PermissionService.check_instance_access(db, user.id, instance_id):
        raise HTTPException(status_code=403, detail="您没有权限查看此实例的拓扑")


@router.get("/relation-types", summary="关系类型枚举（前端下拉用）")
async def list_relation_types(current_user: User = Depends(get_current_user)):
    return [{"value": k, "label": RELATION_LABELS.get(k, k)} for k in RELATION_TYPES]


@router.get("", response_model=TopologyForest, summary="拓扑森林")
async def get_forest(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    accessible = await _accessible_ids(db, current_user)
    return await TopologyService.forest(db, accessible_ids=accessible)


@router.get("/{instance_id}", summary="单实例拓扑与爆炸半径")
async def get_instance_topology(
    instance_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await _guard_read(db, current_user, instance_id)

    rel = await TopologyService.get_relation(db, instance_id)
    scope = await TopologyService.get_affected_scope(db, instance_id)
    parents = await TopologyService.get_parent_chain(db, instance_id)

    # 父链上的名称（逐层展示：直接父 → 根）
    names: Dict[int, str] = {}
    if parents:
        from models.instance import DbInstance
        from sqlalchemy import select
        rows = (await db.execute(
            select(DbInstance.id, DbInstance.name).where(DbInstance.id.in_(parents))
        )).all()
        names = {int(i): n for i, n in rows}

    return {
        "instance_id": instance_id,
        "relation": TopologyService.to_dict(rel) if rel else None,
        "ancestors": [{"instance_id": i, "name": names.get(i, f"#{i}")} for i in parents],
        "root_instance_id": await TopologyService.get_root(db, instance_id),
        "scope": scope,
    }


@router.get("/{instance_id}/affected-scope", response_model=AffectedScope, summary="爆炸半径")
async def get_affected_scope(
    instance_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await _guard_read(db, current_user, instance_id)
    return await TopologyService.get_affected_scope(db, instance_id)


@router.put("/{instance_id}", response_model=TopologyRelation, summary="建立/更新拓扑关系（admin）")
async def upsert_topology(
    instance_id: int,
    body: TopologyUpsert,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    try:
        row = await TopologyService.upsert_relation(
            db,
            instance_id=instance_id,
            parent_instance_id=body.parent_instance_id,
            relation_type=body.relation_type,
            app_name=body.app_name,
            note=body.note,
            enabled=body.enabled,
            user_id=current_user.id,
        )
    except TopologyError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return TopologyService.to_dict(row)


@router.delete("/{instance_id}", summary="解除拓扑关系（admin）")
async def delete_topology(
    instance_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    ok = await TopologyService.delete_relation(db, instance_id)
    if not ok:
        raise HTTPException(status_code=404, detail="该实例没有拓扑关系")
    return {"deleted": True, "instance_id": instance_id}
