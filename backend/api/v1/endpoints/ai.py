"""
AI 辅助 API

两类能力：
1. 原有：NL2SQL（/ai/chat）、SQL 优化（/ai/optimize）、Provider 连通性测试
2. P2 新增：Provider 抽象层自检、会话持久化、RAG 知识增强

说明
----
原 /ai/chat 保持向后兼容（不传 conversation_id 时行为与旧版完全一致）；
传了 conversation_id 则把问答落库并把历史摘要注入上下文，实现跨设备续聊。
"""
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from api.v1.endpoints.instances import get_db, get_current_user
from core.security import get_current_admin
from models.user import User
from services.ai_conversation_service import AIConversationService
from services.ai_service import AIService
from services.instance_service import InstanceService
from services.llm_provider import LLMConfig, LLMError, LLMProvider
from services.rag_service import RAGService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ai", tags=["AI"])


# ══════════════════════════════════════════════════════════════════
# NL2SQL 对话
# ══════════════════════════════════════════════════════════════════
@router.post("/chat")
async def ai_chat(
    body: Dict[str, Any],
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    AI 多轮对话生成 SQL
    body:
      - message: 用户消息
      - history: 历史消息列表 [{"role":"user","content":"..."}, ...]
      - instance_id: 目标实例 ID（可选，用于获取表结构）
      - database: 目标数据库（可选）
      - schema_info: 手动提供的 schema 信息（可选）
      - config: AI 配置（provider/model/api_key/base_url）
      - conversation_id: 可选，传入则落库并复用历史
      - use_rag: 可选，是否注入知识库上下文（默认 true）
    """
    message = body.get("message", "").strip()
    if not message:
        raise HTTPException(status_code=400, detail="消息不能为空")

    conversation_id = body.get("conversation_id")
    history = body.get("history", []) or []
    config = body.get("config", {"provider": "ollama"})
    schema_info = body.get("schema_info", "")
    db_type = body.get("db_type", "MySQL")
    instance_id = body.get("instance_id")
    database = body.get("database")

    # 会话历史优先（跨设备续聊）
    if conversation_id:
        conv = await AIConversationService.get_conversation(
            db, int(conversation_id), current_user.id, current_user.role == "admin"
        )
        if not conv:
            raise HTTPException(status_code=404, detail="会话不存在或无权访问")
        history = await AIConversationService.build_context(db, int(conversation_id))
        instance_id = instance_id or conv.instance_id

    if instance_id and database and not schema_info:
        try:
            schema_info = await _fetch_schema_info(db, instance_id, database)
        except Exception:
            schema_info = f"数据库：{database}（无法获取表结构）"

    if not schema_info:
        schema_info = "未提供数据库结构信息，请根据用户描述生成通用 SQL。"

    # RAG：把知识库中相关的运维/语法资料一并注入
    if body.get("use_rag", True):
        try:
            rag_ctx = await RAGService.context_for(db, message, db_type=(db_type or "").lower(), top_k=3)
            if rag_ctx:
                schema_info = f"{schema_info}\n\n【知识库参考】\n{rag_ctx}"
        except Exception as e:  # noqa: BLE001
            logger.warning(f"RAG 注入失败（不影响回答）: {e}")

    try:
        response = await AIService.chat(
            user_message=message,
            history=history,
            schema_info=schema_info,
            db_type=db_type,
            config=config,
        )
    except Exception as e:
        err_msg = str(e)
        if "api_key" in err_msg.lower() or "authorization" in err_msg.lower() or "bearer" in err_msg.lower():
            err_msg = "认证失败，请检查 API Key 配置"
        raise HTTPException(status_code=500, detail=f"AI 服务调用失败: {err_msg}")

    if conversation_id:
        try:
            await AIConversationService.append_message(db, int(conversation_id), "user", message)
            await AIConversationService.append_message(
                db, int(conversation_id), "assistant", response, model=config.get("model")
            )
            await AIConversationService.compress_if_needed(db, int(conversation_id))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"会话落库失败（不影响回答）: {e}")

    return {"response": response, "role": "assistant", "conversation_id": conversation_id}


@router.post("/optimize")
async def ai_optimize_sql(
    body: Dict[str, Any],
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """AI SQL 优化建议（基于 EXPLAIN 结果）"""
    sql = body.get("sql", "").strip()
    explain_result = body.get("explain_result", "")
    db_type = body.get("db_type", "MySQL")
    config = body.get("config", {"provider": "ollama"})

    if not sql:
        raise HTTPException(status_code=400, detail="SQL 不能为空")

    try:
        response = await AIService.optimize_sql(
            sql=sql, explain_result=explain_result, db_type=db_type, config=config,
        )
        return {"response": response}
    except Exception as e:
        err_msg = str(e)
        if "api_key" in err_msg.lower() or "authorization" in err_msg.lower() or "bearer" in err_msg.lower():
            err_msg = "认证失败，请检查 API Key 配置"
        raise HTTPException(status_code=500, detail=f"AI 优化服务调用失败: {err_msg}")


@router.post("/test-connection")
async def test_ai_connection(
    body: Dict[str, Any],
    current_user: User = Depends(get_current_user),
):
    """测试 AI 服务连接（旧接口，保留兼容）"""
    return await AIService.test_connection(body)


@router.get("/ollama/models")
async def list_ollama_models(
    base_url: str = "http://localhost:11434",
    current_user: User = Depends(get_current_user),
):
    """列出 Ollama 可用模型列表"""
    return {"models": await AIService.list_ollama_models(base_url)}


# ══════════════════════════════════════════════════════════════════
# Provider 抽象层
# ══════════════════════════════════════════════════════════════════
@router.get("/health")
async def ai_health(current_user: User = Depends(get_current_user)):
    """AI Provider 与 Embedding 模型自检"""
    return await LLMProvider.health()


@router.post("/probe")
async def ai_probe(body: Dict[str, Any], current_user: User = Depends(get_current_admin)):
    """用一条极短提示验证指定配置是否可用（前端「测试连接」用，仅管理员）"""
    from services.llm_provider import _validate_url

    cfg = LLMConfig.from_dict(body.get("config") or {})
    # P0 修复：先做地址校验并直接返回结果，避免底层降级重试掩盖 SSRF 拒绝
    try:
        _validate_url(cfg.base_url)
    except LLMError as e:
        return {"ok": False, "message": str(e)[:300]}
    try:
        res = await LLMProvider.chat(
            messages=[{"role": "user", "content": "只回复两个字：可用"}],
            config=cfg,
        )
        return {"ok": True, "content": (res.content or "")[:100],
                "provider": res.provider, "model": res.model,
                "latency_ms": res.latency_ms, "degraded": res.degraded}
    except LLMError as e:
        return {"ok": False, "message": str(e)[:300]}


# ══════════════════════════════════════════════════════════════════
# 会话持久化
# ══════════════════════════════════════════════════════════════════
@router.get("/conversations")
async def list_conversations(
    scene: Optional[str] = Query(None, description="sql / diagnose"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = await AIConversationService.list_conversations(
        db, current_user.id, current_user.role == "admin", scene=scene,
        page=page, page_size=page_size,
    )
    return {
        "total": data["total"], "page": page, "page_size": page_size,
        "items": [{
            "id": c.id, "title": c.title, "scene": c.scene,
            "instance_id": c.instance_id, "message_count": c.message_count,
            "pinned": c.pinned,
            "updated_at": c.updated_at.strftime("%Y-%m-%d %H:%M") if c.updated_at else None,
        } for c in data["items"]],
    }


@router.post("/conversations")
async def create_conversation(
    body: Dict[str, Any],
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conv = await AIConversationService.create_conversation(
        db, current_user.id,
        title=body.get("title") or "新会话",
        scene=body.get("scene") or "sql",
        instance_id=body.get("instance_id"),
    )
    return {"id": conv.id, "title": conv.title, "scene": conv.scene}


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conv = await AIConversationService.get_conversation(
        db, conversation_id, current_user.id, current_user.role == "admin"
    )
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")
    rows = await AIConversationService.list_messages(db, conversation_id, limit=300, include_tools=False)
    return {
        "id": conv.id, "title": conv.title, "scene": conv.scene,
        "instance_id": conv.instance_id, "summary": conv.summary,
        "messages": [{
            "id": m.id, "role": m.role, "content": m.content,
            "model": m.model, "latency_ms": m.latency_ms,
            "created_at": m.created_at.strftime("%Y-%m-%d %H:%M:%S") if m.created_at else None,
        } for m in rows],
    }


@router.put("/conversations/{conversation_id}")
async def rename_conversation(
    conversation_id: int,
    body: Dict[str, Any],
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conv = await AIConversationService.rename(
        db, conversation_id, current_user.id, body.get("title") or "",
        current_user.role == "admin",
    )
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"id": conv.id, "title": conv.title}


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(
    conversation_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    ok = await AIConversationService.delete_conversation(
        db, conversation_id, current_user.id, current_user.role == "admin"
    )
    if not ok:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"deleted": True}


# ══════════════════════════════════════════════════════════════════
# RAG 知识增强
# ══════════════════════════════════════════════════════════════════
@router.get("/rag/status")
async def rag_status(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await RAGService.status(db)


@router.post("/rag/reindex")
async def rag_reindex(
    body: Optional[Dict[str, Any]] = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """构建/重建知识库向量索引（仅 admin；全量重建约 1-3 分钟）"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可重建索引")
    body = body or {}
    force = bool(body.get("force", False))
    limit = int(body.get("limit") or 200)
    try:
        result = await RAGService.index_articles(db, force=force, limit=limit)
        await db.commit()
        return result
    except Exception as e:  # noqa: BLE001
        logger.error(f"RAG 重建失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"索引构建失败: {str(e)[:300]}")


@router.get("/rag/search")
async def rag_search(
    q: str = Query(..., min_length=1),
    db_type: Optional[str] = Query(None),
    top_k: int = Query(5, ge=1, le=10),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    hits = await RAGService.search(db, q, top_k=top_k, db_type=db_type)
    if not hits:
        status = await RAGService.status(db)
        return {"query": q, "hits": [], "hint": "无命中；若 indexed_articles=0 请先重建索引", "status": status}
    return {"query": q, "hits": hits}


# ══════════════════════════════════════════════════════════════════
# 辅助
# ══════════════════════════════════════════════════════════════════
async def _fetch_schema_info(db: AsyncSession, instance_id: int, database: str) -> str:
    """从实例中获取数据库表结构，拼接为 prompt 上下文"""
    from services.db_executor import MySQLExecutor, PostgreSQLExecutor
    import re

    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        return ""

    db_type = instance.db_type.lower()
    schema_lines = [f"数据库：{database}（{instance.db_type}）", ""]

    if not re.match(r'^[a-zA-Z0-9_]+$', database):
        return f"数据库：{database}（数据库名包含非法字符，跳过 schema 获取）"

    try:
        if db_type in ("mysql", "tidb", "oceanbase", "mariadb", "doris", "starrocks"):
            executor = MySQLExecutor(
                host=instance.host, port=instance.port, username=instance.username,
                password=instance.password, database=database,
            )
            tables_result = await executor.execute("SHOW TABLES")
            tables = [row[0] for row in (tables_result.get("rows") or [])]
            for table in tables[:20]:
                if not re.match(r'^[a-zA-Z0-9_]+$', str(table)):
                    continue
                col_result = await executor.execute(f"DESCRIBE `{table}`")
                cols = col_result.get("rows") or []
                col_defs = ", ".join(
                    f"{c[0]} {c[1]}" + (" PK" if c[3] == "PRI" else "") for c in cols[:15]
                )
                schema_lines.append(f"表 {table}({col_defs})")

        elif db_type in ("postgresql", "greenplum"):
            executor = PostgreSQLExecutor(
                host=instance.host, port=instance.port, username=instance.username,
                password=instance.password, database=database,
            )
            tables_result = await executor.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema='public' ORDER BY table_name LIMIT 20"
            )
            tables = [row[0] for row in (tables_result.get("rows") or [])]
            for table in tables:
                if not re.match(r'^[a-zA-Z0-9_]+$', str(table)):
                    continue
                col_result = await executor.execute(
                    f"SELECT column_name, data_type FROM information_schema.columns "
                    f"WHERE table_schema='public' AND table_name='{table}' "
                    f"ORDER BY ordinal_position LIMIT 15"
                )
                cols = col_result.get("rows") or []
                col_defs = ", ".join(f"{c[0]} {c[1]}" for c in cols)
                schema_lines.append(f"表 {table}({col_defs})")
    except Exception as e:
        schema_lines.append(f"（获取表结构失败: {e}）")

    return "\n".join(schema_lines)
