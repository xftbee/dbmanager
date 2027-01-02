"""统一数据访问策略（Data Access Policy）。

在此之前，「这个人能看到什么」散在三个地方回答：

    1. `PermissionService.check_user_access`   —— 有没有这个库的访问权
    2. `get_effective_scope`                   —— 能碰哪些表、哪些列
    3. `get_effective_row_filters`             —— 同一张表里能碰哪些行
    4. `MaskingService.apply_masking_to_result` —— 哪些列要打码

四者各自查库、各自判定，于是出现了两个具体问题：

* **口径会分叉**：脱敏按列名全局匹配，`users.phone` 的规则会把
  `orders.phone` 一起改掉；而列级授权又可能压根没给 `phone` 这一列。
  同一次请求里，两套规则互相不知道对方存在。
* **说不清**：「财务小王在这台库上到底能看到什么」没有一个地方能答，
  要么翻三张表，要么去读代码。

本模块把四件事收进一个对象，且**一次查库**（原来每条 SQL 要发 3 次
`user_instance_access` 查询）。对象是只读快照：`resolve()` 之后不再查库，
判定纯内存完成，因此同一次请求里的多处判定必然一致。

三条不变量：

1. **并集不是交集**：多条授权叠加时权限变大。范围取并集、行过滤之间是 OR。
   把它们 AND 起来会让「多申请一次」反而少看数据。
2. **脱敏在列判定之后**：先证明这一列被授权，再决定要不要打码。
   顺序反了的话，「脱敏」会掩盖越权 —— 用户看不到明文，但查询成功了。
3. **失败闭合**：脱敏规则存在却没能生效时必须整次失败（`MaskingUnavailable`），
   不能降级成「返回明文」。原实现是 `except Exception: pass`，等于
   「脱敏出错就把明文给出去」，而调用方看起来一切正常。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.permission import UserInstanceAccess
from services import sql_scope
from services.masking_service import MaskingService

#: 能执行写操作的类型。`admin` 早在界面上可选（「管理」），
#: 但旧的 `check_user_write_access` 只认 `write`，于是选了「管理」的用户
#: 反而写不了 —— 这里一并统一，避免同一个字段在不同路径上解释不同。
WRITE_TYPES = frozenset({"write", "admin"})

LEVEL_ADMIN = "admin"
LEVEL_GRANTED = "granted"
LEVEL_NONE = "none"


class AccessDenied(Exception):
    """没有访问权 / 只有读权限。携带前端可分派的 code。"""

    def __init__(self, reason: str, code: str = "NO_ACCESS",
                 tables: Optional[Iterable[str]] = None):
        super().__init__(reason)
        self.reason = reason
        self.code = code
        self.tables = sorted(tables or [])


class MaskingUnavailable(RuntimeError):
    """脱敏没能生效。必须让整次请求失败，不能降级成明文。"""


class SensitiveExportBlocked(RuntimeError):
    """L3+ 敏感列在当前脱敏结果下仍是明文，导出被拒绝（issue #15）。"""


# ── 持久化字段的解析 ────────────────────────────────────────────


def parse_scope(raw: object) -> Optional[Dict[str, object]]:
    """解析库里存的 `table_scope`。`None` = 库级授权（全表全列）。

    存坏了返回 `{}`（一张表都不给）而不是 `None`（全放行）：
    数据损坏时权限必须往紧了收，否则一个乱码字段就等于超级权限。
    """
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        val = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if val is None:
        return None
    return val if isinstance(val, dict) else {}


def parse_row_filter(raw: object) -> Optional[Dict[str, str]]:
    """解析库里存的 `row_filter`。

    失败方向与 `parse_scope` **相反**：scope 坏 → `{}`（表越少越安全），
    行过滤坏 → 抛 `RowFilterError`。返回 `{}` 等于「不过滤」，
    一个乱码字段就把行限制放开了，这里宁可挡住整次查询。
    """
    if raw is None:
        return None
    if isinstance(raw, dict):
        return sql_scope.normalize_row_filter(raw)
    try:
        val = json.loads(raw)
    except (TypeError, ValueError):
        raise sql_scope.RowFilterError(
            "行过滤配置不是合法 JSON，权限已失效，请联系管理员"
        )
    return sql_scope.normalize_row_filter(val)


# ── 单条授权 ───────────────────────────────────────────────────


@dataclass
class Grant:
    """一条 `user_instance_access` 的解析结果（已 json 解码）。"""

    databases: Set[str]
    permission_type: str
    scope: Optional[Dict[str, object]]
    row_filter: Optional[Dict[str, str]]

    @property
    def writable(self) -> bool:
        return str(self.permission_type or "read").lower() in WRITE_TYPES

    def covers_table(self, table: str) -> bool:
        """这条授权是否覆盖该表（库级授权视为覆盖一切）。"""
        if self.scope is None or "*" in self.scope:
            return True
        return table in self.scope


# ── 策略对象 ───────────────────────────────────────────────────


@dataclass
class DataAccessPolicy:
    """某个用户在某实例某库上的**只读**访问策略快照。"""

    user_id: int
    username: str
    role: str
    instance_id: int
    database: Optional[str]
    level: str
    grants: List[Grant] = field(default_factory=list)
    mask_rules: List[Any] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    #: (表小写, 列小写) → level（None/非法 = 未分级，按 L3 保守处理）
    classifications: Dict[tuple, Any] = field(default_factory=dict)
    #: 已纳入分级管理的表（出现过分级元数据的表小写名）
    classified_tables: Set[str] = field(default_factory=set)

    # ── 基本能力 ────────────────────────────────────────────

    @property
    def is_admin(self) -> bool:
        return self.level == LEVEL_ADMIN

    @property
    def can_read(self) -> bool:
        return self.level != LEVEL_NONE

    @property
    def can_write(self) -> bool:
        return self.is_admin or any(g.writable for g in self.grants)

    @property
    def scope(self) -> Optional[Dict[str, object]]:
        """合并后的表/列范围。`None` = 库级（不判表列）；`{}` = 一张表都不许。"""
        if self.is_admin:
            return None
        merged: Dict[str, object] = {}
        for g in self.grants:
            if g.scope is None:
                return None          # 有一条库级授权就是全表全列
            for table, cols in g.scope.items():
                if not isinstance(cols, list):
                    merged[table] = "*"
                elif merged.get(table) == "*":
                    continue         # 已被全列覆盖
                elif table in merged:
                    merged[table] = sorted(set(merged[table]) | set(cols))
                else:
                    merged[table] = cols
        return merged

    # ── 行过滤 ──────────────────────────────────────────────

    def row_filters_for(self, tables: Iterable[str]) -> Dict[str, str]:
        """这些表各自的合并谓词；不在返回值里的表 = 不限行。

        并集口径：只要有一条授权允许看全部行，这张表就不该被过滤。
        """
        if self.is_admin:
            return {}
        out: Dict[str, str] = {}
        for table in tables:
            exprs: List[str] = []
            unrestricted = False
            for g in self.grants:
                if not g.covers_table(table):
                    continue
                if g.row_filter is None:
                    unrestricted = True
                    break
                expr = g.row_filter.get(table) or g.row_filter.get("*")
                if not expr:
                    unrestricted = True   # 覆盖了该表却没给谓词 = 不限行
                    break
                exprs.append(expr)
            if unrestricted or not exprs:
                continue
            out[table] = (" OR ".join(f"({e})" for e in exprs)
                          if len(exprs) > 1 else exprs[0])
        return out

    def all_row_filters(self) -> Dict[str, str]:
        """配置里出现过的所有表（含 `*`）的合并结果，用于展示。"""
        if self.is_admin:
            return {}
        names: Set[str] = set()
        for g in self.grants:
            if g.scope is not None:
                names |= {t for t in g.scope if isinstance(t, str)}
            if g.row_filter:
                names |= set(g.row_filter)
        return {t: v for t in names if (v := self.row_filters_for([t]).get(t))}

    # ── 判定 ────────────────────────────────────────────────

    def require_read(self) -> None:
        if not self.can_read:
            raise AccessDenied(
                "您没有权限访问此数据库" if self.database
                else "您没有该实例的访问权限",
                code="NO_ACCESS",
            )

    def require_write(self) -> None:
        self.require_read()
        if not self.can_write:
            raise AccessDenied(
                "您对该数据库只有只读权限，写操作需申请 write 权限",
                code="READONLY",
            )

    def check(self, sql: str) -> "sql_scope.ScopeDecision":
        """表/列判定 + 行过滤注入。返回**实际应执行**的 SQL。

        调用方必须执行 `decision.sql`：行过滤是把谓词注进 WHERE 的，
        用原始 SQL 跑不会报错，只会静默漏数据。
        """
        self.require_read()
        refs = sql_scope.extract(sql)
        scope = self.scope
        if scope is not None:
            decision = sql_scope.check_scope(scope, refs)
            if not decision.allowed:
                return decision
            # 允许时把「涉及哪些表」带出去：脱敏要按表匹配，
            # 否则只能按列名全局匹配（过度脱敏）。
            decision.tables = set(refs.tables)

        # 分类分级：L4 极敏感列禁止直接查询（管理员同样受限）
        denied = self._check_sensitivity(refs)
        if denied is not None:
            return sql_scope.ScopeDecision(
                False, denied[1], tables=set(refs.tables), code=denied[0])

        # scope 为 None（库级）只说明「表不用判」，不代表「行不用过滤」：
        # 租户隔离就是全表 + `tenant_id = 7`。
        filters = self.row_filters_for(refs.tables)
        if not filters:
            return sql_scope.ScopeDecision(True, sql=sql, tables=set(refs.tables))

        rewritten = sql_scope.apply_row_filters(sql, refs, filters)
        if rewritten.blocked:
            return sql_scope.ScopeDecision(
                False, rewritten.blocked, tables=set(refs.tables),
                code="ROW_FILTER_BLOCKED",
            )
        return sql_scope.ScopeDecision(
            True, sql=rewritten.sql, applied=rewritten.applied,
            tables=set(refs.tables),
        )

    # ── 分类分级（issue #15）────────────────────────────────

    def _has_classifications(self) -> bool:
        return bool(self.classifications)

    def _effective_level(self, table: str, column: str) -> Optional[str]:
        """列的有效级别。表已纳入分级管理但该列没有记录 → 按 L3 保守处理。"""
        from services.data_classification_service import UNCLASSIFIED_LEVEL, effective_level
        tl = str(table or "").lower()
        cl = str(column or "").lower()
        if (tl, cl) in self.classifications:
            return effective_level(self.classifications[(tl, cl)])
        if tl in self.classified_tables:
            return UNCLASSIFIED_LEVEL
        return None

    def column_level(self, column: str, tables: Optional[Iterable[str]] = None) -> Optional[str]:
        """结果列的有效级别：在涉及的表里取最高级别（保守）。"""
        from services.data_classification_service import LEVELS
        targets = [str(t).lower() for t in (tables or [])] or sorted(self.classified_tables)
        best: Optional[str] = None
        for t in targets:
            lv = self._effective_level(t, column)
            if lv and (best is None or LEVELS.index(lv) > LEVELS.index(best)):
                best = lv
        return best

    def _check_sensitivity(self, refs: "sql_scope.SqlRefs") -> Optional[tuple]:
        """L4 禁止直接查询。返回 (code, reason) 或 None。"""
        if not self._has_classifications():
            return None
        if refs.unparsed:
            return ("SENSITIVE_UNPARSED",
                    f"无法静态判定该语句是否访问极敏感列（{refs.reason}），已拒绝")
        tables = {str(t).lower() for t in (refs.tables or set())}
        # 涉及的列（投影 + 过滤/排序列，侧信道同样能读值）
        cols = {str(c).lower() for c in (refs.columns or set())}
        cols |= {str(c).lower() for c in (refs.filter_columns or {})}
        for c in sorted(cols):
            if self.column_level(c, tables) == "L4":
                return ("SENSITIVE_L4_DENIED",
                        f"列 {c} 属于 L4 极敏感，禁止直接查询；"
                        "请通过脱敏导出或申请专门授权")
        if refs.has_star:
            for t in sorted(tables):
                if t not in self.classified_tables and t not in {
                        k[0] for k in self.classifications}:
                    continue
                for col, lv in self.classifications.items():
                    if col[0] != t:
                        continue
                    from services.data_classification_service import effective_level
                    if effective_level(lv) == "L4":
                        return ("SENSITIVE_L4_DENIED",
                                f"表 {t} 含 L4 极敏感列，禁止 SELECT *；"
                                "请显式列出非 L4 列")
        return None

    def verify_export(self, result: Dict[str, Any],
                      tables: Optional[Iterable[str]] = None) -> None:
        """L3+ 导出必须脱敏：仍以明文出现的 L3/L4 列一律拒绝导出。

        调用方必须在 `mask()` 之后调用；未分级列在已分级表里同样按 L3 拦截。
        """
        if not self._has_classifications():
            return
        columns = result.get("columns") or []
        masked = {str(c).lower() for c in (result.get("masked_columns") or [])}
        violations: List[str] = []
        for col in columns:
            name = str(col)
            lv = self.column_level(name, tables)
            if lv in ("L3", "L4") and name.lower() not in masked:
                violations.append(f"{name}({lv})")
        if violations:
            raise SensitiveExportBlocked(
                "以下敏感列未脱敏，禁止导出：" + "、".join(violations)
                + "；请先配置该列的脱敏规则（可按分级模板一键生成）")

    def sensitive_marker(self, columns: Optional[Iterable[str]] = None,
                         tables: Optional[Iterable[str]] = None) -> str:
        """审计用敏感级别标记："L4(id_card), L3(phone)" / "无 L3+ 敏感列"。"""
        cols = list(columns or [])
        if not cols:
            return "无敏感级别标记"
        hits: List[str] = []
        for col in cols:
            lv = self.column_level(str(col), tables)
            if lv in ("L3", "L4"):
                hits.append(f"{lv}({col})")
        return ("敏感级别 " + ", ".join(hits)) if hits else "无 L3+ 敏感列"

    def classification_summary(self) -> Dict[str, Any]:
        from services.data_classification_service import effective_level
        counts: Dict[str, int] = {}
        for v in self.classifications.values():
            lv = effective_level(v)
            counts[lv] = counts.get(lv, 0) + 1
        return {"classified_columns": len(self.classifications),
                "by_level": counts, "tables": sorted(self.classified_tables)}

    # ── 脱敏 ────────────────────────────────────────────────

    def mask(self, result: Dict[str, Any], tables: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        """按策略给结果打码，并核对「该打的都打了」。

        核对不是形式主义：`apply_masking_to_result` 内部按列位写值，
        一旦列位与实际行长度不一致就会**静默跳过**，返回的仍是明文，
        而调用方看到的是「已应用规则」。这里把差异变成异常。
        """
        columns = result.get("columns") or []
        if not columns or not self.mask_rules:
            return result

        plan = MaskingService.masking_plan(
            self.mask_rules, columns, user_role=self.role, tables=tables,
        )
        if not plan:
            return result

        expected = {str(columns[i]).lower() for i in plan}
        try:
            masked = MaskingService.apply_plan(result, plan)
        except Exception as exc:  # noqa: BLE001
            raise MaskingUnavailable(
                f"脱敏处理失败（{type(exc).__name__}: {exc}）"
            ) from exc

        applied = {str(c).lower() for c in (masked.get("masked_columns") or [])}
        missing = expected - applied
        if missing:
            raise MaskingUnavailable(
                f"列 {', '.join(sorted(missing))} 的脱敏规则未生效"
            )
        return masked

    # ── 描述 ────────────────────────────────────────────────

    def masked_column_summary(self) -> List[Dict[str, str]]:
        """当前用户实际会被打码的列（已排除角色白名单）。"""
        out: List[Dict[str, str]] = []
        for rule in self.mask_rules:
            allowed = [r.strip() for r in (rule.plaintext_roles or "admin").split(",")]
            if self.role in allowed:
                continue
            out.append({
                "table": rule.table_name or "",
                "column": rule.column_name or "",
                "mask_type": rule.mask_type or "",
            })
        return out

    def describe(self) -> str:
        """一句话说明策略，写进审计日志。"""
        if self.is_admin:
            base = "管理员（不受表/列/行限制）"
            if self.classifications:
                base += f"；分级元数据 {len(self.classifications)} 列"
            return base
        if not self.can_read:
            return "无授权"
        parts = [f"范围 {sql_scope.describe_scope(self.scope)}"]
        rf = self.all_row_filters()
        if rf:
            parts.append("行过滤 " + "；".join(f"{k}: {v}" for k, v in rf.items()))
        masked = self.masked_column_summary()
        if masked:
            parts.append(f"脱敏 {len(masked)} 列")
        if self.classifications:
            parts.append(f"分级元数据 {len(self.classifications)} 列")
        # 把读写也写进来：审计里只有「范围」，事后仍要再查一次授权表才能
        #回答「他当时能不能写」。
        parts.append("可写" if self.can_write else "只读")
        return "；".join(parts)

    def summary(self) -> Dict[str, Any]:
        """给前端/API 的结构化策略。"""
        return {
            "user_id": self.user_id,
            "username": self.username,
            "role": self.role,
            "instance_id": self.instance_id,
            "database": self.database,
            "level": self.level,
            "level_label": {
                LEVEL_ADMIN: "管理员",
                LEVEL_GRANTED: "已授权",
                LEVEL_NONE: "无授权",
            }[self.level],
            "can_read": self.can_read,
            "can_write": self.can_write,
            "scope": self.scope,
            "scope_text": (sql_scope.describe_scope(self.scope)
                           if self.can_read else "无"),
            "row_filters": self.all_row_filters(),
            "masked_columns": self.masked_column_summary(),
            "classifications": self.classification_summary(),
            "notes": self.notes,
            "describe": self.describe(),
        }


# ── 解析入口 ───────────────────────────────────────────────────


async def _load_classifications(db: AsyncSession, instance_id: int,
                                database: Optional[str]) -> tuple:
    """读取该实例（某库）的分级元数据 → ({(表,列): level}, {已分级表})。"""
    from models.data_classification import DataClassification
    q = select(DataClassification).where(
        DataClassification.instance_id == int(instance_id))
    if database:
        q = q.where(DataClassification.database_name == str(database))
    rows = (await db.execute(q)).scalars().all()
    cmap: Dict[tuple, Any] = {}
    tables: Set[str] = set()
    for r in rows:
        tl = (r.table_name or "").lower()
        cl = (r.column_name or "").lower()
        cmap[(tl, cl)] = r.level
        tables.add(tl)
    return cmap, tables


async def resolve(
    db: AsyncSession,
    instance_id: int,
    database: Optional[str] = None,
    *,
    user_id: int,
    role: str = "user",
    username: str = "",
) -> DataAccessPolicy:
    """一次查库，得出完整策略快照。

    刻意不收 ORM 对象：判定入口要能被「只有 user_id 的调用方」复用
    （定时任务、审计回放、测试），收 ORM 会逼它们去多查一次用户表。
    """
    instance_id = int(instance_id)
    user_id = int(user_id)
    role = str(role or "user")
    username = str(username or "")

    rules = await MaskingService.get_rules(db, instance_id)
    cmap, ctables = await _load_classifications(db, instance_id, database)

    if role == "admin":
        return DataAccessPolicy(
            user_id=user_id, username=username, role=role,
            instance_id=instance_id, database=database,
            level=LEVEL_ADMIN, mask_rules=list(rules or []),
            classifications=cmap, classified_tables=ctables,
            notes=["管理员不受表/列/行限制；脱敏只看规则里的明文角色白名单",
                   "分级元数据仍生效：L4 极敏感列禁止直接查询、L3+ 导出必须脱敏"],
        )

    rows = (await db.execute(
        select(UserInstanceAccess).where(
            UserInstanceAccess.user_id == user_id,
            UserInstanceAccess.instance_id == instance_id,
        )
    )).scalars().all()

    grants: List[Grant] = []
    notes: List[str] = []
    for row in rows:
        try:
            dbs = {str(d) for d in json.loads(row.databases)}
        except (TypeError, ValueError):
            notes.append(f"授权 #{row.id} 的库清单损坏，已忽略")
            continue
        if database is not None and database not in dbs:
            continue
        grants.append(Grant(
            databases=dbs,
            permission_type=str(row.permission_type or "read"),
            scope=parse_scope(row.table_scope),
            row_filter=parse_row_filter(row.row_filter),
        ))

    level = LEVEL_GRANTED if grants else LEVEL_NONE
    if level == LEVEL_NONE:
        notes.append("该用户在此实例上没有匹配的授权")
    elif len(grants) > 1:
        notes.append(f"范围来自 {len(grants)} 条授权，已按并集合并")

    return DataAccessPolicy(
        user_id=user_id, username=username, role=role,
        instance_id=instance_id, database=database,
        level=level, grants=grants,
        mask_rules=list(rules or []), notes=notes,
        classifications=cmap, classified_tables=ctables,
    )
