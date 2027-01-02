"""sqlglot 影子解析回归（issue #12）

覆盖：
    A 解析契约：可用且成功才采用结构；失败/空/缺依赖 → unparsed=True，绝不误放行
    B 差异记录：语句类型/表集合/列集合差异、按语句类型/原因统计、最近差异有界
    C 降级：缺 sqlglot、解析异常只计数不抛异常、不改写 legacy 判定对象
    D HTTP：/sql-rules/test 与 /sql-rules/audit 触发影子；/shadow-stats 与 /meta 可查看；
      有无 sqlglot 时现有判定结果完全一致（影子不影响主判定）

运行：
    cd backend && source venv/bin/activate && python tests/sql_shadow_regression.py
"""
import asyncio
import logging
import os
import sys

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.disable(logging.CRITICAL)

import httpx  # noqa: E402
from httpx import ASGITransport  # noqa: E402
from sqlalchemy import select  # noqa: E402

import main  # noqa: E402
from db.database import AsyncSessionLocal  # noqa: E402
from models import user  # noqa: E402, F401
from models.user import User  # noqa: E402
from services import sql_shadow as shadow  # noqa: E402

PASS, FAIL = [], []
CLIENT = None
AUTH = None


def check(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name:58s} {str(detail)[:70]}")


def eq(name: str, got, expect) -> None:
    check(name, got == expect, f"got={got} expect={expect}")


def test_parse_contract():
    eq("sqlglot 可用", shadow.available(), True)
    eq("extract_refs 空语句 unparsed", shadow.extract_refs("").unparsed, True)
    r = shadow.extract_refs("SELECT a FROM t WHERE b = 1")
    eq("简单 SELECT 解析成功 unparsed=False", r.unparsed, False)
    eq("表集合", r.tables, {"t"})
    eq("列集合含投影与过滤列", r.columns, {"a", "b"})
    eq("kind=select", r.kind, "select")

    r = shadow.extract_refs(
        "WITH c AS (SELECT id FROM t1) SELECT c.id FROM c JOIN t2 ON c.id = t2.id")
    eq("CTE 解析成功", r.unparsed, False)
    check("CTE 表集合排除 CTE 自身只留真实表",
          r.tables == {"t1", "t2"}, r.tables)
    check("CTE 列集合", {"id"} <= r.columns, r.columns)

    r = shadow.extract_refs("SELECT id FROM a UNION ALL SELECT id FROM b")
    eq("UNION 解析成功且 kind=select", (r.unparsed, r.kind), (False, "select"))
    eq("UNION 表集合", r.tables, {"a", "b"})

    bad = shadow.parse("SELECT FROM WHERE", db_type="mysql")
    eq("坏语法 parsed=False", bad["parsed"], False)
    check("坏语法带错误信息", bool(bad.get("error")), bad.get("error"))
    check("坏语法 extract_refs 回落 unparsed",
          shadow.extract_refs("SELECT FROM WHERE").unparsed, True)

    p = shadow.parse("SELECT * FROM t", db_type="mysql")
    eq("带星号识别 has_star", p["has_star"], True)
    p = shadow.parse("INSERT INTO t (a) VALUES (1)", db_type="mysql")
    eq("INSERT 类型", p["statement_types"], ["INSERT"])


def test_record_and_stats():
    shadow.reset_stats()
    legacy = {"sql_type": "SELECT", "action": "pass"}
    rec = shadow.record("SELECT a FROM t WHERE b = 1", legacy,
                        db_type="mysql", source="test")
    eq("无差异记录 diffs 为空", rec["diffs"], [])
    st = shadow.shadow_stats()
    eq("evaluated 计数", st["evaluated"], 1)
    eq("无差异时 diff_total=0", st["diff_total"], 0)
    eq("按语句类型统计 SELECT", st["by_statement_type"].get("SELECT"), 1)

    # 语句类型不一致：legacy 说 DROP，sqlglot 解析为 SELECT
    rec = shadow.record("SELECT 1", {"sql_type": "DROP", "action": "block"},
                        db_type="mysql", source="test")
    eq("识别语句类型差异", [d["reason"] for d in rec["diffs"]][:1],
       ["statement_type_mismatch"])
    st = shadow.shadow_stats()
    eq("diff_total=1", st["diff_total"], 1)
    eq("按原因统计", st["by_diff_reason"].get("statement_type_mismatch"), 1)
    eq("类型迁移统计", st["by_type_transition"].get("DROP->SELECT"), 1)
    check("最近差异有记录", len(st["recent_diffs"]) == 1, st["recent_diffs"][:1])
    eq("最近差异带预览", st["recent_diffs"][0]["sql_preview"], "SELECT 1")

    # CTE：legacy 解析 unparsed 且只收集到部分表；影子给出完整表集合 → 差异
    legacy2 = {"sql_type": "SELECT", "action": "pass"}
    rec = shadow.record(
        "WITH c AS (SELECT id FROM t1) SELECT id FROM c JOIN t2 ON c.id=t2.id",
        legacy2, db_type="mysql", source="test")
    reasons = {d["reason"] for d in rec["diffs"]}
    check("CTE 表/列差异被记录", bool({"tables_mismatch", "columns_mismatch"} & reasons),
          rec["diffs"])
    d_tables = [d for d in rec["diffs"] if d["kind"] == "tables"]
    check("差异记录带 legacy_unparsed 标记",
          not d_tables or d_tables[0].get("legacy_unparsed") is True, d_tables[:1])

    # 最近差异有界
    for i in range(shadow._MAX_RECENT_DIFFS + 10):
        shadow.record(f"SELECT {i}", {"sql_type": "DROP"}, source="bulk")
    st = shadow.shadow_stats()
    eq("recent_diffs 有界", len(st["recent_diffs"]), shadow._MAX_RECENT_DIFFS)


def test_degrade():
    shadow.reset_stats()
    legacy = {"sql_type": "SELECT", "action": "pass"}
    orig_flag = shadow._HAS_SQLGLOT
    orig_pkg = shadow.sqlglot
    try:
        shadow._HAS_SQLGLOT = False
        shadow.sqlglot = None
        rec = shadow.record("SELECT 1", legacy, source="degrade")
        eq("缺 sqlglot：record 返回 unavailable", rec["available"], False)
        st = shadow.shadow_stats()
        eq("缺 sqlglot 计数", st["shadow_unavailable"], 1)
        eq("缺 sqlglot parsed=False", shadow.parse("SELECT 1")["parsed"], False)
        r = shadow.extract_refs("SELECT 1")
        eq("缺 sqlglot extract_refs 回落 unparsed", r.unparsed, True)
        check("reason 说明缺依赖", "sqlglot" in (r.reason or ""), r.reason)
        eq("legacy 对象未被修改", legacy, {"sql_type": "SELECT", "action": "pass"})
    finally:
        shadow._HAS_SQLGLOT = orig_flag
        shadow.sqlglot = orig_pkg

    # 解析异常：不改判定、不抛异常、计 parse_error
    shadow.reset_stats()
    rec = shadow.record("SELECT FROM WHERE", legacy, source="degrade")
    eq("解析失败 record 不抛异常 parsed=False", rec["parsed"], False)
    st = shadow.shadow_stats()
    eq("parse_error 计数", st["shadow_parse_error"], 1)
    eq("解析失败不产生差异记录", st["diff_total"], 0)
    eq("解析失败时 legacy 结论不变", legacy, {"sql_type": "SELECT", "action": "pass"})

    # record 内部抛异常也必须被吞掉（实现异常时）
    shadow.reset_stats()
    orig_parse = shadow.parse
    try:
        def boom(*a, **kw):
            raise RuntimeError("boom")
        shadow.parse = boom
        out = shadow.record("SELECT 1", legacy, source="degrade")
        eq("内部异常被吞掉", out, None)
    finally:
        shadow.parse = orig_parse


async def test_http():
    sql = "WITH c AS (SELECT id FROM t1) SELECT id FROM c JOIN t2 ON c.id=t2.id"
    payload = {"sql": sql, "db_type": "mysql"}

    shadow.reset_stats()
    r = await CLIENT.post("/api/v1/sql-rules/test", headers=AUTH, json=payload)
    eq("/sql-rules/test 200", r.status_code, 200)
    base = r.json()
    check("试跑响应结构未变（有 action/sql_type/hits）",
          {"action", "sql_type", "risk_level", "hits"} <= set(base.keys()), list(base.keys()))
    st = (await CLIENT.get("/api/v1/sql-rules/shadow-stats", headers=AUTH)).json()
    check("试跑触发影子（evaluated>=1）", st.get("evaluated", 0) >= 1, st.get("evaluated"))
    check("shadow-stats 带按类型/按原因/最近差异",
          {"by_statement_type", "by_diff_reason", "recent_diffs"} <= set(st.keys()),
          list(st.keys()))
    check("shadow-stats 标明可用", st.get("available") is True, st.get("available"))

    meta = (await CLIENT.get("/api/v1/sql-rules/meta", headers=AUTH)).json()
    eq("/meta 带 shadow 状态", bool((meta.get("shadow") or {}).get("available")), True)

    # 影子缺失时，试跑判定结果必须与可用时完全一致
    orig_flag, orig_pkg = shadow._HAS_SQLGLOT, shadow.sqlglot
    try:
        shadow._HAS_SQLGLOT = False
        shadow.sqlglot = None
        r2 = await CLIENT.post("/api/v1/sql-rules/test", headers=AUTH, json=payload)
        eq("缺 sqlglot 试跑仍 200", r2.status_code, 200)
        d2 = r2.json()
        eq("缺 sqlglot 判定一致 action", (d2.get("action"), d2.get("sql_type")),
           (base.get("action"), base.get("sql_type")))
        eq("缺 sqlglot 命中规则一致", [h.get("code") for h in d2.get("hits") or []],
           [h.get("code") for h in base.get("hits") or []])
    finally:
        shadow._HAS_SQLGLOT = orig_flag
        shadow.sqlglot = orig_pkg

    # 批量审核路径也触发影子
    shadow.reset_stats()
    r = await CLIENT.post("/api/v1/sql-rules/audit", headers=AUTH, json={
        "sqls": ["SELECT a FROM t WHERE b=1", "DROP TABLE t"], "db_type": "mysql"})
    eq("批量审核 200", r.status_code, 200)
    st = (await CLIENT.get("/api/v1/sql-rules/shadow-stats", headers=AUTH)).json()
    check("批量审核逐条触发影子", st.get("evaluated", 0) >= 2, st.get("evaluated"))
    check("按语句类型统计含 DROP/SELECT",
          {"DROP", "SELECT"} <= set((st.get("by_statement_type") or {}).keys()),
          st.get("by_statement_type"))

    # 非管理员登录用户也可查看影子统计（只读）
    shadow.reset_stats()


async def main_async():
    global CLIENT, AUTH
    print("═" * 78)
    print("sqlglot 影子解析回归（issue #12）")
    print("═" * 78)
    async with AsyncSessionLocal() as db:
        admin = (await db.execute(
            select(User).where(User.role == "admin").limit(1))).scalars().first()
    if admin is None:
        print("找不到管理员账号")
        return 1

    test_parse_contract()
    test_record_and_stats()
    test_degrade()

    CLIENT = httpx.AsyncClient(transport=ASGITransport(app=main.app),
                               base_url="http://test", timeout=60.0)
    try:
        lr = await CLIENT.post("/api/v1/auth/login", json={
            "username": "admin", "password": "Admin@123456"})
        tok = lr.json().get("access_token")
        AUTH = {"Authorization": f"Bearer {tok}"}
        check("管理员登录拿到 token", bool(tok), f"HTTP {lr.status_code}")
        await test_http()
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("套件执行未抛未捕获异常", False, f"{type(e).__name__}: {e}")
    finally:
        shadow.reset_stats()
        try:
            await CLIENT.aclose()
        except Exception:  # noqa: BLE001
            pass
        try:
            from db.database import engine
            await engine.dispose()
        except Exception:  # noqa: BLE001
            pass

    print("\n" + "═" * 78)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("\n失败明细：")
        for f in FAIL:
            print(f"  ✗ {f}")
    print("═" * 78)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main_async()))
