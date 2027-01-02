"""
数据归档服务
自己实现：分批 SELECT + INSERT + DELETE，无外部依赖

2027-01 加固：
- 任务状态落 `ops_tasks` 表（`services/ops_task_service.py`），不再用进程内字典 ——
  重启后遗留任务标 `interrupted`，多 worker 可见/可取消。
- 归档改为后台执行（立即返回 running），进度走状态接口查询。
- 批次连续失败 3 次直接终止并置 failed（旧实现在此会重复同一批 → 死循环）。
"""
import asyncio
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from core.sql_safety import quote_ident, validate_identifier, validate_where_condition
from models.connection import DbConnection
from services.change_service import ChangeService
from services.ops_task_service import OpsTaskService


class ArchiveService:
    """数据归档服务"""

    # 本进程内的运行句柄（用于防止任务被 GC）；状态本身在 ops_tasks 表
    _runners: Dict[str, asyncio.Task] = {}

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
        delete_after: bool = False,
        instance_id: Optional[int] = None,
        instance_name: Optional[str] = None,
        started_by: Optional[int] = None,
        started_by_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """启动归档任务：校验参数 → 落任务表 → 后台执行，立即返回任务快照（status=running）。

        进度/结果通过 `/ops/{id}/archive/status/{task_id}` 查询（读库，多 worker 可见）。
        标识符 / condition 非法抛 SqlSafetyError（调用方映射 400）。
        """
        dest_database = dest_database or source_database
        dest_table = dest_table or f"{source_table}_archive"

        # 安全：标识符统一校验 + 条件黑白名单（真正执行前再校验一次，纵深防御）
        validate_identifier(source_database, "源库名")
        validate_identifier(source_table, "源表名")
        validate_identifier(dest_database, "目标库名")
        validate_identifier(dest_table, "目标表名")
        validate_identifier(time_column, "时间列")
        if condition:
            validate_where_condition(condition)

        task_id = ArchiveService._gen_task_id()
        inst_id = int(instance_id or getattr(conn, "id", 0) or 0)
        params = {
            "source_database": source_database,
            "source_table": source_table,
            "dest_database": dest_database,
            "dest_table": dest_table,
            "time_column": time_column,
            "condition": condition or "",
            "max_rows": int(max_rows),
            "batch_size": int(batch_size),
            "delete_after": bool(delete_after),
        }
        await OpsTaskService.create_task(
            task_id=task_id, kind="archive", instance_id=inst_id,
            instance_name=instance_name or getattr(conn, "name", None),
            started_by=started_by, started_by_name=started_by_name,
            database_name=source_database, table_name=source_table,
            status="running", phase="running", params=params, state={"batches": []},
        )

        # 后台执行：把连接参数取值后再启动，避免依赖请求会话的 ORM 对象
        runner = asyncio.create_task(ArchiveService._execute_archive(
            task_id,
            getattr(conn, "host", ""), getattr(conn, "port", 3306),
            getattr(conn, "username", ""), password,
            source_database, source_table, dest_database, dest_table,
            time_column, condition, int(max_rows), int(batch_size), bool(delete_after),
        ))
        ArchiveService._runners[task_id] = runner
        runner.add_done_callback(lambda _t, tid=task_id: ArchiveService._runners.pop(tid, None))

        return (await OpsTaskService.get_task(task_id, kind="archive")) or {
            "task_id": task_id, "kind": "archive", "instance_id": inst_id,
            "status": "running", "progress_pct": 0.0,
        }

    @staticmethod
    async def _execute_archive(
        task_id: str,
        host: str,
        port: int,
        username: str,
        password: str,
        source_database: str,
        source_table: str,
        dest_database: str,
        dest_table: str,
        time_column: str,
        condition: Optional[str],
        max_rows: int,
        batch_size: int,
        delete_after: bool,
    ) -> None:
        """后台执行归档（进度写 ops_tasks + 心跳；每批开始前检查取消标志）。"""
        import aiomysql

        _st = quote_ident(validate_identifier(source_table, "源表名"))
        _dd = quote_ident(validate_identifier(dest_database, "目标库名"))
        _dt = quote_ident(validate_identifier(dest_table, "目标表名"))
        _tc = quote_ident(validate_identifier(time_column, "时间列"))
        where_clause = ""
        if condition:
            where_clause = f" WHERE {validate_where_condition(condition)}"

        total_rows = 0
        total_batches = 0
        archived = 0
        deleted_rows = 0
        batches: List[Dict[str, Any]] = []
        connection = None
        try:
            connection = await aiomysql.connect(
                host=host, port=port, user=username, password=password,
                db=source_database, connect_timeout=60
            )
        except Exception as e:  # noqa: BLE001
            await OpsTaskService.update_task(
                task_id, status="failed", error_message=f"连接数据库失败: {e}"[:500],
                completed_at=datetime.now(), heartbeat_at=datetime.now(),
                only_if_active=True,
            )
            return

        try:
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                # 1. 总行数
                await cursor.execute(f"SELECT COUNT(*) as cnt FROM {_st}{where_clause}")
                count_row = await cursor.fetchone()
                total_rows = min(int((count_row or {}).get("cnt", 0) or 0), int(max_rows))
                total_batches = (total_rows + int(batch_size) - 1) // int(batch_size)
                await OpsTaskService.update_task(
                    task_id, total_rows=total_rows, total_batches=total_batches,
                    heartbeat_at=datetime.now(), only_if_active=True,
                )

                # 2. 确保目标表存在（与源表同结构；沿用原实现：先 DROP 再建）
                await cursor.execute(f"SHOW CREATE TABLE {_st}")
                create_result = await cursor.fetchone()
                if create_result:
                    create_sql = create_result.get("Create Table", "")
                    create_archive = create_sql.replace(_st, _dt)
                    try:
                        await cursor.execute(f"DROP TABLE IF EXISTS {_dd}.{_dt}")
                        await cursor.execute(create_archive)
                    except Exception:
                        # 目标表可能已存在，忽略
                        pass
                await connection.commit()

                if total_rows == 0:
                    await OpsTaskService.update_task(
                        task_id, status="completed", progress_pct=100.0,
                        completed_at=datetime.now(), heartbeat_at=datetime.now(),
                        only_if_active=True,
                    )
                    return

                # 3. 分批归档
                batch_num = 0
                max_attempts = 3

                while archived < total_rows:
                    # 取消检查读库：本进程或别的 worker 发起的取消都能感知
                    cur_task = await OpsTaskService.get_task(task_id, kind="archive")
                    if cur_task and cur_task["status"] in ("cancelling", "cancelled"):
                        await OpsTaskService.update_task(
                            task_id, status="cancelled", error_message="用户手动取消",
                            completed_at=datetime.now(), heartbeat_at=datetime.now(),
                            only_if_active=True,
                        )
                        return

                    batch_num += 1
                    batch_start = time.time()
                    batch_attempts = 0
                    batch_success = False
                    rows = None

                    while batch_attempts < max_attempts:
                        try:
                            await cursor.execute(
                                f"SELECT * FROM {_st}{where_clause} "
                                f"ORDER BY {_tc} LIMIT {int(batch_size)}"
                            )
                            rows = await cursor.fetchall()
                            if not rows:
                                batch_success = True
                                break

                            placeholders = ", ".join(["%s"] * len(rows[0]))
                            columns = ", ".join(quote_ident(c) for c in rows[0].keys())
                            values = [tuple(r.values()) for r in rows]
                            await cursor.executemany(
                                f"INSERT INTO {_dd}.{_dt} ({columns}) VALUES ({placeholders})",
                                values,
                            )
                            batch_success = True
                            break
                        except Exception as e:  # noqa: BLE001
                            batch_attempts += 1
                            if batch_attempts >= max_attempts:
                                batches.append({
                                    "batch": batch_num, "status": "failed",
                                    "error": f"批次 {batch_num} 失败 {max_attempts} 次: {str(e)[:200]}",
                                })
                            else:
                                await asyncio.sleep(0.5 * batch_attempts)

                    if not batch_success:
                        # 旧实现在这里会回到 while 头重复同一批（archived 不增）→ 死循环；
                        # 现在直接失败收尾，把错误留在任务上
                        last_err = batches[-1]["error"] if batches else ""
                        await OpsTaskService.update_task(
                            task_id, status="failed",
                            error_message=f"归档批次连续失败，已终止: {last_err}"[:500],
                            state_patch={"batches": batches[-50:]},
                            completed_at=datetime.now(), heartbeat_at=datetime.now(),
                            only_if_active=True,
                        )
                        return

                    if rows:
                        archived = min(archived + len(rows), total_rows)
                        batch_duration = time.time() - batch_start
                        batches.append({
                            "batch": batch_num, "status": "success",
                            "rows": len(rows), "duration_sec": round(batch_duration, 2),
                        })
                        await OpsTaskService.update_task(
                            task_id, processed_rows=archived, current_batch=batch_num,
                            progress_pct=round(archived / total_rows * 100, 2) if total_rows > 0 else 100.0,
                            state_patch={"batches": batches[-50:]},
                            heartbeat_at=datetime.now(), only_if_active=True,
                        )
                        # 删除模式每批提交一次，避免长事务
                        if delete_after:
                            await connection.commit()
                    else:
                        break

                # 4. 删除源数据（可选，只删已归档的主键）
                if delete_after and archived > 0:
                    await cursor.execute(
                        "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.STATISTICS "
                        "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s "
                        "AND INDEX_NAME='PRIMARY' ORDER BY SEQ_IN_INDEX",
                        (source_database, source_table),
                    )
                    pk_rows = await cursor.fetchall()
                    pk_cols = [r["COLUMN_NAME"] for r in pk_rows]
                    if pk_cols:
                        pk_col = pk_cols[0]
                        await cursor.execute(
                            f"SELECT {quote_ident(pk_col)} FROM {_dd}.{_dt} "
                            f"ORDER BY {quote_ident(pk_col)} LIMIT {int(archived)}"
                        )
                        archived_pks = await cursor.fetchall()
                        if archived_pks:
                            pk_values = [r[pk_col] for r in archived_pks]
                            placeholders = ", ".join(["%s"] * len(pk_values))
                            await cursor.execute(
                                f"DELETE FROM {_st} WHERE {quote_ident(pk_col)} IN ({placeholders})",
                                pk_values,
                            )
                            deleted_rows = cursor.rowcount or 0
                            await OpsTaskService.update_task(
                                task_id, deleted_rows=deleted_rows,
                                heartbeat_at=datetime.now(), only_if_active=True,
                            )

                await connection.commit()

            await OpsTaskService.update_task(
                task_id, status="completed", progress_pct=100.0,
                processed_rows=archived, deleted_rows=deleted_rows,
                state_patch={"batches": batches[-50:]},
                completed_at=datetime.now(), heartbeat_at=datetime.now(),
                only_if_active=True,
            )
            task = await OpsTaskService.get_task(task_id, kind="archive")
            if task and task.get("status") == "completed":
                await ChangeService.record_change(
                    "manual",
                    f"数据归档完成：{source_database}.{source_table} → {dest_database}.{dest_table}",
                    instance_id=task.get("instance_id"),
                    instance_name=task.get("instance_name"),
                    operator_id=task.get("started_by"),
                    operator_name=task.get("started_by_name"),
                    detail={
                        "task_id": task_id, "archived_rows": archived,
                        "deleted_rows": deleted_rows, "delete_after": delete_after,
                    },
                )

        except Exception as e:  # noqa: BLE001
            await OpsTaskService.update_task(
                task_id, status="failed", error_message=str(e)[:500],
                completed_at=datetime.now(), heartbeat_at=datetime.now(),
                only_if_active=True,
            )
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass

    @staticmethod
    async def get_task_status(task_id: str) -> Optional[Dict[str, Any]]:
        """查询归档任务状态（读库，多 worker 可见）。"""
        return await OpsTaskService.get_task(task_id, kind="archive")

    @staticmethod
    async def cancel_archive(task_id: str, instance_id: Optional[int] = None) -> Dict[str, Any]:
        """取消归档任务。

        - 本进程正在跑：写 `cancelling`，由批次边界检查后自行停止并置 `cancelled`；
        - 本进程没有 runner（其他 worker 跑 / 已失联）：直接写 `cancelled`，
          别的 worker 的批次边界读库同样会停。
        """
        task = await OpsTaskService.get_task(task_id, kind="archive")
        if not task or (instance_id is not None and task.get("instance_id") != instance_id):
            return {"success": False, "message": f"任务 {task_id} 不存在"}

        if task["status"] in ("completed", "failed", "cancelled", "interrupted"):
            return {"success": False, "message": f"任务已是 {task['status']} 状态"}

        if ArchiveService._runners.get(task_id) is None:
            await OpsTaskService.update_task(
                task_id, status="cancelled", error_message="用户手动取消",
                completed_at=datetime.now(), heartbeat_at=datetime.now(),
                only_if_active=True,
            )
            message = "任务已取消"
        else:
            await OpsTaskService.update_task(
                task_id, status="cancelling", heartbeat_at=datetime.now(),
                only_if_active=True,
            )
            message = "已请求取消，将在当前批次结束后停止"
        return {
            "success": True, "message": message,
            "task": await OpsTaskService.get_task(task_id, kind="archive"),
        }
