"""
实例拓扑（轻量 CMDB）

单表 `instance_topology`，用「父指针」表达实例之间的关系树：

    primary ──replica_of──▶ replica-1
            └─replica_of──▶ replica-2

设计要点
--------
1. **一个实例只有一个父**（instance_id 唯一）：主从/集群都是一棵树，
   不做多父的 DAG。原因：告警收敛与爆炸半径计算都依赖「唯一归属」，
   多父会让「这条告警算谁的子树」变成二义性。
2. **父指针存子 → 父**：查「我的从库有哪些」需要递归，但树深度只有
   2-3 层（主库 → 从库 → 级联从库），递归成本可忽略；反过来存
   子列表则需要 JSON 数组，无法用外键保证一致性。
3. **禁止成环**：写入时沿 parent 链向上走，走到自己就拒绝（服务层校验，
   不依赖数据库，因为 MySQL 8 之前不支持 CHECK 递归）。
4. `relation_type` 只保留两种真实语义：replica_of（主从复制）、
   cluster_member_of（集群成员，如 MGR/PXC/Redis Cluster 同一 shard）。
   `app_name` 是给实例打的业务标签（它服务于哪个应用），不参与树结构，
   避免出现「应用节点」这种非实例父节点把模型搞复杂。
"""
from sqlalchemy import (
    Column, Integer, String, Boolean, DateTime, Text, ForeignKey, Index,
)
from sqlalchemy.sql import func
from db.database import Base

# 允许的关系类型（新增类型需同步前端下拉与 RCA 权重）
RELATION_TYPES = ("replica_of", "cluster_member_of")

RELATION_LABELS = {
    "replica_of": "从库（主从复制）",
    "cluster_member_of": "集群成员",
}


class InstanceTopology(Base):
    """实例拓扑：记录 instance 的父节点与关系类型"""
    __tablename__ = "instance_topology"

    id = Column(Integer, primary_key=True, index=True)
    # 一个实例只能有一个父节点（unique），保证拓扑是树而非图
    instance_id = Column(Integer, ForeignKey("db_instances.id", ondelete="CASCADE"),
                         nullable=False, unique=True)
    parent_instance_id = Column(Integer, ForeignKey("db_instances.id", ondelete="CASCADE"),
                                nullable=False, index=True)
    relation_type = Column(String(30), default="replica_of", nullable=False)
    # 业务标签：该实例服务的应用名（不参与树结构，仅用于展示与筛选）
    app_name = Column(String(100), nullable=True)
    note = Column(Text, nullable=True)
    enabled = Column(Boolean, default=True, nullable=False)

    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        Index("ix_topology_parent", "parent_instance_id", "relation_type"),
    )
