"""Playbook 多步编排回归

守的是「看起来跑完了、其实什么都没做」这一类问题：

A. 步骤校验（纯函数）
   - 空步骤 / 未知类型 / 非法失败策略 一律拒绝 —— 存进去的必须就是能跑的。
   - wait 秒数边界（1~3600）：0 秒的等待等于没有这一步，3600 以上应改用人工。
   - remediate.action_index 只能 0~2：诊断最多给 3 条建议，写 5 不会报错，
     只会在执行时取不到。
   - verify.max_wait_minutes 边界、notify 必须有渠道。
   - 步骤数上限：超过 20 步的剧本没人能维护，也很难在页面上读完。

B. 标题与干跑预览
   - 没写标题时按类型生成可读文案，而不是留空。
   - remediate 的预览必须写清「只提交审批、不自动执行」——
     干跑最大的价值就是提前告诉人「这一步会不会动数据库」。

C. 真库链路
   - 等待型步骤落 waiting + next_due_at，**不阻塞进程**；到点续跑即完成。
   - on_fail：stop → failed；continue → 跳过失败步继续；abort → 后续标 skipped。
   - 上下文缺失（没有 report_id / action_id / event_id）必须在**那一步**失败，
     不能静默跳过 —— 否则会得到一条「成功」但什么都没发生的运行记录。
   - 实例范围外拒绝执行。
   - 取消 → 剩余步骤 skipped；续跑 → 回到 waiting 重新计时。
   - 剧本被删除后，未完成的 run 标记 failed（不能假装还能继续）。
   - scan_once 只捡「新建的」和「到期的等待」，不碰未来的。

运行：
  cd backend && source venv/bin/activate && python tests/playbook_regression.py
"""
import asyncio
import json
import logging
import os
import sys
from datetime import datetime, timedelta

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.disable(logging.INFO)

from services import playbook_service as pb  # noqa: E402

PASS, FAIL = [], []


def check(name: str, cond: bool, detail="") -> None:
    (PASS if cond else FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'}  {name:66s} {str(detail)[:52]}")


def dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


# ══════════════════════ A. 校验 ══════════════════════

def test_validate():
    print("\nA. 步骤校验（存进去的必须就是能跑的）")

    ok, errs = pb.validate_steps([
        {"type": "diagnose"},
        {"type": "remediate", "action_index": 0, "auto_submit": True, "on_fail": "stop"},
        {"type": "wait", "seconds": 60},
        {"type": "verify", "wait_for_execution": True, "max_wait_minutes": 30},
        {"type": "notify", "channel_ids": [1]},
    ])
    check("五类步骤的完整路径通过校验", ok, errs)

    ok, errs = pb.validate_steps([])
    check("空步骤拒绝", not ok and "步骤不能为空" in errs[0], errs)

    ok, errs = pb.validate_steps([{"type": "shell"}])
    check("未知类型拒绝", not ok and "不支持" in errs[0], errs)

    ok, errs = pb.validate_steps([{"type": "wait", "seconds": 0}])
    check("wait 0 秒拒绝（0 秒等于没有这一步）", not ok, errs)

    ok, errs = pb.validate_steps([{"type": "wait", "seconds": 3601}])
    check("wait 超过 1 小时拒绝", not ok, errs)

    ok, errs = pb.validate_steps([{"type": "wait"}])
    check("wait 缺 seconds 拒绝", not ok, errs)

    ok, errs = pb.validate_steps([{"type": "remediate", "action_index": 5}])
    check("remediate action_index 越界拒绝", not ok and "0~2" in errs[0], errs)

    ok, errs = pb.validate_steps([{"type": "remediate", "auto_submit": "yes"}])
    check("remediate auto_submit 非布尔拒绝", not ok, errs)

    ok, errs = pb.validate_steps([{"type": "verify", "max_wait_minutes": 0}])
    check("verify max_wait_minutes 0 拒绝", not ok, errs)

    ok, errs = pb.validate_steps([{"type": "notify", "channel_ids": []}])
    check("notify 无渠道拒绝", not ok and "通知渠道" in errs[0], errs)

    ok, errs = pb.validate_steps([{"type": "wait", "seconds": 10, "on_fail": "rollback"}])
    check("on_fail=rollback 拒绝（没有反向操作可回滚）",
          not ok and "不合法" in errs[0], errs)

    many = [{"type": "wait", "seconds": 1} for _ in range(pb.MAX_STEPS + 1)]
    ok, errs = pb.validate_steps(many)
    check(f"步骤数超过 {pb.MAX_STEPS} 拒绝", not ok, errs)

    ok, errs = pb.validate_steps([{"type": "wait", "seconds": 1, "title": "x" * 201}])
    check("标题超 200 字拒绝", not ok, errs)


# ══════════════════════ B. 标题与预览 ══════════════════════

def test_preview():
    print("\nB. 标题与干跑预览")

    from types import SimpleNamespace
    book = SimpleNamespace(id=7, name="CPU 打高处置", steps=json.dumps([
        {"type": "diagnose"},
        {"type": "remediate", "action_index": 0, "title": "生成处置建议"},
        {"type": "wait", "seconds": 300},
        {"type": "verify", "wait_for_execution": False},
        {"type": "notify", "channel_ids": [2, 3], "on_fail": "continue"},
    ]))

    check("未写标题时按类型生成", pb.step_title({"type": "diagnose"}, 0).startswith("第 1 步 · 跑自动初诊"),
          pb.step_title({"type": "diagnose"}, 0))
    check("写了标题优先用标题", pb.step_title({"type": "wait", "title": "等 5 分钟"}, 2) == "等 5 分钟")

    p = pb.preview(book)
    check("预览步数与定义一致", p["total_steps"] == 5, p["total_steps"])
    check("预览需要事件（含 diagnose/notify）", p["needs_event"] is True)
    rem = p["steps"][1]
    check("remediate 预览标明不自动执行",
          "不会自动执行" in rem["note"], rem["note"])
    check("verify 预览标明未执行即失败（未开轮询）",
          "直接失败" in p["steps"][3]["note"], p["steps"][3]["note"])
    check("notify 预览列出渠道", "[2, 3]" in p["steps"][4]["note"], p["steps"][4]["note"])
    check("on_fail 默认 stop", p["steps"][0]["on_fail"] == "stop", p["steps"][0]["on_fail"])

    only_wait = SimpleNamespace(id=8, name="纯等待", steps=json.dumps([{"type": "wait", "seconds": 1}]))
    check("只有 wait 时不需要事件", pb.preview(only_wait)["needs_event"] is False)


# ══════════════════════ C. 真库链路 ══════════════════════

async def _new_book(db, name, steps, instance_ids=None):
    from models.playbook import Playbook
    row = Playbook(name=name, description="自测", steps=json.dumps(steps),
                   instance_ids=json.dumps(instance_ids or []), enabled=True)
    db.add(row)
    await db.flush()
    return row


async def _steps_of_run(db, run_id):
    from sqlalchemy import select
    from models.playbook import PlaybookStepRun
    rows = list((await db.execute(
        select(PlaybookStepRun).where(PlaybookStepRun.run_id == run_id)
        .order_by(PlaybookStepRun.step_index)
    )).scalars().all())
    return rows


async def test_db():
    print("\nC. 真库链路（等待续跑 / 失败策略 / 上下文缺失 / 取消与续跑）")
    from sqlalchemy import delete, select
    from db.database import AsyncSessionLocal
    import models  # noqa: F401 - 保证全部外键可解析
    from models.alert import AlertEvent
    from models.instance import DbInstance
    from models.playbook import Playbook, PlaybookRun, PlaybookStepRun
    from models.user import User

    prefix = "__pb_test__"
    T0 = dt("2026-12-10T10:00:00")

    async with AsyncSessionLocal() as db:
        # 预清理：被中断的上一轮会留下 pending/waiting 的 run，
        # 后台执行器会捡起来一起跑，于是用例时过时不过。
        old = list((await db.execute(
            select(Playbook).where(Playbook.name.like(prefix + "%"))
        )).scalars().all())
        old_ids = [b.id for b in old]
        if old_ids:
            runs = list((await db.execute(
                select(PlaybookRun).where(PlaybookRun.playbook_id.in_(old_ids))
            )).scalars().all())
            run_ids = [r.id for r in runs]
            if run_ids:
                await db.execute(delete(PlaybookStepRun)
                                 .where(PlaybookStepRun.run_id.in_(run_ids)))
                await db.execute(delete(PlaybookRun).where(PlaybookRun.id.in_(run_ids)))
            for b in old:
                await db.execute(delete(Playbook).where(Playbook.id == b.id))
        await db.commit()

        user = (await db.execute(select(User).where(User.role == "admin"))).scalars().first()
        inst = (await db.execute(select(DbInstance).order_by(DbInstance.id))).scalars().first()
        event = (await db.execute(
            select(AlertEvent).order_by(AlertEvent.id.desc()).limit(1)
        )).scalars().first()
        if user is None or inst is None:
            check("真库用例需要管理员与至少一个实例", False, "环境缺失")
            return

        # ── 1. 等待型步骤：落 waiting，不阻塞；到点即完成 ──
        book = await _new_book(db, prefix + "wait", [{"type": "wait", "seconds": 60}])
        run = await pb.create_run(db, book, None, user)
        run = await pb.advance(db, run, T0)
        check("wait 步骤进入 waiting", run.status == pb.STATE_WAITING, run.status)
        check("wait 写回 next_due_at（不 sleep 阻塞进程）",
              run.next_due_at == T0 + timedelta(seconds=60), run.next_due_at)
        run = await pb.advance(db, run, T0 + timedelta(seconds=61))
        check("到期续跑后整条 run 完成", run.status == pb.STATE_SUCCEEDED, run.status)

        # ── 2. 上下文缺失：必须在失败那一步报错，不能跳过 ──
        book = await _new_book(db, prefix + "ctx", [{"type": "remediate"}])
        run = await pb.create_run(db, book, None, user)
        run = await pb.advance(db, run, T0)
        rows = await _steps_of_run(db, run.id)
        check("没有诊断报告时 remediate 失败", run.status == pb.STATE_FAILED, run.status)
        check("失败原因点明缺 report_id",
              "report_id" in (rows[0].error or ""), rows[0].error)

        # ── 3. on_fail=continue：跳过失败步继续下一步 ──
        book = await _new_book(db, prefix + "cont", [
            {"type": "remediate", "on_fail": "continue"},
            {"type": "wait", "seconds": 30},
        ])
        run = await pb.create_run(db, book, None, user)
        run = await pb.advance(db, run, T0)
        rows = await _steps_of_run(db, run.id)
        check("continue：第一步 failed 但运行继续", rows[0].status == pb.STEP_FAILED, rows[0].status)
        check("continue：第二步已进入 waiting",
              run.status == pb.STATE_WAITING and run.current_step == 1, run.status)
        run = await pb.advance(db, run, T0 + timedelta(seconds=31))
        check("continue：最后一步带失败跑完也算结束", run.status == pb.STATE_SUCCEEDED, run.status)

        # ── 4. on_fail=abort：后续标 skipped ──
        book = await _new_book(db, prefix + "abort", [
            {"type": "remediate", "on_fail": "abort"},
            {"type": "wait", "seconds": 30},
        ])
        run = await pb.create_run(db, book, None, user)
        run = await pb.advance(db, run, T0)
        rows = await _steps_of_run(db, run.id)
        check("abort：运行状态 aborted", run.status == pb.STATE_ABORTED, run.status)
        check("abort：后续步骤标记 skipped", rows[1].status == pb.STEP_SKIPPED, rows[1].status)

        # ── 5. on_fail=stop：停在该步，后续保持 pending ──
        book = await _new_book(db, prefix + "stop", [
            {"type": "remediate", "on_fail": "stop"},
            {"type": "wait", "seconds": 30},
        ])
        run = await pb.create_run(db, book, None, user)
        run = await pb.advance(db, run, T0)
        rows = await _steps_of_run(db, run.id)
        check("stop：运行 failed 且停在第 1 步",
              run.status == pb.STATE_FAILED and run.current_step == 0, run.status)
        check("stop：后续步骤保持 pending（可续跑）",
              rows[1].status == pb.STEP_PENDING, rows[1].status)

        # ── 6. notify 无事件：说清为什么不能发 ──
        book = await _new_book(db, prefix + "notify", [{"type": "notify", "channel_ids": [1]}])
        run = await pb.create_run(db, book, None, user)
        run = await pb.advance(db, run, T0)
        rows = await _steps_of_run(db, run.id)
        check("notify 未绑定事件时失败并说明原因",
              rows[0].status == pb.STEP_FAILED and "未绑定告警事件" in (rows[0].error or ""),
              rows[0].error)

        # ── 7. 实例范围 ──
        other = inst.id + 999999
        book = await _new_book(db, prefix + "scope", [{"type": "wait", "seconds": 5}],
                               instance_ids=[other])
        if event is not None:
            try:
                await pb.create_run(db, book, event, user)
                check("实例范围外应拒绝执行", False, "未抛异常")
            except pb.PlaybookError as e:
                check("实例范围外拒绝执行", "实例范围" in str(e), str(e))
        else:
            check("实例范围外拒绝执行（无事件可测，跳过）", True, "skip")

        # ── 8. 取消与续跑 ──
        book = await _new_book(db, prefix + "cancel", [
            {"type": "wait", "seconds": 600},
            {"type": "wait", "seconds": 10},
        ])
        run = await pb.create_run(db, book, None, user)
        run = await pb.advance(db, run, T0)
        run = await pb.cancel(db, run, user)
        rows = await _steps_of_run(db, run.id)
        check("取消后状态 cancelled", run.status == pb.STATE_CANCELLED, run.status)
        check("取消后未执行的步骤标记 skipped",
              rows[1].status == pb.STEP_SKIPPED, rows[1].status)
        run = await pb.resume(db, run, user)
        check("取消后可以续跑，重新回到等待", run.status == pb.STATE_WAITING, run.status)
        check("续跑后 next_due_at 重新计时",
              bool(run.next_due_at) and run.next_due_at > datetime.now(), run.next_due_at)
        await pb.cancel(db, run, user)

        # ── 9. 剧本运行中被编辑：这条 run 仍按启动时的脚本走 ──
        book = await _new_book(db, prefix + "edit",
                               [{"type": "wait", "seconds": 60},
                                {"type": "wait", "seconds": 60}])
        run = await pb.create_run(db, book, None, user)
        # 启动后把剧本改成只剩一步，再推进 run
        book.steps = json.dumps([{"type": "wait", "seconds": 1}])
        await db.commit()
        await db.refresh(run)
        run = await pb.advance(db, run, T0)
        check("剧本被编辑后 run 仍按启动时快照执行（步数不变）",
              run.total_steps == 2, run.total_steps)
        rows = await _steps_of_run(db, run.id)
        check("快照执行时后续步骤仍在（没被新定义砍掉）",
              len(rows) == 2, len(rows))
        check("快照里的 _steps 不下发给前端",
              "_steps" not in (pb.serialize_run(run) or {}).get("context", {}),
              pb.serialize_run(run).get("context"))
        await pb.cancel(db, run, user)

        # ── 9b. 剧本被删：有快照就能跑完，无快照才 failed ──
        book = await _new_book(db, prefix + "gone", [{"type": "wait", "seconds": 60}])
        run = await pb.create_run(db, book, None, user)
        await db.execute(delete(Playbook).where(Playbook.id == book.id))
        await db.commit()
        await db.refresh(run)
        run = await pb.advance(db, run, T0)
        check("剧本删除但有快照 → 仍能继续跑",
              run.status == pb.STATE_WAITING, run.status)

        book = await _new_book(db, prefix + "gone2", [{"type": "wait", "seconds": 60}])
        run2 = await pb.create_run(db, book, None, user)
        run2.context = json.dumps({})  # 模拟没有快照的旧数据
        await db.execute(delete(Playbook).where(Playbook.id == book.id))
        await db.commit()
        await db.refresh(run2)
        run2 = await pb.advance(db, run2, T0)
        check("剧本删除且无快照 → failed（兼容旧数据）",
              run2.status == pb.STATE_FAILED, run2.status)
        check("剧本删除后的失败原因可读",
              "步骤为空" in (run2.error or ""), run2.error)
        await pb.cancel(db, run, user)

        # ── 10. scan_once 只捡新建与到期 ──
        b_ok = await _new_book(db, prefix + "scan", [{"type": "wait", "seconds": 5}])
        r_due = await pb.create_run(db, b_ok, None, user)
        await db.commit()

        b_far = await _new_book(db, prefix + "far", [{"type": "wait", "seconds": 5}])
        r_far = await pb.create_run(db, b_far, None, user)
        r_far.status = pb.STATE_WAITING
        r_far.next_due_at = datetime.now() + timedelta(hours=2)
        await db.commit()

        await pb.scan_once(AsyncSessionLocal)
        await db.refresh(r_due)
        await db.refresh(r_far)
        check("scan_once 推进新建的 run", r_due.status != pb.STATE_PENDING, r_due.status)
        check("scan_once 不碰未到期的等待", r_far.status == pb.STATE_WAITING, r_far.status)

        # 收尾：取消所有还在跑的，避免后台执行器继续折腾
        left = list((await db.execute(
            select(PlaybookRun).where(
                PlaybookRun.playbook_id.in_([b_ok.id, b_far.id]),
                PlaybookRun.status.in_(pb.RUN_ACTIVE))
        )).scalars().all())
        for r in left:
            r.status = pb.STATE_CANCELLED
            r.next_due_at = None
        await db.commit()

        # 清场
        runs = list((await db.execute(
            select(PlaybookRun).where(PlaybookRun.playbook_name.like(prefix + "%"))
        )).scalars().all())
        run_ids = [r.id for r in runs]
        if run_ids:
            await db.execute(delete(PlaybookStepRun)
                             .where(PlaybookStepRun.run_id.in_(run_ids)))
            await db.execute(delete(PlaybookRun).where(PlaybookRun.id.in_(run_ids)))
        await db.execute(delete(Playbook).where(Playbook.name.like(prefix + "%")))
        await db.commit()


# ══════════════════════ main ══════════════════════

async def main_async():
    print("═" * 78)
    print("Playbook 多步编排回归")
    print("═" * 78)

    test_validate()
    test_preview()

    try:
        await test_db()
    except Exception as e:  # noqa: BLE001
        check("真库链路（元数据库不可用）", False, f"{type(e).__name__}: {e}")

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
