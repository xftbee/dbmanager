"""MySQL 各版本之间的语法差异。

只收「版本一升就报 1064、降级又不能用」的语法，不做通用兼容层。

`SHOW MASTER STATUS` 是最典型的一个：8.2 起标记废弃，**8.4 直接移除**，
换成了 `SHOW BINARY LOG STATUS`。老版本反过来不认新语法。
所以这里不按版本号猜，而是「先新后旧、谁成功用谁」—— 云上托管实例、
Percona、MariaDB 报的版本号和实际支持的语法并不总对得上。
"""
from typing import Any, Dict, Optional

#: 按「新 → 旧」排列，逐个尝试
BINLOG_STATUS_SQLS = ("SHOW BINARY LOG STATUS", "SHOW MASTER STATUS")


async def fetch_binlog_status(cursor) -> Optional[Dict[str, Any]]:
    """当前 binlog 位点（`File` / `Position`），拿不到返回 None。

    入参是 aiomysql 的 DictCursor。两条语句都失败时**不抛异常**：
    位点只是附带信息，调用方多半还能靠 `SHOW BINARY LOGS` 的文件列表降级，
    让一次「列文件」的请求因为拿不到位点而 500，是把小问题放大。
    """
    for sql in BINLOG_STATUS_SQLS:
        try:
            await cursor.execute(sql)
        except Exception:  # noqa: BLE001 - 语法不认就换下一条
            continue
        row = await cursor.fetchone()
        return dict(row) if row else None
    return None
