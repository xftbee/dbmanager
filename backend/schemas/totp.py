"""本地账号 TOTP 二次验证（2FA）请求模型。"""
from typing import Optional

from pydantic import BaseModel, field_validator


class TOTPCodeRequest(BaseModel):
    code: str

    @field_validator("code")
    @classmethod
    def _strip(cls, v):
        if not isinstance(v, str) or not v.strip():
            raise ValueError("验证码不能为空")
        return v.strip()


class TOTPBindRequest(TOTPCodeRequest):
    pass


class TOTPDisableRequest(TOTPCodeRequest):
    pass


class TOTPRegenerateBackupRequest(TOTPCodeRequest):
    pass


class TOTPResetResponse(BaseModel):
    reset: bool
    was_enabled: bool
    message: str


class TOTPStatusResponse(BaseModel):
    user_id: int
    username: str
    auth_source: str
    local_account: bool
    enabled: bool
    required: bool
    setup_pending: bool
    backup_codes_remaining: int
    backup_codes_used: int
    enabled_at: Optional[str] = None
    last_verified_at: Optional[str] = None
