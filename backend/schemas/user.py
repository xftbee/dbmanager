from pydantic import BaseModel, EmailStr, field_validator
from typing import Optional
from datetime import datetime
import re


class UserCreate(BaseModel):
    username: str
    email: EmailStr
    password: str
    full_name: Optional[str] = None
    role: str = "user"

    @field_validator("username")
    @classmethod
    def validate_username(cls, v):
        # P2 修复：用户名只允许字母数字下划线，3-32位
        if not re.match(r'^[a-zA-Z0-9_]{3,32}$', v):
            raise ValueError("用户名只能包含字母、数字和下划线，长度 3-32 位")
        return v

    @field_validator("role")
    @classmethod
    def validate_role(cls, v):
        if v not in ("admin", "user", "readonly"):
            raise ValueError("角色只能是 admin、user 或 readonly")
        return v

    @field_validator("password")
    @classmethod
    def validate_password(cls, v):
        # P1+P2 修复：密码复杂度（后端也做校验，双重保障）
        if len(v) < 8:
            raise ValueError("密码长度至少 8 位")
        return v


class UserUpdate(BaseModel):
    email: Optional[EmailStr] = None
    full_name: Optional[str] = None
    role: Optional[str] = None
    is_active: Optional[bool] = None

    @field_validator("role")
    @classmethod
    def validate_role(cls, v):
        if v is not None and v not in ("admin", "user", "readonly"):
            raise ValueError("角色只能是 admin、user 或 readonly")
        return v


class UserPasswordChange(BaseModel):
    old_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, v):
        if len(v) < 8:
            raise ValueError("新密码长度至少 8 位")
        return v


class UserResponse(BaseModel):
    id: int
    username: str
    email: str
    full_name: Optional[str] = None
    role: str
    is_active: bool
    created_at: datetime
    last_login: Optional[datetime] = None

    class Config:
        from_attributes = True


class Token(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    user: UserResponse


class TokenRefresh(BaseModel):
    refresh_token: str


class LoginRequest(BaseModel):
    username: str
    password: str
