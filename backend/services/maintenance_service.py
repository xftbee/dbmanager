"""
维护窗口：计划内变更期间静默告警。

核心取舍
--------
**静默 = 不通知，不是不产生事件。** 维护期间指标照样越过阈值，事件照样落库并
标记 `silenced=True`，只是不推送。这样做有三个理由：

1. 事后能复盘「这次搬迁期间到底报了多少、都是什么」——这正是下次维护要准备的东西；
2. 条件恢复时能正常关闭事件，不会留下「维护结束事件还在 firing」的幽灵；
3. 窗口结束后仍在 firing 的事件可以**补发一次**（`dispatch_backlogged`），
   否则维护期间真正炸了的东西会因为「不吵人」而永远没人知道 —— 这比误报危险得多。

匹配优先级
----------
一次告警可能同时落在多个窗口里（「全实例 warning 静默」+「实例 15 的 critical 静默」）。
规则：**更具体的窗口优先** —— 指定了实例 > 未指定，指定了指标 > 未指定；
同具体度取**结束时间最早**的那个（最小剩余窗口，最贴近这次操作）。
只在事件侧记一个 `silence_window_id`，不把多个窗口叠加成「更长的静默」——
叠加会让一次 2 小时的窗口因为另一条 8 小时的窗口意外顺延，静默时长就不可预期了。

时间语义
--------
全部使用**本地朴素时间**，与 alert_events 一致。重复窗口复用 start_at~end_at 的
时刻与时长，不允许跨零点（跨零点 + 每日重复 = 永远静默）。
"""
import json
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

VALID_RECURRENCE = {"none", "daily", "weekly"}
# 默认只压 warning / info：维护期间真出 critical 仍然要能找到人。
# 「维护窗口把 critical 也吃了」是这类功能最危险的使用方式，必须显式勾选才能做到。
DEFAULT_SILENCE_LEVELS = ["warning", "info"]
WEEKDAY_NAMES = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
RECURRENCE_NAMES = {"none": "单次", "daily": "每天", "weekly": "每周"}


# ── 通用小工具（纯函数，可离线回归）──────────────────────────

def _f(win: Any, name: str, default: Any = None) -> Any:
    """同时支持 ORM 对象与 dict/SimpleNamespace，测试里不必造真表"""
    if isinstance(win, dict):
        return win.get(name, default)
    return getattr(win, name, default)


def _naive(dt: Optional[datetime]) -> Optional[datetime]:
    """MySQL 读回可能带 tz，也可能不带；统一成本地朴素时间再比较"""
    if dt is None:
        return None
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt


def parse_int_list(raw: Any) -> List[int]:
    """解析 JSON 数组字符串。非法内容返回 []（= 不限制），不抛异常。

    注意：这里「解析失败 → 空」与「真的没配 → 空」语义相同，都是「全部」。
    这是安全的：窗口只会因为 JSON 损坏而范围变大，不会因为解析失败而静默失效。
    真正危险的是反过来（解析失败却当成「什么都不匹配」，静默功能就静默失灵了）。
    """
    if raw is None or raw == "":
        return []
    if isinstance(raw, (list, tuple)):
        return [int(x) for x in raw if str(x).strip().lstrip("-").isdigit()]
    try:
        val = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(val, list):
        return []
    out: List[int] = []
    for x in val:
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            continue
    return out


def parse_str_list(raw: Any) -> List[str]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, (list, tuple)):
        return [str(x) for x in raw if str(x).strip()]
    try:
        val = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(val, list):
        return []
    return [str(x) for x in val if str(x).strip()]


def levels_of(win: Any) -> List[str]:
    """未配置时返回默认级别白名单（不静默 critical）"""
    lv = parse_str_list(_f(win, "levels"))
    return lv or list(DEFAULT_SILENCE_LEVELS)


def specificity(win: Any) -> Tuple[int, int]:
    """(实例具体度, 指标具体度)，用于「更具体的窗口优先」"""
    return (1 if parse_int_list(_f(win, "instance_ids")) else 0,
            1 if parse_str_list(_f(win, "metrics")) else 0)


# ── 时间判定 ─────────────────────────────────────────────────

def _occurrence_on(win: Any, day: date) -> Optional[Tuple[datetime, datetime]]:
    """某一天的重复窗口起止（同一日的时刻，不跨零点）"""
    start = _naive(_f(win, "start_at"))
    end = _naive(_f(win, "end_at"))
    if start is None or end is None:
        return None
    try:
        return (datetime.combine(day, start.time()),
                datetime.combine(day, end.time()))
    except (ValueError, OverflowError):
        return None


def is_window_active(win: Any, at: Optional[datetime] = None) -> bool:
    """`at` 是否落在该窗口的某一次生效区间内（左闭右开）"""
    at = _naive(at) or datetime.now()
    if not bool(_f(win, "enabled", True)):
        return False
    start = _naive(_f(win, "start_at"))
    end = _naive(_f(win, "end_at"))
    if start is None or end is None or end <= start:
        return False

    rec = (_f(win, "recurrence") or "none").lower()
    if rec not in VALID_RECURRENCE:
        return False
    if rec == "none":
        return start <= at < end

    # 重复窗口：先看日期是否在允许范围内
    if at.date() < start.date():
        return False
    until = _f(win, "recur_until")
    if until is not None:
        until_date = until if not isinstance(until, datetime) else until.date()
        if at.date() > until_date:
            return False
    if rec == "weekly":
        wd = _f(win, "recur_weekday")
        if wd is None or at.weekday() != int(wd):
            return False
    # 跨零点的重复窗口在创建时就被拒（见 validate_window），这里再兜一层：
    # 万一库里有脏数据，宁可「不静默」也不要变成「永远静默」
    if end.time() <= start.time():
        return False
    return start.time() <= at.time() < end.time()


def current_occurrence(win: Any, at: Optional[datetime] = None
                       ) -> Optional[Tuple[datetime, datetime]]:
    """当前生效的这一段的起止；未生效返回 None（供前端显示「至 xx:xx」）"""
    at = _naive(at) or datetime.now()
    if not is_window_active(win, at):
        return None
    rec = (_f(win, "recurrence") or "none").lower()
    if rec == "none":
        return (_naive(_f(win, "start_at")), _naive(_f(win, "end_at")))
    return _occurrence_on(win, at.date())


def next_occurrence(win: Any, at: Optional[datetime] = None
                    ) -> Optional[Tuple[datetime, datetime]]:
    """下一次（含当前这段）生效区间，用于「未开始」的展示与排序"""
    at = _naive(at) or datetime.now()
    if not bool(_f(win, "enabled", True)):
        return None
    cur = current_occurrence(win, at)
    if cur is not None:
        return cur

    rec = (_f(win, "recurrence") or "none").lower()
    if rec == "none":
        start = _naive(_f(win, "start_at"))
        end = _naive(_f(win, "end_at"))
        if start is None or end is None:
            return None
        return (start, end) if at < start else None

    until = _f(win, "recur_until")
    until_date = None if until is None else (until if not isinstance(until, datetime) else until.date())
    # 最多看 8 天：weekly 最坏情况今天刚过窗口，下一次在 7 天后
    for i in range(0, 8):
        day = at.date() + timedelta(days=i)
        if until_date is not None and day > until_date:
            return None
        occ = _occurrence_on(win, day)
        if occ is None or occ[1] <= _naive(_f(win, "start_at")):
            continue
        if rec == "weekly":
            wd = _f(win, "recur_weekday")
            if wd is None or day.weekday() != int(wd):
                continue
        if occ[0] > at:
            return occ
    return None


# ── 匹配 ────────────────────────────────────────────────────

def matches(win: Any, instance_id: int, metric: Optional[str], level: Optional[str],
            at: Optional[datetime] = None) -> bool:
    """三维匹配：实例范围 ∪ 指标范围 ∪ 级别白名单，且当前时刻在窗口内"""
    if not is_window_active(win, at):
        return False

    ids = parse_int_list(_f(win, "instance_ids"))
    if ids and int(instance_id) not in ids:
        return False

    if metric:
        metrics = parse_str_list(_f(win, "metrics"))
        if metrics and metric not in metrics:
            return False

    if level and level not in levels_of(win):
        return False
    return True


def find_active_window(windows: Sequence[Any], instance_id: int,
                       metric: Optional[str] = None, level: Optional[str] = None,
                       at: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """返回命中的窗口与这一段起止；无命中返回 None

    排序：更具体优先 → 结束更早优先 → id 更小（保证结果稳定可测）。
    """
    at = _naive(at) or datetime.now()
    hits: List[Tuple[Tuple[int, int], datetime, Any]] = []
    for win in windows:
        if not matches(win, instance_id, metric, level, at):
            continue
        occ = current_occurrence(win, at)
        if occ is None:
            continue
        hits.append((specificity(win), occ[1], win))

    if not hits:
        return None
    # -specificity 让它升序即「更具体在前」；sort 不能直接对混合类型取负，
    # 所以用两段稳定排序：先按结束时间，再按具体度倒序
    hits.sort(key=lambda h: (h[1], int(_f(h[2], "id") or 0)))
    hits.sort(key=lambda h: h[0], reverse=True)
    _, end, win = hits[0]
    occ = current_occurrence(win, at) or (None, end)
    return {
        "window": win,
        "window_id": _f(win, "id"),
        "name": _f(win, "name") or "维护窗口",
        "reason": _f(win, "reason"),
        "start": occ[0],
        "end": occ[1],
        "levels": levels_of(win),
        "instance_ids": parse_int_list(_f(win, "instance_ids")),
        "metrics": parse_str_list(_f(win, "metrics")),
        "recurrence": (_f(win, "recurrence") or "none"),
    }


def active_summary(windows: Sequence[Any], at: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """当前生效的全部窗口（横幅用，不去重、不挑优先级）"""
    at = _naive(at) or datetime.now()
    out: List[Dict[str, Any]] = []
    for win in windows:
        occ = current_occurrence(win, at)
        if occ is None:
            continue
        out.append({
            "id": _f(win, "id"),
            "name": _f(win, "name"),
            "reason": _f(win, "reason"),
            "start_at": occ[0],
            "end_at": occ[1],
            "levels": levels_of(win),
            "instance_ids": parse_int_list(_f(win, "instance_ids")),
            "metrics": parse_str_list(_f(win, "metrics")),
        })
    out.sort(key=lambda x: x["end_at"])
    return out


# ── 校验 ────────────────────────────────────────────────────

def validate_window(name: str, start_at: datetime, end_at: datetime,
                    recurrence: str = "none", recur_weekday: Optional[int] = None,
                    recur_until: Optional[date] = None,
                    levels: Optional[Sequence[str]] = None) -> Optional[str]:
    """返回错误信息，None 表示合法。创建与更新走同一套校验"""
    if not (name or "").strip():
        return "窗口名称不能为空"
    if start_at is None or end_at is None:
        return "必须指定开始与结束时间"
    if end_at <= start_at:
        return "结束时间必须晚于开始时间"
    rec = (recurrence or "none").lower()
    if rec not in VALID_RECURRENCE:
        return f"不支持的重复方式: {recurrence}，可选 {sorted(VALID_RECURRENCE)}"
    if rec == "weekly":
        if recur_weekday is None or not (0 <= int(recur_weekday) <= 6):
            return "每周重复必须指定星期（0=周一 … 6=周日）"
    if rec != "none" and end_at.time() <= start_at.time():
        # 跨零点 + 重复 = 连续静默。「每天 23:00-01:00 维护」实际是全天静默，
        # 这类配置写进库以后没人会再检查，所以在这里直接拒绝。
        return "重复窗口不允许跨零点（结束时刻必须晚于开始时刻）"
    if recur_until is not None and recur_until < start_at.date():
        return "重复截止日期不能早于开始日期"
    if levels:
        bad = [lv for lv in levels if lv not in ("critical", "warning", "info")]
        if bad:
            return f"不支持的级别: {bad}"
    return None


# ── 数据库辅助 ──────────────────────────────────────────────

async def load_enabled_windows(db: AsyncSession) -> List[Any]:
    """每轮评估取一次，评估器内部循环里不再查库"""
    from models.alert import MaintenanceWindow
    stmt = select(MaintenanceWindow).where(MaintenanceWindow.enabled.is_(True))
    return list((await db.execute(stmt)).scalars().all())


def apply_silence(event: Any, hit: Optional[Dict[str, Any]]) -> bool:
    """命中窗口时给事件打标记，返回是否被静默。

    只改事件对象，不落库（调用方 await flush）。事件仍会入库、仍能被 resolve，
    只是不会被加入待通知队列 —— 「静默」是通知层的事，不是数据层的事。
    """
    if hit is None:
        return False
    event.silenced = True
    event.silence_window_id = hit.get("window_id")
    event.silence_reason = (hit.get("name") or "")[:255]
    return True


def scope_label(win: Any) -> str:
    """给前端一句话范围说明，避免「全实例」被写成空白让人误解为没配"""
    ids = parse_int_list(_f(win, "instance_ids"))
    metrics = parse_str_list(_f(win, "metrics"))
    levels = levels_of(win)
    inst = f"{len(ids)} 个实例" if ids else "全部实例"
    mtr = f"{len(metrics)} 项指标" if metrics else "全部指标"
    lv = "/".join(levels)
    return f"{inst} · {mtr} · 静默 {lv}"


def recurrence_label(win: Any) -> str:
    rec = (_f(win, "recurrence") or "none").lower()
    if rec == "weekly":
        wd = _f(win, "recur_weekday")
        try:
            return f"每周{'' if wd is None else WEEKDAY_NAMES[int(wd)]}"
        except (IndexError, ValueError):
            return "每周"
    return RECURRENCE_NAMES.get(rec, rec)


def to_dict(win: Any, at: Optional[datetime] = None) -> Dict[str, Any]:
    """统一出口：ORM → 响应 dict（含派生字段，前端不再自己算时间）"""
    at = _naive(at) or datetime.now()
    cur = current_occurrence(win, at)
    nxt = next_occurrence(win, at)
    start = _naive(_f(win, "start_at"))
    end = _naive(_f(win, "end_at"))

    if cur is not None:
        state = "active"
    elif not bool(_f(win, "enabled", True)):
        state = "disabled"
    elif nxt is not None:
        state = "pending"
    else:
        state = "expired"

    until = _f(win, "recur_until")
    return {
        "id": _f(win, "id"),
        "name": _f(win, "name"),
        "reason": _f(win, "reason"),
        "instance_ids": parse_int_list(_f(win, "instance_ids")),
        "metrics": parse_str_list(_f(win, "metrics")),
        "levels": levels_of(win),
        "start_at": start,
        "end_at": end,
        "recurrence": (_f(win, "recurrence") or "none"),
        "recur_weekday": _f(win, "recur_weekday"),
        "recur_until": until if (until is None or not isinstance(until, datetime))
                       else until.date(),
        "enabled": bool(_f(win, "enabled", True)),
        "state": state,
        "current_start": cur[0] if cur else None,
        "current_end": cur[1] if cur else None,
        "next_start": nxt[0] if nxt else None,
        "next_end": nxt[1] if nxt else None,
        "scope_label": scope_label(win),
        "recurrence_label": recurrence_label(win),
        # 一次性窗口的时长；重复窗口是单次时长，不是总时长
        "duration_minutes": int((end - start).total_seconds() // 60) if start and end else 0,
        "created_by": _f(win, "created_by"),
        "created_at": _f(win, "created_at"),
    }


def is_still_silenced(windows: Sequence[Any], event: Any,
                      at: Optional[datetime] = None) -> bool:
    """事件「现在」是否仍该静默（用于窗口结束后补发的判定）

    以事件自身的 source 语义匹配：silence_window_id 命中且仍在生效 → 继续静默；
    窗口被删/被停用/已结束 → 不再静默，可以补发。
    """
    wid = getattr(event, "silence_window_id", None)
    if wid is None:
        return False
    for win in windows:
        if int(_f(win, "id") or 0) != int(wid):
            continue
        return is_window_active(win, at)
    return False
