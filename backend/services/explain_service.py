"""
执行计划解析与 SQL 优化建议服务
"""
import json
import re
from typing import Any, Dict, List, Optional
from models.connection import DbConnection
from schemas.dashboard import ExplainResult, ExplainPlanNode


class ExplainService:
    """SQL 执行计划解析服务"""

    TYPE_RANK = {
        "system": 0, "const": 1, "eq_ref": 2,
        "ref": 3, "range": 4, "index": 5, "ALL": 6
    }

    @staticmethod
    def _type_score(access_type: Optional[str]) -> int:
        if not access_type:
            return 9
        return ExplainService.TYPE_RANK.get(access_type.strip().upper(), 5)

    @staticmethod
    def _type_color(access_type: Optional[str]) -> str:
        score = ExplainService._type_score(access_type)
        if score <= 1:
            return "#00D9A5"    # 绿色：最优
        elif score <= 3:
            return "#60a5fa"    # 蓝色：良好
        elif score <= 5:
            return "#f59e0b"    # 黄色：一般
        else:
            return "#FF4757"     # 红色：最差

    @staticmethod
    def _analyze_extra(extra: Optional[str]) -> Dict[str, bool]:
        info = {
            "using_index": False, "using_where": False,
            "using_filesort": False, "using_temptable": False,
            "using_join_cache": False, "full_scan": False,
        }
        if not extra:
            return info
        eu = extra.upper()
        info["using_index"] = "USING INDEX" in eu
        info["using_where"] = "USING WHERE" in eu
        info["using_filesort"] = "USING FILESORT" in eu
        info["using_temptable"] = "USING TEMPORARY" in eu
        info["using_join_cache"] = "BNL" in eu or "HASH" in eu
        info["full_scan"] = "ALL" in eu or ("USING WHERE" in eu and not info["using_index"])
        return info

    @staticmethod
    def _generate_suggestions(rows: List[Dict[str, Any]]) -> List[str]:
        suggestions = []
        all_extra = []
        all_types = []
        total_rows = 0

        for r in rows:
            all_types.append(r.get("type", ""))
            rows_est = r.get("rows", 0) or 0
            total_rows += rows_est
            extra = r.get("Extra", "")
            if extra:
                all_extra.append(extra.upper())

        if "ALL" in all_types:
            worst_idx = all_types.index("ALL")
            table = rows[worst_idx].get("table", "???")
            suggestions.append(
                f"表 `{table}` 存在全表扫描（type=ALL），"
                "建议在 WHERE / JOIN / ORDER BY 涉及列上创建索引"
            )

        if total_rows > 100000:
            suggestions.append(
                f"执行计划预估扫描 {total_rows:,} 行，"
                "数据量较大，建议检查索引使用情况或添加合适的复合索引"
            )

        if any("USING FILESORT" in e for e in all_extra):
            suggestions.append(
                "检测到 Using filesort（额外排序），"
                "建议在 ORDER BY 列上创建索引以消除排序"
            )

        if any("USING TEMPORARY" in e for e in all_extra):
            suggestions.append(
                "检测到 Using temporary（临时表），"
                "建议优化查询或增加内存配置 tmp_table_size"
            )

        for r in rows:
            if r.get("key") is None and r.get("type") not in ("system", "const"):
                suggestions.append(
                    f"表 `{r.get('table', '???')}` 未使用索引，"
                    f" possible_keys={r.get('possible_keys', 'NULL')}，建议检查索引"
                )
                break

        for r in rows:
            ref = r.get("ref", "")
            if ref and "func" in str(ref).lower():
                suggestions.append(
                    f"表 `{r.get('table', '???')}` 存在函数或隐式类型转换，"
                    "可能导致索引失效，建议显式转换或修正字段类型"
                )

        if not suggestions:
            suggestions.append("执行计划看起来正常，暂未发现明显性能问题。")

        return suggestions

    @staticmethod
    async def get_explain(
        conn: DbConnection,
        password: str,
        database: str,
        sql: str,
        format_type: str = "traditional",
    ) -> ExplainResult:
        """
        获取并解析 EXPLAIN 结果
        format_type: traditional / json (MySQL 8.0+)
        """
        import aiomysql

        connection = await aiomysql.connect(
            host=conn.host, port=conn.port,
            user=conn.username, password=password,
            db=database, connect_timeout=5, charset='utf8mb4',
        )

        rows = []
        warnings = []
        try:
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                # 尝试 JSON 格式（MySQL 5.7+）
                if format_type == "json":
                    try:
                        await cursor.execute(f"EXPLAIN FORMAT=JSON {sql}")
                        json_row = await cursor.fetchone()
                        if json_row and json_row.get("EXPLAIN"):
                            return ExplainService._parse_json_explain(sql, database, json_row["EXPLAIN"])
                    except Exception:
                        format_type = "traditional"

                # Traditional 格式
                await cursor.execute(f"EXPLAIN {sql}")
                rows = await cursor.fetchall()

                # 获取 warnings
                await cursor.execute("SHOW WARNINGS")
                warn_rows = await cursor.fetchall()
                warnings = [f"{r.get('Level','')}: {r.get('Message','')}" for r in warn_rows]

        finally:
            connection.close()

        # 解析 traditional 格式
        parsed_rows = []
        suggestions = ExplainService._generate_suggestions(rows)

        for r in rows:
            extra_info = ExplainService._analyze_extra(r.get("Extra"))
            parsed_rows.append({
                "id": r.get("id"),
                "select_type": r.get("select_type"),
                "table": r.get("table"),
                "partitions": r.get("partitions"),
                "type": r.get("type"),
                "possible_keys": r.get("possible_keys"),
                "key": r.get("key"),
                "key_len": r.get("key_len"),
                "ref": r.get("ref"),
                "rows": r.get("rows"),
                "filtered": r.get("filtered"),
                "extra": r.get("Extra"),
                "type_color": ExplainService._type_color(r.get("type")),
                "type_score": ExplainService._type_score(r.get("type")),
                "extra_info": extra_info,
            })

        # 汇总信息
        summary = {
            "total_tables": len(set(r.get("table") for r in parsed_rows if r.get("table"))),
            "full_scan_count": sum(1 for r in parsed_rows if r.get("type") == "ALL"),
            "index_used_count": sum(1 for r in parsed_rows if r.get("key")),
            "total_estimated_rows": sum(r.get("rows", 0) or 0 for r in parsed_rows),
            "has_filesort": any(r.get("extra_info", {}).get("using_filesort") for r in parsed_rows),
            "has_temporary": any(r.get("extra_info", {}).get("using_temptable") for r in parsed_rows),
        }

        return ExplainResult(
            sql=sql,
            database=database,
            analyzed_sql=f"EXPLAIN {sql}",
            explain_format=format_type,
            rows=parsed_rows,
            summary=summary,
            warnings=warnings,
            suggestions=suggestions,
        )

    @staticmethod
    def _parse_json_explain(sql: str, database: str, json_data: Any) -> ExplainResult:
        """解析 MySQL EXPLAIN FORMAT=JSON 输出"""
        # JSON 格式是一个嵌套的树结构
        def flatten_node(node: Dict, result: List[Dict], depth: int = 0):
            if not node:
                return
            table = node.get("table", {})
            access_type = node.get("access_type", "")
            rows = node.get("rows_examined_per_scan", 0) or node.get("rows", 0)

            result.append({
                "id": node.get("select_id"),
                "select_type": node.get("select_type", ""),
                "table": table.get("table_name", "") if isinstance(table, dict) else str(table),
                "type": access_type,
                "key": node.get("key", ""),
                "rows": rows,
                "filtered": node.get("filtered", 0),
                "extra": node.get("attached_condition", ""),
                "type_color": ExplainService._type_color(access_type),
                "type_score": ExplainService._type_score(access_type),
                "extra_info": {},
                "depth": depth,
            })

            # 递归处理嵌套（join 等）
            nested = node.get("nested_loop", [])
            if nested:
                for child in nested:
                    if isinstance(child, dict):
                        flatten_node(child, result, depth + 1)
            join_type = node.get("join_type", "")
            if join_type:
                flatten_node(node.get("inner", {}), result, depth + 1)

        parsed = []
        if isinstance(json_data, dict):
            query_block = json_data.get("query_block", {})
            flatten_node(query_block, parsed)

        summary = {
            "format": "JSON",
            "total_tables": len(set(r.get("table") for r in parsed if r.get("table"))),
            "full_scan_count": sum(1 for r in parsed if r.get("type") == "ALL"),
            "index_used_count": sum(1 for r in parsed if r.get("key")),
            "total_estimated_rows": sum(r.get("rows", 0) or 0 for r in parsed),
        }

        return ExplainResult(
            sql=sql,
            database=database,
            analyzed_sql=f"EXPLAIN FORMAT=JSON {sql}",
            explain_format="json",
            rows=parsed,
            summary=summary,
            warnings=[],
            suggestions=ExplainService._generate_suggestions(parsed),
        )
