"""
Playbook 多步编排执行器

一句话：**把「先诊断、再处置、等一会儿、看有没有好转、最后通知」固化成一条路径，
需要时一键跑，每步都留痕。**

核心口径
--------
1. **只做编排，不做自动决策**。剧本在事件详情里人工触发；`remediate` 步骤只会
   「生成处置建议 + 提交审批」，绝不自动 approve / execute —— 高危动作必须有人签字。
2. **没有自动回滚**。kill_session / create_index / custom_sql 都没有反向操作，
   失败策略只有 stop / continue / abort 三种真实语义。提供一个假的 rollback
   选项，等于让人以为「失败会自动恢复」。
3. **等待型步骤不阻塞进程**。`wait` 与「等处置执行完」都把 `next_due_at` 写回
   run，由 10s 定时器续跑。用 sleep 等 30 分钟会占住事件循环，还会随重启丢失进度。
4. **跨步骤依赖显式记录**。报告 id / 动作 id / 验证 id 写进 run.context，
   而不是「取该事件最近一条」—— 两个剧本同时跑就会张冠李戴。
5. **上下文缺失要在那一步失败，不要跳过**。没有诊断报告就做不了处置，
   硬跳过去只会得到一条「看起来跑完了、其实什么都没做」的记录。

执行器自身异常绝不外抛，单条 run 失败只记日志继续下一条。
"""
import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import and_, or_, select

from models.alert import AlertEvent
from models.playbook import Playbook, PlaybookRun, PlaybookStepRun
from models.user import User
from services import notify_service

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 10
MAX_STEPS = 20
MAX_ROUND_RUNS = 20

STEP_TYPES = {
    "diagnose": "跑自动初诊（RCA）",
    "remediate": "生成处置建议并提交审批",
    "wait": "等待若干秒",
    "verify": "排期/查询处置后验证",
    "notify": "发送通知",
}
ON_FAIL = {"stop": "失败即停（默认）", "continue": "记失败继续", "abort": "失败终止，后续标记跳过"}

STATE_PENDING = "pending"
STATE_RUNNING = "running"
STATE_WAITING = "waiting"
STATE_SUCCEEDED = "succeeded"
STATE_FAILED = "failed"
STATE_ABORTED = "aborted"
STATE_CANCELLED = "cancelled"

STEP_PENDING = "pending"
STEP_RUNNING = "running"
STEP_WAITING = "waiting"
STEP_DONE = "done"
STEP_FAILED = "failed"
STEP_SKIPPED = "skipped"

RUN_ACTIVE = (STATE_PENDING, STATE_RUNNING, STATE_WAITING)


class PlaybookError(Exception):
    """剧本配置或执行前置条件不满足"""


# ── 解析与校验 ──────────────────────────────────────────────────────────

def _loads(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return default
    return value if isinstance(value, type(default)) else default


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def parse_int_list(raw: Any) -> List[int]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        out = []
        for v in raw:
            try:
                out.append(int(v))
            except (TypeError, ValueError):
                continue
        return out
    if isinstance(raw, str):
        return parse_int_list(_loads(raw, []))
    return []


def parse_steps(raw: Optional[str]) -> List[Dict[str, Any]]:
    """JSON → 步骤列表。脏数据返回空列表，不抛异常（执行器只认校验过的步骤）"""
    data = _loads(raw, [])
    if not isinstance(data, list):
        return []
    return [s for s in data if isinstance(s, dict)]


def validate_steps(steps: Any) -> Tuple[bool, List[str]]:
    """整体校验，返回 (ok, errors)。

    为什么整组校验而不是逐行：步骤之间存在顺序依赖（先诊断才有报告可处置），
    允许「存到一半的非法组合」进库，等于把错误推迟到执行时才暴露。
    """
    errs: List[str] = []
    if not isinstance(steps, list) or not steps:
        return False, ["步骤不能为空"]
    if len(steps) > MAX_STEPS:
        errs.append(f"步骤最多 {MAX_STEPS} 步（当前 {len(steps)}）")

    for i, step in enumerate(steps):
        no = i + 1
        if not isinstance(step, dict):
            errs.append(f"第 {no} 步不是对象")
            continue
        stype = str(step.get("type") or "").strip().lower()
        if stype not in STEP_TYPES:
            errs.append(f"第 {no} 步类型 `{stype or '空'}` 不支持"
                        f"（可选：{'/'.join(STEP_TYPES)}）")
            continue

        on_fail = str(step.get("on_fail") or "stop").lower()
        if on_fail not in ON_FAIL:
            errs.append(f"第 {no} 步失败策略 `{on_fail}` 不合法（可选：{'/'.join(ON_FAIL)}）")

        title = step.get("title")
        if title is not None and len(str(title)) > 200:
            errs.append(f"第 {no} 步标题超过 200 字")

        if stype == "wait":
            sec = step.get("seconds")
            try:
                sec = int(sec)
            except (TypeError, ValueError):
                errs.append(f"第 {no} 步 wait 需要 seconds（整数秒）")
                continue
            if not 1 <= sec <= 3600:
                errs.append(f"第 {no} 步 seconds 需在 1~3600 之间（当前 {sec}）")

        elif stype == "remediate":
            idx = step.get("action_index", 0)
            try:
                idx = int(idx)
            except (TypeError, ValueError):
                errs.append(f"第 {no} 步 action_index 需为整数")
                continue
            if not 0 <= idx <= 2:
                errs.append(f"第 {no} 步 action_index 需在 0~2（诊断最多给 3 条建议）")
            if not isinstance(step.get("auto_submit", True), bool):
                errs.append(f"第 {no} 步 auto_submit 需为布尔值")

        elif stype == "verify":
            mw = step.get("max_wait_minutes", 30)
            try:
                mw = int(mw)
            except (TypeError, ValueError):
                errs.append(f"第 {no} 步 max_wait_minutes 需为整数")
                continue
            if not 1 <= mw <= 1440:
                errs.append(f"第 {no} 步 max_wait_minutes 需在 1~1440 之间（当前 {mw}）")
            if not isinstance(step.get("wait_for_execution", False), bool):
                errs.append(f"第 {no} 步 wait_for_execution 需为布尔值")

        elif stype == "notify":
            if not parse_int_list(step.get("channel_ids")):
                errs.append(f"第 {no} 步 notify 需要至少一个通知渠道")

    return (not errs), errs


def step_title(step: Dict[str, Any], index: int) -> str:
    title = (step.get("title") or "").strip()
    if title:
        return title[:200]
    stype = str(step.get("type") or "").lower()
    return f"第 {index + 1} 步 · {STEP_TYPES.get(stype, stype)}"


def preview(playbook: Playbook, event: Optional[AlertEvent] = None) -> Dict[str, Any]:
    """干跑：只展开「会做什么」，不碰数据库、不产生副作用"""
    steps = parse_steps(playbook.steps)
    rows = []
    needs_event = False
    for i, step in enumerate(steps):
        stype = str(step.get("type") or "").lower()
        if stype in ("diagnose", "notify"):
            needs_event = True
        note = ""
        if stype == "remediate":
            note = "只生成处置建议并提交审批，不会自动执行；执行仍需人工审批"
        elif stype == "verify":
            note = ("动作未执行时按 wait_for_execution 轮询等待"
                    if step.get("wait_for_execution") else "动作未执行则此步直接失败")
        elif stype == "notify":
            note = f"渠道 {parse_int_list(step.get('channel_ids'))}"
        rows.append({
            "index": i,
            "type": stype,
            "type_label": STEP_TYPES.get(stype, stype),
            "title": step_title(step, i),
            "on_fail": str(step.get("on_fail") or "stop").lower(),
            "note": note,
            "needs_event": stype in ("diagnose", "notify"),
        })
    return {
        "playbook_id": playbook.id,
        "name": playbook.name,
        "total_steps": len(rows),
        "needs_event": needs_event,
        "steps": rows,
    }


# ── 序列化 ──────────────────────────────────────────────────────────────

def _dt(value: Any) -> Optional[str]:
    try:
        return value.strftime("%Y-%m-%d %H:%M:%S") if value else None
    except Exception:  # noqa: BLE001
        return None


def serialize_playbook(row: Playbook) -> Dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "steps": parse_steps(row.steps),
        "instance_ids": parse_int_list(row.instance_ids),
        "enabled": bool(row.enabled),
        "created_at": _dt(row.__dict__.get("created_at")),
        "updated_at": _dt(row.__dict__.get("updated_at")),
    }


def serialize_step(row: PlaybookStepRun) -> Dict[str, Any]:
    return {
        "id": row.id,
        "step_index": row.step_index,
        "step_type": row.step_type,
        "title": row.title,
        "status": row.status,
        "started_at": _dt(row.started_at),
        "finished_at": _dt(row.finished_at),
        "detail": _loads(row.detail, {}),
        "error": row.error,
    }


def serialize_run(row: PlaybookRun, steps: Optional[Sequence[PlaybookStepRun]] = None) -> Dict[str, Any]:
    data = {
        "id": row.id,
        "playbook_id": row.playbook_id,
        "playbook_name": row.playbook_name,
        "event_id": row.event_id,
        "instance_id": row.instance_id,
        "status": row.status,
        "current_step": row.current_step,
        "total_steps": row.total_steps,
        "next_due_at": _dt(row.next_due_at),
        "started_at": _dt(row.started_at),
        "finished_at": _dt(row.finished_at),
        "triggered_by": row.triggered_by,
        "error": row.error,
        # 下划线开头的是内部键（如 _steps 快照），不下发：前端要的是 report_id /
        # action_id 这类可点进去的引用，整份 steps 快照只会撑大响应。
        "context": {k: v for k, v in (_loads(row.context, {}) or {}).items()
                    if not str(k).startswith("_")},
    }
    if steps is not None:
        data["steps"] = [serialize_step(s) for s in sorted(steps, key=lambda x: x.step_index)]
    return data


def serialize_run_brief(row: PlaybookRun) -> Dict[str, Any]:
    return serialize_run(row, None)


# ── 创建与推进 ──────────────────────────────────────────────────────────

async def _resolve_user(db, user_id: Optional[int]) -> Optional[User]:
    if not user_id:
        return None
    row = await db.get(User, user_id)
    if row is None or not row.is_active:
        # 触发人已被停用：执行继续，但记录里保留原 id，后续步骤用 admin 兜底
        return None
    return row


async def _fallback_admin(db) -> Optional[User]:
    return (await db.execute(
        select(User).where(User.role == "admin", User.is_active.is_(True))
        .order_by(User.id)
    )).scalars().first()


async def actor_for(db, run: PlaybookRun) -> Tuple[Optional[User], str]:
    """执行动作时用谁的身份：优先触发人，其次任一管理员"""
    user = await _resolve_user(db, run.triggered_by)
    if user is not None:
        return user, ""
    admin = await _fallback_admin(db)
    if admin is None:
        return None, "找不到可用的执行身份（触发人已停用且无启用中的管理员）"
    return admin, "触发人不可用，已改用管理员身份执行"


async def create_run(db, playbook: Playbook, event: Optional[AlertEvent],
                     user: User) -> PlaybookRun:
    steps = parse_steps(playbook.steps)
    ok, errs = validate_steps(steps)
    if not ok:
        raise PlaybookError("剧本步骤不合法：" + "；".join(errs[:5]))
    if not playbook.enabled:
        raise PlaybookError("剧本已停用")

    if event is not None:
        scope = parse_int_list(playbook.instance_ids)
        if scope and event.instance_id not in scope:
            raise PlaybookError("该剧本不适用于此实例（超出剧本实例范围）")

    run = PlaybookRun(
        playbook_id=playbook.id,
        playbook_name=playbook.name,
        event_id=event.id if event is not None else None,
        instance_id=event.instance_id if event is not None else None,
        status=STATE_PENDING,
        current_step=0,
        total_steps=len(steps),
        triggered_by=user.id,
        started_at=datetime.now(),
        # 步骤定义在启动时**快照**进 context：剧本运行中被编辑，
        # 正在跑的这条 run 仍按当初批准的脚本走。
        # 否则「第 3 步突然变成另一个动作」的现场无法复盘，
        # 也让「干跑时看到的」与「实际执行的」不是同一份东西。
        context=_dumps({"_steps": steps}),
    )
    db.add(run)
    await db.flush()

    # 步骤行先全部建出来（pending），执行时按索引更新 —— 这样「还没跑到的步骤」
    # 在前端也是可见的，而不是跑一步冒一行。
    for i, step in enumerate(steps):
        db.add(PlaybookStepRun(
            run_id=run.id,
            step_index=i,
            step_type=str(step.get("type") or "").lower(),
            title=step_title(step, i),
            status=STEP_PENDING,
        ))
    await db.flush()
    return run


async def advance(db, run: PlaybookRun, now: Optional[datetime] = None,
                  session_factory=None) -> PlaybookRun:
    """把 run 推进到「跑完 / 失败 / 需要等待」为止

    单次调用最多走完所有步骤；遇到等待型步骤立即返回（由定时器续跑）。
    """
    now = now or datetime.now()
    steps = parse_steps(await _steps_of(db, run))
    if not steps:
        run.status = STATE_FAILED
        run.error = "剧本步骤为空或已损坏，无法继续"
        run.finished_at = now
        return run

    run.total_steps = len(steps)
    guard = 0
    while run.status in RUN_ACTIVE and run.current_step < len(steps):
        guard += 1
        if guard > MAX_STEPS + 2:  # 防御：状态机自环时不要转死
            run.status = STATE_FAILED
            run.error = "步骤推进异常（疑似状态机自环），已中止"
            run.finished_at = now
            break

        idx = run.current_step
        step = steps[idx]
        stype = str(step.get("type") or "").lower()
        row = await _step_row(db, run.id, idx)

        # 等待型步骤的续跑：wait 到期即算完成；verify 复查一次条件
        if row is not None and row.status == STEP_WAITING:
            done, err, keep_waiting, detail = await _resume_waiting(
                db, run, step, row, now)
            if keep_waiting:
                run.status = STATE_WAITING
                run.next_due_at = keep_waiting
                await db.flush()
                return run
            if done:
                row.status = STEP_DONE
                row.finished_at = now
                row.detail = _dumps(detail or {})
                run.current_step = idx + 1
                await db.flush()
                continue
            # 没等到 → 按失败处理
            row.status = STEP_FAILED
            row.finished_at = now
            row.error = err or "等待超时"
            keep_going = await _apply_on_fail(db, run, steps, idx, row.error, now)
            await db.flush()
            if keep_going:
                continue
            return run

        # 正常执行一步
        row = row or PlaybookStepRun(run_id=run.id, step_index=idx,
                                     step_type=stype, title=step_title(step, idx))
        if row.id is None:
            db.add(row)
        row.status = STEP_RUNNING
        row.started_at = row.started_at or now

        try:
            result = await _execute_step(db, run, step, stype, now)
            if result.get("waiting"):
                row.status = STEP_WAITING
                row.detail = _dumps(result.get("detail") or {})
                run.status = STATE_WAITING
                run.next_due_at = result["until"]
                await db.flush()
                return run
            row.status = STEP_DONE
            row.finished_at = now
            row.detail = _dumps(result.get("detail") or {})
            row.error = None
            run.current_step = idx + 1
        except Exception as e:  # noqa: BLE001 - 单步失败不拖垮服务
            msg = str(e) or e.__class__.__name__
            row.status = STEP_FAILED
            row.finished_at = now
            row.error = msg[:2000]
            logger.info("剧本 #%s 第 %s 步(%s)失败：%s", run.id, idx + 1, stype, msg)
            keep_going = await _apply_on_fail(db, run, steps, idx, msg, now)
            await db.flush()
            if keep_going:
                continue
            return run

        await db.flush()

    if run.current_step >= len(steps) and run.status in RUN_ACTIVE:
        run.status = STATE_SUCCEEDED
        run.finished_at = now
        run.next_due_at = None
    if session_factory is not None:
        await db.commit()
    return run


async def _apply_on_fail(db, run: PlaybookRun, steps: Sequence[Dict[str, Any]],
                         idx: int, message: str, now: datetime) -> bool:
    """按该步的 on_fail 决定整条 run 的去向。返回 True 表示「继续跑下一步」"""
    policy = str(steps[idx].get("on_fail") or "stop").lower()
    run.next_due_at = None
    run.error = f"第 {idx + 1} 步失败：{message}"[:2000]
    if policy == "continue":
        # 记失败但不阻断：把当前步跳过，继续下一步。
        # 最后一步也允许「带失败跑完」—— 但 run 本身不标 failed：失败事实留在
        # 那一步的 step_runs 里，整条 run 的状态只回答「有没有被拦住」。
        run.current_step = idx + 1
        run.status = STATE_RUNNING
        if idx + 1 >= len(steps):
            run.status = STATE_SUCCEEDED
            run.finished_at = now
            run.error = None
            return False
        return True
    if policy == "abort":
        # 后续步骤必须真的标 skipped：只改 run 状态的话，页面上剩下的步骤
        # 会一直显示「待执行」，看起来像还能自动跑下去。
        run.status = STATE_ABORTED
        run.finished_at = now
        await _mark_skipped(db, run.id, idx + 1)
        return False
    run.status = STATE_FAILED
    run.finished_at = now
    return False


async def _steps_of(db, run: PlaybookRun) -> Optional[str]:
    # 优先用启动时的快照（run.context["_steps"]）：剧本运行中被改了，
    # 这条 run 也还在按当初那版脚本执行。
    # 旧数据没有快照，回落读当前剧本定义（兼容）。
    ctx = _loads(run.context, {})
    snapshot = ctx.get("_steps")
    if isinstance(snapshot, list) and snapshot:
        return _dumps(snapshot)
    if run.playbook_id:
        pb = await db.get(Playbook, run.playbook_id)
        if pb is not None:
            return pb.steps
    # 剧本被删且无快照：已建好的步骤行仍可描述「跑到哪了」，但无法继续执行
    return None


async def _step_row(db, run_id: int, idx: int) -> Optional[PlaybookStepRun]:
    return (await db.execute(
        select(PlaybookStepRun).where(PlaybookStepRun.run_id == run_id,
                                      PlaybookStepRun.step_index == idx)
    )).scalars().first()


async def _mark_skipped(db, run_id: int, from_idx: int) -> int:
    rows = list((await db.execute(
        select(PlaybookStepRun).where(PlaybookStepRun.run_id == run_id,
                                      PlaybookStepRun.step_index >= from_idx,
                                      PlaybookStepRun.status == STEP_PENDING)
    )).scalars().all())
    for r in rows:
        r.status = STEP_SKIPPED
    return len(rows)


async def _resume_waiting(db, run: PlaybookRun, step: Dict[str, Any],
                          row: PlaybookStepRun, now: datetime):
    """续跑等待中的步骤：返回 (done, err, keep_wait_until, detail)"""
    stype = str(step.get("type") or "").lower()
    ctx = _loads(run.context, {})

    if stype == "wait":
        return True, "", None, {"waited_seconds": int(step.get("seconds") or 0)}

    if stype == "verify":
        action_id = ctx.get("action_id")
        if not action_id:
            return False, "上一步没有产出处置动作，无法排期验证", None, {}
        await db.refresh(run)
        state = await _verify_state(db, int(action_id), step)
        if state["ok"]:
            return True, "", None, state["detail"]
        deadline = ctx.get("verify_deadline")
        deadline_dt = _parse_dt(deadline)
        if deadline_dt and now >= deadline_dt:
            return False, state["reason"] or "等待处置执行超时", None, {}
        return False, "", now + timedelta(seconds=30), {}

    # 其它类型不应该停在 waiting，保险起见按完成处理，避免卡死
    return True, "", None, {}


def _parse_dt(raw: Any) -> Optional[datetime]:
    if isinstance(raw, datetime):
        return raw
    if not raw:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(str(raw), fmt)
        except ValueError:
            continue
    return None


async def _verify_state(db, action_id: int, step: Dict[str, Any]) -> Dict[str, Any]:
    """检查处置是否有可验证的东西；ok=True 表示这一步可以收工"""
    from models.ai import AIRemediationAction, ActionVerification
    from services.verification_service import VerificationService

    action = await db.get(AIRemediationAction, action_id)
    if action is None:
        return {"ok": False, "reason": "处置动作已不存在（可能被删除）", "detail": {}}

    if action.status != "executed":
        if not step.get("wait_for_execution"):
            return {"ok": False,
                    "reason": f"处置动作尚未执行（当前状态 {action.status}），验证无法排期",
                    "detail": {}}
        return {"ok": False, "reason": f"处置动作尚未执行（当前状态 {action.status}）",
                "detail": {}}

    row, created = await VerificationService.schedule_for_action(
        db, action, delay_minutes=int(step.get("after_minutes") or 0) or None,
        instance_name=None)
    return {
        "ok": True,
        "reason": "",
        "detail": {
            "verification_id": row.id,
            "action_id": action.id,
            "verification_status": row.status,
            "created": created,
            "metric": getattr(row, "metric", None),
            "due_at": _dt(row.due_at),
            "note": getattr(row, "note", None),
        },
    }


async def _execute_step(db, run: PlaybookRun, step: Dict[str, Any],
                        stype: str, now: datetime) -> Dict[str, Any]:
    if stype == "diagnose":
        return await _step_diagnose(db, run, now)
    if stype == "remediate":
        return await _step_remediate(db, run, step, now)
    if stype == "wait":
        seconds = int(step.get("seconds") or 0)
        return {"waiting": True, "until": now + timedelta(seconds=seconds),
                "detail": {"wait_until": _dt(now + timedelta(seconds=seconds))}}
    if stype == "verify":
        return await _step_verify(db, run, step, now)
    if stype == "notify":
        return await _step_notify(db, run, step, now)
    raise PlaybookError(f"不支持的步骤类型 `{stype}`")


async def _step_diagnose(db, run: PlaybookRun, now: datetime) -> Dict[str, Any]:
    if not run.event_id:
        raise PlaybookError("该剧本含 diagnose 步骤，但运行未绑定告警事件")
    from services.triage_service import TriageService

    user, note = await actor_for(db, run)
    if user is None:
        raise PlaybookError(note)
    report = await TriageService.trigger(db, user, int(run.event_id))
    await db.refresh(run)
    if report.status != "done":
        raise PlaybookError(f"初诊未成功（状态 {report.status}）：{report.error or '无错误信息'}")
    ctx = _loads(run.context, {})
    ctx["report_id"] = report.id
    run.context = _dumps(ctx)
    return {"detail": {"report_id": report.id, "status": report.status,
                       "instance_name": report.instance_name,
                       "actor": "fallback_admin" if note else "triggered_by"}}


async def _step_remediate(db, run: PlaybookRun, step: Dict[str, Any],
                          now: datetime) -> Dict[str, Any]:
    ctx = _loads(run.context, {})
    report_id = ctx.get("report_id")
    if not report_id:
        raise PlaybookError("该步骤需要前序 diagnose 步骤产出的诊断报告，但上下文里没有 report_id")
    from models.ai import AIRemediationAction
    from services.remediation_service import RemediationService

    user, note = await actor_for(db, run)
    if user is None:
        raise PlaybookError(note)

    await RemediationService.create_from_report(db, int(report_id), user)
    await db.refresh(run)

    rows = list((await db.execute(
        select(AIRemediationAction)
        .where(AIRemediationAction.report_id == int(report_id))
        .order_by(AIRemediationAction.id)
    )).scalars().all())
    idx = int(step.get("action_index") or 0)
    if idx >= len(rows):
        raise PlaybookError(f"诊断报告只有 {len(rows)} 条处置建议，取不到第 {idx + 1} 条")
    action = rows[idx]

    submitted = False
    if step.get("auto_submit", True) and action.status == "suggested":
        await RemediationService.submit(db, action.id, user)
        submitted = True
        await db.refresh(action)

    ctx["action_id"] = action.id
    run.context = _dumps(ctx)
    return {"detail": {
        "action_id": action.id,
        "title": action.title,
        "action_type": action.action_type,
        "risk_level": action.risk_level,
        "status": action.status,
        "submitted": submitted,
        "note": "仅生成建议并提交审批，未自动执行" if submitted else "仅生成建议，未提交审批",
        "actor": "fallback_admin" if note else "triggered_by",
    }}


async def _step_verify(db, run: PlaybookRun, step: Dict[str, Any],
                       now: datetime) -> Dict[str, Any]:
    ctx = _loads(run.context, {})
    action_id = ctx.get("action_id")
    if not action_id:
        raise PlaybookError("该步骤需要前序 remediate 步骤产出的处置动作，但上下文里没有 action_id")

    state = await _verify_state(db, int(action_id), step)
    if state["ok"]:
        return {"detail": state["detail"]}

    if step.get("wait_for_execution"):
        deadline = now + timedelta(minutes=int(step.get("max_wait_minutes") or 30))
        ctx["verify_deadline"] = _dt(deadline)
        run.context = _dumps(ctx)
        return {"waiting": True, "until": now + timedelta(seconds=30),
                "detail": {"waiting_for": "处置执行", "deadline": _dt(deadline),
                           "reason": state["reason"]}}
    raise PlaybookError(state["reason"] or "验证无法排期")


async def _step_notify(db, run: PlaybookRun, step: Dict[str, Any],
                       now: datetime) -> Dict[str, Any]:
    from models.alert import AlertChannel

    channels = parse_int_list(step.get("channel_ids"))
    if not channels:
        raise PlaybookError("notify 步骤未配置通知渠道")
    event = await db.get(AlertEvent, int(run.event_id)) if run.event_id else None
    if event is None:
        raise PlaybookError("该剧本含 notify 步骤，但运行未绑定告警事件（通知内容取自事件）")

    active = list((await db.execute(
        select(AlertChannel).where(AlertChannel.id.in_(channels),
                                   AlertChannel.enabled.is_(True))
    )).scalars().all())
    if not active:
        raise PlaybookError(f"渠道 {channels} 均不存在或已停用")

    note = (step.get("note") or "").strip()
    extra = f"剧本「{run.playbook_name}」第 {run.current_step + 1}/{run.total_steps} 步执行完成"
    if note:
        extra = f"{extra}；{note}"
    ok = await notify_service.notify_event(active, event, extra_note=extra,
                                           title_prefix="📘 [剧本] ")
    if ok <= 0:
        raise PlaybookError("通知全部投递失败")
    return {"detail": {"notified_channels": ok,
                       "channel_names": [c.name for c in active]}}


# ── 人工操作 ────────────────────────────────────────────────────────────

async def resume(db, run: PlaybookRun, user: User) -> PlaybookRun:
    """失败/取消后从当前步继续（不重置已完成的步骤）"""
    if run.status not in (STATE_FAILED, STATE_ABORTED, STATE_CANCELLED, STATE_WAITING):
        raise PlaybookError(f"当前状态 {run.status} 无需续跑")
    if run.status == STATE_WAITING:
        raise PlaybookError("该运行正在等待中，到点会自动继续；如需立刻推进请稍候或先取消")
    run.status = STATE_RUNNING
    run.error = None
    run.next_due_at = None
    # 失败的那一步重置为 pending，重新执行
    row = await _step_row(db, run.id, run.current_step)
    if row is not None and row.status in (STEP_FAILED, STEP_SKIPPED):
        row.status = STEP_PENDING
        row.error = None
        row.started_at = None
        row.finished_at = None
    skipped = list((await db.execute(
        select(PlaybookStepRun).where(PlaybookStepRun.run_id == run.id,
                                      PlaybookStepRun.status == STEP_SKIPPED)
    )).scalars().all())
    for s in skipped:
        if s.step_index >= run.current_step:
            s.status = STEP_PENDING
    await db.flush()
    return await advance(db, run)


async def cancel(db, run: PlaybookRun, user: User) -> PlaybookRun:
    if run.status not in RUN_ACTIVE:
        raise PlaybookError(f"当前状态 {run.status} 不能取消")
    now = datetime.now()
    run.status = STATE_CANCELLED
    run.next_due_at = None
    run.finished_at = now
    await _mark_skipped(db, run.id, run.current_step)
    await db.flush()
    return run


# ── 定时推进 ────────────────────────────────────────────────────────────

async def scan_once(session_factory) -> Dict[str, int]:
    stats = {"due": 0, "advanced": 0, "finished": 0, "errors": 0}
    async with session_factory() as db:
        now = datetime.now()
        runs = list((await db.execute(
            select(PlaybookRun).where(
                or_(
                    # 新建的还没跑过第一步：立刻推进
                    PlaybookRun.status == STATE_PENDING,
                    # 等待中的：到点才推进（文件级不要用 next_due_at <= now 单独兜，
                    # 因为 pending 的 next_due_at 为 NULL，NULL 比较恒为假会把它漏掉）
                    and_(PlaybookRun.status == STATE_WAITING,
                         PlaybookRun.next_due_at.isnot(None),
                         PlaybookRun.next_due_at <= now),
                )
            ).order_by(PlaybookRun.id).limit(MAX_ROUND_RUNS)
        )).scalars().all())
        stats["due"] = len(runs)
        for run in runs:
            try:
                before = run.status
                await advance(db, run, now)
                stats["advanced"] += 1
                if before in RUN_ACTIVE and run.status not in RUN_ACTIVE:
                    stats["finished"] += 1
            except Exception as e:  # noqa: BLE001
                stats["errors"] += 1
                logger.error("剧本运行 #%s 推进失败: %s", run.id, e, exc_info=True)
        await db.commit()
    return stats


class PlaybookRunner:
    """定时推进器（与评估器同频不必要，10s 足够：等待粒度是分钟级）"""

    JOB_ID = "playbook_runner"

    @classmethod
    def start(cls, session_factory) -> bool:
        from core.config import settings
        if not getattr(settings, "PLAYBOOK_ENABLED", True):
            logger.info("剧本执行器已关闭（PLAYBOOK_ENABLED=false）")
            return False
        try:
            from services.scheduler_service import get_scheduler
            sched = get_scheduler()

            async def _job():
                try:
                    stats = await scan_once(session_factory)
                    if any(stats.get(k) for k in ("advanced", "errors", "finished")):
                        logger.info("剧本执行器: %s", stats)
                except Exception as e:  # noqa: BLE001
                    logger.error("剧本执行器轮次异常: %s", e, exc_info=True)

            sched.add_job(_job, trigger="interval",
                          seconds=int(getattr(settings, "PLAYBOOK_INTERVAL_SECONDS", INTERVAL_SECONDS)),
                          id=cls.JOB_ID, replace_existing=True,
                          max_instances=1, coalesce=True)
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("剧本执行器注册失败（不影响主服务）: %s", e)
            return False
