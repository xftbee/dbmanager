"""
AI Provider 抽象层（P2 地基）

统一封装本地 Ollama 与所有 OpenAI 兼容服务（DeepSeek / 智谱 / 通义 / vLLM / one-api），
为上层「诊断 Agent / NL2SQL / 巡检报告」提供一致的调用契约：

    LLMProvider.chat(messages, tools=None)  → LLMResult(content, tool_calls, ...)
    LLMProvider.embed(texts)                → List[List[float]]

设计约定
--------
1. **有界重试**：单 provider 最多尝试 2 次，失败后按配置尝试 1 次降级 provider，
   之后直接抛 LLMError。绝不无限重试（遵循项目「禁止死循环重试」约定）。
2. **两种工具调用协议**：
   - `native`：OpenAI function calling（云端模型全支持）
   - `json`：把工具清单写进提示词，要求模型输出单个 JSON 决策对象。
     本地小模型对 native tools 的遵循度不稳定，JSON 协议可解析率更高。
   `auto` 时云端走 native、Ollama 走 json。
3. **不泄露凭据**：异常信息里只保留 HTTP 状态码与 provider 名，不回显 api_key。
4. **回环地址策略**：本地 Ollama 是平台默认依赖，因此允许 127.0.0.1/localhost，
   但其它私网段与云元数据地址一律拒绝（SSRF 防护）；可用 AI_ALLOW_LOCAL 关闭。
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import httpx

from core.config import settings

logger = logging.getLogger(__name__)


class LLMError(Exception):
    """LLM 调用失败（已包含重试与降级）"""


# ── URL 校验（SSRF 防护）─────────────────────────────────────────────
_PRIVATE_PATTERNS = [
    re.compile(r"^10\."),
    re.compile(r"^172\.(1[6-9]|2\d|3[01])\."),
    re.compile(r"^192\.168\."),
    re.compile(r"^169\.254\."),
    re.compile(r"^0\."),
]
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "0:0:0:0:0:0:0:1"}
_BLOCKED_HOSTS = {"metadata.google.internal", "metadata", "169.254.169.254"}


def _allowed_loopback_ports() -> set:
    """本地回环仅放行 Ollama/向量模型端口，避免被当作内网端口探测器"""
    ports = {11434}
    for u in (getattr(settings, "AI_BASE_URL", ""), getattr(settings, "AI_EMBED_BASE_URL", "")):
        p = urlparse(u or "")
        if (p.hostname or "") in _LOOPBACK_HOSTS and p.port:
            ports.add(p.port)
    return ports


def _validate_url(url: str) -> str:
    """校验 AI 服务地址，阻断内网探测与云元数据服务"""
    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https"):
        raise LLMError("AI 服务地址必须以 http:// 或 https:// 开头")
    host = (parsed.hostname or "").lower()
    if not host:
        raise LLMError("AI 服务地址缺少主机名")
    if host in _BLOCKED_HOSTS:
        raise LLMError(f"禁止访问地址: {host}")
    if host in _LOOPBACK_HOSTS:
        if not settings.AI_ALLOW_LOCAL:
            raise LLMError("当前配置禁止访问本地地址（AI_ALLOW_LOCAL=false）")
        # P0 修复：回环只放行 AI 端口，否则 /ai/probe 可探测本机任意服务
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if port not in _allowed_loopback_ports():
            raise LLMError(f"本地地址仅允许 AI 服务端口（当前端口 {port} 被拒绝）")
        return url
    for pat in _PRIVATE_PATTERNS:
        if pat.match(host):
            raise LLMError(f"禁止访问内网地址: {host}")
    return url


# ── 配置对象 ─────────────────────────────────────────────────────────
@dataclass
class LLMConfig:
    provider: str = "ollama"
    model: str = ""
    base_url: str = ""
    api_key: str = ""
    temperature: float = 0.2
    max_tokens: int = 2048
    timeout: float = 120.0

    @property
    def is_ollama(self) -> bool:
        return self.provider.lower() == "ollama"

    @classmethod
    def from_dict(cls, raw: Optional[Dict[str, Any]] = None) -> "LLMConfig":
        """前端可局部覆盖；缺省值来自 settings"""
        raw = raw or {}
        provider = (raw.get("provider") or settings.AI_PROVIDER).lower()
        default_base = settings.AI_BASE_URL
        if provider != settings.AI_PROVIDER.lower():
            # 切换 provider 时前端必须显式给 base_url，否则回落到公开默认地址
            default_base = {
                "ollama": settings.AI_BASE_URL,
                "openai": "https://api.openai.com/v1",
                "deepseek": "https://api.deepseek.com/v1",
                "zhipu": "https://open.bigmodel.cn/api/paas/v4",
                "qwen": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            }.get(provider, settings.AI_BASE_URL)
        return cls(
            provider=provider,
            model=raw.get("model") or (settings.AI_MODEL if provider == settings.AI_PROVIDER.lower() else ""),
            base_url=(raw.get("base_url") or default_base).rstrip("/"),
            api_key=raw.get("api_key") or settings.AI_API_KEY,
            temperature=float(raw.get("temperature", 0.2)),
            max_tokens=int(raw.get("max_tokens", 2048)),
            timeout=float(raw.get("timeout", settings.AI_LLM_TIMEOUT)),
        )

    @classmethod
    def from_settings(cls) -> "LLMConfig":
        return cls(
            provider=settings.AI_PROVIDER.lower(),
            model=settings.AI_MODEL,
            base_url=settings.AI_BASE_URL.rstrip("/"),
            api_key=settings.AI_API_KEY,
            timeout=float(settings.AI_LLM_TIMEOUT),
        )

    @classmethod
    def fallback(cls) -> Optional["LLMConfig"]:
        if not settings.AI_FALLBACK_PROVIDER or not settings.AI_FALLBACK_MODEL:
            return None
        return cls(
            provider=settings.AI_FALLBACK_PROVIDER.lower(),
            model=settings.AI_FALLBACK_MODEL,
            base_url=settings.AI_FALLBACK_BASE_URL.rstrip("/"),
            api_key=settings.AI_API_KEY,
            timeout=float(settings.AI_LLM_TIMEOUT),
        )


@dataclass
class LLMResult:
    content: str = ""
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    finish_reason: str = "stop"
    provider: str = ""
    model: str = ""
    latency_ms: int = 0
    degraded: bool = False
    raw: Dict[str, Any] = field(default_factory=dict)


# ── JSON 抽取工具（供 JSON 协议与结构化报告解析复用）─────────────────
def extract_json(text: str) -> Optional[Dict[str, Any]]:
    """
    从模型输出里抠出第一个 JSON 对象。
    兼容 ```json 代码块、前后夹杂解释文字、尾随逗号等常见小模型毛病。
    """
    if not text:
        return None
    candidates: List[str] = []
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence:
        candidates.append(fence.group(1))
    # 括号配平扫描（跳过字符串内的括号）
    start = text.find("{")
    while start != -1:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidates.append(text[start:i + 1])
                    break
        if depth != 0:
            break
        start = text.find("{", start + 1)
        if len(candidates) > 6:
            break

    for raw in candidates:
        for attempt in (raw, re.sub(r",\s*([}\]])", r"\1", raw)):
            try:
                obj = json.loads(attempt)
                if isinstance(obj, dict):
                    return obj
            except (ValueError, TypeError):
                continue
    return None


class LLMProvider:
    """统一 LLM 调用入口（无状态，可并发调用）"""

    # Ollama 可用模型缓存：base_url -> (模型名, 获取时间戳)
    _MODEL_CACHE: Dict[str, Any] = {}

    # ── 对外主接口 ────────────────────────────────────────────────

    @classmethod
    async def chat(
        cls,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        json_mode: bool = False,
        config: Optional[LLMConfig] = None,
        tool_mode: Optional[str] = None,
    ) -> LLMResult:
        cfg = config or LLMConfig.from_settings()
        mode = (tool_mode or settings.AI_TOOL_MODE or "auto").lower()
        if not tools:
            mode = "none"
        elif mode == "auto":
            mode = "json" if cfg.is_ollama else "native"

        last_err: Optional[Exception] = None
        # 主 provider：最多 2 次
        for attempt in (1, 2):
            try:
                return await cls._call(cfg, messages, tools if mode == "native" else None, json_mode, mode)
            except Exception as e:  # noqa: BLE001 - 统一收敛为 LLMError
                last_err = e
                logger.warning(f"LLM 调用失败（{cfg.provider}/{cfg.model} 第 {attempt} 次）: {e}")
                if attempt == 1 and not cls._is_retryable(e):
                    break

        # 降级 provider：最多 1 次
        fb = LLMConfig.fallback()
        if fb and not (fb.provider == cfg.provider and fb.model == cfg.model):
            try:
                logger.warning(f"降级到 {fb.provider}/{fb.model} 重试")
                res = await cls._call(fb, messages, tools if mode == "native" else None, json_mode, mode)
                res.degraded = True
                return res
            except Exception as e:  # noqa: BLE001
                last_err = e
                logger.warning(f"降级 provider 亦失败: {e}")

        raise LLMError(cls._safe_error(last_err, cfg))

    # ── 内部实现 ──────────────────────────────────────────────────

    @staticmethod
    def _is_retryable(err: Exception) -> bool:
        """超时/连接类错误可重试；4xx（鉴权、参数）重试无意义"""
        if isinstance(err, (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError)):
            return True
        text = str(err)
        return any(code in text for code in (" 500", " 502", " 503", " 504"))

    @staticmethod
    def _safe_error(err: Optional[Exception], cfg: LLMConfig) -> str:
        if err is None:
            return "AI 服务调用失败"
        msg = str(err)
        # 脱敏：任何形如 sk-xxx 的串统一替换
        msg = re.sub(r"sk-[A-Za-z0-9_\-]{8,}", "sk-***", msg)
        msg = re.sub(r"Bearer\s+[A-Za-z0-9_\-\.]{8,}", "Bearer ***", msg)
        return f"AI 服务调用失败（{cfg.provider}/{cfg.model}）: {msg[:300]}"

    @classmethod
    async def _call(
        cls,
        cfg: LLMConfig,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]],
        json_mode: bool,
        mode: str,
    ) -> LLMResult:
        if cfg.is_ollama:
            return await cls._call_ollama(cfg, messages, tools, mode)
        return await cls._call_openai(cfg, messages, tools, json_mode)

    # —— Ollama ——
    @classmethod
    async def _call_ollama(
        cls,
        cfg: LLMConfig,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]],
        mode: str,
    ) -> LLMResult:
        _validate_url(cfg.base_url)
        if not cfg.model:
            raise LLMError("未配置 Ollama 模型名")
        payload: Dict[str, Any] = {
            "model": cfg.model,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": cfg.temperature,
                "num_predict": cfg.max_tokens,
            },
        }
        # 关闭思考链：qwen3/deepseek-r1 等思考模型默认会把 90% 时间花在思维链上，
        # 运维诊断场景只需要结论 + 工具决策，实测 17s → 5.8s
        if settings.AI_DISABLE_THINKING:
            payload["think"] = False
        if tools and mode == "native":
            payload["tools"] = tools
        started = time.time()
        async with httpx.AsyncClient(timeout=cfg.timeout) as client:
            resp = await client.post(f"{cfg.base_url}/api/chat", json=payload)
            if resp.status_code >= 400 and settings.AI_DISABLE_THINKING:
                # 旧版 Ollama 不认 think 字段，去掉后重试一次
                payload.pop("think", None)
                resp = await client.post(f"{cfg.base_url}/api/chat", json=payload)
            if resp.status_code in (400, 404) and "model" in resp.text.lower():
                # 配置的模型在本机不存在（模型名漂移极常见），自动挑一个可用对话模型重试
                alt = await cls._pick_ollama_model(cfg.base_url, exclude=str(payload["model"]))
                if alt:
                    logger.warning(f"Ollama 模型 {payload['model']} 不可用，自动改用 {alt}")
                    payload["model"] = alt
                    resp = await client.post(f"{cfg.base_url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
        used_model = str(payload["model"])
        content = (data.get("message") or {}).get("content") or ""
        calls: List[Dict[str, Any]] = []
        for tc in (data.get("message") or {}).get("tool_calls") or []:
            fn = tc.get("function") or {}
            args = fn.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            calls.append({"name": fn.get("name") or tc.get("name"), "arguments": args or {}})
        return LLMResult(
            content=content,
            tool_calls=calls,
            finish_reason=data.get("done_reason") or "stop",
            provider="ollama",
            model=used_model,
            latency_ms=int((time.time() - started) * 1000),
            raw={"eval_count": data.get("eval_count", 0), "prompt_eval_count": data.get("prompt_eval_count", 0)},
        )

    @classmethod
    async def _pick_ollama_model(cls, base_url: str, exclude: str = "") -> Optional[str]:
        """
        从本机 Ollama 选一个可用的对话模型（排除 embedding 模型与大参数模型）。
        结果缓存 5 分钟，避免每次失败都打 /api/tags。
        """
        cached = cls._MODEL_CACHE.get(base_url)
        if cached and time.time() - float(cached[1]) < 300 and cached[0] != exclude:
            return str(cached[0])
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(f"{base_url}/api/tags")
                resp.raise_for_status()
                names = [m.get("name") for m in (resp.json().get("models") or []) if m.get("name")]
        except Exception as e:  # noqa: BLE001 - 探测失败交给上层报错
            logger.warning(f"获取 Ollama 模型列表失败: {e}")
            return None

        skip_tokens = ("embed", "bge", "minilm", "gte-", "rerank")
        candidates = [
            n for n in names
            if n != exclude and not any(t in n.lower() for t in skip_tokens)
        ]
        if not candidates:
            return None
        # 优先小模型（诊断场景要快），大参数模型排到最后
        def _rank(name: str) -> tuple:
            low = name.lower()
            big = any(s in low for s in (":70b", ":32b", ":30b", ":14b", ":13b"))
            small = any(s in low for s in (":1b", ":3b", ":4b", ":7b", ":8b", "mini"))
            return (big, not small, name)

        chosen = sorted(candidates, key=_rank)[0]
        cls._MODEL_CACHE[base_url] = (chosen, time.time())
        return chosen

    # —— OpenAI 兼容 ——
    @classmethod
    async def _call_openai(
        cls,
        cfg: LLMConfig,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]],
        json_mode: bool,
    ) -> LLMResult:
        _validate_url(cfg.base_url)
        if not cfg.api_key:
            raise LLMError("未配置 AI_API_KEY")
        payload: Dict[str, Any] = {
            "model": cfg.model,
            "messages": messages,
            "temperature": cfg.temperature,
            "max_tokens": cfg.max_tokens,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if json_mode and not tools:
            payload["response_format"] = {"type": "json_object"}
        started = time.time()
        async with httpx.AsyncClient(timeout=cfg.timeout) as client:
            resp = await client.post(
                f"{cfg.base_url}/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {cfg.api_key}", "Content-Type": "application/json"},
            )
            if resp.status_code >= 400:
                raise LLMError(f"HTTP {resp.status_code}")
            data = resp.json()
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        calls: List[Dict[str, Any]] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            args = fn.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            calls.append({"name": fn.get("name"), "arguments": args or {}})
        usage = data.get("usage") or {}
        return LLMResult(
            content=msg.get("content") or "",
            tool_calls=calls,
            finish_reason=choice.get("finish_reason") or "stop",
            provider=cfg.provider,
            model=cfg.model,
            latency_ms=int((time.time() - started) * 1000),
            raw={"usage": usage},
        )

    # ── Embedding ─────────────────────────────────────────────────
    @classmethod
    async def embed(cls, texts: List[str], model: Optional[str] = None) -> List[List[float]]:
        """
        批量向量化（Ollama /api/embed，兼容旧版 /api/embeddings 与 OpenAI 兼容接口）
        单批上限由调用方控制（建议 ≤ 32 条），失败抛 LLMError。
        """
        if not texts:
            return []
        provider = (settings.AI_EMBED_PROVIDER or "ollama").lower()
        base_url = settings.AI_EMBED_BASE_URL.rstrip("/")
        embed_model = model or settings.AI_EMBED_MODEL
        _validate_url(base_url)

        if provider == "ollama":
            async with httpx.AsyncClient(timeout=60.0) as client:
                try:
                    resp = await client.post(
                        f"{base_url}/api/embed",
                        json={"model": embed_model, "input": texts},
                    )
                    if resp.status_code == 200:
                        vectors = resp.json().get("embeddings") or []
                        if len(vectors) == len(texts):
                            return [[float(x) for x in v] for v in vectors]
                except httpx.HTTPError as e:
                    logger.warning(f"Ollama /api/embed 失败，尝试旧接口: {e}")

                # 旧版逐条接口
                out: List[List[float]] = []
                for text in texts:
                    resp = await client.post(
                        f"{base_url}/api/embeddings",
                        json={"model": embed_model, "prompt": text},
                    )
                    resp.raise_for_status()
                    out.append([float(x) for x in resp.json().get("embedding") or []])
                return out

        # OpenAI 兼容 embedding
        if not settings.AI_API_KEY:
            raise LLMError("未配置 AI_API_KEY，无法调用云端 embedding")
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{base_url}/embeddings",
                json={"model": embed_model, "input": texts},
                headers={"Authorization": f"Bearer {settings.AI_API_KEY}"},
            )
            resp.raise_for_status()
            data = resp.json().get("data") or []
            return [[float(x) for x in item.get("embedding") or []] for item in data]

    # ── 健康检查 ──────────────────────────────────────────────────
    @classmethod
    async def health(cls) -> Dict[str, Any]:
        cfg = LLMConfig.from_settings()
        info: Dict[str, Any] = {
            "provider": cfg.provider,
            "model": cfg.model,
            "base_url": cfg.base_url,
            "available": False,
            "models": [],
            "embedding": {"model": settings.AI_EMBED_MODEL, "available": False},
        }
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                if cfg.is_ollama:
                    resp = await client.get(f"{cfg.base_url}/api/tags")
                    resp.raise_for_status()
                    names = [m.get("name") for m in resp.json().get("models", [])]
                    info["models"] = names
                    info["available"] = cfg.model in names or any(
                        n and n.split(":")[0] == cfg.model.split(":")[0] for n in names
                    )
                    info["embedding"]["available"] = any(
                        n and n.split(":")[0] == settings.AI_EMBED_MODEL.split(":")[0] for n in names
                    )
                    info["fallback_model"] = settings.AI_FALLBACK_MODEL
                else:
                    resp = await client.get(
                        f"{cfg.base_url}/models",
                        headers={"Authorization": f"Bearer {cfg.api_key}"},
                    )
                    info["available"] = resp.status_code == 200
                    if resp.status_code == 200:
                        info["models"] = [m.get("id") for m in resp.json().get("data", [])][:50]
        except Exception as e:  # noqa: BLE001 - 健康检查不抛
            info["error"] = re.sub(r"sk-[A-Za-z0-9_\-]{8,}", "sk-***", str(e))[:200]
        return info
