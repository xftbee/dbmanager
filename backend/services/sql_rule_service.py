"""SQL 审核规则引擎

## 为什么要把硬编码规则搬进库

`workflow_service.DANGEROUS_PATTERNS` 是 8 条写死在代码里的正则。它有个真实的
运维困境：**口径不可调**。有的团队认为 `UPDATE` 就该走工单（改钱），有的团队
认为只有 `UPDATE` 不带 `WHERE` 才该走；有的团队要求线上库禁止 `ALTER`，测试库
随便改。这些差异全得改代码发版，于是没有人改，最后所有人共用一套谁都不满意的
口径。

## 职责怎么切分

一句 SQL 过闸门要做两件事，这两件事的归属必须分清，否则规则表会变成一个
半吊子 SQL 解析器：

1. **这是什么语句**（DROP / ALTER / DELETE 无 WHERE ...）→ 解析问题，留在代码里
   （`classify`）。写规则的运维人员不该被迫理解 `WITH ... SELECT` 怎么归类。
2. **这种语句该怎么处置**（拦截 / 工单 / 警告 / 放行）→ 策略问题，全部交给规则表。

所以 `evaluate()` 先用代码算出 `sql_type` 和 `base_risk`，再拿规则命中结果去
**决定动作**。`base_risk` 只用于工单里记录等级（给人看），它本身不产生任何拦截。
拦截只由规则的 `action` 决定 —— 这条边界一旦模糊，"我改了规则为什么还是不生效"
就会出现。

## 三个必须守住的底线

**底线一：默认口径不能变。**内置的 8 条规则逐条复刻原来的正则，seed 之后同一批
SQL 的判定结果必须与旧实现完全一致。`tests/sql_rule_regression.py` 的 A 组就是
用新旧两套实现跑同一批样本做对照。

**底线二：规则库为空 ≠ 全部放行。**这是最危险的失败模式。如果 seed 失败、或者
有人把规则全禁用，`_snapshot()` 会回落到内置规则集并把 `fallback_used` 置真。
把护栏关掉和把护栏删掉是两件事：前者该被看见，后者不该被允许。想放宽就逐条把
`action` 改成 `pass`，而不是清空规则。

**底线三：正则是用户输入，必须挡住 ReDoS。**Python 的 `re` 没有超时机制，
`(a+)+$` 配一个几十字符的输入就能把工作进程钉死。所以入库时做编译校验 + 嵌套
量词检测，编译不过直接 400 而不是静默跳过 —— 静默跳过的规则看起来启用了却
永远不生效，比报错更害人。

## 匹配跑在哪种文本上

`normalize()` 去注释、合并空白、转大写，再用 `split_statements()` **按字符串
字面量感知的方式**切分。两处细节都是被坑出来的：

- 不按字面量感知切分，`INSERT INTO t VALUES ('a; DROP TABLE b')` 会被切成两段，
  第二段以 `DROP TABLE` 开头 → 合法写入被误拦。所以分号切分要跳过引号内内容。
- 反过来，只匹配第一条语句会漏掉 `SELECT 1; DROP TABLE t`。所以规则匹配遍历
  **全部**语句，任一命中即按最高动作处理；而 `sql_type` 分类仍只取第一条
  （与旧实现一致，避免分类结果随语句位置漂移）。

## 缓存

规则在每条 SQL 执行前都要读。查库等于给所有查询加一次 DB 往返，所以规则驻留
在进程内，`TTL_SECONDS` 到点后由异步路径重载；CRUD 后立即失效。同步入口
（`evaluate_sync`）只读快照、绝不查库 —— 它可能在事件循环之外的线程里被调用。
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from models.sql_rule import SqlAuditRule
from services.review_snapshot import build_ruleset_digest

logger = logging.getLogger(__name__)

# 规则快照有效期。单进程部署下 CRUD 会立即失效缓存，TTL 只是多副本部署时的兜底：
# 副本之间没有通知机制，最多滞后这么久。
TTL_SECONDS = 60

# 正则长度上限。真实的审核规则不会超过这个量级，超过基本是把一段 DDL 误贴进来了。
MAX_PATTERN_LEN = 512

# ── 动作与严重度 ──────────────────────────────────────────────���─────
#: 动作强度。多条规则同时命中时取最强者 —— 规则是护栏，护栏不该被更宽松的规则
#: 关掉。要放宽就禁用那条护栏（列表里看得见），而不是再写一条更松的规则盖住它。
ACTION_RANK = {"pass": 0, "warn": 1, "require_approval": 2, "block": 3}
SEVERITY_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
ACTIONS = tuple(ACTION_RANK)
SEVERITIES = tuple(SEVERITY_RANK)

#: 语句类型
STATEMENT_TYPES = ("SELECT", "INSERT", "UPDATE", "DELETE", "DROP", "TRUNCATE",
                   "ALTER", "CREATE", "OTHER")


# ── 规范化 ───────────────────────────────────────────────────────────
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
# 行注释：MySQL 要求 `--` 后跟空白才是注释，但检测场景宁可多剥 —— 多剥只会更严，
# 而漏剥会让 `--x\nDROP TABLE t` 逃过 `^DROP` 的锚定匹配。
_LINE_COMMENT_RE = re.compile(r"(?:--|#)[^\n]*")


def normalize_sql(sql: str) -> str:
    """去注释、合并空白、转大写。返回整串（不截断，语句切分交给 split_statements）。

    注意这里**不**截断到首语句：截断会让 `DELETE FROM t; DROP TABLE u` 的第二句
    完全脱离视野。切分由 `split_statements()` 负责，它对字符串字面量有感知。
    """
    text = _BLOCK_COMMENT_RE.sub(" ", str(sql or ""))
    text = _LINE_COMMENT_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip().upper()


def split_statements(normalized: str) -> List[str]:
    """按分号切分语句，跳过单引号/双引号/反引号内部的分号。

    为什么要自己扫一遍而不是 `str.split(";")`：`INSERT ... VALUES ('a;b')` 是合法
    的单条写入，朴素切分会把它当成两条语句，第二段以 `B')` 开头，虽然不会误命中
    `^DROP`，但配合 `no_where` 这类结构化规则就会产生莫名其妙的判定。更糟的是
    `VALUES ('; DROP TABLE x')` 会被切成以 `DROP TABLE` 开头的一段 —— 直接误拦。

    转义处理：`''`（SQL 标准）与 `\\'`（MySQL 默认）都跳过。
    """
    out: List[str] = []
    buf: List[str] = []
    state = ""  # "" | "'" | '"' | "`"
    i, n = 0, len(normalized)
    while i < n:
        ch = normalized[i]
        if state:
            buf.append(ch)
            if ch == "\\" and i + 1 < n and state in ("'", '"'):
                buf.append(normalized[i + 1])
                i += 2
                continue
            if ch == state:
                # 连续两个引号是转义，不算闭合
                if i + 1 < n and normalized[i + 1] == state:
                    buf.append(normalized[i + 1])
                    i += 2
                    continue
                state = ""
            i += 1
            continue
        if ch in ("'", '"', "`"):
            state = ch
            buf.append(ch)
        elif ch == ";":
            seg = "".join(buf).strip()
            if seg:
                out.append(seg)
            buf = []
        else:
            buf.append(ch)
        i += 1
    seg = "".join(buf).strip()
    if seg:
        out.append(seg)
    return out


def count_statements(sql: str) -> int:
    """快速数一遍语句条数（用于建单前的语句上限校验，避免超大脚本拖垮评估）。"""
    return len(split_statements(normalize_sql(sql)))


_LITERAL_RE = re.compile(r"'(?:[^'\\]|\\.|'')*'|\"(?:[^\"\\]|\\.|\"\")*\"")


def strip_literals(stmt: str) -> str:
    """把字符串字面量的**内容**抹成空引号，用于结构判定。

    `DELETE FROM t WHERE note = 'WHERE'` 里那个 WHERE 是数据不是子句，不去掉就会
    把「无条件的删除」判成「有条件的删除」—— 这是最不能出错的方向。
    """
    return _LITERAL_RE.sub("''", stmt)


# ── 语句分类 ─────────────────────────────────────────────────────────
_ALTER_DESTRUCTIVE_RE = re.compile(r"\b(DROP|MODIFY|CHANGE|RENAME)\b")


def classify(sql: str) -> str:
    """判定语句类型。只取第一条语句，与旧实现一致。"""
    stmts = split_statements(normalize_sql(sql))
    if not stmts:
        return "OTHER"
    head = stmts[0]
    for kw in ("SELECT", "INSERT", "UPDATE", "DELETE", "DROP", "TRUNCATE", "ALTER", "CREATE"):
        if re.match(r"^(?:WITH|EXPLAIN|DESC|DESCRIBE)?\s*" + kw + r"\b", head):
            # WITH ... SELECT 归为 SELECT；EXPLAIN DELETE 这类按后面真正的动词归类
            return kw
    if re.match(r"^(?:WITH|EXPLAIN|DESC|DESCRIBE)\b", head):
        # EXPLAIN SELECT / DESC t 这类，整句里找第一个 DML/DDL 关键词
        m = re.search(r"\b(SELECT|INSERT|UPDATE|DELETE|DROP|TRUNCATE|ALTER|CREATE)\b", head)
        if m:
            return m.group(1)
        return "SELECT" if re.match(r"^(?:EXPLAIN|DESC|DESCRIBE)\b", head) else "OTHER"
    return "OTHER"


def has_where(sql: str) -> bool:
    """整串里是否存在真正的 WHERE 子句（字面量内容不算）。"""
    stmts = split_statements(normalize_sql(sql))
    for stmt in stmts:
        if re.search(r"\bWHERE\b", strip_literals(stmt)):
            return True
    return False


def is_destructive_alter(sql: str) -> bool:
    return bool(_ALTER_DESTRUCTIVE_RE.search(strip_literals(normalize_sql(sql))))


def base_risk(sql_type: str, sql: str = "") -> str:
    """代码侧的默认严重度。**只用于工单记录，不产生拦截。**

    规则库完全不命中时它兜住 `risk_level`；规则的 `severity` 可以覆盖它。
    """
    if sql_type in ("DROP", "TRUNCATE"):
        return "CRITICAL"
    if sql_type == "DELETE":
        return "CRITICAL" if not has_where(sql) else "MEDIUM"
    if sql_type == "ALTER":
        return "HIGH" if is_destructive_alter(sql) else "LOW"
    if sql_type in ("UPDATE",):
        return "MEDIUM"
    return "LOW"


# ── 正则安全 ─────────────────────────────────────────────────────────
#: 嵌套量词：`(a+)+`、`(.*)*`、`(x{1,3})+`。这类模式是 ReDoS 的经典形态 ——
#: 外层量词对「可变的匹配长度」再做量词，退化输入下回溯次数指数增长。
#: Python 的 `re` 没有超时也没有中断机制，只能拒之门外。
#: 内层量词要认三种写法：`+`、`*`、`{m,n}`。少认 `{m,n}` 会放过
#: `(x{1,3})+` 这类形态 —— 同样是可变量词被外层再量词，一样能打出指数回溯。
_QUANT_INNER = r"(?:[*+]|\{\d+(?:,\d*)?\})"
_NESTED_QUANT_RE = re.compile(
    r"\((?:[^()\\]|\\.)*" + _QUANT_INNER + r"(?:[^()\\]|\\.)*\)\s*[*+{]")


class RuleValidationError(ValueError):
    """规则本身非法（用户输入问题，调用方应映射为 400）"""


def validate_pattern(pattern: Optional[str], match_type: str) -> Optional[str]:
    """校验并返回可用于编译的正则文本。

    :raises RuleValidationError: 空、超长、无法编译或含 ReDoS 形态
    """
    if match_type in ("no_where", "any"):
        return None
    text = (pattern or "").strip()
    if not text:
        raise RuleValidationError("该匹配方式必须填写表达式")
    if len(text) > MAX_PATTERN_LEN:
        raise RuleValidationError(f"表达式长度不能超过 {MAX_PATTERN_LEN} 字符")
    if match_type == "regex":
        if _NESTED_QUANT_RE.search(text):
            raise RuleValidationError(
                "表达式含嵌套量词（如 (a+)+），在退化输入下会指数级回溯并拖死工作进程；"
                "请改写为不含嵌套量词的形式，或改用关键词匹配"
            )
        try:
            re.compile(text, re.IGNORECASE)
        except re.error as e:
            raise RuleValidationError(f"表达式无法编译：{e}") from e
    elif match_type == "keyword":
        # 关键词最终也会被包成正则，同样要能编译
        try:
            re.compile(re.escape(text), re.IGNORECASE)
        except re.error as e:  # pragma: no cover - escape 后基本不可能失败
            raise RuleValidationError(f"关键词非法：{e}") from e
    else:
        raise RuleValidationError(f"未知的匹配方式：{match_type}")
    return text


# ── 内置规则 ─────────────────────────────────────────────────────────
#: 逐条复刻 `workflow_service.DANGEROUS_PATTERNS` 的口径。
#:
#: 三处**有意**的差异（都不改变「拦不拦」，只让分类与等级更准确）：
#: 1. `ALTER TABLE ... ADD COLUMN` 旧实现归为 OTHER（因为破坏性正则匹配不到就
#:    落到兜底分支），这里归为 ALTER、等级仍是 LOW。
#: 2. `DELETE FROM t WHERE ...` 旧正则要求 `FROM <单个标识符> WHERE`，带 JOIN
#:    的 DELETE 会漏成 OTHER；这里只要以 DELETE 开头就吃进来。
#: 3. `WITH ... SELECT` 旧实现归 OTHER，这里归 SELECT。
BUILTIN_RULES: List[Dict[str, Any]] = [
    {
        "code": "builtin.drop",
        "name": "DROP 语句",
        "match_type": "regex",
        "pattern": r"^\s*DROP\b",
        "action": "require_approval",
        "severity": "CRITICAL",
        "statement_type": "DROP",
        "priority": 10,
        "description": "删除表 / 库 / 索引 / 视图，数据不可恢复",
        "suggestion": "确认已备份；生产库建议先用 RENAME 改名观察一周再删",
    },
    {
        "code": "builtin.truncate",
        "name": "TRUNCATE 清空表",
        "match_type": "regex",
        "pattern": r"^\s*TRUNCATE\b",
        "action": "require_approval",
        "severity": "CRITICAL",
        "statement_type": "TRUNCATE",
        "priority": 20,
        "description": "清空整表且不可回滚，不写 binlog 行事件",
        "suggestion": "确认有可恢复的备份；大表清理建议分批 DELETE",
    },
    {
        "code": "builtin.delete_no_where",
        "name": "DELETE 无 WHERE",
        "match_type": "no_where",
        "pattern": None,
        # 只作用于 DELETE。UPDATE 不带 WHERE 在业务代码里太常见（按主键之外的
        # 唯一键更新、状态回写），一起拦掉会把这个功能变成阻碍。
        "applies_to_type": "DELETE",
        "action": "require_approval",
        "severity": "CRITICAL",
        "statement_type": "DELETE",
        "priority": 30,
        "description": "删除全表数据，缺少过滤条件",
        "suggestion": "补充 WHERE 条件；确需全清用 TRUNCATE（更快且不产生大量 undo）",
    },
    {
        "code": "builtin.alter_destructive",
        "name": "破坏性表结构变更",
        "match_type": "regex",
        "pattern": r"^\s*ALTER\s+TABLE\b.*\b(DROP|MODIFY|CHANGE|RENAME)\b",
        "action": "require_approval",
        "severity": "HIGH",
        "statement_type": "ALTER",
        "priority": 40,
        "description": "删列 / 改类型 / 改名，可能锁表并导致应用报错",
        "suggestion": "评估锁表时间；MySQL 5.7+ 可考虑 pt-online-schema-change 或 gh-ost",
    },
    {
        "code": "builtin.delete",
        "name": "DELETE 带条件",
        "match_type": "regex",
        "pattern": r"^\s*DELETE\b",
        "action": "pass",
        "severity": "MEDIUM",
        "statement_type": "DELETE",
        "priority": 50,
        "description": "按条件删除数据",
        "suggestion": "先用同条件 SELECT 确认影响行数",
    },
    {
        "code": "builtin.alter",
        "name": "表结构变更",
        "match_type": "regex",
        "pattern": r"^\s*ALTER\b",
        "action": "pass",
        "severity": "LOW",
        "statement_type": "ALTER",
        "priority": 60,
        "description": "加列 / 加索引等非破坏性变更",
        "suggestion": "大表加索引注意锁表时长，可用 ONLINE DDL",
    },
    {
        "code": "builtin.update",
        "name": "UPDATE 更新",
        "match_type": "regex",
        "pattern": r"^\s*UPDATE\b",
        "action": "pass",
        "severity": "MEDIUM",
        "statement_type": "UPDATE",
        "priority": 70,
        "description": "更新数据",
        "suggestion": "确认 WHERE 命中范围，避免全表更新",
    },
    {
        "code": "builtin.insert",
        "name": "INSERT 写入",
        "match_type": "regex",
        "pattern": r"^\s*INSERT\b",
        "action": "pass",
        "severity": "LOW",
        "statement_type": "INSERT",
        "priority": 80,
        "description": "写入数据",
        "suggestion": "批量写入建议控制单次行数",
    },
    {
        "code": "builtin.select",
        "name": "SELECT 查询",
        "match_type": "regex",
        "pattern": r"^\s*(SELECT|WITH)\b",
        "action": "pass",
        "severity": "LOW",
        "statement_type": "SELECT",
        "priority": 90,
        "description": "查询数据",
        "suggestion": "避免 SELECT *，只取必要字段",
    },
]


# ── 编译后的规则 ─────────────────────────────────────────────────────
@dataclass
class CompiledRule:
    """一条规则的运行时形态。ORM 对象不进缓存 —— 会话关闭后访问属性会炸。"""
    id: Optional[int]
    code: str
    name: str
    match_type: str
    action: str
    severity: str
    statement_type: Optional[str]
    scope_type: str
    scope_value: str
    priority: int
    description: str
    suggestion: str
    applies_to_type: str = ""
    regex: Optional[re.Pattern] = None
    is_builtin: bool = False

    def type_matches(self, sql_type: str) -> bool:
        """规则是否适用于该语句类型（空表示不限）。"""
        if not self.applies_to_type:
            return True
        wanted = {x.strip().upper() for x in self.applies_to_type.split(",") if x.strip()}
        return sql_type in wanted

    def scope_matches(self, db_type: Optional[str], instance_id: Optional[int]) -> bool:
        if self.scope_type == "global":
            return True
        if self.scope_type == "db_type":
            if not db_type:
                # 不知道库类型时不能假定「不匹配」—— 那等于让范围规则静默失效。
                # 也不能假定匹配（会把 mysql 规则套到 oracle 上）。选择：视为不匹配
                # 但由调用方记录原因，见 evaluate() 的 unscoped 提示。
                return False
            wanted = {x.strip().lower() for x in (self.scope_value or "").split(",") if x.strip()}
            return db_type.strip().lower() in wanted
        if self.scope_type == "instance":
            if instance_id is None:
                return False
            wanted = {x.strip() for x in (self.scope_value or "").split(",") if x.strip()}
            return str(instance_id) in wanted
        return False


def _compile_row(row: Any) -> Tuple[Optional[CompiledRule], Optional[str]]:
    """把 ORM 行或 dict 编译成 CompiledRule。返回 (规则, 错误原因)。

    编译失败不抛异常：一条规则坏了不该让整批规则失效（那等于把全部护栏一起关掉）。
    错误进快照的 `errors`，由前端显式展示「这 2 条规则无效正在被跳过」。
    """
    def g(key):
        return row.get(key) if isinstance(row, dict) else getattr(row, key, None)

    code = str(g("code") or "")
    match_type = str(g("match_type") or "regex")
    pattern = g("pattern")
    regex = None
    try:
        checked = validate_pattern(pattern, match_type)
        if match_type == "regex" and checked:
            regex = re.compile(checked, re.IGNORECASE)
        elif match_type == "keyword" and checked:
            # 关键词按词边界匹配，避免 `drop` 命中 `dropdown_count` 这类列名；
            # 词间空白按 `\s+` 处理，让 "drop table" 也能匹配 "DROP  TABLE"。
            # 不用 `re.escape(..).replace("\\ ", "\\s+")`：`re.escape` 对空格的处理
            # 在 3.7 前后不一致，按 `split()` 重拼不依赖那个细节。
            words = [re.escape(w) for w in checked.split() if w]
            regex = re.compile(r"\b" + r"\s+".join(words) + r"\b", re.IGNORECASE)
    except RuleValidationError as e:
        return None, f"{g('name') or code}: {e}"

    action = str(g("action") or "pass").lower()
    if action not in ACTION_RANK:
        return None, f"{g('name') or code}: 未知动作 {action}"
    severity = str(g("severity") or "LOW").upper()
    if severity not in SEVERITY_RANK:
        severity = "LOW"

    return CompiledRule(
        id=g("id"),
        code=code or f"custom.{g('id')}",
        name=str(g("name") or ""),
        match_type=match_type,
        action=action,
        severity=severity,
        statement_type=(str(g("statement_type")).upper() if g("statement_type") else None),
        scope_type=str(g("scope_type") or "global"),
        scope_value=str(g("scope_value") or ""),
        priority=int(g("priority") or 100),
        description=str(g("description") or ""),
        suggestion=str(g("suggestion") or ""),
        applies_to_type=str(g("applies_to_type") or ""),
        regex=regex,
        is_builtin=bool(g("is_builtin")),
    ), None


def _builtin_compiled() -> List[CompiledRule]:
    out: List[CompiledRule] = []
    for raw in BUILTIN_RULES:
        row = dict(raw)
        row.setdefault("scope_type", "global")
        row.setdefault("scope_value", "")
        row["is_builtin"] = 1
        c, err = _compile_row(row)
        if c is not None:
            out.append(c)
        else:  # pragma: no cover - 内置规则由测试保证可编译
            logger.error("内置规则编译失败 %s: %s", raw.get("code"), err)
    return out


# 内置规则编译一次即可复用（正则对象不可变，线程安全）
_BUILTIN_CACHE: List[CompiledRule] = []


def _builtins() -> List[CompiledRule]:
    global _BUILTIN_CACHE
    if not _BUILTIN_CACHE:
        _BUILTIN_CACHE = _builtin_compiled()
    return _BUILTIN_CACHE


# ── 快照 ─────────────────────────────────────────────────────────────
def compile_rule(payload: Dict[str, Any]) -> CompiledRule:
    """把规则字典编译成运行时规则。

    保存前和试跑前都要过这里：编译不过的正则必须当场报错，不能存进库变成一条
    「看起来启用、实际永远不生效」的规则。
    """
    compiled, err = _compile_row(payload)
    if compiled is None:
        raise RuleValidationError(err or "规则无效")
    return compiled


def current_rules() -> List[CompiledRule]:
    """当前生效的规则快照副本（试跑时作为基线用）。"""
    return list(_current_rules()[0])


@dataclass
class _Snapshot:
    rules: List[CompiledRule] = field(default_factory=list)
    loaded: bool = False
    loaded_at: float = 0.0
    errors: List[str] = field(default_factory=list)
    #: 库里一条启用规则都没有时置真 —— 前端要显式提示「正在用内置兜底规则」
    fallback_used: bool = False
    #: 库里规则总数（含禁用），用于区分「没配过」和「全禁用了」
    total_rows: int = 0


_STATE = _Snapshot()


def snapshot_info() -> Dict[str, Any]:
    """给接口用：当前生效的规则来源与编译错误。"""
    return {
        "loaded": _STATE.loaded,
        "loaded_at": _STATE.loaded_at,
        "rule_count": len(_STATE.rules),
        "fallback_used": _STATE.fallback_used,
        "total_rows": _STATE.total_rows,
        "compile_errors": list(_STATE.errors),
        "ttl_seconds": TTL_SECONDS,
    }


async def reload_rules(db: AsyncSession, force: bool = False) -> _Snapshot:
    """从库里重载规则快照。

    读库失败时**保留旧快照**：拿不到新规则不代表要退回「全部放行」。
    """
    global _STATE
    if not force and _STATE.loaded and (time.time() - _STATE.loaded_at) < TTL_SECONDS:
        return _STATE
    try:
        rows = (await db.execute(
            select(SqlAuditRule).order_by(SqlAuditRule.priority, SqlAuditRule.id)
        )).scalars().all()
    except Exception as e:
        logger.warning("SQL 规则重载失败，继续使用上一版快照（%d 条）: %s",
                       len(_STATE.rules), e)
        return _STATE

    enabled = [r for r in rows if int(getattr(r, "enabled", 1) or 0) == 1]
    compiled: List[CompiledRule] = []
    errors: List[str] = []
    for r in enabled:
        c, err = _compile_row(r)
        if c is None:
            errors.append(err or "未知错误")
        else:
            compiled.append(c)

    fallback = not compiled
    if fallback:
        compiled = _builtins()
        if errors:
            # 有规则但全编译失败，同样回落。这时 errors 非空，前端能看出是怎么回落的
            logger.error("全部规则编译失败，回落到内置规则集：%s", "; ".join(errors))

    _STATE = _Snapshot(
        rules=compiled,
        loaded=True,
        loaded_at=time.time(),
        errors=errors,
        fallback_used=fallback,
        total_rows=len(rows),
    )
    logger.info("SQL 审核规则已加载：%d 条生效%s", len(compiled),
                "（内置兜底）" if fallback else "")
    return _STATE


def invalidate_cache() -> None:
    """CRUD 后调用，下一次评估强制重载。"""
    global _STATE
    _STATE = _Snapshot(rules=_STATE.rules, loaded=False, loaded_at=0.0,
                       errors=_STATE.errors, fallback_used=_STATE.fallback_used,
                       total_rows=_STATE.total_rows)


def _current_rules() -> Tuple[List[CompiledRule], bool]:
    if _STATE.loaded and _STATE.rules:
        return _STATE.rules, _STATE.fallback_used
    # 从未加载（如启动 seed 之前、或纯离线脚本）：用内置规则，
    # 这是唯一能保证「不至于全放行」的来源。
    return _builtins(), True


# ── 求值 ─────────────────────────────────────────────────────────────
def _rule_hits(rule: CompiledRule, stmt: str, stmt_type: str) -> bool:
    if rule.match_type == "any":
        return True
    if rule.match_type == "no_where":
        return (stmt_type in ("UPDATE", "DELETE")
                and not re.search(r"\bWHERE\b", strip_literals(stmt)))
    if rule.regex is None:  # pragma: no cover - 编译成功时不会为空
        return False
    return bool(rule.regex.search(stmt))


def evaluate_sync(
    sql: str,
    db_type: Optional[str] = None,
    instance_id: Optional[int] = None,
    rules: Optional[List[CompiledRule]] = None,
    fallback_used: Optional[bool] = None,
) -> Dict[str, Any]:
    """同步求值。只读内存快照，绝不查库。

    为什么保留同步入口：`analyze_sql` 的老调用方（含在事件循环外被调用的脚本、
    定时任务回调）没有 `AsyncSession`。同步版本让这些地方零改动接入新引擎，
    代价是规则变更最多滞后 `TTL_SECONDS`。

    逐语句分类而不是只看整串：`SELECT 1; DELETE FROM t` 里第二条的类型是 DELETE，
    规则里的 `applies_to_type=DELETE` 应该能看见它。整串只按首语句定类型的话，
    这条路径就永远绕过去了。

    `rules` 参数用于「规则试跑」：前端调规则时最想知道的是「把这条改成 block 会
    怎样」，把它合并进快照在内存里跑一遍即可，不必先保存再看结果（那样一来规则库
    会被试错过程污染，也没法对比改前改后）。
    """
    normalized = normalize_sql(sql)
    stmts = split_statements(normalized) or [""]
    stmt_types = [classify(s) for s in stmts]
    sql_type = stmt_types[0] if stmt_types else "OTHER"

    if rules is None:
        rules, fallback = _current_rules()
    else:
        fallback = bool(fallback_used)
    hits: List[Dict[str, Any]] = []
    seen: set = set()
    for idx, stmt in enumerate(stmts):
        stmt_type = stmt_types[idx]
        for rule in rules:
            # 去重键用 id 优先：`code` 理论上唯一，但一旦因为数据问题出现 NULL，
            # `_compile_row` 会兜底成同名标识，整批规则就塌缩成一条 —— 一条命中后
            # 其余全被跳过，等于静默丢掉了其余护栏。用 id 兜住这种情况。
            key = rule.id if rule.id is not None else rule.code
            if key in seen:
                continue
            if not rule.scope_matches(db_type, instance_id):
                continue
            if not rule.type_matches(stmt_type):
                continue
            if not _rule_hits(rule, stmt, stmt_type):
                continue
            seen.add(key)
            hits.append({
                "rule_id": rule.id,
                "code": rule.code,
                "name": rule.name,
                "action": rule.action,
                "severity": rule.severity,
                "statement_type": rule.statement_type,
                "scope_type": rule.scope_type,
                "scope_value": rule.scope_value,
                "applies_to_type": rule.applies_to_type,
                "description": rule.description,
                "suggestion": rule.suggestion,
                "is_builtin": rule.is_builtin,
                # 命中的是第几条语句 / 该语句自己的类型，用于界面定位
                "statement_index": idx,
                "matched_type": stmt_type,
            })

    action = "pass"
    risk = base_risk(sql_type, sql)
    for h in hits:
        if ACTION_RANK.get(h["action"], 0) > ACTION_RANK.get(action, 0):
            action = h["action"]
        if SEVERITY_RANK.get(h["severity"], 0) > SEVERITY_RANK.get(risk, 0):
            risk = h["severity"]

    # 语句类型：优先用「最严那条规则」声明的类型，它比代码分类更贴近规则作者的意图
    resolved_type = sql_type
    if hits:
        top = max(hits, key=lambda h: (ACTION_RANK.get(h["action"], 0),
                                       SEVERITY_RANK.get(h["severity"], 0)))
        if top.get("statement_type"):
            resolved_type = top["statement_type"]

    return {
        "sql_type": resolved_type,
        "risk_level": risk,
        "action": action,
        # 兼容旧接口：needs_approval 等价于「需要走工单」
        "needs_approval": action == "require_approval",
        "blocked": action == "block",
        "hits": hits,
        "fallback_used": fallback,
        "normalized": normalized,
        "statement_count": len(stmts),
        # 审核证据快照（4.3）用：本次评估生效的规则集规模与摘要
        "rules_count": len(rules),
        "ruleset_digest": build_ruleset_digest(rules),
    }


async def evaluate(
    db: Optional[AsyncSession],
    sql: str,
    db_type: Optional[str] = None,
    instance_id: Optional[int] = None,
) -> Dict[str, Any]:
    """异步求值。会按 TTL 重载快照。

    这是主链路（查询 / 定时任务 / 提工单）应该走的入口：规则改了之后，
    最迟 `TTL_SECONDS` 秒内所有请求都能看到新口径。
    """
    if db is not None:
        try:
            await reload_rules(db)
        except Exception as e:  # pragma: no cover - reload 内部已吞异常，双保险
            logger.debug("规则快照重载异常（已忽略）: %s", e)
    return evaluate_sync(sql, db_type=db_type, instance_id=instance_id)


# ── 命中统计 ─────────────────────────────────────────────────────────
#: 同一规则 5 秒内只记一次。拦截场景常伴随客户端重试风暴，逐次写库会把
#: 命中统计变成压垮元数据库的负担 —— 而这个统计只用于「这条规则有没有在用」，
#: 精度到秒级已经绰绰有余。
_BUMP_THROTTLE_SECONDS = 5
_LAST_BUMP: Dict[str, float] = {}


async def bump_hits(db: AsyncSession, hits: Sequence[Dict[str, Any]]) -> None:
    """累加命中计数。失败只记日志 —— 统计不该影响主流程。"""
    now = time.time()
    ids: List[int] = []
    for h in hits:
        code = str(h.get("code") or "")
        rid = h.get("rule_id")
        if not rid:
            continue
        if now - _LAST_BUMP.get(code, 0.0) < _BUMP_THROTTLE_SECONDS:
            continue
        _LAST_BUMP[code] = now
        ids.append(int(rid))
    if not ids:
        return
    try:
        from sqlalchemy import func
        await db.execute(
            update(SqlAuditRule)
            .where(SqlAuditRule.id.in_(ids))
            .values(hit_count=SqlAuditRule.hit_count + 1, last_hit_at=func.now())
        )
        await db.commit()
    except Exception as e:
        logger.warning("规则命中统计写入失败（不影响主流程）: %s", e)


# ── seed ─────────────────────────────────────────────────────────────
#: 内置规则里**用户可能改过**的字段。seed 只补不覆盖：重启不该把运维调过的
#: 动作/等级改回默认值 —— 那等于「改完配置过两天又被悄悄改回去」，
#: 是最难排查的一类问题。只有 code 不存在时才插入。
_SEED_FIELDS = ("name", "match_type", "pattern", "action", "severity", "statement_type",
                "scope_type", "scope_value", "applies_to_type", "description",
                "suggestion", "priority")


async def seed_builtin_rules(db: AsyncSession) -> Dict[str, int]:
    """幂等 seed 内置规则。返回 {inserted, kept, restored}。

    `restored`：库里存在该 code 但 `is_builtin=0`（被人改过标记），修回来。
    """
    rows = (await db.execute(select(SqlAuditRule))).scalars().all()
    by_code = {r.code: r for r in rows if r.code}
    inserted = kept = restored = 0
    for raw in BUILTIN_RULES:
        existing = by_code.get(raw["code"])
        if existing is None:
            # `raw.get(k)` 而不是 `raw[k]`：内置规则字典里没写的字段（scope_type /
            # scope_value）走下面的显式默认值，别让 seed 因为 KeyError 整批失败。
            payload = {k: raw.get(k) for k in _SEED_FIELDS}
            # 非空列必须给值：显式传 None 不会触发 Column(default=...)。
            payload["scope_type"] = payload.get("scope_type") or "global"
            payload["scope_value"] = payload.get("scope_value") or ""
            payload["match_type"] = payload.get("match_type") or "regex"
            payload["action"] = payload.get("action") or "pass"
            payload["severity"] = payload.get("severity") or "LOW"
            payload["priority"] = payload.get("priority") or 100
            # `code` 必须显式带上：它是 seed 幂等的唯一依据（也是运行时去重的键）。
            # 早先漏了它，后果是两层的 —— 重启时 by_code 查不到，于是又插一批重复行；
            # 而运行时 `_compile_row` 用 `code or f"custom.{id}"` 兜底，9 条规则全塌缩成
            # 同一个 "custom.None"，评估时第一条命中后其余全被 seen 去重跳过。
            db.add(SqlAuditRule(code=raw["code"], is_builtin=1, enabled=1, **payload))
            inserted += 1
            continue
        kept += 1
        if not int(getattr(existing, "is_builtin", 0) or 0):
            existing.is_builtin = 1
            restored += 1
    if inserted or restored:
        await db.flush()
    return {"inserted": inserted, "kept": kept, "restored": restored}
