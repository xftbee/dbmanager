"""
诊断 Agent（P2 核心）

把「平台已有的只读运维能力」包装成工具，让 LLM 按需调用，形成
    question → (think → tool → observe) × N → 结构化诊断报告
的闭环。模型只负责「选工具 + 组织结论」，所有事实来自工具返回，避免幻觉。

协议
----
JSON 协议（默认，Ollama 本地模型友好）
    {"thought": "...", "tool": "get_lock_waits", "arguments": {"instance_id": 1}}
    {"thought": "...", "final": true}
native 协议（云端模型）
    走 OpenAI function calling，tool_calls → 执行 → 以 user 角色回灌 observation

兜底
----
1. 工具异常 → 以 {"error": "..."} 回灌，不中断诊断。
2. LLM 全程不可用 → 返回规则化报告（健康分 + 告警 + 指标），status=failed 但仍有内容。
3. 轮数用尽 → 用已有 observation 强制生成结论，status=partial。
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from models.ai import AIDiagnosisReport
from models.user import User
from services.ai_conversation_service import AIConversationService
from services.aiops_tools import AITools, ToolContext
from services.instance_service import InstanceService
from services.llm_provider import LLMConfig, LLMError, LLMProvider, extract_json
from services.rag_service import RAGService

logger = logging.getLogger(__name__)

LEVELS = {"critical", "warning", "info"}


def _system_prompt(instance_hint: str, max_steps: int) -> str:
    return f"""你是 DBManager 平台的资深数据库 SRE，负责对数据库实例做故障诊断与根因分析。

【当前环境】
{instance_hint}
现在时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}

【工作方式】
每一轮你只做一件事，并且必须只输出**一个 JSON 对象**（不要 markdown 代码块、不要任何解释文字）：
- 需要更多事实：{{"thought": "为什么需要这份数据", "tool": "工具名", "arguments": {{...}}}}
- 信息已经足够：{{"thought": "结论要点", "final": true}}

【硬性约束】
1. 只能依据工具返回的事实下结论，严禁臆造指标数值、表名、SQL、时间点。
2. 同一个工具不要重复调用，确有需要最多两次；已有数据足够就立刻 final。
3. 最多 {max_steps} 轮工具调用，之后必须输出 final。
4. 你只能读取数据，不能执行任何变更；处置建议会由人工审批后执行。
5. 工具返回 error 时，换工具或基于已有信息给结论，并在结论里说明"哪些数据缺失"。
6. 一次最多调用一个工具。
7. 如果用户问题包含多个子问题（例如既问慢查询又问锁等待），必须分别调用对应工具取数核实，
   不能只凭健康分或单一指标推断。
8. 涉及"从库延迟 / 集群一起报警 / 多个实例同时异常"时，先用 get_topology 看上下游关系：
   问题可能不在本实例，而在它的主库或同集群成员。

【可用工具】
{AITools.manifest()}
"""


FINAL_PROMPT = """基于以上全部工具观测结果，输出最终的诊断报告。

只输出一个 JSON 对象，结构如下（字段不可省略，无内容用空数组）：
{
  "summary": "一到两句话的核心结论，必须包含关键数字",
  "level": "critical | warning | info",
  "confidence": 0.0 到 1.0 的数字,
  "root_causes": [
    {"cause": "根因描述", "confidence": 0.0-1.0, "evidence": ["支撑该结论的具体数据"]}
  ],
  "evidence": [{"source": "工具名或数据来源", "detail": "关键数据"}],
  "actions": [
    {"title": "动作标题", "action_type": "kill_session|create_index|analyze_table|update_param|archive_data|collect_stats|custom_sql",
     "risk_level": "low|medium|high|critical", "command": "具体 SQL 或参数（无则为空串）", "rationale": "为什么做"}
  ],
  "timeline": [{"ts": "时间点或相对时间", "event": "发生了什么"}]
}

要求：
- root_causes 按可能性从高到低排序，最多 3 条；证据必须来自工具返回值。
- actions 最多 3 条，只写"能解决问题的动作"；涉及变更的必须标 high/critical 风险。
- 如果数据不足以定位根因，summary 要直说"数据不足"，confidence 给 0.3 以下，不要编造。
"""


class DiagnosisAgent:

    # ── 对外入口 ──────────────────────────────────────────────────
    @classmethod
    async def diagnose(
        cls,
        db: AsyncSession,
        user: User,
        question: str,
        instance_id: Optional[int] = None,
        conversation_id: Optional[int] = None,
        persist: bool = True,
        ai_config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        started = time.time()
        ctx = ToolContext(db, user, instance_id)
        instance_hint = "未绑定具体实例；如需实例相关数据，先调用 list_instances 再指定 instance_id。"
        inst = None
        if instance_id:
            try:
                inst = await ctx.ensure_access(instance_id)
                instance_hint = (
                    f"目标实例：id={inst.id}，名称={inst.name}，类型={inst.db_type}，"
                    f"地址={inst.host}:{inst.port}"
                )
            except Exception as e:  # noqa: BLE001
                instance_hint = f"实例 {instance_id} 校验失败：{e}"

        cfg = LLMConfig.from_dict(ai_config)
        messages: List[Dict[str, Any]] = [
            {"role": "system", "content": _system_prompt(instance_hint, settings.AI_DIAGNOSIS_MAX_STEPS)},
        ]

        # RAG：先把知识库中相关手册注入，减少模型瞎猜
        try:
            knowledge = await RAGService.context_for(
                db, question, db_type=getattr(inst, "db_type", None), top_k=3
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"RAG 检索失败（不影响诊断）: {e}")
            knowledge = ""
        if knowledge:
            messages.append({
                "role": "system",
                "content": f"以下是平台知识库中可能相关的资料，可作为判据参考，但不要直接照抄：\n{knowledge}",
            })
        messages.append({"role": "user", "content": question})

        status = "completed"
        error_msg: Optional[str] = None
        steps = 0

        try:
            for step in range(1, settings.AI_DIAGNOSIS_MAX_STEPS + 1):
                steps = step
                res = await LLMProvider.chat(messages, tools=AITools.specs(), json_mode=True, config=cfg)
                decision, called = await cls._handle_turn(res, ctx, messages, step, cfg)
                if decision == "final" or not called:
                    break
            else:
                status = "partial"
        except LLMError as e:
            logger.warning(f"诊断 LLM 失败: {e}")
            status = "failed"
            error_msg = str(e)[:400]
        except Exception as e:  # noqa: BLE001
            logger.error(f"诊断异常: {e}", exc_info=True)
            status = "failed"
            error_msg = f"诊断过程异常: {e}"[:400]

        # 结论生成（失败/超轮次时用规则兜底）
        report: Dict[str, Any]
        if status == "failed":
            report = await cls._fallback_report(ctx, question, error_msg or "")
        else:
            report = await cls._synthesize(messages, cfg, question)
            if status == "partial":
                report["summary"] = (report.get("summary") or "") + "（工具轮数用尽，结论基于已采集数据）"

        duration = int((time.time() - started) * 1000)
        report.update({
            "instance_id": instance_id,
            "model": cfg.model,
            "provider": cfg.provider,
            "steps": steps,
            "tool_calls": ctx.calls,
            "duration_ms": duration,
            "status": status,
            "error": error_msg,
            "question": question,
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "conversation_id": conversation_id,
        })

        # 会话落库（可选）
        if conversation_id:
            try:
                await AIConversationService.append_message(
                    db, conversation_id, "assistant",
                    content=report.get("summary") or "",
                    model=cfg.model, latency_ms=duration,
                )
            except Exception as e:  # noqa: BLE001
                logger.warning(f"诊断结果写入会话失败: {e}")

        if persist:
            row = await cls._persist(db, user, report)
            report["report_id"] = row.id

        return report

    # ── 单轮处理 ──────────────────────────────────────────────────
    @classmethod
    async def _handle_turn(
        cls,
        res: Any,
        ctx: ToolContext,
        messages: List[Dict[str, Any]],
        step: int,
        cfg: LLMConfig,
    ) -> tuple:
        """返回 (decision, called_tool)"""
        # native tool calling
        if res.tool_calls:
            calls = res.tool_calls[:1]
            tc = calls[0]
            name = tc.get("name") or ""
            args = tc.get("arguments") or {}
            result = await AITools.call(ctx, name, args)
            messages.append({"role": "assistant", "content": f"调用工具 {name}"})
            messages.append({
                "role": "user",
                "content": f"[工具结果] {name}\n{AITools.summarise(result, settings.AI_TOOL_RESULT_MAX_CHARS)}\n"
                           f"（剩余可用轮数 {settings.AI_DIAGNOSIS_MAX_STEPS - step}，足够则输出 final）",
            })
            return "tool", True

        # JSON 协议
        obj = extract_json(res.content or "")
        if not obj:
            # 模型没给合法 JSON：把原文回灌一次，要求按格式重答
            if (res.content or "").strip():
                messages.append({"role": "assistant", "content": (res.content or "")[:800]})
                messages.append({
                    "role": "user",
                    "content": '你的输出不是合法 JSON。请只输出 {"thought": "...", "tool": "...", "arguments": {...}} 或 {"thought": "...", "final": true}',
                })
                return "retry", False
            return "final", False

        # 模型直接给结论（部分模型会跳过 final 标志直接写总结）
        if obj.get("final") or (not obj.get("tool") and (obj.get("summary") or obj.get("answer"))):
            messages.append({"role": "assistant", "content": json.dumps(obj, ensure_ascii=False)[:1500]})
            return "final", False

        name = str(obj.get("tool") or "").strip()
        if not name:
            messages.append({"role": "assistant", "content": json.dumps(obj, ensure_ascii=False)[:1500]})
            messages.append({"role": "user", "content": '缺少 tool 字段。请输出 {"thought": "...", "tool": "<工具名>", "arguments": {...}} 或 {"thought": "...", "final": true}'})
            return "retry", False

        args = obj.get("arguments") or {}
        if isinstance(args, str):
            args = extract_json(args) or {}
        if not isinstance(args, dict):
            args = {}
        result = await AITools.call(ctx, name, args)
        messages.append({"role": "assistant", "content": json.dumps(obj, ensure_ascii=False)[:1500]})
        messages.append({
            "role": "user",
            "content": f"[工具结果] {name}\n{AITools.summarise(result, settings.AI_TOOL_RESULT_MAX_CHARS)}\n"
                       f"（剩余可用轮数 {settings.AI_DIAGNOSIS_MAX_STEPS - step}，足够则输出 final）",
        })
        return "tool", True

    # ── 结论合成 ──────────────────────────────────────────────────
    @classmethod
    async def _synthesize(cls, messages: List[Dict[str, Any]], cfg: LLMConfig, question: str) -> Dict[str, Any]:
        try:
            res = await LLMProvider.chat(
                messages + [{"role": "user", "content": FINAL_PROMPT}],
                json_mode=True,
                config=cfg,
            )
            obj = extract_json(res.content or "") or {}
        except LLMError as e:
            logger.warning(f"结论合成失败: {e}")
            obj = {}

        if not obj:
            return {
                "summary": "模型未能生成结构化结论，请查看工具调用轨迹中的原始数据。",
                "level": "info", "confidence": 0.0,
                "root_causes": [], "evidence": [], "actions": [], "timeline": [],
            }

        level = str(obj.get("level") or "info").lower()
        try:
            confidence = float(obj.get("confidence") or 0)
        except (TypeError, ValueError):
            confidence = 0.0
        return {
            "summary": str(obj.get("summary") or "")[:2000],
            "level": level if level in LEVELS else "info",
            "confidence": max(0.0, min(1.0, confidence)),
            "root_causes": cls._norm_root_causes(obj.get("root_causes")),
            "evidence": cls._norm_evidence(obj.get("evidence")),
            "actions": cls._norm_actions(obj.get("actions")),
            "timeline": cls._norm_timeline(obj.get("timeline")),
        }

    @staticmethod
    def _norm_root_causes(raw: Any) -> List[Dict[str, Any]]:
        out = []
        for item in (raw or [])[:3]:
            if isinstance(item, str):
                out.append({"cause": item[:500], "confidence": 0.5, "evidence": []})
                continue
            if not isinstance(item, dict):
                continue
            try:
                conf = float(item.get("confidence") or 0.5)
            except (TypeError, ValueError):
                conf = 0.5
            ev = item.get("evidence") or []
            out.append({
                "cause": str(item.get("cause") or "")[:500],
                "confidence": max(0.0, min(1.0, conf)),
                "evidence": [str(e)[:300] for e in ev][:5] if isinstance(ev, list) else [str(ev)[:300]],
            })
        return [c for c in out if c["cause"]]

    @staticmethod
    def _norm_evidence(raw: Any) -> List[Dict[str, str]]:
        out = []
        for item in (raw or [])[:10]:
            if isinstance(item, str):
                out.append({"source": "observation", "detail": item[:400]})
            elif isinstance(item, dict):
                out.append({
                    "source": str(item.get("source") or "")[:80],
                    "detail": str(item.get("detail") or "")[:400],
                })
        return [e for e in out if e["source"] or e["detail"]]

    @staticmethod
    def _norm_actions(raw: Any) -> List[Dict[str, Any]]:
        from services.remediation_service import RemediationService
        out = []
        for item in (raw or [])[:3]:
            if isinstance(item, str):
                item = {"title": item}
            if not isinstance(item, dict):
                continue
            action_type = str(item.get("action_type") or "custom_sql")
            if action_type not in RemediationService.ACTION_TYPES:
                action_type = "custom_sql"
            risk = str(item.get("risk_level") or RemediationService.default_risk(action_type)).lower()
            if risk not in ("low", "medium", "high", "critical"):
                risk = RemediationService.default_risk(action_type)
            out.append({
                "title": str(item.get("title") or "")[:200],
                "action_type": action_type,
                "risk_level": risk,
                "command": str(item.get("command") or "")[:1000],
                "rationale": str(item.get("rationale") or "")[:500],
            })
        return [a for a in out if a["title"]]

    @staticmethod
    def _norm_timeline(raw: Any) -> List[Dict[str, str]]:
        out = []
        for item in (raw or [])[:10]:
            if isinstance(item, dict):
                out.append({
                    "ts": str(item.get("ts") or "")[:40],
                    "event": str(item.get("event") or "")[:300],
                })
        return [t for t in out if t["event"]]

    # ── 规则兜底报告 ──────────────────────────────────────────────
    @classmethod
    async def _fallback_report(cls, ctx: ToolContext, question: str, error: str) -> Dict[str, Any]:
        """LLM 不可用时，用健康分 + 告警拼一份可读报告，至少不空手而归"""
        evidence: List[Dict[str, str]] = []
        level = "info"
        summary_bits: List[str] = []

        health = await AITools.call(ctx, "get_instance_health", {})
        if isinstance(health, dict) and not health.get("error"):
            score = health.get("score")
            lvl = health.get("level")
            summary_bits.append(f"健康分 {score}（{lvl}）")
            if lvl == "critical":
                level = "critical"
            elif lvl == "warn" and level != "critical":
                level = "warning"
            bad = [d for d in health.get("dimensions", []) if (d.get("score") or 100) < 100]
            for d in bad[:3]:
                evidence.append({"source": "get_instance_health",
                                 "detail": f"{d.get('name')} 得分 {d.get('score')}：{d.get('reason')}"})

        alerts = await AITools.call(ctx, "list_recent_alerts", {"hours": 24})
        if isinstance(alerts, dict) and alerts.get("count"):
            summary_bits.append(f"近 24h 告警 {alerts['count']} 条")
            for ev in (alerts.get("events") or [])[:3]:
                evidence.append({"source": "list_recent_alerts",
                                 "detail": f"{ev.get('level')} {ev.get('metric')}={ev.get('value')} @ {ev.get('fired_at')}"})
            if level == "info":
                level = "warning"

        return {
            "summary": ("AI 模型不可用（" + (error or "未知原因") + "），已退回规则化诊断：" +
                        "；".join(summary_bits) + ("。" if summary_bits else "暂无数据。")),
            "level": level,
            "confidence": 0.2,
            "root_causes": [],
            "evidence": evidence,
            "actions": [],
            "timeline": [],
        }

    # ── 落库 ──────────────────────────────────────────────────────
    @staticmethod
    async def _persist(db: AsyncSession, user: User, report: Dict[str, Any]) -> AIDiagnosisReport:
        row = AIDiagnosisReport(
            instance_id=report.get("instance_id"),
            conversation_id=report.get("conversation_id"),
            question=report.get("question") or "",
            summary=report.get("summary"),
            root_causes=json.dumps(report.get("root_causes") or [], ensure_ascii=False),
            evidence=json.dumps(report.get("evidence") or [], ensure_ascii=False),
            actions=json.dumps(report.get("actions") or [], ensure_ascii=False),
            timeline=json.dumps(report.get("timeline") or [], ensure_ascii=False),
            level=report.get("level") or "info",
            confidence=float(report.get("confidence") or 0),
            model=report.get("model"),
            steps=int(report.get("steps") or 0),
            tool_calls_count=len(report.get("tool_calls") or []),
            duration_ms=int(report.get("duration_ms") or 0),
            status=report.get("status") or "completed",
            error=report.get("error"),
            created_by=user.id if user else None,
        )
        db.add(row)
        await db.flush()
        return row
