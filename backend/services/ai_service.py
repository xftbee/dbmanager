"""
AI辅助SQL生成服务
支持 Ollama 本地模型 和 OpenAI 兼容 API（含 DeepSeek/智谱/通义等）
"""
import asyncio
import json
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

# ── 并发控制 ──────────────────────────────────────────────────────────
# 最多允许 N 个 AI 请求同时执行，超出的请求排队等待
_ai_semaphore: Optional[asyncio.Semaphore] = None
_ai_request_timeout = 60.0


# ── P1 修复：SSRF 防护 ──────────────────────────────────────────────────
# 拦截私网地址与云元数据服务；本地 Ollama（loopback + 11434）是既定用法，单独放行
_BLOCKED_HOST_PATTERNS = [
    re.compile(r'^(10\.|172\.(1[6-9]|2\d|3[01])\.|192\.168\.|0\.|169\.254\.)'),
    re.compile(r'^(metadata\.google\.internal|metadata)$'),
]
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "0:0:0:0:0:0:0:1"}
_LOCAL_OLLAMA_PORT = 11434

_ALLOWED_AI_PORTS = {80, 443, 11434, 8080, 8000, 8443}  # 允许的端口白名单


def _validate_ai_url(url: str) -> str:
    """
    P1 修复：验证 AI 服务的 URL，防止 SSRF 攻击。
    阻止对内网地址、云元数据服务、非预期端口的访问。
    例外：loopback 主机上的 11434 端口（本地 Ollama）放行。
    """
    try:
        parsed = urlparse(url)
        hostname = (parsed.hostname or "").lower()
        port = parsed.port or (443 if parsed.scheme == "https" else 80)

        if hostname in _LOOPBACK_HOSTS or hostname.startswith("127."):
            # 本地 Ollama 默认 11434，其它端口一律不放行
            if port != _LOCAL_OLLAMA_PORT:
                raise ValueError(
                    f"禁止访问内网地址: {hostname}:{port}。"
                    f"本地服务仅允许 {_LOCAL_OLLAMA_PORT} 端口（Ollama），其它请使用公网地址。"
                )
        else:
            # 阻止内网地址与元数据服务
            for pattern in _BLOCKED_HOST_PATTERNS:
                if pattern.match(hostname):
                    raise ValueError(
                        f"禁止访问内网地址: {hostname}。"
                        "AI 服务的 base_url 只能使用公网地址或 localhost:11434（Ollama 本地服务）。"
                    )

        # 阻止非常见端口（降低扫描面）
        if port not in _ALLOWED_AI_PORTS:
            raise ValueError(f"不允许访问端口 {port}，仅允许: {_ALLOWED_AI_PORTS}")

        return url
    except Exception as e:
        if "禁止" in str(e) or "不允许" in str(e):
            raise
        raise ValueError(f"无效的 AI 服务 URL: {url}")


def _default_ollama() -> tuple:
    """本地 Ollama 默认模型与地址，统一取 settings（延迟导入避免循环依赖）"""
    from core.config import settings
    return settings.AI_MODEL, settings.AI_BASE_URL.rstrip("/")


def _init_semaphore():
    """延迟初始化，避免循环导入"""
    global _ai_semaphore, _ai_request_timeout
    if _ai_semaphore is None:
        from core.config import settings
        _ai_semaphore = asyncio.Semaphore(settings.AI_CONCURRENCY_LIMIT)
        _ai_request_timeout = settings.AI_REQUEST_TIMEOUT


class AIService:
    """AI辅助SQL生成，支持多后端"""

    # ── Ollama 接口 ──────────────────────────────────────────────────

    @staticmethod
    async def query_ollama(
        prompt: str,
        model: str = "",
        base_url: str = "",
    ) -> str:
        """调用 Ollama 本地模型（模型/地址缺省取 settings，模型不存在时自动回退）"""
        _init_semaphore()
        default_model, default_base = _default_ollama()
        model = model or default_model
        base_url = (base_url or default_base).rstrip("/")
        # P1 修复：SSRF 防护
        _validate_ai_url(base_url)
        async with _ai_semaphore:
            url = f"{base_url}/api/generate"
            payload = {
                "model": model,
                "prompt": prompt,
                "stream": False,
                "options": {"temperature": 0.2, "top_p": 0.9},
            }
            # 关闭思考链：qwen3 / deepseek-r1 等默认把大部分时间花在思维链上，易触发超时
            from core.config import settings as _settings
            if getattr(_settings, "AI_DISABLE_THINKING", True):
                payload["think"] = False
            async with httpx.AsyncClient(timeout=_ai_request_timeout) as client:
                try:
                    resp = await client.post(url, json=payload)
                    if resp.status_code >= 400 and "think" in payload:
                        # 旧版 Ollama 不认 think 字段，去掉后重试一次
                        payload.pop("think", None)
                        resp = await client.post(url, json=payload)
                    if resp.status_code == 404 and "model" in resp.text.lower():
                        # 配置的模型本机不存在：自动挑一个可用模型重试一次
                        from services.llm_provider import LLMProvider
                        alt = await LLMProvider._pick_ollama_model(base_url, exclude=model)
                        if alt:
                            logger.warning(f"Ollama 模型 {model} 不存在，自动改用 {alt}")
                            payload["model"] = alt
                            resp = await client.post(url, json=payload)
                    resp.raise_for_status()
                except httpx.TimeoutException as e:
                    raise RuntimeError(
                        f"本地模型响应超时（>{_ai_request_timeout:.0f}s）。"
                        "可改用更小的模型（如 qwen2.5:3b）或调大 AI_REQUEST_TIMEOUT"
                    ) from e
                data = resp.json()
                return data.get("response", "")

    @staticmethod
    async def query_openai_compatible(
        messages: List[Dict[str, str]],
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-3.5-turbo",
    ) -> str:
        """调用 OpenAI 兼容 API（含 DeepSeek/智谱/通义等）"""
        _init_semaphore()
        # P1 修复：SSRF 防护
        _validate_ai_url(base_url)
        async with _ai_semaphore:
            url = f"{base_url.rstrip('/')}/chat/completions"
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": model,
                "messages": messages,
                "temperature": 0.2,
                "max_tokens": 2048,
            }
            async with httpx.AsyncClient(timeout=_ai_request_timeout) as client:
                resp = await client.post(url, json=payload, headers=headers)
                resp.raise_for_status()
                data = resp.json()
                return data["choices"][0]["message"]["content"]

    # ── 构建系统提示词 ───────────────────────────────────────────────

    @staticmethod
    def build_system_prompt(db_type: str, schema_info: str) -> str:
        return f"""你是一位专业的 {db_type} 数据库 SQL 专家。
你的任务是根据用户的自然语言描述，生成正确、高效的 SQL 语句。

**数据库结构信息：**
{schema_info}

**要求：**
1. 只返回 SQL 语句，不要附加其他解释（除非用户明确要求解释）
2. SQL 语句要符合 {db_type} 语法规范
3. 尽量使用索引友好的查询方式
4. 涉及 UPDATE/DELETE 时，必须包含 WHERE 条件
5. 如果问题不清晰，用中文简短说明并给出最合理的 SQL

回复格式：
```sql
-- 你生成的 SQL
SELECT ...
```
如需说明，在 SQL 代码块后面附加中文说明。"""

    @staticmethod
    def build_optimize_prompt(sql: str, explain_result: str, db_type: str) -> str:
        return f"""你是一位专业的 {db_type} 数据库优化专家。

**待优化的 SQL：**
```sql
{sql}
```

**EXPLAIN 执行计划：**
```
{explain_result}
```

请从以下几个方面提供优化建议：
1. **索引建议**：缺少哪些索引？给出具体的 CREATE INDEX 语句
2. **SQL改写**：是否有更高效的写法？
3. **风险提示**：是否存在全表扫描、N+1 等问题？
4. **预期收益**：优化后预估能减少多少扫描行数？

请用中文回复，格式清晰。"""

    # ── 核心对话入口 ─────────────────────────────────────────────────

    @classmethod
    async def chat(
        cls,
        user_message: str,
        history: List[Dict[str, str]],
        schema_info: str,
        db_type: str,
        config: Dict[str, Any],
    ) -> str:
        """
        多轮对话入口
        config 示例：
          {"provider": "ollama", "model": "llama3", "base_url": "http://localhost:11434"}
          {"provider": "openai", "api_key": "sk-xxx", "base_url": "https://api.openai.com/v1", "model": "gpt-3.5-turbo"}
          {"provider": "deepseek", "api_key": "xxx", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"}
        """
        provider = config.get("provider", "ollama")
        system_prompt = cls.build_system_prompt(db_type, schema_info)

        if provider == "ollama":
            # Ollama 不支持 system role，将历史转换为 prompt
            full_prompt = system_prompt + "\n\n"
            for msg in history[-10:]:  # 保留最近 10 轮
                role = "用户" if msg["role"] == "user" else "助手"
                full_prompt += f"{role}：{msg['content']}\n\n"
            full_prompt += f"用户：{user_message}\n\n助手："
            return await cls.query_ollama(
                prompt=full_prompt,
                model=config.get("model") or "",
                base_url=config.get("base_url") or "",
            )
        else:
            # OpenAI 兼容接口
            messages = [{"role": "system", "content": system_prompt}]
            for msg in history[-10:]:
                messages.append({"role": msg["role"], "content": msg["content"]})
            messages.append({"role": "user", "content": user_message})
            return await cls.query_openai_compatible(
                messages=messages,
                api_key=config.get("api_key", ""),
                base_url=config.get("base_url", "https://api.openai.com/v1"),
                model=config.get("model", "gpt-3.5-turbo"),
            )

    @classmethod
    async def optimize_sql(
        cls,
        sql: str,
        explain_result: str,
        db_type: str,
        config: Dict[str, Any],
    ) -> str:
        """SQL 优化建议"""
        provider = config.get("provider", "ollama")
        prompt = cls.build_optimize_prompt(sql, explain_result, db_type)

        if provider == "ollama":
            return await cls.query_ollama(
                prompt=prompt,
                model=config.get("model") or "",
                base_url=config.get("base_url") or "",
            )
        else:
            messages = [
                {"role": "system", "content": "你是专业的数据库 SQL 优化专家，擅长分析执行计划并给出优化建议。"},
                {"role": "user", "content": prompt},
            ]
            return await cls.query_openai_compatible(
                messages=messages,
                api_key=config.get("api_key", ""),
                base_url=config.get("base_url", "https://api.openai.com/v1"),
                model=config.get("model", "gpt-3.5-turbo"),
            )

    @staticmethod
    async def list_ollama_models(base_url: str = "http://localhost:11434") -> List[str]:
        """列出 Ollama 可用模型"""
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"{base_url}/api/tags")
                resp.raise_for_status()
                data = resp.json()
                return [m["name"] for m in data.get("models", [])]
        except Exception:
            return []

    @staticmethod
    async def test_connection(config: Dict[str, Any]) -> Dict[str, Any]:
        """测试 AI 服务连接是否正常"""
        provider = config.get("provider", "ollama")
        try:
            if provider == "ollama":
                base_url = config.get("base_url", "http://localhost:11434")
                async with httpx.AsyncClient(timeout=5.0) as client:
                    resp = await client.get(f"{base_url}/api/tags")
                    resp.raise_for_status()
                    models = [m["name"] for m in resp.json().get("models", [])]
                    return {"ok": True, "models": models}
            else:
                # OpenAI 兼容测试（调用 /models）
                base_url = config.get("base_url", "https://api.openai.com/v1")
                api_key = config.get("api_key", "")
                async with httpx.AsyncClient(timeout=10.0) as client:
                    resp = await client.get(
                        f"{base_url.rstrip('/')}/models",
                        headers={"Authorization": f"Bearer {api_key}"},
                    )
                    if resp.status_code in (200, 401):
                        return {"ok": resp.status_code == 200, "message": "连接成功" if resp.status_code == 200 else "API Key 无效"}
                    return {"ok": False, "message": f"HTTP {resp.status_code}"}
        except Exception as e:
            return {"ok": False, "message": str(e)}
