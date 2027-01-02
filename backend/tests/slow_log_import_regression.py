"""云 RDS 慢日志文本导入回归（issue #18）

覆盖：
    A 解析器纯函数：MySQL slow log（多行 SQL / use 库 / 缺 Query_time 坏行 /
      管理命令跳过）、阿里云 RDS CSV（中文表头 / 引号内逗号 / 坏行）、
      腾讯云 CDB CSV（秒→毫秒）与其原生格式（即 MySQL slow log）；
      auto 识别 / 不支持格式 / 表头缺失 / 无法识别格式显式报错
    B 脱敏与归因：字面量掩码（字符串/数字/十六进制/换行），指纹聚合复用
      SlowQueryAttributionService.build_attribution（digest 排名/suggestions/
      tables/conclusion/降序）
    C 接口：multipart 上传、import-text 接口拉取、import-dir 目录拉取；
      重复导入幂等（duplicate=true 且返回同一份归因）、并发重复导入只有一条落库；
      坏行统计（bad_lines + bad_samples）返回；空/全坏/不支持格式显式 400；
      文件大小与行数超限 413；目录穿越 400、未配置目录 400；列表/详情
    D 权限：普通用户无实例授权 403，授权后可导入；不存在实例 404
    E 审计：成功/失败/重复导入均有 slow_log_import 审计，且不含原始字面量

测试数据统一 `__sli_` 前缀，跑完自清理。

运行：
    cd backend && source venv/bin/activate && python tests/slow_log_import_regression.py
"""
import asyncio
import json
import logging
import os
import re
import sys
import tempfile
from pathlib import Path

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
logging.disable(logging.CRITICAL)

import httpx  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

import main  # noqa: E402
from core.config import settings  # noqa: E402
from core.security import create_access_token  # noqa: E402
from db.database import AsyncSessionLocal  # noqa: E402
from models import access, audit_log, instance, permission, user  # noqa: E402,F401
from models.audit_log import AuditLog  # noqa: E402
from models.instance import DbInstance  # noqa: E402
from models.permission import UserInstanceAccess  # noqa: E402
from models.slow_log_import import SlowLogImport  # noqa: E402
from models.user import User  # noqa: E402
from services.slow_log_import_service import (  # noqa: E402
    SlowLogImportError,
    aggregate_entries,
    mask_sql_literals,
    parse_slow_log,
)

TAG = "__sli_"
PASS, FAIL = [], []

MYSQL_SAMPLE = """# Time: 2024-01-01T10:00:00.123456Z
# User@Host: app[app] @ 10.0.0.5 [10.0.0.5]  Id: 42
# Query_time: 1.234567  Lock_time: 0.000123 Rows_sent: 10  Rows_examined: 1000
SET timestamp=1704103200;
use shop;
SELECT * FROM orders
  WHERE id = 123 AND note = 'hello-secret';
# Time: 240101 10:01:00
# Query_time: 0.500000  Lock_time: 0.000000 Rows_sent: 1  Rows_examined: 5000
SELECT name FROM users WHERE phone = '13800138000';
# Time: 240101 10:02:00
# Query_time: 0.100000  Lock_time: 0.000000 Rows_sent: 1  Rows_examined: 10
use otherdb;
SELECT 1;
# Time: 240101 10:03:00
# administrator command: Quit;
# Time: 240101 10:04:00
SELECT * FROM missing_header;
"""

ALIYUN_SAMPLE = """SQL开始时间,执行时长(毫秒),返回行数,扫描行数,数据库,客户端IP,用户名,SQL语句
2024-01-01 10:00:00,1234.5,10,1000,shop,1.2.3.4,root,"SELECT * FROM orders WHERE id = 1 AND note = 'a,b'"
badrow,not-a-number,1,2,shop,1.2.3.4,root,"SELECT 1"
2024-01-01 10:00:02,200,3,300,shop,1.2.3.4,root,"SELECT id FROM orders WHERE status = 'paid'"
2024-01-01 10:00:03,50.5,1,20,shop,1.2.3.4,root,"UPDATE orders SET status = 'done' WHERE id = 9"
"""

ALIYUN_EN_SAMPLE = """ExecutionStartTime,QueryTime(ms),RowsSent,RowsExamined,DBName,HostAddress,UserName,SQLText
2024-01-01 10:00:00,800,5,500,shop,10.0.0.9,app,"SELECT count(*) FROM users WHERE id = 7"
"""

TENCENT_CSV_SAMPLE = """时间\tSQL语句\t执行时长(秒)\t返回行数\t扫描行数\t数据库
2024-01-01 10:00:00\tSELECT count(*) FROM users WHERE id=1\t0.8\t1\t100\tapp
2024-01-01 10:00:01\tSELECT * FROM users WHERE id=2\t0.2\t1\t1\tapp
"""


def check(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name:58s} {str(detail)[:70]}")


def eq(name: str, got, expect) -> None:
    check(name, got == expect, f"got={got!r} expect={expect!r}")


# ══ A/B. 纯函数 ═════════════════════════════════════════════════════════
def test_pure():
    print("\n[A] 解析器：MySQL slow log / 阿里云 RDS / 腾讯云 CDB")
    r = parse_slow_log(MYSQL_SAMPLE, "auto")
    eq("A1 MySQL 自动识别", r["format"], "mysql_slow")
    eq("A2 MySQL 有效条目 3 条", len(r["entries"]), 3)
    eq("A3 MySQL 坏行统计（缺 Query_time 头）", r["bad_lines"], 1)
    check("A4 MySQL 坏行带行号与原因",
          r["bad_samples"] and r["bad_samples"][0]["line"] >= 1 and "Query_time" in r["bad_samples"][0]["reason"],
          r["bad_samples"])
    e0 = r["entries"][0]
    check("A5 MySQL 多行 SQL 合并", "notes" not in e0["sql"] and "\n" in e0["sql"]
          and e0["sql"].startswith("SELECT * FROM orders"), e0["sql"][:60])
    eq("A6 MySQL 耗时秒转毫秒", round(e0["query_time_ms"], 2), 1234.57)
    eq("A7 MySQL 库名（use 语句）", e0["database"], "shop")
    check("A8 MySQL 用户/主机/时间/扫描返回行",
          e0["user"] == "app" and e0["host"] == "10.0.0.5"
          and e0["timestamp"] == "2024-01-01 10:00:00"
          and e0["rows_sent"] == 10 and e0["rows_examined"] == 1000, e0)
    check("A9 MySQL 管理命令不当作慢 SQL", all("Quit" not in e["sql"] for e in r["entries"]))
    check("A10 MySQL 原始字面量只在内存（未脱敏的解析结果）",
          "13800138000" in r["entries"][1]["sql"])

    r2 = parse_slow_log(ALIYUN_SAMPLE, "auto")
    eq("B1 阿里云 CSV 自动识别", r2["format"], "aliyun_rds")
    eq("B2 阿里云有效条目 3 条", len(r2["entries"]), 3)
    eq("B3 阿里云坏行 1 条", r2["bad_lines"], 1)
    check("B4 阿里云坏行样例含原因", r2["bad_samples"] and "耗时" in r2["bad_samples"][0]["reason"],
          r2["bad_samples"])
    check("B5 阿里云引号内逗号不拆列", "note = 'a,b'" in r2["entries"][0]["sql"],
          r2["entries"][0]["sql"])
    eq("B6 阿里云毫秒耗时保持", r2["entries"][0]["query_time_ms"], 1234.5)
    eq("B7 阿里云字段映射", (r2["entries"][1]["rows_examined"], r2["entries"][1]["rows_sent"],
                              r2["entries"][1]["database"], r2["entries"][1]["user"],
                              r2["entries"][1]["host"]),
       (300, 3, "shop", "root", "1.2.3.4"))
    r2b = parse_slow_log(ALIYUN_EN_SAMPLE, "aliyun_rds")
    eq("B8 阿里云英文表头解析", len(r2b["entries"]), 1)
    eq("B9 英文表头字段", (r2b["entries"][0]["database"], r2b["entries"][0]["rows_sent"],
                            r2b["entries"][0]["query_time_ms"]), ("shop", 5, 800.0))

    r3 = parse_slow_log(TENCENT_CSV_SAMPLE, "auto")
    eq("B10 腾讯云 CSV 自动识别", r3["format"], "tencent_cdb")
    eq("B11 腾讯云有效条目 2 条", len(r3["entries"]), 2)
    eq("B12 腾讯云秒转毫秒", r3["entries"][0]["query_time_ms"], 800.0)
    r3n = parse_slow_log(MYSQL_SAMPLE, "tencent_cdb")
    check("B13 腾讯云原生格式（MySQL slow log）可解析", len(r3n["entries"]) == 3, len(r3n["entries"]))

    for name, text, fmt, code in [
        ("B14 未知格式显式报错", MYSQL_SAMPLE, "oracle", "UNSUPPORTED_FORMAT"),
        ("B15 无法识别内容显式报错", "hello world\nthis is not slow log\n", "auto", "FORMAT_NOT_RECOGNIZED"),
        ("B16 CSV 表头缺列显式报错", "foo,bar\n1,2\n", "aliyun_rds", "HEADER_INVALID"),
        ("B17 显式 mysql_slow 遇到非慢日志报错", "a,b\n1,2\n", "mysql_slow", "FORMAT_NOT_RECOGNIZED"),
    ]:
        try:
            parse_slow_log(text, fmt)
            check(name, False, "未抛错")
        except SlowLogImportError as e:
            eq(name, e.code, code)

    print("\n[脱敏/归因复用]")
    masked = mask_sql_literals("SELECT * FROM t\n WHERE a=123 AND b='secret' AND c=0xAF AND d=3.14")
    check("B18 字面量全部掩码", "123" not in masked and "secret" not in masked
          and "0xAF" not in masked and "3.14" not in masked, masked)
    check("B19 掩码保留结构", masked.startswith("SELECT * FROM t WHERE a=? AND b='?'"),
          masked)

    entries = r2["entries"] + r["entries"] + r3["entries"]
    agg = aggregate_entries(entries, instance_id=1, instance_name="inst", db_type="mysql",
                            fmt="aliyun_rds", limit=50)
    items = agg["items"]
    check("B20 归因输出结构复用（items/tables/conclusion/suggestions）",
          all(k in agg for k in ("items", "tables", "conclusion", "total_exec_ms",
                                 "total_sql_fingerprints", "source"))
          and all("suggestions" in it and "digest" in it for it in items), agg.keys())
    check("B21 按总耗时降序", [it["total_ms"] for it in items] == sorted(
        [it["total_ms"] for it in items], reverse=True),
        [it["total_ms"] for it in items])
    check("B22 digest 为 16 位十六进制", all(re.match(r"^[0-9a-f]{16}$", it["digest"]) for it in items))
    check("B23 返回内容已脱敏", "13800138000" not in json.dumps(agg, ensure_ascii=False)
          and "hello-secret" not in json.dumps(agg, ensure_ascii=False))
    check("B24 指纹聚合：不同字面量归一到同一指纹", all(
        "SELECT count(*) FROM users WHERE id=?" in it["fingerprint"]
        or "SELECT count(*) FROM users WHERE id = ?" in it["fingerprint"]
        for it in items if "users" in it["fingerprint"] and "count" in it["fingerprint"]))
    same = [it for it in items if "count(*) FROM users" in it["fingerprint"]]
    check("B25 含 count(*) 的用户表指纹存在", len(same) >= 1, [x["fingerprint"] for x in same])
    # 同指纹累加：字面量不同但结构一致必须合并成一条
    pair = aggregate_entries(
        [
            {"sql": "SELECT * FROM t WHERE id = 1", "query_time_ms": 10.0, "timestamp": "2024-01-01 10:00:00",
             "database": "d", "rows_examined": 5, "rows_sent": 1},
            {"sql": "SELECT * FROM t WHERE id = 2", "query_time_ms": 20.0, "timestamp": "2024-01-01 10:00:05",
             "database": "d", "rows_examined": 7, "rows_sent": 2},
        ],
        instance_id=1, instance_name="i", db_type="mysql", fmt="mysql_slow", limit=10,
    )
    pitems = pair["items"]
    check("B25b 相同指纹合并为一条",
          len(pitems) == 1 and pitems[0]["calls"] == 2 and pitems[0]["total_ms"] == 30.0
          and pitems[0]["avg_ms"] == 15.0 and pitems[0]["rows_examined"] == 12
          and pitems[0]["first_seen"] == "2024-01-01 10:00:00"
          and pitems[0]["last_seen"] == "2024-01-01 10:00:05",
          pitems[0] if pitems else None)
    check("B26 表维度聚合含 orders/users", {t["table"] for t in agg["tables"]} >= {"orders", "users"},
          [t["table"] for t in agg["tables"]])
    check("B27 限 limit 时给出警告", aggregate_entries(entries, instance_id=1, instance_name="i",
                                                    db_type="mysql", fmt="mysql_slow", limit=1)["warnings"])


# ══ C/D/E. 服务与接口 ═══════════════════════════════════════════════════
async def mk_user(db, suffix: str, role: str) -> User:
    from core.security import get_password_hash
    u = User(username=f"{TAG}{suffix}", email=f"{TAG}{suffix}@test.local",
             hashed_password=get_password_hash("Passw0rd!aa"), role=role,
             auth_source="local", is_active=True, token_version=0)
    db.add(u)
    await db.flush()
    return u


def tok(u: User) -> dict:
    return {"Authorization": f"Bearer {create_access_token({'sub': str(u.id)}, token_version=0)}"}


async def cleanup():
    async with AsyncSessionLocal() as db:
        inst_ids = list((await db.execute(
            select(DbInstance.id).where(DbInstance.name.like(f"{TAG}%"))
        )).scalars().all())
        user_ids = list((await db.execute(
            select(User.id).where(User.username.like(f"{TAG}%"))
        )).scalars().all())
        if inst_ids:
            await db.execute(delete(SlowLogImport).where(SlowLogImport.instance_id.in_(inst_ids)))
            await db.execute(delete(UserInstanceAccess).where(UserInstanceAccess.instance_id.in_(inst_ids)))
        if user_ids:
            await db.execute(delete(AuditLog).where(AuditLog.user_id.in_(user_ids)))
        if inst_ids:
            await db.execute(delete(DbInstance).where(DbInstance.id.in_(inst_ids)))
        if user_ids:
            await db.execute(delete(User).where(User.id.in_(user_ids)))
        await db.commit()


async def main_test():
    await cleanup()
    async with AsyncSessionLocal() as db:
        admin = await mk_user(db, "admin", "admin")
        owner = await mk_user(db, "owner", "user")
        other = await mk_user(db, "other", "user")
        inst = DbInstance(name=f"{TAG}inst", db_type="mysql", host="127.0.0.1", port=3306,
                          username="root", password_encrypted="", database="shop",
                          env="dev", created_by=admin.id, limit=200)
        db.add(inst)
        await db.flush()
        inst_id = inst.id
        await db.commit()
        admin_h, owner_h, other_h = tok(admin), tok(owner), tok(other)
        admin_id = admin.id
        owner_id = owner.id

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                 base_url="http://t", timeout=60) as c:
        print("\n[C] 上传 / 接口拉取 / 幂等 / 坏行")
        files = {"file": ("aliyun.csv", ALIYUN_SAMPLE.encode("utf-8"), "text/csv")}
        data = {"instance_id": str(inst_id), "format": "auto", "limit": "10"}
        r = await c.post("/api/v1/aiops/slow-sql/import", headers=admin_h, files=files, data=data)
        eq("C1 阿里云文件上传 200", r.status_code, 200)
        d = r.json()
        check("C2 返回格式与条目/坏行",
              d["format"] == "aliyun_rds" and d["total_entries"] == 3 and d["bad_lines"] == 1
              and d["duplicate"] is False, {k: d.get(k) for k in ("format", "total_entries", "bad_lines")})
        check("C3 坏行样例在结果中返回",
              isinstance(d["bad_samples"], list) and d["bad_samples"]
              and "reason" in d["bad_samples"][0] and d["bad_samples"][0].get("line"),
              d["bad_samples"])
        att = d["attribution"]
        check("C4 归因含 digest 排名且降序",
              att["items"] and att["items"][0]["digest"] and
              [x["total_ms"] for x in att["items"]] == sorted([x["total_ms"] for x in att["items"]], reverse=True),
              [(x["digest"], x["total_ms"]) for x in att["items"]])
        check("C5 归因来源标明导入", att["source"].startswith("slow_log_import:"), att["source"])
        check("C6 响应已脱敏（无原始字面量）", "a,b" not in json.dumps(d, ensure_ascii=False)
              and "2024-01-01 10:00:00,1234.5" not in json.dumps(d, ensure_ascii=False))
        first_id = d["import_id"]

        r = await c.post("/api/v1/aiops/slow-sql/import", headers=admin_h,
                         files={"file": ("aliyun.csv", ALIYUN_SAMPLE.encode("utf-8"), "text/csv")},
                         data=data)
        eq("C7 重复上传仍 200", r.status_code, 200)
        d2 = r.json()
        check("C8 重复导入标记 duplicate 并指向首条",
              d2["duplicate"] is True and d2["duplicate_of"] == first_id
              and d2["import_id"] == first_id, (d2.get("duplicate"), d2.get("duplicate_of")))
        eq("C9 重复导入返回同一份归因", d2["attribution"]["items"], att["items"])
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(select(SlowLogImport).where(
                SlowLogImport.instance_id == inst_id))).scalars().all()
            eq("C10 重复导入不新增记录", len(rows), 1)

        r = await c.post("/api/v1/aiops/slow-sql/import-text", headers=admin_h,
                         json={"instance_id": inst_id, "content": MYSQL_SAMPLE,
                               "filename": "slow.log", "format": "auto"})
        eq("C11 接口拉取（import-text）MySQL 日志 200", r.status_code, 200)
        dm = r.json()
        check("C12 MySQL 日志解析结果",
              dm["format"] == "mysql_slow" and dm["total_entries"] == 3 and dm["bad_lines"] == 1, dm)
        r = await c.post("/api/v1/aiops/slow-sql/import-text", headers=admin_h,
                         json={"instance_id": inst_id, "content": MYSQL_SAMPLE, "format": "auto"})
        check("C13 同内容接口重复导入幂等", r.json().get("duplicate") is True)

        r = await c.post("/api/v1/aiops/slow-sql/import-text", headers=admin_h,
                         json={"instance_id": inst_id, "content": TENCENT_CSV_SAMPLE,
                               "filename": "tencent.tsv", "format": "auto"})
        eq("C14 腾讯云 CSV 导入 200", r.status_code, 200)
        dt = r.json()
        check("C15 腾讯云解析结果", dt["format"] == "tencent_cdb" and dt["total_entries"] == 2
              and dt["bad_lines"] == 0, dt.get("format"))
        check("C16 腾讯云耗时换算与排序",
              dt["attribution"]["items"][0]["total_ms"] == 800.0,
              dt["attribution"]["items"][0]["total_ms"])

        # 坏文件 / 不支持格式：显式 400 且不落库
        async with AsyncSessionLocal() as db:
            before = len((await db.execute(select(SlowLogImport).where(
                SlowLogImport.instance_id == inst_id))).scalars().all())
        r = await c.post("/api/v1/aiops/slow-sql/import-text", headers=admin_h,
                         json={"instance_id": inst_id, "content": "hello world\nnot a log\n"})
        eq("C17 无法识别内容 400", r.status_code, 400)
        eq("C18 错误码 FORMAT_NOT_RECOGNIZED",
           (r.json().get("detail") or {}).get("code"), "FORMAT_NOT_RECOGNIZED")
        r = await c.post("/api/v1/aiops/slow-sql/import-text", headers=admin_h,
                         json={"instance_id": inst_id, "content": ALIYUN_SAMPLE, "format": "oracle"})
        eq("C19 不支持格式 400", r.status_code, 400)
        eq("C20 错误码 UNSUPPORTED_FORMAT",
           (r.json().get("detail") or {}).get("code"), "UNSUPPORTED_FORMAT")
        bad_csv = "SQL开始时间,执行时长(毫秒),SQL语句\n2024-01-01 10:00:00,xx,\"SELECT 1\"\n"
        r = await c.post("/api/v1/aiops/slow-sql/import-text", headers=admin_h,
                         json={"instance_id": inst_id, "content": bad_csv})
        eq("C21 全部坏行 400", r.status_code, 400)
        det = r.json().get("detail") or {}
        check("C22 坏行统计随错误返回",
              det.get("code") == "NO_VALID_ENTRIES" and det.get("bad_lines") == 1
              and det.get("bad_samples"), det)
        async with AsyncSessionLocal() as db:
            after = len((await db.execute(select(SlowLogImport).where(
                SlowLogImport.instance_id == inst_id))).scalars().all())
            eq("C23 失败导入不落记录", after, before)

        # 上限
        old_bytes, old_lines = settings.SLOW_LOG_IMPORT_MAX_BYTES, settings.SLOW_LOG_IMPORT_MAX_LINES
        try:
            settings.SLOW_LOG_IMPORT_MAX_BYTES = 80
            r = await c.post("/api/v1/aiops/slow-sql/import-text", headers=admin_h,
                             json={"instance_id": inst_id, "content": MYSQL_SAMPLE})
            eq("C24 超过大小上限 413", r.status_code, 413)
            eq("C25 错误码 FILE_TOO_LARGE",
               (r.json().get("detail") or {}).get("code"), "FILE_TOO_LARGE")
            settings.SLOW_LOG_IMPORT_MAX_BYTES = old_bytes
            settings.SLOW_LOG_IMPORT_MAX_LINES = 2
            r = await c.post("/api/v1/aiops/slow-sql/import-text", headers=admin_h,
                             json={"instance_id": inst_id, "content": MYSQL_SAMPLE})
            eq("C26 超过行数上限 413", r.status_code, 413)
            eq("C27 错误码 LINE_LIMIT_EXCEEDED",
               (r.json().get("detail") or {}).get("code"), "LINE_LIMIT_EXCEEDED")
        finally:
            settings.SLOW_LOG_IMPORT_MAX_BYTES = old_bytes
            settings.SLOW_LOG_IMPORT_MAX_LINES = old_lines

        # 目录拉取
        with tempfile.TemporaryDirectory(prefix="dbm_sli_") as tmp:
            root = Path(tmp) / "logs"
            (root / "sub").mkdir(parents=True)
            (root / "a_aliyun.csv").write_text(
                ALIYUN_SAMPLE.replace("a,b", "dir-secret,b"), encoding="utf-8")
            (root / "b_bad.log").write_text("garbage line\n", encoding="utf-8")
            (root / "ignore.bin").write_bytes(b"\x00\x01")
            (root / "sub" / "nested.log").write_text(
                MYSQL_SAMPLE.replace("hello-secret", "nested-secret"), encoding="utf-8")
            old_dir = settings.SLOW_LOG_IMPORT_DIR
            try:
                settings.SLOW_LOG_IMPORT_DIR = ""
                r = await c.post("/api/v1/aiops/slow-sql/import-dir", headers=admin_h,
                                 json={"instance_id": inst_id, "directory": "."})
                eq("C28 未配置目录根 400", r.status_code, 400)
                eq("C29 错误码 IMPORT_DIR_NOT_CONFIGURED",
                   (r.json().get("detail") or {}).get("code"), "IMPORT_DIR_NOT_CONFIGURED")

                settings.SLOW_LOG_IMPORT_DIR = str(root)
                r = await c.post("/api/v1/aiops/slow-sql/import-dir", headers=admin_h,
                                 json={"instance_id": inst_id, "directory": "."})
                eq("C30 目录拉取 200", r.status_code, 200)
                dd = r.json()
                check("C31 目录只处理 .log/.txt/.csv 且逐个报告结果",
                      dd["total_files"] == 2 and dd["imported"] == 1 and dd["duplicates"] == 0
                      and dd["failed"] == 1
                      and len(dd["results"]) == 2
                      and any(x["ok"] and not x["duplicate"] for x in dd["results"])
                      and any(not x["ok"] and x["error"] == "FORMAT_NOT_RECOGNIZED" for x in dd["results"]),
                      dd)
                r = await c.post("/api/v1/aiops/slow-sql/import-dir", headers=admin_h,
                                 json={"instance_id": inst_id, "directory": "sub"})
                eq("C32 子目录拉取 200", r.status_code, 200)
                check("C33 子目录导入新文件", r.json()["imported"] == 1 and r.json()["failed"] == 0,
                      r.json())
                r = await c.post("/api/v1/aiops/slow-sql/import-dir", headers=admin_h,
                                 json={"instance_id": inst_id, "directory": "../"})
                eq("C34 路径穿越 400", r.status_code, 400)
                eq("C35 错误码 PATH_OUTSIDE_ALLOWED_DIR",
                   (r.json().get("detail") or {}).get("code"), "PATH_OUTSIDE_ALLOWED_DIR")
                empty = root / "empty"
                empty.mkdir()
                r = await c.post("/api/v1/aiops/slow-sql/import-dir", headers=admin_h,
                                 json={"instance_id": inst_id, "directory": "empty"})
                eq("C36 无匹配文件 400", r.status_code, 400)
                eq("C37 错误码 NO_FILES_FOUND",
                   (r.json().get("detail") or {}).get("code"), "NO_FILES_FOUND")
            finally:
                settings.SLOW_LOG_IMPORT_DIR = old_dir

        # 并发重复导入：唯一键兜底，仅一条落库
        unique_content = MYSQL_SAMPLE.replace("hello-secret", "concurrent-secret-2027")
        body = {"instance_id": inst_id, "content": unique_content, "filename": "concurrent.log"}
        r1, r2 = await asyncio.gather(
            c.post("/api/v1/aiops/slow-sql/import-text", headers=admin_h, json=body),
            c.post("/api/v1/aiops/slow-sql/import-text", headers=admin_h, json=body),
        )
        eq("C38 并发重复导入均 200", (r1.status_code, r2.status_code), (200, 200))
        flags = sorted([r1.json().get("duplicate"), r2.json().get("duplicate")])
        check("C39 并发导入仅一次新写入一次重复", flags == [False, True], flags)
        check("C40 并发结果指向同一记录",
              r1.json().get("import_id") == r2.json().get("import_id"),
              (r1.json().get("import_id"), r2.json().get("import_id")))
        async with AsyncSessionLocal() as db:
            cnt = len((await db.execute(select(SlowLogImport).where(
                SlowLogImport.instance_id == inst_id,
                SlowLogImport.filename == "concurrent.log"))).scalars().all())
            eq("C41 并发导入只落一条记录", cnt, 1)

        # 列表 / 详情
        r = await c.get(f"/api/v1/aiops/slow-sql/imports", headers=admin_h,
                        params={"instance_id": inst_id})
        eq("C42 导入历史列表 200", r.status_code, 200)
        check("C43 列表含多条导入记录", r.json()["total"] >= 4, r.json()["total"])
        r = await c.get(f"/api/v1/aiops/slow-sql/imports/{first_id}", headers=admin_h)
        eq("C44 导入详情 200", r.status_code, 200)
        check("C45 详情含归因与坏行",
              r.json().get("attribution", {}).get("items") and r.json().get("bad_samples"),
              r.json().keys())
        r = await c.get("/api/v1/aiops/slow-sql/imports/99999999", headers=admin_h)
        eq("C46 不存在导入记录 404", r.status_code, 404)

        print("\n[D] 权限（IDOR）")
        r = await c.post("/api/v1/aiops/slow-sql/import-text", headers=other_h,
                         json={"instance_id": inst_id, "content": ALIYUN_SAMPLE})
        eq("D1 无实例授权导入 403", r.status_code, 403)
        r = await c.get("/api/v1/aiops/slow-sql/imports", headers=other_h,
                        params={"instance_id": inst_id})
        eq("D2 无授权查导入历史 403", r.status_code, 403)
        r = await c.get(f"/api/v1/aiops/slow-sql/imports/{first_id}", headers=other_h)
        eq("D3 无授权查导入详情 403", r.status_code, 403)
        r = await c.post("/api/v1/aiops/slow-sql/import-text", headers=admin_h,
                         json={"instance_id": 99999999, "content": ALIYUN_SAMPLE})
        eq("D4 实例不存在 404", r.status_code, 404)

        async with AsyncSessionLocal() as db:
            db.add(UserInstanceAccess(user_id=other.id, instance_id=inst_id,
                                      databases='["shop"]', permission_type="read",
                                      granted_by=admin_id))
            await db.commit()
        r = await c.post("/api/v1/aiops/slow-sql/import-text", headers=other_h,
                         json={"instance_id": inst_id,
                               "content": MYSQL_SAMPLE.replace("hello-secret", "granted-user-secret")})
        eq("D5 授权后可导入 200", r.status_code, 200)
        r = await c.get("/api/v1/aiops/slow-sql/imports", headers=other_h)
        eq("D6 普通用户无 instance_id 列表 200", r.status_code, 200)
        check("D7 普通用户列表只含授权实例记录",
              all(x["instance_id"] == inst_id for x in r.json()["items"])
              and r.json()["total"] >= 1, r.json()["total"])

        print("\n[E] 审计")
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(
                select(AuditLog).where(AuditLog.user_id == admin_id,
                                       AuditLog.action_type == "slow_log_import")
                .order_by(AuditLog.id)
            )).scalars().all()
        detail_all = "\n".join(x.detail or "" for x in rows)
        succ = [x for x in rows if x.status == "success"]
        fail = [x for x in rows if x.status == "fail"]
        check("E1 成功导入有审计", len(succ) >= 4, len(succ))
        check("E2 失败导入有审计", len(fail) >= 4, len(fail))
        check("E3 审计含格式/条目/坏行/sha 摘要",
              any("格式 aliyun_rds" in (x.detail or "") and "坏行 1 条" in (x.detail or "")
                  and "sha256" in (x.detail or "") for x in succ),
              [x.detail for x in succ][:1])
        check("E4 重复导入有审计标记", any("重复导入" in (x.detail or "") for x in succ))
        check("E5 审计不含原始字面量/SQL 文本",
              "13800138000" not in detail_all and "hello-secret" not in detail_all
              and "SELECT *" not in detail_all)

    await cleanup()


if __name__ == "__main__":
    test_pure()
    asyncio.run(main_test())
    print(f"\n通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：")
        for f in FAIL:
            print("  -", f)
        sys.exit(1)
