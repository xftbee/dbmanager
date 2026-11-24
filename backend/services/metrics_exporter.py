"""
Prometheus 指标导出器（multi-target 模式）

设计要点
--------
1. DBManager 自身作为 exporter，而不是给每种数据库部署官方 exporter ——
   达梦 DM8 / OceanBase / StarRocks 等没有官方 exporter，自建可一次覆盖全部数据库类型，
   且复用已有的连接与适配逻辑。
2. 单次采集只建一次连接、批量查询，整体受 METRICS_SCRAPE_TIMEOUT 限制。
3. **采集失败绝不抛异常**：输出 `dbm_up 0` 并累加 `dbm_exporter_errors_total`，
   保证抓取端每次都能拿到合法响应，否则整批指标都会丢失。
4. 输出内容只含指标名与数值，严禁包含表名、SQL、实例密码等业务信息。

职责边界（M0 重构后）
--------------------
本模块只做两件事：**按库类型选 adapter**、**把结果渲染成 Prometheus 文本**。
指标叫什么、属于哪一类、单位与 HELP 全部定义在 `services/metrics/specs/`，
各库怎么取数定义在 `services/metrics/adapters/`。这里不再出现任何
`SHOW GLOBAL STATUS` 或指标名字面量 —— 否则「目录」和「实现」又会分裂成两份。
"""
import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

from models.connection import DbConnection
from services.host_metrics import is_local_host, sample_host_metrics
from services.metrics import adapter_for, get as get_spec
from services.metrics.adapters.base import split_key

logger = logging.getLogger(__name__)

# 采集失败累计计数（进程内，重启归零，符合 counter 语义）
_error_counter: Dict[int, int] = {}

# 平台统一指标：由本模块直接产出，不属于任何 adapter
_PLATFORM_LABELS = ("dbm_up", "dbm_scrape_duration_seconds", "dbm_exporter_errors_total")


def _escape_label(value: Any) -> str:
    """转义 Prometheus 标签值中的特殊字符"""
    s = str(value)
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _num(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


class MetricsExporter:
    """把各数据库实例的运行时指标渲染为 Prometheus 文本格式"""

    @staticmethod
    async def collect_values(
        instance: DbConnection,
        password: str,
        instance_id: int,
        scrape_timeout: int = 5,
        disk_ttl: int = 300,
    ) -> Dict[str, float]:
        """按库类型路由到 adapter 采集。连不上会抛异常，由 render 统一兜底。"""
        db_type = (instance.db_type or "").lower()
        adapter = adapter_for(db_type)
        if adapter is None:
            # 未接入的库类型：不采集，但也不算失败 —— up 仍为 1，只是没有业务指标。
            # 目录里这些指标会显示「待接入」，比伪造 0 诚实。
            logger.debug("实例 %s 类型 %s 暂未实现指标采集", instance_id, db_type)
            return {}
        return await asyncio.wait_for(
            adapter.collect(instance, password, instance_id, disk_ttl),
            timeout=scrape_timeout,
        )

    @staticmethod
    async def render(
        instance: DbConnection,
        password: str,
        instance_id: int,
        scrape_timeout: int = 5,
        disk_ttl: int = 300,
    ) -> str:
        """
        渲染为 Prometheus 文本格式（text/plain; version=0.0.4）。

        无论内部发生什么异常，本方法都会返回合法响应。
        """
        started = time.perf_counter()
        labels = (
            f'instance_id="{instance_id}",'
            f'instance_name="{_escape_label(instance.name)}",'
            f'db_type="{_escape_label(instance.db_type)}"'
        )

        values: Dict[str, float] = {}
        up = 1
        try:
            values = await MetricsExporter.collect_values(
                instance, password, instance_id, scrape_timeout, disk_ttl
            )
        except Exception as e:
            up = 0
            _error_counter[instance_id] = _error_counter.get(instance_id, 0) + 1
            logger.warning("实例 %s 采集失败: %s", instance_id, e)

        lines: List[str] = []
        # 同一指标可能有多条 series（conn_errors_total{type}、repl_thread_up{thread}），
        # HELP / TYPE 只能出现一次 —— 重复写会被 Prometheus 判为格式错误整批丢弃。
        declared: set = set()

        def emit(name: str, value: Any, labels_extra: Optional[Dict[str, str]] = None) -> None:
            """按注册表输出一条 series。注册表缺失时退回旧逻辑并记 warning ——
            这种情况说明 adapter 输出了一个没声明的指标，测试会失败，生产上不能因此丢数据。"""
            spec = get_spec(name)
            if spec is None:
                logger.warning("指标 %s 未在注册表声明，按默认规则输出", name)
                kind = "counter" if name.endswith("_total") else "gauge"
                help_text = name
            else:
                kind = spec.kind
                help_text = spec.help
                # 声明了标签却输出不带标签的 series，会让下游 sum() 与 by() 行为不一致；
                # 反过来输出未声明的标签，则是实现与目录脱节。两种都只在本进程日志里提示，
                # 真正的拦截在 tests/metrics_catalog_regression.py。
                want = set(spec.labels)
                got = set((labels_extra or {}).keys())
                if want != got:
                    logger.debug("指标 %s 标签不符（声明 %s / 实际 %s）", name, want, got)
            if name not in declared:
                declared.add(name)
                lines.append(f"# HELP {name} {help_text}")
                lines.append(f"# TYPE {name} {kind}")
            full = labels
            if labels_extra:
                full += "," + ",".join(
                    f'{k}="{_escape_label(v)}"' for k, v in labels_extra.items()
                )
            lines.append(f"{name}{{{full}}} {value}")

        emit("dbm_up", up)
        emit("dbm_scrape_duration_seconds", round(time.perf_counter() - started, 4))
        emit("dbm_exporter_errors_total", _error_counter.get(instance_id, 0))

        for key, value in values.items():
            name, extra = split_key(key)
            emit(name, value, extra)

        # ── 宿主机层指标（仅与 exporter 同机的实例）─────────────────
        # 远程实例不输出 dbm_host_*：没有 agent 就采不到，编一个 0 会污染基线告警。
        # 单独 try 包裹，主机采集失败绝不影响已经渲染好的 DB 指标。
        if is_local_host(getattr(instance, "host", None)):
            try:
                for key, value in sample_host_metrics().items():
                    name, extra = split_key(key)
                    emit(name, value, extra)
            except Exception as e:  # noqa: BLE001
                logger.debug("宿主机指标渲染失败 instance=%s: %s", instance_id, e)

        return "\n".join(lines) + "\n"


__all__ = ["MetricsExporter", "_PLATFORM_LABELS"]
