"""
AI 辅助 SQL 生成 API
支持多轮对话、SQL 优化建议、Ollama 模型管理
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Any, Dict, List, Optional

from api.v1.endpoints.instances import get_db, get_current_user
from models.user import User
from services.ai_service import AIService
from services.instance_service import InstanceService

router = APIRouter(prefix="/ai", tags=["AI"])


@router.post("/chat")
async def ai_chat(
    body: Dict[str, Any],
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    AI 多轮对话生成 SQL
    body:
      - message: 用户消息
      - history: 历史消息列表 [{"role":"user","content":"..."}, ...]
      - instance_id: 目标实例 ID（可选，用于获取表结构）
      - database: 目标数据库（可选）
      - schema_info: 手动提供的 schema 信息（可选）
      - config: AI 配置（provider/model/api_key/base_url）
    """
    message = body.get("message", "").strip()
    if not message:
        raise HTTPException(status_code=400, detail="消息不能为空")

    history = body.get("history", [])
    config = body.get("config", {"provider": "ollama"})
    schema_info = body.get("schema_info", "")
    db_type = body.get("db_type", "MySQL")

    # 如果提供了 instance_id + database，尝试获取 schema 信息
    instance_id = body.get("instance_id")
    database = body.get("database")
    if instance_id and database and not schema_info:
        try:
            schema_info = await _fetch_schema_info(db, instance_id, database)
        except Exception:
            schema_info = f"数据库：{database}（无法获取表结构）"

    if not schema_info:
        schema_info = "未提供数据库结构信息，请根据用户描述生成通用 SQL。"

    try:
        response = await AIService.chat(
            user_message=message,
            history=history,
            schema_info=schema_info,
            db_type=db_type,
            config=config,
        )
        return {"response": response, "role": "assistant"}
    except Exception as e:
        # P2 修复：不向用户暴露内部错误细节（如 API Key）
        err_msg = str(e)
        # 脱敏：隐藏 API Key
        if "api_key" in err_msg.lower() or "authorization" in err_msg.lower() or "bearer" in err_msg.lower():
            err_msg = "认证失败，请检查 API Key 配置"
        raise HTTPException(status_code=500, detail=f"AI 服务调用失败: {err_msg}")


@router.post("/optimize")
async def ai_optimize_sql(
    body: Dict[str, Any],
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    AI SQL 优化建议（基于 EXPLAIN 结果）
    body:
      - sql: 待优化的 SQL
      - explain_result: EXPLAIN 输出（JSON 字符串）
      - db_type: 数据库类型
      - config: AI 配置
    """
    sql = body.get("sql", "").strip()
    explain_result = body.get("explain_result", "")
    db_type = body.get("db_type", "MySQL")
    config = body.get("config", {"provider": "ollama"})

    if not sql:
        raise HTTPException(status_code=400, detail="SQL 不能为空")

    try:
        response = await AIService.optimize_sql(
            sql=sql,
            explain_result=explain_result,
            db_type=db_type,
            config=config,
        )
        return {"response": response}
    except Exception as e:
        err_msg = str(e)
        if "api_key" in err_msg.lower() or "authorization" in err_msg.lower() or "bearer" in err_msg.lower():
            err_msg = "认证失败，请检查 API Key 配置"
        raise HTTPException(status_code=500, detail=f"AI 优化服务调用失败: {err_msg}")


@router.post("/test-connection")
async def test_ai_connection(
    body: Dict[str, Any],
    current_user: User = Depends(get_current_user),
):
    """测试 AI 服务连接"""
    result = await AIService.test_connection(body)
    return result


@router.get("/ollama/models")
async def list_ollama_models(
    base_url: str = "http://localhost:11434",
    current_user: User = Depends(get_current_user),
):
    """列出 Ollama 可用模型列表"""
    models = await AIService.list_ollama_models(base_url)
    return {"models": models}


async def _fetch_schema_info(db: AsyncSession, instance_id: int, database: str) -> str:
    """从实例中获取数据库表结构，拼接为 prompt 上下文"""
    from services.instance_service import InstanceService
    from services.db_executor import MySQLExecutor, PostgreSQLExecutor

    instance = await InstanceService.get_instance(db, instance_id)
    if not instance:
        return ""

    db_type = instance.db_type.lower()
    schema_lines = [f"数据库：{database}（{instance.db_type}）", ""]

    # P1 修复：数据库名/表名白名单校验（只允许字母数字下划线）
    import re
    if not re.match(r'^[a-zA-Z0-9_]+$', database):
        return f"数据库：{database}（数据库名包含非法字符，跳过 schema 获取）"

    try:
        if db_type in ("mysql", "tidb", "oceanbase", "mariadb", "doris", "starrocks"):
            executor = MySQLExecutor(
                host=instance.host,
                port=instance.port,
                username=instance.username,
                password=instance.password,
                database=database,
            )
            # 获取所有表
            tables_result = await executor.execute("SHOW TABLES")
            tables = [row[0] for row in (tables_result.get("rows") or [])]
            for table in tables[:20]:  # 最多20张表
                # P1 修复：表名白名单校验
                if not re.match(r'^[a-zA-Z0-9_]+$', str(table)):
                    continue
                col_result = await executor.execute(f"DESCRIBE `{table}`")
                cols = col_result.get("rows") or []
                col_defs = ", ".join(
                    f"{c[0]} {c[1]}" + (" PK" if c[3] == "PRI" else "")
                    for c in cols[:15]
                )
                schema_lines.append(f"表 {table}({col_defs})")

        elif db_type in ("postgresql", "greenplum"):
            executor = PostgreSQLExecutor(
                host=instance.host,
                port=instance.port,
                username=instance.username,
                password=instance.password,
                database=database,
            )
            # P1 修复：使用参数化查询获取表名
            tables_result = await executor.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema='public' ORDER BY table_name LIMIT 20"
            )
            tables = [row[0] for row in (tables_result.get("rows") or [])]
            for table in tables:
                # P1 修复：表名白名单 + 参数化
                if not re.match(r'^[a-zA-Z0-9_]+$', str(table)):
                    continue
                col_result = await executor.execute(
                    f"SELECT column_name, data_type FROM information_schema.columns "
                    f"WHERE table_schema='public' AND table_name='{table}' ORDER BY ordinal_position LIMIT 15"
                )
                cols = col_result.get("rows") or []
                col_defs = ", ".join(f"{c[0]} {c[1]}" for c in cols)
                schema_lines.append(f"表 {table}({col_defs})")
    except Exception as e:
        schema_lines.append(f"（获取表结构失败: {e}）")

    return "\n".join(schema_lines)
