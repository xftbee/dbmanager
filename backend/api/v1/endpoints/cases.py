"""
诊断案例库 API（Step 26）

7 条路由：
    GET    /aiops/cases                  列表（按权限裁剪实例，支持关键词/状态/分页）
    GET    /aiops/cases/{id}             详情
    POST   /aiops/cases                  手工录入
    PUT    /aiops/cases/{id}             编辑
    DELETE /aiops/cases/{id}             删除
    POST   /aiops/cases/{id}/feedback    处置验证回写（有效/无效）
    POST   /aiops/cases/match            相似召回（不传 signature 就现跑 RCA 提特征）
    POST   /aiops/cases/from-rca         把当前 RCA 结论沉淀成案例

权限：读走实例访问权限；写要求「有该实例权限」且「创建者本人或 admin」。
案例是团队知识，但不是公共知识 —— 没权限看这个实例的人，也不该看到它的故障细节。
"""
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from db.database import get_db
from models.user import User
from core.security import get_current_user
from schemas.case import (
    CaseCreateRequest, CaseFeedbackRequest, CaseFromRcaRequest,
    CaseMatchRequest, CaseUpdateRequest,
)
from services.case_service import DEFAULT_LIMIT, MIN_SCORE, CaseService
from services.rca_service import RCAService

router = APIRouter(prefix="/aiops/cases", tags=["诊断案例库"])


def _fail(e: Exception) -> HTTPException:
    if isinstance(e, PermissionError):
        return HTTPException(status_code=403, detail=str(e))
    if isinstance(e, LookupError):
        return HTTPException(status_code=404, detail=str(e))
    return HTTPException(status_code=400, detail=str(e))


# ── 召回（放在 /{case_id} 之前，避免路径被吞） ────────────────────────
@router.post("/match")
async def match_cases(
    payload: CaseMatchRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """相似案例召回。

    传 signature 就直接打分；不传就按 window_minutes 现跑一次 RCA 提取特征
    —— 后者更准（拿到的是真实异常指标），但要等一次时序查询。
    """
    try:
        signature = payload.signature
        rca_result = None
        if not signature:
            rca_result = await RCAService.analyze(
                db, current_user, payload.instance_id, window_minutes=payload.window_minutes
            )

        result = await CaseService.match(
            db, current_user, payload.instance_id,
            signature=signature,
            rca_result=rca_result,
            limit=payload.limit,
            min_score=payload.min_score if payload.min_score is not None else MIN_SCORE,
            touch=False,   # 预览不累加命中数，避免「翻一眼榜单」把热度刷上去
        )
        await db.commit()
        return result
    except Exception as e:  # noqa: BLE001
        raise _fail(e)


@router.post("/from-rca")
async def create_case_from_rca(
    payload: CaseFromRcaRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """把一次 RCA 结论沉淀成案例。

    签名优先用前端回传的（保证「你看到的异常」和「存进库的特征」是同一份），
    没传就现跑一次 RCA。指纹相同则更新已有案例的叙述，不新增。
    """
    try:
        signature = payload.signature
        if not signature:
            rca = await RCAService.analyze(
                db, current_user, payload.instance_id, window_minutes=payload.window_minutes
            )
            from services.case_service import build_signature_from_rca
            signature = build_signature_from_rca(rca)

        data, created = await CaseService.record(
            db, current_user, payload.instance_id,
            title=payload.title,
            symptom=payload.symptom,
            root_cause=payload.root_cause,
            resolution=payload.resolution,
            signature=signature,
            tags=payload.tags,
            source="rca",
            window_minutes=payload.window_minutes,
        )
        await db.commit()
        return {"created": created, "case": data}
    except Exception as e:  # noqa: BLE001
        raise _fail(e)


# ── CRUD ─────────────────────────────────────────────────────────────
@router.get("")
async def list_cases(
    instance_id: Optional[int] = Query(None, description="限定实例；省略则返回全部有权限的"),
    keyword: Optional[str] = Query(None, description="标题/现象/根因模糊搜索"),
    status: str = Query("active", description="active / archived / all"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await CaseService.list_cases(
            db, current_user, instance_id=instance_id, keyword=keyword,
            status=status, page=page, page_size=page_size,
        )
    except Exception as e:  # noqa: BLE001
        raise _fail(e)


@router.get("/{case_id}")
async def get_case(
    case_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await CaseService.get_case(db, current_user, case_id)
    except Exception as e:  # noqa: BLE001
        raise _fail(e)


@router.post("")
async def create_case(
    payload: CaseCreateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        data, created = await CaseService.record(
            db, current_user, payload.instance_id,
            title=payload.title, symptom=payload.symptom,
            root_cause=payload.root_cause, resolution=payload.resolution,
            signature=payload.signature, tags=payload.tags, source="manual",
        )
        await db.commit()
        return {"created": created, "case": data}
    except Exception as e:  # noqa: BLE001
        raise _fail(e)


@router.put("/{case_id}")
async def update_case(
    case_id: int,
    payload: CaseUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        data = await CaseService.update(
            db, current_user, case_id, payload.model_dump(exclude_unset=True)
        )
        await db.commit()
        return data
    except Exception as e:  # noqa: BLE001
        raise _fail(e)


@router.delete("/{case_id}")
async def delete_case(
    case_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        await CaseService.delete(db, current_user, case_id)
        await db.commit()
        return {"deleted": True}
    except Exception as e:  # noqa: BLE001
        raise _fail(e)


@router.post("/{case_id}/feedback")
async def case_feedback(
    case_id: int,
    payload: CaseFeedbackRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """处置验证回写：有效 +effective，无效 +ineffective，置信度随之变化。"""
    try:
        data = await CaseService.feedback(db, current_user, case_id, payload.effective)
        await db.commit()
        return data
    except Exception as e:  # noqa: BLE001
        raise _fail(e)
