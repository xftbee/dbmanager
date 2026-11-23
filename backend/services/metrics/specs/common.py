"""采集自身指标 + 宿主机资源指标（与库类型无关）。

L1 资源层不区分数据库类型：一次实现，MySQL / PG / Oracle / OB 全部复用。
唯一约束是「只在实例与 exporter 同机时输出」—— 没有 agent 就采不到，
输出 0 会污染基线告警（见 host_metrics.py 的采集边界说明）。
"""
from services.metrics.spec import MetricSpec

COMMON_METRICS = (
    # ── 采集自身（meta）────────────────────────────────────────────
    MetricSpec(
        name="dbm_up",
        category="availability",
        layer="L0",
        unit="bool",
        kind="gauge",
        help="实例连通性，1=正常 0=不可达",
        cloud_name="实例状态",
        note="采集异常时为 0，但不代表实例真的挂了；结合 dbm_exporter_errors_total 判断",
    ),
    MetricSpec(
        name="dbm_scrape_duration_seconds",
        category="meta",
        layer="meta",
        unit="s",
        kind="gauge",
        help="单次采集耗时（秒）",
        note="接近 METRICS_SCRAPE_TIMEOUT 说明该实例采集过慢，可能拖垮整轮抓取",
    ),
    MetricSpec(
        name="dbm_exporter_errors_total",
        category="meta",
        layer="meta",
        unit="count",
        kind="counter",
        help="采集失败累计次数",
        note="进程内计数，服务重启归零（符合 counter 语义，重启后被 Prometheus 视为新序列）",
    ),
    # ── 宿主机 / 数据盘资源（L1，仅同机）──────────────────────────
    MetricSpec(
        name="dbm_host_cpu_percent",
        category="resource",
        layer="L1",
        unit="%",
        kind="gauge",
        help="宿主机 CPU 使用率（不含 iowait）",
        cloud_name="CPU使用率",
        note="(total-idle-iowait)/total 两次采样差值；iowait 单独出指标，避免 IO 瓶颈被算进 CPU 繁忙",
    ),
    MetricSpec(
        name="dbm_host_iowait_percent",
        category="resource",
        layer="L1",
        unit="%",
        kind="gauge",
        help="宿主机 iowait 占比（仅 Linux 有该字段，其他平台恒为 0）",
        # 阿里云没有 iowait 监控项，最接近的「磁盘IOPS」语义不同（占比 vs 次数），
        # 硬对齐会虚高对齐度统计，所以留空并在此说明。
        cloud_name=None,
        note="macOS/Windows 无此字段恒为 0；不能据此判断「没有 IO 压力」。云厂商无对应项",
    ),
    MetricSpec(
        name="dbm_host_mem_used_percent",
        category="resource",
        layer="L1",
        unit="%",
        kind="gauge",
        help="宿主机内存使用率",
        cloud_name="内存使用率",
        note="含 cache/buffer 的已用率，与 free -m 的 used 口径不同",
    ),
    MetricSpec(
        name="dbm_host_disk_used_percent",
        category="resource",
        layer="L1",
        unit="%",
        kind="gauge",
        help="宿主机数据分区使用率",
        cloud_name="磁盘使用率",
        note="取数据分区而非 / 系统卷（macOS / 是只读系统卷，使用率恒定 5%）",
    ),
    MetricSpec(
        name="dbm_host_disk_io_read_bytes_per_sec",
        category="resource",
        layer="L1",
        unit="bytes/s",
        kind="gauge",
        help="宿主机磁盘读取吞吐（字节/秒）",
        cloud_name="磁盘吞吐量",
    ),
    MetricSpec(
        name="dbm_host_disk_io_write_bytes_per_sec",
        category="resource",
        layer="L1",
        unit="bytes/s",
        kind="gauge",
        help="宿主机磁盘写入吞吐（字节/秒）",
        cloud_name="磁盘吞吐量",
    ),
    MetricSpec(
        name="dbm_host_net_bytes_recv_per_sec",
        category="resource",
        layer="L1",
        unit="bytes/s",
        kind="gauge",
        help="宿主机网络接收吞吐（字节/秒）",
        cloud_name="网络流入带宽",
    ),
    MetricSpec(
        name="dbm_host_net_bytes_sent_per_sec",
        category="resource",
        layer="L1",
        unit="bytes/s",
        kind="gauge",
        help="宿主机网络发送吞吐（字节/秒）",
        cloud_name="网络流出带宽",
    ),
)
