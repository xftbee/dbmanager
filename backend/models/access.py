"""访问控制与治理层模型。

这四张表放在一起，是因为它们共同构成「平台治理层」：
审批模板（谁能签）、审批记录（签了没）、SSO 提供方（人从哪来）、
API Token（机器怎么进）。生命周期与业务表不同 —— 都可以在老库上加表加列，
不需要停机重建，所以单独成文件便于回溯。

设计取舍：
- 审批模板存 `levels` JSON 而非拆表：级数最多 3~4，拆表只会让「读一次全拿到」
  变成 N 次 join，而且模板本身是配置不是事实数据，改模板不该影响在途工单 ——
  所以在施工单时**快照**到 `sql_workflows.approval_plan`，模板只作后续新建的蓝本。
- 审批记录按「人 × 级 × 工单」一行，而不是按「级」一行：会签模式下同一级有多人，
  按级存就得在 JSON 里塞审批人列表，查「我的待办」要全表扫 JSON。按人存才能走索引。
- API Token 只存 sha256 哈希与可辨识前缀：库被读走也拿不到明文 token，
  前缀用于界面上「这是哪个 token」的辨认（与 GitHub PAT 同思路）。
"""

from sqlalchemy import (
    Column, Integer, String, Boolean, DateTime, Text, ForeignKey,
)
from sqlalchemy.sql import func

from db.database import Base


# ── 审批模板 ────────────────────────────────────────────────────────────
class ApprovalTemplate(Base):
    """审批路由模板。

    匹配口径：`env` 与 `risk_level` 越具体优先级越高，`priority` 大的先命中。
    两者都为 NULL 表示兜底模板。`levels` 形如：
        [{"level": 1, "mode": "any",  "roles": ["admin"]},
         {"level": 2, "mode": "all",  "roles": ["admin"], "user_ids": [3, 7]}]

    `mode`：
        all —— 会签，该级名单里每个人都必须 approve
        any —— 或签，任一人 approve 即算通过
    """
    __tablename__ = "approval_templates"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    env = Column(String(20), nullable=True)          # dev/test/staging/prod，NULL=不限
    risk_level = Column(String(20), nullable=True)   # LOW/MEDIUM/HIGH/CRITICAL，NULL=不限
    levels = Column(Text, nullable=False)            # JSON，见上
    is_default = Column(Boolean, default=False)
    priority = Column(Integer, default=0)
    enabled = Column(Boolean, default=True)
    description = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


# ── 逐级审批记录 ────────────────────────────────────────────────────────
class WorkflowApproval(Base):
    """一条 = 某工单某级某审批人的待办/结论。

    初始 `status='pending'`，本人处理后置 approved / rejected。
    被跳过（申请人与审批人同一人）置 skipped，避免「自己卡自己」。
    """
    __tablename__ = "workflow_approvals"

    id = Column(Integer, primary_key=True, index=True)
    workflow_id = Column(Integer, ForeignKey("sql_workflows.id"), nullable=False, index=True)
    level = Column(Integer, nullable=False)
    mode = Column(String(10), default="any")         # all / any
    approver_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    status = Column(String(20), default="pending", index=True)
    comment = Column(Text, nullable=True)
    acted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


# ── SSO 提供方 ──────────────────────────────────────────────────────────
class SsoProvider(Base):
    """LDAP / OIDC 接入配置。

    `config` 是加密后的 JSON（复用 core/encryption），因为里面必然有
    bind 密码、client_secret —— 明文落库等于把企业目录的只读账号写进备份文件。
    """
    __tablename__ = "sso_providers"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False, unique=True)
    type = Column(String(20), nullable=False)        # ldap / oidc
    config = Column(Text, nullable=False)            # 加密 JSON
    enabled = Column(Boolean, default=True)
    auto_create_user = Column(Boolean, default=False)
    default_role = Column(String(20), default="user")
    # 组/声明 → 角色映射，形如 {"dbm-admins": "admin", "dbm-readonly": "readonly"}
    group_role_map = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


# ── API Token ──────────────────────────────────────────────────────────
class ApiToken(Base):
    """服务账号式长期凭据。

    与 JWT 的分工：JWT 代表人坐着点了界面，Token 代表 CI/脚本/监控系统。
    后者不能有「刷新」概念，一旦泄露必须能立刻吊销并追到是谁发的。
    """
    __tablename__ = "api_tokens"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    token_hash = Column(String(64), nullable=False, unique=True, index=True)  # sha256 hex
    prefix = Column(String(16), nullable=False)      # 明文前 12 位，供辨认
    scopes = Column(Text, nullable=True)             # JSON: ["read"] 或 {"instance_ids": [1,2]}
    expires_at = Column(DateTime(timezone=True), nullable=True)
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


# ── 令牌吊销记录（登出 / refresh rotation 一次性消费，跨进程/重启持久） ──────
class RevokedToken(Base):
    """已吊销或已消费的 JWT（只存 sha256 哈希，不存原文）。。

    `expires_at` 用于惰性清理：过期后的令牌本来就会被 exp 校验拒绝，记录可删。
    """
    __tablename__ = "token_revocations"

    token_hash = Column(String(64), primary_key=True)
    expires_at = Column(DateTime, nullable=False, index=True)
    revoked_at = Column(DateTime, nullable=False)
    reason = Column(String(30), nullable=False, default="revoked")


# ── 登录失败计数（落库，多 worker / 重启后仍生效） ────────────────────────
class LoginAttempt(Base):
    """登录失败计数：key = `客户端IP|用户名`（或 `IP|ldap:用户名`）。"""
    __tablename__ = "login_attempts"

    attempt_key = Column(String(255), primary_key=True)
    count = Column(Integer, nullable=False, default=0)
    first_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=True)


# ── OIDC 授权 state / 一次性登录码（落库，多 worker 可用） ────────────────
class SsoAuthState(Base):
    """OIDC pending state：一次性消费，带 TTL，绑定发起登录的浏览器 Cookie。"""
    __tablename__ = "sso_auth_states"

    state_hash = Column(String(64), primary_key=True)
    provider_id = Column(Integer, nullable=False)
    payload = Column(Text, nullable=False)          # JSON（nonce 等，不含明文 token）
    binding_hash = Column(String(64), nullable=False)  # 浏览器 Cookie 值的哈希
    expires_at = Column(DateTime, nullable=False, index=True)
    created_at = Column(DateTime, nullable=False)


class SsoLoginCode(Base):
    """redirect 模式的一次性换 token 登录码（替代把 access/refresh 放进 URL）。"""
    __tablename__ = "sso_login_codes"

    code_hash = Column(String(64), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    expires_at = Column(DateTime, nullable=False, index=True)
    consumed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False)
