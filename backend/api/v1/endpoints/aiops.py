"""
AI 运维（AIOps）API —— P2 诊断层 + P3 处置层

模块结构
--------
状态    /aiops/status                  AI/指标库/RAG 能力自检
        /aiops/tools                   Agent 可用只读工具清单
诊断    POST /aiops/diagnose           多步工具调用 → 结构化诊断报告
        GET  /aiops/reports            历史报告（分页/筛选）
        GET  /aiops/reports/{id}       报告详情
根因    GET  /aiops/rca                时间窗多维关联分析（指标/告警/变更）
容量    GET  /aiops/capacity/{id}      磁盘与连接数趋势预测
慢SQL   GET  /aiops/slow-sql           慢 SQL 指纹归因
变更    POST /aiops/change-risk        DDL 上线风险预判
处置    POST /aiops/reports/{id}/actions   由报告生成处置建议
        GET  /aiops/actions            处置动作列表
        POST /aiops/actions/{id}/submit|approve|reject|execute
巡检    POST /aiops/inspection/generate
        GET  /aiops/inspection         巡检报告列表 / 详情 / 下载

安全
----
- 全部接口需登录；涉及实例的接口一律走 PermissionService 做 IDOR 校验
- 处置执行仅 admin，且必须先审批；SQL 类动作还要工单已通过
- 报告与动作的读写都校验归属
"""
import json
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy import select, func, desc
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.security import get_current_user
from db.database import get_db
from models.ai import AIDiagnosisReport, AIRemediationAction, AIInspectionReport
from models.user import User
from schemas.aiops import (
    ApproveRequest, ChangeRiskRequest, DiagnoseRequest, InspectionRequest, RejectRequest,
)
from services.aiops_tools import AITools, SPECS
from services.capacity_service import CapacityService
from services.change_risk_service import ChangeRiskService
from services.diagnosis_agent import DiagnosisAgent
from services.inspection_service import InspectionService
from services.llm_provider import LLMProvider
from services.permission_service import PermissionService
from services.rag_service import RAGService
from services.rca_service import RCAService
from services.remediation_service import RemediationError, RemediationService
from services.slow_query_attribution import SlowQueryAttributionService
from services.vm_client import VMClient

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/aiops", tags=["AI 运维"])


def _loads(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


# ══════════════════════════════════════════════════════════════════
# 状态与能力
# ══════════════════════════════════════════════════════════════════
@router.get("/status")
async def aiops_status(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """AI 能力自检：模型、向量库、时序库"""
    llm = await LLMProvider.health()
    rag = await RAGService.status(db)
    vm_available = await VMClient.is_available()
    return {
        "llm": llm,
        "rag": rag,
        "metrics_store": {"available": vm_available, "base_url": settings.VM_BASE_URL},
        "features": {
            "diagnosis": llm.get("available", False),
            "rca": vm_available,
            "capacity": vm_available,
            "slow_sql_attribution": True,
            "change_risk": True,
            "inspection": True,
            "chatops": settings.CHATOPS_ENABLED,
            "mcp": True,
        },
    }


@router.get("/tools")
async def list_tools(current_user: User = Depends(get_current_user)):
    """Agent 可用工具（供前端展示「它能查什么」）"""
    return {
        "tools": [
            {
                "name": spec["function"]["name"],
                "description": spec["function"]["description"],
                "parameters": spec["function"]["parameters"],
            }
            for spec in SPECS.values()
        ]
    }


# ══════════════════════════════════════════════════════════════════
# 诊断
# ══════════════════════════════════════════════════════════════════
@router.post("/diagnose")
async def diagnose(
    body: DiagnoseRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """触发诊断 Agent（多步工具调用，通常 20-90 秒）"""
    try:
        report = await DiagnosisAgent.diagnose(
            db,
            current_user,
            question=body.question,
            instance_id=body.instance_id,
            conversation_id=body.conversation_id,
            persist=body.persist,
            ai_config=body.config,
        )
        await db.commit()
        return report
    except Exception as e:  # noqa: BLE001
        logger.error(f"诊断失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"诊断失败: {str(e)[:300]}")


@router.get("/reports")
async def list_reports(
    instance_id: Optional[int] = Query(None),
    level: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    cond = []
    if instance_id:
        cond.append(AIDiagnosisReport.instance_id == instance_id)
    if level:
        cond.append(AIDiagnosisReport.level == level)
    if current_user.role != "admin":
        cond.append(AIDiagnosisReport.created_by == current_user.id)

    q = select(AIDiagnosisReport)
    cq = select(func.count()).select_from(AIDiagnosisReport)
    for c in cond:
        q = q.where(c)
        cq = cq.where(c)
    total = (await db.execute(cq)).scalar() or 0
    rows = (await db.execute(
        q.order_by(desc(AIDiagnosisReport.created_at))
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()

    return {
        "total": total, "page": page, "page_size": page_size,
        "items": [{
            "id": r.id,
            "instance_id": r.instance_id,
            "question": r.question[:200],
            "summary": (r.summary or "")[:300],
            "level": r.level,
            "confidence": r.confidence,
            "status": r.status,
            "steps": r.steps,
            "tool_calls_count": r.tool_calls_count,
            "duration_ms": r.duration_ms,
            "created_at": r.created_at.strftime("%Y-%m-%d %H:%M:%S") if r.created_at else None,
        } for r in rows],
    }


@router.get("/reports/{report_id}")
async def get_report(
    report_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = await db.get(AIDiagnosisReport, report_id)
    if not row:
        raise HTTPException(status_code=404, detail="报告不存在")
    if current_user.role != "admin" and row.created_by != current_user.id:
        raise HTTPException(status_code=403, detail="无权查看该报告")
    return {
        "id": row.id,
        "instance_id": row.instance_id,
        "question": row.question,
        "summary": row.summary,
        "level": row.level,
        "confidence": row.confidence,
        "root_causes": _loads(row.root_causes, []),
        "evidence": _loads(row.evidence, []),
        "actions": _loads(row.actions, []),
        "timeline": _loads(row.timeline, []),
        "model": row.model,
        "steps": row.steps,
        "tool_calls_count": row.tool_calls_count,
        "duration_ms": row.duration_ms,
        "status": row.status,
        "error": row.error,
        "created_at": row.created_at.strftime("%Y-%m-%d %H:%M:%S") if row.created_at else None,
    }


@router.delete("/reports/{report_id}")
async def delete_report(
    report_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = await db.get(AIDiagnosisReport, report_id)
    if not row:
        raise HTTPException(status_code=404, detail="报告不存在")
    if current_user.role != "admin" and row.created_by != current_user.id:
        raise HTTPException(status_code=403, detail="无权删除该报告")
    await db.delete(row)
    await db.commit()
    return {"deleted": True}


# ══════════════════════════════════════════════════════════════════
# 根因分析 / 容量 / 慢 SQL / 变更风险
# ══════════════════════════════════════════════════════════════════
@router.get("/rca")
async def root_cause_analysis(
    instance_id: int = Query(..., description="实例 ID"),
    window_minutes: int = Query(60, ge=5, le=1440),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """时间窗根因分析：指标异常 + 告警 + 变更事件关联打分"""
    try:
        return await RCAService.analyze(db, current_user, instance_id, window_minutes=window_minutes)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/capacity/{instance_id}")
async def capacity_forecast(
    instance_id: int,
    days: int = Query(7, ge=1, le=90),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await CapacityService.forecast(db, current_user, instance_id, days=days)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/slow-sql")
async def slow_sql_attribution(
    instance_id: int = Query(...),
    limit: int = Query(10, ge=1, le=15),
    hours: int = Query(24, ge=1, le=168),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await SlowQueryAttributionService.analyze(
            db, current_user, instance_id, limit=limit, hours=hours
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/change-risk")
async def change_risk(
    body: ChangeRiskRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """DDL 上线前风险评估（锁表时长、影响行数、从库延迟）"""
    try:
        return await ChangeRiskService.assess(
            db, current_user, body.instance_id, body.sql, body.database
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ══════════════════════════════════════════════════════════════════
# 处置动作
# ══════════════════════════════════════════════════════════════════
@router.post("/reports/{report_id}/actions")
async def create_actions_from_report(
    report_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        rows = await RemediationService.create_from_report(db, report_id, current_user)
        await db.commit()
        return {"created": len(rows), "items": [RemediationService.to_dict(r) for r in rows]}
    except RemediationError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/actions")
async def list_actions(
    instance_id: Optional[int] = Query(None),
    status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await RemediationService.list_actions(
        db, current_user, instance_id=instance_id, status=status,
        page=page, page_size=page_size,
    )


@router.get("/actions/{action_id}")
async def get_action(
    action_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        row = await RemediationService.get_action(db, action_id)
    except RemediationError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if current_user.role != "admin":
        ok = await PermissionService.check_user_access(db, current_user.id, row.instance_id)
        if not ok:
            raise HTTPException(status_code=403, detail="无权查看该动作")
    return RemediationService.to_dict(row)


@router.post("/actions/{action_id}/submit")
async def submit_action(
    action_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        row = await RemediationService.submit(db, action_id, current_user)
        await db.commit()
        return RemediationService.to_dict(row)
    except RemediationError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/actions/{action_id}/approve")
async def approve_action(
    action_id: int,
    body: ApproveRequest = ApproveRequest(),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        row = await RemediationService.approve(db, action_id, current_user, body.comment)
        await db.commit()
        return RemediationService.to_dict(row)
    except RemediationError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/actions/{action_id}/reject")
async def reject_action(
    action_id: int,
    body: RejectRequest = RejectRequest(),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        row = await RemediationService.reject(db, action_id, current_user, body.comment)
        await db.commit()
        return RemediationService.to_dict(row)
    except RemediationError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/actions/{action_id}/execute")
async def execute_action(
    action_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """执行处置动作（仅 admin，且必须已审批通过）"""
    try:
        result = await RemediationService.execute(db, action_id, current_user)
        # 必须在这里提交：状态机是 executing → succeeded/failed，
        # 若等 get_db 的 teardown 提交，响应已返回，客户端紧接着 GET 会读到 approved。
        await db.commit()
        return result
    except RemediationError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ══════════════════════════════════════════════════════════════════
# 巡检报告
# ══════════════════════════════════════════════════════════════════
@router.post("/inspection/generate")
async def generate_inspection(
    body: InspectionRequest = InspectionRequest(),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if body.push and current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可推送巡检报告")
    try:
        report = await InspectionService.generate(
            db, user=current_user, instance_id=body.instance_id,
            trigger="manual", use_ai=body.use_ai, push=body.push,
        )
        await db.commit()
        return report
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


async def _guard_inspection_access(db, user: User, instance_id: Optional[int]):
    """P0 修复：巡检报告归属校验（IDOR）"""
    if user.role == "admin":
        return
    if instance_id is None or not await PermissionService.check_instance_access(db, user.id, int(instance_id)):
        raise HTTPException(status_code=403, detail="无权访问该巡检报告")


@router.get("/inspection")
async def list_inspections(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    q = select(AIInspectionReport)
    cq = select(func.count()).select_from(AIInspectionReport)
    if current_user.role != "admin":
        # P0 修复：只返回用户有权限实例的报告（此前仅过滤非空，跨租户可见）
        allowed = await PermissionService.get_accessible_instance_ids(db, current_user.id)
        if not allowed:
            return {"total": 0, "page": page, "page_size": page_size, "items": []}
        q = q.where(AIInspectionReport.instance_id.in_(allowed))
        cq = cq.where(AIInspectionReport.instance_id.in_(allowed))
    total = (await db.execute(cq)).scalar() or 0
    rows = (await db.execute(
        q.order_by(desc(AIInspectionReport.created_at))
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()
    return {
        "total": total, "page": page, "page_size": page_size,
        "items": [{
            "id": r.id, "title": r.title, "level": r.level, "score": r.score,
            "trigger_type": r.trigger_type, "scope": r.scope,
            "stats": _loads(r.stats, {}),
            "created_at": r.created_at.strftime("%Y-%m-%d %H:%M:%S") if r.created_at else None,
        } for r in rows],
    }


@router.get("/inspection/{report_id}")
async def get_inspection(
    report_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = await db.get(AIInspectionReport, report_id)
    if not row:
        raise HTTPException(status_code=404, detail="巡检报告不存在")
    await _guard_inspection_access(db, current_user, row.instance_id)
    return {
        "id": row.id, "title": row.title, "level": row.level, "score": row.score,
        "trigger_type": row.trigger_type, "scope": row.scope,
        "period": {
            "start": row.period_start.strftime("%Y-%m-%d %H:%M") if row.period_start else None,
            "end": row.period_end.strftime("%Y-%m-%d %H:%M") if row.period_end else None,
        },
        "stats": _loads(row.stats, {}),
        "content": row.content,
        "created_at": row.created_at.strftime("%Y-%m-%d %H:%M:%S") if row.created_at else None,
    }


@router.get("/inspection/{report_id}/download", response_class=PlainTextResponse)
async def download_inspection(
    report_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = await db.get(AIInspectionReport, report_id)
    if not row:
        raise HTTPException(status_code=404, detail="巡检报告不存在")
    await _guard_inspection_access(db, current_user, row.instance_id)
    filename = f"inspection-{row.id}.md"
    return PlainTextResponse(
        row.content or "",
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
