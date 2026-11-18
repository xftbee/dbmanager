"""
诊断案例库服务（Step 26）

三件事：
    1. 把 RCA 结果压成「签名」，再算出与已存案例的相似度 —— 纯函数，可单测；
    2. 沉淀（幂等）/ 召回 / 反馈回写；
    3. 给 RCA 结果挂 `similar_cases`，让 Agent 先看历史结论再推理。

为什么用加权 Jaccard 而不是 embedding
--------------------------------------
向量召回在长文本上很强，但这里要回答的是「为什么给我这条案例」。运维人员不接受
「相似度 0.83」这种回答，需要「三条指标异常里命中了 lock_waits 和 threads_running」。
四维特征（指标 / 告警 / 拓扑角色 / 文本）各自给分，既能解释，也能写死断言做回归。

权重总和恰好 1.00，所以「同实例 + 指标/告警/角色全同 + 文本全同」= 1.0，
而「仅仅同一类数据库」= 0.12，低于 MIN_SCORE，不会被召回。
"""
from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import desc, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from models.case import IncidentCase
from models.user import User
from services.instance_service import InstanceService
from services.permission_service import PermissionService

logger = logging.getLogger(__name__)

MAX_SCAN = 500          # 单次召回最多扫描的候选行数
MIN_SCORE = 0.45        # 低于此分不认为是同一类故障
DEFAULT_LIMIT = 3

# 四维权重 + 两个加成，总和恰好 1.00
W_DB_TYPE = 0.12
W_SAME_INSTANCE = 0.08
W_METRIC = 0.40
W_ALERT = 0.22
W_ROLE = 0.08
W_TEXT = 0.10

# 置信度对排序的折扣：从未验证（0.5）打 0.825 折，验证满分不打折，
# 全部无效（0）也只降到 0.65 —— 新案例不该因为「还没人验证」就永远排不上来
CONF_FLOOR = 0.65
CONF_SPAN = 0.35

_NUMBERS = re.compile(r"\d+")
_SPACES = re.compile(r"\s+")


# ── 纯函数：签名 / 指纹 / 相似度 ──────────────────────────────────────

def _norm_text(value: Any) -> str:
    """叙述归一化：小写、数字统一成 N、压空白。

    时刻（14:32）、数值（93%）、行数（12000）全都会让同一故障看起来不同，
    必须抹掉，否则文本维度几乎不起作用。
    """
    if not value:
        return ""
    return _SPACES.sub(" ", _NUMBERS.sub("N", str(value).lower())).strip()


def _tokenize(value: Any) -> set:
    """中文 2-gram + 英文词。

    「主从延迟」「连接数打满」「锁等待」这类短术语切成 2-gram 后重叠度足够区分，
    又不需要维护词典。英文标识符（lock_waits / threads_running）按词取。
    """
    text = _norm_text(value)
    if not text:
        return set()
    tokens = set(re.findall(r"[a-z_]{2,}", text))
    for seg in re.findall(r"[\u4e00-\u9fff]+", text):
        if len(seg) == 1:
            tokens.add(seg)
            continue
        tokens.update(seg[i:i + 2] for i in range(len(seg) - 1))
    return tokens


def _as_list(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple, set)):
        return []
    return sorted({str(x).strip().lower() for x in raw if str(x).strip()})


def normalize_signature(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把任意来源的签名收敛成固定四键结构（集合有序，保证指纹稳定）。"""
    raw = raw or {}
    return {
        "metrics": _as_list(raw.get("metrics")),
        "alerts": _as_list(raw.get("alerts")),
        "roles": _as_list(raw.get("roles")),
        "text": _norm_text(raw.get("text")),
    }


def fingerprint(sig: Optional[Dict[str, Any]]) -> str:
    """指纹只由三个集合决定，**不含 text**。

    叙述里必然带实例名与时刻，一旦参与指纹，同一故障每次都会被算成新案例，
    库很快被重复行塞满；而 text 只影响相似度打分，不需要进指纹。
    """
    s = normalize_signature(sig)
    base = "|".join(",".join(s[k]) for k in ("metrics", "alerts", "roles"))
    return hashlib.sha1(base.encode("utf-8")).hexdigest()


def jaccard(a: set, b: set) -> float:
    """两边任一为空时返回 0。

    返回 1 会让「都没有数据」的两条案例拿到满分，这比漏召更危险。
    """
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def score_similarity(
    query: Optional[Dict[str, Any]],
    case_sig: Optional[Dict[str, Any]],
    same_db_type: bool = False,
    same_instance: bool = False,
) -> Dict[str, Any]:
    """返回总分与分项得分（分项用于前端解释「为什么召回这条」）。"""
    q = normalize_signature(query)
    c = normalize_signature(case_sig)

    parts: Dict[str, float] = {}
    score = 0.0
    if same_db_type:
        score += W_DB_TYPE
        parts["db_type"] = W_DB_TYPE
    if same_instance:
        score += W_SAME_INSTANCE
        parts["same_instance"] = W_SAME_INSTANCE

    for key, weight, name in (
        ("metrics", W_METRIC, "metrics"),
        ("alerts", W_ALERT, "alerts"),
        ("roles", W_ROLE, "roles"),
    ):
        hit = jaccard(set(q[key]), set(c[key]))
        if hit:
            score += hit * weight
        parts[name] = round(hit * weight, 4)

    text_hit = jaccard(_tokenize(q["text"]), _tokenize(c["text"]))
    if text_hit:
        score += text_hit * W_TEXT
    parts["text"] = round(text_hit * W_TEXT, 4)

    return {"score": round(min(1.0, score), 4), "parts": parts}


def confidence(row: Any) -> float:
    """贝叶斯平滑：无反馈 0.5，1 次有效 0.667，10 次有效 0.917。

    不做平滑的话「验证过 1 次 = 100% 可信」会把偶然成功永久顶到第一位。
    """
    effective = getattr(row, "effective_count", 0) or 0
    ineffective = getattr(row, "ineffective_count", 0) or 0
    return round((effective + 1) / (effective + ineffective + 2), 3)


def rank_score(similarity: float, conf: float) -> float:
    return round(similarity * (CONF_FLOOR + CONF_SPAN * conf), 4)


def build_signature_from_rca(rca: Dict[str, Any]) -> Dict[str, Any]:
    """从 RCA 输出提取签名。

    指标取 anomalies（真正的基线偏离），告警取 level:metric（级别本身是重要特征：
    同一指标 critical 和 warning 的处理方式完全不同）。
    """
    rca = rca or {}
    metrics, alerts, roles = set(), set(), set()

    for item in rca.get("anomalies") or []:
        metric = (item or {}).get("metric")
        if metric:
            metrics.add(str(metric))

    for event in rca.get("alerts") or []:
        event = event or {}
        level = str(event.get("level") or "").strip().lower()
        metric = str(event.get("metric") or "").strip().lower()
        if metric:
            metrics.add(metric)
        if level:
            alerts.add(f"{level}:{metric}" if metric else level)

    topology = rca.get("topology") or {}
    for peer in topology.get("peers") or []:
        role = (peer or {}).get("role")
        if role:
            roles.add(str(role))

    texts = [str(rca.get("conclusion") or "")]
    for suspect in (rca.get("suspects") or [])[:4]:
        texts.append(str((suspect or {}).get("title") or ""))

    return normalize_signature({
        "metrics": sorted(metrics),
        "alerts": sorted(alerts),
        "roles": sorted(roles),
        "text": " ".join(t for t in texts if t),
    })


# ── 服务 ──────────────────────────────────────────────────────────────

class CaseService:

    @staticmethod
    async def _check_access(db: AsyncSession, user: User, instance_id: int) -> Any:
        inst = await InstanceService.get_instance(db, instance_id)
        if not inst:
            raise LookupError("实例不存在")
        if user.role != "admin":
            if not await PermissionService.check_user_access(db, user.id, instance_id):
                raise PermissionError("无权访问该实例")
        return inst

    @staticmethod
    def serialize(row: IncidentCase, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        def _fmt(dt: Any) -> Optional[str]:
            return dt.strftime("%Y-%m-%d %H:%M") if dt else None

        data = {
            "id": row.id,
            "instance_id": row.instance_id,
            "db_type": row.db_type,
            "title": row.title,
            "symptom": row.symptom,
            "root_cause": row.root_cause,
            "resolution": row.resolution,
            "signature": row.signature or {},
            "tags": row.tags or [],
            "source": row.source,
            "status": row.status,
            "hit_count": row.hit_count or 0,
            "effective_count": row.effective_count or 0,
            "ineffective_count": row.ineffective_count or 0,
            "confidence": confidence(row),
            "window_minutes": row.window_minutes,
            "created_by": row.created_by,
            "created_at": _fmt(row.created_at),
            "last_hit_at": _fmt(row.last_hit_at),
            "verified_at": _fmt(row.verified_at),
        }
        if extra:
            data.update(extra)
        return data

    # ── 查询 ──────────────────────────────────────────────────────────
    @classmethod
    async def list_cases(
        cls,
        db: AsyncSession,
        user: User,
        instance_id: Optional[int] = None,
        keyword: Optional[str] = None,
        status: str = "active",
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        stmt = select(IncidentCase)

        if instance_id:
            await cls._check_access(db, user, instance_id)
            stmt = stmt.where(IncidentCase.instance_id == instance_id)
        elif user.role != "admin":
            allowed = await PermissionService.get_accessible_instance_ids(db, user.id)
            stmt = stmt.where(IncidentCase.instance_id.in_(allowed or [-1]))

        if status and status != "all":
            stmt = stmt.where(IncidentCase.status == status)
        if keyword:
            like = f"%{keyword.strip()}%"
            stmt = stmt.where(or_(
                IncidentCase.title.like(like),
                IncidentCase.symptom.like(like),
                IncidentCase.root_cause.like(like),
            ))

        total = (await db.execute(
            select(func.count()).select_from(stmt.subquery())
        )).scalar() or 0

        page = max(1, page)
        page_size = min(100, max(1, page_size))
        rows = (await db.execute(
            stmt.order_by(desc(IncidentCase.id))
            .offset((page - 1) * page_size).limit(page_size)
        )).scalars().all()

        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "items": [cls.serialize(r) for r in rows],
        }

    @classmethod
    async def get_case(cls, db: AsyncSession, user: User, case_id: int) -> Dict[str, Any]:
        row = await db.get(IncidentCase, case_id)
        if not row:
            raise LookupError("案例不存在")
        await cls._check_access(db, user, row.instance_id)
        return cls.serialize(row)

    # ── 写入 ──────────────────────────────────────────────────────────
    @classmethod
    async def record(
        cls,
        db: AsyncSession,
        user: User,
        instance_id: int,
        title: str,
        symptom: Optional[str] = None,
        root_cause: Optional[str] = None,
        resolution: Optional[str] = None,
        signature: Optional[Dict[str, Any]] = None,
        tags: Optional[List[str]] = None,
        source: str = "manual",
        source_alert_id: Optional[int] = None,
        window_minutes: Optional[int] = None,
    ) -> Tuple[Dict[str, Any], bool]:
        """沉淀一条案例，返回 (数据, 是否新建)。

        指纹相同视为「同一故障再次发生」，走更新而不是新增 —— 这样案例库增长的是
        知识，不是重复行。
        """
        inst = await cls._check_access(db, user, instance_id)

        sig = normalize_signature(signature)
        if not (sig["metrics"] or sig["alerts"] or sig["roles"]):
            raise ValueError("签名至少要包含 metrics / alerts / roles 之一，否则无法指纹化")

        title = (title or "").strip()
        if not title:
            raise ValueError("标题不能为空")

        fp = fingerprint(sig)
        existing = (await db.execute(
            select(IncidentCase).where(
                IncidentCase.instance_id == instance_id,
                IncidentCase.fingerprint == fp,
            )
        )).scalar_one_or_none()

        created = existing is None
        if created:
            row = IncidentCase(
                instance_id=instance_id,
                db_type=getattr(inst, "db_type", None),
                title=title[:200],
                symptom=symptom,
                root_cause=root_cause,
                resolution=resolution,
                signature=sig,
                fingerprint=fp,
                tags=tags or [],
                source=source,
                status="active",
                source_alert_id=source_alert_id,
                window_minutes=window_minutes,
                created_by=user.id,
            )
            db.add(row)
        else:
            row = existing
            # 叙述以新内容为准，但命中数 / 验证数属于历史事实，不清零
            row.title = title[:200]
            row.symptom = symptom or row.symptom
            row.root_cause = root_cause or row.root_cause
            row.resolution = resolution or row.resolution
            row.signature = sig
            if tags:
                row.tags = tags
            row.status = "active"
            if window_minutes:
                row.window_minutes = window_minutes

        try:
            await db.flush()
        except IntegrityError as e:
            await db.rollback()
            raise ValueError(f"案例指纹冲突（并发写入），请重试：{str(e)[:80]}")
        await db.refresh(row)
        return cls.serialize(row), created

    @classmethod
    async def update(
        cls, db: AsyncSession, user: User, case_id: int, payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        row = await db.get(IncidentCase, case_id)
        if not row:
            raise LookupError("案例不存在")
        await cls._check_access(db, user, row.instance_id)
        if user.role != "admin" and row.created_by != user.id:
            raise PermissionError("只能修改自己创建的案例")

        for field in ("title", "symptom", "root_cause", "resolution", "status"):
            value = payload.get(field)
            if value is not None:
                setattr(row, field, str(value)[:200] if field == "title" else value)
        if payload.get("tags") is not None:
            row.tags = payload["tags"]
        if payload.get("signature") is not None:
            sig = normalize_signature(payload["signature"])
            if not (sig["metrics"] or sig["alerts"] or sig["roles"]):
                raise ValueError("签名至少要包含 metrics / alerts / roles 之一")
            row.signature = sig
            row.fingerprint = fingerprint(sig)

        try:
            await db.flush()
        except IntegrityError:
            await db.rollback()
            raise ValueError("修改后的签名与同实例已有案例重复")
        await db.refresh(row)
        return cls.serialize(row)

    @classmethod
    async def delete(cls, db: AsyncSession, user: User, case_id: int) -> None:
        row = await db.get(IncidentCase, case_id)
        if not row:
            raise LookupError("案例不存在")
        await cls._check_access(db, user, row.instance_id)
        if user.role != "admin" and row.created_by != user.id:
            raise PermissionError("只能删除自己创建的案例")
        await db.delete(row)
        await db.flush()

    @classmethod
    async def feedback(
        cls, db: AsyncSession, user: User, case_id: int, effective: bool
    ) -> Dict[str, Any]:
        """处置验证回写。

        这是案例库「越用越准」的唯一来源：没有反馈，置信度永远停在 0.5。
        """
        row = await db.get(IncidentCase, case_id)
        if not row:
            raise LookupError("案例不存在")
        await cls._check_access(db, user, row.instance_id)

        if effective:
            row.effective_count = (row.effective_count or 0) + 1
        else:
            row.ineffective_count = (row.ineffective_count or 0) + 1
        row.verified_at = datetime.now()
        await db.flush()
        await db.refresh(row)
        return cls.serialize(row)

    # ── 召回 ──────────────────────────────────────────────────────────
    @classmethod
    async def match(
        cls,
        db: AsyncSession,
        user: User,
        instance_id: int,
        signature: Optional[Dict[str, Any]] = None,
        rca_result: Optional[Dict[str, Any]] = None,
        limit: int = DEFAULT_LIMIT,
        min_score: float = MIN_SCORE,
        touch: bool = True,
    ) -> Dict[str, Any]:
        """召回相似历史案例。

        候选集限定「同实例 或 同 db_type」，扫不到 500 行以外 —— 案例库是知识沉淀，
        不是日志，没有精确 top-k 的必要，但也不能全表扫。
        """
        inst = await cls._check_access(db, user, instance_id)

        if rca_result:
            query = build_signature_from_rca(rca_result)
        else:
            query = normalize_signature(signature)

        if not query["metrics"] and not query["alerts"]:
            return {
                "matched": False,
                "query": query,
                "total_scanned": 0,
                "min_score": min_score,
                "items": [],
                "reason": "当前现象没有指标异常或告警，缺少可匹配特征，不做召回",
            }

        stmt = (
            select(IncidentCase)
            .where(IncidentCase.status == "active")
            .where(or_(
                IncidentCase.instance_id == instance_id,
                IncidentCase.db_type == getattr(inst, "db_type", None),
            ))
            .order_by(desc(IncidentCase.hit_count), desc(IncidentCase.id))
            .limit(MAX_SCAN)
        )
        rows = (await db.execute(stmt)).scalars().all()

        scored: List[Dict[str, Any]] = []
        for row in rows:
            sim = score_similarity(
                query, row.signature,
                same_db_type=(row.db_type == getattr(inst, "db_type", None)),
                same_instance=(row.instance_id == instance_id),
            )
            if sim["score"] < min_score:
                continue
            conf = confidence(row)
            scored.append(cls.serialize(row, {
                "similarity": sim["score"],
                "parts": sim["parts"],
                "rank_score": rank_score(sim["score"], conf),
                "same_instance": row.instance_id == instance_id,
            }))

        scored.sort(key=lambda x: x["rank_score"], reverse=True)
        top = scored[:max(1, min(limit, 10))]

        if touch and top:
            now = datetime.now()
            for item in top:
                row = await db.get(IncidentCase, item["id"])
                if row:
                    row.hit_count = (row.hit_count or 0) + 1
                    row.last_hit_at = now
            await db.flush()

        return {
            "matched": bool(top),
            "query": query,
            "total_scanned": len(rows),
            "min_score": min_score,
            "items": top,
        }

    # ── 给 RCA 用：一次性沉淀 + 召回 ──────────────────────────────────
    @classmethod
    async def attach_to_rca(
        cls, db: AsyncSession, user: User, instance_id: int, rca: Dict[str, Any]
    ) -> Dict[str, Any]:
        """RCA 结果挂上相似案例。任何异常都吞掉，绝不让案例库拖垮诊断。"""
        try:
            result = await cls.match(db, user, instance_id, rca_result=rca, limit=3, touch=True)
            return {
                "matched": result["matched"],
                "query": result["query"],
                "items": result["items"],
                "count": len(result["items"]),
            }
        except PermissionError:
            raise
        except Exception as e:  # noqa: BLE001 案例库是增强项，失败不该影响主流程
            logger.warning("案例召回失败 instance=%s: %s", instance_id, e)
            return {"matched": False, "query": {}, "items": [], "count": 0,
                    "error": str(e)[:120]}
