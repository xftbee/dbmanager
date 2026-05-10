"""
数据库监控核心服务
支持 MySQL 5.6 / 5.7 / 8.0+、PostgreSQL、MongoDB、Redis
"""
import re
import time
import asyncio
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime
from models.connection import DbConnection
from services.db_executor import MySQLExecutor, PostgreSQLExecutor, MongoDBExecutor, RedisExecutor
from schemas.monitor import (
    ProcessInfo, SessionInfo, TransactionInfo, LockInfo,
    LockWaitInfo, DeadlockInfo, SlowQueryInfo, MonitorStats,
    MonitorOverviewResponse
)


class MonitorService:
    """数据库监控服务"""

    # ============================
    # MySQL 版本探测
    # ============================

    @staticmethod
    async def _get_mysql_version(conn: DbConnection, password: str) -> Tuple[int, str]:
        """
        获取 MySQL 版本号和完整版本字符串
        Returns: (version_int, version_str)
        version_int: 50735 / 80028 / ...
        version_str: "5.7.35" / "8.0.28" / ...
        """
        try:
            import aiomysql
            connection = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=5
            )
            async with connection.cursor() as cursor:
                await cursor.execute("SELECT VERSION()")
                row = await cursor.fetchone()
            connection.close()
            if row:
                version_str = str(row[0])
                # 解析主版本号，如 "5.7.35" → 50735
                parts = re.match(r"(\d+)\.(\d+)\.(\d+)", version_str)
                if parts:
                    major, minor, patch = int(parts[1]), int(parts[2]), int(parts[3])
                    version_int = major * 10000 + minor * 100 + patch
                    return version_int, version_str
                # MariaDB 兼容：10.3.x → 100300
                if version_str.startswith("10."):
                    parts = re.match(r"(\d+)\.(\d+)\.(\d+)", version_str)
                    if parts:
                        major, minor, patch = int(parts[1]), int(parts[2]), int(parts[3])
                        version_int = major * 10000 + minor * 100 + patch
                        return version_int, version_str
            return 50700, "unknown"
        except Exception:
            return 50700, "unknown"

    @staticmethod
    def _parse_datetime(dt_str: str) -> Optional[datetime]:
        """解析 MySQL datetime 字符串"""
        if not dt_str:
            return None
        try:
            # 尝试多种格式
            for fmt in ["%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%y-%m-%d %H:%M:%S"]:
                try:
                    return datetime.strptime(str(dt_str), fmt)
                except ValueError:
                    continue
            return None
        except Exception:
            return None

    # ============================
    # MySQL 进程列表
    # ============================

    @staticmethod
    async def get_mysql_processes(conn: DbConnection, password: str, keyword: str = None) -> List[ProcessInfo]:
        """
        获取 MySQL 进程列表，所有版本通用 SHOW PROCESSLIST
        """
        try:
            import aiomysql
            connection = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=5, charset='utf8mb4'
            )
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute("SHOW PROCESSLIST")
                rows = await cursor.fetchall()
            connection.close()

            result = []
            for row in rows:
                # 关键字过滤
                if keyword:
                    haystack = ' '.join(str(v) for v in row.values() if v).lower()
                    if keyword.lower() not in haystack:
                        continue

                result.append(ProcessInfo(
                    id=row.get("Id"),
                    user=row.get("User"),
                    host=row.get("Host"),
                    database=row.get("db"),
                    command=row.get("Command"),
                    state=row.get("State"),
                    time=row.get("Time"),
                    info=row.get("Info"),
                    rows_sent=row.get("Rows_sent"),
                    rows_examined=row.get("Rows_examined"),
                ))
            return result
        except Exception as e:
            raise Exception(f"获取进程列表失败: {e}")

    # ============================
    # MySQL 活跃会话
    # ============================

    @staticmethod
    async def get_mysql_sessions(conn: DbConnection, password: str, version_num: int,
                                  keyword: str = None, state_filter: str = None) -> List[SessionInfo]:
        """
        MySQL 活跃会话
        - MySQL 8.0+: performance_schema
        - MySQL 5.6/5.7: information_schema.PROCESSLIST
        """
        if version_num >= 80000:
            return await MonitorService._mysql_80_sessions(conn, password, keyword, state_filter)
        else:
            return await MonitorService._mysql_57_sessions(conn, password, keyword, state_filter)

    @staticmethod
    async def _mysql_57_sessions(conn: DbConnection, password: str,
                                  keyword: str = None, state_filter: str = None) -> List[SessionInfo]:
        """MySQL 5.6/5.7: 使用 information_schema.PROCESSLIST"""
        try:
            import aiomysql
            connection = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=5, charset='utf8mb4'
            )
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                # information_schema.PROCESSLIST 在 MySQL 5.6.6+ 可用
                sql = """
                    SELECT ID, USER, HOST, DB, COMMAND, STATE, TIME, INFO,
                           ROWS_SENT, ROWS_EXAMINED
                    FROM information_schema.PROCESSLIST
                    WHERE 1=1
                """
                params = []
                if state_filter:
                    sql += " AND COMMAND = %s"
                    params.append(state_filter)
                await cursor.execute(sql, params)
                rows = await cursor.fetchall()
            connection.close()

            result = []
            for row in rows:
                if keyword:
                    haystack = ' '.join(str(v) for v in row.values() if v).lower()
                    if keyword.lower() not in haystack:
                        continue
                result.append(SessionInfo(
                    id=row.get("ID"),
                    user=row.get("USER"),
                    host=row.get("HOST"),
                    database=row.get("DB"),
                    command=row.get("COMMAND"),
                    state=row.get("STATE"),
                    time=row.get("TIME"),
                    current_sql=row.get("INFO"),
                    rows_sent=row.get("ROWS_SENT"),
                    rows_examined=row.get("ROWS_EXAMINED"),
                ))
            return result
        except Exception:
            # 降级到 SHOW PROCESSLIST
            return await MonitorService._mysql_fallback_sessions(conn, password, keyword, state_filter)

    @staticmethod
    async def _mysql_80_sessions(conn: DbConnection, password: str,
                                   keyword: str = None, state_filter: str = None) -> List[SessionInfo]:
        """MySQL 8.0+: 使用 performance_schema"""
        try:
            import aiomysql
            connection = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=5, charset='utf8mb4'
            )
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                sql = """
                    SELECT thd.THREAD_ID, thd.PROCESSLIST_ID AS ID,
                           thd.PROCESSLIST_USER AS USER, thd.PROCESSLIST_HOST AS HOST,
                           thd.PROCESSLIST_DB AS DB, thd.PROCESSLIST_COMMAND AS COMMAND,
                           thd.PROCESSLIST_STATE AS STATE, thd.PROCESSLIST_TIME AS TIME,
                           es.SQL_TEXT AS CURRENT_SQL,
                           es.ROWS_SENT, es.ROWS_EXAMINED
                    FROM performance_schema.threads thd
                    LEFT JOIN performance_schema.events_statements_current es
                        ON thd.THREAD_ID = es.THREAD_ID
                    WHERE thd.PROCESSLIST_ID IS NOT NULL
                """
                params = []
                if state_filter:
                    sql += " AND thd.PROCESSLIST_COMMAND = %s"
                    params.append(state_filter)
                sql += " ORDER BY thd.PROCESSLIST_TIME DESC LIMIT 500"
                await cursor.execute(sql, params)
                rows = await cursor.fetchall()
            connection.close()

            result = []
            for row in rows:
                if keyword:
                    haystack = ' '.join(str(v) for v in row.values() if v).lower()
                    if keyword.lower() not in haystack:
                        continue
                result.append(SessionInfo(
                    id=row.get("ID"),
                    user=row.get("USER"),
                    host=row.get("HOST"),
                    database=row.get("DB"),
                    command=row.get("COMMAND"),
                    state=row.get("STATE"),
                    time=row.get("TIME"),
                    current_sql=row.get("CURRENT_SQL"),
                    rows_sent=row.get("ROWS_SENT"),
                    rows_examined=row.get("ROWS_EXAMINED"),
                    thread_id=row.get("THREAD_ID"),
                ))
            return result
        except Exception as e:
            # 降级
            return await MonitorService._mysql_fallback_sessions(conn, password, keyword, state_filter)

    @staticmethod
    async def _mysql_fallback_sessions(conn: DbConnection, password: str,
                                        keyword: str = None, state_filter: str = None) -> List[SessionInfo]:
        """降级方案：SHOW FULL PROCESSLIST"""
        try:
            import aiomysql
            connection = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=5, charset='utf8mb4'
            )
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute("SHOW FULL PROCESSLIST")
                rows = await cursor.fetchall()
            connection.close()

            result = []
            for row in rows:
                if keyword:
                    haystack = ' '.join(str(v) for v in row.values() if v).lower()
                    if keyword.lower() not in haystack:
                        continue
                if state_filter and row.get("Command") != state_filter:
                    continue
                result.append(SessionInfo(
                    id=row.get("Id"),
                    user=row.get("User"),
                    host=row.get("Host"),
                    database=row.get("db"),
                    command=row.get("Command"),
                    state=row.get("State"),
                    time=row.get("Time"),
                    current_sql=row.get("Info"),
                ))
            return result
        except Exception as e:
            raise Exception(f"获取会话信息失败: {e}")

    # ============================
    # MySQL 慢查询（复用已有 slow_queries 表）
    # ============================

    @staticmethod
    async def get_mysql_slow_queries(conn: DbConnection, password: str, version_num: int,
                                      min_time_sec: float = 1.0, limit: int = 100) -> List[SlowQueryInfo]:
        """
        MySQL 慢查询
        - MySQL 8.0+: performance_schema.events_statements_summary_by_digest
        - MySQL 5.6/5.7: mysql.slow_log (需开启)
        """
        try:
            import aiomysql
            connection = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=5, charset='utf8mb4'
            )
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                if version_num >= 80000:
                    sql = """
                        SELECT QUERY_SAMPLE_TEXT, SCHEMA_NAME, LAST_SEEN,
                               AVG_TIMER_WAIT/1000000000 AS QUERY_TIME_SEC,
                               AVG_LOCK_TIME/1000000000 AS LOCK_TIME_SEC,
                               SUM_ROWS_SENT AS ROWS_SENT,
                               SUM_ROWS_EXAMINED AS ROWS_EXAMINED,
                               DIGEST AS SQL_DIGEST
                        FROM performance_schema.events_statements_summary_by_digest
                        WHERE DIGEST IS NOT NULL
                          AND AVG_TIMER_WAIT >= %s
                        ORDER BY AVG_TIMER_WAIT DESC
                        LIMIT %s
                    """
                    params = [min_time_sec * 1000000000, limit]
                else:
                    # MySQL 5.7 使用 slow_log
                    sql = """
                        SELECT sql_text, start_time, query_time, lock_time,
                               rows_sent, rows_examined, db, user, host
                        FROM mysql.slow_log
                        WHERE 1=1
                        ORDER BY start_time DESC
                        LIMIT %s
                    """
                    params = [limit]

                await cursor.execute(sql, params)
                rows = await cursor.fetchall()
            connection.close()

            result = []
            for row in rows:
                if version_num >= 80000:
                    result.append(SlowQueryInfo(
                        sql_text=row.get("QUERY_SAMPLE_TEXT"),
                        db_name=row.get("SCHEMA_NAME"),
                        last_seen=row.get("LAST_SEEN"),
                        query_time_sec=round(float(row.get("QUERY_TIME_SEC", 0)), 3),
                        lock_time_sec=round(float(row.get("LOCK_TIME_SEC", 0)), 3),
                        rows_sent=row.get("ROWS_SENT"),
                        rows_examined=row.get("ROWS_EXAMINED"),
                        sample_sql=row.get("QUERY_SAMPLE_TEXT"),
                    ))
                else:
                    result.append(SlowQueryInfo(
                        sql_text=row.get("sql_text"),
                        db_name=row.get("db"),
                        query_time_sec=row.get("query_time"),
                        lock_time_sec=row.get("lock_time"),
                        rows_sent=row.get("rows_sent"),
                        rows_examined=row.get("rows_examined"),
                        user=row.get("user"),
                        hostname=row.get("host"),
                        last_seen=row.get("start_time"),
                    ))
            return result
        except Exception as e:
            # 慢查询表可能不存在，返回空列表
            return []

    # ============================
    # MySQL 长事务
    # ============================

    @staticmethod
    async def get_mysql_transactions(conn: DbConnection, password: str, version_num: int,
                                      min_duration_sec: int = 10) -> List[TransactionInfo]:
        """
        MySQL 长事务
        - MySQL 8.0+: performance_schema.events_transactions_current
        - MySQL 5.6/5.7: information_schema.INNODB_TRX
        """
        if version_num >= 80000:
            return await MonitorService._mysql_80_transactions(conn, password, min_duration_sec)
        else:
            return await MonitorService._mysql_57_transactions(conn, password, min_duration_sec)

    @staticmethod
    async def _mysql_57_transactions(conn: DbConnection, password: str,
                                       min_duration_sec: int = 10) -> List[TransactionInfo]:
        """MySQL 5.6/5.7: information_schema.INNODB_TRX"""
        try:
            import aiomysql
            connection = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=5, charset='utf8mb4'
            )
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                sql = """
                    SELECT trx_id, trx_state, trx_started, trx_rows_locked,
                           trx_rows_modified, trx_mysql_thread_id, trx_weight,
                           trx_concurrency_tickets
                    FROM information_schema.INNODB_TRX
                    WHERE 1=1
                    ORDER BY trx_started ASC
                """
                await cursor.execute(sql)
                rows = await cursor.fetchall()
            connection.close()

            result = []
            now = datetime.now()
            for row in rows:
                started = row.get("trx_started")
                duration_sec = None
                if started:
                    if isinstance(started, datetime):
                        duration_sec = (now - started).total_seconds()
                    else:
                        parsed = MonitorService._parse_datetime(str(started))
                        if parsed:
                            duration_sec = (now - parsed).total_seconds()

                if duration_sec is not None and duration_sec < min_duration_sec:
                    continue

                result.append(TransactionInfo(
                    trx_id=row.get("trx_id"),
                    trx_state=row.get("trx_state"),
                    trx_started=started if isinstance(started, datetime) else MonitorService._parse_datetime(str(started)),
                    trx_rows_locked=row.get("trx_rows_locked"),
                    trx_rows_modified=row.get("trx_rows_modified"),
                    trx_mysql_thread_id=row.get("trx_mysql_thread_id"),
                    trx_weight=row.get("trx_weight"),
                    trx_requested_lock_id=row.get("trx_requested_lock_id"),
                    trx_waited_for_lock_id=row.get("trx_waited_for_lock_id"),
                    duration_sec=round(duration_sec, 1) if duration_sec else None,
                ))
            return result
        except Exception as e:
            raise Exception(f"获取长事务失败: {e}")

    @staticmethod
    async def _mysql_80_transactions(conn: DbConnection, password: str,
                                      min_duration_sec: int = 10) -> List[TransactionInfo]:
        """MySQL 8.0+: performance_schema"""
        try:
            import aiomysql
            connection = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=5, charset='utf8mb4'
            )
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                sql = """
                    SELECT trx.THREAD_ID, trx.EVENT_ID, trx.NAMESPACE,
                           trx.STATE, trx.BEGIN_TIMESTAMP, trx.ACCESS_MODE,
                           trx.IS_READ_ONLY, trx.AUTOCOMMIT, trx.XID_FORMAT
                    FROM performance_schema.events_transactions_current trx
                    WHERE trx.STATE = 'ACTIVE'
                      AND trx.ACCESS_MODE = 'READ/WRITE'
                    ORDER BY trx.BEGIN_TIMESTAMP ASC
                """
                await cursor.execute(sql)
                rows = await cursor.fetchall()
            connection.close()

            result = []
            now = datetime.now()
            for row in rows:
                begin_ts = row.get("BEGIN_TIMESTAMP")
                duration_sec = None
                if begin_ts:
                    if isinstance(begin_ts, datetime):
                        duration_sec = (now - begin_ts).total_seconds()
                    else:
                        parsed = MonitorService._parse_datetime(str(begin_ts))
                        if parsed:
                            duration_sec = (now - parsed).total_seconds()

                if duration_sec is not None and duration_sec < min_duration_sec:
                    continue

                result.append(TransactionInfo(
                    thread_id=row.get("THREAD_ID"),
                    event_id=row.get("EVENT_ID"),
                    trx_state=row.get("STATE"),
                    trx_started=begin_ts if isinstance(begin_ts, datetime) else MonitorService._parse_datetime(str(begin_ts)),
                    duration_sec=round(duration_sec, 1) if duration_sec else None,
                ))
            return result
        except Exception:
            # 降级到 INNODB_TRX
            return await MonitorService._mysql_57_transactions(conn, password, min_duration_sec)

    # ============================
    # MySQL 锁信息
    # ============================

    @staticmethod
    async def get_mysql_locks(conn: DbConnection, password: str, version_num: int) -> Tuple[List[LockInfo], List[LockWaitInfo]]:
        """
        MySQL 锁信息
        - MySQL 8.0+: performance_schema.data_locks + data_lock_waits
        - MySQL 5.6/5.7: information_schema.INNODB_LOCKS + INNODB_LOCK_WAITS
        """
        if version_num >= 80000:
            return await MonitorService._mysql_80_locks(conn, password)
        else:
            return await MonitorService._mysql_57_locks(conn, password)

    @staticmethod
    async def _mysql_57_locks(conn: DbConnection, password: str) -> Tuple[List[LockInfo], List[LockWaitInfo]]:
        """MySQL 5.6/5.7: INNODB_LOCKS + INNODB_LOCK_WAITS"""
        locks = []
        waits = []
        try:
            import aiomysql
            connection = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=5, charset='utf8mb4'
            )
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                # 锁信息
                await cursor.execute("""
                    SELECT lock_id, lock_trx_id, lock_mode, lock_type,
                           lock_table, lock_index, lock_space, lock_page, lock_rec, lock_data
                    FROM information_schema.INNODB_LOCKS
                """)
                lock_rows = await cursor.fetchall()

                for row in lock_rows:
                    locks.append(LockInfo(
                        lock_id=row.get("lock_id"),
                        lock_trx_id=row.get("lock_trx_id"),
                        lock_mode=row.get("lock_mode"),
                        lock_type=row.get("lock_type"),
                        lock_table=row.get("lock_table"),
                        lock_index=row.get("lock_index"),
                        lock_space=row.get("lock_space"),
                        lock_page=row.get("lock_page"),
                        lock_rec=row.get("lock_rec"),
                        lock_data=row.get("lock_data"),
                    ))

                # 锁等待
                await cursor.execute("""
                    SELECT requesting_trx_id, blocking_trx_id,
                           requesting_lock_id, blocking_lock_id,
                           lock_type
                    FROM information_schema.INNODB_LOCK_WAITS
                """)
                wait_rows = await cursor.fetchall()

                for row in wait_rows:
                    waits.append(LockWaitInfo(
                        requesting_trx_id=row.get("requesting_trx_id"),
                        blocking_trx_id=row.get("blocking_trx_id"),
                        requesting_lock_id=row.get("requesting_lock_id"),
                        blocking_lock_id=row.get("blocking_lock_id"),
                        lock_mode=row.get("lock_type"),
                    ))
            connection.close()
        except Exception:
            pass
        return locks, waits

    @staticmethod
    async def _mysql_80_locks(conn: DbConnection, password: str) -> Tuple[List[LockInfo], List[LockWaitInfo]]:
        """MySQL 8.0+: performance_schema"""
        locks = []
        waits = []
        try:
            import aiomysql
            connection = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=5, charset='utf8mb4'
            )
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                # 锁信息
                await cursor.execute("""
                    SELECT ENGINE, OBJECT_SCHEMA, OBJECT_NAME, INDEX_NAME,
                           LOCK_TYPE, LOCK_MODE, LOCK_STATUS, LOCK_DATA,
                           THREAD_ID, EVENT_ID
                    FROM performance_schema.data_locks
                    WHERE LOCK_STATUS = 'GRANTED'
                    ORDER BY THREAD_ID, LOCK_DATA
                """)
                lock_rows = await cursor.fetchall()

                for row in lock_rows:
                    locks.append(LockInfo(
                        engine=row.get("ENGINE"),
                        object_schema=row.get("OBJECT_SCHEMA"),
                        object_name=row.get("OBJECT_NAME"),
                        index_name=row.get("INDEX_NAME"),
                        lock_type=row.get("LOCK_TYPE"),
                        lock_mode=row.get("LOCK_MODE"),
                        lock_status=row.get("LOCK_STATUS"),
                        lock_data=row.get("LOCK_DATA"),
                        thread_id=row.get("THREAD_ID"),
                        lock_id=row.get("INDEX_NAME"),
                    ))

                # 锁等待
                await cursor.execute("""
                    SELECT REQUESTING_ENGINE_TRANSACTION_ID, BLOCKING_ENGINE_TRANSACTION_ID,
                           REQUESTING_ENGINE_LOCK_ID, BLOCKING_ENGINE_LOCK_ID,
                           REQUESTING_ENGINE_THREAD_ID, BLOCKING_ENGINE_THREAD_ID
                    FROM performance_schema.data_lock_waits
                """)
                wait_rows = await cursor.fetchall()

                for row in wait_rows:
                    waits.append(LockWaitInfo(
                        requesting_trx_id=row.get("REQUESTING_ENGINE_TRANSACTION_ID"),
                        blocking_trx_id=row.get("BLOCKING_ENGINE_TRANSACTION_ID"),
                        requesting_lock_id=row.get("REQUESTING_ENGINE_LOCK_ID"),
                        blocking_lock_id=row.get("BLOCKING_ENGINE_LOCK_ID"),
                        requesting_thread_id=row.get("REQUESTING_ENGINE_THREAD_ID"),
                        blocking_thread_id=row.get("BLOCKING_ENGINE_THREAD_ID"),
                    ))
            connection.close()
        except Exception:
            pass
        return locks, waits

    # ============================
    # MySQL 死锁
    # ============================

    @staticmethod
    async def get_mysql_deadlocks(conn: DbConnection, password: str, version_num: int) -> List[DeadlockInfo]:
        """
        MySQL 死锁信息：解析 SHOW ENGINE INNODB STATUS
        MySQL 8.0+ 额外尝试 performance_schema
        """
        try:
            import aiomysql
            connection = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=5, charset='utf8mb4'
            )
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute("SHOW ENGINE INNODB STATUS")
                row = await cursor.fetchone()
            connection.close()

            if not row:
                return []
            # 兼容 DictCursor 和普通 cursor 两种返回格式
            if isinstance(row, dict):
                status_text = str(row.get("Status", "")) or ""
            elif isinstance(row, (list, tuple)) and len(row) >= 2:
                status_text = str(row[1]) if row[1] else ""
            else:
                status_text = str(row) if row else ""
            deadlocks = MonitorService._parse_innodb_status_deadlock(status_text)
            return deadlocks
        except Exception as e:
            # 权限不足或连接失败时返回空列表，不影响概览其他指标
            import logging
            import traceback
            logging.warning(f"获取 MySQL 死锁信息失败（已降级为空）: {conn.host}:{conn.port} - {e}\n{traceback.format_exc()}")
            return []

    @staticmethod
    def _parse_innodb_status_deadlock(status_text: str) -> List[DeadlockInfo]:
        """解析 SHOW ENGINE INNODB STATUS 中的 LATEST DETECTED DEADLOCK 段落"""
        deadlocks = []

        # 查找 LATEST DETECTED DEADLOCK
        pattern = r"LATEST DETECTED DEADLOCK\s*[-—]+\s*(.*?)(?=\n[A-Z][A-Z\s]{10,}:|\Z)"
        match = re.search(pattern, status_text, re.DOTALL | re.IGNORECASE)

        if not match:
            # 也尝试中文版本
            pattern_cn = r"最近检测到的死锁\s*[-—]+\s*(.*?)(?=\n[A-Z][A-Z\s]{10,}:|\Z)"
            match = re.search(pattern_cn, status_text, re.DOTALL | re.IGNORECASE)

        if match:
            deadlock_text = match.group(1).strip()
            info = DeadlockInfo(
                wait_graph=deadlock_text,
                raw_status=deadlock_text,
            )

            # 解析死锁中的两个事务
            # MySQL 死锁日志格式：
            # *** (1) TRANSACTION:
            # *** (1) HOLDS THE LOCK(S): ...
            # *** (1) WAITING FOR THIS LOCK TO BE GRANTED: ...
            # *** (2) TRANSACTION:
            # ...

            trx_blocks = re.split(r"\*\*\* \(\d+\) (TRANSACTION|HOLDS|WAITING FOR)", deadlock_text)
            if len(trx_blocks) > 1:
                # 提取事务信息
                trx_pattern = r"TRANSACTION\s+\d+,\s+((?:Thread|ID|Active|undo log entries).*?)(?=\*\*\*|\Z)"
                trx_matches = re.findall(trx_pattern, deadlock_text, re.DOTALL)

                if len(trx_matches) >= 2:
                    info.transaction_1 = trx_matches[0].strip()
                    info.transaction_2 = trx_matches[1].strip()

                # 查找 victim
                victim_pattern = r"WE ROLL BACK TRANSACTION\s+(\d+)"
                victim_match = re.search(victim_pattern, deadlock_text, re.IGNORECASE)
                if victim_match:
                    info.victim_transaction = f"Transaction {victim_match.group(1)} 被回滚"

            deadlocks.append(info)

        return deadlocks

    # ============================
    # MySQL 监控汇总
    # ============================

    @staticmethod
    async def get_mysql_stats(conn: DbConnection, password: str, version_num: int) -> Dict[str, Any]:
        """获取 MySQL 监控汇总指标"""
        try:
            import aiomysql
            connection = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=5, charset='utf8mb4'
            )
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                # 全局状态
                await cursor.execute("SHOW GLOBAL STATUS WHERE Variable_name IN (%s)")
                # 使用参数化但 values 要直接拼接，改为手动构造
                await cursor.execute("""
                    SHOW GLOBAL STATUS WHERE Variable_name IN (
                        'Threads_connected', 'Threads_running', 'Threads_cached',
                        'Max_used_connections', 'Connections', 'Slow_queries',
                        'Open_tables', 'Opened_tables', 'Uptime'
                    )
                """)
                status_rows = await cursor.fetchall()

                await cursor.execute("SHOW GLOBAL VARIABLES WHERE Variable_name IN ('max_connections', 'version')")
                var_rows = await cursor.fetchall()

            connection.close()

            status_map = {r.get("Variable_name"): r.get("Value") for r in status_rows}
            var_map = {r.get("Variable_name"): r.get("Value") for r in var_rows}

            return {
                "uptime_seconds": int(status_map.get("Uptime", 0)),
                "threads_connected": int(status_map.get("Threads_connected", 0)),
                "threads_running": int(status_map.get("Threads_running", 0)),
                "threads_cached": int(status_map.get("Threads_cached", 0)),
                "max_used_connections": int(status_map.get("Max_used_connections", 0)),
                "total_connections": int(status_map.get("Connections", 0)),
                "slow_query_count": int(status_map.get("Slow_queries", 0)),
                "open_tables": int(status_map.get("Open_tables", 0)),
                "opened_tables": int(status_map.get("Opened_tables", 0)),
                "max_connections": int(var_map.get("max_connections", 100)),
                "version": var_map.get("version", ""),
            }
        except Exception:
            return {}

    # ============================
    # PostgreSQL 监控
    # ============================

    @staticmethod
    async def get_pg_processes(conn: DbConnection, password: str, keyword: str = None) -> List[ProcessInfo]:
        """PostgreSQL 进程/会话列表"""
        try:
            import asyncpg
            connection = await asyncpg.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                database=conn.database or "postgres",
                timeout=5
            )
            rows = await connection.fetch("""
                SELECT pid, usename, client_addr, datname, state, query,
                       state_change, backend_start, xact_start, query_start,
                       backend_xmin, wait_event_type, wait_event
                FROM pg_stat_activity
                WHERE 1=1
                ORDER BY state_change DESC
            """)
            await connection.close()

            result = []
            for row in rows:
                query = row.get("query", "")
                if keyword and keyword.lower() not in str(query).lower():
                    continue

                result.append(ProcessInfo(
                    id=row.get("pid"),
                    user=row.get("usename"),
                    host=str(row.get("client_addr")) if row.get("client_addr") else "local",
                    database=row.get("datname"),
                    command=row.get("state") or "unknown",
                    state=str(row.get("wait_event")) if row.get("wait_event") else None,
                    info=query if query else None,
                    time=int((datetime.now() - (row.get("query_start") or datetime.now())).total_seconds()) if row.get("query_start") else None,
                ))
            return result
        except Exception as e:
            raise Exception(f"获取 PostgreSQL 进程失败: {e}")

    @staticmethod
    async def get_pg_sessions(conn: DbConnection, password: str, keyword: str = None) -> List[SessionInfo]:
        """PostgreSQL 活跃会话"""
        try:
            import asyncpg
            connection = await asyncpg.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                database=conn.database or "postgres",
                timeout=5
            )
            rows = await connection.fetch("""
                SELECT pid, usename, client_addr, datname, state, query,
                       wait_event_type, wait_event, backend_type, usesysid
                FROM pg_stat_activity
                WHERE state IS NOT NULL
                ORDER BY state_change DESC
            """)
            await connection.close()

            result = []
            for row in rows:
                query = row.get("query", "")
                if keyword and keyword.lower() not in str(query).lower():
                    continue

                result.append(SessionInfo(
                    id=row.get("pid"),
                    user=row.get("usename"),
                    host=str(row.get("client_addr")) if row.get("client_addr") else "local",
                    database=row.get("datname"),
                    command=row.get("state"),
                    state=str(row.get("wait_event")) if row.get("wait_event") else None,
                    current_sql=query if query else None,
                ))
            return result
        except Exception as e:
            raise Exception(f"获取 PostgreSQL 会话失败: {e}")

    @staticmethod
    async def get_pg_transactions(conn: DbConnection, password: str, min_duration_sec: int = 10) -> List[TransactionInfo]:
        """PostgreSQL 长事务"""
        try:
            import asyncpg
            connection = await asyncpg.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                database=conn.database or "postgres",
                timeout=5
            )
            rows = await connection.fetch("""
                SELECT pid, state, xact_start, query_start, backend_start,
                       query, usename, datname
                FROM pg_stat_activity
                WHERE state IS NOT NULL
                  AND xact_start IS NOT NULL
                  AND state NOT IN ('idle')
                ORDER BY xact_start ASC
            """)
            await connection.close()

            result = []
            now = datetime.now()
            for row in rows:
                xact_start = row.get("xact_start")
                duration_sec = None
                if xact_start:
                    if isinstance(xact_start, datetime):
                        duration_sec = (now - xact_start).total_seconds()
                    else:
                        duration_sec = (now - xact_start).total_seconds()

                if duration_sec is not None and duration_sec >= min_duration_sec:
                    result.append(TransactionInfo(
                        trx_mysql_thread_id=row.get("pid"),
                        trx_state=row.get("state"),
                        trx_started=xact_start if isinstance(xact_start, datetime) else None,
                        duration_sec=round(duration_sec, 1),
                    ))
            return result
        except Exception as e:
            raise Exception(f"获取 PostgreSQL 长事务失败: {e}")

    @staticmethod
    async def get_pg_locks(conn: DbConnection, password: str) -> Tuple[List[LockInfo], List[LockWaitInfo]]:
        """PostgreSQL 锁信息"""
        locks = []
        waits = []
        try:
            import asyncpg
            connection = await asyncpg.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                database=conn.database or "postgres",
                timeout=5
            )
            rows = await connection.fetch("""
                SELECT l.locktype, l.relation, l.page, l.tuple, l.virtualxid,
                       l.transactionid, l.classid, l.objid, l.objsubid,
                       l.virtualtransaction, l.pid, l.mode, l.granted,
                       l.fastpath, a.usename, a.datname
                FROM pg_locks l
                LEFT JOIN pg_stat_activity a ON l.pid = a.pid
                ORDER BY l.granted, l.pid
            """)
            await connection.close()

            for row in rows:
                lock = LockInfo(
                    lock_type=row.get("locktype"),
                    lock_mode=row.get("mode"),
                    lock_data=str(row.get("relation")) if row.get("relation") else None,
                    lock_trx_id=row.get("transactionid"),
                    # PostgreSQL 特有
                    lock_space=row.get("classid"),
                    lock_page=row.get("page"),
                    lock_rec=row.get("objid"),
                )
                locks.append(lock)

                if not row.get("granted"):
                    waits.append(LockWaitInfo(
                        requesting_thread_id=row.get("pid"),
                        blocking_lock_id=row.get("virtualtransaction"),
                        lock_mode=row.get("mode"),
                    ))
        except Exception:
            pass
        return locks, waits

    @staticmethod
    async def get_pg_slow_queries(conn: DbConnection, password: str, min_time_sec: float = 1.0) -> List[SlowQueryInfo]:
        """PostgreSQL 慢查询（需要 pg_stat_statements 扩展）"""
        try:
            import asyncpg
            connection = await asyncpg.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                database=conn.database or "postgres",
                timeout=5
            )
            rows = await connection.fetch("""
                SELECT query, calls, total_exec_time, min_exec_time,
                       max_exec_time, mean_exec_time, stddev_exec_time,
                       rows, shared_blks_hit, shared_blks_read
                FROM pg_stat_statements
                WHERE total_exec_time >= $1
                ORDER BY total_exec_time DESC
                LIMIT 100
            """, min_time_sec * 1000)
            await connection.close()

            result = []
            for row in rows:
                result.append(SlowQueryInfo(
                    sql_text=row.get("query"),
                    query_time_sec=round(row.get("mean_exec_time", 0) / 1000, 3),
                    count=row.get("calls"),
                    rows_sent=row.get("rows"),
                ))
            return result
        except Exception:
            return []

    # ============================
    # MongoDB 监控
    # ============================

    @staticmethod
    async def get_mongo_current_ops(conn: DbConnection, password: str, keyword: str = None) -> List[ProcessInfo]:
        """MongoDB 当前操作"""
        try:
            from motor.motor_asyncio import AsyncIOMotorClient
            uri = f"mongodb://{conn.username}:{password}@{conn.host}:{conn.port}" if conn.username else f"mongodb://{conn.host}:{conn.port}"
            client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)
            db = client[conn.database or "admin"]

            ops = []
            async for op in db.admin.aggregate([
                {"$currentOp": {"allUsers": True, "idleConnections": False}}
            ]):
                query = op.get("command", {}) or {}
                op_desc = str(query)
                if keyword and keyword.lower() not in op_desc.lower():
                    continue
                ops.append(ProcessInfo(
                    id=op.get("desc"),
                    user=op.get("user"),
                    host=op.get("client"),
                    database=op.get("ns"),
                    command=op.get("op"),
                    state=op.get("msg"),
                    time=op.get("microsecs_running", 0) // 1000000 if op.get("microsecs_running") else None,
                    info=op_desc,
                ))
            client.close()
            return ops
        except Exception as e:
            raise Exception(f"获取 MongoDB 当前操作失败: {e}")

    # ============================
    # Redis 监控
    # ============================

    @staticmethod
    async def get_redis_clients(conn: DbConnection, password: str, keyword: str = None) -> List[ProcessInfo]:
        """Redis 客户端连接"""
        try:
            import redis.asyncio as aioredis
            r = aioredis.Redis(host=conn.host, port=conn.port, password=password or None, decode_responses=True)
            info = await r.info("clients")
            await r.aclose()

            clients = info.get("connected_clients", 0)
            # 获取当前客户端列表
            r2 = aioredis.Redis(host=conn.host, port=conn.port, password=password or None, decode_responses=True)
            raw = await r2.client_list()
            await r2.aclose()

            result = []
            for c in raw:
                if keyword:
                    haystack = f"{c.get('addr', '')} {c.get('cmd', '')} {c.get('lib-name', '')}".lower()
                    if keyword.lower() not in haystack:
                        continue
                result.append(ProcessInfo(
                    id=int(c.get("id", 0)) if c.get("id") else None,
                    user=c.get("user", "default"),
                    host=c.get("addr"),
                    command=c.get("cmd"),
                    state=c.get("flags"),
                    time=int(c.get("idle", 0)) if c.get("idle") else None,
                    info=c.get("cmd"),
                    rows_sent=int(c.get("tot-sent-bytes", 0)) if c.get("tot-sent-bytes") else None,
                ))
            return result
        except Exception as e:
            raise Exception(f"获取 Redis 客户端失败: {e}")

    @staticmethod
    async def get_redis_info(conn: DbConnection, password: str) -> Dict[str, Any]:
        """Redis 基本信息"""
        try:
            import redis.asyncio as aioredis
            r = aioredis.Redis(host=conn.host, port=conn.port, password=password or None, decode_responses=True)
            info = await r.info()
            await r.aclose()
            return {
                "version": info.get("redis_version", ""),
                "uptime_seconds": info.get("uptime_in_seconds", 0),
                "connected_clients": info.get("connected_clients", 0),
                "max_clients": info.get("maxclients", 10000),
                "used_memory_human": info.get("used_memory_human", ""),
                "cmdstat": info.get("cmdstat", {}),
            }
        except Exception:
            return {}

    # ============================
    # 统一入口
    # ============================

    @classmethod
    async def get_processes(cls, conn: DbConnection, password: str,
                             db_type: str, keyword: str = None) -> List[ProcessInfo]:
        """统一入口：获取进程/连接列表"""
        db_type = db_type.lower()
        if db_type == "mysql":
            return await cls.get_mysql_processes(conn, password, keyword)
        elif db_type == "postgresql":
            return await cls.get_pg_processes(conn, password, keyword)
        elif db_type == "mongodb":
            return await cls.get_mongo_current_ops(conn, password, keyword)
        elif db_type == "redis":
            return await cls.get_redis_clients(conn, password, keyword)
        else:
            raise Exception(f"不支持的数据库类型: {db_type}")

    @classmethod
    async def get_sessions(cls, conn: DbConnection, password: str,
                            db_type: str, version_num: int = 50700,
                            keyword: str = None, state_filter: str = None) -> List[SessionInfo]:
        """统一入口：获取活跃会话"""
        db_type = db_type.lower()
        if db_type == "mysql":
            return await cls.get_mysql_sessions(conn, password, version_num, keyword, state_filter)
        elif db_type == "postgresql":
            return await cls.get_pg_sessions(conn, password, keyword)
        else:
            return []

    @classmethod
    async def get_transactions(cls, conn: DbConnection, password: str,
                                 db_type: str, version_num: int = 50700,
                                 min_duration_sec: int = 10) -> List[TransactionInfo]:
        """统一入口：获取长事务"""
        db_type = db_type.lower()
        if db_type == "mysql":
            return await cls.get_mysql_transactions(conn, password, version_num, min_duration_sec)
        elif db_type == "postgresql":
            return await cls.get_pg_transactions(conn, password, min_duration_sec)
        else:
            return []

    @classmethod
    async def get_locks(cls, conn: DbConnection, password: str,
                         db_type: str, version_num: int = 50700) -> Tuple[List[LockInfo], List[LockWaitInfo]]:
        """统一入口：获取锁信息"""
        db_type = db_type.lower()
        if db_type == "mysql":
            return await cls.get_mysql_locks(conn, password, version_num)
        elif db_type == "postgresql":
            return await cls.get_pg_locks(conn, password)
        else:
            return [], []

    @classmethod
    async def get_deadlocks(cls, conn: DbConnection, password: str,
                              db_type: str, version_num: int = 50700) -> List[DeadlockInfo]:
        """统一入口：获取死锁信息"""
        db_type = db_type.lower()
        if db_type == "mysql":
            return await cls.get_mysql_deadlocks(conn, password, version_num)
        else:
            return []

    @classmethod
    async def get_slow_queries(cls, conn: DbConnection, password: str,
                                 db_type: str, version_num: int = 50700,
                                 min_time_sec: float = 1.0, limit: int = 100) -> List[SlowQueryInfo]:
        """统一入口：获取慢查询"""
        db_type = db_type.lower()
        if db_type == "mysql":
            return await cls.get_mysql_slow_queries(conn, password, version_num, min_time_sec, limit)
        elif db_type == "postgresql":
            return await cls.get_pg_slow_queries(conn, password, min_time_sec)
        else:
            return []
