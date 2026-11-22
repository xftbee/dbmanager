"""处置后验证 schema（Step 28）"""
from typing import Optional

from pydantic import BaseModel, Field


class VerificationScheduleRequest(BaseModel):
    action_id: int = Field(..., description="已执行成功的处置动作 id")
    delay_minutes: Optional[int] = Field(
        None, ge=0, le=1440,
        description="执行后多少分钟回采；不传用系统默认（5 分钟）",
    )


class CaseFeedbackRequest(BaseModel):
    case_id: int = Field(..., description="要回写结论的案例 id")
    effective: Optional[bool] = Field(
        None,
        description="不传则按验证结论自动取（effective→True，其余→False）",
    )
