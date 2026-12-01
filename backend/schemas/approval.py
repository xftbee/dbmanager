"""审批模板与策略相关的请求/响应模型。"""

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator


class ApprovalLevel(BaseModel):
    level: int = Field(ge=1, le=10)
    mode: str = "any"                       # all=会签 / any=或签
    roles: List[str] = Field(default_factory=list)
    user_ids: List[int] = Field(default_factory=list)

    @field_validator("mode")
    @classmethod
    def _mode(cls, v: str) -> str:
        v = (v or "any").lower()
        if v not in ("all", "any"):
            raise ValueError("mode 只能是 all 或 any")
        return v


class TemplateCreate(BaseModel):
    name: str
    env: Optional[str] = None               # NULL=不限环境
    risk_level: Optional[str] = None        # NULL=不限风险
    levels: List[ApprovalLevel]
    priority: int = 0
    enabled: bool = True
    description: Optional[str] = None


class TemplateUpdate(BaseModel):
    name: Optional[str] = None
    env: Optional[str] = None
    risk_level: Optional[str] = None
    levels: Optional[List[ApprovalLevel]] = None
    priority: Optional[int] = None
    enabled: Optional[bool] = None
    description: Optional[str] = None


class TemplateResponse(BaseModel):
    id: int
    name: str
    env: Optional[str]
    risk_level: Optional[str]
    levels: List[Dict[str, Any]]
    priority: int
    enabled: bool
    description: Optional[str]
    created_at: Optional[datetime]

    class Config:
        from_attributes = True


class PreviewResponse(BaseModel):
    env: str
    risk: str
    required_levels: int
    by_risk: int
    by_env: int
    template_id: Optional[int]
    template_name: Optional[str]
    plan: List[Dict[str, Any]]
