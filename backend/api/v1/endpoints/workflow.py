from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import Optional
from db.database import get_db
from schemas.workflow import (WorkflowCreate, WorkflowApprove, WorkflowReconcile,
                             WorkflowResponse, WorkflowListResponse,
                             WorkflowAttemptInfo, WorkflowRollbackPlanInfo)
from services.workflow_service import WorkflowService, WorkflowError
from services.audit_service import AuditService
from core.security import get_current_user
from models.user import User

router = APIRouter(prefix="/workflow", tags=["SQL工单审批"])


@router.post("/analyze")
async def analyze_sql(
    body: dict,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """分析SQL风险等级（执行前预检）

    返回的 `hits` 是命中的规则明细，前端可以直接告诉用户「为什么拦你、怎么改」——
    只说「风险等级 HIGH」的拦截提示，用户下一条还是同样的 SQL。
    """
    sql = body.get("sql", "")
    if not sql:
        raise HTTPException(status_code=400, detail="SQL不能为空")
    instance_id = body.get("instance_id")
    db_type = None
    if instance_id:
        from models.instance import DbInstance
        inst = (await db.execute(select(DbInstance).where(DbInstance.id == instance_id))).scalar_one_or_none()
        db_type = getattr(inst, "db_type", None)
    analysis = await WorkflowService.evaluate_rules(
        db, sql, db_type=db_type, instance_id=instance_id)
    return {
        "sql_type": analysis["sql_type"],
        "risk_level": analysis["risk_level"],
        "action": analysis["action"],
        "needs_approval": analysis["needs_approval"],
        "blocked": analysis["blocked"],
        "hits": analysis["hits"],
        "fallback_used": analysis["fallback_used"],
        "message": _get_risk_message(analysis["risk_level"]),
    }


@router.post("", response_model=WorkflowResponse, status_code=status.HTTP_201_CREATED)
async def create_workflow(
    body: WorkflowCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """提交SQL工单"""
    try:
        wf = await WorkflowService.create_workflow(db, body, current_user.id)
    except WorkflowError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    await db.commit()
    await db.refresh(wf)
    return await _build_response(db, wf, include_snapshot=True)


@router.get("", response_model=WorkflowListResponse)
async def list_workflows(
    status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """获取工单列表"""
    is_admin = current_user.role == "admin"
    result = await WorkflowService.list_workflows(
        db, current_user.id, is_admin, status, page, page_size
    )
    items = [await _build_response(db, wf) for wf in result["items"]]
    return {"total": result["total"], "items": items}


@router.get("/pending")
async def my_pending(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """我的待办工单。

    单独一个端点而不是复用列表的 `status=PENDING` 过滤：管理员看列表时
    「PENDING」是全部在途工单，而这里只该有「轮到我签」的 —— 两者语义不同，
    混在一个参数里会让管理员以为有一堆待办，逐个点进去发现不归他签。
    """
    result = await WorkflowService.list_workflows(
        db, current_user.id, False, None, page, page_size, only_pending_mine=True
    )
    items = [await _build_response(db, wf) for wf in result["items"]]
    return {"total": result["total"], "items": items}


@router.get("/{workflow_id}/chain")
async def get_chain(
    workflow_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """工单审批链：按级聚合的审批人与结论。"""
    wf = await WorkflowService.get_workflow(db, workflow_id)
    if not wf:
        raise HTTPException(status_code=404, detail="工单不存在")

    from services import approval_service
    can_view = current_user.role == "admin" or wf.applicant_id == current_user.id
    if not can_view:
        # 待办人也要能看，否则点进详情看不到自己该签哪一级
        mine = await approval_service.pending_for_user(db, current_user.id)
        if workflow_id not in mine:
            raise HTTPException(status_code=403, detail="无权查看此工单")

    return {
        "workflow_id": wf.id,
        "status": wf.status,
        "current_level": wf.current_level or 1,
        "total_levels": wf.total_levels or 0,
        "env": wf.env,
        "template_id": wf.template_id,
        "approval_plan": approval_service._loads(wf.approval_plan, []),
        "levels": await approval_service.chain_of(db, workflow_id),
    }


@router.get("/{workflow_id}", response_model=WorkflowResponse)
async def get_workflow(
    workflow_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """获取工单详情"""
    wf = await WorkflowService.get_workflow(db, workflow_id)
    if not wf:
        raise HTTPException(status_code=404, detail="工单不存在")
    # 管理员 / 申请人 / 待办人可看
    if current_user.role != "admin" and wf.applicant_id != current_user.id:
        from services import approval_service
        mine = await approval_service.pending_for_user(db, current_user.id)
        if workflow_id not in mine:
            raise HTTPException(status_code=403, detail="无权查看此工单")
    return await _build_response(db, wf, include_snapshot=True)


@router.post("/{workflow_id}/approve")
async def approve_workflow(
    workflow_id: int,
    body: WorkflowApprove,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """审批工单。

    权限口径按工单类型分流：

    - **多级工单**（`total_levels > 0`）：不要求 admin。审批人是模板指定的，
      可能是一个业务负责人而不是管理员 —— 硬性要求 admin 会让「按业务线指定
      审批人」这件事根本无法落地。取而代之的是引擎侧的强校验：只有出现在
      **当前级待办名单**里的人才能表态，且必须还有 pending 待办。
    - **老单级工单**：维持仅管理员，且禁止自审批（历史行为不变）。
    """
    if body.action not in ("approve", "reject"):
        raise HTTPException(status_code=400, detail="action 必须是 approve 或 reject")

    wf = await WorkflowService.get_workflow(db, workflow_id)
    if not wf:
        raise HTTPException(status_code=404, detail="工单不存在")

    if not wf.total_levels:
        if current_user.role != "admin":
            raise HTTPException(status_code=403, detail="需要管理员权限")
        if wf.applicant_id == current_user.id:
            raise HTTPException(status_code=400, detail="不能审批自己提交的工单")

    try:
        wf = await WorkflowService.approve_workflow(
            db, workflow_id, current_user.id, body.action, body.comment
        )
        await db.commit()
        await AuditService.log_action(
            db=db,
            user_id=current_user.id, username=current_user.username,
            action_type="workflow_approve" if body.action == "approve" else "workflow_reject",
            status="success",
            detail=f"工单 #{workflow_id} {body.action}，"
                   f"当前状态 {wf.status}，级次 {wf.current_level}/{wf.total_levels or 1}",
        )
        return {"message": "操作成功", "status": wf.status,
                "current_level": wf.current_level, "total_levels": wf.total_levels}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{workflow_id}/execute")
async def execute_workflow(
    workflow_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """执行已审批通过的工单"""
    wf = await WorkflowService.get_workflow(db, workflow_id)
    if not wf:
        raise HTTPException(status_code=404, detail="工单不存在")
    # 申请人自己或管理员可执行
    if current_user.role != "admin" and wf.applicant_id != current_user.id:
        raise HTTPException(status_code=403, detail="无权执行此工单")
    try:
        wf = await WorkflowService.execute_workflow(db, workflow_id, current_user.id)
        await db.commit()
        return {"message": "执行完成", "status": wf.status, "result": wf.execution_result,
                "sql_hash": wf.sql_hash}
    except WorkflowError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{workflow_id}/reconcile")
async def reconcile_workflow(
    workflow_id: int,
    body: WorkflowReconcile,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """人工核对 RESULT_UNKNOWN 工单（只改结论，不执行任何 SQL）。

    仅执行人或管理员；随时限执行人与管理员（非管理员且非本单申请人时由服务层 403 拦）。
    """
    try:
        wf = await WorkflowService.reconcile_workflow(
            db, workflow_id, current_user, body.outcome, body.note)
        return {"message": "核对完成", "status": wf.status, "result": wf.execution_result}
    except WorkflowError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{workflow_id}/rollback", status_code=status.HTTP_201_CREATED)
async def create_rollback_workflow(
    workflow_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """为已成功的变更单申请回滚（CHG-2026-12-18-01 4.2）。

    生成一张 kind=rollback 的新工单：引用原单的回滚预案 SQL，照常走规则评估
    与多级审批 —— 不允许直接执行。
    """
    orig = await WorkflowService.get_workflow(db, workflow_id)
    if not orig:
        raise HTTPException(status_code=404, detail="工单不存在")
    if current_user.role != "admin" and orig.applicant_id != current_user.id:
        raise HTTPException(status_code=403, detail="只有原工单申请人或管理员可申请回滚")
    try:
        wf = await WorkflowService.create_rollback_workflow(
            db, workflow_id, current_user.id)
        await db.commit()
        await db.refresh(wf)
        try:
            await AuditService.log_action(
                db=db, user_id=current_user.id, username=current_user.username,
                action_type="workflow_rollback_request", status="success",
                database_name=wf.database_name,
                detail=f"为工单 #{workflow_id} 创建回滚工单 #{wf.id}"
                       + ("（规则 block，按回滚特例提交）" if wf.rollback_override else ""),
            )
        except Exception:  # noqa: BLE001 - 审计失败不影响主流程
            pass
        return await _build_response(db, wf, include_snapshot=True)
    except WorkflowError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ── 辅助函数 ──────────────────────────────────────────────────

def _get_risk_message(risk_level: str) -> str:
    messages = {
        "LOW": "低风险操作",
        "MEDIUM": "中风险操作，请谨慎执行",
        "HIGH": "高风险操作，需要提交工单审批",
        "CRITICAL": "极高风险操作（DROP/TRUNCATE/无WHERE DELETE），必须提交工单审批",
    }
    return messages.get(risk_level, "未知风险")


async def _build_response(db: AsyncSession, wf: any,
                          include_snapshot: bool = False) -> WorkflowResponse:
    """构建工单响应，补充用户名、最近执行尝试

    `review_snapshot` 默认不返回（列表里 200 条命中会把响应撑大），
    仅详情/创建/回滚端点传 include_snapshot=True。
    """
    applicant_name = None
    approver_name = None
    if wf.applicant_id:
        r = await db.execute(select(User).where(User.id == wf.applicant_id))
        u = r.scalar_one_or_none()
        applicant_name = u.username if u else None
    if wf.approver_id:
        r = await db.execute(select(User).where(User.id == wf.approver_id))
        u = r.scalar_one_or_none()
        approver_name = u.username if u else None

    from models.workflow import WorkflowExecutionAttempt, WorkflowRollbackPlan
    attempt_rows = list((await db.execute(
        select(WorkflowExecutionAttempt)
        .where(WorkflowExecutionAttempt.workflow_id == wf.id)
        .order_by(WorkflowExecutionAttempt.attempt_no.desc()).limit(10)
    )).scalars().all())
    attempts = [
        WorkflowAttemptInfo(
            id=a.id, attempt_no=a.attempt_no, executor_id=a.executor_id,
            outcome=a.outcome, affected_rows=a.affected_rows or 0,
            error_message=a.error_message, started_at=a.started_at,
            finished_at=a.finished_at,
        )
        for a in attempt_rows
    ]

    plan = (await db.execute(
        select(WorkflowRollbackPlan).where(WorkflowRollbackPlan.workflow_id == wf.id)
    )).scalar_one_or_none()
    plan_info = None
    if plan is not None:
        import json as _json
        evidence = None
        if plan.evidence:
            try:
                parsed = _json.loads(plan.evidence)
                evidence = parsed if isinstance(parsed, dict) else {"raw": parsed}
            except Exception:  # noqa: BLE001
                evidence = None
        plan_info = WorkflowRollbackPlanInfo(
            state=plan.state, reason=plan.reason, sql_content=plan.sql_content,
            sql_hash=plan.sql_hash, evidence=evidence,
            consumed_by_workflow_id=plan.consumed_by_workflow_id,
            created_at=plan.created_at,
        )

    snapshot = None
    if include_snapshot:
        from services.review_snapshot import parse_snapshot
        snapshot = parse_snapshot(getattr(wf, "review_snapshot", None))

    return WorkflowResponse(
        id=wf.id,
        title=wf.title,
        sql_content=wf.sql_content,
        sql_type=wf.sql_type,
        risk_level=wf.risk_level,
        instance_id=wf.instance_id,
        database_name=wf.database_name,
        estimated_affected_rows=wf.estimated_affected_rows or 0,
        status=wf.status,
        applicant_id=wf.applicant_id,
        applicant_name=applicant_name,
        approver_id=wf.approver_id,
        approver_name=approver_name,
        approve_comment=wf.approve_comment,
        executed_at=wf.executed_at,
        execution_result=wf.execution_result,
        env=getattr(wf, "env", None),
        current_level=getattr(wf, "current_level", None),
        total_levels=getattr(wf, "total_levels", None),
        template_id=getattr(wf, "template_id", None),
        sql_hash=getattr(wf, "sql_hash", None),
        review_snapshot=snapshot,
        attempts=attempts,
        kind=getattr(wf, "kind", None) or "change",
        parent_id=getattr(wf, "parent_id", None),
        rollback_workflow_id=getattr(wf, "rollback_workflow_id", None),
        rollback_override=bool(getattr(wf, "rollback_override", False)),
        rollback_plan=plan_info,
        created_at=wf.created_at,
        updated_at=wf.updated_at,
    )
