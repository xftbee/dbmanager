"""
Database executor services for MySQL, PostgreSQL, MongoDB, Redis
"""
import time
import json
import asyncio
import datetime
from typing import Any, Dict, List, Optional, Tuple
from models.connection import DbConnection
from services.connection_service import ConnectionService


class MySQLExecutor:
    @staticmethod
    async def test_connection(conn: DbConnection, password: str) -> Tuple[bool, str, float]:
        import aiomysql
        start = time.time()
        try:
            connection = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                db=conn.database or None,
                connect_timeout=5
            )
            connection.close()
            latency = (time.time() - start) * 1000
            return True, "连接成功", latency
        except Exception as e:
            return False, str(e), 0

    @staticmethod
    async def execute_query(conn: DbConnection, password: str, database: str, sql: str, limit: int = 1000) -> Dict[str, Any]:
        import aiomysql
        start = time.time()
        try:
            connection = await aiomysql.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                db=database or conn.database,
                connect_timeout=10, charset='utf8mb4'
            )
            async with connection.cursor() as cursor:
                await cursor.execute(sql)
                sql_upper = sql.strip().upper()
                
                if sql_upper.startswith(('SELECT', 'SHOW', 'DESCRIBE', 'EXPLAIN', 'DESC')):
                    rows_raw = await cursor.fetchmany(limit)
                    columns = [d[0] for d in cursor.description] if cursor.description else []
                    rows = [[str(v) if v is not None else None for v in row] for row in rows_raw]
                    exec_time = (time.time() - start) * 1000
                    connection.close()
                    return {
                        "columns": columns, "rows": rows,
                        "total_rows": len(rows), "execution_time_ms": exec_time,
                        "affected_rows": None, "sql_type": "SELECT"
                    }
                else:
                    await connection.commit()
                    affected = cursor.rowcount
                    exec_time = (time.time() - start) * 1000
                    connection.close()
                    sql_type = sql.strip().split()[0].upper()
                    return {
                        "columns": [], "rows": [],
                        "total_rows": 0, "execution_time_ms": exec_time,
                        "affected_rows": affected, "sql_type": sql_type,
                        "message": f"执行成功，影响 {affected} 行"
                    }
        except Exception as e:
            raise Exception(f"MySQL执行错误: {str(e)}")

    @staticmethod
    async def get_databases(conn: DbConnection, password: str) -> List[str]:
        import aiomysql
        connection = await aiomysql.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            connect_timeout=5
        )
        async with connection.cursor() as cursor:
            await cursor.execute("SHOW DATABASES")
            rows = await cursor.fetchall()
        connection.close()
        return [r[0] for r in rows]

    @staticmethod
    async def get_tables(conn: DbConnection, password: str, database: str) -> List[Dict]:
        import aiomysql
        connection = await aiomysql.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            db=database, connect_timeout=5
        )
        async with connection.cursor() as cursor:
            await cursor.execute(
                "SELECT TABLE_NAME, TABLE_TYPE, TABLE_ROWS, DATA_LENGTH "
                "FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s ORDER BY TABLE_NAME",
                (database,)
            )
            rows = await cursor.fetchall()
        connection.close()
        return [{"name": r[0], "type": r[1], "rows": r[2], "size": r[3]} for r in rows]

    @staticmethod
    async def get_table_schema(conn: DbConnection, password: str, database: str, table: str) -> Dict:
        import aiomysql
        from core.sql_safety import validate_identifier, quote_ident
        table = quote_ident(validate_identifier(table, "表名"))
        connection = await aiomysql.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            db=database, connect_timeout=5
        )
        async with connection.cursor() as cursor:
            await cursor.execute(f"DESCRIBE {table}")
            cols = await cursor.fetchall()
            await cursor.execute(f"SHOW INDEX FROM {table}")
            idxs = await cursor.fetchall()
        connection.close()
        columns = [{"field": c[0], "type": c[1], "null": c[2], "key": c[3], "default": c[4], "extra": c[5]} for c in cols]
        indexes = [{"name": i[2], "column": i[4], "unique": not i[1]} for i in idxs]
        return {"columns": columns, "indexes": indexes}


class PostgreSQLExecutor:
    @staticmethod
    async def test_connection(conn: DbConnection, password: str) -> Tuple[bool, str, float]:
        import asyncpg
        start = time.time()
        try:
            connection = await asyncpg.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                database=conn.database or "postgres",
                timeout=5
            )
            await connection.close()
            latency = (time.time() - start) * 1000
            return True, "连接成功", latency
        except Exception as e:
            return False, str(e), 0

    @staticmethod
    async def execute_query(conn: DbConnection, password: str, database: str, sql: str, limit: int = 1000) -> Dict[str, Any]:
        import asyncpg
        start = time.time()
        try:
            connection = await asyncpg.connect(
                host=conn.host, port=conn.port,
                user=conn.username, password=password,
                database=database or conn.database or "postgres",
                timeout=10
            )
            sql_upper = sql.strip().upper()
            if sql_upper.startswith(('SELECT', 'SHOW', 'WITH', 'EXPLAIN')):
                rows = await connection.fetch(f"{sql} LIMIT {limit}" if 'LIMIT' not in sql_upper else sql)
                columns = list(rows[0].keys()) if rows else []
                data = [[str(v) if v is not None else None for v in row.values()] for row in rows]
                exec_time = (time.time() - start) * 1000
                await connection.close()
                return {"columns": columns, "rows": data, "total_rows": len(data), "execution_time_ms": exec_time, "affected_rows": None, "sql_type": "SELECT"}
            else:
                result = await connection.execute(sql)
                exec_time = (time.time() - start) * 1000
                await connection.close()
                # asyncpg 的状态串：DML 是 "INSERT 0 1"/"UPDATE 3"，DDL 是
                # "ALTER TABLE" 这种没有行数的文本 —— 直接 int(最后一段) 会在
                # DDL 上抛 ValueError，把已经成功的 DDL 误报成执行失败。
                last = (result or "").strip().split()[-1:] or [""]
                affected = int(last[0]) if last[0].isdigit() else 0
                return {"columns": [], "rows": [], "total_rows": 0, "execution_time_ms": exec_time, "affected_rows": affected, "sql_type": sql.strip().split()[0].upper(), "message": f"执行成功，影响 {affected} 行"}
        except Exception as e:
            raise Exception(f"PostgreSQL执行错误: {str(e)}")

    @staticmethod
    async def get_databases(conn: DbConnection, password: str) -> List[str]:
        import asyncpg
        connection = await asyncpg.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            database="postgres", timeout=5
        )
        rows = await connection.fetch("SELECT datname FROM pg_database WHERE datistemplate = false ORDER BY datname")
        await connection.close()
        return [r["datname"] for r in rows]

    @staticmethod
    async def get_tables(conn: DbConnection, password: str, database: str) -> List[Dict]:
        import asyncpg
        connection = await asyncpg.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            database=database, timeout=5
        )
        rows = await connection.fetch(
            "SELECT table_name, table_type FROM information_schema.tables "
            "WHERE table_schema = 'public' ORDER BY table_name"
        )
        await connection.close()
        return [{"name": r["table_name"], "type": r["table_type"]} for r in rows]

    @staticmethod
    async def get_table_schema(conn: DbConnection, password: str, database: str, table: str) -> Dict:
        import asyncpg
        connection = await asyncpg.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            database=database, timeout=5
        )
        cols = await connection.fetch(
            "SELECT column_name, data_type, is_nullable, column_default "
            "FROM information_schema.columns WHERE table_name=$1 ORDER BY ordinal_position",
            table
        )
        idxs = await connection.fetch(
            "SELECT indexname, indexdef FROM pg_indexes WHERE tablename=$1", table
        )
        await connection.close()
        columns = [{"field": c["column_name"], "type": c["data_type"], "null": c["is_nullable"], "default": c["column_default"]} for c in cols]
        indexes = [{"name": i["indexname"], "definition": i["indexdef"]} for i in idxs]
        return {"columns": columns, "indexes": indexes}


class MongoDBExecutor:
    @staticmethod
    async def test_connection(conn: DbConnection, password: str) -> Tuple[bool, str, float]:
        from motor.motor_asyncio import AsyncIOMotorClient
        start = time.time()
        try:
            uri = MongoDBExecutor._build_uri(conn, password)
            client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)
            await client.admin.command('ping')
            client.close()
            latency = (time.time() - start) * 1000
            return True, "连接成功", latency
        except Exception as e:
            return False, str(e), 0

    @staticmethod
    def _build_uri(conn: DbConnection, password: str) -> str:
        if conn.username and password:
            return f"mongodb://{conn.username}:{password}@{conn.host}:{conn.port}"
        return f"mongodb://{conn.host}:{conn.port}"

    @staticmethod
    async def execute_query(conn: DbConnection, password: str, database: str, command: str, limit: int = 1000) -> Dict[str, Any]:
        from motor.motor_asyncio import AsyncIOMotorClient
        start = time.time()
        try:
            uri = MongoDBExecutor._build_uri(conn, password)
            client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=10000)
            db = client[database or conn.database or "admin"]
            cmd = json.loads(command)
            result = await db.command(cmd)
            exec_time = (time.time() - start) * 1000
            client.close()
            return {
                "columns": ["result"], "rows": [[json.dumps(result, default=str)]],
                "total_rows": 1, "execution_time_ms": exec_time,
                "affected_rows": None, "sql_type": "COMMAND"
            }
        except Exception as e:
            raise Exception(f"MongoDB执行错误: {str(e)}")

    @staticmethod
    async def get_databases(conn: DbConnection, password: str) -> List[str]:
        from motor.motor_asyncio import AsyncIOMotorClient
        uri = MongoDBExecutor._build_uri(conn, password)
        client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)
        dbs = await client.list_database_names()
        client.close()
        return dbs

    @staticmethod
    async def get_collections(conn: DbConnection, password: str, database: str) -> List[Dict]:
        from motor.motor_asyncio import AsyncIOMotorClient
        uri = MongoDBExecutor._build_uri(conn, password)
        client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)
        db = client[database]
        collections = await db.list_collection_names()
        result = []
        for col in collections:
            try:
                count = await db[col].estimated_document_count()
                result.append({"name": col, "type": "collection", "rows": count})
            except Exception:
                result.append({"name": col, "type": "collection", "rows": None})
        client.close()
        return result


class RedisExecutor:
    @staticmethod
    async def test_connection(conn: DbConnection, password: str) -> Tuple[bool, str, float]:
        import redis.asyncio as aioredis
        start = time.time()
        try:
            r = aioredis.Redis(host=conn.host, port=conn.port, password=password or None, socket_connect_timeout=5)
            await r.ping()
            await r.aclose()
            latency = (time.time() - start) * 1000
            return True, "连接成功", latency
        except Exception as e:
            return False, str(e), 0

    @staticmethod
    async def execute_command(conn: DbConnection, password: str, command: str) -> Dict[str, Any]:
        import redis.asyncio as aioredis
        start = time.time()
        try:
            r = aioredis.Redis(host=conn.host, port=conn.port, password=password or None, decode_responses=True)
            parts = command.strip().split()
            cmd_name = parts[0].upper()
            args = parts[1:] if len(parts) > 1 else []
            result = await r.execute_command(cmd_name, *args)
            exec_time = (time.time() - start) * 1000
            await r.aclose()
            if isinstance(result, (list, tuple)):
                columns = ["index", "value"]
                rows = [[str(i), str(v)] for i, v in enumerate(result)]
            elif isinstance(result, dict):
                columns = ["key", "value"]
                rows = [[k, str(v)] for k, v in result.items()]
            else:
                columns = ["result"]
                rows = [[str(result)]]
            return {"columns": columns, "rows": rows, "total_rows": len(rows), "execution_time_ms": exec_time, "affected_rows": None, "sql_type": cmd_name}
        except Exception as e:
            raise Exception(f"Redis执行错误: {str(e)}")

    @staticmethod
    async def get_databases(conn: DbConnection, password: str) -> List[str]:
        import redis.asyncio as aioredis
        r = aioredis.Redis(host=conn.host, port=conn.port, password=password or None, decode_responses=True)
        info = await r.info("keyspace")
        await r.aclose()
        dbs = list(info.keys()) if info else ["db0"]
        return dbs if dbs else [f"db{i}" for i in range(16)]

    @staticmethod
    async def get_keys(conn: DbConnection, password: str, pattern: str = "*", db_index: int = 0, limit: int = 100) -> List[Dict]:
        import redis.asyncio as aioredis
        r = aioredis.Redis(host=conn.host, port=conn.port, password=password or None, db=db_index, decode_responses=True)
        keys = []
        count = 0
        async for key in r.scan_iter(match=pattern, count=100):
            if count >= limit:
                break
            key_type = await r.type(key)
            ttl = await r.ttl(key)
            keys.append({"name": key, "type": key_type, "ttl": ttl})
            count += 1
        await r.aclose()
        return keys


# ============= TiDB Executor (MySQL 兼容) =============
class TiDBExecutor:
    """TiDB：使用 MySQL 协议，默认端口 4000"""

    @staticmethod
    async def test_connection(conn: DbConnection, password: str) -> Tuple[bool, str, float]:
        return await MySQLExecutor.test_connection(conn, password)

    @staticmethod
    async def execute_query(conn: DbConnection, password: str, database: str, sql: str, limit: int = 1000) -> Dict[str, Any]:
        return await MySQLExecutor.execute_query(conn, password, database, sql, limit)

    @staticmethod
    async def get_databases(conn: DbConnection, password: str) -> List[str]:
        return await MySQLExecutor.get_databases(conn, password)

    @staticmethod
    async def get_tables(conn: DbConnection, password: str, database: str) -> List[Dict]:
        return await MySQLExecutor.get_tables(conn, password, database)

    @staticmethod
    async def get_table_schema(conn: DbConnection, password: str, database: str, table: str) -> Dict:
        return await MySQLExecutor.get_table_schema(conn, password, database, table)


# ============= OceanBase Executor (MySQL 租户模式) =============
class OceanBaseExecutor:
    """OceanBase MySQL 租户：使用 MySQL 协议，默认端口 2883"""

    @staticmethod
    async def test_connection(conn: DbConnection, password: str) -> Tuple[bool, str, float]:
        return await MySQLExecutor.test_connection(conn, password)

    @staticmethod
    async def execute_query(conn: DbConnection, password: str, database: str, sql: str, limit: int = 1000) -> Dict[str, Any]:
        return await MySQLExecutor.execute_query(conn, password, database, sql, limit)

    @staticmethod
    async def get_databases(conn: DbConnection, password: str) -> List[str]:
        return await MySQLExecutor.get_databases(conn, password)

    @staticmethod
    async def get_tables(conn: DbConnection, password: str, database: str) -> List[Dict]:
        return await MySQLExecutor.get_tables(conn, password, database)

    @staticmethod
    async def get_table_schema(conn: DbConnection, password: str, database: str, table: str) -> Dict:
        return await MySQLExecutor.get_table_schema(conn, password, database, table)


# ============= OpenGauss Executor (PostgreSQL 兼容) =============
class OpenGaussExecutor:
    """OpenGauss：使用 PostgreSQL 协议，兼容 asyncpg"""

    @staticmethod
    async def test_connection(conn: DbConnection, password: str) -> Tuple[bool, str, float]:
        return await PostgreSQLExecutor.test_connection(conn, password)

    @staticmethod
    async def execute_query(conn: DbConnection, password: str, database: str, sql: str, limit: int = 1000) -> Dict[str, Any]:
        return await PostgreSQLExecutor.execute_query(conn, password, database, sql, limit)

    @staticmethod
    async def get_databases(conn: DbConnection, password: str) -> List[str]:
        return await PostgreSQLExecutor.get_databases(conn, password)

    @staticmethod
    async def get_tables(conn: DbConnection, password: str, database: str) -> List[Dict]:
        return await PostgreSQLExecutor.get_tables(conn, password, database)

    @staticmethod
    async def get_table_schema(conn: DbConnection, password: str, database: str, table: str) -> Dict:
        return await PostgreSQLExecutor.get_table_schema(conn, password, database, table)


# ============= ClickHouse Executor (HTTP 协议，端口 8123) =============
class ClickHouseExecutor:
    """ClickHouse：通过 HTTP 接口 (port 8123) 或 clickhouse-connect 连接"""

    @staticmethod
    def _build_url(conn: DbConnection) -> str:
        return f"http://{conn.host}:{conn.port}"

    @staticmethod
    async def test_connection(conn: DbConnection, password: str) -> Tuple[bool, str, float]:
        import aiohttp
        start = time.time()
        try:
            url = ClickHouseExecutor._build_url(conn)
            auth = aiohttp.BasicAuth(conn.username or "default", password or "")
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"{url}/",
                    auth=auth,
                    timeout=aiohttp.ClientTimeout(total=5)
                ) as resp:
                    text = await resp.text()
                    if resp.status == 200 and "Ok." in text:
                        latency = (time.time() - start) * 1000
                        return True, "连接成功", latency
                    else:
                        return False, f"HTTP {resp.status}: {text[:200]}", 0
        except Exception as e:
            return False, str(e), 0

    @staticmethod
    async def execute_query(conn: DbConnection, password: str, database: str, sql: str, limit: int = 1000) -> Dict[str, Any]:
        import aiohttp
        start = time.time()
        try:
            url = ClickHouseExecutor._build_url(conn)
            auth = aiohttp.BasicAuth(conn.username or "default", password or "")
            db_param = database or conn.database or "default"
            # ClickHouse HTTP 接口：以 JSONCompact 格式返回
            query_sql = sql.strip()
            sql_upper = query_sql.upper()
            if sql_upper.startswith(("SELECT", "SHOW", "DESCRIBE", "EXPLAIN", "WITH")):
                # 追加 FORMAT JSONCompact
                if "FORMAT" not in sql_upper:
                    query_sql += " FORMAT JSONCompact"
            params = {"database": db_param, "default_format": "JSONCompact"}
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url,
                    data=query_sql.encode("utf-8"),
                    auth=auth,
                    params=params,
                    timeout=aiohttp.ClientTimeout(total=30)
                ) as resp:
                    text = await resp.text()
                    if resp.status != 200:
                        raise Exception(f"ClickHouse错误: {text[:500]}")
                    exec_time = (time.time() - start) * 1000
                    if sql_upper.startswith(("SELECT", "SHOW", "DESCRIBE", "EXPLAIN", "WITH")):
                        try:
                            data = json.loads(text)
                            columns = [m["name"] for m in data.get("meta", [])]
                            rows = [[str(v) if v is not None else None for v in row] for row in data.get("data", [])]
                            return {
                                "columns": columns, "rows": rows,
                                "total_rows": len(rows), "execution_time_ms": exec_time,
                                "affected_rows": None, "sql_type": "SELECT"
                            }
                        except Exception:
                            return {
                                "columns": ["result"], "rows": [[text[:2000]]],
                                "total_rows": 1, "execution_time_ms": exec_time,
                                "affected_rows": None, "sql_type": "SELECT"
                            }
                    else:
                        return {
                            "columns": [], "rows": [],
                            "total_rows": 0, "execution_time_ms": exec_time,
                            "affected_rows": 0, "sql_type": query_sql.strip().split()[0].upper(),
                            "message": "执行成功"
                        }
        except Exception as e:
            raise Exception(f"ClickHouse执行错误: {str(e)}")

    @staticmethod
    async def get_databases(conn: DbConnection, password: str) -> List[str]:
        import aiohttp
        url = ClickHouseExecutor._build_url(conn)
        auth = aiohttp.BasicAuth(conn.username or "default", password or "")
        async with aiohttp.ClientSession() as session:
            async with session.post(
                url,
                data=b"SHOW DATABASES FORMAT JSONCompact",
                auth=auth,
                timeout=aiohttp.ClientTimeout(total=5)
            ) as resp:
                text = await resp.text()
                data = json.loads(text)
                return [row[0] for row in data.get("data", [])]

    @staticmethod
    async def get_tables(conn: DbConnection, password: str, database: str) -> List[Dict]:
        import aiohttp
        url = ClickHouseExecutor._build_url(conn)
        auth = aiohttp.BasicAuth(conn.username or "default", password or "")
        sql = f"SELECT name, engine FROM system.tables WHERE database = '{database}' ORDER BY name FORMAT JSONCompact"
        async with aiohttp.ClientSession() as session:
            async with session.post(
                url,
                data=sql.encode(),
                auth=auth,
                timeout=aiohttp.ClientTimeout(total=5)
            ) as resp:
                text = await resp.text()
                data = json.loads(text)
                return [{"name": row[0], "type": row[1]} for row in data.get("data", [])]

    @staticmethod
    async def get_table_schema(conn: DbConnection, password: str, database: str, table: str) -> Dict:
        import aiohttp
        from core.sql_safety import validate_identifier, quote_ident
        url = ClickHouseExecutor._build_url(conn)
        auth = aiohttp.BasicAuth(conn.username or "default", password or "")
        _db = quote_ident(validate_identifier(database, "库名"))
        _tb = quote_ident(validate_identifier(table, "表名"))
        sql = f"DESCRIBE TABLE {_db}.{_tb} FORMAT JSONCompact"
        async with aiohttp.ClientSession() as session:
            async with session.post(
                url,
                data=sql.encode(),
                auth=auth,
                timeout=aiohttp.ClientTimeout(total=5)
            ) as resp:
                text = await resp.text()
                data = json.loads(text)
                columns = [
                    {"field": row[0], "type": row[1], "null": "YES" if row[3] else "NO", "default": row[4], "extra": ""}
                    for row in data.get("data", [])
                ]
                return {"columns": columns, "indexes": []}


# ============= StarRocks Executor (MySQL 兼容协议，端口 9030) =============
class StarRocksExecutor:
    """StarRocks：兼容 MySQL 协议，默认端口 9030"""

    @staticmethod
    async def test_connection(conn: DbConnection, password: str) -> Tuple[bool, str, float]:
        return await MySQLExecutor.test_connection(conn, password)

    @staticmethod
    async def execute_query(conn: DbConnection, password: str, database: str, sql: str, limit: int = 1000) -> Dict[str, Any]:
        return await MySQLExecutor.execute_query(conn, password, database, sql, limit)

    @staticmethod
    async def get_databases(conn: DbConnection, password: str) -> List[str]:
        return await MySQLExecutor.get_databases(conn, password)

    @staticmethod
    async def get_tables(conn: DbConnection, password: str, database: str) -> List[Dict]:
        return await MySQLExecutor.get_tables(conn, password, database)

    @staticmethod
    async def get_table_schema(conn: DbConnection, password: str, database: str, table: str) -> Dict:
        return await MySQLExecutor.get_table_schema(conn, password, database, table)


# ============= Doris Executor (MySQL 兼容协议，端口 9030) =============
class DorisExecutor:
    """Apache Doris：兼容 MySQL 协议，默认前端 MySQL 端口 9030"""

    @staticmethod
    async def test_connection(conn: DbConnection, password: str) -> Tuple[bool, str, float]:
        return await MySQLExecutor.test_connection(conn, password)

    @staticmethod
    async def execute_query(conn: DbConnection, password: str, database: str, sql: str, limit: int = 1000) -> Dict[str, Any]:
        return await MySQLExecutor.execute_query(conn, password, database, sql, limit)

    @staticmethod
    async def get_databases(conn: DbConnection, password: str) -> List[str]:
        return await MySQLExecutor.get_databases(conn, password)

    @staticmethod
    async def get_tables(conn: DbConnection, password: str, database: str) -> List[Dict]:
        return await MySQLExecutor.get_tables(conn, password, database)

    @staticmethod
    async def get_table_schema(conn: DbConnection, password: str, database: str, table: str) -> Dict:
        return await MySQLExecutor.get_table_schema(conn, password, database, table)


# ============= Greenplum Executor (PostgreSQL 兼容，端口 5432) =============
class GreenplumExecutor:
    """Greenplum：基于 PostgreSQL，使用 asyncpg 连接"""

    @staticmethod
    async def test_connection(conn: DbConnection, password: str) -> Tuple[bool, str, float]:
        return await PostgreSQLExecutor.test_connection(conn, password)

    @staticmethod
    async def execute_query(conn: DbConnection, password: str, database: str, sql: str, limit: int = 1000) -> Dict[str, Any]:
        return await PostgreSQLExecutor.execute_query(conn, password, database, sql, limit)

    @staticmethod
    async def get_databases(conn: DbConnection, password: str) -> List[str]:
        return await PostgreSQLExecutor.get_databases(conn, password)

    @staticmethod
    async def get_tables(conn: DbConnection, password: str, database: str) -> List[Dict]:
        return await PostgreSQLExecutor.get_tables(conn, password, database)

    @staticmethod
    async def get_table_schema(conn: DbConnection, password: str, database: str, table: str) -> Dict:
        return await PostgreSQLExecutor.get_table_schema(conn, password, database, table)


# ============= DM8 Executor (达梦数据库，端口 5236) =============
class DM8Executor:
    """达梦数据库 DM8：使用 dmPython 连接，降级时尝试 pyodbc"""

    @staticmethod
    async def test_connection(conn: DbConnection, password: str) -> Tuple[bool, str, float]:
        start = time.time()
        try:
            import dmPython
            loop = asyncio.get_event_loop()
            def _connect():
                c = dmPython.connect(
                    user=conn.username or "SYSDBA",
                    password=password or "",
                    server=conn.host,
                    port=conn.port
                )
                c.close()
            await loop.run_in_executor(None, _connect)
            latency = (time.time() - start) * 1000
            return True, "连接成功", latency
        except ImportError:
            return False, "未安装达梦驱动(dmPython)，请联系管理员安装", 0
        except Exception as e:
            return False, str(e), 0

    @staticmethod
    async def execute_query(conn: DbConnection, password: str, database: str, sql: str, limit: int = 1000) -> Dict[str, Any]:
        start = time.time()
        try:
            import dmPython
            loop = asyncio.get_event_loop()
            def _execute():
                c = dmPython.connect(
                    user=conn.username or "SYSDBA",
                    password=password or "",
                    server=conn.host,
                    port=conn.port
                )
                cur = c.cursor()
                cur.execute(sql)
                sql_upper = sql.strip().upper()
                if sql_upper.startswith(("SELECT", "SHOW", "DESCRIBE", "EXPLAIN")):
                    rows_raw = cur.fetchmany(limit)
                    columns = [d[0] for d in cur.description] if cur.description else []
                    rows = [[str(v) if v is not None else None for v in row] for row in rows_raw]
                    c.close()
                    return {"columns": columns, "rows": rows, "total_rows": len(rows),
                            "execution_time_ms": 0, "affected_rows": None, "sql_type": "SELECT"}
                else:
                    c.commit()
                    affected = cur.rowcount
                    c.close()
                    return {"columns": [], "rows": [], "total_rows": 0,
                            "execution_time_ms": 0, "affected_rows": affected,
                            "sql_type": sql.strip().split()[0].upper(),
                            "message": f"执行成功，影响 {affected} 行"}
            result = await loop.run_in_executor(None, _execute)
            result["execution_time_ms"] = (time.time() - start) * 1000
            return result
        except ImportError:
            raise Exception("未安装达梦驱动(dmPython)，请联系管理员安装")
        except Exception as e:
            raise Exception(f"达梦执行错误: {str(e)}")

    @staticmethod
    async def get_databases(conn: DbConnection, password: str) -> List[str]:
        try:
            result = await DM8Executor.execute_query(
                conn, password, None,
                "SELECT NAME FROM V$DATABASE", 100
            )
            return [row[0] for row in result.get("rows", [])]
        except Exception:
            return ["DAMENG"]

    @staticmethod
    async def get_tables(conn: DbConnection, password: str, database: str) -> List[Dict]:
        try:
            result = await DM8Executor.execute_query(
                conn, password, database,
                f"SELECT TABLE_NAME, 'TABLE' AS TABLE_TYPE FROM ALL_TABLES WHERE OWNER = '{(database or '').upper()}' ORDER BY TABLE_NAME",
                1000
            )
            return [{"name": row[0], "type": row[1]} for row in result.get("rows", [])]
        except Exception as e:
            raise Exception(f"获取达梦表列表失败: {str(e)}")

    @staticmethod
    async def get_table_schema(conn: DbConnection, password: str, database: str, table: str) -> Dict:
        try:
            result = await DM8Executor.execute_query(
                conn, password, database,
                f"SELECT COLUMN_NAME, DATA_TYPE, NULLABLE, DATA_DEFAULT FROM ALL_TAB_COLUMNS "
                f"WHERE OWNER = '{(database or '').upper()}' AND TABLE_NAME = '{table.upper()}' ORDER BY COLUMN_ID",
                1000
            )
            columns = [{"field": row[0], "type": row[1], "null": row[2], "default": row[3], "extra": ""} for row in result.get("rows", [])]
            return {"columns": columns, "indexes": []}
        except Exception as e:
            raise Exception(f"获取达梦表结构失败: {str(e)}")


# ============= Oracle Executor (python-oracledb thin 模式) =============
class OracleExecutor:
    """Oracle：python-oracledb **thin 模式**（不需要 Instant Client）

    两个与 MySQL/PG 不同、必须写清楚的前提：

    1. **thin 模式只认 service_name，不认 SID**。DSN 只能是
       `host:port/service_name`；想用 SID（如 `ORCL`）就得装 Instant Client 走
       thick 模式，那样部署成本陡增（每台机器都要装几百 MB 的客户端库）。
       所以平台里实例的 `database` 字段在 Oracle 上表示 **service_name**
       （`ORCLPDB1` / `XEPDB1` / `pdb1.xxx.oraclecloud.com`），不是 schema。
       schema 由连接用户决定（`SCOTT` 就是 `SCOTT` 的 schema）。

    2. **oracledb 是同步驱动**（2.x 没有 async API）。所有调用都丢进线程池，
       否则一次网络超时会把整个事件循环钉住 5 秒 —— 采集是 15s 一次的定时任务，
       一旦钉住，同进程里其他实例的采集和 API 请求一起卡。

    `cursor.fetchmany(limit)` 就够了，**不要**去包 `ROWNUM <= n`：
    thin 模式是分批取数，服务端不会一次把全部结果推过来；而给任意 SQL 外包一层
    `SELECT * FROM (...) WHERE ROWNUM <= n` 会在 SQL 本身带 ORDER BY / 集合运算 /
    hints 时直接语法报错（DM8 executor 那种拼字符串还顺带留了注入面）。
    """
    _CONNECT_TIMEOUT = 5

    @staticmethod
    def _dsn(conn: DbConnection) -> str:
        host = getattr(conn, "host", None) or "127.0.0.1"
        port = int(getattr(conn, "port", None) or 1521)
        service = (getattr(conn, "database", None) or "").strip()
        return f"{host}:{port}/{service}" if service else f"{host}:{port}"

    @staticmethod
    def _connect(conn: DbConnection, password: str):
        """同步建连（调用方负责放进线程池）。"""
        import oracledb

        kwargs = dict(
            user=getattr(conn, "username", None) or "system",
            password=password or "",
            dsn=OracleExecutor._dsn(conn),
        )
        try:
            return oracledb.connect(tcp_connect_timeout=OracleExecutor._CONNECT_TIMEOUT, **kwargs)
        except TypeError:
            # 2.x 早期版本没有 tcp_connect_timeout，退化后靠 socket 层默认超时
            return oracledb.connect(**kwargs)

    @staticmethod
    def _cell(value: Any) -> Any:
        """Oracle 类型 → 可 JSON 序列化的字符串。

        thin 模式下 DATE/TIMESTAMP 直接给 datetime，RAW 给 bytes，
        CLOB/BLOB 给 LOB 句柄（不 read 出来会显示成 `<oracledb.LOB object>`）。
        """
        if value is None:
            return None
        if isinstance(value, (bytes, bytearray)):
            return value.hex()
        if isinstance(value, str):
            return value
        if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
            return value.isoformat(sep=" ") if isinstance(value, datetime.datetime) else value.isoformat()
        if hasattr(value, "read"):  # LOB
            try:
                content = value.read()
                return content.hex() if isinstance(content, (bytes, bytearray)) else content
            except Exception:  # noqa: BLE001  LOB 已被消费/连接已关
                return None
        return str(value)

    @staticmethod
    async def test_connection(conn: DbConnection, password: str) -> Tuple[bool, str, float]:
        start = time.time()
        loop = asyncio.get_event_loop()

        def _probe() -> str:
            c = OracleExecutor._connect(conn, password)
            try:
                with c.cursor() as cur:
                    cur.execute("SELECT banner FROM v$version WHERE ROWNUM = 1")
                    row = cur.fetchone()
                return str(row[0]) if row else ""
            finally:
                c.close()

        try:
            banner = await loop.run_in_executor(None, _probe)
            latency = (time.time() - start) * 1000
            msg = "连接成功"
            if banner:
                msg = f"连接成功（{banner.splitlines()[0][:60]}）"
            return True, msg, latency
        except ImportError:
            return False, "未安装 Oracle 驱动(python-oracledb)，请 pip install oracledb", 0
        except Exception as e:  # noqa: BLE001
            return False, _friendly_oracle_error(e, conn), 0

    @staticmethod
    async def execute_query(conn: DbConnection, password: str, database: str, sql: str, limit: int = 1000) -> Dict[str, Any]:
        start = time.time()
        loop = asyncio.get_event_loop()

        def _run() -> Dict[str, Any]:
            c = OracleExecutor._connect(conn, password)
            try:
                with c.cursor() as cur:
                    cur.execute(sql)
                    head = sql.strip().lstrip("(").upper()
                    # WITH 必须算查询：Oracle 里 CTE 是常规写法，判成写操作会执行 commit
                    # 并把结果集丢掉，界面显示「执行成功，影响 0 行」—— 静默吞结果
                    if head.startswith(("SELECT", "WITH", "SHOW", "DESCRIBE", "DESC", "EXPLAIN")):
                        rows_raw = cur.fetchmany(limit)
                        columns = [d[0] for d in cur.description] if cur.description else []
                        rows = [[OracleExecutor._cell(v) for v in row] for row in rows_raw]
                        return {"columns": columns, "rows": rows, "total_rows": len(rows),
                                "execution_time_ms": 0, "affected_rows": None, "sql_type": "SELECT"}
                    affected = cur.rowcount
                    c.commit()
                    return {"columns": [], "rows": [], "total_rows": 0,
                            "execution_time_ms": 0, "affected_rows": affected,
                            "sql_type": head.split()[0] if head else "",
                            "message": f"执行成功，影响 {affected} 行"}
            finally:
                c.close()

        try:
            result = await loop.run_in_executor(None, _run)
            result["execution_time_ms"] = (time.time() - start) * 1000
            return result
        except ImportError:
            raise Exception("未安装 Oracle 驱动(python-oracledb)，请执行 pip install oracledb")
        except Exception as e:  # noqa: BLE001
            raise Exception(f"Oracle 执行错误: {_friendly_oracle_error(e, conn)}")

    @staticmethod
    async def get_databases(conn: DbConnection, password: str) -> List[str]:
        """返回可访问的 schema（Oracle 的 user）。

        平台前端把「数据库」下拉当作 schema 用（与 DM8 一致）。`ALL_USERS`
        含大量 Oracle 自建账户（SYS/SYSTEM/各种内部账户），所以先试
        `ORACLE_MAINTAINED='N'` 过滤（12c+），字段不存在时退回全量 —— 宁可多，
        不可因为版本差异返回空列表让用户以为连不上。
        """
        for sql in (
            "SELECT username FROM all_users WHERE oracle_maintained = 'N' ORDER BY username",
            "SELECT username FROM all_users ORDER BY username",
        ):
            try:
                result = await OracleExecutor.execute_query(conn, password, None, sql, 1000)
                names = [row[0] for row in result.get("rows", []) if row and row[0]]
                if names:
                    return names
            except Exception:  # noqa: BLE001
                continue
        return []

    @staticmethod
    async def get_tables(conn: DbConnection, password: str, database: str) -> List[Dict]:
        # owner 只来自实例配置（service_name / 登录用户）并统一大写 + 去引号，
        # 不接受用户自由输入，所以这里直接内联；execute_query 的签名不带绑定参数，
        # 为一条 SQL 改全局接口代价更大。
        owner = (database or getattr(conn, "username", None) or "").upper().replace("'", "")
        sql = (
            f"SELECT table_name, 'TABLE' AS table_type FROM all_tables WHERE owner = '{owner}' "
            "UNION ALL "
            f"SELECT view_name, 'VIEW' FROM all_views WHERE owner = '{owner}' "
            "ORDER BY 1"
        )
        result = await OracleExecutor.execute_query(conn, password, owner, sql, 2000)
        return [{"name": row[0], "type": row[1]} for row in result.get("rows", [])]

    @staticmethod
    async def get_table_schema(conn: DbConnection, password: str, database: str, table: str) -> Dict:
        owner = (database or getattr(conn, "username", None) or "").upper().replace("'", "")
        tbl = (table or "").upper().replace("'", "")
        cols_sql = (
            "SELECT column_name, data_type, nullable, data_default, data_length, data_precision, data_scale "
            f"FROM all_tab_columns WHERE owner = '{owner}' AND table_name = '{tbl}' ORDER BY column_id"
        )
        result = await OracleExecutor.execute_query(conn, password, owner, cols_sql, 2000)
        columns = []
        for row in result.get("rows", []):
            dtype = row[1] or ""
            if row[5] not in (None, "", "None"):
                dtype = f"{dtype}({row[5]}" + (f",{row[6]})" if row[6] not in (None, "", "None") else ")")
            elif row[4] not in (None, "", "None") and dtype.upper() in ("VARCHAR2", "CHAR", "NVARCHAR2", "NCHAR", "RAW"):
                dtype = f"{dtype}({row[4]})"
            columns.append({
                "field": row[0], "type": dtype,
                "null": "YES" if row[2] == "Y" else "NO",
                "default": row[3], "extra": "",
            })

        idx_sql = (
            "SELECT i.index_name, i.uniqueness, c.column_name, i.index_type "
            f"FROM all_indices i LEFT JOIN all_ind_columns c "
            f"ON i.index_name = c.index_name AND i.owner = c.index_owner "
            f"WHERE i.owner = '{owner}' AND i.table_name = '{tbl}' "
            "ORDER BY i.index_name, c.column_position"
        )
        indexes: List[Dict] = []
        try:
            idx = await OracleExecutor.execute_query(conn, password, owner, idx_sql, 2000)
            merged: Dict[str, Dict] = {}
            for row in idx.get("rows", []):
                name = row[0]
                if not name:
                    continue
                item = merged.setdefault(name, {
                    "name": name,
                    "unique": (row[1] or "").upper() == "UNIQUE",
                    "type": row[3] or "",
                    "columns": [],
                })
                if row[2]:
                    item["columns"].append(row[2])
            indexes = list(merged.values())
        except Exception:  # noqa: BLE001  索引取不到不影响看表结构
            indexes = []
        return {"columns": columns, "indexes": indexes}


def _friendly_oracle_error(err: Exception, conn: DbConnection) -> str:
    """把 Oracle 的裸错误码翻成「下一步该改什么」。

    这几个是接 Oracle 时必然撞上的，原始报文（`DPI-1047` / `ORA-12514`）对使用者
    没有指导意义，只会让人以为是平台的问题。
    """
    text = str(err)
    upper = text.upper()
    service = getattr(conn, "database", None) or "(空)"
    if "DPI-1047" in upper or "CLIENT LIBRARY" in upper:
        return ("Oracle 客户端库缺失：请确认 oracledb 以 thin 模式安装（无需 Instant Client），"
                "或实例连接串误写成了 SID 形式")
    # 顺序要紧：thin 模式连不上时把底层 ORA 码塞在 DPY-6005 的括号里，
    # 先判 DPY 会把「服务名写错」误报成「网络不通」
    if "ORA-12514" in upper or "ORA-12505" in upper:
        return f"监听上没有这个服务名：{service}。thin 模式只支持 service_name，不支持 SID"
    if "ORA-12541" in upper:
        return f"无法连接监听（{getattr(conn, 'host', '')}:{getattr(conn, 'port', 1521)}），请检查监听是否启动"
    if "DPY-6005" in upper or "DPY-6001" in upper or "DPY-4011" in upper:
        # thin 模式连不上时只会丢一个 CONNECTION_ID，对使用者毫无信息量
        return (f"无法连接 {getattr(conn, 'host', '')}:{getattr(conn, 'port', 1521)}"
                f"（网络不通 / 监听未启动 / 安全组未放行；已按 5 秒超时放弃）")
    if "ORA-01017" in upper:
        return "用户名或密码错误（Oracle 密码默认区分大小写，注意是否被引号包过）"
    if "ORA-28000" in upper:
        return "账户已被锁定（ORA-28000）：需 DBA 执行 ALTER USER ... ACCOUNT UNLOCK"
    if "ORA-28001" in upper:
        return "密码已过期（ORA-28001）：Oracle 默认 180 天强制改密"
    if "ORA-00942" in upper:
        return "对象不存在或无权访问（ORA-00942）：采集系统视图需要 SELECT_CATALOG_ROLE 或 DBA 权限"
    return text
