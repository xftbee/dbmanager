# sensitive_data.py
"""
敏感数据发现 API
P0 修复：所有端点添加 get_current_user 认证 + 实例所有权校验
"""

from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel
from typing import List, Optional, Dict
from datetime import datetime

from db.database import get_db, AsyncSessionLocal
from sqlalchemy.ext.asyncio import AsyncSession
from core.security import get_current_user
from models.user import User
from services.instance_service import InstanceService
from services.sensitive_data_discovery import (
    SensitiveDataDiscoveryService,
    SensitiveColumn,
    ScanResult,
)
from services.masking_service import MaskingService
from services import data_classification_service as dcsvc
from services.permission_service import PermissionService


router = APIRouter(prefix="/sensitive-data", tags=["敏感数据"])


async def _load_instance(db: AsyncSession, user: User, instance_id: int,
                         *, require_manage: bool = False):
    """取实例并校验访问权。

    - 读分级元数据：管理员 / 实例创建者 / 被授权访问该实例的用户
    - 调整分级、按分级生成规则：仅管理员或实例创建者（元数据治理权限；
      只读授权用户若能改级别，就能把 L4 降成 L1 绕过「禁止直接查询」）
    """
    from models.instance import DbInstance as DBInstance
    inst = await db.get(DBInstance, int(instance_id))
    if not inst:
        raise HTTPException(status_code=404, detail="实例不存在")
    if user.role == "admin" or inst.created_by == user.id:
        return inst
    if require_manage:
        raise HTTPException(status_code=403, detail="仅管理员或实例创建者可调整分级配置")
    if not await PermissionService.check_user_access(db, user.id, inst.id):
        raise HTTPException(status_code=403, detail="您没有权限访问此实例")
    return inst


# ── Request / Response 模型 ──────────────────────────────────────────────────

class DiscoverRequest(BaseModel):
    instance_id: int
    database: str
    tables: Optional[List[str]] = None   # 可选，指定表名


class GenerateRulesRequest(BaseModel):
    columns: List[dict]      # [{table_schema, table_name, column_name, sensitive_type, data_type}]


class ClassificationSetRequest(BaseModel):
    instance_id: int
    database: str = ""
    table_name: str
    column_name: str
    level: Optional[str] = None      # L1/L2/L3/L4；None = 未分级（按 L3 保守处理）
    sensitive_type: Optional[str] = None
    reason: Optional[str] = None


class ClassificationValidateRequest(BaseModel):
    instance_id: int
    database: str = ""


class GenerateByLevelRequest(BaseModel):
    instance_id: int
    database: str = ""
    min_level: str = "L3"


# ── API 端点 ─────────────────────────────────────────────────────────────────

@router.post("/discover")
async def discover_sensitive_data(
    req: DiscoverRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    扫描指定数据库，识别敏感字段（需要登录认证）
    """
    from models.instance import DbInstance as DBInstance

    instance = await db.get(DBInstance, req.instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    # 权限校验：非 admin 只能访问自己创建的实例
    if current_user.role != "admin" and instance.created_by != current_user.id:
        raise HTTPException(status_code=403, detail="您没有权限访问此实例")

    # 获取连接密码
    password = InstanceService.get_decrypted_password(instance)
    if not password:
        raise HTTPException(status_code=400, detail="无法获取实例密码")

    # 获取执行器
    from services.db_executor import MySQLExecutor
    executor = MySQLExecutor

    try:
        result: ScanResult = await SensitiveDataDiscoveryService.discover(
            executor=executor,
            instance=instance,
            password=password,
            db_name=req.database,
            sample_size=10,
            tables_filter=req.tables,
        )
        result.instance_id = req.instance_id

        # 标记已有脱敏规则的列
        await _mark_existing_rules(db, req.instance_id, result.sensitive_columns)

        # 扫描结果落入分类分级元数据（issue #15；不覆盖人工调整过的记录）
        sync = await dcsvc.sync_from_scan(
            db, req.instance_id, req.database, result.sensitive_columns,
            user_id=current_user.id)
        await db.commit()
        rows = await dcsvc.list_classifications(db, req.instance_id, req.database)
        level_map = {(r.table_name.lower(), r.column_name.lower()):
                     (dcsvc.normalize_level(r.level), r.source) for r in rows}

        col_dicts = []
        for c in result.sensitive_columns:
            d = _col_to_dict(c)
            lv, src = level_map.get(
                (c.table_name.lower(), c.column_name.lower()), (None, None))
            d["level"] = lv
            d["level_name"] = dcsvc.LEVEL_NAMES.get(lv) if lv else "未分级"
            d["effective_level"] = dcsvc.effective_level(lv)
            d["level_source"] = src
            col_dicts.append(d)

        return {
            "total_tables": result.total_tables,
            "scanned_tables": result.scanned_tables,
            "sensitive_columns": col_dicts,
            "summary": _build_summary(result.sensitive_columns),
            "classifications_synced": sync["created"],
            "classifications_existing": sync["skipped"],
            "level_summary": _build_level_summary(rows),
            "scanned_at": datetime.now().isoformat(),
        }

    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"扫描失败: {e}")


@router.post("/generate-rules")
async def generate_masking_rules(
    req: GenerateRulesRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    将扫描发现的敏感字段一键生成脱敏规则（需要登录认证）
    """
    from models.masking_rule import MaskingRule

    created_rules = []
    skipped_rules = []

    for col in req.columns:
        # 检查是否已存在相同规则
        existing = await MaskingService.get_rule_by_column(
            db,
            col.get("db_instance_id") or 0,
            col.get("database") or col.get("table_schema", ""),
            col["table_name"],
            col["column_name"],
        )
        if existing:
            skipped_rules.append(f"{col['table_name']}.{col['column_name']}")
            continue

        # 构建规则
        from services.sensitive_data_discovery import SensitiveColumn as SC
        sc = SC(
            table_schema=col.get("database") or col.get("table_schema", ""),
            table_name=col["table_name"],
            column_name=col["column_name"],
            data_type=col.get("data_type", "varchar"),
            sensitive_type=col.get("sensitive_type", "unknown"),
            confidence="high",
            sample_values=[],
        )
        rule_dict = SensitiveDataDiscoveryService.build_masking_rule(sc)

        # 保存到数据库（字段名与 MaskingRule 模型对齐）
        rule = MaskingRule(
            name=rule_dict["rule_name"],
            instance_id=col.get("db_instance_id") or 0,
            database_name=rule_dict["database_name"],
            table_name=rule_dict["table_name"],
            column_name=rule_dict["column_name"],
            mask_type=rule_dict["mask_type"],
            custom_pattern=rule_dict.get("custom_pattern"),
            custom_replacement=rule_dict.get("custom_replacement"),
            enabled=1,
            created_at=datetime.now(),
        )
        db.add(rule)
        created_rules.append(f"{rule.table_name}.{rule.column_name}")

    await db.commit()

    return {
        "created_count": len(created_rules),
        "skipped_count": len(skipped_rules),
        "created": created_rules,
        "skipped": skipped_rules,
    }


# ── 分类分级（issue #15）─────────────────────────────────────────────────────

@router.get("/templates")
async def list_classification_templates(
    current_user: User = Depends(get_current_user),
):
    """分级模板：每个级别的查询/导出/脱敏/审批要求与未分级保守策略。"""
    return {
        "levels": dcsvc.template_list(),
        "unclassified_level": dcsvc.UNCLASSIFIED_LEVEL,
        "default_level_by_type": dcsvc.DEFAULT_LEVEL_BY_TYPE,
        "default_unknown_type_level": dcsvc.DEFAULT_UNKNOWN_TYPE_LEVEL,
        "policy": "L3+ 导出必须脱敏；L4 禁止直接查询（含 SELECT * 命中含 L4 列的表）",
    }


@router.get("/classifications")
async def list_classifications(
    instance_id: int,
    database: Optional[str] = None,
    level: Optional[str] = None,
    table_name: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """查询某实例的分类分级元数据。"""
    await _load_instance(db, current_user, instance_id)
    rows = await dcsvc.list_classifications(
        db, instance_id, database=database, level=level, table_name=table_name)
    summary: Dict[str, int] = {}
    for r in rows:
        lv = dcsvc.normalize_level(r.level) or "未分级"
        summary[lv] = summary.get(lv, 0) + 1
    return {
        "total": len(rows),
        "items": [dcsvc._row_dict(r) for r in rows],
        "level_summary": summary,
        "unclassified_level": dcsvc.UNCLASSIFIED_LEVEL,
    }


@router.put("/classifications")
async def set_classification(
    body: ClassificationSetRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """人工调整/新建某列的分级（需管理员或实例创建者；写审计留痕）。"""
    await _load_instance(db, current_user, body.instance_id, require_manage=True)
    if body.level is not None and dcsvc.normalize_level(body.level) is None:
        raise HTTPException(status_code=400, detail="level 仅支持 L1 / L2 / L3 / L4（或留空表示未分级）")
    res = await dcsvc.set_level(
        db, instance_id=body.instance_id, database=body.database,
        table_name=body.table_name, column_name=body.column_name,
        level=body.level, user_id=current_user.id, username=current_user.username,
        reason=body.reason, sensitive_type=body.sensitive_type,
    )
    await db.commit()
    return res


@router.post("/validate-template")
async def validate_classification_template(
    body: ClassificationValidateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """按分级模板校验脱敏规则覆盖：L3+（含未分级）列必须有启用规则。"""
    await _load_instance(db, current_user, body.instance_id)
    return await dcsvc.validate_template(db, body.instance_id, body.database)


@router.post("/generate-rules-by-level")
async def generate_rules_by_level(
    body: GenerateByLevelRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """按分级模板为达到级别的列批量生成脱敏规则（已存在则跳过）。"""
    await _load_instance(db, current_user, body.instance_id, require_manage=True)
    if dcsvc.normalize_level(body.min_level) is None:
        raise HTTPException(status_code=400, detail="min_level 仅支持 L1 / L2 / L3 / L4")
    res = await dcsvc.generate_rules_by_level(
        db, instance_id=body.instance_id, database=body.database,
        user_id=current_user.id, min_level=body.min_level)
    await db.commit()
    return res


# ── 辅助函数 ─────────────────────────────────────────────────────────────────

def _build_level_summary(rows) -> Dict[str, int]:
    summary: Dict[str, int] = {}
    for r in rows:
        lv = dcsvc.normalize_level(r.level) or "未分级"
        summary[lv] = summary.get(lv, 0) + 1
    return summary



async def _mark_existing_rules(db, instance_id: int, columns: List[SensitiveColumn]):
    """回填「这一列是否已被脱敏规则覆盖」。

    口径放在 `MaskingService.mark_existing_rules` 里，与真实查询时的脱敏判定同源；
    端点只负责调用，避免两处各写一份实例/库/表/列的匹配条件而慢慢走偏。
    """
    await MaskingService.mark_existing_rules(db, instance_id, columns)


def _col_to_dict(col: SensitiveColumn) -> dict:
    return {
        "table_schema": col.table_schema,
        "table_name": col.table_name,
        "column_name": col.column_name,
        "data_type": col.data_type,
        "sensitive_type": col.sensitive_type,
        "confidence": col.confidence,
        "sample_values": col.sample_values,
        "has_rule": col.has_rule,
    }


def _build_summary(columns: List[SensitiveColumn]) -> dict:
    """构建汇总统计"""
    summary: Dict[str, int] = {}
    for col in columns:
        summary[col.sensitive_type] = summary.get(col.sensitive_type, 0) + 1
    return summary
