"""
RAG 知识增强服务

把知识库 66+ 篇文章切块向量化（bge-m3），在 AI 对话与诊断前按语义召回，
解决「AI 不知道平台自有运维文档」的问题。

流程
----
    kb_articles → 分块（按标题/段落，600 字 + 80 字重叠）
                → LLMProvider.embed（bge-m3, 1024 维）
                → kb_embeddings（JSON 存向量）
    查询：embed(question) → 进程内余弦相似度（向量缓存 5 分钟） → top-k

为什么不用向量库
----------------
内置文档分块后约 350~500 条，1024 维暴力检索 <10ms，远小于一次 LLM 调用；
引入 Milvus/Qdrant 会破坏「全平台只有 1 个外部进程」的部署约束。
数据量上万条后再迁移 pgvector / Milvus，接口不变。
"""
from __future__ import annotations

import json
import logging
import math
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select, func, delete
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from models.knowledge import KbArticle, KbCategory, KbEmbedding, KbSection
from services.llm_provider import LLMError, LLMProvider

logger = logging.getLogger(__name__)

# 进程内向量缓存：(model, 版本号) -> (加载时间, vectors)
_CACHE: Dict[str, Any] = {"loaded_at": 0.0, "model": None, "items": []}
_CACHE_TTL = 300.0


def chunk_text(text: str, size: int = None, overlap: int = None) -> List[str]:
    """
    按 Markdown 标题与空行切块，再按长度窗口滑窗。
    先按语义边界切、再按长度兜底，避免把一条 SQL 或一个参数说明从中间截断。
    """
    size = size or settings.AI_RAG_CHUNK_SIZE
    overlap = overlap or settings.AI_RAG_CHUNK_OVERLAP
    if not text or not text.strip():
        return []

    # 1. 先按标题/空行切成自然段
    blocks = re.split(r"\n(?=#{1,6}\s)|\n{2,}", text)
    chunks: List[str] = []
    buf = ""
    for b in blocks:
        b = b.strip()
        if not b:
            continue
        if len(buf) + len(b) + 1 <= size:
            buf = f"{buf}\n{b}" if buf else b
            continue
        if buf:
            chunks.append(buf)
        # 超长段落按长度硬切
        while len(b) > size:
            chunks.append(b[:size])
            b = b[max(0, size - overlap):]
        buf = b
    if buf:
        chunks.append(buf)

    # 2. 相邻块补重叠，保证跨块语义连续
    if overlap > 0 and len(chunks) > 1:
        merged = [chunks[0]]
        for i in range(1, len(chunks)):
            prev_tail = chunks[i - 1][-overlap:]
            merged.append(prev_tail + "\n" + chunks[i])
        chunks = merged
    return [c.strip() for c in chunks if c.strip()]


def _cosine(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


class RAGService:

    # ── 索引构建 ──────────────────────────────────────────────────
    @staticmethod
    async def index_articles(
        db: AsyncSession,
        force: bool = False,
        limit: int = 200,
        only_db_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        构建/增量更新向量索引。
        force=True 时先清空再全量重建；否则只处理「尚无向量」的文章。
        """
        model = settings.AI_EMBED_MODEL
        if force:
            await db.execute(delete(KbEmbedding).where(KbEmbedding.model == model))
            await db.flush()
            _CACHE["loaded_at"] = 0.0

        # 已索引的文章 ID
        indexed_ids = set()
        if not force:
            rows = (
                await db.execute(
                    select(KbEmbedding.article_id).where(KbEmbedding.model == model).distinct()
                )
            ).scalars().all()
            indexed_ids = set(rows)

        q = select(KbArticle.id, KbArticle.title, KbArticle.content, KbArticle.category_id,
                   KbCategory.db_type).join(
            KbCategory, KbCategory.id == KbArticle.category_id, isouter=True
        )
        if only_db_type:
            q = q.where(KbCategory.db_type == only_db_type)
        articles = (await db.execute(q.limit(limit))).all()
        todo = [a for a in articles if a[0] not in indexed_ids]

        result = {
            "model": model,
            "total_articles": len(articles),
            "already_indexed": len(articles) - len(todo),
            "indexed_articles": 0,
            "chunks": 0,
            "errors": [],
        }
        if not todo:
            return result

        # 批量向量化：每批 16 条，控制显存与请求体大小
        pending: List[Tuple[Any, str, str]] = []   # (article_row, chunk, chunk_text)
        for art in todo:
            chunks = chunk_text(art[2] or "")
            for idx, ch in enumerate(chunks):
                pending.append((art, idx, ch))

        batch = 16
        for i in range(0, len(pending), batch):
            part = pending[i:i + batch]
            try:
                vectors = await LLMProvider.embed([p[2] for p in part], model=model)
            except (LLMError, Exception) as e:  # noqa: BLE001
                msg = str(e)[:200]
                logger.warning(f"向量化批次失败（{i}-{i + len(part)}）: {msg}")
                result["errors"].append(msg)
                if len(result["errors"]) >= 3:
                    break   # 失败 3 次即停止，避免死循环重试
                continue
            if len(vectors) != len(part):
                result["errors"].append("embedding 返回数量不匹配")
                continue
            for (art, idx, ch), vec in zip(part, vectors):
                if not vec:
                    continue
                db.add(KbEmbedding(
                    article_id=art[0],
                    category_id=art[3],
                    db_type=art[4],
                    chunk_index=idx,
                    title=(art[1] or "")[:200],
                    content=ch,
                    embedding=json.dumps(vec, separators=(",", ":")),
                    dim=len(vec),
                    model=model,
                ))
                result["chunks"] += 1
            await db.flush()

        result["indexed_articles"] = len({p[0][0] for p in pending}) if result["chunks"] else 0
        _CACHE["loaded_at"] = 0.0
        return result

    # ── 检索 ──────────────────────────────────────────────────────
    @staticmethod
    async def _load_vectors(db: AsyncSession) -> List[Dict[str, Any]]:
        model = settings.AI_EMBED_MODEL
        now = time.time()
        if (
            _CACHE["items"]
            and _CACHE["model"] == model
            and now - _CACHE["loaded_at"] < _CACHE_TTL
        ):
            return _CACHE["items"]
        rows = (
            await db.execute(
                select(
                    KbEmbedding.article_id, KbEmbedding.title, KbEmbedding.content,
                    KbEmbedding.embedding, KbEmbedding.db_type, KbEmbedding.chunk_index,
                ).where(KbEmbedding.model == model)
            )
        ).all()
        items = []
        for r in rows:
            try:
                vec = json.loads(r[3])
            except (ValueError, TypeError):
                continue
            items.append({
                "article_id": r[0],
                "title": r[1],
                "content": r[2],
                "vector": vec,
                "db_type": r[4],
                "chunk_index": r[5],
            })
        _CACHE.update({"items": items, "model": model, "loaded_at": now})
        return items

    @classmethod
    async def search(
        cls,
        db: AsyncSession,
        query: str,
        top_k: int = None,
        db_type: Optional[str] = None,
        min_score: float = 0.25,
    ) -> List[Dict[str, Any]]:
        """语义检索，返回 [{article_id, title, content, score, db_type}]"""
        top_k = top_k or settings.AI_RAG_TOP_K
        if not (query or "").strip():
            return []
        items = await cls._load_vectors(db)
        if not items:
            return []
        try:
            qvec = (await LLMProvider.embed([query[:2000]], model=settings.AI_EMBED_MODEL))[0]
        except Exception as e:  # noqa: BLE001
            logger.warning(f"RAG 查询向量化失败: {e}")
            return []

        scored: List[Tuple[float, Dict[str, Any]]] = []
        for it in items:
            if db_type and it["db_type"] and it["db_type"] != db_type:
                continue
            s = _cosine(qvec, it["vector"])
            # 轻量加权：问题里点名了数据库类型时，同类型文档加分（±0.04 足以改变排序）
            if db_type and it["db_type"] == db_type:
                s += 0.04
            if s >= min_score:
                scored.append((s, it))
        scored.sort(key=lambda x: x[0], reverse=True)
        # 同一篇文章只保留得分最高的分块，避免一篇长文占满 top-k
        best: Dict[int, Tuple[float, Dict[str, Any]]] = {}
        for s, it in scored:
            if it["article_id"] not in best:
                best[it["article_id"]] = (s, it)
        ranked = sorted(best.values(), key=lambda x: x[0], reverse=True)[:top_k]
        return [
            {
                "article_id": it["article_id"],
                "title": it["title"],
                "content": it["content"],
                "score": round(min(s, 1.0), 4),
                "db_type": it["db_type"],
                "chunk_index": it["chunk_index"],
            }
            for s, it in ranked
        ]

    @classmethod
    async def context_for(cls, db: AsyncSession, query: str, db_type: Optional[str] = None, top_k: int = None) -> str:
        """把检索结果拼成可直接注入提示词的文本块"""
        hits = await cls.search(db, query, top_k=top_k, db_type=db_type)
        if not hits:
            return ""
        parts = []
        for i, h in enumerate(hits, 1):
            parts.append(f"[{i}] 《{h['title']}》(相关度 {h['score']:.2f})\n{h['content'][:800]}")
        return "\n\n".join(parts)

    # ── 状态 ──────────────────────────────────────────────────────
    @staticmethod
    async def status(db: AsyncSession) -> Dict[str, Any]:
        model = settings.AI_EMBED_MODEL
        total_articles = (await db.execute(select(func.count()).select_from(KbArticle))).scalar() or 0
        indexed_articles = (
            await db.execute(
                select(func.count(func.distinct(KbEmbedding.article_id))).where(KbEmbedding.model == model)
            )
        ).scalar() or 0
        chunks = (
            await db.execute(select(func.count()).select_from(KbEmbedding).where(KbEmbedding.model == model))
        ).scalar() or 0
        dim = (
            await db.execute(select(KbEmbedding.dim).where(KbEmbedding.model == model).limit(1))
        ).scalar() or 0
        return {
            "model": model,
            "total_articles": total_articles,
            "indexed_articles": indexed_articles,
            "chunks": chunks,
            "dim": dim,
            "coverage": round(indexed_articles / total_articles, 3) if total_articles else 0.0,
            "ready": chunks > 0,
        }
