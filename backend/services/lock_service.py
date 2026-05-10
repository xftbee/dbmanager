"""
锁分析服务
MySQL: information_schema.INNODB_LOCKS / INNODB_TRX / INNODB_PROCESSLIST
支持：锁等待链、死锁历史、一键 KILL 会话
"""
import asyncio
from typing import Any, Dict, List, Optional
from datetime import datetime
from services.db_executor import MySQLExecutor, PostgreSQLExecutor


class LockService:
    """锁分析服务"""

    @staticmethod
    async def get_lock_analysis(
        instance: Any,
        password: str,
        database: Optional[str] = None,
    ) -> Dict[str, Any]:
        """获取完整锁分析数据"""
        db_type = getattr(instance, 'db_type', 'mysql')

        if db_type in ('mysql', 'tidb', 'oceanbase'):
            return await _mysql_lock_analysis(instance, password, database)
        elif db_type in ('postgresql', 'opengauss', 'greenplum'):
            return await _postgres_lock_analysis(instance, password, database)
        else:
            return _empty_lock_result()

    @staticmethod
    async def kill_session(
        instance: Any,
        password: str,
        process_id: int,
    ) -> Dict[str, Any]:
        """终止指定会话（MySQL: KILL process_id）"""
        db_type = getattr(instance, 'db_type', 'mysql')
        try:
            if db_type in ('mysql', 'tidb', 'oceanbase'):
                sql = f"KILL {int(process_id)}"
                await MySQLExecutor.execute_query(
                    instance, password, 'information_schema', sql, 1
                )
            elif db_type in ('postgresql', 'opengauss'):
                sql = f"SELECT pg_terminate_backend({int(process_id)})"
                await PostgreSQLExecutor.execute_query(
                    instance, password, 'postgres', sql, 1
                )
            return {'success': True, 'killed_id': process_id}
        except Exception as e:
            return {'success': False, 'error': str(e)}


# ── MySQL 实现 ──────────────────────────────────────────────

async def _mysql_lock_analysis(
    instance: Any,
    password: str,
    database: Optional[str],
) -> Dict[str, Any]:
    result = _empty_lock_result()

    try:
        # 1. 当前锁等待（MySQL 8.0+: performance_schema.data_lock_waits）
        lock_sql = """
            SELECT
              waiting_thread_id,
              waiting_query_id,
              blocking_thread_id,
              blocking_query_id,
              wait_age,
              sql_killed
            FROM performance_schema.data_lock_waits
            LIMIT 100
        """
        lock_res = await MySQLExecutor.execute_query(
            instance, password, 'performance_schema', lock_sql, 100
        )
        if lock_res and lock_res.get('rows'):
            for row in lock_res['rows']:
                result['lock_waits'].append({
                    'waiting_thread': row[0],
                    'waiting_query': row[1],
                    'blocking_thread': row[2],
                    'blocking_query': row[3],
                    'wait_age': str(row[4]) if row[4] else '',
                    'sql_killed': bool(row[5]) if row[5] is not None else False,
                })

        # 2. InnoDB 事务（锁等待详情）
        trx_sql = """
            SELECT
              trx.trx_id,
              trx.trx_mysql_thread_id,
              trx.trx_query,
              trx.trx_started,
              trx.trx_wait_started,
              trx.trx_weight,
              trx.trx_rows_locked,
              trx.trx_rows_modified,
              pl.process_user,
              pl.process_host
            FROM information_schema.INNODB_TRX trx
            LEFT JOIN information_schema.PROCESSLIST pl
              ON trx.trx_mysql_thread_id = pl.id
            ORDER BY trx.trx_started DESC
            LIMIT 50
        """
        trx_res = await MySQLExecutor.execute_query(
            instance, password, 'information_schema', trx_sql, 50
        )
        if trx_res and trx_res.get('rows'):
            for row in trx_res['rows']:
                tx = {
                    'trx_id': row[0],
                    'thread_id': row[1],
                    'query': row[2] or '',
                    'started': str(row[3]) if row[3] else '',
                    'wait_started': str(row[4]) if row[4] else '',
                    'weight': row[5] or 0,
                    'rows_locked': row[6] or 0,
                    'rows_modified': row[7] or 0,
                    'user': row[8] or '',
                    'host': row[9] or '',
                }
                result['transactions'].append(tx)
                if row[4]:  # wait_started is not null = waiting
                    result['waiting_transactions'] += 1

        # 3. PROCESSLIST（当前连接）
        pl_sql = """
            SELECT id, user, host, db, command, time, state, info
            FROM information_schema.PROCESSLIST
            WHERE command != 'Sleep' OR time > 5
            ORDER BY time DESC
            LIMIT 50
        """
        pl_res = await MySQLExecutor.execute_query(
            instance, password, 'information_schema', pl_sql, 50
        )
        if pl_res and pl_res.get('rows'):
            for row in pl_res['rows']:
                result['processlist'].append({
                    'id': row[0],
                    'user': row[1] or '',
                    'host': row[2] or '',
                    'db': row[3] or '',
                    'command': row[4] or '',
                    'time_sec': row[5] or 0,
                    'state': row[6] or '',
                    'info': (row[7] or '')[:200],
                })

        # 4. 死锁历史（最近一次）
        try:
            deadlock_sql = "SHOW ENGINE INNODB STATUS"
            dl_res = await MySQLExecutor.execute_query(
                instance, password, 'information_schema', deadlock_sql, 1
            )
            if dl_res and dl_res.get('rows'):
                for row in dl_res['rows']:
                    text = str(row[2]) if len(row) > 2 else str(row[1])
                    if 'DEADLOCK' in text.upper():
                        # 提取死锁片段
                        idx = text.upper().find('DEADLOCK')
                        result['deadlock_info'] = text[max(0,idx-100):idx+500]
                        break
        except Exception:
            pass

        result['total_locks'] = len(result['lock_waits'])
        result['analyzed_at'] = datetime.now().isoformat()

    except Exception as e:
        result['error'] = str(e)

    return result


# ── PostgreSQL 实现 ───────────────────────────────────────────

async def _postgres_lock_analysis(
    instance: Any,
    password: str,
    database: Optional[str],
) -> Dict[str, Any]:
    result = _empty_lock_result()

    try:
        # PG: pg_locks + pg_stat_activity
        lock_sql = """
            SELECT
              l.locktype,
              l.mode,
              l.granted,
              a.pid,
              a.usename,
              a.application_name,
              a.state,
              a.query,
              a.query_start
            FROM pg_locks l
            JOIN pg_stat_activity a ON l.pid = a.pid
            WHERE NOT l.granted
            LIMIT 50
        """
        lock_res = await PostgreSQLExecutor.execute_query(
            instance, password, database or 'postgres', lock_sql, 50
        )
        if lock_res and lock_res.get('rows'):
            for row in lock_res['rows']:
                result['lock_waits'].append({
                    'locktype': row[0],
                    'mode': row[1],
                    'granted': bool(row[2]),
                    'pid': row[3],
                    'user': row[4] or '',
                    'app': row[5] or '',
                    'state': row[6] or '',
                    'query': (row[7] or '')[:200],
                })

        # processlist = pg_stat_activity
        act_sql = """
            SELECT pid, usename, application_name, state,
                   now() - query_start as duration, query
            FROM pg_stat_activity
            WHERE state != 'idle' OR pid != pg_backend_pid()
            ORDER BY query_start DESC
            LIMIT 50
        """
        act_res = await PostgreSQLExecutor.execute_query(
            instance, password, database or 'postgres', act_sql, 50
        )
        if act_res and act_res.get('rows'):
            for row in act_res['rows']:
                result['processlist'].append({
                    'id': row[0],
                    'user': row[1] or '',
                    'host': row[2] or '',
                    'db': '',
                    'command': row[3] or '',
                    'time_sec': int(str(row[4]).split(':')[0]) if row[4] else 0,
                    'state': row[3] or '',
                    'info': (row[5] or '')[:200],
                })

        result['total_locks'] = len(result['lock_waits'])
        result['analyzed_at'] = datetime.now().isoformat()

    except Exception as e:
        result['error'] = str(e)

    return result


# ── Helpers ──────────────────────────────────────────────────

def _empty_lock_result() -> Dict[str, Any]:
    return {
        'total_locks': 0,
        'waiting_transactions': 0,
        'lock_waits': [],
        'transactions': [],
        'processlist': [],
        'deadlock_info': '',
        'analyzed_at': '',
        'error': '',
    }
