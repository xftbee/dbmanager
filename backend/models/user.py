from sqlalchemy import Column, Integer, String, Boolean, DateTime, Text
from sqlalchemy.sql import func
from db.database import Base


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, nullable=False, index=True)
    email = Column(String(100), unique=True, nullable=False, index=True)
    # SSO 用户没有本地密码，这里必须允许 NULL；认证时按 auth_source 决定
    # 走密码校验还是走 SSO 兑换，两者互不影响。
    hashed_password = Column(String(200), nullable=True)
    full_name = Column(String(100), nullable=True)
    role = Column(String(20), default="user")  # admin, user, readonly
    is_active = Column(Boolean, default=True)
    # 身份来源：local（本地密码）/ ldap / oidc
    # 分开存是为了回答「这个人离职后 LDAP 停用，本地账号该不该跟着停」——
    # local 账号的密码归本平台管，外部来源的密码改了本平台也无从得知，
    # 只能靠每次登录重新校验，所以两者的禁用逻辑不能混在一起。
    auth_source = Column(String(20), default="local", nullable=False)
    external_id = Column(String(200), nullable=True, index=True)  # 外部目录中的唯一标识
    sso_provider_id = Column(Integer, nullable=True)              # 来自哪个 SSO 配置
    # 会话版本号：登出时 +1，使该用户此前签发的全部 access/refresh token 立即失效。
    # 相比「逐条记录并精确吊销某个 token」，版本号是 O(1) 且天然跨进程/重启生效，
    # 代价是登出会踢掉该用户的所有设备 —— 作为退出登录的语义是可以接受的取舍。
    token_version = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    last_login = Column(DateTime(timezone=True), nullable=True)
