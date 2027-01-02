"""CI 只读 SQL 批量审核回归（issue #13）

覆盖：
    A 纯函数：SQL 脚本切分（注释/字面量分号）、未闭合引号/括号/未知语句类型、
      空来源；MyBatis XML 抽取（动态标签/where/set/foreach/include/choose）、
      坏 XML 与无语句块报错；来源类型识别
    B HTTP：内联/文件/.sql/MyBatis 批量审核，逐条 action/hits，
      summary 计数与 overall_action；summary 格式
    C 边界与失败面：空文件、坏 XML、语法错误、未知语句类型都标 error 不静默通过；
      文件大小/语句总数/空请求/非法 format → 400
    D 审计：action_type=sql_audit 落审计（谁/文件/结论），不落 SQL 原文
    E Token 作用域：只读 Token 可调用；实例范围不符 403（含大请求体）

运行：
    cd backend && source venv/bin/activate && python tests/ci_sql_audit_regression.py
"""
import asyncio
import json
import logging
import os
import sys

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.disable(logging.CRITICAL)

import httpx  # noqa: E402
from httpx import ASGITransport  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

import main  # noqa: E402
from core.config import settings  # noqa: E402
from db.database import AsyncSessionLocal  # noqa: E402
from models import access, audit_log, instance, sql_rule, user  # noqa: E402, F401
from models.audit_log import AuditLog  # noqa: E402
from models.instance import DbInstance  # noqa: E402
from models.user import User  # noqa: E402
from services import sql_audit_scan as scan  # noqa: E402
from services import token_service  # noqa: E402

TAG = "__cia_"
PASS, FAIL = [], []
ADMIN = None
CLIENT = None
AUTH = None


def check(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name:58s} {str(detail)[:70]}")


def eq(name: str, got, expect) -> None:
    check(name, got == expect, f"got={got} expect={expect}")


# ── A. 纯函数 ────────────────────────────────────────────────────────────

def test_split_and_syntax():
    stmts, err = scan.split_sql_script(
        "SELECT 1; -- 注释里的 ; 不算\nUPDATE t SET a='x;y' WHERE id=1; /* ; */ DROP TABLE b;")
    eq("按分号切分且跳过字面量/注释内分号", len(stmts), 3)
    eq("未闭合引号：脚本切分给出错误",
       bool(scan.split_sql_script("SELECT 'oops; SELECT 2")[1]), True)
    eq("未闭合块注释：给出错误",
       bool(scan.split_sql_script("SELECT 1 /* never closed")[1]), True)
    eq("转义单引号不作为闭合", len(scan.split_sql_script("SELECT 'it''s;ok'; SELECT 2")[0]), 2)

    eq("括号配平通过", scan._syntax_issue("SELECT (1 + 2)"), None)
    check("括号未闭合报错", "括号" in (scan._syntax_issue("SELECT (1 + 2") or ""),
          scan._syntax_issue("SELECT (1 + 2"))
    check("右括号多报错", "括号" in (scan._syntax_issue("SELECT 1)") or ""),
          scan._syntax_issue("SELECT 1)"))
    eq("字面量里的括号不计入", scan._syntax_issue("SELECT '((('"), None)
    check("未知语句类型报错", "无法识别" in (scan._syntax_issue("FOO BAR baz") or ""),
          scan._syntax_issue("FOO BAR baz"))
    eq("常见运维语句不误报", scan._syntax_issue("SHOW TABLES"), None)
    eq("WITH 不误报", scan._syntax_issue("WITH x AS (SELECT 1) SELECT * FROM x"), None)

    item = scan.analyze_statement("DROP TABLE t", 1)
    eq("单条分析命中 require_approval", item["action"], "require_approval")
    eq("单条分析带 sql_type", item["sql_type"], "DROP")
    check("单条分析带命中规则", len(item["hits"]) >= 1, item["hits"])
    item = scan.analyze_statement("FOO BAR", 2)
    eq("单条未知语句 action=error", item["action"], "error")
    check("错误信息可读", "无法识别" in (item["error"] or ""), item["error"])


def test_mybatis_extract():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE mapper PUBLIC "-//mybatis.org//DTD Mapper 3.0//EN"
  "http://mybatis.org/dtd/mybatis-3-mapper.dtd">
<mapper namespace="demo.UserMapper">
  <sql id="cols">id, name</sql>
  <select id="findUsers" resultType="User">
    SELECT <include refid="cols"/> FROM users
    <where>
      <if test="name != null and name != ''">AND name = #{name}</if>
      <choose>
        <when test="id != null">AND id = #{id}</when>
        <otherwise>AND active = 1</otherwise>
      </choose>
    </where>
    <if test="ids != null">
      AND id IN
      <foreach collection="ids" item="it" open="(" separator="," close=")">#{it}</foreach>
    </if>
  </select>
  <update id="upd">
    UPDATE users
    <set><if test="name != null">name = #{name},</if></set>
    WHERE id = #{id}
  </update>
  <delete id="del">DELETE FROM users <where><if test="id != null">id = #{id}</if></where></delete>
  <insert id="ins">INSERT INTO users (id, name) VALUES (#{id}, #{name})</insert>
</mapper>
"""
    frags = scan.extract_mybatis_statements(xml)
    eq("抽取 4 条语句", len(frags), 4)
    by_id = {f["id"]: f for f in frags}
    eq("select 被抽取", "findUsers" in by_id, True)
    sel = by_id["findUsers"]["sql"]
    check("include 被内联", "id, name" in sel and "include:" not in sel, sel)
    check("where 标签转成 WHERE", " WHERE " in sel.upper(), sel)
    check("if 标签去掉保留条件", "name" in sel and "<if" not in sel, sel)
    check("choose 两支都展开", "active = 1" in sel and "id =" in sel, sel)
    check("foreach 展开 open/close", "IN (" in sel.upper() and ")" in sel, sel)
    upd = by_id["upd"]["sql"]
    check("set 标签转成 SET 且去尾逗号", " SET NAME" in upd.upper()
          and "," not in upd.upper().split("SET", 1)[1].split("WHERE")[0].strip(), upd)
    check("delete 的 where 转成 WHERE", "WHERE" in by_id["del"]["sql"].upper(), by_id["del"]["sql"])

    for label, bad in [
        ("空字符串", ""),
        ("坏 XML", "<mapper><select id='x'>SELECT 1</mapper>"),
        ("无语句块", "<mapper><sql id='a'>SELECT 1</sql></mapper>"),
        ("根是普通文本", "not xml at all"),
    ]:
        try:
            scan.extract_mybatis_statements(bad)
            check(f"MyBatis 抽取失败不静默：{label}", False, "未抛异常")
        except ValueError as e:
            check(f"MyBatis 抽取失败不静默：{label}", bool(str(e)), str(e)[:50])

    eq("扩展名识别 .sql", scan.detect_kind("a.sql", "", None), "sql")
    eq("扩展名识别 .xml", scan.detect_kind("a.xml", "", None), "mybatis")
    eq("内容识别 mapper", scan.detect_kind("a.txt", "<mapper><select id='x'>", None), "mybatis")
    eq("显式 kind 优先", scan.detect_kind("a.xml", "<mapper>", "sql"), "sql")
    eq("未知 kind 回退自动识别", scan.detect_kind("a.sql", "", "bogus"), "sql")


# ── B/C/D/E. HTTP ─────────────────────────────────────────────────────────

async def test_http():
    # ── 内联 SQL ──
    r = await CLIENT.post("/api/v1/sql-rules/audit", headers=AUTH, json={
        "sqls": ["DROP TABLE users", "SELECT * FROM users WHERE id=1"],
        "db_type": "mysql", "format": "json"})
    eq("内联批量审核 200", r.status_code, 200)
    d = r.json()
    eq("整体动作取最严 require_approval", d.get("overall_action"), "require_approval")
    eq("逐条结果 2 条", len(d.get("items") or []), 2)
    eq("第 1 条 require_approval", d["items"][0]["action"], "require_approval")
    eq("第 1 条类型 DROP", d["items"][0]["sql_type"], "DROP")
    check("第 1 条带命中规则与建议",
          bool(d["items"][0]["hits"]) and "suggestion" in d["items"][0]["hits"][0],
          d["items"][0]["hits"][:1])
    eq("第 2 条 pass", d["items"][1]["action"], "pass")
    eq("summary 计数", (d["summary"].get("require_approval"), d["summary"].get("pass")),
       (1, 1))
    check("summary_text 含结论", "REQUIRE_APPROVAL" in (d.get("summary_text") or ""),
          d.get("summary_text"))
    eq("预览长度受限", all(len(it["sql_preview"]) <= scan.PREVIEW_MAX_CHARS
                          for it in d["items"]), True)

    # ── .sql 文件 ──
    sql_file = (
        "-- 部署脚本\n"
        "ALTER TABLE users ADD COLUMN age INT;\n"
        "DELETE FROM users WHERE id = 1;\n"
        "DELETE FROM users;\n"
    )
    r = await CLIENT.post("/api/v1/sql-rules/audit", headers=AUTH, json={
        "files": [{"filename": f"{TAG}deploy.sql", "content": sql_file}], "format": "json"})
    eq(".sql 文件审核 200", r.status_code, 200)
    d = r.json()
    eq(".sql 文件切出 3 条", len(d.get("items") or []), 3)
    check("带 WHERE 的 DELETE 为 pass",
          d["items"][1]["action"] == "pass", d["items"][1])
    eq("无 WHERE 的 DELETE 判 require_approval", d["items"][2]["action"], "require_approval")
    eq("sources 记录来源", [(s["source"], s["kind"]) for s in d.get("sources") or []],
       [(f"{TAG}deploy.sql", "sql")])

    # ── MyBatis XML ──
    xml = f"""<mapper namespace="{TAG}">
  <select id="q1">SELECT id FROM t
    <where><if test="a != null">AND a = #{{a}}</if></where>
  </select>
  <delete id="d1">DELETE FROM t <where><if test="id != null">id = #{{id}}</if></where></delete>
  <update id="u1">UPDATE t <set><if test="name != null">name = #{{name}}</if></set> WHERE id = #{{id}}</update>
</mapper>"""
    r = await CLIENT.post("/api/v1/sql-rules/audit", headers=AUTH, json={
        "files": [{"filename": f"{TAG}UserMapper.xml", "content": xml}], "format": "json"})
    eq("MyBatis 文件审核 200", r.status_code, 200)
    d = r.json()
    eq("MyBatis 抽取 3 条", len(d.get("items") or []), 3)
    ids = [it.get("statement_id") for it in d["items"]]
    eq("条目带 statement_id", ids, ["q1", "d1", "u1"])
    eq("MyBatis select 非 block", d["items"][0]["action"] != "block", True)
    check("MyBatis 带 where 的 delete 含 WHERE 不误判无 where",
          "WHERE" in (d["items"][1]["sql_preview"] or "").upper(), d["items"][1]["sql_preview"])

    # ── 坏 XML / 空文件 / 语法错误 / 未知语句类型：不静默通过 ──
    r = await CLIENT.post("/api/v1/sql-rules/audit", headers=AUTH, json={
        "files": [{"filename": f"{TAG}bad.xml", "content": "<mapper><select id='x'>"}],
        "format": "json"})
    eq("坏 XML 请求 200（结果显式标 error）", r.status_code, 200)
    d = r.json()
    eq("坏 XML overall=error", d.get("overall_action"), "error")
    eq("坏 XML error 计数 1", d["summary"].get("error"), 1)
    check("坏 XML 带原因", "XML" in (d["items"][0].get("error") or ""), d["items"][0])

    r = await CLIENT.post("/api/v1/sql-rules/audit", headers=AUTH, json={
        "files": [{"filename": f"{TAG}empty.sql", "content": "  -- only comment\n /* x */ "}],
        "format": "json"})
    d = r.json()
    eq("空/纯注释文件 overall=error", d.get("overall_action"), "error")
    check("空文件带原因", "空" in (d["items"][0].get("error") or ""), d["items"][0])

    r = await CLIENT.post("/api/v1/sql-rules/audit", headers=AUTH, json={
        "sqls": ["SELECT 'unterminated", "SELECT (1 + 2", "FOO BAR baz"],
        "format": "json"})
    eq("语法错误/未知类型请求 200", r.status_code, 200)
    d = r.json()
    eq("语法错误/未知类型 overall=error", d.get("overall_action"), "error")
    eq("三项全部标 error", [it["action"] for it in d["items"]],
       ["error", "error", "error"])

    # ── summary 格式 ──
    r = await CLIENT.post("/api/v1/sql-rules/audit", headers=AUTH, json={
        "sqls": ["DROP TABLE users"], "format": "summary"})
    eq("summary 格式 200", r.status_code, 200)
    d = r.json()
    eq("summary 格式不返回 items", d.get("items"), [])
    check("summary 格式带文本", "SQL 审核结论" in (d.get("summary_text") or ""),
          d.get("summary_text"))

    # ── 边界与 400 ──
    r = await CLIENT.post("/api/v1/sql-rules/audit", headers=AUTH, json={"format": "json"})
    eq("空请求 400", r.status_code, 400)
    r = await CLIENT.post("/api/v1/sql-rules/audit", headers=AUTH, json={
        "sqls": ["SELECT 1"], "format": "xml"})
    eq("非法 format 400", r.status_code, 400)

    orig_file = settings.SQL_AUDIT_MAX_FILE_BYTES
    orig_total = settings.SQL_AUDIT_MAX_TOTAL_BYTES
    orig_stmts = settings.SQL_AUDIT_MAX_STATEMENTS
    try:
        settings.SQL_AUDIT_MAX_FILE_BYTES = 32
        r = await CLIENT.post("/api/v1/sql-rules/audit", headers=AUTH, json={
            "files": [{"filename": f"{TAG}big.sql", "content": "SELECT 1;" * 20}]})
        eq("单文件超限 400", r.status_code, 400)
        check("超限文案说明大小", "超过上限" in str(r.json().get("detail")),
              r.json().get("detail"))
        settings.SQL_AUDIT_MAX_FILE_BYTES = orig_file

        settings.SQL_AUDIT_MAX_STATEMENTS = 2
        r = await CLIENT.post("/api/v1/sql-rules/audit", headers=AUTH, json={
            "sqls": ["SELECT 1; SELECT 2; SELECT 3"]})
        eq("语句总数超限 400", r.status_code, 400)
        settings.SQL_AUDIT_MAX_STATEMENTS = orig_stmts

        settings.SQL_AUDIT_MAX_TOTAL_BYTES = 16
        r = await CLIENT.post("/api/v1/sql-rules/audit", headers=AUTH, json={
            "sqls": ["SELECT 1", "SELECT 2", "SELECT 3"]})
        eq("总大小超限 400", r.status_code, 400)
    finally:
        settings.SQL_AUDIT_MAX_FILE_BYTES = orig_file
        settings.SQL_AUDIT_MAX_TOTAL_BYTES = orig_total
        settings.SQL_AUDIT_MAX_STATEMENTS = orig_stmts

    r = await CLIENT.post("/api/v1/sql-rules/audit", headers=AUTH, json={
        "sqls": ["SELECT 1"], "instance_id": 99999999})
    eq("指定不存在的实例 404", r.status_code, 404)

    # ── D. 审计留痕 ──
    marker = f"{TAG}audited.sql"
    r = await CLIENT.post("/api/v1/sql-rules/audit", headers=AUTH, json={
        "files": [{"filename": marker, "content": "DROP TABLE users;"}],
        "format": "json"})
    eq("审计用例请求 200", r.status_code, 200)
    async with AsyncSessionLocal() as db:
        row = (await db.execute(
            select(AuditLog).where(AuditLog.action_type == "sql_audit",
                                   AuditLog.detail.like(f"%{marker}%"))
            .order_by(AuditLog.id.desc()).limit(1)
        )).scalar_one_or_none()
    check("写入 sql_audit 审计", row is not None)
    if row is not None:
        eq("审计记录操作人", row.username, ADMIN.username)
        eq("审计不落 SQL 原文", row.sql_text, None)
        check("审计含文件名与结论",
              marker in (row.detail or "") and "overall_action" in (row.detail or ""),
              (row.detail or "")[:100])

    # ── E. Token 作用域 ──
    async with AsyncSessionLocal() as db:
        plain, _tok = await token_service.create_token(
            db, ADMIN.id, f"{TAG}read_token", scopes=["read"])
        plain_inst, _tok2 = await token_service.create_token(
            db, ADMIN.id, f"{TAG}inst_token", scopes={"read": True, "instance_ids": [1]})
        await db.commit()
    r = await CLIENT.post("/api/v1/sql-rules/audit",
                          headers={"Authorization": f"Bearer {plain}"},
                          json={"sqls": ["DROP TABLE users"]})
    eq("只读 Token 可调用审核端点", r.status_code, 200)
    eq("只读 Token 结果正确", r.json().get("overall_action"), "require_approval")
    r = await CLIENT.post("/api/v1/sql-rules/audit",
                          headers={"Authorization": f"Bearer {plain_inst}"},
                          json={"sqls": ["SELECT 1"], "instance_id": 999})
    eq("实例范围外 Token 被拒 403", r.status_code, 403)

    # 大请求体（>256KB，超过守卫嗅探上限）也不能绕过实例范围校验
    big_sqls = ["SELECT 1"] * 100
    big_sqls[0] = "SELECT '" + ("x" * 300000) + "'"
    r = await CLIENT.post("/api/v1/sql-rules/audit",
                          headers={"Authorization": f"Bearer {plain_inst}"},
                          json={"sqls": big_sqls, "instance_id": 999})
    eq("大请求体实例范围校验仍生效 403", r.status_code, 403)

    async with AsyncSessionLocal() as db:
        await db.execute(delete(AuditLog).where(
            AuditLog.action_type == "sql_audit",
            AuditLog.detail.like(f"%{TAG}%"),
        ))
        await db.commit()


async def main_async():
    global ADMIN, CLIENT, AUTH
    print("═" * 78)
    print("CI SQL 批量审核回归（issue #13）")
    print("═" * 78)
    async with AsyncSessionLocal() as db:
        ADMIN = (await db.execute(
            select(User).where(User.role == "admin").limit(1))).scalars().first()
    if ADMIN is None:
        print("找不到管理员账号")
        return 1

    test_split_and_syntax()
    test_mybatis_extract()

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
