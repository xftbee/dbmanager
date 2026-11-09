"""
无锁 DDL 服务
通过调用 gh-ost 实现无锁表结构变更
"""
import asyncio
import json
import os
import signal
import subprocess
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from models.connection import DbConnection
from schemas.ops import DDLPhase


class DDLService:
    """无锁 DDL 服务（gh-ost 封装）"""

    # 内存中的任务状态
    _tasks: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def _gen_task_id() -> str:
        return f"DDL_{uuid.uuid4().hex[:12].upper()}"

    @staticmethod
    def _find_gh_ost(gh_ost_path: Optional[str] = None) -> str:
        """查找 gh-ost 二进制路径"""
        if gh_ost_path and os.path.exists(gh_ost_path):
            return gh_ost_path

        # 尝试 PATH 中的 gh-ost
        result = subprocess.run(
            ["which", "gh-ost"],
            capture_output=True, text=True
        )
        if result.returncode == 0:
            return result.stdout.strip()

        # 常见路径
        for path in ["/usr/local/bin/gh-ost", "/usr/bin/gh-ost", "/opt/gh-ost/gh-ost"]:
            if os.path.exists(path):
                return path

        return "gh-ost"  # 尝试直接调用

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
    async def check_gh_ost() -> Dict[str, Any]:
        """检查 gh-ost 是否可用"""
        gh_ost_path = DDLService._find_gh_ost()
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
        except Exception as e:
            pass

        return {
            "available": False,
            "path": gh_ost_path,
            "version": None,
            "install_hint": "请在服务器上安装 gh-ost: https://github.com/github/gh-ost/releases"
        }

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
        timeout: int = 3600
    ) -> Dict[str, Any]:
        """
        启动 gh-ost 无锁 DDL 任务
        """
        task_id = DDLService._gen_task_id()
        ghost_table = f"__{table}_ghc"

        # 初始化任务
        DDLService._tasks[task_id] = {
            "task_id": task_id,
            "database": database,
            "table": table,
            "alter_statement": alter_statement,
            "original_table": table,
            "ghost_table": ghost_table,
            "status": "starting",
            "phase": DDLPhase.PENDING.value,
            "progress_pct": 0.0,
            "copied_rows": 0,
            "total_rows": 0,
            "started_at": datetime.now(),
            "heartbeat": datetime.now(),
            "completed_at": None,
            "error_message": None,
            "gh_ost_pid": None,
            "binlog_format": None,
            "trigger_count": 0,
            "last_log": None
        }

        # 检查 gh-ost 可用性
        gh_check = await DDLService.check_gh_ost()
        if not gh_check["available"]:
            DDLService._tasks[task_id]["status"] = "failed"
            DDLService._tasks[task_id]["error_message"] = f"gh-ost 未安装: {gh_check.get('install_hint', '')}"
            return DDLService._tasks[task_id]

        # 检查 binlog 格式
        binlog_check = await DDLService.check_binlog_format(conn, password)
        DDLService._tasks[task_id]["binlog_format"] = binlog_check["binlog_format"]
        if not binlog_check["is_ready"]:
            DDLService._tasks[task_id]["status"] = "failed"
            DDLService._tasks[task_id]["error_message"] = binlog_check.get("warning", "binlog 检查失败")
            return DDLService._tasks[task_id]

        # 获取总行数
        table_info = await DDLService.get_table_info(conn, password, database, table)
        DDLService._tasks[task_id]["total_rows"] = table_info["row_count"]

        # 构建 gh-ost 命令
        gh_ost_bin = DDLService._find_gh_ost(gh_ost_path)

        # 构建 DML 触发器模式（使用 RENAME 切换方式）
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

            DDLService._tasks[task_id]["gh_ost_pid"] = proc.pid
            DDLService._tasks[task_id]["status"] = "running"
            DDLService._tasks[task_id]["phase"] = DDLPhase.COPIED.value
            DDLService._tasks[task_id]["last_log"] = "gh-ost 已启动"

            # 后台读取输出
            asyncio.create_task(
                DDLService._read_gh_ost_output(task_id, proc)
            )

        except Exception as e:
            DDLService._tasks[task_id]["status"] = "failed"
            DDLService._tasks[task_id]["error_message"] = str(e)

        return DDLService._tasks[task_id]

    @staticmethod
    async def _read_gh_ost_output(task_id: str, proc):
        """后台读取 gh-ost 输出并更新状态"""
        try:
            last_line = ""
            for line in iter(proc.stdout.readline, ""):
                if not line:
                    break

                last_line = line.strip()
                DDLService._tasks[task_id]["last_log"] = last_line
                DDLService._tasks[task_id]["heartbeat"] = datetime.now()

                # 解析进度
                # 典型输出: "Rows copied: 12345, Errors: 0, Elapsed: 5m"
                if "Rows copied:" in last_line:
                    try:
                        parts = last_line.split("Rows copied:")[1].split(",")[0].strip()
                        copied = int(parts)
                        DDLService._tasks[task_id]["copied_rows"] = copied
                        total = DDLService._tasks[task_id]["total_rows"]
                        if total > 0:
                            DDLService._tasks[task_id]["progress_pct"] = round(
                                copied / total * 100, 2
                            )
                    except Exception:
                        pass

                # 阶段判断
                if "Handled" in last_line and "binlog events" in last_line:
                    DDLService._tasks[task_id]["phase"] = DDLPhase.COPYING.value if "COPYING" not in last_line else DDLPhase.COPIED.value

            # 进程结束
            proc.wait()
            task = DDLService._tasks.get(task_id)
            if task:
                if proc.returncode == 0:
                    task["status"] = "completed"
                    task["phase"] = DDLPhase.DONE.value
                    task["progress_pct"] = 100.0
                    task["completed_at"] = datetime.now()
                else:
                    task["status"] = "failed"
                    task["phase"] = DDLPhase.FAILED.value
                    task["error_message"] = f"gh-ost 退出，代码: {proc.returncode}"

        except Exception as e:
            task = DDLService._tasks.get(task_id)
            if task:
                task["status"] = "failed"
                task["error_message"] = str(e)

    @staticmethod
    def get_task_status(task_id: str) -> Optional[Dict[str, Any]]:
        """查询 DDL 任务状态"""
        return DDLService._tasks.get(task_id)

    @staticmethod
    async def list_tasks() -> List[Dict[str, Any]]:
        """列出所有 DDL 任务"""
        return list(DDLService._tasks.values())

    @staticmethod
    async def cancel_task(task_id: str) -> Dict[str, Any]:
        """取消 DDL 任务（杀掉 gh-ost 进程）"""
        task = DDLService._tasks.get(task_id)
        if not task:
            return {"success": False, "message": f"任务 {task_id} 不存在"}

        if task["status"] in ("completed", "failed", "cancelled"):
            return {"success": False, "message": f"任务已是 {task['status']} 状态"}

        pid = task.get("gh_ost_pid")
        if pid:
            try:
                os.kill(pid, signal.SIGTERM)
            except Exception:
                try:
                    os.kill(pid, signal.SIGKILL)
                except Exception:
                    pass

        task["status"] = "cancelled"
        task["phase"] = DDLPhase.CANCELLED.value
        task["completed_at"] = datetime.now()
        task["error_message"] = "用户手动取消"

        return {"success": True, "message": "任务已取消", "task": task}
