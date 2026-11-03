"""知识库 API 端点"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel, Field
from typing import Optional, List
from datetime import datetime
from db.database import get_db
from services.knowledge_service import (
    get_categories, get_sections_by_category, get_articles_by_section,
    get_article, increment_view_count, search_articles,
    create_article, update_article, delete_article,
)
from core.security import get_current_user
from models.user import User

# P0 修复：知识库读写一律需要登录（此前读接口可匿名访问）
router = APIRouter(
    prefix="/knowledge", tags=["知识库"],
    dependencies=[Depends(get_current_user)],
)


# ── Schemas ──────────────────────────────────────────────────────────────────
class CategoryOut(BaseModel):
    id: int
    db_type: str
    display_name: str
    icon: Optional[str] = None
    color: Optional[str] = None
    sort_order: int

    class Config:
        from_attributes = True


class SectionOut(BaseModel):
    id: int
    category_id: int
    title: str
    slug: str
    icon: Optional[str] = None
    sort_order: int

    class Config:
        from_attributes = True


class ArticleListOut(BaseModel):
    id: int
    section_id: int
    category_id: int
    title: str
    summary: Optional[str] = None
    tags: Optional[str] = None
    view_count: Optional[int] = 0
    sort_order: Optional[int] = 0
    is_builtin: Optional[bool] = True

    class Config:
        from_attributes = True


class ArticleDetailOut(BaseModel):
    id: int
    section_id: int
    category_id: int
    title: str
    content: str
    summary: Optional[str] = None
    tags: Optional[str] = None
    view_count: Optional[int] = 0
    sort_order: Optional[int] = 0
    is_builtin: Optional[bool] = True
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class ArticleCreate(BaseModel):
    category_id: int
    section_id: int
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(..., min_length=1)
    summary: Optional[str] = Field(None, max_length=500)
    tags: Optional[str] = Field(None, max_length=200)
    sort_order: int = 0


class ArticleUpdate(BaseModel):
    section_id: Optional[int] = None
    title: Optional[str] = Field(None, max_length=200)
    content: Optional[str] = None
    summary: Optional[str] = Field(None, max_length=500)
    tags: Optional[str] = Field(None, max_length=200)
    sort_order: Optional[int] = None


class SearchResult(BaseModel):
    id: int
    title: str
    summary: Optional[str] = None
    category_name: str
    section_title: str
    tags: Optional[str] = None


# ── 分类 ─────────────────────────────────────────────────────────────────────
@router.get("/categories", response_model=List[CategoryOut])
async def list_categories(db: AsyncSession = Depends(get_db)):
    cats = await get_categories(db)
    return cats


# ── 章节 ─────────────────────────────────────────────────────────────────────
@router.get("/categories/{category_id}/sections", response_model=List[SectionOut])
async def list_sections(category_id: int, db: AsyncSession = Depends(get_db)):
    secs = await get_sections_by_category(db, category_id)
    return secs


# ── 文章列表 ─────────────────────────────────────────────────────────────────
@router.get("/sections/{section_id}/articles", response_model=List[ArticleListOut])
async def list_articles(section_id: int, db: AsyncSession = Depends(get_db)):
    arts = await get_articles_by_section(db, section_id)
    return arts


# ── 文章详情 ─────────────────────────────────────────────────────────────────
@router.get("/articles/{article_id}", response_model=ArticleDetailOut)
async def article_detail(article_id: int, db: AsyncSession = Depends(get_db)):
    article = await increment_view_count(db, article_id)
    if not article:
        raise HTTPException(status_code=404, detail="文章不存在")
    return article


# ── 搜索 ─────────────────────────────────────────────────────────────────────
@router.get("/search", response_model=List[SearchResult])
async def search(
    q: str = Query(..., min_length=1, description="搜索关键词"),
    category_id: Optional[int] = Query(None, description="限定分类"),
    db: AsyncSession = Depends(get_db),
):
    from sqlalchemy import select
    from models.knowledge import KbCategory, KbSection

    arts = await search_articles(db, q, category_id)
    results = []
    for art in arts:
        cat_name = ""
        sec_title = ""
        if art.category_id:
            cat = await db.execute(select(KbCategory).where(KbCategory.id == art.category_id))
            cat_obj = cat.scalar_one_or_none()
            cat_name = cat_obj.display_name if cat_obj else ""
        if art.section_id:
            sec = await db.execute(select(KbSection).where(KbSection.id == art.section_id))
            sec_obj = sec.scalar_one_or_none()
            sec_title = sec_obj.title if sec_obj else ""
        results.append(SearchResult(
            id=art.id,
            title=art.title,
            summary=art.summary,
            category_name=cat_name,
            section_title=sec_title,
            tags=art.tags,
        ))
    return results


# ── 创建文章（管理员）─────────────────────────────────────────────────────────
@router.post("/articles", response_model=ArticleDetailOut)
async def create(
    data: ArticleCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可创建文章")
    article = await create_article(db, data.model_dump(), current_user.id)
    return article


# ── 更新文章（管理员）─────────────────────────────────────────────────────────
@router.put("/articles/{article_id}", response_model=ArticleDetailOut)
async def update(
    article_id: int,
    data: ArticleUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可编辑文章")
    article = await update_article(db, article_id, data.model_dump(exclude_unset=True))
    if not article:
        raise HTTPException(status_code=404, detail="文章不存在或为内置文档")
    return article


# ── 删除文章（管理员）─────────────────────────────────────────────────────────
@router.delete("/articles/{article_id}")
async def remove(
    article_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可删除文章")
    ok = await delete_article(db, article_id)
    if not ok:
        raise HTTPException(status_code=404, detail="文章不存在或为内置文档")
    return {"success": True}


from fastapi import HTTPException
