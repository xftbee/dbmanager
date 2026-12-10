"""告警相关 Pydantic 模型"""
from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator


class AlertRuleCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    instance_id: int
    metric: str = Field(..., max_length=50)
    operator: str = Field("gt", max_length=5)
    threshold: float
    for_seconds: int = Field(0, ge=0, le=86400)
    level: str = Field("warning", max_length=20)
    enabled: bool = True
    channel_ids: List[int] = Field(default_factory=list)
    cooldown_minutes: int = Field(30, ge=0, le=1440)
    # 升级策略（None = 不升级）。策略管「叫谁」，channel_ids 管「从哪个渠道叫」
    escalation_policy_id: Optional[int] = None


class AlertRuleUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    metric: Optional[str] = Field(None, max_length=50)
    operator: Optional[str] = Field(None, max_length=5)
    threshold: Optional[float] = None
    for_seconds: Optional[int] = Field(None, ge=0, le=86400)
    level: Optional[str] = Field(None, max_length=20)
    enabled: Optional[bool] = None
    channel_ids: Optional[List[int]] = None
    cooldown_minutes: Optional[int] = Field(None, ge=0, le=1440)
    escalation_policy_id: Optional[int] = None


class AlertRuleResponse(BaseModel):
    id: int
    name: str
    instance_id: int
    metric: str
    operator: str
    threshold: float
    for_seconds: int
    level: str
    enabled: bool
    channel_ids: List[int] = Field(default_factory=list)
    cooldown_minutes: int
    escalation_policy_id: Optional[int] = None
    created_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class AlertEventResponse(BaseModel):
    id: int
    rule_id: Optional[int] = None
    rule_name: Optional[str] = None
    instance_id: int
    instance_name: Optional[str] = None
    metric: str
    metric_value: Optional[float] = None
    threshold: Optional[float] = None
    level: str
    message: Optional[str] = None
    status: str
    source: str
    fired_at: Optional[datetime] = None
    acked_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None
    # 三态：None 未判定 / True 误报 / False 真实告警
    false_positive: Optional[bool] = None
    feedback_note: Optional[str] = None
    # 维护窗口静默：silenced=True 表示发出时被窗口压住（事件仍然落库）
    silenced: bool = False
    silence_window_id: Optional[int] = None
    silence_reason: Optional[str] = None
    # 升级：policy 为空 = 这条事件不升级；state 取值见 escalation_service
    escalation_policy_id: Optional[int] = None
    escalation_step: int = 0
    escalation_state: Optional[str] = None
    escalation_due_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class AlertEventListResponse(BaseModel):
    items: List[AlertEventResponse]
    total: int
    page: int
    page_size: int


class AlertChannelCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=50)
    channel_type: str = Field("generic", max_length=20)
    url: str = Field(..., min_length=8, max_length=1000)
    headers: Optional[Dict[str, str]] = None
    enabled: bool = True

    @field_validator("channel_type")
    @classmethod
    def _check_type(cls, v: str) -> str:
        if v not in ("feishu", "wecom", "dingtalk", "generic"):
            raise ValueError("channel_type 必须是 feishu/wecom/dingtalk/generic")
        return v

    @field_validator("url")
    @classmethod
    def _check_url(cls, v: str) -> str:
        if not v.startswith(("http://", "https://")):
            raise ValueError("Webhook 地址必须以 http:// 或 https:// 开头")
        return v


class AlertChannelUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=50)
    channel_type: Optional[str] = Field(None, max_length=20)
    url: Optional[str] = Field(None, min_length=8, max_length=1000)
    headers: Optional[Dict[str, str]] = None
    enabled: Optional[bool] = None


class AlertChannelResponse(BaseModel):
    """渠道响应：**不返回完整 URL**，只返回脱敏后的域名，避免凭据泄露"""
    id: int
    name: str
    channel_type: str
    url_masked: str
    enabled: bool
    created_at: Optional[datetime] = None


class MetricTargetResponse(BaseModel):
    id: int
    instance_id: int
    enabled: bool
    interval_seconds: int
    last_scrape_at: Optional[datetime] = None
    last_error: Optional[str] = None
    consecutive_failures: int

    model_config = {"from_attributes": True}
