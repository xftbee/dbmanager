"""SQL Server 知识库内置文档"""

SQLSERVER_ARTICLES = [
    {
        "section_slug": "install",
        "title": "SQL Server 2022 安装（Linux）",
        "summary": "在 CentOS/RHEL/Ubuntu 上安装 SQL Server 2022",
        "tags": "安装,SQL Server,Linux,mssql",
        "content": """# SQL Server 2022 安装（Linux）

## CentOS / RHEL

```bash
# 下载 Microsoft SQL Server 2022 仓库配置
sudo curl -o /etc/yum.repos.d/mssql-server.repo https://packages.microsoft.com/config/rhel/8/mssql-server-2022.repo

# 安装 SQL Server
sudo yum install -y mssql-server

# 运行配置
sudo /opt/mssql/bin/mssql-conf setup

# 选择版本（Developer/Express/Standard/Enterprise）
# 设置 SA 密码

# 启动服务
sudo systemctl start mssql-server
sudo systemctl enable mssql-server
```

## Ubuntu

```bash
# 导入公共仓库 GPG 密钥
wget -qO- https://packages.microsoft.com/keys/microsoft.asc | sudo tee /etc/apt/trusted.gpg.d/microsoft.asc

# 添加 SQL Server 仓库
sudo add-apt-repository "$(wget -qO- https://packages.microsoft.com/config/ubuntu/20.04/mssql-server-2022.list)"

# 安装
sudo apt-get update
sudo apt-get install -y mssql-server

# 配置
sudo /opt/mssql/bin/mssql-conf setup
```

## 安装 SQL Server 命令行工具

```bash
# CentOS/RHEL
sudo curl -o /etc/yum.repos.d/msprod.repo https://packages.microsoft.com/config/rhel/8/prod.repo
sudo yum install -y mssql-tools unixODBC-devel

# 添加到 PATH
echo 'export PATH="$PATH:/opt/mssql-tools/bin"' >> ~/.bashrc
source ~/.bashrc
```

## 连接测试

```bash
sqlcmd -S localhost -U SA -P 'YourPass@123'
```

## Docker 快速部署

```bash
docker run -d \
  --name sqlserver2022 \
  -e 'ACCEPT_EULA=Y' \
  -e 'SA_PASSWORD=YourPass@123' \
  -e 'MSSQL_PID=Developer' \
  -p 1433:1433 \
  -v /data/mssql:/var/opt/mssql \
  --restart unless-stopped \
  mcr.microsoft.com/mssql/server:2022-latest
```

## 关键文件路径

| 文件 | 路径 |
|------|------|
| 数据文件 | `/var/opt/mssql/data/` |
| 日志文件 | `/var/opt/mssql/log/` |
| 配置文件 | `/var/opt/mssql/mssql.conf` |
| 错误日志 | `/var/opt/mssql/log/errorlog` |
""",
    },
    {
        "section_slug": "admin",
        "title": "SQL Server 用户与权限管理",
        "summary": "登录账号、数据库用户、角色授权、行级安全",
        "tags": "管理维护,用户,权限,角色",
        "content": """# SQL Server 用户与权限管理

## 创建登录账号

```sql
-- Windows 认证登录
CREATE LOGIN [DOMAIN\\user] FROM WINDOWS;

-- SQL Server 认证登录
CREATE LOGIN appuser WITH PASSWORD = 'App@123456',
  CHECK_EXPIRATION = ON, CHECK_POLICY = ON;

-- 创建只读登录
CREATE LOGIN readonly WITH PASSWORD = 'Read@123';
```

## 数据库用户

```sql
-- 在数据库中创建用户
USE mydb;
CREATE USER appuser FOR LOGIN appuser;
CREATE USER readonly FOR LOGIN readonly;
```

## 角色授权

```sql
-- 固定服务器角色
ALTER SERVER ROLE sysadmin ADD MEMBER appuser;
ALTER SERVER ROLE dbcreator ADD MEMBER appuser;

-- 固定数据库角色
USE mydb;
ALTER ROLE db_owner ADD MEMBER appuser;
ALTER ROLE db_datareader ADD MEMBER readonly;
ALTER ROLE db_datawriter ADD MEMBER appuser;

-- 自定义角色
CREATE ROLE app_readwrite;
GRANT SELECT, INSERT, UPDATE, DELETE ON SCHEMA::dbo TO app_readwrite;
ALTER ROLE app_readwrite ADD MEMBER appuser;
```

## 对象级权限

```sql
-- 表级权限
GRANT SELECT ON dbo.orders TO readonly;
GRANT SELECT, INSERT, UPDATE ON dbo.orders TO appuser;
GRANT EXECUTE ON dbo.sp_GetOrders TO appuser;

-- 列级权限
GRANT SELECT (id, name, email) ON dbo.users TO readonly;

-- 拒绝权限（优先级高于 GRANT）
DENY DELETE ON dbo.orders TO appuser;
```

## 查看权限

```sql
-- 查看登录列表
SELECT name, type_desc, is_disabled FROM sys.sql_logins;

-- 查看数据库用户
SELECT * FROM sys.database_principals WHERE type IN ('S', 'U', 'G');

-- 查看用户权限
SELECT * FROM fn_my_permissions(NULL, 'DATABASE');

-- 查看角色成员
SELECT r.name AS role, m.name AS member
FROM sys.database_role_members rm
JOIN sys.database_principals r ON rm.role_principal_id = r.principal_id
JOIN sys.database_principals m ON rm.member_principal_id = m.principal_id;
```

## 行级安全（Row-Level Security）

```sql
-- 1. 创建安全谓词函数
CREATE FUNCTION dbo.fn_securitypredicate(@tenantId INT)
RETURNS TABLE
WITH SCHEMABINDING
AS RETURN SELECT 1 AS access_granted
WHERE CAST(SESSION_CONTEXT(N'tenant_id') AS INT) = @tenantId
   OR IS_MEMBER('db_owner') = 1;

-- 2. 创建安全策略
CREATE SECURITY POLICY dbo.tenant_filter_policy
ADD FILTER PREDICATE dbo.fn_securitypredicate(tenant_id)
ON dbo.orders,
ADD BLOCK PREDICATE dbo.fn_securitypredicate(tenant_id)
ON dbo.orders AFTER INSERT
WITH (STATE = ON, SCHEMABINDING = ON);
```
""",
    },
    {
        "section_slug": "admin",
        "title": "SQL Server 备份与恢复",
        "summary": "完整备份、差异备份、日志备份、时间点恢复",
        "tags": "管理维护,备份,恢复,日志",
        "content": """# SQL Server 备份与恢复

## 完整备份

```sql
-- 完整数据库备份
BACKUP DATABASE mydb
TO DISK = '/backup/mydb_full.bak'
WITH FORMAT, COMPRESSION, STATS = 10;

-- 备份到多个文件（大库）
BACKUP DATABASE mydb
TO DISK = '/backup/mydb_full_1.bak',
   DISK = '/backup/mydb_full_2.bak'
WITH FORMAT, COMPRESSION;
```

## 差异备份

```sql
-- 差异备份（基于上次完整备份）
BACKUP DATABASE mydb
TO DISK = '/backup/mydb_diff.bak'
WITH DIFFERENTIAL, COMPRESSION, STATS = 10;
```

## 事务日志备份

```sql
-- 日志备份（需要 FULL 恢复模式）
BACKUP LOG mydb
TO DISK = '/backup/mydb_log.trn'
WITH COMPRESSION, STATS = 10;

-- 截断日志（谨慎使用）
BACKUP LOG mydb TO DISK = 'NUL';  -- 不保留备份，仅截断
```

## 恢复模式设置

```sql
-- 查看恢复模式
SELECT name, recovery_model_desc FROM sys.databases;

-- 设置为完整恢复模式
ALTER DATABASE mydb SET RECOVERY FULL;

-- 设置为简单恢复模式（开发/测试）
ALTER DATABASE mydb SET RECOVERY SIMPLE;
```

## 完整恢复

```sql
-- 完整恢复（最新状态）
RESTORE DATABASE mydb
FROM DISK = '/backup/mydb_full.bak'
WITH NORECOVERY;

RESTORE DATABASE mydb
FROM DISK = '/backup/mydb_diff.bak'
WITH NORECOVERY;

RESTORE LOG mydb
FROM DISK = '/backup/mydb_log.trn'
WITH RECOVERY;
```

## 时间点恢复

```sql
-- 恢复到指定时间点
RESTORE DATABASE mydb
FROM DISK = '/backup/mydb_full.bak'
WITH NORECOVERY;

RESTORE LOG mydb
FROM DISK = '/backup/mydb_log.trn'
WITH STOPAT = '2024-01-15 10:30:00',
     RECOVERY;
```

## 自动化备份维护计划

```sql
-- 使用 SQL Server Agent 作业
-- 或通过 Ola Hallengren 维护方案
-- https://ola.hallengren.com

EXECUTE dbo.DatabaseBackup
  @Databases = 'USER_DATABASES',
  @Directory = '/backup',
  @BackupType = 'FULL',
  @Verify = 'Y',
  @Compress = 'Y',
  @CheckSum = 'Y',
  @CleanupTime = 168;  -- 保留7天
```
""",
    },
    {
        "section_slug": "sql",
        "title": "SQL Server 常用运维 SQL",
        "summary": "性能监控、索引、阻塞、 DMV 查询",
        "tags": "常用SQL,DMV,索引,阻塞,性能",
        "content": """# SQL Server 常用运维 SQL

## 数据库基本信息

```sql
-- 版本信息
SELECT @@VERSION;

-- 数据库列表
SELECT name, state_desc, recovery_model_desc, create_date
FROM sys.databases;

-- 数据库大小
SELECT
  DB_NAME(database_id) AS db_name,
  CAST(SUM(size * 8.0 / 1024) AS DECIMAL(18,2)) AS size_mb
FROM sys.master_files
GROUP BY database_id
ORDER BY size_mb DESC;
```

## 性能监控（DMV）

```sql
-- 查看当前活动请求
SELECT
  r.session_id,
  r.status,
  r.command,
  DB_NAME(r.database_id) AS db_name,
  r.cpu_time,
  r.total_elapsed_time / 1000 AS elapsed_sec,
  t.text AS sql_text
FROM sys.dm_exec_requests r
CROSS APPLY sys.dm_exec_sql_text(r.sql_handle) t
WHERE r.session_id > 50;

-- 查看等待统计
SELECT TOP 20
  wait_type,
  waiting_tasks_count,
  wait_time_ms / 1000.0 AS wait_time_sec,
  max_wait_time_ms / 1000.0 AS max_wait_sec
FROM sys.dm_os_wait_stats
WHERE wait_type NOT LIKE '%SLEEP%'
  AND wait_type NOT LIKE '%IDLE%'
ORDER BY wait_time_ms DESC;

-- 查看缓存中的 Top SQL
SELECT TOP 20
  qs.execution_count,
  qs.total_elapsed_time / qs.execution_count AS avg_elapsed_time,
  qs.total_logical_reads / qs.execution_count AS avg_logical_reads,
  SUBSTRING(qt.text, (qs.statement_start_offset/2)+1,
    ((CASE qs.statement_end_offset
      WHEN -1 THEN DATALENGTH(qt.text)
      ELSE qs.statement_end_offset
     END - qs.statement_start_offset)/2) + 1) AS statement_text
FROM sys.dm_exec_query_stats qs
CROSS APPLY sys.dm_exec_sql_text(qs.sql_handle) qt
ORDER BY qs.total_elapsed_time DESC;
```

## 阻塞与死锁

```sql
-- 查看阻塞链
SELECT
  blocking.session_id AS blocking_session,
  blocked.session_id AS blocked_session,
  blocked_sql.text AS blocked_sql,
  blocking_sql.text AS blocking_sql,
  waits.wait_type,
  waits.wait_duration_ms / 1000.0 AS wait_sec
FROM sys.dm_exec_sessions blocking
JOIN sys.dm_exec_requests blocked ON blocking.session_id = blocked.blocking_session_id
CROSS APPLY sys.dm_exec_sql_text(blocked.sql_handle) blocked_sql
CROSS APPLY sys.dm_exec_sql_text(blocking.most_recent_sql_handle) blocking_sql
JOIN sys.dm_os_waiting_tasks waits ON blocked.session_id = waits.session_id;

-- 杀掉阻塞会话
KILL 123;

-- 查看死锁历史（需要开启跟踪标志）
-- DBCC TRACEON (1222, -1);
SELECT * FROM sys.dm_xe_session_targets xst
JOIN sys.dm_xe_sessions xs ON xst.event_session_address = xs.address
WHERE xs.name = 'system_health';
```

## 索引管理

```sql
-- 查看缺失索引
SELECT
  mig.index_handle,
  mid.statement AS table_name,
  mid.equality_columns,
  mid.inequality_columns,
  mid.included_columns,
  migs.user_seeks,
  migs.avg_total_user_cost,
  migs.avg_user_impact
FROM sys.dm_db_missing_index_groups mig
JOIN sys.dm_db_missing_index_group_stats migs ON mig.index_group_handle = migs.group_handle
JOIN sys.dm_db_missing_index_details mid ON mig.index_handle = mid.index_handle
ORDER BY migs.avg_user_impact DESC;

-- 查看索引使用情况
SELECT
  OBJECT_NAME(s.object_id) AS table_name,
  i.name AS index_name,
  i.type_desc,
  s.user_seeks,
  s.user_scans,
  s.user_lookups,
  s.user_updates
FROM sys.dm_db_index_usage_stats s
JOIN sys.indexes i ON s.object_id = i.object_id AND s.index_id = i.index_id
WHERE OBJECT_NAME(s.object_id) IS NOT NULL
ORDER BY s.user_seeks + s.user_scans DESC;

-- 查看索引碎片
SELECT
  OBJECT_NAME(object_id) AS table_name,
  name AS index_name,
  avg_fragmentation_in_percent,
  page_count
FROM sys.dm_db_index_physical_stats(DB_ID(), NULL, NULL, NULL, 'LIMITED')
WHERE avg_fragmentation_in_percent > 30
ORDER BY avg_fragmentation_in_percent DESC;

-- 重建索引
ALTER INDEX ALL ON dbo.orders REBUILD WITH (ONLINE = ON);

-- 重组索引
ALTER INDEX idx_name ON dbo.orders REORGANIZE;
```

## 表与空间

```sql
-- 查看表大小
SELECT
  t.name AS table_name,
  p.rows AS row_count,
  CAST(SUM(a.total_pages) * 8.0 / 1024 AS DECIMAL(18,2)) AS total_mb,
  CAST(SUM(a.used_pages) * 8.0 / 1024 AS DECIMAL(18,2)) AS used_mb
FROM sys.tables t
JOIN sys.indexes i ON t.object_id = i.object_id
JOIN sys.partitions p ON i.object_id = p.object_id AND i.index_id = p.index_id
JOIN sys.allocation_units a ON p.partition_id = a.container_id
GROUP BY t.name, p.rows
ORDER BY total_mb DESC;
```
""",
    },
    {
        "section_slug": "monitor",
        "title": "SQL Server 日常巡检手册",
        "summary": "SQL Server 生产环境每日/每周巡检项目",
        "tags": "监控巡检,DMV,阻塞,索引,日志",
        "content": """# SQL Server 日常巡检手册

## 每日巡检

### 1. 服务可用性

```bash
# Linux
systemctl status mssql-server

# 或 SQL 查询
SELECT SERVERPROPERTY('ProductVersion') AS version,
       SERVERPROPERTY('Edition') AS edition;
```

### 2. 数据库状态

```sql
SELECT name, state_desc, recovery_model_desc
FROM sys.databases
WHERE state_desc != 'ONLINE';
-- 应返回空结果集
```

### 3. 阻塞检查

```sql
SELECT
  blocking.session_id AS blocking_session,
  blocked.session_id AS blocked_session,
  waits.wait_type,
  waits.wait_duration_ms / 1000.0 AS wait_sec
FROM sys.dm_exec_sessions blocking
JOIN sys.dm_exec_requests blocked ON blocking.session_id = blocked.blocking_session_id
JOIN sys.dm_os_waiting_tasks waits ON blocked.session_id = waits.session_id;
-- 非空需立即排查
```

### 4. 磁盘空间

```sql
-- 查看数据库文件大小和增长情况
SELECT
  DB_NAME(database_id) AS db_name,
  name AS logical_name,
  physical_name,
  CAST(size * 8.0 / 1024 / 1024 AS DECIMAL(18,2)) AS size_gb,
  CAST(max_size * 8.0 / 1024 / 1024 AS DECIMAL(18,2)) AS max_size_gb,
  is_percent_growth,
  growth
FROM sys.master_files
ORDER BY size DESC;
```

### 5. 错误日志检查

```bash
# 查看最近错误日志
sqlcmd -S localhost -U SA -P 'YourPass@123' -Q "EXEC xp_readerrorlog 0, 1, N'Error'"

# 或查看日志文件
tail -n 100 /var/opt/mssql/log/errorlog
```

### 6. 备份检查

```sql
-- 查看最近备份时间
SELECT
  database_name,
  MAX(backup_finish_date) AS last_backup,
  DATEDIFF(hour, MAX(backup_finish_date), GETDATE()) AS hours_since_backup
FROM msdb.dbo.backupset
GROUP BY database_name;

-- 检查是否有数据库超过24小时未备份
SELECT name
FROM sys.databases
WHERE name NOT IN (
  SELECT database_name
  FROM msdb.dbo.backupset
  WHERE backup_finish_date > DATEADD(hour, -24, GETDATE())
)
AND state_desc = 'ONLINE'
AND name != 'tempdb';
```

## 每周巡检

### 索引碎片检查

```sql
SELECT
  OBJECT_NAME(object_id) AS table_name,
  name AS index_name,
  avg_fragmentation_in_percent,
  page_count
FROM sys.dm_db_index_physical_stats(DB_ID(), NULL, NULL, NULL, 'LIMITED')
WHERE avg_fragmentation_in_percent > 30
  AND page_count > 1000
ORDER BY avg_fragmentation_in_percent DESC;
-- > 30% 建议重组，> 50% 建议重建
```

### 统计信息检查

```sql
-- 查看过期的统计信息
SELECT
  OBJECT_NAME(s.object_id) AS table_name,
  s.name AS stats_name,
  STATS_DATE(s.object_id, s.stats_id) AS last_updated,
  DATEDIFF(day, STATS_DATE(s.object_id, s.stats_id), GETDATE()) AS days_since_update
FROM sys.stats s
JOIN sys.tables t ON s.object_id = t.object_id
WHERE DATEDIFF(day, STATS_DATE(s.object_id, s.stats_id), GETDATE()) > 7
  AND OBJECT_NAME(s.object_id) IS NOT NULL
ORDER BY days_since_update DESC;
```

### 作业历史检查

```sql
-- 查看失败的 SQL Agent 作业
SELECT
  j.name AS job_name,
  h.run_date,
  h.run_time,
  h.run_status,
  h.message
FROM msdb.dbo.sysjobs j
JOIN msdb.dbo.sysjobhistory h ON j.job_id = h.job_id
WHERE h.run_status = 0  -- 0=失败
  AND h.run_date >= CONVERT(int, CONVERT(varchar, GETDATE()-7, 112))
ORDER BY h.run_date DESC, h.run_time DESC;
```

## 告警阈值

| 指标 | 警告 | 严重 |
|------|------|------|
| 阻塞时长 | > 30s | > 5min |
| 数据库离线 | 1个 | 2个+ |
| 备份延迟 | > 24h | > 48h |
| 索引碎片率 | > 30% | > 50% |
| 磁盘使用率 | > 75% | > 90% |
| 错误日志/小时 | > 10 | > 50 |
""",
    },
]
