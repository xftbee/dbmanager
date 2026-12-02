"""表空间快照的「按库 + 按表」汇总。

为什么单独做一层
----------------
`tablespace_snapshots` 的粒度是「实例 × 库 × 表 × 日」，一次采集就落几百行。
运维要看的却是「哪张表占了多大、哪个库最重」，同一个库表在多个实例（主从、
镜像环境）里各有一份快照，逐实例看等于把同一张表数了两遍。

所以这里把「每个实例的最新一条」先拍平，再按 (库, 表) 合并成一行，并把
**涉及几个实例**一起带出来 —— 合并必然带来重复计入的问题，藏起来比暴露
更危险，`instance_count` 就是让人一眼看出这行是不是多实例相加。
"""
import logging
from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.tablespace import TablespaceSnapshot

logger = logging.getLogger(__name__)


def _int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def aggregate(rows: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """把「每实例最新快照」按 (库, 表) 合并。

    入参每行至少含：instance_id / schema_name / table_name / total_bytes，
    其余字段缺失按 0 —— 不猜、不补。
    输出保持可解释性：总量是**相加**的，因此同一份数据的镜像实例会被计入两次，
    `instance_count` 和 `duplicate_tables` 就是给这件事留的注脚。
    """
    buckets: Dict[tuple, Dict[str, Any]] = {}

    for r in rows:
        schema = str(r.get("schema_name") or "").strip()
        table = str(r.get("table_name") or "").strip()
        if not schema or not table:
            continue
        key = (schema, table)
        b = buckets.get(key)
        if b is None:
            b = buckets[key] = {
                "schema": schema,
                "table": table,
                "data_bytes": 0,
                "index_bytes": 0,
                "total_bytes": 0,
                "data_free_bytes": 0,
                "row_count": 0,
                "instance_ids": [],
                "db_types": [],
                "last_captured_on": None,
            }
        b["data_bytes"] += _int(r.get("data_bytes"))
        b["index_bytes"] += _int(r.get("index_bytes"))
        total = _int(r.get("total_bytes"))
        if total == 0:
            # 只有 total 缺失时才回退到 data+index：total 存在但为 0 是真的空表
            total = _int(r.get("data_bytes")) + _int(r.get("index_bytes"))
        b["total_bytes"] += total
        b["data_free_bytes"] += _int(r.get("data_free_bytes"))
        b["row_count"] += _int(r.get("row_count"))

        iid = r.get("instance_id")
        if iid is not None and iid not in b["instance_ids"]:
            b["instance_ids"].append(iid)
        db_type = r.get("db_type")
        if db_type and db_type not in b["db_types"]:
            b["db_types"].append(db_type)
        day = r.get("captured_on")
        if day is not None:
            day_s = day.isoformat() if hasattr(day, "isoformat") else str(day)
            if b["last_captured_on"] is None or day_s > b["last_captured_on"]:
                b["last_captured_on"] = day_s

    items: List[Dict[str, Any]] = []
    for b in buckets.values():
        total = b["total_bytes"]
        b["instance_count"] = len(b["instance_ids"])
        # 碎片率分母用 total：碎片空间本身就包含在 total 里
        b["fragmentation_rate"] = round(b["data_free_bytes"] / total * 100, 2) if total else 0.0
        b["instance_ids"] = sorted(b["instance_ids"])
        b["db_type"] = b["db_types"][0] if len(b["db_types"]) == 1 else (
            "/".join(b["db_types"]) if b["db_types"] else None
        )
        # db_types 是算 db_type 的中间量，不必回给前端（同名字段两个，读的人会选错）
        b.pop("db_types", None)
        items.append(b)

    items.sort(key=lambda x: (x["schema"], -x["total_bytes"], x["table"]))

    grand_total = sum(i["total_bytes"] for i in items) or 0
    for i in items:
        # 占比给一位小数即可：这里看的是「谁占大头」，不是分账
        i["share_pct"] = round(i["total_bytes"] / grand_total * 100, 1) if grand_total else 0.0

    schema_map: Dict[str, Dict[str, Any]] = {}
    for i in items:
        s = schema_map.setdefault(i["schema"], {
            "schema": i["schema"],
            "tables": 0,
            "data_bytes": 0,
            "index_bytes": 0,
            "total_bytes": 0,
            "data_free_bytes": 0,
            "row_count": 0,
            "instance_ids": [],
            "last_captured_on": None,
        })
        s["tables"] += 1
        s["data_bytes"] += i["data_bytes"]
        s["index_bytes"] += i["index_bytes"]
        s["total_bytes"] += i["total_bytes"]
        s["data_free_bytes"] += i["data_free_bytes"]
        s["row_count"] += i["row_count"]
        for iid in i["instance_ids"]:
            if iid not in s["instance_ids"]:
                s["instance_ids"].append(iid)
        if i["last_captured_on"] and (s["last_captured_on"] is None or i["last_captured_on"] > s["last_captured_on"]):
            s["last_captured_on"] = i["last_captured_on"]

    schemas = sorted(schema_map.values(), key=lambda x: -x["total_bytes"])
    for s in schemas:
        s["instance_count"] = len(s["instance_ids"])
        s["instance_ids"] = sorted(s["instance_ids"])
        s["share_pct"] = round(s["total_bytes"] / grand_total * 100, 1) if grand_total else 0.0
        s["fragmentation_rate"] = (
            round(s["data_free_bytes"] / s["total_bytes"] * 100, 2) if s["total_bytes"] else 0.0
        )

    all_instances = sorted({iid for i in items for iid in i["instance_ids"]})
    dup = [i for i in items if i["instance_count"] > 1]

    return {
        "items": items,
        "schemas": schemas,
        "totals": {
            "tables": len(items),
            "schemas": len(schemas),
            "instances": len(all_instances),
            "instance_ids": all_instances,
            "data_bytes": sum(i["data_bytes"] for i in items),
            "index_bytes": sum(i["index_bytes"] for i in items),
            "total_bytes": grand_total,
            "data_free_bytes": sum(i["data_free_bytes"] for i in items),
            "row_count": sum(i["row_count"] for i in items),
            "fragmentation_rate": (
                round(sum(i["data_free_bytes"] for i in items) / grand_total * 100, 2)
                if grand_total else 0.0
            ),
        },
        "duplicate_tables": len(dup),
        "note": (
            "按 (库, 表) 合并：同一张表在多个实例上的快照会相加，"
            f"当前有 {len(dup)} 张表出现在多个实例上（镜像/主从环境会重复计入），"
            "看规模可以，看精确值请按实例核对。"
        ),
    }


async def load_latest(
    db: AsyncSession,
    instance_ids: Optional[Sequence[int]] = None,
    schema: Optional[str] = None,
    as_of: Optional[date] = None,
) -> List[Dict[str, Any]]:
    """取每个 (实例, 库, 表) 的最新一条快照。

    用窗口函数 `row_number()` 取最新而不是 `captured_on = max(...)` 子查询：
    有的实例今天采了、有的昨天采了，按全局最大日期过滤会把后者整批丢掉，
    汇总里凭空少掉一个实例，而且看起来只是「表变少了」。
    """
    rn = func.row_number().over(
        partition_by=(
            TablespaceSnapshot.instance_id,
            TablespaceSnapshot.schema_name,
            TablespaceSnapshot.table_name,
        ),
        order_by=TablespaceSnapshot.captured_on.desc(),
    ).label("rn")

    inner = select(
        TablespaceSnapshot.instance_id.label("instance_id"),
        TablespaceSnapshot.db_type.label("db_type"),
        TablespaceSnapshot.schema_name.label("schema_name"),
        TablespaceSnapshot.table_name.label("table_name"),
        TablespaceSnapshot.data_bytes.label("data_bytes"),
        TablespaceSnapshot.index_bytes.label("index_bytes"),
        TablespaceSnapshot.total_bytes.label("total_bytes"),
        TablespaceSnapshot.data_free_bytes.label("data_free_bytes"),
        TablespaceSnapshot.row_count.label("row_count"),
        TablespaceSnapshot.captured_on.label("captured_on"),
        rn,
    ).where(TablespaceSnapshot.captured_on.isnot(None))

    if instance_ids:
        inner = inner.where(TablespaceSnapshot.instance_id.in_(list(instance_ids)))
    if schema:
        inner = inner.where(TablespaceSnapshot.schema_name == schema)
    if as_of:
        inner = inner.where(TablespaceSnapshot.captured_on <= as_of)

    sub = inner.subquery()
    stmt = select(sub).where(sub.c.rn == 1)
    rows = (await db.execute(stmt)).mappings().all()
    return [dict(r) for r in rows]
