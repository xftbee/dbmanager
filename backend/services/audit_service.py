import time
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, desc, and_, cast, Date
from typing import Optional, List
from datetime import datetime, date
from models.audit_log import AuditLog
from models.slow_query import SlowQuery
from schemas.audit import AuditLogFilter
from core.config import settings


SLOW_QUERY_THRESHOLD_MS = 1000.0  # 1 second


class AuditService:

    @staticmethod
    async def _write_audit(
        db: AsyncSession,
        user_id: int,
        username: str,
        action_type: str,
        status: str = "success",
        connection_id: Optional[int] = None,
        connection_name: Optional[str] = None,
        db_type: Optional[str] = None,
        database_name: Optional[str] = None,
        sql_text: Optional[str] = None,
        sql_type: Optional[str] = None,
        execution_time_ms: Optional[float] = None,
        affected_rows: Optional[int] = None,
        rows_exported: Optional[int] = None,
        export_format: Optional[str] = None,
        error_message: Optional[str] = None,
        client_ip: Optional[str] = None,
        detail: Optional[str] = None,
    ):
        """内部写入方法（使用传入的 db session，调用方负责 commit/close）"""
        if sql_type is None and sql_text:
            sql_type = sql_text.strip().split()[0].upper() if sql_text.strip() else "UNKNOWN"

        audit = AuditLog(
            user_id=user_id,
            username=username or "anonymous",
            action_type=action_type,
            connection_id=connection_id,
            connection_name=connection_name,
            db_type=db_type,
            database_name=database_name,
            sql_text=sql_text,
            sql_type=sql_type,
            execution_time_ms=execution_time_ms,
            affected_rows=affected_rows,
            rows_exported=rows_exported,
            export_format=export_format,
            status=status,
            error_message=error_message,
            client_ip=client_ip,
            detail=detail,
        )
        db.add(audit)

        # 慢查询单独记录
        if (
            action_type == "query"
            and status == "success"
            and execution_time_ms is not None
            and execution_time_ms >= SLOW_QUERY_THRESHOLD_MS
        ):
            slow = SlowQuery(
                connection_id=connection_id,
                connection_name=connection_name,
                user_id=user_id,
                username=username,
                sql_text=sql_text or "",
                execution_time_ms=execution_time_ms,
                threshold_ms=SLOW_QUERY_THRESHOLD_MS,
                database_name=database_name,
            )
            db.add(slow)

        await db.flush()

    @staticmethod
    async def log_action(
        db: Optional[AsyncSession],
        user_id: int,
        username: str,
        action_type: str,               # login / logout / query / export / import / schema_view
        status: str = "success",
        connection_id: Optional[int] = None,
        connection_name: Optional[str] = None,
        db_type: Optional[str] = None,
        database_name: Optional[str] = None,
        sql_text: Optional[str] = None,
        sql_type: Optional[str] = None,
        execution_time_ms: Optional[float] = None,
        affected_rows: Optional[int] = None,
        rows_exported: Optional[int] = None,
        export_format: Optional[str] = None,
        error_message: Optional[str] = None,
        client_ip: Optional[str] = None,
        detail: Optional[str] = None,
    ):
        """
        通用操作审计记录。
        - 若传入 db，直接在该 session 上写（适合请求内同步调用，如登录）。
        - 若 db=None，自己开新 session（适合 BackgroundTask）。
        """
        if db is not None:
            # 请求内直接写，由调用方的 get_db 负责 commit
            await AuditService._write_audit(
                db, user_id=user_id, username=username, action_type=action_type,
                status=status, connection_id=connection_id, connection_name=connection_name,
                db_type=db_type, database_name=database_name, sql_text=sql_text,
                sql_type=sql_type, execution_time_ms=execution_time_ms,
                affected_rows=affected_rows, rows_exported=rows_exported,
                export_format=export_format, error_message=error_message,
                client_ip=client_ip, detail=detail,
            )
        else:
            # BackgroundTask：开独立 session，自己 commit
            from db.database import AsyncSessionLocal
            async with AsyncSessionLocal() as new_db:
                try:
                    await AuditService._write_audit(
                        new_db, user_id=user_id, username=username, action_type=action_type,
                        status=status, connection_id=connection_id, connection_name=connection_name,
                        db_type=db_type, database_name=database_name, sql_text=sql_text,
                        sql_type=sql_type, execution_time_ms=execution_time_ms,
                        affected_rows=affected_rows, rows_exported=rows_exported,
                        export_format=export_format, error_message=error_message,
                        client_ip=client_ip, detail=detail,
                    )
                    await new_db.commit()
                except Exception as e:
                    await new_db.rollback()
                    import logging
                    logging.error(f"审计日志写入失败: {e}", exc_info=True)

    @staticmethod
    async def log_query(
        db: Optional[AsyncSession],
        user_id: int,
        username: str,
        sql_text: str,
        execution_time_ms: float,
        connection_id: Optional[int] = None,
        connection_name: Optional[str] = None,
        db_type: Optional[str] = None,
        database_name: Optional[str] = None,
        affected_rows: Optional[int] = None,
        status: str = "success",
        error_message: Optional[str] = None,
        client_ip: Optional[str] = None,
        detail: Optional[str] = None,
    ):
        """SQL 查询日志记录（BackgroundTask 专用：db 传 None 自动开新 session）

        `detail` 存这一次生效的访问策略（范围/行过滤/脱敏列）。事后追查
        「他当时到底能看到什么」不能靠现在的配置推 —— 权限是会变的。
        """
        await AuditService.log_action(
            db=db,
            user_id=user_id,
            username=username,
            action_type="query",
            status=status,
            connection_id=connection_id,
            connection_name=connection_name,
            db_type=db_type,
            database_name=database_name,
            sql_text=sql_text,
            execution_time_ms=execution_time_ms,
            affected_rows=affected_rows,
            error_message=error_message,
            client_ip=client_ip,
            detail=detail,
        )

    @staticmethod
    async def get_audit_logs(db: AsyncSession, filters: AuditLogFilter) -> dict:
        query = select(AuditLog)
        count_query = select(func.count(AuditLog.id))

        if filters.user_id:
            query = query.where(AuditLog.user_id == filters.user_id)
            count_query = count_query.where(AuditLog.user_id == filters.user_id)
        if filters.connection_id:
            query = query.where(AuditLog.connection_id == filters.connection_id)
            count_query = count_query.where(AuditLog.connection_id == filters.connection_id)
        if filters.action_type:
            query = query.where(AuditLog.action_type == filters.action_type)
            count_query = count_query.where(AuditLog.action_type == filters.action_type)
        if filters.sql_type:
            query = query.where(AuditLog.sql_type == filters.sql_type.upper())
            count_query = count_query.where(AuditLog.sql_type == filters.sql_type.upper())
        if filters.status:
            query = query.where(AuditLog.status == filters.status)
            count_query = count_query.where(AuditLog.status == filters.status)
        if filters.start_time:
            query = query.where(AuditLog.created_at >= filters.start_time)
            count_query = count_query.where(AuditLog.created_at >= filters.start_time)
        if filters.end_time:
            query = query.where(AuditLog.created_at <= filters.end_time)
            count_query = count_query.where(AuditLog.created_at <= filters.end_time)
        if filters.keyword:
            query = query.where(
                AuditLog.sql_text.contains(filters.keyword) |
                AuditLog.username.contains(filters.keyword) |
                AuditLog.detail.contains(filters.keyword)
            )
            count_query = count_query.where(
                AuditLog.sql_text.contains(filters.keyword) |
                AuditLog.username.contains(filters.keyword) |
                AuditLog.detail.contains(filters.keyword)
            )

        total_result = await db.execute(count_query)
        total = total_result.scalar()

        offset = (filters.page - 1) * filters.page_size
        query = query.order_by(desc(AuditLog.created_at)).offset(offset).limit(filters.page_size)
        result = await db.execute(query)
        items = list(result.scalars().all())

        return {
            "items": items,
            "total": total,
            "page": filters.page,
            "page_size": filters.page_size,
            "total_pages": (total + filters.page_size - 1) // filters.page_size
        }

    @staticmethod
    async def get_slow_queries(db: AsyncSession, page: int = 1, page_size: int = 20, connection_id: Optional[int] = None) -> dict:
        query = select(SlowQuery)
        count_query = select(func.count(SlowQuery.id))
        if connection_id:
            query = query.where(SlowQuery.connection_id == connection_id)
            count_query = count_query.where(SlowQuery.connection_id == connection_id)

        total_result = await db.execute(count_query)
        total = total_result.scalar()

        offset = (page - 1) * page_size
        query = query.order_by(desc(SlowQuery.execution_time_ms)).offset(offset).limit(page_size)
        result = await db.execute(query)
        items = list(result.scalars().all())

        return {
            "items": items, "total": total, "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size
        }

    @staticmethod
    async def get_stats(db: AsyncSession) -> dict:
        today = date.today()
        total = await db.execute(select(func.count(AuditLog.id)))
        errors = await db.execute(select(func.count(AuditLog.id)).where(AuditLog.status == "error"))
        slow_count = await db.execute(select(func.count(SlowQuery.id)))
        avg_time = await db.execute(select(func.avg(AuditLog.execution_time_ms)).where(
            and_(AuditLog.status == "success", AuditLog.action_type == "query")
        ))
        # 今日查询数（action_type = query）
        today_queries = await db.execute(
            select(func.count(AuditLog.id)).where(
                and_(
                    AuditLog.action_type == "query",
                    func.date(AuditLog.created_at) == today
                )
            )
        )
        # 今日登录数
        today_logins = await db.execute(
            select(func.count(AuditLog.id)).where(
                and_(
                    AuditLog.action_type == "login",
                    func.date(AuditLog.created_at) == today
                )
            )
        )
        # 今日导出数
        today_exports = await db.execute(
            select(func.count(AuditLog.id)).where(
                and_(
                    AuditLog.action_type == "export",
                    func.date(AuditLog.created_at) == today
                )
            )
        )
        return {
            "total_queries": total.scalar() or 0,
            "today_queries": today_queries.scalar() or 0,
            "error_queries": errors.scalar() or 0,
            "slow_queries": slow_count.scalar() or 0,
            "avg_execution_time_ms": round(avg_time.scalar() or 0, 2),
            "today_logins": today_logins.scalar() or 0,
            "today_exports": today_exports.scalar() or 0,
        }
