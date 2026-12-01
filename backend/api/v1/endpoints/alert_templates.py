"""告警规则模板 API（M2）

4 条路由：
    GET  /alerts/templates            模板列表（可按库类型过滤，标注是否可出数）
    GET  /alerts/templates/status     某实例的模板应用情况（哪些已装、哪些跳过）
    POST /alerts/templates/seed       幂等初始化/更新模板（admin）
    POST /alerts/templates/apply      把模板应用到实例，生成 alert_rules（admin）

为什么不是「建实例时自动装规则」
------------------------------
自动装会在两个方向上出错：一是把一堆阈值塞给不关心告警的人（噪声），
二是「自动装好」让人以为监控已经就位，实际模板阈值从未按业务校准。
显式 apply 让配置动作有主、有记录（created_by），也让「跳过 N 条」这件事
必须被看见 —— 这才是接入完成的证据。
"""
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import get_current_user
from db.database import get_db
from models.alert import AlertRule
from models.instance import DbInstance
from models.user import User
from services import rule_template_service as tpl_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/alerts", tags=["告警规则模板"])


class ApplyRequest(BaseModel):
    instance_id: int
    overwrite: bool = Field(False, description="已存在同名规则时是否覆盖阈值")
    channel_ids: str = Field("[]", description="新规则绑定的通知渠道 ID 列表（JSON 数组字符串）")


async def _require_admin(db: AsyncSession, user: User) -> None:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可以修改告警规则模板")


@router.get("/templates")
async def list_templates(
    db_type: Optional[str] = Query(None, description="库类型，如 mysql"),
    available_only: bool = Query(False, description="只看当前能出数的模板"),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    rows = await tpl_service.list_templates(db, db_type)
    items = [tpl_service.template_dict(r, db_type or r.db_type) for r in rows]
    if available_only:
        items = [i for i in items if i["available"]]

    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for item in items:
        grouped.setdefault(item["db_type"], []).append(item)

    return {
        "db_type": db_type or "*",
        "count": len(items),
        "available": len([i for i in items if i["available"]]),
        "groups": [
            {
                "db_type": k,
                "total": len(v),
                "available": len([i for i in v if i["available"]]),
                "items": v,
            }
            for k, v in grouped.items()
        ],
        "items": items,
    }


@router.get("/templates/status")
async def template_status(
    instance_id: int = Query(...),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """某实例：哪些模板已装成规则、哪些装不了（及原因）、哪些还没装。"""
    inst = await db.get(DbInstance, instance_id)
    if not inst:
        raise HTTPException(status_code=404, detail="实例不存在")

    templates = await tpl_service.list_templates(db, (inst.db_type or "").lower())
    rules = {
        r.name: r
        for r in (
            await db.execute(select(AlertRule).where(AlertRule.instance_id == instance_id))
        ).scalars().all()
    }

    rows: List[Dict[str, Any]] = []
    for tpl in templates:
        item = tpl_service.template_dict(tpl, inst.db_type, inst.host)
        rule = rules.get(tpl.name)
        item["installed"] = rule is not None
        item["rule_id"] = rule.id if rule else None
        item["rule_enabled"] = bool(rule.enabled) if rule else None
        # 已装但阈值被改过：值得显示，否则运维会以为库里跑的是模板值
        item["threshold_changed"] = bool(
            rule is not None and abs(float(rule.threshold) - float(tpl.threshold)) > 1e-9
        )
        rows.append(item)

    return {
        "instance_id": instance_id,
        "instance_name": inst.name,
        "db_type": inst.db_type,
        "template_total": len(rows),
        "installed": len([r for r in rows if r["installed"]]),
        "installable": len([r for r in rows if not r["installed"] and r["available"]]),
        "blocked": len([r for r in rows if r["available"] is False]),
        "items": rows,
    }


@router.post("/templates/seed")
async def seed_templates(
    db_type: Optional[str] = Query(None, description="只初始化某库类型；不传则全部"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    await _require_admin(db, current_user)
    stats = await tpl_service.seed_templates(db, [db_type] if db_type else None)
    await db.commit()
    logger.info("规则模板初始化: %s", stats)
    return {"db_type": db_type or "*", **stats}


@router.post("/templates/apply")
async def apply_templates(
    payload: ApplyRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    await _require_admin(db, current_user)
    inst = await db.get(DbInstance, payload.instance_id)
    if not inst:
        raise HTTPException(status_code=404, detail="实例不存在")

    result = await tpl_service.apply_to_instance(
        db,
        inst,
        overwrite=payload.overwrite,
        channel_ids=payload.channel_ids,
        created_by=current_user.id,
    )
    await db.commit()
    logger.info(
        "规则模板应用 instance=%s db_type=%s created=%s skipped=%s",
        inst.id, inst.db_type, result["created"], result["skipped"],
    )
    return result
