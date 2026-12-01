from sqlalchemy import Column, Integer, String, Boolean, DateTime, Text, ForeignKey, JSON
from sqlalchemy.sql import func
from db.database import Base


class InstancePermission(Base):
    """实例权限申请"""
    __tablename__ = "instance_permissions"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    instance_id = Column(Integer, ForeignKey("db_instances.id"), nullable=False)
    
    # 申请的数据库列表（JSON数组）
    databases = Column(Text, nullable=False)  # JSON: ["db1", "db2", ...]
    
    # 权限类型: read, write, admin
    permission_type = Column(String(20), default="read")

    # 表级 / 列级范围（JSON）。NULL = 库级（全表全列）。
    #   {"*": "*"}                 全表全列
    #   {"orders": "*"}            仅 orders 表，全列
    #   {"orders": ["id","amt"]}   仅 orders 表的这两列
    # 存 Text 而不是 JSON 列：SQLite 测试库与 MySQL 行为一致，不用分支。
    table_scope = Column(Text, nullable=True)

    # 行级过滤（JSON）：{"orders": "tenant_id = 7"}，`*` 表示所有被授权表。
    # NULL = 不限行。与 table_scope 独立：可以给了整表全列但只让看自己租户的行。
    row_filter = Column(Text, nullable=True)

    # 申请理由
    reason = Column(Text, nullable=True)
    
    # 状态: pending, approved, rejected
    status = Column(String(20), default="pending")
    
    # 审批信息
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    reject_reason = Column(Text, nullable=True)
    
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class UserInstanceAccess(Base):
    """用户实例访问权限（审批后）"""
    __tablename__ = "user_instance_access"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    instance_id = Column(Integer, ForeignKey("db_instances.id"), nullable=False)
    
    # 授权的数据库列表（JSON数组）
    databases = Column(Text, nullable=False)  # JSON: ["db1", "db2", ...]
    
    # 权限类型: read, write, admin
    permission_type = Column(String(20), default="read")

    # 表级 / 列级范围（JSON）。语义同 InstancePermission.table_scope。
    # 审批通过时从申请单复制，之后两者独立演进。
    table_scope = Column(Text, nullable=True)

    # 行级过滤（JSON），语义同 InstancePermission.row_filter
    row_filter = Column(Text, nullable=True)

    # 来自哪个权限申请
    from_permission_id = Column(Integer, nullable=True)
    
    granted_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    granted_at = Column(DateTime(timezone=True), server_default=func.now())
    expires_at = Column(DateTime(timezone=True), nullable=True)
