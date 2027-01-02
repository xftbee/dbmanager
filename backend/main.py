import os
import sys
from pathlib import Path

# 确保 backend/ 目录在 sys.path 中，无论从哪里启动
BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from contextlib import asynccontextmanager
from api.v1.router import api_router
from api.v1.endpoints import metrics as metrics_endpoint
from core.config import settings
from db.database import init_db, AsyncSessionLocal
from core.logger import logger


async def _start_background_jobs():
    """启动全部进程内后台任务（调度器/评估器/升级/剧本/巡检/表空间/工单执行扫描）。

    多 worker 部署下只由选主成功的 leader 进程调用（见 services/leader_service.py）；
    这里假定调度器已就绪 —— LeaderGuard.start() 在启动任务前调用本函数。
    """
    # 启动 APScheduler（定时任务）
    try:
        from services.scheduler_service import SchedulerService
        from db.database import AsyncSessionLocal as SessionFactory
        await SchedulerService.start(SessionFactory)
        logger.info("✅ 定时任务调度器已启动")
    except Exception as e:
        logger.warning(f"⚠️ 调度器启动失败（不影响主服务）: {e}")

    # 启动告警规则评估器（每 30s 一轮）
    try:
        from services.rule_evaluator import RuleEvaluator
        from db.database import AsyncSessionLocal as EvalSessionFactory
        if RuleEvaluator.start(EvalSessionFactory):
            logger.info("✅ 告警规则评估器已启动（每 30s）")
    except Exception as e:
        logger.warning(f"⚠️ 告警评估器启动失败（不影响主服务）: {e}")

    # 启动动态基线异常检测（每 5min 一轮）
    try:
        from services.anomaly_detector import AnomalyDetector
        from db.database import AsyncSessionLocal as DetectSessionFactory
        if AnomalyDetector.start(DetectSessionFactory):
            logger.info("✅ 动态基线异常检测已启动（每 5min）")
    except Exception as e:
        logger.warning(f"⚠️ 基线检测启动失败（不影响主服务）: {e}")

    # 启动 SLO 燃烧率评估（每 5min 一轮；无 SLO 目标时直接空转返回）
    try:
        from services.slo_service import SloService
        from db.database import AsyncSessionLocal as SloSessionFactory
        if SloService.start(SloSessionFactory):
            logger.info("✅ SLO 燃烧率评估已启动（每 5min）")
    except Exception as e:
        logger.warning(f"⚠️ SLO 评估启动失败（不影响主服务）: {e}")

    # 启动告警自动初诊（每 30s 扫一次「已 firing 但没初诊」的告警）
    try:
        from services.triage_service import TriageService
        from db.database import AsyncSessionLocal as TriageSessionFactory
        if TriageService.start(TriageSessionFactory):
            logger.info(f"✅ 告警自动初诊已启动（每 {settings.TRIAGE_INTERVAL_SECONDS}s）")
    except Exception as e:
        logger.warning(f"⚠️ 自动初诊启动失败（不影响主服务）: {e}")

    # 启动告警升级（值班人没确认就逐级往上叫）
    try:
        from services.escalation_service import EscalationService
        from db.database import AsyncSessionLocal as EscSessionFactory
        if EscalationService.start(EscSessionFactory):
            logger.info(f"✅ 告警升级已启动（每 {settings.ESCALATION_INTERVAL_SECONDS}s）")
    except Exception as e:
        logger.warning(f"⚠️ 告警升级启动失败（不影响主服务）: {e}")

    # 启动剧本执行器（等待型步骤靠它续跑）
    try:
        from services.playbook_service import PlaybookRunner
        from db.database import AsyncSessionLocal as PbSessionFactory
        if PlaybookRunner.start(PbSessionFactory):
            logger.info(f"✅ 剧本执行器已启动（每 {settings.PLAYBOOK_INTERVAL_SECONDS}s）")
    except Exception as e:
        logger.warning(f"⚠️ 剧本执行器启动失败（不影响主服务）: {e}")

    # 启动处置后验证（每 60s 扫一次到期的待验证动作）
    try:
        from services.verification_service import VerificationService
        from db.database import AsyncSessionLocal as VerifySessionFactory
        if VerificationService.start(VerifySessionFactory):
            logger.info(f"✅ 处置后验证已启动（每 {settings.VERIFY_INTERVAL_SECONDS}s）")
    except Exception as e:
        logger.warning(f"⚠️ 处置后验证启动失败（不影响主服务）: {e}")

    # 启动每日 AI 巡检（默认 09:00）
    try:
        from services.inspection_service import InspectionService
        from db.database import AsyncSessionLocal as InspectSessionFactory
        if InspectionService.start(InspectSessionFactory):
            logger.info(f"✅ AI 巡检任务已启动（每日 {settings.INSPECTION_HOUR}:00）")
    except Exception as e:
        logger.warning(f"⚠️ 巡检任务启动失败（不影响主服务）: {e}")

    # 启动表空间日快照（增长预测的历史来源；只在打开页面时采样会永远「样本不足」）
    if settings.TABLESPACE_SNAPSHOT_ENABLED:
        try:
            from services.tablespace_snapshot_job import TablespaceSnapshotJob
            from db.database import AsyncSessionLocal as SnapshotSessionFactory
            if TablespaceSnapshotJob.start(SnapshotSessionFactory):
                logger.info(
                    "✅ 表空间日快照已启动（每日 %02d:%02d）",
                    settings.TABLESPACE_SNAPSHOT_HOUR, settings.TABLESPACE_SNAPSHOT_MINUTE,
                )
        except Exception as e:
            logger.warning(f"⚠️ 表空间快照任务启动失败（不影响主服务）: {e}")


    # 工单执行超时扫描（EXECUTING 超期 → RESULT_UNKNOWN，等人工核对，不自动重试）
    try:
        from services.execution_watchdog import ExecutionWatchdog
        from db.database import AsyncSessionLocal as ExecWatchSessionFactory
        if ExecutionWatchdog.start(ExecWatchSessionFactory):
            logger.info(
                "✅ 工单执行超时扫描已启动（每 %ss，超时阈值 %ss）",
                settings.EXECUTION_WATCHDOG_INTERVAL_SECONDS,
                settings.EXECUTION_STALE_SECONDS,
            )
    except Exception as e:
        logger.warning(f"⚠️ 工单执行超时扫描启动失败（不影响主服务）: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("🚀 DBManager 启动中...")
    await init_db()
    # Create default admin user & init knowledge base
    async with AsyncSessionLocal() as db:
        from services.user_service import UserService
        from services.knowledge_service import init_knowledge_data
        await UserService.ensure_admin_exists(db)
        kb_stats = await init_knowledge_data(db)
        await db.commit()
        if kb_stats and any(kb_stats.get(k) for k in ("categories", "sections", "articles")):
            logger.info(
                "✅ 知识库已同步：新增分类 %s / 章节 %s / 文章 %s（已存在跳过 %s）",
                kb_stats.get("categories", 0), kb_stats.get("sections", 0),
                kb_stats.get("articles", 0), kb_stats.get("skipped", 0),
            )
    logger.info("✅ 数据库初始化完成")

    # 运维长任务（gh-ost DDL / 数据归档）失联对账：重启后心跳超时的任务标
    # unknown / interrupted，避免页面上永远显示「运行中」。
    try:
        from services.ops_task_service import OpsTaskService
        reconciled = await OpsTaskService.reconcile_stale_tasks()
        if reconciled.get("ddl") or reconciled.get("archive"):
            logger.warning(
                "⚠️ 运维长任务失联对账：DDL %s 个 → unknown，归档 %s 个 → interrupted",
                reconciled.get("ddl", 0), reconciled.get("archive", 0),
            )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"⚠️ 运维长任务对账失败（不影响主服务）: {e}")

    # 告警规则模板：幂等 seed（表空则插入，已有则按代码里的阈值更新）。
    # 单独 try：模板是「内容」不是「结构」，seed 失败不该阻断服务启动 ——
    # 没有模板时 apply 会返回明确提示，而不是让整个平台起不来。
    try:
        from services.rule_template_service import seed_templates
        from db.database import AsyncSessionLocal as TplSessionFactory
        async with TplSessionFactory() as db:
            stats = await seed_templates(db)
            await db.commit()
        if stats["inserted"] or stats["updated"]:
            logger.info("✅ 告警规则模板已同步: %s", stats)
    except Exception as e:
        logger.warning(f"⚠️ 告警规则模板初始化失败（不影响主服务）: {e}")
    # SQL 审核规则：内置规则幂等 seed + 载入内存快照。
    # 单独 try：规则是「策略」不是「结构」。seed 失败时判定链会回落到内置规则集
    # （sql_rule_service._current_rules），拦截面不降级，所以不该阻断启动。
    try:
        from services.sql_rule_service import seed_builtin_rules, reload_rules
        async with AsyncSessionLocal() as db:
            stats = await seed_builtin_rules(db)
            await db.commit()
            snap = await reload_rules(db, force=True)
        logger.info("✅ SQL 审核规则就绪：新增 %s 条 / 已存在 %s 条，生效 %s 条%s",
                    stats["inserted"], stats["kept"], len(snap.rules),
                    "（内置兜底）" if snap.fallback_used else "")
    except Exception as e:
        logger.warning(f"⚠️ SQL 审核规则初始化失败（判定将使用内置规则集）: {e}")

    os.makedirs("logs", exist_ok=True)

    # 后台任务选主：多 worker 时只有 leader 注册调度器/评估器/升级/巡检等，
    # 否则每个 worker 各跑一份 → 告警评估 N 次、升级推进 N 次、同事件通知 N 次。
    leader_guard = None
    try:
        from services.leader_service import LeaderGuard
        from db.database import AsyncSessionLocal as LeaderSessionFactory
        leader_guard = LeaderGuard(LeaderSessionFactory, on_leader=_start_background_jobs)
        await leader_guard.start()
    except Exception as e:
        logger.error(f"❌ 后台任务选主失败，后台任务未启动（请检查数据库/配置）: {e}")

    yield

    # 停止告警评估器与调度器
    try:
        from services.inspection_service import InspectionService
        InspectionService.stop()
    except Exception:
        pass
    try:
        from services.anomaly_detector import AnomalyDetector
        AnomalyDetector.stop()
    except Exception:
        pass
    try:
        from services.rule_evaluator import RuleEvaluator
        RuleEvaluator.stop()
    except Exception:
        pass
    try:
        from services.triage_service import TriageService
        TriageService.stop()
    except Exception:
        pass
    try:
        from services.verification_service import VerificationService
        VerificationService.stop()
    except Exception:
        pass
    try:
        from services.scheduler_service import SchedulerService
        SchedulerService.stop()
    except Exception:
        pass
    if leader_guard is not None:
        try:
            await leader_guard.stop()
        except Exception:
            pass
    logger.info("👋 DBManager 关闭")


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="企业级数据库管理平台 - 支持 MySQL、PostgreSQL、MongoDB、Redis",
    lifespan=lifespan,
    # P3 修复：生产环境禁用 API 文档（docs/redoc），避免暴露 API 结构
    docs_url="/api/docs" if settings.DEBUG else None,
    redoc_url="/api/redoc" if settings.DEBUG else None,
    openapi_url="/api/openapi.json" if settings.DEBUG else None,
)

app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.BACKEND_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)
# AIOps：Prometheus 指标导出，必须挂在根路径 /metrics（不带 /api/v1 前缀）
app.include_router(metrics_endpoint.router)


# ── 全局异常处理（不泄露内部细节） ──────────────────────────────────────
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """生产环境隐藏内部错误详情"""
    logger.error(f"Unhandled exception: {exc.__class__.__name__}: {str(exc)}", exc_info=True)
    if settings.DEBUG:
        return JSONResponse(status_code=500, content={"detail": str(exc)})
    return JSONResponse(
        status_code=500,
        content={"detail": "服务器内部错误，请联系管理员"}
    )


# ── 安全响应头中间件 ──────────────────────────────────────────────────
@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    """添加安全响应头"""
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'"
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    # 隐藏服务器信息
    response.headers["Server"] = "DBManager"
    return response


@app.get("/api/health")
async def health_check():
    return {"status": "ok", "version": settings.APP_VERSION}
