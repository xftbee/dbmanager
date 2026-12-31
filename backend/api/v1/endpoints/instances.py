import logging
import time
from fastapi import APIRouter, Depends, HTTPException, status, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List
from db.database import get_db
from schemas.instance import (
    InstanceCreate, InstanceUpdate, InstanceResponse, 
    InstanceDetailResponse, InstanceTestResult, InstanceWithDatabases,
    DatabaseResponse
)
from services.instance_service import InstanceService
from services.db_executor import (
    MySQLExecutor, PostgreSQLExecutor, MongoDBExecutor, RedisExecutor,
    TiDBExecutor, OceanBaseExecutor, OpenGaussExecutor,
    ClickHouseExecutor, StarRocksExecutor, DorisExecutor, GreenplumExecutor, DM8Executor,
    OracleExecutor
)
from core.security import get_current_user
from core.net_guard import (
    HostNotAllowed, validate_db_host, describe_connection_error,
)
from models.user import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/instances", tags=["实例管理"])


def get_executor(db_type: str):
    executors = {
        "mysql": MySQLExecutor,
        "postgresql": PostgreSQLExecutor,
        "mongodb": MongoDBExecutor,
        "redis": RedisExecutor,
        "tidb": TiDBExecutor,
        "oceanbase": OceanBaseExecutor,
        "opengauss": OpenGaussExecutor,
        "clickhouse": ClickHouseExecutor,
        "starrocks": StarRocksExecutor,
        "doris": DorisExecutor,
        "greenplum": GreenplumExecutor,
        "dm8": DM8Executor,
        "oracle": OracleExecutor,
    }
    return executors.get(db_type.lower())


@router.get("", response_model=List[InstanceResponse])
async def list_instances(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    return await InstanceService.get_instances(db, current_user.id, current_user.role)


@router.post("", response_model=InstanceResponse, status_code=status.HTTP_201_CREATED)
async def create_instance(
    body: InstanceCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    if current_user.role == "readonly":
        raise HTTPException(status_code=403, detail="只读账号不能创建实例")
    try:
        await validate_db_host(body.host, current_user.role)
    except HostNotAllowed as e:
        raise HTTPException(status_code=400, detail=str(e))
    try:
        return await InstanceService.create_instance(db, body, current_user.id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/with-databases", response_model=List[InstanceWithDatabases])
async def get_instances_with_databases(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """获取当前用户可见实例及其数据库（管理员看全部，其余仅本人创建/已授权）"""
    return await InstanceService.get_instances_with_databases(
        db, current_user.id, current_user.role)


@router.get("/health")
async def get_instances_health(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    批量健康分（基于 VictoriaMetrics 最新采集值，不直连目标库）
    返回 {instance_id: {score, level, available, dimensions}}
    """
    from services.health_score import compute_health_batch

    instances = await InstanceService.get_instances(db, current_user.id, current_user.role)
    try:
        health = await compute_health_batch(instances)
    except Exception as e:
        import logging
        logging.warning(f"批量健康分计算失败: {e}")
        health = {}
    return {"items": health}


@router.get("/{instance_id}/health")
async def get_instance_health(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """单实例健康分详情（含 5 维扣分原因）"""
    from services.health_score import compute_health

    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")
    if current_user.role != "admin":
        from services.permission_service import PermissionService
        if not await PermissionService.check_instance_access(db, current_user.id, instance_id):
            raise HTTPException(status_code=403, detail="您没有权限查看此实例")

    from services.vm_client import VMClient, VMClientError

    try:
        return await compute_health(instance_id, instance.name or "", instance.db_type)
    except VMClientError:
        raise HTTPException(status_code=503, detail="指标采集服务（VictoriaMetrics）不可用")


def _check_instance_ownership(instance, current_user: User):
    """
    P0 修复：IDOR 所有权校验
    - admin 可操作所有实例
    - 普通用户只能操作自己创建的实例
    """
    if current_user.role == "admin":
        return
    if instance.created_by != current_user.id:
        raise HTTPException(status_code=403, detail="您没有权限操作此实例")


@router.get("/{instance_id}", response_model=InstanceResponse)
async def get_instance(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")
    _check_instance_ownership(instance, current_user)
    return instance


@router.put("/{instance_id}", response_model=InstanceResponse)
async def update_instance(
    instance_id: int,
    body: InstanceUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")
    _check_instance_ownership(instance, current_user)
    if current_user.role == "readonly":
        raise HTTPException(status_code=403, detail="只读账号不能修改实例")
    if body.host:
        try:
            await validate_db_host(body.host, current_user.role)
        except HostNotAllowed as e:
            raise HTTPException(status_code=400, detail=str(e))
    # 变更前快照，用于 diff（密码不参与比较，也不进时间轴）
    # env 必须在观测字段里：把 prod 改成 dev 等于把该实例的审批门槛从 3 级降到 1 级，
    # 是治理里最典型的「降级绕过」路径，不留痕就查不出来是谁改的。
    _WATCH_FIELDS = ("name", "db_type", "host", "port", "database", "username",
                     "group_name", "limit", "description", "env")
    before = {f: getattr(instance, f, None) for f in _WATCH_FIELDS}

    try:
        updated = await InstanceService.update_instance(db, instance_id, body)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    # 必须先提交：change_events 有指向 db_instances 的外键，埋点用独立 session 写入时
    # 会对该实例行加共享锁，若本事务仍持有排他锁就会等锁直到超时
    await db.commit()

    # 参数变更写入统一变更时间轴（失败不影响主流程）
    from services.change_service import ChangeService
    after = {f: getattr(updated, f, None) for f in _WATCH_FIELDS}
    diff = {f: {"before": before[f], "after": after[f]} for f in _WATCH_FIELDS if before[f] != after[f]}
    if diff:
        await ChangeService.record_change(
            source="config",
            title=f"实例「{after.get('name') or instance_id}」参数变更：" + "、".join(diff.keys()),
            instance_id=instance_id,
            instance_name=after.get("name"),
            detail={"changes": diff},
            trace_id=f"instance#{instance_id}",
            operator_id=current_user.id,
            operator_name=current_user.username,
        )
    return updated


@router.delete("/{instance_id}")
async def delete_instance(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")
    _check_instance_ownership(instance, current_user)
    if current_user.role == "readonly":
        raise HTTPException(status_code=403, detail="只读账号不能删除实例")
    await InstanceService.delete_instance(db, instance_id)
    return {"message": "删除成功"}


@router.post("/{instance_id}/test", response_model=InstanceTestResult)
async def test_instance(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """测试已有实例连接"""
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")
    _check_instance_ownership(instance, current_user)
    if current_user.role == "readonly":
        raise HTTPException(status_code=403, detail="只读账号不能发起连接测试")
    try:
        await validate_db_host(instance.host, current_user.role)
    except HostNotAllowed as e:
        return InstanceTestResult(success=False, message=str(e))

    password = InstanceService.get_decrypted_password(instance)
    Executor = get_executor(instance.db_type)
    
    start = time.time()
    try:
        if instance.db_type in ("mysql", "tidb", "oceanbase", "starrocks", "doris"):
            await Executor.execute_query(instance, password, instance.database, "SELECT 1", 1)
        elif instance.db_type in ("postgresql", "opengauss", "greenplum"):
            await Executor.execute_query(instance, password, instance.database or "postgres", "SELECT 1", 1)
        elif instance.db_type == "clickhouse":
            await Executor.execute_query(instance, password, instance.database or "default", "SELECT 1", 1)
        elif instance.db_type == "dm8":
            await Executor.execute_query(instance, password, instance.database, "SELECT 1 FROM DUAL", 1)
        elif instance.db_type == "mongodb":
            await Executor.execute_query(instance, password, "admin", "{\"ping\": 1}", 1)
        elif instance.db_type == "redis":
            await Executor.execute_command(instance, password, "PING")
        
        latency = (time.time() - start) * 1000
        return InstanceTestResult(success=True, message="连接成功", latency_ms=latency)
    except Exception as e:
        logger.warning("实例连接测试失败 id=%s: %s", instance_id, e)
        return InstanceTestResult(success=False, message=describe_connection_error(e))


@router.post("/test-new", response_model=InstanceTestResult)
async def test_new_instance(
    body: InstanceCreate,
    current_user: User = Depends(get_current_user)
):
    """测试新实例连接（只读账号禁用，主机按角色做 SSRF 校验）"""
    if current_user.role == "readonly":
        raise HTTPException(status_code=403, detail="只读账号不能发起连接测试")
    try:
        await validate_db_host(body.host, current_user.role)
    except HostNotAllowed as e:
        return InstanceTestResult(success=False, message=str(e))
    Executor = get_executor(body.db_type)
    if not Executor:
        return InstanceTestResult(success=False, message="不支持的数据库类型")
    
    start = time.time()
    try:
        if body.db_type in ("mysql", "tidb", "oceanbase", "starrocks", "doris"):
            from models.instance import DbInstance
            temp_instance = DbInstance(
                host=body.host, port=body.port, db_type=body.db_type,
                database=body.database, username=body.username
            )
            await Executor.execute_query(temp_instance, body.password, body.database, "SELECT 1", 1)
        elif body.db_type in ("postgresql", "opengauss", "greenplum"):
            from models.instance import DbInstance
            temp_instance = DbInstance(
                host=body.host, port=body.port, db_type=body.db_type,
                database=body.database or "postgres", username=body.username
            )
            await Executor.execute_query(temp_instance, body.password, body.database or "postgres", "SELECT 1", 1)
        elif body.db_type == "clickhouse":
            from models.instance import DbInstance
            temp_instance = DbInstance(
                host=body.host, port=body.port, db_type=body.db_type,
                database=body.database or "default", username=body.username
            )
            await Executor.execute_query(temp_instance, body.password, body.database or "default", "SELECT 1", 1)
        elif body.db_type == "dm8":
            from models.instance import DbInstance
            temp_instance = DbInstance(
                host=body.host, port=body.port, db_type=body.db_type,
                database=body.database, username=body.username
            )
            await Executor.execute_query(temp_instance, body.password, body.database, "SELECT 1 FROM DUAL", 1)
        elif body.db_type == "mongodb":
            from models.instance import DbInstance
            temp_instance = DbInstance(host=body.host, port=body.port, db_type=body.db_type)
            await Executor.execute_query(temp_instance, body.password, "admin", "{\"ping\": 1}", 1)
        elif body.db_type == "redis":
            from models.instance import DbInstance
            temp_instance = DbInstance(host=body.host, port=body.port, db_type=body.db_type)
            await Executor.execute_command(temp_instance, body.password, "PING")
        
        latency = (time.time() - start) * 1000
        return InstanceTestResult(success=True, message="连接成功", latency_ms=latency)
    except Exception as e:
        logger.warning("新实例连接测试失败 host=%s db_type=%s: %s", body.host, body.db_type, e)
        return InstanceTestResult(success=False, message=describe_connection_error(e))


@router.post("/{instance_id}/load-metadata")
async def load_instance_metadata(
    instance_id: int,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """加载实例元数据（数据库列表）"""
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")
    if current_user.role != "admin" and instance.created_by != current_user.id:
        from services.permission_service import PermissionService
        if not await PermissionService.check_instance_access(db, current_user.id, instance_id):
            raise HTTPException(status_code=403, detail="您没有权限查看此实例")
    result = await InstanceService.load_metadata(db, instance_id)
    
    if result.get("success"):
        # 保存数据库列表
        databases = result.get("databases", [])
        await InstanceService.save_instance_databases(
            db, instance_id, 
            [{"name": name, "charset": "utf8mb4"} for name in databases]
        )
        await db.commit()
    
    return result


@router.get("/{instance_id}/databases", response_model=List[DatabaseResponse])
async def get_instance_databases(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """获取实例的数据库列表（需实例归属或已授权）"""
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")
    if current_user.role != "admin" and instance.created_by != current_user.id:
        from services.permission_service import PermissionService
        if not await PermissionService.check_instance_access(db, current_user.id, instance_id):
            raise HTTPException(status_code=403, detail="您没有权限查看此实例")
    return await InstanceService.get_instance_databases(db, instance_id)
