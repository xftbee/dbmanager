#!/usr/bin/env python
"""
DBManager MCP Server（stdio 传输）

把平台既有的「只读运维工具集」以 Model Context Protocol 暴露给外部 AI 客户端
（Claude Desktop / Cursor / 自研 Agent），让它们能直接查询数据库健康、指标、
锁等待、慢查询、告警与知识库。

为什么要复用 aiops_tools 而不是另写一套
--------------------------------------
`services/aiops_tools.py` 里的注册表已经是「LLM 可调用 + 权限校验 + 结果截断」
的成熟实现，MCP 只是换了一个传输层（stdio JSON-RPC），能力与平台内诊断 Agent
完全一致——不会再出现"平台能查、MCP 查不到"的能力漂移。

安全
----
- 只暴露只读工具，不提供任何变更类能力
- 以 MCP_USERNAME 指定的平台用户身份执行，权限与 REST 接口一致（IDOR 校验照旧）
- 所有 SQL 都通过既有 executor，不接受任意 PromQL

用法（配置到 Claude Desktop 的 mcpServers）
------------------------------------------
{
  "mcpServers": {
    "dbmanager": {
      "command": "/abs/path/dbmanager/backend/venv/bin/python",
      "args": ["/abs/path/dbmanager/backend/mcp_server.py"],
      "env": {"MCP_USERNAME": "admin"}
    }
  }
}

手动调试
--------
echo '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | python mcp_server.py
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# stdio 传输下 stdout 是协议专用通道。SQLAlchemy 的 echo=settings.DEBUG 会把每条
# SQL 打到 stdout，直接把 MCP 帧冲散，客户端会解析失败。这里先把 DEBUG 关掉
# （环境变量优先级高于 .env），再把 sys.stdout 整体重定向到 stderr 做兜底——
# 任何第三方库的 print 都再也污染不了协议流。
os.environ["DEBUG"] = "false"
_PROTOCOL_OUT = sys.stdout
sys.stdout = sys.stderr

# 日志写文件，不能占 stdout
(BACKEND_DIR / "logs").mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    filename=str(BACKEND_DIR / "logs" / "mcp_server.log"),
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# SQLAlchemy 的 logger 自带 handler 且 propagate 到 root，仍需显式静音
for _noisy in ("sqlalchemy", "sqlalchemy.engine", "sqlalchemy.pool"):
    _lg = logging.getLogger(_noisy)
    _lg.handlers = []
    _lg.propagate = False
    _lg.setLevel(logging.WARNING)

logger = logging.getLogger("dbmanager.mcp")

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "dbmanager-aiops", "version": "1.0.0"}


def _mcp_tools() -> list:
    """把内部工具注册表转换成 MCP tools/list 结构"""
    from services.aiops_tools import SPECS
    out = []
    for name, spec in SPECS.items():
        fn = spec["function"]
        out.append({
            "name": fn["name"],
            "description": fn["description"],
            "inputSchema": fn["parameters"],
        })
    return out


async def _resolve_user(db) -> Any:
    from sqlalchemy import select
    from models.user import User
    username = os.environ.get("MCP_USERNAME", "admin")
    user = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    if not user:
        raise RuntimeError(f"MCP_USERNAME={username} 对应的平台用户不存在")
    # P0 修复：禁用账号不得通过 MCP 通道查询
    if not user.is_active:
        raise RuntimeError(f"MCP_USERNAME={username} 账号已被禁用")
    return user


async def _call_tool(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    from db.database import AsyncSessionLocal
    from services.aiops_tools import AITools, ToolContext, ToolError

    async with AsyncSessionLocal() as db:
        user = await _resolve_user(db)
        ctx = ToolContext(db, user, arguments.get("instance_id"))
        try:
            result = await AITools.call(ctx, name, arguments or {})
        except ToolError as e:
            return {"content": [{"type": "text", "text": f"工具执行失败: {e}"}], "isError": True}
        text = json.dumps(result, ensure_ascii=False, default=str)
        return {"content": [{"type": "text", "text": text}]}


async def handle_request(req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    method = req.get("method")
    req_id = req.get("id")

    if method == "initialize":
        return {
            "jsonrpc": "2.0", "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        }

    if method in ("notifications/initialized", "initialized"):
        return None

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": _mcp_tools()}}

    if method == "tools/call":
        params = req.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            result = await _call_tool(name, args)
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except Exception as e:  # noqa: BLE001
            logger.error(f"tools/call 失败 {name}: {e}", exc_info=True)
            return {"jsonrpc": "2.0", "id": req_id,
                    "result": {"content": [{"type": "text", "text": f"调用失败: {e}"}], "isError": True}}

    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}

    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}

    return {
        "jsonrpc": "2.0", "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


async def main() -> None:
    logger.info("MCP server 启动（stdio）")
    while True:
        line = await asyncio.get_event_loop().run_in_executor(None, sys.stdin.readline)
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            _PROTOCOL_OUT.write(json.dumps({
                "jsonrpc": "2.0", "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }) + "\n")
            _PROTOCOL_OUT.flush()
            continue

        resp = await handle_request(req)
        if resp is not None:
            _PROTOCOL_OUT.write(json.dumps(resp, ensure_ascii=False) + "\n")
            _PROTOCOL_OUT.flush()
    logger.info("MCP server 退出")


if __name__ == "__main__":
    asyncio.run(main())
