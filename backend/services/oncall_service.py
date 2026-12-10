"""
值班排班计算

设计原则：
- **只存顺序，不物化未来班次**。值班表本质是「第 N 个周期第 k 个人」，
  一个除法就能算出来；把 365 天物化成行，改一次成员顺序就要重排历史。
- **顶班是例外，不是轮转的一部分**。例外有起止时间、有原因、会过期。
- **算不出来就返回 None，不猜**。排班起始时刻在未来 → 「还没开始」；
  成员列表为空 → 「没配」。用第一个人兜底等于让值班表静默说谎。
- 所有函数都显式接收 `now`，不读系统时间 —— 否则「交接时刻前后一分钟」
  这类边界只能靠等真时间到来才能测。

时间口径：全链路用 naive 本地时间（与 alert_events 的 fired_at 一致），
库里 DATETIME 无时区，混入 aware 时间会在比较时抛 TypeError。
"""
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence

ROTATION_DAYS = {"daily": 1, "weekly": 7}
MAX_MEMBERS = 50
MAX_PREVIEW = 30


# ── 解析 ────────────────────────────────────────────────────────────

def parse_int_list(text: Optional[str]) -> List[int]:
    """JSON 数组 → int 列表；坏数据返回空列表（不抛异常）"""
    import json
    if not text:
        return []
    try:
        raw = json.loads(text)
    except (TypeError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    out: List[int] = []
    for v in raw:
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            continue
    return out


def parse_steps(text: Optional[str]) -> List[Dict[str, Any]]:
    """策略步骤 JSON → 规整后的列表；坏数据返回空列表"""
    import json
    if not text:
        return []
    try:
        raw = json.loads(text)
    except (TypeError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    return [s for s in raw if isinstance(s, dict)]


def as_naive(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


# ── 轮转 ────────────────────────────────────────────────────────────

def period_of(rotation: Optional[str]) -> Optional[timedelta]:
    days = ROTATION_DAYS.get((rotation or "daily").lower())
    return timedelta(days=days) if days else None


def rotation_index(schedule: Any, now: datetime) -> Optional[int]:
    """当前处于第几个班次（0 起）。排班尚未开始 → None。"""
    members = parse_int_list(getattr(schedule, "members", None))
    period = period_of(getattr(schedule, "rotation", None))
    anchor = as_naive(getattr(schedule, "anchor_at", None))
    if not members or period is None or anchor is None:
        return None
    now = as_naive(now) or now
    if now < anchor:
        return None
    return int((now - anchor) // period) % len(members)


def rotation_slot(schedule: Any, now: datetime) -> Optional[Dict[str, Any]]:
    """当前班次的（轮转结果）用户与起止时刻"""
    idx = rotation_index(schedule, now)
    if idx is None:
        return None
    members = parse_int_list(getattr(schedule, "members", None))
    period = period_of(getattr(schedule, "rotation", None))
    anchor = as_naive(getattr(schedule, "anchor_at", None))
    now = as_naive(now) or now
    slot_index = int((now - anchor) // period)          # 总第几班（不取模）
    start = anchor + slot_index * period
    return {
        "user_id": members[idx],
        "index": idx,                                   # 在成员表里的位置
        "slot_index": slot_index,                       # 总第几班
        "slot_start": start,
        "slot_end": start + period,
        "source": "rotation",
    }


def pick_override(overrides: Iterable[Any], now: datetime) -> Optional[Any]:
    """覆盖当前时刻的顶班记录；多条重叠时取**开始最晚**的一条

    取最晚而不是最早：临时顶班常常是「A 顶了今天，B 又顶了其中的两小时」，
    后加上去的那条才代表最新意图。同刻开始则取 id 大的（后创建）。
    """
    now = as_naive(now) or now
    hits = []
    for o in overrides:
        start = as_naive(getattr(o, "start_at", None))
        end = as_naive(getattr(o, "end_at", None))
        if start is None or end is None:
            continue
        if start <= now < end:
            hits.append(o)
    if not hits:
        return None
    hits.sort(key=lambda o: (as_naive(o.start_at), getattr(o, "id", 0) or 0), reverse=True)
    return hits[0]


def current_member(schedule: Any, overrides: Sequence[Any],
                   now: datetime) -> Optional[Dict[str, Any]]:
    """当前值班人。顶班优先于轮转；两者都没有 → None（不猜）

    返回字段：
        user_id / source（override|rotation）/ slot_start / slot_end /
        rotation_user_id（被顶掉的人，便于 UI 显示「原 A，现由 B 顶班」）
    """
    now = as_naive(now) or now
    ov = pick_override(overrides, now)
    slot = rotation_slot(schedule, now)
    if ov is not None:
        start = as_naive(ov.start_at)
        end = as_naive(ov.end_at)
        return {
            "user_id": int(ov.user_id),
            "source": "override",
            "slot_start": start,
            "slot_end": end,
            "rotation_user_id": slot["user_id"] if slot else None,
            "override_id": getattr(ov, "id", None),
            "reason": getattr(ov, "reason", None),
        }
    return slot


def next_handoff(schedule: Any, overrides: Sequence[Any],
                 now: datetime) -> Optional[datetime]:
    """下一次交接时刻。顶着班时，交接时刻就是顶班结束的时刻。"""
    now = as_naive(now) or now
    ov = pick_override(overrides, now)
    if ov is not None:
        return as_naive(ov.end_at)
    slot = rotation_slot(schedule, now)
    if slot is not None:
        return slot["slot_end"]
    anchor = as_naive(getattr(schedule, "anchor_at", None))
    return anchor if anchor and anchor > now else None


def rotation_preview(schedule: Any, overrides: Sequence[Any], now: datetime,
                     count: int = 8) -> List[Dict[str, Any]]:
    """未来 count 个班次（含当前）。顶班时段内，班次人显示为顶班人。"""
    period = period_of(getattr(schedule, "rotation", None))
    members = parse_int_list(getattr(schedule, "members", None))
    anchor = as_naive(getattr(schedule, "anchor_at", None))
    now = as_naive(now) or now
    if period is None or not members or anchor is None or count <= 0:
        return []
    count = min(int(count), MAX_PREVIEW)
    # 从「覆盖 now 的班次」或「下一个未来班次」开始
    if now >= anchor:
        slot_index = int((now - anchor) // period)
    else:
        slot_index = 0
    out: List[Dict[str, Any]] = []
    for k in range(count):
        si = slot_index + k
        start = anchor + si * period
        end = start + period
        rot_uid = members[si % len(members)]
        ov = pick_override(overrides, start)       # 用班次起点判断，避免一格里换人
        out.append({
            "slot_index": si,
            "start": start,
            "end": end,
            "rotation_user_id": rot_uid,
            "user_id": int(ov.user_id) if ov is not None else rot_uid,
            "source": "override" if ov is not None else "rotation",
            "state": "past" if end <= now else ("current" if start <= now < end else "future"),
        })
    return out


# ── 排班选择 ─────────────────────────────────────────────────────────

def schedule_scope_ids(schedule: Any) -> List[int]:
    return parse_int_list(getattr(schedule, "instance_ids", None))


def schedule_applies(schedule: Any, instance_id: Optional[int]) -> bool:
    ids = schedule_scope_ids(schedule)
    if not ids:                     # 空 = 全部实例
        return True
    return instance_id is not None and int(instance_id) in ids


def find_schedule(schedules: Iterable[Any], instance_id: Optional[int],
                  now: datetime) -> Optional[Any]:
    """选出对某实例生效的排班。

    优先级：指定了该实例的排班 > 全局排班；同具体度取**起始时刻最晚**的一条
    （最近调整过的那份，通常才是当前真正在用的那份）。
    已禁用 / 未开始 / 成员为空的排班直接排除 —— 它们算不出人。
    """
    now = as_naive(now) or now
    cands = []
    for s in schedules:
        if not getattr(s, "enabled", True):
            continue
        if not schedule_applies(s, instance_id):
            continue
        anchor = as_naive(getattr(s, "anchor_at", None))
        if anchor is None or anchor > now:
            continue
        if not parse_int_list(getattr(s, "members", None)):
            continue
        cands.append(s)
    if not cands:
        return None
    cands.sort(key=lambda s: (1 if schedule_scope_ids(s) else 0,
                              as_naive(s.anchor_at) or now,
                              getattr(s, "id", 0) or 0),
               reverse=True)
    return cands[0]


# ── 校验 ────────────────────────────────────────────────────────────

def validate_schedule(name: Optional[str], rotation: Optional[str],
                      members: Sequence[int], anchor_at: Optional[datetime]) -> Optional[str]:
    if not (name or "").strip():
        return "排班名称不能为空"
    if (rotation or "").lower() not in ROTATION_DAYS:
        return "轮转周期只支持 daily / weekly"
    ids = [int(m) for m in members]
    if not ids:
        return "至少选择一名值班成员"
    if len(ids) > MAX_MEMBERS:
        return f"值班成员不能超过 {MAX_MEMBERS} 人"
    if len(set(ids)) != len(ids):
        return "值班成员不能重复（重复会让同一人连续占两个班次）"
    if anchor_at is None:
        return "必须设置起始班次的开始时刻"
    return None


def validate_override(start_at: Optional[datetime], end_at: Optional[datetime]) -> Optional[str]:
    if start_at is None or end_at is None:
        return "顶班必须给出开始与结束时间"
    if end_at <= start_at:
        return "顶班结束时间必须晚于开始时间"
    if (end_at - start_at) > timedelta(days=31):
        return "单个顶班时长不能超过 31 天（长期调整请改排班成员）"
    return None


TARGET_TYPES = ("oncall", "users", "channel")


def validate_steps(steps: Sequence[Dict[str, Any]]) -> Optional[str]:
    """步骤整体校验。

    延迟必须**严格递增**。两处原因：
    ① 递减会让「第 2 级比第 1 级先到」，执行器只能按数组顺序走，结果先叫了组长、
       值班人反而在后面收到；
    ② 相等则两级同时到期，执行器无法区分先后（只能发最后一级、前一级记错过），
       看起来是「配了两级」，实际只有一级生效。
    """
    if not steps:
        return "至少配置一个升级步骤"
    if len(steps) > 10:
        return "升级步骤不能超过 10 级"
    last_delay = -1
    for i, s in enumerate(steps, start=1):
        try:
            delay = int(s.get("delay_minutes", 0))
        except (TypeError, ValueError):
            return f"第 {i} 级的延迟必须是非负整数（分钟）"
        if delay < 0:
            return f"第 {i} 级的延迟不能为负"
        if i == 1 and delay > 0:
            # 第一级刻意允许延后（「等 5 分钟再叫人」是合理需求），
            # 但必须说明：这段时间内没有人被通知，只有规则自己的渠道在响
            pass
        if i > 1 and delay <= last_delay:
            return (f"第 {i} 级的延迟（{delay} 分钟）必须大于前一级（{last_delay} 分钟）；"
                    f"相等或更小的两级无法区分先后")
        last_delay = delay
        ttype = (s.get("target_type") or "").lower()
        if ttype not in TARGET_TYPES:
            return f"第 {i} 级的目标类型只支持 oncall / users / channel"
        if ttype == "users" and not [u for u in (s.get("user_ids") or []) if str(u).isdigit()]:
            return f"第 {i} 级选择了「指定人员」但没有给成员"
        if ttype == "channel" and not [c for c in (s.get("channel_ids") or []) if str(c).isdigit()]:
            return f"第 {i} 级选择了「指定渠道」但没有给渠道"
    return None


def normalize_steps(steps: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """入库前的规整：只保留认识的键、值转成正确类型"""
    def _ids(v):
        out = []
        for x in (v or []):
            try:
                out.append(int(x))
            except (TypeError, ValueError):
                continue
        return out

    out = []
    for s in steps:
        sid = s.get("schedule_id")
        out.append({
            "delay_minutes": int(s.get("delay_minutes", 0) or 0),
            "target_type": (s.get("target_type") or "oncall").lower(),
            "schedule_id": int(sid) if str(sid or "").isdigit() else None,
            "user_ids": _ids(s.get("user_ids")),
            "channel_ids": _ids(s.get("channel_ids")),
            "note": (s.get("note") or "").strip()[:255],
        })
    return out
