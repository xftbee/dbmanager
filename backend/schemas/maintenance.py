"""
维护窗口 schema

字段命名与后端模型一致（`start_at` / `end_at` / `recur_*`），不做二次翻译 ——
前后端各叫一个名字，是「以为改了其实没改」的常见来源。
"""
from datetime import date, datetime
from typing import List, Optional

from pydantic import BaseModel, Field

from services.maintenance_service import DEFAULT_SILENCE_LEVELS


class MaintenanceWindowCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    reason: Optional[str] = Field(None, description="变更单号 / 变更内容，事后复盘靠它")
    # 空数组 = 全部实例（仅管理员可创建），非管理员必须逐个有权限
    instance_ids: List[int] = Field(default_factory=list)
    # 空数组 = 全部指标
    metrics: List[str] = Field(default_factory=list)
    # 默认只压 warning/info；要连 critical 一起压必须显式勾选
    levels: List[str] = Field(default_factory=lambda: list(DEFAULT_SILENCE_LEVELS))
    start_at: datetime
    end_at: datetime
    recurrence: str = "none"                      # none / daily / weekly
    recur_weekday: Optional[int] = Field(None, ge=0, le=6)
    recur_until: Optional[date] = None
    enabled: bool = True


class MaintenanceWindowUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    reason: Optional[str] = None
    instance_ids: Optional[List[int]] = None
    metrics: Optional[List[str]] = None
    levels: Optional[List[str]] = None
    start_at: Optional[datetime] = None
    end_at: Optional[datetime] = None
    recurrence: Optional[str] = None
    recur_weekday: Optional[int] = Field(None, ge=0, le=6)
    recur_until: Optional[date] = None
    enabled: Optional[bool] = None


class MaintenanceWindowResponse(BaseModel):
    id: int
    name: str
    reason: Optional[str] = None
    instance_ids: List[int] = Field(default_factory=list)
    metrics: List[str] = Field(default_factory=list)
    levels: List[str] = Field(default_factory=list)
    start_at: Optional[datetime] = None
    end_at: Optional[datetime] = None
    recurrence: str = "none"
    recur_weekday: Optional[int] = None
    recur_until: Optional[date] = None
    enabled: bool = True

    # 派生字段：时间与状态的判定只在后端做一次，前端不再算「现在到底在不在窗口内」
    state: str = "pending"                        # active / pending / expired / disabled
    current_start: Optional[datetime] = None
    current_end: Optional[datetime] = None
    next_start: Optional[datetime] = None
    next_end: Optional[datetime] = None
    scope_label: str = ""
    recurrence_label: str = ""
    duration_minutes: int = 0
    can_manage: bool = False                      # 当前用户能否编辑/删除该窗口

    created_by: Optional[int] = None
    created_at: Optional[datetime] = None


class ActiveWindowResponse(BaseModel):
    """横幅用的精简结构：只说明「现在被哪个窗口压着、压到几点」"""
    id: int
    name: str
    reason: Optional[str] = None
    start_at: datetime
    end_at: datetime
    levels: List[str] = Field(default_factory=list)
    instance_ids: List[int] = Field(default_factory=list)
    metrics: List[str] = Field(default_factory=list)
