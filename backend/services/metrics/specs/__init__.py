"""指标声明汇总。

按库类型分文件，新增一种库只加一个 specs 文件，不动注册表逻辑：
  - `common.py`     平台指标（up / scrape / 宿主机），与库类型无关
  - `canonical.py`  标准层 `dbm_<语义>`，跨库统一
  - `mysql.py`      MySQL 原生层 `dbm_mysql_*`（M1）
  - `postgresql.py` PostgreSQL 原生层 `dbm_pg_*`（M3）
  - `oceanbase.py`  OceanBase 原生层 `dbm_ob_*`（M4）
  - `oracle.py`     Oracle 原生层 `dbm_ora_*`（M5）
  - `mongodb.py`    MongoDB 原生层 `dbm_mongo_*`（M6）
  - `redis.py`      Redis 原生层 `dbm_redis_*`（M6）
  - `clickhouse.py` ClickHouse 原生层 `dbm_ck_*`（M6）
  - `dm8.py`        达梦 DM8 原生层 `dbm_dm_*`（M6）
  - `tidb.py`       TiDB 原生层 `dbm_tidb_*`（M7）
  - `starrocks.py`  StarRocks 原生层 `dbm_sr_*`（M7）
  - `doris.py`      Doris 原生层 `dbm_doris_*`（M7）
  - `_olap.py`      StarRocks / Doris 共用的声明构造器（不单独注册）
"""
from services.metrics.specs.canonical import CANONICAL_METRICS
from services.metrics.specs.clickhouse import CLICKHOUSE_METRICS
from services.metrics.specs.common import COMMON_METRICS
from services.metrics.specs.dm8 import DM8_METRICS
from services.metrics.specs.doris import DORIS_METRICS
from services.metrics.specs.mongodb import MONGODB_METRICS
from services.metrics.specs.mysql import MYSQL_METRICS
from services.metrics.specs.oceanbase import OCEANBASE_METRICS
from services.metrics.specs.oracle import ORACLE_METRICS
from services.metrics.specs.postgresql import POSTGRESQL_METRICS
from services.metrics.specs.redis import REDIS_METRICS
from services.metrics.specs.starrocks import STARROCKS_METRICS
from services.metrics.specs.tidb import TIDB_METRICS

ALL_SPECS = (
    COMMON_METRICS
    + CANONICAL_METRICS
    + MYSQL_METRICS
    + POSTGRESQL_METRICS
    + OCEANBASE_METRICS
    + ORACLE_METRICS
    + MONGODB_METRICS
    + REDIS_METRICS
    + CLICKHOUSE_METRICS
    + DM8_METRICS
    + TIDB_METRICS
    + STARROCKS_METRICS
    + DORIS_METRICS
)

__all__ = [
    "ALL_SPECS",
    "CANONICAL_METRICS",
    "CLICKHOUSE_METRICS",
    "COMMON_METRICS",
    "DM8_METRICS",
    "DORIS_METRICS",
    "MONGODB_METRICS",
    "MYSQL_METRICS",
    "OCEANBASE_METRICS",
    "ORACLE_METRICS",
    "POSTGRESQL_METRICS",
    "REDIS_METRICS",
    "STARROCKS_METRICS",
    "TIDB_METRICS",
]
