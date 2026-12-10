"""
告警管理 API

模块结构
--------
规则  /alerts/rules            阈值规则 CRUD（指标取自 vm_client.TREND_METRICS）
事件  /alerts/events           事件流（分页/筛选）+ ack / resolve
渠道  /alerts/channels         Webhook 渠道 CRUD + 测试（URL 加密，响应只给脱敏域名）
采集  /alerts/targets          指标采集清单（开关/间隔/最近错误）

安全约束（对齐项目既有规范）
- 全部接口需登录（get_current_user）
- 非 admin 只能操作自己创建的实例相关规则/事件（IDOR 校验）
- 渠道 URL 与 header 加密存储，接口响应**永不返回明文**
"""
import json
import logging
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import get_current_user
from core.encryption import encrypt_password
from db.database import get_db
from models.user import User
from models.alert import AlertRule, AlertChannel, AlertEvent
from schemas.alert import (
    AlertRuleCreate, AlertRuleUpdate, AlertRuleResponse,
    AlertEventResponse, AlertEventListResponse,
    AlertChannelCreate, AlertChannelUpdate, AlertChannelResponse,
    MetricTargetResponse,
)
from schemas.alert_quality import (
    AlertQualityResponse, AlertFeedbackRequest, AlertFeedbackResponse,
)
from services.alert_service import AlertService
from services.alert_quality_service import (
    evaluate_quality, DEFAULT_WINDOW_DAYS, MAX_WINDOW_DAYS,
)
from services.instance_service import InstanceService
from services.notify_service import send_to_channel, mask_url

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/alerts", tags=["告警管理"])


# ── 权限辅助 ──────────────────────────────────────────────────

async def _check_instance_access(db: AsyncSession, instance_id: int, user: User) -> None:
    """非 admin 需要有该实例权限（IDOR 防护）"""
    if user.role == "admin":
        return
    from services.permission_service import PermissionService
    if not await PermissionService.check_user_access(db, user.id, instance_id):
        raise HTTPException(status_code=403, detail="您没有权限操作此实例的告警")


def _rule_to_response(rule: AlertRule) -> AlertRuleResponse:
    return AlertRuleResponse(
        id=rule.id, name=rule.name, instance_id=rule.instance_id,
        metric=rule.metric, operator=rule.operator, threshold=rule.threshold,
        for_seconds=rule.for_seconds or 0, level=rule.level,
        enabled=bool(rule.enabled),
        channel_ids=AlertService.parse_channel_ids(rule.channel_ids),
        cooldown_minutes=rule.cooldown_minutes or 30,
        escalation_policy_id=rule.escalation_policy_id,
        created_at=rule.created_at,
    )


# ══════════════════════ 规则 ══════════════════════

@router.get("/rules", response_model=List[AlertRuleResponse])
async def list_rules(
    instance_id: Optional[int] = Query(None),
    enabled: Optional[bool] = Query(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if instance_id is not None:
        await _check_instance_access(db, instance_id, current_user)
    rules = await AlertService.list_rules(db, instance_id, enabled)
    if current_user.role != "admin":
        # 非 admin 只看自己有权限的实例规则
        from services.permission_service import PermissionService
        out = []
        for r in rules:
            if await PermissionService.check_user_access(db, current_user.id, r.instance_id):
                out.append(r)
        rules = out
    return [_rule_to_response(r) for r in rules]


@router.post("/rules", response_model=AlertRuleResponse, status_code=201)
async def create_rule(
    body: AlertRuleCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    err = AlertService.validate_rule_payload(body.metric, body.operator, body.level)
    if err:
        raise HTTPException(status_code=400, detail=err)

    instance = await InstanceService.get_instance(db, body.instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")
    await _check_instance_access(db, body.instance_id, current_user)

    rule = AlertRule(
        name=body.name,
        instance_id=body.instance_id,
        metric=body.metric,
        operator=body.operator,
        threshold=body.threshold,
        for_seconds=body.for_seconds,
        level=body.level,
        enabled=body.enabled,
        channel_ids=json.dumps(body.channel_ids or []),
        cooldown_minutes=body.cooldown_minutes,
        escalation_policy_id=body.escalation_policy_id,
        created_by=current_user.id,
    )
    db.add(rule)
    await db.commit()
    await db.refresh(rule)
    return _rule_to_response(rule)


@router.put("/rules/{rule_id}", response_model=AlertRuleResponse)
async def update_rule(
    rule_id: int,
    body: AlertRuleUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rule = await AlertService.get_rule(db, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="告警规则不存在")
    await _check_instance_access(db, rule.instance_id, current_user)

    metric = body.metric if body.metric is not None else rule.metric
    operator = body.operator if body.operator is not None else rule.operator
    level = body.level if body.level is not None else rule.level
    err = AlertService.validate_rule_payload(metric, operator, level)
    if err:
        raise HTTPException(status_code=400, detail=err)

    if body.name is not None:
        rule.name = body.name
    rule.metric = metric
    rule.operator = operator
    rule.level = level
    if body.threshold is not None:
        rule.threshold = body.threshold
    if body.for_seconds is not None:
        rule.for_seconds = body.for_seconds
    if body.enabled is not None:
        rule.enabled = body.enabled
    if body.channel_ids is not None:
        rule.channel_ids = json.dumps(body.channel_ids)
    if body.cooldown_minutes is not None:
        rule.cooldown_minutes = body.cooldown_minutes
    if body.escalation_policy_id is not None:
        # 传 0 表示解绑（前端下拉的「不升级」用一个确定的 0，而不是 null ——
        # null 会被当成「这个字段不修改」，改不掉已绑定的策略）
        rule.escalation_policy_id = body.escalation_policy_id or None

    await db.commit()
    await db.refresh(rule)
    return _rule_to_response(rule)


@router.delete("/rules/{rule_id}")
async def delete_rule(
    rule_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rule = await AlertService.get_rule(db, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="告警规则不存在")
    await _check_instance_access(db, rule.instance_id, current_user)
    await db.delete(rule)
    await db.commit()
    return {"success": True, "message": "规则已删除（历史事件保留）"}


# ══════════════════════ 事件 ══════════════════════

@router.get("/events", response_model=AlertEventListResponse)
async def list_events(
    status: Optional[str] = Query(None, description="pending/firing/ack/resolved"),
    level: Optional[str] = Query(None, description="critical/warning/info"),
    instance_id: Optional[int] = Query(None),
    source: Optional[str] = Query(None, description="rule/baseline"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await AlertService.list_events(
        db, status=status, level=level, instance_id=instance_id,
        source=source, page=page, page_size=page_size,
    )
    if current_user.role != "admin":
        from services.permission_service import PermissionService
        allowed = [e for e in data["items"]
                   if await PermissionService.check_user_access(db, current_user.id, e.instance_id)]
        data["items"] = allowed
    return AlertEventListResponse(
        items=[AlertEventResponse.model_validate(e) for e in data["items"]],
        total=data["total"], page=data["page"], page_size=data["page_size"],
    )


@router.get("/stats")
async def alert_stats(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await AlertService.stats(db)


@router.post("/events/{event_id}/ack")
async def ack_event(
    event_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    ev = await db.get(AlertEvent, event_id)
    if not ev:
        raise HTTPException(status_code=404, detail="告警事件不存在")
    await _check_instance_access(db, ev.instance_id, current_user)
    try:
        await AlertService.ack_event(db, event_id, current_user.id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await db.commit()
    return {"success": True, "message": "已确认"}


@router.post("/events/{event_id}/resolve")
async def resolve_event(
    event_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    ev = await db.get(AlertEvent, event_id)
    if not ev:
        raise HTTPException(status_code=404, detail="告警事件不存在")
    await _check_instance_access(db, ev.instance_id, current_user)
    await AlertService.resolve_event(db, event_id, current_user.id)
    await db.commit()
    return {"success": True, "message": "已关闭"}


# ══════════════════════ 质量看板 ══════════════════════

@router.get("/quality", response_model=AlertQualityResponse,
            response_model_exclude_none=True)
async def alert_quality(
    window_days: int = Query(DEFAULT_WINDOW_DAYS, ge=1, le=MAX_WINDOW_DAYS,
                             description="统计窗口天数（含今天）"),
    instance_id: Optional[int] = Query(None, description="只看某实例"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """告警质量指标：检出/确认/恢复时延、误报率、阈值建议。

    非 admin 自动收敛到有权限的实例集合；无任何权限时返回空看板，
    **不返回全量数据**（否则统计口径会跨权限泄露其他实例的告警数量）。
    """
    instance_ids: Optional[List[int]] = None
    if instance_id is not None:
        await _check_instance_access(db, instance_id, current_user)
        instance_ids = [instance_id]
    elif current_user.role != "admin":
        from services.permission_service import PermissionService
        instance_ids = await PermissionService.get_accessible_instance_ids(db, current_user.id)

    data = await evaluate_quality(db, window_days=window_days, instance_ids=instance_ids)
    return AlertQualityResponse(**data)


@router.post("/events/{event_id}/feedback", response_model=AlertFeedbackResponse)
async def feedback_event(
    event_id: int,
    body: AlertFeedbackRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """误报判定（三态）：true=误报 / false=真实 / null=撤销判定。

    撤销时把 note、feedback_by、feedback_at 一起清空 —— 只清 false_positive
    会留下「有人说这是误报」的孤儿备注，下一次读的人会误解。
    """
    ev = await db.get(AlertEvent, event_id)
    if not ev:
        raise HTTPException(status_code=404, detail="告警事件不存在")
    await _check_instance_access(db, ev.instance_id, current_user)

    if body.false_positive is None:
        ev.false_positive = None
        ev.feedback_note = None
        ev.feedback_by = None
        ev.feedback_at = None
        message = "已撤销判定"
    else:
        ev.false_positive = bool(body.false_positive)
        ev.feedback_note = body.note
        ev.feedback_by = current_user.id
        ev.feedback_at = datetime.now()
        message = "已标记为误报" if body.false_positive else "已标记为真实告警"

    await db.commit()
    await db.refresh(ev)
    return AlertFeedbackResponse(
        id=ev.id,
        false_positive=ev.false_positive,
        feedback_note=ev.feedback_note,
        feedback_at=ev.feedback_at.isoformat() if ev.feedback_at else None,
        message=message,
    )


# ══════════════════════ 渠道 ══════════════════════

@router.get("/channels", response_model=List[AlertChannelResponse])
async def list_channels(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    channels = await AlertService.list_channels(db)
    out = []
    for ch in channels:
        try:
            from core.encryption import decrypt_password
            masked = mask_url(decrypt_password(ch.url_encrypted or ""))
        except Exception:
            masked = "***（解密失败，请重新保存）"
        out.append(AlertChannelResponse(
            id=ch.id, name=ch.name, channel_type=ch.channel_type,
            url_masked=masked, enabled=bool(ch.enabled), created_at=ch.created_at,
        ))
    return out


@router.post("/channels", response_model=AlertChannelResponse, status_code=201)
async def create_channel(
    body: AlertChannelCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可配置通知渠道")

    ch = AlertChannel(
        name=body.name,
        channel_type=body.channel_type,
        url_encrypted=encrypt_password(body.url),
        headers_encrypted=encrypt_password(json.dumps(body.headers)) if body.headers else None,
        enabled=body.enabled,
        created_by=current_user.id,
    )
    db.add(ch)
    await db.commit()
    await db.refresh(ch)
    return AlertChannelResponse(
        id=ch.id, name=ch.name, channel_type=ch.channel_type,
        url_masked=mask_url(body.url), enabled=bool(ch.enabled), created_at=ch.created_at,
    )


@router.put("/channels/{channel_id}", response_model=AlertChannelResponse)
async def update_channel(
    channel_id: int,
    body: AlertChannelUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可配置通知渠道")
    ch = await AlertService.get_channel(db, channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="通知渠道不存在")

    if body.name is not None:
        ch.name = body.name
    if body.channel_type is not None:
        if body.channel_type not in ("feishu", "wecom", "dingtalk", "generic"):
            raise HTTPException(status_code=400, detail="channel_type 非法")
        ch.channel_type = body.channel_type
    if body.url is not None:
        if not body.url.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="Webhook 地址必须以 http(s):// 开头")
        ch.url_encrypted = encrypt_password(body.url)
    if body.headers is not None:
        ch.headers_encrypted = encrypt_password(json.dumps(body.headers))
    if body.enabled is not None:
        ch.enabled = body.enabled

    await db.commit()
    await db.refresh(ch)
    try:
        from core.encryption import decrypt_password
        masked = mask_url(decrypt_password(ch.url_encrypted or ""))
    except Exception:
        masked = "***"
    return AlertChannelResponse(
        id=ch.id, name=ch.name, channel_type=ch.channel_type,
        url_masked=masked, enabled=bool(ch.enabled), created_at=ch.created_at,
    )


@router.delete("/channels/{channel_id}")
async def delete_channel(
    channel_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可配置通知渠道")
    ch = await AlertService.get_channel(db, channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="通知渠道不存在")
    await db.delete(ch)
    await db.commit()
    return {"success": True}


@router.post("/channels/{channel_id}/test")
async def test_channel(
    channel_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """发送一条测试消息验证渠道可用"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可测试通知渠道")
    ch = await AlertService.get_channel(db, channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="通知渠道不存在")

    ok, detail = await send_to_channel(
        ch,
        title="🔵 [测试] DBManager 告警渠道连通性测试",
        body=f"**触发人**：{current_user.username}\n\n**说明**：收到此消息说明渠道配置正确。",
        level="info",
    )
    return {"success": ok, "message": "测试消息已发送" if ok else f"发送失败: {detail[:200]}"}


# ══════════════════════ 采集清单 ══════════════════════

@router.get("/targets", response_model=List[MetricTargetResponse])
async def list_targets(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    targets = await AlertService.list_targets(db)
    return [MetricTargetResponse.model_validate(t) for t in targets]


@router.put("/targets/{instance_id}")
async def update_target(
    instance_id: int,
    enabled: bool = Query(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """启用/禁用某实例的指标采集（禁用后自然不再产生告警）"""
    await _check_instance_access(db, instance_id, current_user)
    await AlertService.ensure_targets(db, [instance_id])
    from sqlalchemy import select
    from models.alert import MetricTarget
    stmt = select(MetricTarget).where(MetricTarget.instance_id == instance_id)
    target = (await db.execute(stmt)).scalars().first()
    if not target:
        raise HTTPException(status_code=404, detail="采集目标不存在")
    target.enabled = enabled
    if enabled:
        target.consecutive_failures = 0
        target.last_error = None
    await db.commit()
    return {"success": True, "instance_id": instance_id, "enabled": enabled}
