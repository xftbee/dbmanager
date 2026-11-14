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


class ChangeListResponse(BaseModel):
    total: int
    page: int
    page_size: int
    items: List[ChangeResponse]
