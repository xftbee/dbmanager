"""告警自动初诊请求模型（Step 27）"""
from pydantic import BaseModel, Field


class TriageTriggerRequest(BaseModel):
    """人工补一次初诊（针对某条告警事件）"""
    event_id: int = Field(..., gt=0, description="alert_events.id")
