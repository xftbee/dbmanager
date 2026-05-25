import re
from typing import List, Optional, Any, Dict
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from models.masking_rule import MaskingRule
from schemas.masking import MaskingRuleCreate, MaskingRuleUpdate


# ── 脱敏函数 ──────────────────────────────────────────────────

def mask_phone(value: str) -> str:
    """手机号：138****5678"""
    if not value or len(value) < 7:
        return value
    return value[:3] + "****" + value[-4:]


def mask_email(value: str) -> str:
    """邮箱：a***@example.com"""
    if not value or "@" not in value:
        return value
    local, domain = value.split("@", 1)
    if len(local) <= 1:
        return "*@" + domain
    return local[0] + "***@" + domain


def mask_idcard(value: str) -> str:
    """身份证：110101********1234"""
    if not value or len(value) < 8:
        return value
    return value[:6] + "********" + value[-4:]


def mask_bankcard(value: str) -> str:
    """银行卡：**** **** **** 1234"""
    if not value or len(value) < 4:
        return value
    clean = value.replace(" ", "").replace("-", "")
    return "**** **** **** " + clean[-4:]


def mask_name(value: str) -> str:
    """姓名：张*"""
    if not value:
        return value
    if len(value) == 1:
        return "*"
    return value[0] + "*" * (len(value) - 1)


def mask_custom(value: str, pattern: str, replacement: str) -> str:
    """自定义正则脱敏"""
    try:
        # P1 修复：防止 ReDoS 攻击 — 限制正则复杂度
        # 禁止嵌套量词和回溯密集模式
        dangerous_patterns = [
            r'(\\.\*){2,}',     # 嵌套 .* 
            r'(\\.\+){2,}',     # 嵌套 .+
            r'\(\.\*\)\{',       # (.*){n} 模式
        ]
        for dp in dangerous_patterns:
            if re.search(dp, pattern):
                return f"[脱敏规则过于复杂，已跳过]"
        # 设置超时保护（简化版：限制匹配长度）
        if len(value) > 10000:
            value = value[:10000]
        return re.sub(pattern, replacement, value, flags=0)
    except re.error:
        return value  # 正则语法错误，返回原文
    except Exception:
        return value


MASK_FUNCTIONS = {
    "PHONE": mask_phone,
    "EMAIL": mask_email,
    "IDCARD": mask_idcard,
    "BANKCARD": mask_bankcard,
    "NAME": mask_name,
}


def apply_mask(value: str, rule: MaskingRule) -> str:
    """根据规则对值进行脱敏"""
    if value is None:
        return value
    str_value = str(value)
    if rule.mask_type == "CUSTOM":
        return mask_custom(str_value, rule.custom_pattern or "", rule.custom_replacement or "***")
    func = MASK_FUNCTIONS.get(rule.mask_type)
    if func:
        return func(str_value)
    return str_value


# ── 服务类 ──────────────────────────────────────────────────

class MaskingService:

    @staticmethod
    async def get_rules(
        db: AsyncSession,
        instance_id: Optional[int] = None,
    ) -> List[MaskingRule]:
        q = select(MaskingRule).where(MaskingRule.enabled == 1)
        if instance_id is not None:
            q = q.where(
                (MaskingRule.instance_id == instance_id) |
                (MaskingRule.instance_id == None)
            )
        result = await db.execute(q)
        return result.scalars().all()

    @staticmethod
    async def get_all_rules(db: AsyncSession) -> List[MaskingRule]:
        result = await db.execute(select(MaskingRule).order_by(MaskingRule.id))
        return result.scalars().all()

    @staticmethod
    async def create_rule(
        db: AsyncSession,
        body: MaskingRuleCreate,
        created_by: int,
    ) -> MaskingRule:
        rule = MaskingRule(**body.model_dump(), created_by=created_by)
        db.add(rule)
        await db.flush()
        return rule

    @staticmethod
    async def update_rule(
        db: AsyncSession,
        rule_id: int,
        body: MaskingRuleUpdate,
    ) -> Optional[MaskingRule]:
        result = await db.execute(select(MaskingRule).where(MaskingRule.id == rule_id))
        rule = result.scalar_one_or_none()
        if not rule:
            return None
        for k, v in body.model_dump(exclude_none=True).items():
            setattr(rule, k, v)
        await db.flush()
        return rule

    @staticmethod
    async def delete_rule(db: AsyncSession, rule_id: int) -> bool:
        result = await db.execute(select(MaskingRule).where(MaskingRule.id == rule_id))
        rule = result.scalar_one_or_none()
        if not rule:
            return False
        await db.delete(rule)
        await db.flush()
        return True

    @staticmethod
    async def get_rule_by_column(
        db: AsyncSession,
        instance_id: int,
        database: str,
        table_name: str,
        column_name: str,
    ) -> Optional[MaskingRule]:
        """根据实例+库+表+列查找已有的脱敏规则"""
        result = await db.execute(
            select(MaskingRule).where(
                MaskingRule.instance_id == instance_id,
                MaskingRule.database == database,
                MaskingRule.table_name == table_name,
                MaskingRule.column_name == column_name,
            )
        )
        return result.scalar_one_or_none()

    @staticmethod
    def apply_masking_to_result(
        query_result: Dict[str, Any],
        rules: List[MaskingRule],
        table_name: Optional[str] = None,
        user_role: str = "user",
    ) -> Dict[str, Any]:
        """对查询结果应用脱敏规则
        
        Args:
            query_result: 查询结果 {"columns": [...], "rows": [[...]]}
            rules: 脱敏规则列表
            table_name: 当前查询的表名（可选，用于精确匹配）
            user_role: 当前用户角色（admin 可看明文）
        """
        if not rules or not query_result.get("columns"):
            return query_result

        columns = query_result.get("columns", [])
        rows = query_result.get("rows", [])

        # 构建列名 → 规则的映射
        col_rule_map: Dict[str, MaskingRule] = {}
        for rule in rules:
            col_lower = rule.column_name.lower()
            # 精确表匹配优先；若无 table_name 则全量匹配
            if table_name and rule.table_name.lower() != table_name.lower():
                continue
            # 检查当前用户是否允许查看明文
            allowed_roles = [r.strip() for r in (rule.plaintext_roles or "admin").split(",")]
            if user_role in allowed_roles:
                continue  # 该角色可看明文，不脱敏
            col_rule_map[col_lower] = rule

        if not col_rule_map:
            return query_result

        # 找到需要脱敏的列索引
        col_indices: List[tuple] = []
        for idx, col in enumerate(columns):
            rule = col_rule_map.get(col.lower())
            if rule:
                col_indices.append((idx, rule))

        if not col_indices:
            return query_result

        # 对行数据应用脱敏
        masked_rows = []
        for row in rows:
            row_list = list(row)
            for idx, rule in col_indices:
                if idx < len(row_list) and row_list[idx] is not None:
                    row_list[idx] = apply_mask(str(row_list[idx]), rule)
            masked_rows.append(row_list)

        return {**query_result, "rows": masked_rows, "masked_columns": [c[1].column_name for c in col_indices]}
