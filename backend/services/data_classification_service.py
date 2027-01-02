"""敏感数据分类分级与分级模板（issue #15）。

分级口径
--------
    L1 公开     —— 无脱敏要求
    L2 内部     —— 无脱敏要求
    L3 敏感     —— 查询可用；**导出必须脱敏**（无脱敏规则则禁止导出）
    L4 极敏感   —— **禁止直接查询**（含 SELECT * 命中含 L4 列的表）；导出必须脱敏

未分级列
--------
`level` 为空或非法值 = 未分级。保守策略：**按 L3 处理**，绝不按 L1 公开放行。
在脱敏规则校验 / 导出校验里，一张表只要已经出现在分级元数据中（被扫描或人工
配置过），它上面没有分级记录的列也一并按 L3 看待；从未出现在分级元数据里的
表不套用（否则存量库的所有导出都会被拦，属于上线即瘫痪）。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.data_classification import DataClassification
from models.masking_rule import MaskingRule
from services.audit_service import AuditService
from services.masking_service import MaskingService

LEVELS: Tuple[str, ...] = ("L1", "L2", "L3", "L4")
LEVEL_NAMES: Dict[str, str] = {
    "L1": "公开", "L2": "内部", "L3": "敏感", "L4": "极敏感",
}
#: 未分级 / 非法级别一律按 L3 保守处理
UNCLASSIFIED_LEVEL = "L3"

#: 分级模板：每个级别对应的查询 / 导出 / 脱敏 / 审批要求
TEMPLATES: Dict[str, Dict[str, Any]] = {
    "L1": {
        "level": "L1", "name": "公开",
        "allow_query": True, "mask_export": False, "mask_query": False,
        "require_approval_export": False,
        "summary": "公开数据，查询与导出不强制脱敏",
    },
    "L2": {
        "level": "L2", "name": "内部",
        "allow_query": True, "mask_export": False, "mask_query": False,
        "require_approval_export": False,
        "summary": "内部数据，查询与导出不强制脱敏",
    },
    "L3": {
        "level": "L3", "name": "敏感",
        "allow_query": True, "mask_export": True, "mask_query": False,
        "require_approval_export": False,
        "summary": "敏感数据：可查询，导出必须脱敏（需存在有效脱敏规则）",
    },
    "L4": {
        "level": "L4", "name": "极敏感",
        "allow_query": False, "mask_export": True, "mask_query": True,
        "require_approval_export": True,
        "summary": "极敏感数据：禁止直接查询；导出必须脱敏且需审批",
    },
}

#: 敏感类型 → 默认级别（扫描发现时的初始分级；人工可覆盖）
DEFAULT_LEVEL_BY_TYPE: Dict[str, str] = {
    "密码": "L4", "CVV": "L4", "身份证": "L4", "银行卡": "L4", "社保号": "L4",
    "护照": "L4", "驾驶证": "L4",
    "手机号": "L3", "邮箱": "L3", "姓名": "L3", "地址": "L3", "出生日期": "L3",
    "薪资": "L3", "婚姻状况": "L3", "IP地址": "L2",
    "交易流水号": "L2",
}
DEFAULT_UNKNOWN_TYPE_LEVEL = "L3"


def normalize_level(level: Optional[str]) -> Optional[str]:
    """规范化级别：合法值原样返回（大写），其余返回 None（未分级）。"""
    if level is None:
        return None
    v = str(level).strip().upper()
    return v if v in LEVELS else None


def effective_level(level: Optional[str]) -> str:
    """未分级按保守策略返回 L3。"""
    return normalize_level(level) or UNCLASSIFIED_LEVEL


def template_for(level: Optional[str]) -> Dict[str, Any]:
    lvl = normalize_level(level)
    if lvl is None:
        # 未分级：保守取最高要求里「可查询但导出必须脱敏」的 L3 模板
        return dict(TEMPLATES[UNCLASSIFIED_LEVEL], level=None, name="未分级", unclassified=True)
    return dict(TEMPLATES[lvl])


def default_level_for_type(sensitive_type: Optional[str]) -> str:
    return DEFAULT_LEVEL_BY_TYPE.get((sensitive_type or "").strip(),
                                     DEFAULT_UNKNOWN_TYPE_LEVEL)


def template_list() -> List[Dict[str, Any]]:
    out = [dict(TEMPLATES[lv]) for lv in LEVELS]
    out.append(dict(TEMPLATES[UNCLASSIFIED_LEVEL], level=None, name="未分级",
                    unclassified=True, summary="未分级列按 L3 保守处理（导出必须脱敏）"))
    return out


def mask_required(level: Optional[str]) -> bool:
    return effective_level(level) in ("L3", "L4")


def query_denied(level: Optional[str]) -> bool:
    return normalize_level(level) == "L4"


# ── 分级元数据读写 ──────────────────────────────────────────────────────
async def _find_row(db: AsyncSession, instance_id: int, database: str,
                    table_name: str, column_name: str) -> Optional[DataClassification]:
    return (await db.execute(
        select(DataClassification).where(
            DataClassification.instance_id == int(instance_id),
            DataClassification.database_name == (database or ""),
            DataClassification.table_name == table_name,
            DataClassification.column_name == column_name,
        ).limit(1)
    )).scalar_one_or_none()


def _row_dict(r: DataClassification) -> Dict[str, Any]:
    lvl = normalize_level(r.level)
    tpl = template_for(lvl)
    return {
        "id": r.id,
        "instance_id": r.instance_id,
        "database": r.database_name,
        "table_name": r.table_name,
        "column_name": r.column_name,
        "sensitive_type": r.sensitive_type,
        "level": lvl,
        "level_name": LEVEL_NAMES.get(lvl) if lvl else "未分级",
        "effective_level": effective_level(lvl),
        "source": r.source,
        "reason": r.reason,
        "mask_required": mask_required(lvl),
        "query_denied": query_denied(lvl),
        "template_summary": tpl.get("summary"),
        "updated_by": r.updated_by,
        "updated_at": r.updated_at.isoformat() if r.updated_at else None,
    }


async def list_classifications(db: AsyncSession, instance_id: int,
                               database: Optional[str] = None,
                               level: Optional[str] = None,
                               table_name: Optional[str] = None) -> List[DataClassification]:
    q = select(DataClassification).where(DataClassification.instance_id == int(instance_id))
    if database:
        q = q.where(DataClassification.database_name == database)
    if table_name:
        q = q.where(DataClassification.table_name == table_name)
    if level:
        lv = normalize_level(level)
        if lv:
            q = q.where(DataClassification.level == lv)
        elif level.lower() in ("unclassified", "none", "未分级"):
            q = q.where((DataClassification.level.is_(None)) | (~DataClassification.level.in_(LEVELS)))
    q = q.order_by(DataClassification.table_name, DataClassification.column_name)
    return list((await db.execute(q)).scalars().all())


async def sync_from_scan(db: AsyncSession, instance_id: int, database: str,
                         columns: Iterable[Any], user_id: Optional[int] = None) -> Dict[str, int]:
    """扫描结果落入分级元数据；不覆盖已有记录（尤其人工调整过的）。

    `columns` 要求 duck-typed：table_name / column_name / sensitive_type。
    """
    created = 0
    skipped = 0
    existing = (await db.execute(
        select(DataClassification).where(
            DataClassification.instance_id == int(instance_id),
            DataClassification.database_name == (database or ""),
        )
    )).scalars().all()
    seen = {(r.table_name.lower(), r.column_name.lower()) for r in existing}
    for col in columns:
        key = (str(col.table_name).lower(), str(col.column_name).lower())
        if key in seen:
            skipped += 1
            continue
        seen.add(key)
        db.add(DataClassification(
            instance_id=int(instance_id),
            database_name=database or "",
            table_name=col.table_name,
            column_name=col.column_name,
            sensitive_type=getattr(col, "sensitive_type", None),
            level=default_level_for_type(getattr(col, "sensitive_type", None)),
            source="scan",
            updated_by=user_id,
        ))
        created += 1
    if created:
        await db.flush()
    return {"created": created, "skipped": skipped}


async def set_level(db: AsyncSession, *, instance_id: int, database: str,
                    table_name: str, column_name: str, level: Optional[str],
                    user_id: int, username: str, reason: Optional[str] = None,
                    sensitive_type: Optional[str] = None) -> Dict[str, Any]:
    """人工调整/新建分级记录并写审计（含旧级别 → 新级别、原因）。"""
    lv = normalize_level(level)
    row = await _find_row(db, instance_id, database, table_name, column_name)
    old_level = None
    created = False
    if row is None:
        row = DataClassification(
            instance_id=int(instance_id), database_name=database or "",
            table_name=table_name, column_name=column_name,
            sensitive_type=sensitive_type, level=lv, source="manual",
            reason=reason, updated_by=user_id,
        )
        db.add(row)
        created = True
        old_level = "未分级"
    else:
        old_level = normalize_level(row.level) or "未分级"
        row.level = lv
        row.source = "manual"
        row.reason = reason
        row.updated_by = user_id
        if sensitive_type:
            row.sensitive_type = sensitive_type
    await db.flush()
    await db.refresh(row)

    await AuditService.log_action(
        db=db, user_id=user_id, username=username,
        action_type="data_classification", status="success",
        database_name=database, detail=(
            f"分级调整 {table_name}.{column_name}：{old_level} → {lv or '未分级'}"
            f"（原因：{(reason or '未填写')[:120]}）"[:900]),
    )
    out = _row_dict(row)
    out["old_level"] = old_level
    out["created"] = created
    return out


# ── 分级模板校验 / 规则生成 ─────────────────────────────────────────────
async def _enabled_rules(db: AsyncSession, instance_id: int) -> List[MaskingRule]:
    return await MaskingService.get_rules(db, instance_id)


def _rule_covers(rules: List[MaskingRule], table: str, column: str) -> Optional[MaskingRule]:
    tl, cl = table.lower(), column.lower()
    for r in rules:
        if (r.table_name or "").lower() == tl and (r.column_name or "").lower() == cl:
            return r
    return None


async def validate_template(db: AsyncSession, instance_id: int,
                            database: str) -> Dict[str, Any]:
    """按分级模板校验脱敏规则覆盖：L3+（含未分级）必须有启用的脱敏规则。"""
    rows = await list_classifications(db, instance_id, database)
    rules = await _enabled_rules(db, instance_id)
    required = 0
    covered = 0
    gaps: List[Dict[str, Any]] = []
    for r in rows:
        lvl = normalize_level(r.level)
        if not mask_required(lvl):
            continue
        required += 1
        if _rule_covers(rules, r.table_name, r.column_name):
            covered += 1
            continue
        gaps.append({
            "table_name": r.table_name,
            "column_name": r.column_name,
            "level": lvl,
            "effective_level": effective_level(lvl),
            "sensitive_type": r.sensitive_type,
            "reason": ("未分级，按 L3 保守处理" if lvl is None else f"{lvl} 要求导出脱敏"),
        })
    return {
        "instance_id": int(instance_id),
        "database": database,
        "total_classified": len(rows),
        "required_mask": required,
        "covered": covered,
        "gaps": gaps,
        "passed": not gaps,
        "unclassified_policy": UNCLASSIFIED_LEVEL,
        "template": "L3+ 导出必须脱敏；L4 禁止直接查询",
    }


async def generate_rules_by_level(db: AsyncSession, *, instance_id: int,
                                  database: str, user_id: Optional[int] = None,
                                  min_level: str = "L3") -> Dict[str, Any]:
    """按分级模板为 L3+（含未分级）列生成脱敏规则（已存在则跳过）。"""
    from services.sensitive_data_discovery import SensitiveColumn, SensitiveDataDiscoveryService

    threshold = LEVELS.index(normalize_level(min_level) or "L3")
    rows = await list_classifications(db, instance_id, database)
    rules = await _enabled_rules(db, instance_id)
    covered = {((r.table_name or "").lower(), (r.column_name or "").lower())
               for r in rules}
    created: List[str] = []
    skipped: List[str] = []
    for r in rows:
        lvl = effective_level(r.level)
        if LEVELS.index(lvl) < threshold:
            continue
        key = (r.table_name.lower(), r.column_name.lower())
        if key in covered:
            skipped.append(f"{r.table_name}.{r.column_name}")
            continue
        covered.add(key)
        sc = SensitiveColumn(
            table_schema=database,
            table_name=r.table_name,
            column_name=r.column_name,
            data_type="varchar",
            sensitive_type=r.sensitive_type or "未分类",
            confidence="high",
            sample_values=[],
        )
        d = SensitiveDataDiscoveryService.build_masking_rule(sc)
        # CUSTOM 且无 pattern 时脱敏会变成"规则存在但不打码"，补一个兜底模式
        if d["mask_type"] == "CUSTOM" and not d.get("custom_pattern"):
            d["custom_pattern"] = r".+"
            d["custom_replacement"] = "[敏感]"
        db.add(MaskingRule(
            name=d["rule_name"],
            instance_id=int(instance_id),
            database_name=database,
            table_name=r.table_name,
            column_name=r.column_name,
            mask_type=d["mask_type"],
            custom_pattern=d.get("custom_pattern"),
            custom_replacement=d.get("custom_replacement"),
            enabled=1,
            created_by=user_id,
        ))
        created.append(f"{r.table_name}.{r.column_name}")
    await db.flush()
    return {
        "created_count": len(created),
        "skipped_count": len(skipped),
        "created": created,
        "skipped": skipped,
        "min_level": normalize_level(min_level) or "L3",
    }
