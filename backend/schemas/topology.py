"""实例拓扑 Pydantic 模型"""
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class TopologyUpsert(BaseModel):
    """建立/更新一条「子 → 父」关系"""
    parent_instance_id: int = Field(..., ge=1, description="父实例 ID（主库 / 集群代表节点）")
    relation_type: str = Field("replica_of", max_length=30,
                               description="replica_of / cluster_member_of")
    app_name: Optional[str] = Field(None, max_length=100, description="该实例服务的应用名，仅作标签")
    note: Optional[str] = Field(None, max_length=500)
    enabled: bool = True


class TopologyRelation(BaseModel):
    id: int
    instance_id: int
    parent_instance_id: int
    relation_type: str
    relation_label: str
    app_name: Optional[str] = None
    note: Optional[str] = None
    enabled: bool
    updated_at: Optional[str] = None


class TopologyTreeNode(BaseModel):
    instance_id: int
    name: str
    db_type: str
    host: Optional[str] = None
    port: Optional[int] = None
    relation_type: Optional[str] = None
    relation_label: Optional[str] = None
    app_name: Optional[str] = None
    depth: int = 0
    children: List["TopologyTreeNode"] = []


class TopologyForest(BaseModel):
    groups: List[TopologyTreeNode]
    total_instances: int
    groups_with_children: int
    relations: int


class AffectedScope(BaseModel):
    instance_id: int
    relation_type: Optional[str] = None
    relation_label: Optional[str] = None
    parent_instance_id: Optional[int] = None
    downstream: List[Dict[str, Any]] = []
    upstream: List[Dict[str, Any]] = []
    siblings: List[Dict[str, Any]] = []
    blast_radius: int = 0
