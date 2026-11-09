"""
Database executor services for MySQL, PostgreSQL, MongoDB, Redis
"""
import time
import json
import asyncio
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
                affected = int(result.split()[-1]) if result else 0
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
