"""PostgreSQL / Greenplum 知识库内置文档"""

PG_ARTICLES = [
    # ── 安装部署 ──────────────────────────────────────────────────────────────
    {
        "section_slug": "install",
        "title": "PostgreSQL 15 安装（Linux）",
        "summary": "通过官方 PGDG 仓库在 CentOS/RHEL/Ubuntu 上安装 PostgreSQL 15",
        "tags": "安装,Linux,pgdg",
        "content": """# PostgreSQL 15 安装（Linux）

## CentOS / RHEL

```bash
# 安装 PGDG 仓库
sudo dnf install -y https://download.postgresql.org/pub/repos/yum/reporpms/EL-8-x86_64/pgdg-redhat-repo-latest.noarch.rpm
sudo dnf -qy module disable postgresql

# 安装 PostgreSQL 15
sudo dnf install -y postgresql15-server postgresql15-contrib

# 初始化数据库
sudo /usr/pgsql-15/bin/postgresql-15-setup initdb

# 启动并设置开机自启
sudo systemctl enable --now postgresql-15
```

## Ubuntu / Debian

```bash
sudo apt install -y gnupg2 wget
wget --quiet -O - https://www.postgresql.org/media/keys/ACCC4CF8.asc | sudo apt-key add -
echo "deb http://apt.postgresql.org/pub/repos/apt $(lsb_release -cs)-pgdg main" | sudo tee /etc/apt/sources.list.d/pgdg.list
sudo apt update
sudo apt install -y postgresql-15
```

## 关键文件路径

| 文件 | 路径 |
|------|------|
| 配置文件 | `/etc/postgresql/15/main/postgresql.conf` |
| 访问控制 | `/etc/postgresql/15/main/pg_hba.conf` |
| 数据目录 | `/var/lib/postgresql/15/main` |
| 日志目录 | `/var/log/postgresql/` |

## 初始连接配置

```bash
# 切换到 postgres 用户
sudo -i -u postgres
psql

# 修改 postgres 密码
\\password postgres

# 退出
\\q
```

## 允许远程连接

```bash
# 1. 修改 postgresql.conf
listen_addresses = '*'

# 2. 修改 pg_hba.conf，添加：
host  all  all  0.0.0.0/0  scram-sha-256

# 3. 重启服务
sudo systemctl restart postgresql-15

# 4. 防火墙放行
sudo firewall-cmd --permanent --add-port=5432/tcp && sudo firewall-cmd --reload
```
""",
    },

    # ── 管理维护 ──────────────────────────────────────────────────────────────
    {
        "section_slug": "admin",
        "title": "PostgreSQL 用户与权限管理",
        "summary": "Role 管理、数据库授权、Schema 权限体系说明",
        "tags": "用户管理,role,GRANT,Schema",
        "content": """# PostgreSQL 用户与权限管理

## 创建角色（用户）

```sql
-- 创建登录用户
CREATE USER appuser WITH PASSWORD 'App@123456' LOGIN;

-- 创建只读角色
CREATE ROLE readonly NOLOGIN;

-- 创建超级用户（谨慎）
CREATE USER dba WITH SUPERUSER PASSWORD 'DBA@Pass';

-- 设置连接数限制
CREATE USER limited_user WITH PASSWORD 'xxx' CONNECTION LIMIT 10;
```

## 数据库级权限

```sql
-- 授予数据库连接权限
GRANT CONNECT ON DATABASE mydb TO appuser;

-- 授予 Schema 使用权限
GRANT USAGE ON SCHEMA public TO appuser;

-- 授予表权限
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO appuser;

-- 授予未来新表的权限（重要！）
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO appuser;

-- 只读角色配置
GRANT CONNECT ON DATABASE mydb TO readonly;
GRANT USAGE ON SCHEMA public TO readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO readonly;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO readonly;
```

## 查看权限

```sql
-- 查看用户列表
\\du

-- 查看表权限
\\dp tablename

-- 查看数据库权限
\\l

-- 详细权限查询
SELECT grantee, table_schema, table_name, privilege_type
FROM information_schema.role_table_grants
WHERE grantee = 'appuser';
```

## 撤销权限

```sql
REVOKE INSERT, UPDATE ON ALL TABLES IN SCHEMA public FROM appuser;
REVOKE ALL ON DATABASE mydb FROM olduser;
DROP USER olduser;
```
""",
    },
    {
        "section_slug": "admin",
        "title": "PostgreSQL 备份与恢复",
        "summary": "pg_dump / pg_dumpall 逻辑备份，pg_basebackup 物理备份，PITR 时间点恢复",
        "tags": "备份,恢复,pg_dump,PITR",
        "content": """# PostgreSQL 备份与恢复

## pg_dump 逻辑备份

```bash
# 备份单库（plain SQL）
pg_dump -U postgres -h localhost mydb > mydb_$(date +%Y%m%d).sql

# 压缩备份（自定义格式，支持并行恢复）
pg_dump -U postgres -Fc mydb > mydb_$(date +%Y%m%d).dump

# 备份所有库
pg_dumpall -U postgres > all_db_$(date +%Y%m%d).sql

# 只备份 schema（不含数据）
pg_dump -U postgres --schema-only mydb > schema.sql

# 备份指定表
pg_dump -U postgres -t users -t orders mydb > tables.sql
```

## 恢复

```bash
# 从 SQL 文件恢复
psql -U postgres mydb < backup.sql

# 从自定义格式恢复
pg_restore -U postgres -d mydb -j 4 mydb.dump   # -j 4 并行4个进程

# 恢复前先创建数据库
createdb -U postgres mydb_restore
pg_restore -U postgres -d mydb_restore mydb.dump
```

## pg_basebackup 物理备份

```bash
# 基础备份
pg_basebackup -U repl -h localhost -p 5432 \\
  -D /backup/base \\
  --format=tar --gzip \\
  --checkpoint=fast \\
  --wal-method=stream \\
  --progress

# 恢复：解压到数据目录后创建 recovery.conf
```

## 定时备份脚本

```bash
#!/bin/bash
BACKUP_DIR="/data/pg_backup"
DATE=$(date +%Y%m%d_%H%M%S)
mkdir -p $BACKUP_DIR

pg_dumpall -U postgres | gzip > $BACKUP_DIR/full_$DATE.sql.gz
find $BACKUP_DIR -name "*.sql.gz" -mtime +7 -delete
echo "[$DATE] PG 备份完成" >> /var/log/pg_backup.log
```
""",
    },

    # ── 常用 SQL ──────────────────────────────────────────────────────────────
    {
        "section_slug": "sql",
        "title": "PostgreSQL 常用运维 SQL",
        "summary": "连接数、锁等待、表膨胀、索引、vacuum 等高频运维 SQL",
        "tags": "运维SQL,pg_stat,vacuum,bloat",
        "content": """# PostgreSQL 常用运维 SQL

## 实例基本信息

```sql
-- 版本
SELECT version();

-- 运行时长
SELECT pg_postmaster_start_time(), NOW() - pg_postmaster_start_time() AS uptime;

-- 当前连接数
SELECT COUNT(*) FROM pg_stat_activity WHERE state != 'idle';

-- 连接数按状态汇总
SELECT state, COUNT(*) FROM pg_stat_activity GROUP BY state ORDER BY 2 DESC;

-- 最大连接数
SHOW max_connections;
```

## 锁与等待

```sql
-- 查看锁等待（阻塞链）
SELECT
  blocked.pid AS blocked_pid,
  blocked.query AS blocked_query,
  blocking.pid AS blocking_pid,
  blocking.query AS blocking_query,
  blocking.state AS blocking_state
FROM pg_stat_activity blocked
JOIN pg_stat_activity blocking
  ON blocking.pid = ANY(pg_blocking_pids(blocked.pid))
WHERE blocked.cardinality(pg_blocking_pids(blocked.pid)) > 0;

-- 查看所有锁
SELECT pid, relname, mode, granted
FROM pg_locks l
JOIN pg_class c ON c.oid = l.relation
WHERE NOT granted;

-- 终止问题进程
SELECT pg_terminate_backend(pid)
FROM pg_stat_activity
WHERE pid <> pg_backend_pid()
  AND state = 'idle in transaction'
  AND query_start < NOW() - INTERVAL '30 minutes';
```

## 表与索引健康

```sql
-- 库内各表大小
SELECT
  relname AS table_name,
  pg_size_pretty(pg_total_relation_size(oid)) AS total_size,
  pg_size_pretty(pg_relation_size(oid)) AS table_size,
  pg_size_pretty(pg_indexes_size(oid)) AS index_size
FROM pg_class
WHERE relkind = 'r' AND relnamespace = 'public'::regnamespace
ORDER BY pg_total_relation_size(oid) DESC;

-- 未使用的索引
SELECT schemaname, tablename, indexname, idx_scan AS scans
FROM pg_stat_user_indexes
WHERE idx_scan = 0
ORDER BY pg_relation_size(indexrelid) DESC;

-- 索引命中率（应 > 99%）
SELECT
  ROUND(idx_blks_hit::numeric / (idx_blks_hit + idx_blks_read + 1) * 100, 2) AS idx_hit_rate
FROM pg_statio_user_tables
WHERE idx_blks_read + idx_blks_hit > 0;
```

## Vacuum & Autovacuum

```sql
-- 查看需要 vacuum 的表（dead tuples 多）
SELECT schemaname, relname, n_dead_tup, n_live_tup,
  ROUND(n_dead_tup * 100.0 / (n_live_tup + n_dead_tup + 1), 1) AS dead_pct,
  last_autovacuum, last_autoanalyze
FROM pg_stat_user_tables
WHERE n_dead_tup > 1000
ORDER BY dead_pct DESC;

-- 手动执行 vacuum
VACUUM ANALYZE orders;
VACUUM FULL orders;   -- 会锁表，谨慎在生产环境使用

-- 查看 autovacuum 进程
SELECT pid, query FROM pg_stat_activity WHERE query LIKE 'autovacuum%';
```
""",
    },

    # ── 监控巡查 ──────────────────────────────────────────────────────────────
    {
        "section_slug": "monitor",
        "title": "PostgreSQL 日常巡检手册",
        "summary": "生产 PG 实例每日/每周巡检项目与自动化脚本",
        "tags": "巡检,监控,pg_stat,自动化",
        "content": """# PostgreSQL 日常巡检手册

## 每日巡检

### 1. 服务可用性

```bash
pg_isready -U postgres -h localhost -p 5432
# 输出 "localhost:5432 - accepting connections" 表示正常
```

### 2. 连接数检查

```sql
SELECT
  (SELECT COUNT(*) FROM pg_stat_activity) AS total_conn,
  (SELECT setting::int FROM pg_settings WHERE name='max_connections') AS max_conn,
  ROUND(
    (SELECT COUNT(*) FROM pg_stat_activity)::numeric /
    (SELECT setting::int FROM pg_settings WHERE name='max_connections') * 100
  , 1) AS "使用率(%)"
;
-- 警戒：使用率 > 80%
```

### 3. 长事务检查

```sql
SELECT pid, usename, application_name,
  NOW() - xact_start AS duration,
  state, query
FROM pg_stat_activity
WHERE xact_start IS NOT NULL
  AND NOW() - xact_start > INTERVAL '5 minutes'
ORDER BY duration DESC;
-- 超过5分钟的事务需关注
```

### 4. 慢查询检查（需开启 pg_stat_statements）

```sql
SELECT query, calls, total_exec_time/1000 AS total_sec,
  mean_exec_time/1000 AS mean_sec, rows
FROM pg_stat_statements
ORDER BY mean_exec_time DESC
LIMIT 10;
```

### 5. 复制延迟（流复制架构）

```sql
-- 在主库执行
SELECT
  client_addr,
  state,
  sent_lsn,
  write_lsn,
  flush_lsn,
  replay_lsn,
  (sent_lsn - replay_lsn)::bigint AS replication_lag_bytes
FROM pg_stat_replication;
-- lag_bytes > 100MB 需关注
```

## 每周巡检

### 表膨胀检查

```sql
SELECT
  schemaname, relname,
  n_dead_tup,
  n_live_tup,
  ROUND(n_dead_tup * 100.0 / NULLIF(n_live_tup + n_dead_tup, 0), 1) AS dead_pct,
  last_autovacuum
FROM pg_stat_user_tables
WHERE n_dead_tup > 10000
ORDER BY dead_pct DESC;
-- dead_pct > 20% 建议手动 VACUUM
```

### 事务 ID 膨胀检查（重要！）

```sql
SELECT datname,
  age(datfrozenxid) AS xid_age,
  current_setting('autovacuum_freeze_max_age') AS freeze_limit
FROM pg_database
ORDER BY age(datfrozenxid) DESC;
-- xid_age 接近 freeze_limit（默认2亿）时必须立刻处理，否则数据库进入只读模式
```

## 告警阈值参考

| 指标 | 警告 | 严重 |
|------|------|------|
| 连接数使用率 | > 75% | > 90% |
| 长事务时长 | > 5min | > 30min |
| dead tuples 占比 | > 20% | > 40% |
| 复制延迟 | > 10MB | > 100MB |
| XID 年龄 | > 1.5亿 | > 1.8亿 |
| 磁盘使用率 | > 75% | > 90% |
""",
    },
]


# ── Greenplum 扩展文档 ────────────────────────────────────────────────────────
GREENPLUM_ARTICLES = [
    {
        "section_slug": "install",
        "title": "Greenplum 集群部署概述",
        "summary": "Greenplum MPP 架构说明及单节点测试环境快速部署",
        "tags": "安装,Greenplum,MPP,集群",
        "content": """# Greenplum 集群部署概述

## 架构说明

Greenplum 是基于 PostgreSQL 的 MPP（大规模并行处理）数据仓库，由一个 Master 节点和多个 Segment 节点组成。

```
Client → Master (主节点) → Segment 1
                         → Segment 2
                         → ...
                         → Segment N
```

## 单节点测试环境（Docker）

```bash
docker run -d \\
  --name greenplum \\
  -p 5432:5432 \\
  -e PGPASSWORD=Admin@123 \\
  gpdb/gpdb-ppc64le:latest

# 或使用社区版
docker pull greenplum/gpdb-dev:ubuntu18.04
```

## 关键配置

```sql
-- 查看 Segment 信息
SELECT * FROM gp_segment_configuration;

-- 查看分布策略
SELECT attrnums FROM gp_distribution_policy WHERE localoid = 'tablename'::regclass;
```

## 分布键选择原则

1. 选择查询 JOIN 最常用的列
2. 高基数列（唯一值多）
3. 避免数据倾斜
4. 不建议使用随机分布（DISTRIBUTED RANDOMLY）用于大表

## 建表示例

```sql
-- 指定分布键
CREATE TABLE orders (
  id BIGINT,
  user_id INT,
  amount DECIMAL(18,2),
  created_at TIMESTAMP
) DISTRIBUTED BY (user_id);

-- 列存表（OLAP 场景推荐）
CREATE TABLE orders_col
  USING ao_column
  WITH (compresstype=zstd, compresslevel=1)
DISTRIBUTED BY (user_id)
AS SELECT * FROM orders;
```
""",
    },
    {
        "section_slug": "sql",
        "title": "Greenplum 常用 SQL",
        "summary": "Greenplum MPP 特有的分析函数、分区、分布键查询",
        "tags": "运维SQL,MPP,分区,窗口函数",
        "content": """# Greenplum 常用 SQL

## 数据分布检查

```sql
-- 检查各 segment 数据量是否均衡（数据倾斜）
SELECT gp_segment_id, COUNT(*) AS row_count
FROM your_table
GROUP BY gp_segment_id
ORDER BY row_count DESC;

-- 理想状态：各 segment 行数接近均匀
```

## 分析常用函数

```sql
-- 窗口函数示例
SELECT user_id, amount,
  SUM(amount) OVER (PARTITION BY user_id ORDER BY created_at) AS running_total,
  RANK() OVER (PARTITION BY region ORDER BY sales DESC) AS rank
FROM orders;

-- 利用 gpfdist 并行加载数据（外部表）
CREATE EXTERNAL TABLE ext_orders (LIKE orders)
LOCATION ('gpfdist://host1:8080/orders*.csv', 'gpfdist://host2:8080/orders*.csv')
FORMAT 'CSV' (HEADER);

-- 加载到内部表
INSERT INTO orders SELECT * FROM ext_orders;
```

## 性能优化

```sql
-- 查看执行计划（EXPLAIN ANALYZE 比 MySQL 更丰富）
EXPLAIN ANALYZE SELECT COUNT(*) FROM orders WHERE created_at >= '2024-01-01';

-- 查看资源组使用情况
SELECT * FROM gp_toolkit.gp_resgroup_status;

-- 强制分析统计信息
ANALYZE orders;

-- 查看表存储类型
SELECT relname, relstorage FROM pg_class
WHERE relname = 'orders';
-- h=heap, a=appendonly, c=ao_column
```
""",
    },
]
