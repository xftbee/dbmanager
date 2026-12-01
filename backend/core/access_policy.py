"""访问控制策略：环境分级与审批路由的纯函数。

单独成文件的原因：这些判断决定「一条 SQL 能不能直接执行」「要几个人签字」，
是整套治理里最需要被测试钉死的部分。放进 service 会被 session、连接、
审计副作用缠住，测试只能整链路跑；抽成纯函数后可以穷举所有组合。

两个核心口径（都是踩过坑才定下来的）：

1. **审批级数取风险与环境的较大值**，不是相加。
   相加会让「prod 上的 SELECT」也要 2 级 —— 读操作并不改变数据，拦它只会
   把审批人变成橡皮章，最后所有人闭眼点通过，真正高危的 DROP 反而没人细看。
   取最大值的效果：dev 上 CRITICAL 依然 3 级（危险就是危险），
   prod 上 LOW 也要 2 级（环境本身就是风险）。

2. **环境的默认值是 dev，且未知环境按 prod 处理。**
   默认 dev 是因为新注册实例多半是试验库，误判成 prod 会让系统看起来处处设卡，
   诱发用户去找绕过路径。但**读不到环境**（字段为空、拼错）时必须按最严处理 ——
   这时候宁可多要一次签字，也不能让一条没标环境的 SQL 悄悄上生产。
"""

from typing import Any, Dict, List, Optional


# ── 环境 ────────────────────────────────────────────────────────────────
ENV_DEV = "dev"
ENV_TEST = "test"
ENV_STAGING = "staging"
ENV_PROD = "prod"

ENVS = (ENV_DEV, ENV_TEST, ENV_STAGING, ENV_PROD)

ENV_LABELS = {
    ENV_DEV: "开发",
    ENV_TEST: "测试",
    ENV_STAGING: "预发",
    ENV_PROD: "生产",
}

# 环境权重：越大越危险，用于比较与排序
ENV_WEIGHT = {ENV_DEV: 0, ENV_TEST: 1, ENV_STAGING: 2, ENV_PROD: 3}

# 各环境的最低审批级数（与风险级数取 max）
ENV_MIN_LEVELS = {ENV_DEV: 1, ENV_TEST: 1, ENV_STAGING: 2, ENV_PROD: 2}

# 该环境下是否禁止「绕过工单直接执行写操作」
ENV_REQUIRE_WORKFLOW = {ENV_DEV: False, ENV_TEST: False, ENV_STAGING: True, ENV_PROD: True}


def normalize_env(env: Optional[str]) -> str:
    """归一化环境值。未知或缺失一律按 prod —— 见模块头注释第 2 条。"""
    if not env:
        return ENV_PROD
    v = str(env).strip().lower()
    return v if v in ENVS else ENV_PROD


def env_weight(env: Optional[str]) -> int:
    return ENV_WEIGHT[normalize_env(env)]


def is_prod(env: Optional[str]) -> bool:
    return normalize_env(env) == ENV_PROD


def require_workflow(env: Optional[str]) -> bool:
    return ENV_REQUIRE_WORKFLOW[normalize_env(env)]


# ── 风险 ────────────────────────────────────────────────────────────────
RISK_LEVELS = ("LOW", "MEDIUM", "HIGH", "CRITICAL")
RISK_WEIGHT = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}

# 风险等级对应的审批级数
RISK_LEVELS_REQUIRED = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 3}


def normalize_risk(risk: Optional[str]) -> str:
    """未知风险按最高处理，理由同上：拿不准就多要签字。"""
    if not risk:
        return "CRITICAL"
    v = str(risk).strip().upper()
    return v if v in RISK_LEVELS else "CRITICAL"


def required_levels(risk: Optional[str], env: Optional[str]) -> int:
    """审批级数 = max(风险级数, 环境最低级数)。

    穷举结果（供回归对照）：
        dev     + LOW      → 1
        dev     + CRITICAL → 3
        staging + LOW      → 2
        prod    + LOW      → 2
        prod    + HIGH     → 3
        prod    + CRITICAL → 3
    """
    return max(RISK_LEVELS_REQUIRED[normalize_risk(risk)],
               ENV_MIN_LEVELS[normalize_env(env)])


# ── 哪些 SQL 属于「写操作」────────────────────────────────────────────────
# 只读语句在白名单里，其余一律视为写：未知语句类型按写处理，
# 因为「没识别出来」不等于「安全」。
READONLY_TYPES = {"SELECT", "SHOW", "DESC", "DESCRIBE", "EXPLAIN", "WITH"}


def is_write_sql(sql_type: Optional[str]) -> bool:
    if not sql_type:
        return True
    return str(sql_type).strip().upper() not in READONLY_TYPES


# ── 审批计划构造 ─────────────────────────────────────────────────────────
def default_level(level: int) -> Dict[str, Any]:
    """没有模板时的兜底一级：管理员或签。

    用 any 而不是 all：默认模板不知道这级有几个人在职，
    要求全员签字会让「只有一个管理员在线」时工单永远过不去。
    """
    return {"level": level, "mode": "any", "roles": ["admin"], "user_ids": []}


def build_plan(levels_required: int,
               template: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """按需要的级数产出审批计划。

    模板里定义的级数比需要的多 → 截断（少签一级不代表不安全，需要的级数已经是
    取大值的结果）；比需要的少 → 用管理员兜底补齐，并标记 `synthesized`，
    这样界面上能看出「这一级不是模板规定的，是系统补的」，避免以为模板生效了。

    返回的每一级都带 `synthesized` 布尔值。
    """
    tpl_levels: List[Dict[str, Any]] = []
    if template and isinstance(template.get("levels"), list):
        for raw in template["levels"]:
            if not isinstance(raw, dict):
                continue
            try:
                lv = int(raw.get("level"))
            except (TypeError, ValueError):
                continue
            mode = str(raw.get("mode") or "any").lower()
            if mode not in ("any", "all"):
                mode = "any"
            roles = [str(r) for r in (raw.get("roles") or []) if r]
            uids: List[int] = []
            for u in (raw.get("user_ids") or []):
                try:
                    uids.append(int(u))
                except (TypeError, ValueError):
                    continue
            tpl_levels.append({"level": lv, "mode": mode,
                               "roles": roles, "user_ids": uids,
                               "synthesized": False})
        tpl_levels.sort(key=lambda x: x["level"])

    plan: List[Dict[str, Any]] = []
    for i in range(1, levels_required + 1):
        picked = next((t for t in tpl_levels if t["level"] == i), None)
        if picked is None:
            plan.append(default_level(i) | {"synthesized": True})
        else:
            # 模板里既没角色也没具体人，等于这一级没人能签，同样兜底
            if not picked["roles"] and not picked["user_ids"]:
                plan.append(default_level(i) | {"synthesized": True})
            else:
                plan.append(picked)
    return plan
