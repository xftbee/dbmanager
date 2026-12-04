"""MySQL 8.4 语法兼容层回归（`services/mysql_compat.py`）。

守的是一个「不报错、只是永远拿到旧结果」的坑：

    MySQL 8.2 起 `SHOW MASTER STATUS` 标废弃，8.4 **直接移除**（1064）。
    如果代码只写旧语法，8.4 实例上「列 binlog 文件」会 500；
    如果只写新语法，5.7/8.0 直接语法错误。
    所以兼容层的契约是「先新后旧、谁成功用谁」，且两条都失败时**返回 None 不抛** ——
    位点是附带信息，不该让一次列文件的请求整体失败。

用假游标测，不依赖任何实例：这三条分支在真库上要凑齐 5.7 / 8.0 / 8.4 三套环境才跑得到。

运行：
  cd backend && source venv/bin/activate && python tests/mysql_compat_regression.py
"""
import asyncio
import os
import sys

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
logging.disable(logging.INFO)

from services.mysql_compat import BINLOG_STATUS_SQLS, fetch_binlog_status

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'}  {name:52s} {str(detail)[:60]}")


class FakeCursor:
    """按 SQL 关键字决定「成功还是报 1064」，并记录执行过的语句。"""

    def __init__(self, ok_sql=(), row=None):
        self.ok_sql = set(ok_sql)
        self.row = row
        self.executed = []

    async def execute(self, sql):
        self.executed.append(sql)
        if sql in self.ok_sql:
            return
        raise Exception(f"(1064, ... near '{sql}' at line 1)")

    async def fetchone(self):
        return self.row


def main() -> int:
    print("=" * 72)
    print("MySQL 8.4 语法兼容层")
    print("=" * 72)

    print("\nA1. 语句顺序：新语法在前")
    check("第一条是 SHOW BINARY LOG STATUS", BINLOG_STATUS_SQLS[0] == "SHOW BINARY LOG STATUS", BINLOG_STATUS_SQLS[0])
    check("旧语法仍在兜底列表里", "SHOW MASTER STATUS" in BINLOG_STATUS_SQLS)

    print("\nA2. 8.4：新语法可用")
    cur = FakeCursor(ok_sql={"SHOW BINARY LOG STATUS"}, row={"File": "binlog.000008", "Position": 23539599})
    got = asyncio.run(fetch_binlog_status(cur))
    check("拿到位点", got and got.get("File") == "binlog.000008", got)
    check("只执行 1 条语句（没有多余探测）", len(cur.executed) == 1, cur.executed)

    print("\nA3. 5.7 / 8.0：新语法报 1064 → 回退旧语法")
    cur = FakeCursor(ok_sql={"SHOW MASTER STATUS"}, row={"File": "binlog.000003", "Position": 4})
    got = asyncio.run(fetch_binlog_status(cur))
    check("回退后拿到位点", got and got.get("File") == "binlog.000003", got)
    check("执行了 2 条（先新后旧）", cur.executed == ["SHOW BINARY LOG STATUS", "SHOW MASTER STATUS"], cur.executed)

    print("\nA4. 两条都不认：返回 None，不抛")
    cur = FakeCursor(ok_sql=set())
    got = asyncio.run(fetch_binlog_status(cur))
    check("返回 None（不抛异常）", got is None, got)
    check("两条都试过", len(cur.executed) == 2, cur.executed)

    print("\nA5. 语法通但结果为空（binlog 未开）：None 而不是 {}")
    cur = FakeCursor(ok_sql={"SHOW BINARY LOG STATUS"}, row=None)
    got = asyncio.run(fetch_binlog_status(cur))
    check("返回 None", got is None, got)

    print("\n" + "═" * 72)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败明细：")
        for f in FAIL:
            print(f"  ✗ {f}")
    print("═" * 72)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
