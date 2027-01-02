"""云 RDS 慢日志文本导入通道（issue #18）。

支持三种格式（自动识别或显式指定）：
- `mysql_slow`   MySQL 通用慢查询日志（`# Time:` / `# Query_time:` / SQL 块）
- `aliyun_rds`   阿里云 RDS 慢日志明细导出（CSV/TSV，带表头列名，中英文列名均识别）
- `tencent_cdb`  腾讯云 CDB / TDSQL-C 慢日志明细导出（CSV/TSV 表头；其「原生格式」即
                 MySQL slow log，自动按 mysql_slow 解析）

不新建一套分析逻辑：解析出逐条 (SQL, 耗时, 扫描/返回行) 后按指纹聚合，交给
`SlowQueryAttributionService.build_attribution` 出 digest 排名 / 表维度 / 建议 / 结论。

安全与边界：
- 文件大小（`SLOW_LOG_IMPORT_MAX_BYTES`）与行数（`SLOW_LOG_IMPORT_MAX_LINES`）上限，
  超限显式 413 报错；
- 解析失败/无有效条目显式 400 报错（带坏行数与前若干条坏行样例），不静默成功；
- 脱敏：所有 SQL 在入库与返回前都把字面量（字符串/数字/十六进制）替换为 `?`，
  原始 SQL 文本不落库、不写审计；
- 幂等：原始字节 sha256 + 实例 唯一键，重复导入直接返回历史结果并标记 duplicate；
- 目录拉取仅允许访问 `SLOW_LOG_IMPORT_DIR` 之下，防路径穿越/符号链接逃逸。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from core.config import settings
from models.slow_log_import import SlowLogImport
from services.audit_service import AuditService
from services.instance_service import InstanceService
from services.permission_service import PermissionService
from services.slow_query_attribution import (
    SlowQueryAttributionService,
    extract_tables,
    normalize_sql,
)

ALLOWED_FORMATS = ("auto", "aliyun_rds", "tencent_cdb", "mysql_slow")
FORMAT_LABELS = {
    "aliyun_rds": "阿里云 RDS 慢日志导出",
    "tencent_cdb": "腾讯云 CDB/TDSQL-C 慢日志导出",
    "mysql_slow": "MySQL 慢查询日志",
}
MAX_BAD_SAMPLES = 10
MAX_LIMIT = 50
DIR_EXTENSIONS = {".log", ".txt", ".csv"}


class SlowLogImportError(Exception):
    """带稳定 code、建议 HTTP 状态码与附加信息的显式错误。"""

    def __init__(
        self,
        message: str,
        code: str = "SLOW_LOG_IMPORT_ERROR",
        status_code: int = 400,
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.extra = dict(extra or {})


# ── 脱敏 ────────────────────────────────────────────────────────────────
def mask_sql_literals(sql: str) -> str:
    """把 SQL 里的字面量（字符串/数字/十六进制）替换为 ? 并压缩空白。

    字符串保留引号占位（`'?'`）以便仍能看出这里原来是个字符串常量；
    换行压成单空格，保证预览一行可读且不携带任何业务数据。
    """
    s = str(sql or "")
    s = re.sub(r"'(?:[^'\\]|\\.|'')*'", "'?'", s)
    s = re.sub(r'"(?:[^"\\]|\\.)*"', '"?"', s)
    s = re.sub(r"\b0x[0-9a-fA-F]+\b", "?", s)
    s = re.sub(r"\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b", "?", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def fingerprint_of(sql: str) -> str:
    return normalize_sql(mask_sql_literals(sql))


# ── 表头列名识别（中英文别名）──────────────────────────────────────────
def _compact(s: str) -> str:
    raw = str(s or "").strip().strip("\ufeff").lower()
    raw = raw.replace("（", "(").replace("）", ")").replace("：", ":")
    return re.sub(r"[\s_\-]+", "", raw)


def _match_field(header: str) -> Optional[str]:
    """把一列表头映射到规范字段名；不认识的列返回 None（忽略不报错）。"""
    c = _compact(header)
    if not c:
        return None
    # 时间（注意 query_time 属于耗时，不在这里）
    if c in {
        "开始时间", "执行开始时间", "sql开始时间", "时间", "查询开始时间", "记录时间",
        "starttime", "executionstarttime", "querystarttime", "timestamp", "time",
        "查询时间", "sql时间",
    }:
        return "time"
    # 耗时
    if (c in {"执行时长", "执行时间", "耗时", "查询耗时", "sql耗时", "执行耗时",
              "querytime", "querytimes", "duration", "executiontime", "cost"}
            or c.startswith(("执行时长(", "执行时间(", "耗时(", "查询耗时(", "querytime(",
                             "duration(", "querytimes(", "sql耗时(", "执行耗时("))):
        return "duration"
    # SQL 文本
    if c in {"sql", "sql语句", "sql文本", "sql内容", "sqltext", "query", "statement",
             "querysql", "sql内容摘要", "sql语句文本", "sqlquery"}:
        return "sql"
    # 扫描行数
    if (c in {"扫描行数", "检查行数", "rowsexamined", "checkrows", "examinedrows", "rows检查"}
            or "扫描" in c and "行" in c):
        return "rows_examined"
    # 返回行数
    if (c in {"返回行数", "返回数据行数", "返回结果行数", "rowssent", "returnrows", "returnrows"}
            or ("返回" in c and "行" in c)):
        return "rows_sent"
    if c in {"数据库", "数据库名", "database", "dbname", "db", "schema", "库名"}:
        return "database"
    if c in {"用户名", "用户", "user", "username", "dbuser", "账号"}:
        return "user"
    if c in {"客户端ip", "客户端地址", "来源地址", "来源ip", "host", "hostaddress",
             "clientip", "clientaddress", "ip", "来源", "客户端"}:
        return "host"
    return None


def _duration_unit(header: str) -> str:
    """从耗时列表头推断单位：us / ms / s。裸列名按毫秒（云控制台导出默认毫秒）。"""
    c = _compact(header)
    if "微秒" in c or "us" in c or "μs" in c:
        return "us"
    if "毫秒" in c or "ms" in c:
        return "ms"
    if "秒" in c or c.endswith("(s)") or c.endswith("(sec)") or "second" in c:
        return "s"
    return "ms"


def _to_ms(raw: str, unit: str) -> Optional[float]:
    val = str(raw or "").strip()
    if not val:
        return None
    val = re.sub(r"(ms|毫秒|s|秒|us|微秒)$", "", val, flags=re.IGNORECASE).strip()
    if not re.match(r"^\d+(?:\.\d+)?$", val):
        return None
    num = float(val)
    if unit == "s":
        return num * 1000.0
    if unit == "us":
        return num / 1000.0
    return num


def _to_int(raw: Any) -> int:
    try:
        val = str(raw or "").strip().replace(",", "")
        if not val or val in ("-", "NULL", "null"):
            return 0
        return max(0, int(float(val)))
    except (TypeError, ValueError):
        return 0


# ── 格式识别 ────────────────────────────────────────────────────────────
def _looks_like_mysql_slow(text: str) -> bool:
    head = "\n".join(text.splitlines()[:80])
    return bool(re.search(r"^#\s*(Time|Query_time):", head, re.MULTILINE)) or "SET timestamp=" in head


def _first_non_empty_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line
    return ""


def _detect_csv_delimiter(header_line: str) -> str:
    counts = {d: header_line.count(d) for d in ("\t", ",", ";", "|")}
    best = max(counts, key=lambda d: counts[d])
    return best if counts[best] > 0 else ","


def detect_format(text: str) -> str:
    """auto 识别：mysql_slow / aliyun_rds / tencent_cdb。"""
    if _looks_like_mysql_slow(text):
        return "mysql_slow"
    header = _first_non_empty_line(text)
    if not header:
        raise SlowLogImportError("文件内容为空", "EMPTY_CONTENT", 400)
    delim = _detect_csv_delimiter(header)
    cols = [c for c in re.split(r"[\t,;|]", header) if c.strip()]
    fields = [_match_field(c) for c in cols]
    if "sql" in fields and "duration" in fields:
        compact = _compact(header)
        if any(tok in compact for tok in (
            "sql开始时间", "executionstarttime", "hostaddress", "dbname",
            "query_sql", "rowsexamined", "rows_examined", "查询开始时间",
        )):
            return "aliyun_rds"
        return "tencent_cdb"
    raise SlowLogImportError(
        "无法识别慢日志格式：支持 MySQL slow log（# Time/# Query_time）、"
        "阿里云 RDS 慢日志 CSV（含 SQL 与耗时列）、腾讯云 CDB 慢日志 CSV",
        "FORMAT_NOT_RECOGNIZED",
        400,
        extra={"header": header[:200]},
    )


# ── 解析器：CSV / TSV（阿里云 RDS / 腾讯云 CDB）─────────────────────────
def parse_csv_slow_log(text: str) -> Dict[str, Any]:
    header_line = _first_non_empty_line(text)
    if not header_line:
        raise SlowLogImportError("文件内容为空", "EMPTY_CONTENT", 400)
    delim = _detect_csv_delimiter(header_line)
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    col_map: Dict[str, Tuple[int, str]] = {}
    header_seen = False
    entries: List[Dict[str, Any]] = []
    bad_samples: List[Dict[str, Any]] = []
    bad_lines = 0
    total_records = 0
    header_compact = ""

    for row in reader:
        if not row or all(not str(c).strip() for c in row):
            continue
        if not header_seen:
            header_seen = True
            header_compact = _compact(delim.join(row))
            for idx, cell in enumerate(row):
                field = _match_field(cell)
                if field and field not in col_map:
                    col_map[field] = (idx, cell)
            missing = [f for f in ("sql", "duration") if f not in col_map]
            if missing:
                raise SlowLogImportError(
                    "CSV 表头未识别到必要列（" + "、".join(
                        {"sql": "SQL 语句", "duration": "执行时长"}[m] for m in missing
                    ) + "），请确认导出文件带表头且列名受支持",
                    "HEADER_INVALID",
                    400,
                    extra={"header": delim.join(row)[:200]},
                )
            continue

        total_records += 1
        start_line = max(1, reader.line_num)  # 物理结束行约等于该记录末行
        def _cell(field: str) -> str:
            idx = col_map[field][0]
            return str(row[idx]).strip() if idx < len(row) else ""

        def _bad(reason: str):
            nonlocal bad_lines
            bad_lines += 1
            if len(bad_samples) < MAX_BAD_SAMPLES:
                bad_samples.append({"line": start_line, "reason": reason})

        sql = _cell("sql")
        if not sql:
            _bad("SQL 语句为空")
            continue
        if len(row) <= col_map["sql"][0] or len(row) <= col_map["duration"][0]:
            _bad("列数不足")
            continue
        dur_raw = _cell("duration")
        dur_unit = _duration_unit(col_map["duration"][1])
        dur_ms = _to_ms(dur_raw, dur_unit)
        if dur_ms is None:
            _bad("耗时无法解析")
            continue
        if dur_ms < 0:
            _bad("耗时为负")
            continue
        entries.append({
            "sql": sql,
            "query_time_ms": dur_ms,
            "timestamp": _cell("time") if "time" in col_map else "",
            "database": _cell("database") if "database" in col_map else "",
            "user": _cell("user") if "user" in col_map else "",
            "host": _cell("host") if "host" in col_map else "",
            "rows_examined": _to_int(_cell("rows_examined")) if "rows_examined" in col_map else 0,
            "rows_sent": _to_int(_cell("rows_sent")) if "rows_sent" in col_map else 0,
        })

    if not header_seen:
        raise SlowLogImportError("文件内容为空", "EMPTY_CONTENT", 400)
    return {
        "entries": entries,
        "total_records": total_records,
        "bad_lines": bad_lines,
        "bad_samples": bad_samples,
    }


# ── 解析器：MySQL slow log ──────────────────────────────────────────────
_QT_RE = re.compile(r"Query_time:\s*([0-9]+(?:\.[0-9]+)?)")
_RS_RE = re.compile(r"Rows_sent:\s*(\d+)")
_RE_RE = re.compile(r"Rows_examined:\s*(\d+)")


def _normalize_ts(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S",
                "%y%m%d %H:%M:%S"):
        try:
            return datetime.strptime(val, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return val[:19]


def parse_mysql_slow_log(text: str) -> Dict[str, Any]:
    entries: List[Dict[str, Any]] = []
    bad_samples: List[Dict[str, Any]] = []
    bad_lines = 0
    total_records = 0
    recognized = False
    current_db = ""

    cur: Dict[str, Any] = {"time": "", "query_time_ms": None, "rows_sent": 0,
                           "rows_examined": 0, "user": "", "host": "", "start_line": 0}
    sql_buf: List[str] = []

    def reset_cur(start_line: int):
        return {"time": "", "query_time_ms": None, "rows_sent": 0,
                "rows_examined": 0, "user": "", "host": "", "start_line": start_line}

    def add_bad(reason: str, line_no: int):
        nonlocal bad_lines
        bad_lines += 1
        if len(bad_samples) < MAX_BAD_SAMPLES:
            bad_samples.append({"line": line_no, "reason": reason})

    def finalize(line_no: int):
        nonlocal cur, sql_buf, total_records
        sql = "\n".join(sql_buf).strip()
        has_meta = cur["query_time_ms"] is not None or bool(cur["time"])
        if not sql and not has_meta:
            sql_buf = []
            return
        # 去掉 SQL 末尾分号（保留内部）
        if sql.endswith(";"):
            sql = sql[:-1].strip()
        total_records += 1
        if cur["query_time_ms"] is None:
            add_bad("缺少 Query_time 头信息", cur["start_line"] or line_no)
        elif not sql:
            add_bad("缺少 SQL 语句", cur["start_line"] or line_no)
        else:
            entries.append({
                "sql": sql,
                "query_time_ms": float(cur["query_time_ms"]) * 1000.0,  # 秒 → 毫秒
                "timestamp": _normalize_ts(cur["time"]),
                "database": current_db,
                "user": cur["user"],
                "host": cur["host"],
                "rows_examined": int(cur["rows_examined"] or 0),
                "rows_sent": int(cur["rows_sent"] or 0),
            })
        cur = reset_cur(0)
        sql_buf = []

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.rstrip("\r\n")
        stripped = line.strip()
        if stripped.startswith("#"):
            # 新的元信息头开始前若有未收尾 SQL，先收尾
            if sql_buf:
                finalize(line_no - 1)
            if re.match(r"^#\s*Time:", stripped):
                recognized = True
                if cur["start_line"] == 0:
                    cur["start_line"] = line_no
                cur["time"] = stripped.split(":", 1)[1].strip()
            elif re.match(r"^#\s*Query_time:", stripped):
                recognized = True
                if cur["start_line"] == 0:
                    cur["start_line"] = line_no
                m = _QT_RE.search(stripped)
                if m:
                    cur["query_time_ms"] = float(m.group(1))
                m = _RS_RE.search(stripped)
                if m:
                    cur["rows_sent"] = int(m.group(1))
                m = _RE_RE.search(stripped)
                if m:
                    cur["rows_examined"] = int(m.group(1))
            elif re.match(r"^#\s*User@Host:", stripped):
                recognized = True
                if cur["start_line"] == 0:
                    cur["start_line"] = line_no
                body = stripped.split(":", 1)[1].strip()
                # 形如 root[root] @ localhost [] 或 app[app] @ 1.2.3.4 [1.2.3.4]
                m = re.match(r"^([^\[]+)\[[^\]]*\]\s*@\s*([^\s\[]+)", body)
                if m:
                    cur["user"] = m.group(1).strip()
                    cur["host"] = m.group(2).strip()
                else:
                    cur["user"] = body[:100]
            elif re.match(r"^#\s*administrator command:", stripped):
                # 管理命令（Quit/Connect 等）不是慢 SQL：跳过该段
                cur = reset_cur(0)
            # 其他 # 注释忽略
            continue
        if not stripped:
            if sql_buf:
                sql_buf.append(line)
            continue
        if stripped.upper().startswith("SET TIMESTAMP="):
            recognized = True
            continue
        if stripped.lower().startswith("use ") and stripped.endswith(";"):
            current_db = stripped[4:-1].strip().strip("`")
            continue
        if cur["start_line"] == 0:
            cur["start_line"] = line_no
        sql_buf.append(line)
        if stripped.endswith(";"):
            finalize(line_no)

    if sql_buf:
        finalize(len(text.splitlines()))

    if not recognized and not entries:
        raise SlowLogImportError(
            "文件不符合 MySQL 慢查询日志格式（未找到 # Time / # Query_time 等头信息）",
            "FORMAT_NOT_RECOGNIZED",
            400,
        )
    return {
        "entries": entries,
        "total_records": total_records,
        "bad_lines": bad_lines,
        "bad_samples": bad_samples,
    }


def parse_slow_log(text: str, fmt: str = "auto") -> Dict[str, Any]:
    fmt = (fmt or "auto").strip().lower()
    if fmt not in ALLOWED_FORMATS:
        raise SlowLogImportError(
            f"不支持的格式 {fmt!r}（可选：auto / aliyun_rds / tencent_cdb / mysql_slow）",
            "UNSUPPORTED_FORMAT",
            400,
        )
    if fmt == "auto":
        fmt = detect_format(text)
    if fmt == "mysql_slow":
        parsed = parse_mysql_slow_log(text)
    elif fmt == "tencent_cdb" and _looks_like_mysql_slow(text):
        # 腾讯云「原生格式导出」就是 MySQL slow log（开源工具可识别）
        parsed = parse_mysql_slow_log(text)
    else:
        parsed = parse_csv_slow_log(text)
    parsed["format"] = fmt
    return parsed


# ── 归因聚合（复用 SlowQueryAttributionService）──────────────────────────
def aggregate_entries(
    entries: List[Dict[str, Any]], *,
    instance_id: int,
    instance_name: str,
    db_type: str,
    fmt: str,
    limit: int = 10,
) -> Dict[str, Any]:
    grouped: Dict[str, Dict[str, Any]] = {}
    for e in entries:
        masked = mask_sql_literals(e.get("sql") or "")
        fp = normalize_sql(masked)
        if not fp:
            continue
        g = grouped.get(fp)
        if g is None:
            g = {
                "fingerprint": fp,
                "sql_preview": masked[:400],
                "database": e.get("database") or "",
                "calls": 0,
                "total_ms": 0.0,
                "rows_examined": 0,
                "rows_sent": 0,
                "scan_amplification": None,
                "no_index_used": False,
                "tmp_disk_tables": 0,
                "first_seen": "",
                "last_seen": "",
                "tables": extract_tables(masked),
            }
            grouped[fp] = g
        g["calls"] += 1
        g["total_ms"] += float(e.get("query_time_ms") or 0)
        g["rows_examined"] += int(e.get("rows_examined") or 0)
        g["rows_sent"] += int(e.get("rows_sent") or 0)
        ts = str(e.get("timestamp") or "")
        if ts:
            if not g["first_seen"] or ts < g["first_seen"]:
                g["first_seen"] = ts
            if not g["last_seen"] or ts > g["last_seen"]:
                g["last_seen"] = ts
        if not g["database"] and e.get("database"):
            g["database"] = e["database"]

    items = []
    for g in grouped.values():
        g["total_ms"] = round(g["total_ms"], 1)
        g["avg_ms"] = round(g["total_ms"] / max(1, g["calls"]), 2)
        g["scan_amplification"] = (
            round(g["rows_examined"] / g["rows_sent"], 1) if g["rows_sent"]
            else (g["rows_examined"] or None)
        )
        items.append(g)
    items.sort(key=lambda x: x["total_ms"], reverse=True)

    warnings = []
    if len(items) > limit:
        warnings.append(f"共识别 {len(items)} 条 SQL 指纹，仅展示总耗时 Top {limit}")
    return SlowQueryAttributionService.build_attribution(
        items,
        instance_id=instance_id,
        instance_name=instance_name,
        db_type=db_type,
        source=f"slow_log_import:{fmt}",
        limit=limit,
        peak=None,
        warnings=warnings,
        total_items=len(items),
    )


# ── 导入服务 ────────────────────────────────────────────────────────────
def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


class SlowLogImportService:

    @staticmethod
    async def _load_instance(db, user, instance_id: int):
        inst = await InstanceService.get_instance(db, instance_id)
        if not inst:
            raise ValueError("实例不存在")
        if user.role != "admin":
            ok = await PermissionService.check_user_access(db, user.id, instance_id)
            if not ok:
                raise PermissionError("无权访问该实例")
        return inst

    @staticmethod
    async def log_failure(db, user, instance_id, fmt, filename, message: str, code: str = "error",
                          *, user_id: Optional[int] = None, username: Optional[str] = None):
        """写失败审计（调用方负责 commit），detail 不包含原始 SQL。"""
        try:
            if user_id is None:
                user_id = getattr(user, "id", None)
            if username is None:
                username = getattr(user, "username", None) or "unknown"
            await AuditService.log_action(
                db=db,
                user_id=user_id,
                username=username,
                action_type="slow_log_import",
                status="fail",
                detail=(f"慢日志导入失败：实例 #{instance_id}；格式 {fmt or 'auto'}；"
                        f"文件 {filename or '-'}；{code}：{str(message)[:200]}"),
            )
        except Exception:
            pass

    @staticmethod
    def _duplicate_response(row: SlowLogImport, instance_name: str, message: str = "") -> Dict[str, Any]:
        try:
            attribution = json.loads(row.result_json or "{}")
        except (TypeError, ValueError):
            attribution = {}
        try:
            bad_samples = json.loads(row.bad_samples or "[]")
        except (TypeError, ValueError):
            bad_samples = []
        return {
            "import_id": row.id,
            "duplicate": True,
            "duplicate_of": row.id,
            "instance_id": row.instance_id,
            "instance_name": instance_name,
            "format": row.format,
            "filename": row.filename,
            "content_sha256": row.content_sha256,
            "file_size": row.file_size,
            "line_count": row.line_count,
            "total_entries": row.total_entries,
            "bad_lines": row.bad_lines,
            "bad_samples": bad_samples,
            "attribution": attribution,
            "message": message or f"重复导入：同一文件已于此前导入（记录 #{row.id}），未重复写入",
        }

    @classmethod
    async def import_content(
        cls,
        db,
        user,
        instance_id: int,
        *,
        data,
        filename: Optional[str] = None,
        fmt: str = "auto",
        limit: int = 10,
    ) -> Dict[str, Any]:
        fmt = (fmt or "auto").strip().lower()
        if fmt not in ALLOWED_FORMATS:
            raise SlowLogImportError(
                f"不支持的格式 {fmt!r}（可选：auto / aliyun_rds / tencent_cdb / mysql_slow）",
                "UNSUPPORTED_FORMAT", 400,
            )
        limit = max(1, min(int(limit or 10), MAX_LIMIT))
        filename = os.path.basename(str(filename or "").strip())[:255] or None

        raw = data.encode("utf-8") if isinstance(data, str) else bytes(data or b"")
        max_bytes = int(getattr(settings, "SLOW_LOG_IMPORT_MAX_BYTES", 5 * 1024 * 1024) or 5 * 1024 * 1024)
        if len(raw) > max_bytes:
            raise SlowLogImportError(
                f"文件过大：{len(raw)} 字节，上限 {max_bytes} 字节",
                "FILE_TOO_LARGE", 413,
                extra={"file_size": len(raw), "max_bytes": max_bytes},
            )
        if not raw.strip():
            raise SlowLogImportError("文件内容为空", "EMPTY_CONTENT", 400)

        inst = await cls._load_instance(db, user, instance_id)
        # 提前取出标量：并发重复导入会 rollback，rollback 后 ORM 对象属性已过期，
        # 再同步访问会触发 MissingGreenlet（异步 session 里不能隐式懒加载）
        inst_name = inst.name
        inst_db_type = inst.db_type
        user_id = user.id
        username = user.username

        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                text = raw.decode("gbk")
            except UnicodeDecodeError:
                raise SlowLogImportError(
                    "文件编码无法识别（仅支持 UTF-8 / GBK）", "ENCODING_UNSUPPORTED", 400
                )

        max_lines = int(getattr(settings, "SLOW_LOG_IMPORT_MAX_LINES", 50000) or 50000)
        line_count = len(text.splitlines())
        if line_count > max_lines:
            raise SlowLogImportError(
                f"文件行数超限：{line_count} 行，上限 {max_lines} 行",
                "LINE_LIMIT_EXCEEDED", 413,
                extra={"line_count": line_count, "max_lines": max_lines},
            )

        sha = hashlib.sha256(raw).hexdigest()
        existing = (await db.execute(
            select(SlowLogImport).where(
                SlowLogImport.instance_id == instance_id,
                SlowLogImport.content_sha256 == sha,
            )
        )).scalar_one_or_none()
        if existing is not None:
            resp = cls._duplicate_response(existing, inst_name)
            await AuditService.log_action(
                db=db, user_id=user_id, username=username,
                action_type="slow_log_import", status="success",
                detail=(f"慢日志重复导入（命中记录 #{existing.id}，未重复写入）：实例 #{instance_id} "
                        f"{inst_name}；sha256 {sha[:16]}；文件 {filename or '-'}"),
            )
            return resp

        parsed = parse_slow_log(text, fmt)
        real_fmt = parsed["format"]
        entries = parsed["entries"]
        if not entries:
            raise SlowLogImportError(
                f"未解析出有效慢日志条目（格式 {real_fmt}，共 {parsed['total_records']} 条记录，"
                f"坏行 {parsed['bad_lines']} 条）",
                "NO_VALID_ENTRIES", 400,
                extra={"format": real_fmt, "bad_lines": parsed["bad_lines"],
                       "bad_samples": parsed["bad_samples"]},
            )

        attribution = aggregate_entries(
            entries,
            instance_id=instance_id,
            instance_name=inst_name,
            db_type=inst_db_type,
            fmt=real_fmt,
            limit=limit,
        )
        row = SlowLogImport(
            instance_id=instance_id,
            format=real_fmt,
            filename=filename,
            content_sha256=sha,
            file_size=len(raw),
            line_count=line_count,
            total_entries=len(entries),
            bad_lines=parsed["bad_lines"],
            bad_samples=json.dumps(parsed["bad_samples"], ensure_ascii=False),
            result_json=json.dumps(attribution, ensure_ascii=False),
            imported_by=user_id,
        )
        try:
            db.add(row)
            await db.flush()
        except IntegrityError:
            # 并发重复导入：唯一键兜底，回滚后返回已存在的记录
            await db.rollback()
            existing = (await db.execute(
                select(SlowLogImport).where(
                    SlowLogImport.instance_id == instance_id,
                    SlowLogImport.content_sha256 == sha,
                )
            )).scalar_one_or_none()
            if existing is not None:
                resp = cls._duplicate_response(existing, inst_name)
                await AuditService.log_action(
                    db=db, user_id=user_id, username=username,
                    action_type="slow_log_import", status="success",
                    detail=(f"慢日志重复导入（并发命中记录 #{existing.id}，未重复写入）：实例 "
                            f"#{instance_id} {inst_name}；sha256 {sha[:16]}；文件 {filename or '-'}"),
                )
                return resp
            raise

        top = (attribution.get("items") or [{}])[0]
        await AuditService.log_action(
            db=db, user_id=user_id, username=username,
            action_type="slow_log_import", status="success",
            detail=(f"慢日志导入 #{row.id}：实例 #{instance_id} {inst_name}；格式 {real_fmt}；"
                    f"文件 {filename or '-'}；{len(raw)} 字节/{line_count} 行；"
                    f"解析 {len(entries)} 条，坏行 {parsed['bad_lines']} 条；"
                    f"Top digest {top.get('digest', '-')} 总耗时 {top.get('total_ms', 0)}ms；"
                    f"sha256 {sha[:16]}"),
        )
        return {
            "import_id": row.id,
            "duplicate": False,
            "duplicate_of": None,
            "instance_id": instance_id,
            "instance_name": inst_name,
            "format": real_fmt,
            "filename": filename,
            "content_sha256": sha,
            "file_size": len(raw),
            "line_count": line_count,
            "total_records": parsed["total_records"],
            "total_entries": len(entries),
            "bad_lines": parsed["bad_lines"],
            "bad_samples": parsed["bad_samples"],
            "attribution": attribution,
            "message": f"导入成功：解析 {len(entries)} 条慢日志，归因为 "
                       f"{attribution.get('total_sql_fingerprints', 0)} 条 SQL 指纹",
        }

    @classmethod
    async def import_directory(
        cls,
        db,
        user,
        instance_id: int,
        directory: str,
        *,
        fmt: str = "auto",
        limit: int = 10,
    ) -> Dict[str, Any]:
        root_cfg = str(getattr(settings, "SLOW_LOG_IMPORT_DIR", "") or "").strip()
        if not root_cfg:
            raise SlowLogImportError(
                "未配置 SLOW_LOG_IMPORT_DIR，目录拉取通道已禁用（请在后端配置允许读取的根目录）",
                "IMPORT_DIR_NOT_CONFIGURED", 400,
            )
        base = Path(root_cfg).expanduser().resolve()
        if not base.is_dir():
            raise SlowLogImportError(
                f"配置的 SLOW_LOG_IMPORT_DIR 不存在或不是目录：{base}",
                "IMPORT_DIR_INVALID", 400,
            )
        target_raw = Path(str(directory or ".").strip() or ".")
        target = target_raw if target_raw.is_absolute() else (base / target_raw)
        req = target.expanduser().resolve()
        if not (req == base or base in req.parents):
            raise SlowLogImportError(
                "目录必须位于 SLOW_LOG_IMPORT_DIR 之下（禁止路径穿越）",
                "PATH_OUTSIDE_ALLOWED_DIR", 400,
            )
        if not req.is_dir():
            raise SlowLogImportError(f"目录不存在：{directory}", "DIR_NOT_FOUND", 400)

        inst = await cls._load_instance(db, user, instance_id)
        inst_name = inst.name
        dir_user_id = user.id
        dir_username = user.username
        max_files = int(getattr(settings, "SLOW_LOG_IMPORT_DIR_MAX_FILES", 20) or 20)
        candidates = []
        for f in sorted(req.iterdir(), key=lambda p: p.name):
            if not f.is_file() or f.suffix.lower() not in DIR_EXTENSIONS:
                continue
            resolved = f.resolve()
            if not (resolved == base or base in resolved.parents):
                continue  # 符号链接逃逸到根目录外，直接跳过
            candidates.append(f)
        skipped = [f.name for f in candidates[max_files:]]
        candidates = candidates[:max_files]
        if not candidates:
            raise SlowLogImportError(
                f"目录中未找到可导入的文件（仅支持 {', '.join(sorted(DIR_EXTENSIONS))}）",
                "NO_FILES_FOUND", 400,
            )

        max_bytes = int(getattr(settings, "SLOW_LOG_IMPORT_MAX_BYTES", 5 * 1024 * 1024) or 5 * 1024 * 1024)
        results = []
        imported = duplicates = failed = 0
        for f in candidates:
            rel = str(f.resolve().relative_to(base))
            try:
                with open(f, "rb") as fp:
                    data = fp.read(max_bytes + 1)
                resp = await cls.import_content(
                    db, user, instance_id, data=data, filename=rel, fmt=fmt, limit=limit,
                )
                if resp.get("duplicate"):
                    duplicates += 1
                else:
                    imported += 1
                results.append({
                    "filename": rel,
                    "ok": True,
                    "duplicate": bool(resp.get("duplicate")),
                    "import_id": resp.get("import_id"),
                    "format": resp.get("format"),
                    "total_entries": resp.get("total_entries"),
                    "bad_lines": resp.get("bad_lines"),
                    "message": resp.get("message"),
                })
            except (SlowLogImportError, ValueError, PermissionError) as e:
                failed += 1
                code = getattr(e, "code", type(e).__name__)
                msg = getattr(e, "message", str(e))
                await cls.log_failure(db, user, instance_id, fmt, rel, msg, code,
                                      user_id=dir_user_id, username=dir_username)
                results.append({"filename": rel, "ok": False, "error": code, "message": msg})
                if isinstance(e, (ValueError, PermissionError)):
                    raise

        return {
            "instance_id": instance_id,
            "instance_name": inst_name,
            "directory": str(req.relative_to(base)) if req != base else ".",
            "total_files": len(candidates),
            "imported": imported,
            "duplicates": duplicates,
            "failed": failed,
            "skipped_files": skipped,
            "results": results,
        }

    @staticmethod
    async def list_imports(db, user, instance_id: Optional[int] = None, limit: int = 20) -> Dict[str, Any]:
        if instance_id is not None:
            await SlowLogImportService._load_instance(db, user, instance_id)
        limit = max(1, min(int(limit or 20), 100))
        stmt = select(SlowLogImport)
        if instance_id is not None:
            stmt = stmt.where(SlowLogImport.instance_id == instance_id)
        elif user.role != "admin":
            # 普通用户只能看到自己有权限实例的导入记录
            from models.instance import DbInstance
            all_ids = (await db.execute(select(DbInstance.id))).scalars().all()
            allowed = []
            for iid in all_ids:
                if await PermissionService.check_user_access(db, user.id, iid):
                    allowed.append(iid)
            if not allowed:
                return {"items": [], "total": 0}
            stmt = stmt.where(SlowLogImport.instance_id.in_(allowed))
        stmt = stmt.order_by(SlowLogImport.id.desc()).limit(limit)
        rows = (await db.execute(stmt)).scalars().all()
        items = []
        for r in rows:
            items.append({
                "id": r.id,
                "instance_id": r.instance_id,
                "format": r.format,
                "filename": r.filename,
                "content_sha256": r.content_sha256,
                "file_size": r.file_size,
                "line_count": r.line_count,
                "total_entries": r.total_entries,
                "bad_lines": r.bad_lines,
                "imported_by": r.imported_by,
                "created_at": _iso(r.created_at),
            })
        return {"items": items, "total": len(items)}

    @staticmethod
    async def get_import(db, user, import_id: int) -> Dict[str, Any]:
        row = await db.get(SlowLogImport, import_id)
        if row is None:
            raise ValueError("导入记录不存在")
        inst = await SlowLogImportService._load_instance(db, user, row.instance_id)
        try:
            attribution = json.loads(row.result_json or "{}")
        except (TypeError, ValueError):
            attribution = {}
        try:
            bad_samples = json.loads(row.bad_samples or "[]")
        except (TypeError, ValueError):
            bad_samples = []
        return {
            "import_id": row.id,
            "instance_id": row.instance_id,
            "instance_name": inst.name,
            "format": row.format,
            "filename": row.filename,
            "content_sha256": row.content_sha256,
            "file_size": row.file_size,
            "line_count": row.line_count,
            "total_entries": row.total_entries,
            "bad_lines": row.bad_lines,
            "bad_samples": bad_samples,
            "attribution": attribution,
            "imported_by": row.imported_by,
            "created_at": _iso(row.created_at),
        }
