"""
切换编排服务（Switchover Orchestration）

支持两种动作
------------
- `mysql_switchover`   MySQL 异步主从的计划内切换（先冻结写入 → 追平 → 提升 → 反向改挂）
- `mgr_set_primary`    MGR 单主模式的主节点转移（`group_replication_set_as_primary`）

Oracle Data Guard 切换**未实现**：实验环境只有单实例 19c、没有备库，
在没有真实 DG 环境的情况下写出来的 broker 流程无法验证，等于给人一个「看起来能用」
的按钮。这里选择显式拒绝并在预检里说明原因，而不是假装支持。

三条不可让步的约定
------------------
1. **预检必须真的读库**。不看实时复制状态就允许点击，等于把「切不切得动」
   交给运气。预检没过一个 block 项就不生成任务。
2. **执行过程逐步落库**。切换是 5-15 秒的黑盒，中途卡住时必须能从 `steps` 里
   看出卡在哪一句 SQL 上——只写最终状态的任务表在事故现场没有价值。
3. **回滚边界要写在代码里**。目标一旦被提升为主库，两端都可写，此时自动「回滚」
   只会制造双写。所以 `promote_target` 完成之后一律拒绝自动回滚，返回
   `manual_required` 和人工处置清单。

关于 GTID
---------
实验环境是 `gtid_mode=OFF` 的位点式复制，切换必须按 binlog file/pos 交接；
GTID=ON 时走 `SOURCE_AUTO_POSITION=1`。两条路径都实现了，因为「只有一条路径
能跑」的编排在换个环境后必然翻车。
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import delete, select

from db.database import AsyncSessionLocal
from models.instance import DbInstance
from models.switchover import SwitchoverTask
from models.topology import InstanceTopology, RELATION_TYPES
from services.change_service import ChangeService
from services.instance_service import InstanceService

logger = logging.getLogger(__name__)

# ── 常量 ────────────────────────────────────────────────────────────────────

ACTION_LABELS: Dict[str, str] = {
    "mysql_switchover": "MySQL 主从切换",
    "mgr_set_primary": "MGR 主节点转移",
    "oracle_dg_switchover": "Oracle Data Guard 切换",
}

SUPPORTED_ACTIONS = ("mysql_switchover", "mgr_set_primary")

# 明确不支持的动作用「可解释的拒绝」而不是 404
UNSUPPORTED_ACTIONS: Dict[str, str] = {
    "oracle_dg_switchover": (
        "Oracle Data Guard 切换尚未实现：需要 Data Guard broker（dgmgrl）且存在真实备库，"
        "当前实验环境为单实例 19c，没有可验证的备库。请先在「已知缺口」中登记需求。"
    ),
}

LEVEL_OK = "ok"
LEVEL_INFO = "info"
LEVEL_WARN = "warn"
LEVEL_BLOCK = "block"

STATUS_PENDING = "pending"
STATUS_PRECHECK_FAILED = "precheck_failed"
STATUS_RUNNING = "running"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"
STATUS_ROLLED_BACK = "rolled_back"
STATUS_MANUAL = "manual_required"

# 等待追平 / 等待角色收敛的上限（秒）。切换期间源端停写，等待时间直接等于业务影响时长，
# 所以给一个明确上限：超时就失败并回滚，而不是无限等。
WAIT_CATCHUP_TIMEOUT = 90
WAIT_ROLE_TIMEOUT = 90

# 超过该阈值的长事务会让切换卡在「等追平」这一步，预检里要提示
LONG_TRX_SECONDS = 5
# 延迟超过该值不许切换（block）；10-60 秒只警告
LAG_BLOCK_SECONDS = 60
LAG_WARN_SECONDS = 10

MYSQL_TYPES = {"mysql"}

# 目标被提升之后不允许自动回滚（会双写）
MYSQL_NO_ROLLBACK_AFTER = "promote_target"


# ── 纯函数（可离线测试）─────────────────────────────────────────────────────

def _item(key: str, level: str, title: str, detail: str = "",
          data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {"key": key, "level": level, "title": title, "detail": detail}
    if data:
        out["data"] = data
    return out


def compute_level(items: Sequence[Dict[str, Any]]) -> str:
    """预检整体结论：有 block 即 block，有 warn 即 warn，否则 ok"""
    levels = {i.get("level") for i in items}
    if LEVEL_BLOCK in levels:
        return LEVEL_BLOCK
    if LEVEL_WARN in levels:
        return LEVEL_WARN
    return LEVEL_OK


def majority_needed(total: int) -> int:
    """多数派票数 floor(n/2)+1；n<=0 时为 0（没有成员不需要多数派）"""
    if total <= 0:
        return 0
    return total // 2 + 1


def majority_alive(online: int, total: int) -> bool:
    return total > 0 and online >= majority_needed(total)


def sql_literal(value: Optional[str], no_backslash_escapes: bool = False) -> str:
    """把字符串安全地包成 SQL 单引号字面量。

    两种转义口径不能混用：`sql_mode` 含 `NO_BACKSLASH_ESCAPES` 时反斜杠不是转义符，
    此时做 `\\\\` 替换会把密码改掉（比注入更难排查的故障）。所以按 sql_mode 选口径。
    """
    s = "" if value is None else str(value)
    if no_backslash_escapes:
        return "'" + s.replace("'", "''") + "'"
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


def has_no_backslash_escapes(sql_mode: Optional[str]) -> bool:
    return "NO_BACKSLASH_ESCAPES" in (sql_mode or "").upper()


def is_gtid_on(snapshot: Optional[Dict[str, Any]]) -> bool:
    return str((snapshot or {}).get("gtid_mode") or "").upper() == "ON"


def role_of(snapshot: Optional[Dict[str, Any]], replica: Optional[Dict[str, Any]],
            mgr: Optional[Dict[str, Any]]) -> str:
    """把一个实例的角色归纳成 primary / secondary / standalone / offline。

    判定顺序：MGR 成员身份 > 复制从库身份 > 可写单机。
    MGR 必须先判——MGR 成员的 `SHOW REPLICA STATUS` 通常是空（组复制不走传统通道），
    先判复制会把 PRIMARY 误判成单机。
    """
    if mgr and mgr.get("is_member") and mgr.get("role"):
        return "primary" if str(mgr["role"]).upper() == "PRIMARY" else "secondary"
    if replica and replica.get("is_replica"):
        return "secondary"
    if snapshot is None:
        return "offline"
    if int(snapshot.get("super_read_only") or 0) == 1 or int(snapshot.get("read_only") or 0) == 1:
        return "secondary"
    return "standalone"


def replica_is_from(replica: Optional[Dict[str, Any]], source_snapshot: Optional[Dict[str, Any]],
                    source_port: Optional[int], gtid: bool = False) -> Tuple[bool, str]:
    """判断「这个从库的主库是不是给定实例」。

    为什么不能只比 host：容器化环境里从库看到的 `Source_Host` 是容器名
    （实验机上是 `dblab-mysql`），而实例登记的是宿主机 IP。只比 host 会把
    真实的主从关系判成「不是一对」，预检直接假失败。

    所以用「身份」而不是「地址」判定：server_id 唯一且稳定；GTID 模式下
    再加 `Source_UUID` 与源的 `@@server_uuid` 比对。端口作为兜底（同机多实例时
    server_id 没配好也能对上）。
    """
    if not replica or not replica.get("is_replica"):
        return False, "该实例没有复制配置（不是从库）"
    if not source_snapshot:
        return False, "源实例状态未知，无法比对"

    src_server_id = source_snapshot.get("server_id")
    src_uuid = str(source_snapshot.get("server_uuid") or "").lower()
    r_source_id = replica.get("source_server_id")
    r_source_uuid = str(replica.get("source_uuid") or "").lower()
    r_source_port = replica.get("source_port")

    if r_source_id and src_server_id and int(r_source_id) == int(src_server_id):
        return True, f"server_id 一致（{src_server_id}）"
    if gtid and src_uuid and r_source_uuid and src_uuid == r_source_uuid:
        return True, "Source_UUID 与源 server_uuid 一致"
    if r_source_port and source_port and int(r_source_port) == int(source_port):
        return True, f"端口一致（{source_port}），按地址兜底匹配"
    return False, (
        f"从库当前指向 {replica.get('source_host')}:{r_source_port}"
        f"（server_id={r_source_id}），与源实例 "
        f"{source_snapshot.get('hostname') or '?'}:{source_port}"
        f"（server_id={src_server_id}）不一致"
    )


def build_mysql_plan(gtid: bool) -> List[Dict[str, Any]]:
    """MySQL 计划内切换的步骤清单。

    顺序不能换：
    - 先冻结源端再等追平：反过来的话「追平」永远追不上（源还在写）；
    - 先 `RESET REPLICA ALL` 再提升：残留的复制配置会让提升后的节点继续尝试
      连旧主，日志里全是 1593 错误；
    - 先提升目标再改挂源端：源端改挂时目标必须是可写主库，否则
      `CHANGE REPLICATION SOURCE` 能成功但复制线程起不来。
    """
    return [
        {"key": "freeze_source", "title": "冻结源端写入",
         "desc": "read_only + super_read_only，阻止新写入进入旧主"},
        {"key": "wait_catchup", "title": "等待目标追平",
         "desc": f"最长 {WAIT_CATCHUP_TIMEOUT}s，超时即放弃并回滚"},
        {"key": "stop_replica", "title": "停止目标复制线程",
         "desc": "先停线程再取位点，避免取完位点又被复制推进"},
        {"key": "capture_position", "title": "记录交接位点",
         "desc": "GTID 记 gtid_executed；位点式记新主自身 binlog 末尾"},
        {"key": "reset_replica", "title": "清空目标复制配置",
         "desc": "RESET REPLICA ALL"},
        {"key": "promote_target", "title": "提升目标为主库",
         "desc": "解除只读，此步之后不再允许自动回滚", "irreversible": True},
        {"key": "repoint_source", "title": "源端改挂新主",
         "desc": "AUTO_POSITION=1" if gtid else "按新主 binlog 位点交接"},
        {"key": "start_replica", "title": "启动源端复制",
         "desc": "START REPLICA"},
        {"key": "verify", "title": "校验切换结果",
         "desc": "双线程 Yes + 延迟归零 + 读写角色正确"},
    ]


def build_mgr_plan() -> List[Dict[str, Any]]:
    return [
        {"key": "snapshot_members", "title": "记录切换前成员视图",
         "desc": "performance_schema.replication_group_members"},
        {"key": "set_primary", "title": "执行主节点转移",
         "desc": "group_replication_set_as_primary(目标 UUID)"},
        {"key": "wait_role", "title": "等待角色收敛",
         "desc": f"最长 {WAIT_ROLE_TIMEOUT}s 等到目标 PRIMARY + ONLINE"},
        {"key": "check_read_only", "title": "确认读写角色",
         "desc": "目标可写、原主只读"},
        {"key": "verify", "title": "校验切换结果",
         "desc": "全组成员 ONLINE 且角色正确"},
    ]


def rollback_allowed(action: str, done_keys: Sequence[str]) -> Tuple[bool, str]:
    """自动回滚门禁。

    MySQL：一旦目标被提升为主库，两端都可写，自动回滚必然造成双写，
    所以只有 `promote_target` **未完成**时才允许。
    MGR：`set_as_primary` 是干净的组内角色翻转，反向再调一次即可回到原状，
    只要原主还在组内就允许。
    """
    if action == "mysql_switchover":
        if MYSQL_NO_ROLLBACK_AFTER in done_keys:
            return False, (
                "目标实例已被提升为主库，自动回滚会造成双写。"
                "请人工按处置清单处理：确认新主写入正常后，"
                "把旧主作为从库重新挂接（本任务已记录交接位点）。"
            )
        return True, "目标尚未提升，可直接解除源端只读并恢复原复制关系"
    if action == "mgr_set_primary":
        return True, "MGR 支持反向转移（前提：原主仍在组内且组有多数派）"
    return False, "该动作不支持回滚"


def parse_members(rows: Optional[Sequence[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """归一化 `replication_group_members`。

    MySQL 在**非 MGR 实例**上查这张表返回 0 行；在**组复制已停止**的游离节点上
    返回 1 行且字段全 NULL。后者必须被识别成「不是成员」，否则会把一个
    已经脱组的实例当成 1 人集群，进而算出「多数派正常」。
    """
    out: List[Dict[str, Any]] = []
    for r in rows or []:
        mid = r.get("MEMBER_ID")
        if not mid:
            continue  # 游离节点的全 NULL 行
        out.append({
            "member_id": str(mid).lower(),
            "host": r.get("MEMBER_HOST"),
            "port": r.get("MEMBER_PORT"),
            "state": (r.get("MEMBER_STATE") or "").upper() or None,
            "role": (r.get("MEMBER_ROLE") or "").upper() or None,
            "version": r.get("MEMBER_VERSION"),
        })
    return out


def mgr_health(members: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(members)
    online = sum(1 for m in members if m.get("state") == "ONLINE")
    primaries = [m for m in members if m.get("role") == "PRIMARY" and m.get("state") == "ONLINE"]
    return {
        "total": total,
        "online": online,
        "needed": majority_needed(total),
        "majority_ok": majority_alive(online, total),
        "primary": primaries[0]["member_id"] if len(primaries) == 1 else None,
        "primary_count": len(primaries),
    }


def decide_action(source: Dict[str, Any], target: Dict[str, Any]) -> str:
    """按实时状态推断动作：同组 MGR 成员 → 转移主节点；否则走异步主从切换。

    显式传入 action 时以传入为准（预检会再校验一次），这里只用于「自动识别」。
    """
    s_mgr, t_mgr = source.get("mgr") or {}, target.get("mgr") or {}
    if (s_mgr.get("is_member") and t_mgr.get("is_member")
            and s_mgr.get("group_name") and s_mgr.get("group_name") == t_mgr.get("group_name")):
        return "mgr_set_primary"
    return "mysql_switchover"


def normalize_steps(raw: Optional[str]) -> List[Dict[str, Any]]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        return data if isinstance(data, list) else []
    except (TypeError, ValueError):
        return []


def _gen_task_no() -> str:
    return f"SW-{datetime.now():%Y%m%d}-{secrets.token_hex(3).upper()}"


def _now() -> datetime:
    return datetime.now()


# ── 连接封装 ────────────────────────────────────────────────────────────────

class _Sess:
    """一次任务内复用一个连接，断了自动重连一次。

    切换过程中会反复轮询复制状态（0.5s 一次，最长 90s），每次新建连接会产生
    近 200 次握手，在跨公网的环境里光是握手就可能吃掉几秒。
    """

    def __init__(self, instance: DbInstance, password: Optional[str]):
        self.instance = instance
        self.password = password or ""
        self._conn = None

    async def _open(self):
        import aiomysql

        self._conn = await aiomysql.connect(
            host=self.instance.host,
            port=int(self.instance.port),
            user=self.instance.username or "root",
            password=self.password,
            connect_timeout=8,
            charset="utf8mb4",
            autocommit=True,
        )
        return self._conn

    async def conn(self):
        if self._conn is None:
            await self._open()
        return self._conn

    async def q(self, sql: str, args: Optional[Sequence[Any]] = None) -> List[Dict[str, Any]]:
        import aiomysql

        for attempt in (0, 1):
            try:
                conn = await self.conn()
                async with conn.cursor(aiomysql.DictCursor) as cur:
                    await cur.execute(sql, args)
                    return list(await cur.fetchall())
            except Exception:  # noqa: BLE001  连接可能是被切换动作自己掐断的
                if attempt:
                    raise
                await self.close()
        return []

    async def one(self, sql: str, args: Optional[Sequence[Any]] = None) -> Optional[Dict[str, Any]]:
        rows = await self.q(sql, args)
        return rows[0] if rows else None

    async def exec(self, sql: str, args: Optional[Sequence[Any]] = None) -> None:
        import aiomysql

        conn = await self.conn()
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute(sql, args)

    async def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass
            self._conn = None


SNAPSHOT_SQL = (
    "SELECT @@version AS version, @@server_id AS server_id, @@server_uuid AS server_uuid, "
    "@@read_only AS read_only, @@super_read_only AS super_read_only, "
    "@@gtid_mode AS gtid_mode, @@log_bin AS log_bin, @@binlog_format AS binlog_format, "
    "@@sql_mode AS sql_mode, @@log_slave_updates AS log_slave_updates, "
    "@@hostname AS hostname, @@port AS port"
)


async def _snapshot(sess: _Sess) -> Dict[str, Any]:
    # `group_replication_group_name` 单独取：MySQL 5.6 / MariaDB 没有这个变量，
    # 混在主查询里会让整条快照语句报错，进而把「能连上」的实例判成采集失败。
    row = await sess.one(SNAPSHOT_SQL) or {}
    group_name = None
    try:
        g = await sess.one("SELECT @@group_replication_group_name AS v")
        group_name = (g or {}).get("v") or None
    except Exception:  # noqa: BLE001
        group_name = None
    snap: Dict[str, Any] = {
        "version": row.get("version"),
        "server_id": int(row.get("server_id") or 0),
        "server_uuid": row.get("server_uuid"),
        "read_only": int(row.get("read_only") or 0),
        "super_read_only": int(row.get("super_read_only") or 0),
        "gtid_mode": (row.get("gtid_mode") or "OFF"),
        "log_bin": int(row.get("log_bin") or 0),
        "binlog_format": row.get("binlog_format"),
        "sql_mode": row.get("sql_mode") or "",
        "log_slave_updates": int(row.get("log_slave_updates") or 0),
        "hostname": row.get("hostname"),
        "port": int(row.get("port") or 0),
        "group_name": group_name,
    }
    if snap["log_bin"]:
        # 8.4 起 `SHOW MASTER STATUS` 被移除（1064），新语法是 `SHOW BINARY LOG STATUS`。
        # 先新后旧，两条都不认就当拿不到 —— 位点缺失只是「回滚要人工确认」，
        # 不该让整次切换预检失败。
        from services.mysql_compat import BINLOG_STATUS_SQLS
        for sql in BINLOG_STATUS_SQLS:
            try:
                ms = await sess.one(sql)
            except Exception:  # noqa: BLE001
                continue
            if ms:
                snap["binlog_file"] = ms.get("File")
                snap["binlog_pos"] = int(ms.get("Position") or 0)
                break
    return snap


async def _replica_status(sess: _Sess, version: str = "8.0") -> Optional[Dict[str, Any]]:
    """兼容 5.7/8.0 的复制状态读取，统一成一套字段。"""
    modern = _version_num(version) >= 80022
    rows: List[Dict[str, Any]] = []
    for sql in (["SHOW REPLICA STATUS"] if modern else []) + ["SHOW SLAVE STATUS"]:
        try:
            rows = await sess.q(sql)
            if rows:
                break
        except Exception:  # noqa: BLE001
            continue
    if not rows:
        return {"is_replica": False}
    r = rows[0]
    io = r.get("Replica_IO_Running") or r.get("Slave_IO_Running")
    sql_th = r.get("Replica_SQL_Running") or r.get("Slave_SQL_Running")
    lag = r.get("Seconds_Behind_Source", r.get("Seconds_Behind_Master"))
    return {
        "is_replica": True,
        "source_host": r.get("Source_Host") or r.get("Master_Host"),
        "source_port": _to_int(r.get("Source_Port") or r.get("Master_Port")),
        "source_user": r.get("Source_User") or r.get("Master_User"),
        "source_server_id": _to_int(r.get("Source_Server_Id") or r.get("Master_Server_Id")),
        "source_uuid": r.get("Source_UUID"),
        "io_running": io,
        "sql_running": sql_th,
        "both_running": io == "Yes" and sql_th == "Yes",
        "seconds_behind": None if lag is None else int(lag),
        "auto_position": _to_int(r.get("Auto_Position")),
        "read_source_log_pos": _to_int(r.get("Read_Source_Log_Pos") or r.get("Read_Master_Log_Pos")),
        "exec_source_log_pos": _to_int(r.get("Exec_Source_Log_Pos") or r.get("Exec_Master_Log_Pos")),
        "relay_source_log_file": r.get("Relay_Source_Log_File") or r.get("Relay_Master_Log_File"),
        "io_error": r.get("Last_IO_Error"),
        "sql_error": r.get("Last_SQL_Error"),
    }


async def _mgr_status(sess: _Sess, snapshot: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = []
    try:
        rows = await sess.q(
            "SELECT MEMBER_ID, MEMBER_HOST, MEMBER_PORT, MEMBER_STATE, MEMBER_ROLE, MEMBER_VERSION "
            "FROM performance_schema.replication_group_members"
        )
    except Exception:  # noqa: BLE001  权限不足或无该表
        return {"is_member": False, "members": [], "error": "无法读取 replication_group_members"}

    members = parse_members(rows)
    snap = snapshot or {}
    self_uuid = str(snap.get("server_uuid") or "").lower()
    me = next((m for m in members if m["member_id"] == self_uuid), None)

    single_primary = None
    try:
        row = await sess.one("SELECT @@group_replication_single_primary_mode AS v")
        single_primary = _to_int((row or {}).get("v"))
    except Exception:  # noqa: BLE001
        pass

    return {
        "is_member": me is not None,
        "group_name": snap.get("group_name") or None,
        "self_member_id": self_uuid or None,
        "role": me["role"] if me else None,
        "state": me["state"] if me else None,
        "members": members,
        "single_primary": single_primary,
        **mgr_health(members),
    }


def _to_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _version_num(version: Optional[str]) -> int:
    try:
        parts = str(version or "8.0.0").split("-")[0].split(".")
        return int(parts[0]) * 10000 + (int(parts[1]) if len(parts) > 1 else 0) * 100 + (
            int(parts[2]) if len(parts) > 2 else 0)
    except Exception:  # noqa: BLE001
        return 80000


# ── 实例状态采集 ────────────────────────────────────────────────────────────

async def probe_instance(instance: DbInstance, password: Optional[str],
                         timeout: float = 6.0) -> Dict[str, Any]:
    """读取一个实例的完整状态快照（连接失败返回 ok=False，不抛异常）"""
    sess = _Sess(instance, password)
    started = time.time()
    try:
        snapshot = await asyncio.wait_for(_snapshot(sess), timeout=timeout)
    except Exception as e:  # noqa: BLE001
        await sess.close()
        return {
            "instance_id": int(instance.id),
            "name": instance.name,
            "host": instance.host,
            "port": int(instance.port),
            "db_type": instance.db_type,
            "ok": False,
            "error": str(e)[:300],
            "elapsed_ms": int((time.time() - started) * 1000),
        }

    replica: Optional[Dict[str, Any]] = None
    mgr: Dict[str, Any] = {"is_member": False, "members": []}
    try:
        replica = await asyncio.wait_for(
            _replica_status(sess, snapshot.get("version") or "8.0"), timeout=timeout)
        mgr = await asyncio.wait_for(_mgr_status(sess, snapshot), timeout=timeout)
    except Exception:  # noqa: BLE001  这两项失败不该让整个探活失败
        logger.debug("实例 %s 复制/MGR 状态采集失败", instance.id, exc_info=True)
    finally:
        await sess.close()

    return {
        "instance_id": int(instance.id),
        "name": instance.name,
        "host": instance.host,
        "port": int(instance.port),
        "db_type": instance.db_type,
        "ok": True,
        "snapshot": snapshot,
        "replica": replica or {"is_replica": False},
        "mgr": mgr,
        "role": role_of(snapshot, replica, mgr),
        "elapsed_ms": int((time.time() - started) * 1000),
    }


_CANDIDATE_CACHE: Dict[str, Any] = {"at": 0.0, "data": None}
_CANDIDATE_TTL = 20.0


async def list_candidates(db, force: bool = False) -> Dict[str, Any]:
    """发现「可以切换的组」。

    两条发现路径并行：
    1. 拓扑表里登记过的 `replica_of` / `cluster_member_of` 关系；
    2. 实时状态反推（MGR 成员表、从库的 Source_Server_Id）。

    只做 (1) 会漏掉没登记拓扑的组（当前 MGR 三节点就是这种情况）；
    只做 (2) 则拿不到业务标签、也不知道「谁属于同一个业务集群」。
    """
    now = time.time()
    if not force and _CANDIDATE_CACHE["data"] and now - _CANDIDATE_CACHE["at"] < _CANDIDATE_TTL:
        return _CANDIDATE_CACHE["data"]

    rows = list((await db.execute(
        select(DbInstance).where(DbInstance.db_type.in_(list(MYSQL_TYPES)))
    )).scalars().all())

    sem = asyncio.Semaphore(8)

    async def _probe(inst: DbInstance) -> Dict[str, Any]:
        async with sem:
            return await probe_instance(inst, InstanceService.get_decrypted_password(inst), timeout=5.0)

    probes = await asyncio.gather(*[_probe(i) for i in rows], return_exceptions=False)
    by_id = {int(i.id): i for i in rows}
    probe_map = {int(p["instance_id"]): p for p in probes}

    warnings: List[str] = []
    for p in probes:
        if not p["ok"]:
            warnings.append(f"{p['name']}（{p['host']}:{p['port']}）连接失败：{p['error']}")

    # 已登记的拓扑关系
    rels = list((await db.execute(
        select(InstanceTopology).where(InstanceTopology.enabled.is_(True))
    )).scalars().all())
    parent_of = {int(r.instance_id): int(r.parent_instance_id) for r in rels}
    rel_type_of = {int(r.instance_id): r.relation_type for r in rels}
    registered_targets = set(parent_of)

    groups: List[Dict[str, Any]] = []
    grouped_ids: set = set()

    # ① MGR 组：按 group_name 聚合，并用 server_uuid 把「实例」映射到「成员」
    mgr_buckets: Dict[str, List[Dict[str, Any]]] = {}
    for p in probes:
        mgr = p.get("mgr") or {}
        if p["ok"] and mgr.get("is_member") and mgr.get("group_name"):
            mgr_buckets.setdefault(mgr["group_name"], []).append(p)

    for gname, members in mgr_buckets.items():
        merged = {}
        for p in members:
            for m in (p["mgr"].get("members") or []):
                merged[m["member_id"]] = m
        member_list = list(merged.values())
        health = mgr_health(member_list)
        primary_uuid = health["primary"]
        primary_p = next(
            (p for p in members if str(p["snapshot"].get("server_uuid") or "").lower() == primary_uuid),
            None)
        switchable = bool(
            health["majority_ok"] and health["online"] == health["total"]
            and health["primary_count"] == 1 and len(members) >= 1
        )
        reason = ""
        if not health["majority_ok"]:
            reason = f"失去多数派（{health['online']}/{health['total']} 在线）"
        elif health["online"] < health["total"]:
            reason = f"有成员不在线（{health['online']}/{health['total']}）"
        elif health["primary_count"] != 1:
            reason = f"PRIMARY 数量异常（{health['primary_count']}）"

        groups.append({
            "key": f"mgr:{gname}",
            "action": "mgr_set_primary",
            "action_label": ACTION_LABELS["mgr_set_primary"],
            "title": f"MGR 组 {gname[:8]}…",
            "primary": _brief(primary_p) if primary_p else None,
            "members": [
                {
                    **_brief(next((p for p in members
                                   if str(p["snapshot"].get("server_uuid") or "").lower()
                                   == m["member_id"]), None)),
                    "member_id": m["member_id"],
                    "role": m["role"],
                    "state": m["state"],
                    "member_host": m["host"],
                    "member_port": m["port"],
                }
                for m in member_list
            ],
            "group_health": health,
            "switchable": switchable,
            "reason": reason,
            "topology_registered": all(int(p["instance_id"]) in registered_targets for p in members),
        })
        grouped_ids.update(int(p["instance_id"]) for p in members)

    # ② 异步主从组：先按登记的父指针，再用 server_id 反推补漏
    server_id_index = {
        int(p["snapshot"]["server_id"]): int(p["instance_id"])
        for p in probes if p["ok"] and p["snapshot"].get("server_id")
    }
    parent_guess: Dict[int, int] = dict(parent_of)
    for p in probes:
        if not p["ok"] or int(p["instance_id"]) in parent_guess:
            continue
        rep = p.get("replica") or {}
        if not rep.get("is_replica"):
            continue
        sid = rep.get("source_server_id")
        if sid and int(sid) in server_id_index:
            parent_guess[int(p["instance_id"])] = server_id_index[int(sid)]
        else:
            # 端口兜底：同一 host 下端口唯一
            cands = [int(q["instance_id"]) for q in probes
                     if q["ok"] and q["host"] == p["host"]
                     and int(q["port"]) == int(rep.get("source_port") or -1)]
            if len(cands) == 1:
                parent_guess[int(p["instance_id"])] = cands[0]

    buckets: Dict[int, List[int]] = {}
    for child, parent in parent_guess.items():
        if child in grouped_ids or parent in grouped_ids:
            continue
        buckets.setdefault(parent, []).append(child)

    for primary_id, children in buckets.items():
        primary_p = probe_map.get(primary_id)
        if not primary_p:
            continue
        child_ps = [probe_map[c] for c in children if c in probe_map]
        online = [c for c in child_ps if c["ok"]]
        healthy = [c for c in online
                   if (c.get("replica") or {}).get("both_running")
                   and ((c.get("replica") or {}).get("seconds_behind") or 0) <= LAG_WARN_SECONDS]
        switchable = bool(primary_p["ok"] and len(healthy) == len(child_ps) and child_ps)
        if not primary_p["ok"]:
            reason = "主库连接失败"
        elif not child_ps:
            reason = "没有在线从库"
        elif len(healthy) < len(child_ps):
            bad = [c["name"] for c in child_ps if c not in healthy]
            reason = f"以下从库复制异常或延迟过高：{', '.join(bad)}"
        else:
            reason = ""

        groups.append({
            "key": f"replica:{primary_id}",
            "action": "mysql_switchover",
            "action_label": ACTION_LABELS["mysql_switchover"],
            "title": f"{primary_p['name']} 的主从组",
            "primary": _brief(primary_p),
            "members": [{
                **_brief(c),
                "role": "secondary",
                "state": "ONLINE" if (c.get("replica") or {}).get("both_running") else "DEGRADED",
                "delay_sec": (c.get("replica") or {}).get("seconds_behind"),
                "io_running": (c.get("replica") or {}).get("io_running"),
                "sql_running": (c.get("replica") or {}).get("sql_running"),
            } for c in child_ps],
            "switchable": switchable,
            "reason": reason,
            "topology_registered": all(c in registered_targets for c in children),
            "gtid": is_gtid_on(primary_p.get("snapshot")),
        })
        grouped_ids.update(children)

    groups.sort(key=lambda g: (not g["switchable"], g["action"], g["title"]))
    data = {
        "groups": groups,
        "probed_at": _now().isoformat(timespec="seconds"),
        "probed_instances": len(probes),
        "warnings": warnings,
    }
    _CANDIDATE_CACHE["at"] = now
    _CANDIDATE_CACHE["data"] = data
    return data


def _brief(p: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not p:
        return {"instance_id": None, "name": None, "host": None, "port": None, "role": None}
    return {
        "instance_id": int(p["instance_id"]),
        "name": p["name"],
        "host": p["host"],
        "port": int(p["port"]),
        "role": p.get("role"),
        "reachable": bool(p.get("ok")),
        "version": (p.get("snapshot") or {}).get("version"),
        "read_only": (p.get("snapshot") or {}).get("read_only"),
        "server_id": (p.get("snapshot") or {}).get("server_id"),
        # server_uuid 是 MGR 里唯一可靠的「实例 ↔ 成员」映射键（端口在容器内都是 3306）
        "server_uuid": (p.get("snapshot") or {}).get("server_uuid"),
    }


# ── 预检 ────────────────────────────────────────────────────────────────────

async def detect_replication_endpoint(src_sess: _Sess,
                                      ps: Dict[str, Any], pt: Dict[str, Any],
                                      source: DbInstance, target: DbInstance,
                                      override_host: Optional[str] = None,
                                      override_port: Optional[int] = None) -> Dict[str, Any]:
    """确定「源端改挂时应该连哪个地址」。

    默认取两个值组合：**源端已看到的从库 IP** + **目标自身的监听端口**。

    为什么不用实例登记的 host:port：
    - 登记地址通常是给运维/平台访问用的（公网 IP、宿主机映射端口）；
    - 数据面（数据库之间）未必能走这条路径。实验环境就是典型：容器内的 MySQL
      连不上宿主机的公网 IP 映射端口（hairpin NAT 不成），但能连对端容器的 IP。
    一旦按登记地址改挂，结果是「源端已冻结写入 → 改挂连不上」，把可写集群
    变成一个只读集群，这比不切换严重得多。

    所以优先用「目标此刻正连着源拉 binlog，源上 PROCESSLIST 里记录的那个 IP」——
    这条连接是真实存在的，反向的 IP 可达性基本成立；端口用目标的 `@@port`
    （容器内部监听端口），不是映射端口。
    """
    if override_host:
        return {
            "host": override_host,
            "port": int(override_port or (pt.get("snapshot") or {}).get("port")
                        or target.port),
            "source": "manual",
            "note": "使用显式指定的复制地址",
        }

    own_port = int((pt.get("snapshot") or {}).get("port") or target.port or 3306)
    observed: List[str] = []
    try:
        rows = await src_sess.q(
            "SELECT HOST FROM information_schema.PROCESSLIST "
            "WHERE COMMAND IN ('Binlog Dump', 'Binlog Dump GTID')")
        for r in rows:
            raw = str(r.get("HOST") or "")
            ip = raw.rsplit(":", 1)[0] if ":" in raw else raw
            if ip:
                observed.append(ip)
    except Exception:  # noqa: BLE001
        pass

    uniq = sorted(set(observed))
    if len(uniq) == 1:
        return {"host": uniq[0], "port": own_port, "source": "observed",
                "note": "取源端已观测到的从库地址（数据面可达）"}

    return {
        "host": target.host,
        "port": int(target.port or own_port),
        "source": "registered",
        "note": ("源上观测到多个从库，无法确定对应哪一个，回落到登记地址"
                 if len(uniq) > 1 else "源上未观测到该从库的连接，回落到登记地址"),
    }


async def precheck(db, source_id: int, target_id: int,
                   action: Optional[str] = None,
                   replication_host: Optional[str] = None,
                   replication_port: Optional[int] = None) -> Dict[str, Any]:
    """生成预检结论 + 计划预览。**只读**，不修改任何数据库状态。"""
    if source_id == target_id:
        raise ValueError("源实例与目标实例不能相同")

    source = await db.get(DbInstance, source_id)
    target = await db.get(DbInstance, target_id)
    if not source or not target:
        raise ValueError("实例不存在")

    ps, pt = await asyncio.gather(
        probe_instance(source, InstanceService.get_decrypted_password(source)),
        probe_instance(target, InstanceService.get_decrypted_password(target)),
    )
    resolved = action or decide_action(ps, pt)
    label = ACTION_LABELS.get(resolved, resolved)

    if resolved in UNSUPPORTED_ACTIONS:
        items = [_item("support", LEVEL_BLOCK, f"不支持 {label}", UNSUPPORTED_ACTIONS[resolved])]
        return _precheck_payload(resolved, label, ps, pt, items, [], [])

    if resolved not in SUPPORTED_ACTIONS:
        items = [_item("support", LEVEL_BLOCK, "未知动作", f"action={resolved}")]
        return _precheck_payload(resolved, label, ps, pt, items, [], [])

    if resolved == "mgr_set_primary":
        items, extras = await _precheck_mgr(ps, pt)
        plan = build_mgr_plan()
        endpoint = None
    else:
        src_sess = _Sess(source, InstanceService.get_decrypted_password(source))
        try:
            endpoint = await detect_replication_endpoint(
                src_sess, ps, pt, source, target, replication_host, replication_port)
        finally:
            await src_sess.close()
        items, extras = await _precheck_mysql(db, source, target, ps, pt, endpoint)
        plan = build_mysql_plan(gtid=is_gtid_on(ps.get("snapshot")))

    return _precheck_payload(resolved, label, ps, pt, items, plan, extras, endpoint)


def _precheck_payload(action: str, label: str, ps: Dict[str, Any], pt: Dict[str, Any],
                      items: List[Dict[str, Any]], plan: List[Dict[str, Any]],
                      extras: Optional[List[str]] = None,
                      endpoint: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {
        "action": action,
        "action_label": label,
        "level": compute_level(items),
        "items": items,
        "plan": plan,
        "source": _brief(ps),
        "target": _brief(pt),
        "replication_endpoint": endpoint,
        "notes": extras or [],
    }


async def _precheck_mysql(db, source: DbInstance, target: DbInstance,
                          ps: Dict[str, Any], pt: Dict[str, Any],
                          endpoint: Optional[Dict[str, Any]] = None) -> Tuple[List[Dict[str, Any]], List[str]]:
    items: List[Dict[str, Any]] = []
    notes: List[str] = []

    # 1. 类型
    if source.db_type not in MYSQL_TYPES or target.db_type not in MYSQL_TYPES:
        items.append(_item("instance_type", LEVEL_BLOCK, "仅支持 MySQL 主从",
                           f"源 {source.db_type} / 目标 {target.db_type}；"
                           "TiDB/Doris/StarRocks 的「主」不是可切换角色"))
        return items, notes
    items.append(_item("instance_type", LEVEL_OK, "实例类型为 MySQL"))

    # 2. 连通性
    if not ps.get("ok"):
        items.append(_item("connectivity", LEVEL_BLOCK, "源实例连接失败", ps.get("error") or ""))
        return items, notes
    if not pt.get("ok"):
        items.append(_item("connectivity", LEVEL_BLOCK, "目标实例连接失败", pt.get("error") or ""))
        return items, notes
    items.append(_item("connectivity", LEVEL_OK, "两端均可连接",
                       f"源 {ps['elapsed_ms']}ms / 目标 {pt['elapsed_ms']}ms"))

    snap_s, snap_t = ps["snapshot"], pt["snapshot"]
    rep_t = pt.get("replica") or {}
    gtid = is_gtid_on(snap_s)

    # 3. 角色关系
    ok, why = replica_is_from(rep_t, snap_s, int(source.port), gtid)
    items.append(_item("role_verify", LEVEL_OK if ok else LEVEL_BLOCK,
                       "目标是源的从库" if ok else "目标不是源的从库", why))
    if not ok:
        return items, notes

    # 3.5 改挂地址：这条不通过会在「源端已冻结」之后才炸，必须前置暴露
    if endpoint:
        ep = f"{endpoint['host']}:{endpoint['port']}"
        registered = f"{target.host}:{target.port}"
        differs = f"{endpoint['host']}:{endpoint['port']}" != registered
        items.append(_item(
            "repl_path", LEVEL_INFO,
            f"源端改挂将使用 {ep}",
            endpoint.get("note", "") + (
                f"；与登记地址（{registered}）不同——登记地址通常是运维访问路径，"
                f"数据面未必可达" if differs else ""),
            data=endpoint))

    # 4. 复制线程
    if rep_t.get("both_running"):
        items.append(_item("replica_running", LEVEL_OK, "复制双线程正常",
                           f"IO={rep_t.get('io_running')} SQL={rep_t.get('sql_running')}"))
    else:
        items.append(_item("replica_running", LEVEL_BLOCK, "复制线程未运行",
                           f"IO={rep_t.get('io_running')} SQL={rep_t.get('sql_running')}；"
                           f"IO错误={rep_t.get('io_error') or '-'} SQL错误={rep_t.get('sql_error') or '-'}"))

    # 5. 延迟
    lag = rep_t.get("seconds_behind")
    if lag is None:
        items.append(_item("replica_lag", LEVEL_WARN, "无法读取复制延迟",
                           "Seconds_Behind_Source 为 NULL，通常是复制线程未运行"))
    elif lag >= LAG_BLOCK_SECONDS:
        items.append(_item("replica_lag", LEVEL_BLOCK, f"复制延迟过大（{lag}s）",
                           f"超过 {LAG_BLOCK_SECONDS}s 不允许切换：切过去等于丢 {lag}s 数据"))
    elif lag > LAG_WARN_SECONDS:
        items.append(_item("replica_lag", LEVEL_WARN, f"复制延迟偏高（{lag}s）",
                           "切换会先等追平，期间源端已停写；建议等低峰再切"))
    else:
        items.append(_item("replica_lag", LEVEL_OK, f"复制延迟 {lag}s"))

    # 6. 目标能否承担主库
    problems = []
    if not int(snap_t.get("log_bin") or 0):
        problems.append("log_bin=OFF，提升后无法为其他从库提供 binlog")
    if not int(snap_t.get("server_id") or 0):
        problems.append("server_id=0")
    if int(snap_t.get("server_id") or 0) == int(snap_s.get("server_id") or 0):
        problems.append(f"server_id 与源相同（{snap_s.get('server_id')}），会形成复制回环")
    if problems:
        items.append(_item("target_binlog", LEVEL_BLOCK, "目标不具备当主库的条件", "；".join(problems)))
    else:
        items.append(_item("target_binlog", LEVEL_OK, "目标可承担主库角色",
                           f"log_bin=ON server_id={snap_t.get('server_id')}"))

    # 7. GTID 口径
    if str(snap_s.get("gtid_mode")).upper() != str(snap_t.get("gtid_mode")).upper():
        items.append(_item("gtid_mode", LEVEL_BLOCK, "两端 GTID 模式不一致",
                           f"源 {snap_s.get('gtid_mode')} / 目标 {snap_t.get('gtid_mode')}"))
    else:
        items.append(_item("gtid_mode", LEVEL_INFO,
                           "GTID 已开启，按 AUTO_POSITION 交接" if gtid
                           else "GTID 未开启，按 binlog 位点交接",
                           f"gtid_mode={snap_s.get('gtid_mode')}"))

    # 7.5 位点式交接的硬前提：新主必须把「从旧主收到的事件」也写进自己的 binlog
    if not gtid:
        if int(snap_t.get("log_slave_updates") or 0) == 1:
            items.append(_item("log_slave_updates", LEVEL_OK,
                               "目标开启 log_slave_updates，可按位点交接",
                               "新主 binlog 里包含它从旧主收到的事件，旧主可从此处续读"))
        else:
            items.append(_item(
                "log_slave_updates", LEVEL_BLOCK,
                "目标未开启 log_slave_updates，位点式交接必然失败",
                "GTID 关闭时，旧主改挂要从新主 binlog 的末尾续读；"
                "而新主没把收到的事件写进自己的 binlog，这段历史在新主上不存在，"
                "挂上去会立刻报 1236。请先在目标执行 "
                "SET PERSIST log_slave_updates=ON 并重启，或改用 GTID 复制"))

    # 8. 源是否已只读
    if int(snap_s.get("super_read_only") or 0) == 1:
        items.append(_item("source_writable", LEVEL_WARN, "源实例已处于只读状态",
                           "可能已在一次切换中，或有人手工设过 read_only；请先确认"))
    else:
        items.append(_item("source_writable", LEVEL_OK, "源实例当前可写"))

    # 9. 长事务
    try:
        sess = _Sess(source, InstanceService.get_decrypted_password(source))
        trx = await sess.q(
            "SELECT trx_id, trx_mysql_thread_id, trx_started, "
            "TIMESTAMPDIFF(SECOND, trx_started, NOW()) AS age "
            "FROM information_schema.innodb_trx "
            "WHERE TIMESTAMPDIFF(SECOND, trx_started, NOW()) >= %s "
            "ORDER BY age DESC LIMIT 5", (LONG_TRX_SECONDS,))
        await sess.close()
        if trx:
            items.append(_item("long_trx", LEVEL_WARN, f"存在 {len(trx)} 个长事务",
                               "切换会等它们结束才追平；必要时先 kill：" +
                               ", ".join(f"trx#{r.get('trx_id')}({r.get('age')}s)" for r in trx)))
        else:
            items.append(_item("long_trx", LEVEL_OK, "无超过 %ds 的活动事务" % LONG_TRX_SECONDS))
    except Exception as e:  # noqa: BLE001
        items.append(_item("long_trx", LEVEL_WARN, "无法检查长事务", str(e)[:200]))

    # 10. 复制账号：源改挂目标时要用「源实例配置里的账号」，它必须存在于目标
    user = source.username or "root"
    try:
        sess_t = _Sess(target, InstanceService.get_decrypted_password(target))
        rows = await sess_t.q("SELECT user, host FROM mysql.user WHERE user = %s", (user,))
        grants = []
        if rows:
            try:
                grants = await sess_t.q(
                    f"SHOW GRANTS FOR {sql_literal(user)}@{sql_literal(rows[0].get('host'))}")
            except Exception:  # noqa: BLE001
                grants = []
        await sess_t.close()
        if not rows:
            items.append(_item("repl_account", LEVEL_BLOCK,
                               f"目标实例上不存在账号 {user}",
                               f"源端改挂后会用 {user} 连目标，账号不存在则复制起不来。"
                               f"请先在目标上创建该账号并授予 REPLICATION SLAVE"))
        else:
            text = " ".join(str(g) for r in grants for g in r.values()).upper()
            has_priv = ("REPLICATION SLAVE" in text) or ("ALL PRIVILEGES" in text)
            items.append(_item("repl_account", LEVEL_OK if has_priv else LEVEL_WARN,
                               f"目标存在账号 {user}" + ("" if has_priv else "，但未确认复制权限"),
                               "SHOW GRANTS 中%s REPLICATION SLAVE" % ("包含" if has_priv else "未发现")))
    except Exception as e:  # noqa: BLE001
        items.append(_item("repl_account", LEVEL_WARN, "无法核对复制账号", str(e)[:200]))

    # 11. 其他从库：切换后需要人工改挂
    try:
        sess = _Sess(source, InstanceService.get_decrypted_password(source))
        plist = await sess.q(
            "SELECT USER, HOST FROM information_schema.PROCESSLIST "
            "WHERE COMMAND IN ('Binlog Dump', 'Binlog Dump GTID')")
        await sess.close()
        siblings = [p for p in plist if not str(p.get("HOST") or "").startswith(str(target.host))]
        if len(plist) > 1:
            items.append(_item("siblings", LEVEL_WARN, f"源上还有 {len(plist)} 个从库在拉 binlog",
                               "本任务只处理该目标实例；其余从库切换后需改挂到新主"
                               "（源端若 log_slave_updates=OFF 会停更）"))
        if siblings and not int(snap_s.get("log_slave_updates") or 0):
            notes.append("源端 log_slave_updates=OFF，切换后其他从库无法经旧主级联复制，必须逐个改挂")
    except Exception:  # noqa: BLE001
        pass

    # 12. 拓扑登记
    try:
        from models.topology import InstanceTopology as _Topo
        rel = (await db.execute(select(_Topo).where(
            _Topo.instance_id == int(target.id),
            _Topo.parent_instance_id == int(source.id),
            _Topo.enabled.is_(True),
        ))).scalars().first()
        if rel:
            items.append(_item("topology", LEVEL_OK, "拓扑关系已登记",
                               f"{target.name} → {source.name}（replica_of）"))
        else:
            items.append(_item("topology", LEVEL_INFO, "拓扑关系未登记或与实时状态不一致",
                               "切换成功后平台会自动把目标登记为新的父节点"))
    except Exception as e:  # noqa: BLE001
        items.append(_item("topology", LEVEL_INFO, "无法核对拓扑登记", str(e)[:200]))

    return items, notes


async def _precheck_mgr(ps: Dict[str, Any], pt: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
    items: List[Dict[str, Any]] = []
    notes: List[str] = []

    if not ps.get("ok") or not pt.get("ok"):
        bad = ps if not ps.get("ok") else pt
        items.append(_item("connectivity", LEVEL_BLOCK, f"{bad['name']} 连接失败", bad.get("error") or ""))
        return items, notes
    items.append(_item("connectivity", LEVEL_OK, "两端均可连接"))

    ms, mt = ps.get("mgr") or {}, pt.get("mgr") or {}
    if not ms.get("is_member") or not mt.get("is_member"):
        items.append(_item("group_member", LEVEL_BLOCK, "不是同一个组复制集群",
                           f"源 is_member={ms.get('is_member')} / 目标 is_member={mt.get('is_member')}"))
        return items, notes
    if ms.get("group_name") != mt.get("group_name"):
        items.append(_item("group_member", LEVEL_BLOCK, "两端属于不同的组",
                           f"{ms.get('group_name')} vs {mt.get('group_name')}"))
        return items, notes
    items.append(_item("group_member", LEVEL_OK, "两端同属一个组复制集群",
                       f"group={str(ms.get('group_name'))[:8]}…"))

    # 单主模式
    if ms.get("single_primary") == 0:
        items.append(_item("single_primary", LEVEL_BLOCK, "当前是多主模式",
                           "多主模式下没有「主节点」可转移；请先用 "
                           "group_replication_switch_to_single_primary_mode() 收敛为单主"))
    else:
        items.append(_item("single_primary", LEVEL_OK, "单主模式"))

    # 成员视图（用目标侧读到的表，避免源端视图滞后）
    merged: Dict[str, Dict[str, Any]] = {}
    for m in (ms.get("members") or []) + (mt.get("members") or []):
        merged[m["member_id"]] = m
    members = list(merged.values())
    health = mgr_health(members)

    if health["total"] < 2:
        items.append(_item("members", LEVEL_WARN, f"组内只有 {health['total']} 个成员",
                           "单成员组转移主节点没有意义"))
    if not health["majority_ok"]:
        items.append(_item("majority", LEVEL_BLOCK, "组内失去多数派",
                           f"{health['online']}/{health['total']} 在线，需要 {health['needed']} 票；"
                           "此时任何成员都无法被选为主"))
    else:
        items.append(_item("majority", LEVEL_OK, "多数派正常",
                           f"{health['online']}/{health['total']} 在线，需要 {health['needed']} 票"))

    offline = [m for m in members if m.get("state") != "ONLINE"]
    if offline:
        items.append(_item("all_online", LEVEL_WARN, f"{len(offline)} 个成员不在线",
                           "、".join(f"{m.get('host')}({m.get('state')})" for m in offline)))
    else:
        items.append(_item("all_online", LEVEL_OK, "全部成员 ONLINE"))

    if health["primary_count"] != 1:
        items.append(_item("primary_unique", LEVEL_BLOCK, f"PRIMARY 数量异常（{health['primary_count']}）",
                           "组内必须恰好一个 PRIMARY"))
    else:
        items.append(_item("primary_unique", LEVEL_OK, "组内恰好一个 PRIMARY"))

    # 目标必须是 ONLINE，且不能已经是主
    if str(mt.get("state") or "").upper() != "ONLINE":
        items.append(_item("target_online", LEVEL_BLOCK, "目标成员不在线",
                           f"state={mt.get('state')}"))
    else:
        items.append(_item("target_online", LEVEL_OK, "目标成员 ONLINE"))

    if str(mt.get("role") or "").upper() == "PRIMARY":
        items.append(_item("target_not_primary", LEVEL_WARN, "目标已经是主节点",
                           "该操作会变成无意义的空转，请确认是否选错了目标"))
    else:
        items.append(_item("target_not_primary", LEVEL_OK, "目标是 SECONDARY，可被提升"))

    versions = {m.get("version") for m in members if m.get("version")}
    if len(versions) > 1:
        items.append(_item("version", LEVEL_WARN, "组内成员版本不一致",
                           "、".join(sorted(versions))))
    else:
        items.append(_item("version", LEVEL_INFO, "组内版本一致", "、".join(sorted(versions))))

    notes.append("MGR 主节点转移由组复制自己完成选举与状态收敛，"
                 "不需要停写、不需要改挂从库；应用连接需使用可写端点或自行重连。")
    return items, notes


# ── 任务落库 ────────────────────────────────────────────────────────────────

async def create_task(db, source_id: int, target_id: int, action: str,
                      precheck_result: Dict[str, Any], user,
                      options: Optional[Dict[str, Any]] = None) -> SwitchoverTask:
    source = await db.get(DbInstance, source_id)
    target = await db.get(DbInstance, target_id)
    opts = dict(options or {})
    if not opts.get("replication_endpoint") and precheck_result.get("replication_endpoint"):
        opts["replication_endpoint"] = precheck_result["replication_endpoint"]
    task = SwitchoverTask(
        task_no=_gen_task_no(),
        action=action,
        source_instance_id=source_id,
        source_instance_name=source.name if source else None,
        target_instance_id=target_id,
        target_instance_name=target.name if target else None,
        status=STATUS_PENDING,
        precheck=json.dumps(precheck_result, ensure_ascii=False, default=str),
        plan=json.dumps(precheck_result.get("plan") or [], ensure_ascii=False),
        steps=json.dumps([], ensure_ascii=False),
        options=json.dumps(opts, ensure_ascii=False) if opts else None,
        operator_id=getattr(user, "id", None),
        operator_name=getattr(user, "username", None),
    )
    db.add(task)
    await db.flush()
    # `created_at` 是 server_default，flush 后仍是「未加载」状态；
    # 直接 to_dict() 会在异步上下文里触发同步懒加载（greenlet_spawn 报错），
    # 所以这里显式 refresh 一次把服务端默认值取回来。
    await db.refresh(task)
    return task


async def assert_no_running(db, source_id: int, target_id: int) -> None:
    """同一对实例不允许并发切换（否则两个任务会互相踩状态）"""
    rows = (await db.execute(
        select(SwitchoverTask).where(
            SwitchoverTask.status == STATUS_RUNNING,
            SwitchoverTask.source_instance_id == source_id,
            SwitchoverTask.target_instance_id == target_id,
        )
    )).scalars().all()
    if rows:
        raise ValueError(f"该组已有正在执行的切换任务（{rows[0].task_no}），请等待完成")


async def _patch_task(task_id: int, **fields) -> None:
    async with AsyncSessionLocal() as session:
        task = await session.get(SwitchoverTask, task_id)
        if not task:
            return
        for k, v in fields.items():
            setattr(task, k, v)
        await session.commit()


def to_dict(task: SwitchoverTask) -> Dict[str, Any]:
    def _load(raw):
        if not raw:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return raw

    steps = _load(task.steps) or []
    done_keys = [s.get("key") for s in steps if s.get("status") == "done"]
    allowed, reason = rollback_allowed(task.action, done_keys) if steps else (False, "任务尚未开始")
    return {
        "id": task.id,
        "task_no": task.task_no,
        "action": task.action,
        "action_label": ACTION_LABELS.get(task.action, task.action),
        "source_instance_id": task.source_instance_id,
        "source_instance_name": task.source_instance_name,
        "target_instance_id": task.target_instance_id,
        "target_instance_name": task.target_instance_name,
        "status": task.status,
        "phase": task.phase,
        "precheck": _load(task.precheck),
        "plan": _load(task.plan),
        "steps": steps,
        "verify": _load(task.verify),
        "error": task.error,
        "operator_name": task.operator_name,
        "rollback_allowed": bool(allowed) and task.status in (STATUS_FAILED, STATUS_SUCCEEDED),
        "rollback_reason": reason,
        "started_at": task.started_at.isoformat(timespec="seconds") if task.started_at else None,
        "finished_at": task.finished_at.isoformat(timespec="seconds") if task.finished_at else None,
        "created_at": task.created_at.isoformat(timespec="seconds") if task.created_at else None,
    }


async def list_tasks(db, limit: int = 20, status: Optional[str] = None) -> List[Dict[str, Any]]:
    stmt = select(SwitchoverTask)
    if status:
        stmt = stmt.where(SwitchoverTask.status == status)
    stmt = stmt.order_by(SwitchoverTask.id.desc()).limit(max(1, min(limit, 100)))
    rows = (await db.execute(stmt)).scalars().all()
    return [to_dict(r) for r in rows]


async def get_task(db, task_id: int) -> Optional[Dict[str, Any]]:
    row = await db.get(SwitchoverTask, task_id)
    return to_dict(row) if row else None


# ── 执行 ────────────────────────────────────────────────────────────────────

async def run_task(task_id: int) -> None:
    """后台执行入口。任何异常都必须落到任务行上，绝不静默。"""
    async with AsyncSessionLocal() as db:
        task = await db.get(SwitchoverTask, task_id)
        if not task:
            logger.error("切换任务 %s 不存在", task_id)
            return
        source = await db.get(DbInstance, task.source_instance_id) if task.source_instance_id else None
        target = await db.get(DbInstance, task.target_instance_id) if task.target_instance_id else None
        plan = json.loads(task.plan or "[]")
        action = task.action
        options = json.loads(task.options or "{}") if task.options else {}

    if not source or not target:
        await _patch_task(task_id, status=STATUS_FAILED, error="实例已被删除，任务无法执行",
                          finished_at=_now())
        return

    await _patch_task(task_id, status=STATUS_RUNNING, started_at=_now(), error=None)

    ctx: Dict[str, Any] = {
        "action": action,
        "task_id": task_id,
        "source": source,
        "target": target,
        "src": _Sess(source, InstanceService.get_decrypted_password(source)),
        "tgt": _Sess(target, InstanceService.get_decrypted_password(target)),
        "gtid": False,
        "snap_s": None,
        "snap_t": None,
        "handover": {},
        "mgr": {},
        "options": options,
        "endpoint": options.get("replication_endpoint"),
    }

    steps: List[Dict[str, Any]] = []
    failure: Optional[str] = None

    try:
        for step in plan:
            key = step.get("key")
            await _patch_task(task_id, phase=key)
            started = time.time()
            entry = {"key": key, "title": step.get("title"), "status": "running",
                     "started_at": _now().isoformat(timespec="seconds")}
            try:
                result = await _dispatch(ctx, step)
                entry["status"] = "done" if result.get("ok", True) else "failed"
                entry["detail"] = result.get("detail")
                entry["data"] = result.get("data")
                entry["sql"] = result.get("sql")
            except Exception as e:  # noqa: BLE001  单步异常 → 任务失败，但记录要完整
                logger.exception("切换任务 %s 步骤 %s 失败", task_id, key)
                entry["status"] = "failed"
                entry["detail"] = str(e)[:800]
                result = {"ok": False}
            entry["elapsed_ms"] = int((time.time() - started) * 1000)
            steps.append(entry)
            await _patch_task(task_id, steps=json.dumps(steps, ensure_ascii=False, default=str))

            if not result.get("ok", True):
                failure = f"{step.get('title')} 失败：{entry.get('detail') or '未知原因'}"
                break

        if failure:
            await _handle_failure(task_id, ctx, steps, failure)
        else:
            verify = await _post_verify(ctx)
            ok = bool(verify.get("ok"))
            await _patch_task(
                task_id,
                status=STATUS_SUCCEEDED if ok else STATUS_FAILED,
                verify=json.dumps(verify, ensure_ascii=False, default=str),
                finished_at=_now(),
                error=None if ok else "切换步骤全部完成，但事后校验未通过：" + (verify.get("summary") or ""),
                phase=None,
            )
            if ok:
                await _after_success(ctx)
    finally:
        await ctx["src"].close()
        await ctx["tgt"].close()


async def _dispatch(ctx: Dict[str, Any], step: Dict[str, Any]) -> Dict[str, Any]:
    key = step.get("key")
    action = ctx["action"]

    # 所有动作的第一步都先抓一次基线快照（计划里没有显式这一步的，就地补）
    if key == "freeze_source":
        return await _step_freeze_source(ctx)
    if key == "wait_catchup":
        return await _step_wait_catchup(ctx)
    if key == "capture_position":
        return await _step_capture_position(ctx)
    if key == "stop_replica":
        return await _step_stop_replica(ctx)
    if key == "reset_replica":
        return await _step_reset_replica(ctx)
    if key == "promote_target":
        return await _step_promote_target(ctx)
    if key == "repoint_source":
        return await _step_repoint_source(ctx)
    if key == "start_replica":
        return await _step_start_replica(ctx)
    if key == "snapshot_members":
        return await _step_snapshot_members(ctx)
    if key == "set_primary":
        return await _step_set_primary(ctx)
    if key == "wait_role":
        return await _step_wait_role(ctx)
    if key == "check_read_only":
        return await _step_check_read_only(ctx)
    if key == "verify":
        return await _step_verify(ctx)
    raise ValueError(f"未知步骤 {key}（action={action}）")


# —— MySQL 步骤 ——

async def _ensure_snapshots(ctx) -> None:
    if ctx.get("snap_s") is None:
        ctx["snap_s"] = await _snapshot(ctx["src"])
        ctx["snap_t"] = await _snapshot(ctx["tgt"])
        ctx["gtid"] = is_gtid_on(ctx["snap_s"])


def _verb(ctx, modern_word: str, legacy_word: str) -> str:
    version = (ctx.get("snap_s") or {}).get("version") or "8.0"
    return modern_word if _version_num(version) >= 80022 else legacy_word


async def _step_freeze_source(ctx) -> Dict[str, Any]:
    await _ensure_snapshots(ctx)
    snap = ctx["snap_s"]
    if int(snap.get("super_read_only") or 0) == 1:
        return {"ok": True, "detail": "源端已是只读，跳过", "data": snap}
    sqls = ["SET GLOBAL read_only=ON", "SET GLOBAL super_read_only=ON"]
    for sql in sqls:
        await ctx["src"].exec(sql)
    after = await _snapshot(ctx["src"])
    ok = int(after.get("super_read_only") or 0) == 1
    return {"ok": ok, "sql": sqls,
            "detail": "源端已冻结写入" if ok else "设置后 super_read_only 仍为 0",
            "data": {"read_only": after.get("read_only"),
                     "super_read_only": after.get("super_read_only")}}


async def _step_wait_catchup(ctx) -> Dict[str, Any]:
    await _ensure_snapshots(ctx)
    gtid = ctx["gtid"]
    version = (ctx.get("snap_s") or {}).get("version") or "8.0"
    deadline = time.time() + WAIT_CATCHUP_TIMEOUT
    last: Dict[str, Any] = {}
    while time.time() < deadline:
        rep = await _replica_status(ctx["tgt"], version)
        last = rep or {}
        if not rep or not rep.get("is_replica"):
            return {"ok": False, "detail": "目标实例的复制配置在执行过程中消失了"}
        if not rep.get("both_running"):
            return {"ok": False, "detail": f"复制线程中断 IO={rep.get('io_running')} "
                                           f"SQL={rep.get('sql_running')}"}
        lag = rep.get("seconds_behind")
        if gtid:
            caught = (lag == 0)
        else:
            caught = (lag == 0
                      and rep.get("read_source_log_pos") == rep.get("exec_source_log_pos"))
        if caught:
            return {"ok": True, "detail": "目标已追平",
                    "data": {k: rep.get(k) for k in
                             ("seconds_behind", "read_source_log_pos", "exec_source_log_pos")}}
        await asyncio.sleep(0.5)
    return {"ok": False,
            "detail": f"等待 {WAIT_CATCHUP_TIMEOUT}s 仍未追平（lag={last.get('seconds_behind')}，"
                      f"read={last.get('read_source_log_pos')} exec={last.get('exec_source_log_pos')}）"}


async def _step_capture_position(ctx) -> Dict[str, Any]:
    """记录两个位点，方向不同、来源不同，混用一定出事故。

    1. **handover（源 → 新主）**：旧主要从「新主自己的 binlog」的第几位开始读。
       所以取的是目标 `SHOW MASTER STATUS`（新主自身 binlog 末尾），
       前提是目标开了 `log_slave_updates` —— 它必须把从旧主收到的事件也写进
       自己的 binlog，否则这段历史在新主 binlog 里根本不存在，旧主一挂上就 1236。
       （第一版这里取了 `Relay_Master_Log_File/Exec_Master_Log_Pos`，那是**旧主
       binlog 里的坐标**，拿它去新主上定位，表现是 `binlog truncated in the middle
       of event`——文件号凑巧相同，最难查的那种错。）

    2. **rollback（新主 → 旧主，仅回滚用）**：目标重新挂回旧主时，要从「旧主 binlog
       里它已经执行到的位置」继续，这才是 relay 位点。
    """
    rep = await _replica_status(ctx["tgt"], (await _snapshot(ctx["tgt"])).get("version") or "8.0")
    prev = {"host": (rep or {}).get("source_host"), "port": (rep or {}).get("source_port")}
    rollback_point = {
        "file": (rep or {}).get("relay_source_log_file"),
        "pos": (rep or {}).get("exec_source_log_pos"),
    }

    if ctx["gtid"]:
        row = await ctx["tgt"].one("SELECT @@gtid_executed AS v")
        executed = (row or {}).get("v")
        if not executed:
            return {"ok": False, "detail": "GTID 模式下 gtid_executed 为空"}
        ctx["handover"] = {"mode": "gtid", "gtid_executed": executed,
                           "prev_source": prev, "rollback": rollback_point}
        return {"ok": True, "detail": "已记录 GTID 位点", "data": ctx["handover"]}

    snap_t = await _snapshot(ctx["tgt"])
    file, pos = snap_t.get("binlog_file"), snap_t.get("binlog_pos")
    if not file or not pos:
        return {"ok": False, "detail": "取不到新主自身 binlog 位点（SHOW MASTER STATUS 为空）"}
    ctx["handover"] = {"mode": "position", "file": file, "pos": int(pos),
                       "prev_source": prev, "rollback": rollback_point}
    return {"ok": True,
            "detail": f"交接位点取新主 binlog {file}:{pos}",
            "data": ctx["handover"]}


async def _step_stop_replica(ctx) -> Dict[str, Any]:
    sql = f"STOP {_verb(ctx, 'REPLICA', 'SLAVE')}"
    await ctx["tgt"].exec(sql)
    rep = await _replica_status(ctx["tgt"], (await _snapshot(ctx["tgt"])).get("version") or "8.0")
    ok = not (rep or {}).get("both_running")
    return {"ok": ok, "sql": [sql],
            "detail": "目标复制线程已停止" if ok else "STOP 之后线程仍在运行"}


async def _step_reset_replica(ctx) -> Dict[str, Any]:
    sql = f"RESET {_verb(ctx, 'REPLICA', 'SLAVE')} ALL"
    await ctx["tgt"].exec(sql)
    rep = await _replica_status(ctx["tgt"], (await _snapshot(ctx["tgt"])).get("version") or "8.0")
    ok = not (rep or {}).get("is_replica")
    return {"ok": ok, "sql": [sql],
            "detail": "目标复制配置已清空" if ok else "RESET 之后仍能读到复制配置"}


async def _step_promote_target(ctx) -> Dict[str, Any]:
    sqls = ["SET GLOBAL super_read_only=OFF", "SET GLOBAL read_only=OFF"]
    for sql in sqls:
        await ctx["tgt"].exec(sql)
    snap = await _snapshot(ctx["tgt"])
    ok = int(snap.get("read_only") or 0) == 0 and int(snap.get("super_read_only") or 0) == 0
    return {"ok": ok, "sql": sqls,
            "detail": "目标已解除只读" if ok else "解除只读失败",
            "data": {"read_only": snap.get("read_only"),
                     "super_read_only": snap.get("super_read_only"),
                     "binlog_file": snap.get("binlog_file")}}


async def _step_repoint_source(ctx) -> Dict[str, Any]:
    source, target = ctx["source"], ctx["target"]
    snap_s = ctx.get("snap_s") or {}
    no_bs = has_no_backslash_escapes(snap_s.get("sql_mode"))
    password = InstanceService.get_decrypted_password(ctx["source"]) or ""
    user = source.username or "root"
    verb = "CHANGE REPLICATION SOURCE TO" if _version_num(snap_s.get("version")) >= 80023 \
        else "CHANGE MASTER TO"
    head = "SOURCE_" if verb.startswith("CHANGE REPLICATION") else "MASTER_"

    if not ctx.get("endpoint"):
        ctx["endpoint"] = await detect_replication_endpoint(
            ctx["src"], ctx.get("snap_s") and {"snapshot": ctx["snap_s"]} or {},
            {"snapshot": ctx.get("snap_t") or {}}, source, target)
    endpoint = ctx["endpoint"] or {}
    host = endpoint.get("host") or target.host
    port = int(endpoint.get("port") or target.port)

    parts = [
        f"{head}HOST={sql_literal(host, no_bs)}",
        f"{head}PORT={port}",
        f"{head}USER={sql_literal(user, no_bs)}",
        f"{head}PASSWORD={sql_literal(password, no_bs)}",
    ]
    handover = ctx.get("handover") or {}
    if handover.get("mode") == "gtid":
        parts.append(f"{head}AUTO_POSITION=1")
    else:
        parts.append(f"{head}LOG_FILE={sql_literal(handover.get('file'), no_bs)}")
        parts.append(f"{head}LOG_POS={int(handover.get('pos') or 0)}")

    sql = f"{verb} " + ", ".join(parts)
    await ctx["src"].exec(sql)
    rep = await _replica_status(ctx["src"], snap_s.get("version") or "8.0")
    ok = bool((rep or {}).get("is_replica"))
    # 日志里绝不能出现密码
    masked = sql.replace(sql_literal(password, no_bs), "'***'")
    return {"ok": ok, "sql": [masked],
            "detail": f"源端已改挂到 {host}:{port}" if ok else "改挂后读不到复制配置",
            "data": {"mode": handover.get("mode"), "endpoint": endpoint,
                     "source_host": rep.get("source_host") if rep else None}}


async def _step_start_replica(ctx) -> Dict[str, Any]:
    sql = f"START {_verb(ctx, 'REPLICA', 'SLAVE')}"
    await ctx["src"].exec(sql)
    # 给复制线程一点启动时间再判
    deadline = time.time() + 15
    last = {}
    while time.time() < deadline:
        rep = await _replica_status(ctx["src"], (ctx.get("snap_s") or {}).get("version") or "8.0")
        last = rep or {}
        if last.get("both_running"):
            return {"ok": True, "sql": [sql], "detail": "源端复制线程已启动",
                    "data": {"io": last.get("io_running"), "sql": last.get("sql_running")}}
        await asyncio.sleep(1)
    return {"ok": False, "sql": [sql],
            "detail": "复制线程未起来："
                      f"IO={last.get('io_running')} SQL={last.get('sql_running')} "
                      f"IO错误={last.get('io_error') or '-'} SQL错误={last.get('sql_error') or '-'}"}


# —— MGR 步骤 ——

async def _step_snapshot_members(ctx) -> Dict[str, Any]:
    snap_s = await _snapshot(ctx["src"])
    mgr = await _mgr_status(ctx["src"], snap_s)
    if not mgr.get("is_member"):
        return {"ok": False, "detail": "源实例不是组复制成员"}
    ctx["snap_s"] = snap_s
    ctx["mgr"]["before"] = mgr
    return {"ok": True, "detail": f"{mgr['online']}/{mgr['total']} 在线，"
                                  f"PRIMARY={mgr.get('primary')}",
            "data": {"members": mgr.get("members"), "health": {k: mgr.get(k) for k in
                                                              ("total", "online", "needed",
                                                               "majority_ok", "primary")}}}


async def _step_set_primary(ctx) -> Dict[str, Any]:
    snap_t = await _snapshot(ctx["tgt"])
    mgr_t = await _mgr_status(ctx["tgt"], snap_t)
    if not mgr_t.get("is_member"):
        return {"ok": False, "detail": "目标实例不是组复制成员"}
    uuid = mgr_t.get("self_member_id")
    if not uuid:
        return {"ok": False, "detail": "取不到目标实例的 server_uuid"}
    ctx["mgr"]["target_uuid"] = uuid
    ctx["mgr"]["origin_primary"] = (ctx["mgr"].get("before") or {}).get("primary")

    sql = "SELECT group_replication_set_as_primary(%s) AS r"
    row = await ctx["src"].one(sql, (uuid,))
    return {"ok": True, "sql": [sql % f"'{uuid}'"],
            "detail": f"已请求把 {uuid[:8]}… 提升为主",
            "data": {"result": (row or {}).get("r"), "target_uuid": uuid}}


async def _step_wait_role(ctx) -> Dict[str, Any]:
    uuid = ctx["mgr"].get("target_uuid")
    deadline = time.time() + WAIT_ROLE_TIMEOUT
    last: Dict[str, Any] = {}
    while time.time() < deadline:
        snap = await _snapshot(ctx["tgt"])
        mgr = await _mgr_status(ctx["tgt"], snap)
        last = mgr
        me = next((m for m in (mgr.get("members") or []) if m["member_id"] == uuid), None)
        if me and me.get("role") == "PRIMARY" and me.get("state") == "ONLINE":
            ctx["mgr"]["after"] = mgr
            return {"ok": True, "detail": "目标已成为 ONLINE PRIMARY",
                    "data": {"role": me.get("role"), "state": me.get("state")}}
        await asyncio.sleep(1)
    return {"ok": False,
            "detail": f"等待 {WAIT_ROLE_TIMEOUT}s 目标仍未成为 PRIMARY（当前 "
                      f"{[m.get('role') for m in (last.get('members') or [])]}）"}


async def _step_check_read_only(ctx) -> Dict[str, Any]:
    snap_t = await _snapshot(ctx["tgt"])
    snap_s = await _snapshot(ctx["src"])
    t_ok = int(snap_t.get("super_read_only") or 0) == 0 and int(snap_t.get("read_only") or 0) == 0
    s_ok = int(snap_s.get("super_read_only") or 0) == 1 or int(snap_s.get("read_only") or 0) == 1
    ok = t_ok and s_ok
    return {"ok": ok,
            "detail": "目标可写、原主只读" if ok else
                      f"读写角色异常：目标 read_only={snap_t.get('read_only')}，"
                      f"原主 read_only={snap_s.get('read_only')}",
            "data": {"target": {"read_only": snap_t.get("read_only"),
                                "super_read_only": snap_t.get("super_read_only")},
                     "source": {"read_only": snap_s.get("read_only"),
                                "super_read_only": snap_s.get("super_read_only")}}}


# —— 公共 verify ——

async def _step_verify(ctx) -> Dict[str, Any]:
    result = await _post_verify(ctx)
    return {"ok": bool(result.get("ok")), "detail": result.get("summary"),
            "data": result.get("data")}


async def _post_verify(ctx) -> Dict[str, Any]:
    if ctx["action"] == "mgr_set_primary":
        return await _verify_mgr(ctx)
    return await _verify_mysql(ctx)


async def _verify_mysql(ctx) -> Dict[str, Any]:
    snap_t = await _snapshot(ctx["tgt"])
    snap_s = await _snapshot(ctx["src"])
    rep_s = await _replica_status(ctx["src"], snap_s.get("version") or "8.0")
    target_writable = (int(snap_t.get("read_only") or 0) == 0
                       and int(snap_t.get("super_read_only") or 0) == 0)
    source_replica = bool((rep_s or {}).get("both_running"))
    lag = (rep_s or {}).get("seconds_behind")
    checks = {
        "target_writable": target_writable,
        "target_has_binlog": bool(int(snap_t.get("log_bin") or 0)),
        "source_is_replica": bool((rep_s or {}).get("is_replica")),
        "source_repl_running": source_replica,
        "source_lag_ok": lag is not None and lag <= LAG_WARN_SECONDS,
    }
    ok = all(checks.values())
    problems = [k for k, v in checks.items() if not v]
    return {
        "ok": ok,
        "summary": "切换后校验通过" if ok else "校验未通过：" + "、".join(problems),
        "data": {
            "checks": checks,
            "target": {"read_only": snap_t.get("read_only"),
                       "super_read_only": snap_t.get("super_read_only"),
                       "binlog_file": snap_t.get("binlog_file"),
                       "binlog_pos": snap_t.get("binlog_pos")},
            "source": {"is_replica": (rep_s or {}).get("is_replica"),
                       "io": (rep_s or {}).get("io_running"),
                       "sql": (rep_s or {}).get("sql_running"),
                       "lag": lag,
                       "source_host": (rep_s or {}).get("source_host"),
                       "source_port": (rep_s or {}).get("source_port")},
        },
    }


async def _verify_mgr(ctx) -> Dict[str, Any]:
    uuid = ctx["mgr"].get("target_uuid")
    snap_t = await _snapshot(ctx["tgt"])
    snap_s = await _snapshot(ctx["src"])
    mgr = await _mgr_status(ctx["tgt"], snap_t)
    members = mgr.get("members") or []
    me = next((m for m in members if m["member_id"] == uuid), None)
    checks = {
        "target_primary": bool(me and me.get("role") == "PRIMARY"),
        "target_online": bool(me and me.get("state") == "ONLINE"),
        "all_online": len(members) > 0 and all(m.get("state") == "ONLINE" for m in members),
        "single_primary": sum(1 for m in members if m.get("role") == "PRIMARY") == 1,
        "target_writable": int(snap_t.get("super_read_only") or 0) == 0,
        "source_read_only": int(snap_s.get("read_only") or 0) == 1
                            or int(snap_s.get("super_read_only") or 0) == 1,
    }
    ok = all(checks.values())
    problems = [k for k, v in checks.items() if not v]
    return {
        "ok": ok,
        "summary": "主节点转移校验通过" if ok else "校验未通过：" + "、".join(problems),
        "data": {"checks": checks, "members": members,
                 "target_uuid": uuid, "health": {k: mgr.get(k) for k in
                                                 ("total", "online", "needed", "majority_ok")}},
    }


# ── 失败处理 / 回滚 ─────────────────────────────────────────────────────────

async def _handle_failure(task_id: int, ctx: Dict[str, Any], steps: List[Dict[str, Any]],
                          failure: str) -> None:
    """失败分两种：还没到「不可逆点」→ 自动回滚；过了 → 只给人工清单。"""
    done_keys = [s.get("key") for s in steps if s.get("status") == "done"]
    allowed, reason = rollback_allowed(ctx["action"], done_keys)

    if not allowed:
        await _patch_task(
            task_id, status=STATUS_MANUAL, error=failure + "｜" + reason,
            finished_at=_now(), phase=None)
        await _record_change(ctx, task_id, "failed",
                             extra={"stage": "manual_required", "reason": reason,
                                    "failure": failure, "done_steps": done_keys})
        return

    try:
        rb = await _do_rollback(ctx, done_keys)
        await _patch_task(
            task_id, status=STATUS_ROLLED_BACK,
            error=f"{failure}｜已自动回滚：{rb.get('detail')}",
            verify=json.dumps(rb, ensure_ascii=False, default=str),
            finished_at=_now(), phase=None)
        await _record_change(ctx, task_id, "rolled_back",
                             extra={"failure": failure, "rollback": rb.get("detail"),
                                    "done_steps": done_keys})
    except Exception as e:  # noqa: BLE001  回滚自己失败 → 必须人工介入
        logger.exception("回滚失败 task=%s", task_id)
        await _patch_task(task_id, status=STATUS_MANUAL,
                          error=f"{failure}｜自动回滚失败：{e}",
                          finished_at=_now(), phase=None)
        await _record_change(ctx, task_id, "rollback_failed",
                             extra={"failure": failure, "rollback_error": str(e)[:400]})


async def _do_rollback(ctx: Dict[str, Any], done_keys: Sequence[str]) -> Dict[str, Any]:
    if ctx["action"] == "mgr_set_primary":
        origin = ctx["mgr"].get("origin_primary")
        if not origin:
            return {"ok": False, "detail": "取不到原主 UUID，无法反向转移"}
        await ctx["src"].exec("SELECT group_replication_set_as_primary(%s)", (origin,))
        ok, detail = await _wait_primary(ctx, origin, WAIT_ROLE_TIMEOUT)
        return {"ok": ok, "detail": f"已反向转回原主：{detail}"}

    # MySQL：解除源端只读；若目标已被停/清，则按记录的位点恢复
    sqls: List[str] = []
    if "reset_replica" in done_keys:
        handover = ctx.get("handover") or {}
        snap_s = ctx.get("snap_s") or await _snapshot(ctx["src"])
        no_bs = has_no_backslash_escapes(snap_s.get("sql_mode"))
        password = InstanceService.get_decrypted_password(ctx["source"]) or ""
        user = ctx["source"].username or "root"
        verb = "CHANGE REPLICATION SOURCE TO" if _version_num(snap_s.get("version")) >= 80023 \
            else "CHANGE MASTER TO"
        head = "SOURCE_" if verb.startswith("CHANGE REPLICATION") else "MASTER_"
        # 回滚时目标要「挂回源」，用的地址是目标原本就在用的那条路径（可达性已验证）；
        # 没有记录时才退回实例登记的地址。
        prev = handover.get("prev_source") or {}
        rb_host = prev.get("host") or ctx["source"].host
        rb_port = int(prev.get("port") or ctx["source"].port)
        parts = [
            f"{head}HOST={sql_literal(rb_host, no_bs)}",
            f"{head}PORT={rb_port}",
            f"{head}USER={sql_literal(user, no_bs)}",
            f"{head}PASSWORD={sql_literal(password, no_bs)}",
        ]
        # 回滚是「目标挂回源」，位点要用**旧主 binlog 的 relay 位点**，
        # 与正向交接用的「新主自身 binlog 末尾」不是同一个坐标。
        rb_point = handover.get("rollback") or {}
        if handover.get("mode") == "gtid":
            parts.append(f"{head}AUTO_POSITION=1")
        elif rb_point.get("file"):
            parts.append(f"{head}LOG_FILE={sql_literal(rb_point['file'], no_bs)}")
            parts.append(f"{head}LOG_POS={int(rb_point.get('pos') or 0)}")
        else:
            return {"ok": False, "detail": "没有可用的回滚位点，无法重建复制关系"}
        await ctx["tgt"].exec(f"{verb} " + ", ".join(parts))
        await ctx["tgt"].exec(f"START {_verb(ctx, 'REPLICA', 'SLAVE')}")
        sqls.append("目标端按记录位点重新挂回源端")
    elif "stop_replica" in done_keys:
        await ctx["tgt"].exec(f"START {_verb(ctx, 'REPLICA', 'SLAVE')}")
        sqls.append("目标端复制线程已重启")

    await ctx["src"].exec("SET GLOBAL super_read_only=OFF")
    await ctx["src"].exec("SET GLOBAL read_only=OFF")
    sqls.append("源端已解除只读")

    snap_s = await _snapshot(ctx["src"])
    ok = int(snap_s.get("super_read_only") or 0) == 0
    return {"ok": ok, "detail": "；".join(sqls),
            "data": {"source_read_only": snap_s.get("read_only")}}


async def _wait_primary(ctx, uuid: str, timeout: int) -> Tuple[bool, str]:
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        snap = await _snapshot(ctx["tgt"])
        mgr = await _mgr_status(ctx["tgt"], snap)
        me = next((m for m in (mgr.get("members") or []) if m["member_id"] == uuid), None)
        last = f"{me.get('role') if me else '成员缺失'}/{me.get('state') if me else '-'}"
        if me and me.get("role") == "PRIMARY" and me.get("state") == "ONLINE":
            return True, "原主已恢复 PRIMARY"
        await asyncio.sleep(1)
    return False, f"等待超时（当前 {last}）"


async def rollback_task(db, task_id: int, user) -> Dict[str, Any]:
    """人工触发的回滚。只允许在门禁放行时执行。"""
    task = await db.get(SwitchoverTask, task_id)
    if not task:
        raise ValueError("任务不存在")
    data = to_dict(task)
    if not data["rollback_allowed"]:
        raise ValueError(data["rollback_reason"] or "当前状态不允许回滚")

    source = await db.get(DbInstance, task.source_instance_id)
    target = await db.get(DbInstance, task.target_instance_id)
    if not source or not target:
        raise ValueError("实例已被删除，无法回滚")

    ctx: Dict[str, Any] = {
        "action": task.action, "task_id": task_id, "source": source, "target": target,
        "src": _Sess(source, InstanceService.get_decrypted_password(source)),
        "tgt": _Sess(target, InstanceService.get_decrypted_password(target)),
        "gtid": False, "handover": {},
        "mgr": {"origin_primary": (json.loads(task.verify or "{}").get("data") or {}).get("source_uuid")},
        "snap_s": None, "snap_t": None,
    }
    # 从历史步骤里恢复交接位点，保证回滚能按原位点重建
    for s in data["steps"]:
        if s.get("key") == "capture_position" and s.get("status") == "done":
            ctx["handover"] = s.get("data") or {}
    if task.action == "mgr_set_primary":
        pre = data["precheck"] or {}
        for it in pre.get("items", []):
            if it.get("key") == "primary_unique":
                break
        # 原主 UUID 从预检的源实例快照里取
        ctx["mgr"]["origin_primary"] = (pre.get("source") or {}).get("server_uuid") or \
                                       ctx["mgr"].get("origin_primary")

    done_keys = [s.get("key") for s in data["steps"] if s.get("status") == "done"]
    try:
        result = await _do_rollback(ctx, done_keys)
    finally:
        await ctx["src"].close()
        await ctx["tgt"].close()

    new_status = STATUS_ROLLED_BACK if result.get("ok") else STATUS_MANUAL
    await db.execute(
        SwitchoverTask.__table__.update().where(SwitchoverTask.id == task_id).values(
            status=new_status,
            error=f"人工回滚：{result.get('detail')}" if result.get("ok") else
                  f"人工回滚失败：{result.get('detail')}",
            finished_at=_now(),
        )
    )
    await db.commit()
    await _record_change(ctx, task_id, "rolled_back",
                         extra={"manual": True, "by": getattr(user, "username", None),
                                "detail": result.get("detail")})
    return {"ok": bool(result.get("ok")), "detail": result.get("detail"), "status": new_status}


# ── 成功收尾 ────────────────────────────────────────────────────────────────

async def _after_success(ctx: Dict[str, Any]) -> None:
    try:
        await _sync_topology(ctx)
    except Exception:  # noqa: BLE001  拓扑同步失败不影响切换结论
        logger.warning("切换后拓扑同步失败 task=%s", ctx.get("task_id"), exc_info=True)
    await _record_change(ctx, ctx["task_id"], "succeeded")


async def _sync_topology(ctx: Dict[str, Any]) -> None:
    """把「目标 → 源」的新关系写进 instance_topology。

    MGR 是特例：组内没有固定父子，但爆炸半径与告警收敛需要一个「当前主」，
    所以把所有其它成员的父亲都指向新主（`cluster_member_of`）。
    """
    source_id = int(ctx["source"].id)
    target_id = int(ctx["target"].id)
    async with AsyncSessionLocal() as db:
        if ctx["action"] == "mgr_set_primary":
            snap = await _snapshot(ctx["tgt"])
            mgr = await _mgr_status(ctx["tgt"], snap)
            rows = list((await db.execute(select(DbInstance).where(
                DbInstance.db_type.in_(list(MYSQL_TYPES))))).scalars().all())
            target_uuid = mgr.get("self_member_id")
            for inst in rows:
                if int(inst.id) == target_id:
                    continue
                # 只处理同组成员：用 server_uuid 判断，靠名字不可靠
                sess = _Sess(inst, InstanceService.get_decrypted_password(inst))
                try:
                    snap_i = await _snapshot(sess)
                    mgr_i = await _mgr_status(sess, snap_i)
                except Exception:  # noqa: BLE001
                    continue
                finally:
                    await sess.close()
                if not mgr_i.get("is_member") or mgr_i.get("group_name") != mgr.get("group_name"):
                    continue
                await _upsert_rel(db, int(inst.id), target_id, "cluster_member_of")
            await db.commit()
            return

        rel = (await db.execute(select(InstanceTopology).where(
            InstanceTopology.instance_id == source_id))).scalars().first()
        if rel:
            rel.parent_instance_id = target_id
            rel.relation_type = "replica_of"
            rel.enabled = True
        else:
            db.add(InstanceTopology(instance_id=source_id, parent_instance_id=target_id,
                                    relation_type="replica_of",
                                    note="切换编排自动登记"))
        old = (await db.execute(select(InstanceTopology).where(
            InstanceTopology.instance_id == target_id))).scalars().first()
        if old:
            await db.delete(old)
        await db.commit()


async def _upsert_rel(db, child_id: int, parent_id: int, relation_type: str) -> None:
    rel = (await db.execute(select(InstanceTopology).where(
        InstanceTopology.instance_id == child_id))).scalars().first()
    if rel:
        rel.parent_instance_id = parent_id
        rel.relation_type = relation_type
        rel.enabled = True
    else:
        db.add(InstanceTopology(instance_id=child_id, parent_instance_id=parent_id,
                                relation_type=relation_type,
                                note="切换编排自动登记"))


async def _record_change(ctx: Dict[str, Any], task_id: int, outcome: str,
                         extra: Optional[Dict[str, Any]] = None) -> None:
    titles = {
        ("mysql_switchover", "succeeded"): "MySQL 主从切换完成",
        ("mgr_set_primary", "succeeded"): "MGR 主节点转移完成",
        ("mysql_switchover", "failed"): "MySQL 主从切换失败",
        ("mgr_set_primary", "failed"): "MGR 主节点转移失败",
        ("mysql_switchover", "rolled_back"): "MySQL 主从切换失败并已回滚",
        ("mgr_set_primary", "rolled_back"): "MGR 主节点转移失败并已回滚",
        ("mysql_switchover", "rollback_failed"): "MySQL 主从切换失败且回滚失败（需人工）",
        ("mgr_set_primary", "rollback_failed"): "MGR 主节点转移失败且回滚失败（需人工）",
    }
    title = titles.get((ctx["action"], outcome), f"切换任务 {outcome}")
    detail = {
        "task_id": task_id,
        "action": ctx["action"],
        "outcome": outcome,
        "from": ctx["source"].name,
        "to": ctx["target"].name,
        **(extra or {}),
    }
    await ChangeService.record_change(
        "replication",
        f"{title}：{ctx['source'].name} → {ctx['target'].name}",
        instance_id=int(ctx["source"].id),
        instance_name=ctx["source"].name,
        detail=detail,
        trace_id=f"switchover#{task_id}",
    )


# ── 拓扑同步（手工触发）────────────────────────────────────────────────────

async def sync_topology(db) -> Dict[str, Any]:
    """按实时状态校正拓扑关系。

    存在的意义：`instance_topology` 一直是「有人记得登记才有」的状态，
    实验环境里 MGR 三个节点长期没有关系记录，爆炸半径和告警收敛都用不上。

    口径是**以实时状态为准**，不是「只补不改」：切换之后主从角色会互换，
    只补不改会把「主 → 旧主」这种反向关系一直留着 —— 2026-12-01 切 IP 之后
    库里就有一条 mgr1→mgr2 的残留（当时 mgr1 已经是主），拓扑一错，
    爆炸半径顺着它算出来的影响面全是反的。所以这里同时补、改、删。
    """
    data = await list_candidates(db, force=True)
    existing = {int(t.instance_id): t for t in
                (await db.execute(select(InstanceTopology))).scalars().all()}

    expected: Dict[int, Tuple[int, str]] = {}
    primaries = set()
    for g in data["groups"]:
        primary = (g.get("primary") or {}).get("instance_id")
        if not primary:
            continue
        primaries.add(int(primary))
        rel = "cluster_member_of" if g["action"] == "mgr_set_primary" else "replica_of"
        for m in g["members"]:
            iid = m.get("instance_id")
            if not iid or int(iid) == int(primary):
                continue
            expected[int(iid)] = (int(primary), rel)

    created = updated = removed = unchanged = 0

    # 0) 角色冲突：同一个实例被两个组分别当成「主」和「成员」。
    #
    # 这不是理论情况 —— 库里同时存在 357→358 与 358→357 两条相反关系时，
    # 发现逻辑会得到两个互相矛盾的组。继续按两边都算，下文会「先删它的父关系、
    # 再给它插一条父关系」，而同一次 flush 里 SQLAlchemy 先发 INSERT 后发 DELETE，
    # 于是撞唯一键：连续跑两次同步，第二次必炸。
    # 口径：主节点不参与成员映射（主节点不该有父），冲突如实上报，不静默择一。
    conflicts = sorted(int(iid) for iid in expected if int(iid) in primaries)
    for iid in conflicts:
        expected.pop(iid, None)

    # 1) 主节点不该有父：清掉切换后残留的反向关系
    #
    # 用批量 DELETE 语句而不是 ORM 的 db.delete(obj)：批量语句会立刻发 SQL，
    # 不会和下面的 INSERT 挤在同一次 flush 里被重排。
    stale = [iid for iid in primaries
             if iid in existing and existing[iid].relation_type in RELATION_TYPES]
    if stale:
        await db.execute(delete(InstanceTopology).where(
            InstanceTopology.instance_id.in_(stale),
            InstanceTopology.relation_type.in_(list(RELATION_TYPES)),
        ))
        for iid in stale:
            existing.pop(iid, None)
        removed = len(stale)
        await db.flush()

    # 2) 缺的补、错的改
    for iid, (pid, rel) in expected.items():
        row = existing.get(iid)
        if row is None:
            db.add(InstanceTopology(instance_id=iid, parent_instance_id=pid,
                                    relation_type=rel, note="按实时状态自动校正"))
            created += 1
        elif int(row.parent_instance_id or 0) != pid or row.relation_type != rel:
            row.parent_instance_id = pid
            row.relation_type = rel
            row.note = "按实时状态自动校正"
            updated += 1
        else:
            unchanged += 1

    await db.commit()
    return {"created": created, "updated": updated, "removed": removed,
            "unchanged": unchanged, "groups": len(data["groups"]),
            "conflicts": conflicts}
