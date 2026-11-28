from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Any, Dict, List, Optional

from api.v1.endpoints.instances import get_db, get_current_user
from models.user import User
from services.scheduler_service import SchedulerService
from services.workflow_service import WorkflowService, approval_detail
from services.sql_rule_service import bump_hits


router = APIRouter(prefix="/scheduler", tags=["Scheduler"])


async def _guard_scheduled_sql(db: AsyncSession, sql: str, instance_id: Optional[int]) -> None:
    """定时任务的 SQL 审核：block / require_approval / warn 三种动作一律拒绝。

    为什么 warn 在这里也拦：查询链路上 warn 的语义是「这次执行我知道，继续」，
    人看得见结果；定时任务没有「这次」——它会在半夜无人值守时自己跑起来。
    把警告带到无人值守的场景，等于把警告变成静默执行。
    """
    db_type = None
    try:
        from models.instance import DbInstance
        from sqlalchemy import select
        if instance_id:
            inst = (await db.execute(
                select(DbInstance).where(DbInstance.id == instance_id)
            )).scalar_one_or_none()
            db_type = getattr(inst, "db_type", None)
    except Exception:  # pragma: no cover
        db_type = None

    analysis = await WorkflowService.evaluate_rules(db, sql, db_type=db_type,
                                                    instance_id=instance_id)
    action = analysis.get("action", "pass")
    if action == "pass":
        if analysis.get("hits"):
            await bump_hits(db, analysis["hits"])
        return
    await bump_hits(db, analysis.get("hits", []))
    detail = approval_detail(analysis, action)
    detail["message"] = (
        f"定时任务中的 SQL 命中规则「{(analysis.get('hits') or [{}])[0].get('name', '')}」，"
        "禁止在定时任务中使用。定时任务会按 cron 反复执行，请改为一次性工单审批执行。"
        if analysis.get("hits") else detail["message"]
    )
    raise HTTPException(status_code=400, detail=detail)


@router.get("/tasks")
async def list_tasks(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """获取所有定时任务"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可管理定时任务")
    tasks = await SchedulerService.list_tasks(db)
    return [_task_to_dict(t) for t in tasks]


@router.post("/tasks")
async def create_task(
    body: Dict[str, Any],
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """创建定时任务（P0 修复：SQL 内容经过高危检测，高危 SQL 不得创建定时任务）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可创建定时任务")
    required = ["name", "sql_content", "instance_id", "database_name", "cron_expression"]
    for field in required:
        if not body.get(field):
            raise HTTPException(status_code=400, detail=f"缺少字段: {field}")

    # 定时任务 SQL 必须通过审核规则。定时任务的危险程度高于一次性执行：
    # 它会按 cron 反复跑，一次误配等于持续误操作。所以这里连 warn 也拦 ——
    # 与查询链路「warn 只提示」的策略不同，是有意的。
    await _guard_scheduled_sql(db, body["sql_content"], body.get("instance_id"))

    task = await SchedulerService.create_task(db, body, current_user.id)
    return _task_to_dict(task)


@router.put("/tasks/{task_id}")
async def update_task(
    task_id: int,
    body: Dict[str, Any],
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """更新定时任务（P0 修复：同样拦截高危 SQL）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可更新定时任务")

    # 如果更新了 sql_content，重新检测
    if body.get("sql_content"):
        await _guard_scheduled_sql(db, body["sql_content"], body.get("instance_id"))

    task = await SchedulerService.update_task(db, task_id, body)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    return _task_to_dict(task)


@router.delete("/tasks/{task_id}")
async def delete_task(
    task_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """删除定时任务"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可删除定时任务")
    ok = await SchedulerService.delete_task(db, task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"success": True}


@router.post("/tasks/{task_id}/toggle")
async def toggle_task(
    task_id: int,
    body: Dict[str, Any],
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """启用/禁用任务"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="无权限")
    enabled = bool(body.get("enabled", True))
    task = await SchedulerService.toggle_task(db, task_id, enabled)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    return _task_to_dict(task)


@router.post("/tasks/{task_id}/run")
async def run_now(
    task_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """立即执行一次"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="无权限")
    result = await SchedulerService.run_now(db, task_id)
    return result


@router.get("/tasks/{task_id}/executions")
async def list_executions(
    task_id: int,
    limit: int = 20,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """获取任务执行历史"""
    executions = await SchedulerService.list_executions(db, task_id, limit)
    return [_exec_to_dict(e) for e in executions]


# ── Helpers ──────────────────────────────────────────────────

def _task_to_dict(task) -> Dict[str, Any]:
    return {
        "id": task.id,
        "name": task.name,
        "description": task.description or "",
        "sql_content": task.sql_content,
        "instance_id": task.instance_id,
        "database_name": task.database_name,
        "cron_expression": task.cron_expression,
        "enabled": task.enabled,
        "created_by": task.created_by,
        "last_run_at": task.last_run_at.isoformat() if task.last_run_at else None,
        "next_run_at": task.next_run_at.isoformat() if task.next_run_at else None,
        "created_at": task.created_at.isoformat() if task.created_at else None,
    }


def _exec_to_dict(e) -> Dict[str, Any]:
    return {
        "id": e.id,
        "task_id": e.task_id,
        "status": e.status,
        "started_at": e.started_at.isoformat() if e.started_at else None,
        "finished_at": e.finished_at.isoformat() if e.finished_at else None,
        "duration_ms": e.duration_ms,
        "error_message": e.error_message or "",
        "result_summary": e.result_summary or "",
    }
