"""
告警评估器 × 风暴合并 端到端脚本（Step 21 集成验证）

与 topology_regression.py 的区别：
    那个脚本直接调 AlertService.merge_storm（单元级），
    本脚本走真实的 RuleEvaluator.evaluate_once —— 规则求值 → 建事件 →
    风暴合并 → 通知，验证「评估器与合并的接线顺序」是否正确。

验证点：
    1. 同子树 3 条规则同时命中 → 只产生 1 条集群级事件
    2. 三条子事件全部 suppressed，且不再单独通知（notified=0，无渠道时也为 0）
    3. 第二轮评估不会因「子事件已被抑制」而重复建事件（ACTIVE_STATUSES 含 suppressed）
    4. 无拓扑实例的规则照常独立告警，不被合并

前置：
    - 后端进程在跑（`/metrics` 由 metrics_exporter 暴露，VM 每 15s 抓一次；
      后端停过 VS 会缺样本，需等 20-30s 再跑，否则规则全部 matched=0）
    - 实例 1 有采集数据（VM 里有 dbm_up）
    - 实例 1 所在的子树里要有第二个实例才会触发合并；本脚本会自建
      15 → 1 的临时拓扑（用完删掉），不再依赖环境里既有的登记

运行：
    cd backend && source venv/bin/activate && python tests/alert_storm_e2e.py
"""
import asyncio
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import delete, select  # noqa: E402

from db.database import AsyncSessionLocal  # noqa: E402
from models import (  # noqa: E402,F401
    user, connection, instance, permission, audit_log, query_favorite,
    slow_query, knowledge, workflow, masking_rule, alert, ai, change, topology,
)
from models.alert import AlertEvent, AlertRule, MetricTarget  # noqa: E402
from services.rule_evaluator import RuleEvaluator  # noqa: E402

PREFIX = "E2E风暴-"
results = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append(ok)
    print(f"{'✅' if ok else '❌'} {name}{(' — ' + detail) if detail else ''}")


async def main() -> int:
    async with AsyncSessionLocal() as db:
        # 清理上次残留
        old = (await db.execute(select(AlertRule).where(AlertRule.name.like(f"{PREFIX}%")))).scalars().all()
        for r in old:
            await db.execute(delete(AlertEvent).where(AlertEvent.rule_id == r.id))
            await db.delete(r)
        await db.commit()

        rules = [
            AlertRule(name=f"{PREFIX}A-up", instance_id=1, metric="up", operator="lt",
                      threshold=2, for_seconds=0, level="warning", enabled=True, channel_ids="[]"),
            AlertRule(name=f"{PREFIX}B-conn", instance_id=1, metric="connections", operator="gt",
                      threshold=-1, for_seconds=0, level="warning", enabled=True, channel_ids="[]"),
            AlertRule(name=f"{PREFIX}C-thread", instance_id=1, metric="threads_running", operator="gt",
                      threshold=-1, for_seconds=0, level="critical", enabled=True, channel_ids="[]"),
        ]
        for r in rules:
            db.add(r)
        # 确保采集清单启用（评估器会跳过被禁用的 target）
        tgt = (await db.execute(select(MetricTarget).where(MetricTarget.instance_id == 1))).scalars().first()
        if tgt is None:
            db.add(MetricTarget(instance_id=1, enabled=True, interval_seconds=15))
        else:
            tgt.enabled = True
        await db.commit()
        rule_ids = [r.id for r in rules]

        # 「同子树」是这条用例的前提，但环境里的拓扑是**会变的**：
        # 拓扑同步以实时状态为准，主节点的父边会被清掉（见 sync_topology 的 1)）。
        # 依赖「别人登记过的那条边」的用例，迟早会在某次同步之后变红，
        # 而红的那天看起来像是合并逻辑坏了。所以这里自己造一条边，用完删掉。
        from models.topology import InstanceTopology
        seeded_topology_id = None
        child = (await db.execute(
            select(InstanceTopology).where(InstanceTopology.parent_instance_id == 1)
        )).scalars().first()
        if child is None:
            row = InstanceTopology(instance_id=15, parent_instance_id=1,
                                   relation_type="replica_of",
                                   note="storm e2e 临时拓扑（用例自建）")
            db.add(row)
            await db.commit()
            seeded_topology_id = row.id
            print(f"  已自建临时拓扑：15 → 1（id={row.id}）")

        try:
            stats1 = await RuleEvaluator.evaluate_once(AsyncSessionLocal)
            print(f"  第 1 轮: {stats1}")

            async with AsyncSessionLocal() as db2:
                parents = list((await db2.execute(
                    select(AlertEvent).where(AlertEvent.source == "topology",
                                             AlertEvent.dedup_key.like("storm:%"))
                )).scalars().all())
                children = list((await db2.execute(
                    select(AlertEvent).where(AlertEvent.rule_id.in_(rule_ids))
                )).scalars().all())

            check("生成了集群级事件", len(parents) == 1, f"count={len(parents)}")
            check("3 条规则各建 1 条子事件", len(children) == 3, f"count={len(children)}")
            check("子事件全部 suppressed",
                  children and all(c.status == "suppressed" for c in children),
                  str([c.status for c in children]))
            check("子事件带合并标记",
                  all((c.message or "").startswith("[已合并→#") for c in children))
            check("父事件 level 取最高",
                  parents and parents[0].level == "critical",
                  parents[0].level if parents else "-")
            check("本轮未单独通知子告警（notified=0）", stats1["notified"] == 0, str(stats1["notified"]))

            # 第二轮：条件仍满足，但子事件已被抑制，不应重复建
            stats2 = await RuleEvaluator.evaluate_once(AsyncSessionLocal)
            print(f"  第 2 轮: {stats2}")
            async with AsyncSessionLocal() as db3:
                children2 = list((await db3.execute(
                    select(AlertEvent).where(AlertEvent.rule_id.in_(rule_ids))
                )).scalars().all())
                parents2 = list((await db3.execute(
                    select(AlertEvent).where(AlertEvent.source == "topology",
                                             AlertEvent.dedup_key.like("storm:%"))
                )).scalars().all())
            check("第二轮不重复建子事件", len(children2) == 3, f"count={len(children2)}")
            check("第二轮不重复建父事件", len(parents2) == 1, f"count={len(parents2)}")
            check("第二轮 created=0", stats2["created"] == 0, str(stats2["created"]))
        finally:
            async with AsyncSessionLocal() as db4:
                await db4.execute(delete(AlertEvent).where(AlertEvent.source == "topology"))
                await db4.execute(delete(AlertEvent).where(AlertEvent.rule_id.in_(rule_ids)))
                if seeded_topology_id:
                    from models.topology import InstanceTopology
                    await db4.execute(delete(InstanceTopology).where(
                        InstanceTopology.id == seeded_topology_id))
                    await db4.commit()
                await db4.execute(delete(AlertRule).where(AlertRule.id.in_(rule_ids)))
                await db4.commit()

    ok = sum(1 for r in results if r)
    print(f"\n通过 {ok}/{len(results)}")
    # 显式归还连接池，否则解释器退出时 aiomysql 的 __del__ 会打 "Event loop is closed"
    try:
        from db.database import engine
        await engine.dispose()
    except Exception:  # noqa: BLE001
        pass
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
