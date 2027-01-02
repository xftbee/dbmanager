#!/usr/bin/env python3
"""
统一自测入口（Step 24）

一条命令跑完全部回归，按「依赖多少」分层，服务没起就自动跳过对应层并明确告警，
避免「以为跑过了其实跳过了」的静默失效。

分层：
    L1 静态      compileall（不依赖任何服务）
    L2 离线      security_regression / topology_regression / host_metrics_regression
                 / metrics_catalog_regression / pg_regression / ob_regression / oracle_regression
                 / m6_regression
                 / m2_regression / slo / case / triage / verification
                 / switchover_regression / access_control_regression
                 （进程内 ASGI 或纯本地采样，只需要 MySQL 在跑）
    L3 链路      alert_storm_e2e（评估器→合并，需要后端 + VM 在跑）
                 p1_p4_e2e_acceptance（P0-P4 跨模块端到端，需要后端 + VM）
    L4 评测      golden_eval（Golden Set：同样的输入，结论还对不对）

L1-L3 回答「有没有坏」，L4 回答「准不准」。改了 prompt、换了模型、调了阈值之后，
前三层可以全绿而初诊结论已经全面走偏 —— 这就是 L4 存在的理由。
L4 的诊断部分不碰任何外部服务（纯函数决策，20 条必须全过）；NL2SQL 部分要调 LLM，
只在 --full 时跑，没起模型就报 SKIP（**跳过不等于通过**）。

用法：
    cd backend && source venv/bin/activate
    python tests/run_all.py              # 默认：全跑，跳过 LLM 步骤
    python tests/run_all.py --full       # 含 LLM 调用（慢，约 70s）
    python tests/run_all.py --offline    # 只跑 L1+L2，不碰 HTTP
    python tests/run_all.py --only security,topology
    python tests/run_all.py --strict     # 有套件被跳过也算失败（pre-push 用）
    python tests/run_all.py --list       # 只列套件

退出码：0 全通过；1 有失败（或 --strict 下有跳过）。
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

BACKEND = Path(__file__).resolve().parent.parent
ROOT = BACKEND.parent

BASE_URL = os.environ.get("DBM_BASE", "http://127.0.0.1:8000")
VM_URL = os.environ.get("DBM_VM_BASE", "http://127.0.0.1:8428")
MYSQL_HOST = os.environ.get("DBM_TEST_MYSQL_HOST", "127.0.0.1")
MYSQL_PORT = int(os.environ.get("DBM_TEST_MYSQL_PORT", "3306"))

FAIL_MARK = "FAIL"
PASS_MARK = "PASS"
SKIP_MARK = "SKIP"
SKIP_MARK_CODE = 3   # 子套件用这个退出码表示「条件不满足，本轮没验证」


# ── 环境探测 ────────────────────────────────────────────────────────────────

def _http_ok(url: str, timeout: float = 2.5) -> bool:
    try:
        import httpx

        with httpx.Client(timeout=timeout, trust_env=False) as c:
            return c.get(url).status_code < 500
    except Exception:  # noqa: BLE001  探测失败即视为不可用
        return False


def _tcp_ok(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def probe_env() -> Dict[str, bool]:
    return {
        "mysql": _tcp_ok(MYSQL_HOST, MYSQL_PORT),
        "backend": _http_ok(f"{BASE_URL}/api/health"),
        "vm": _http_ok(f"{VM_URL}/health"),
    }


def _vm_fresh_samples() -> int:
    """VM 里近 1 分钟已累积 ≥2 个抓取点的序列数。

    注意不能只判「有样本」：趋势里的 qps / host_cpu 都是 rate()，单个样本
    算不出速率，接口会返回 points=[] 且 degraded=false —— 看起来像趋势功能
    坏了，其实只是后端刚重启还没抓够第二个点。这里直接按「能否算出速率」
    判定就绪。
    """
    try:
        import httpx

        with httpx.Client(timeout=5.0, trust_env=False) as c:
            r = c.get(f"{VM_URL}/api/v1/query",
                      params={"query": "count_over_time(dbm_up[1m]) >= 2"})
            result = (r.json() or {}).get("data", {}).get("result", [])
        return int(sum(float(x["value"][1]) for x in result if x.get("value")))
    except Exception:  # noqa: BLE001
        return -1


def warm_up_vm(max_wait: float = 45.0, step: float = 5.0) -> Optional[str]:
    """L3 套件依赖「近 1 分钟至少 2 个抓取点」。

    后端刚重启时 VM 还没抓上来，规则评估全部 matched=0、趋势 rate 全空 ——
    看起来像功能坏了，其实只是没数据。这里有上限地等（默认 45s），等不到就
    带着告警继续，绝不无限重试。
    """
    waited = 0.0
    while waited <= max_wait:
        n = _vm_fresh_samples()
        if n > 0:
            return None
        time.sleep(step)
        waited += step
    return (f"VM 近 1 分钟不足 2 个 dbm_up 抓取点（已等 {int(max_wait)}s）—— "
            f"rate 类趋势指标会返回空数组，L3 套件结果可能失真，"
            f"先确认后端 /metrics 被正常抓取")


def ensure_venv() -> None:
    """用错解释器会缺 sqlalchemy/httpx，自动切到项目 venv 重跑一次。"""
    try:
        import httpx  # noqa: F401
        import sqlalchemy  # noqa: F401
        return
    except Exception:  # noqa: BLE001
        pass
    venv_py = BACKEND / "venv" / "bin" / "python"
    if venv_py.exists() and not os.environ.get("DBM_TEST_REEXEC"):
        os.environ["DBM_TEST_REEXEC"] = "1"
        os.execv(str(venv_py), [str(venv_py), str(Path(__file__).resolve()), *sys.argv[1:]])
    print("✗ 当前解释器缺少依赖，且找不到 backend/venv/bin/python")
    sys.exit(2)


# ── 套件定义 ────────────────────────────────────────────────────────────────

def build_suites(full: bool) -> List[Dict]:
    py = sys.executable
    tests = Path(__file__).resolve().parent
    return [
        {
            "name": "static",
            "title": "静态检查 compileall",
            "layer": "L1",
            "cmd": [py, "-m", "compileall", "-q", "services", "models", "api",
                    "core", "main.py", "tests"],
            "needs": [],
            "timeout": 180,
            "ok_note": "全部模块编译通过",
        },
        {
            "name": "security",
            "title": "安全回归（越权/注入/重放）",
            "layer": "L2",
            "cmd": [py, str(tests / "security_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "knowledge_sharding",
            "title": "知识库分片键专题（内容契约 / 增量同步 / 并发幂等 / HTTP）",
            "layer": "L2",
            "cmd": [py, str(tests / "knowledge_sharding_regression.py")],
            "needs": ["mysql"],
            "timeout": 120,
        },
        {
            "name": "topology",
            "title": "拓扑回归（成环/爆炸半径/风暴合并）",
            "layer": "L2",
            "cmd": [py, str(tests / "topology_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "host",
            "title": "宿主机指标回归（psutil 采样/降级）",
            "layer": "L2",
            "cmd": [py, str(tests / "host_metrics_regression.py")],
            "needs": [],
            "timeout": 300,
        },
        {
            "name": "metrics",
            "title": "指标目录回归（声明/目录/覆盖度/渲染契约）",
            "layer": "L2",
            "cmd": [py, str(tests / "metrics_catalog_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "pg",
            "title": "PostgreSQL 采集（声明/折算/边界/目录过滤）",
            "layer": "L2",
            "cmd": [py, str(tests / "pg_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "ob",
            "title": "OceanBase 采集（候选降级/别名取列/缺口清单）",
            "layer": "L2",
            "cmd": [py, str(tests / "ob_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "oracle",
            "title": "Oracle 采集（实例/会话/统计/表空间/DG 降级）",
            "layer": "L2",
            "cmd": [py, str(tests / "oracle_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "m6",
            "title": "MongoDB / Redis / ClickHouse / DM8 采集（折算/降级/目录）",
            "layer": "L2",
            "cmd": [py, str(tests / "m6_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "m7",
            "title": "TiDB / StarRocks / Doris 采集（region/PROC/导入/语义归属）",
            "layer": "L2",
            "cmd": [py, str(tests / "m7_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "schema",
            "title": "表结构对比 / 数据字典（归一化/差异分级/DDL/导出）",
            "layer": "L2",
            "cmd": [py, str(tests / "schema_diff_regression.py")],
            "needs": [],
            "timeout": 300,
        },
        {
            "name": "sqlrule",
            "title": "SQL 审核规则（新旧口径对照/绕过/兜底/作用域/ReDoS）",
            "layer": "L2",
            "cmd": [py, str(tests / "sql_rule_regression.py")],
            "needs": [],
            "timeout": 300,
        },
        {
            "name": "ci_audit",
            "title": "CI 只读 SQL 批量审核（脚本切分/MyBatis 抽取/边界/审计/Token 范围）",
            "layer": "L2",
            "cmd": [py, str(tests / "ci_sql_audit_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "sql_shadow",
            "title": "sqlglot 影子解析（契约/差异统计/降级/判定不变）",
            "layer": "L2",
            "cmd": [py, str(tests / "sql_shadow_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "chatops_workflow",
            "title": "ChatOps 工单审批（越权/二次确认/超时/并发/审计/老工单）",
            "layer": "L2",
            "cmd": [py, str(tests / "chatops_workflow_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "data_classification",
            "title": "敏感数据分类分级（模板/策略联动/导出拦截/审计/权限/扫描同步）",
            "layer": "L2",
            "cmd": [py, str(tests / "data_classification_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "instance_audit",
            "title": "实例账号与参数只读巡检（基线/只读/权限/告警上报/报告并入）",
            "layer": "L2",
            "cmd": [py, str(tests / "instance_audit_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "totp",
            "title": "本地账号 TOTP 二次验证（绑定/校验/备份码/重置/强制策略/限流/审计）",
            "layer": "L2",
            "cmd": [py, str(tests / "totp_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "slow_log_import",
            "title": "云 RDS 慢日志文本导入（三格式解析/幂等/脱敏/坏行/目录/审计）",
            "layer": "L2",
            "cmd": [py, str(tests / "slow_log_import_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "masking",
            "title": "敏感数据发现 ↔ 脱敏规则联动（覆盖判定/精确查找/口径对齐）",
            "layer": "L2",
            "cmd": [py, str(tests / "masking_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "mgr",
            "title": "MGR 组复制采集（视图形态/多数派/游离可写/模板）",
            "layer": "L2",
            "cmd": [py, str(tests / "mgr_regression.py")],
            "needs": [],
            "timeout": 300,
        },
        {
            "name": "switchover",
            "title": "切换编排（位点方向/回滚门禁/成员解析/任务落库）",
            "layer": "L2",
            "cmd": [py, str(tests / "switchover_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "access_control",
            "title": "访问控制（环境分级/多级审批/Token/SSO 验签）",
            "layer": "L2",
            "cmd": [py, str(tests / "access_control_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "capacity",
            "title": "容量预测（表空间斜率/写满预测）与 Doris·SR 单位解析",
            "layer": "L2",
            "cmd": [py, str(tests / "capacity_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "mysql_compat",
            "title": "MySQL 8.4 语法兼容（SHOW BINARY LOG STATUS 双写回退）",
            "layer": "L2",
            "cmd": [py, str(tests / "mysql_compat_regression.py")],
            "needs": [],
            "timeout": 60,
        },
        {
            "name": "changes_timeline",
            "title": "变更时间轴 × 告警叠加（因果窗口 / 平台级不关联 / 权限收敛）",
            "layer": "L2",
            "cmd": [py, str(tests / "changes_timeline_regression.py")],
            "needs": ["mysql"],
            "timeout": 90,
        },
        {
            "name": "alert_quality",
            "title": "告警质量看板（时延口径 / 误报率分母 / 阈值建议 / 权限收敛）",
            "layer": "L2",
            "cmd": [py, str(tests / "alert_quality_regression.py")],
            "needs": ["mysql"],
            "timeout": 120,
        },
        {
            "name": "oncall_escalation",
            "title": "值班排班与升级（轮转边界 / 顶班优先 / 停机跨级只发一级 / 确认即停）",
            "layer": "L2",
            "cmd": [py, str(tests / "oncall_escalation_regression.py")],
            "needs": ["mysql"],
            "timeout": 120,
        },
        {
            "name": "playbook",
            "title": "剧本多步编排（步骤校验 / 等待续跑 / 失败策略 / 上下文缺失）",
            "layer": "L2",
            "cmd": [py, str(tests / "playbook_regression.py")],
            "needs": ["mysql"],
            "timeout": 180,
        },
        {
            "name": "workflow_hardening",
            "title": "工单执行加固（CAS 抢单 / 哈希复核 / 实例租约 / 未知态对账 / 调度选主）",
            "layer": "L2",
            "cmd": [py, str(tests / "workflow_hardening_regression.py")],
            "needs": ["mysql"],
            "timeout": 180,
        },
        {
            "name": "ops_governance",
            "title": "运维区治理（gh-ost/归档 env 门禁、审计与时间轴、alter 校验、任务落库/对账）",
            "layer": "L2",
            "cmd": [py, str(tests / "ops_governance_regression.py")],
            "needs": ["mysql"],
            "timeout": 120,
        },
        {
            "name": "maintenance",
            "title": "维护窗口静默（时间边界 / 重复展开 / 级别过滤 / 事后补发 / 风暴父事件）",
            "layer": "L2",
            "cmd": [py, str(tests / "maintenance_window_regression.py")],
            "needs": ["mysql"],
            "timeout": 120,
        },
        {
            "name": "m2",
            "title": "健康分分母 + 规则模板（覆盖度/磁盘口径/幂等）",
            "layer": "L2",
            "cmd": [py, str(tests / "m2_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "slo",
            "title": "SLO 错误预算回归（燃烧率/多窗口/告警闭环）",
            "layer": "L2",
            "cmd": [py, str(tests / "slo_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "case",
            "title": "案例库回归（指纹/召回/反馈闭环）",
            "layer": "L2",
            "cmd": [py, str(tests / "case_regression.py")],
            "needs": ["mysql"],
            "timeout": 300,
        },
        {
            "name": "triage",
            "title": "告警自动初诊（结论拼装/冷却/失败留痕）",
            "layer": "L2",
            "cmd": [py, str(tests / "triage_regression.py")],
            "needs": ["mysql"],
            "timeout": 420,
        },
        {
            "name": "verify",
            "title": "处置后验证（判定口径/采样/重试/案例回写）",
            "layer": "L2",
            "cmd": [py, str(tests / "verification_regression.py")],
            "needs": ["mysql"],
            "timeout": 420,
        },
        {
            "name": "storm",
            "title": "告警链路（评估器→风暴合并）",
            "layer": "L3",
            "cmd": [py, str(tests / "alert_storm_e2e.py")],
            "needs": ["mysql", "backend", "vm"],
            "timeout": 360,
        },
        {
            "name": "acceptance",
            "title": "P0-P4 端到端验收" + ("" if full else "（跳过 LLM）"),
            "layer": "L3",
            "cmd": [py, str(tests / "p1_p4_e2e_acceptance.py")] + ([] if full else ["--fast"]),
            "needs": ["mysql", "backend", "vm"],
            "timeout": 1800 if full else 600,
        },
        {
            "name": "golden",
            "title": "Golden Set 质量评测" + ("（含 NL2SQL）" if full else "（仅诊断）"),
            "layer": "L4",
            # 诊断部分纯函数，不依赖 MySQL/后端/VM；NL2SQL 部分由 --llm/--no-llm 控制
            "cmd": [py, str(tests / "golden_eval.py")] + (["--llm"] if full else ["--no-llm"]),
            "needs": [],
            "timeout": 1800 if full else 180,
            "ok_note": "诊断 20/20，NL2SQL 见日志",
        },
    ]


NEED_LABEL = {"mysql": f"MySQL {MYSQL_HOST}:{MYSQL_PORT}", "backend": f"后端 {BASE_URL}",
              "vm": f"VictoriaMetrics {VM_URL}"}


# ── 执行 ────────────────────────────────────────────────────────────────────

def run_suite(suite: Dict, log_dir: Path) -> Tuple[str, float, str]:
    """返回 (状态, 耗时, 摘要)。"""
    started = time.time()
    try:
        proc = subprocess.run(
            suite["cmd"], cwd=str(BACKEND), capture_output=True, text=True,
            timeout=suite["timeout"],
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        code = proc.returncode
    except subprocess.TimeoutExpired as exc:
        out = ((exc.stdout or "") if isinstance(exc.stdout, str) else "") + f"\n[超时] >{suite['timeout']}s"
        code = 124

    elapsed = time.time() - started
    log_path = log_dir / f"{suite['name']}.log"
    log_path.write_text(out, encoding="utf-8", errors="replace")

    summary = _summary_line(out) or ("超时" if code == 124 else f"exit={code}")
    if code == 0:
        return PASS_MARK, elapsed, suite.get("ok_note") or summary
    # 套件自己判定「条件不满足，本轮没验证」时用 3 表达 —— 与失败区分开：
    # 把「跳过」显示成「通过」是最危险的静默失效，显示成「失败」又会让人习惯性无视红字。
    if code == SKIP_MARK_CODE:
        return SKIP_MARK, elapsed, summary or "条件不满足，未验证"
    return FAIL_MARK, elapsed, f"{summary}（日志 {log_path}）"


def _summary_line(out: str) -> str:
    """从输出里挑最能说明结果的最后一行（排除「失败项：」这类只剩标题的行）。"""
    keys = ("合计", "结果", "通过", "总计", "PASS", "FAIL", "失败", "❌")
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    for ln in reversed(lines):
        if len(ln) > 200 or ln.endswith(("：", ":")):
            continue
        # 跳过明细行（「⊘ 真机采集 — 未配置 DBM_XXX_HOST（跳过不等于通过）」）里
        # 含「通过」二字，会被当成结果摘要抓出来。它描述的是**没验证**的事，
        # 不能顶替「通过 N 项 / 失败 M 项」那一行
        if ln.startswith(("⊘", "✗", "  ⊘", "  ✗")):
            continue
        if any(k in ln for k in keys):
            return ln
    return lines[-1][:160] if lines else ""


def main() -> int:
    ap = argparse.ArgumentParser(description="统一自测入口")
    ap.add_argument("--full", action="store_true", help="包含 LLM 调用（慢）")
    ap.add_argument("--offline", action="store_true", help="只跑 L1+L2，不访问 HTTP 服务")
    ap.add_argument("--only", default="", help="只跑指定套件，逗号分隔")
    ap.add_argument("--strict", action="store_true", help="有套件被跳过也返回非 0")
    ap.add_argument("--list", action="store_true", help="列出套件后退出")
    args = ap.parse_args()

    ensure_venv()
    suites = build_suites(args.full)

    if args.list:
        for s in suites:
            print(f"  [{s['layer']}] {s['name']:<11} {s['title']}")
        return 0

    wanted = {x.strip() for x in args.only.split(",") if x.strip()}
    if wanted:
        suites = [s for s in suites if s["name"] in wanted]
        unknown = wanted - {s["name"] for s in suites}
        if unknown:
            print(f"✗ 未知套件: {', '.join(sorted(unknown))}")
            return 2

    env = probe_env()
    log_dir = Path(os.environ.get("DBM_TEST_LOG_DIR", "/tmp/dbm-tests"))
    log_dir.mkdir(parents=True, exist_ok=True)

    print("═" * 66)
    print(f"DBManager 自测  |  MySQL {'✓' if env['mysql'] else '✗'}"
          f"  后端 {'✓' if env['backend'] else '✗'}"
          f"  VM {'✓' if env['vm'] else '✗'}"
          f"  |  模式 {'全量(含LLM)' if args.full else '跳过LLM'}"
          f"{' / 仅离线' if args.offline else ''}")
    print("═" * 66)

    results: List[Dict] = []
    warmed = False
    for suite in suites:
        if args.offline and suite["layer"] == "L3":
            results.append({"suite": suite, "status": SKIP_MARK, "elapsed": 0.0,
                            "detail": "--offline 模式"})
            continue

        missing = [n for n in suite["needs"] if not env.get(n)]
        if missing:
            results.append({"suite": suite, "status": SKIP_MARK, "elapsed": 0.0,
                            "detail": "未启动: " + "、".join(NEED_LABEL[m] for m in missing)})
            continue

        # 第一次进 L3 之前确认时序库已有新鲜样本，否则规则评估会「全 0 命中」假失败
        if suite["layer"] == "L3" and not warmed:
            warmed = True
            if env.get("vm") and env.get("backend"):
                print("… 等待 VictoriaMetrics 采到新鲜样本", end="", flush=True)
                warn = warm_up_vm()
                if warn is None:
                    print(" ✓")
                else:
                    print()
                    print(f"  ⚠ {warn}")

        print(f"▶ [{suite['layer']}] {suite['title']} …", flush=True)
        status, elapsed, detail = run_suite(suite, log_dir)
        results.append({"suite": suite, "status": status, "elapsed": elapsed, "detail": detail})
        mark = {"PASS": "✓", "FAIL": "✗"}.get(status, "-")
        print(f"  {mark} {status} {elapsed:.1f}s  {detail}")

    # ── 汇总 ────────────────────────────────────────────────────────────────
    passed = [r for r in results if r["status"] == PASS_MARK]
    failed = [r for r in results if r["status"] == FAIL_MARK]
    skipped = [r for r in results if r["status"] == SKIP_MARK]
    total_time = sum(r["elapsed"] for r in results)

    print("─" * 66)
    print(f"通过 {len(passed)} / 失败 {len(failed)} / 跳过 {len(skipped)}"
          f"   总耗时 {total_time:.1f}s")
    if failed:
        print("\n失败套件:")
        for r in failed:
            print(f"  ✗ {r['suite']['name']:<11} {r['detail']}")
    if skipped:
        print("\n未验证（不是通过！）:")
        for r in skipped:
            print(f"  - {r['suite']['name']:<11} {r['detail']}")
        print("  → 起服务后重跑: uvicorn main:app --port 8000 & ./victoria-metrics …")

    if failed:
        return 1
    if skipped and args.strict:
        print("\n✗ --strict：存在被跳过的套件")
        return 1
    print("\n✓ 全部通过" if not skipped else "\n✓ 已执行的套件全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
