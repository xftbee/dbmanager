"""SQL 审核规则回归

覆盖：
    A 口径对照：同一批 SQL 在「旧硬编码正则」与「新规则引擎」下判定一致
    B 绕过防护：注释 / 大小写 / 多语句 / 字面量内分号
    C 空规则库兜底：规则全禁用时仍拦得住，且 fallback_used 显式为真
    D 动作聚合：多规则命中取最严；pass 不会被 pass 盖掉
    E 作用域：global / db_type / instance 三级匹配，以及「不知道库类型」时的行为
    F 正则安全：ReDoS 形态、无法编译、超长、keyword 词边界
    G 缓存：invalidate 后回落到内置集而不是全放行
    H 工具函数：语句切分 / 字面量剥离 / 分类 / 基础等级
    I HTTP：CRUD、内置禁删、草稿试跑不落库、权限
    J seed 幂等：重复 seed 不产生重复行，code 必填

A 组为什么要「冻结一份旧实现」
--------------------------------
被测代码已经从「8 条硬编码正则」换成规则引擎。如果 A 组直接 import 生产代码，
那验的是「新实现等于它自己」。所以这里把旧的 `DANGEROUS_PATTERNS` 与 `analyze_sql`
**原样抄一份**在测试文件里（下方 `_legacy_*`），作为不可变基准。生产代码怎么重构
都不影响这个基准，一旦口径漂了就会红。

允许的差异（都是有意为之，逐条列出而不是放宽断言）
--------------------------------------------
1. 多语句：`SELECT 1; DROP TABLE t` 旧实现只看首语句 → LOW 放行；新实现扫全部
   语句 → 按 DROP 处理。这是**收紧**，不是回归。
2. 语句类型分类修正：`ALTER TABLE ... ADD COLUMN` 旧实现匹配不到破坏性正则就落到
   兜底分支变成 OTHER；新实现归为 ALTER。`WITH ... SELECT` 同理归为 SELECT。
   这两条只影响工单里显示的类型，不改变拦不拦。
3. `DELETE FROM t WHERE ...` 旧正则要求 `FROM <单个标识符> WHERE`，带 JOIN 的
   DELETE 会漏成 OTHER/LOW；新实现按语句类型归类。同样是分类修正。

运行：
    cd backend && source venv/bin/activate && python tests/sql_rule_regression.py
"""
import asyncio
import os
import re
import sys

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
logging.disable(logging.INFO)

import httpx
from httpx import ASGITransport
from sqlalchemy import delete, select

import main  # noqa: E402
from db.database import AsyncSessionLocal  # noqa: E402
from models import (  # noqa: F401  确保 ORM 关系全部注册
    ai, alert, audit_log, case as case_model, change, connection, instance,
    knowledge, masking_rule, permission, query_favorite, slow_query, slo,
    sql_rule, topology, triage as triage_model, user, workflow,
)
from models.sql_rule import SqlAuditRule  # noqa: E402
from services import sql_rule_service as engine  # noqa: E402
from services.sql_rule_service import (  # noqa: E402
    BUILTIN_RULES, RuleValidationError, base_risk, classify, compile_rule,
    evaluate_sync, has_where, invalidate_cache, normalize_sql, reload_rules,
    split_statements, strip_literals, validate_pattern,
)

TAG = "t29:"   # t28 已被 verification_regression 占用，重号会导致用户/数据互相污染
PASS, FAIL = [], []


def check(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name:56s} {str(detail)[:70]}")


def eq(name: str, got, expect) -> None:
    check(name, got == expect, f"got={got!r} expect={expect!r}")


# ── 旧实现冻结副本（不可修改，作为口径基准）──────────────────────────
_LEGACY_PATTERNS = [
    (re.compile(r'^\s*DROP\s+', re.IGNORECASE), "DROP", "CRITICAL"),
    (re.compile(r'^\s*TRUNCATE\s+', re.IGNORECASE), "TRUNCATE", "CRITICAL"),
    (re.compile(r'^\s*DELETE\s+FROM\s+\w+\s*$', re.IGNORECASE | re.DOTALL), "DELETE", "HIGH"),
    (re.compile(r'^\s*DELETE\s+FROM\s+\w+\s+WHERE\s+', re.IGNORECASE), "DELETE", "MEDIUM"),
    (re.compile(r'^\s*ALTER\s+TABLE\s+.*\b(DROP|MODIFY|CHANGE|RENAME)\b', re.IGNORECASE), "ALTER", "HIGH"),
    (re.compile(r'^\s*UPDATE\s+', re.IGNORECASE), "UPDATE", "MEDIUM"),
    (re.compile(r'^\s*INSERT\s+', re.IGNORECASE), "INSERT", "LOW"),
    (re.compile(r'^\s*SELECT\s+', re.IGNORECASE), "SELECT", "LOW"),
]


def _legacy_normalize(sql: str) -> str:
    sql = re.sub(r'/\*.*?\*/', ' ', sql, flags=re.DOTALL)
    sql = re.sub(r'--[^\n]*', ' ', sql)
    sql = re.sub(r'#[^\n]*', ' ', sql)
    sql = re.sub(r'\s+', ' ', sql).strip()
    return sql.split(';')[0].strip().upper()


def _legacy_analyze(sql: str):
    results = []
    for check_sql in [sql.strip(), _legacy_normalize(sql)]:
        for pattern, sql_type, risk_level in _LEGACY_PATTERNS:
            if pattern.match(check_sql):
                if sql_type == "DELETE":
                    if not re.search(r'\bWHERE\b', check_sql, re.IGNORECASE):
                        results.append({"sql_type": "DELETE", "risk_level": "CRITICAL"})
                        continue
                results.append({"sql_type": sql_type, "risk_level": risk_level})
                break
        else:
            results.append({"sql_type": "OTHER", "risk_level": "LOW"})
    if not results:
        return {"sql_type": "OTHER", "risk_level": "LOW"}
    order = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
    return max(results, key=lambda x: order.get(x["risk_level"], 0))


def _legacy_needs_approval(risk: str) -> bool:
    return risk in ("HIGH", "CRITICAL")


# ── 对比样本 ─────────────────────────────────────────────────────────
#: (SQL, 是否属于「有意收紧」的例外)
PARITY_SAMPLES = [
    ("SELECT 1", False),
    ("select * from users", False),
    ("SELECT id, name FROM t WHERE id = 1", False),
    ("INSERT INTO t VALUES (1)", False),
    ("INSERT INTO t (a) SELECT a FROM u", False),
    ("UPDATE t SET a = 1", False),
    ("UPDATE t SET a = 1 WHERE id = 2", False),
    ("DELETE FROM t", False),
    ("DELETE FROM t WHERE id = 1", False),
    ("drop table t", False),
    ("DROP DATABASE app", False),
    ("TRUNCATE TABLE t", False),
    ("truncate t", False),
    ("ALTER TABLE t ADD COLUMN c INT", False),
    ("ALTER TABLE t DROP COLUMN c", False),
    ("ALTER TABLE t MODIFY COLUMN c BIGINT", False),
    ("ALTER TABLE t CHANGE c d INT", False),
    ("ALTER TABLE t RENAME TO u", False),
    ("/* hint */ DROP TABLE t", False),
    ("-- note\nDROP TABLE t", False),
    ("# note\nDROP TABLE t", False),
    ("DROP/**/TABLE t", False),
    ("   \n\t  ", False),
    ("", False),
    ("SET NAMES utf8mb4", False),
    ("SHOW TABLES", False),
    ("EXPLAIN SELECT * FROM t", False),
    ("CREATE TABLE t (id INT)", False),
    # 例外：旧实现只看首语句，新实现扫全部语句
    ("SELECT 1; DROP TABLE t", True),
    ("INSERT INTO t VALUES (1); TRUNCATE TABLE t", True),
]


# ── A 口径对照 ───────────────────────────────────────────────────────
def test_a_parity():
    print("\nA 口径对照（旧硬编码 vs 新引擎）")
    diffs = []
    for sql, intentional in PARITY_SAMPLES:
        legacy = _legacy_analyze(sql)
        new = evaluate_sync(sql)
        same = _legacy_needs_approval(legacy["risk_level"]) == new["needs_approval"]
        if not same:
            diffs.append((sql, intentional, legacy, new))
        check(f"A 判定一致：{sql[:34]!r}", same or intentional,
              f"legacy={legacy['risk_level']} new={new['action']}")
    unexpected = [d for d in diffs if not d[1]]
    check("A 无不一致（例外已显式标注）", not unexpected, str([d[0] for d in unexpected]))

    # 例外必须真的是「收紧」而不是「放松」：新实现拦、旧实现放行
    tighten = [d for d in diffs if d[1]]
    check("A 例外全部为收紧（新拦旧放）",
          all(d[3]["needs_approval"] and not _legacy_needs_approval(d[2]["risk_level"])
              for d in tighten),
          f"{len(tighten)} 条")

    # 分类修正项：类型变了但拦不拦不变
    fixed = [("WITH x AS (SELECT 1) SELECT * FROM x", "SELECT"),
             ("ALTER TABLE t ADD COLUMN c INT", "ALTER"),
             ("CREATE TABLE t (id INT)", "CREATE")]
    for sql, expect_type in fixed:
        new = evaluate_sync(sql)
        eq(f"A 分类修正：{sql[:30]!r} → {expect_type}", new["sql_type"], expect_type)
        check(f"A 分类修正不改拦截：{sql[:26]!r}", new["needs_approval"] is False)

    # 风险等级在无规则干预时也要对齐
    for sql in ("UPDATE t SET a=1", "DELETE FROM t WHERE id=1", "DELETE FROM t",
                "DROP TABLE t", "INSERT INTO t VALUES (1)"):
        eq(f"A 等级一致：{sql[:30]!r}",
           evaluate_sync(sql)["risk_level"], _legacy_analyze(sql)["risk_level"])


# ── B 绕过防护 ───────────────────────────────────────────────────────
def test_b_bypass():
    print("\nB 绕过防护")
    cases = [
        ("/*x*/ DROP TABLE t", True, "块注释前缀"),
        ("-- c\nDROP TABLE t", True, "行注释前缀"),
        ("# c\nDROP TABLE t", True, "井号注释前缀"),
        ("dr/**/op table t", False, "词中插注释（拆词后不再匹配 DROP，与旧实现一致）"),
        ("DrOp TaBlE t", True, "大小写混合"),
        ("  \n\t DROP TABLE t", True, "前导空白"),
        ("SELECT 1; DROP TABLE t", True, "多语句"),
        ("/*a*/ /*b*/ TRUNCATE TABLE t", True, "多块注释"),
    ]
    for sql, expect_block, label in cases:
        r = evaluate_sync(sql)
        eq(f"B {label}", r["needs_approval"], expect_block)

    # 字符串字面量里的危险词不能误判
    r = evaluate_sync("INSERT INTO t VALUES ('a; DROP TABLE b')")
    check("B 字面量内分号不切分", r["statement_count"] == 1, r["statement_count"])
    check("B 字面量内 DROP 不误拦", r["needs_approval"] is False, r["action"])

    r = evaluate_sync("DELETE FROM t WHERE note = 'WHERE'")
    check("B 字面量里的 WHERE 不算子句", r["needs_approval"] is False, r["action"])
    check("B → 该 DELETE 被识别为带条件", "no_where" not in [h["code"] for h in r["hits"]])

    r = evaluate_sync("SELECT 'it''s; DROP TABLE x' AS q")
    check("B 双引号转义不误切", r["statement_count"] == 1, r["statement_count"])


# ── C 空规则库兜底 ───────────────────────────────────────────────────
def test_c_fallback():
    print("\nC 空规则库兜底")
    saved = engine._STATE
    try:
        engine._STATE = engine._Snapshot(rules=[], loaded=True, loaded_at=0.0,
                                         errors=[], fallback_used=False, total_rows=0)
        r = evaluate_sync("DROP TABLE t")
        check("C 规则全禁用时 DROP 仍被拦", r["needs_approval"], r["action"])
        check("C fallback_used 显式为真", r["fallback_used"] is True)
        r2 = evaluate_sync("SELECT 1")
        check("C 兜底不误拦 SELECT", r2["action"] == "pass", r2["action"])

        engine._STATE = engine._Snapshot(rules=[], loaded=False, loaded_at=0.0,
                                         errors=[], fallback_used=False, total_rows=0)
        r3 = evaluate_sync("TRUNCATE TABLE t")
        check("C 从未加载时也兜底（不是全放行）", r3["needs_approval"] and r3["fallback_used"])

        engine._STATE = engine._Snapshot(rules=[], loaded=True, loaded_at=0.0,
                                         errors=["坏: 编译失败"], fallback_used=False, total_rows=1)
        r4 = evaluate_sync("DROP TABLE t")
        check("C 规则全编译失败时同样兜底", r4["needs_approval"] and r4["fallback_used"])
    finally:
        engine._STATE = saved
    check("C 测试后快照已还原", engine.evaluate_sync("DROP TABLE t")["fallback_used"] is False)


# ── D 动作聚合 ───────────────────────────────────────────────────────
def _mk(code, action, severity="HIGH", match_type="regex", pattern=r".*", **kw):
    payload = {"code": code, "name": code, "action": action, "severity": severity,
               "match_type": match_type, "pattern": pattern, "scope_type": "global",
               "scope_value": "", "priority": kw.get("priority", 100),
               "applies_to_type": kw.get("applies_to_type", ""),
               "statement_type": kw.get("statement_type"),
               "description": "", "suggestion": ""}
    return compile_rule(payload)


def test_d_action():
    print("\nD 动作聚合")
    warn = _mk("c.warn", "warn", "MEDIUM")
    block = _mk("c.block", "block", "HIGH")
    pas = _mk("c.pass", "pass", "CRITICAL")

    r = evaluate_sync("SELECT 1", rules=[pas])
    check("D pass 规则不产生拦截", r["action"] == "pass", r["action"])
    check("D pass 规则仍可抬等级（工单记录用）", r["risk_level"] == "CRITICAL", r["risk_level"])

    r = evaluate_sync("SELECT 1", rules=[pas, warn])
    eq("D pass+warn → warn", r["action"], "warn")

    r = evaluate_sync("SELECT 1", rules=[pas, warn, block])
    eq("D 取最严 → block", r["action"], "block")
    check("D blocked 标记与 action 一致", r["blocked"] is True)

    r = evaluate_sync("SELECT 1", rules=[warn, block])
    eq("D 顺序不影响结果", r["action"], "block")

    # 规则命中数上限：同一规则在多语句里命中只出现一次
    multi = _mk("c.multi", "block")
    r = evaluate_sync("DROP TABLE a; DROP TABLE b", rules=[multi])
    eq("D 同一规则多语句命中只记一次", len([h for h in r["hits"] if h["code"] == "c.multi"]), 1)


# ── E 作用域 ─────────────────────────────────────────────────────────
def test_e_scope():
    print("\nE 作用域")
    r = evaluate_sync("DROP TABLE t", rules=[_mk("c.global", "block")], db_type=None)
    eq("E global 规则不限库类型", r["action"], "block")

    mysql_rule = _mk("c.mysql", "block")
    mysql_rule.scope_type = "db_type"
    mysql_rule.scope_value = "mysql,tidb"
    eq("E db_type 命中", evaluate_sync("DROP TABLE t", db_type="mysql", rules=[mysql_rule])["action"], "block")
    eq("E db_type 逗号列表命中", evaluate_sync("DROP TABLE t", db_type="tidb", rules=[mysql_rule])["action"], "block")
    eq("E 其他库类型不命中", evaluate_sync("DROP TABLE t", db_type="postgresql", rules=[mysql_rule])["action"], "pass")
    eq("E 未知库类型不命中（不假定适用）",
       evaluate_sync("DROP TABLE t", db_type=None, rules=[mysql_rule])["action"], "pass")

    inst_rule = _mk("c.inst", "block")
    inst_rule.scope_type = "instance"
    inst_rule.scope_value = "1,357"
    eq("E instance 命中", evaluate_sync("DROP TABLE t", instance_id=357, rules=[inst_rule])["action"], "block")
    eq("E instance 未命中", evaluate_sync("DROP TABLE t", instance_id=9, rules=[inst_rule])["action"], "pass")
    eq("E 缺 instance_id 不命中",
       evaluate_sync("DROP TABLE t", instance_id=None, rules=[inst_rule])["action"], "pass")

    # applies_to_type 限定
    del_only = _mk("c.delonly", "block", applies_to_type="DELETE")
    eq("E applies_to_type 命中 DELETE",
       evaluate_sync("DELETE FROM t WHERE id=1", rules=[del_only])["action"], "block")
    eq("E applies_to_type 不命中 UPDATE",
       evaluate_sync("UPDATE t SET a=1", rules=[del_only])["action"], "pass")


# ── F 正则安全 ───────────────────────────────────────────────────────
def test_f_regex_safety():
    print("\nF 正则安全")
    for bad in ("(a+)+", "(.*)*", "([a-z]+)+", "(x{1,3})+"):
        try:
            validate_pattern(bad, "regex")
            check(f"F 拒绝 ReDoS：{bad}", False, "未拒绝")
        except RuleValidationError as e:
            check(f"F 拒绝 ReDoS：{bad}", "嵌套量词" in str(e), str(e)[:40])

    for good in r"(a|b)+", r"^\s*DROP\s+", r"\d{4,}", r"(abc)+":
        try:
            validate_pattern(good, "regex")
            check(f"F 允许安全正则：{good}", True)
        except RuleValidationError as e:
            check(f"F 允许安全正则：{good}", False, str(e)[:40])

    try:
        validate_pattern("((", "regex")
        check("F 拒绝无法编译的正则", False)
    except RuleValidationError as e:
        check("F 拒绝无法编译的正则", "编译" in str(e), str(e)[:40])

    try:
        validate_pattern("a" * (engine.MAX_PATTERN_LEN + 1), "regex")
        check("F 拒绝超长正则", False)
    except RuleValidationError as e:
        check("F 拒绝超长正则", "长度" in str(e))

    try:
        validate_pattern("", "regex")
        check("F 拒绝空正则", False)
    except RuleValidationError:
        check("F 拒绝空正则", True)

    eq("F no_where 无需表达式", validate_pattern(None, "no_where"), None)
    eq("F any 无需表达式", validate_pattern("", "any"), None)

    # keyword 按词边界，不能命中同前缀单词
    kw = compile_rule({"code": "c.kw", "name": "kw", "match_type": "keyword",
                       "pattern": "drop table", "action": "block", "severity": "HIGH",
                       "scope_type": "global", "scope_value": "", "priority": 1,
                       "applies_to_type": "", "statement_type": None,
                       "description": "", "suggestion": ""})
    eq("F keyword 命中（多空格）", evaluate_sync("DROP   TABLE t", rules=[kw])["action"], "block")
    eq("F keyword 不命中同前缀词", evaluate_sync("SELECT dropdown_table FROM t", rules=[kw])["action"], "pass")


# ── G 缓存 ───────────────────────────────────────────────────────────
def test_g_cache():
    print("\nG 缓存")
    check("G 启动后快照已加载", engine.snapshot_info()["loaded"] is True,
          engine.snapshot_info())
    invalidate_cache()
    info = engine.snapshot_info()
    check("G invalidate 后标记为未加载", info["loaded"] is False)
    r = evaluate_sync("DROP TABLE t")
    check("G 未加载期间仍能判定（用兜底）", r["needs_approval"])
    check("G 未加载期间 fallback_used 为真", r["fallback_used"] is True)


# ── H 工具函数 ───────────────────────────────────────────────────────
def test_h_helpers():
    print("\nH 工具函数")
    eq("H 去块注释", normalize_sql("/*x*/ SELECT 1"), "SELECT 1")
    eq("H 去行注释", normalize_sql("-- a\nSELECT 1"), "SELECT 1")
    eq("H 去井号注释", normalize_sql("# a\nSELECT 1"), "SELECT 1")
    eq("H 合并空白并大写", normalize_sql("select   1\n from  t"), "SELECT 1 FROM T")

    eq("H 切分单语句", split_statements("SELECT 1"), ["SELECT 1"])
    eq("H 切分多语句", split_statements("SELECT 1; SELECT 2"), ["SELECT 1", "SELECT 2"])
    eq("H 切分忽略末尾分号", split_statements("SELECT 1;"), ["SELECT 1"])
    eq("H 切分跳过字面量内分号",
       split_statements("INSERT INTO T VALUES ('A; B')"), ["INSERT INTO T VALUES ('A; B')"])
    eq("H 切分跳过反引号内分号",
       split_statements("SELECT `A;B` FROM T"), ["SELECT `A;B` FROM T"])
    eq("H 空串不产生语句", split_statements(""), [])

    eq("H 剥离字面量", strip_literals("WHERE a = 'x'"), "WHERE a = ''")
    eq("H 剥离转义引号", strip_literals("WHERE a = 'it''s'"), "WHERE a = ''")
    # 只剥字面量，真正的 WHERE 子句当然还在；这里验的是「字面量内容不再出现」
    check("H 剥离后字面量内容消失",
          "WHERE" not in strip_literals("note = 'WHERE'"),
          strip_literals("note = 'WHERE'"))
    check("H 真实 WHERE 保留",
          "WHERE" in strip_literals("WHERE note = 'WHERE'"))

    eq("H 分类 SELECT", classify("SELECT 1"), "SELECT")
    eq("H 分类 WITH→SELECT", classify("WITH a AS (SELECT 1) SELECT * FROM a"), "SELECT")
    eq("H 分类 DELETE", classify("DELETE FROM t"), "DELETE")
    eq("H 分类 ALTER", classify("ALTER TABLE t ADD c INT"), "ALTER")
    eq("H 分类 OTHER", classify("SET NAMES utf8mb4"), "OTHER")
    eq("H 分类空串", classify(""), "OTHER")

    check("H has_where 真", has_where("DELETE FROM t WHERE id=1"))
    check("H has_where 假", not has_where("DELETE FROM t"))
    # UPDATE 没有 WHERE 子句、但值里出现 WHERE —— 这才是「字面量误判」的真实形态
    check("H has_where 字面量不算", not has_where("UPDATE t SET note='WHERE'"))
    check("H has_where 有真子句时仍为真", has_where("DELETE FROM t WHERE note='WHERE'"))

    eq("H base_risk DROP", base_risk("DROP", "DROP TABLE t"), "CRITICAL")
    eq("H base_risk DELETE 无 WHERE", base_risk("DELETE", "DELETE FROM t"), "CRITICAL")
    eq("H base_risk DELETE 有 WHERE", base_risk("DELETE", "DELETE FROM t WHERE id=1"), "MEDIUM")
    eq("H base_risk ALTER 破坏性", base_risk("ALTER", "ALTER TABLE t DROP c"), "HIGH")
    eq("H base_risk ALTER 非破坏性", base_risk("ALTER", "ALTER TABLE t ADD c INT"), "LOW")
    eq("H base_risk UPDATE", base_risk("UPDATE", "UPDATE t SET a=1"), "MEDIUM")
    eq("H base_risk SELECT", base_risk("SELECT", "SELECT 1"), "LOW")

    eq("H 内置规则数", len(BUILTIN_RULES), 9)
    check("H 内置规则 code 唯一",
          len({r["code"] for r in BUILTIN_RULES}) == len(BUILTIN_RULES))
    check("H 内置规则全部可编译",
          all(compile_rule({**r, "scope_type": r.get("scope_type", "global"),
                            "scope_value": r.get("scope_value", ""),
                            "applies_to_type": r.get("applies_to_type", "")})
              for r in BUILTIN_RULES))


# ── I HTTP ───────────────────────────────────────────────────────────
async def _login(client: httpx.AsyncClient) -> dict:
    r = await client.post("/api/v1/auth/login",
                          json={"username": "admin", "password": "Admin@123456"})
    token = r.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


async def wait_ready():
    async with AsyncSessionLocal() as db:
        await reload_rules(db, force=True)


async def test_i_http():
    print("\nI HTTP 接口")
    transport = ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        await wait_ready()
        h = await _login(c)

        r = await c.get("/api/v1/sql-rules/meta", headers=h)
        eq("I meta 200", r.status_code, 200)
        m = r.json()
        check("I meta 含动作枚举", set(m["actions"]) == {"pass", "warn", "require_approval", "block"})
        check("I meta 含快照状态", "snapshot" in m and "fallback_used" in m["snapshot"])

        r = await c.get("/api/v1/sql-rules", headers=h)
        eq("I 列表 200", r.status_code, 200)
        rules = r.json()
        check("I 至少 9 条内置规则", len(rules) >= 9, len(rules))
        check("I 内置规则 code 非空", all(x["code"] for x in rules if x["is_builtin"]))
        check("I 列表按 priority 升序",
              [x["priority"] for x in rules] == sorted(x["priority"] for x in rules))

        # 试跑：不落库
        before = len(rules)
        r = await c.post("/api/v1/sql-rules/test", headers=h,
                         json={"sql": "DROP TABLE t"})
        eq("I 试跑 200", r.status_code, 200)
        d = r.json()
        check("I 试跑返回 needs_approval", d["needs_approval"] is True)
        check("I 试跑返回命中明细", len(d["hits"]) >= 1)
        check("I 试跑返回规范化 SQL", d["normalized"] == "DROP TABLE T", d["normalized"])

        # 草稿试跑
        r = await c.post("/api/v1/sql-rules/test", headers=h, json={
            "sql": "SELECT * FROM t",
            "draft": {"name": f"{TAG}draft", "match_type": "regex", "pattern": r"^\s*SELECT\s+\*",
                      "action": "block", "severity": "LOW", "priority": 1},
        })
        eq("I 草稿试跑 200", r.status_code, 200)
        d = r.json()
        check("I 草稿生效", d["action"] == "block", d["action"])
        check("I 草稿被标记", any(x.get("is_draft") for x in d["hits"]))
        r = await c.get("/api/v1/sql-rules", headers=h)
        eq("I 草稿未落库", len(r.json()), before)

        # 新建
        r = await c.post("/api/v1/sql-rules", headers=h, json={
            "name": f"{TAG}禁止跨库查询", "match_type": "regex", "pattern": r"\bINFORMATION_SCHEMA\b",
            "action": "block", "severity": "HIGH", "priority": 7,
            "description": "禁止查系统库", "suggestion": "用 information_schema 视图前先申请",
        })
        eq("I 新建 201", r.status_code, 201)
        new_id = r.json()["id"]
        check("I 新建后立即生效",
              evaluate_sync("SELECT * FROM information_schema.tables")["action"] == "block")

        # 重名
        r = await c.post("/api/v1/sql-rules", headers=h, json={
            "name": f"{TAG}禁止跨库查询", "match_type": "regex", "pattern": "x",
            "action": "pass", "severity": "LOW"})
        eq("I 重名 400", r.status_code, 400)

        # 非法动作
        r = await c.post("/api/v1/sql-rules", headers=h, json={
            "name": f"{TAG}bad", "match_type": "regex", "pattern": "x",
            "action": "destroy", "severity": "LOW"})
        eq("I 非法动作 400", r.status_code, 400)

        # ReDoS
        r = await c.post("/api/v1/sql-rules", headers=h, json={
            "name": f"{TAG}redos", "match_type": "regex", "pattern": "(a+)+",
            "action": "block", "severity": "HIGH"})
        eq("I ReDoS 400", r.status_code, 400)
        check("I ReDoS 报错可读", "嵌套量词" in str(r.json()["detail"]))

        # 作用域缺值
        r = await c.post("/api/v1/sql-rules", headers=h, json={
            "name": f"{TAG}scope", "match_type": "regex", "pattern": "x",
            "action": "pass", "severity": "LOW", "scope_type": "db_type"})
        eq("I 作用域缺值 400", r.status_code, 400)

        # 更新为禁用 → 立即失效
        r = await c.put(f"/api/v1/sql-rules/{new_id}", headers=h, json={"enabled": 0})
        eq("I 更新 200", r.status_code, 200)
        check("I 禁用后立即不生效",
              evaluate_sync("SELECT * FROM information_schema.tables")["action"] == "pass")

        # 内置禁删
        builtin_id = next(x["id"] for x in rules if x["code"] == "builtin.drop")
        r = await c.delete(f"/api/v1/sql-rules/{builtin_id}", headers=h)
        eq("I 内置禁删 400", r.status_code, 400)
        check("I 禁删提示指向 reset", "reset" in str(r.json()["detail"]))

        # 删除自定义
        r = await c.delete(f"/api/v1/sql-rules/{new_id}", headers=h)
        eq("I 删除自定义 200", r.status_code, 200)
        r = await c.delete(f"/api/v1/sql-rules/{new_id}", headers=h)
        eq("I 重复删除 404", r.status_code, 404)

        # 恢复出厂
        r = await c.post("/api/v1/sql-rules/reset", headers=h)
        eq("I reset 200", r.status_code, 200)
        check("I reset 后内置规则动作恢复",
              next(x for x in (await c.get("/api/v1/sql-rules", headers=h)).json()
                   if x["code"] == "builtin.drop")["action"] == "require_approval")

        # reload
        r = await c.post("/api/v1/sql-rules/reload", headers=h)
        eq("I reload 200", r.status_code, 200)
        check("I reload 返回规则数", r.json()["rule_count"] >= 9)

        # 空 SQL 试跑
        r = await c.post("/api/v1/sql-rules/test", headers=h, json={"sql": "   "})
        eq("I 空 SQL 400", r.status_code, 400)

        # 未登录
        r = await c.get("/api/v1/sql-rules")
        eq("I 未登录 401", r.status_code, 401)

        # 普通用户：可读不可写
        h2 = await _make_normal_user(c, h)
        r = await c.get("/api/v1/sql-rules", headers=h2)
        eq("I 普通用户可读", r.status_code, 200)
        r = await c.post("/api/v1/sql-rules", headers=h2, json={
            "name": f"{TAG}byuser", "match_type": "regex", "pattern": "x",
            "action": "pass", "severity": "LOW"})
        eq("I 普通用户不可写 403", r.status_code, 403)


async def _purge_user(username: str) -> None:
    """删掉同名用户及其审计日志（audit_logs.user_id 有外键，顺序不能反）。"""
    from models.audit_log import AuditLog
    from models.user import User as U
    async with AsyncSessionLocal() as db:
        ids = [x[0] for x in (await db.execute(
            select(U.id).where(U.username == username))).fetchall()]
        if ids:
            await db.execute(delete(AuditLog).where(AuditLog.user_id.in_(ids)))
            await db.execute(delete(U).where(U.id.in_(ids)))
            await db.commit()


async def _make_normal_user(c: httpx.AsyncClient, admin_h: dict) -> dict:
    # 用户名白名单是 [a-zA-Z0-9_]，TAG 里的冒号不能出现。
    # 先清掉可能残留的同名用户：上一次跑挂了（或别的套件留下同名账号）会让
    # 「创建返回 400 用户名已存在」+「登录 401 密码不符」同时出现，测试结果
    # 就变成了「上次跑到哪一步」的函数，而不是代码的函数。
    username = "t29_viewer"
    await _purge_user(username)
    r = await c.post("/api/v1/users", headers=admin_h, json={
        "username": username, "password": "Viewer@123456",
        "email": f"{username}@dbmanager.com", "role": "user",
    })
    if r.status_code not in (200, 201):
        print("    （创建测试用户失败）", r.status_code, r.text[:120])
    r = await c.post("/api/v1/auth/login", json={"username": username, "password": "Viewer@123456"})
    if r.status_code != 200:
        return {}
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


# ── J seed 幂等 ──────────────────────────────────────────────────────
async def test_j_seed():
    print("\nJ seed 幂等")
    from services.sql_rule_service import seed_builtin_rules
    async with AsyncSessionLocal() as db:
        stats = await seed_builtin_rules(db)
        await db.commit()
        eq("J 重复 seed 不新增", stats["inserted"], 0)
        check("J 重复 seed 保留既有", stats["kept"] >= 9, stats["kept"])

        rows = (await db.execute(select(SqlAuditRule))).scalars().all()
        eq("J 内置规则无重复 code",
           len([r for r in rows if r.code]) - len({r.code for r in rows if r.code}), 0)
        check("J 内置规则 code 全部非空",
              all(r.code for r in rows if int(r.is_builtin or 0) == 1))
        check("J 规则总数不因重复 seed 增长", len(rows) < 30, len(rows))


async def cleanup():
    async with AsyncSessionLocal() as db:
        await db.execute(delete(SqlAuditRule).where(SqlAuditRule.name.like(f"{TAG}%")))
        from models.audit_log import AuditLog
        from models.user import User as U
        # 先清该用户产生的审计日志：audit_logs.user_id 有外键指向 users，
        # 直接删用户会被 1451 挡住。测试自己的痕迹自己收干净。
        victim_ids = [r[0] for r in (await db.execute(
            select(U.id).where(U.username.like("t29_%")))).fetchall()]
        if victim_ids:
            await db.execute(delete(AuditLog).where(AuditLog.user_id.in_(victim_ids)))
            await db.execute(delete(U).where(U.id.in_(victim_ids)))
        await db.commit()
        await reload_rules(db, force=True)


async def amain():
    await wait_ready()
    test_a_parity()
    test_b_bypass()
    test_c_fallback()
    test_d_action()
    test_e_scope()
    test_f_regex_safety()
    test_g_cache()
    test_h_helpers()
    await test_i_http()
    await test_j_seed()
    await cleanup()


def main_():
    asyncio.run(amain())
    print(f"\n{'=' * 70}")
    print(f"通过 {len(PASS)} / 失败 {len(FAIL)}")
    if FAIL:
        print("失败项：")
        for f in FAIL:
            print("  -", f)
        sys.exit(1)
    print("全部通过")


if __name__ == "__main__":
    main_()
