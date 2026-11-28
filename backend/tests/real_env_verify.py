"""真机采集验证：用真实实例跑 adapter，核对「声明了但采不到」。

与 m2~m7 的离线回归互补：
- 离线回归证明**逻辑**对（假游标、假 INFO 字典）；
- 本脚本证明**字段名与语义**对（真库、真版本）。

为什么必须分开
--------------
离线回归里所有 SQL 都是「我以为的字段名」。字段名写错时查询直接报错、
被降级链吞掉，而 EMITS 是手写的常量，于是覆盖率仍显示 100% ——
页面上只有一条平线，分不清「没采到」和「值就是 0」。2026-11-28 用
阿里云 ECS 上的 8 个实例做过一轮，抓到 motor/pymongo 版本冲突、
PG 回滚率双重乘 100、Redis keyspace 嵌套字典、TiDB 8.5 移除
SHOW GLOBAL STATUS 计数器等 6 个离线测不出来的问题。

用法
----
    export DBM_REAL_ENVS='{
      "mysql":    {"host":"1.2.3.4","port":3306,"username":"root","password":"***","database":"labdb"},
      "postgresql":{"host":"1.2.3.4","port":5432,"username":"labuser","password":"***","database":"labdb"}
    }'
    ./venv/bin/python tests/real_env_verify.py             # 全部
    ./venv/bin/python tests/real_env_verify.py redis tidb  # 指定库

凭据只从环境变量读，不落仓库、不写日志（异常信息里也不带密码）。

退出码
------
0 = 全部符合预期；1 = 有「声明了却采不到且不在 KNOWN_GAPS」的项。
这是本脚本的核心断言：**未解释的缺失必须变红**。
"""
import asyncio
import json
import os
import sys
import traceback
from typing import Any, Dict, List, Tuple

sys.path.insert(0, ".")

from services.metrics.adapters.base import split_key  # noqa: E402
from services.metrics.registry import adapter_for, coverage, get  # noqa: E402

#: 平台指标由 exporter 直接产生，与库类型无关，不参与「adapter 是否采到」的判定
_PLATFORM = ("dbm_up", "dbm_scrape_duration_seconds", "dbm_exporter_errors_total")

#: 允许「条件性缺失」的指标：值本身依赖于实例状态（有从库吗 / 有慢查询吗 /
#: 本机是否同机），缺失不代表实现错了。清单要短，长了就是在给自己找借口。
_CONDITIONAL = {
    "dbm_disk_used_pct",              # 只在与 exporter 同机时输出
    "dbm_repl_thread_up",             # 非从库没有 IO/SQL 线程
    "dbm_replication_delay_seconds",  # 非从库没有延迟
    "dbm_slow_query_ratio",           # 无样本时没有分母
    "dbm_rollback_ratio",             # 同上
    "dbm_tmp_disk_pct",               # 同上
    "dbm_sort_disk_pct",              # 同上
    "dbm_slow_query_ratio",           # 同上
    "dbm_questions_total",            # PG 需 pg_stat_statements
    "dbm_slow_queries_total",         # 同上
    "dbm_connections_limit",          # MongoDB 无静态上限；TiDB max_connections=0
    "dbm_pg_repl_lag_bytes",          # 单机没有复制
    "dbm_mongo_oplog_window_seconds",  # 单节点没有 oplog
    "dbm_redis_cluster_state_ok",     # 非集群没有 cluster_state
    "dbm_ob_server_down",             # 需 sys 租户
    "dbm_ob_server_disk_used_pct",    # 需 sys 租户
    "dbm_ob_tenant_mem_used_pct",     # 需 sys 租户
    "dbm_ob_slow_sql_recent",         # sql_audit 关闭或窗口内 0 行时不输出
    "dbm_ob_sql_error_ratio",         # 同上
    "dbm_ob_queue_time_avg_seconds",  # 同上
    "dbm_tidb_ddl_job_max_age_seconds",        # 无积压时为 NULL
    "dbm_tidb_coprocessor_wait_avg_seconds",   # 无慢查询样本
    # ClickHouse：query_log 是可关闭的（默认还带落盘延迟），窗口内为 0 行时
    # adapter 故意不输出（0 会被读成「一切正常」）；副本项需要 ReplicatedMergeTree，
    # 单节点单副本部署下 system.replicas 就是空表
    "dbm_ck_slow_queries_recent",
    "dbm_ck_query_error_ratio",
    "dbm_ck_replicas_readonly",
    "dbm_ck_replicas_queue",
    # Doris / StarRocks：倾斜度需要 >=2 个 BE 才有分母，单 BE 集群必然缺
    "dbm_doris_disk_skew_pct",
    "dbm_doris_tablet_skew_ratio",
    "dbm_sr_disk_skew_pct",
    "dbm_sr_tablet_skew_ratio",
    # Oracle：只有 DataGuard 部署才有 V$DATAGUARD_STATS 行；
    # 没有阻塞会话时 max_block 本来就该是 0，adapter 不输出（与「查不到」区分）
    "dbm_ora_dg_transport_lag_seconds",
    "dbm_ora_max_block_seconds",
    # Oracle PDB + 非 DBA 账号：V$SYSMETRIC / V$RESOURCE_LIMIT 返回 0 行（不报错），
    # 三项都有实现，只是这个部署形态给不出数据
    "dbm_ora_aas",
    "dbm_connections_max_used",
    "dbm_ora_undo_used_pct",
    # OB 4.x 的 information_schema.TABLES 不填 data_length/index_length，
    # 有表时算出 0 不可信，adapter 会跳过（见 _collect_capacity）
    "dbm_disk_used_bytes",
}

#: `unit="ratio"` 里本来就允许 >1 的指标（不是 0~1 的比例，而是倍数）
_RATIO_OVER_1 = {"dbm_redis_mem_fragmentation_ratio"}


class _Inst:
    """最小实例对象：adapter 只读这几个字段。"""

    def __init__(self, label: str, db_type: str, cfg: Dict[str, Any]) -> None:
        self.db_type = db_type
        self.host = cfg.get("host")
        self.port = cfg.get("port")
        self.username = cfg.get("username")
        self.database = cfg.get("database")
        self.name = f"real-{label}"
        #: TiDB 的第二数据源需要状态端口；模型上存的是 JSON 字符串，
        #: 这里按同样形态给，顺便验证 adapter 对字符串的解析分支
        self.extra_options = json.dumps(cfg.get("extra_options") or {}) or None


#: 采不到时给一句「下一步该改什么」，而不是只报名字
_HINTS = {
    "dbm_questions_total": "TiDB 这批累计计数器来自 :10080/metrics（extra_options.status_port）",
    "dbm_commit_total": "同上；若状态端口已开仍缺，说明没有显式事务标签",
    "dbm_conn_errors_total": "同上",
}


def _anomaly(name: str, value: float) -> str:
    """明显的量纲错误：unit 声明的范围被击穿。"""
    spec = get(name)
    if spec is None:
        return "注册表无此名"
    if spec.kind == "counter" and name.endswith("_total") and value < 0:
        return "counter 为负（rate() 会算出负值）"
    if spec.unit == "ratio" and name not in _RATIO_OVER_1 and not (0 <= value <= 1):
        return f"unit=ratio 但值 {value}，疑似 adapter 自己乘了 100"
    if spec.unit == "pct" and not (0 <= value <= 100):
        return f"unit=pct 但值 {value} 越界"
    return ""


async def check_one(label: str, cfg: Dict[str, Any]) -> Tuple[int, List[str]]:
    #: label 是环境变量里的键，db_type 决定路由。同一个 db_type 可以有多个实例
    #: （主库 / 从库），此时用 `"db_type": "mysql"` 显式指定，而不是复制一份 adapter。
    db_type = cfg.get("db_type") or label
    cls = adapter_for(db_type)
    print(f"\n{'=' * 76}\n{label}  db_type={db_type}  adapter={cls.__name__ if cls else None}")
    if cls is None:
        print("  ⊘ 未路由到 adapter（驱动缺失或未接入），跳过")
        return 0, []

    inst = _Inst(label, db_type, cfg)
    try:
        values = await cls.collect(inst, cfg.get("password") or "",
                                   instance_id=abs(hash(label)) & 0xFFFF, disk_ttl=0)
    except Exception as e:  # noqa: BLE001
        print(f"  ✗ collect 抛出 {type(e).__name__}: {e}")
        traceback.print_exc()
        return 1, [f"{label}: collect 异常 {type(e).__name__}"]

    emitted = {k if isinstance(k, str) else k[0] for k in values}
    declared = set(cls.EMITS)
    undeclared = emitted - declared
    missing = declared - emitted
    problems: List[str] = []

    print(f"  实采 {len(values)} 条 / {len(emitted)} 个指标名（声明 {len(declared)}）")
    if undeclared:
        print(f"  ✗ 输出未在 EMITS 里声明: {sorted(undeclared)}")
        problems.append(f"{label}: 未声明输出 {sorted(undeclared)}")

    unexplained = sorted(missing - _CONDITIONAL - set(getattr(cls, "KNOWN_GAPS", ())))
    if unexplained:
        print(f"  ✗ 声明了却采不到（且未解释）: {unexplained}")
        for name in unexplained:
            hint = _HINTS.get(name)
            if hint:
                print(f"       {name}: {hint}")
        problems.append(f"{label}: 无解释缺失 {unexplained}")
    explained = sorted(missing - set(unexplained))
    if explained:
        print(f"  · 本次未采到（条件性 / 已知缺口）: {explained}")

    for key in sorted(values, key=lambda k: str(k)):
        name, labels = split_key(key)
        spec = get(name)
        tag = ",".join(f"{a}={b}" for a, b in labels.items())
        flag = _anomaly(name, values[key])
        if flag:
            problems.append(f"{label}: {name} {flag}")
        print(f"    {name}{('{' + tag + '}') if tag else '':38s} "
              f"{values[key]:>18,.4f}  {spec.unit if spec else '?':6s}{'  ← ' + flag if flag else ''}")

    cov = coverage(db_type)
    scope = cov["applicable"] - cov["collected_platform"]
    print(f"  能力覆盖: {cov['collected']}/{scope} = {cov['pct']}%  缺口 {len(cov['missing'] or [])} 项")
    print(f"  本次实采: {len(emitted)}/{scope} —— 与上一行的差额都是条件性缺失（无从库/无样本/需 sys 租户）")
    return (1 if problems else 0), problems


async def main() -> int:
    raw = os.environ.get("DBM_REAL_ENVS")
    if not raw:
        print("未配置 DBM_REAL_ENVS，跳过真机验证（跳过不等于通过）")
        return 0
    envs: Dict[str, Dict[str, Any]] = json.loads(raw)
    targets = sys.argv[1:] or list(envs)
    unknown = [t for t in targets if t not in envs]
    if unknown:
        print(f"这些库没有配置连接信息: {unknown}")
        return 1

    failed = 0
    problems: List[str] = []
    for label in targets:
        rc, items = await check_one(label, envs[label])
        failed += rc
        problems.extend(items)

    print(f"\n{'=' * 76}")
    if problems:
        print(f"✗ {len(problems)} 个问题：")
        for p in problems:
            print("   -", p)
        return 1
    print("✓ 全部符合预期（缺失项都有条件性/缺口解释）")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
