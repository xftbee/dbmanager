"""
数据归档服务
自己实现：分批 SELECT + INSERT + DELETE，无外部依赖
"""
import asyncio
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from core.sql_safety import quote_ident, validate_identifier, validate_where_condition
from models.connection import DbConnection


class ArchiveService:
    """数据归档服务"""

    # 内存中的任务状态（生产环境建议存 DB 或 Redis）
    _tasks: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def _gen_task_id() -> str:
        return f"ARCH_{uuid.uuid4().hex[:12].upper()}"

    @staticmethod
    async def get_tables(conn: DbConnection, password: str, database: str) -> List[Dict[str, Any]]:
        """获取数据库中的所有表"""
        import aiomysql

        database = validate_identifier(database, "库名")
        _db = quote_ident(database)
        connection = await aiomysql.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            db=database, connect_timeout=10
        )
        async with connection.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute(f"SHOW TABLE STATUS FROM {_db}")
            tables = await cursor.fetchall()

            # 获取每个表的列信息
            for t in tables:
                table_name = t.get("Name")
                await cursor.execute(f"SHOW COLUMNS FROM {_db}.{quote_ident(table_name)}")
                columns = await cursor.fetchall()
                t["columns"] = columns

        connection.close()
        return tables

    @staticmethod
    async def get_table_columns(conn: DbConnection, password: str, database: str, table: str) -> List[Dict[str, Any]]:
        """获取表的列信息"""
        import aiomysql

        database = validate_identifier(database, "库名")
        table = validate_identifier(table, "表名")
        connection = await aiomysql.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            db=database, connect_timeout=10
        )
        async with connection.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute(f"SHOW COLUMNS FROM {quote_ident(database)}.{quote_ident(table)}")
            columns = await cursor.fetchall()
        connection.close()
        return columns

    @staticmethod
    def _get_primary_key(conn: DbConnection, password: str, database: str, table: str) -> Optional[str]:
        """同步获取主键名（需要同步执行）"""
        import aiomysql

        try:
            connection = aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                db=database, connect_timeout=10
            )
            with connection.cursor() as cursor:
                cursor.execute(
                    f"SHOW INDEX FROM {quote_ident(database)}.{quote_ident(table)} "
                    f"WHERE Key_name = 'PRIMARY'"
                )
                result = cursor.fetchone()
            connection.close()
            if result:
                return result[4]  # Column_name 列
        except Exception:
            pass
        return None

    @staticmethod
    async def preview_archive(
        conn: DbConnection,
        password: str,
        source_database: str,
        source_table: str,
        dest_database: Optional[str],
        dest_table: Optional[str],
        time_column: str,
        condition: Optional[str],
        max_rows: int = 100000,
        batch_size: int = 1000
    ) -> Dict[str, Any]:
        """预览归档：预估行数和样本数据"""
        import aiomysql

        dest_database = dest_database or source_database
        dest_table = dest_table or f"{source_table}_archive"

        # 安全：标识符统一校验 + 反引号转义，避免 `t` UNION SELECT ... 逃逸
        _st = quote_ident(validate_identifier(source_table, "源表名"))
        _tc = quote_ident(validate_identifier(time_column, "时间列"))

        # 构建 WHERE 条件（安全：禁止堆叠语句/注释截断/UNION 取值）
        where_clause = ""
        if condition:
            where_clause = f" WHERE {validate_where_condition(condition)}"

        connection = await aiomysql.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            db=source_database, connect_timeout=10
        )

        async with connection.cursor(aiomysql.DictCursor) as cursor:
            # 1. 获取总行数
            count_sql = f"SELECT COUNT(*) as cnt FROM {_st}{where_clause}"
            await cursor.execute(count_sql)
            count_row = await cursor.fetchone()
            estimated_rows = min(count_row.get("cnt", 0), max_rows)

            # 2. 获取时间范围
            try:
                await cursor.execute(
                    f"SELECT MIN({_tc}) as min_t, MAX({_tc}) as max_t "
                    f"FROM {_st}{where_clause}"
                )
                time_range_row = await cursor.fetchone()
                time_range = {
                    "min": str(time_range_row.get("min_t", "")),
                    "max": str(time_range_row.get("max_t", ""))
                }
            except Exception:
                time_range = None

            # 3. 获取样本数据（前5条）
            sample_sql = (
                f"SELECT * FROM {_st}{where_clause} "
                f"ORDER BY {_tc} LIMIT 5"
            )
            await cursor.execute(sample_sql)
            sample_rows = await cursor.fetchall()
            # 转换 datetime 等不可序列化类型
            sample_rows = [
                {k: str(v) if isinstance(v, (datetime,)) else v for k, v in row.items()}
                for row in sample_rows
            ]

            # 4. 获取主键
            primary_key = ArchiveService._get_primary_key(conn, password, source_database, source_table)

        connection.close()

        batch_count = (estimated_rows + batch_size - 1) // batch_size

        return {
            "source_table": source_table,
            "dest_table": dest_table,
            "estimated_rows": estimated_rows,
            "batch_count": batch_count,
            "sample_rows": sample_rows,
            "primary_key": primary_key,
            "time_range": time_range
        }

    @staticmethod
    async def run_archive(
        conn: DbConnection,
        password: str,
        source_database: str,
        source_table: str,
        dest_database: Optional[str],
        dest_table: Optional[str],
        time_column: str,
        condition: Optional[str],
        max_rows: int = 100000,
        batch_size: int = 1000,
        delete_after: bool = False
    ) -> Dict[str, Any]:
        """
        执行归档任务
        - 分批 SELECT + INSERT
        - 可选删除源数据
        - 失败3次跳过该批次
        """
        import aiomysql

        dest_database = dest_database or source_database
        dest_table = dest_table or f"{source_table}_archive"
        task_id = ArchiveService._gen_task_id()

        # 安全：标识符统一校验 + 反引号转义（此方法会执行 DELETE / DROP TABLE）
        _st = quote_ident(validate_identifier(source_table, "源表名"))
        _dd = quote_ident(validate_identifier(dest_database, "目标库名"))
        _dt = quote_ident(validate_identifier(dest_table, "目标表名"))
        _tc = quote_ident(validate_identifier(time_column, "时间列"))

        # 初始化任务状态
        ArchiveService._tasks[task_id] = {
            "task_id": task_id,
            "status": "running",
            "source_table": source_table,
            "dest_table": dest_table,
            "total_rows": 0,
            "archived_rows": 0,
            "deleted_rows": 0,
            "current_batch": 0,
            "total_batches": 0,
            "progress_pct": 0.0,
            "started_at": datetime.now(),
            "updated_at": datetime.now(),
            "completed_at": None,
            "error_message": None,
            "batches": []
        }

        # 构建 WHERE 条件（安全：禁止堆叠语句/注释截断/UNION 取值）
        where_clause = ""
        if condition:
            where_clause = f" WHERE {validate_where_condition(condition)}"

        connection = await aiomysql.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            db=source_database, connect_timeout=60
        )

        try:
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                # 1. 获取总行数
                await cursor.execute(f"SELECT COUNT(*) as cnt FROM {_st}{where_clause}")
                count_row = await cursor.fetchone()
                total_rows = min(count_row.get("cnt", 0), max_rows)
                total_batches = (total_rows + batch_size - 1) // batch_size

                ArchiveService._tasks[task_id]["total_rows"] = total_rows
                ArchiveService._tasks[task_id]["total_batches"] = total_batches

                # 2. 确保目标表存在（与源表同结构）
                await cursor.execute(f"SHOW CREATE TABLE {_st}")
                create_result = await cursor.fetchone()
                if create_result:
                    create_sql = create_result.get("Create Table", "")
                    # 替换表名创建归档表
                    create_archive = create_sql.replace(_st, _dt)
                    try:
                        await cursor.execute(f"DROP TABLE IF EXISTS {_dd}.{_dt}")
                        await cursor.execute(create_archive)
                    except Exception as e:
                        # 目标表可能已存在，忽略
                        pass

                await connection.commit()

                if total_rows == 0:
                    ArchiveService._tasks[task_id]["status"] = "completed"
                    ArchiveService._tasks[task_id]["progress_pct"] = 100.0
                    ArchiveService._tasks[task_id]["completed_at"] = datetime.now()
                    return ArchiveService._tasks[task_id]

                # 3. 分批归档
                archived = 0
                batch_num = 0
                delete_order_columns: List[str] = []
                max_attempts = 3

                while archived < total_rows:
                    batch_num += 1
                    batch_start = time.time()
                    batch_attempts = 0
                    batch_success = False

                    # 获取主键列（用于 DELETE）
                    if not delete_order_columns:
                        await cursor.execute(
                            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.STATISTICS "
                            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s "
                            "AND INDEX_NAME='PRIMARY' ORDER BY SEQ_IN_INDEX",
                            (source_database, source_table)
                        )
                        pk_rows = await cursor.fetchall()
                        delete_order_columns = [r["COLUMN_NAME"] for r in pk_rows]

                    # 读取一批数据
                    while batch_attempts < max_attempts:
                        try:
                            select_sql = (
                                f"SELECT * FROM {_st}{where_clause} "
                                f"ORDER BY {_tc} LIMIT {int(batch_size)}"
                            )
                            await cursor.execute(select_sql)
                            rows = await cursor.fetchall()
                            if not rows:
                                batch_success = True
                                break

                            # 获取列名
                            if rows and not delete_order_columns:
                                delete_order_columns = list(rows[0].keys())

                            # 批量插入
                            if rows:
                                placeholders = ", ".join(["%s"] * len(rows[0]))
                                columns = ", ".join(quote_ident(c) for c in rows[0].keys())
                                values = [
                                    tuple(v for v in row.values())
                                    for row in rows
                                ]

                                insert_sql = (
                                    f"INSERT INTO {_dd}.{_dt} "
                                    f"({columns}) VALUES ({placeholders})"
                                )
                                await cursor.executemany(insert_sql, values)

                            batch_success = True
                            break

                        except Exception as e:
                            batch_attempts += 1
                            if batch_attempts >= max_attempts:
                                error_msg = f"批次 {batch_num} 失败 {max_attempts} 次，跳过: {str(e)}"
                                ArchiveService._tasks[task_id]["batches"].append({
                                    "batch": batch_num,
                                    "status": "failed",
                                    "error": error_msg
                                })
                            else:
                                await asyncio.sleep(0.5 * batch_attempts)

                    if batch_success:
                        archived += len(rows) if 'rows' in dir() else batch_size
                        archived = min(archived, total_rows)
                        ArchiveService._tasks[task_id]["archived_rows"] = archived
                        ArchiveService._tasks[task_id]["current_batch"] = batch_num
                        ArchiveService._tasks[task_id]["progress_pct"] = round(
                            archived / total_rows * 100, 2
                        ) if total_rows > 0 else 100.0
                        ArchiveService._tasks[task_id]["updated_at"] = datetime.now()

                        batch_duration = time.time() - batch_start
                        ArchiveService._tasks[task_id]["batches"].append({
                            "batch": batch_num,
                            "status": "success",
                            "rows": len(rows) if 'rows' in dir() else 0,
                            "duration_sec": round(batch_duration, 2)
                        })

                    # 避免查询空结果导致无限循环
                    if not batch_success and 'rows' in dir() and not rows:
                        break

                # 4. 删除源数据（可选）
                deleted_rows = 0
                if delete_after and archived > 0:
                    # 只删除已归档的数据
                    if delete_order_columns:
                        pk_col = delete_order_columns[0]
                        # 获取已归档的主键值
                        await cursor.execute(
                            f"SELECT {quote_ident(pk_col)} FROM {_dd}.{_dt} "
                            f"ORDER BY {quote_ident(pk_col)} LIMIT {int(archived)}"
                        )
                        archived_pks = await cursor.fetchall()
                        if archived_pks:
                            pk_values = [r[pk_col] for r in archived_pks]
                            placeholders = ", ".join(["%s"] * len(pk_values))
                            delete_sql = (
                                f"DELETE FROM {_st} WHERE {quote_ident(pk_col)} IN ({placeholders})"
                            )
                            await cursor.execute(delete_sql, pk_values)
                            deleted_rows = cursor.rowcount
                            ArchiveService._tasks[task_id]["deleted_rows"] = deleted_rows

                await connection.commit()

        except Exception as e:
            ArchiveService._tasks[task_id]["status"] = "failed"
            ArchiveService._tasks[task_id]["error_message"] = str(e)
            ArchiveService._tasks[task_id]["updated_at"] = datetime.now()

        finally:
            connection.close()

        # 更新最终状态
        task = ArchiveService._tasks[task_id]
        if task["status"] == "running":
            task["status"] = "completed"
            task["progress_pct"] = 100.0
            task["completed_at"] = datetime.now()

        return ArchiveService._tasks[task_id]

    @staticmethod
    def get_task_status(task_id: str) -> Optional[Dict[str, Any]]:
        """查询归档任务状态"""
        return ArchiveService._tasks.get(task_id)

    @staticmethod
    async def cancel_archive(task_id: str) -> Dict[str, Any]:
        """取消归档任务"""
        task = ArchiveService._tasks.get(task_id)
        if not task:
            return {"success": False, "message": f"任务 {task_id} 不存在"}

        if task["status"] == "completed":
            return {"success": False, "message": "任务已完成，无法取消"}

        task["status"] = "cancelled"
        task["updated_at"] = datetime.now()
        return {"success": True, "message": "任务已取消", "task": task}
