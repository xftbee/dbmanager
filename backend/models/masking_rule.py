from sqlalchemy import Column, Integer, String, DateTime, Text, ForeignKey
from sqlalchemy.sql import func
from db.database import Base


class MaskingRule(Base):
    """数据脱敏规则"""
    __tablename__ = "masking_rules"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    instance_id = Column(Integer, ForeignKey("db_instances.id"), nullable=True)  # NULL=全局规则
    database_name = Column(String(100), nullable=True)
    table_name = Column(String(100), nullable=False)
    column_name = Column(String(100), nullable=False)
    # PHONE, EMAIL, IDCARD, BANKCARD, NAME, CUSTOM
    mask_type = Column(String(20), nullable=False)
    # 自定义正则：pattern + replacement
    custom_pattern = Column(String(255), nullable=True)
    custom_replacement = Column(String(100), nullable=True)
    # 允许哪些角色查看明文（逗号分隔）
    plaintext_roles = Column(String(200), default="admin")
    enabled = Column(Integer, default=1)  # 0=禁用, 1=启用
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
