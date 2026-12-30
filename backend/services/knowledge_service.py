"""知识库服务：初始化内置数据、CRUD、搜索"""

import logging

from sqlalchemy import select, func, or_, and_, text
from sqlalchemy.ext.asyncio import AsyncSession
from models.knowledge import KbCategory, KbSection, KbArticle

logger = logging.getLogger(__name__)

# ── 内置分类定义 ─────────────────────────────────────────────────────────────
# sharding 不是数据库类型，而是跨库的「行业分片键设计」专题分类（章节按行业划分）
CATEGORY_DEFS = [
    {"db_type": "sharding",    "display_name": "分片键设计", "icon": "🧩", "color": "#8B5CF6", "sort_order": 0},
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

# 专题分类的专属章节（数据库分类继续用上面的通用四章）
SHARDING_SECTION_DEFS = [
    {"slug": "method",    "title": "选型方法论",   "icon": "🧭", "sort_order": 1},
    {"slug": "ecommerce", "title": "电商交易",     "icon": "🛒", "sort_order": 2},
    {"slug": "finance",   "title": "金融支付",     "icon": "💳", "sort_order": 3},
    {"slug": "social",    "title": "社交与 IM",    "icon": "💬", "sort_order": 4},
    {"slug": "saas",      "title": "SaaS 多租户",  "icon": "🏢", "sort_order": 5},
    {"slug": "iot",       "title": "物联网与日志", "icon": "📡", "sort_order": 6},
    {"slug": "logistics", "title": "物流与出行",   "icon": "🚚", "sort_order": 7},
    {"slug": "migration", "title": "反模式与迁移", "icon": "🛠️", "sort_order": 8},
]

CATEGORY_SECTION_DEFS = {
    "sharding": SHARDING_SECTION_DEFS,
}


# ── 内置文章分组 ─────────────────────────────────────────────────────────────
def _article_groups():
    """返回 {db_type: [article, ...]}；延迟导入避免启动时种子模块循环依赖。"""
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
    from .knowledge_seed_sharding import SHARDING_ARTICLES

    return {
        "sharding": SHARDING_ARTICLES,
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


# ── 初始化/同步内置数据 ──────────────────────────────────────────────────────
async def init_knowledge_data(db: AsyncSession) -> dict:
    """幂等同步内置知识库：补齐缺失的分类、章节与内置文章，不覆盖已有内容。

    为什么不是「分类表为空才导入」：老库在第一个版本就已经初始化过，
    之后新增分类/章节/文章永远进不去（已出现 82 篇种子只落库 75 篇的漂移）。
    这里改为每次启动按 (分类, 章节, 标题) 差量补齐，老数据原样保留。

    多 worker 同时启动会并发插入重复文章，用 MySQL GET_LOCK 串行化；
    非 MySQL 或取锁失败（锁被占）时跳过本次，等下次启动补齐，宁缺不重。
    """
    stats = {"categories": 0, "sections": 0, "articles": 0, "skipped": 0}

    # 锁必须用**独立的一条连接**持有并释放：
    # session.commit() 会把连接还回池，之后同 session 的 RELEASE_LOCK 可能落到另一条连接上，
    # 而 MySQL 的 GET_LOCK 只认持有它的那条连接 → 锁泄漏到连接被回收为止。
    lock_conn = None
    lock_supported = False
    locked = False
    bind = getattr(db, "bind", None)
    if bind is not None and hasattr(bind, "connect"):
        try:
            lock_conn = await bind.connect()
            got = (await lock_conn.execute(text("SELECT GET_LOCK('dbm_kb_seed', 30)"))).scalar()
            lock_supported = True
            locked = got == 1
        except Exception:
            # 非 MySQL 或不支持 GET_LOCK：退回无锁执行（单进程场景足够）
            if lock_conn is not None:
                try:
                    await lock_conn.close()
                except Exception:
                    pass
                lock_conn = None
            lock_supported = False

    if lock_supported and not locked:
        logger.warning("⚠️ 知识库同步未取得全局锁（其他 worker 正在同步），本次跳过")
        if lock_conn is not None:
            await lock_conn.close()
        return stats

    try:
        # 1. 分类
        cat_rows = (await db.execute(select(KbCategory))).scalars().all()
        cat_by_type = {c.db_type: c for c in cat_rows}
        for cdef in CATEGORY_DEFS:
            if cdef["db_type"] in cat_by_type:
                continue
            cat = KbCategory(**cdef)
            db.add(cat)
            await db.flush()
            cat_by_type[cat.db_type] = cat
            stats["categories"] += 1

        # 2. 章节（数据库分类用通用四章，专题分类用专属章节）
        sec_rows = (await db.execute(select(KbSection))).scalars().all()
        sec_by_key = {(s.category_id, s.slug): s for s in sec_rows}
        for db_type, cat in cat_by_type.items():
            for sdef in CATEGORY_SECTION_DEFS.get(db_type, SECTION_DEFS):
                key = (cat.id, sdef["slug"])
                if key in sec_by_key:
                    continue
                sec = KbSection(
                    category_id=cat.id,
                    title=sdef["title"],
                    slug=sdef["slug"],
                    sort_order=sdef["sort_order"],
                    icon=sdef["icon"],
                )
                db.add(sec)
                await db.flush()
                sec_by_key[key] = sec
                stats["sections"] += 1

        # 3. 内置文章：按 (分类, 章节, 标题) 查重，只补缺
        rows = (await db.execute(
            select(KbArticle.category_id, KbArticle.section_id, KbArticle.title)
        )).all()
        existing = {(r[0], r[1], r[2]) for r in rows}
        max_rows = (await db.execute(
            select(KbArticle.section_id, func.max(KbArticle.sort_order))
            .group_by(KbArticle.section_id)
        )).all()
        max_sort = {r[0]: (r[1] if r[1] is not None else -1) for r in max_rows}

        for db_type, articles in _article_groups().items():
            cat = cat_by_type.get(db_type)
            if not cat:
                continue
            for art in articles:
                sec = sec_by_key.get((cat.id, art["section_slug"]))
                if not sec:
                    logger.warning("知识库文章「%s」的章节 %s 不存在，跳过", art.get("title"), art.get("section_slug"))
                    continue
                key = (cat.id, sec.id, art["title"])
                if key in existing:
                    stats["skipped"] += 1
                    continue
                sort_order = max_sort.get(sec.id, -1) + 1
                max_sort[sec.id] = sort_order
                db.add(KbArticle(
                    section_id=sec.id,
                    category_id=cat.id,
                    title=art["title"],
                    content=art["content"],
                    summary=art.get("summary", ""),
                    tags=art.get("tags", ""),
                    sort_order=sort_order,
                    is_builtin=True,
                ))
                existing.add(key)
                stats["articles"] += 1

        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        if lock_conn is not None:
            try:
                if locked:
                    await lock_conn.execute(text("SELECT RELEASE_LOCK('dbm_kb_seed')"))
            except Exception:
                pass
            finally:
                # 关连接本身也会释放该连接持有的所有 GET_LOCK，双保险
                try:
                    await lock_conn.close()
                except Exception:
                    pass

    return stats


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
