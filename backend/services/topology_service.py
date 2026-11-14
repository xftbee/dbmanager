"""
实例拓扑服务（轻量 CMDB）

职责
----
- 关系 CRUD + **成环校验**（沿 parent 链向上走，遇到自己即拒绝）
- 树查询：`get_root` / `get_parent_chain` / `get_subtree` / `get_cluster_members`
- 爆炸半径：`get_affected_scope`（故障会影响谁、被谁影响、同集群兄弟）
- 森林视图：`forest()` 给前端按拓扑分组展示

约定
----
- 所有查询都只看 `enabled=True` 的关系；停用关系等价于「从拓扑里摘掉」，
  告警就不会再按子树合并，可作为软件层面的回滚开关。
- 本服务**不校验用户权限**，权限在 endpoint 层做（admin 才能改）；
  读取侧由调用方传入可访问实例集合。
- 深度上限 `MAX_DEPTH` 防止脏数据导致无限循环。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Set

from sqlalchemy import select

from models.instance import DbInstance
from models.topology import InstanceTopology, RELATION_LABELS, RELATION_TYPES

logger = logging.getLogger(__name__)

MAX_DEPTH = 12


class TopologyError(ValueError):
    """拓扑关系非法（自引用 / 成环 / 类型不支持 / 实例不存在）"""


class TopologyService:

    # ── 查询 ────────────────────────────────────────────────────

    @staticmethod
    async def _relations(db, enabled_only: bool = True) -> List[InstanceTopology]:
        stmt = select(InstanceTopology)
        if enabled_only:
            stmt = stmt.where(InstanceTopology.enabled.is_(True))
        return list((await db.execute(stmt)).scalars().all())

    @staticmethod
    async def _relation_map(db) -> Dict[int, InstanceTopology]:
        """instance_id → 关系（父指针）"""
        return {r.instance_id: r for r in await TopologyService._relations(db)}

    @staticmethod
    async def get_relation(db, instance_id: int) -> Optional[InstanceTopology]:
        stmt = select(InstanceTopology).where(
            InstanceTopology.instance_id == instance_id,
            InstanceTopology.enabled.is_(True),
        )
        return (await db.execute(stmt)).scalars().first()

    @staticmethod
    async def get_root(db, instance_id: int) -> int:
        """沿 parent 链一直向上，返回根（无父则返回自身）"""
        rel_map = await TopologyService._relation_map(db)
        cur, seen = instance_id, {instance_id}
        for _ in range(MAX_DEPTH):
            rel = rel_map.get(cur)
            if not rel or rel.parent_instance_id in seen:
                return cur
            cur = rel.parent_instance_id
            seen.add(cur)
        return cur

    @staticmethod
    async def get_parent_chain(db, instance_id: int) -> List[int]:
        """由近到远的祖先列表（不含自身）"""
        rel_map = await TopologyService._relation_map(db)
        out: List[int] = []
        cur, seen = instance_id, {instance_id}
        for _ in range(MAX_DEPTH):
            rel = rel_map.get(cur)
            if not rel or rel.parent_instance_id in seen:
                break
            cur = rel.parent_instance_id
            seen.add(cur)
            out.append(cur)
        return out

    @staticmethod
    async def get_subtree(db, instance_id: int, include_self: bool = False) -> List[int]:
        """后代列表（BFS，逐层展开）"""
        children: Dict[int, List[int]] = {}
        for r in await TopologyService._relations(db):
            children.setdefault(r.parent_instance_id, []).append(r.instance_id)

        out: List[int] = []
        visited: Set[int] = {instance_id}
        queue = list(children.get(instance_id, []))
        while queue:
            cur = queue.pop(0)
            if cur in visited:
                continue
            visited.add(cur)
            out.append(cur)
            queue.extend(children.get(cur, []))
        if include_self:
            out.insert(0, instance_id)
        return out

    @staticmethod
    async def get_cluster_members(db, instance_id: int) -> List[int]:
        """同父兄弟（同一主库下的其它从库 / 同一集群的其它成员），不含自身"""
        rel = await TopologyService.get_relation(db, instance_id)
        if not rel:
            return []
        stmt = select(InstanceTopology.instance_id).where(
            InstanceTopology.parent_instance_id == rel.parent_instance_id,
            InstanceTopology.enabled.is_(True),
            InstanceTopology.instance_id != instance_id,
        )
        return sorted(int(x) for x in (await db.execute(stmt)).scalars().all())

    @staticmethod
    async def get_affected_scope(db, instance_id: int) -> Dict[str, Any]:
        """爆炸半径：该实例故障会波及谁 / 它被谁拖累 / 同集群兄弟"""
        rel_map = await TopologyService._relation_map(db)
        rel = rel_map.get(instance_id)

        downstream = await TopologyService.get_subtree(db, instance_id)
        upstream = await TopologyService.get_parent_chain(db, instance_id)
        siblings = await TopologyService.get_cluster_members(db, instance_id)

        names = await TopologyService._name_map(db, set(downstream + upstream + siblings + [instance_id]))
        return {
            "instance_id": instance_id,
            "relation_type": rel.relation_type if rel else None,
            "relation_label": RELATION_LABELS.get(rel.relation_type) if rel else None,
            "parent_instance_id": rel.parent_instance_id if rel else None,
            "downstream": [{"instance_id": i, "name": names.get(i, f"#{i}")} for i in downstream],
            "upstream": [{"instance_id": i, "name": names.get(i, f"#{i}")} for i in upstream],
            "siblings": [{"instance_id": i, "name": names.get(i, f"#{i}")} for i in siblings],
            "blast_radius": len(downstream),
        }

    @staticmethod
    async def _name_map(db, ids: Set[int]) -> Dict[int, str]:
        if not ids:
            return {}
        stmt = select(DbInstance.id, DbInstance.name).where(DbInstance.id.in_(list(ids)))
        return {int(i): n for i, n in (await db.execute(stmt)).all()}

    # ── 森林视图 ────────────────────────────────────────────────

    @classmethod
    async def forest(cls, db, accessible_ids: Optional[Sequence[int]] = None) -> Dict[str, Any]:
        """
        返回拓扑森林，供前端按组展示。

        accessible_ids 为 None 表示不过滤（admin）；否则只保留可访问实例，
        并把「父不可见」的节点提升为根，避免普通用户看到孤立缩进。
        """
        inst_rows = list((await db.execute(select(DbInstance))).scalars().all())
        allowed = None if accessible_ids is None else {int(x) for x in accessible_ids}
        nodes = {
            int(i.id): {"instance_id": int(i.id), "name": i.name, "db_type": i.db_type,
                        "host": i.host, "port": i.port}
            for i in inst_rows
            if allowed is None or int(i.id) in allowed
        }

        rels = await cls._relations(db)
        children: Dict[int, List[int]] = {}
        rel_type: Dict[int, str] = {}
        app_name: Dict[int, Optional[str]] = {}
        for r in rels:
            if r.instance_id in nodes and r.parent_instance_id in nodes:
                children.setdefault(int(r.parent_instance_id), []).append(int(r.instance_id))
                rel_type[int(r.instance_id)] = r.relation_type
                app_name[int(r.instance_id)] = r.app_name

        # 根 = 在 nodes 中且没有可见父节点
        child_ids = {c for lst in children.values() for c in lst}
        roots = [iid for iid in nodes if iid not in child_ids]

        def build(iid: int, depth: int) -> Dict[str, Any]:
            node = dict(nodes[iid])
            node["relation_type"] = rel_type.get(iid)
            node["relation_label"] = RELATION_LABELS.get(rel_type.get(iid) or "")
            node["app_name"] = app_name.get(iid)
            node["depth"] = depth
            node["children"] = [build(c, depth + 1) for c in sorted(children.get(iid, []))]
            return node

        groups = [build(iid, 0) for iid in sorted(roots)]
        grouped = sum(1 for g in groups if g["children"])
        return {
            "groups": groups,
            "total_instances": len(nodes),
            "groups_with_children": grouped,
            "relations": len([r for r in rels if r.instance_id in nodes]),
        }

    # ── 写入 ────────────────────────────────────────────────────

    @staticmethod
    def validate_relation_type(relation_type: str) -> str:
        if relation_type not in RELATION_TYPES:
            raise TopologyError(f"不支持的关系类型: {relation_type}，可选 {list(RELATION_TYPES)}")
        return relation_type

    @classmethod
    async def _assert_no_cycle(cls, db, instance_id: int, parent_instance_id: int) -> None:
        """
        写入前的成环校验：从新父节点向上走，若遇到自己则成环。

        只看 enabled 关系——停用的旧关系不参与树结构，不会造成环路。
        """
        if instance_id == parent_instance_id:
            raise TopologyError("实例不能作为自己的父节点")
        rel_map = await cls._relation_map(db)
        cur, seen = parent_instance_id, {parent_instance_id}
        for _ in range(MAX_DEPTH):
            if cur == instance_id:
                raise TopologyError("关系成环：目标父节点是当前实例的后代")
            rel = rel_map.get(cur)
            if not rel or rel.parent_instance_id in seen:
                return
            cur = rel.parent_instance_id
            seen.add(cur)
        raise TopologyError(f"父子链超过 {MAX_DEPTH} 层，疑似数据异常，已拒绝写入")

    @classmethod
    async def upsert_relation(
        cls,
        db,
        instance_id: int,
        parent_instance_id: int,
        relation_type: str = "replica_of",
        app_name: Optional[str] = None,
        note: Optional[str] = None,
        enabled: bool = True,
        user_id: Optional[int] = None,
    ) -> InstanceTopology:
        cls.validate_relation_type(relation_type)
        if instance_id == parent_instance_id:
            raise TopologyError("实例不能作为自己的父节点")

        for iid in (instance_id, parent_instance_id):
            if await db.get(DbInstance, iid) is None:
                raise TopologyError(f"实例 {iid} 不存在")

        if enabled:
            await cls._assert_no_cycle(db, instance_id, parent_instance_id)

        row = await TopologyService.get_relation(db, instance_id)
        if row is None:
            # get_relation 只取 enabled，这里再按 instance_id 全量兜底一次
            stmt = select(InstanceTopology).where(InstanceTopology.instance_id == instance_id)
            row = (await db.execute(stmt)).scalars().first()

        if row is None:
            row = InstanceTopology(
                instance_id=instance_id,
                parent_instance_id=parent_instance_id,
                relation_type=relation_type,
                app_name=app_name,
                note=note,
                enabled=enabled,
                created_by=user_id,
            )
            db.add(row)
        else:
            row.parent_instance_id = parent_instance_id
            row.relation_type = relation_type
            row.app_name = app_name
            row.note = note
            row.enabled = enabled
        await db.flush()
        return row

    @staticmethod
    async def delete_relation(db, instance_id: int) -> bool:
        stmt = select(InstanceTopology).where(InstanceTopology.instance_id == instance_id)
        row = (await db.execute(stmt)).scalars().first()
        if not row:
            return False
        await db.delete(row)
        await db.flush()
        return True

    # ── 序列化 ──────────────────────────────────────────────────

    @staticmethod
    def to_dict(row: InstanceTopology) -> Dict[str, Any]:
        return {
            "id": row.id,
            "instance_id": row.instance_id,
            "parent_instance_id": row.parent_instance_id,
            "relation_type": row.relation_type,
            "relation_label": RELATION_LABELS.get(row.relation_type, row.relation_type),
            "app_name": row.app_name,
            "note": row.note,
            "enabled": bool(row.enabled),
            "updated_at": row.updated_at.strftime("%Y-%m-%d %H:%M:%S") if row.updated_at else None,
        }
