"""
SLO（服务等级目标）定义表（Step 25）

1 张表：slo_definitions

设计要点：
- **按实例 × SLI 类型唯一**：一个实例的「可用性」只允许有一条目标，避免出现
  「两条 99.9% 目标各算各的预算」这种自欺欺人的局面；
- **target 存百分比**（99.9）而不是小数（0.999）：与 Grafana / 运营口径一致，
  前端和文档不用来回换单位，代价只是计算时除 100；
- **不存预计算结果**：SLO 状态必须实时从时序库现算，落库会立刻变成过期数据，
  且 30 天窗口的预算一旦写错很难纠正。
"""
from sqlalchemy import (
    Boolean, Column, DateTime, Float, ForeignKey, Integer, String, UniqueConstraint,
)
from sqlalchemy.sql import func

from db.database import Base


class SloDefinition(Base):
    """SLO 目标定义（一个实例 × 一种 SLI = 一条）"""
    __tablename__ = "slo_definitions"

    id = Column(Integer, primary_key=True, index=True)
    instance_id = Column(
        Integer, ForeignKey("db_instances.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    # availability：可用性（dbm_up）；slow_query_ratio：快查询占比
    sli_type = Column(String(32), nullable=False, default="availability")
    name = Column(String(100), nullable=True)

    # 目标值，百分比口径：99.9 / 99.99 / 99.0
    target = Column(Float, nullable=False, default=99.9)
    # 错误预算的统计窗口（天），30 天是业界默认
    window_days = Column(Integer, nullable=False, default=30)
    enabled = Column(Boolean, nullable=False, default=True)

    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("instance_id", "sli_type", name="uq_slo_instance_sli"),
    )
