import logging
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.v1.endpoints.instances import get_db, get_current_user
from models.instance import DbInstance
from models.user import User
from services import tablespace_summary as summary_svc
from services import tablespace_trend as trend_svc
from services.instance_service import InstanceService
from services.permission_service import PermissionService
from services.tablespace_service import TablespaceService


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/tablespace", tags=["Tablespace"])


async def _guard(db: AsyncSession, user: User, instance_id: int, database: Optional[str]):
    """P0 修复：表空间分析属于实例数据，必须校验实例/库权限"""
    if user.role == "admin":
        return
    if not database:
        # 不指定库会返回实例下全部库的统计，非管理员必须收敛到单个库
        raise HTTPException(status_code=403, detail="请指定 database 参数（普通用户不支持跨库汇总）")
    if not await PermissionService.check_user_access(db, user.id, instance_id, database):
        raise HTTPException(status_code=403, detail="无权限访问该数据库")


@router.get("/analyze")
async def analyze_tablespace(
    instance_id: int,
    database: Optional[str] = None,
    top_n: int = 20,
    capture: bool = Query(True, description="是否把本次结果记为当日快照（增长预测需要）"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """表空间分析：表大小 / 碎片率 / 索引大小

    分析本身是「读」，但同时是一次**测量**：顺手记一条当日快照。
    快照写入失败只记日志，不能让一次分析失败 —— 用户要的是数字，
    历史缺一天也不影响他看到当前占用。
    """
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    await _guard(db, current_user, instance_id, database)

    password = InstanceService.get_decrypted_password(instance)
    result = await TablespaceService.get_tablespace(
        instance, password, database, max(top_n, 100),
    )

    if capture:
        try:
            rows = trend_svc._rows_from_tablespace(result)
            if rows:
                await trend_svc.record_snapshot(
                    db, instance_id, getattr(instance, "db_type", None), rows,
                )
        except Exception as e:  # noqa: BLE001
            logger.warning("表空间快照写入失败（不影响分析结果）: %s", e)

    # 返回的 top_n 与请求一致：快照多采一些是为了趋势，展示仍按用户要的条数
    result["tables"] = (result.get("tables") or [])[:top_n]
    return result


@router.get("/table-analyze")
async def analyze_single_table(
    instance_id: int,
    database: str,
    table: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """分析单个表的碎片情况"""
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    await _guard(db, current_user, instance_id, database)

    password = InstanceService.get_decrypted_password(instance)
    return await TablespaceService.analyze_table(instance, password, database, table)


# ── 增长趋势与写满预测 ────────────────────────────────────────────


@router.post("/snapshot")
async def capture_snapshot(
    instance_id: int,
    database: Optional[str] = None,
    top_n: int = Query(500, ge=10, le=2000, description="采多少张表（按总大小降序）"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """立即采集一次表空间快照。

    与 `/analyze` 的区别：这个接口存在的意义就是采集历史，所以默认采 500 张表，
    而分析页只需要 Top 20。给运维一个「换库前先打一针」的入口。
    """
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    await _guard(db, current_user, instance_id, database)

    password = InstanceService.get_decrypted_password(instance)
    result = await TablespaceService.get_tablespace(instance, password, database, top_n)
    rows = trend_svc._rows_from_tablespace(result)
    if not rows:
        return {
            "saved": 0,
            "captured_on": None,
            "note": "未取到任何表（该库类型暂不支持表空间统计，或库为空）",
        }

    stats = await trend_svc.record_snapshot(
        db, instance_id, getattr(instance, "db_type", None), rows,
    )
    await db.commit()
    pruned = 0
    try:
        pruned = await trend_svc.prune(db)
        await db.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning("快照裁剪失败（不影响本次采集）: %s", e)

    stats["pruned"] = pruned
    stats["note"] = "同日重复采集会覆盖当天记录，日序列保持一天一个点"
    return stats


@router.get("/summary")
async def tablespace_summary(
    database: Optional[str] = Query(None, description="只看某个库；不传=全部库"),
    as_of: Optional[date] = Query(None, description="按某天及之前的最新快照汇总，不传=各实例各自最新"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """把快照按「库 + 表」合并成一张表（跨实例、每表一行）。

    与 `/analyze` 的口径差别：`/analyze` 是**此刻**去目标库现查，按实例隔离；
    这里是**历史快照**的合并视图，用来回答「整个平台哪张表多大、哪个库最重」。
    同一张表在多个实例上都有快照时会相加，并标出 `instance_count` ——
    镜像环境重复计入是合并口径的必然结果，标出来比藏起来好。
    """
    if current_user.role == "admin":
        instance_ids: Optional[list] = None
    else:
        # 跨实例汇总等于跨实例读数据，普通用户必须先收敛到一个库，
        # 且只能看到自己有权限的实例，否则汇总行本身就是一次越权泄露。
        if not database:
            raise HTTPException(status_code=403, detail="请指定 database 参数（普通用户不支持跨库汇总）")
        instance_ids = await PermissionService.get_accessible_instance_ids(db, current_user.id)
        if not instance_ids:
            raise HTTPException(status_code=403, detail="没有任何实例权限，无法汇总")

    rows = await summary_svc.load_latest(db, instance_ids, database, as_of)
    data = summary_svc.aggregate(rows)

    # 实例名给前端做 tooltip：只给 id 的话，看到「3 个实例」也不知道是哪三个
    names = {}
    if data["totals"]["instance_ids"]:
        res = await db.execute(
            select(DbInstance.id, DbInstance.name, DbInstance.db_type).where(
                DbInstance.id.in_(data["totals"]["instance_ids"])
            )
        )
        names = {r[0]: {"name": r[1], "db_type": r[2]} for r in res.all()}

    data["instances"] = names
    data["database"] = database
    data["as_of"] = as_of.isoformat() if as_of else None
    data["captured_through"] = max(
        (i["last_captured_on"] for i in data["items"] if i["last_captured_on"]),
        default=None,
    )
    return data


@router.get("/trend")
async def tablespace_trend(
    instance_id: int,
    database: Optional[str] = None,
    days: int = Query(30, ge=7, le=180, description="回看天数"),
    top_n: int = Query(20, ge=1, le=200, description="返回条数（按增速降序）"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """按历史快照算日增速与写满时间。

    `days_to_full` 的分母是**实例磁盘余量**（从指标取），不是「表的配额」——
    表没有上限这个概念，写满的是盘。取不到余量时只报增速，天数留空并写明原因。
    """
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    await _guard(db, current_user, instance_id, database)

    rows = await trend_svc.load_history(
        db, instance_id, schema=database, days=days,
    )
    grouped = trend_svc.build_series(rows)
    free_bytes, free_source = await trend_svc.resolve_free_bytes(instance_id)

    items = []
    for (schema, table), points in grouped.items():
        f = trend_svc.forecast(points, free_bytes)
        items.append({"schema": schema, "table": table, **f})

    # 有预测的排前面：增速未知（样本不足）的放到后面，但都返回 ——
    # 只返回有结论的那几张表，会让人以为「只有这些表在长」
    items.sort(
        key=lambda x: (
            x["days_to_full"] is None,
            x["days_to_full"] if x["days_to_full"] is not None else 0,
            -(x["growth_bytes_per_day"] or 0),
            -x["current_bytes"],
        )
    )

    summary = {
        "tables": len(items),
        "critical": sum(1 for i in items if i["level"] == "critical"),
        "warning": sum(1 for i in items if i["level"] == "warning"),
        "notice": sum(1 for i in items if i["level"] == "notice"),
        "unknown": sum(1 for i in items if i["level"] == "unknown"),
    }

    return {
        "instance_id": instance_id,
        "days": days,
        "free_bytes": free_bytes,
        "free_source": free_source,
        "summary": summary,
        "items": items[:top_n],
        "items_total": len(items),
        "policy": {
            "min_samples": trend_svc.MIN_SAMPLES,
            "min_span_days": trend_svc.MIN_SPAN_DAYS,
            "keep_days": trend_svc.KEEP_DAYS,
            "note": "采样缺失不插值、样本不足不预测、分母不明不给天数",
        },
    }


@router.get("/history")
async def tablespace_history(
    instance_id: int,
    database: str,
    table: str,
    days: int = Query(90, ge=7, le=180),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """单表历史曲线（给折线图用）。只返回真实采样点，不补点。"""
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    await _guard(db, current_user, instance_id, database)

    rows = await trend_svc.load_history(
        db, instance_id, schema=database, table=table, days=days,
    )
    grouped = trend_svc.build_series(rows)
    points = grouped.get((database, table), [])
    return {
        "schema": database,
        "table": table,
        "samples": len(points),
        "items": [
            {
                "day": p.day.isoformat(),
                "total_bytes": p.total_bytes,
                "data_bytes": p.data_bytes,
                "index_bytes": p.index_bytes,
                "row_count": p.row_count,
                "data_free_bytes": p.data_free_bytes,
            }
            for p in points
        ],
    }
