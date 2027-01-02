"""CI 只读 SQL 审核：脚本切分 / MyBatis XML 抽取 / 批量判定

设计口径
--------
1. **只读、不执行、不落 SQL 原文**：给 CI 做门禁的入口，复用 `sql_rule_service`
   的规则快照与 `evaluate_sync`，不新建判定逻辑。
2. **抽取失败不静默通过**：空文件、引号未闭合、括号不平衡、MyBatis XML 解析失败、
   找不到任何语句块、无法识别的语句起始词，都会产出 `action="error"` 的条目
   或来源级 error，而不是「没有任何命中 = pass」。
3. **有界**：文件大小、文件数、内联条数、语句总数都有上限（见 core.config 的
   `SQL_AUDIT_MAX_*`），超限直接 400，避免把审核接口变成 CPU/内存放大器。

本模块只做纯函数（不查库、不写审计），端点负责鉴权、限流与审计留痕。
"""
from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

from services import sql_rule_service as rules

logger = logging.getLogger(__name__)

#: 回传前截断语句预览，避免响应/日志里出现整段 SQL
PREVIEW_MAX_CHARS = 200

#: 已知的语句起始关键字（含常见运维/事务语句，避免把 SET/USE/SHOW 误报为未知）
KNOWN_HEAD_VERBS = {
    "SELECT", "INSERT", "UPDATE", "DELETE", "REPLACE", "DROP", "TRUNCATE",
    "ALTER", "CREATE", "RENAME", "WITH", "SHOW", "DESCRIBE", "DESC", "EXPLAIN",
    "SET", "USE", "GRANT", "REVOKE", "CALL", "BEGIN", "START", "COMMIT",
    "ROLLBACK", "SAVEPOINT", "RELEASE", "LOCK", "UNLOCK", "MERGE", "ANALYZE",
    "OPTIMIZE", "REPAIR", "FLUSH", "HANDLER", "DO", "LOAD", "PREPARE",
    "EXECUTE", "DEALLOCATE", "COMMENT", "VACUUM", "DISCARD", "RESET",
    "LISTEN", "NOTIFY", "COPY", "REFRESH",
}

#: MyBatis 语句标签
_MYBATIS_STATEMENT_TAGS = {"select", "insert", "update", "delete"}


def _preview(text: str) -> str:
    flat = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(flat) <= PREVIEW_MAX_CHARS:
        return flat
    return flat[: PREVIEW_MAX_CHARS - 1] + "…"


# ── SQL 脚本切分 ────────────────────────────────────────────────────────

def split_sql_script(raw: str) -> Tuple[List[str], Optional[str]]:
    """按分号切分原始脚本（保留原文大小写与字面量）。

    跳过引号（单引号/双引号/反引号）与注释内部的分号；返回
    `(语句列表, 语法错误或 None)`。未闭合引号/块注释会给出明确错误，
    由调用方落成 error 条目 —— 绝不当作「没有语句」静默通过。
    """
    text = str(raw or "")
    stmts: List[str] = []
    buf: List[str] = []
    state = ""  # "" | "'" | '"' | "`" | "/*" | "--" | "#"
    err: Optional[str] = None
    i, n = 0, len(text)

    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if state in ("'", '"', "`"):
            buf.append(ch)
            if ch == "\\" and state in ("'", '"') and nxt:
                buf.append(nxt)
                i += 2
                continue
            if ch == state:
                if nxt == state:  # 连续两个引号是转义
                    buf.append(nxt)
                    i += 2
                    continue
                state = ""
            i += 1
            continue
        if state == "/*":
            if ch == "*" and nxt == "/":
                state = ""
                buf.append(" ")
                i += 2
                continue
            i += 1
            continue
        if state in ("--", "#"):
            if ch == "\n":
                state = ""
                buf.append(" ")
            i += 1
            continue

        # 正常状态
        if ch in ("'", '"', "`"):
            state = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "/" and nxt == "*":
            state = "/*"
            i += 2
            continue
        if ch == "-" and nxt == "-":
            state = "--"
            i += 2
            continue
        if ch == "#":
            state = "#"
            i += 1
            continue
        if ch == ";":
            s = "".join(buf).strip()
            if s:
                stmts.append(s)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1

    if state in ("'", '"', "`"):
        err = f"SQL 语法错误：字符串或标识符引号未闭合（{state}）"
    elif state == "/*":
        err = "SQL 语法错误：块注释 /* 未闭合"
    if state == "" and not err:
        tail = "".join(buf).strip()
        if tail:
            stmts.append(tail)
    return stmts, err


def _balanced_parens(stmt: str) -> Optional[str]:
    """括号是否配平（忽略引号与注释内内容，注释已由切分器剥掉）。"""
    depth = 0
    state = ""
    i, n = 0, len(stmt)
    while i < n:
        ch = stmt[i]
        nxt = stmt[i + 1] if i + 1 < n else ""
        if state in ("'", '"', "`"):
            if ch == "\\" and state in ("'", '"') and nxt:
                i += 2
                continue
            if ch == state:
                if nxt == state:
                    i += 2
                    continue
                state = ""
            i += 1
            continue
        if ch in ("'", '"', "`"):
            state = ch
            i += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return "SQL 语法错误：右括号多于左括号"
        i += 1
    if depth > 0:
        return f"SQL 语法错误：括号未闭合（缺少 {depth} 个右括号）"
    return None


def _syntax_issue(stmt: str) -> Optional[str]:
    issue = _balanced_parens(stmt)
    if issue:
        return issue
    m = re.match(r"^\s*\(*\s*([A-Za-z_][A-Za-z0-9_$]*)", stmt)
    if not m:
        return "无法识别的语句类型（缺少关键字）"
    verb = m.group(1).upper()
    if verb not in KNOWN_HEAD_VERBS:
        return f"无法识别的语句类型：{verb}"
    return None


# ── MyBatis mapper XML 抽取 ─────────────────────────────────────────────

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _render_node(node: ET.Element, sql_fragments: Dict[str, str],
                 depth: int = 0) -> str:
    """把 MyBatis 动态标签渲染成尽量接近真实执行的 SQL 文本。

    - `<if>/<when>/<otherwise>/` 等控制标签：保留内部文本，去掉 test 属性
    - `<where>` → ` WHERE `，`<set>` → ` SET `，`<trim prefix=...>` → prefix + 内容
    - `<include refid=...>` → 内联同文件 `<sql id=...>` 内容（防循环引用）
    - `<foreach open=... separator=... close=...>` → open + 内部 + close（内部只展开一次）
    - `<bind>` 无 SQL 文本，跳过
    """
    if depth > 8:
        return ""
    tag = _local(node.tag)
    inner = (node.text or "")

    def _render_children(cur: ET.Element) -> str:
        parts: List[str] = []
        if cur.text:
            parts.append(cur.text)
        for child in list(cur):
            parts.append(_render_node(child, sql_fragments, depth + 1))
            if child.tail:
                parts.append(child.tail)
        return "".join(parts)

    if tag == "include":
        refid = (node.attrib.get("refid") or "").strip()
        if refid and refid in sql_fragments:
            return " " + sql_fragments[refid] + " "
        return " /* include:" + refid + " */ "

    if tag == "bind":
        return " "

    if tag == "where":
        body = _render_children(node).strip()
        body = re.sub(r"^(?:AND|OR)\b", "", body, flags=re.I).strip()
        return " WHERE " + body + " "

    if tag == "set":
        body = _render_children(node).strip()
        body = re.sub(r",\s*$", "", body).strip()
        return " SET " + body + " "

    if tag == "trim":
        body = _render_children(node).strip()
        for token in (node.attrib.get("prefixOverrides") or "").replace("|", ",").split(","):
            token = token.strip()
            if token and body.upper().startswith(token.upper()):
                body = body[len(token):].strip()
                break
        for token in (node.attrib.get("suffixOverrides") or "").replace("|", ",").split(","):
            token = token.strip()
            if token and body.upper().endswith(token.upper()):
                body = body[: -len(token)].strip()
                break
        prefix = node.attrib.get("prefix") or ""
        suffix = node.attrib.get("suffix") or ""
        return f" {prefix} {body} {suffix} "

    if tag == "foreach":
        body = _render_children(node).strip()
        if not body:
            body = "?"
        op = node.attrib.get("open") or ""
        cl = node.attrib.get("close") or ""
        return f" {op}{body}{cl} "

    if tag == "choose":
        # 各分支都可能是真实执行的 SQL 片段，全部展开用于规则检查
        return " " + _render_children(node).strip() + " "

    # if / when / otherwise / selectKey / 其他未知标签：去掉标签保留内容
    return _render_children(node)


def _extract_sql_fragments(root: ET.Element) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for node in list(root):
        if _local(node.tag) == "sql" and node.attrib.get("id"):
            out[(node.attrib.get("id") or "").strip()] = _render_node(node, {})
    return out


def extract_mybatis_statements(xml_text: str) -> List[Dict[str, str]]:
    """从 MyBatis mapper XML 抽取 SQL 语句。

    返回 [{"id": 语句 id, "tag": select/insert/..., "sql": 文本}]。
    解析失败 / 无语句块 → 抛 ValueError（调用方落为 error 来源，不静默通过）。
    """
    raw = str(xml_text or "").strip()
    if not raw:
        raise ValueError("文件为空")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise ValueError(f"MyBatis XML 解析失败：{e}") from e

    sql_fragments = _extract_sql_fragments(root)
    out: List[Dict[str, str]] = []
    candidates = [root] if _local(root.tag) in _MYBATIS_STATEMENT_TAGS else list(root)
    for node in candidates:
        tag = _local(node.tag)
        if tag not in _MYBATIS_STATEMENT_TAGS:
            continue
        sql = re.sub(r"\s+", " ", _render_node(node, sql_fragments)).strip()
        if not sql:
            continue
        out.append({
            "id": (node.attrib.get("id") or "").strip() or f"{tag}_{len(out) + 1}",
            "tag": tag,
            "sql": sql,
        })
    if not out:
        raise ValueError("MyBatis XML 中未找到 <select>/<insert>/<update>/<delete> 语句")
    return out


# ── 类型识别与单条判定 ──────────────────────────────────────────────────

def detect_kind(filename: Optional[str], content: str, explicit: Optional[str]) -> str:
    """source 类型：sql / mybatis。显式指定优先，其次看扩展名与内容。"""
    if explicit:
        k = str(explicit).strip().lower()
        if k in ("sql", "mybatis"):
            return k
    name = (filename or "").strip().lower()
    if name.endswith(".xml"):
        return "mybatis"
    if name.endswith(".sql"):
        return "sql"
    head = str(content or "").lstrip()[:400].lower()
    if head.startswith("<") and ("<mapper" in head or "<select" in head
                                 or "<insert" in head or "<update" in head
                                 or "<delete" in head):
        return "mybatis"
    return "sql"


def _trim_hits(hits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for h in hits or []:
        out.append({
            "code": h.get("code"),
            "name": h.get("name"),
            "action": h.get("action"),
            "severity": h.get("severity"),
            "description": h.get("description"),
            "suggestion": h.get("suggestion"),
            "matched_type": h.get("matched_type"),
        })
    return out


def analyze_statement(stmt: str, index: int, *, db_type: Optional[str] = None,
                      instance_id: Optional[int] = None) -> Dict[str, Any]:
    """单条语句：语法/类型检查 + 规则判定。"""
    issue = _syntax_issue(stmt)
    if issue:
        return {
            "statement_index": index,
            "sql_preview": _preview(stmt),
            "sql_type": rules.classify(stmt),
            "action": "error",
            "risk_level": "LOW",
            "hits": [],
            "error": issue,
        }
    analysis = rules.evaluate_sync(stmt, db_type=db_type, instance_id=instance_id)
    # 影子双跑：只记录差异，不影响判定（issue #12）
    try:
        from services import sql_shadow
        sql_shadow.record(stmt, analysis, db_type=db_type, source="sql_audit")
    except Exception:  # noqa: BLE001 - 影子路径绝不干扰主流程
        pass
    return {
        "statement_index": index,
        "sql_preview": _preview(stmt),
        "sql_type": analysis.get("sql_type"),
        "action": analysis.get("action"),
        "risk_level": analysis.get("risk_level"),
        "hits": _trim_hits(analysis.get("hits") or []),
        "error": None,
    }


def audit_source(source: str, text: str, kind: str, *, statement_ids: Optional[List[str]] = None,
                 db_type: Optional[str] = None, instance_id: Optional[int] = None,
                 remaining: Optional[int] = None) -> Dict[str, Any]:
    """审核单个来源（内联 SQL / .sql 文件 / MyBatis XML）。

    remaining 是允许再产出的最大语句数；超出时抛 ValueError（由端点转 400）。
    """
    items: List[Dict[str, Any]] = []
    source_err: Optional[str] = None
    kind = kind if kind in ("sql", "mybatis") else "sql"

    if kind == "mybatis":
        try:
            fragments = extract_mybatis_statements(text)
        except ValueError as e:
            source_err = str(e)
            items.append({
                "source": source,
                "statement_id": None,
                "statement_index": 0,
                "sql_preview": _preview(text),
                "sql_type": "OTHER",
                "action": "error",
                "risk_level": "LOW",
                "hits": [],
                "error": source_err,
            })
            return {"source": source, "kind": kind, "statement_count": 0,
                    "error": source_err, "items": items}
        stmts = [f["sql"] for f in fragments]
        ids = [f["id"] for f in fragments]
    else:
        stmts, split_err = split_sql_script(text)
        ids = [None] * len(stmts)
        if statement_ids:
            for i in range(min(len(ids), len(statement_ids))):
                ids[i] = statement_ids[i]
        if split_err:
            source_err = split_err
            items.append({
                "source": source,
                "statement_id": None,
                "statement_index": 0,
                "sql_preview": _preview(text),
                "sql_type": "OTHER",
                "action": "error",
                "risk_level": "LOW",
                "hits": [],
                "error": split_err,
            })

    if not stmts and not source_err:
        msg = "文件为空或不包含可审核的 SQL 语句"
        items.append({
            "source": source,
            "statement_id": None,
            "statement_index": 0,
            "sql_preview": "",
            "sql_type": "OTHER",
            "action": "error",
            "risk_level": "LOW",
            "hits": [],
            "error": msg,
        })
        return {"source": source, "kind": kind, "statement_count": 0,
                "error": msg, "items": items}

    if remaining is not None and len(stmts) > remaining:
        raise ValueError(
            f"语句总数超过上限（当前来源「{source}」已超出，剩余额度 {remaining}）")

    for idx, stmt in enumerate(stmts, start=1):
        item = analyze_statement(stmt, idx, db_type=db_type, instance_id=instance_id)
        item["source"] = source
        item["kind"] = kind
        item["statement_id"] = ids[idx - 1] if idx - 1 < len(ids) else None
        items.append(item)

    return {"source": source, "kind": kind, "statement_count": len(stmts),
            "error": source_err, "items": items}


# ── 汇总 ────────────────────────────────────────────────────────────────

#: 汇总时的动作强度：error 与 block 都阻断门禁，error 排在前面便于文案提示
ACTION_ORDER = {"pass": 0, "warn": 1, "require_approval": 2, "block": 3, "error": 4}


def summarize(items: List[Dict[str, Any]], source_results: List[Dict[str, Any]]) -> Dict[str, Any]:
    counts = {"pass": 0, "warn": 0, "require_approval": 0, "block": 0, "error": 0}
    for it in items:
        act = it.get("action") or "pass"
        if act not in counts:
            act = "error"
            it["action"] = "error"
        counts[act] += 1
    overall = "pass"
    for it in items:
        if ACTION_ORDER.get(it.get("action"), 3) > ACTION_ORDER.get(overall, 0):
            overall = it.get("action")
    summary = {
        "sources": len(source_results),
        "statements": len(items),
        **counts,
        "errors": counts["error"],
    }
    return {"overall_action": overall, "summary": summary}


def format_summary_text(overall_action: str, summary: Dict[str, Any],
                        items: List[Dict[str, Any]]) -> str:
    """给人/CI 日志看的简单摘要文本（不含完整 SQL，仅截断预览）。"""
    lines = [
        f"SQL 审核结论：{str(overall_action).upper()}",
        (f"来源 {summary.get('sources', 0)} 个，语句 {summary.get('statements', 0)} 条："
         f"block {summary.get('block', 0)} / require_approval {summary.get('require_approval', 0)} / "
         f"warn {summary.get('warn', 0)} / pass {summary.get('pass', 0)} / "
         f"error {summary.get('error', 0)}"),
    ]
    for it in items:
        act = it.get("action")
        if act == "pass":
            continue
        loc = it.get("source") or "-"
        if it.get("statement_id"):
            loc += f"#{it['statement_id']}"
        loc += f"[{it.get('statement_index', 0)}]"
        head = f"[{str(act).upper()}] {loc} {it.get('sql_preview') or ''}".rstrip()
        lines.append(head)
        if it.get("error"):
            lines.append(f"  ! {it['error']}")
        for h in (it.get("hits") or [])[:3]:
            sug = f" 建议：{h['suggestion']}" if h.get("suggestion") else ""
            lines.append(
                f"  - {h.get('name')}（{h.get('severity')}，{h.get('action')}）{sug}")
    return "\n".join(lines)
