"""
复制关系服务
查看 MySQL 主从复制状态和拓扑
"""
import asyncio
from typing import Any, Dict, List, Optional

from models.connection import DbConnection


class ReplicationService:
    """复制关系服务"""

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
            return 50700

    @staticmethod
    async def get_replication_status(conn: DbConnection, password: str) -> Dict[str, Any]:
        """
        获取复制状态
        MySQL 5.6/5.7: SHOW SLAVE STATUS
        MySQL 8.0+: SHOW REPLICA STATUS
        """
        import aiomysql

        # 先获取版本
        version = await ReplicationService._get_version(conn, password)
        version_num = ReplicationService._parse_version(version)
        is_8plus = version_num >= 80000

        connection = await aiomysql.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            connect_timeout=10
        )

        replication_status = None

        async with connection.cursor(aiomysql.DictCursor) as cursor:
            if is_8plus:
                # MySQL 8.0+
                try:
                    await cursor.execute("SHOW REPLICA STATUS")
                    rows = await cursor.fetchall()
                    if rows:
                        row = rows[0]  # 取第一个通道
                        replication_status = ReplicationService._parse_8plus_status(row)
                except Exception:
                    # 8.0 兼容写法（旧版本可能报错）
                    try:
                        await cursor.execute("SHOW SLAVE STATUS")
                        rows = await cursor.fetchall()
                        if rows:
                            replication_status = ReplicationService._parse_57_status(rows[0])
                    except Exception:
                        pass
            else:
                # MySQL 5.6/5.7
                try:
                    await cursor.execute("SHOW SLAVE STATUS")
                    rows = await cursor.fetchall()
                    if rows:
                        replication_status = ReplicationService._parse_57_status(rows[0])
                except Exception:
                    pass

        connection.close()

        return {
            "version": version_num,
            "is_slave": replication_status is not None,
            "status": replication_status
        }

    @staticmethod
    async def _get_version(conn: DbConnection, password: str) -> str:
        """获取 MySQL 版本。

        这里原本是「同步」写法：直接 `aiomysql.connect(...)` 然后 `with connection.cursor()`。
        但 `aiomysql.connect` 返回的是协程，`with` 一定抛 AttributeError，异常被
        `except` 吞掉后恒定返回 "5.7.0" —— 于是所有实例都被当成 5.7，
        `is_8plus` 永远是 False，8.0 才有的分支（`SHOW REPLICA STATUS`、
        performance_schema 的从库列表）一次都没跑过，而接口看起来一切正常。
        """
        import aiomysql
        try:
            connection = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=5, charset="utf8mb4",
            )
            async with connection.cursor() as cursor:
                await cursor.execute("SELECT VERSION()")
                row = await cursor.fetchone()
            connection.close()
            return row[0] if row else "5.7.0"
        except Exception:  # noqa: BLE001
            # 拿不到版本按 5.7 处理是保守选择：5.7 语法在新版本上还有兼容期，
            # 反过来（当成 8.0 去发 `SHOW REPLICA STATUS`）在 5.7 上直接语法错误。
            return "5.7.0"

    @staticmethod
    def _parse_57_status(row: Dict[str, Any]) -> Dict[str, Any]:
        """解析 MySQL 5.6/5.7 SHOW SLAVE STATUS"""
        io_running = row.get("Slave_IO_Running", "No")
        sql_running = row.get("Slave_SQL_Running", "No")
        delay_sec = row.get("Seconds_Behind_Master", 0) or 0
        is_error = io_running != "Yes" or sql_running != "Yes"

        return {
            "master_host": row.get("Master_Host"),
            "master_port": row.get("Master_Port"),
            "master_user": row.get("Master_User"),
            "master_server_id": row.get("Master_Server_Id"),
            "io_running": io_running,
            "sql_running": sql_running,
            "io_running_error": row.get("Last_IO_Error"),
            "sql_running_error": row.get("Last_SQL_Error"),
            "master_log_file": row.get("Master_Log_File"),
            "read_master_log_pos": row.get("Read_Master_Log_Pos"),
            "relay_master_log_file": row.get("Relay_Master_Log_File"),
            "exec_master_log_pos": row.get("Exec_Master_Log_Pos"),
            "gtid_mode": None,
            "gtid_purged": None,
            "auto_position": row.get("Auto_Position"),
            "seconds_behind_master": delay_sec,
            "sql_delay": None,
            "heartbeat_period": None,
            "last_heartbeat_timestamp": None,
            "relay_log_space": row.get("Relay_Log_Space"),
            "slave_received_heartbeats": None,
            "skip_counter": row.get("Skip_Counter"),
            "until_condition": row.get("Until_Condition"),
            "until_log_file": row.get("Until_Log_File"),
            "until_log_pos": row.get("Until_Log_Pos"),
            "channel_name": None,
            "is_running": io_running == "Yes" and sql_running == "Yes",
            "is_error": is_error,
            "delay_sec": delay_sec
        }

    @staticmethod
    def _parse_8plus_status(row: Dict[str, Any]) -> Dict[str, Any]:
        """解析 MySQL 8.0+ SHOW REPLICA STATUS"""
        io_running = row.get("Replica_IO_Running", "No")
        sql_running = row.get("Replica_SQL_Running", "No")
        delay_sec = row.get("Seconds_Behind_Source", 0) or 0
        is_error = io_running != "Yes" or sql_running != "Yes"

        return {
            "master_host": row.get("Source_Host"),
            "master_port": row.get("Source_Port"),
            "master_user": row.get("Source_User"),
            "master_server_id": row.get("Source_Server_Id"),
            "master_uuid": row.get("Source_UUID"),
            "io_running": io_running,
            "sql_running": sql_running,
            "io_running_error": row.get("Last_IO_Error"),
            "sql_running_error": row.get("Last_SQL_Error"),
            "master_log_file": row.get("Source_Log_File"),
            "read_master_log_pos": row.get("Read_Source_Log_Pos"),
            "relay_master_log_file": row.get("Relay_Log_File"),
            "exec_master_log_pos": row.get("Exec_Source_Log_Pos"),
            "gtid_mode": row.get("Gtid_Mode"),
            "gtid_purged": row.get("Gtid_Purged"),
            "auto_position": row.get("Auto_Position"),
            "seconds_behind_master": delay_sec,
            "sql_delay": row.get("SQL_Delay"),
            "heartbeat_period": row.get("Heartbeat_Interval"),
            "last_heartbeat_timestamp": row.get("Last_Heartbeat_Timestamp"),
            "relay_log_space": row.get("Relay_Log_Space"),
            "slave_received_heartbeats": row.get("Received_Payload_Count"),
            "skip_counter": None,
            "until_condition": row.get("Until_Condition"),
            "until_log_file": row.get("Until_Log_File"),
            "until_log_pos": row.get("Until_Log_Pos"),
            "channel_name": row.get("Channel_Name"),
            "is_running": io_running == "Yes" and sql_running == "Yes",
            "is_error": is_error,
            "delay_sec": delay_sec
        }

    @staticmethod
    async def get_replication_topology(conn: DbConnection, password: str) -> Dict[str, Any]:
        """
        获取复制拓扑
        包括当前节点的服务器信息和所有从库节点
        """
        import aiomysql

        version = await ReplicationService._get_version(conn, password)
        version_num = ReplicationService._parse_version(version)

        connection = await aiomysql.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            connect_timeout=10
        )

        slave_hosts = []

        async with connection.cursor(aiomysql.DictCursor) as cursor:
            # 获取当前节点信息
            await cursor.execute("SHOW VARIABLES LIKE 'server_id'")
            server_id_row = await cursor.fetchone()
            local_server_id = int(server_id_row.get("Value", 0)) if server_id_row else 0

            await cursor.execute("SHOW VARIABLES LIKE 'hostname'")
            hostname_row = await cursor.fetchone()
            local_hostname = hostname_row.get("Value", "unknown") if hostname_row else "unknown"

            # 获取当前 binlog 位置（8.4 起 MASTER STATUS 被移除，走兼容层）
            from services.mysql_compat import fetch_binlog_status
            master_status = await fetch_binlog_status(cursor)

            await cursor.execute("SHOW VARIABLES LIKE 'port'")
            port_row = await cursor.fetchone()
            local_port = int(port_row.get("Value", 3306)) if port_row else 3306

            # 查询所有从库节点（通过 information_schema）
            await cursor.execute("""
                SELECT * FROM information_schema.PROCESSLIST
                WHERE command IN ('Binlog Dump', 'Binlog Dump GTID')
            """)
            binlog_dump_procs = await cursor.fetchall()

            for proc in binlog_dump_procs:
                host_info = proc.get("Host", "")
                if ":" in host_info:
                    slave_host = host_info.split(":")[0]
                else:
                    slave_host = host_info

                slave_hosts.append({
                    "server_id": 0,
                    "host": slave_host,
                    "port": 0,
                    "role": "slave",
                    "is_local": False,
                    "binlog_file": None,
                    "binlog_pos": None,
                    "gtidExecuted": None,
                    "slave_hosts": []
                })

            # 尝试获取 slave 列表（8.0+）
            if version_num >= 80000:
                try:
                    await cursor.execute("""
                        SELECT Host, Port, Server_Id, Source_UUID
                        FROM performance_schema.replication_connection_configuration
                    """)
                    replica_configs = await cursor.fetchall()
                    for cfg in replica_configs:
                        host_info = cfg.get("Host", "")
                        slave_hosts.append({
                            "server_id": cfg.get("Server_Id", 0),
                            "host": host_info,
                            "port": cfg.get("Port", 0),
                            "role": "slave",
                            "is_local": False,
                            "binlog_file": None,
                            "binlog_pos": None,
                            "gtidExecuted": cfg.get("Source_UUID"),
                            "slave_hosts": []
                        })
                except Exception:
                    pass

        connection.close()

        # 判断角色
        is_slave = len(slave_hosts) > 0 or (await ReplicationService.get_replication_status(conn, password)).get("is_slave", False)
        is_master = len(slave_hosts) > 0

        # 获取 GTID 信息
        gtid_info = {}
        try:
            connection2 = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                connect_timeout=5
            )
            async with connection2.cursor(aiomysql.DictCursor) as cursor:
                await cursor.execute("SHOW VARIABLES LIKE 'gtid_executed'")
                gtid_row = await cursor.fetchone()
                if gtid_row:
                    gtid_info["executed"] = gtid_row.get("Value", "")
            connection2.close()
        except Exception:
            pass

        return {
            "local_server_id": local_server_id,
            "local_host": local_hostname,
            "local_port": local_port,
            "is_master": is_master,
            "is_slave": is_slave,
            "replication_status": (await ReplicationService.get_replication_status(conn, password)).get("status"),
            "slave_hosts": slave_hosts,
            "version": version_num,
            "gtid_info": gtid_info,
            "binlog_position": {
                "file": master_status.get("File") if master_status else None,
                "pos": master_status.get("Position", 0) if master_status else 0,
                "gtid": master_status.get("Executed_Gtid_Set", "") if master_status else ""
            } if master_status else None
        }

    @staticmethod
    async def get_server_info(conn: DbConnection, password: str) -> Dict[str, Any]:
        """获取服务器基本信息"""
        import aiomysql

        connection = await aiomysql.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            connect_timeout=10
        )

        async with connection.cursor(aiomysql.DictCursor) as cursor:
            await cursor.execute("SELECT VERSION() as version")
            version_row = await cursor.fetchone()

            await cursor.execute("SHOW VARIABLES LIKE 'server_id'")
            server_id_row = await cursor.fetchone()

            await cursor.execute("SHOW VARIABLES LIKE 'hostname'")
            hostname_row = await cursor.fetchone()

            await cursor.execute("SHOW VARIABLES LIKE 'port'")
            port_row = await cursor.fetchone()

            from services.mysql_compat import fetch_binlog_status
            master_status = await fetch_binlog_status(cursor)

        connection.close()

        return {
            "version": (version_row.get("version") or version_row.get("Version") or "") if version_row else "",
            "version_num": ReplicationService._parse_version(
                (version_row.get("version") or version_row.get("Version") or "5.7.0") if version_row else "5.7.0"
            ),
            "server_id": int(server_id_row.get("Value", 0)) if server_id_row else 0,
            "hostname": hostname_row.get("Value", "") if hostname_row else "",
            "port": int(port_row.get("Value", 3306)) if port_row else 3306,
            "current_binlog": master_status.get("File") if master_status else None,
            "binlog_position": master_status.get("Position", 0) if master_status else 0
        }
