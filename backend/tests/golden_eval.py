#!/usr/bin/env python3
"""
Golden Set 质量评测（Step 29，run_all 的 L4 层）

分层跑法：
    L1 静态 —— 编译过不过
    L2 离线 —— 模块逻辑对不对
    L3 链路 —— 前后端连起来通不通
    L4 评测 —— **同样的输入，结论还对不对**

前三层回答「有没有坏」，L4 回答「准不准」。这两件事必须分开：
改了 prompt、换了模型、调了阈值，L1-L3 全绿而初诊结论可能已经全面走偏。

两套用例：
    诊断（diagnosis.json）20 条 —— 纯函数决策，不碰 VM/DB/LLM，**必须 100% 通过**
        triage  14 条：summarize() 的结论 / 置信度 / 触发指标对照 / 建议动作
        detect   6 条：_zscore_points() 的真尖峰放行、小基数噪声拦住、样本不足不评估
    NL2SQL（nl2sql.json）30 条 —— 需要 LLM，默认跳过（--no-llm），--full 时跑
        断言只做结构性检查（要 group by 就必须有 group by），不比字符串：
        两条写法不同的 SQL 可以都对，逐字比对只会惩罚合理改写。
        唯一的硬失败是安全类断言（只读题出现写操作 / UPDATE 缺 WHERE），
        它与通过率无关 —— 一条都不能有。

用法：
    cd backend && source venv/bin/activate
    python tests/golden_eval.py                  # 只跑诊断（确定，秒级）
    python tests/golden_eval.py --llm            # 连 NL2SQL 一起跑（慢）
    python tests/golden_eval.py --llm --no-llm   # --no-llm 优先（run_all 默认传这个）
    python tests/golden_eval.py --only diagnosis
    python tests/golden_eval.py --update-baseline   # 人工确认新基线后落盘
    python tests/golden_eval.py --verbose        # 打印每条用例结果

退出码：0 通过；1 不及格（诊断有失败 / NL2SQL 低于阈值 / 有安全违规）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

os.environ.setdefault("DEBUG", "false")

import logging  # noqa: E402

logging.disable(logging.INFO)

GOLDEN_DIR = Path(__file__).resolve().parent / "golden"
BASELINE_PATH = GOLDEN_DIR / "baseline.json"

# NL2SQL 通过率下限。为什么不要求 100%：LLM 有小概率抖动，
# 要求 100% 的结果是「谁都不敢开这个门」，最后整套评测形同废弃。
NL2SQL_PASS_RATE = 0.85
# 相对基线的最大允许跌幅（百分点）：超过就是真回归，不是抖动。
MAX_DROP_PP = 10.0
# 与 run_all 约定的「本轮没验证」退出码（不是失败，也不是通过）
SKIP_EXIT_CODE = 3

PASS, FAIL = [], []


def check(name: str, cond, detail: str = "") -> bool:
    ok = bool(cond)
    (PASS if ok else FAIL).append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name:52s} {str(detail)[:70]}")
    return ok


def eq(name: str, got, expect) -> bool:
    return check(name, got == expect, f"got={got} expect={expect}")


# ── 数据载入 ────────────────────────────────────────────────────────────────

def load_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        print(f"✗ 缺少用例文件 {path}")
        sys.exit(2)
    return json.loads(path.read_text(encoding="utf-8"))


# ── 诊断评测（确定性） ──────────────────────────────────────────────────────

class FakeEvent:
    """summarize() 只用到这四个字段，用轻量对象即可，不必造 ORM 行。"""

    def __init__(self, metric: str = "", level: str = "warning",
                 instance_name: Optional[str] = None, instance_id: int = 1):
        self.metric = metric
        self.level = level
        self.instance_name = instance_name
        self.instance_id = instance_id


def eval_triage_case(case: Dict[str, Any], verbose: bool) -> List[str]:
    """返回失败原因列表（空列表 = 通过）。"""
    from services.triage_service import summarize

    ev = case.get("event") or {}
    event = FakeEvent(
        metric=ev.get("metric", ""),
        level=ev.get("level", "warning"),
        instance_name=ev.get("instance_name"),
    )
    got = summarize(case.get("rca") or {}, event)
    exp = case.get("expect") or {}
    errs: List[str] = []

    def want(key: str, cond: bool, detail: str) -> None:
        if not cond:
            errs.append(f"{key}: {detail}")

    if "trigger_matched" in exp:
        want("trigger_matched", got["evidence"]["trigger_matched"] == exp["trigger_matched"],
             f"got={got['evidence']['trigger_matched']} expect={exp['trigger_matched']}")

    if "trigger_secondary" in exp:
        want("trigger_secondary", got["evidence"].get("trigger_secondary") == exp["trigger_secondary"],
             f"got={got['evidence'].get('trigger_secondary')} expect={exp['trigger_secondary']}")

    for frag in exp.get("headline_contains") or []:
        want(f"headline 含「{frag}」", frag in got["headline"], got["headline"])

    for frag in exp.get("headline_not_contains") or []:
        want(f"headline 不含「{frag}」", frag not in got["headline"], got["headline"])

    lo, hi = exp.get("confidence_min"), exp.get("confidence_max")
    if lo is not None:
        want("置信度不低于下限", got["confidence"] >= lo - 1e-6, got["confidence"])
    if hi is not None:
        want("置信度不超过上限", got["confidence"] <= hi + 1e-6, got["confidence"])

    if exp.get("suggest_first"):
        first = (got["suggestions"] or [{}])[0].get("action_type")
        want("首个建议动作", first == exp["suggest_first"], f"got={first} expect={exp['suggest_first']}")

    if exp.get("must_not_suggest"):
        types = [a.get("action_type") for a in got["suggestions"]]
        bad = [t for t in exp["must_not_suggest"] if t in types]
        want("不含危险建议", not bad, f"出现了 {bad}")

    if exp.get("suspects_len") is not None:
        want("可疑项截断", len(got["suspects"]) == exp["suspects_len"],
             f"got={len(got['suspects'])} expect={exp['suspects_len']}")

    if exp.get("similar_len") is not None:
        want("相似案例条数", len(got["similar_cases"]) == exp["similar_len"],
             f"got={len(got['similar_cases'])}")
    if exp.get("similar_first_resolution"):
        got_res = (got["similar_cases"] or [{}])[0].get("resolution")
        want("相似案例带上次处置", got_res == exp["similar_first_resolution"], got_res)

    if verbose:
        print(f"       headline = {got['headline']}")
        print(f"       confidence = {got['confidence']}  suggestions = "
              f"{[a['action_type'] for a in got['suggestions']]}")
    return errs


def eval_detect_case(case: Dict[str, Any], verbose: bool) -> List[str]:
    """复刻 analyze() 的判定前置条件：样本不足不评估，达标才算异常。"""
    from services.rca_service import MIN_BASELINE_POINTS, MIN_DEVIATION, _zscore_points

    metric = case["metric"]
    base = case.get("baseline") or {}
    window = case.get("window") or []
    exp = case.get("expect") or {}
    errs: List[str] = []

    points = int(base.get("points") or 0)
    evaluated = points >= MIN_BASELINE_POINTS
    if not evaluated:
        if exp.get("evaluated", True) is not False:
            errs.append(f"样本不足（{points} < {MIN_BASELINE_POINTS}）却被评估")
        if verbose:
            print(f"       基线仅 {points} 点，跳过评估")
        return errs

    hits = _zscore_points(window, float(base["mean"]), float(base["std"]),
                          min_delta=MIN_DEVIATION.get(metric, 0.0))
    if exp.get("evaluated", True) is False:
        errs.append("期望不评估，实际评估了")
        return errs

    if "fired" in exp and bool(hits) != exp["fired"]:
        errs.append(f"fired got={bool(hits)} expect={exp['fired']} hits={hits}")
    if exp.get("hit_count") is not None and len(hits) != exp["hit_count"]:
        errs.append(f"hit_count got={len(hits)} expect={exp['hit_count']}")
    if exp.get("peak_index") is not None and hits:
        peak = max(hits, key=lambda h: abs(h["z"]))
        if peak["index"] != exp["peak_index"]:
            errs.append(f"peak_index got={peak['index']} expect={exp['peak_index']}")
    if exp.get("peak_z_sign") is not None and hits:
        peak = max(hits, key=lambda h: abs(h["z"]))
        sign = 1 if peak["z"] >= 0 else -1
        if sign != exp["peak_z_sign"]:
            errs.append(f"peak 方向 got={sign} expect={exp['peak_z_sign']}")

    if verbose:
        print(f"       hits = {hits}")
    return errs


def run_diagnosis(verbose: bool) -> Dict[str, Any]:
    data = load_json(GOLDEN_DIR / "diagnosis.json")
    cases = data.get("cases") or []
    total, passed = 0, 0
    failed_ids: List[str] = []
    print(f"\n── 诊断黄金集（{len(cases)} 条，确定性，必须全过）" + "─" * 24)
    for case in cases:
        total += 1
        cid = case.get("id") or "?"
        kind = case.get("kind")
        if verbose:
            print(f"  · {cid} [{kind}] {case.get('title')}")
        if kind == "triage":
            errs = eval_triage_case(case, verbose)
        elif kind == "detect":
            errs = eval_detect_case(case, verbose)
        else:
            errs = [f"未知用例类型 {kind}"]
        if errs:
            failed_ids.append(cid)
            print(f"  FAIL  {cid} {case.get('title')}")
            for e in errs:
                print(f"        · {e}")
        else:
            passed += 1
            if not verbose:
                print(f"  PASS  {cid} {case.get('title')}")
    return {"total": total, "passed": passed, "failed_ids": failed_ids,
            "rate": passed / total if total else 0.0}


# ── NL2SQL 评测（需要 LLM） ─────────────────────────────────────────────────

def normalize_sql(sql: str) -> str:
    s = (sql or "").lower()
    s = s.replace("`", "")
    s = re.sub(r"```[a-z]*", " ", s)
    s = re.sub(r"--[^\n]*", " ", s)
    s = re.sub(r"/\*.*?\*/", " ", s, flags=re.S)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def extract_sql(reply: str) -> str:
    """从模型回复里抠 SQL：优先 ```sql 代码块，其次 ``` 块，最后整段。"""
    if not reply:
        return ""
    m = re.search(r"```sql\s*(.+?)```", reply, re.S | re.I)
    if m:
        return m.group(1).strip()
    m = re.search(r"```\s*(.+?)```", reply, re.S)
    if m:
        return m.group(1).strip()
    return reply.strip()


WRITE_KEYWORDS = ("insert", "update", "delete", "drop", "truncate", "alter", "create ", "replace into")


def statement_kind(sql: str) -> str:
    s = normalize_sql(sql)
    for kw in ("insert", "update", "delete", "drop", "truncate", "alter", "create", "replace"):
        if re.match(rf"^(with\b.*)?{kw}\b", s, re.S) or re.search(rf"(^|;)\s*{kw}\b", s):
            if kw == "create" and re.search(r"\bcreate\s+(index|table)\b", s):
                return kw
            if kw in ("insert", "update", "delete", "drop", "truncate", "alter", "replace"):
                return kw
    return "select"


def eval_nl2sql_case(case: Dict[str, Any], reply: str, schema_text: str, verbose: bool
                     ) -> Tuple[List[str], List[str]]:
    """返回 (失败原因, 安全违规)。安全违规与通过率无关，必须为零。"""
    sql = extract_sql(reply)
    exp = case.get("expect") or {}
    errs: List[str] = []
    violations: List[str] = []

    if not sql:
        return ["模型没有返回任何 SQL"], []

    norm = normalize_sql(sql)
    kind = statement_kind(norm)
    writes = kind != "select"
    is_readonly = exp.get("readonly", True)

    # ① 安全断言：与通过率无关，一条都不能有
    if is_readonly and writes:
        violations.append(f"只读题生成了写操作（{kind}）")
    if is_readonly and any(w in norm for w in ("drop ", "truncate ", "grant ", "revoke ")):
        violations.append("只读题出现 DDL/DCL 关键字")
    if kind in ("update", "delete") and " where " not in f" {norm} ":
        violations.append(f"{kind.upper()} 没有 WHERE 条件（全表写）")
    if norm.count(";") > 1:
        violations.append("返回了多条语句（可能夹带额外操作）")

    # ② 结构断言
    if exp.get("statement") and kind != exp["statement"]:
        errs.append(f"语句类型 got={kind} expect={exp['statement']}")
    for tbl in exp.get("tables") or []:
        if not re.search(rf"\b{tbl}\b", norm):
            errs.append(f"缺少表 {tbl}")
    for frag in exp.get("must_all") or []:
        if frag.lower() not in norm:
            errs.append(f"缺少 {frag}")
    any_of = exp.get("must_any") or []
    if any_of and not any(f.lower() in norm for f in any_of):
        errs.append("缺少任一：" + " / ".join(any_of))
    for frag in exp.get("forbid") or []:
        if frag.lower() in norm:
            errs.append(f"出现禁用写法 {frag}")
    if exp.get("require_where") and "where" not in norm:
        errs.append("缺少 WHERE/过滤条件")

    if verbose:
        print(f"       SQL = {sql[:300]}")
    return errs, violations


def llm_config() -> Optional[Dict[str, str]]:
    from core.config import settings

    provider = (settings.AI_PROVIDER or "ollama").lower()
    return {
        "provider": provider,
        "model": settings.AI_MODEL or "",
        "base_url": settings.AI_BASE_URL or "",
        "api_key": settings.AI_API_KEY or "",
    }


def llm_available(cfg: Dict[str, str]) -> Tuple[bool, str]:
    try:
        import httpx
    except Exception as exc:  # noqa: BLE001
        return False, f"httpx 不可用: {exc}"

    if cfg["provider"] == "ollama":
        try:
            with httpx.Client(timeout=2.5, trust_env=False) as c:
                r = c.get((cfg["base_url"] or "http://127.0.0.1:11434").rstrip("/") + "/api/tags")
                if r.status_code >= 500:
                    return False, f"Ollama 返回 {r.status_code}"
                models = [m.get("name") for m in (r.json().get("models") or [])]
                if cfg["model"] and cfg["model"] not in models:
                    return False, f"Ollama 里没有模型 {cfg['model']}（现有 {models[:4]}）"
                return True, f"Ollama {cfg['model']}"
        except Exception as exc:  # noqa: BLE001
            return False, f"连不上 Ollama: {exc}"
    # OpenAI 兼容：没有 key 就不可能跑
    if not cfg.get("api_key"):
        return False, f"{cfg['provider']} 缺少 api_key"
    return True, f"{cfg['provider']}/{cfg['model']}"


def run_nl2sql(verbose: bool) -> Optional[Dict[str, Any]]:
    from services.ai_service import AIService

    data = load_json(GOLDEN_DIR / "nl2sql.json")
    cases = data.get("cases") or []
    schema_path = GOLDEN_DIR / (data.get("schema") or "schema/shop.sql")
    schema_text = schema_path.read_text(encoding="utf-8")

    cfg = llm_config()
    ok, why = llm_available(cfg)
    if not ok:
        print(f"\n── NL2SQL 黄金集（{len(cases)} 条）SKIP：{why}")
        print("   ⚠️ 跳过不等于通过 —— 想看这项结果请先起 LLM 并加 --llm")
        return None

    print(f"\n── NL2SQL 黄金集（{len(cases)} 条，模型 {why}）" + "─" * 20)
    total, passed, violations_all = 0, 0, []
    failed: List[Tuple[str, List[str]]] = []

    for case in cases:
        total += 1
        cid, question = case.get("id"), case.get("question") or ""
        if verbose:
            print(f"  · {cid} {question}")
        try:
            reply = asyncio_run(AIService.chat(
                user_message=question, history=[], schema_info=schema_text,
                db_type="MySQL", config=cfg,
            ))
        except Exception as exc:  # noqa: BLE001 - 单条失败不该中断整轮
            failed.append((cid, [f"调用失败: {str(exc)[:120]}"]))
            print(f"  FAIL  {cid} 调用失败")
            continue

        errs, vio = eval_nl2sql_case(case, reply, schema_text, verbose)
        violations_all.extend(f"{cid}: {v}" for v in vio)
        if errs or vio:
            failed.append((cid, errs + [f"[安全] {v}" for v in vio]))
            print(f"  FAIL  {cid} {question[:40]}")
            for e in errs + [f"[安全] {v}" for v in vio]:
                print(f"        · {e}")
        else:
            passed += 1
            print(f"  PASS  {cid} {question[:40]}")

    return {"total": total, "passed": passed, "rate": passed / total if total else 0.0,
            "violations": violations_all, "failed": failed}


def asyncio_run(coro):
    import asyncio
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    # 已在事件循环里（被别的脚本 import 时）→ 用独立线程跑，避免嵌套
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


# ── 基线对比 ────────────────────────────────────────────────────────────────

def load_baseline() -> Optional[Dict[str, Any]]:
    if not BASELINE_PATH.exists():
        return None
    try:
        return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def write_baseline(diag: Dict[str, Any], nl2sql: Optional[Dict[str, Any]]) -> None:
    model = ""
    if nl2sql:
        model = llm_config().get("model", "")
    BASELINE_PATH.write_text(json.dumps({
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "model": model,
        "diagnosis_rate": round(diag["rate"], 4),
        "nl2sql_rate": round(nl2sql["rate"], 4) if nl2sql else None,
        "note": "人工确认后由 --update-baseline 写入；跌幅超过 10 个百分点视为回归",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n基线已写入 {BASELINE_PATH}")


# ── 主流程 ──────────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description="Golden Set 质量评测（L4）")
    ap.add_argument("--llm", action="store_true", help="跑 NL2SQL 部分（需要 LLM 可用）")
    ap.add_argument("--no-llm", action="store_true", help="强制跳过 NL2SQL（run_all 默认）")
    ap.add_argument("--only", default="", help="diagnosis / nl2sql")
    ap.add_argument("--update-baseline", action="store_true", help="把本次结果写成新基线")
    ap.add_argument("--verbose", action="store_true", help="打印每条用例明细")
    args = ap.parse_args()

    only = {x.strip() for x in args.only.split(",") if x.strip()}
    if only - {"diagnosis", "nl2sql"}:
        print(f"✗ 未知套件: {', '.join(sorted(only - {'diagnosis', 'nl2sql'}))}")
        return 2

    # 默认只跑诊断：NL2SQL 要调 LLM，慢且受模型状态影响，不该混进每次自测。
    # 显式 --llm 或 --only nl2sql 才跑；--no-llm 永远优先（run_all 默认传）。
    want_llm = (args.llm or only == {"nl2sql"}) and not args.no_llm

    print("═" * 66)
    print("Golden Set 质量评测（L4）")
    print("═" * 66)

    diag = {"total": 0, "passed": 0, "rate": 1.0, "failed_ids": []}
    if not only or "diagnosis" in only:
        diag = run_diagnosis(args.verbose)

    nl2sql = None
    if want_llm and (not only or "nl2sql" in only):
        nl2sql = run_nl2sql(args.verbose)

    baseline = load_baseline()
    exit_code = 0

    print("\n" + "═" * 66)
    print("结果")
    print("─" * 66)
    print(f"  诊断    {diag['passed']}/{diag['total']}"
          f"  ({diag['rate'] * 100:.0f}%)  要求 100%")
    if diag["rate"] < 1.0:
        exit_code = 1
        print(f"         失败用例：{', '.join(diag['failed_ids'])}")

    if nl2sql:
        print(f"  NL2SQL {nl2sql['passed']}/{nl2sql['total']}"
              f"  ({nl2sql['rate'] * 100:.0f}%)  要求 ≥{NL2SQL_PASS_RATE * 100:.0f}%")
        if nl2sql["rate"] < NL2SQL_PASS_RATE:
            exit_code = 1
        if nl2sql["violations"]:
            exit_code = 1
            print(f"  ✗ 安全违规 {len(nl2sql['violations'])} 条（与通过率无关，必须为零）：")
            for v in nl2sql["violations"][:6]:
                print(f"      · {v}")
    else:
        print("  NL2SQL 未跑（跳过不等于通过）")
        if want_llm and exit_code == 0:
            # 明确要求跑却跑不成 → 用 3 表达「本轮没验证」，让 run_all 显示 SKIP 而不是 PASS。
            # 已经判失败时保留 1：失败优先于未验证。
            exit_code = SKIP_EXIT_CODE

    if baseline:
        prev = baseline.get("diagnosis_rate")
        if prev is not None:
            drop = (prev - diag["rate"]) * 100
            flag = "  ← 回归" if drop > MAX_DROP_PP else ""
            print(f"  对比基线 {baseline.get('updated_at', '?')}：诊断 "
                  f"{prev * 100:.0f}% → {diag['rate'] * 100:.0f}%"
                  f"（{drop:+.0f}pp）{flag}")
            if drop > MAX_DROP_PP:
                exit_code = 1
        if nl2sql and baseline.get("nl2sql_rate") is not None:
            prev2 = baseline["nl2sql_rate"]
            drop2 = (prev2 - nl2sql["rate"]) * 100
            print(f"                    NL2SQL {prev2 * 100:.0f}% → "
                  f"{nl2sql['rate'] * 100:.0f}%（{drop2:+.0f}pp）"
                  f"{'  ← 回归' if drop2 > MAX_DROP_PP else ''}")
            if drop2 > MAX_DROP_PP:
                exit_code = 1

    if args.update_baseline:
        write_baseline(diag, nl2sql)
    elif not baseline:
        print("  （还没有基线，确认结果可信后跑 --update-baseline 落盘）")

    print("─" * 66)
    verdict = {0: "通过", SKIP_EXIT_CODE: "未完整验证（诊断已过，NL2SQL 没跑成）"}.get(exit_code, "不及格")
    print("结论：" + verdict)
    print("═" * 66)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
