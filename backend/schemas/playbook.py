"""
Playbook 多步编排 schema

`steps` 在入参/出参里都是结构化数组（而不是 JSON 字符串），由服务层统一
序列化。前端编辑器直接改数组，不需要自己 json.dumps。
"""
from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class PlaybookStepItem(BaseModel):
    """一步的定义（宽松校验，语义校验在 service.validate_steps）"""
    type: str = Field(..., description="diagnose / remediate / wait / verify / notify")
    title: Optional[str] = None
    on_fail: Optional[str] = Field("stop", description="stop / continue / abort")
    seconds: Optional[int] = Field(None, description="wait 步骤：等待秒数 1~3600")
    action_index: Optional[int] = Field(None, description="remediate 步骤：取第几条诊断建议")
    auto_submit: Optional[bool] = Field(None, description="remediate 步骤：是否自动提交审批")
    wait_for_execution: Optional[bool] = Field(None, description="verify 步骤：动作未执行时是否轮询等待")
    max_wait_minutes: Optional[int] = Field(None, description="verify 步骤：最长等待分钟数")
    after_minutes: Optional[int] = Field(None, description="verify 步骤：执行后多久回采")
    channel_ids: Optional[List[int]] = Field(None, description="notify 步骤：通知渠道")
    note: Optional[str] = Field(None, description="notify 步骤：附加文案")


class PlaybookCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    steps: List[Dict[str, Any]] = Field(..., description="步骤数组")
    instance_ids: List[int] = Field(default_factory=list, description="空 = 不限实例")
    enabled: bool = True


class PlaybookUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    description: Optional[str] = None
    steps: Optional[List[Dict[str, Any]]] = None
    instance_ids: Optional[List[int]] = None
    enabled: Optional[bool] = None


class PlaybookResponse(BaseModel):
    id: int
    name: str
    description: Optional[str] = None
    steps: List[Dict[str, Any]] = Field(default_factory=list)
    instance_ids: List[int] = Field(default_factory=list)
    enabled: bool = True
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class PlaybookValidateResponse(BaseModel):
    ok: bool
    errors: List[str] = Field(default_factory=list)


class PlaybookStepPreview(BaseModel):
    index: int
    type: str
    type_label: str
    title: str
    on_fail: str
    note: str = ""
    needs_event: bool = False


class PlaybookDryRunResponse(BaseModel):
    playbook_id: int
    name: str
    total_steps: int
    needs_event: bool
    steps: List[PlaybookStepPreview] = Field(default_factory=list)


class PlaybookRunCreate(BaseModel):
    event_id: Optional[int] = Field(None, description="绑定的告警事件；含 diagnose/notify 步骤时必填")


class PlaybookStepRunOut(BaseModel):
    id: int
    step_index: int
    step_type: str
    title: Optional[str] = None
    status: str
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    detail: Dict[str, Any] = Field(default_factory=dict)
    error: Optional[str] = None


class PlaybookRunResponse(BaseModel):
    id: int
    playbook_id: Optional[int] = None
    playbook_name: Optional[str] = None
    event_id: Optional[int] = None
    instance_id: Optional[int] = None
    status: str
    current_step: int = 0
    total_steps: int = 0
    next_due_at: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    triggered_by: Optional[int] = None
    error: Optional[str] = None
    context: Dict[str, Any] = Field(default_factory=dict)
    steps: Optional[List[PlaybookStepRunOut]] = None


class PlaybookRunListResponse(BaseModel):
    total: int
    items: List[PlaybookRunResponse] = Field(default_factory=list)
