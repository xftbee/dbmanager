"""
无锁 DDL 服务（gh-ost 封装）

2027-01 加固：
- 任务状态落 `ops_tasks` 表（`services/ops_task_service.py`），不再用进程内字典 ——
  重启不丢、多 worker 可见/可取消；心跳超时的遗留任务在启动时标为 unknown。
- `--alter` 片段经 `validate_ghost_alter` 校验（禁堆叠/注释/危险关键字）。
- gh-ost 可执行路径白名单（`GH_OST_PATH` 或默认路径），不接受请求里任意路径。
"""
import asyncio
import logging
import os
import signal
import subprocess
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from core.config import settings
from core.sql_safety import SqlSafetyError, validate_ghost_alter, validate_identifier
from models.connection import DbConnection
from schemas.ops import DDLPhase
from services.change_service import ChangeService
from services.ops_task_service import OpsTaskService

logger = logging.getLogger(__name__)


class DDLService:
    """无锁 DDL 服务（gh-ost 封装）"""

    # 允许执行的 gh-ost 路径；防止请求参数把任意可执行文件交给 gh-ost
    _DEFAULT_PATHS = ("/usr/local/bin/gh-ost", "/usr/bin/gh-ost", "/opt/gh-ost/gh-ost")

    @staticmethod
    def _gen_task_id() -> str:
        return f"DDL_{uuid.uuid4().hex[:12].upper()}"

    @staticmethod
    def _allowed_gh_ost_paths() -> List[str]:
        paths = list(DDLService._DEFAULT_PATHS)
        configured = (settings.GH_OST_PATH or "").strip()
        if configured:
            paths.insert(0, configured)
        return [os.path.realpath(p) for p in paths]

    @staticmethod
    def _find_gh_ost(gh_ost_path: Optional[str] = None) -> str:
        """解析 gh-ost 路径：只接受白名单路径，拒绝请求传入任意二进制。"""
        if gh_ost_path:
            candidate = str(gh_ost_path).strip()
            if candidate == "gh-ost":
                return candidate
            real = os.path.realpath(os.path.expanduser(candidate))
            if real not in DDLService._allowed_gh_ost_paths():
                raise SqlSafetyError(
                    "gh-ost 路径不在允许列表中（可通过环境变量 GH_OST_PATH 配置）"
                )
            if not (os.path.isfile(real) and os.access(real, os.X_OK)):
                raise SqlSafetyError("gh-ost 路径不存在或不可执行")
            return real

        configured = (settings.GH_OST_PATH or "").strip()
        if configured and os.path.isfile(configured) and os.access(configured, os.X_OK):
            return configured
        for path in DDLService._DEFAULT_PATHS:
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
        return "gh-ost"  # PATH 中查找；不存在时 check_gh_ost 返回不可用

    @staticmethod
    def _get_version(conn: DbConnection, password: str) -> str:
        """同步获取 MySQL 版本"""
        import aiomysql
        try:
            connection = aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=5
            )
            with connection.cursor() as cursor:
                cursor.execute("SELECT VERSION()")
                version = cursor.fetchone()[0]
            connection.close()
            return version
        except Exception:
            return "5.7.0"

    @staticmethod
    async def check_binlog_format(conn: DbConnection, password: str) -> Dict[str, Any]:
        """检查 binlog 格式（gh-ost 要求 ROW 格式）"""
        import aiomysql

        connection = await aiomysql.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            connect_timeout=10
        )
        async with connection.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute("SHOW VARIABLES LIKE 'binlog_format'")
            row = await cursor.fetchone()
            format_val = row.get("Value", "STATEMENT") if row else "UNKNOWN"

            await cursor.execute("SHOW VARIABLES LIKE 'log_bin'")
            binlog_row = await cursor.fetchone()
            binlog_on = binlog_row.get("Value", "OFF") in ("ON", "1") if binlog_row else False

        connection.close()

        is_ok = format_val == "ROW" and binlog_on
        return {
            "binlog_format": format_val,
            "binlog_enabled": binlog_on,
            "is_ready": is_ok,
            "warning": None if is_ok else (
                f"Binlog 格式为 {format_val}（需要 ROW），或 binlog 未启用。"
                "gh-ost 要求 binlog_format=ROW 且 log_bin=ON。"
            )
        }

    @staticmethod
    async def get_table_info(conn: DbConnection, password: str, database: str, table: str) -> Dict[str, Any]:
        """
        获取表信息。

        纵深防御：即使调用方漏做校验，这里也会拒绝非法标识符并转义反引号，
        避免 `t` UNION SELECT ... 之类的注入穿透到 SQL。
        """
        import aiomysql
        from core.sql_safety import quote_ident, validate_identifier

        database = validate_identifier(database, "数据库名")
        table = validate_identifier(table, "表名")
        db_id, tb_id = quote_ident(database), quote_ident(table)

        connection = await aiomysql.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            db=database, connect_timeout=10
        )
        async with connection.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute(f"SHOW CREATE TABLE {db_id}.{tb_id}")
            create_result = await cursor.fetchone()

            await cursor.execute(f"SELECT COUNT(*) as cnt FROM {db_id}.{tb_id}")
            count_result = await cursor.fetchone()

            await cursor.execute(f"SHOW COLUMNS FROM {db_id}.{tb_id}")
            columns = await cursor.fetchall()

        connection.close()

        return {
            "database": database,
            "table": table,
            "create_statement": create_result.get("Create Table", "") if create_result else "",
            "row_count": count_result.get("cnt", 0) if count_result else 0,
            "columns": columns
        }

    @staticmethod
    async def check_gh_ost(gh_ost_path: Optional[str] = None) -> Dict[str, Any]:
        """检查 gh-ost 是否可用"""
        try:
            gh_ost_path = DDLService._find_gh_ost(gh_ost_path)
        except SqlSafetyError as e:
            return {"available": False, "path": None, "version": None, "install_hint": str(e)}
        try:
            result = subprocess.run(
                [gh_ost_path, "--version"],
                capture_output=True, text=True, timeout=5
            )
            if result.returncode == 0:
                return {
                    "available": True,
                    "path": gh_ost_path,
                    "version": result.stdout.strip()
                }
        except Exception:
            pass

        return {
            "available": False,
            "path": gh_ost_path,
            "version": None,
            "install_hint": "请在服务器上安装 gh-ost: https://github.com/github/gh-ost/releases"
        }

    @staticmethod
    async def start_online_ddl(
        conn: DbConnection,
        password: str,
        database: str,
        table: str,
        alter_statement: str,
        gh_ost_path: Optional[str] = None,
        batch_size: int = 1000,
        max_load: str = "Threads_running=16",
        critical_load: str = "Threads_running=64",
        timeout: int = 3600,
        instance_id: Optional[int] = None,
        instance_name: Optional[str] = None,
        started_by: Optional[int] = None,
        started_by_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """启动 gh-ost 无锁 DDL 任务（状态落 `ops_tasks`）。

        入参非法（alter 片段 / gh-ost 路径）直接抛 SqlSafetyError，不创建任务。
        """
        database = validate_identifier(database, "数据库名")
        table = validate_identifier(table, "表名")
        alter_statement = validate_ghost_alter(alter_statement)
        gh_ost_bin = DDLService._find_gh_ost(gh_ost_path)

        task_id = DDLService._gen_task_id()
        ghost_table = f"__{table}_ghc"
        inst_id = int(instance_id or getattr(conn, "id", 0) or 0)
        params = {
            "database": database,
            "table": table,
            "alter_statement": alter_statement,
            "batch_size": batch_size,
            "max_load": max_load,
            "critical_load": critical_load,
            "timeout": timeout,
        }
        await OpsTaskService.create_task(
            task_id=task_id, kind="ddl", instance_id=inst_id,
            instance_name=instance_name or getattr(conn, "name", None),
            started_by=started_by, started_by_name=started_by_name,
            database_name=database, table_name=table,
            status="starting", phase=DDLPhase.PENDING.value,
            params=params,
            state={"ghost_table": ghost_table, "last_log": None},
        )

        async def _fail(msg: str) -> Dict[str, Any]:
            await OpsTaskService.update_task(
                task_id, status="failed", phase=DDLPhase.FAILED.value,
                error_message=msg, completed_at=datetime.now(),
                heartbeat_at=datetime.now(), only_if_active=True,
            )
            return (await OpsTaskService.get_task(task_id, kind="ddl")) or {
                "task_id": task_id, "kind": "ddl", "instance_id": inst_id,
                "status": "failed", "error_message": msg,
            }

        # 检查 gh-ost 可用性
        gh_check = await DDLService.check_gh_ost(gh_ost_bin)
        if not gh_check["available"]:
            return await _fail(f"gh-ost 不可用: {gh_check.get('install_hint', '')}")

        # 检查 binlog 格式（gh-ost 要求 ROW + log_bin）
        try:
            binlog_check = await DDLService.check_binlog_format(conn, password)
        except Exception as e:  # noqa: BLE001
            return await _fail(f"binlog 检查失败: {e}")
        await OpsTaskService.update_task(
            task_id, state_patch={"binlog_format": binlog_check["binlog_format"]},
            heartbeat_at=datetime.now(), only_if_active=True,
        )
        if not binlog_check["is_ready"]:
            return await _fail(binlog_check.get("warning", "binlog 检查失败"))

        # 读取表信息（同时记录总行数用于进度）
        try:
            table_info = await DDLService.get_table_info(conn, password, database, table)
        except Exception as e:  # noqa: BLE001
            return await _fail(f"读取表信息失败: {e}")
        total_rows = int(table_info.get("row_count") or 0)
        await OpsTaskService.update_task(
            task_id, total_rows=total_rows, heartbeat_at=datetime.now(),
            only_if_active=True,
        )

        cmd = [
            gh_ost_bin,
            f"--host={conn.host}",
            f"--port={conn.port}",
            f"--user={conn.username}",
            f"--password={password}",
            f"--database={database}",
            f"--table={table}",
            f"--alter={alter_statement}",
            f"--ghost-table-name={ghost_table}",
            f"--execute",
            f"--chunk-size={batch_size}",
            f"--max-load={max_load}",
            f"--critical-load={critical_load}",
            f"--timeout={timeout}",
            # 行格式 binlog
            "--switch-to-rbr",
            # 日志输出
            f"--verbose=1",
            # 交互式确认
            "--allow-on-master",
            # 切换方式：atomic
            "--cut-over=atomic",
        ]

        # 异步启动 gh-ost
        loop = asyncio.get_event_loop()
        try:
            proc = await loop.run_in_executor(
                None,
                lambda: subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1
                )
            )
        except Exception as e:  # noqa: BLE001
            return await _fail(f"启动 gh-ost 失败: {e}")

        await OpsTaskService.update_task(
            task_id, status="running", phase=DDLPhase.COPIED.value, pid=proc.pid,
            state_patch={"last_log": "gh-ost 已启动"},
            heartbeat_at=datetime.now(), only_if_active=True,
        )
        asyncio.create_task(
            DDLService._read_gh_ost_output(task_id, proc, total_rows)
        )
        return (await OpsTaskService.get_task(task_id, kind="ddl")) or {
            "task_id": task_id, "kind": "ddl", "instance_id": inst_id, "status": "running",
        }

    @staticmethod
    async def _read_gh_ost_output(task_id: str, proc, total_rows: int = 0):
        """后台读取 gh-ost 输出并更新状态（节流写库，约 1 秒一次心跳）。"""
        copied = 0
        progress = 0.0
        phase = DDLPhase.COPIED.value
        last_log = "gh-ost 已启动"
        last_flush = time.monotonic()
        try:
            for line in iter(proc.stdout.readline, ""):
                if not line:
                    break
                stripped = line.strip()
                if not stripped:
                    continue
                last_log = stripped

                # 解析进度：典型输出 "Rows copied: 12345, Errors: 0, Elapsed: 5m"
                if "Rows copied:" in stripped:
                    try:
                        copied = int(stripped.split("Rows copied:", 1)[1].split(",")[0].strip())
                        if total_rows > 0:
                            progress = round(min(copied / total_rows * 100, 100.0), 2)
                    except Exception:
                        pass

                # 阶段判断
                if "Handled" in stripped and "binlog events" in stripped:
                    phase = DDLPhase.COPYING.value if "COPYING" not in stripped else DDLPhase.COPIED.value

                now_mono = time.monotonic()
                if now_mono - last_flush >= 1.0:
                    await OpsTaskService.update_task(
                        task_id, processed_rows=copied, progress_pct=progress,
                        phase=phase, state_patch={"last_log": last_log},
                        heartbeat_at=datetime.now(), only_if_active=True,
                    )
                    last_flush = now_mono

            proc.wait()
            task = await OpsTaskService.get_task(task_id, kind="ddl")
            if task and task.get("status") in ("cancelled", "cancelling"):
                return

            if proc.returncode == 0:
                ok = await OpsTaskService.update_task(
                    task_id, status="completed", phase=DDLPhase.DONE.value,
                    progress_pct=100.0, processed_rows=total_rows or copied,
                    completed_at=datetime.now(), heartbeat_at=datetime.now(),
                    state_patch={"last_log": last_log}, only_if_active=True,
                )
                if ok:
                    await ChangeService.record_change(
                        "manual",
                        f"无锁 DDL 完成：{task.get('database') if task else ''}.{task.get('table') if task else ''}",
                        instance_id=task.get("instance_id") if task else None,
                        instance_name=task.get("instance_name") if task else None,
                        operator_id=task.get("started_by") if task else None,
                        operator_name=task.get("started_by_name") if task else None,
                        detail={
                            "task_id": task_id,
                            "alter": task.get("alter_statement") if task else None,
                            "result": "completed",
                        },
                    )
            else:
                await OpsTaskService.update_task(
                    task_id, status="failed", phase=DDLPhase.FAILED.value,
                    error_message=f"gh-ost 退出，代码: {proc.returncode}",
                    completed_at=datetime.now(), heartbeat_at=datetime.now(),
                    state_patch={"last_log": last_log}, only_if_active=True,
                )

        except Exception as e:  # noqa: BLE001
            logger.warning("gh-ost 输出读取失败 task=%s: %s", task_id, e)
            await OpsTaskService.update_task(
                task_id, status="failed", error_message=str(e)[:500],
                completed_at=datetime.now(), heartbeat_at=datetime.now(),
                only_if_active=True,
            )

    @staticmethod
    async def get_task_status(task_id: str) -> Optional[Dict[str, Any]]:
        """查询 DDL 任务状态（读库，多 worker 可见）。"""
        return await OpsTaskService.get_task(task_id, kind="ddl")

    @staticmethod
    async def list_tasks(instance_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """列出 DDL 任务（可按实例过滤）。"""
        return await OpsTaskService.list_tasks("ddl", instance_id)

    @staticmethod
    async def cancel_task(task_id: str, instance_id: Optional[int] = None) -> Dict[str, Any]:
        """取消 DDL 任务（杀掉 gh-ost 进程并写库；其他 worker 查询也能看到取消态）。"""
        task = await OpsTaskService.get_task(task_id, kind="ddl")
        if not task or (instance_id is not None and task.get("instance_id") != instance_id):
            return {"success": False, "message": f"任务 {task_id} 不存在"}

        if task["status"] in ("completed", "failed", "cancelled", "unknown", "interrupted"):
            return {"success": False, "message": f"任务已是 {task['status']} 状态"}

        pid = task.get("gh_ost_pid")
        if pid:
            try:
                os.kill(int(pid), signal.SIGTERM)
            except Exception:
                try:
                    os.kill(int(pid), signal.SIGKILL)
                except Exception:
                    pass

        await OpsTaskService.update_task(
            task_id, status="cancelled", phase=DDLPhase.CANCELLED.value,
            error_message="用户手动取消", completed_at=datetime.now(),
            heartbeat_at=datetime.now(), only_if_active=True,
        )
        return {
            "success": True, "message": "任务已取消",
            "task": await OpsTaskService.get_task(task_id, kind="ddl"),
        }
