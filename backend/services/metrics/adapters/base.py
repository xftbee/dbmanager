"""adapter 基类。

一个 adapter 只做两件事：连上目标库、把它的原生计数器折算成注册表里的指标名。
不做缓存策略之外的事，不碰 DBManager 自己的元数据库，不写业务数据。

关于标签（M1 起）
-----------------
有些指标天生是多条 series：连接失败要分 `type="max_connect"/"aborted"`，
复制线程要分 `thread="io"/"sql"`。把它们拍平成 `dbm_repl_io_thread_up` /
`dbm_repl_sql_thread_up` 之类，等于让告警规则记住每个库的拆分方式 —— 换库就要改规则。

所以采集结果允许两种键：
  - `"dbm_connections_current"`：无标签，绝大多数指标；
  - `labeled("dbm_conn_errors_total", type="max_connect")`：带标签。

用元组而不是「名字 + dict」是为了能当字典键（dict 不可哈希），并且顺序稳定
（`labeled()` 内部按 key 排序），同一组标签在任何调用路径下都是同一个键。
"""
from typing import Any, Dict, Tuple, Union

#: 采集结果的键：裸指标名，或（指标名, 已排序的标签对）
SeriesKey = Union[str, Tuple[str, Tuple[Tuple[str, str], ...]]]


def labeled(name: str, **labels: str) -> SeriesKey:
    """构造带标签的 series 键。标签值一律转成字符串并排序。"""
    return (name, tuple(sorted((str(k), str(v)) for k, v in labels.items())))


def split_key(key: SeriesKey) -> Tuple[str, Dict[str, str]]:
    """把采集键拆成（指标名, 标签字典），供渲染与校验使用。"""
    if isinstance(key, str):
        return key, {}
    return key[0], dict(key[1])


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
    ) -> Dict[SeriesKey, float]:
        """采集一次，返回 {指标键: 数值}。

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
        - 需要标签的指标用 `labeled(name, k=v)` 作键。
        """
        raise NotImplementedError

    @classmethod
    def emits(cls) -> Tuple[str, ...]:
        return tuple(cls.EMITS)
