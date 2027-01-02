"""
运维管理 API 端点
包含：Binlog解析、数据归档、无锁DDL、复制关系
"""
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, BackgroundTasks, UploadFile, File
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Optional, List, Dict

from db.database import get_db
from services.instance_service import InstanceService
from services.permission_service import PermissionService
from services.binlog_service import BinlogService
from services.archive_service import ArchiveService
from services.ddl_service import DDLService
from services.replication_service import ReplicationService
from schemas.ops import (
    BinlogParseRequest, BinlogUploadRequest, BinlogFilesResponse, BinlogEventInfo,
    ArchivePreviewRequest, ArchivePreviewResponse, ArchiveTaskRequest, ArchiveTaskStatus, ArchiveHistoryItem,
    OnlineDDLRequest, OnlineDDLTask, OnlineDDLLog,
    ReplicationTopologyResponse, OpsApiResponse
)
from core.access_policy import require_workflow
from core.security import get_current_user
from core.sql_safety import SqlSafetyError, validate_identifier
from models.user import User
from services.audit_service import AuditService
from services.change_service import ChangeService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ops", tags=["运维管理"])


async def get_instance_and_check_permission(
    instance_id: int,
    db: AsyncSession,
    current_user: User
):
    """获取实例并检查权限（仅管理员可用）"""
    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        raise HTTPException(status_code=404, detail="实例不存在")

    # 运维模块仅管理员可用
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="运维管理模块仅管理员可用")

    password = InstanceService.get_decrypted_password(instance)
    return instance, password


def ensure_direct_ops_allowed(instance, action_label: str) -> None:
    """生产 / 预发环境禁止在运维区直接改数据，必须走工单。

    与 `core.access_policy.require_workflow` 同一口径：未知/缺失环境按 prod 处理
    （宁可误拒，不可误放）。gh-ost / 归档此前直接可执行且不写审计，属于
    「有工单门禁但被运维区绕过」——这里补上门禁。
    """
    env = getattr(instance, "env", None)
    if require_workflow(env):
        raise HTTPException(
            status_code=403,
            detail=(
                f"实例 #{instance.id}（{getattr(instance, 'name', '')}）为生产/预发环境，"
                f"禁止在运维区直接{action_label}；请通过 SQL 工单提交并完成审批"
            ),
        )


async def _audit_ops(
    db: AsyncSession,
    current_user: User,
    instance,
    *,
    action_type: str,
    status: str,
    database_name: Optional[str] = None,
    sql_text: Optional[str] = None,
    sql_type: Optional[str] = None,
    detail: str = "",
) -> None:
    """运维区高危操作审计（失败也不阻断主流程，但要 commit 落库）。"""
    try:
        await AuditService.log_action(
            db=db,
            user_id=current_user.id,
            username=current_user.username,
            action_type=action_type,
            status=status,
            connection_id=getattr(instance, "id", None),
            connection_name=getattr(instance, "name", None),
            db_type=getattr(instance, "db_type", None),
            database_name=database_name,
            sql_text=sql_text,
            sql_type=sql_type,
            detail=detail[:1000] if detail else None,
        )
        await db.commit()
    except Exception:  # noqa: BLE001 —— 审计失败不阻断操作，但记日志
        logger.warning("运维操作审计写入失败", exc_info=True)


# ============================
# 1. Binlog 解析
# ============================

@router.get("/{instance_id}/binlog/files", response_model=Dict)
async def list_binlog_files(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """列出所有 binlog 文件"""
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)

    if instance.db_type not in ("mysql", "tidb", "oceanbase", "openGauss"):
        raise HTTPException(status_code=400, detail=f"{instance.db_type} 暂不支持 binlog 解析")

    result = await BinlogService.list_binlog_files(instance, password)
    return {"success": True, "data": result}


@router.get("/{instance_id}/binlog/check", response_model=Dict)
async def check_binlog_status(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """检查 binlog 是否可用"""
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)
    result = await BinlogService.check_binlog_enabled(instance, password)
    return {"success": True, "data": result}


@router.post("/{instance_id}/binlog/events", response_model=Dict)
async def parse_binlog_events(
    instance_id: int,
    req: BinlogParseRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """解析 binlog events"""
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)

    if instance.db_type not in ("mysql", "tidb"):
        raise HTTPException(status_code=400, detail=f"{instance.db_type} 暂不支持 binlog 解析")

    events = await BinlogService.parse_binlog_events(
        conn=instance,
        password=password,
        start_file=req.start_file,
        start_pos=req.start_pos,
        end_file=req.end_file,
        end_pos=req.end_pos,
        database=req.database,
        table=req.table,
        keyword=req.keyword,
        start_time=req.start_time,
        end_time=req.end_time,
        limit=req.limit
    )

    return {"success": True, "data": {"events": events, "count": len(events)}}


@router.post("/binlog/upload", response_model=Dict)
async def upload_binlog_file(
    file: UploadFile = File(..., description="binlog 文件"),
    database: Optional[str] = Query(None, description="过滤数据库"),
    table: Optional[str] = Query(None, description="过滤表名"),
    keyword: Optional[str] = Query(None, description="关键字过滤"),
    limit: int = Query(500, description="最多返回事件数"),
    current_user: User = Depends(get_current_user),
):
    """上传本地 binlog 文件并解析（无需连接数据库）"""
    import tempfile
    import os
    import aiofiles

    # 验证文件类型
    if file.filename:
        ext = os.path.splitext(file.filename)[1].lower()
        if ext not in (".000001", ".000002", ".bin", ".log", ""):
            raise HTTPException(
                status_code=400,
                detail=f"不支持的文件类型: {ext}，binlog 文件通常无扩展名或为 .00000x 格式"
            )

    # 保存上传文件到临时目录
    temp_dir = tempfile.gettempdir()
    temp_path = os.path.join(temp_dir, f"binlog_upload_{os.getpid()}_{int(__import__('time').time())}")

    try:
        async with aiofiles.open(temp_path, "wb") as f:
            content = await file.read()
            await f.write(content)

        file_size = len(content)

        if file_size == 0:
            raise HTTPException(status_code=400, detail="文件为空")

        if file_size > 500 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="文件过大，最大支持 500MB")

        # 解析 binlog
        events = await BinlogService.parse_local_binlog_file(
            file_path=temp_path,
            database=database,
            table=table,
            keyword=keyword,
            limit=limit
        )

        # 检查是否有错误
        error_events = [e for e in events if "error" in e]
        if error_events and len(events) == 1:
            return {
                "success": False,
                "message": error_events[0].get("message", "解析失败"),
                "error_code": error_events[0].get("error"),
                "install_hint": error_events[0].get("install_hint"),
                "data": {"events": [], "count": 0, "file_size": file_size}
            }

        return {
            "success": True,
            "message": f"成功解析 {len(events)} 条事件",
            "data": {
                "events": events,
                "count": len(events),
                "file_size": file_size,
                "filename": file.filename or "unknown"
            }
        }

    except HTTPException:
        raise
    except Exception as e:
        # 清理临时文件
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=f"解析失败: {str(e)}")


@router.post("/{instance_id}/binlog/rollback", response_model=Dict)
async def generate_rollback_sql(
    instance_id: int,
    req: BinlogParseRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """生成回滚 SQL"""
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)

    # 先解析事件
    events = await BinlogService.parse_binlog_events(
        conn=instance,
        password=password,
        start_file=req.start_file,
        start_pos=req.start_pos,
        end_file=req.end_file,
        end_pos=req.end_pos,
        database=req.database,
        table=req.table,
        keyword=req.keyword,
        start_time=req.start_time,
        end_time=req.end_time,
        limit=req.limit
    )

    rollback_sql = await BinlogService.generate_rollback_sql(instance, password, events)

    return {"success": True, "data": {"sql": rollback_sql, "event_count": len(events)}}


# ============================
# 2. 数据归档
# ============================

@router.get("/{instance_id}/archive/tables", response_model=Dict)
async def list_archive_tables(
    instance_id: int,
    database: str = Query(..., description="数据库名"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """获取可归档的表列表"""
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)

    tables = await ArchiveService.get_tables(instance, password, database)

    # 只返回有主键或唯一索引的表
    archiveable = []
    for t in tables:
        if t.get("Comment", "").lower() != "view":
            archiveable.append(t)

    return {"success": True, "data": {"tables": archiveable, "total": len(archiveable)}}


@router.post("/{instance_id}/archive/preview", response_model=Dict)
async def preview_archive(
    instance_id: int,
    req: ArchivePreviewRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """预览归档（预估行数和样本）"""
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)

    result = await ArchiveService.preview_archive(
        conn=instance,
        password=password,
        source_database=req.source_database,
        source_table=req.source_table,
        dest_database=req.dest_database,
        dest_table=req.dest_table,
        time_column=req.time_column,
        condition=req.condition,
        max_rows=req.max_rows,
        batch_size=req.batch_size
    )

    return {"success": True, "data": result}


@router.post("/{instance_id}/archive/run", response_model=Dict)
async def run_archive(
    instance_id: int,
    req: ArchiveTaskRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """执行归档任务（后台运行；生产/预发环境必须走工单）"""
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)
    ensure_direct_ops_allowed(instance, "执行数据归档")

    try:
        result = await ArchiveService.run_archive(
            conn=instance,
            password=password,
            source_database=req.source_database,
            source_table=req.source_table,
            dest_database=req.dest_database,
            dest_table=req.dest_table,
            time_column=req.time_column,
            condition=req.condition,
            max_rows=req.max_rows,
            batch_size=req.batch_size,
            delete_after=req.delete_after,
            instance_id=instance.id,
            instance_name=instance.name,
            started_by=current_user.id,
            started_by_name=current_user.username,
        )
    except SqlSafetyError as e:
        raise HTTPException(status_code=400, detail=str(e))

    await _audit_ops(
        db, current_user, instance,
        action_type="archive", status="success",
        database_name=req.source_database,
        detail=(f"归档任务 {result['task_id']}：{req.source_database}.{req.source_table} → "
                f"{req.dest_database or req.source_database}.{req.dest_table or req.source_table + '_archive'}"
                f" delete_after={req.delete_after} max_rows={req.max_rows}"),
    )
    await ChangeService.record_change(
        "manual",
        f"发起数据归档：{req.source_database}.{req.source_table}",
        instance_id=instance.id, instance_name=instance.name,
        operator_id=current_user.id, operator_name=current_user.username,
        detail={"task_id": result["task_id"], "delete_after": req.delete_after},
    )
    return {"success": True, "message": f"归档任务已启动，ID: {result['task_id']}", "data": result}


@router.get("/{instance_id}/archive/status/{task_id}", response_model=Dict)
async def get_archive_status(
    instance_id: int,
    task_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """查询归档任务状态"""
    await get_instance_and_check_permission(instance_id, db, current_user)

    task = await ArchiveService.get_task_status(task_id)
    if not task or task.get("instance_id") != instance_id:
        raise HTTPException(status_code=404, detail=f"归档任务 {task_id} 不存在")

    return {"success": True, "data": task}


@router.post("/{instance_id}/archive/cancel/{task_id}", response_model=Dict)
async def cancel_archive(
    instance_id: int,
    task_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """取消归档任务"""
    instance, _ = await get_instance_and_check_permission(instance_id, db, current_user)

    result = await ArchiveService.cancel_archive(task_id, instance_id=instance_id)
    await _audit_ops(
        db, current_user, instance,
        action_type="archive", status="success" if result.get("success") else "fail",
        detail=f"取消归档任务 {task_id}：{result.get('message', '')}",
    )
    return result


# ============================
# 3. 无锁 DDL (gh-ost)
# ============================

@router.get("/{instance_id}/ddl/check", response_model=Dict)
async def check_ddl_prerequisites(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """检查 DDL 前置条件（gh-ost 安装状态 + binlog 格式）"""
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)

    gh_check = await DDLService.check_gh_ost()
    binlog_check = await DDLService.check_binlog_format(instance, password)

    return {
        "success": True,
        "data": {
            "gh_ost": gh_check,
            "binlog": binlog_check,
            "ready": gh_check["available"] and binlog_check["is_ready"]
        }
    }


@router.get("/{instance_id}/ddl/table-info", response_model=Dict)
async def get_ddl_table_info(
    instance_id: int,
    database: str = Query(..., description="数据库名"),
    table: str = Query(..., description="表名"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """获取表信息（用于 DDL 变更）"""
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)

    # 安全：database / table 会拼进 `SHOW CREATE TABLE \`db\`.\`t\`` 等语句，
    # 反引号未转义时可用 `t` UNION SELECT ... -- 越权读取同实例其他库。
    try:
        database = validate_identifier(database, "数据库名")
        table = validate_identifier(table, "表名")
    except SqlSafetyError as e:
        raise HTTPException(status_code=400, detail=str(e))

    info = await DDLService.get_table_info(instance, password, database, table)
    return {"success": True, "data": info}


@router.post("/{instance_id}/ddl/start", response_model=Dict)
async def start_online_ddl(
    instance_id: int,
    req: OnlineDDLRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """启动无锁 DDL（gh-ost）；生产/预发环境必须走工单"""
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)
    ensure_direct_ops_allowed(instance, "执行表结构变更（gh-ost）")

    try:
        result = await DDLService.start_online_ddl(
            conn=instance,
            password=password,
            database=req.database,
            table=req.table,
            alter_statement=req.alter_statement,
            gh_ost_path=req.gh_ost_path,
            batch_size=req.batch_size,
            max_load=req.max_load,
            critical_load=req.critical_load,
            timeout=req.timeout,
            instance_id=instance.id,
            instance_name=instance.name,
            started_by=current_user.id,
            started_by_name=current_user.username,
        )
    except SqlSafetyError as e:
        raise HTTPException(status_code=400, detail=str(e))

    ok = result.get("status") != "failed"
    await _audit_ops(
        db, current_user, instance,
        action_type="ddl", status="success" if ok else "fail",
        database_name=req.database,
        sql_text=req.alter_statement, sql_type="ALTER",
        detail=(f"gh-ost 任务 {result.get('task_id')}：{req.database}.{req.table} "
                f"状态 {result.get('status')}"
                + (f" / {result.get('error_message')}" if not ok else "")),
    )
    if ok:
        await ChangeService.record_change(
            "manual",
            f"发起无锁 DDL：{req.database}.{req.table}",
            instance_id=instance.id, instance_name=instance.name,
            operator_id=current_user.id, operator_name=current_user.username,
            detail={"task_id": result.get("task_id"), "alter": req.alter_statement},
        )
    return {"success": ok, "data": result}


@router.get("/{instance_id}/ddl/status/{task_id}", response_model=Dict)
async def get_ddl_status(
    instance_id: int,
    task_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """查询 DDL 任务状态"""
    await get_instance_and_check_permission(instance_id, db, current_user)

    task = await DDLService.get_task_status(task_id)
    if not task or task.get("instance_id") != instance_id:
        raise HTTPException(status_code=404, detail=f"DDL 任务 {task_id} 不存在")

    return {"success": True, "data": task}


@router.get("/{instance_id}/ddl/tasks", response_model=Dict)
async def list_ddl_tasks(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """列出该实例的 DDL 任务（读库，重启/多 worker 均可见）"""
    await get_instance_and_check_permission(instance_id, db, current_user)

    tasks = await DDLService.list_tasks(instance_id=instance_id)
    return {"success": True, "data": {"tasks": tasks, "total": len(tasks)}}


@router.post("/{instance_id}/ddl/cancel/{task_id}", response_model=Dict)
async def cancel_ddl(
    instance_id: int,
    task_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """取消 DDL 任务"""
    instance, _ = await get_instance_and_check_permission(instance_id, db, current_user)

    result = await DDLService.cancel_task(task_id, instance_id=instance_id)
    await _audit_ops(
        db, current_user, instance,
        action_type="ddl", status="success" if result.get("success") else "fail",
        detail=f"取消 gh-ost 任务 {task_id}：{result.get('message', '')}",
    )
    return result


# ============================
# 4. 复制关系
# ============================

@router.get("/{instance_id}/replication/status", response_model=Dict)
async def get_replication_status(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """获取复制状态"""
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)

    result = await ReplicationService.get_replication_status(instance, password)
    return {"success": True, "data": result}


@router.get("/{instance_id}/replication/topology", response_model=Dict)
async def get_replication_topology(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """获取复制拓扑"""
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)

    result = await ReplicationService.get_replication_topology(instance, password)
    return {"success": True, "data": result}


@router.get("/{instance_id}/replication/server-info", response_model=Dict)
async def get_server_info(
    instance_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """获取服务器信息"""
    instance, password = await get_instance_and_check_permission(instance_id, db, current_user)

    result = await ReplicationService.get_server_info(instance, password)
    return {"success": True, "data": result}
