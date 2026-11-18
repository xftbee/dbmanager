"""诊断案例库请求模型（Step 26）

注意 min_score / limit 这类数值参数一律用 `Optional[...] = None` 显式判空，
不用 `value or 默认值` —— 0 是合法值（min_score=0 表示不过滤），
`or` 会把它短路成默认值，等于静默改口径（Step 25 踩过这个坑）。
"""
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class CaseCreateRequest(BaseModel):
    """手工录入一条案例"""
    instance_id: int
    title: str = Field(..., min_length=1, max_length=200, description="一句话概括，如「主从延迟突增至 300s」")
    symptom: Optional[str] = Field(default=None, description="现象：监控上看到了什么")
    root_cause: Optional[str] = Field(default=None, description="根因：为什么发生")
    resolution: Optional[str] = Field(default=None, description="处置：怎么修好的")
    signature: Optional[Dict[str, Any]] = Field(
        default=None,
        description='特征签名 {"metrics":[],"alerts":[],"roles":[],"text":""}，用于相似召回',
    )
    tags: Optional[List[str]] = None


class CaseUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    symptom: Optional[str] = None
    root_cause: Optional[str] = None
    resolution: Optional[str] = None
    status: Optional[str] = Field(default=None, description="active / archived")
    signature: Optional[Dict[str, Any]] = None
    tags: Optional[List[str]] = None


class CaseFeedbackRequest(BaseModel):
    """处置验证回写：这个案例给的方案到底管不管用"""
    effective: bool = Field(..., description="true=有效，false=无效")


class CaseMatchRequest(BaseModel):
    """相似案例召回。不传 signature 时按 window_minutes 现跑一次 RCA 提取特征。"""
    instance_id: int
    window_minutes: int = Field(default=60, ge=5, le=1440)
    limit: int = Field(default=3, ge=1, le=10)
    min_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    signature: Optional[Dict[str, Any]] = None


class CaseFromRcaRequest(BaseModel):
    """把一次 RCA 结论沉淀成案例"""
    instance_id: int
    window_minutes: int = Field(default=60, ge=5, le=1440)
    title: str = Field(..., min_length=1, max_length=200)
    root_cause: Optional[str] = None
    resolution: Optional[str] = None
    symptom: Optional[str] = None
    tags: Optional[List[str]] = None
    signature: Optional[Dict[str, Any]] = None
