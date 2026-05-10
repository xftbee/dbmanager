"""知识库服务：初始化内置数据、CRUD、搜索"""

from sqlalchemy import select, func, or_, and_
from sqlalchemy.ext.asyncio import AsyncSession
from models.knowledge import KbCategory, KbSection, KbArticle


# ── 内置分类定义 ─────────────────────────────────────────────────────────────
CATEGORY_DEFS = [
    {"db_type": "mysql",       "display_name": "MySQL",       "icon": "🐬", "color": "#4479A1", "sort_order": 1},
    {"db_type": "postgresql",  "display_name": "PostgreSQL",  "icon": "🐘", "color": "#336791", "sort_order": 2},
    {"db_type": "mongodb",     "display_name": "MongoDB",     "icon": "🍃", "color": "#47A248", "sort_order": 3},
    {"db_type": "redis",       "display_name": "Redis",       "icon": "🔴", "color": "#DC382D", "sort_order": 4},
    {"db_type": "clickhouse",  "display_name": "ClickHouse",  "icon": "🖱️", "color": "#FFCC00", "sort_order": 5},
    {"db_type": "starrocks",   "display_name": "StarRocks",   "icon": "⭐", "color": "#FF6B35", "sort_order": 6},
    {"db_type": "doris",       "display_name": "Doris",       "icon": "🦋", "color": "#4F86C6", "sort_order": 7},
    {"db_type": "greenplum",   "display_name": "Greenplum",   "icon": "🟢", "color": "#00C853", "sort_order": 8},
    {"db_type": "tidb",        "display_name": "TiDB",        "icon": "🔷", "color": "#00AEEF", "sort_order": 9},
    {"db_type": "oceanbase",   "display_name": "OceanBase",   "icon": "🌊", "color": "#00B4D8", "sort_order": 10},
    {"db_type": "opengauss",   "display_name": "openGauss",   "icon": "🦢", "color": "#7B68EE", "sort_order": 11},
    {"db_type": "dm8",         "display_name": "达梦 DM8",    "icon": "🇨🇳", "color": "#C0392B", "sort_order": 12},
    {"db_type": "oracle",      "display_name": "Oracle",      "icon": "🟠", "color": "#F80000", "sort_order": 13},
    {"db_type": "sqlserver",   "display_name": "SQL Server",  "icon": "🟦", "color": "#A91D22", "sort_order": 14},
]

SECTION_DEFS = [
    {"slug": "install",  "title": "安装部署",   "icon": "📦", "sort_order": 1},
    {"slug": "admin",    "title": "管理维护",   "icon": "🔧", "sort_order": 2},
    {"slug": "sql",      "title": "常用 SQL",   "icon": "📋", "sort_order": 3},
    {"slug": "monitor",  "title": "监控巡查",   "icon": "📊", "sort_order": 4},
]


# ── 初始化内置数据 ────────────────────────────────────────────────────────────
async def init_knowledge_data(db: AsyncSession):
    """初始化知识库分类、章节和内置文章"""
    # 1. 检查是否已初始化
    result = await db.execute(select(func.count()).select_from(KbCategory))
    if result.scalar() > 0:
        return  # 已初始化，跳过

    # 2. 创建分类
    cat_map = {}
    for cdef in CATEGORY_DEFS:
        cat = KbCategory(**cdef)
        db.add(cat)
        await db.flush()
        cat_map[cdef["db_type"]] = cat.id

    # 3. 创建章节
    sec_map = {}
    for db_type, cat_id in cat_map.items():
        for sdef in SECTION_DEFS:
            sec = KbSection(
                category_id=cat_id,
                title=sdef["title"],
                slug=sdef["slug"],
                sort_order=sdef["sort_order"],
                icon=sdef["icon"],
            )
            db.add(sec)
            await db.flush()
            sec_map[(cat_id, sdef["slug"])] = sec.id

    # 4. 导入内置文章
    from .knowledge_seed_mysql import MYSQL_ARTICLES
    from .knowledge_seed_pg import PG_ARTICLES, GREENPLUM_ARTICLES
    from .knowledge_seed_mongo import MONGO_ARTICLES, MONGO_CLUSTER_ARTICLES
    from .knowledge_seed_others import (
        REDIS_ARTICLES, REDIS_CLUSTER_ARTICLES, CLICKHOUSE_ARTICLES, STARROCKS_ARTICLES,
        DORIS_ARTICLES, TIDB_ARTICLES, OB_ARTICLES,
        OPENGAUSS_ARTICLES, DM8_ARTICLES,
    )
    from .knowledge_seed_oracle import ORACLE_ARTICLES
    from .knowledge_seed_sqlserver import SQLSERVER_ARTICLES

    article_groups = {
        "mysql": MYSQL_ARTICLES,
        "postgresql": PG_ARTICLES,
        "mongodb": MONGO_ARTICLES + MONGO_CLUSTER_ARTICLES,
        "redis": REDIS_ARTICLES + REDIS_CLUSTER_ARTICLES,
        "clickhouse": CLICKHOUSE_ARTICLES,
        "starrocks": STARROCKS_ARTICLES,
        "doris": DORIS_ARTICLES,
        "greenplum": GREENPLUM_ARTICLES,
        "tidb": TIDB_ARTICLES,
        "oceanbase": OB_ARTICLES,
        "opengauss": OPENGAUSS_ARTICLES,
        "dm8": DM8_ARTICLES,
        "oracle": ORACLE_ARTICLES,
        "sqlserver": SQLSERVER_ARTICLES,
    }

    for db_type, articles in article_groups.items():
        cat_id = cat_map.get(db_type)
        if not cat_id:
            continue
        for idx, art in enumerate(articles):
            sec_id = sec_map.get((cat_id, art["section_slug"]))
            if not sec_id:
                continue
            article = KbArticle(
                section_id=sec_id,
                category_id=cat_id,
                title=art["title"],
                content=art["content"],
                summary=art.get("summary", ""),
                tags=art.get("tags", ""),
                sort_order=idx,
                is_builtin=True,
            )
            db.add(article)

    await db.commit()


# ── 查询服务 ─────────────────────────────────────────────────────────────────
async def get_categories(db: AsyncSession):
    result = await db.execute(
        select(KbCategory).order_by(KbCategory.sort_order)
    )
    return result.scalars().all()


async def get_sections_by_category(db: AsyncSession, category_id: int):
    result = await db.execute(
        select(KbSection)
        .where(KbSection.category_id == category_id)
        .order_by(KbSection.sort_order)
    )
    return result.scalars().all()


async def get_articles_by_section(db: AsyncSession, section_id: int):
    result = await db.execute(
        select(KbArticle)
        .where(KbArticle.section_id == section_id)
        .order_by(KbArticle.sort_order)
    )
    return result.scalars().all()


async def get_article(db: AsyncSession, article_id: int):
    result = await db.execute(
        select(KbArticle).where(KbArticle.id == article_id)
    )
    return result.scalar_one_or_none()


async def increment_view_count(db: AsyncSession, article_id: int):
    article = await get_article(db, article_id)
    if article:
        article.view_count = (article.view_count or 0) + 1
        await db.commit()
    return article


async def search_articles(db: AsyncSession, keyword: str, category_id: int = None):
    """全文搜索文章"""
    kw = f"%{keyword}%"
    filters = [
        or_(
            KbArticle.title.ilike(kw),
            KbArticle.content.ilike(kw),
            KbArticle.tags.ilike(kw),
            KbArticle.summary.ilike(kw),
        )
    ]
    if category_id:
        filters.append(KbArticle.category_id == category_id)

    result = await db.execute(
        select(KbArticle)
        .where(and_(*filters))
        .order_by(KbArticle.sort_order)
        .limit(50)
    )
    return result.scalars().all()


async def create_article(db: AsyncSession, data: dict, user_id: int = None):
    article = KbArticle(
        section_id=data["section_id"],
        category_id=data["category_id"],
        title=data["title"],
        content=data["content"],
        summary=data.get("summary", ""),
        tags=data.get("tags", ""),
        sort_order=data.get("sort_order", 0),
        is_builtin=False,
        created_by=user_id,
    )
    db.add(article)
    await db.commit()
    await db.refresh(article)
    return article


async def update_article(db: AsyncSession, article_id: int, data: dict):
    article = await get_article(db, article_id)
    if not article:
        return None
    if article.is_builtin:
        return None  # 内置文档不可编辑
    for field in ["title", "content", "summary", "tags", "sort_order", "section_id"]:
        if field in data:
            setattr(article, field, data[field])
    await db.commit()
    await db.refresh(article)
    return article


async def delete_article(db: AsyncSession, article_id: int):
    article = await get_article(db, article_id)
    if not article or article.is_builtin:
        return False
    await db.delete(article)
    await db.commit()
    return True
