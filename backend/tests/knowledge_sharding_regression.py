"""知识库「分片键设计」专题回归

守三件事：
  A 内容契约：专题 8 章节 11 篇、标题唯一、每篇有结构（小标题/对比表/代码/验收）；
    方法论必须覆盖五维；行业案例必须带候选对比与验收清单。
  B 增量同步：老库已初始化过也能补齐新专题（不再是「分类非空就跳过」）；
    重复执行幂等；种子漂移（库里缺内置文章）会被补齐；种子标题全部在库；
    多 worker 并发同步不产生重复（GET_LOCK 串行化）。
  C HTTP 链路：分类/章节/文章/详情/搜索可用；内置文章不可改；新分类下可增删自定义文章；
    RAG 分块能处理专题长文。

运行：
  cd backend && source venv/bin/activate && python tests/knowledge_sharding_regression.py
"""
import asyncio
import logging
import os
import sys

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.disable(logging.INFO)

import httpx
from httpx import ASGITransport
from sqlalchemy import delete, select, func

import main
from db.database import AsyncSessionLocal
from models.knowledge import KbCategory, KbSection, KbArticle
from services import knowledge_service as ks
from services.knowledge_seed_sharding import SHARDING_ARTICLES
from services.rag_service import chunk_text

PASS, FAIL = [], []


def check(name: str, cond, detail: str = "") -> None:
    ok = bool(cond)
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name:60s} {str(detail)[:56]}")


# ── A. 内容契约 ───────────────────────────────────────────────

def test_catalog():
    print("\nA. 专题内容契约")
    arts = SHARDING_ARTICLES
    slugs = [d["slug"] for d in ks.SHARDING_SECTION_DEFS]
    check("专题分类已登记", any(c["db_type"] == "sharding" for c in ks.CATEGORY_DEFS))
    check("章节 8 个", len(ks.SHARDING_SECTION_DEFS) == 8, len(ks.SHARDING_SECTION_DEFS))
    check("文章 11 篇", len(arts) == 11, len(arts))
    check("标题唯一", len({a["title"] for a in arts}) == len(arts))
    check("章节 slug 都已定义", all(a["section_slug"] in slugs for a in arts))
    check("每个章节至少 1 篇", set(a["section_slug"] for a in arts) == set(slugs))
    check("摘要/标签非空", all(a.get("summary") and a.get("tags") for a in arts))

    bad = []
    for a in arts:
        c = a["content"]
        if len(c) < 1500:
            bad.append((a["title"], "too-short", len(c)))
        if c.count("### ") + c.count("## ") < 3:
            bad.append((a["title"], "few-headings"))
        if "|---" not in c:
            bad.append((a["title"], "no-table"))
        if c.count("```") < 2 or c.count("```") % 2 != 0:
            bad.append((a["title"], "code-fence"))
        if "分片键" not in c:
            bad.append((a["title"], "no-keyword"))
    check("每篇含 ≥3 小标题/对比表/完整代码块/关键词", not bad, bad[:3])

    meth = [a for a in arts if a["section_slug"] == "method"]
    mc = "\n".join(a["content"] for a in meth)
    dims = ["分布均匀性", "路由命中率", "不可变性", "业务局部性", "演进与运维"]
    check("方法论覆盖五维", all(d in mc for d in dims))
    check("方法论给出决策表与验收清单", "决策表" in mc and "验收清单" in mc)

    ind = [a for a in arts if a["section_slug"] not in ("method",)]
    check("行业案例都有验收清单", sum("验收" in a["content"] for a in ind) == len(ind),
          sum("验收" in a["content"] for a in ind))
    for slug, kw in [("ecommerce", "基因"), ("finance", "子户"), ("social", "conv_id"),
                     ("saas", "tenant_id"), ("iot", "device_id"), ("logistics", "city_id"),
                     ("migration", "双写")]:
        sec_arts = [a for a in arts if a["section_slug"] == slug]
        check(f"{slug} 案例包含关键设计 {kw}", any(kw in a["content"] for a in sec_arts))


# ── B. 增量同步 ───────────────────────────────────────────────

async def test_sync():
    print("\nB. 增量同步与幂等")
    expected_groups = ks._article_groups()
    expected_titles = {(dt, a["title"]) for dt, arr in expected_groups.items() for a in arr}

    async with AsyncSessionLocal() as db:
        st = await ks.init_knowledge_data(db)
        check("首次/重复同步不报错", isinstance(st, dict), st)

    async with AsyncSessionLocal() as db:
        cat = (await db.execute(select(KbCategory).where(KbCategory.db_type == "sharding"))).scalar_one_or_none()
        check("专题分类存在", cat is not None)
        check("专题分类排最前", cat is not None and cat.sort_order == 0)
        secs = (await db.execute(
            select(KbSection).where(KbSection.category_id == cat.id).order_by(KbSection.sort_order)
        )).scalars().all()
        check("专题章节 8 个且顺序正确",
              [s.slug for s in secs] == [d["slug"] for d in ks.SHARDING_SECTION_DEFS], [s.slug for s in secs])
        arts = (await db.execute(select(KbArticle).where(KbArticle.category_id == cat.id))).scalars().all()
        check("专题文章 11 篇", len(arts) == 11, len(arts))
        check("专题文章全部内置", all(a.is_builtin for a in arts))
        check("专题文章标题与种子一致", {a.title for a in arts} == {a["title"] for a in SHARDING_ARTICLES})

        # 种子漂移：库里所有内置标题必须覆盖种子全集
        rows = (await db.execute(
            select(KbCategory.db_type, KbArticle.title).join(KbCategory, KbCategory.id == KbArticle.category_id)
        )).all()
        db_titles = {(r[0], r[1]) for r in rows}
        missing = expected_titles - db_titles
        check("种子内置文章全部落库（无漂移）", not missing, list(missing)[:3])
        dups = (await db.execute(
            select(KbArticle.category_id, KbArticle.section_id, KbArticle.title, func.count())
            .group_by(KbArticle.category_id, KbArticle.section_id, KbArticle.title)
            .having(func.count() > 1)
        )).all()
        check("无重复内置文章", not dups, dups[:2])

    # 幂等：再跑一次不应新增任何行
    async with AsyncSessionLocal() as db:
        n_before = (await db.execute(select(func.count()).select_from(KbArticle))).scalar()
    async with AsyncSessionLocal() as db:
        st2 = await ks.init_knowledge_data(db)
    async with AsyncSessionLocal() as db:
        n_after = (await db.execute(select(func.count()).select_from(KbArticle))).scalar()
    check("二次同步零新增", st2["articles"] == 0 and st2["categories"] == 0 and st2["sections"] == 0, st2)
    check("文章总数不变", n_before == n_after, f"{n_before}->{n_after}")

    # 并发同步：临时目录项，两个 session 同时 sync，验证只落一份
    tmp_type = "__kb_race__"
    tmp_sec = {"slug": "__race__", "title": "并发章节", "icon": "🧪", "sort_order": 1}
    tmp_art = {"section_slug": "__race__", "title": "__kb_race_article__",
               "summary": "并发测试", "tags": "test", "content": "# t"}
    orig_defs, orig_secs, orig_groups = ks.CATEGORY_DEFS, ks.CATEGORY_SECTION_DEFS, ks._article_groups
    ks.CATEGORY_DEFS = orig_defs + [{"db_type": tmp_type, "display_name": "并发测试",
                                     "icon": "🧪", "color": "#000000", "sort_order": 99}]
    ks.CATEGORY_SECTION_DEFS = dict(orig_secs, **{tmp_type: [tmp_sec]})
    ks._article_groups = lambda: dict(orig_groups(), **{tmp_type: [tmp_art]})
    try:
        async def one():
            async with AsyncSessionLocal() as db:
                return await ks.init_knowledge_data(db)

        r1, r2 = await asyncio.gather(one(), one())
        total_inserted = r1["articles"] + r2["articles"]
        check("并发同步只有一方插入", total_inserted == 1, (r1, r2))

        async with AsyncSessionLocal() as db:
            cnt = (await db.execute(
                select(func.count()).select_from(KbArticle).where(KbArticle.title == tmp_art["title"])
            )).scalar()
            check("并发同步无重复文章", cnt == 1, cnt)
    finally:
        ks.CATEGORY_DEFS, ks.CATEGORY_SECTION_DEFS, ks._article_groups = orig_defs, orig_secs, orig_groups
        async with AsyncSessionLocal() as db:
            tcat = (await db.execute(select(KbCategory).where(KbCategory.db_type == tmp_type))).scalar_one_or_none()
            if tcat:
                await db.execute(delete(KbArticle).where(KbArticle.category_id == tcat.id))
                await db.execute(delete(KbSection).where(KbSection.category_id == tcat.id))
                await db.execute(delete(KbCategory).where(KbCategory.id == tcat.id))
                await db.commit()


# ── C. HTTP 链路 ──────────────────────────────────────────────

async def test_http():
    print("\nC. HTTP 链路")
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app), base_url="http://t", timeout=60
    ) as c:
        r = await c.get("/api/v1/knowledge/categories")
        check("匿名访问被拒", r.status_code == 401, r.status_code)
        r = await c.post("/api/v1/auth/login", json={"username": "admin", "password": "Admin@123456"})
        assert r.status_code == 200, r.text[:200]
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}

        r = await c.get("/api/v1/knowledge/categories", headers=h)
        cats = r.json() if r.status_code == 200 else []
        check("分类列表 200", r.status_code == 200, r.status_code)
        first = cats[0] if cats else {}
        check("首个分类是分片键设计", first.get("db_type") == "sharding" and first.get("display_name") == "分片键设计", first.get("display_name"))
        sharding_cat = next((x for x in cats if x.get("db_type") == "sharding"), None)

        r = await c.get(f"/api/v1/knowledge/categories/{sharding_cat['id']}/sections", headers=h)
        secs = r.json() if r.status_code == 200 else []
        check("章节接口 8 个", r.status_code == 200 and len(secs) == 8, len(secs))
        method = next((s for s in secs if s["slug"] == "method"), None)
        r = await c.get(f"/api/v1/knowledge/sections/{method['id']}/articles", headers=h)
        arr = r.json() if r.status_code == 200 else []
        check("方法论章节 2 篇", r.status_code == 200 and len(arr) == 2, len(arr))
        art = next((a for a in arr if "方法论" in a["title"]), None)

        r = await c.get(f"/api/v1/knowledge/articles/{art['id']}", headers=h)
        d = r.json() if r.status_code == 200 else {}
        check("文章详情可读", r.status_code == 200 and "五维评估模型" in d.get("content", ""), r.status_code)
        check("列表不返回正文", "content" not in art)

        r = await c.get("/api/v1/knowledge/search", params={"q": "分片键"}, headers=h)
        hits = r.json() if r.status_code == 200 else []
        check("搜索命中专题文章", r.status_code == 200 and any(x.get("category_name") == "分片键设计" for x in hits), len(hits))

        # 内置文章不可改
        r = await c.put(f"/api/v1/knowledge/articles/{art['id']}", json={"title": "hack"}, headers=h)
        check("内置文章不可编辑", r.status_code == 404, r.status_code)

        # 新分类下可创建/编辑/删除自定义文章
        tmp_title = "__kb_sharding_tmp__"
        created_id = None
        try:
            r = await c.post("/api/v1/knowledge/articles", headers=h, json={
                "category_id": sharding_cat["id"], "section_id": method["id"],
                "title": tmp_title, "content": "# tmp", "summary": "tmp", "tags": "tmp",
            })
            check("专题分类可建自定义文章", r.status_code == 200, r.text[:80])
            created_id = r.json().get("id") if r.status_code == 200 else None
            if created_id:
                r = await c.put(f"/api/v1/knowledge/articles/{created_id}", json={"title": tmp_title + "_2"}, headers=h)
                check("自定义文章可编辑", r.status_code == 200, r.status_code)
        finally:
            if created_id:
                r = await c.delete(f"/api/v1/knowledge/articles/{created_id}", headers=h)
                check("自定义文章可删除（清理）", r.status_code == 200, r.status_code)

        # RAG 分块：专题文章可被切块（向量化由索引任务按需执行）
        big = max(SHARDING_ARTICLES, key=lambda a: len(a["content"]))["content"]
        chunks = chunk_text(big)
        check("专题长文可被 RAG 分块", len(chunks) > 3 and all(chunks), len(chunks))


async def main_async() -> int:
    print("=" * 78)
    print("知识库「分片键设计」专题回归")
    print("=" * 78)
    test_catalog()
    try:
        await test_sync()
    except Exception as e:  # noqa: BLE001
        check("真库同步链路", False, f"{type(e).__name__}: {e}")
    try:
        await test_http()
    except Exception as e:  # noqa: BLE001
        check("HTTP 链路", False, f"{type(e).__name__}: {e}")

    try:
        from db.database import engine
        await engine.dispose()
    except Exception:  # noqa: BLE001
        pass

    print("\n" + "═" * 78)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("\n失败明细：")
        for f in FAIL:
            print(f"  ✗ {f}")
    print("═" * 78)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main_async()))
