import time
from fastapi import APIRouter, Depends, HTTPException, status, Request
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List
from db.database import get_db
from schemas.connection import ConnectionCreate, ConnectionUpdate, ConnectionResponse, ConnectionTestResult
from services.connection_service import ConnectionService
from services.db_executor import (
    MySQLExecutor, PostgreSQLExecutor, MongoDBExecutor, RedisExecutor,
    TiDBExecutor, OceanBaseExecutor, OpenGaussExecutor,
    ClickHouseExecutor, StarRocksExecutor, DorisExecutor, GreenplumExecutor, DM8Executor,
    OracleExecutor
)
from core.security import get_current_user
from core.sql_safety import validate_identifier, SqlSafetyError
from core.net_guard import (
    HostNotAllowed, validate_db_host, describe_connection_error,
)
from models.user import User

router = APIRouter(prefix="/connections", tags=["数据库连接"])


async def _get_owned_connection(db, conn_id: int, user: User):
    """
    P0 修复（IDOR）：旧版连接仅创建者或管理员可访问/操作。
    旧连接无权限体系，归属校验是唯一防线。
    """
    conn = await ConnectionService.get_connection(db, conn_id)
    if not conn:
        raise HTTPException(status_code=404, detail="连接不存在")
    if user.role != "admin" and getattr(conn, "created_by", None) != user.id:
        raise HTTPException(status_code=403, detail="您没有权限访问此连接")
    return conn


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


@router.get("", response_model=List[ConnectionResponse])
async def list_connections(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    return await ConnectionService.get_connections(db, current_user.id, current_user.role)


@router.post("", response_model=ConnectionResponse, status_code=status.HTTP_201_CREATED)
async def create_connection(
    body: ConnectionCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    if current_user.role == "readonly":
        raise HTTPException(status_code=403, detail="只读账号不能创建连接")
    try:
        await validate_db_host(body.host, current_user.role)
    except HostNotAllowed as e:
        raise HTTPException(status_code=400, detail=str(e))
    return await ConnectionService.create_connection(db, body, current_user.id)


@router.get("/{conn_id}", response_model=ConnectionResponse)
async def get_connection(
    conn_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    conn = await _get_owned_connection(db, conn_id, current_user)
    return conn


@router.put("/{conn_id}", response_model=ConnectionResponse)
async def update_connection(
    conn_id: int,
    body: ConnectionUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    await _get_owned_connection(db, conn_id, current_user)
    if current_user.role == "readonly":
        raise HTTPException(status_code=403, detail="只读账号不能修改连接")
    if body.host:
        try:
            await validate_db_host(body.host, current_user.role)
        except HostNotAllowed as e:
            raise HTTPException(status_code=400, detail=str(e))
    conn = await ConnectionService.update_connection(db, conn_id, body)
    if not conn:
        raise HTTPException(status_code=404, detail="连接不存在")
    return conn


@router.delete("/{conn_id}")
async def delete_connection(
    conn_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    await _get_owned_connection(db, conn_id, current_user)
    if current_user.role == "readonly":
        raise HTTPException(status_code=403, detail="只读账号不能删除连接")
    success = await ConnectionService.delete_connection(db, conn_id)
    if not success:
        raise HTTPException(status_code=404, detail="连接不存在")
    return {"message": "删除成功"}


@router.post("/{conn_id}/test", response_model=ConnectionTestResult)
async def test_connection(
    conn_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    conn = await _get_owned_connection(db, conn_id, current_user)
    password = ConnectionService.get_decrypted_password(conn)
    executor = get_executor(conn.db_type)
    if not executor:
        raise HTTPException(status_code=400, detail=f"不支持的数据库类型: {conn.db_type}")
    
    if current_user.role == "readonly":
        raise HTTPException(status_code=403, detail="只读账号不能发起连接测试")
    try:
        await validate_db_host(conn.host, current_user.role)
    except HostNotAllowed as e:
        return ConnectionTestResult(success=False, message=str(e), latency_ms=0)
    success, msg, latency = await executor.test_connection(conn, password)
    if not success:
        msg = describe_connection_error(msg, conn.db_type)
    return ConnectionTestResult(success=success, message=msg, latency_ms=latency)


@router.post("/test", response_model=ConnectionTestResult)
async def test_new_connection(
    body: ConnectionCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Test a connection without saving it（只读账号禁用，主机按角色做 SSRF 校验）"""
    if current_user.role == "readonly":
        raise HTTPException(status_code=403, detail="只读账号不能发起连接测试")
    try:
        await validate_db_host(body.host, current_user.role)
    except HostNotAllowed as e:
        return ConnectionTestResult(success=False, message=str(e), latency_ms=0)
    from models.connection import DbConnection
    temp_conn = DbConnection(
        name=body.name, db_type=body.db_type,
        host=body.host, port=body.port,
        database=body.database, username=body.username,
    )
    executor = get_executor(body.db_type)
    if not executor:
        raise HTTPException(status_code=400, detail=f"不支持的数据库类型: {body.db_type}")
    success, msg, latency = await executor.test_connection(temp_conn, body.password or "")
    if not success:
        msg = describe_connection_error(msg, body.db_type)
    return ConnectionTestResult(success=success, message=msg, latency_ms=latency)


@router.get("/{conn_id}/databases")
async def get_databases(
    conn_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    conn = await _get_owned_connection(db, conn_id, current_user)
    password = ConnectionService.get_decrypted_password(conn)
    executor = get_executor(conn.db_type)
    if conn.db_type == "redis":
        databases = await RedisExecutor.get_databases(conn, password)
    elif conn.db_type == "mongodb":
        databases = await MongoDBExecutor.get_databases(conn, password)
    elif conn.db_type in ("mysql", "tidb", "oceanbase", "starrocks", "doris"):
        databases = await MySQLExecutor.get_databases(conn, password)
    elif conn.db_type in ("postgresql", "opengauss", "greenplum"):
        databases = await PostgreSQLExecutor.get_databases(conn, password)
    elif conn.db_type == "clickhouse":
        databases = await ClickHouseExecutor.get_databases(conn, password)
    elif conn.db_type == "dm8":
        databases = await DM8Executor.get_databases(conn, password)
    else:
        databases = []
    return {"databases": databases}


@router.get("/{conn_id}/databases/{database}/tables")
async def get_tables(
    conn_id: int,
    database: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    conn = await _get_owned_connection(db, conn_id, current_user)
    password = ConnectionService.get_decrypted_password(conn)
    
    if conn.db_type in ("mysql", "tidb", "oceanbase", "starrocks", "doris"):
        tables = await MySQLExecutor.get_tables(conn, password, database)
    elif conn.db_type in ("postgresql", "opengauss", "greenplum"):
        tables = await PostgreSQLExecutor.get_tables(conn, password, database)
    elif conn.db_type == "clickhouse":
        tables = await ClickHouseExecutor.get_tables(conn, password, database)
    elif conn.db_type == "dm8":
        tables = await DM8Executor.get_tables(conn, password, database)
    elif conn.db_type == "mongodb":
        tables = await MongoDBExecutor.get_collections(conn, password, database)
    elif conn.db_type == "redis":
        tables = await RedisExecutor.get_keys(conn, password, db_index=int(database.replace("db", "")) if database.startswith("db") else 0)
    else:
        tables = []
    return {"tables": tables}


@router.get("/{conn_id}/databases/{database}/tables/{table}/schema")
async def get_table_schema(
    conn_id: int,
    database: str,
    table: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    conn = await _get_owned_connection(db, conn_id, current_user)
    password = ConnectionService.get_decrypted_password(conn)

    # P0 修复：标识符白名单（DESCRIBE/SHOW 语句会拼接这两个值）
    try:
        database = validate_identifier(database, "库名")
        table = validate_identifier(table, "表名")
    except SqlSafetyError as e:
        raise HTTPException(status_code=400, detail=str(e))
    
    if conn.db_type in ("mysql", "tidb", "oceanbase", "starrocks", "doris"):
        schema = await MySQLExecutor.get_table_schema(conn, password, database, table)
    elif conn.db_type in ("postgresql", "opengauss", "greenplum"):
        schema = await PostgreSQLExecutor.get_table_schema(conn, password, database, table)
    elif conn.db_type == "clickhouse":
        schema = await ClickHouseExecutor.get_table_schema(conn, password, database, table)
    elif conn.db_type == "dm8":
        schema = await DM8Executor.get_table_schema(conn, password, database, table)
    else:
        schema = {"columns": [], "indexes": []}
    return schema
