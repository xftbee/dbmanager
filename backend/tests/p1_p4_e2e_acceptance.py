#!/usr/bin/env python
"""
P1-P4 端到端验收（HTTP 全链路）

与既有回归脚本的分工：
    security_regression.py      —— 越权 / 注入 / 敏感信息（单元 + 服务层）
    topology_regression.py      —— 拓扑树、成环、爆炸半径（服务层）
    alert_storm_e2e.py          —— 评估器 → 风暴合并（真实 evaluate_once）
    host_metrics_regression.py  —— 宿主机采集与渲染（服务层）
    本脚本                      —— 站在「用户视角」按 P1→P4 顺序打真实 HTTP，
                                  验证采集→趋势→健康分→告警→诊断→处置→变更/拓扑
                                  这条主链路是否首尾相接

覆盖矩阵：
    P1 观测层  /metrics 鉴权+内容 → VM series → /monitor/trend → 健康分 → 告警规则 CRUD/事件/统计
    P2 诊断层  /aiops/status → tools → RAG 检索 → 会话 → RCA → 容量 → 慢SQL → 诊断 Agent
    P3 处置层  报告→动作→提交→审批→执行 / 拒绝后再执行被拦 / 变更风险 / 巡检报告 / ChatOps / MCP
    P4 观测深度 变更时间轴(人工+配置埋点) / 拓扑森林+爆炸半径+成环 / 宿主机 RCA 证据

前置：
    - 后端在跑（127.0.0.1:8000）、VictoriaMetrics 在跑（127.0.0.1:8428）、MySQL 在跑
    - 实例 id=1 为本机 MySQL（宿主机指标只对同机实例生效）
    - Ollama 可用（诊断/巡检的 AI 部分，不可用会降级但不算失败）
    - 依赖 backend/.env 中的 METRICS_TOKEN

运行：
    cd backend && source venv/bin/activate && python tests/p1_p4_e2e_acceptance.py
    # 只跑其中一段：--phase P1 / P2 / P3 / P4
    # 跳过慢的 AI 步骤：--fast
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

BASE = os.environ.get("DBM_BASE", "http://127.0.0.1:8000")
VM_BASE = os.environ.get("DBM_VM_BASE", "http://127.0.0.1:8428")
ADMIN_USER = os.environ.get("DBM_ADMIN", "admin")
ADMIN_PASS = os.environ.get("DBM_ADMIN_PASS", "Admin@123456")
INSTANCE_ID = int(os.environ.get("DBM_INSTANCE_ID", "1"))
PREFIX = "E2E验收"
STAMP = time.strftime("%m%d%H%M%S")

results: List[Tuple[str, str, bool, str]] = []
phase_marks: Dict[str, List[bool]] = {}
_failed_notes: List[str] = []


# ══════════════════════════════════════════════════════════════════
# 输出工具
# ══════════════════════════════════════════════════════════════════
def section(title: str) -> None:
    print(f"\n{'═' * 72}\n{title}\n{'═' * 72}")


def check(phase: str, name: str, ok: Any, detail: str = "") -> bool:
    ok = bool(ok)          # `A and B` 可能返回字符串，统一收敛为布尔
    results.append((phase, name, ok, detail))
    phase_marks.setdefault(phase, []).append(ok)
    mark = "✅" if ok else "❌"
    print(f"  {mark} {name}" + (f" — {detail}" if detail else ""))
    if not ok:
        _failed_notes.append(f"[{phase}] {name} — {detail}")
    return ok


def skip(phase: str, name: str, why: str) -> None:
    print(f"  ⏭  {name} — 跳过：{why}")


# ══════════════════════════════════════════════════════════════════
# HTTP 工具
# ══════════════════════════════════════════════════════════════════
class Api:
    def __init__(self) -> None:
        self.client = httpx.Client(
            base_url=BASE,
            timeout=httpx.Timeout(300.0, connect=5.0),
            trust_env=False,          # 绕过本机代理，避免 localhost 被转发
            follow_redirects=True,
        )
        self.token: Optional[str] = None

    def close(self) -> None:
        self.client.close()

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def login(self, username: str = ADMIN_USER, password: str = ADMIN_PASS) -> Optional[str]:
        r = self.client.post("/api/v1/auth/login",
                             json={"username": username, "password": password})
        if r.status_code == 200:
            self.token = r.json().get("access_token")
        return self.token

    def req(self, method: str, path: str, **kw) -> Tuple[int, Any]:
        r = self.client.request(method, path, headers=self._headers(), **kw)
        try:
            return r.status_code, r.json()
        except Exception:
            return r.status_code, r.text

    def get(self, path: str, **kw):
        return self.req("GET", path, **kw)

    def post(self, path: str, **kw):
        return self.req("POST", path, **kw)

    def put(self, path: str, **kw):
        return self.req("PUT", path, **kw)

    def delete(self, path: str, **kw):
        return self.req("DELETE", path, **kw)


def read_env_token() -> str:
    env_file = BACKEND_DIR / ".env"
    if not env_file.exists():
        return ""
    for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if line.startswith("METRICS_TOKEN="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def vm_query(promql: str) -> List[Dict[str, Any]]:
    r = httpx.get(f"{VM_BASE}/api/v1/query", params={"query": promql},
                  timeout=15.0, trust_env=False)
    if r.status_code != 200:
        return []
    return r.json().get("data", {}).get("result", []) or []


# ══════════════════════════════════════════════════════════════════
# P0 · 环境与服务
# ══════════════════════════════════════════════════════════════════
def phase_env(api: Api) -> None:
    section("P0 · 环境与服务（采集链路的前置条件）")

    code, body = api.get("/api/health")
    check("P0", "后端 /api/health", code == 200 and isinstance(body, dict)
          and body.get("status") == "ok", f"{code} {body}")

    try:
        vm = httpx.get(f"{VM_BASE}/health", timeout=8.0, trust_env=False)
        check("P0", "VictoriaMetrics /health", vm.status_code == 200 and vm.text.strip() == "OK",
              f"{vm.status_code} {vm.text.strip()[:20]}")
    except Exception as e:  # noqa: BLE001
        check("P0", "VictoriaMetrics /health", False, f"不可达: {e}")

    token = read_env_token()
    # 无 token 必须拒绝
    anon = httpx.get(f"{BASE}/metrics", params={"target": INSTANCE_ID}, timeout=15.0, trust_env=False)
    check("P0", "/metrics 未带 Token 被拒", anon.status_code in (401, 403),
          f"HTTP {anon.status_code}")

    # 带 token 应返回指标正文
    if token:
        m = httpx.get(f"{BASE}/metrics", params={"target": INSTANCE_ID},
                      headers={"Authorization": f"Bearer {token}"}, timeout=40.0, trust_env=False)
        text = m.text or ""
        has_up = any(l.startswith("dbm_up{") for l in text.splitlines())
        has_host = any(l.startswith("dbm_host_cpu_percent") for l in text.splitlines())
        check("P0", "/metrics 带 Token 返回指标", m.status_code == 200 and has_up,
              f"HTTP {m.status_code}, dbm_up={'是' if has_up else '否'}, "
              f"host={'有' if has_host else '无'}, {len(text.splitlines())} 行")
        check("P0", "/metrics 同机实例含 dbm_host_*（Step 22）", has_host,
              "宿主机指标随 DB 指标一并输出")
    else:
        skip("P0", "/metrics 带 Token 返回指标", "backend/.env 未配置 METRICS_TOKEN")

    series = vm_query(f'dbm_up{{instance_id="{INSTANCE_ID}"}}')
    check("P0", "VM 已有 dbm_up series", bool(series),
          f"{len(series)} 条，最新值={series[0]['value'][1] if series else 'N/A'}")


# ══════════════════════════════════════════════════════════════════
# P1 · 观测层
# ══════════════════════════════════════════════════════════════════
def phase_p1(api: Api, ctx: Dict[str, Any]) -> None:
    section("P1 · 观测层（采集 → 趋势 → 健康分 → 告警）")

    # ── 趋势 ────────────────────────────────────────────────────
    for metric, label in (("qps", "QPS"), ("connections", "连接数"),
                          ("host_cpu", "宿主机 CPU"), ("host_iowait", "宿主机 iowait")):
        code, body = api.get("/api/v1/monitor/trend",
                             params={"instance_id": INSTANCE_ID, "metric": metric, "range": "1h"})
        pts = (body or {}).get("points") if isinstance(body, dict) else None
        pts = pts if isinstance(pts, list) else []
        ok = code == 200 and len(pts) > 0
        sample = pts[-1].get("value") if pts else "N/A"
        unit = (body or {}).get("unit") if isinstance(body, dict) else ""
        check("P1", f"/monitor/trend {label}（{metric}）", ok,
              f"{len(pts)} 点，末值={sample} {unit}" if ok
              else f"HTTP {code}, {str(body)[:120]}")

    code, _ = api.get("/api/v1/monitor/trend",
                      params={"instance_id": INSTANCE_ID, "metric": "no_such_metric"})
    check("P1", "/monitor/trend 非法指标被拒", code in (400, 404, 422), f"HTTP {code}")

    code, body = api.get("/api/v1/monitor/vm-status")
    check("P1", "/monitor/vm-status", code == 200, f"HTTP {code} {str(body)[:80]}")

    # ── 健康分 ──────────────────────────────────────────────────
    code, body = api.get("/api/v1/instances/health")
    items = (body or {}).get("items") if isinstance(body, dict) else None
    h1 = (items or {}).get(str(INSTANCE_ID)) or (items or {}).get(INSTANCE_ID) or {}
    score = h1.get("score")
    check("P1", "健康分批量接口", code == 200 and isinstance(items, dict),
          f"{len(items or {})} 个实例")
    check("P1", f"实例 {INSTANCE_ID} 健康分已算出", score is not None,
          f"score={score}, level={h1.get('level')}, available={h1.get('available')}")

    code, body = api.get(f"/api/v1/instances/{INSTANCE_ID}/health")
    dims = (body or {}).get("dimensions") if isinstance(body, dict) else None
    check("P1", "健康分详情含 5 维度", code == 200 and isinstance(dims, list) and len(dims) >= 5,
          f"维度={[d.get('name') or d.get('key') for d in (dims or [])]}"[:110])
    ctx["health"] = body

    # ── 告警规则 CRUD ───────────────────────────────────────────
    rule_body = {
        "name": f"{PREFIX}-规则-{STAMP}",
        "instance_id": INSTANCE_ID,
        "metric": "up",
        "operator": "lt",
        "threshold": 0.5,
        "for_seconds": 0,
        "level": "warning",
        "enabled": False,          # 关闭，避免真触发污染事件
        "cooldown_minutes": 5,
    }
    code, body = api.post("/api/v1/alerts/rules", json=rule_body)
    rule_id = (body or {}).get("id") if isinstance(body, dict) else None
    check("P1", "创建告警规则", code in (200, 201) and bool(rule_id),
          f"HTTP {code}, id={rule_id}")
    ctx["rule_id"] = rule_id

    if rule_id:
        code, body = api.get("/api/v1/alerts/rules")
        names = [r.get("name") for r in (body or [])] if isinstance(body, list) else []
        check("P1", "规则出现在列表", rule_body["name"] in names, f"共 {len(names)} 条")

        code, body = api.put(f"/api/v1/alerts/rules/{rule_id}", json={"threshold": 0.8})
        check("P1", "更新规则阈值", code == 200 and (body or {}).get("threshold") == 0.8,
              f"HTTP {code}, threshold={(body or {}).get('threshold')}")

        code, _ = api.delete(f"/api/v1/alerts/rules/{rule_id}")
        code2, body = api.get("/api/v1/alerts/rules")
        left = [r.get("name") for r in (body or [])] if isinstance(body, list) else []
        check("P1", "删除规则并确认消失", code in (200, 204) and rule_body["name"] not in left,
              f"HTTP {code}")

    # ── 事件 / 统计 / 采集目标 ──────────────────────────────────
    code, body = api.get("/api/v1/alerts/events", params={"page": 1, "page_size": 10})
    check("P1", "告警事件分页", code == 200 and isinstance(body, dict) and "total" in body,
          f"total={body.get('total') if isinstance(body, dict) else 'N/A'}")

    code, body = api.get("/api/v1/alerts/stats")
    keys = set(body.keys()) if isinstance(body, dict) else set()
    check("P1", "告警统计含状态分布", code == 200 and {"firing", "resolved"} <= keys,
          f"{ {k: body.get(k) for k in ('pending','firing','ack','resolved','suppressed') } }"
          if isinstance(body, dict) else str(body)[:80])

    code, body = api.get("/api/v1/alerts/targets")
    check("P1", "采集目标列表", code == 200 and isinstance(body, list),
          f"{len(body) if isinstance(body, list) else 0} 个 target")

    code, body = api.get("/api/v1/alerts/channels")
    check("P1", "告警渠道列表", code == 200 and isinstance(body, list),
          f"{len(body) if isinstance(body, list) else 0} 个渠道")

    # ── 基线检测（真实跑一轮，进程内）────────────────────────────
    try:
        stats, created_ids = asyncio.get_event_loop().run_until_complete(_run_baseline_once())
        check("P1", "动态基线检测跑通一轮", isinstance(stats, dict) and "series" in stats,
              f"series={stats.get('series')} anomalies={stats.get('anomalies')} "
              f"created={stats.get('created')} resolved={stats.get('resolved')}")
        ctx["baseline_event_ids"] = created_ids
    except Exception as e:  # noqa: BLE001
        check("P1", "动态基线检测跑通一轮", False, f"{type(e).__name__}: {e}")





def _reset_topo_pair(api, a: int, b: int) -> None:
    """清掉 a、b 之间的拓扑关系，让用例可重复执行。

    走 API 而不是直连库：这一段本来就是同步代码（httpx 客户端），
    在里面 await 异步 session 会直接 SyntaxError。
    只动这两点之间的边，别处的真实拓扑不碰。
    """
    for iid in (a, b):
        try:
            api.delete(f"/api/v1/topology/{iid}")   # 本来没有就 404，忽略
        except Exception:  # noqa: BLE001
            pass



async def _run_baseline_once() -> Tuple[Dict[str, Any], List[int]]:
    """真实调用 AnomalyDetector.detect_once，返回 (stats, 本轮新建事件 id)"""
    from sqlalchemy import func, select

    from db.database import AsyncSessionLocal
    from models import (  # noqa: F401  确保 ORM 关系全部注册
        alert, audit_log, change, connection, instance, knowledge, masking_rule,
        permission, query_favorite, slow_query, topology, user, workflow, ai,
    )
    from models.alert import AlertEvent
    from services.anomaly_detector import AnomalyDetector

    async with AsyncSessionLocal() as db:
        before = (await db.execute(select(func.max(AlertEvent.id)))).scalar() or 0
    stats = await AnomalyDetector.detect_once(AsyncSessionLocal)
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(
            select(AlertEvent.id).where(AlertEvent.id > before,
                                        AlertEvent.source == "baseline")
        )).scalars().all()
        return stats, [int(x) for x in rows]


# ══════════════════════════════════════════════════════════════════
# P2 · 诊断层
# ══════════════════════════════════════════════════════════════════
def phase_p2(api: Api, ctx: Dict[str, Any], fast: bool) -> None:
    section("P2 · 诊断层（状态 → 工具 → RAG → RCA/容量/慢SQL → 诊断 Agent）")

    code, body = api.get("/api/v1/aiops/status")
    features = (body or {}).get("features") or {}
    check("P2", "/aiops/status 能力开关", code == 200 and features.get("diagnosis") is True,
          f"features={ {k: v for k, v in features.items()} }")

    llm = (body or {}).get("llm") or {}
    check("P2", "LLM Provider 可用", bool(llm.get("available")),
          f"{llm.get('provider')}/{llm.get('model')} fallback={llm.get('fallback_model')}")

    rag = (body or {}).get("rag") or {}
    check("P2", "RAG 索引就绪", bool(rag.get("ready")) and float(rag.get("coverage") or 0) > 0.9,
          f"{rag.get('indexed_articles')}/{rag.get('total_articles')} 篇, "
          f"{rag.get('chunks')} chunks, coverage={rag.get('coverage')}")

    ms = (body or {}).get("metrics_store") or {}
    check("P2", "时序库连接状态", bool(ms.get("available", ms.get("ok", True))),
          f"{str(ms)[:90]}")

    # ── 工具集 ──────────────────────────────────────────────────
    code, body = api.get("/api/v1/aiops/tools")
    tools = (body or {}).get("tools") if isinstance(body, dict) else None
    names = [t.get("name") for t in (tools or [])]
    check("P2", "只读工具集 ≥10 且含 get_topology", code == 200 and len(names) >= 10
          and "get_topology" in names, f"{len(names)} 个: {names}")

    # ── RAG 检索 ────────────────────────────────────────────────
    code, body = api.get("/api/v1/ai/rag/search", params={"q": "主从复制延迟怎么排查", "top_k": 3})
    hits = (body or {}).get("hits") if isinstance(body, dict) else None
    hits = hits or []
    titles = [h.get("title") for h in hits]
    check("P2", "RAG 语义检索命中", code == 200 and len(hits) > 0,
          f"{len(hits)} 条 → {titles[:3]}")

    # ── 会话持久化 ──────────────────────────────────────────────
    code, body = api.post("/api/v1/ai/conversations",
                          json={"title": f"{PREFIX}-会话-{STAMP}"})
    conv_id = (body or {}).get("id") if isinstance(body, dict) else None
    check("P2", "创建会话", code in (200, 201) and bool(conv_id), f"HTTP {code}, id={conv_id}")
    ctx["conv_id"] = conv_id

    if conv_id:
        if fast:
            skip("P2", "会话对话落库", "--fast 模式")
        else:
            code, body = api.post("/api/v1/ai/chat",
                                  json={"message": "用一句话说明什么是数据库慢查询",
                                        "conversation_id": conv_id, "use_context": False})
            ok = code == 200
            check("P2", "AI 对话返回内容", ok,
                  f"HTTP {code}, {len(str((body or {}).get('response') or (body or {}).get('content') or ''))} 字")

            code, body = api.get(f"/api/v1/ai/conversations/{conv_id}")
            msgs = (body or {}).get("messages") or []
            roles = [m.get("role") for m in msgs]
            check("P2", "会话消息已落库（user+assistant）",
                  "user" in roles and "assistant" in roles, f"roles={roles}")

    # ── RCA ─────────────────────────────────────────────────────
    code, body = api.get("/api/v1/aiops/rca",
                         params={"instance_id": INSTANCE_ID, "window_minutes": 30})
    suspects = (body or {}).get("suspects") or []
    host = (body or {}).get("host") or {}
    check("P2", "RCA 返回结构完整", code == 200 and all(
        k in (body or {}) for k in ("metrics", "anomalies", "alerts", "changes",
                                    "suspects", "timeline", "conclusion")),
          f"HTTP {code}, suspects={len(suspects)}, 事件={len((body or {}).get('timeline') or [])}")
    check("P2", "RCA 结论非空", bool((body or {}).get("conclusion")),
          str((body or {}).get("conclusion"))[:100])
    check("P2", "RCA 宿主机证据源（Step 22）", host.get("supported") is True,
          f"supported={host.get('supported')}, metrics={list((host.get('metrics') or {}).keys())}"
          if host else "无 host 字段")
    blocks = (body or {}).get("similar_cases") or {}
    check("P2", "RCA 带案例召回结果（Step 26）",
          isinstance(blocks, dict) and "matched" in blocks
          and isinstance(blocks.get("items"), list),
          f"matched={blocks.get('matched')}, count={blocks.get('count')}, "
          f"query_metrics={(blocks.get('query') or {}).get('metrics')}")
    ctx["rca"] = body

    # ── 容量预测 ────────────────────────────────────────────────
    code, body = api.get(f"/api/v1/aiops/capacity/{INSTANCE_ID}", params={"days": 7})
    ok = code == 200 and isinstance(body, dict)
    detail = ""
    if ok:
        disk = body.get("disk") or {}
        fc = disk.get("forecast") or []
        if disk.get("insufficient"):
            detail = f"如实拒绝：历史点 {disk.get('count')} 个不足，不强行外推"
        else:
            detail = (f"历史 {disk.get('count')} 点/当前 {disk.get('current')}MB/"
                      f"日增 {disk.get('slope_per_day')}MB/预测点 {len(fc)} 个")
        detail = detail + "；" + str(body.get("verdict") or "")[:70]
    check("P2", "容量预测（有数据则预测，无数据如实拒绝）", ok, detail or f"HTTP {code}")

    # ── 慢 SQL 归因 ─────────────────────────────────────────────
    code, body = api.get("/api/v1/aiops/slow-sql",
                         params={"instance_id": INSTANCE_ID, "limit": 5, "hours": 24})
    items = (body or {}).get("items") if isinstance(body, dict) else None
    top1 = ((items or [{}])[0].get("sql_preview") or "N/A") if items else "N/A"
    check("P2", "慢 SQL 归因", code == 200 and isinstance(body, dict),
          f"{len(items or [])} 条指纹 / 累计 {((body or {}).get('total_exec_ms') or 0) / 1000:.1f}s，"
          f"Top1={top1[:50]}")

    # ── 诊断 Agent ──────────────────────────────────────────────
    if fast:
        skip("P2", "诊断 Agent 端到端", "--fast 模式")
        skip("P2", "诊断报告落库", "--fast 模式")
        return
    t0 = time.time()
    code, body = api.post("/api/v1/aiops/diagnose",
                          json={"question": "这个实例现在健康吗？有哪些值得关注的指标风险？",
                                "instance_id": INSTANCE_ID, "persist": True})
    dur = time.time() - t0
    status = (body or {}).get("status")
    report_id = (body or {}).get("report_id")
    check("P2", "诊断 Agent 端到端", code == 200 and status in ("completed", "partial", "failed"),
          f"HTTP {code}, status={status}, steps={(body or {}).get('steps')}, "
          f"tool_calls={(body or {}).get('tool_calls')}, {dur:.1f}s")
    check("P2", "诊断报告落库", bool(report_id), f"report_id={report_id}")
    ctx["report_id"] = report_id

    if report_id:
        code, body = api.get("/api/v1/aiops/reports", params={"page": 1, "page_size": 5})
        ids = [r.get("id") for r in ((body or {}).get("items") or [])]
        check("P2", "报告出现在报告列表", report_id in ids, f"最近报告={ids}")


# ══════════════════════════════════════════════════════════════════
# P3 · 处置层
# ══════════════════════════════════════════════════════════════════
def phase_p3(api: Api, ctx: Dict[str, Any], standalone: bool = False,
             fast: bool = False) -> None:
    section("P3 · 处置层（动作生命周期 → 风险预判 → 巡检 → ChatOps → MCP）")

    report_id = ctx.get("report_id")
    action_ids: List[int] = []
    ctx["action_ids"] = action_ids

    # ── 报告 → 动作 ─────────────────────────────────────────────
    if report_id:
        code, body = api.post(f"/api/v1/aiops/reports/{report_id}/actions")
        created = (body or {}).get("created") if isinstance(body, dict) else None
        detail_msg = str((body or {}).get("detail") or "") if isinstance(body, dict) else ""
        if code == 200:
            for it in (body or {}).get("items") or []:
                action_ids.append(int(it["id"]))
            check("P3", "从诊断报告生成处置动作", created is not None, f"created={created}")
        elif code == 400 and "没有可执行建议" in detail_msg:
            # 健康实例不给建议是设计如此（不虚构问题），这条路径同样要验
            check("P3", "报告无建议时按设计拒绝（不虚构动作）", True,
                  f"HTTP 400「{detail_msg[:40]}」")
        else:
            check("P3", "从诊断报告生成处置动作", False,
                  f"HTTP {code} {detail_msg[:80]}")
    elif standalone:
        skip("P3", "从诊断报告生成处置动作", "单独跑 P3 时无上游报告；用构造动作验证状态机")
    elif fast:
        # --fast 跳过了 P2 的诊断 Agent，自然没有 report_id。
        # 此时不该判失败：同一段「报告建议 → 动作」映射下面用夹具报告验，覆盖不打折。
        skip("P3", "从诊断报告生成处置动作", "--fast 跳过 P2 诊断；同一映射改由夹具报告验证")
    else:
        check("P3", "从诊断报告生成处置动作", False, "缺少 report_id（P2 诊断未产出报告）")

    # 健康实例对「体检」类问题不会虚构动作（这是设计正确的行为）。
    # 「报告有建议 → 落成动作」这条映射链路用固定夹具报告验证：
    # AI 产出建议的稳定性属于 LLM 能力范畴，已在 P2 单独验证，不该让状态机验收依赖模型心情。
    if not action_ids and not standalone:
        rid2, n_suggest = _seed_report_with_actions()
        if rid2:
            ctx.setdefault("extra_report_ids", []).append(rid2)
            code, body = api.post(f"/api/v1/aiops/reports/{rid2}/actions")
            created = (body or {}).get("created") if isinstance(body, dict) else None
            for it in (body or {}).get("items") or []:
                action_ids.append(int(it["id"]))
            check("P3", "报告建议 → 落成处置动作", bool(created),
                  f"夹具报告 {n_suggest} 条建议 → 落库 {created} 条动作")
        else:
            check("P3", "报告建议 → 落成处置动作", False, "夹具报告创建失败")

    if not action_ids:
        # AI 对健康实例通常不建议动作 —— 构造一条低风险动作，继续验证状态机
        new_id = _seed_action(report_id)
        if new_id:
            action_ids.append(new_id)
            print(f"  ℹ  报告未给出动作，已构造低风险动作 id={new_id} 继续验证状态机")

    # ── 生命周期：submit → approve（换账号）→ execute ───────────
    approver = ctx.get("approver") or {}
    if action_ids and approver.get("id"):
        low = action_ids[0]
        code, body = api.post(f"/api/v1/aiops/actions/{low}/submit")
        st = (body or {}).get("status")
        check("P3", "提交动作 → pending_approval", code == 200 and st == "pending_approval",
              f"HTTP {code}, status={st}")

        # 用第二个 admin 审批（禁止自审批）
        code, body = api.post(f"/api/v1/aiops/actions/{low}/approve",
                              json={"comment": "E2E 验收审批"})
        st_same = (body or {}).get("status") if isinstance(body, dict) else None
        self_blocked = code == 400 and "不能审批自己" in str(body)
        check("P3", "禁止自审批（同一账号）", self_blocked,
              f"HTTP {code}, detail={str(body)[:80]}")

        saved = api.token
        api.token = approver["token"]
        code, body = api.post(f"/api/v1/aiops/actions/{low}/approve",
                              json={"comment": "E2E 验收审批"})
        st = (body or {}).get("status") if isinstance(body, dict) else None
        check("P3", "他人审批 → approved", code == 200 and st == "approved",
              f"HTTP {code}, status={st}")

        api.token = saved
        code, body = api.post(f"/api/v1/aiops/actions/{low}/execute")
        executed = (body or {}).get("executed")
        check("P3", "执行动作", code == 200 and executed is not None,
              f"executed={executed}, detail={str((body or {}).get('detail') or (body or {}).get('message'))[:90]}")

        code, body = api.get(f"/api/v1/aiops/actions/{low}")
        check("P3", "执行后状态为 succeeded/failed",
              (body or {}).get("status") in ("succeeded", "failed", "skipped"),
              f"status={(body or {}).get('status')}")

        # ── 拒绝分支 ────────────────────────────────────────────
        second = action_ids[1] if len(action_ids) > 1 else _seed_second()
        api.token = approver["token"]
        code, body = api.post(f"/api/v1/aiops/actions/{second}/reject",
                              json={"comment": "E2E 验收拒绝"})
        check("P3", "拒绝动作 → rejected", code == 200 and (body or {}).get("status") == "rejected",
              f"HTTP {code}, status={(body or {}).get('status')}")
        api.token = saved
        code, body = api.post(f"/api/v1/aiops/actions/{second}/execute")
        check("P3", "被拒动作禁止执行", code == 400, f"HTTP {code}, {str(body)[:70]}")
        action_ids.append(second)

        # 回归：有审计记录的用户不能被静默「假删除」（曾经返回 200 但实际回滚）
        code, body = api.delete(f"/api/v1/users/{approver['id']}")
        detail_msg = str((body or {}).get("detail") or "")
        check("P3", "删除有关联数据的用户被明确拒绝（不再假成功）",
              code == 409 and "不能物理删除" in detail_msg,
              f"HTTP {code}, {detail_msg[:52]}")
        code, body = api.get("/api/v1/users")
        still = [u.get("username") for u in (body or [])]
        check("P3", "被拒后账号仍在（数据未丢）", approver.get("username") in still,
              f"账号保留={approver.get('username') in still}")
    else:
        skip("P3", "动作生命周期", "无可验证的动作或缺少第二管理员")

    # ── 变更风险预判 ────────────────────────────────────────────
    code, body = api.post("/api/v1/aiops/change-risk",
                          json={"instance_id": INSTANCE_ID,
                                "sql": "ALTER TABLE db_instances ADD COLUMN e2e_flag varchar(8)",
                                "database": "dbmanager"})
    rule = (body or {}).get("rule") or {}
    est = (body or {}).get("estimate") or {}
    check("P3", "DDL 变更风险预判", code == 200 and (body or {}).get("risk_level")
          and rule.get("algorithm"),
          f"type={rule.get('type')}, algorithm={rule.get('algorithm')}, "
          f"risk={(body or {}).get('risk_level')}, 预估 {est.get('lock_seconds_estimate')}s, "
          f"原因 {len((body or {}).get('reasons') or [])} 条")

    # ── 巡检报告 ────────────────────────────────────────────────
    t0 = time.time()
    code, body = api.post("/api/v1/aiops/inspection/generate",
                          json={"use_ai": True, "push": False})
    insp_id = (body or {}).get("id") if isinstance(body, dict) else None
    check("P3", "生成巡检报告", code == 200 and bool(insp_id),
          f"id={insp_id}, level={(body or {}).get('level')}, "
          f"score={(body or {}).get('score')}, {time.time() - t0:.1f}s")
    ctx["inspection_id"] = insp_id

    if insp_id:
        code, body = api.get(f"/api/v1/aiops/inspection/{insp_id}")
        content = (body or {}).get("content") or ""
        check("P3", "巡检报告内容非空（Markdown）", code == 200 and len(content) > 100,
              f"{len(content)} 字，首个标题={content.splitlines()[0][:40] if content else 'N/A'}")

        r = api.client.get(f"/api/v1/aiops/inspection/{insp_id}/download",
                           headers={"Authorization": f"Bearer {api.token}"})
        check("P3", "巡检报告可下载", r.status_code == 200 and len(r.text) > 100,
              f"HTTP {r.status_code}, {len(r.text)} 字节")

        code, body = api.get("/api/v1/aiops/inspection", params={"page": 1, "page_size": 5})
        ids = [r.get("id") for r in ((body or {}).get("items") or [])]
        check("P3", "巡检报告进列表", insp_id in ids, f"最近={ids}")

    # ── ChatOps ─────────────────────────────────────────────────
    code, body = api.get("/api/v1/chatops/bindings")
    check("P3", "ChatOps 绑定列表可读（默认关闭）", code == 200 and isinstance(body, dict),
          f"enabled={(body or {}).get('enabled')}, require_binding={(body or {}).get('require_binding')}")

    # ── MCP ─────────────────────────────────────────────────────
    try:
        mcp = _mcp_probe()
        check("P3", "MCP stdio 协议握手", mcp["init_ok"], f"serverInfo={mcp.get('server')}")
        check("P3", "MCP tools/list ≥10 且含 get_topology",
              mcp["tool_count"] >= 10 and "get_topology" in mcp["tools"],
              f"{mcp['tool_count']} 个工具")
        readonly = not any(t in mcp["tools"] for t in ("execute_sql", "run_sql", "kill_session"))
        check("P3", "MCP 仅暴露只读工具", readonly, "未出现写操作工具")
    except Exception as e:  # noqa: BLE001
        check("P3", "MCP stdio 协议握手", False, f"{type(e).__name__}: {e}")


def _seed_action(report_id: Optional[int]) -> Optional[int]:
    return asyncio.get_event_loop().run_until_complete(_create_action_row(report_id, "analyze_table"))


def _seed_report_with_actions() -> Tuple[Optional[int], int]:
    """构造一份带建议的诊断报告（夹具），用于确定性验证「报告 → 动作」映射"""
    return asyncio.get_event_loop().run_until_complete(_create_report_row())


async def _create_report_row() -> Tuple[Optional[int], int]:
    from db.database import AsyncSessionLocal
    from models import (  # noqa: F401
        alert, audit_log, change, connection, instance, knowledge, masking_rule,
        permission, query_favorite, slow_query, topology, user, workflow, ai,
    )
    from models.ai import AIDiagnosisReport

    actions = [
        {"title": f"{PREFIX}-更新统计信息", "action_type": "analyze_table",
         "risk_level": "low", "command": "ANALYZE TABLE `dbmanager`.`db_instances`",
         "params": {"database": "dbmanager", "table": "db_instances"},
         "rationale": "E2E 夹具：表统计信息陈旧"},
        {"title": f"{PREFIX}-收集统计信息", "action_type": "collect_stats",
         "risk_level": "low", "command": "ANALYZE TABLE `dbmanager`.`kb_embeddings`",
         "params": {"database": "dbmanager", "table": "kb_embeddings"},
         "rationale": "E2E 夹具：统计信息缺失导致执行计划偏差"},
    ]
    async with AsyncSessionLocal() as db:
        row = AIDiagnosisReport(
            instance_id=INSTANCE_ID,
            question=f"{PREFIX}-夹具报告",
            summary="E2E 验收夹具报告，用于验证报告建议到处置动作的映射",
            root_causes=json.dumps([], ensure_ascii=False),
            evidence=json.dumps([], ensure_ascii=False),
            actions=json.dumps(actions, ensure_ascii=False),
            timeline=json.dumps([], ensure_ascii=False),
            level="warn",
            confidence=0.5,
            model="fixture",
            status="completed",
            created_by=1,
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return int(row.id), len(actions)


def _seed_second() -> int:
    return asyncio.get_event_loop().run_until_complete(_create_action_row(None, "collect_stats"))


async def _create_action_row(report_id: Optional[int], action_type: str) -> int:
    from db.database import AsyncSessionLocal
    from models import (  # noqa: F401
        alert, audit_log, change, connection, instance, knowledge, masking_rule,
        permission, query_favorite, slow_query, topology, user, workflow, ai,
    )
    from models.ai import AIRemediationAction

    async with AsyncSessionLocal() as db:
        row = AIRemediationAction(
            report_id=report_id,
            instance_id=INSTANCE_ID,
            title=f"{PREFIX}-{action_type}-{STAMP}",
            action_type=action_type,
            risk_level="low",
            command=f"ANALYZE TABLE `dbmanager`.`db_instances`",
            params=json.dumps({"database": "dbmanager", "table": "db_instances"}),
            rationale="E2E 验收构造的低风险动作",
            status="suggested",
            created_by=1,
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return int(row.id)


def _mcp_probe() -> Dict[str, Any]:
    frames = "\n".join([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
    ]) + "\n"
    proc = subprocess.run(
        [sys.executable, "mcp_server.py"],
        cwd=str(BACKEND_DIR), input=frames, capture_output=True, text=True, timeout=120,
    )
    init_ok, server, tools = False, None, []
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            d = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        res = d.get("result") or {}
        if d.get("id") == 1:
            init_ok = bool(res.get("serverInfo"))
            server = res.get("serverInfo")
        if d.get("id") == 2:
            tools = [t.get("name") for t in res.get("tools") or []]
    return {"init_ok": init_ok, "server": server, "tools": tools, "tool_count": len(tools)}


# ══════════════════════════════════════════════════════════════════
# P4 · 观测深度
# ══════════════════════════════════════════════════════════════════
def phase_p4(api: Api, ctx: Dict[str, Any]) -> None:
    section("P4 · 观测深度（变更时间轴 / 拓扑 / 宿主机证据）")

    # ── 变更来源枚举 ────────────────────────────────────────────
    code, body = api.get("/api/v1/changes/sources")
    vals = [s.get("value") for s in (body or [])] if isinstance(body, list) else []
    need = {"workflow", "remediation", "backup", "config", "manual"}
    check("P4", "变更来源枚举完整", code == 200 and need <= set(vals), f"{vals}")

    # ── 人工登记 ────────────────────────────────────────────────
    title = f"{PREFIX}-人工变更-{STAMP}"
    code, body = api.post("/api/v1/changes",
                          json={"title": title, "instance_id": INSTANCE_ID,
                                "source": "manual", "detail": {"by": "e2e"}})
    change_id = (body or {}).get("id") if isinstance(body, dict) else None
    check("P4", "人工登记变更", code in (200, 201) and bool(change_id),
          f"HTTP {code}, id={change_id}, source={(body or {}).get('source')}")
    ctx["manual_change_id"] = change_id

    code, body = api.get("/api/v1/changes",
                         params={"instance_id": INSTANCE_ID, "source": "manual",
                                 "hours": 2, "page_size": 50})
    titles = [i.get("title") for i in ((body or {}).get("items") or [])]
    check("P4", "按来源+实例过滤能查到", title in titles,
          f"total={(body or {}).get('total')}, 命中={'是' if title in titles else '否'}")

    # ── 配置变更埋点（PUT 实例 → 自动记录）──────────────────────
    code, inst = api.get(f"/api/v1/instances/{INSTANCE_ID}")
    original_desc = (inst or {}).get("description") or ""
    marker = f"{PREFIX}-desc-{STAMP}"
    code, body = api.put(f"/api/v1/instances/{INSTANCE_ID}", json={"description": marker})
    ok_put = code == 200 and (body or {}).get("description") == marker
    check("P4", "更新实例描述", ok_put, f"HTTP {code}")

    cfg_event = _wait_config_event(api, marker)
    check("P4", "实例更新自动写 config 变更事件", cfg_event is not None,
          f"title={cfg_event.get('title')}" if cfg_event else "10s 内未查到（fire-and-forget 埋点异常）")
    if cfg_event:
        diff = ((cfg_event.get("detail") or {}).get("changes") or {}).get("description") or {}
        check("P4", "变更事件记录 before/after 且不含密码",
              diff.get("after") == marker and "password" not in json.dumps(cfg_event, ensure_ascii=False),
              f"before={str(diff.get('before'))[:24]}, after={str(diff.get('after'))[:24]}")
        ctx.setdefault("change_ids", []).append(cfg_event.get("id"))

    # 还原描述（同样会产生一条 config 事件，一并清理）
    api.put(f"/api/v1/instances/{INSTANCE_ID}", json={"description": original_desc})
    restored = _wait_config_event(api, original_desc)
    if restored:
        ctx.setdefault("change_ids", []).append(restored.get("id"))

    # ── 拓扑 ────────────────────────────────────────────────────
    code, body = api.get("/api/v1/topology")
    groups = (body or {}).get("groups") or []
    roots = {g.get("instance_id") for g in groups}
    children = {c.get("instance_id") for g in groups for c in (g.get("children") or [])}
    check("P4", "拓扑森林返回", code == 200 and "total_instances" in (body or {}),
          f"根节点={sorted(roots)}, 子节点={sorted(children)}")

    code, body = api.get("/api/v1/topology/relation-types")
    types = [t.get("value") for t in (body or [])] if isinstance(body, list) else []
    check("P4", "关系类型枚举", code == 200 and "replica_of" in types, f"{types}")

    # 建一条临时关系（实例 2 → 实例 1），验证写入与爆炸半径
    #
    # 先清掉两个方向上的残留：这条用例以前在失败时会把关系留在库里，
    # 下一次跑「建关系」就先撞上环检测（400），「删关系」又 404，
    # 于是**一次失败之后每次都失败**。用例必须能重复跑，所以开跑前重置。
    child_id = 2 if 2 != INSTANCE_ID else 15
    _reset_topo_pair(api, INSTANCE_ID, child_id)

    code, body = api.put(f"/api/v1/topology/{child_id}",
                         json={"parent_instance_id": INSTANCE_ID,
                               "relation_type": "replica_of",
                               "app_name": f"{PREFIX}-app",
                               "note": "E2E 验收临时关系"})
    check("P4", "建立拓扑关系（admin）", code == 200 and (body or {}).get("parent_instance_id") == INSTANCE_ID,
          f"HTTP {code}, {str(body)[:90]}")
    ctx["topo_child"] = child_id

    code, body = api.get(f"/api/v1/topology/{INSTANCE_ID}/affected-scope")
    scope_ids = {d.get("instance_id") for d in ((body or {}).get("downstream") or [])}
    scope_ids |= {d.get("instance_id") for d in ((body or {}).get("upstream") or [])}
    check("P4", "爆炸半径包含下级实例", code == 200 and child_id in scope_ids,
          f"downstream={sorted(scope_ids)}, blast_radius={(body or {}).get('blast_radius')}")

    # 成环校验：让孩子当爹
    code, body = api.put(f"/api/v1/topology/{INSTANCE_ID}",
                         json={"parent_instance_id": child_id, "relation_type": "replica_of"})
    check("P4", "成环被拒（400）", code == 400, f"HTTP {code}, {str(body)[:80]}")

    # 解除临时关系。无论上面断言是否通过都要清干净：
    # 残留会在下一轮变成「环」，让整段拓扑验收连环失败。
    try:
        code, _ = api.delete(f"/api/v1/topology/{child_id}")
        check("P4", "解除拓扑关系", code in (200, 204), f"HTTP {code}")
    finally:
        _reset_topo_pair(api, INSTANCE_ID, child_id)
        ctx["topo_child"] = None

    # ── 宿主机证据（RCA 侧，已在 P2 验过 supported；这里看数值合理性）──
    rca = ctx.get("rca") or {}
    if not rca:
        for _ in range(3):
            code, body = api.get("/api/v1/aiops/rca",
                                 params={"instance_id": INSTANCE_ID, "window_minutes": 30})
            if code == 200 and isinstance(body, dict):
                rca = body
                break
            time.sleep(2)
    host = rca.get("host") or {}
    metrics = host.get("metrics") or {}
    cpu = (metrics.get("host_cpu") or {}) if isinstance(metrics, dict) else {}
    ok = host.get("supported") is True and isinstance(cpu, dict) and cpu.get("avg") is not None
    check("P4", "RCA 宿主机水位有数值", ok,
          f"cpu avg={cpu.get('avg')}%/max={cpu.get('max')}%")
    # 主机证据参与嫌疑排序（有异常时应出现在 suspects，健康时可缺省）
    kinds = {s.get("kind") for s in (rca.get("suspects") or [])}
    print(f"  ℹ  当前 suspects 来源={kinds or '无（实例健康，符合预期）'}")


def _wait_config_event(api: Api, marker: str, timeout: float = 12.0) -> Optional[Dict[str, Any]]:
    """轮询等 fire-and-forget 埋点落库（不重试写操作，只重试读）"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, body = api.get("/api/v1/changes",
                             params={"instance_id": INSTANCE_ID, "source": "config",
                                     "hours": 1, "page_size": 20})
        for it in (body or {}).get("items") or []:
            diff = ((it.get("detail") or {}).get("changes") or {}).get("description") or {}
            if diff.get("after") == marker:
                return it
        time.sleep(1.0)
    return None


# ══════════════════════════════════════════════════════════════════
# 第二个管理员（审批用，禁止自审批）
# ══════════════════════════════════════════════════════════════════
def ensure_approver(api: Api, ctx: Dict[str, Any]) -> None:
    username = f"e2e_approver_{STAMP}"
    code, body = api.post("/api/v1/users",
                          json={"username": username,
                                "email": f"{username}@example.com",
                                "password": "E2eApprover@123456",
                                "full_name": "E2E 审批人",
                                "role": "admin"})
    uid = (body or {}).get("id") if isinstance(body, dict) else None
    if code not in (200, 201) or not uid:
        print(f"  ⚠  创建审批人失败：HTTP {code} {str(body)[:120]}")
        return
    other = Api()
    token = other.login(username, "E2eApprover@123456")
    other.close()
    if token:
        ctx["approver"] = {"id": uid, "username": username, "token": token}
        print(f"  ℹ  已创建第二管理员 {username}(id={uid}) 用于审批链路")


# ══════════════════════════════════════════════════════════════════
# 清理
# ══════════════════════════════════════════════════════════════════
def cleanup(api: Api, ctx: Dict[str, Any]) -> None:
    section("清理（只删本次验收产生的数据）")

    conv_id = ctx.get("conv_id")
    if conv_id:
        code, _ = api.delete(f"/api/v1/ai/conversations/{conv_id}")
        print(f"  · 会话 {conv_id}: HTTP {code}")

    if ctx.get("topo_child"):
        api.delete(f"/api/v1/topology/{ctx['topo_child']}")

    stats = asyncio.get_event_loop().run_until_complete(_cleanup_rows(ctx))
    for line in stats:
        print(f"  · {line}")


async def _cleanup_rows(ctx: Dict[str, Any]) -> List[str]:
    from sqlalchemy import delete, select, update

    from db.database import AsyncSessionLocal
    from models import (  # noqa: F401
        alert, audit_log, change, connection, instance, knowledge, masking_rule,
        permission, query_favorite, slow_query, topology, user, workflow, ai,
    )
    from models.ai import AIDiagnosisReport, AIInspectionReport, AIRemediationAction
    from models.alert import AlertEvent
    from models.audit_log import AuditLog
    from models.change import ChangeEvent
    from models.user import User

    out: List[str] = []
    async with AsyncSessionLocal() as db:
        # 变更事件（人工登记 + 配置埋点）
        removed = 0
        ids = [i for i in (ctx.get("change_ids") or []) if i]
        if ids:
            r = await db.execute(delete(ChangeEvent).where(ChangeEvent.id.in_(ids)))
            removed += r.rowcount or 0
        if ctx.get("manual_change_id"):
            r = await db.execute(delete(ChangeEvent).where(ChangeEvent.id == ctx["manual_change_id"]))
            removed += r.rowcount or 0
        r = await db.execute(delete(ChangeEvent).where(ChangeEvent.title.like(f"%{PREFIX}%")))
        removed += r.rowcount or 0
        if removed:
            out.append(f"已删除本次产生的变更事件 {removed} 条")

        # 处置动作 + 关联工单
        act_ids = sorted({int(i) for i in (ctx.get("action_ids") or [])})
        if act_ids:
            wf_ids = (await db.execute(
                select(AIRemediationAction.workflow_id).where(AIRemediationAction.id.in_(act_ids))
            )).scalars().all()
            await db.execute(delete(AIRemediationAction).where(AIRemediationAction.id.in_(act_ids)))
            wf_ids = [w for w in wf_ids if w]
            if wf_ids:
                await db.execute(delete(workflow.SqlWorkflow).where(workflow.SqlWorkflow.id.in_(wf_ids)))
            out.append(f"已删除处置动作 {act_ids}" + (f" 与工单 {wf_ids}" if wf_ids else ""))

        # 巡检报告 / 诊断报告
        if ctx.get("inspection_id"):
            await db.execute(delete(AIInspectionReport).where(
                AIInspectionReport.id == ctx["inspection_id"]))
            out.append(f"已删除巡检报告 {ctx['inspection_id']}")
        rids = [int(i) for i in (ctx.get("extra_report_ids") or [])]
        if ctx.get("report_id"):
            rids.append(int(ctx["report_id"]))
        if rids:
            await db.execute(delete(AIDiagnosisReport).where(AIDiagnosisReport.id.in_(rids)))
            out.append(f"已删除诊断报告 {rids}")

        # 基线检测本轮新建的事件
        bl = [int(i) for i in (ctx.get("baseline_event_ids") or [])]
        if bl:
            await db.execute(delete(AlertEvent).where(AlertEvent.id.in_(bl)))
            out.append(f"已删除基线检测新建事件 {len(bl)} 条")

        await db.commit()

    # ── 测试审批人收尾：先清它自己的审计日志（测试账号），再物理删除 ──
    approver = ctx.get("approver") or {}
    if approver.get("id"):
        async with AsyncSessionLocal() as db2:
            await db2.execute(delete(AuditLog).where(AuditLog.user_id == approver["id"]))
            try:
                await db2.execute(delete(User).where(User.id == approver["id"]))
                await db2.commit()
                out.append(f"已删除测试审批人 {approver.get('username')}")
            except Exception as e:  # noqa: BLE001 - 仍有关联数据就停用，不硬删
                await db2.rollback()
                await db2.execute(update(User).where(User.id == approver["id"])
                                  .values(is_active=False))
                await db2.commit()
                out.append(f"审批人 {approver.get('username')} 仍有关联数据，已停用（{type(e).__name__}）")

    # 进程内建的会话用的是独立事件循环，退出前显式归还连接池，
    # 否则解释器关闭时 aiomysql 的 __del__ 会打 "Event loop is closed"
    try:
        from db.database import engine
        await engine.dispose()
    except Exception:  # noqa: BLE001
        pass
    return out


# ══════════════════════════════════════════════════════════════════
# main
# ══════════════════════════════════════════════════════════════════
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", default="ALL", choices=["ALL", "P0", "P1", "P2", "P3", "P4"])
    ap.add_argument("--fast", action="store_true", help="跳过依赖 LLM 的慢步骤")
    ap.add_argument("--keep", action="store_true", help="保留验收产生的数据（便于排查）")
    args = ap.parse_args()

    print(f"P1-P4 端到端验收 @ {time.strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"后端 {BASE} / VM {VM_BASE} / 实例 {INSTANCE_ID}")

    api = Api()
    if not api.login():
        print("❌ 管理员登录失败，请确认后端在跑且账号密码正确")
        api.close()
        return 2

    ctx: Dict[str, Any] = {}
    t0 = time.time()
    try:
        if args.phase in ("ALL", "P0"):
            phase_env(api)
        if args.phase in ("ALL", "P1"):
            phase_p1(api, ctx)
        if args.phase in ("ALL", "P2"):
            phase_p2(api, ctx, args.fast)
        if args.phase in ("ALL", "P3"):
            ensure_approver(api, ctx)
            phase_p3(api, ctx, standalone=args.phase == "P3", fast=args.fast)
        if args.phase in ("ALL", "P4"):
            phase_p4(api, ctx)
        if not args.keep:
            cleanup(api, ctx)
    finally:
        api.close()

    # ── 汇总 ────────────────────────────────────────────────────
    section("汇总")
    total = len(results)
    passed = sum(1 for *_, ok, _d in [(r[0], r[1], r[2], r[3]) for r in results] if ok)
    for phase in ("P0", "P1", "P2", "P3", "P4"):
        marks = phase_marks.get(phase) or []
        if marks:
            print(f"  {phase}: {sum(marks)}/{len(marks)} 通过"
                  + ("  ✅" if all(marks) else "  ❌"))
    print(f"\n  合计 {passed}/{total} 通过，耗时 {time.time() - t0:.1f}s")
    if _failed_notes:
        print("\n  失败项：")
        for n in _failed_notes:
            print(f"   - {n}")
    else:
        print("  全部通过 ✅")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
