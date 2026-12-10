"""
值班排班与升级策略 schema

字段名与模型保持一致（`anchor_at` / `members` / `steps`），不做二次翻译。
`members` 在入参里是用户 id 数组（顺序即轮转顺序），在出参里额外给出
`members_detail`（含用户名与是否停用），因为前端要显示「谁在值班」而不是「id=3」。
"""
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field


# ── 排班 ────────────────────────────────────────────────────────────

class OncallMemberOut(BaseModel):
    user_id: int
    username: Optional[str] = None
    full_name: Optional[str] = None
    active: bool = True


class OncallSlotOut(BaseModel):
    """当前/未来一个班次"""
    user_id: Optional[int] = None
    username: Optional[str] = None
    full_name: Optional[str] = None
    source: str = "rotation"                  # rotation / override
    start: Optional[datetime] = None
    end: Optional[datetime] = None
    state: str = "future"                     # past / current / future


class OncallScheduleCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    instance_ids: List[int] = Field(default_factory=list, description="空 = 全部实例")
    rotation: str = Field("daily", description="daily / weekly")
    anchor_at: datetime = Field(..., description="第一班开始时刻（含交接时刻）")
    members: List[int] = Field(..., description="用户 id，顺序即轮转顺序")
    enabled: bool = True


class OncallScheduleUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    description: Optional[str] = None
    instance_ids: Optional[List[int]] = None
    rotation: Optional[str] = None
    anchor_at: Optional[datetime] = None
    members: Optional[List[int]] = None
    enabled: Optional[bool] = None


class OncallScheduleResponse(BaseModel):
    id: int
    name: str
    description: Optional[str] = None
    instance_ids: List[int] = Field(default_factory=list)
    rotation: str
    anchor_at: Optional[datetime] = None
    members: List[int] = Field(default_factory=list)
    members_detail: List[OncallMemberOut] = Field(default_factory=list)
    enabled: bool = True
    # 当前算不算得出人：算不出来时 current=None 且 current_note 说明原因
    current: Optional[OncallSlotOut] = None
    current_note: Optional[str] = None
    next_handoff: Optional[datetime] = None
    preview: List[OncallSlotOut] = Field(default_factory=list)
    created_at: Optional[datetime] = None


# ── 顶班 ────────────────────────────────────────────────────────────

class OncallOverrideCreate(BaseModel):
    user_id: int
    start_at: datetime
    end_at: datetime
    reason: Optional[str] = Field(None, max_length=255)


class OncallOverrideResponse(BaseModel):
    id: int
    schedule_id: int
    user_id: int
    username: Optional[str] = None
    start_at: datetime
    end_at: datetime
    reason: Optional[str] = None
    active_now: bool = False


# ── 当前值班 ────────────────────────────────────────────────────────

class CurrentOncallResponse(BaseModel):
    instance_id: Optional[int] = None
    schedule_id: Optional[int] = None
    schedule_name: Optional[str] = None
    user_id: Optional[int] = None
    username: Optional[str] = None
    full_name: Optional[str] = None
    source: Optional[str] = None
    slot_start: Optional[datetime] = None
    slot_end: Optional[datetime] = None
    next_handoff: Optional[datetime] = None
    # 没有排班 / 排班未开始 / 成员为空 —— 一律在这里说清楚，不返回一个假的值班人
    note: Optional[str] = None


# ── 升级策略 ────────────────────────────────────────────────────────

class EscalationStep(BaseModel):
    delay_minutes: int = Field(0, ge=0, le=1440, description="相对事件开始的延迟分钟")
    target_type: str = Field("oncall", description="oncall / users / channel")
    schedule_id: Optional[int] = None
    user_ids: List[int] = Field(default_factory=list)
    channel_ids: List[int] = Field(default_factory=list)
    note: Optional[str] = Field(None, max_length=255)


class EscalationPolicyCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    steps: List[EscalationStep] = Field(default_factory=list)
    enabled: bool = True


class EscalationPolicyUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    description: Optional[str] = None
    steps: Optional[List[EscalationStep]] = None
    enabled: Optional[bool] = None


class EscalationPolicyResponse(BaseModel):
    id: int
    name: str
    description: Optional[str] = None
    steps: List[EscalationStep] = Field(default_factory=list)
    enabled: bool = True
    rule_count: int = 0
    created_at: Optional[datetime] = None


# ── 升级时间线 ──────────────────────────────────────────────────────

class EscalationLogResponse(BaseModel):
    id: int
    step_index: int
    target_type: Optional[str] = None
    target_label: Optional[str] = None
    outcome: str
    notified_channels: int = 0
    note: Optional[str] = None
    created_at: Optional[datetime] = None


class EventEscalationResponse(BaseModel):
    event_id: int
    policy_id: Optional[int] = None
    policy_name: Optional[str] = None
    state: Optional[str] = None
    step: int = 0
    total_steps: int = 0
    started_at: Optional[datetime] = None
    due_at: Optional[datetime] = None
    logs: List[EscalationLogResponse] = Field(default_factory=list)
