"""MySQL 知识库内置文档（覆盖 MySQL 5.7 / 8.0 / 9.0，含组复制、NDB Cluster）"""

MYSQL_ARTICLES = [
    # ── 安装部署 ──────────────────────────────────────────────────────────────
    {
        "section_slug": "install",
        "title": "MySQL 5.7 安装（Linux / CentOS 7）",
        "summary": "在 CentOS 7 上通过官方 Yum 仓库安装 MySQL 5.7，含 5.7→8.0 升级路径",
        "tags": "MySQL5.7,安装,Linux,CentOS",
        "content": """# MySQL 5.7 安装（Linux / CentOS 7）

> MySQL 5.7 于 2023年10月 停止支持（EOL），新项目建议使用 MySQL 8.0+。此文档保留用于维护现有 5.7 环境。

## 1. 移除旧版 MariaDB

```bash
yum remove -y mariadb-libs
rm -rf /var/lib/mysql/*
```

## 2. 添加 MySQL 5.7 Yum 仓库

```bash
yum install -y https://dev.mysql.com/get/mysql57-community-release-el7-11.noarch.rpm
yum repolist enabled | grep mysql
```

## 3. 安装 MySQL 5.7 Server

```bash
yum install -y mysql-community-server
```

## 4. 启动服务

```bash
systemctl start mysqld
systemctl enable mysqld
systemctl status mysqld
```

## 5. 获取临时密码

```bash
grep 'temporary password' /var/log/mysqld.log
```

## 6. 安全初始化

```bash
mysql_secure_installation
```

## 7. 常用 my.cnf 配置（5.7 优化）

```ini
[mysqld]
server-id = 1
port = 3306
datadir = /var/lib/mysql
socket = /var/lib/mysql/mysql.sock

# 字符集
character-set-server = utf8mb4
collation-server = utf8mb4_unicode_ci

# InnoDB（5.7 默认 page_size=16KB）
innodb_buffer_pool_size = 2G
innodb_log_file_size = 256M
innodb_flush_log_at_trx_commit = 1
innodb_flush_method = O_DIRECT

# 临时表 & 排序
tmp_table_size = 256M
max_heap_table_size = 256M
sort_buffer_size = 4M
join_buffer_size = 4M

# 连接
max_connections = 500
wait_timeout = 600
interactive_timeout = 600

# 慢查询日志
slow_query_log = ON
slow_query_log_file = /var/log/mysql/slow.log
long_query_time = 1

# binlog（5.7 支持 GTID）
log_bin = /var/log/mysql/mysql-bin
binlog_format = ROW
expire_logs_days = 7
gtid_mode = ON
enforce_gtid_consistency = ON
```

## 8. MySQL 5.7 与 8.0 主要区别

| 特性 | MySQL 5.7 | MySQL 8.0 |
|------|-----------|-----------|
| 默认字符集 | latin1 | utf8mb4 |
| JSON 支持 | 基本支持（5.7.8+） | 原生 JSON 函数增强 |
| 窗口函数 | ❌ | ✅ |
| CTEs（WITH） | ❌ | ✅ |
| 角色管理 | ❌ | ✅ |
| 认证插件 | mysql_native_password | caching_sha2_password |
| 数据字典 | MyISAM | InnoDB（原生） |
| 索引跳跃扫描 | 受限 | 完全支持 |
| Instant ADD COLUMN | ❌ | ✅ |

## 9. 5.7 → 8.0 升级路径

```bash
# 1. 升级前检查所有表兼容
mysql_upgrade -u root -p

# 2. 确认所有插件兼容 8.0
mysql -u root -p -e "SELECT PLUGIN_NAME, PLUGIN_STATUS FROM INFORMATION_SCHEMA.PLUGINS WHERE PLUGIN_STATUS='ACTIVE';"

# 3. 备份数据
mysqldump -u root -p --all-databases > /backup/mysql57_full.sql

# 4. 卸载 5.7，安装 8.0，然后恢复数据
mysql -u root -p < /backup/mysql57_full.sql
```
""",
    },
    {
        "section_slug": "install",
        "title": "MySQL 8.0 安装（Linux / CentOS）",
        "summary": "通过官方 Yum 仓库在 CentOS/RHEL 上安装 MySQL 8.0",
        "tags": "MySQL8.0,安装,Linux,CentOS,yum",
        "content": """# MySQL 8.0 安装（Linux / CentOS）

## 1. 添加 MySQL Yum 仓库

```bash
wget https://dev.mysql.com/get/mysql80-community-release-el7-11.noarch.rpm
sudo rpm -ivh mysql80-community-release-el7-11.noarch.rpm
yum repolist enabled | grep mysql
```

## 2. 安装 MySQL Server

```bash
sudo yum install -y mysql-community-server
```

## 3. 启动服务

```bash
sudo systemctl start mysqld
sudo systemctl enable mysqld
sudo systemctl status mysqld
```

## 4. 获取临时密码并修改

```bash
sudo grep 'temporary password' /var/log/mysqld.log
mysql -u root -p
```

```sql
ALTER USER 'root'@'localhost' IDENTIFIED BY 'YourStrongPass@2024!';
FLUSH PRIVILEGES;
```

## 5. 安全加固

```bash
sudo mysql_secure_installation
```

## 6. 防火墙放行（可选）

```bash
sudo firewall-cmd --permanent --add-port=3306/tcp
sudo firewall-cmd --reload
```

## 7. 关键配置文件路径

| 文件 | 路径 |
|------|------|
| 配置文件 | `/etc/my.cnf` |
| 数据目录 | `/var/lib/mysql` |
| 错误日志 | `/var/log/mysqld.log` |
| Socket | `/var/lib/mysql/mysql.sock` |

## 8. 常用 my.cnf 配置示例

```ini
[mysqld]
# 基础设置
server-id = 1
port = 3306
datadir = /var/lib/mysql
socket = /var/lib/mysql/mysql.sock

# 字符集
character-set-server = utf8mb4
collation-server = utf8mb4_unicode_ci

# InnoDB
innodb_buffer_pool_size = 2G
innodb_log_file_size = 512M
innodb_flush_log_at_trx_commit = 1
innodb_flush_method = O_DIRECT

# 连接
max_connections = 500
wait_timeout = 600
interactive_timeout = 600

# 慢查询
slow_query_log = ON
slow_query_log_file = /var/log/mysql/slow.log
long_query_time = 1

# 二进制日志
log_bin = /var/log/mysql/mysql-bin
binlog_format = ROW
expire_logs_days = 7
```
""",
    },
    {
        "section_slug": "install",
        "title": "MySQL 9.0 安装与新特性",
        "summary": "MySQL 9.0 安装配置及新增特性一览（JavaScript 存储过程、JSON_SCHEMA 等）",
        "tags": "MySQL9.0,安装,新特性,JavaScript",
        "content": """# MySQL 9.0 安装与新特性

> MySQL 9.0 于 2024 年发布，是当前最新版本。

## 安装方式

```bash
# 卸载旧版本仓库
yum remove -y mysql80-community-release
# 安装 9.0 仓库
yum install -y https://dev.mysql.com/get/mysql-9.0-community-release-el7-1.noarch.rpm
yum install -y mysql-community-server
```

## Docker 快速体验

```bash
docker run -d --name mysql9 \\
  -e MYSQL_ROOT_PASSWORD=Root@9.0 \\
  -p 3306:3306 \\
  mysql:9.0
```

## MySQL 9.0 核心新特性

### 1. JavaScript 存储过程（实验性）

```sql
-- MySQL 9.0 支持 JavaScript 编写存储过程
SET SESSION mysqlx_enable_js_stored_procedures = ON;

CREATE FUNCTION hello_js(name VARCHAR(100))
RETURNS VARCHAR(200) LANGUAGE JS
AS $$
return "Hello, " + name + "!";
$$;

SELECT hello_js('MySQL');
```

### 2. JSON Schema 验证

```sql
-- 定义 JSON 数据格式约束
CREATE TABLE orders (
  id INT AUTO_INCREMENT PRIMARY KEY,
  data JSON,
  CONSTRAINT validate_order CHECK (
    JSON_SCHEMA_VALIDATE(
      '{"type":"object","properties":{"amount":{"type":"number"},"customer_id":{"type":"integer"}}}',
      data
    )
  )
);
```

### 3. 增强的查询优化器

```sql
-- 9.0 改进了多表 JOIN 的成本估算
EXPLAIN ANALYZE SELECT * FROM orders o
JOIN customers c ON o.customer_id = c.id
WHERE c.region = '华东';
```

### 4. GTID 自动跳过

```sql
-- 9.0 改进了 GTID 跳过机制
SET GTID_NEXT = 'AUTOMATIC';
```

## 与 MySQL 8.0 的关键差异

| 特性 | MySQL 8.0 | MySQL 9.0 |
|------|-----------|-----------|
| JavaScript 存储过程 | ❌ | ✅（实验性） |
| JSON Schema 验证 | ✅ | ✅ 增强 |
| 窗口函数 | ✅ | ✅ |
| Hash Join | ✅ | ✅ 优化 |
| Instant ADD COLUMN | ✅ | ✅ |
| 字符集默认 | utf8mb4 | utf8mb4 |

## 8.0 → 9.0 升级检查

```bash
# 检查不兼容对象
mysqlcheck -u root -p --all-databases --check-upgrade

# 升级
mysql_upgrade -u root -p
```
""",
    },

    # ── 管理维护 ──────────────────────────────────────────────────────────────
    {
        "section_slug": "admin",
        "title": "MySQL 用户与权限管理（含 8.0 角色）",
        "summary": "创建用户、授权、角色管理完整操作手册",
        "tags": "用户管理,权限,GRANT,角色,MySQL8.0角色",
        "content": """# MySQL 用户与权限管理

## 创建用户

```sql
-- 创建只能从本地连接的用户
CREATE USER 'appuser'@'localhost' IDENTIFIED BY 'Strong@Pass123';

-- 创建可以从任意主机连接的用户
CREATE USER 'reporter'@'%' IDENTIFIED BY 'Report@123';

-- MySQL 8.0 双密码（允许同时保留新旧密码）
ALTER USER 'appuser'@'%' IDENTIFIED BY 'NewPass@789', 'OldPass@123';
```

## 授权

```sql
-- 授予指定库的所有权限
GRANT ALL PRIVILEGES ON mydb.* TO 'appuser'@'localhost';

-- 授予只读权限
GRANT SELECT ON mydb.* TO 'reporter'@'%';

-- 授予特定表的特定权限
GRANT SELECT, INSERT, UPDATE ON mydb.orders TO 'appuser'@'localhost';

FLUSH PRIVILEGES;
```

## MySQL 8.0 角色管理

```sql
-- 创建角色
CREATE ROLE 'app_read', 'app_write', 'app_admin';

-- 为角色授权
GRANT SELECT ON mydb.* TO 'app_read';
GRANT SELECT, INSERT, UPDATE, DELETE ON mydb.* TO 'app_write';
GRANT ALL ON mydb.* TO 'app_admin';

-- 为用户分配角色
GRANT 'app_read' TO 'reporter'@'%';
GRANT 'app_write' TO 'developer'@'%';
GRANT 'app_admin' TO 'dba'@'%';

-- 设置默认激活角色
SET DEFAULT ROLE 'app_read' FOR 'reporter'@'%';

-- 手动激活角色
SET ROLE 'app_read';
```

## 查看权限

```sql
SHOW GRANTS FOR 'appuser'@'localhost';
SHOW GRANTS FOR 'appuser'@'localhost' USING 'app_read';
```

## 密码过期策略

```sql
-- 设置密码90天过期
ALTER USER 'appuser'@'%' PASSWORD EXPIRE INTERVAL 90 DAY;
-- 永不过期
ALTER USER 'appuser'@'%' PASSWORD EXPIRE NEVER;
```
""",
    },
    {
        "section_slug": "admin",
        "title": "MySQL 组复制（Group Replication）部署与运维",
        "summary": "MySQL MGR 单主/多主模式部署、Paxos 协议原理及故障切换",
        "tags": "MGR,组复制,高可用,Group Replication,Paxos",
        "content": """# MySQL 组复制（Group Replication）部署与运维

## MGR 概述

MySQL Group Replication（组复制）是 MySQL 8.0 引入的高可用解决方案，基于 **Paxos** 分布式共识算法实现：

- **单主模式**（Single-Primary）：只有一个主库可写，其他为只读副本
- **多主模式**（Multi-Primary）：所有节点均可写（需避免写冲突）

## 架构图

```
┌─────────────┐      ┌─────────────┐      ┌─────────────┐
│  MySQL     │ ←→   │  MySQL     │ ←→   │  MySQL     │
│  Node 1    │      │  Node 2    │      │  Node 3    │
│(Primary)   │      │(Secondary) │      │(Secondary) │
└─────┬──────┘      └─────┬──────┘      └─────┬──────┘
      │                    │                    │
      └─────────── Paxos 协议复制 ─────────────┘
```

## 节点规划

| 主机 | IP | server_id | group_replication_local_address |
|------|----|-----------|----------------------------------|
| mysql-mgr-1 | 192.168.1.101 | 1 | 192.168.1.101:33061 |
| mysql-mgr-2 | 192.168.1.102 | 2 | 192.168.1.102:33061 |
| mysql-mgr-3 | 192.168.1.103 | 3 | 192.168.1.103:33061 |

## 所有节点通用配置（my.cnf）

```ini
[mysqld]
server-id = 1              # 每台唯一
port = 3306
datadir = /var/lib/mysql
socket = /var/lib/mysql/mysql.sock
character-set-server = utf8mb4

# GTID 必须开启
gtid_mode = ON
enforce_gtid_consistency = ON

# binlog（组复制必须）
log_bin = /var/log/mysql/mysql-bin
binlog_format = ROW
binlog_checksum = NONE
log_slave_updates = ON

# 事务写集合（用于冲突检测）
transaction_write_set_extraction = XXHASH64

# 组复制配置
plugin_load_add = 'group_replication.so'
group_replication_group_name = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"  # UUID
group_replication_start_on_boot = OFF
group_replication_local_address = "192.168.1.101:33061"
group_replication_group_seeds = "192.168.1.101:33061,192.168.1.102:33061,192.168.1.103:33061"
group_replication_bootstrap_group = OFF

# 单主模式（推荐生产使用）
group_replication_single_primary_mode = ON
group_replication_primary_choose_never = OFF
```

## 单主模式部署

### 节点 1（引导节点）

```sql
SET GLOBAL group_replication_bootstrap_group = ON;
START GROUP_REPLICATION;
SET GLOBAL group_replication_bootstrap_group = OFF;

-- 创建复制账号
CREATE USER 'repl_user'@'%' IDENTIFIED BY 'Repl@MGR123';
GRANT BACKUP_ADMIN ON *.* TO 'repl_user'@'%';
GRANT GROUP_REPLICATION_STREAM ON *.* TO 'repl_user'@'%';
GRANT REPLICATION SLAVE ON *.* TO 'repl_user'@'%';
FLUSH PRIVILEGES;
```

### 节点 2、3 加入

```sql
CHANGE MASTER TO
  MASTER_USER='repl_user',
  MASTER_PASSWORD='Repl@MGR123',
  MASTER_AUTO_POSITION=1
FOR CHANNEL 'group_replication_recovery';

START GROUP_REPLICATION;
```

## 查看组复制状态

```sql
SELECT * FROM performance_schema.replication_group_members\\G

SELECT
  MEMBER_ID, MEMBER_HOST, MEMBER_PORT,
  MEMBER_STATE, MEMBER_ROLE
FROM performance_schema.replication_group_members;

-- 确认主节点
SELECT variable_value AS primary_member
FROM performance_schema.global_variables
WHERE variable_name = 'group_replication_primary_member';
```

## 故障切换（单主模式）

```sql
-- 当主节点故障时，在新主节点执行
SET GLOBAL group_replication_bootstrap_group = ON;
START GROUP_REPLICATION;
SET GLOBAL group_replication_bootstrap_group = OFF;
```

## 常见故障排查

```sql
-- MEMBER_STATE = 'ONLINE'   ← 正常
-- MEMBER_STATE = 'RECOVERING' ← 正在同步数据
-- MEMBER_STATE = 'ERROR'     ← 有错误

SELECT * FROM performance_schema.replication_group_member_stats\\G

-- 节点重新加入
STOP GROUP_REPLICATION;
RESET MASTER;
RESET SLAVE ALL;
-- 重新执行 CHANGE MASTER 和 START GROUP_REPLICATION
```

## MGR 与 InnoDB Cluster 的关系

| 组件 | 说明 |
|------|------|
| MGR（组复制） | 底层同步复制引擎，基于 Paxos |
| MySQL Shell | 管理工具（AdminAPI） |
| MySQL Router | 客户端路由代理（读写分离） |
| InnoDB Cluster | MGR + Shell + Router 的完整高可用方案 |
""",
    },
    {
        "section_slug": "admin",
        "title": "MySQL NDB Cluster 部署与运维",
        "summary": "NDB Cluster 架构详解、SQL 节点/数据节点配置、自动分片与故障恢复",
        "tags": "NDB Cluster,分布式,高可用,自动分片,Shared-Nothing",
        "content": """# MySQL NDB Cluster 部署与运维

## NDB Cluster 概述

MySQL NDB Cluster 是 **Shared-Nothing** 架构的分布式数据库：

- **实时响应**：毫秒级延迟，适合实时交易和电信级应用
- **99.999% 可用性**：无单点故障，自动故障转移
- **线性扩展**：通过增加数据节点实现水平扩展
- **内存优化**：数据主要存储在内存中

## 架构组件

```
┌──────────────────────────────────────────────────────┐
│               NDB Cluster                            │
│                                                      │
│  ┌─────────┐   ┌─────────┐   ┌─────────┐           │
│  │SQL Node │ ←→│ MGM Node│ ←→│SQL Node │           │
│  │(mysqld)│   │(ndb_mgmd)│  │(mysqld) │           │
│  └────┬────┘   └────┬────┘   └────┬────┘           │
│       └────────────┼─────────────┘                 │
│                    ↓                                │
│       ┌────────────────────────┐                   │
│       │    Data Nodes (NDBD)   │                   │
│       │  Node1  Node2  Node3   │                   │
│       │  [分片1][分片2][分片3] │                   │
│       └────────────────────────┘                   │
└──────────────────────────────────────────────────────┘
```

## 节点规划

| 节点类型 | 主机 | 端口 |
|---------|------|------|
| MGM (管理节点) | 192.168.1.100 | 1186 |
| SQL Node 1 | 192.168.1.101 | 3306 |
| SQL Node 2 | 192.168.1.102 | 3306 |
| Data Node 1 | 192.168.1.103 | - |
| Data Node 2 | 192.168.1.104 | - |

## 1. 安装 NDB Cluster

```bash
wget https://dev.mysql.com/get/Downloads/MySQL-8.0/mysql-cluster-8.0.37-linux-glibc2.17-x86_64.tar.gz
tar -xf mysql-cluster-8.0.37-linux-glibc2.17-x86_64.tar.gz -C /usr/local/
ln -s /usr/local/mysql-cluster-8.0.37 /usr/local/mysql
```

## 2. 配置管理节点

```ini
# /etc/config.ini
[ndb_mgmd default]
DataDir = /var/lib/mysql-cluster

[ndb_mgmd]
NodeId = 1
HostName = 192.168.1.100
PortNumber = 1186

[ndbd default]
NoOfReplicas = 2        # 副本数
DataMemory = 2G
IndexMemory = 512M
MaxNoOfTables = 4096

[ndbd]
NodeId = 2
HostName = 192.168.1.103

[ndbd]
NodeId = 3
HostName = 192.168.1.104

[mysqld]
NodeId = 4
HostName = 192.168.1.101

[mysqld]
NodeId = 5
HostName = 192.168.1.102
```

## 3. 启动集群

```bash
# 启动管理节点
ndb_mgmd -f /etc/config.ini --configdir=/var/lib/mysql-cluster

# 启动数据节点
ndbd -c 192.168.1.100:1186

# SQL 节点配置（my.cnf）
# [mysqld]
# ndbcluster
# ndb-connectstring=192.168.1.100:1186
```

## 4. NDB Cluster 常用 SQL

```sql
-- 查看集群状态
SHOW STATUS LIKE 'ndb%';

-- 创建 NDB 表（必须指定 ENGINE=NDBCLUSTER）
CREATE TABLE users (
  id INT PRIMARY KEY,
  name VARCHAR(100),
  email VARCHAR(100)
) ENGINE=NDBCLUSTER;

-- 转换已有表
ALTER TABLE existing_table ENGINE=NDBCLUSTER;

-- 带分区的表（主键必须包含分区键）
CREATE TABLE orders (
  id INT NOT NULL,
  customer_id INT,
  amount DECIMAL(10,2),
  created_at DATE,
  PRIMARY KEY (id, created_at)
) ENGINE=NDBCLUSTER
PARTITION BY KEY(created_at) PARTITIONS 8;
```

## 5. 管理集群

```bash
# 管理节点命令行
ndb_mgm -h 192.168.1.100
NDB> SHOW
NDB> 2 STATUS
NDB> 2 RESTART
NDB> ALL START
NDB> ALL STOP
```

## NDB vs InnoDB 对比

| 特性 | NDB Cluster | InnoDB |
|------|-------------|--------|
| 数据存储 | 内存 + 可选磁盘 | 磁盘 |
| 扩展性 | 水平扩展（分片） | 单机/主从 |
| 延迟 | < 1ms（内存） | 1-10ms |
| 外键支持 | ✅（有限制） | ✅ |
| 全文索引 | ✅（NDB 8.0） | ✅ |
| 适用场景 | 电信/实时/高并发 | OLTP/通用 |

## 备份与恢复

```bash
# 在线备份
ndb_mgm -e "START BACKUP"

# 恢复
ndb_restore -c 192.168.1.100:1186 \\
  --backup_path=/var/lib/mysql-cluster/BACKUP/BACKUP-1 \\
  --ndb_nodeid=2
```
""",
    },
    {
        "section_slug": "admin",
        "title": "MySQL 主从复制与 GTID 配置",
        "summary": "异步复制、半同步复制、GTID 模式及故障处理",
        "tags": "主从,复制,GTID,半同步,binlog",
        "content": """# MySQL 主从复制与 GTID 配置

## 主从复制类型

| 类型 | 说明 | 数据一致性 | 性能 |
|------|------|-----------|------|
| 异步复制 | 主库写入后立即返回，不等从库 | 可能丢失数据 | 最优 |
| 半同步复制 | 主库等至少一个从库确认 | 至少一份副本确认 | 中等 |
| 组复制（MGR） | Paxos 共识协议 | 多节点一致 | 较低 |

## GTID 模式主从复制（推荐）

### 主库配置

```ini
[mysqld]
server-id = 1
gtid_mode = ON
enforce_gtid_consistency = ON
log_bin = /var/log/mysql/mysql-bin
binlog_format = ROW
sync_binlog = 1
```

```sql
CREATE USER 'repl'@'192.168.1.%' IDENTIFIED BY 'Repl@123456';
GRANT REPLICATION SLAVE ON *.* TO 'repl'@'192.168.1.%';
FLUSH PRIVILEGES;
SHOW MASTER STATUS\\G
```

### 从库配置

```ini
[mysqld]
server-id = 2
gtid_mode = ON
enforce_gtid_consistency = ON
relay-log = /var/log/mysql/relay-bin
read_only = ON
log_slave_updates = ON
```

```sql
CHANGE MASTER TO
  MASTER_HOST='192.168.1.10',
  MASTER_USER='repl',
  MASTER_PASSWORD='Repl@123456',
  MASTER_AUTO_POSITION=1;   # GTID 自动定位，无需指定 POS

START SLAVE;
SHOW SLAVE STATUS\\G
```

## 半同步复制

```sql
-- 主库安装插件
INSTALL PLUGIN rpl_semi_sync_master SONAME 'semisync_master.so';

-- 从库安装插件
INSTALL PLUGIN rpl_semi_sync_slave SONAME 'semisync_slave.so';

-- 主库启用
SET GLOBAL rpl_semi_sync_master_enabled = ON;
SET GLOBAL rpl_semi_sync_master_timeout = 10000;  -- 10秒超时

-- 从库启用
SET GLOBAL rpl_semi_sync_slave_enabled = ON;
STOP SLAVE; START SLAVE;

-- 查看状态
SHOW STATUS LIKE 'rpl_semi%';
```

## GTID 故障处理

```sql
-- 跳过一个错误事务（GTID 模式）
STOP SLAVE;
SET GTID_NEXT = 'AUTOMATIC';
BEGIN; COMMIT;
SET GTID_NEXT = 'AUTOMATIC';
START SLAVE;

-- 重置从库（从头开始）
STOP SLAVE;
RESET SLAVE ALL;
CHANGE MASTER TO MASTER_AUTO_POSITION=1;
START SLAVE;

-- 主库故障后提升从库为主库
STOP SLAVE;
RESET SLAVE ALL;
SET GLOBAL read_only = OFF;
```
""",
    },

    # ── 常用 SQL ──────────────────────────────────────────────────────────────
    {
        "section_slug": "sql",
        "title": "MySQL 5.7/8.0/9.0 版本差异与新特性",
        "summary": "窗口函数、CTE、JSON 函数、Instant DDL、降序索引、角色管理等核心差异",
        "tags": "版本差异,新特性,窗口函数,CTE,MySQL8.0,MySQL9.0",
        "content": """# MySQL 5.7/8.0/9.0 版本差异与新特性

## 版本时间线

| 版本 | GA 时间 | 支持状态 |
|------|---------|----------|
| MySQL 5.7 | 2015-10 | 停止支持（EOL 2023-10） |
| MySQL 8.0 | 2018-04 | 当前主流 LTS |
| MySQL 8.4 LTS | 2024-04 | 最新 LTS |
| MySQL 9.0 | 2024-10 | 最新 GA |

---

## 1. 窗口函数（MySQL 8.0+）

```sql
-- 累计求和
SELECT
  month,
  revenue,
  SUM(revenue) OVER (ORDER BY month ROWS UNBOUNDED PRECEDING) AS running_total
FROM monthly_sales;

-- 按部门分组累计
SELECT
  employee_name,
  department_id,
  SUM(salary) OVER (PARTITION BY department_id ORDER BY hire_date) AS dept_running_total
FROM employees;

-- 排名（ROW_NUMBER / RANK / DENSE_RANK）
SELECT
  employee_name, salary,
  RANK() OVER (ORDER BY salary DESC) AS salary_rank,
  ROW_NUMBER() OVER (ORDER BY salary DESC) AS row_num
FROM employees;

-- LAG / LEAD（访问前一行/后一行）
SELECT
  month, revenue,
  LAG(revenue, 1) OVER (ORDER BY month) AS prev_month,
  LEAD(revenue, 1) OVER (ORDER BY month) AS next_month
FROM monthly_sales;
```

## 2. CTE 公用表表达式（MySQL 8.0+）

```sql
-- 普通 CTE
WITH dept_max AS (
  SELECT department_id, MAX(salary) AS max_sal
  FROM employees GROUP BY department_id
)
SELECT e.employee_name, e.salary
FROM employees e
JOIN dept_max d ON e.department_id = d.department_id AND e.salary = d.max_sal;

-- 递归 CTE（生成数字序列）
WITH RECURSIVE seq (n) AS (
  SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 100
)
SELECT n FROM seq;

-- 递归 CTE（树形结构遍历）
WITH RECURSIVE org_tree AS (
  SELECT id, name, manager_id, 1 AS level
  FROM employees WHERE manager_id IS NULL
  UNION ALL
  SELECT e.id, e.name, e.manager_id, o.level + 1
  FROM employees e JOIN org_tree o ON e.manager_id = o.id
)
SELECT * FROM org_tree ORDER BY level;
```

## 3. JSON 函数（8.0 增强）

```sql
-- JSON_TABLE（JSON 转虚拟表，MySQL 8.0.4+）
SELECT jt.*
FROM orders,
JSON_TABLE(
  items, '$[*]' COLUMNS (
    item_id INT PATH '$.id',
    item_name VARCHAR(100) PATH '$.name'
  )
) AS jt;

-- JSON_VALUE（直接提取标量，8.0.4+）
SELECT JSON_VALUE(data, '$.customer_id') AS customer_id
FROM orders WHERE JSON_VALUE(data, '$.region') = '华东';

-- JSON_ARRAYAGG / JSON_OBJECTAGG
SELECT department_id, JSON_ARRAYAGG(employee_name) AS employees
FROM employees GROUP BY department_id;
```

## 4. Instant ADD COLUMN（MySQL 8.0+）

```sql
-- 8.0+ 添加列不锁表（INSTANT 算法）
ALTER TABLE orders ADD COLUMN remark VARCHAR(500), ALGORITHM=INSTANT;

-- 5.7 添加列需要重建表（会锁表）
ALTER TABLE orders ADD COLUMN remark VARCHAR(500);  -- 锁表！
```

## 5. 降序索引（MySQL 8.0+）

```sql
-- 5.7 只支持升序索引，降序排序时无法利用索引
-- 8.0 支持降序索引
CREATE TABLE orders (
  id INT,
  created_at DATETIME,
  amount DECIMAL(10,2),
  INDEX idx_sort (created_at DESC, amount DESC)
);
```

## 6. 角色管理（MySQL 8.0+）

```sql
-- 5.7 无角色，需手动管理每个用户的权限
-- 8.0 支持角色
CREATE ROLE 'app_read', 'app_write';
GRANT SELECT ON mydb.* TO 'app_read';
GRANT INSERT, UPDATE, DELETE ON mydb.* TO 'app_write';
GRANT 'app_read' TO 'user1'@'%';
GRANT 'app_write' TO 'user2'@'%';
SET DEFAULT ROLE 'app_read' FOR 'user1'@'%';
```

## 7. 数据字典变化

```sql
-- 5.7：字典表使用 MyISAM 存储于 information_schema
-- 8.0：字典表使用 InnoDB（原生数据字典）

-- 查看所有表（两版本通用）
SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_ROWS
FROM information_schema.TABLES
WHERE TABLE_SCHEMA NOT IN ('mysql','performance_schema','sys','information_schema')
ORDER BY TABLE_ROWS DESC;
```

## 8. 版本选择建议

| 场景 | 推荐版本 |
|------|---------|
| 新项目 | MySQL 8.4 LTS |
| 需要最新特性 | MySQL 9.0 |
| 遗留系统 | MySQL 5.7（不推荐新项目） |
""",
    },
    {
        "section_slug": "sql",
        "title": "MySQL 常用运维 SQL 与性能分析",
        "summary": "连接管理、锁分析、InnoDB 状态、缓冲池、慢查询分析等高频运维 SQL",
        "tags": "运维SQL,状态查询,锁分析,性能,缓冲池",
        "content": """# MySQL 常用运维 SQL 与性能分析

## 实例状态

```sql
-- 版本信息
SELECT VERSION();

-- 全局状态变量
SHOW GLOBAL STATUS LIKE 'Threads%';
SHOW GLOBAL STATUS LIKE 'Innodb_buffer_pool%';
SHOW GLOBAL STATUS LIKE 'Com_%';

-- 当前连接数
SHOW STATUS LIKE 'Threads_connected';
SHOW VARIABLES LIKE 'max_connections';
```

## 进程与锁

```sql
-- 查看当前进程列表
SHOW FULL PROCESSLIST;

-- 查看等待锁的事务
SELECT * FROM information_schema.INNODB_TRX WHERE trx_state = 'LOCK WAIT'\\G

-- 查看锁等待链（MySQL 8.0）
SELECT
  r.trx_id waiting_trx_id,
  r.trx_query waiting_query,
  b.trx_id blocking_trx_id,
  b.trx_query blocking_query
FROM information_schema.INNODB_LOCK_WAITS w
JOIN information_schema.INNODB_TRX b ON b.trx_id = w.blocking_trx_id
JOIN information_schema.INNODB_TRX r ON r.trx_id = w.requesting_trx_id;

-- 杀掉问题进程
KILL QUERY 12345;
```

## 表与索引

```sql
-- 查看所有库大小（MB）
SELECT table_schema AS "数据库",
  ROUND(SUM(data_length + index_length) / 1024 / 1024, 2) AS "大小(MB)"
FROM information_schema.TABLES
GROUP BY table_schema ORDER BY 2 DESC;

-- 查看未使用索引
SELECT * FROM sys.schema_unused_indexes
WHERE object_schema NOT IN ('performance_schema','sys','mysql','information_schema');

-- 查看重复索引
SELECT * FROM sys.schema_redundant_indexes;
```

## InnoDB 缓冲池

```sql
-- 缓冲池命中率（生产环境应 > 99%）
SELECT ROUND(
  (1 - (SELECT VARIABLE_VALUE FROM performance_schema.global_status WHERE VARIABLE_NAME='Innodb_buffer_pool_reads')
     / (SELECT VARIABLE_VALUE FROM performance_schema.global_status WHERE VARIABLE_NAME='Innodb_buffer_pool_read_requests'))
  ) * 100, 2
) AS 'Buffer Pool Hit Rate(%)';
```

## 慢查询分析

```sql
-- Top 10 最慢查询
SELECT
  DIGEST_TEXT AS query_sql,
  COUNT_STAR AS exec_count,
  AVG_TIMER_WAIT/1e12 AS avg_sec,
  SUM_ROWS_EXAMINED AS rows_scanned
FROM performance_schema.events_statements_summary_by_digest
ORDER BY AVG_TIMER_WAIT DESC LIMIT 10;

-- 当前运行超 10 秒的 SQL
SELECT id, user, host, db, time, info
FROM information_schema.PROCESSLIST
WHERE COMMAND != 'Sleep' AND time > 10
ORDER BY time DESC;
```

## EXPLAIN 执行计划

```sql
-- 基本用法
EXPLAIN SELECT * FROM orders WHERE user_id = 100;

-- 实际执行分析（MySQL 8.0+）
EXPLAIN ANALYZE SELECT * FROM orders WHERE user_id = 100 AND status = 'paid';

-- JSON 详细格式
EXPLAIN FORMAT=JSON SELECT * FROM orders WHERE user_id = 100;
```

## 性能优化技巧

```sql
-- 1. 避免 SELECT *，指定需要的列
SELECT id, user_id, amount FROM orders WHERE status = 'paid';

-- 2. 分页优化（大偏移量）
-- 慢：
SELECT * FROM orders ORDER BY id LIMIT 100000, 20;
-- 快：
SELECT * FROM orders WHERE id > 100000 ORDER BY id LIMIT 20;

-- 3. EXISTS 替代 COUNT 判断存在性
SELECT EXISTS(SELECT 1 FROM orders WHERE user_id = 1);

-- 4. 批量插入替代循环单条
INSERT INTO logs (user_id, action) VALUES (1,'login'), (2,'login'), (3,'logout');

-- 5. 联合索引最左前缀
-- 创建：(user_id, status, created_at)
-- 可命中：user_id=? / user_id=? AND status=? / user_id=? AND status=? AND created_at=?
-- 无法命中：status=? / created_at=?
```
""",
    },

    # ── 监控巡查 ──────────────────────────────────────────────────────────────
    {
        "section_slug": "monitor",
        "title": "MySQL 监控体系与 Prometheus/Grafana 集成",
        "summary": "performance_schema + mysqld_exporter + Prometheus + Grafana 完整监控方案",
        "tags": "监控,Prometheus,Grafana,mysqld_exporter,性能指标",
        "content": """# MySQL 监控体系与 Prometheus/Grafana 集成

## 监控架构

```
MySQL → performance_schema → mysqld_exporter :9104 → Prometheus → Grafana
```

## 1. 安装 mysqld_exporter

```bash
wget https://github.com/prometheus/mysqld_exporter/releases/download/v0.15.0/mysqld_exporter-0.15.0.linux-amd64.tar.gz
tar -xf mysqld_exporter-0.15.0.linux-amd64.tar.gz
mv mysqld_exporter /usr/local/bin/

# 创建 MySQL 监控账号
CREATE USER 'exporter'@'localhost' IDENTIFIED BY 'Expo@rt123' WITH MAX_USER_CONNECTIONS 3;
GRANT PROCESS, REPLICATION CLIENT, SELECT ON *.* TO 'exporter'@'localhost';
GRANT SELECT ON performance_schema.* TO 'exporter'@'localhost';
FLUSH PRIVILEGES;

# 创建配置文件
cat > /etc/.my.cnf << 'EOF'
[client]
user=exporter
password=Expo@rt123
EOF

nohup mysqld_exporter --config.my-cnf=/etc/.my.cnf > /var/log/mysqld_exporter.log 2>&1 &
```

## 2. Prometheus 配置

```yaml
scrape_configs:
  - job_name: 'mysql'
    static_configs:
      - targets: ['192.168.1.10:9104']
```

## 3. 核心监控指标

| 指标分类 | 指标名 | 说明 |
|---------|--------|------|
| 连接 | `mysql_global_status_threads_connected` | 当前连接数 |
| QPS | `rate(mysql_global_status_questions[5m])` | 每秒查询数 |
| InnoDB | `mysql_global_status_innodb_buffer_pool_read_requests` | 缓冲池读请求 |
| InnoDB | `mysql_global_status_innodb_buffer_pool_reads` | 缓冲池物理读 |
| 复制 | `mysql_slave_status_seconds_behind_master` | 主从延迟（秒） |
| 慢查询 | `mysql_global_status_slow_queries` | 慢查询总数 |

## 4. Grafana 关键监控面板

```promql
# 连接数使用率（告警：> 80%）
mysql_global_status_threads_connected /
mysql_variables_max_connections * 100

# InnoDB 缓冲池命中率（告警：< 95%）
(1 -
  rate(mysql_global_status_innodb_buffer_pool_reads[5m]) /
  rate(mysql_global_status_innodb_buffer_read_requests[5m])
) * 100

# 主从延迟（告警：> 30s）
mysql_slave_status_seconds_behind_master

# 慢查询增长率
rate(mysql_global_status_slow_queries[5m]) * 60
```

## 5. Prometheus 告警规则

```yaml
groups:
  - name: mysql_alerts
    rules:
      - alert: MySQLHighConnectionUsage
        expr: mysql_global_status_threads_connected / mysql_variables_max_connections > 0.8
        for: 5m
        labels: {severity: warning}
        annotations:
          summary: "MySQL 连接数使用率超过 80%"

      - alert: MySQLReplicationLag
        expr: mysql_slave_status_seconds_behind_master > 30
        for: 2m
        labels: {severity: critical}
        annotations:
          summary: "MySQL 主从延迟超过 30 秒"

      - alert: MySQLBufferPoolHitRate
        expr: (1 - rate(mysql_global_status_innodb_buffer_pool_reads[5m]) /
          rate(mysql_global_status_innodb_buffer_pool_read_requests[5m])) * 100 < 95
        for: 10m
        labels: {severity: warning}
        annotations:
          summary: "InnoDB 缓冲池命中率低于 95%"
```

## 6. 每日巡检 SQL

```sql
-- 连接数使用率
SELECT
  (SELECT VARIABLE_VALUE FROM performance_schema.global_status
   WHERE VARIABLE_NAME='Threads_connected') AS connected,
  (SELECT VARIABLE_VALUE FROM performance_schema.global_variables
   WHERE VARIABLE_NAME='max_connections') AS max_conn,
  ROUND((SELECT VARIABLE_VALUE FROM performance_schema.global_status
   WHERE VARIABLE_NAME='Threads_connected') /
  (SELECT VARIABLE_VALUE FROM performance_schema.global_variables
   WHERE VARIABLE_NAME='max_connections') * 100, 1) AS usage_pct;

-- 检查复制状态
SHOW SLAVE STATUS\\G

-- 检查锁等待
SELECT COUNT(*) AS lock_waits FROM information_schema.INNODB_LOCK_WAITS;

-- 检查慢查询增量
SHOW GLOBAL STATUS LIKE 'Slow_queries';

-- 大表碎片
SELECT TABLE_SCHEMA, TABLE_NAME, ROUND(data_free/1024/1024,1) AS "碎片(MB)"
FROM information_schema.TABLES
WHERE data_free > 100*1024*1024
ORDER BY data_free DESC;
```
""",
    },
]
