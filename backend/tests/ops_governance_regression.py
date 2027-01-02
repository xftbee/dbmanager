"""运维区治理回归（gh-ost / 归档 绕过工单 + 任务状态落库）

守的是两个「看着能跑，其实门禁被绕过」的问题：

A. 环境门禁：`/ops/{id}/ddl/start` 与 `/ops/{id}/archive/run` 会真实改表/删数据，
   此前生产实例也能由管理员直接调用，绕开「prod 写操作必须走工单」。
   现在 staging / prod（含未知环境）一律 403，且提示走工单。
B. 审计与时间轴：DDL / 归档的发起与取消都要写 `audit_logs`；发起/完成写 `change_events`。
C. gh-ost 入参：`--alter` 片段必须校验（禁堆叠/注释/危险关键字），
   gh-ost 路径只接受白名单（不能由请求指定任意二进制）。
D. 任务状态落库：DDL / 归档不再用进程内字典 —— 重启不丢、多 worker 可见；
   心跳超时的任务启动对账为 unknown / interrupted；取消后后台终态不能把状态改回去。

运行：
    cd backend && source venv/bin/activate && python tests/ops_governance_regression.py
"""
import asyncio
import logging
import os
import sys
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.disable(logging.CRITICAL)

import httpx  # noqa: E402
from httpx import ASGITransport  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

import main  # noqa: E402
from core.sql_safety import SqlSafetyError, validate_ghost_alter  # noqa: E402
from db.database import AsyncSessionLocal  # noqa: E402
from models.audit_log import AuditLog  # noqa: E402
from models.change import ChangeEvent  # noqa: E402
from models.instance import DbInstance  # noqa: E402
from models.ops import OpsTask  # noqa: E402
from models.user import User  # noqa: E402
from services.archive_service import ArchiveService  # noqa: E402
from services.ddl_service import DDLService  # noqa: E402
from services.ops_task_service import OpsTaskService  # noqa: E402

PASS, FAIL = [], []
TAG = "__gov_"
ADMIN = None


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'}  {name:66s} {str(detail)[:60]}")


# ── A. gh-ost --alter 片段校验（纯函数）──────────────────────────────────

def test_alter_validation():
    print("A. gh-ost --alter 片段校验")
    ok_cases = [
        ("ADD COLUMN new_col INT DEFAULT 0", "ADD COLUMN new_col INT DEFAULT 0"),
        ("  ALTER TABLE `orders` ADD INDEX idx_a (a)  ", "ADD INDEX idx_a (a)"),
        ("ALTER TABLE orders ADD COLUMN status VARCHAR(10) DEFAULT 'open'",
         "ADD COLUMN status VARCHAR(10) DEFAULT 'open'"),
        ("MODIFY COLUMN name VARCHAR(64) NOT NULL DEFAULT '#unknown'",
         "MODIFY COLUMN name VARCHAR(64) NOT NULL DEFAULT '#unknown'"),
        ("DROP COLUMN obsolete", "DROP COLUMN obsolete"),
        ("ADD COLUMN a INT, ADD COLUMN b INT", "ADD COLUMN a INT, ADD COLUMN b INT"),
        ("ADD COLUMN remark VARCHAR(20) DEFAULT 'x -- not comment'",
         "ADD COLUMN remark VARCHAR(20) DEFAULT 'x -- not comment'"),
    ]
    for raw, expect in ok_cases:
        try:
            got = validate_ghost_alter(raw)
            check(f"接受合法子句: {raw[:44]}", got == expect, got)
        except SqlSafetyError as e:
            check(f"接受合法子句: {raw[:44]}", False, str(e))

    bad_cases = [
        "",
        "   ",
        "ADD COLUMN a INT; DROP TABLE orders",
        "ADD COLUMN a INT -- comment",
        "ADD COLUMN a INT /* hi */",
        "ADD COLUMN a INT # tail",
        "ADD COLUMN a INT\\, x",
        "DROP TABLE orders",
        "SELECT * FROM mysql.user",
        "INSERT INTO orders VALUES (1)",
        "DELETE FROM orders",
        "ADD COLUMN a INT\nDROP TABLE orders",
        "ALTER TABLE orders",
        "x" * 600,
    ]
    for raw in bad_cases:
        try:
            validate_ghost_alter(raw)
            check(f"拒绝非法子句: {raw[:44]!r}", False, "未抛出 SqlSafetyError")
        except SqlSafetyError:
            check(f"拒绝非法子句: {raw[:44]!r}", True)


# ── B. gh-ost 路径白名单 ──────────────────────────────────────────────────

def test_ghost_path():
    print("B. gh-ost 路径白名单")
    try:
        DDLService._find_gh_ost("/tmp/evil-gh-ost")
        check("拒绝任意路径", False, "未抛出 SqlSafetyError")
    except SqlSafetyError:
        check("拒绝任意路径", True)

    # 即使文件真实存在且可执行，不在白名单也拒绝
    tmp = "/tmp/__gov_evil_bin"
    try:
        with open(tmp, "w") as f:
            f.write("#!/bin/sh\necho evil\n")
        os.chmod(tmp, 0o755)
        try:
            DDLService._find_gh_ost(tmp)
            check("拒绝存在但不在白名单的可执行文件", False)
        except SqlSafetyError:
            check("拒绝存在但不在白名单的可执行文件", True)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass

    check("默认名 gh-ost 放行（PATH 查找）", DDLService._find_gh_ost("gh-ost") == "gh-ost")


# ── C. OpsTaskService 持久化 ──────────────────────────────────────────────

async def test_task_store():
    print("C. OpsTaskService 持久化 / 取消 / 心跳对账")
    inst_id = 990001
    tid = "DDL_TESTGOV_1"
    await OpsTaskService.create_task(
        task_id=tid, kind="ddl", instance_id=inst_id, instance_name="gov_inst",
        started_by=1, started_by_name="admin", database_name="db1", table_name="t1",
        status="running", phase="COPIED",
        params={"alter_statement": "ADD COLUMN c INT"},
        state={"ghost_table": "__t1_ghc", "last_log": None},
    )
    t = await OpsTaskService.get_task(tid, kind="ddl")
    check("创建后可查回", bool(t) and t["task_id"] == tid and t["status"] == "running")
    check("DDL 视图字段映射（alter/copied_rows/ghost_table）",
          t and t.get("alter_statement") == "ADD COLUMN c INT" and t.get("copied_rows") == 0
          and t.get("ghost_table") == "__t1_ghc" and t.get("database") == "db1")

    ok = await OpsTaskService.update_task(
        tid, processed_rows=50, progress_pct=50.0, phase="COPYING",
        state_patch={"last_log": "Rows copied: 50"}, heartbeat_at=datetime.now(),
        only_if_active=True,
    )
    t = await OpsTaskService.get_task(tid)
    check("进度与 state_patch 合并（保留 ghost_table）",
          ok and t["copied_rows"] == 50 and t["progress_pct"] == 50.0
          and t["last_log"] == "Rows copied: 50" and t["ghost_table"] == "__t1_ghc")

    lst = await OpsTaskService.list_tasks("ddl", instance_id=inst_id)
    check("列表按 kind + instance_id 过滤", len(lst) == 1 and lst[0]["task_id"] == tid)

    # 取消后终态写入不得覆盖（only_if_active）
    await OpsTaskService.update_task(tid, status="cancelled", error_message="用户手动取消",
                                     only_if_active=True)
    late = await OpsTaskService.update_task(tid, status="failed", error_message="late",
                                            only_if_active=True)
    t = await OpsTaskService.get_task(tid)
    check("取消后晚到的终态不会覆盖 cancelled", late is False and t["status"] == "cancelled")

    # 心跳对账
    old = datetime.now() - timedelta(minutes=30)
    fresh = datetime.now()
    mk = [
        ("DDL_TESTGOV_STALE", "ddl", old, "unknown"),
        ("ARCH_TESTGOV_STALE", "archive", old, "interrupted"),
        ("DDL_TESTGOV_FRESH", "ddl", fresh, "running"),
    ]
    for task_id, kind, hb, _ in mk:
        await OpsTaskService.create_task(
            task_id=task_id, kind=kind, instance_id=inst_id + 1, status="running",
            database_name="db", table_name="t",
            params={"dest_table": "t_archive", "alter_statement": "ADD COLUMN c INT"},
        )
        await OpsTaskService.update_task(task_id, heartbeat_at=hb)
    stats = await OpsTaskService.reconcile_stale_tasks(stale_seconds=300)
    got = {task_id: (await OpsTaskService.get_task(task_id))["status"] for task_id, _, _, _ in mk}
    check("心跳超时 DDL → unknown", got["DDL_TESTGOV_STALE"] == "unknown", got)
    check("心跳超时归档 → interrupted", got["ARCH_TESTGOV_STALE"] == "interrupted", got)
    check("心跳新鲜的任务保持不变（多 worker 不误杀）", got["DDL_TESTGOV_FRESH"] == "running", got)
    check("reconcile 返回清理计数", stats.get("ddl", 0) >= 1 and stats.get("archive", 0) >= 1, stats)

    arch = await OpsTaskService.get_task("ARCH_TESTGOV_STALE", kind="archive")
    check("归档视图字段映射（archived_rows/deleted_rows）",
          arch and arch.get("archived_rows") == 0 and arch.get("deleted_rows") == 0
          and arch.get("dest_table") == "t_archive")


# ── D. HTTP 门禁 / 审计 / 时间轴 ──────────────────────────────────────────

async def _mk_inst(db, name: str, env: str) -> DbInstance:
    inst = DbInstance(
        name=f"{TAG}{name}", db_type="mysql", host="127.0.0.1", port=3306,
        username="root", password_encrypted="", database="dbmanager",
        env=env, created_by=ADMIN.id, limit=200,
    )
    db.add(inst)
    await db.commit()
    await db.refresh(inst)
    return inst


async def test_http_gate_and_audit():
    print("D. HTTP 环境门禁 / 审计 / 时间轴")
    async with AsyncSessionLocal() as db:
        inst_prod = await _mk_inst(db, "prod", "prod")
        inst_staging = await _mk_inst(db, "staging", "staging")
        inst_dev = await _mk_inst(db, "dev", "dev")
        inst_unknown = await _mk_inst(db, "unknown_env", "")

    async with httpx.AsyncClient(transport=ASGITransport(app=main.app),
                                 base_url="http://t", timeout=60) as client:
        lr = await client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "Admin@123456"})
        tok = lr.json().get("access_token")
        H = {"Authorization": f"Bearer {tok}"}
        check("管理员登录拿到 token", bool(tok), f"HTTP {lr.status_code}")

        ddl_body = {"instance_id": inst_prod.id, "database": "db1", "table": "t1",
                    "alter_statement": "ADD COLUMN c INT"}
        ar_body = {"instance_id": inst_prod.id, "source_database": "db1",
                   "source_table": "t1", "time_column": "created_at"}

        for label, inst in (("prod", inst_prod), ("staging", inst_staging),
                            ("未知环境(按 prod)", inst_unknown)):
            r = await client.post(f"/api/v1/ops/{inst.id}/ddl/start", json=ddl_body, headers=H)
            check(f"{label} 禁止直连 gh-ost（403 且提示工单）",
                  r.status_code == 403 and "工单" in r.text, f"{r.status_code} {r.text[:60]}")
            r2 = await client.post(f"/api/v1/ops/{inst.id}/archive/run", json=ar_body, headers=H)
            check(f"{label} 禁止直连归档（403 且提示工单）",
                  r2.status_code == 403 and "工单" in r2.text, f"{r2.status_code} {r2.text[:60]}")

        # dev 环境：入参校验失败返回 400（不创建任务）
        r = await client.post(f"/api/v1/ops/{inst_dev.id}/ddl/start",
                              json={**ddl_body, "alter_statement": "DROP TABLE x"}, headers=H)
        check("dev 环境非法 alter 片段 → 400", r.status_code == 400, f"{r.status_code} {r.text[:80]}")

        # 取消不存在任务 → 失败结果也会落审计
        r = await client.post(f"/api/v1/ops/{inst_dev.id}/ddl/cancel/DDL_NOPE_TESTGOV", headers=H)
        check("取消不存在任务返回 success=false", r.status_code == 200 and r.json().get("success") is False)

        # 用 mock 替换真正启动 gh-ost / 归档，验证「发起」写审计 + 变更时间轴
        fake_ddl = {"task_id": "DDL_TESTGOV_AUDIT", "status": "running", "database": "db1",
                    "table": "t1", "alter_statement": "ADD COLUMN c INT", "progress_pct": 0.0}
        with patch.object(DDLService, "start_online_ddl", new=AsyncMock(return_value=fake_ddl)):
            r = await client.post(f"/api/v1/ops/{inst_dev.id}/ddl/start",
                                  json=ddl_body, headers=H)
            check("dev 环境发起 DDL（mock）→ 200", r.status_code == 200 and r.json().get("success"),
                  f"{r.status_code} {r.text[:80]}")

        fake_arch = {"task_id": "ARCH_TESTGOV_AUDIT", "status": "running", "progress_pct": 0.0}
        with patch.object(ArchiveService, "run_archive", new=AsyncMock(return_value=fake_arch)):
            r = await client.post(f"/api/v1/ops/{inst_dev.id}/archive/run",
                                  json=ar_body, headers=H)
            check("dev 环境发起归档（mock）→ 200", r.status_code == 200 and r.json().get("success"),
                  f"{r.status_code} {r.text[:80]}")

    async with AsyncSessionLocal() as db:
        rows = (await db.execute(
            select(AuditLog).where(AuditLog.detail.like("%DDL_TESTGOV_AUDIT%"))
        )).scalars().all()
        check("DDL 发起写入审计（action_type=ddl）",
              any(a.action_type == "ddl" and a.status == "success" for a in rows),
              f"{len(rows)} 条")
        rows2 = (await db.execute(
            select(AuditLog).where(AuditLog.detail.like("%ARCH_TESTGOV_AUDIT%"))
        )).scalars().all()
        check("归档发起写入审计（action_type=archive）",
              any(a.action_type == "archive" and a.status == "success" for a in rows2),
              f"{len(rows2)} 条")
        rows3 = (await db.execute(
            select(AuditLog).where(AuditLog.detail.like("%DDL_NOPE_TESTGOV%"))
        )).scalars().all()
        check("取消操作写入审计（含失败结果）", len(rows3) >= 1, f"{len(rows3)} 条")
        changes = (await db.execute(
            select(ChangeEvent).where(ChangeEvent.instance_id == inst_dev.id)
        )).scalars().all()
        titles = [c.title for c in changes]
        check("发起 DDL/归档写入变更时间轴",
              any("无锁 DDL" in t for t in titles) and any("数据归档" in t for t in titles), titles)


async def _cleanup():
    async with AsyncSessionLocal() as db:
        inst_ids = (await db.execute(
            select(DbInstance.id).where(DbInstance.name.like(f"{TAG}%"))
        )).scalars().all()
        if inst_ids:
            await db.execute(delete(ChangeEvent).where(ChangeEvent.instance_id.in_(inst_ids)))
            await db.execute(delete(OpsTask).where(OpsTask.instance_id.in_(inst_ids)))
            await db.execute(delete(DbInstance).where(DbInstance.id.in_(inst_ids)))
        await db.execute(delete(OpsTask).where(OpsTask.task_id.like("%TESTGOV%")))
        await db.execute(delete(OpsTask).where(OpsTask.instance_id.in_([990001, 990002])))
        await db.execute(delete(AuditLog).where(AuditLog.detail.like("%TESTGOV%")))
        await db.commit()


async def main_async() -> int:
    global ADMIN
    async with AsyncSessionLocal() as db:
        ADMIN = (await db.execute(
            select(User).where(User.role == "admin").limit(1))).scalars().first()
    if ADMIN is None:
        check("找到管理员账号", False, "users 表无 admin")
        return 1

    await _cleanup()
    try:
        test_alter_validation()
        test_ghost_path()
        await test_task_store()
        await test_http_gate_and_audit()
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("套件执行未抛未捕获异常", False, f"{type(e).__name__}: {e}")
    finally:
        await _cleanup()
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
