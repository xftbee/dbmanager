"""本地账号 TOTP 二次验证（issue #17）。

设计取舍：
- **独立表 `user_totp` 而不是往 users 加列**：2FA 是「凭据」不是「用户属性」，
  且未绑定用户根本不需要占位；独立表也让「管理员重置」= 删一行，干净。
- **密钥落库前加密**（复用 Fernet，密钥从 SECRET_KEY/ENCRYPTION_KEY 派生）：
  库被读走不等于 TOTP 密钥泄露。
- **备份码只存 PBKDF2 哈希**（每人独立 salt）：与密码同口径，明文只在生成那次响应出现。
- **`last_used_step` 防重放**：同一 30 秒窗口内的验证码用一次就记下步号，
  再提交同一个码直接拒绝（否则截获的码在有效期内可反复用）。
- SSO / LDAP / OIDC 账号不启用本地 2FA：认证在外部 IdP，本地再挂一层既无意义
  也会让「IdP 已重置账号」在本地被绕过。
"""
from sqlalchemy import Column, Integer, String, Boolean, DateTime, Text, ForeignKey, BigInteger
from sqlalchemy.sql import func

from db.database import Base


class UserTOTP(Base):
    __tablename__ = "user_totp"

    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    # Fernet 加密后的 Base32 密钥
    secret_encrypted = Column(String(500), nullable=False)
    # enabled=False 表示已完成 setup 但尚未用验证码确认绑定
    enabled = Column(Boolean, nullable=False, default=False, server_default="0")
    # JSON：未使用备份码的 PBKDF2 哈希列表；消费一个就移出一个
    backup_codes = Column(Text, nullable=True)
    backup_codes_used = Column(Integer, nullable=False, default=0, server_default="0")
    # 最近一次成功使用的 TOTP 时间步（防同窗口重放）
    last_used_step = Column(BigInteger, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    enabled_at = Column(DateTime(timezone=True), nullable=True)
    last_verified_at = Column(DateTime(timezone=True), nullable=True)
