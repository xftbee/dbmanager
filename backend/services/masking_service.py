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
        """按「实例 + 库 + 表 + 列」精确查找已存在的那一条规则。

        用途是**去重**（生成规则前判断「同一条规则是不是已经建过」），所以作用域
        要求完全一致；「这一列在查询时到底会不会被脱敏」是另一个问题，见
        `is_column_masked`，两者不能互相替代。

        列名是 `database_name`：早先这里写成 `MaskingRule.database`，模型上并不存在
        该属性，任何调用都会抛 AttributeError —— 而调用方在 try 里吞掉后只表现为
        「扫描失败」，看起来像采集问题，实际是这几行代码从未成功执行过。
        """
        result = await db.execute(
            select(MaskingRule).where(
                MaskingRule.instance_id == instance_id,
                MaskingRule.database_name == database,
                MaskingRule.table_name == table_name,
                MaskingRule.column_name == column_name,
            )
        )
        # 表上没有唯一约束，历史数据可能重复；用 first() 而不是
        # scalar_one_or_none()，否则一旦有重复就抛 MultipleResultsFound，
        # 把「已经存在规则」变成「请求失败」。
        return result.scalars().first()

    @staticmethod
    async def mark_existing_rules(
        db: AsyncSession,
        instance_id: int,
        columns: List[Any],
    ) -> int:
        """给扫描结果里的敏感列回填 `has_rule`，返回被覆盖的列数。

        判定必须与真实查询时的脱敏口径一致（`get_rules` + `apply_masking_to_result`），
        否则扫描报告会与用户实际看到的明文/密文对不上。三处刻意的取舍：

        1. **全局规则也算覆盖**：`instance_id IS NULL` 的规则对所有实例生效，
           直接复用 `get_rules` 即可，不必自己拼一遍实例条件；
        2. **不看库名**：运行时只按「表名 + 列名」匹配，数据库名根本不参与。
           这里若按库过滤，会出现「报告说没规则、查询却已脱敏」的自相矛盾，
           反过来也会把已覆盖的列报成裸奔 —— 后者会让人去建重复规则；
        3. **一次查库、内存匹配**：扫描一库动辄几十上百个敏感列，逐列发 SQL
           在宽表上会明显拖慢扫描；顺带也避免大小写问题（运行时用 lower() 比较）。

        `columns` 是 duck-typed 的：只要求有 `table_name` / `column_name` / `has_rule`
        三个属性，不 import 扫描模块的 dataclass，避免两个服务互相依赖。
        """
        if not columns:
            return 0
        rules = await MaskingService.get_rules(db, instance_id)
        if not rules:
            return 0
        covered = {
            ((r.table_name or "").lower(), (r.column_name or "").lower())
            for r in rules
        }
        hit = 0
        for col in columns:
            key = ((col.table_name or "").lower(), (col.column_name or "").lower())
            if key in covered:
                col.has_rule = True
                hit += 1
            else:
                col.has_rule = False
        return hit

    @staticmethod
    def masking_plan(
        rules: List[MaskingRule],
        columns: List[str],
        table_name: Optional[str] = None,
        user_role: str = "user",
        tables: Optional[Any] = None,
    ) -> Dict[int, MaskingRule]:
        """算出「这次结果里哪几个列位要被哪条规则脱敏」。

        单独抽出来是因为**计划要先算、再执行、再核对**：只执行不核对时，
        行比列短、列名大小写不一致这类问题会表现为「静默没脱敏」，
        而调用方看到的是「已应用脱敏规则」，比不脱敏更危险。

        `tables` 给定时只对命中表生效；规则没写表名（历史数据）一律生效。
        没有 `tables` 就只能按列名全局匹配 —— 那是过度脱敏，不是漏脱敏。
        """
        if not rules or not columns:
            return {}

        scope_tables = {str(t).lower() for t in tables} if tables else None
        by_col: Dict[str, MaskingRule] = {}
        for rule in rules:
            col_lower = (rule.column_name or "").lower()
            if not col_lower:
                continue
            if table_name:
                if (rule.table_name or "").lower() != table_name.lower():
                    continue
            elif scope_tables is not None and rule.table_name:
                if rule.table_name.lower() not in scope_tables:
                    continue      # 规则约束的是别的表，同名列不该被牵连
            allowed_roles = [
                r.strip() for r in (rule.plaintext_roles or "admin").split(",")
            ]
            if user_role in allowed_roles:
                continue          # 该角色可看明文，不脱敏
            # 同名列被多条规则覆盖时取第一条：脱敏结果本身安全，
            # 但反复覆盖会让「这列为什么变成这样」说不清。
            by_col.setdefault(col_lower, rule)

        plan: Dict[int, MaskingRule] = {}
        for idx, col in enumerate(columns):
            rule = by_col.get(str(col).lower())
            if rule is not None:
                plan[idx] = rule
        return plan

    @staticmethod
    def apply_plan(query_result: Dict[str, Any], plan: Dict[int, MaskingRule]) -> Dict[str, Any]:
        """按计划改写行数据。行比列短直接报错 —— 宁可整次失败，不可静默漏脱敏。"""
        if not plan:
            return query_result

        columns = query_result.get("columns") or []
        rows = query_result.get("rows") or []
        need = max(plan) + 1
        masked_rows = []
        for row in rows:
            if len(row) < need:
                raise ValueError(
                    f"结果行长度 {len(row)} 小于待脱敏列位 {need}"
                    f"（列数 {len(columns)}），无法保证脱敏覆盖"
                )
            row_list = list(row)
            for idx, rule in plan.items():
                if row_list[idx] is not None:
                    row_list[idx] = apply_mask(str(row_list[idx]), rule)
            masked_rows.append(row_list)

        return {
            **query_result,
            "rows": masked_rows,
            "masked_columns": [columns[i] for i in sorted(plan)],
        }

    @staticmethod
    def apply_masking_to_result(
        query_result: Dict[str, Any],
        rules: List[MaskingRule],
        table_name: Optional[str] = None,
        user_role: str = "user",
        tables: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """对查询结果应用脱敏规则

        Args:
            query_result: 查询结果 {"columns": [...], "rows": [[...]]}
            rules: 脱敏规则列表
            table_name: 当前查询的表名（精确单表时用）
            user_role: 当前用户角色（admin 可看明文）
            tables: 本次语句涉及的表集合（统一策略传入）
        """
        if not rules or not query_result.get("columns"):
            return query_result
        plan = MaskingService.masking_plan(
            rules, query_result.get("columns") or [],
            table_name=table_name, user_role=user_role, tables=tables,
        )
        return MaskingService.apply_plan(query_result, plan)
