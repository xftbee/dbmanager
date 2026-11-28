"""DM8 真机采集验证（需在能加载 dmPython 的机器上跑）。

为什么不并进 `real_env_verify.py`
---------------------------------
`dmPython` 由达梦随安装包分发（`$DM_HOME/drivers/python/dmPython`），
PyPI 上没有，必须拿 DM 的 `include` + `bin` 就地编译一个 C 扩展。
所以「装不上驱动」的机器（macOS 开发机、纯离线 CI）根本 import 不了，
而 `real_env_verify.py` 的设计是「驱动缺失就跳过」，跳过的库会静默通过 ——
DM8 那 19 项就会一直是「从没在真机上跑过」的状态。

把它们分开：这个脚本要求驱动**必须**可用，缺了直接失败，不允许跳过。

跑法（以 DM 跑在 docker 里的场景为例）
--------------------------------------
1. 把 DM 客户端与驱动源码拷到宿主（示例，容器名按实际改）::

       docker cp dblab-dameng:/dm8/include              /tmp/dm8c/include
       docker cp dblab-dameng:/dm8/bin                  /tmp/dm8c/bin
       docker cp dblab-dameng:/dm8/drivers/python/dmPython /tmp/dmPython
       cd /tmp/dmPython && DM_HOME=/tmp/dm8c python3 setup.py build_ext --inplace

2. 指到驱动并给出连接信息（密码只从环境变量读）::

       export LD_LIBRARY_PATH=/tmp/dm8c/bin:$LD_LIBRARY_PATH
       export PYTHONPATH=/tmp/dmPython
       export DBM_DM_HOST=127.0.0.1 DBM_DM_PORT=5236
       export DBM_DM_USER=labuser DBM_DM_PASSWORD='***'
       ./venv/bin/python tests/real_env_verify_dm8.py

退出码：0 = 声明项全部采到或都有条件性解释；1 = 有未解释的缺失。

2026-11-28 首跑结论（DM8 V8 单机容器）
--------------------------------------
抓到 3 个离线回归测不出来的字段名错误，修复后 19 项里实采 18 项：

- `V$INSTANCE` 的状态列是 `STATUS$` 不是 `STATUS`（`[-2111] Invalid column name`）
  → 实例状态与 uptime 全丢；
- 会话视图是复数 `V$SESSIONS`，`V$SESSION` 不存在（`[-2106] Invalid table or view`）
  → 连接数 / 活跃数 / 等待数全丢；
- `V$SYSSTAT` 的列是 `NAME` + `STAT_VAL`，不是 `STAT_NAME`，也没有 `VALUE`
  → questions / commit / rollback / 命中率 / 全表扫描 / 排序占比全丢；
- 统计项名也是 DM 自己的一套：`sql executed count`、`logic read count`、
  `transaction commit count`、`multi-way sort count`，与 Oracle 的
  `execute count` / `session logical reads` 只是语义相近。

唯一没采到的是 `dbm_sort_disk_pct`：实例还没发生过排序，分子分母都是 0，
比例无定义 —— 属于条件性缺失（不补 0）。
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.metrics.adapters.base import split_key  # noqa: E402
from services.metrics.registry import coverage, get  # noqa: E402

#: 无排序样本时比例无定义，不输出（不是 0）
_CONDITIONAL = {
    "dbm_sort_disk_pct",
    "dbm_rollback_ratio",
    "dbm_replication_delay_seconds",   # 单机没有备库
    "dbm_dm_session_waiting",          # 没有等待会话时 SUM 返回 NULL
}

_RATIO_OVER_1 = set()


class _Inst:
    def __init__(self) -> None:
        self.db_type = "dm8"
        self.host = os.environ.get("DBM_DM_HOST", "127.0.0.1")
        self.port = int(os.environ.get("DBM_DM_PORT", "5236"))
        self.username = os.environ.get("DBM_DM_USER", "SYSDBA")
        self.database = ""
        self.name = "real-dm8"


def _anomaly(name: str, value: float) -> str:
    spec = get(name)
    if spec is None:
        return "注册表无此名"
    if spec.kind == "counter" and name.endswith("_total") and value < 0:
        return "counter 为负"
    if spec.unit == "ratio" and name not in _RATIO_OVER_1 and not (0 <= value <= 1):
        return f"unit=ratio 但值 {value}，疑似 adapter 自己乘了 100"
    if spec.unit == "pct" and not (0 <= value <= 100):
        return f"unit=pct 但值 {value} 越界"
    return ""


async def main() -> int:
    from services.metrics.adapters.dm8 import DM8Adapter, driver_available

    if not driver_available():
        print("✗ dmPython 不可用 —— 这个脚本不允许跳过，请先按文件头编译驱动")
        return 1

    password = os.environ.get("DBM_DM_PASSWORD")
    if not password:
        print("未配置 DBM_DM_PASSWORD")
        return 1

    inst = _Inst()
    try:
        values = await DM8Adapter.collect(inst, password, instance_id=7, disk_ttl=0)
    except Exception as e:  # noqa: BLE001
        print(f"✗ collect 抛出 {type(e).__name__}: {e}")
        return 1

    emitted = {k if isinstance(k, str) else k[0] for k in values}
    declared = set(DM8Adapter.EMITS)
    problems = []
    print(f"  {inst.host}:{inst.port}  实采 {len(values)} 条 / "
          f"{len(emitted)} 个指标名（声明 {len(declared)}）")
    if emitted - declared:
        problems.append(f"未声明输出 {sorted(emitted - declared)}")
    unexplained = sorted(declared - emitted - _CONDITIONAL
                         - set(getattr(DM8Adapter, "KNOWN_GAPS", ())))
    if unexplained:
        problems.append(f"声明了却采不到（且未解释）{unexplained}")
    explained = sorted(declared - emitted - set(unexplained))
    if explained:
        print(f"  · 本次未采到（条件性 / 已知缺口）: {explained}")

    for key in sorted(values, key=lambda k: str(k)):
        name, labels = split_key(key)
        tag = ",".join(f"{a}={b}" for a, b in labels.items())
        flag = _anomaly(name, values[key])
        if flag:
            problems.append(f"{name} {flag}")
        label = name + (f"{{{tag}}}" if tag else "")
        print(f"    {label:34s} {values[key]:>18,.4f}  "
              f"{get(name).unit if get(name) else '?':4s}"
              f"{'  ← ' + flag if flag else ''}")

    cov = coverage("dm8")
    scope = cov["applicable"] - cov["collected_platform"]
    print(f"  能力覆盖: {cov['collected']}/{scope} = {cov['pct']}%  "
          f"缺口 {len(cov['missing'] or [])} 项")
    print(f"  本次实采: {len(emitted)}/{scope}")

    if problems:
        print(f"\n✗ {len(problems)} 个问题：")
        for p in problems:
            print("   -", p)
        return 1
    print("\n✓ 符合预期（缺失项都有条件性解释）")
    return 0


if __name__ == "__main__":
    # 不用 asyncio.run()：DM 服务器上常见的是 Python 3.6（DM 自带的驱动就是
    # 按 3.6 编的），3.6 没有 asyncio.run
    _loop = asyncio.get_event_loop()
    sys.exit(_loop.run_until_complete(main()))
