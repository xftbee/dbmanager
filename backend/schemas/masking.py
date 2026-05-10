from pydantic import BaseModel
from typing import Optional
from datetime import datetime


class MaskingRuleCreate(BaseModel):
    name: str
    instance_id: Optional[int] = None
    database_name: Optional[str] = None
    table_name: str
    column_name: str
    mask_type: str  # PHONE, EMAIL, IDCARD, BANKCARD, NAME, CUSTOM
    custom_pattern: Optional[str] = None
    custom_replacement: Optional[str] = None
    plaintext_roles: Optional[str] = "admin"


class MaskingRuleUpdate(BaseModel):
    name: Optional[str] = None
    enabled: Optional[int] = None
    mask_type: Optional[str] = None
    custom_pattern: Optional[str] = None
    custom_replacement: Optional[str] = None
    plaintext_roles: Optional[str] = None


class MaskingRuleResponse(BaseModel):
    id: int
    name: str
    instance_id: Optional[int]
    database_name: Optional[str]
    table_name: str
    column_name: str
    mask_type: str
    custom_pattern: Optional[str]
    custom_replacement: Optional[str]
    plaintext_roles: Optional[str]
    enabled: int
    created_by: Optional[int]
    created_at: Optional[datetime]

    class Config:
        from_attributes = True
