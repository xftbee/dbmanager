"""变更事件 Pydantic 模型"""
from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class ChangeCreate(BaseModel):
    """人工登记一条变更（发版 / 扩容 / 主从切换等平台外动作）"""
    title: str = Field(..., min_length=1, max_length=200)
    instance_id: Optional[int] = None
    source: str = Field("manual", max_length=20)
    detail: Optional[Dict[str, Any]] = None
    trace_id: Optional[str] = Field(None, max_length=64)
    occurred_at: Optional[datetime] = None


class ChangeAlert(BaseModel):
    """时间轴上与变更并列渲染的告警事件（只读摘要，不是告警全量结构）"""
    id: int
    instance_id: Optional[int] = None
    instance_name: Optional[str] = None
    level: str
    metric: str
    message: Optional[str] = None
    status: str
    source: str
    fired_at: Optional[str] = None


class ChangeResponse(BaseModel):
    id: int
    instance_id: Optional[int] = None
    instance_name: Optional[str] = None
    source: str
    source_label: str
    title: str
    detail: Optional[Any] = None
    trace_id: Optional[str] = None
    operator_id: Optional[int] = None
    operator_name: Optional[str] = None
    occurred_at: Optional[str] = None
    created_at: Optional[str] = None
    # 变更之后 alert_window_minutes 内、同实例的告警（因果提示，不是断言）
    related_alert_count: int = 0
    related_alerts: List[ChangeAlert] = Field(default_factory=list)


class ChangeListResponse(BaseModel):
    total: int
    page: int
    page_size: int
    items: List[ChangeResponse]
    # 与变更同窗口的告警，供前端把两类事件叠在同一条时间轴上
    alerts: List[ChangeAlert] = Field(default_factory=list)
    alert_window_minutes: int = 30
    # 告警超过上限被截断时置真：此时 related_alert_count 可能偏小，前端要如实提示
    alerts_truncated: bool = False
