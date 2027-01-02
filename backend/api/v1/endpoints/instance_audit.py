"""实例账号与参数只读巡检接口（issue #16）。

- 只看授权实例：列表按 InstanceService.get_instances 过滤，单实例越权 403
- 严格只读：服务层只发 SELECT / SHOW，不提供改密/改参数入口
- 响应不含密码（服务层不取哈希、不返回密码）
"""
import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import get_current_user
from db.database import get_db
from models.alert import AlertEvent
from models.instance import DbInstance
from models.permission import UserInstanceAccess
from models.user import User
from services import instance_audit_service as audit

router = APIRouter(prefix="/instance-audit", tags=["实例账号与参数巡检"])

_LEVEL_MAP = {"critical": "critical", "high": "critical", "medium": "warning",
              "warn": "warning", "info": "info"}


async def _visible_instances(db: AsyncSession, user: User) -> list:
    """当前用户可见实例：管理员全部；普通用户 = 自己创建的 + 被授权访问的。

    注意不能用 `InstanceService.get_instances` —— 它对非管理员只过滤
    `created_by == user_id`，拿到 UserInstanceAccess 授权的人会被漏掉，
    表现为「有授权却 403」。
    """
    if user.role == "admin":
        return list((await db.execute(
            select(DbInstance).order_by(DbInstance.group_name, DbInstance.name)
        )).scalars().all())
    granted_ids = [int(x) for x in (await db.execute(
        select(UserInstanceAccess.instance_id).where(
            UserInstanceAccess.user_id == user.id)
    )).scalars().all()]
    cond = [DbInstance.created_by == user.id]
    if granted_ids:
        cond.append(DbInstance.id.in_(granted_ids))
    return list((await db.execute(
        select(DbInstance).where(or_(*cond))
        .order_by(DbInstance.group_name, DbInstance.name)
    )).scalars().all())


async def _accessible_instance(db: AsyncSession, user: User, instance_id: int) -> DbInstance:
    inst = await db.get(DbInstance, int(instance_id))
    if not inst:
        raise HTTPException(status_code=404, detail="实例不存在")
    if user.role == "admin" or inst.created_by == user.id:
        return inst
    ok = (await db.execute(
        select(UserInstanceAccess.id).where(
            UserInstanceAccess.user_id == user.id,
            UserInstanceAccess.instance_id == inst.id,
        ).limit(1)
    )).first()
    if not ok:
        raise HTTPException(status_code=403, detail="无权访问该实例")
    return inst


@router.get("/baselines")
async def list_baselines(current_user: User = Depends(get_current_user)):
    """账号/参数基线定义（推荐值、检查项与提示）。"""
    return audit.baselines()


@router.get("")
async def list_instance_audits(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """对当前用户可访问的实例做只读巡检（最多 20 个）。"""
    rows = await _visible_instances(db, current_user)
    # 并发采集、单实例超时降级：避免一个不可达实例把整个列表拖到天荒地老
    results = list(await asyncio.gather(*[
        audit.run_with_timeout(inst) for inst in rows[:20]
    ])) if rows else []
    summary = {
        "instances": len(results),
        "supported": sum(1 for r in results if r.get("supported")),
        "findings": sum(int((r.get("summary") or {}).get("total", 0)) for r in results),
        "critical": sum(int((r.get("summary") or {}).get("critical", 0)) for r in results),
    }
    return {"summary": summary, "items": results}


@router.get("/{instance_id}")
async def inspect_instance(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """单实例完整巡检结果（账号 + 参数基线 + findings）。"""
    inst = await _accessible_instance(db, current_user, instance_id)
    return await audit.inspect_instance(inst)


@router.get("/{instance_id}/accounts")
async def inspect_accounts(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    inst = await _accessible_instance(db, current_user, instance_id)
    res = await audit.inspect_instance(inst, include_parameters=False)
    return {
        "instance_id": res["instance_id"], "instance_name": res["instance_name"],
        "db_type": res["db_type"], "supported": res["supported"],
        "reason": res.get("reason"),
        "accounts": res.get("accounts"),
        "findings": [f for f in res.get("findings") or [] if f["category"] == "account"],
        "summary": res.get("summary"),
    }


@router.get("/{instance_id}/parameters")
async def inspect_parameters(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    inst = await _accessible_instance(db, current_user, instance_id)
    res = await audit.inspect_instance(inst, include_accounts=False)
    return {
        "instance_id": res["instance_id"], "instance_name": res["instance_name"],
        "db_type": res["db_type"], "supported": res["supported"],
        "reason": res.get("reason"),
        "parameters": res.get("parameters"),
        "findings": [f for f in res.get("findings") or [] if f["category"] == "parameter"],
        "summary": res.get("summary"),
    }


@router.post("/{instance_id}/alerts")
async def emit_baseline_alerts(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """把巡检发现的基线异常写入告警事件（去重：同 dedup_key 活跃告警不重复建）。

    仅管理员或实例创建者可触发；只生成告警事件，不自动修改任何配置。
    """
    inst = await _accessible_instance(db, current_user, instance_id)
    if current_user.role != "admin" and inst.created_by != current_user.id:
        raise HTTPException(status_code=403, detail="仅管理员或实例创建者可上报基线告警")
    res = await audit.inspect_instance(inst)
    if not res.get("supported"):
        raise HTTPException(status_code=400, detail=res.get("reason") or "该实例类型不支持巡检")

    created, skipped = [], []
    for f in res.get("findings") or []:
        target = str(f.get("target") or "unknown")
        dedup = f"audit:{inst.id}:{f.get('code')}:{target}"[:120]
        existing = (await db.execute(
            select(AlertEvent).where(
                AlertEvent.instance_id == inst.id,
                AlertEvent.dedup_key == dedup,
                AlertEvent.status.in_(("pending", "firing", "ack")),
            ).limit(1)
        )).scalar_one_or_none()
        if existing:
            skipped.append({"code": f.get("code"), "target": target,
                            "existing_event_id": existing.id})
            continue
        ev = AlertEvent(
            instance_id=inst.id, instance_name=inst.name,
            metric=f"{f.get('category')}_baseline",
            level=_LEVEL_MAP.get(str(f.get("level")), "warning"),
            message=f"[基线] {f.get('message')}（对象：{target}）"[:500],
            status="pending", source="baseline", dedup_key=dedup,
            rule_name="账号与参数基线巡检",
            first_hit_at=None,
        )
        db.add(ev)
        await db.flush()
        created.append({"code": f.get("code"), "target": target,
                        "level": ev.level, "event_id": ev.id})
    await db.commit()
    return {"created_count": len(created), "skipped_count": len(skipped),
            "created": created, "skipped": skipped,
            "inspection_summary": res.get("summary")}
