"""审批模板与路由策略。

拆成单独端点而不是塞进 `workflow.py`：模板是**配置**，工单是**事实**，
两者的权限口径也不同 —— 模板只有管理员能改，工单普通用户天天在用。
混在一个路由文件里，后来加权限时很容易一起套上 admin，把普通用户挡在门外。

`GET /approval/preview` 刻意对登录用户开放：用户提交前想知道「这条要几个人签」，
不给他看只会让他反复提交试。预览不算敏感信息（名单里只有角色，没有他人隐私）。
"""

import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core import access_policy as policy
from core.security import get_current_admin, get_current_user
from db.database import get_db
from models.access import ApprovalTemplate
from models.user import User
from schemas.approval import (PreviewResponse, TemplateCreate, TemplateResponse,
                              TemplateUpdate)
from services import approval_service
from services.audit_service import AuditService

router = APIRouter(prefix="/approval", tags=["审批策略"])


def _loads(raw: Optional[str], default: Any = None) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


def _to_response(t: ApprovalTemplate) -> TemplateResponse:
    return TemplateResponse(
        id=t.id, name=t.name, env=t.env, risk_level=t.risk_level,
        levels=_loads(t.levels, []), priority=t.priority or 0,
        enabled=bool(t.enabled), description=t.description,
        created_at=t.created_at,
    )


@router.get("/policy")
async def get_policy(current_user: User = Depends(get_current_user)):
    """策略常量表，前端据此渲染规则说明，避免前端硬编码一份对不上的矩阵。"""
    return {
        "envs": [{"value": e, "label": policy.ENV_LABELS[e],
                  "weight": policy.ENV_WEIGHT[e],
                  "min_levels": policy.ENV_MIN_LEVELS[e],
                  "require_workflow": policy.ENV_REQUIRE_WORKFLOW[e]}
                 for e in policy.ENVS],
        "risks": [{"value": r, "levels": policy.RISK_LEVELS_REQUIRED[r],
                   "weight": policy.RISK_WEIGHT[r]}
                  for r in policy.RISK_LEVELS],
        "readonly_types": sorted(policy.READONLY_TYPES),
        "note": "审批级数取风险与环境两者的较大值",
    }


@router.get("/preview", response_model=PreviewResponse)
async def preview(
    risk: str = Query("LOW"),
    env: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """预览某组合会要几级、走哪个模板、每级谁签。"""
    e = policy.normalize_env(env)
    r = policy.normalize_risk(risk)
    need = policy.required_levels(r, e)
    tpl = await approval_service.match_template(db, e, r)
    plan = policy.build_plan(need, tpl)
    # 解析出实际审批人，让预览能回答「这一级到底谁签」
    for lv in plan:
        lv["resolved"] = await approval_service.resolve_approvers(db, lv)
    return PreviewResponse(
        env=e, risk=r, required_levels=need,
        by_risk=policy.RISK_LEVELS_REQUIRED[r],
        by_env=policy.ENV_MIN_LEVELS[e],
        template_id=(tpl or {}).get("id"),
        template_name=(tpl or {}).get("name"),
        plan=plan,
    )


@router.get("/templates", response_model=List[TemplateResponse])
async def list_templates(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    rows = (await db.execute(
        select(ApprovalTemplate).order_by(
            ApprovalTemplate.priority.desc(), ApprovalTemplate.id)
    )).scalars().all()
    return [_to_response(t) for t in rows]


@router.post("/templates", response_model=TemplateResponse, status_code=201)
async def create_template(
    body: TemplateCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    if body.env and body.env.strip().lower() not in policy.ENVS:
        raise HTTPException(400, f"env 必须是 {list(policy.ENVS)} 之一")
    if body.risk_level and body.risk_level.strip().upper() not in policy.RISK_LEVELS:
        raise HTTPException(400, f"risk_level 必须是 {list(policy.RISK_LEVELS)} 之一")

    t = ApprovalTemplate(
        name=body.name,
        env=(body.env.strip().lower() if body.env else None),
        risk_level=(body.risk_level.strip().upper() if body.risk_level else None),
        levels=json.dumps([lv.model_dump() for lv in body.levels], ensure_ascii=False),
        priority=body.priority,
        enabled=body.enabled,
        description=body.description,
        created_by=current_user.id,
    )
    db.add(t)
    await db.flush()
    await AuditService.log_action(
        db=db, user_id=current_user.id, username=current_user.username,
        action_type="approval_template_create", status="success",
        detail=f"新建审批模板 #{t.id} {t.name}",
    )
    return _to_response(t)


@router.put("/templates/{template_id}", response_model=TemplateResponse)
async def update_template(
    template_id: int,
    body: TemplateUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    t = (await db.execute(
        select(ApprovalTemplate).where(ApprovalTemplate.id == template_id)
    )).scalar_one_or_none()
    if not t:
        raise HTTPException(404, "模板不存在")

    if body.name is not None:
        t.name = body.name
    if body.env is not None:
        t.env = body.env.strip().lower() or None
        if t.env and t.env not in policy.ENVS:
            raise HTTPException(400, f"env 必须是 {list(policy.ENVS)} 之一")
    if body.risk_level is not None:
        t.risk_level = body.risk_level.strip().upper() or None
        if t.risk_level and t.risk_level not in policy.RISK_LEVELS:
            raise HTTPException(400, f"risk_level 必须是 {list(policy.RISK_LEVELS)} 之一")
    if body.levels is not None:
        t.levels = json.dumps([lv.model_dump() for lv in body.levels], ensure_ascii=False)
    if body.priority is not None:
        t.priority = body.priority
    if body.enabled is not None:
        t.enabled = body.enabled
    if body.description is not None:
        t.description = body.description

    await db.flush()
    await AuditService.log_action(
        db=db, user_id=current_user.id, username=current_user.username,
        action_type="approval_template_update", status="success",
        detail=f"修改审批模板 #{t.id} {t.name}",
    )
    return _to_response(t)


@router.delete("/templates/{template_id}")
async def delete_template(
    template_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    t = (await db.execute(
        select(ApprovalTemplate).where(ApprovalTemplate.id == template_id)
    )).scalar_one_or_none()
    if not t:
        raise HTTPException(404, "模板不存在")
    name = t.name
    await db.delete(t)
    await AuditService.log_action(
        db=db, user_id=current_user.id, username=current_user.username,
        action_type="approval_template_delete", status="success",
        detail=f"删除审批模板 #{template_id} {name}",
    )
    return {"message": "已删除"}
