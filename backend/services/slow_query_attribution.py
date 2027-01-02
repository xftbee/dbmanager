"""
慢 SQL 智能归因服务

回答三个问题：
1. 哪条 SQL 最耗数据库时间（按总耗时排序，而不是单次最慢）
2. 它影响了哪些表、扫描放大比是多少（是否缺索引）
3. 该 SQL 出现的时间分布是否与业务高峰/告警重合

数据来源
--------
MySQL 8 / 5.7   performance_schema.events_statements_summary_by_digest（按 digest 聚合，天然归一化）
PostgreSQL      pg_stat_statements（需扩展）
兜底            当前慢查询快照（MonitorService），按"字面量归一化"聚成指纹

所有 SQL 原文都会把字面量替换为 ?，避免把用户数据带进 AI 上下文。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from models.user import User
from services.db_executor import MySQLExecutor, PostgreSQLExecutor
from services.instance_service import InstanceService
from services.permission_service import PermissionService
from services.vm_client import VMClient, VMClientError, build_trend_promql

logger = logging.getLogger(__name__)

MAX_ITEMS = 15


def normalize_sql(sql: str) -> str:
    """把字面量替换为 ?，得到可聚合的 SQL 指纹"""
    s = sql or ""
    s = re.sub(r"'(?:[^'\\]|\\.)*'", "?", s)
    s = re.sub(r'"(?:[^"\\]|\\.)*"', "?", s)
    s = re.sub(r"\b\d+(?:\.\d+)?\b", "?", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:600]


def extract_tables(sql: str) -> List[str]:
    """从 SQL 中抽取表名（FROM / JOIN / UPDATE / INTO 之后）"""
    names = re.findall(
        r"\b(?:FROM|JOIN|UPDATE|INTO)\s+`?([A-Za-z0-9_$]+)`?(?:\s*\.\s*`?([A-Za-z0-9_$]+)`?)?",
        sql or "", flags=re.IGNORECASE,
    )
    out: List[str] = []
    for a, b in names:
        name = b or a
        if name and name.upper() not in ("SELECT", "SET", "VALUES", "DUAL"):
            out.append(name)
    # 去重保序
    seen = set()
    return [t for t in out if not (t in seen or seen.add(t))]


def _suggestions(item: Dict[str, Any]) -> List[str]:
    tips: List[str] = []
    ratio = item.get("scan_amplification") or 0
    if item.get("no_index_used"):
        tips.append("存在未命中索引的执行，建议为 WHERE/JOIN 列补索引")
    if ratio >= 100:
        tips.append(f"扫描/返回比 {ratio:.0f}:1，索引选择性差或条件未走索引")
    elif ratio >= 20:
        tips.append(f"扫描/返回比 {ratio:.0f}:1，可考虑覆盖索引或缩小查询范围")
    if item.get("tmp_disk_tables"):
        tips.append("使用磁盘临时表，检查 GROUP BY / ORDER BY 字段是否有索引")
    if (item.get("avg_ms") or 0) >= 1000:
        tips.append("单次平均耗时超过 1s，建议拆分或改为异步任务")
    if not tips:
        tips.append("执行效率尚可，关注调用频次即可")
    return tips


class SlowQueryAttributionService:

    @classmethod
    async def analyze(
        cls,
        db: AsyncSession,
        user: User,
        instance_id: int,
        limit: int = 10,
        hours: int = 24,
    ) -> Dict[str, Any]:
        inst = await InstanceService.get_instance(db, instance_id)
        if not inst:
            raise ValueError("实例不存在")
        if user.role != "admin":
            ok = await PermissionService.check_user_access(db, user.id, instance_id)
            if not ok:
                raise PermissionError("无权访问该实例")

        password = InstanceService.get_decrypted_password(inst)
        db_type = (inst.db_type or "").lower()
        source = ""
        items: List[Dict[str, Any]] = []
        warnings: List[str] = []

        if db_type in ("mysql", "tidb", "oceanbase", "mariadb"):
            try:
                items = await asyncio.wait_for(
                    cls._mysql_digest(inst, password, limit), timeout=20
                )
                source = "performance_schema.events_statements_summary_by_digest"
            except Exception as e:  # noqa: BLE001
                warnings.append(f"performance_schema 读取失败（{str(e)[:120]}），退回慢查询快照")
        elif db_type in ("postgresql", "greenplum", "opengauss"):
            try:
                items = await asyncio.wait_for(
                    cls._pg_stat(inst, password, limit), timeout=20
                )
                source = "pg_stat_statements"
            except Exception as e:  # noqa: BLE001
                warnings.append(f"pg_stat_statements 不可用（{str(e)[:120]}），退回慢查询快照")

        if not items:
            items = await cls._snapshot(inst, password, limit)
            source = source or "slow_query_snapshot"

        # 时间分布：用指标库的慢查询速率曲线判断高峰
        peak = await cls._peak_window(instance_id, hours)
        return cls.build_attribution(
            items,
            instance_id=instance_id,
            instance_name=inst.name,
            db_type=inst.db_type,
            source=source,
            limit=limit,
            peak=peak,
            warnings=warnings,
        )

    # ── 归因聚合（实时采集与慢日志导入共用同一套口径）────────────────
    @classmethod
    def build_attribution(
        cls,
        items: List[Dict[str, Any]],
        *,
        instance_id: Optional[int] = None,
        instance_name: str = "",
        db_type: str = "",
        source: str = "",
        limit: int = 10,
        peak: Optional[Dict[str, Any]] = None,
        warnings: Optional[List[str]] = None,
        total_items: Optional[int] = None,
    ) -> Dict[str, Any]:
        """把一条条（已按指纹聚合的）慢 SQL 归因成统一结构。

        `items` 每项须有 fingerprint / calls / total_ms / tables 等字段；
        这里补 digest（指纹 sha1 前 16 位）、建议、表维度聚合与总结。
        实时采集（analyze）与慢日志文本导入（#18）都走这里，避免两套排序/口径。
        """
        items = [dict(i) for i in items]
        for it in items:
            fp = str(it.get("fingerprint") or "")
            it["digest"] = hashlib.sha1(fp.encode("utf-8")).hexdigest()[:16] if fp else ""
            it["suggestions"] = _suggestions(it)

        # 归因：表维度聚合
        table_hits: Dict[str, Dict[str, Any]] = {}
        for it in items:
            for t in it.get("tables") or []:
                agg = table_hits.setdefault(t, {"table": t, "sql_count": 0, "total_ms": 0.0})
                agg["sql_count"] += 1
                agg["total_ms"] += it.get("total_ms") or 0
        tables = sorted(table_hits.values(), key=lambda x: x["total_ms"], reverse=True)[:10]
        for t in tables:
            t["total_ms"] = round(t["total_ms"], 1)

        total_ms = sum(i.get("total_ms") or 0 for i in items)
        return {
            "instance_id": instance_id,
            "instance_name": instance_name,
            "db_type": db_type,
            "source": source,
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "total_sql_fingerprints": int(total_items if total_items is not None else len(items)),
            "total_exec_ms": round(total_ms, 1),
            "items": items[:limit],
            "tables": tables,
            "peak": peak,
            "warnings": list(warnings or []),
            "conclusion": cls._conclude(items, tables, peak),
        }

    # ── MySQL digest ──────────────────────────────────────────────
    @staticmethod
    async def _mysql_digest(inst: Any, password: Optional[str], limit: int) -> List[Dict[str, Any]]:
        sql = f"""
            SELECT DIGEST_TEXT, SCHEMA_NAME, COUNT_STAR,
                   SUM_TIMER_WAIT, AVG_TIMER_WAIT,
                   SUM_ROWS_EXAMINED, SUM_ROWS_SENT,
                   SUM_NO_INDEX_USED, SUM_CREATED_TMP_DISK_TABLES,
                   FIRST_SEEN, LAST_SEEN
            FROM performance_schema.events_statements_summary_by_digest
            WHERE DIGEST_TEXT IS NOT NULL
              AND DIGEST_TEXT NOT LIKE '%performance_schema%'
            ORDER BY SUM_TIMER_WAIT DESC
            LIMIT {int(max(1, min(limit, MAX_ITEMS)) * 3)}
        """
        res = await MySQLExecutor.execute_query(inst, password, "performance_schema", sql, limit=50)
        rows = res.get("rows") or []
        items = []
        for r in rows:
            digest, schema_name, count_star, sum_wait, avg_wait, rows_exam, rows_sent, no_index, tmp_disk, first_seen, last_seen = (list(r) + [None] * 11)[:11]
            try:
                total_ms = float(sum_wait or 0) / 1e9      # 皮秒 → 毫秒
                avg_ms = float(avg_wait or 0) / 1e9
            except (TypeError, ValueError):
                continue
            rows_exam = int(rows_exam or 0)
            rows_sent = int(rows_sent or 0)
            fingerprint = normalize_sql(str(digest or ""))
            items.append({
                "fingerprint": fingerprint,
                "sql_preview": str(digest or "")[:400],
                "database": schema_name,
                "calls": int(count_star or 0),
                "total_ms": round(total_ms, 1),
                "avg_ms": round(avg_ms, 2),
                "rows_examined": rows_exam,
                "rows_sent": rows_sent,
                "scan_amplification": round(rows_exam / rows_sent, 1) if rows_sent else rows_exam,
                "no_index_used": bool(no_index),
                "tmp_disk_tables": int(tmp_disk or 0),
                "first_seen": str(first_seen or "")[:19],
                "last_seen": str(last_seen or "")[:19],
                "tables": extract_tables(str(digest or "")),
            })
        items.sort(key=lambda x: x["total_ms"], reverse=True)
        return items[:MAX_ITEMS]

    # ── PG pg_stat_statements ─────────────────────────────────────
    @staticmethod
    async def _pg_stat(inst: Any, password: Optional[str], limit: int) -> List[Dict[str, Any]]:
        sql = f"""
            SELECT query, calls, total_exec_time, mean_exec_time, rows,
                   shared_blks_read + shared_blks_hit AS blks
            FROM pg_stat_statements
            WHERE query NOT LIKE '%pg_stat_statements%'
            ORDER BY total_exec_time DESC
            LIMIT {int(max(1, min(limit, MAX_ITEMS)) * 3)}
        """
        res = await PostgreSQLExecutor.execute_query(inst, password, "postgres", sql, limit=50)
        rows = res.get("rows") or []
        items = []
        for r in rows:
            query, calls, total_ms, mean_ms, rows_n, _blks = (list(r) + [None] * 6)[:6]
            items.append({
                "fingerprint": normalize_sql(str(query or "")),
                "sql_preview": str(query or "")[:400],
                "database": "postgres",
                "calls": int(calls or 0),
                "total_ms": round(float(total_ms or 0), 1),
                "avg_ms": round(float(mean_ms or 0), 2),
                "rows_examined": None,
                "rows_sent": int(rows_n or 0),
                "scan_amplification": None,
                "no_index_used": False,
                "tmp_disk_tables": 0,
                "first_seen": "",
                "last_seen": "",
                "tables": extract_tables(str(query or "")),
            })
        items.sort(key=lambda x: x["total_ms"], reverse=True)
        return items[:MAX_ITEMS]

    # ── 兜底：当前慢查询快照 ──────────────────────────────────────
    @staticmethod
    async def _snapshot(inst: Any, password: Optional[str], limit: int) -> List[Dict[str, Any]]:
        from services.monitor_service import MonitorService
        try:
            version = 50700
            if (inst.db_type or "").lower() == "mysql":
                version, _ = await MonitorService._get_mysql_version(inst, password)
            rows = await MonitorService.get_slow_queries(
                inst, password, inst.db_type, version_num=int(version), min_time_sec=1.0, limit=100,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"慢查询快照获取失败: {e}")
            return []

        grouped: Dict[str, Dict[str, Any]] = {}
        for r in rows or []:
            sql = getattr(r, "sql", None) or getattr(r, "query", "") or ""
            fp = normalize_sql(sql)
            if not fp:
                continue
            try:
                secs = float(getattr(r, "time", None) or getattr(r, "duration", 0) or 0)
            except (TypeError, ValueError):
                secs = 0.0
            g = grouped.setdefault(fp, {
                "fingerprint": fp, "sql_preview": sql[:400], "database": getattr(r, "db", None),
                "calls": 0, "total_ms": 0.0, "rows_examined": 0, "rows_sent": 0,
                "no_index_used": False, "tmp_disk_tables": 0, "first_seen": "", "last_seen": "",
                "tables": extract_tables(sql),
            })
            g["calls"] += 1
            g["total_ms"] += secs * 1000
            g["rows_examined"] += int(getattr(r, "rows_examined", 0) or 0)
            g["rows_sent"] += int(getattr(r, "rows_sent", 0) or 0)

        items = []
        for g in grouped.values():
            g["total_ms"] = round(g["total_ms"], 1)
            g["avg_ms"] = round(g["total_ms"] / max(1, g["calls"]), 2)
            g["scan_amplification"] = (
                round(g["rows_examined"] / g["rows_sent"], 1) if g["rows_sent"] else None
            )
            items.append(g)
        items.sort(key=lambda x: x["total_ms"], reverse=True)
        return items[:min(limit, MAX_ITEMS)]

    # ── 高峰时段 ──────────────────────────────────────────────────
    @staticmethod
    async def _peak_window(instance_id: int, hours: int) -> Optional[Dict[str, Any]]:
        try:
            promql = build_trend_promql("slow_queries_rate", instance_id)
            step = "300s" if hours <= 24 else "1800s"
            series = await VMClient.query_range(promql, start=time.time() - hours * 3600, step=step)
        except VMClientError:
            return None
        if not series:
            return None
        vals: List[Tuple[float, float]] = []
        for ts, v in series[0].get("values") or []:
            try:
                vals.append((float(ts), float(v)))
            except (TypeError, ValueError):
                continue
        if not vals:
            return None
        ts_peak, v_peak = max(vals, key=lambda x: x[1])
        return {
            "at": time.strftime("%m-%d %H:%M", time.localtime(ts_peak)),
            "value": round(v_peak, 4),
            "avg": round(sum(v for _, v in vals) / len(vals), 4),
            "hours": hours,
        }

    @staticmethod
    def _conclude(items: List[Dict[str, Any]], tables: List[Dict[str, Any]], peak: Optional[Dict[str, Any]]) -> str:
        if not items:
            return "未采集到慢 SQL 数据（可能未开启慢查询日志，或 performance_schema 被关闭）。"
        top = items[0]
        bits = [
            f"共 {len(items)} 条 SQL 指纹，累计执行耗时 {round(sum(i.get('total_ms') or 0 for i in items) / 1000, 1)} 秒。",
            f"最耗时的是「{top['fingerprint'][:80]}」，调用 {top['calls']} 次，平均 {top['avg_ms']}ms。",
        ]
        if tables:
            bits.append(f"受影响最大的表：{'、'.join(t['table'] for t in tables[:3])}。")
        if peak and peak.get("value"):
            bits.append(f"慢查询速率峰值出现在 {peak['at']}（{peak['value']}/s）。")
        return "".join(bits)
