"""
宿主机层指标采集（psutil）

为什么不用 node_exporter
------------------------
本平台约定「外部组件只有 VictoriaMetrics 一个」，再拉一个 exporter 意味着多一个
进程、多一份配置、多一个故障点；而 DBManager 本身就跑在数据库宿主上，用 psutil
直接读本机即可覆盖最常见场景（单机部署时数据库与平台同机）。

采集边界（重要）
----------------
**只采与 exporter 同机的实例**。远程主机需要 SSH / 远程 agent，与「直连不建隧道」
的约定冲突，且会引入凭据管理问题。远程实例不输出 `dbm_host_*` series，
下游（趋势图 / 基线 / RCA）按「无数据不参与判定」处理，不会误报。

指标口径
--------
| 指标 | 口径 |
|---|---|
| dbm_host_cpu_percent | (total - idle - iowait) / total，两次采样差值 |
| dbm_host_iowait_percent | iowait / total；**Linux 特有**，macOS/Windows 恒为 0 |
| dbm_host_mem_used_percent | 含 cache/buffer 的已用率（psutil.virtual_memory().percent） |
| dbm_host_disk_io_read/write_bytes_per_sec | 全盘累计字节差值 / 间隔秒 |
| dbm_host_disk_used_percent | 数据分区使用率（不是 / 系统卷） |
| dbm_host_net_bytes_recv/sent_per_sec | 全网卡累计字节差值 / 间隔秒 |

速率类指标依赖两次采样，进程刚启动后的第一次抓取只有瞬时值，
速率沿用上一次结果（首次为空），15~30s 后的第二次抓取即正常。
"""
from __future__ import annotations

import logging
import socket
import time
from typing import Any, Dict, List, Optional, Set

from core.config import settings

logger = logging.getLogger(__name__)

try:  # psutil 未安装时整层降级，DB 指标与采集链路不受影响
    import psutil
    _PSUTIL_OK = True
except Exception:  # noqa: BLE001 - 任何导入异常都视为不可用
    psutil = None  # type: ignore[assignment]
    _PSUTIL_OK = False
    logger.warning("psutil 未安装，宿主机层指标（dbm_host_*）不输出")

# 明确指向本机的写法；主机名解析放到 _local_ips() 里处理
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0", "[::1]", "ip6-localhost"}

# 磁盘使用率候选分区：macOS 的 / 是只读系统卷（使用率恒定 5%），真实数据在 Data 卷
_MOUNT_CANDIDATES = ["/System/Volumes/Data", "/", "C:\\", "D:\\"]

_HELP: Dict[str, str] = {
    "dbm_host_cpu_percent": "宿主机 CPU 使用率（不含 iowait）",
    "dbm_host_iowait_percent": "宿主机 iowait 占比（仅 Linux 有该字段，其他平台恒为 0）",
    "dbm_host_mem_used_percent": "宿主机内存使用率",
    "dbm_host_disk_io_read_bytes_per_sec": "宿主机磁盘读取吞吐（字节/秒）",
    "dbm_host_disk_io_write_bytes_per_sec": "宿主机磁盘写入吞吐（字节/秒）",
    "dbm_host_disk_used_percent": "宿主机数据分区使用率",
    "dbm_host_net_bytes_recv_per_sec": "宿主机网络接收吞吐（字节/秒）",
    "dbm_host_net_bytes_sent_per_sec": "宿主机网络发送吞吐（字节/秒）",
}

HOST_HELP = _HELP

_local_ips_cache: Optional[Set[str]] = None


def _local_ips() -> Set[str]:
    """本机所有 IP + 主机名（用于判定实例是否与 exporter 同机）"""
    global _local_ips_cache
    if _local_ips_cache is not None:
        return _local_ips_cache

    ips: Set[str] = {"127.0.0.1", "::1"}
    try:
        hostname = socket.gethostname()
        ips.add(hostname.lower())
        try:
            ips.add(socket.gethostbyname(hostname))
        except OSError:
            pass
        # 所有网卡地址（无线/有线/回环），gethostbyname_ex 在 macOS 上通常能给出全部
        try:
            _name, aliases, addr_list = socket.gethostbyname_ex(hostname)
            ips.update(addr_list)
            ips.update(a.lower() for a in aliases)
        except OSError:
            pass
    except OSError:
        pass

    _local_ips_cache = {ip.lower() for ip in ips if ip}
    return _local_ips_cache


def is_local_host(host: Optional[str]) -> bool:
    """实例 host 是否指向本机（决定是否输出 dbm_host_*）"""
    if not host:
        return False
    h = str(host).strip().lower()
    if not h:
        return False
    if h in _LOOPBACK_HOSTS:
        return True
    return h in _local_ips()


class _HostSampler:
    """带基线的采样器：速率类指标靠两次采样差值算出"""

    def __init__(self) -> None:
        self._last_ts: float = 0.0
        self._last_cpu: Any = None
        self._last_disk_io: Any = None
        self._last_net_io: Any = None
        self._last_rates: Dict[str, float] = {}
        self._mount: Optional[str] = None
        self._mount_resolved = False
        self._capture(time.time())

    # ── 内部 ──────────────────────────────────────────────────

    def _capture(self, ts: float) -> None:
        try:
            self._last_cpu = psutil.cpu_times()
        except Exception:  # noqa: BLE001
            self._last_cpu = None
        try:
            self._last_disk_io = psutil.disk_io_counters()
        except Exception:  # noqa: BLE001
            self._last_disk_io = None
        try:
            self._last_net_io = psutil.net_io_counters()
        except Exception:  # noqa: BLE001
            self._last_net_io = None
        self._last_ts = ts

    def _resolve_mount(self) -> Optional[str]:
        if self._mount_resolved:
            return self._mount
        self._mount_resolved = True

        configured = (settings.HOST_DISK_MOUNT or "").strip()
        if configured:
            self._mount = configured
            return self._mount

        for candidate in _MOUNT_CANDIDATES:
            try:
                psutil.disk_usage(candidate)
            except Exception:  # noqa: BLE001 - 分区不存在就试下一个
                continue
            self._mount = candidate
            break
        return self._mount

    # ── 对外 ──────────────────────────────────────────────────

    def sample(self) -> Dict[str, float]:
        """返回本次采集到的指标；任何单项失败都不影响其他项"""
        if not _PSUTIL_OK:
            return {}

        now = time.time()
        dt = now - self._last_ts
        out: Dict[str, float] = {}

        # 1) 内存（瞬时值）
        try:
            out["dbm_host_mem_used_percent"] = round(float(psutil.virtual_memory().percent), 2)
        except Exception as e:  # noqa: BLE001
            logger.debug("宿主机内存采集失败: %s", e)

        # 2) 磁盘使用率（瞬时值）
        mount = self._resolve_mount()
        if mount:
            try:
                out["dbm_host_disk_used_percent"] = round(float(psutil.disk_usage(mount).percent), 2)
            except Exception as e:  # noqa: BLE001
                logger.debug("宿主机磁盘使用率采集失败 mount=%s: %s", mount, e)

        # 3) CPU / iowait（差值）
        # 差值窗口太短（进程刚启动时几乎为 0）时算出的比例没有意义，直接跳过，
        # 下一轮抓取（15~30s 后）就有正常值。
        try:
            cur_cpu = psutil.cpu_times()
            if self._last_cpu is not None and dt >= 1.0:
                cur_total = float(sum(cur_cpu))
                last_total = float(sum(self._last_cpu))
                total_delta = cur_total - last_total
                if total_delta > 0:
                    idle_delta = float(cur_cpu.idle) - float(self._last_cpu.idle)
                    iowait_delta = float(getattr(cur_cpu, "iowait", 0.0)) - float(
                        getattr(self._last_cpu, "iowait", 0.0)
                    )
                    iowait_delta = max(0.0, iowait_delta)
                    busy = max(0.0, total_delta - idle_delta - iowait_delta)
                    self._last_rates["dbm_host_cpu_percent"] = round(busy / total_delta * 100, 2)
                    self._last_rates["dbm_host_iowait_percent"] = round(iowait_delta / total_delta * 100, 2)
                    out["dbm_host_cpu_percent"] = self._last_rates["dbm_host_cpu_percent"]
                    out["dbm_host_iowait_percent"] = self._last_rates["dbm_host_iowait_percent"]
        except Exception as e:  # noqa: BLE001
            logger.debug("宿主机 CPU 采集失败: %s", e)

        # 4) 磁盘 / 网络吞吐（差值）
        if dt >= 0.5:
            try:
                cur_disk = psutil.disk_io_counters()
                if cur_disk is not None and self._last_disk_io is not None:
                    self._last_rates["dbm_host_disk_io_read_bytes_per_sec"] = round(
                        max(0, cur_disk.read_bytes - self._last_disk_io.read_bytes) / dt, 2
                    )
                    self._last_rates["dbm_host_disk_io_write_bytes_per_sec"] = round(
                        max(0, cur_disk.write_bytes - self._last_disk_io.write_bytes) / dt, 2
                    )
            except Exception as e:  # noqa: BLE001
                logger.debug("宿主机磁盘 IO 采集失败: %s", e)

            try:
                cur_net = psutil.net_io_counters()
                if cur_net is not None and self._last_net_io is not None:
                    self._last_rates["dbm_host_net_bytes_recv_per_sec"] = round(
                        max(0, cur_net.bytes_recv - self._last_net_io.bytes_recv) / dt, 2
                    )
                    self._last_rates["dbm_host_net_bytes_sent_per_sec"] = round(
                        max(0, cur_net.bytes_sent - self._last_net_io.bytes_sent) / dt, 2
                    )
            except Exception as e:  # noqa: BLE001
                logger.debug("宿主机网络采集失败: %s", e)

            self._capture(now)

        # 间隔太短（同一秒内被多次抓取）时沿用上一轮速率，避免输出 0 造成趋势断点
        for key, value in self._last_rates.items():
            out.setdefault(key, value)
        return out


_sampler: Optional[_HostSampler] = None


def sample_host_metrics() -> Dict[str, float]:
    """进程级单例采样（多个本机实例共用一次采样，标签区分）"""
    global _sampler
    if not settings.HOST_METRICS_ENABLED or not _PSUTIL_OK:
        return {}
    if _sampler is None:
        try:
            _sampler = _HostSampler()
        except Exception as e:  # noqa: BLE001 - 初始化失败则永久关闭本层
            logger.warning("宿主机采样器初始化失败，本进程不再采集: %s", e)
            return {}
    try:
        return _sampler.sample()
    except Exception as e:  # noqa: BLE001
        logger.debug("宿主机采样失败: %s", e)
        return {}


def host_metric_names() -> List[str]:
    return list(_HELP)
