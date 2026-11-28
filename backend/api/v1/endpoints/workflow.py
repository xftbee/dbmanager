from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import Optional
from db.database import get_db
from schemas.workflow import WorkflowCreate, WorkflowApprove, WorkflowResponse, WorkflowListResponse
from services.workflow_service import WorkflowService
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
    wf = await WorkflowService.create_workflow(db, body, current_user.id)
    await db.commit()
    await db.refresh(wf)
    return await _build_response(db, wf)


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
    # 非管理员只能看自己的工单
    if current_user.role != "admin" and wf.applicant_id != current_user.id:
        raise HTTPException(status_code=403, detail="无权查看此工单")
    return await _build_response(db, wf)


@router.post("/{workflow_id}/approve")
async def approve_workflow(
    workflow_id: int,
    body: WorkflowApprove,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """审批工单（仅管理员，P1 修复：禁止自审批）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    if body.action not in ("approve", "reject"):
        raise HTTPException(status_code=400, detail="action 必须是 approve 或 reject")

    # P1 修复：检查是否审批自己的工单
    wf = await WorkflowService.get_workflow(db, workflow_id)
    if not wf:
        raise HTTPException(status_code=404, detail="工单不存在")
    if wf.applicant_id == current_user.id:
        raise HTTPException(status_code=400, detail="不能审批自己提交的工单")

    try:
        wf = await WorkflowService.approve_workflow(
            db, workflow_id, current_user.id, body.action, body.comment
        )
        await db.commit()
        return {"message": "操作成功", "status": wf.status}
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
        return {"message": "执行完成", "status": wf.status, "result": wf.execution_result}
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


async def _build_response(db: AsyncSession, wf: any) -> WorkflowResponse:
    """构建工单响应，补充用户名"""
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
        created_at=wf.created_at,
        updated_at=wf.updated_at,
    )
