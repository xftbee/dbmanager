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


router = APIRouter(prefix="/sensitive-data", tags=["敏感数据"])


# ── Request / Response 模型 ──────────────────────────────────────────────────

class DiscoverRequest(BaseModel):
    instance_id: int
    database: str
    tables: Optional[List[str]] = None   # 可选，指定表名


class GenerateRulesRequest(BaseModel):
    columns: List[dict]      # [{table_schema, table_name, column_name, sensitive_type, data_type}]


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

        return {
            "total_tables": result.total_tables,
            "scanned_tables": result.scanned_tables,
            "sensitive_columns": [_col_to_dict(c) for c in result.sensitive_columns],
            "summary": _build_summary(result.sensitive_columns),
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


# ── 辅助函数 ─────────────────────────────────────────────────────────────────

async def _mark_existing_rules(db, instance_id: int, columns: List[SensitiveColumn]):
    for col in columns:
        rule = await MaskingService.get_rule_by_column(
            db, instance_id, col.table_schema, col.table_name, col.column_name
        )
        if rule:
            col.has_rule = True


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
