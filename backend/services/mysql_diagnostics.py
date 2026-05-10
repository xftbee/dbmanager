# MySQL 参数诊断调优服务
import re
from typing import List, Dict, Any
from dataclasses import dataclass


@dataclass
class DiagnosticResult:
    parameter: str
    current_value: str
    recommended_value: str
    severity: str  # critical / warning / info
    reason: str
    category: str   # 性能 / 安全 / 可靠性


class MySQLParameterDiagnostics:
    # 诊断规则：参数名(正则) -> (推荐值/规则, 严重程度, 原因, 分类)
    RULES: List[Dict[str, Any]] = [
        {
            "param": "innodb_buffer_pool_size",
            "check": lambda v: _parse_size(v) < 128 * 1024 * 1024,
            "recommended": ">= 服务器内存的50-80%，如 1G/2G/4G",
            "severity": "critical",
            "reason": "InnoDB缓冲池过小，数据频繁磁盘IO，严重影响性能",
            "category": "性能",
        },
        {
            "param": "max_connections",
            "check": lambda v: int(v or 0) < 100,
            "recommended": "200-2000，根据并发需求调整",
            "severity": "warning",
            "reason": "最大连接数过低，高并发时会出现 'Too many connections'",
            "category": "性能",
        },
        {
            "param": "innodb_log_file_size",
            "check": lambda v: _parse_size(v) < 256 * 1024 * 1024,
            "recommended": ">= 256M，推荐 512M 或更高",
            "severity": "warning",
            "reason": "Redo日志文件过小，导致频繁checkpoint，影响写入性能",
            "category": "性能",
        },
        {
            "param": "slow_query_log",
            "check": lambda v: v.upper() != "ON",
            "recommended": "ON",
            "severity": "warning",
            "reason": "生产环境应开启慢查询日志，以便发现性能问题",
            "category": "运维",
        },
        {
            "param": "log_queries_not_using_indexes",
            "check": lambda v: v.upper() != "ON",
            "recommended": "ON（当 slow_query_log=ON 时）",
            "severity": "info",
            "reason": "记录未使用索引的查询，有助于发现全表扫描",
            "category": "运维",
        },
        {
            "param": "innodb_flush_log_at_trx_commit",
            "check": lambda v: v not in ("1", "2"),
            "recommended": "1（严格）/ 2（适中）",
            "severity": "critical",
            "reason": "设为0时事务日志每秒刷新一次，崩溃可能丢失1秒数据；设为1最安全",
            "category": "可靠性",
        },
        {
            "param": "sync_binlog",
            "check": lambda v: v == "0",
            "recommended": "1（主库）/ N>1（从库，接受一定风险提升性能）",
            "severity": "critical",
            "reason": "sync_binlog=0时-binlog不强制刷盘，服务器断电可能丢事务",
            "category": "可靠性",
        },
        {
            "param": "table_definition_cache",
            "check": lambda v: int(v or 0) < 1400,
            "recommended": ">= 2000，建议公式: table_definition_cache = 表数量 + 200",
            "severity": "info",
            "reason": "表定义缓存过小会导致频繁LRU驱逐和重新解析DDL",
            "category": "性能",
        },
        {
            "param": "table_open_cache",
            "check": lambda v: int(v or 0) < 2000,
            "recommended": ">= 2000，建议公式: table_open_cache = max_connections * 2",
            "severity": "warning",
            "reason": "表缓存过小会导致频繁打开/关闭表，增加开销",
            "category": "性能",
        },
        {
            "param": "wait_timeout",
            "check": lambda v: int(v or 0) > 28800,
            "recommended": "60-600秒，过长会导致大量空闲连接占用资源",
            "severity": "info",
            "reason": "非交互连接的空闲超时过长，占用连接资源",
            "category": "资源",
        },
        {
            "param": "interactive_timeout",
            "check": lambda v: int(v or 0) > 28800,
            "recommended": "60-600秒，与 wait_timeout 保持一致",
            "severity": "info",
            "reason": "交互式连接的空闲超时过长",
            "category": "资源",
        },
        {
            "param": "max_connect_errors",
            "check": lambda v: int(v or 0) < 100000,
            "recommended": ">= 100000，防止因网络抖动导致的连接限制",
            "severity": "info",
            "reason": "max_connect_errors 过小，主机被锁定后需要FLUSH HOSTS解锁",
            "category": "安全",
        },
        {
            "param": "innodb_io_capacity",
            "check": lambda v: int(v or 0) < 200,
            "recommended": "设置为 SSD: 2000-5000，机械盘: 200-400",
            "severity": "warning",
            "reason": "IO容量设置过低，InnoDB后台刷新脏页速度不足",
            "category": "性能",
        },
        {
            "param": "innodb_io_capacity_max",
            "check": lambda v: int(v or 0) < 2000,
            "recommended": "设置为 innodb_io_capacity 的 2 倍以上",
            "severity": "warning",
            "reason": "IO容量上限过低，峰值IO时刷新速度受限",
            "category": "性能",
        },
        {
            "param": "long_query_time",
            "check": lambda v: float(v or 0) > 5.0,
            "recommended": "1-3秒，过长会遗漏有意义的慢查询",
            "severity": "warning",
            "reason": "慢查询阈值过长，真正的性能问题可能被遗漏",
            "category": "运维",
        },
        {
            "param": "query_cache_type",
            "check": lambda v: v.upper() != "OFF",
            "recommended": "OFF（MySQL 8.0已移除Query Cache）",
            "severity": "warning",
            "reason": "Query Cache 在 MySQL 5.7 中已标记废弃，8.0 完全移除，且本身有锁竞争问题",
            "category": "性能",
        },
    ]

    @classmethod
    def diagnose(cls, variables: Dict[str, str]) -> List[DiagnosticResult]:
        results = []
        for rule in cls.RULES:
            param = rule["param"]
            if param not in variables:
                continue
            current = variables[param]
            try:
                if rule["check"](current):
                    results.append(DiagnosticResult(
                        parameter=param,
                        current_value=current,
                        recommended_value=rule["recommended"],
                        severity=rule["severity"],
                        reason=rule["reason"],
                        category=rule["category"],
                    ))
            except Exception:
                pass
        return results


def _parse_size(value: str) -> int:
    """解析 MySQL 大小参数，如 128M, 1G, 4K 返回字节数"""
    if not value:
        return 0
    value = value.strip().upper()
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([KMGT])?B?$", value)
    if not m:
        try:
            return int(value)
        except Exception:
            return 0
    num, unit = float(m.group(1)), (m.group(2) or "")
    multipliers = {"K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}
    return int(num * multipliers.get(unit, 1))
