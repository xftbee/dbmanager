"""
Prometheus 指标导出端点

访问方式：`GET /metrics?target=<instance_id>`
**注意：该路由不挂在 `/api/v1` 前缀下**，因为 vmagent / VictoriaMetrics 抓取的是根路径。

鉴权：不走 JWT（抓取器无法持有用户会话），改为
  - IP 白名单（METRICS_ALLOWED_IPS）
  - 固定 Token（Authorization: Bearer <METRICS_TOKEN>，hmac 比对防时序攻击）

安全约束：响应中只包含指标名与数值，不含表名、SQL、连接串等任何业务信息。
"""
import hmac
import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from db.database import get_db
from services.instance_service import InstanceService
from services.metrics_exporter import MetricsExporter

logger = logging.getLogger(__name__)

router = APIRouter(tags=["指标导出"])


def _client_ip(request: Request) -> str:
    """取对端 IP。不使用 X-Forwarded-For（可被伪造）。"""
    return request.client.host if request.client else ""


def _check_access(request: Request, authorization: str) -> None:
    """IP 白名单 + 固定 Token 双重校验"""
    allowed = [x.strip() for x in (settings.METRICS_ALLOWED_IPS or [])]
    if "*" not in allowed:
        ip = _client_ip(request)
        if ip not in allowed:
            logger.warning("拒绝非白名单 IP 抓取: %s", ip)
            raise HTTPException(status_code=403, detail="来源 IP 不在白名单内")

    expected = settings.METRICS_TOKEN
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="服务端未配置 METRICS_TOKEN，指标导出功能未启用",
        )

    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="无效的抓取令牌")


@router.get("/metrics", response_class=PlainTextResponse, include_in_schema=False)
async def export_metrics(
    request: Request,
    target: int = Query(..., description="实例 ID"),
    authorization: str = Header(default="", alias="Authorization"),
    db: AsyncSession = Depends(get_db),
):
    """
    导出指定实例的 Prometheus 指标。

    抓取失败会以 `dbm_up 0` 形式体现，而不是 HTTP 错误，
    以保证抓取端每次都能拿到完整快照。
    """
    _check_access(request, authorization)

    instance = await InstanceService.get_instance(db, target)
    if not instance:
        # 实例不存在属于配置错误，返回 404 让抓取端在 targets 页面直接暴露
        raise HTTPException(status_code=404, detail=f"实例 {target} 不存在")

    try:
        password = InstanceService.get_decrypted_password(instance)
    except Exception as e:
        # 密文由历史密钥加密时会走到这里。此时按空密码继续采集即可，
        # 用 debug 级别避免每 15 秒刷一条告警污染日志；如需彻底修复，
        # 在实例编辑页重新保存一次密码即可用当前密钥重新加密。
        logger.debug("实例 %s 密码解密失败（按空密码继续）: %s", target, e)
        password = ""

    content = await MetricsExporter.render(
        instance=instance,
        password=password,
        instance_id=target,
        scrape_timeout=settings.METRICS_SCRAPE_TIMEOUT,
        disk_ttl=settings.METRICS_DISK_CACHE_TTL,
    )

    return PlainTextResponse(
        content=content,
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
