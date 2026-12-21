from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime


class WorkflowCreate(BaseModel):
    title: str
    sql_content: str
    instance_id: int
    database_name: str
    description: Optional[str] = None


class WorkflowApprove(BaseModel):
    action: str  # "approve" | "reject"
    comment: Optional[str] = None


class WorkflowReconcile(BaseModel):
    outcome: str            # "succeeded" | "failed"
    note: str = ""          # 人工核对说明（必填，服务侧校验非空）


class WorkflowAttemptInfo(BaseModel):
    id: int
    attempt_no: int
    executor_id: int
    outcome: str
    affected_rows: int = 0
    error_message: Optional[str] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None


class WorkflowResponse(BaseModel):
    id: int
    title: str
    sql_content: str
    sql_type: Optional[str]
    risk_level: str
    instance_id: int
    database_name: str
    estimated_affected_rows: int
    status: str
    applicant_id: int
    applicant_name: Optional[str] = None
    approver_id: Optional[int]
    approver_name: Optional[str] = None
    approve_comment: Optional[str]
    executed_at: Optional[datetime]
    execution_result: Optional[str]
    # 多级审批（2026-12-01）：total_levels=0 表示 2026-12-01 之前的单级老工单
    env: Optional[str] = None
    current_level: Optional[int] = None
    total_levels: Optional[int] = None
    template_id: Optional[int] = None
    # 审批时内容指纹；老工单为 None（不校验）。attempts 只返回最近 10 条
    sql_hash: Optional[str] = None
    attempts: list[WorkflowAttemptInfo] = Field(default_factory=list)
    created_at: Optional[datetime]
    updated_at: Optional[datetime]

    class Config:
        from_attributes = True


class WorkflowListResponse(BaseModel):
    total: int
    items: list[WorkflowResponse]
