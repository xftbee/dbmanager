"""
Binlog 解析服务
使用 python-mysql-replication 库解析 MySQL binlog
"""
import asyncio
import json
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from pymysqlreplication import BinLogStreamReader
from pymysqlreplication.row_event import (
    DeleteRowsEvent, UpdateRowsEvent, WriteRowsEvent,
    TableMapEvent
)
from pymysqlreplication.event import (
    RotateEvent, FormatDescriptionEvent, QueryEvent,
    BeginLoadQueryEvent, ExecuteLoadQueryEvent
)

from models.connection import DbConnection


class BinlogService:
    """Binlog 解析服务"""

    @staticmethod
    def _parse_version(version_str: str) -> int:
        """将版本字符串转为整数，如 '5.7.35' -> 50735"""
        try:
            parts = version_str.strip().split('-')[0].split('.')
            major = int(parts[0])
            minor = int(parts[1]) if len(parts) > 1 else 0
            patch = int(parts[2]) if len(parts) > 2 else 0
            return major * 10000 + minor * 100 + patch
        except Exception:
            return 50700  # 默认 5.7

    @staticmethod
    def _get_pymysql_conn_params(conn: DbConnection, password: str) -> Dict[str, Any]:
        """获取 pymysql 连接参数"""
        return {
            "host": conn.host,
            "port": conn.port,
            "user": conn.username,
            "passwd": password,
            "server_id": 999999,  # 用于 binlog stream 的 server_id
        }

    @staticmethod
    async def list_binlog_files(conn: DbConnection, password: str) -> Dict[str, Any]:
        """
        列出所有 binlog 文件
        """
        import aiomysql

        connection = await aiomysql.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            connect_timeout=10
        )
        async with connection.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute("SHOW BINARY LOGS")
            rows = await cursor.fetchall()

            # 获取当前正在使用的 binlog（8.4 起 MASTER STATUS 被移除，走兼容层）
            from services.mysql_compat import fetch_binlog_status
            status = await fetch_binlog_status(cursor)

        connection.close()

        total_size = sum(r.get("File_size", 0) or 0 for r in rows)

        # 位点取不到时用「最后一个 binlog 文件」兜底：文件列表按序返回，
        # 末尾那个就是正在写的。与其给 null 让前端显示「未知」，
        # 不如给一个能对得上的值，并说明它是推出来的。
        current = status.get("File") if status else None
        current_source = "SHOW BINARY LOG STATUS" if status else None
        if not current and rows:
            current = rows[-1].get("Log_name")
            current_source = "按文件列表推断"

        return {
            "files": rows,
            "total_count": len(rows),
            "total_size": total_size,
            "current_log_file": current,
            "current_log_source": current_source,
        }

    @staticmethod
    async def parse_binlog_events(
        conn: DbConnection,
        password: str,
        start_file: Optional[str] = None,
        start_pos: int = 4,
        end_file: Optional[str] = None,
        end_pos: Optional[int] = None,
        database: Optional[str] = None,
        table: Optional[str] = None,
        keyword: Optional[str] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        limit: int = 500
    ) -> List[Dict[str, Any]]:
        """
        解析 binlog events
        使用 pymysqlreplication 的 BinLogStreamReader 或直接执行 SQL
        """
        import aiomysql

        events = []
        table_map: Dict[int, Dict[str, str]] = {}  # table_id -> {database, table}

        def _event_to_dict(event, event_type_name: str) -> Optional[Dict[str, Any]]:
            """将事件转为字典"""
            try:
                result = {
                    "log_name": getattr(event, "log_pos", None),
                    "event_pos": getattr(event, "log_pos", None),
                    "event_type": event_type_name,
                    "server_id": getattr(event, "server_id", None),
                    "event_size": getattr(event, "event_size", None),
                    "timestamp": datetime.fromtimestamp(getattr(event, "timestamp", 0)),
                    "database": None,
                    "table": None,
                    "sql_statement": None,
                    "row_data": None,
                    "rollback_sql": None,
                }

                # 处理行事件
                if hasattr(event, "database"):
                    result["database"] = event.database
                if hasattr(event, "table"):
                    result["table"] = event.table

                # 行数据处理
                if isinstance(event, (WriteRowsEvent, UpdateRowsEvent, DeleteRowsEvent)):
                    if hasattr(event, "rows"):
                        rows_data = []
                        for row in event.rows[:5]:  # 只取前5行
                            if isinstance(event, DeleteRowsEvent):
                                rows_data.append({"old": row.get("values", {})})
                            elif isinstance(event, UpdateRowsEvent):
                                rows_data.append({
                                    "before": row.get("values", {}),
                                    "after": row.get("values", {})
                                })
                            else:  # WriteRowsEvent
                                rows_data.append({"new": row.get("values", {})})
                        result["row_data"] = rows_data

                        # 生成回滚 SQL
                        rollback = BinlogService._generate_rollback_sql(
                            event, row, result["database"], result["table"]
                        )
                        result["rollback_sql"] = rollback

                return result

            except Exception as e:
                return None

        def _generate_rollback_sql(event, row: Dict, db: str, tbl: str) -> Optional[str]:
            """根据事件类型生成回滚 SQL"""
            try:
                if isinstance(event, DeleteRowsEvent):
                    vals = row.get("values", {})
                    cols = list(vals.keys())
                    vlist = [f"'{v}'" if v is not None else "NULL" for v in vals.values()]
                    return f"INSERT INTO `{tbl}` ({', '.join(f'`{c}`' for c in cols)}) VALUES ({', '.join(vlist)});"

                elif isinstance(event, UpdateRowsEvent):
                    vals = row.get("values", {})
                    cols = list(vals.keys())
                    pairs = [f"`{c}` = '{v}'" if v is not None else f"`{c}` = NULL"
                             for c, v in vals.items()]
                    return f"UPDATE `{tbl}` SET {', '.join(pairs)};"

                elif isinstance(event, WriteRowsEvent):
                    vals = row.get("values", {})
                    pks = [k for k in vals.keys()]
                    if pks:
                        pk = pks[0]
                        pk_val = vals[pk]
                        return f"DELETE FROM `{tbl}` WHERE `{pk}` = '{pk_val}' LIMIT 1;"

            except Exception:
                return None
            return None

        # 如果没有指定 start_file，先获取当前 binlog
        if not start_file:
            connection = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=10
            )
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                # 8.4 起 SHOW MASTER STATUS 被移除，统一走兼容层
                from services.mysql_compat import fetch_binlog_status
                status = await fetch_binlog_status(cursor)
                if status:
                    start_file = status.get("File")
                    start_pos = status.get("Position", 4)
                if not start_file:
                    # 位点拿不到（权限不足 / 语法不通）就从最后一个 binlog 开头读，
                    # 总比返回空列表让人以为「这个库没有 binlog」好
                    await cursor.execute("SHOW BINARY LOGS")
                    logs = await cursor.fetchall()
                    if logs:
                        start_file = logs[-1].get("Log_name")
                        start_pos = 4
            connection.close()

        if not start_file:
            return []

        # 使用 pymysqlreplication 解析
        loop = asyncio.get_event_loop()
        reader = None
        try:
            reader = BinLogStreamReader(
                connection_settings=BinlogService._get_pymysql_conn_params(conn, password),
                server_id=999999,
                blocking=False,
                resume_stream=False,
                log_file=start_file,
                log_pos=start_pos,
                only_events=(
                    DeleteRowsEvent, UpdateRowsEvent, WriteRowsEvent,
                    RotateEvent, FormatDescriptionEvent
                ),
                ignore_event_filter=True
            )

            for event in reader:
                if len(events) >= limit:
                    break

                event_type = type(event).__name__

                # 跳过非行事件
                if not isinstance(event, (WriteRowsEvent, UpdateRowsEvent, DeleteRowsEvent)):
                    continue

                # 数据库/表过滤
                if database and event.database and event.database != database:
                    continue
                if table and event.table != table:
                    continue

                # 关键字过滤
                if keyword:
                    row_text = json.dumps(event.rows, ensure_ascii=False, default=str)
                    if keyword.lower() not in row_text.lower():
                        continue

                event_dict = _event_to_dict(event, event_type)
                if event_dict:
                    events.append(event_dict)

            return events

        except ImportError:
            # pymysqlreplication 未安装，使用 mysqlbinlog 命令行
            return await BinlogService._parse_via_mysqlbinlog(
                conn, password, start_file, start_pos, database, table, limit
            )
        except Exception as e:
            # 其他错误，尝试降级
            return await BinlogService._parse_via_mysqlbinlog(
                conn, password, start_file, start_pos, database, table, limit
            )
        finally:
            if reader:
                try:
                    reader.close()
                except Exception:
                    pass

    @staticmethod
    async def _parse_via_mysqlbinlog(
        conn: DbConnection,
        password: str,
        start_file: str,
        start_pos: int,
        database: Optional[str],
        table: Optional[str],
        limit: int
    ) -> List[Dict[str, Any]]:
        """通过 mysqlbinlog 命令行工具解析 binlog（降级方案）"""
        import aiomysql
        import subprocess

        events = []
        cmd = [
            "mysqlbinlog",
            "--host=" + conn.host,
            "--port=" + str(conn.port),
            "--user=" + conn.username,
            "--password=" + password,
            "--start-position=" + str(start_pos),
            "--result-file=/tmp/binlog_output.txt",
            start_file
        ]

        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=30
            )
            if result.returncode == 0:
                # 解析输出文件
                with open("/tmp/binlog_output.txt", "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                    events = BinlogService._parse_mysqlbinlog_output(content, database, table, limit)

        except Exception:
            # mysqlbinlog 也不可用，返回提示
            events = [{
                "error": "binlog_parsing_unavailable",
                "message": "请安装 python-mysql-replication 库以启用 binlog 解析功能",
                "install_hint": "pip install mysql-replication"
            }]

        return events

    @staticmethod
    def _parse_mysqlbinlog_output(
        content: str,
        database: Optional[str],
        table: Optional[str],
        limit: int
    ) -> List[Dict[str, Any]]:
        """解析 mysqlbinlog 文本输出"""
        events = []
        lines = content.split("\n")

        current_event = {}
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue

            # 简化解析：寻找行事件关键词
            upper = line.upper()
            if "### INSERT INTO" in line.upper():
                current_event = {"event_type": "WriteRowsEvent", "action": "INSERT", "sql": line}
            elif "### UPDATE" in line.upper():
                current_event = {"event_type": "UpdateRowsEvent", "action": "UPDATE", "sql": line}
            elif "### DELETE FROM" in line.upper():
                current_event = {"event_type": "DeleteRowsEvent", "action": "DELETE", "sql": line}
            elif line.startswith("SET") or line.startswith("@"):
                if "sql" in current_event:
                    current_event["sql"] += "\n" + line

            if current_event and len(events) < limit:
                events.append(current_event)
                current_event = {}

        return events

    @staticmethod
    async def generate_rollback_sql(
        conn: DbConnection,
        password: str,
        events: List[Dict[str, Any]]
    ) -> str:
        """根据事件列表生成回滚 SQL"""
        rollback_statements = []

        for event in events:
            rollback_sql = event.get("rollback_sql")
            if rollback_sql:
                rollback_statements.append(f"-- {event.get('event_type', 'UNKNOWN')} @ {event.get('timestamp', '')}")
                rollback_statements.append(rollback_sql)
                rollback_statements.append("")

        if not rollback_statements:
            return "-- 未找到可回滚的事件"

        header = [
            "-- =============================================",
            "-- Binlog 回滚 SQL（由 DBManager 自动生成）",
            "-- 生成时间: " + datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "-- 警告：执行前请先备份数据！",
            "-- 建议：在测试环境验证后再执行",
            "-- =============================================",
            "",
            "SET SQL_LOG_BIN = 0;  -- 禁止写入 binlog，防止循环复制",
            ""
        ]

        return "\n".join(header + rollback_statements)

    @staticmethod
    async def parse_local_binlog_file(
        file_path: str,
        database: Optional[str] = None,
        table: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 500
    ) -> List[Dict[str, Any]]:
        """
        解析本地上传的 binlog 文件
        使用 mysqlbinlog 命令行工具解析本地文件（不依赖 MySQL 连接）
        """
        import subprocess
        import tempfile
        import os

        events = []

        # 检查 mysqlbinlog 是否可用
        try:
            subprocess.run(
                ["mysqlbinlog", "--version"],
                capture_output=True, timeout=5
            )
        except Exception:
            return [{
                "error": "mysqlbinlog_unavailable",
                "message": "mysqlbinlog 命令行工具未安装或不可用",
                "install_hint": "apt install mysql-client  # Debian/Ubuntu\nyum install mysql  # CentOS/RHEL"
            }]

        try:
            # 使用 mysqlbinlog 解析本地文件
            cmd = [
                "mysqlbinlog",
                "--no-defaults",          # 禁用默认选项，避免配置文件干扰
                "--base64-output=DECODE-ROWS",  # 解码行数据
                "--verbose",             # 详细输出，包含行数据
                file_path
            ]

            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=120
            )

            if result.returncode != 0:
                return [{
                    "error": "mysqlbinlog_failed",
                    "message": f"mysqlbinlog 执行失败: {result.stderr or result.stdout[:200]}",
                    "returncode": result.returncode
                }]

            # 解析 mysqlbinlog 输出
            events = BinlogService._parse_mysqlbinlog_verbose_output(
                result.stdout, database, table, keyword, limit
            )

        except subprocess.TimeoutExpired:
            return [{
                "error": "timeout",
                "message": "binlog 解析超时（超过120秒），文件可能过大"
            }]
        except Exception as e:
            return [{
                "error": "parse_error",
                "message": f"解析失败: {str(e)}"
            }]
        finally:
            # 清理临时文件
            try:
                if os.path.exists(file_path):
                    os.remove(file_path)
            except Exception:
                pass

        return events

    @staticmethod
    def _parse_mysqlbinlog_verbose_output(
        content: str,
        database: Optional[str],
        table: Optional[str],
        keyword: Optional[str],
        limit: int
    ) -> List[Dict[str, Any]]:
        """
        解析 mysqlbinlog --verbose 输出的详细 binlog 内容
        格式示例:
        ### INSERT INTO `db`.`tbl`
        ### @1 = 1
        ### @2 = 'value'
        ### WHERE @1=1
        """
        import re
        from datetime import datetime

        events = []
        lines = content.split('\n')

        current_event: Optional[Dict[str, Any]] = None
        current_action: Optional[str] = None  # INSERT/UPDATE/DELETE
        current_db: Optional[str] = None
        current_tbl: Optional[str] = None
        current_row_values: Dict[int, Any] = {}
        current_where: Dict[int, Any] = {}
        current_before: Dict[str, Any] = {}
        current_after: Dict[str, Any] = {}
        in_where = False
        current_target: Dict[str, Any] = {}  # 当前正在填充的目标字典

        def parse_value(s: str) -> Any:
            """解析 @N = value 格式的值"""
            s = s.strip()
            if s.startswith("'") and s.endswith("'"):
                return s[1:-1]
            if s == "NULL":
                return None
            try:
                if "." in s:
                    return float(s)
                return int(s)
            except Exception:
                return s

        def flush_event():
            nonlocal current_event, current_action, current_db, current_tbl
            nonlocal current_row_values, current_where, current_before, current_after
            nonlocal in_where, current_target

            if current_action and current_db and current_tbl:
                row_data = None
                rollback_sql = None

                if current_action == "INSERT":
                    row_data = {"new": dict(current_row_values)}
                    cols = list(current_row_values.keys())
                    vals = [f"'{v}'" if v is not None else "NULL"
                            for v in current_row_values.values()]
                    rollback_sql = f"DELETE FROM `{current_tbl}` WHERE `{cols[0]}` = '{current_row_values.get(cols[0])}' LIMIT 1;"
                elif current_action == "UPDATE":
                    row_data = {"before": dict(current_before), "after": dict(current_row_values)}
                    cols = list(current_row_values.keys())
                    pairs = [f"`{c}` = '{v}'" if v is not None else f"`{c}` = NULL"
                             for c, v in current_row_values.items()]
                    rollback_sql = f"UPDATE `{current_tbl}` SET {', '.join(pairs)};"
                elif current_action == "DELETE":
                    row_data = {"old": dict(current_row_values)}
                    cols = list(current_row_values.keys())
                    vals = [f"'{v}'" if v is not None else "NULL"
                            for v in current_row_values.values()]
                    rollback_sql = f"INSERT INTO `{current_tbl}` ({', '.join(f'`{c}`' for c in cols)}) VALUES ({', '.join(vals)});"

                event_dict = {
                    "log_name": "local_file",
                    "event_pos": None,
                    "event_type": f"{current_action}RowsEvent",
                    "server_id": None,
                    "event_size": None,
                    "timestamp": None,
                    "database": current_db,
                    "table": current_tbl,
                    "sql_statement": None,
                    "row_data": row_data,
                    "rollback_sql": rollback_sql,
                }
                events.append(event_dict)

            # 重置
            current_event = None
            current_action = None
            current_db = None
            current_tbl = None
            current_row_values = {}
            current_where = {}
            current_before = {}
            current_after = {}
            in_where = False
            current_target = {}

        # 提取时间戳（从 ### at 或 # at 行）
        timestamp_map: Dict[int, datetime] = {}
        for i, line in enumerate(lines):
            m = re.match(r"# at (\d+)", line.strip())
            if m:
                # 找下一个时间戳
                for j in range(i + 1, min(i + 5, len(lines))):
                    t = re.match(r"#\s+(\d{4}-\d{2}-\d{2}T?\s*\d{2}:\d{2}:\d{2})", lines[j].strip())
                    if t:
                        try:
                            ts_str = t.group(1).replace("T", " ")
                            timestamp_map[len(events)] = datetime.fromisoformat(
                                ts_str.replace(" ", "T") if "T" not in ts_str else ts_str.replace(" ", "")
                            )
                        except Exception:
                            pass
                        break

        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue

            # INSERT INTO `db`.`tbl`
            m = re.match(r"### INSERT INTO [`'\"](.*?)[`'\"]", stripped, re.IGNORECASE)
            if m:
                flush_event()
                current_action = "INSERT"
                parts = m.group(1).split(".")
                current_db = parts[0] if len(parts) > 0 else None
                current_tbl = parts[-1] if len(parts) > 0 else None
                current_target = current_row_values = {}
                continue

            # UPDATE `db`.`tbl`
            m = re.match(r"### UPDATE [`'\"](.*?)[`'\"]", stripped, re.IGNORECASE)
            if m:
                flush_event()
                current_action = "UPDATE"
                parts = m.group(1).split(".")
                current_db = parts[0] if len(parts) > 0 else None
                current_tbl = parts[-1] if len(parts) > 0 else None
                current_target = current_row_values = {}
                continue

            # DELETE FROM `db`.`tbl`
            m = re.match(r"### DELETE FROM [`'\"](.*?)[`'\"]", stripped, re.IGNORECASE)
            if m:
                flush_event()
                current_action = "DELETE"
                parts = m.group(1).split(".")
                current_db = parts[0] if len(parts) > 0 else None
                current_tbl = parts[-1] if len(parts) > 0 else None
                current_target = current_row_values = {}
                continue

            # WHERE 条件（UPDATE 中）
            if stripped.upper().startswith("### WHERE"):
                in_where = True
                current_target = current_before = {}
                continue

            # @N = value
            m = re.match(r"### @(\d+)\s*=\s*(.*)", stripped)
            if m and current_action:
                col_num = int(m.group(1))
                value = parse_value(m.group(2))
                if in_where:
                    current_before[col_num] = value
                else:
                    current_row_values[col_num] = value
                continue

            # 重置 WHERE 状态（遇到新的 INSERT/UPDATE/DELETE）
            if current_action and not stripped.startswith("###"):
                in_where = False

        flush_event()

        # 应用过滤器
        filtered = []
        for ev in events:
            if database and ev.get("database") and ev["database"] != database:
                continue
            if table and ev.get("table") and ev["table"] != table:
                continue
            if keyword:
                row_text = str(ev.get("row_data", ""))
                if keyword.lower() not in row_text.lower():
                    continue
            filtered.append(ev)
            if len(filtered) >= limit:
                break

        return filtered

    @staticmethod
    async def check_binlog_enabled(conn: DbConnection, password: str) -> Dict[str, Any]:
        """检查 binlog 是否启用"""
        import aiomysql

        connection = await aiomysql.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            connect_timeout=10
        )
        async with connection.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute("SHOW VARIABLES LIKE 'log_bin'")
            log_bin_row = await cursor.fetchone()

            await cursor.execute("SHOW VARIABLES LIKE 'binlog_format'")
            format_row = await cursor.fetchone()

            await cursor.execute("SHOW VARIABLES LIKE 'server_id'")
            server_id_row = await cursor.fetchone()

        connection.close()

        is_enabled = log_bin_row and log_bin_row.get("Value", "OFF") in ("ON", "1")

        return {
            "binlog_enabled": is_enabled,
            "binlog_format": format_row.get("Value", "STATEMENT") if format_row else "UNKNOWN",
            "server_id": server_id_row.get("Value", "0") if server_id_row else "UNKNOWN",
            "warning": None if is_enabled else "Binlog 未启用，无法进行解析和回滚"
        }
