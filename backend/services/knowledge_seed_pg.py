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
    # ── 高可用架构 ──────────────────────────────────────────────────────────────
    {
        "section_slug": "admin",
        "title": "PostgreSQL 高可用架构详解",
        "summary": "Patroni + etcd、repmgr、Pgpool-II 三种主流高可用方案对比与部署",
        "tags": "高可用,HA,Patroni,repmgr,Pgpool-II,etcd",
        "content": """# PostgreSQL 高可用架构详解

## 架构方案对比

| 方案 | 原理 | 自动故障转移 | 读写分离 | 适用场景 |
|------|------|:---:|:---:|------|
| **Patroni + etcd** | 基于 DCS 的 HA agent | ✅ | ✅ (通过 PgBouncer) | 生产级首选 |
| **repmgr** | 流复制管理工具 | ✅ | ✅ | 中小规模 |
| **Pgpool-II** | 连接池 + 复制管理 | ✅ | ✅ (内置) | 连接密集型 |
| **原生流复制** | PostgreSQL 内置 | ❌ 需手动 | ✅ | 开发/测试 |

---

## 方案一：Patroni + etcd（推荐）

### 架构

```
┌─────────┐    ┌─────────┐    ┌─────────┐
│  etcd-1 │◄──►│  etcd-2 │◄──►│  etcd-3 │   ← 分布式配置存储
└────▲────┘    └────▲────┘    └────▲────┘
     │               │               │
┌────┴────┐    ┌────┴────┐    ┌────┴────┐
│ Patroni │    │ Patroni │    │ Patroni │
│  PG 主  │───►│  PG 从  │───►│  PG 从  │   ← 流复制级联
└────┬────┘    └────┬────┘    └────┬────┘
     │               │               │
┌────┴────┐    ┌────┴────┐    ┌────┴────┐
│PgBouncer│    │PgBouncer│    │PgBouncer│   ← 连接池（可选）
└────┬────┘    └────┬────┘    └────┬────┘
     │               │               │
  客户端          客户端          客户端
```

### 安装 Patroni

```bash
# 所有节点执行
sudo pip3 install patroni[etcd]

# 或使用包管理器
sudo dnf install -y patroni etcd

# etcd 集群配置（/etc/etcd/etcd.conf）
ETCD_NAME=node1
ETCD_INITIAL_ADVERTISE_PEER_URLS=http://10.0.0.1:2380
ETCD_LISTEN_PEER_URLS=http://0.0.0.0:2380
ETCD_LISTEN_CLIENT_URLS=http://0.0.0.0:2379
ETCD_ADVERTISE_CLIENT_URLS=http://10.0.0.1:2379
ETCD_INITIAL_CLUSTER=node1=http://10.0.0.1:2380,node2=http://10.0.0.2:2380,node3=http://10.0.0.3:2380
ETCD_INITIAL_CLUSTER_TOKEN=pg-ha
ETCD_INITIAL_CLUSTER_STATE=new
```

### Patroni 配置

```yaml
# /etc/patroni/patroni.yml（node1）
scope: pg-cluster
namespace: /service/

restapi:
  listen: 0.0.0.0:8008
  connect_address: 10.0.0.1:8008

etcd:
  hosts: 10.0.0.1:2379,10.0.0.2:2379,10.0.0.3:2379

postgresql:
  listen: 0.0.0.0:5432
  connect_address: 10.0.0.1:5432
  data_dir: /var/lib/pgsql/15/data
  bin_dir: /usr/pgsql-15/bin

  authentication:
    replication:
      username: replicator
      password: Repl@Pass123
    superuser:
      username: postgres
      password: Pg@Pass123

  tags:
    nofailover: false
    noloadbalance: false
    clonefrom: false
    nosync: false

  parameters:
    wal_level: replica
    max_wal_senders: 10
    max_replication_slots: 10
    hot_standby: on
    synchronous_commit: on
    synchronous_standby_names: '*'

  recovery_conf:
    primary_conninfo: host=10.0.0.1 port=5432 user=replicator password=Repl@Pass123
    primary_slot_name: patroni_slot

bootstrap:
  dcs:
    ttl: 30
    loop_wait: 10
    retry_timeout: 10
    maximum_lag_on_failover: 1048576
    postgresql:
      parameters:
        wal_level: replica
        hot_standby: on
      use_pg_rewind: true

  initdb:
    - encoding: UTF8
    - data-checksums

  users:
    admin:
      password: Admin@123456
      options:
        - createrole
        - createdb
```

### 启动与管理

```bash
# 启动所有节点
sudo systemctl enable --now patroni

# 查看集群状态
patronictl -c /etc/patroni/patroni.yml list

# 手动切换主节点
patronictl -c /etc/patroni/patroni.yml switchover pg-cluster

# 重新初始化某个节点
patronictl -c /etc/patroni/patroni.yml reinit pg-cluster node2

# 查看集群配置
patronictl -c /etc/patroni/patroni.yml show-config pg-cluster
```

---

## 方案二：repmgr

### 安装

```bash
# CentOS/RHEL
sudo dnf install -y repmgr15

# Ubuntu
sudo apt install -y repmgr
```

### 注册主节点

```bash
# 在主节点执行
sudo -u postgres repmgr master register \
  -h 10.0.0.1 -p 5432 -d postgres -U repmgr \
  -f /etc/repmgr.conf
```

### 克隆从节点

```bash
# 在从节点执行（dry-run 先测试）
sudo -u postgres repmgr -h 10.0.0.1 -U repmgr -d postgres \
  -f /etc/repmgr.conf standby clone --dry-run

sudo -u postgres repmgr -h 10.0.0.1 -U repmgr -d postgres \
  -f /etc/repmgr.conf standby clone

# 启动从节点并注册
sudo systemctl start postgresql-15
sudo -u postgres repmgr standby register \
  -h 10.0.0.2 -p 5432 -f /etc/repmgr.conf
```

### 自动故障转移

```bash
# 使用 repmgrd 守护进程
sudo -u postgres repmgr daemon start \
  -f /etc/repmgr.conf

# 查看集群状态
repmgr cluster show
```

### repmgr.conf 关键配置

```ini
node_id=1
node_name=node1
conninfo='host=10.0.0.1 port=5432 user=repmgr dbname=repmgr connect_timeout=5'
data_dir=/var/lib/pgsql/15/data

# 故障转移配置
failover=automatic
promote_command='repmgr standby promote -f /etc/repmgr.conf'
follow_command='repmgr standby follow -f /etc/repmgr.conf --upstream-node-id=%n'
reconnect_attempts=6
reconnect_interval=10
```

---

## PgBouncer 连接池配置

```ini
# /etc/pgbouncer/pgbouncer.ini
[databases]
mydb = host=10.0.0.1 port=5432 dbname=mydb

[pgbouncer]
listen_addr = 0.0.0.0
listen_port = 6432
pool_mode = transaction
max_client_conn = 1000
default_pool_size = 20
reserve_pool_size = 5
reserve_pool_timeout = 3
server_idle_timeout = 600
server_lifetime = 3600
auth_type = md5
auth_file = /etc/pgbouncer/userlist.txt
```

```bash
# 管理命令
psql -h 127.0.0.1 -p 6432 -U pgbouncer pgbouncer
SHOW POOLS;     -- 查看连接池状态
SHOW DATABASES; -- 查看数据库列表
SHOW STATS;     -- 查看统计信息
RELOAD;         -- 重新加载配置
PAUSE mydb;     -- 暂停数据库连接
RESUME mydb;    -- 恢复数据库连接
```
""",
    },
    # ── 流复制 ──────────────────────────────────────────────────────────────
    {
        "section_slug": "admin",
        "title": "PostgreSQL 流复制与逻辑复制",
        "summary": "物理流复制、逻辑复制、级联复制、同步/异步模式详解与配置",
        "tags": "复制,流复制,逻辑复制,replication,standby,WAL",
        "content": """# PostgreSQL 流复制与逻辑复制

## 一、物理流复制（Streaming Replication）

### 原理

主库持续将 WAL 日志流发送给从库，从库重放 WAL 实现数据同步。整个集群的数据完全一致（块级别）。

```
Primary ──WAL Stream──► Standby 1
        ──WAL Stream──► Standby 2
```

### 配置主库

```bash
# postgresql.conf
wal_level = replica
max_wal_senders = 10
max_replication_slots = 10
wal_keep_size = 1GB
hot_standby = on
synchronous_commit = on
synchronous_standby_names = 'standby1'  # 同步复制指定节点

# pg_hba.conf — 添加复制权限
host  replication  repl_user  10.0.0.0/24  scram-sha-256
local replication  repl_user                     trust
```

```sql
-- 创建复制用户
CREATE USER repl_user WITH REPLICATION ENCRYPTED PASSWORD 'Repl@Pass123';

-- 创建复制槽（防止 WAL 被提前清理导致从库断开）
SELECT pg_create_physical_replication_slot('standby1_slot');
```

### 使用 pg_basebackup 创建从库

```bash
# 在从库机器执行
sudo -u postgres pg_basebackup \
  -h 10.0.0.1 -p 5432 -U repl_user \
  -D /var/lib/pgsql/15/data \
  -Fp -Xs -P -R

# -R 自动创建 standby.signal 和 postgresql.auto.conf
# 启动从库
sudo systemctl start postgresql-15
```

### standby.signal（PG12+）

```bash
# 从库数据目录下自动创建
/var/lib/pgsql/15/data/standby.signal

# postgresql.auto.conf 中自动配置
primary_conninfo = 'host=10.0.0.1 port=5432 user=repl_user password=Repl@Pass123'
primary_slot_name = 'standby1_slot'
```

### 同步 vs 异步

| 模式 | 配置 | 延迟 | 安全性 | 适用场景 |
|------|------|:---:|:---:|------|
| 同步 | `synchronous_commit = on` + `synchronous_standby_names` | 极低 | 高 | 金融/交易 |
| 异步 | `synchronous_commit = off` | 低 | 中 | 一般业务 |
| 远程同步 | `synchronous_standby_names = 'FIRST 1 (standby1)'` | 中 | 高 | 跨机房容灾 |

```sql
-- 查看复制状态
SELECT
  pid,
  usename,
  application_name,
  client_addr,
  state,
  sync_state,
  sent_lsn,
  write_lsn,
  flush_lsn,
  replay_lsn,
  pg_wal_lsn_diff(sent_lsn, replay_lsn) AS lag_bytes
FROM pg_stat_replication;

-- sync_state:
--   sync = 同步从库（已确认写入）
--   async = 异步从库
--   potential = 候选同步从库
```

---

## 二、逻辑复制（Logical Replication）

### 适用场景

- 部分表同步（不需要全库复制）
- 跨版本复制（PG 10+ → PG 15+）
- 数据汇聚（多主 → 一从）

### 配置发布端（Publisher）

```sql
-- 创建复制用户
CREATE USER logical_repl WITH REPLICATION ENCRYPTED PASSWORD 'Logic@Pass123';

-- postgresql.conf
wal_level = logical
max_replication_slots = 10
max_wal_senders = 10
```

```sql
-- 创建发布
CREATE PUBLICATION my_publication FOR TABLE users, orders;

-- 发布所有表（慎用）
CREATE PUBLICATION all_tables FOR ALL TABLES;

-- 发布特定操作
CREATE PUBLICATION insert_only FOR TABLE orders WITH (publish = 'insert');

-- 查看已有发布
SELECT * FROM pg_publication;
SELECT * FROM pg_publication_tables;
```

### 配置订阅端（Subscriber）

```sql
-- 创建订阅
CREATE SUBSCRIPTION my_subscription
  CONNECTION 'host=10.0.0.1 port=5432 dbname=mydb user=logical_repl password=Logic@Pass123'
  PUBLICATION my_publication
  WITH (copy_data = true, create_slot = true);

-- 查看订阅状态
SELECT subname, subdbid, subactive, subenabled
FROM pg_subscription;

-- 刷新已有数据
ALTER SUBSCRIPTION my_subscription REFRESH PUBLICATION;

-- 停止/启用订阅
ALTER SUBSCRIPTION my_subscription DISABLE;
ALTER SUBSCRIPTION my_subscription ENABLE;

-- 删除订阅（同时删除复制槽）
DROP SUBSCRIPTION my_subscription;
```

### 逻辑复制与流复制对比

| 特性 | 物理流复制 | 逻辑复制 |
|------|:---:|:---:|
| 粒度 | 全实例（块级别） | 单表/部分表 |
| 跨版本 | 不支持 | 支持 |
| 跨大版本升级 | 不支持 | 可以辅助升级 |
| DDL 复制 | ✅ 全部 | ❌ 不复制 |
| 性能 | 高 | 略低 |
| 从库可写 | 仅读 | 可以写入（但发布表只读） |
| Trigger 执行 | 不执行 | 可配置 |

---

## 三、级联复制

```
Primary ──► Standby1 (级联中继) ──► Standby2
                                    ──► Standby3
```

### 配置

```sql
-- 在 Primary 上
SELECT pg_create_physical_replication_slot('cascade_slot');

-- Standby1 同时作为中继节点
-- postgresql.conf（Standby1）
hot_standby = on
max_wal_senders = 10
max_replication_slots = 10

-- 在 Standby2 的 postgresql.auto.conf 中
primary_conninfo = 'host=10.0.0.2 port=5432 user=repl_user password=xxx'  # 指向 Standby1
primary_slot_name = 'cascade_slot'
```

---

## 四、常用复制运维 SQL

```sql
-- 查看延迟（在主库执行）
SELECT
  client_addr,
  application_name,
  state,
  sync_state,
  pg_wal_lsn_diff(sent_lsn, replay_lsn) AS lag_bytes,
  pg_wal_lsn_diff(sent_lsn, replay_lsn) / 1024 / 1024 AS lag_mb
FROM pg_stat_replication;

-- 在从库执行，查看延迟时间
SELECT
  pg_is_in_recovery() AS is_standby,
  pg_last_wal_receive_lsn() AS received_lsn,
  pg_last_wal_replay_lsn() AS replay_lsn,
  pg_last_xact_replay_timestamp() AS last_replayed_tx,
  NOW() - pg_last_xact_replay_timestamp() AS replication_lag;

-- 查看复制槽
SELECT slot_name, slot_type, active, restart_lsn,
  pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn) AS lag_bytes
FROM pg_replication_slots;

-- 手动管理复制槽
SELECT pg_create_physical_replication_slot('new_slot');
SELECT pg_drop_replication_slot('old_slot');

-- 查看是否有未激活的复制槽（需清理，否则 WAL 堆积）
SELECT slot_name FROM pg_replication_slots WHERE active = false;
```
""",
    },
    # ── 常用插件 ──────────────────────────────────────────────────────────────
    {
        "section_slug": "admin",
        "title": "PostgreSQL 常用插件安装与配置",
        "summary": "pgvector、PostGIS、pg_stat_statements、pg_cron、TimescaleDB 等常用扩展安装与使用",
        "tags": "插件,extension,pgvector,PostGIS,pg_cron,TimescaleDB",
        "content": """# PostgreSQL 常用插件安装与配置

## 插件管理基础

```sql
-- 查看已安装扩展
SELECT name, default_version, installed_version, comment
FROM pg_available_extensions
WHERE installed_version IS NOT NULL;

-- 查看可安装扩展
SELECT name, default_version, comment
FROM pg_available_extensions
ORDER BY name;

-- 安装扩展
CREATE EXTENSION IF NOT EXISTS pgvector;

-- 卸载扩展
DROP EXTENSION IF EXISTS pgvector;
```

---

## 一、pgvector（向量搜索 / AI 应用）

### 安装

```bash
# CentOS / RHEL
sudo dnf install -y pgvector_15

# Ubuntu / Debian（PGDG 已包含）
sudo apt install -y postgresql-15-pgvector

# 从源码编译
git clone --branch v0.6.0 https://github.com/pgvector/pgvector.git
cd pgvector
make
sudo make install
```

### 使用

```sql
-- 启用扩展
CREATE EXTENSION IF NOT EXISTS vector;

-- 创建向量表（文档检索场景）
CREATE TABLE documents (
  id SERIAL PRIMARY KEY,
  content TEXT,
  embedding vector(1536),  -- OpenAI ada-002 维度
  metadata JSONB,
  created_at TIMESTAMP DEFAULT NOW()
);

-- 创建 HNSW 索引（推荐，速度快）
CREATE INDEX ON documents USING hnsw (embedding vector_cosine_ops);

-- 或 IVFFlat 索引（适合大数据量）
CREATE INDEX ON documents USING ivfflat (embedding vector_cosine_ops) WITH (lists = 100);

-- 插入数据
INSERT INTO documents (content, embedding) VALUES
  ('PostgreSQL 是最先进的开源关系型数据库', '[0.1, 0.2, 0.3, ...]'),
  ('MySQL 是最流行的开源数据库', '[0.4, 0.5, 0.6, ...]');

-- 向量相似度搜索（余弦距离）
SELECT id, content, 1 - (embedding <=> '[0.15, 0.25, 0.35, ...]') AS similarity
FROM documents
ORDER BY embedding <=> '[0.15, 0.25, 0.35, ...]'
LIMIT 5;

-- 运算符说明：
-- <=>  余弦距离（推荐文本搜索）
-- <->  欧氏距离
-- <#>  内积（负值）
```

### 应用场景

| 场景 | 嵌入模型 | 维度 | 推荐索引 |
|------|----------|:---:|----------|
| 文档检索 | text-embedding-ada-002 | 1536 | HNSW |
| 图像搜索 | CLIP ViT-L/14 | 768 | HNSW |
| 推荐系统 | 自训练 | 128~512 | IVFFlat |
| 语义搜索 | BGE-large-zh | 1024 | HNSW |

---

## 二、PostGIS（地理空间）

### 安装

```bash
# CentOS / RHEL
sudo dnf install -y postgis31_15 postgis31_15-client

# Ubuntu
sudo apt install -y postgresql-15-postgis-3

# 启用扩展
```

```sql
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS postgis_topology;  -- 可选

-- 验证安装
SELECT PostGIS_Version();
SELECT PostGIS_Full_Version();
```

### 使用

```sql
-- 创建空间表
CREATE TABLE locations (
  id SERIAL PRIMARY KEY,
  name VARCHAR(100),
  geom GEOMETRY(Point, 4326),  -- WGS84 坐标系
  created_at TIMESTAMP DEFAULT NOW()
);

-- 插入空间数据（经度, 纬度）
INSERT INTO locations (name, geom) VALUES
  ('天安门', ST_SetSRID(ST_MakePoint(116.3974, 39.9087), 4326)),
  ('故宫', ST_SetSRID(ST_MakePoint(116.3972, 39.9169), 4326));

-- 创建空间索引（必须！）
CREATE INDEX idx_locations_geom ON locations USING GIST (geom);

-- 距离查询：查找 5km 范围内的地点
SELECT name, geom,
  ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(116.40, 39.91), 4326)::geography) AS distance_m
FROM locations
WHERE ST_DWithin(
  geom::geography,
  ST_SetSRID(ST_MakePoint(116.40, 39.91), 4326)::geography,
  5000  -- 5km
);

-- 最近邻查询
SELECT name,
  ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(116.40, 39.91), 4326)::geography) AS distance_m
FROM locations
ORDER BY geom <-> ST_SetSRID(ST_MakePoint(116.40, 39.91), 4326)
LIMIT 10;

-- GeoJSON 输出
SELECT name, ST_AsGeoJSON(geom) AS geojson FROM locations;
```

---

## 三、pg_stat_statements（查询统计）

### 安装

```sql
-- postgresql.conf
shared_preload_libraries = 'pg_stat_statements'
pg_stat_statements.max = 10000
pg_stat_statements.track = all

-- 重启 PG 后启用
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
```

### 使用

```sql
-- Top 10 最慢查询
SELECT query, calls,
  total_exec_time / 1000 AS total_sec,
  mean_exec_time / 1000 AS mean_sec,
  rows,
  shared_blks_hit,
  shared_blks_read
FROM pg_stat_statements
ORDER BY mean_exec_time DESC
LIMIT 10;

-- Top 10 最频繁查询
SELECT query, calls, mean_exec_time / 1000 AS mean_sec
FROM pg_stat_statements
ORDER BY calls DESC
LIMIT 10;

-- 重置统计
SELECT pg_stat_statements_reset();
```

---

## 四、pg_cron（定时任务）

### 安装

```bash
# CentOS
sudo dnf install -y pg_cron_15

# 修改 postgresql.conf
shared_preload_libraries = 'pg_cron'
cron.database_name = 'mydb'  # 指定定时任务所在库
```

```sql
CREATE EXTENSION IF NOT EXISTS pg_cron;
```

### 使用

```sql
-- 每天凌晨 2 点执行 vacuum
SELECT cron.schedule(
  'daily-vacuum',
  '0 2 * * *',
  'VACUUM ANALYZE'
);

-- 每 5 分钟刷新物化视图
SELECT cron.schedule(
  'refresh-mv',
  '*/5 * * * *',
  'REFRESH MATERIALIZED VIEW CONCURRENTLY mv_order_stats'
);

-- 查看定时任务
SELECT jobid, schedule, command, nodename, nodeport, database, username,
  active, next_run
FROM cron.job;

-- 删除定时任务
SELECT cron.unschedule(jobid);

-- 运行日志
SELECT * FROM cron.job_run_details ORDER BY start_time DESC LIMIT 20;
```

---

## 五、TimescaleDB（时序数据）

### 安装

```bash
# CentOS
sudo dnf install -y timescaledb-2-postgresql-15

# 配置
shared_preload_libraries = 'timescaledb'
```

```sql
CREATE EXTENSION IF NOT EXISTS timescaledb;
```

### 使用

```sql
-- 创建普通表
CREATE TABLE sensor_data (
  time TIMESTAMPTZ NOT NULL,
  sensor_id INT,
  temperature DOUBLE PRECISION,
  humidity DOUBLE PRECISION
);

-- 转为超表（自动按时间分区）
SELECT create_hypertable('sensor_data', 'time');

-- 插入数据（语法与普通表完全一致）
INSERT INTO sensor_data VALUES
  (NOW(), 1, 23.5, 65.2),
  (NOW() - INTERVAL '1 hour', 2, 24.1, 63.8);

-- 时间范围查询（自动优化分区裁剪）
SELECT time_bucket('1 hour', time) AS hour,
  sensor_id,
  AVG(temperature) AS avg_temp,
  MAX(humidity) AS max_humidity
FROM sensor_data
WHERE time > NOW() - INTERVAL '7 days'
GROUP BY hour, sensor_id
ORDER BY hour;

-- 数据保留策略（自动清理旧数据）
SELECT add_retention_policy('sensor_data', INTERVAL '30 days');

-- 压缩旧数据
ALTER TABLE sensor_data SET (
  timescaledb.compress,
  timescaledb.compress_segmentby = 'sensor_id'
);
SELECT add_compression_policy('sensor_data', INTERVAL '7 days');
```

---

## 六、其他实用扩展

### pg_trgm（模糊搜索）

```sql
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- 创建 GIN 索引支持 LIKE 模糊查询
CREATE INDEX idx_users_name_trgm ON users USING GIN (name gin_trgm_ops);

-- 模糊查询
SELECT * FROM users WHERE name LIKE '%张%';
SELECT * FROM users WHERE name % '张三';  -- 相似度匹配
SELECT * FROM users, similarity(name, '张三') AS sml
  WHERE name % '张三' ORDER BY sml DESC;
```

### uuid-ossp（UUID 生成）

```sql
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

SELECT uuid_generate_v4();  -- 随机 UUID
SELECT uuid_generate_v1();  -- 基于 MAC + 时间

-- 建表时使用
CREATE TABLE users (
  id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  name VARCHAR(50)
);
```

### pg_partman（分区管理）

```sql
CREATE EXTENSION IF NOT EXISTS pg_partman;

-- 创建按月自动分区表
SELECT create_parent(
  p_parent_table := 'orders',
  p_control := 'created_at',
  p_type := 'range',
  p_interval := '1 month',
  p_premake := 6  -- 预创建未来6个月分区
);
```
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
