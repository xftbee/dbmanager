"""
表空间分析服务
查询 information_schema.TABLES，分析表大小、碎片率、索引大小
"""
import asyncio
from typing import Any, Dict, List, Optional
from sqlalchemy import text
from models.connection import DbConnection
from services.db_executor import MySQLExecutor, PostgreSQLExecutor


class TablespaceService:
    """表空间分析"""

    #: 能给出「表级占用」的库类型。列在这里而不是散在 if 分支里，
    #: 日快照任务要用同一份清单决定「哪些实例值得连」—— 两边各写一份必然漂移。
    SUPPORTED_TYPES = (
        "mysql", "tidb", "oceanbase",
        "postgresql", "opengauss", "greenplum",
    )

    @staticmethod
    async def get_tablespace(
        instance: DbConnection,
        password: str,
        database: Optional[str] = None,
        top_n: int = 20,
    ) -> Dict[str, Any]:
        """
        获取表空间分析数据
        返回：
          - tables: 各表大小详情（按总大小降序）
          - summary: 库级汇总
          - fragmentation: 碎片率 Top-N
          - indexes: 索引大小 Top-N
          - suggestions: 优化建议
        """
        db_type = getattr(instance, 'db_type', 'mysql')

        if db_type in ('mysql', 'tidb', 'oceanbase'):
            return await _mysql_tablespace(instance, password, database, top_n)
        elif db_type in ('postgresql', 'opengauss', 'greenplum'):
            return await _postgres_tablespace(instance, password, database, top_n)
        else:
            return _empty_result()

    @staticmethod
    async def analyze_table(
        instance: DbConnection,
        password: str,
        database: str,
        table: str,
    ) -> Dict[str, Any]:
        """分析单个表的碎片情况（MySQL: ANALYZE TABLE + 碎片率）"""
        db_type = getattr(instance, 'db_type', 'mysql')
        result: Dict[str, Any] = {
            'table': table,
            'database': database,
            'fragmentation_rate': 0,
            'data_length': 0,
            'index_length': 0,
            'data_free': 0,
            'total_size': 0,
            'can_optimize': False,
            'suggestion': '',
        }

        if db_type not in ('mysql', 'tidb', 'oceanbase'):
            result['suggestion'] = '仅 MySQL 系列支持碎片分析'
            return result

        try:
            sql = f"""
                SELECT
                  TABLE_SCHEMA, TABLE_NAME,
                  DATA_LENGTH, INDEX_LENGTH, DATA_FREE,
                  TABLE_ROWS
                FROM information_schema.TABLES
                WHERE TABLE_SCHEMA = '{database}'
                  AND TABLE_NAME = '{table}'
                LIMIT 1
            """
            res = await MySQLExecutor.execute_query(
                instance, password, database, sql, 1
            )
            if res and res.get('rows'):
                row = res['rows'][0]
                data_len = int(row[2] or 0)
                idx_len = int(row[3] or 0)
                data_free = int(row[4] or 0)
                total = data_len + idx_len
                frag_rate = (data_free / total * 100) if total > 0 else 0

                result.update({
                    'data_length': data_len,
                    'index_length': idx_len,
                    'data_free': data_free,
                    'total_size': total,
                    'fragmentation_rate': round(frag_rate, 2),
                    'can_optimize': frag_rate > 10 and data_free > 10 * 1024 * 1024,
                    'table_rows': int(row[5] or 0),
                })

                if frag_rate > 30:
                    result['suggestion'] = (
                        f'碎片率 {frag_rate:.1f}%，严重碎片化，'
                        f'建议在维护窗口执行 OPTIMIZE TABLE `{table}`'
                    )
                elif frag_rate > 10:
                    result['suggestion'] = (
                        f'碎片率 {frag_rate:.1f}%，可考虑在维护窗口执行 OPTIMIZE TABLE `{table}`'
                    )
                else:
                    result['suggestion'] = '碎片率正常，无需优化'

        except Exception as e:
            result['suggestion'] = f'分析失败: {str(e)}'

        return result


# ── MySQL 实现 ────────────────────────────────────────────────────

async def _mysql_tablespace(
    instance: DbConnection,
    password: str,
    database: Optional[str],
    top_n: int,
) -> Dict[str, Any]:
    """MySQL 表空间分析"""
    where = f"WHERE TABLE_SCHEMA = '{database}'" if database else "WHERE TABLE_SCHEMA NOT IN ('information_schema','mysql','performance_schema','sys')"

    sql = f"""
        SELECT
          TABLE_SCHEMA,
          TABLE_NAME,
          ENGINE,
          TABLE_ROWS,
          DATA_LENGTH,
          INDEX_LENGTH,
          DATA_FREE,
          AUTO_INCREMENT,
          TABLE_COMMENT
        FROM information_schema.TABLES
        {where}
        ORDER BY (DATA_LENGTH + INDEX_LENGTH) DESC
        LIMIT {top_n * 2}
    """

    try:
        res = await MySQLExecutor.execute_query(
            instance, password, database or 'information_schema', sql, top_n * 2
        )
    except Exception:
        return _empty_result()

    tables: List[Dict] = []
    db_summary: Dict[str, Dict] = {}
    frag_candidates: List[Dict] = []

    for row in (res or {}).get('rows', []):
        schema = row[0]
        tname = row[1]
        engine = row[2] or ''
        trows = int(row[3] or 0)
        data_len = int(row[4] or 0)
        idx_len = int(row[5] or 0)
        data_free = int(row[6] or 0)
        total = data_len + idx_len
        frag_rate = (data_free / total * 100) if total > 0 else 0

        tables.append({
            'schema': schema,
            'table': tname,
            'engine': engine,
            'rows': trows,
            'data_length': data_len,
            'index_length': idx_len,
            'data_free': data_free,
            'total_size': total,
            'fragmentation_rate': round(frag_rate, 2),
        })

        # 库级汇总
        if schema not in db_summary:
            db_summary[schema] = {'table_count': 0, 'total_size': 0, 'data_free': 0}
        db_summary[schema]['table_count'] += 1
        db_summary[schema]['total_size'] += total
        db_summary[schema]['data_free'] += data_free

        # 碎片候选
        if engine and engine.lower() in ('innodb', 'myisam') and total > 10 * 1024 * 1024:
            frag_candidates.append({
                'schema': schema,
                'table': tname,
                'fragmentation_rate': round(frag_rate, 2),
                'data_free': data_free,
                'total_size': total,
            })

    # Top-N 按总大小排序
    tables_sorted = sorted(tables, key=lambda x: x['total_size'], reverse=True)[:top_n]

    # 碎片率 Top-N
    frag_sorted = sorted(frag_candidates, key=lambda x: x['fragmentation_rate'], reverse=True)[:top_n]

    # 索引大小 Top-N
    idx_sorted = sorted(tables, key=lambda x: x['index_length'], reverse=True)[:top_n]

    # 汇总
    total_instances_size = sum(t['total_size'] for t in tables)
    total_free = sum(t['data_free'] for t in tables)
    overall_frag = (total_free / total_instances_size * 100) if total_instances_size > 0 else 0

    suggestions = _generate_suggestions(tables_sorted, frag_sorted, overall_frag)

    return {
        'tables': tables_sorted,
        'summary': {
            'total_tables': len(tables),
            'total_size': total_instances_size,
            'total_free': total_free,
            'overall_fragmentation_rate': round(overall_frag, 2),
            'db_summary': db_summary,
        },
        'fragmentation': frag_sorted,
        'indexes': idx_sorted,
        'suggestions': suggestions,
    }


# ── PostgreSQL 实现 ───────────────────────────────────────────────

async def _postgres_tablespace(
    instance: DbConnection,
    password: str,
    database: Optional[str],
    top_n: int,
) -> Dict[str, Any]:
    """PostgreSQL 表大小分析（pg_total_relation_size）"""
    db_filter = f"AND schemaname = '{database}'" if database else ''

    sql = f"""
        SELECT
          schemaname,
          relname,
          pg_total_relation_size(schemaname||'.'||relname) AS total_bytes,
          pg_relation_size(schemaname||'.'||relname) AS data_bytes,
          pg_indexes_size(schemaname||'.'||relname) AS index_bytes,
          n_live_tup
        FROM pg_stat_user_tables
        WHERE schemaname NOT IN ('information_schema', 'pg_catalog')
        {db_filter}
        ORDER BY total_bytes DESC
        LIMIT {top_n}
    """

    try:
        res = await PostgreSQLExecutor.execute_query(
            instance, password, database or 'postgres', sql, top_n
        )
    except Exception:
        return _empty_result()

    tables: List[Dict] = []
    for row in (res or {}).get('rows', []):
        total = int(row[2] or 0)
        tables.append({
            'schema': row[0],
            'table': row[1],
            'engine': 'PostgreSQL',
            'rows': int(row[5] or 0),
            'data_length': int(row[3] or 0),
            'index_length': int(row[4]or 0),
            'data_free': 0,
            'total_size': total,
            'fragmentation_rate': 0,
        })

    return {
        'tables': tables,
        'summary': {
            'total_tables': len(tables),
            'total_size': sum(t['total_size'] for t in tables),
            'total_free': 0,
            'overall_fragmentation_rate': 0,
            'db_summary': {},
        },
        'fragmentation': [],
        'indexes': sorted(tables, key=lambda x: x['index_length'], reverse=True)[:top_n],
        'suggestions': ['PostgreSQL 碎片分析请使用 VACUUM/VACUUM FULL'],
    }


# ── Helpers ──────────────────────────────────────────────────────

def _empty_result() -> Dict[str, Any]:
    return {
        'tables': [],
        'summary': {
            'total_tables': 0,
            'total_size': 0,
            'total_free': 0,
            'overall_fragmentation_rate': 0,
            'db_summary': {},
        },
        'fragmentation': [],
        'indexes': [],
        'suggestions': [],
    }


def _generate_suggestions(
    tables: List[Dict], frag: List[Dict], overall_frag: float
) -> List[str]:
    suggestions: List[str] = []

    if overall_frag > 30:
        suggestions.append(
            f'⚠️ 整体碎片率 {overall_frag:.1f}%，严重碎片化！'
            f' 建议在维护窗口对高碎片表执行 OPTIMIZE TABLE'
        )
    elif overall_frag > 10:
        suggestions.append(
            f'整体碎片率 {overall_frag:.1f}%，建议关注碎片率高的表'
        )

    high_frag = [t for t in frag if t['fragmentation_rate'] > 30]
    if high_frag:
        suggestions.append(
            f'以下表碎片率 >30%：{", ".join(t["schema"]+"."+t["table"] for t in high_frag[:5])}'
        )

    big_no_idx = [t for t in tables if t['index_length'] < 1024 * 1024 and t['rows'] > 100000]
    if big_no_idx:
        suggestions.append(
            '以下大表缺少索引（行数>10万且索引<1MB）：'
            + ', '.join(t['schema'] + '.' + t['table'] for t in big_no_idx[:5])
        )

    if not suggestions:
        suggestions.append('所有表状态良好，无需优化')

    return suggestions


def format_size(bytes_val: int) -> str:
    """格式化字节数为人类可读"""
    if bytes_val >= 1024 ** 3:
        return f'{bytes_val / 1024**3:.1f} GB'
    if bytes_val >= 1024 ** 2:
        return f'{bytes_val / 1024**2:.1f} MB'
    if bytes_val >= 1024:
        return f'{bytes_val / 1024:.1f} KB'
    return f'{bytes_val} B'
