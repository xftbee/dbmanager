"""SLO 相关请求/响应模型（Step 25）"""
from typing import Optional

from pydantic import BaseModel, Field


class SloUpsertRequest(BaseModel):
    """新建或更新一条 SLO 目标（按 instance_id + sli_type 幂等）"""
    instance_id: int
    sli_type: str = Field(default="availability", description="availability / slow_query_ratio")
    target: Optional[float] = Field(default=None, description="目标百分比，如 99.9")
    window_days: Optional[int] = Field(default=30, description="错误预算统计窗口（天）")
    name: Optional[str] = None
    enabled: Optional[bool] = True
