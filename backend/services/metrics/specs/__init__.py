"""指标声明汇总。

按库类型分文件，新增一种库只加一个 specs 文件，不动注册表逻辑：
  - `common.py`     平台指标（up / scrape / 宿主机），与库类型无关
  - `canonical.py`  标准层 `dbm_<语义>`，跨库统一
  - `mysql.py`      MySQL 原生层 `dbm_mysql_*`（M1）
  - `postgresql.py` PostgreSQL 原生层 `dbm_pg_*`（M3）
  - `oceanbase.py`  OceanBase 原生层 `dbm_ob_*`（M4）
  - `oracle.py`     Oracle 原生层 `dbm_ora_*`（M5）
"""
from services.metrics.specs.canonical import CANONICAL_METRICS
from services.metrics.specs.common import COMMON_METRICS
from services.metrics.specs.mysql import MYSQL_METRICS
from services.metrics.specs.oceanbase import OCEANBASE_METRICS
from services.metrics.specs.oracle import ORACLE_METRICS
from services.metrics.specs.postgresql import POSTGRESQL_METRICS

ALL_SPECS = (COMMON_METRICS + CANONICAL_METRICS + MYSQL_METRICS
             + POSTGRESQL_METRICS + OCEANBASE_METRICS + ORACLE_METRICS)

__all__ = [
    "ALL_SPECS",
    "COMMON_METRICS",
    "CANONICAL_METRICS",
    "MYSQL_METRICS",
    "OCEANBASE_METRICS",
    "ORACLE_METRICS",
    "POSTGRESQL_METRICS",
]
