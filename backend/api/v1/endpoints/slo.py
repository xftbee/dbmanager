"""
SLO 错误预算 API（Step 25）

4 条路由：
    GET    /aiops/slo                 目标列表 + 实时状态（按权限裁剪实例）
    GET    /aiops/slo/sli-types       SLI 类型枚举（前端下拉用，含默认目标与说明）
    PUT    /aiops/slo                 新建/更新目标（仅 admin —— 目标值属于治理口径）
    DELETE /aiops/slo/{slo_id}        删除目标（仅 admin）
    GET    /aiops/slo/{slo_id}/status 单条详情的实时状态

设计取舍：
- 状态一律现算，不落库。SLO 的「剩余预算」是随查询时刻变化的量，
  缓存下来只会制造「昨晚还是绿的」这种误判。
- 读取按 `PermissionService` 裁剪，写入仅 admin：目标定高了等于自欺欺人，
  不能让任意用户自行调低。
"""
import asyncio
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import get_current_admin, get_current_user
from db.database import get_db
from models.user import User
from schemas.slo import SloUpsertRequest
from services.permission_service import PermissionService
from services.slo_service import SLI_TYPES, SloService

router = APIRouter(prefix="/aiops/slo", tags=["SLO 错误预算"])


async def _accessible_ids(db: AsyncSession, user: User) -> Optional[List[int]]:
    """返回可访问实例 id 列表；admin 返回 None 表示不限制"""
    if getattr(user, "role", "") in ("admin", "superadmin"):
        return None
    return await PermissionService.get_accessible_instance_ids(db, user.id)


@router.get("/sli-types")
async def list_sli_types(current_user: User = Depends(get_current_user)):
    """SLI 类型枚举：前端下拉 + 默认目标 + 口径说明"""
    return {
        "items": [
            {
                "key": key,
                "title": meta["title"],
                "unit": meta["unit"],
                "default_target": meta["default_target"],
                "desc": meta["desc"],
            }
            for key, meta in SLI_TYPES.items()
        ]
    }


@router.get("")
async def list_slos(
    with_status: bool = Query(True, description="是否附带实时状态（会查询时序库）"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ids = await _accessible_ids(db, current_user)
    slos = await SloService.list_definitions(db, ids)
    names = await SloService._instance_names(db, [s.instance_id for s in slos])

    if not with_status:
        return {
            "items": [
                {
                    "id": s.id, "instance_id": s.instance_id,
                    "instance_name": names.get(s.instance_id),
                    "sli_type": s.sli_type,
                    "sli_title": SLI_TYPES.get(s.sli_type, {}).get("title", s.sli_type),
                    "name": s.name, "target": s.target,
                    "window_days": s.window_days, "enabled": s.enabled,
                }
                for s in slos
            ],
            "total": len(slos),
        }

    # 每条 SLO 要打 5-6 次时序查询，并发拉取避免串行等待放大
    statuses = await asyncio.gather(
        *[SloService.compute_status(s, names.get(s.instance_id)) for s in slos],
        return_exceptions=True,
    )

    items: List[Dict[str, Any]] = []
    for slo, st in zip(slos, statuses):
        if isinstance(st, Exception):
            # 单条失败如实降级，不伪造一个「健康」状态
            items.append({
                "slo_id": slo.id, "instance_id": slo.instance_id,
                "instance_name": names.get(slo.instance_id),
                "sli_type": slo.sli_type,
                "sli_title": SLI_TYPES.get(slo.sli_type, {}).get("title", slo.sli_type),
                "name": slo.name, "target": slo.target,
                "window_days": slo.window_days, "enabled": slo.enabled,
                "state": "error", "message": f"状态计算失败: {st}",
            })
        else:
            items.append(st)

    # 最严重的排前面：运维先看红的
    order = {"exhausted": 0, "critical": 1, "warning": 2, "error": 3,
             "info": 4, "no_data": 5, "healthy": 6}
    items.sort(key=lambda x: (order.get(x.get("state", "healthy"), 9), x.get("instance_id") or 0))
    return {"items": items, "total": len(items)}


@router.put("")
async def upsert_slo(
    payload: SloUpsertRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    """新建或更新目标（PUT 语义：同实例同 SLI 幂等覆盖）"""
    try:
        slo = await SloService.upsert(db, payload.model_dump(), current_user.id)
    except KeyError:
        raise HTTPException(status_code=400, detail=f"未知 SLI 类型: {payload.sli_type}")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await db.commit()
    await db.refresh(slo)
    return {
        "id": slo.id, "instance_id": slo.instance_id, "sli_type": slo.sli_type,
        "target": slo.target, "window_days": slo.window_days,
        "name": slo.name, "enabled": slo.enabled,
    }


@router.delete("/{slo_id}")
async def delete_slo(
    slo_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    slo = await SloService.get(db, slo_id)
    if not slo:
        raise HTTPException(status_code=404, detail="SLO 不存在")
    await SloService.delete(db, slo)
    await db.commit()
    return {"message": "已删除"}


@router.get("/{slo_id}/status")
async def get_slo_status(
    slo_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    slo = await SloService.get(db, slo_id)
    if not slo:
        raise HTTPException(status_code=404, detail="SLO 不存在")
    ids = await _accessible_ids(db, current_user)
    if ids is not None and slo.instance_id not in ids:
        raise HTTPException(status_code=403, detail="无权查看该实例")

    names = await SloService._instance_names(db, [slo.instance_id])
    return await SloService.compute_status(slo, names.get(slo.instance_id))
