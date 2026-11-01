"""
变更风险预判服务（P3）

在 DDL 上线前回答：会不会锁表？锁多久？影响多少行？从库会不会延迟？
结论用于两处：
  1. SQL 工单提交前的自动风险评估
  2. 前端「变更风险」页面的事前演练

能力边界（必须明示）
--------------------
本服务基于 MySQL Online DDL 算法 + 表体量做**启发式估算**，不是真实压测结果。
估算公式集中在下方的 `_EST_*` 常量里，可按实际硬件校准。varchar 长度变更、
字符集变更等特殊场景仍需人工评估。
"""
from __future__ import annotations

import asyncio
import re
from typing import Any, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from models.user import User
from services.db_executor import MySQLExecutor, PostgreSQLExecutor
from services.instance_service import InstanceService
from services.permission_service import PermissionService

# 估算参数（可按实际磁盘性能校准）
_EST_REBUILD_MB_PER_SEC = 25.0   # 重建表吞吐（MB/s）
_EST_COPY_FACTOR = 3.0           # COPY 算法倍率
_EST_INPLACE_FACTOR = 1.0
_EST_INSTANT_SECONDS = 0.5

# DDL 类型 → (算法, 是否允许并发 DML, 说明)
DDL_RULES: List[Dict[str, Any]] = [
    {"pattern": r"^\s*CREATE\s+(UNIQUE\s+)?INDEX", "type": "ADD_INDEX",
     "algorithm": "INPLACE", "online": True, "note": "在线加索引，不阻塞读写，但会消耗 IO 与 CPU"},
    {"pattern": r"^\s*DROP\s+INDEX", "type": "DROP_INDEX",
     "algorithm": "INPLACE", "online": True, "note": "删除索引仅改元数据，通常秒级"},
    {"pattern": r"^\s*ALTER\s+TABLE\s+\S+\s+ADD\s+(COLUMN|`?\w+`?\s+\w+)", "type": "ADD_COLUMN",
     "algorithm": "INSTANT", "online": True, "note": "MySQL 8.0.12+ 尾部加列可 INSTANT，仅改元数据"},
    {"pattern": r"ALTER\s+TABLE.*\bADD\s+(PRIMARY\s+)?KEY", "type": "ADD_KEY",
     "algorithm": "INPLACE", "online": True, "note": "加主键/唯一键需重建表结构，写入放大明显"},
    {"pattern": r"ALTER\s+TABLE.*\bDROP\s+COLUMN", "type": "DROP_COLUMN",
     "algorithm": "INPLACE", "online": True, "note": "8.0 起删列可 INPLACE 重建，仍会长时间占 IO"},
    {"pattern": r"ALTER\s+TABLE.*\bMODIFY\s+COLUMN", "type": "MODIFY_COLUMN",
     "algorithm": "COPY", "online": False, "note": "改列类型/字符集走 COPY，全程锁写，风险最高"},
    {"pattern": r"ALTER\s+TABLE.*\bCHANGE\s+COLUMN", "type": "CHANGE_COLUMN",
     "algorithm": "INPLACE", "online": True, "note": "改列名在 8.0 可 INPLACE，若同时改类型则退化为 COPY"},
    {"pattern": r"ALTER\s+TABLE.*\bRENAME\b", "type": "RENAME",
     "algorithm": "INPLACE", "online": True, "note": "重命名仅改元数据，毫秒级"},
    {"pattern": r"ALTER\s+TABLE.*\bENGINE\s*=", "type": "REBUILD_TABLE",
     "algorithm": "INPLACE", "online": True, "note": "重建表（含碎片整理），按表体量耗时"},
    {"pattern": r"^\s*OPTIMIZE\s+TABLE", "type": "OPTIMIZE",
     "algorithm": "INPLACE", "online": True, "note": "整理碎片，会重建表"},
    {"pattern": r"^\s*CREATE\s+TABLE", "type": "CREATE_TABLE",
     "algorithm": "NONE", "online": True, "note": "新建表，风险极低"},
]


class ChangeRiskService:

    @classmethod
    async def assess(
        cls,
        db: AsyncSession,
        user: User,
        instance_id: int,
        sql: str,
        database: Optional[str] = None,
    ) -> Dict[str, Any]:
        inst = await InstanceService.get_instance(db, instance_id)
        if not inst:
            raise ValueError("实例不存在")
        if user.role != "admin":
            ok = await PermissionService.check_user_access(db, user.id, instance_id)
            if not ok:
                raise PermissionError("无权访问该实例")

        sql = (sql or "").strip()
        if not sql:
            raise ValueError("SQL 不能为空")

        rule = cls.classify(sql)
        table = cls.extract_table(sql)
        password = InstanceService.get_decrypted_password(inst)

        table_stats: Dict[str, Any] = {}
        long_tx: List[Dict[str, Any]] = []
        warnings: List[str] = []

        if table and instance_id:
            try:
                table_stats = await asyncio.wait_for(
                    cls._table_stats(inst, password, database, table), timeout=10
                )
            except Exception as e:  # noqa: BLE001
                warnings.append(f"表体量获取失败：{str(e)[:120]}")
            try:
                long_tx = await asyncio.wait_for(
                    cls._long_transactions(inst, password), timeout=10
                )
            except Exception as e:  # noqa: BLE001
                warnings.append(f"长事务检查失败：{str(e)[:120]}")

        estimate = cls._estimate(rule, table_stats)
        risk_level, reasons = cls._risk(rule, estimate, table_stats, long_tx)
        return {
            "instance_id": instance_id,
            "instance_name": inst.name,
            "db_type": inst.db_type,
            "sql": sql[:2000],
            "table": table,
            "database": database,
            "rule": rule,
            "table_stats": table_stats,
            "estimate": estimate,
            "risk_level": risk_level,
            "reasons": reasons,
            "long_transactions": long_tx[:5],
            "recommendations": cls._recommend(rule, estimate, table_stats, risk_level),
            "warnings": warnings,
            "disclaimer": "以上为基于 Online DDL 算法与表体量的启发式估算，非实测结果；上线前请在预发环境演练。",
        }

    # ── 解析 ──────────────────────────────────────────────────────
    @staticmethod
    def classify(sql: str) -> Dict[str, Any]:
        norm = re.sub(r"\s+", " ", sql).strip()
        for rule in DDL_RULES:
            if re.search(rule["pattern"], norm, flags=re.IGNORECASE):
                return {
                    "type": rule["type"], "algorithm": rule["algorithm"],
                    "online": rule["online"], "note": rule["note"],
                }
        if norm.upper().startswith(("SELECT", "INSERT", "UPDATE", "DELETE")):
            return {"type": "DML", "algorithm": "NONE", "online": True,
                    "note": "DML 语句不走 DDL 评估，请改用执行计划与影响行数预估"}
        return {"type": "UNKNOWN", "algorithm": "UNKNOWN", "online": False,
                "note": "无法识别的 DDL 类型，请人工评估"}

    @staticmethod
    def extract_table(sql: str) -> Optional[str]:
        patterns = [
            r"ALTER\s+TABLE\s+`?([A-Za-z0-9_$]+)`?",
            r"CREATE\s+(?:UNIQUE\s+)?INDEX\s+\S+\s+ON\s+`?([A-Za-z0-9_$]+)`?",
            r"DROP\s+INDEX\s+\S+\s+ON\s+`?([A-Za-z0-9_$]+)`?",
            r"OPTIMIZE\s+TABLE\s+`?([A-Za-z0-9_$]+)`?",
            r"CREATE\s+TABLE\s+`?([A-Za-z0-9_$]+)`?",
        ]
        for p in patterns:
            m = re.search(p, sql, flags=re.IGNORECASE)
            if m:
                return m.group(1)
        return None

    # ── 采集 ──────────────────────────────────────────────────────
    @staticmethod
    async def _table_stats(inst: Any, password: Optional[str], database: Optional[str],
                           table: str) -> Dict[str, Any]:
        if not re.match(r"^[A-Za-z0-9_$]+$", table or ""):
            raise ValueError("表名非法")
        db_name = database
        if db_name and not re.match(r"^[A-Za-z0-9_$]+$", db_name):
            raise ValueError("库名非法")
        if (inst.db_type or "").lower() in ("mysql", "tidb", "oceanbase", "mariadb"):
            where = f"table_name = '{table}'"
            if db_name:
                where += f" AND table_schema = '{db_name}'"
            else:
                where += " AND table_schema = DATABASE()"
            sql = (
                "SELECT table_schema, table_name, table_rows, data_length, index_length, "
                "data_free, engine FROM information_schema.TABLES WHERE " + where + " LIMIT 1"
            )
            res = await MySQLExecutor.execute_query(inst, password, "information_schema", sql, limit=1)
            rows = res.get("rows") or []
            if not rows:
                return {}
            r = list(rows[0])
            data_len = int(r[3] or 0)
            idx_len = int(r[4] or 0)
            return {
                "database": r[0], "table": r[1],
                "rows": int(r[2] or 0),
                "data_mb": round(data_len / 1024 / 1024, 2),
                "index_mb": round(idx_len / 1024 / 1024, 2),
                "total_mb": round((data_len + idx_len) / 1024 / 1024, 2),
                "free_mb": round(int(r[5] or 0) / 1024 / 1024, 2),
                "engine": r[6],
            }
        if (inst.db_type or "").lower() in ("postgresql", "greenplum", "opengauss"):
            sql = (
                "SELECT n_live_tup, pg_total_relation_size(relid) FROM pg_stat_user_tables "
                f"WHERE relname = '{table}' LIMIT 1"
            )
            res = await PostgreSQLExecutor.execute_query(inst, password, db_name or "postgres", sql, limit=1)
            rows = res.get("rows") or []
            if not rows:
                return {}
            return {"database": db_name, "table": table, "rows": int(rows[0][0] or 0),
                    "total_mb": round(int(rows[0][1] or 0) / 1024 / 1024, 2)}
        return {}

    @staticmethod
    async def _long_transactions(inst: Any, password: Optional[str]) -> List[Dict[str, Any]]:
        if (inst.db_type or "").lower() not in ("mysql", "tidb", "oceanbase", "mariadb"):
            return []
        sql = (
            "SELECT trx_id, trx_state, TIMESTAMPDIFF(SECOND, trx_started, NOW()) AS secs, "
            "trx_mysql_thread_id, LEFT(trx_query, 200) FROM information_schema.INNODB_TRX "
            "WHERE TIMESTAMPDIFF(SECOND, trx_started, NOW()) > 5 ORDER BY secs DESC LIMIT 5"
        )
        res = await MySQLExecutor.execute_query(inst, password, "information_schema", sql, limit=5)
        out = []
        for r in res.get("rows") or []:
            r = list(r)
            out.append({"trx_id": r[0], "state": r[1], "seconds": int(r[2] or 0),
                        "thread_id": r[3], "query": (r[4] or "")[:200]})
        return out

    # ── 估算与定级 ────────────────────────────────────────────────
    @staticmethod
    def _estimate(rule: Dict[str, Any], stats: Dict[str, Any]) -> Dict[str, Any]:
        total_mb = float(stats.get("total_mb") or 0)
        algorithm = rule.get("algorithm")
        if algorithm == "INSTANT":
            est = _EST_INSTANT_SECONDS
        elif algorithm == "INPLACE":
            est = max(0.5, total_mb / _EST_REBUILD_MB_PER_SEC) * _EST_INPLACE_FACTOR
        elif algorithm == "COPY":
            est = max(1.0, total_mb / _EST_REBUILD_MB_PER_SEC) * _EST_COPY_FACTOR
        else:
            est = 0.0
        # 索引类操作不重建整表，按数据量估一个较短的窗口
        if rule.get("type") in ("ADD_INDEX", "DROP_INDEX"):
            est = min(est, max(1.0, total_mb / (_EST_REBUILD_MB_PER_SEC * 3)))
        return {
            "table_mb": round(total_mb, 2),
            "rows": stats.get("rows"),
            "lock_seconds_estimate": round(est, 1),
            "blocks_writes": algorithm == "COPY",
            "replica_lag_estimate_seconds": round(est * (1.0 if rule.get("online") else 2.0), 1),
            "algorithm": algorithm,
        }

    @staticmethod
    def _risk(rule: Dict[str, Any], est: Dict[str, Any], stats: Dict[str, Any],
              long_tx: List[Dict[str, Any]]) -> tuple:
        level = "low"
        reasons: List[str] = [rule.get("note") or ""]
        secs = est.get("lock_seconds_estimate") or 0
        rows = est.get("rows") or 0
        table_mb = est.get("table_mb") or 0

        if rule.get("algorithm") == "COPY":
            level = "critical"
            reasons.append("COPY 算法全程阻塞写入，百万行级表可能持续数十分钟")
        elif secs >= 60 or table_mb >= 10240:
            level = "critical"
            reasons.append(f"预估耗时 {secs}s / 表体量 {table_mb}MB，属大表变更")
        elif secs >= 10 or table_mb >= 2048:
            level = "high"
            reasons.append(f"预估耗时 {secs}s，建议使用在线变更工具")
        elif secs >= 2 or (rows and rows > 100000):
            level = "medium"
            reasons.append(f"预估耗时 {secs}s，行数约 {rows}")
        elif rule.get("type") == "UNKNOWN":
            level = "high"
            reasons.append("无法识别 DDL 类型，风险不可控")
        else:
            reasons.append(f"预估耗时 {secs}s，影响很小")

        if long_tx:
            level = "critical" if level in ("high", "critical") else "high"
            reasons.append(
                f"当前存在 {len(long_tx)} 个超过 5 秒的长事务（最长 {max(t['seconds'] for t in long_tx)}s），"
                "执行 DDL 时会等待元数据锁，务必先清理长事务"
            )
        if not stats:
            # 拿不到表体量时不能给"低风险"结论，否则会误导上线
            if level in ("low", "medium"):
                level = "medium"
            reasons.append("未能获取表体量与行数，实际耗时可能远高于估算，请人工确认表大小")
        return level, [r for r in reasons if r]

    @staticmethod
    def _recommend(rule: Dict[str, Any], est: Dict[str, Any], stats: Dict[str, Any],
                   level: str) -> List[str]:
        recs: List[str] = []
        if rule.get("algorithm") == "INSTANT":
            recs.append("INSTANT 算法只改元数据，可直接执行，仍建议在低峰期操作")
        if level in ("high", "critical"):
            recs.append("使用 gh-ost / pt-online-schema-change 做在线变更，避免锁表")
            recs.append("在低峰期执行，并设置 SET SESSION lock_wait_timeout = 5 避免堆积")
            recs.append("变更前确认从库延迟为 0，变更中监控 Seconds_Behind_Master")
        if est.get("algorithm") == "COPY":
            recs.append("考虑「影子表 + 双写 + 数据迁移 + 原子切换」方案替代原地改列类型")
        if (stats.get("free_mb") or 0) > (stats.get("total_mb") or 0) * 0.3:
            recs.append(f"表内碎片 {stats.get('free_mb')}MB，可在变更同时整理碎片（OPTIMIZE）")
        if not recs:
            recs.append("风险可控，按常规发布流程执行即可")
        return recs
