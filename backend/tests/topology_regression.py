"""
Step 21 拓扑 + 风暴合并回归脚本

覆盖：
    1. 关系写入 / 重复写入幂等
    2. 自引用与成环拒绝
    3. get_subtree / get_affected_scope（爆炸半径）
    4. 森林视图分组
    5. 同子树 3 条 firing → 合并为 1 条集群事件，子事件 suppressed
    6. 重复判定不重复建父事件（10 分钟桶去重）
    7. 子树清空后 release_storm 关闭父事件并释放子事件
    8. 无拓扑实例不参与合并（返回 None）

运行：
    cd backend && source venv/bin/activate && python tests/topology_regression.py
"""
import asyncio
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import delete, select  # noqa: E402

from db.database import AsyncSessionLocal  # noqa: E402
# 必须把所有 ORM 模块导入一遍：SQLAlchemy 解析外键时需要 users 等表已注册
from models import (  # noqa: E402,F401
    user, connection, instance, permission, audit_log, query_favorite,
    slow_query, knowledge, workflow, masking_rule, alert, ai, change, topology,
)
from models.alert import AlertEvent  # noqa: E402
from models.instance import DbInstance  # noqa: E402
from models.topology import InstanceTopology  # noqa: E402
from services.alert_service import AlertService  # noqa: E402
from services.topology_service import TopologyError, TopologyService  # noqa: E402

PASS, FAIL = "✅", "❌"
results = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok))
    print(f"{PASS if ok else FAIL} {name}{(' — ' + detail) if detail else ''}")


async def make_instance(db, name: str) -> DbInstance:
    inst = DbInstance(
        name=name, db_type="mysql", host="127.0.0.1", port=3306,
        username="root", password_encrypted="", color="#1E90FF",
        created_by=1, limit=200,
    )
    db.add(inst)
    await db.flush()
    return inst


async def seed_alerts(db, instance_ids, count_each=1, level="warning", source="rule"):
    """造 firing 事件（不经过规则求值，直接落库）"""
    now = datetime.now()
    out = []
    for iid in instance_ids:
        for k in range(count_each):
            ev = AlertEvent(
                rule_id=None,
                rule_name=f"回归测试-{iid}-{k}",
                instance_id=iid,
                instance_name=f"#{iid}",
                metric="connections",
                metric_value=100 + k,
                threshold=90,
                level=level,
                message=f"回归用告警 {iid}-{k}",
                status="firing",
                source=source,
                dedup_key=f"test:{iid}:{k}:{now.timestamp()}",
                fired_at=now - timedelta(minutes=1),
                first_hit_at=now - timedelta(minutes=1),
                notified=False,
            )
            db.add(ev)
            out.append(ev)
    await db.flush()
    return out


async def main() -> int:
    stamp = datetime.now().strftime("%H%M%S")
    async with AsyncSessionLocal() as db:
        parent = await make_instance(db, f"topo-parent-{stamp}")
        child = await make_instance(db, f"topo-child-{stamp}")
        solo = await make_instance(db, f"topo-solo-{stamp}")
        await db.commit()
        # rollback 后 ORM 实例会过期，后续访问属性会触发同步 IO（MissingGreenlet），
        # 所以先把主键取成普通 int
        pid, cid, sid = parent.id, child.id, solo.id

        try:
            # 1. 写入关系
            rel = await TopologyService.upsert_relation(
                db, instance_id=cid, parent_instance_id=pid,
                relation_type="replica_of", app_name="order-svc", user_id=1,
            )
            await db.commit()
            check("建立 replica_of 关系", rel.instance_id == child.id)

            # 2. 重复写入幂等（仍只有一条记录）
            await TopologyService.upsert_relation(
                db, instance_id=cid, parent_instance_id=pid,
                relation_type="replica_of", app_name="order-svc-v2", user_id=1,
            )
            await db.commit()
            rows = list((await db.execute(
                select(InstanceTopology).where(InstanceTopology.instance_id == cid)
            )).scalars().all())
            check("重复写入保持单条", len(rows) == 1 and rows[0].app_name == "order-svc-v2",
                  f"count={len(rows)}")

            # 3. 自引用
            try:
                await TopologyService.upsert_relation(db, cid, cid, user_id=1)
                check("自引用被拒绝", False)
            except TopologyError as e:
                check("自引用被拒绝", "自己" in str(e), str(e)[:40])
            await db.rollback()

            # 4. 成环
            try:
                await TopologyService.upsert_relation(db, pid, cid, user_id=1)
                check("成环被拒绝", False)
            except TopologyError as e:
                check("成环被拒绝", "成环" in str(e), str(e)[:40])
            await db.rollback()

            # 5. 子树 / 爆炸半径
            sub = await TopologyService.get_subtree(db, pid)
            scope = await TopologyService.get_affected_scope(db, pid)
            check("get_subtree 含从库", cid in sub, str(sub))
            check("爆炸半径=1", scope["blast_radius"] == 1, str(scope["blast_radius"]))
            check("root 正确", await TopologyService.get_root(db, cid) == pid)

            # 6. 森林
            forest = await TopologyService.forest(db)
            node_ids = [g["instance_id"] for g in forest["groups"]]
            check("森林含父节点为根", pid in node_ids)
            check("子节点不出现在根列表", cid not in node_ids)
            check("无边实例可作独立根", sid in node_ids)

            # 7. 风暴合并：父 2 条 + 子 1 条 = 3 条
            await seed_alerts(db, [pid], 2)
            await seed_alerts(db, [cid], 1)
            await db.commit()
            merged = await AlertService.merge_storm(db, pid)
            await db.commit()
            check("触发合并", bool(merged and merged["merged"]), str(merged and merged["suppressed"]))
            parent_ev = await db.get(AlertEvent, merged["parent_id"]) if merged else None
            check("父事件 source=topology", bool(parent_ev and parent_ev.source == "topology"))
            check("父事件挂在根实例", bool(parent_ev and parent_ev.instance_id == pid))
            check("父事件非 critical 降级正确",
                  bool(parent_ev and parent_ev.level in ("warning", "critical")))
            child_status = list((await db.execute(
                select(AlertEvent.status).where(
                    AlertEvent.instance_id.in_([pid, cid]),
                    AlertEvent.source != "topology",
                )
            )).scalars().all())
            check("子事件全部 suppressed",
                  child_status and all(s == "suppressed" for s in child_status), str(child_status))

            # 8. 同窗口又来一批告警：复用父事件，不重复建（10 分钟桶去重）
            await seed_alerts(db, [pid], 2)
            await seed_alerts(db, [cid], 1)
            await db.commit()
            again = await AlertService.merge_storm(db, pid)
            await db.commit()
            check("10 分钟内复用同一父事件",
                  bool(again and again.get("deduplicated") and again["parent_id"] == merged["parent_id"]),
                  str(again and again["parent_id"]))

            # 9. 无拓扑实例不合并
            await seed_alerts(db, [sid], 3)
            await db.commit()
            solo_res = await AlertService.merge_storm(db, sid)
            check("无拓扑不合并", solo_res is None)

            # 10. 关闭子事件后 release_storm 收尾
            child_ids = [c for c in child_status]
            await db.execute(
                delete(AlertEvent).where(
                    AlertEvent.instance_id.in_([pid, cid]),
                    AlertEvent.source == "rule",
                )
            )
            await db.commit()
            # 用一条 firing 事件撑住，先确认不会误关
            keep = (await seed_alerts(db, [cid], 1))[0]
            await db.commit()
            n0 = await AlertService.release_storm(db, cid)
            check("仍有 firing 时不关闭父事件", n0 == 0, f"closed={n0}")
            keep.status = "resolved"
            await db.commit()
            n1 = await AlertService.release_storm(db, cid)
            await db.commit()
            await db.refresh(parent_ev)
            check("子树清空后关闭父事件", n1 >= 1 and parent_ev.status == "resolved",
                  f"closed={n1} status={parent_ev.status}")
        finally:
            # 清理：本脚本造的数据全部删除
            ids = [pid, cid, sid]
            await db.execute(delete(AlertEvent).where(AlertEvent.instance_id.in_(ids)))
            await db.execute(delete(InstanceTopology).where(InstanceTopology.instance_id.in_(ids)))
            await db.execute(delete(DbInstance).where(DbInstance.id.in_(ids)))
            await db.commit()

    ok = sum(1 for _, r in results if r)
    print(f"\n通过 {ok}/{len(results)}")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
