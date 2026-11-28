"""表结构对比与数据字典 API。

权限模型
--------
与「运维管理」不同，这里**不要求 admin**：看结构是读操作，普通开发者对比测试库与
生产库的差异是日常需求。但必须持有该实例（可选到库）的访问授权，否则等于把
`information_schema` 白送给任何登录用户。

两个实例的快照并发采集
----------------------
对比两边各走一次全库快照，串行做会让 200 张表的库等到超时。用 `asyncio.gather`
并发，任一侧失败则整体报错 —— 不返回「只比了一边」的残缺结果，那种结果上的
「全部差异」是假的。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import get_current_user
from db.database import get_db
from models.user import User
from services.instance_service import InstanceService
from services.permission_service import PermissionService
from services.schema_diff import compare_snapshots
from services.schema_dictionary import FORMATS, export as export_dictionary
from services.schema_snapshot import (
    CollectorUnavailable,
    SchemaSnap,
    collect_snapshot,
    list_databases,
)
from services.schema_snapshot import FAMILY_OF, FAMILY_LABEL, family_of

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/schema", tags=["结构对比"])


# ============================
# 请求模型
# ============================

class SnapshotRequest(BaseModel):
    instance_id: int
    database: str = Field(..., description="库名 / schema / owner")
    tables: Optional[List[str]] = Field(None, description="只采这些表，空表示全库")
    include_ddl: bool = Field(False, description="是否抓原始 DDL（较慢）")


class CompareSide(BaseModel):
    instance_id: int
    database: str
    tables: Optional[List[str]] = None


class CompareRequest(BaseModel):
    source: CompareSide = Field(..., description="基准（期望形态）")
    target: CompareSide = Field(..., description="待改（DDL 将在它上面执行）")
    include_same: bool = Field(False, description="结果里是否带上完全一致的表")
    include_ddl: bool = Field(False, description="是否附带两边的原始 DDL")


class DictionaryRequest(BaseModel):
    instance_id: int
    database: str
    tables: Optional[List[str]] = None
    format: str = Field("html", description="html / csv / markdown")
    title: Optional[str] = None


# ============================
# 内部工具
# ============================

async def _resolve_instance(instance_id: int, database: str, current_user: User,
                            db: AsyncSession):
    """取实例并校验访问权，返回 (instance, 明文密码)。"""
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    if current_user.role != "admin":
        allowed = await PermissionService.check_user_access(
            db, current_user.id, instance_id, database or None)
        if not allowed:
            raise HTTPException(
                status_code=403,
                detail=f"没有实例「{instance.name}」{('库 ' + database) if database else ''}的访问权限",
            )
    return instance, InstanceService.get_decrypted_password(instance)


async def _collect(instance_id: int, database: str, tables: Optional[List[str]],
                   include_ddl: bool, current_user: User, db: AsyncSession) -> SchemaSnap:
    instance, password = await _resolve_instance(instance_id, database, current_user, db)
    try:
        return await collect_snapshot(instance, password, database,
                                      tables=tables, include_ddl=include_ddl)
    except CollectorUnavailable as e:
        # 驱动缺失 / 连不上 是「整个库取不到」，必须 502 而不是空结果
        raise HTTPException(
            status_code=502,
            detail=f"实例「{instance.name}」结构采集失败：{e}",
        ) from e



# ============================
# 端点
# ============================

@router.get("/capabilities", response_model=Dict)
async def get_capabilities():
    """返回各数据库类型是否支持结构对比，供前端灰掉不支持的实例。"""
    supported: List[str] = []
    unsupported: Dict[str, str] = {}
    for db_type, family in FAMILY_OF.items():
        if family in ("document", "kv"):
            unsupported[db_type] = f"{FAMILY_LABEL.get(family, family)}数据库没有表/列/索引结构"
        else:
            supported.append(db_type)
    return {
        "success": True,
        "data": {
            "supported_types": sorted(set(supported)),
            "unsupported_types": unsupported,
            "formats": list(FORMATS),
        },
    }


@router.get("/databases", response_model=Dict)
async def get_databases(
    instance_id: int = Query(..., description="实例 ID"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """列出实例中的库（结构对比的下拉框数据源）。"""
    instance, password = await _resolve_instance(instance_id, "", current_user, db)
    db_type = str(getattr(instance, "db_type", "") or "").lower()
    if family_of(db_type) in ("document", "kv"):
        return {"success": True, "data": {"databases": [], "supported": False,
                                          "message": f"{db_type} 不支持结构对比"}}
    try:
        names = await list_databases(instance, password)
    except CollectorUnavailable as e:
        raise HTTPException(status_code=502, detail=f"列举数据库失败：{e}") from e
    except Exception as e:  # noqa: BLE001 - 驱动层异常五花八门，统一转 502
        raise HTTPException(status_code=502, detail=f"列举数据库失败：{e}") from e
    return {"success": True, "data": {"databases": names, "supported": True}}


@router.post("/snapshot", response_model=Dict)
async def post_snapshot(
    req: SnapshotRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """采集单个库的结构快照（表 / 列 / 索引）。"""
    snap = await _collect(req.instance_id, req.database, req.tables,
                          req.include_ddl, current_user, db)
    return {"success": True, "data": snap.to_dict(), "errors": snap.errors}


@router.post("/compare", response_model=Dict)
async def post_compare(
    req: CompareRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """对比两个库的结构，返回差异清单与对齐 DDL。"""
    if (req.source.instance_id == req.target.instance_id
            and req.source.database == req.target.database):
        raise HTTPException(status_code=400,
                            detail="基准与目标是同一个库，无法对比")

    # 先把两边的实例与密码都解析好，再并发采集
    src_inst, src_pwd = await _resolve_instance(
        req.source.instance_id, req.source.database, current_user, db)
    tgt_inst, tgt_pwd = await _resolve_instance(
        req.target.instance_id, req.target.database, current_user, db)

    async def _one(inst: Any, pwd: str, side: CompareSide) -> SchemaSnap:
        return await collect_snapshot(inst, pwd, side.database,
                                      tables=side.tables, include_ddl=req.include_ddl)

    results = await asyncio.gather(
        _one(src_inst, src_pwd, req.source),
        _one(tgt_inst, tgt_pwd, req.target),
        return_exceptions=True,
    )
    for side_name, res in zip(("基准", "目标"), results):
        if isinstance(res, CollectorUnavailable):
            raise HTTPException(status_code=502, detail=f"{side_name}库采集失败：{res}")
        if isinstance(res, BaseException):
            logger.exception("%s库采集异常", side_name, exc_info=res)
            raise HTTPException(status_code=500, detail=f"{side_name}库采集异常：{res}")

    source_snap, target_snap = results  # type: ignore[misc]
    diff = compare_snapshots(source_snap, target_snap, include_same=req.include_same)
    return {"success": True, "data": diff.to_dict()}


@router.post("/dictionary")
async def post_dictionary(
    req: DictionaryRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """导出数据字典（HTML / CSV / Markdown 直出文件流）。"""
    fmt = (req.format or "html").lower()
    if fmt not in FORMATS and fmt != "md":
        raise HTTPException(status_code=400,
                            detail=f"不支持的格式 {req.format}，可选 {', '.join(FORMATS)}")

    snap = await _collect(req.instance_id, req.database, req.tables,
                          False, current_user, db)
    if not snap.tables:
        raise HTTPException(
            status_code=404,
            detail="该库没有采集到任何表"
                   + ("：" + "；".join(snap.errors) if snap.errors else ""),
        )
    payload = export_dictionary(snap, fmt, req.title)
    filename = payload["filename"]
    return Response(
        content=payload["content"],
        media_type=payload["media_type"],
        headers={
            # 文件名是 ASCII（dict-<db>-<时间>.<ext>），不需要 RFC 5987 编码
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Table-Count": str(len(snap.tables)),
        },
    )
