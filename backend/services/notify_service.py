"""
通知服务：把告警事件投递到 Webhook 渠道

统一走 Webhook 协议，按 channel_type 适配消息体：
    feishu    飞书自定义机器人（interactive 卡片）
    wecom     企业微信机器人（markdown）
    dingtalk  钉钉机器人（markdown）
    generic   通用 JSON（{title, level, message, instance, metric, value, time}）

安全：
- URL 与自定义 header 均 Fernet 加密存储，接口只返回脱敏域名
- 仅允许 http/https，超时 5s，响应体截断（防止大响应拖垮进程）
- 投递失败只记录日志并返回 False，绝不抛异常打断告警主流程
"""
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

import httpx

from core.encryption import decrypt_password
from models.alert import AlertChannel, AlertEvent

logger = logging.getLogger(__name__)

_TIMEOUT = 5.0
_MAX_BODY = 2048


def _level_text(level: str) -> str:
    return {"critical": "严重", "warning": "警告", "info": "提示"}.get(level, level)


def _level_emoji(level: str) -> str:
    return {"critical": "🔴", "warning": "🟠", "info": "🔵"}.get(level, "⚪")


def build_message(event: AlertEvent, extra_note: Optional[str] = None,
                  title_prefix: Optional[str] = None) -> Tuple[str, str]:
    """构造 (title, markdown_body)

    `extra_note` 用于在正文末尾追加一段上下文（例如「该告警发生在维护窗口 X 内，
    窗口结束后补发」）。不写进 `event.message` 是为了让事件记录保持原始事实，
    补发这件事本身改的是 `notified` 字段，不是把历史文案改掉。

    `title_prefix` 用于升级通知的标题前缀（如「⬆️ [升级 2/3]」）：升级是同一
    事件的新消息，标题不区分级别的话，值班人从锁屏通知上根本看不出这是第几次喊。
    """
    lv = _level_text(event.level)
    val = f"{event.metric_value:.4g}" if event.metric_value is not None else "-"
    thr = f"{event.threshold:.4g}" if event.threshold is not None else "-"
    title = f"{title_prefix or ''}{_level_emoji(event.level)} [{lv}] {event.rule_name or event.metric}"
    body = (
        f"**实例**：{event.instance_name or event.instance_id}\n\n"
        f"**指标**：{event.metric}\n\n"
        f"**当前值**：{val}　**阈值**：{thr}\n\n"
        f"**时间**：{datetime.now(timezone.utc).astimezone().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
        f"**说明**：{event.message or '-'}"
    )
    if extra_note:
        body += f"\n\n**补充**：{extra_note}"
    return title, body


def _payload(channel_type: str, title: str, body: str, level: str) -> Dict[str, Any]:
    color = {"critical": "red", "warning": "orange", "info": "blue"}.get(level, "grey")

    if channel_type == "feishu":
        return {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "title": {"tag": "plain_text", "content": title},
                    "template": color,
                },
                "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": body}}],
            },
        }

    if channel_type == "wecom":
        return {"msgtype": "markdown", "markdown": {"content": f"### {title}\n{body}"}}

    if channel_type == "dingtalk":
        return {
            "msgtype": "markdown",
            "markdown": {"title": title, "text": f"### {title}\n\n{body}"},
        }

    # generic
    return {
        "title": title,
        "level": level,
        "message": body,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


async def send_to_channel(
    channel: AlertChannel,
    title: str,
    body: str,
    level: str = "warning",
) -> Tuple[bool, str]:
    """投递到单个渠道，返回 (是否成功, 说明)"""
    try:
        url = decrypt_password(channel.url_encrypted or "")
    except Exception as e:
        logger.warning("渠道 %s URL 解密失败: %s", channel.id, e)
        return False, "Webhook 地址解密失败，请重新保存渠道配置"

    if not url.startswith(("http://", "https://")):
        return False, "Webhook 地址非法"

    headers: Dict[str, str] = {"Content-Type": "application/json"}
    if channel.headers_encrypted:
        try:
            headers.update(json.loads(decrypt_password(channel.headers_encrypted)))
        except Exception:
            logger.warning("渠道 %s 自定义 header 解析失败，忽略", channel.id)

    payload = _payload(channel.channel_type, title, body, level)

    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(url, json=payload, headers=headers)
        ok = 200 <= resp.status_code < 300
        detail = resp.text[:_MAX_BODY] if not ok else "OK"
        if not ok:
            logger.warning("渠道 %s 投递失败 HTTP %s: %s", channel.id, resp.status_code, detail)
        return ok, detail
    except httpx.HTTPError as e:
        logger.warning("渠道 %s 投递异常: %s", channel.id, e)
        return False, f"请求失败: {type(e).__name__}"


async def notify_event(channels: list, event: AlertEvent,
                       extra_note: Optional[str] = None,
                       title_prefix: Optional[str] = None) -> int:
    """把事件推送到多个渠道，返回成功数量（失败不抛异常）"""
    if not channels:
        return 0
    title, body = build_message(event, extra_note, title_prefix)
    ok_count = 0
    for ch in channels:
        ok, _ = await send_to_channel(ch, title, body, event.level)
        if ok:
            ok_count += 1
    return ok_count


def mask_url(url: str) -> str:
    """
    脱敏：**只保留 scheme + 域名**，路径整体隐藏。
    飞书/企微/钉钉的 webhook token 就在路径里，露出任意一段都等于泄露凭据。
    """
    try:
        from urllib.parse import urlparse
        p = urlparse(url)
        host = p.hostname or "unknown"
        return f"{p.scheme}://{host}/***"
    except Exception:
        return "***"
