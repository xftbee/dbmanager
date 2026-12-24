"""审核证据快照（CHG-2026-12-18-01 4.3）

把「建单这一刻为什么判成这样」固化到工单上：

- `ruleset_digest` 是对**本次评估生效的整张规则集**的摘要（不是只哈希命中规则），
  规则增/删/改动作/改等级/改正则/改作用域都会让它变化；评审据此能回答
  「当时用的是哪套规则」，而不必把整张规则表存进工单。
- `hits` 只保留前 `REVIEW_SNAPSHOT_MAX_HITS` 条，超出记 `hits_truncated=true`
  并保留 `hit_total`；**截断不改变** `risk_level` / `action` —— 这两个值来自
  完整评估结果，不能因为快照省空间就变温和。
- 单字段截断到 500 字符，且**不存 SQL 原文**（原文已在 `sql_content`），
  避免一份快照把工单表撑大。
- 老工单 `review_snapshot` 为 NULL = 无留痕，**不补造**（当年用的哪套规则已
  无法还原，补出来的快照比没有更危险）。
"""

import hashlib
import json
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from core.config import settings

SNAPSHOT_VERSION = 1
FIELD_MAX_LEN = 500


def _clip(value: Any, limit: int = FIELD_MAX_LEN) -> Optional[str]:
    if value is None:
        return None
    text = str(value)
    return text[:limit]


def build_ruleset_digest(rules: Iterable[Any]) -> str:
    """对生效规则集求确定性摘要（与规则顺序无关）。

    每条规则取影响判定结果/可解释性的字段：code、severity、action、
    statement_type、scope（type+value）、applies_to_type、match_type、
    正则/关键词模式、priority。排序后序列化再 sha256。
    """
    rows: List[List[Any]] = []
    for r in rules:
        regex = getattr(r, "regex", None)
        rows.append([
            str(getattr(r, "code", "") or ""),
            str(getattr(r, "severity", "") or ""),
            str(getattr(r, "action", "") or ""),
            str(getattr(r, "statement_type", "") or ""),
            str(getattr(r, "scope_type", "") or "global"),
            str(getattr(r, "scope_value", "") or ""),
            str(getattr(r, "applies_to_type", "") or ""),
            str(getattr(r, "match_type", "") or ""),
            str(getattr(regex, "pattern", "") or ""),
            int(getattr(r, "priority", 0) or 0),
        ])
    rows.sort()
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_review_snapshot(
    analysis: Dict[str, Any],
    *,
    db_type: Optional[str] = None,
    instance_id: Optional[int] = None,
    max_hits: Optional[int] = None,
    evaluated_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """从规则评估结果构造快照。纯函数，不查库、不改 analysis。"""
    if max_hits is None:
        max_hits = int(getattr(settings, "REVIEW_SNAPSHOT_MAX_HITS", 200))
    max_hits = max(0, int(max_hits))

    raw_hits = list(analysis.get("hits") or [])
    hit_total = len(raw_hits)
    hits_truncated = hit_total > max_hits
    hits: List[Dict[str, Any]] = []
    for h in raw_hits[:max_hits]:
        hits.append({
            "rule_id": h.get("rule_id"),
            "code": _clip(h.get("code")),
            "name": _clip(h.get("name")),
            "action": _clip(h.get("action")),
            "severity": _clip(h.get("severity")),
            "statement_index": h.get("statement_index"),
            "matched_type": _clip(h.get("matched_type") or h.get("statement_type")),
            "scope_type": _clip(h.get("scope_type") or "global"),
            "description": _clip(h.get("description")),
            "suggestion": _clip(h.get("suggestion")),
        })

    when = evaluated_at or datetime.now()
    return {
        "version": SNAPSHOT_VERSION,
        "evaluated_at": when.isoformat(timespec="seconds"),
        "db_type": db_type,
        "instance_id": instance_id,
        "ruleset_digest": analysis.get("ruleset_digest"),
        "rules_count": analysis.get("rules_count"),
        "action": analysis.get("action"),
        "risk_level": analysis.get("risk_level"),
        "statement_count": analysis.get("statement_count"),
        "fallback_used": bool(analysis.get("fallback_used")),
        "hit_total": hit_total,
        "hits_truncated": hits_truncated,
        "hits": hits,
    }


def dumps_snapshot(snapshot: Dict[str, Any]) -> str:
    return json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))


def parse_snapshot(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    """把库里的 TEXT 解析回对象；NULL / 坏 JSON 一律 None（前端显示无留痕）。"""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except Exception:  # noqa: BLE001 - 坏数据不该让工单详情 500
        return None
    return data if isinstance(data, dict) else None
