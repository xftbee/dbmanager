"""
ChatOps API

webhook  /chatops/webhook/{platform}   机器人回调入口（不走 JWT，走 CHATOPS_TOKEN 校验）
bindings /chatops/bindings             open_id ↔ 平台用户 绑定管理（仅 admin）
test     /chatops/test                 管理员在平台内模拟一条消息，验证指令链路

说明
----
平台本身不持有企业机器人的「发送消息」凭据，因此 webhook 采用**同步应答**模式：
调用方（飞书事件网关 / 自建转发器 / n8n）拿到 `reply` 字段后自行回发到会话。
这样既不用保存企业应用 secret，也能复用任何已有的机器人通道。
"""
import json
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select, desc
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.security import get_current_user
from db.database import get_db
from models.ai import ChatOpsUser
from models.user import User
from schemas.aiops import ChatOpsBindRequest, ChatOpsTestRequest
from services.chatops_service import ChatOpsError, ChatOpsService, _verify

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chatops", tags=["ChatOps"])


def _extract_token(request: Request, payload: Dict[str, Any]) -> str:
    token = request.headers.get("x-chatops-token") or request.query_params.get("token") or ""
    if token:
        return token
    # 飞书：{"header":{"token":"..."}} / 企业微信/钉钉常在 body 里
    header = payload.get("header") or {}
    if isinstance(header, dict) and header.get("token"):
        return str(header["token"])
    for key in ("token", "verification_token", "VerificationToken"):
        if payload.get(key):
            return str(payload[key])
    return ""


@router.post("/webhook/{platform}")
async def chatops_webhook(platform: str, request: Request, db: AsyncSession = Depends(get_db)):
    """机器人回调（飞书 / 企业微信 / 钉钉）"""
    if not settings.CHATOPS_ENABLED:
        raise HTTPException(status_code=404, detail="ChatOps 未启用（CHATOPS_ENABLED=false）")

    raw = (await request.body()).decode("utf-8", errors="ignore")
    content_type = request.headers.get("content-type", "")
    payload: Dict[str, Any] = {}
    if "json" in content_type or raw.strip().startswith("{"):
        try:
            payload = json.loads(raw or "{}")
        except ValueError:
            payload = {}

    if not _verify(_extract_token(request, payload)):
        logger.warning(f"ChatOps 入站校验失败 platform={platform}")
        raise HTTPException(status_code=401, detail="来源校验失败")

    try:
        msg = ChatOpsService.parse(platform, payload, raw, content_type)
    except ChatOpsError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # 飞书 URL 验证
    if msg.get("challenge"):
        return {"challenge": msg["challenge"]}

    if msg.get("msg_type") and msg["msg_type"] not in ("text", ""):
        return {"code": 0, "reply": "目前只支持文本指令，发送「帮助」查看用法。"}

    reply = await ChatOpsService.handle(db, platform, msg.get("open_id") or "", msg.get("text") or "")
    return {"code": 0, "reply": reply, "open_id": msg.get("open_id")}


@router.get("/bindings")
async def list_bindings(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可管理 ChatOps 绑定")
    rows = (await db.execute(select(ChatOpsUser).order_by(desc(ChatOpsUser.id)))).scalars().all()
    users = {u.id: u.username for u in (await db.execute(select(User))).scalars().all()}
    return {
        "items": [{
            "id": r.id, "platform": r.platform, "open_id": r.open_id,
            "user_id": r.user_id, "username": users.get(r.user_id),
            "display_name": r.display_name, "enabled": r.enabled,
            "last_active_at": r.last_active_at.strftime("%Y-%m-%d %H:%M:%S") if r.last_active_at else None,
        } for r in rows],
        "enabled": settings.CHATOPS_ENABLED,
        "require_binding": settings.CHATOPS_REQUIRE_BINDING,
    }


@router.post("/bindings")
async def create_binding(
    body: ChatOpsBindRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可管理 ChatOps 绑定")
    user = await db.get(User, body.user_id)
    if not user:
        raise HTTPException(status_code=400, detail="平台用户不存在")
    row = await ChatOpsService.bind(db, body.platform, body.open_id, body.user_id, body.display_name or "")
    return {"id": row.id, "platform": row.platform, "open_id": row.open_id, "user_id": row.user_id}


@router.delete("/bindings/{binding_id}")
async def delete_binding(
    binding_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可管理 ChatOps 绑定")
    row = await db.get(ChatOpsUser, binding_id)
    if not row:
        raise HTTPException(status_code=404, detail="绑定不存在")
    await db.delete(row)
    return {"deleted": True}


@router.post("/test")
async def test_command(
    body: ChatOpsTestRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """在平台内模拟一条机器人消息，验证绑定与指令是否正常"""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可使用测试入口")
    reply = await ChatOpsService.handle(db, body.platform, body.open_id, body.text)
    return {"reply": reply}
