"""SQL 审核规则管理接口

权限模型：**读写分开**。

- 读（列表、试跑、规则库状态）：任何登录用户。开发者需要知道「为什么我这条被拦」，
  把规则藏起来只会让人反复试探到被锁。
- 写（增删改、启停、恢复默认）：仅管理员。规则决定全平台能不能执行某类 SQL，
  放开给所有人等于没有护栏。

两个容易做错的地方：

1. **试跑不落库**。`/test` 支持带一个 `draft` 草稿规则，在内存里合并后求值。
   调规则的过程本来就是「改一个值试试」，如果每次都要先保存，规则库会被试错
   过程污染，也没法把「改前」和「改后」的结果并排比较。
2. **内置规则禁删**。删掉护栏不留痕迹，禁用至少能在列表里看见「这条被关了」。
   要放宽就改 `action`，要恢复就调 `/reset`。
"""
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import get_current_user
from db.database import get_db
from models.sql_rule import SqlAuditRule
from models.user import User
from schemas.sql_rule import (
    SqlRuleAuditRequest, SqlRuleAuditResponse,
    SqlRuleCreate, SqlRuleUpdate, SqlRuleResponse, SqlRuleTestRequest,
)
from services import sql_rule_service as engine
from services.sql_rule_service import (
    ACTION_RANK, ACTIONS, SEVERITIES, STATEMENT_TYPES, RuleValidationError,
    compile_rule, evaluate_sync, invalidate_cache, reload_rules, snapshot_info,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/sql-rules", tags=["SQL审核规则"])

_SCOPE_TYPES = ("global", "db_type", "instance")


def _require_admin(user: User) -> None:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")


def _shadow():
    """影子解析模块惰性导入：sqlglot 缺失时模块本身仍可导入。"""
    from services import sql_shadow
    return sql_shadow


def _validate(body: Dict[str, Any], *, partial: bool = False) -> None:
    """字段校验。集中一处，避免 create 与 update 的规则悄悄跑偏。"""
    if body.get("match_type") is not None:
        if body["match_type"] not in ("regex", "keyword", "no_where", "any"):
            raise HTTPException(400, f"不支持的匹配方式：{body['match_type']}")
    if body.get("action") is not None and body["action"] not in ACTIONS:
        raise HTTPException(400, f"不支持的动作：{body['action']}，可选 {', '.join(ACTIONS)}")
    if body.get("severity") is not None and body["severity"].upper() not in SEVERITIES:
        raise HTTPException(400, f"不支持的严重度：{body['severity']}，可选 {', '.join(SEVERITIES)}")
    if body.get("scope_type") is not None and body["scope_type"] not in _SCOPE_TYPES:
        raise HTTPException(400, f"不支持的作用域：{body['scope_type']}")
    if body.get("applies_to_type"):
        for t in str(body["applies_to_type"]).split(","):
            if t.strip() and t.strip().upper() not in STATEMENT_TYPES:
                raise HTTPException(400, f"不支持的语句类型：{t.strip()}")
    if body.get("statement_type") and str(body["statement_type"]).upper() not in STATEMENT_TYPES:
        raise HTTPException(400, f"不支持的语句类型：{body['statement_type']}")
    if body.get("scope_type") not in (None, "global") and not (body.get("scope_value") or "").strip():
        raise HTTPException(400, "非全局作用域必须填写作用域取值（库类型或实例 ID）")
    if body.get("priority") is not None and not (0 <= int(body["priority"]) <= 9999):
        raise HTTPException(400, "优先级需在 0-9999 之间")
    if body.get("name") is not None and not str(body["name"]).strip():
        raise HTTPException(400, "规则名称不能为空")
    if not partial and not body.get("name"):
        raise HTTPException(400, "规则名称不能为空")


def _payload(body: Any) -> Dict[str, Any]:
    """归一化入库/试跑前的字段：大小写、逗号分隔串。"""
    data = body.model_dump(exclude_none=True)
    data["match_type"] = (data.get("match_type") or "regex").lower()
    data["action"] = (data.get("action") or "pass").lower()
    data["severity"] = (data.get("severity") or "LOW").upper()
    data["scope_type"] = (data.get("scope_type") or "global").lower()
    if data.get("applies_to_type"):
        data["applies_to_type"] = ",".join(
            x.strip().upper() for x in str(data["applies_to_type"]).split(",") if x.strip())
    if data.get("statement_type"):
        data["statement_type"] = str(data["statement_type"]).upper()
    return data


@router.get("", response_model=List[SqlRuleResponse])
async def list_rules(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """全部规则（含禁用）。按 priority 升序 —— 与评估顺序一致，列表即执行顺序。"""
    rows = (await db.execute(
        select(SqlAuditRule).order_by(SqlAuditRule.priority, SqlAuditRule.id)
    )).scalars().all()
    return rows


@router.get("/meta")
async def rules_meta(current_user: User = Depends(get_current_user)):
    """枚举值与规则库状态，供前端渲染下拉框和「规则来源」提示。"""
    return {
        "actions": list(ACTIONS),
        "severities": list(SEVERITIES),
        "statement_types": list(STATEMENT_TYPES),
        "scope_types": list(_SCOPE_TYPES),
        "match_types": ["regex", "keyword", "no_where", "any"],
        "action_rank": ACTION_RANK,
        "snapshot": snapshot_info(),
        "builtin_codes": [r["code"] for r in engine.BUILTIN_RULES],
        "shadow": _shadow().status(),
    }


@router.get("/shadow-stats")
async def shadow_stats(current_user: User = Depends(get_current_user)):
    """sqlglot 影子双跑统计（issue #12）：按语句类型 / 差异原因查看。

    只读内存统计；影子模式只记录差异，不改变任何放行/拒绝判定。
    """
    return _shadow().shadow_stats()


@router.post("/reload")
async def reload_now(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """强制重载规则快照（多副本部署时，其他副本可调这个接口立即同步）。"""
    _require_admin(current_user)
    snap = await reload_rules(db, force=True)
    return snapshot_info()


@router.post("/reset")
async def reset_builtin(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """把内置规则恢复成出厂口径（自定义规则不动）。

    这是「改坏了怎么回去」的唯一出口。没有它，一次误改就只能去翻代码里的默认值。
    """
    _require_admin(current_user)
    rows = (await db.execute(select(SqlAuditRule))).scalars().all()
    by_code = {r.code: r for r in rows if r.code}
    restored = 0
    for raw in engine.BUILTIN_RULES:
        row = by_code.get(raw["code"])
        if row is None:
            payload = {k: raw.get(k) for k in engine._SEED_FIELDS}
            payload["scope_type"] = payload.get("scope_type") or "global"
            payload["scope_value"] = payload.get("scope_value") or ""
            db.add(SqlAuditRule(is_builtin=1, enabled=1, code=raw["code"], **payload))
            restored += 1
            continue
        for k in engine._SEED_FIELDS:
            if k in raw and getattr(row, k, None) != raw[k]:
                setattr(row, k, raw[k])
        row.enabled = 1
        row.is_builtin = 1
        restored += 1
    await db.commit()
    invalidate_cache()
    await reload_rules(db, force=True)
    return {"success": True, "restored": restored}


@router.post("", response_model=SqlRuleResponse, status_code=status.HTTP_201_CREATED)
async def create_rule(
    body: SqlRuleCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_user)
    data = _payload(body)
    _validate(data)
    try:
        compile_rule(data)
    except RuleValidationError as e:
        raise HTTPException(400, str(e)) from e

    exists = (await db.execute(
        select(SqlAuditRule).where(SqlAuditRule.name == data["name"])
    )).scalar_one_or_none()
    if exists:
        raise HTTPException(400, "同名规则已存在")

    rule = SqlAuditRule(is_builtin=0, created_by=current_user.id, **data)
    db.add(rule)
    await db.commit()
    await db.refresh(rule)
    invalidate_cache()
    await reload_rules(db, force=True)
    return rule


@router.put("/{rule_id}", response_model=SqlRuleResponse)
async def update_rule(
    rule_id: int,
    body: SqlRuleUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_user)
    rule = (await db.execute(
        select(SqlAuditRule).where(SqlAuditRule.id == rule_id)
    )).scalar_one_or_none()
    if not rule:
        raise HTTPException(404, "规则不存在")

    data = _payload(body)
    _validate(data, partial=True)
    # 用「改完之后的完整规则」编译，而不是只编译改动字段：`match_type` 与
    # `pattern` 是耦合的，只改其中一个时看单字段无法判断是否可用。
    merged = {k: getattr(rule, k, None) for k in
              ("name", "match_type", "pattern", "applies_to_type", "action", "severity",
               "statement_type", "scope_type", "scope_value", "description",
               "suggestion", "priority")}
    merged.update(data)
    try:
        compile_rule(merged)
    except RuleValidationError as e:
        raise HTTPException(400, str(e)) from e

    if "name" in data and data["name"] != rule.name:
        dup = (await db.execute(
            select(SqlAuditRule).where(SqlAuditRule.name == data["name"],
                                       SqlAuditRule.id != rule_id)
        )).scalar_one_or_none()
        if dup:
            raise HTTPException(400, "同名规则已存在")

    for k, v in data.items():
        setattr(rule, k, v)
    await db.commit()
    await db.refresh(rule)
    invalidate_cache()
    await reload_rules(db, force=True)
    return rule


@router.delete("/{rule_id}")
async def delete_rule(
    rule_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _require_admin(current_user)
    rule = (await db.execute(
        select(SqlAuditRule).where(SqlAuditRule.id == rule_id)
    )).scalar_one_or_none()
    if not rule:
        raise HTTPException(404, "规则不存在")
    if int(rule.is_builtin or 0):
        raise HTTPException(
            400,
            "内置规则不允许删除。要放宽请把动作改为 pass 或直接禁用（列表里可见），"
            "要恢复默认请调用 /sql-rules/reset。"
        )
    await db.delete(rule)
    await db.commit()
    invalidate_cache()
    await reload_rules(db, force=True)
    return {"success": True}


@router.post("/test")
async def test_rule(
    body: SqlRuleTestRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """试跑：给一条 SQL，返回命中的规则链路与最终处置。

    不落库、不改缓存 —— 试跑必须是可以随便乱试的。
    """
    if not body.sql.strip():
        raise HTTPException(400, "SQL 不能为空")

    db_type = body.db_type
    if body.instance_id and not db_type:
        from models.instance import DbInstance
        inst = (await db.execute(
            select(DbInstance).where(DbInstance.id == body.instance_id)
        )).scalar_one_or_none()
        db_type = getattr(inst, "db_type", None)

    rules = engine.current_rules()
    fallback = snapshot_info()["fallback_used"]

    if body.draft is not None:
        data = _payload(body.draft)
        _validate(data)
        data.setdefault("code", "__draft__")
        data.setdefault("scope_type", "global")
        data.setdefault("scope_value", "")
        data.setdefault("applies_to_type", "")
        data["code"] = "__draft__"
        try:
            draft = compile_rule(data)
        except RuleValidationError as e:
            raise HTTPException(400, str(e)) from e
        rules = [r for r in rules if r.code != draft.code] + [draft]
        rules.sort(key=lambda r: r.priority)

    analysis = evaluate_sync(body.sql, db_type=db_type, instance_id=body.instance_id,
                             rules=rules, fallback_used=fallback)
    # sqlglot 影子双跑：只记账不改变判定（issue #12）
    try:
        _shadow().record(body.sql, analysis, db_type=db_type, source="sql_rule_test")
    except Exception:  # noqa: BLE001 - 影子异常不影响试跑结果
        pass
    for h in analysis["hits"]:
        h["is_draft"] = h.get("code") == "__draft__"
    return analysis

@router.post("/audit", response_model=SqlRuleAuditResponse)
async def audit_sql_batch(
    body: SqlRuleAuditRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """CI 只读批量 SQL 审核（issue #13）。

    - 只做规则判定，不连接业务库、不执行 SQL、不落 SQL 原文
    - 支持内联 `sqls` 与文件 `files`（.sql 脚本按语句切分；MyBatis mapper XML
      抽取 select/insert/update/delete 动态片段后逐条审核）
    - 有界：文件大小/文件数/内联条数/语句总数超限直接 400
    - 只读 API Token 可调用（token_guard 已放行该只读 POST）；实例范围在
      这里再校验一次，避免超大请求体绕过守卫的 JSON 嗅探上限
    """
    import json

    from core.config import settings
    from services import sql_audit_scan as scan
    from services.audit_service import AuditService

    fmt = (body.format or "json").strip().lower()
    if fmt not in ("json", "summary"):
        raise HTTPException(400, "format 仅支持 json 或 summary")
    if not body.sqls and not body.files:
        raise HTTPException(400, "请至少提供一条 SQL（sqls）或一个文件（files）")
    if len(body.sqls) > int(settings.SQL_AUDIT_MAX_INLINE):
        raise HTTPException(
            400, f"内联 SQL 条数 {len(body.sqls)} 超过上限 {settings.SQL_AUDIT_MAX_INLINE}")
    if len(body.files) > int(settings.SQL_AUDIT_MAX_FILES):
        raise HTTPException(
            400, f"文件数 {len(body.files)} 超过上限 {settings.SQL_AUDIT_MAX_FILES}")

    total_bytes = 0
    for i, f in enumerate(body.files):
        name = f.filename or f"file[{i}]"
        size = len((f.content or "").encode("utf-8"))
        if size > int(settings.SQL_AUDIT_MAX_FILE_BYTES):
            raise HTTPException(
                400,
                f"文件「{name}」大小 {size} 字节超过上限 {settings.SQL_AUDIT_MAX_FILE_BYTES}")
        total_bytes += size
    for raw in body.sqls:
        total_bytes += len((raw or "").encode("utf-8"))
    if total_bytes > int(settings.SQL_AUDIT_MAX_TOTAL_BYTES):
        raise HTTPException(
            400,
            f"请求内容总大小 {total_bytes} 字节超过上限 {settings.SQL_AUDIT_MAX_TOTAL_BYTES}")

    # Token 实例范围：守卫只嗅探 <=256KB 的 JSON，这里对完整 body 再校验
    token_ctx = (db.info or {}).get("token_ctx") or {}
    allowed = (token_ctx.get("scopes") or {}).get("instance_ids")
    if allowed and body.instance_id is not None:
        if int(body.instance_id) not in {int(x) for x in allowed}:
            raise HTTPException(
                403, f"该 API Token 未被授权访问实例 #{body.instance_id}")

    db_type = body.db_type
    if body.instance_id is not None and not db_type:
        from models.instance import DbInstance
        inst = (await db.execute(
            select(DbInstance).where(DbInstance.id == body.instance_id)
        )).scalar_one_or_none()
        if inst is None:
            raise HTTPException(404, f"实例 #{body.instance_id} 不存在")
        db_type = getattr(inst, "db_type", None)

    # 与主链路一致：先按 TTL 重载规则快照，避免 CI 用到过期口径
    try:
        await reload_rules(db)
    except Exception as e:  # pragma: no cover - reload 内部已吞异常
        logger.debug("审核前规则重载异常（忽略）: %s", e)

    max_stmts = int(settings.SQL_AUDIT_MAX_STATEMENTS)
    items = []
    source_meta = []
    try:
        for i, raw in enumerate(body.sqls):
            res = scan.audit_source(
                f"inline[{i}]", raw or "", "sql",
                db_type=db_type, instance_id=body.instance_id,
                remaining=max_stmts - len(items))
            items.extend(res["items"])
            source_meta.append({
                "source": res["source"], "kind": res["kind"],
                "statements": res["statement_count"], "error": res["error"],
            })
        for i, f in enumerate(body.files):
            name = f.filename or f"file[{i}]"
            kind = scan.detect_kind(f.filename, f.content, f.kind)
            res = scan.audit_source(
                name, f.content, kind,
                db_type=db_type, instance_id=body.instance_id,
                remaining=max_stmts - len(items))
            items.extend(res["items"])
            source_meta.append({
                "source": res["source"], "kind": res["kind"],
                "statements": res["statement_count"], "error": res["error"],
            })
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    agg = scan.summarize(items, source_meta)
    overall = agg["overall_action"]
    summary = agg["summary"]
    summary_text = scan.format_summary_text(overall, summary, items)

    # 审计留痕：谁 / 哪些文件 / 结论；不落 SQL 原文（只留截断预览）
    detail = {
        "source": "ci_audit",
        "format": fmt,
        "db_type": db_type,
        "instance_id": body.instance_id,
        "inline_count": len(body.sqls),
        "files": [(f.filename or f"file[{i}]")[:120]
                  for i, f in enumerate(body.files)][:50],
        "overall_action": overall,
        "summary": summary,
        "rule_fallback_used": bool(snapshot_info().get("fallback_used")),
    }
    detail_text = json.dumps(detail, ensure_ascii=False)[:2000]
    try:
        await AuditService.log_action(
            db=db,
            user_id=current_user.id,
            username=current_user.username,
            action_type="sql_audit",
            status="success",
            client_ip=(request.client.host if request.client else None),
            detail=detail_text,
        )
        await db.commit()
    except Exception as e:  # noqa: BLE001 - 审计写入失败只记日志，不阻断审核结果返回
        await db.rollback()
        logger.warning("SQL 批量审核审计写入失败: %s", e)

    resp = {
        "format": fmt,
        "overall_action": overall,
        "summary": summary,
        "summary_text": summary_text,
        "sources": source_meta,
        "items": items,
    }
    if fmt == "summary":
        # 摘要模式只给结论与统计，减少 CI 日志噪音
        resp["sources"] = []
        resp["items"] = []
    return resp
