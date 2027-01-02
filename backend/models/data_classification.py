"""敏感数据分类分级元数据（issue #15）。

一行 = 某实例某库某表某列的分级。`level` 允许为空：空 = **未分级**，
所有判定按保守策略当作 L3（敏感）处理，绝不当成 L1 公开放行。
"""
from sqlalchemy import Column, DateTime, Integer, String, Text, UniqueConstraint, Index, func

from db.database import Base


LEVEL_L1 = "L1"   # 公开
LEVEL_L2 = "L2"   # 内部
LEVEL_L3 = "L3"   # 敏感
LEVEL_L4 = "L4"   # 极敏感


class DataClassification(Base):
    __tablename__ = "data_classifications"

    id = Column(Integer, primary_key=True, index=True)
    instance_id = Column(Integer, nullable=False, index=True)  # 指向 db_instances.id
    database_name = Column(String(100), nullable=False, default="")
    table_name = Column(String(100), nullable=False)
    column_name = Column(String(100), nullable=False)
    sensitive_type = Column(String(50), nullable=True)
    #: L1 / L2 / L3 / L4；NULL 或非法值 = 未分级（按 L3 保守处理）
    level = Column(String(4), nullable=True)
    #: scan = 扫描自动落库；manual = 人工调整过（后续扫描不覆盖）
    source = Column(String(10), nullable=False, default="scan")
    reason = Column(Text, nullable=True)
    updated_by = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("instance_id", "database_name", "table_name", "column_name",
                         name="uq_data_classification_col"),
        Index("ix_data_classification_inst_db", "instance_id", "database_name"),
    )
