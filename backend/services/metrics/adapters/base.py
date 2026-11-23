"""adapter 基类。

一个 adapter 只做两件事：连上目标库、把它的原生计数器折算成注册表里的指标名。
不做缓存策略之外的事，不碰 DBManager 自己的元数据库，不写业务数据。
"""
from typing import Any, Dict, Tuple


class BaseAdapter:
    """各库采集适配器基类"""

    #: 该 adapter 负责的库类型（仅用于自检，路由在 registry.adapter_for）
    db_type: str = ""

    #: 实际会输出的指标名。必须与注册表一一对应，测试会双向校验。
    EMITS: Tuple[str, ...] = ()

    @classmethod
    async def collect(
        cls,
        instance: Any,
        password: str,
        instance_id: int = 0,
        disk_ttl: int = 300,
    ) -> Dict[str, float]:
        """采集一次，返回 {指标名: 数值}。

        Args:
            instance:    实例配置对象（host / port / username / db_type）
            password:    解密后的密码
            instance_id: 实例 ID，用于进程内缓存的键（磁盘扫描 / 失败退避）
            disk_ttl:    重量级查询的缓存秒数

        约定：
        - 只返回**取到了值**的指标；取不到就不出现在 dict 里，
          由 exporter 决定不输出该 series（输出 0 会被下游当成真实值）。
        - 不抛「某一条查询失败」的异常，单条失败只跳过该条；只有连不上才抛。
        - 返回顺序即输出顺序，保持稳定便于 diff 快照。
        """
        raise NotImplementedError

    @classmethod
    def emits(cls) -> Tuple[str, ...]:
        return tuple(cls.EMITS)
