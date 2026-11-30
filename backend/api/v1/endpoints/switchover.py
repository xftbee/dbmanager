"""
切换编排 API

    GET  /switchover/candidates        发现可切换的组（MGR 组 / 主从组）
    POST /switchover/precheck          预检（只读，不改任何状态）
    POST /switchover/tasks             创建并执行切换（后台跑，轮询进度）
    GET  /switchover/tasks             任务列表
    GET  /switchover/tasks/{id}        任务详情（预检 + 计划 + 逐步结果 + 校验）
    POST /switchover/tasks/{id}/rollback  受限回滚（仅在目标提升之前）
    POST /switchover/topology/sync     把实时发现的复制关系登记进拓扑

安全约束
--------
- **全部接口仅 admin**：切换会改变整个集群的读写角色，比 DDL 工单危险一个量级，
  没有任何理由开放给普通用户。
- **执行前必然重跑一次预检**：前端传来的预检结果一概不认。预检到执行之间
  可能有几秒间隔，期间从库可能已经挂了 —— 拿旧快照当执行依据等于放弃校验。
- **二次确认字面量**：`confirm` 必须等于 `SWITCH`，服务端校验，前端绕过也没用。
"""
import logging
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import get_current_admin
from db.database import get_db
from models.user import User
from schemas.switchover import PrecheckRequest, RollbackRequest, TaskCreateRequest
from services import switchover_service as svc

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/switchover", tags=["切换编排"])


@router.get("/candidates", summary="可切换的组")
async def candidates(
    refresh: bool = Query(False, description="强制刷新（默认 20s 缓存）"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    return await svc.list_candidates(db, force=refresh)


@router.post("/precheck", summary="切换预检（只读）")
async def precheck(
    body: PrecheckRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    try:
        result = await svc.precheck(db, body.source_instance_id, body.target_instance_id,
                                    body.action, body.replication_host, body.replication_port)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # noqa: BLE001
        logger.exception("预检失败")
        raise HTTPException(status_code=500, detail=f"预检失败：{e}")
    return result


@router.post("/tasks", summary="创建并执行切换")
async def create_task(
    body: TaskCreateRequest,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    if body.confirm.strip().upper() != "SWITCH":
        raise HTTPException(status_code=400, detail="二次确认未通过：请在确认框输入 SWITCH")

    try:
        await svc.assert_no_running(db, body.source_instance_id, body.target_instance_id)
        # 执行前重跑预检：不信任任何客户端快照
        result = await svc.precheck(db, body.source_instance_id, body.target_instance_id,
                                    body.action, body.replication_host, body.replication_port)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if result["level"] == svc.LEVEL_BLOCK:
        blocked = [i for i in result["items"] if i["level"] == svc.LEVEL_BLOCK]
        raise HTTPException(
            status_code=409,
            detail="预检未通过，已拒绝执行：" + "；".join(f"{i['title']}（{i['detail']}）"
                                                for i in blocked),
        )

    task = await svc.create_task(db, body.source_instance_id, body.target_instance_id,
                                 result["action"], result, current_user,
                                 options={"replication_host": body.replication_host,
                                          "replication_port": body.replication_port})
    await db.commit()
    await db.refresh(task)

    task_id = task.id
    background.add_task(svc.run_task, task_id)
    return {"id": task_id, "task_no": task.task_no, "status": task.status,
            "action": result["action"], "action_label": result["action_label"]}


@router.get("/tasks", summary="切换任务列表")
async def list_tasks(
    limit: int = Query(20, ge=1, le=100),
    status: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    return {"items": await svc.list_tasks(db, limit=limit, status=status)}


@router.get("/tasks/{task_id}", summary="切换任务详情")
async def get_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    data = await svc.get_task(db, task_id)
    if not data:
        raise HTTPException(status_code=404, detail="任务不存在")
    return data


@router.post("/tasks/{task_id}/rollback", summary="受限回滚")
async def rollback(
    task_id: int,
    body: RollbackRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    if body.confirm.strip().upper() != "ROLLBACK":
        raise HTTPException(status_code=400, detail="二次确认未通过：请输入 ROLLBACK")
    try:
        return await svc.rollback_task(db, task_id, current_user)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:  # noqa: BLE001
        logger.exception("回滚失败 task=%s", task_id)
        raise HTTPException(status_code=500, detail=f"回滚失败：{e}")


@router.post("/topology/sync", summary="按实时状态补登记拓扑")
async def sync_topology(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    return await svc.sync_topology(db)
