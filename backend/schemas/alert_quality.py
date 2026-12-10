"""告警质量看板的响应模型

字段全部可空：这是**故意**的 —— 样本不足时返回 None 并让前端显示「样本不足」，
比返回 0 更诚实（0 秒 MTTR 会被读成「恢复得快」）。
"""
from __future__ import annotations

from typing import Any, List, Optional

from pydantic import BaseModel, Field


class LatencyBlock(BaseModel):
    samples: int = 0
    coverage_pct: Optional[float] = None
    insufficient: bool = True
    avg_seconds: Optional[float] = None
    p50_seconds: Optional[float] = None
    p90_seconds: Optional[float] = None
    max_seconds: Optional[float] = None
    note: Optional[str] = None
    immediate_triggers: Optional[int] = None
    acked_after_resolved: Optional[int] = None


class FalsePositiveBlock(BaseModel):
    total: int = 0
    judged: int = 0
    false_positive: int = 0
    true_positive: int = 0
    unjudged: int = 0
    fp_rate_pct: Optional[float] = None
    judged_coverage_pct: Optional[float] = None
    note: Optional[str] = None


class GroupRow(BaseModel):
    key: Any = None
    label: str = ""
    total: int = 0
    judged: int = 0
    false_positive: int = 0
    unjudged: int = 0
    fp_rate_pct: Optional[float] = None
    p50_recover_seconds: Optional[float] = None
    p50_ack_seconds: Optional[float] = None


class DailyRow(BaseModel):
    date: str
    total: int = 0
    false_positive: int = 0
    true_positive: int = 0


class ThresholdSuggestion(BaseModel):
    rule_id: int
    rule_name: str
    instance_id: int
    metric: str
    operator: str
    level: str
    fp_in_window: int = 0
    current_threshold: float
    suggested_threshold: float
    anchor_value: float
    samples: int = 0
    interceptable_events: int = 0
    reason: str = ""


class AlertQualityResponse(BaseModel):
    window_days: int
    window_start: str
    window_end: str
    total_events: int = 0
    fp_summary: FalsePositiveBlock = Field(default_factory=FalsePositiveBlock)
    detect_lag: LatencyBlock = Field(default_factory=LatencyBlock)
    ack_latency: LatencyBlock = Field(default_factory=LatencyBlock)
    recover_latency: LatencyBlock = Field(default_factory=LatencyBlock)
    invalid_timestamp_samples: int = 0
    by_level: List[GroupRow] = Field(default_factory=list)
    by_source: List[GroupRow] = Field(default_factory=list)
    by_rule: List[GroupRow] = Field(default_factory=list)
    daily: List[DailyRow] = Field(default_factory=list)
    threshold_suggestions: List[ThresholdSuggestion] = Field(default_factory=list)
    min_fp_samples: int = 3


class AlertFeedbackRequest(BaseModel):
    """误报判定：True 误报 / False 真实 / None 撤销判定"""
    false_positive: Optional[bool] = None
    note: Optional[str] = Field(None, max_length=500)


class AlertFeedbackResponse(BaseModel):
    id: int
    false_positive: Optional[bool] = None
    feedback_note: Optional[str] = None
    feedback_at: Optional[str] = None
    message: str
