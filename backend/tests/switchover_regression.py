"""
切换编排回归（Step 30）

分三层，越往上越接近真机：

    A. 纯函数     多数派 / 预检分级 / SQL 字面量转义 / 角色判定 /
                  位点方向 / 回滚门禁 / MGR 成员解析
    B. 元数据库   任务落库、序号格式、并发互斥、to_dict 的回滚门禁口径
    C. 真机预检   仅在 DBM_SWITCHOVER_LIVE=1 时执行（**只读**，不会真的切）

C 层为什么不是默认开的：预检会连真实实例（实验机在公网），把它塞进每次自测
会让「本地改一行代码」等十几秒；但它又不能删 —— 纯函数绿了、真机全红的情况
（表名写错、字段名对不上）正是最需要拦住的。所以做成显式开关。

运行：
    cd backend && source venv/bin/activate
    python tests/switchover_regression.py
    DBM_SWITCHOVER_LIVE=1 python tests/switchover_regression.py
"""
import asyncio
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import delete, select  # noqa: E402

from db.database import AsyncSessionLocal  # noqa: E402
# 必须把所有 ORM 模块导入一遍：SQLAlchemy 解析外键时要求 users 等表已注册
from models import (  # noqa: E402,F401
    user, connection, instance, permission, audit_log, query_favorite,
    slow_query, knowledge, workflow, masking_rule, alert, ai, change,
    topology, slo, case, triage, verification, sql_rule, switchover,
)
from models.instance import DbInstance  # noqa: E402
from models.switchover import SwitchoverTask  # noqa: E402
from models.topology import InstanceTopology  # noqa: E402
from services import switchover_service as svc  # noqa: E402

PASS, FAIL, SKIP = "✅", "❌", "⏭"
results = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok))
    print(f"{PASS if ok else FAIL} {name}{(' — ' + detail) if detail else ''}")


def skip(name: str, why: str) -> None:
    print(f"{SKIP} {name} — {why}")


# ── A. 纯函数 ───────────────────────────────────────────────────────────────

def test_majority() -> None:
    cases = {1: 1, 2: 2, 3: 2, 4: 3, 5: 3, 0: 0}
    bad = {n: svc.majority_needed(n) for n, want in cases.items()
           if svc.majority_needed(n) != want}
    check("多数派票数 floor(n/2)+1", not bad, str(bad) if bad else "1→1 2→2 3→2 5→3")

    # 单成员组：1 票即多数派（对应 force_members 之后的单成员组确实可写）
    check("1 成员组仍需 1 票", svc.majority_alive(1, 1) is True)
    check("3 成员组 2 在线=有多数派", svc.majority_alive(2, 3) is True)
    check("3 成员组 1 在线=失去多数派", svc.majority_alive(1, 3) is False)
    check("0 成员不算有多数派", svc.majority_alive(0, 0) is False)


def test_level() -> None:
    ok = {"level": "ok"}
    warn = {"level": "warn"}
    block = {"level": "block"}
    info = {"level": "info"}
    check("全 ok → ok", svc.compute_level([ok]) == "ok")
    check("info 不升级结论", svc.compute_level([ok, info]) == "ok")
    check("有 warn → warn", svc.compute_level([ok, info, warn]) == "warn")
    check("有 block → block（压过 warn）",
          svc.compute_level([warn, block, ok]) == "block")
    check("空预检 → ok", svc.compute_level([]) == "ok")


def test_sql_literal() -> None:
    check("普通引号转义", svc.sql_literal("a'b") == r"'a\'b'", svc.sql_literal("a'b"))
    check("反斜杠转义", svc.sql_literal("p\\w") == r"'p\\w'", svc.sql_literal("p\\w"))
    inj = svc.sql_literal("' OR 1=1 -- ")
    check("注入串被包成单个字面量", inj.startswith("'") and inj.endswith("'") and "\\'" in inj, inj)
    check("NO_BACKSLASH_ESCAPES 用双写引号",
          svc.sql_literal("a'b", True) == "'a''b'", svc.sql_literal("a'b", True))
    check("NO_BACKSLASH_ESCAPES 保留反斜杠原样",
          svc.sql_literal("p\\w", True) == r"'p\w'", svc.sql_literal("p\\w", True))
    check("sql_mode 识别", svc.has_no_backslash_escapes(
        "STRICT_TRANS_TABLES,NO_BACKSLASH_ESCAPES") is True)
    check("空 sql_mode 不误判", svc.has_no_backslash_escapes("") is False)
    check("None 当空串", svc.sql_literal(None) == "''")


def test_replica_identity() -> None:
    src = {"server_id": 1, "server_uuid": "AAAA-BBBB", "hostname": "db-primary"}
    # 容器场景：从库看到的主库是容器名，与实例登记的 IP 完全不同
    rep = {"is_replica": True, "source_host": "dblab-mysql", "source_port": 3306,
           "source_server_id": 1, "source_uuid": None}
    ok, why = svc.replica_is_from(rep, src, 3306, gtid=False)
    check("host 不同但 server_id 相同 → 认定为一对", ok, why)

    rep_bad = dict(rep, source_server_id=9, source_port=9999)
    ok2, why2 = svc.replica_is_from(rep_bad, src, 3306)
    check("server_id / 端口都对不上 → 拒绝", not ok2, why2)

    rep_port = {"is_replica": True, "source_host": "x", "source_port": 3306,
                "source_server_id": 0, "source_uuid": None}
    ok3, why3 = svc.replica_is_from(rep_port, src, 3306)
    check("仅端口一致时按地址兜底", ok3, why3)

    ok4, _ = svc.replica_is_from({"is_replica": False}, src, 3306)
    check("没有复制配置 → 不是从库", not ok4)

    rep_gtid = {"is_replica": True, "source_host": "x", "source_port": 1,
                "source_server_id": 0, "source_uuid": "aaaa-bbbb"}
    ok5, why5 = svc.replica_is_from(rep_gtid, src, 1, gtid=True)
    check("GTID 模式按 Source_UUID 认定", ok5, why5)


def test_plans() -> None:
    plan = svc.build_mysql_plan(gtid=False)
    keys = [p["key"] for p in plan]
    check("MySQL 计划 9 步", len(plan) == 9, str(keys))
    check("先停复制线程再取位点",
          keys.index("stop_replica") < keys.index("capture_position"),
          f"{keys.index('stop_replica')} < {keys.index('capture_position')}")
    check("先清空复制配置再提升",
          keys.index("reset_replica") < keys.index("promote_target"))
    check("先提升再改挂旧主",
          keys.index("promote_target") < keys.index("repoint_source"))
    check("最后一步是校验", keys[-1] == "verify")
    promote = next(p for p in plan if p["key"] == "promote_target")
    check("提升步骤标记为不可逆", promote.get("irreversible") is True)

    gtid_plan = svc.build_mysql_plan(gtid=True)
    repoint = next(p for p in gtid_plan if p["key"] == "repoint_source")
    check("GTID 计划标注 AUTO_POSITION", "AUTO_POSITION" in (repoint.get("desc") or ""))

    mgr = svc.build_mgr_plan()
    mkeys = [p["key"] for p in mgr]
    check("MGR 计划 5 步", len(mgr) == 5, str(mkeys))
    check("MGR 顺序：快照→转移→等待→读写→校验",
          mkeys == ["snapshot_members", "set_primary", "wait_role",
                    "check_read_only", "verify"], str(mkeys))


def test_rollback_gate() -> None:
    ok, _ = svc.rollback_allowed("mysql_switchover", ["freeze_source", "wait_catchup"])
    check("未提升前允许回滚", ok)
    ok2, why2 = svc.rollback_allowed("mysql_switchover",
                                     ["freeze_source", "promote_target"])
    check("提升之后禁止自动回滚（双写风险）", not ok2, why2[:40])
    check("拒绝理由要提到双写", "双写" in why2)
    ok3, _ = svc.rollback_allowed("mgr_set_primary", ["set_primary", "wait_role"])
    check("MGR 转移后仍允许反向", ok3)
    ok4, _ = svc.rollback_allowed("oracle_dg_switchover", [])
    check("未知动作不允许回滚", not ok4)


def test_member_parse() -> None:
    # 游离节点：组复制停了，表里留一行全 NULL
    check("全 NULL 行不算成员", svc.parse_members([{"MEMBER_ID": None}]) == [])
    check("空集不算成员", svc.parse_members([]) == [])

    rows = [
        {"MEMBER_ID": "UUID-A", "MEMBER_HOST": "mgr1", "MEMBER_PORT": 3306,
         "MEMBER_STATE": "online", "MEMBER_ROLE": "primary", "MEMBER_VERSION": "8.0.42"},
        {"MEMBER_ID": "UUID-B", "MEMBER_HOST": "mgr2", "MEMBER_PORT": 3306,
         "MEMBER_STATE": "ONLINE", "MEMBER_ROLE": "SECONDARY", "MEMBER_VERSION": "8.0.42"},
        {"MEMBER_ID": "UUID-C", "MEMBER_HOST": "mgr3", "MEMBER_PORT": 3306,
         "MEMBER_STATE": "ONLINE", "MEMBER_ROLE": "SECONDARY", "MEMBER_VERSION": "8.0.42"},
    ]
    ms = svc.parse_members(rows)
    check("成员数正确", len(ms) == 3)
    check("状态/角色统一大写", ms[0]["state"] == "ONLINE" and ms[0]["role"] == "PRIMARY")
    check("member_id 统一小写", ms[0]["member_id"] == "uuid-a")

    h = svc.mgr_health(ms)
    check("健康度：3/3 在线，需要 2 票",
          h["online"] == 3 and h["needed"] == 2 and h["majority_ok"] is True)
    check("识别唯一主", h["primary"] == "uuid-a" and h["primary_count"] == 1)

    two_primary = ms + [dict(ms[1], role="PRIMARY")]
    h2 = svc.mgr_health(two_primary)
    check("双主时 primary 返回 None", h2["primary"] is None and h2["primary_count"] == 2)


def test_role_and_action() -> None:
    snap = {"read_only": 0, "super_read_only": 0}
    mgr_primary = {"is_member": True, "role": "PRIMARY"}
    # MGR 成员的 SHOW REPLICA STATUS 通常为空；先判复制会把 PRIMARY 误判成单机
    check("MGR PRIMARY 优先于复制判定",
          svc.role_of(snap, {"is_replica": False}, mgr_primary) == "primary")
    check("MGR SECONDARY → secondary",
          svc.role_of(snap, None, {"is_member": True, "role": "SECONDARY"}) == "secondary")
    check("有复制配置 → secondary",
          svc.role_of(snap, {"is_replica": True}, {"is_member": False}) == "secondary")
    check("只读但无复制 → secondary",
          svc.role_of({"read_only": 1, "super_read_only": 0}, None, None) == "secondary")
    check("可写单机 → standalone", svc.role_of(snap, None, None) == "standalone")
    check("探活失败 → offline", svc.role_of(None, None, None) == "offline")

    same_group = {"mgr": {"is_member": True, "group_name": "G1"}}
    check("同组 MGR → 转移主节点",
          svc.decide_action(same_group, {"mgr": {"is_member": True, "group_name": "G1"}})
          == "mgr_set_primary")
    check("不同组 → 走主从切换",
          svc.decide_action(same_group, {"mgr": {"is_member": True, "group_name": "G2"}})
          == "mysql_switchover")
    check("非 MGR → 主从切换",
          svc.decide_action({"mgr": {"is_member": False}}, {"mgr": {"is_member": False}})
          == "mysql_switchover")
    check("GTID 判定", svc.is_gtid_on({"gtid_mode": "on"}) is True
          and svc.is_gtid_on({"gtid_mode": "OFF"}) is False)


def test_support_matrix() -> None:
    check("Oracle DG 明确不支持", "oracle_dg_switchover" in svc.UNSUPPORTED_ACTIONS)
    check("不支持的理由可读",
          "Data Guard" in svc.UNSUPPORTED_ACTIONS["oracle_dg_switchover"])
    check("支持动作只有两个",
          set(svc.SUPPORTED_ACTIONS) == {"mysql_switchover", "mgr_set_primary"})


# ── B. 元数据库 ─────────────────────────────────────────────────────────────

async def make_instance(db, name: str, port: int) -> DbInstance:
    inst = DbInstance(
        name=name, db_type="mysql", host="127.0.0.1", port=port,
        username="root", password_encrypted="", color="#1E90FF",
        created_by=1, limit=200,
    )
    db.add(inst)
    await db.flush()
    return inst


async def test_task_store() -> None:
    async with AsyncSessionLocal() as db:
        src = await make_instance(db, "sw-test-src", 23306)
        tgt = await make_instance(db, "sw-test-tgt", 23307)
        user_row = (await db.execute(select(user.User).limit(1))).scalars().first()

        pre = {"action": "mysql_switchover", "level": "ok",
               "items": [{"key": "instance_type", "level": "ok", "title": "ok", "detail": ""}],
               "plan": svc.build_mysql_plan(False),
               "replication_endpoint": {"host": "127.0.0.1", "port": 23307,
                                        "source": "observed", "note": "test"}}
        try:
            t = await svc.create_task(db, src.id, tgt.id, "mysql_switchover", pre, user_row)
            await db.commit()
            await db.refresh(t)
            # SW- + 8 位日期 + - + 6 位十六进制 = 18
            check("任务号格式 SW-YYYYMMDD-XXXXXX",
                  len(t.task_no) == 18 and t.task_no.startswith("SW-")
                  and t.task_no.split("-")[1].isdigit(), t.task_no)
            check("初始状态 pending", t.status == "pending")

            d = svc.to_dict(t)
            check("to_dict 带出计划", isinstance(d["plan"], list) and len(d["plan"]) == 9)
            check("to_dict 带出改挂地址",
                  (d["precheck"] or {}).get("replication_endpoint", {}).get("port") == 23307)
            check("未执行时不允许回滚", d["rollback_allowed"] is False)

            # 并发互斥：同组再起一个 running 任务应被拒绝
            t.status = "running"
            await db.commit()
            raised = False
            try:
                await svc.assert_no_running(db, src.id, tgt.id)
            except ValueError:
                raised = True
            check("同组并发任务被拒绝", raised)

            # 回滚门禁随步骤推进变化
            t.status = "failed"
            t.steps = '[{"key":"freeze_source","status":"done"},' \
                      '{"key":"promote_target","status":"done"}]'
            await db.commit()
            d2 = svc.to_dict(t)
            check("已提升的任务拒绝自动回滚", d2["rollback_allowed"] is False)
            check("回滚理由随任务带出", "双写" in (d2["rollback_reason"] or ""))

            t.steps = '[{"key":"freeze_source","status":"done"}]'
            await db.commit()
            d3 = svc.to_dict(t)
            check("未提升的失败任务可回滚", d3["rollback_allowed"] is True)

            check("选项里保留了改挂地址",
                  "replication_endpoint" in (t.options or ""), (t.options or "")[:60])
        finally:
            await db.execute(delete(SwitchoverTask).where(
                SwitchoverTask.source_instance_id == src.id))
            await db.execute(delete(DbInstance).where(DbInstance.id.in_([src.id, tgt.id])))
            await db.commit()


# ── B2. 拓扑校正 ────────────────────────────────────────────────────────────

async def test_topology_sync() -> None:
    """切换之后主从角色互换，拓扑必须跟着改，不能只补不纠。

    2026-12-01 换机器时库里就留了一条 mgr1→mgr2 的反向关系（mgr1 已是主），
    当时 sync 只补不改，所以纠不回来；爆炸半径顺着它算出来的面全是反的。
    """
    async with AsyncSessionLocal() as db:
        res = await svc.sync_topology(db)
        check("校正返回四类计数",
              all(k in res for k in ("created", "updated", "removed", "unchanged")), str(res))
        # 角色冲突必须上报：库里同时存在 a→b 与 b→a 时，发现逻辑会给出两个
        # 互相矛盾的组（a 主 / b 主）。第一版没处理，导致「先删父关系、再插父关系」
        # 在同一次 flush 里重排成 INSERT→DELETE，第二次同步必撞唯一键。
        check("冲突实例如实上报（不静默择一）", "conflicts" in res,
              f"conflicts={res.get('conflicts')}")

        # 幂等：连续两次同步不应当抛异常
        try:
            res_again = await svc.sync_topology(db)
            ok = isinstance(res_again, dict)
        except Exception as e:  # noqa: BLE001
            ok = False
            res_again = str(e)[:80]
        check("连续两次同步不炸（幂等）", ok, str(res_again)[:90])

        data = await svc.list_candidates(db)
        primaries = [int(g["primary"]["instance_id"]) for g in data["groups"]
                     if (g.get("primary") or {}).get("instance_id")]
        if not primaries:
            skip("拓扑校正（主节点判据）", "当前没有可识别的复制组")
            return

        rows = (await db.execute(select(InstanceTopology).where(
            InstanceTopology.instance_id.in_(primaries)))).scalars().all()
        check("主节点没有父关系", not rows, f"残留 {[r.instance_id for r in rows]}")

        pid = primaries[0]
        members = [int(m["instance_id"]) for g in data["groups"] for m in g["members"]
                   if m.get("instance_id") and int(m["instance_id"]) != pid]
        if not members:
            skip("反向残留可清除", "组里没有第二个成员")
            return

        # 故意造一条「主 → 成员」的反向关系，再校正一次，应当被清掉
        await db.execute(delete(InstanceTopology).where(InstanceTopology.instance_id == pid))
        await db.commit()
        db.add(InstanceTopology(instance_id=pid, parent_instance_id=members[0],
                                relation_type="cluster_member_of", note="测试故意造错"))
        await db.commit()

        res2 = await svc.sync_topology(db)
        left = (await db.execute(select(InstanceTopology).where(
            InstanceTopology.instance_id == pid))).scalars().first()
        check("反向残留被清除", left is None, f"removed={res2.get('removed')}")
        check("清除计数如实上报", int(res2.get("removed") or 0) >= 1, str(res2))


# ── C. 真机预检（只读）─────────────────────────────────────────────────────

async def test_live_precheck() -> None:
    if os.environ.get("DBM_SWITCHOVER_LIVE") != "1":
        skip("真机预检", "未设置 DBM_SWITCHOVER_LIVE=1（该段会连真实实例，默认不跑）")
        return

    async with AsyncSessionLocal() as db:
        try:
            data = await svc.list_candidates(db, force=True)
        except Exception as e:  # noqa: BLE001
            check("真机候选组探测", False, str(e)[:120])
            return
        check("真机探测到候选组", len(data["groups"]) > 0, f"{len(data['groups'])} 组")

        mgr_groups = [g for g in data["groups"] if g["action"] == "mgr_set_primary"]
        for g in mgr_groups[:1]:
            members = [m for m in g["members"] if m.get("instance_id")]
            secondary = next((m for m in members if (m.get("role") or "") != "PRIMARY"), None)
            if not secondary or not g.get("primary"):
                check("MGR 组有可提升目标", False, "缺少 PRIMARY 或 SECONDARY")
                continue
            res = await svc.precheck(db, g["primary"]["instance_id"],
                                     secondary["instance_id"])
            check(f"MGR 预检 [{g['title']}]", res["level"] in ("ok", "warn"),
                  f"level={res['level']} action={res['action']}")
            check("MGR 预检动作识别正确", res["action"] == "mgr_set_primary")
            check("MGR 预检含多数派项",
                  any(i["key"] == "majority" for i in res["items"]))

        repl_groups = [g for g in data["groups"]
                       if g["action"] == "mysql_switchover" and g["switchable"]]
        for g in repl_groups[:1]:
            members = [m for m in g["members"] if m.get("instance_id")]
            if not members or not g.get("primary"):
                continue
            res = await svc.precheck(db, g["primary"]["instance_id"], members[0]["instance_id"])
            check(f"主从预检 [{g['title']}]", res["level"] in ("ok", "warn"),
                  f"level={res['level']}")
            check("主从预检动作识别正确", res["action"] == "mysql_switchover")
            ep = res.get("replication_endpoint")
            check("改挂地址已确定", bool(ep and ep.get("host") and ep.get("port")),
                  f"{ep}")
            check("位点式交接有 log_slave_updates 项",
                  any(i["key"] == "log_slave_updates" for i in res["items"]),
                  "gtid 关闭时必须校验")


async def main() -> int:
    print("── A. 纯函数 ──")
    test_majority()
    test_level()
    test_sql_literal()
    test_replica_identity()
    test_plans()
    test_rollback_gate()
    test_member_parse()
    test_role_and_action()
    test_support_matrix()

    print("\n── B. 元数据库 ──")
    try:
        await test_task_store()
    except Exception as e:  # noqa: BLE001
        check("任务落库", False, str(e)[:200])

    print("\n── B2. 拓扑校正 ──")
    try:
        await test_topology_sync()
    except Exception as e:  # noqa: BLE001
        check("拓扑校正", False, str(e)[:200])

    print("\n── C. 真机预检 ──")
    try:
        await test_live_precheck()
    except Exception as e:  # noqa: BLE001
        check("真机预检", False, str(e)[:200])

    ok = sum(1 for _, r in results if r)
    # 显式释放连接池：aiomysql 的连接在事件循环关闭后才被 GC 时，
    # 会在退出阶段打一串 "Event loop is closed" —— 不是失败，但会把真失败淹掉。
    try:
        from db.database import engine
        await engine.dispose()
    except Exception:  # noqa: BLE001
        pass
    print(f"\n通过 {ok}/{len(results)}")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
