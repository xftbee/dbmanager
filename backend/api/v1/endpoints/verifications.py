"""
处置后验证 API（Step 28）

6 条路由：
    GET  /aiops/verifications                验证列表（按实例权限裁剪）
    GET  /aiops/verifications/stats          今日概览（有效率 / 待验证 / 建议回滚数）
    GET  /aiops/verifications/{id}           详情
    POST /aiops/verifications/schedule       给指定动作补排一条验证（历史动作补课）
    POST /aiops/verifications/{id}/recheck   立即回采重判
    POST /aiops/verifications/{id}/feedback-case  把结论回写到案例库（人工确认）

设计取舍：
- **写操作不自动改案例库权重**：一次采样抖动不该永久改变一条知识的置信度，
  回写必须由人点一下。
- **recheck 只对 admin 与该实例有权限的人开放**：它会触发一次真实指标采样。
"""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import get_current_user
from db.database import get_db
from models.user import User
from models.verification import ActionVerification
from schemas.verification import CaseFeedbackRequest, VerificationScheduleRequest
from services.instance_service import InstanceService
from services.permission_service import PermissionService
from services.verification_service import VerificationService
from models.ai import AIRemediationAction

router = APIRouter(prefix="/aiops/verifications", tags=["处置后验证"])


def _fail(e: Exception) -> HTTPException:
    if isinstance(e, PermissionError):
        return HTTPException(status_code=403, detail=str(e))
    if isinstance(e, LookupError):
        return HTTPException(status_code=404, detail=str(e))
    return HTTPException(status_code=400, detail=str(e))


async def _accessible_ids(db: AsyncSession, user: User) -> Optional[List[int]]:
    if getattr(user, "role", "") in ("admin", "superadmin"):
        return None
    return await PermissionService.get_accessible_instance_ids(db, user.id)


@router.get("")
async def list_verifications(
    instance_id: Optional[int] = Query(None),
    status: Optional[str] = Query(None, description="pending / done / failed / skipped"),
    verdict: Optional[str] = Query(
        None, description="effective / ineffective / worsened / inconclusive"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    ids = await _accessible_ids(db, current_user)
    return await VerificationService.list_rows(
        db, ids, instance_id=instance_id, status=status,
        verdict=verdict, page=page, page_size=page_size,
    )


@router.get("/stats")
async def verification_stats(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    ids = await _accessible_ids(db, current_user)
    return await VerificationService.stats(db, ids)


@router.get("/{verification_id}")
async def get_verification(
    verification_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = await db.get(ActionVerification, verification_id)
    if row is None:
        raise HTTPException(status_code=404, detail="验证记录不存在")
    try:
        await VerificationService._check_access(db, current_user, row.instance_id)
    except Exception as e:  # noqa: BLE001
        raise _fail(e)
    return VerificationService.serialize(row)


@router.post("/schedule")
async def schedule_verification(
    payload: VerificationScheduleRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    action = await db.get(AIRemediationAction, payload.action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="处置动作不存在")
    try:
        await VerificationService._check_access(db, current_user, action.instance_id)
        if action.status != "succeeded":
            raise ValueError(f"当前动作状态为 {action.status}，只有执行成功的动作才需要验证")
        inst = await InstanceService.get_instance(db, action.instance_id)
        row, created = await VerificationService.schedule_for_action(
            db, action, delay_minutes=payload.delay_minutes,
            instance_name=getattr(inst, "name", None) if inst else None,
        )
        await db.commit()
        return {"created": created, "verification": VerificationService.serialize(row)}
    except Exception as e:  # noqa: BLE001
        raise _fail(e)


@router.post("/{verification_id}/recheck")
async def recheck_verification(
    verification_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        row = await VerificationService.recheck(db, verification_id, current_user)
        # 显式提交：recheck 之后紧接着的 GET 必须读到新结论（Step 23/26/27 的同类坑）
        await db.commit()
        return VerificationService.serialize(row)
    except Exception as e:  # noqa: BLE001
        raise _fail(e)


@router.post("/{verification_id}/feedback-case")
async def feedback_case(
    verification_id: int,
    payload: CaseFeedbackRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        result = await VerificationService.feedback_case(
            db, verification_id, current_user, payload.case_id, payload.effective)
        await db.commit()
        return result
    except Exception as e:  # noqa: BLE001
        raise _fail(e)
