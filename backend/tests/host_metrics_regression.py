"""
Step 22 宿主机层指标回归脚本

覆盖：
    1. is_local_host：回环 / 本机 IP / 主机名 → True，远程地址 → False
    2. sample_host_metrics 输出 8 项指标，且数值合法（百分比 0-100，速率 >= 0）
    3. 连续采样能算出速率（第二次调用出现 *_per_sec）
    4. /metrics 渲染：本机实例含 dbm_host_*，远程实例不含（远程不采，不伪造 0）
    5. HOST_METRICS_ENABLED=False 时整层关闭
    6. RCA _host_evidence：iowait / 内存 / CPU / 磁盘满 四类阈值各出一条嫌疑
    7. RCA _host_evidence：远程实例如实降级（supported=False + reason）
    8. RCA _host_evidence：同机但无样本 → supported=True 且 metrics 为空
    9. TREND_METRICS 已注册 host_* 语义名，PromQL 用 instance_id 过滤

运行（需后端不必启动，纯本地采集与纯函数校验）：
    cd backend && source venv/bin/activate && python tests/host_metrics_regression.py
"""
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import settings  # noqa: E402
from services import host_metrics  # noqa: E402
from services.host_metrics import is_local_host, sample_host_metrics  # noqa: E402
from services.metrics_exporter import MetricsExporter  # noqa: E402
from services.rca_service import RCAService  # noqa: E402
from services.vm_client import TREND_METRICS, build_trend_promql  # noqa: E402

PASS, FAIL = "✅", "❌"
results = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok))
    print(f"{PASS if ok else FAIL} {name}{(' — ' + detail) if detail else ''}")


class FakeInst:
    def __init__(self, name: str, host: str, db_type: str = "mysql"):
        self.name = name
        self.host = host
        self.db_type = db_type
        self.port = 3306
        self.username = "root"


EXPECTED = {
    "dbm_host_cpu_percent",
    "dbm_host_iowait_percent",
    "dbm_host_mem_used_percent",
    "dbm_host_disk_io_read_bytes_per_sec",
    "dbm_host_disk_io_write_bytes_per_sec",
    "dbm_host_disk_used_percent",
    "dbm_host_net_bytes_recv_per_sec",
    "dbm_host_net_bytes_sent_per_sec",
}


def test_is_local() -> None:
    for h in ("127.0.0.1", "localhost", "::1"):
        check(f"is_local_host({h}) 为 True", is_local_host(h) is True)
    for h in ("192.168.56.101", "10.0.0.5", "db.prod.internal", ""):
        check(f"is_local_host({h!r}) 为 False", is_local_host(h) is False)
    check("is_local_host(None) 为 False", is_local_host(None) is False)


def test_sample() -> str:
    first = sample_host_metrics()
    check("首次采样返回非空", bool(first), f"{len(first)} 项")
    check("首次采样含内存与磁盘使用率",
          "dbm_host_mem_used_percent" in first and "dbm_host_disk_used_percent" in first)

    time.sleep(1.6)
    second = sample_host_metrics()
    missing = EXPECTED - set(second)
    check("第二次采样 8 项齐全", not missing, f"缺失 {sorted(missing)}" if missing else "")

    pct_ok = all(0 <= second.get(k, 0) <= 100 for k in
                 ("dbm_host_cpu_percent", "dbm_host_iowait_percent",
                  "dbm_host_mem_used_percent", "dbm_host_disk_used_percent"))
    check("百分比类指标在 0-100 区间", pct_ok,
          f"cpu={second.get('dbm_host_cpu_percent')} mem={second.get('dbm_host_mem_used_percent')} "
          f"disk={second.get('dbm_host_disk_used_percent')}")

    rate_ok = all(second.get(k, -1) >= 0 for k in EXPECTED if k.endswith("_per_sec"))
    check("速率类指标非负", rate_ok)
    return "ok"


async def test_render() -> None:
    local_txt = await MetricsExporter.render(FakeInst("localmysql", "127.0.0.1"), "", 1)
    host_lines = [l for l in local_txt.splitlines()
                  if l.startswith("dbm_host_") and not l.startswith("dbm_host_#")]
    check("本机实例 /metrics 输出 dbm_host_*", len(host_lines) >= 6, f"{len(host_lines)} 条")
    check("主机指标带 instance_id 标签",
          all('instance_id="1"' in l for l in host_lines))

    # db_type 用未实现采集的类型，避免脚本等 5s 连接超时（本项只关心 host 指标的有无）
    remote_txt = await MetricsExporter.render(
        FakeInst("remote", "192.168.56.101", db_type="postgresql"), "", 2)
    remote_host = [l for l in remote_txt.splitlines() if l.startswith("dbm_host_")]
    check("远程实例不输出 dbm_host_*（不伪造 0）", not remote_host, f"{len(remote_host)} 条")
    check("远程实例仍输出 dbm_up", "dbm_up{" in remote_txt)


def test_switch_off() -> None:
    settings.HOST_METRICS_ENABLED = False
    try:
        check("HOST_METRICS_ENABLED=False 时采样返回空", sample_host_metrics() == {})
    finally:
        settings.HOST_METRICS_ENABLED = True
    check("开关恢复后重新采样", bool(sample_host_metrics()))


def _summary(**overrides) -> dict:
    """构造 metric_summary 片段：RCA._host_evidence 只读 title/last/avg/max/baseline/unit"""
    base = {
        "host_cpu": {"title": "宿主机 CPU 使用率", "last": 20, "avg": 20, "max": 30,
                     "baseline": 20, "unit": "%"},
        "host_iowait": {"title": "宿主机 iowait 占比", "last": 0, "avg": 0, "max": 0,
                        "baseline": 0, "unit": "%"},
        "host_mem": {"title": "宿主机内存使用率", "last": 50, "avg": 50, "max": 55,
                     "baseline": 50, "unit": "%"},
        "host_disk_write": {"title": "宿主机磁盘写入吞吐", "last": 0, "avg": 0, "max": 1048576,
                            "baseline": 1048576, "unit": "B/s"},
        "host_disk_used": {"title": "宿主机磁盘使用率", "last": 40, "avg": 40, "max": 41,
                           "baseline": 40, "unit": "%"},
    }
    base.update(overrides)
    return base


def _titles(suspects, kind="host"):
    return [s["title"] for s in suspects if s["kind"] == kind]


def test_host_evidence() -> None:
    # 1) 全绿：不应产生任何 host 嫌疑
    suspects, timeline = [], []
    info = RCAService._host_evidence(FakeInst("m", "127.0.0.1"), _summary(), suspects, timeline)
    check("水位正常时无 host 嫌疑", not _titles(suspects), str(_titles(suspects)))
    check("水位正常时 supported=True 且有 metrics", info["supported"] is True and len(info["metrics"]) == 5)

    # 2) iowait 高
    suspects, timeline = [], []
    RCAService._host_evidence(
        FakeInst("m", "127.0.0.1"),
        _summary(host_iowait={"title": "iowait", "last": 28, "avg": 22, "max": 35,
                              "baseline": 3, "unit": "%"}),
        suspects, timeline)
    titles = _titles(suspects)
    check("iowait 峰值 35% → 磁盘 IO 瓶颈嫌疑", any("iowait" in t for t in titles), str(titles))
    check("iowait 嫌疑分数 >= 0.7", bool(suspects) and suspects[0]["score"] >= 0.7,
          str([s["score"] for s in suspects]))
    check("iowait 嫌疑写入时间线", any(t["type"] == "host" for t in timeline))

    # 3) 内存高
    suspects, timeline = [], []
    RCAService._host_evidence(
        FakeInst("m", "localhost"),
        _summary(host_mem={"title": "mem", "last": 96, "avg": 94, "max": 97,
                           "baseline": 80, "unit": "%"}),
        suspects, timeline)
    check("内存 97% → 内存接近耗尽嫌疑", any("内存" in t for t in _titles(suspects)), str(_titles(suspects)))

    # 4) CPU 饱和
    suspects, timeline = [], []
    RCAService._host_evidence(
        FakeInst("m", "127.0.0.1"),
        _summary(host_cpu={"title": "cpu", "last": 90, "avg": 88, "max": 93,
                           "baseline": 30, "unit": "%"}),
        suspects, timeline)
    check("CPU 93% → CPU 饱和嫌疑", any("CPU" in t for t in _titles(suspects)), str(_titles(suspects)))

    # 5) 磁盘写满
    suspects, timeline = [], []
    RCAService._host_evidence(
        FakeInst("m", "127.0.0.1"),
        _summary(host_disk_used={"title": "disk", "last": 96, "avg": 95, "max": 96,
                                 "baseline": 90, "unit": "%"}),
        suspects, timeline)
    check("磁盘 96% → 空间不足嫌疑", any("磁盘空间" in t for t in _titles(suspects)), str(_titles(suspects)))

    # 6) 写入突增（相对基线 3 倍以上且绝对值 > 20MB/s）
    suspects, timeline = [], []
    RCAService._host_evidence(
        FakeInst("m", "127.0.0.1"),
        _summary(host_disk_write={"title": "dw", "last": 50 * 1048576, "avg": 40 * 1048576,
                                  "max": 80 * 1048576, "baseline": 5 * 1048576, "unit": "B/s"}),
        suspects, timeline)
    check("写入 80MB/s（基线 5MB/s）→ 写入突增嫌疑",
          any("写入突增" in t for t in _titles(suspects)), str(_titles(suspects)))

    # 7) 绝对值够大但基线同样大 → 不应报
    suspects, timeline = [], []
    RCAService._host_evidence(
        FakeInst("m", "127.0.0.1"),
        _summary(host_disk_write={"title": "dw", "last": 60 * 1048576, "avg": 60 * 1048576,
                                  "max": 65 * 1048576, "baseline": 62 * 1048576, "unit": "B/s"}),
        suspects, timeline)
    check("写入高位但未超基线 3 倍 → 不报", not _titles(suspects), str(_titles(suspects)))


def test_degrade() -> None:
    # 远程实例：如实降级，不虚构数据
    suspects, timeline = [], []
    info = RCAService._host_evidence(FakeInst("r", "192.168.56.101"), _summary(), suspects, timeline)
    check("远程实例 supported=False", info["supported"] is False)
    check("远程实例给出原因且提到 node_exporter",
          bool(info.get("reason")) and "node_exporter" in info["reason"], str(info.get("reason")))
    check("远程实例不产生 host 嫌疑", not _titles(suspects))

    # 同机但窗口内没有样本
    suspects, timeline = [], []
    info = RCAService._host_evidence(FakeInst("m", "127.0.0.1"), {}, suspects, timeline)
    check("同机无样本 → supported=True 但 metrics 为空",
          info["supported"] is True and info["metrics"] == {})
    check("同机无样本时给出说明", bool(info.get("reason")), str(info.get("reason")))


def test_trend_metrics() -> None:
    for key in ("host_cpu", "host_iowait", "host_mem", "host_disk_used",
                "host_disk_read", "host_disk_write"):
        check(f"TREND_METRICS 注册 {key}", key in TREND_METRICS)
    promql = build_trend_promql("host_cpu", 7)
    check("host_cpu PromQL 带 instance_id 过滤", 'instance_id="7"' in promql, promql)
    check("host_cpu PromQL 指向 dbm_host_cpu_percent",
          promql.startswith("dbm_host_cpu_percent"), promql)


def main() -> int:
    print("=" * 62)
    print("Step 22 宿主机层指标回归")
    print("=" * 62)

    print("\n[1] 本机判定")
    test_is_local()

    print("\n[2] psutil 采样")
    test_sample()

    print("\n[3] /metrics 渲染边界")
    asyncio.run(test_render())

    print("\n[4] 开关")
    test_switch_off()

    print("\n[5] RCA 宿主机证据")
    test_host_evidence()

    print("\n[6] 降级行为")
    test_degrade()

    print("\n[7] 趋势指标语义层")
    test_trend_metrics()

    passed = sum(1 for _, ok in results if ok)
    total = len(results)
    print("\n" + "=" * 62)
    print(f"结果：{passed}/{total} 通过")
    print("=" * 62)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
