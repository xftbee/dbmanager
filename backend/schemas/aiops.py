"""AIOps / AI 诊断相关请求响应模型（Pydantic v2）"""
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


# ── 诊断 ──────────────────────────────────────────────────────────
class DiagnoseRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=2000)
    instance_id: Optional[int] = None
    conversation_id: Optional[int] = None
    persist: bool = True
    config: Optional[Dict[str, Any]] = None   # 覆盖 provider/model


class RootCause(BaseModel):
    cause: str
    confidence: float = 0.0
    evidence: List[str] = []


class SuggestedAction(BaseModel):
    title: str
    action_type: str
    risk_level: str = "medium"
    command: str = ""
    rationale: str = ""


class DiagnoseResponse(BaseModel):
    report_id: Optional[int] = None
    instance_id: Optional[int] = None
    question: str
    summary: str = ""
    level: str = "info"
    confidence: float = 0.0
    root_causes: List[RootCause] = []
    evidence: List[Dict[str, str]] = []
    actions: List[SuggestedAction] = []
    timeline: List[Dict[str, str]] = []
    tool_calls: List[Dict[str, Any]] = []
    steps: int = 0
    duration_ms: int = 0
    status: str = "completed"
    error: Optional[str] = None
    model: Optional[str] = None


# ── 处置 ──────────────────────────────────────────────────────────
class ChangeRiskRequest(BaseModel):
    instance_id: int
    sql: str = Field(..., min_length=5)
    database: Optional[str] = None


class RejectRequest(BaseModel):
    comment: str = ""


class ApproveRequest(BaseModel):
    comment: str = ""


class InspectionRequest(BaseModel):
    instance_id: Optional[int] = None
    use_ai: bool = True
    push: bool = False


# ── ChatOps ───────────────────────────────────────────────────────
class ChatOpsBindRequest(BaseModel):
    platform: str = "feishu"
    open_id: str
    user_id: int
    display_name: Optional[str] = None


class ChatOpsTestRequest(BaseModel):
    platform: str = "feishu"
    open_id: str
    text: str
