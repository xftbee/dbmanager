"""
AI 会话持久化服务

职责
----
- 会话/消息 CRUD（严格按 created_by 做归属校验，防 IDOR）
- 上下文构建：近期消息 + 历史摘要（超长会话自动压缩，避免撑爆上下文窗口）
- 与 LLM 解耦：本模块只负责存取，不直接调用模型以外的逻辑

自动压缩策略
------------
消息数 ≥ AUTO_COMPRESS_AT(60) 时，把「除最近 20 条之外」的历史蒸馏成一段摘要
写入 ai_conversations.summary，之后 build_context 用「摘要 + 最近 N 条」组装。
压缩失败不影响主流程（退化为只取最近 N 条）。
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from sqlalchemy import select, func, delete
from sqlalchemy.ext.asyncio import AsyncSession

from models.ai import AIConversation, AIMessage
from services.llm_provider import LLMConfig, LLMProvider

logger = logging.getLogger(__name__)

AUTO_COMPRESS_AT = 60
RECENT_KEEP = 20
DEFAULT_CONTEXT_MESSAGES = 12


class AIConversationService:

    # ── 会话 ──────────────────────────────────────────────────────
    @staticmethod
    async def create_conversation(
        db: AsyncSession,
        user_id: int,
        title: str = "新会话",
        scene: str = "sql",
        instance_id: Optional[int] = None,
    ) -> AIConversation:
        conv = AIConversation(
            title=(title or "新会话")[:200],
            scene=scene or "sql",
            instance_id=instance_id,
            created_by=user_id,
            message_count=0,
        )
        db.add(conv)
        await db.flush()
        return conv

    @staticmethod
    async def get_conversation(
        db: AsyncSession, conversation_id: int, user_id: Optional[int] = None, is_admin: bool = False
    ) -> Optional[AIConversation]:
        conv = await db.get(AIConversation, conversation_id)
        if not conv:
            return None
        if not is_admin and user_id is not None and conv.created_by != user_id:
            return None
        return conv

    @staticmethod
    async def list_conversations(
        db: AsyncSession,
        user_id: int,
        is_admin: bool = False,
        scene: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        cond = []
        if not is_admin:
            cond.append(AIConversation.created_by == user_id)
        if scene:
            cond.append(AIConversation.scene == scene)

        total_q = select(func.count()).select_from(AIConversation)
        q = select(AIConversation)
        for c in cond:
            total_q = total_q.where(c)
            q = q.where(c)
        total = (await db.execute(total_q)).scalar() or 0
        rows = (
            await db.execute(
                q.order_by(AIConversation.pinned.desc(), AIConversation.updated_at.desc())
                .offset(max(0, (page - 1) * page_size))
                .limit(page_size)
            )
        ).scalars().all()
        return {"total": total, "page": page, "page_size": page_size, "items": rows}

    @staticmethod
    async def delete_conversation(db: AsyncSession, conversation_id: int, user_id: int, is_admin: bool = False) -> bool:
        conv = await AIConversationService.get_conversation(db, conversation_id, user_id, is_admin)
        if not conv:
            return False
        await db.execute(delete(AIMessage).where(AIMessage.conversation_id == conversation_id))
        await db.delete(conv)
        return True

    @staticmethod
    async def rename(db: AsyncSession, conversation_id: int, user_id: int, title: str, is_admin: bool = False) -> Optional[AIConversation]:
        conv = await AIConversationService.get_conversation(db, conversation_id, user_id, is_admin)
        if not conv:
            return None
        conv.title = (title or conv.title)[:200]
        return conv

    # ── 消息 ──────────────────────────────────────────────────────
    @staticmethod
    async def append_message(
        db: AsyncSession,
        conversation_id: int,
        role: str,
        content: str = "",
        tool_calls: Optional[List[Dict[str, Any]]] = None,
        tool_name: Optional[str] = None,
        tool_args: Optional[Dict[str, Any]] = None,
        tool_result: Optional[Any] = None,
        model: Optional[str] = None,
        latency_ms: int = 0,
        tokens: int = 0,
        error: Optional[str] = None,
    ) -> AIMessage:
        msg = AIMessage(
            conversation_id=conversation_id,
            role=role,
            content=content or "",
            tool_calls=json.dumps(tool_calls, ensure_ascii=False) if tool_calls else None,
            tool_name=tool_name,
            tool_args=json.dumps(tool_args, ensure_ascii=False) if tool_args else None,
            tool_result=(
                tool_result if isinstance(tool_result, str) else json.dumps(tool_result, ensure_ascii=False)
            ) if tool_result is not None else None,
            model=model,
            latency_ms=latency_ms,
            tokens=tokens,
            error=(error or "")[:500] or None,
        )
        db.add(msg)
        conv = await db.get(AIConversation, conversation_id)
        if conv:
            conv.message_count = (conv.message_count or 0) + 1
            if role == "user" and (conv.title in (None, "", "新会话")):
                conv.title = (content or "新会话").strip().replace("\n", " ")[:60] or "新会话"
        await db.flush()
        return msg

    @staticmethod
    async def list_messages(
        db: AsyncSession, conversation_id: int, limit: int = 200, include_tools: bool = True
    ) -> List[AIMessage]:
        q = select(AIMessage).where(AIMessage.conversation_id == conversation_id)
        if not include_tools:
            q = q.where(AIMessage.role != "tool")
        rows = (await db.execute(q.order_by(AIMessage.id.desc()).limit(limit))).scalars().all()
        return list(reversed(rows))

    # ── 上下文构建 ────────────────────────────────────────────────
    @staticmethod
    async def build_context(
        db: AsyncSession,
        conversation_id: int,
        limit: int = DEFAULT_CONTEXT_MESSAGES,
    ) -> List[Dict[str, Any]]:
        """返回可直接喂给 LLM 的 messages（不含 system）"""
        conv = await db.get(AIConversation, conversation_id)
        rows = await AIConversationService.list_messages(db, conversation_id, limit=limit + 20)
        # 只取最近 limit 条对话型消息（tool 轨迹不回流，避免上下文膨胀）
        dialog = [m for m in rows if m.role in ("user", "assistant") and (m.content or "").strip()]
        dialog = dialog[-limit:]

        messages: List[Dict[str, Any]] = []
        if conv and (conv.summary or "").strip():
            messages.append({
                "role": "system",
                "content": f"以下是本会话更早内容的摘要，请作为背景参考：\n{conv.summary}",
            })
        for m in dialog:
            messages.append({"role": m.role, "content": m.content})
        return messages

    @staticmethod
    async def compress_if_needed(db: AsyncSession, conversation_id: int) -> bool:
        """
        超长会话压缩：把历史蒸馏为摘要。返回是否执行了压缩。
        失败只记日志，不抛出（不影响用户当前请求）。
        """
        conv = await db.get(AIConversation, conversation_id)
        if not conv or (conv.message_count or 0) < AUTO_COMPRESS_AT:
            return False
        rows = await AIConversationService.list_messages(db, conversation_id, limit=200, include_tools=False)
        if len(rows) <= RECENT_KEEP:
            return False
        old = [m for m in rows[:-RECENT_KEEP] if m.role in ("user", "assistant") and m.content]
        if not old:
            return False
        transcript = "\n".join(f"{'用户' if m.role == 'user' else '助手'}：{m.content[:400]}" for m in old)[-6000:]
        try:
            res = await LLMProvider.chat(
                messages=[
                    {"role": "system", "content": "你是会议记录员。把以下对话压缩为不超过 300 字的中文摘要，保留关键问题、结论与未解决事项，不要编造。"},
                    {"role": "user", "content": transcript},
                ],
                config=LLMConfig.from_settings(),
            )
            summary = (res.content or "").strip()
            if summary:
                conv.summary = summary[:2000]
                logger.info(f"会话 {conversation_id} 已压缩，摘要 {len(summary)} 字")
                return True
        except Exception as e:  # noqa: BLE001
            logger.warning(f"会话压缩失败（不影响主流程）: {e}")
        return False
