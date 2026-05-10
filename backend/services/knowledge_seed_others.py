"""Redis / ClickHouse / StarRocks / Doris / TiDB / OceanBase / openGauss / DM8 知识库内置文档"""

REDIS_ARTICLES = [
    {
        "section_slug": "install",
        "title": "Redis 7.0 安装与配置",
        "summary": "源码编译安装 Redis 7.0，含 systemd 服务配置",
        "tags": "安装,Linux,源码,systemd",
        "content": """# Redis 7.0 安装与配置

## 源码编译安装

```bash
# 安装依赖
sudo yum install -y gcc make tcl

# 下载并编译
wget https://download.redis.io/redis-stable.tar.gz
tar xzf redis-stable.tar.gz
cd redis-stable
make
sudo make install

# 创建配置目录
sudo mkdir -p /etc/redis /var/lib/redis /var/log/redis
sudo cp redis.conf /etc/redis/
```

## 关键配置（redis.conf）

```ini
# 绑定地址
bind 0.0.0.0
port 6379

# 密码
requirepass Redis@Pass123

# 持久化
save 900 1
save 300 10
save 60 10000
rdbcompression yes
rdbchecksum yes

# AOF
appendonly yes
appendfsync everysec

# 内存限制
maxmemory 2gb
maxmemory-policy allkeys-lru

# 日志
logfile /var/log/redis/redis.log

# 数据目录
dir /var/lib/redis
```

## systemd 服务

```bash
sudo cp utils/systemd-redis_server.service /etc/systemd/system/redis.service
sudo systemctl daemon-reload
sudo systemctl enable --now redis
```

## Docker 快速部署

```bash
docker run -d \
  --name redis7 \
  -p 6379:6379 \
  -e REDIS_PASSWORD=Redis@Pass123 \
  -v /data/redis:/data \
  --restart unless-stopped \
  redis:7.0 \
  redis-server --requirepass Redis@Pass123 --appendonly yes
```
""",
    },
    {
        "section_slug": "admin",
        "title": "Redis 持久化与备份",
        "summary": "RDB 快照、AOF 日志、混合持久化策略及备份方案",
        "tags": "备份,持久化,RDB,AOF",
        "content": """# Redis 持久化与备份

## RDB（快照）

```bash
# 手动触发快照
redis-cli -a Redis@Pass123 BGSAVE

# 查看最后保存时间
redis-cli -a Redis@Pass123 LASTSAVE

# RDB 文件位置
# /var/lib/redis/dump.rdb
```

## AOF（追加日志）

```bash
# 重写 AOF 文件（压缩）
redis-cli -a Redis@Pass123 BGREWRITEAOF

# AOF 文件位置
# /var/lib/redis/appendonly.aof
```

## 混合持久化（Redis 4.0+ 推荐）

```ini
# redis.conf
aof-use-rdb-preamble yes
```

## 备份策略

```bash
#!/bin/bash
BACKUP_DIR="/data/redis_backup"
DATE=$(date +%Y%m%d_%H%M%S)
mkdir -p $BACKUP_DIR

# 触发 RDB
redis-cli -a Redis@Pass123 BGSAVE
sleep 5

# 复制 RDB 文件
cp /var/lib/redis/dump.rdb $BACKUP_DIR/dump_$DATE.rdb

# 保留最近7天
find $BACKUP_DIR -name "dump_*.rdb" -mtime +7 -delete
echo "[$DATE] Redis 备份完成" >> /var/log/redis_backup.log
```

## 主从复制

```bash
# 从库配置
replicaof 192.168.1.10 6379
masterauth Redis@Pass123

# 查看复制状态
redis-cli -a Redis@Pass123 INFO replication
```

## 哨兵模式（Sentinel）

```bash
# sentinel.conf
sentinel monitor mymaster 192.168.1.10 6379 2
sentinel auth-pass mymaster Redis@Pass123
sentinel down-after-milliseconds mymaster 5000
sentinel failover-timeout mymaster 60000
```
""",
    },
    {
        "section_slug": "sql",
        "title": "Redis 常用运维命令",
        "summary": "键值操作、数据结构、性能监控、内存分析命令",
        "tags": "运维,命令,数据结构,性能",
        "content": """# Redis 常用运维命令

## 连接与基本信息

```bash
# 连接
redis-cli -h localhost -p 6379 -a Redis@Pass123

# 查看信息
INFO
INFO memory
INFO replication
INFO stats
INFO clients

# 查看配置
CONFIG GET maxmemory
CONFIG GET requirepass

# 修改运行时配置
CONFIG SET maxmemory 4gb
```

## 键操作

```bash
# 查看所有键（生产环境慎用）
KEYS *

# 安全扫描
SCAN 0 MATCH user:* COUNT 100

# 查看键类型
TYPE mykey

# 查看 TTL
TTL mykey
PTTL mykey

# 设置过期时间
EXPIRE mykey 3600
EXPIREAT mykey 1704067200

# 删除键
DEL mykey
UNLINK mykey   # 异步删除（推荐大键）

# 重命名
RENAME oldkey newkey
```

## 数据结构操作

```bash
# String
SET user:1:name "张三"
GET user:1:name
INCR counter
INCRBY counter 5
MSET key1 val1 key2 val2
MGET key1 key2

# Hash
HSET user:1 name "张三" age 25 city "北京"
HGET user:1 name
HGETALL user:1
HINCRBY user:1 age 1

# List
LPUSH queue task1
RPUSH queue task2
LRANGE queue 0 -1
LPOP queue
LLEN queue

# Set
SADD tags:1 redis mysql
SMEMBERS tags:1
SISMEMBER tags:1 redis
SINTER tags:1 tags:2

# Sorted Set
ZADD leaderboard 100 "player1" 200 "player2"
ZRANGE leaderboard 0 -1 WITHSCORES
ZREVRANGE leaderboard 0 9 WITHSCORES
ZINCRBY leaderboard 50 "player1"

# Bitmap
SETBIT online:20240101 100 1
GETBIT online:20240101 100
BITCOUNT online:20240101
```

## 性能与内存

```bash
# 慢查询日志
SLOWLOG GET 10
SLOWLOG LEN
SLOWLOG RESET

# 内存分析
MEMORY DOCTOR
MEMORY USAGE mykey
MEMORY STATS

# 查看大键
redis-cli --bigkeys

# 查看热键
redis-cli --hotkeys

# 性能测试
redis-benchmark -h localhost -p 6379 -a Redis@Pass123 -n 100000 -c 50
```

## 事务

```bash
MULTI
SET key1 val1
INCR counter
EXEC

# 或取消
MULTI
SET key1 val1
DISCARD
```
""",
    },
    {
        "section_slug": "monitor",
        "title": "Redis 日常巡检手册",
        "summary": "Redis 生产环境每日/每周巡检项目与关键指标",
        "tags": "巡检,监控,内存,复制,性能",
        "content": """# Redis 日常巡检手册

## 每日巡检

### 1. 服务可用性

```bash
redis-cli -a Redis@Pass123 PING
# 应返回 PONG
```

### 2. 内存使用

```bash
redis-cli -a Redis@Pass123 INFO memory
```

关键指标：
- `used_memory`：当前内存使用量
- `used_memory_rss`：操作系统视角内存（含碎片）
- `used_memory_peak`：峰值内存
- `maxmemory`：配置上限
- `mem_fragmentation_ratio`：碎片率（> 1.5 需关注）

```bash
# 内存使用率
redis-cli -a Redis@Pass123 EVAL "
  local info = redis.call('INFO', 'memory')
  local used = tonumber(string.match(info, 'used_memory:(%d+)'))
  local max = tonumber(string.match(info, 'maxmemory:(%d+)'))
  if max > 0 then
    return tostring(math.floor(used / max * 100)) .. '%'
  else
    return 'unlimited'
  end
" 0
```

### 3. 连接数

```bash
redis-cli -a Redis@Pass123 INFO clients
# connected_clients < maxclients * 0.8
```

### 4. 复制状态（主从架构）

```bash
redis-cli -a Redis@Pass123 INFO replication
# 从库：master_link_status: up
# 从库：master_last_io_seconds_ago < 10
```

### 5. 慢查询

```bash
redis-cli -a Redis@Pass123 SLOWLOG GET 20
# 关注 duration > 10000（10ms）的查询
```

### 6. 键空间统计

```bash
redis-cli -a Redis@Pass123 INFO keyspace
# db0:keys=10000,expires=8000,avg_ttl=3600000
```

## 每周巡检

### 大键扫描

```bash
redis-cli -a Redis@Pass123 --bigkeys
# 关注 type 为 list/hash/set/zset 且 size 很大的键
```

### 持久化检查

```bash
# RDB 最后保存时间
redis-cli -a Redis@Pass123 LASTSAVE
# 与当前时间差应 < 1小时（如果配置了 save）

# AOF 重写状态
redis-cli -a Redis@Pass123 INFO persistence
# aof_last_bgrewrite_status: ok
# rdb_last_bgsave_status: ok
```

## 告警阈值

| 指标 | 警告 | 严重 |
|------|------|------|
| 内存使用率 | > 70% | > 90% |
| 碎片率 | > 1.5 | > 2.0 |
| 连接数使用率 | > 70% | > 90% |
| 复制延迟 | > 5s | > 30s |
| 慢查询/分钟 | > 10 | > 50 |
| 磁盘使用率 | > 75% | > 90% |
""",
    },
    {
        "section_slug": "install",
        "title": "Redis 主从复制部署与原理",
        "summary": "Redis 主从复制架构、SYNC/PSYNC原理、一主多从部署、读写分离配置与故障切换",
        "tags": "主从,复制,读写分离,高可用,Sentinel",
        "content": """# Redis 主从复制部署与原理

---

## 一、复制架构与原理

### 1.1 主从复制架构

```
┌─────────────────────────────────────────┐
│              主节点（Master）             │
│         192.168.1.10:6379                │
│  接收所有写请求 → 同步给所有从节点         │
└──────────────────┬──────────────────────┘
                   │ TCP复制流
        ┌──────────┼──────────┐
        ▼          ▼          ▼
   ┌─────────┐ ┌─────────┐ ┌─────────┐
   │从节点1  │ │从节点2  │ │从节点3  │
   │ 6380   │ │ 6381   │ │ 6382   │
   │只读     │ │只读     │ │只读     │
   └─────────┘ └─────────┘ └─────────┘
```

### 1.2 复制流程（SYNC → PSYNC）

Redis 主从复制经历了两个阶段：

#### 完整同步（Full Sync）

```
从节点连接主节点 → 主节点 BGSAVE 生成 RDB → 发送给从节点 → 从节点加载
适用于：初次同步、主节点重启后、从节点重启后
```

**流程细节：**
1. 从节点发送 `PSYNC ? -1`（首次不知道 run_id）
2. 主节点执行 `BGSAVE`，同时用 buffer 记录新命令（replication buffer）
3. RDB 完成后，主节点发送 `FULLRESYNC <run_id> <offset>`
4. 主节点发送 RDB 文件（通过 socket 流式传输）
5. 传输期间的新命令记录在 replication buffer
6. RDB 发送完毕后，发送 buffer 中积累的命令
7. 从节点加载 RDB，然后执行主节点发来的增量命令

#### 部分同步（Partial Sync，Redis 2.8+）

```
主节点记录 Replication Backlog（环形缓冲区）
从节点断线重连 → 发送 PSYNC <run_id> <offset>
  → 偏移量仍在 backlog 范围内 → 主节点只发送差量命令
  → 超出范围 → 触发完整同步
```

**关键参数：**
```ini
# 复制积压缓冲区大小（默认 1MB）
# 建议： repl-backlog-size 10mb

# 积压缓冲区释放时间（无从节点连接时）
# 建议： repl-backlog-ttl 3600
```

### 1.3 复制偏移量（replication offset）

- 主节点：记录已发送给从节点的字节数
- 从节点：记录已接收的字节数
- `INFO replication`：可查看 `master_repl_offset` 和 `slave_*`

---

## 二、从0到1部署主从集群

### 2.1 节点规划

| 角色 | IP | 端口 | 说明 |
|------|-----|------|------|
| Master | 192.168.1.10 | 6379 | 唯一写入口 |
| Slave1 | 192.168.1.11 | 6379 | 读节点 |
| Slave2 | 192.168.1.12 | 6379 | 读节点 |

### 2.2 Master 配置

```bash
# /etc/redis/redis-master.conf
bind 0.0.0.0
port 6379
daemonize yes
pidfile /var/run/redis_6379.pid
logfile /var/log/redis/redis.log
dir /var/lib/redis

# 密码认证（必须）
requirepass Master@Pass123

# 持久化（RDB + AOF，推荐同时开启）
save 900 1
save 300 10
save 60 10000
appendonly yes
appendfsync everysec
appendfilename "appendonly.aof"

# 复制相关
# 监听本地回环接口复制（生产建议：允许内网复制，禁止公网）
replica-read-only yes

# 启用无磁盘复制（可选，内存充足时）
repl-diskless-sync no
repl-diskless-sync-delay 5

# TCP 参数优化
tcp-backlog 511
timeout 0
tcp-keepalive 300

# 最大内存策略（满时拒绝写入，保留给主从复制）
maxmemory 2gb
maxmemory-policy allkeys-lru
```

### 2.3 Slave 配置（所有从节点相同，只需改 IP）

```bash
# /etc/redis/redis-slave.conf
bind 0.0.0.0
port 6379
daemonize yes
pidfile /var/run/redis_6379.pid
logfile /var/log/redis/redis.log
dir /var/lib/redis

# 密码认证
requirepass Master@Pass123

# 告诉从节点访问主节点的密码
masterauth Master@Pass123

# 指向主节点
replicaof 192.168.1.10 6379

# 只读模式（从 Redis 2.6 起默认开启）
replica-read-only yes

# 复制积压缓冲区（建议 > 10MB）
repl-backlog-size 50mb

# 心跳间隔（默认每 10 秒）
repl-ping-replica-period 10

# 禁用旧版 SYNC，改用 PSYNC2
repl-diskless-sync no
```

### 2.4 启动服务

```bash
# 所有节点
systemctl daemon-reload
systemctl enable redis
systemctl start redis
systemctl status redis

# 验证进程
ps aux | grep redis
netstat -tlnp | grep 6379
```

---

## 三、部署后验证

### 3.1 验证主从状态

```bash
# 在主节点查看复制信息
redis-cli -h 192.168.1.10 -a Master@Pass123 INFO replication

# 期望输出：
# role:master
# connected_slaves:2
# slave0:ip=192.168.1.11,port=6379,state=online,offset=123456,lag=0
# slave1:ip=192.168.1.12,port=6379,state=online,offset=123456,lag=0

# 在从节点查看
redis-cli -h 192.168.1.11 -a Master@Pass123 INFO replication
# 期望输出：
# role:slave
# master_host:192.168.1.10
# master_port:6379
# master_link_status:up
```

### 3.2 功能测试

```bash
# 主节点写入
redis-cli -h 192.168.1.10 -a Master@Pass123 SET site "hello"
redis-cli -h 192.168.1.10 -a Master@Pass123 SET counter 100

# 从节点读取（验证复制）
redis-cli -h 192.168.1.11 -a Master@Pass123 GET site
redis-cli -h 192.168.1.12 -a Master@Pass123 GET counter

# 期望：两边数据一致
```

### 3.3 性能基线

```bash
# 主节点基准测试
redis-benchmark -h 192.168.1.10 -a Master@Pass123 \
  -c 50 -n 100000 -t SET,GET

# 从节点基准测试
redis-benchmark -h 192.168.1.11 -a Master@Pass123 \
  -c 50 -n 100000 -t GET
```

---

## 四、读写分离配置

### 4.1 客户端读写分离（Python）

```python
import redis

# 主节点（写）
master = redis.Redis(
    host='192.168.1.10', port=6379,
    password='Master@Pass123', decode_responses=True
)

# 从节点列表（读）
slaves = [
    redis.Redis(host='192.168.1.11', port=6379,
                 password='Master@Pass123', decode_responses=True),
    redis.Redis(host='192.168.1.12', port=6379,
                 password='Master@Pass123', decode_responses=True),
]

# 简单轮询读
slave_idx = 0

def read(key):
    global slave_idx
    slave = slaves[slave_idx % len(slaves)]
    slave_idx += 1
    return slave.get(key)

def write(key, value):
    return master.set(key, value)

# 使用
write('user:1', 'Alice')
print(read('user:1'))
```

### 4.2 Spring Boot 读写分离

```yaml
# application.yml
spring:
  redis:
    lettuce:
      pool:
        max-active: 50
        max-idle: 20
        min-idle: 5

# 自定义配置：写库 + 读库路由
```

```java
// RedisConfig
@Configuration
public class RedisConfig {

    @Bean
    public LettuceConnectionFactory redisConnectionFactory() {
        // 配置读写分离
        RedisStandaloneConfiguration masterCfg =
            new RedisStandaloneConfiguration("192.168.1.10", 6379);
        masterCfg.setPassword("Master@Pass123");

        // 主从 Lettuce 连接池
        LettuceClientConfiguration clientConfig =
            LettucePoolingClientConfiguration.builder()
                .commandTimeout(Duration.ofMillis(500))
                .build();

        return new LettuceConnectionFactory(masterCfg, clientConfig);
    }
}
```

---

## 五、安全加固

```ini
# /etc/redis/redis-master.conf（主节点）

# 1. 绑定内网 IP
bind 192.168.1.10 127.0.0.1

# 2. 启用密码
requirepass Master@Pass123

# 3. 禁用危险命令
rename-command FLUSHALL ""
rename-command FLUSHDB   ""
rename-command CONFIG     "CONFIG_x7k2m9"
rename-command SHUTDOWN  ""

# 4. 限制物理访问
chmod 700 /var/lib/redis
chown redis:redis /var/lib/redis

# 从节点配置主节点密码
masterauth Master@Pass123
```

---

## 六、主从切换与故障处理

### 6.1 手动切换（提升从节点为主）

```bash
# 场景：主节点需要维护，想把某个从节点提升为主

# 1. 停止主节点
redis-cli -h 192.168.1.10 -a Master@Pass123 DEBUG SLEEP 5 && \
redis-cli -h 192.168.1.10 -a Master@Pass123 SHUTDOWN NOSAVE

# 2. 在 slave1（提升为新主）执行
redis-cli -h 192.168.1.11 -a Master@Pass123 REPLICAOF NO ONE

# 3. 验证新主
redis-cli -h 192.168.1.11 -a Master@Pass123 INFO replication
# role:master

# 4. 让 slave2 指向新主
redis-cli -h 192.168.1.12 -a Master@Pass123 \
  REPLICAOF 192.168.1.11 6379
```

### 6.2 故障自动切换（Sentinel）

> 参考《Redis 哨兵模式（Sentinel）部署》章节，Sentinel 自动完成主从切换。

```bash
# 手动触发 Sentinel 故障转移
redis-cli -p 26379 SENTINEL failover mymaster
```

### 6.3 常见故障排查

| 症状 | 原因 | 解决方案 |
|------|------|------|
| `master_link_status:down` | 网络不通 | 检查防火墙、安全组、bind 配置 |
| 从节点数据不一致 | 复制延迟大 | `repl-backlog-size` 调大，减少大 Key |
| 从节点只同步部分数据 | 网络中断超限 | 调大 backlog 或做增量同步 |
| `READY` 状态延迟 | 从节点正在加载 RDB | 正常等待，关注内存 |
| 复制断开 | 主节点压力大 | 减少大命令，优化持久化策略 |

---

## 七、运维命令速查

```bash
# === 查看状态 ===
INFO replication                   # 主从状态总览
ROLE                               # 当前节点角色
CLIENT LIST TYPE=master            # 查看所有从节点连接
CLIENT LIST TYPE=slave             # 查看主节点连接

# === 主节点操作 ===
REPLICAOF <host> <port>            # 将本节点变为从节点
REPLICAOF NO ONE                   # 将从节点提升为主
REPLCONF ACK <offset>              # 从节点确认已接收

# === 复制调优 ===
CONFIG SET repl-backlog-size 100mb # 动态调整积压缓冲区
CONFIG GET repl-*                   # 查看所有复制相关配置

# === 复制延迟检测 ===
redis-cli -h <slave> -a <pass> INFO replication | grep delay
# 或通过 WATCH 显示
```

---

## 八、与 Sentinel 的关系

```
┌─────────────────────────────────────────────────┐
│              Sentinel 哨兵集群                    │
│         （3节点：26379/26380/26381）              │
└──────────────────┬──────────────────────────────┘
                   │ 监控 + 故障检测 + 通知
         ┌────────┴────────┐
         ▼                 ▼
   ┌──────────┐      ┌──────────┐
   │  Master  │      │  Slave   │
   │  (写)    │◀─────│  (读)    │
   └──────────┘ 复制  └──────────┘
```

**Sentinel 的职责：**
1. **监控**：持续 ping 主从节点，判断是否宕机
2. **自动切换**：主节点故障后，选举新主并通知所有从节点
3. **服务发现**：客户端通过 Sentinel 获取当前主节点地址

**与主从复制的区别：**
- 主从复制是 **数据同步机制**
- Sentinel 是 **高可用解决方案**（建立在主从复制之上）
""",
    },
]

REDIS_CLUSTER_ARTICLES = [
    {
        "section_slug": "install",
        "title": "Redis 哨兵模式（Sentinel）部署",
        "summary": "Redis Sentinel 高可用架构与三节点哨兵集群部署",
        "tags": "哨兵,Sentinel,高可用,故障切换",
        "content": """# Redis 哨兵模式（Sentinel）部署

## Sentinel 架构

Redis Sentinel 提供自动故障检测和 failover 功能，是 Redis 高可用方案之一。

```
                    ┌─────────────┐
                    │   Client    │
                    └──────┬──────┘
                           │
                    ┌──────▼──────┐
                    │  Sentinel   │
                    │  (哨兵集群)  │
                    └──┬──┬──┬────┘
                       │  │  │
              ┌────────┘  │  └────────┐
              ▼           ▼           ▼
        ┌─────────┐ ┌─────────┐ ┌─────────┐
        │Master   │ │ Slave1  │ │ Slave2  │
        │(主节点)  │ │(从节点)  │ │(从节点)  │
        └─────────┘ └─────────┘ └─────────┘
```

## 部署架构

### 节点规划

| 角色 | IP | 端口 | 说明 |
|------|-----|------|------|
| Master | 192.168.1.10 | 6379 | 主节点 |
| Slave1 | 192.168.1.11 | 6379 | 从节点1 |
| Slave2 | 192.168.1.12 | 6379 | 从节点2 |
| Sentinel1 | 192.168.1.10 | 26379 | 哨兵1 |
| Sentinel2 | 192.168.1.11 | 26379 | 哨兵2 |
| Sentinel3 | 192.168.1.12 | 26379 | 哨兵3 |

## 步骤1：配置主从复制

### Master 配置

```ini
# /etc/redis/redis.conf
bind 0.0.0.0
port 6379
daemonize yes
pidfile /var/run/redis_6379.pid
logfile /var/log/redis/redis.log
dir /var/lib/redis
requirepass Master@Pass123

# 持久化
save 900 1
save 300 10
save 60 10000
appendonly yes
appendfsync everysec
```

### Slave 配置

```ini
# /etc/redis/redis.conf
bind 0.0.0.0
port 6379
daemonize yes
pidfile /var/run/redis_6379.pid
logfile /var/log/redis/redis.log
dir /var/lib/redis
requirepass Master@Pass123
masterauth Master@Pass123

replicaof 192.168.1.10 6379
```

## 步骤2：配置 Sentinel

```ini
# /etc/redis/sentinel.conf
port 26379
daemonize yes
pidfile /var/run/redis-sentinel.pid
logfile /var/log/redis/sentinel.log

# 监控的主节点
sentinel monitor mymaster 192.168.1.10 6379 2

# 认证密码
sentinel auth-pass mymaster Master@Pass123

# 故障切换超时
sentinel down-after-milliseconds mymaster 5000
sentinel failover-timeout mymaster 60000

# 并行同步数
sentinel parallel-syncs mymaster 1

# 通知脚本（可选）
sentinel notification-script mymaster /etc/redis/notify.sh
sentinel client-reconfig-script mymaster /etc/redis/reconfig.sh
```

## 步骤3：启动服务

```bash
# 启动 Master
redis-server /etc/redis/redis.conf

# 启动 Slave
redis-server /etc/redis/redis.conf

# 启动 Sentinel（注意：在对应节点上运行）
redis-sentinel /etc/redis/sentinel.conf
# 或
redis-server /etc/redis/sentinel.conf --sentinel
```

## 步骤4：验证部署

```bash
# 检查主从复制状态
redis-cli -h 192.168.1.10 -a Master@Pass123 INFO replication

# 检查 Sentinel 状态
redis-cli -h 192.168.1.10 -p 26379 SENTINEL masters
redis-cli -h 192.168.1.10 -p 26379 SENTINEL get-master-addr-by-name mymaster

# 检查从节点
redis-cli -h 192.168.1.10 -p 26379 SENTINEL slaves mymaster
```

## 客户端连接

```python
import redis
from redis.sentinel import Sentinel

# Sentinel 连接
sentinel = Sentinel([
    ('192.168.1.10', 26379),
    ('192.168.1.11', 26379),
    ('192.168.1.12', 26379)
], socket_timeout=0.1)

# 获取主节点
master = sentinel.master_for('mymaster', password='Master@Pass123')

# 获取从节点（读分离）
slave = sentinel.slave_for('mymaster', password='Master@Pass123')

# 使用
master.set('key', 'value')
value = slave.get('key')
```

```java
// Jedis
JedisSentinelPool pool = new JedisSentinelPool(
    "mymaster",
    Set.of("192.168.1.10:26379", "192.168.1.11:26379", "192.168.1.12:26379"),
    new JedisPoolConfig(),
    3000,
    null,
    "Master@Pass123"
);

Jedis jedis = pool.getResource();
jedis.set("key", "value");
```

## Sentinel 运维命令

```bash
# 查看主节点信息
redis-cli -p 26379 SENTINEL master mymaster

# 查看所有从节点
redis-cli -p 26379 SENTINEL slaves mymaster

# 查看其他 Sentinel
redis-cli -p 26379 SENTINEL sentinels mymaster

# 手动故障转移
redis-cli -p 26379 SENTINEL failover mymaster

# 查看主节点地址
redis-cli -p 26379 SENTINEL get-master-addr-by-name mymaster
```

## Docker Compose 快速部署

```yaml
version: '3.8'
services:
  master:
    image: redis:7.0-alpine
    container_name: redis-master
    ports:
      - "6379:6379"
    command: redis-server --requirepass Master@Pass123 --appendonly yes
    volumes:
      - master-data:/data

  slave1:
    image: redis:7.0-alpine
    container_name: redis-slave1
    ports:
      - "6380:6379"
    command: redis-server --requirepass Master@Pass123 --masterauth Master@Pass123 --replicaof master 6379 --appendonly yes
    depends_on:
      - master

  slave2:
    image: redis:7.0-alpine
    container_name: redis-slave2
    ports:
      - "6381:6379"
    command: redis-server --requirepass Master@Pass123 --masterauth Master@Pass123 --replicaof master 6379 --appendonly yes
    depends_on:
      - master

  sentinel1:
    image: redis:7.0-alpine
    container_name: sentinel1
    ports:
      - "26379:26379"
    command: redis-sentinel --sentinel --sentinel-announce-ip sentinel1 --sentinel-announce-port 26379 --sentinel monitor mymaster master 6379 2 --sentinel auth-pass mymaster Master@Pass123
    depends_on:
      - master
      - slave1
      - slave2

volumes:
  master-data:
```
""",
    },
    {
        "section_slug": "install",
        "title": "Redis Cluster 集群部署（从0到1）",
        "summary": "Redis Cluster 完整安装流程：架构原理、槽分片、6节点部署、验证测试",
        "tags": "集群,Cluster,分片,槽,水平扩展,Gossip",
        "content": """# Redis Cluster 集群部署（从0到1）

---

## 一、Cluster 核心原理

### 1.1 为什么需要 Cluster？

| 方案 | 数据量 | 读写能力 | 故障恢复 | 适用场景 |
|------|--------|----------|----------|----------|
| 单机 | < 10GB | 10万 QPS | 无 | 开发测试 |
| 主从 | < 64GB | 读扩展 | Sentinel 自动 | 中小业务 |
| Cluster | TB 级 | 线性扩展 | 自动故障转移 | 大规模生产 |

### 1.2 槽（Slot）分片机制

```
16384 个槽（slot），均匀分布到所有主节点
Key → CRC16(key) mod 16384 → 槽编号 → 节点

CRC16("user:100") = 1234  →  1234 mod 16384 = 1234  →  槽1234 在 node1
CRC16("user:200") = 20000 → 20000 mod 16384 = 3616  →  槽3616 在 node2
```

**Hash Tag（强制同槽）**：用于支持跨 Key 批量操作（如 MGET、多Key事务）
```
user:{100}:profile   → 取 {100} 计算哈希
user:{100}:settings  → 取 {100} 计算哈希
→ 两个 Key 落在同一槽，可批量操作
```

### 1.3 集群架构图

```
┌──────────────────────────────────────────────────────────────┐
│                      Redis Cluster (3主3从)                   │
│                                                              │
│  ┌────────────┐    ┌────────────┐    ┌────────────┐         │
│  │  node1     │    │  node2     │    │  node3     │         │
│  │ Master     │◀──▶│ Master     │◀──▶│ Master     │         │
│  │Slots:0-5460│    │5461-10922 │    │10923-16383│         │
│  └─────┬──────┘    └─────┬──────┘    └─────┬──────┘         │
│        │ 故障转移         │ 故障转移         │ 故障转移        │
│  ┌─────▼──────┐    ┌─────▼──────┐    ┌─────▼──────┐         │
│  │  node4     │    │  node5     │    │  node6     │         │
│  │ Replica    │    │ Replica    │    │ Replica    │         │
│  └────────────┘    └────────────┘    └────────────┘         │
│                                                              │
│  节点间通过 Gossip 协议通信，传播集群状态                        │
└──────────────────────────────────────────────────────────────┘
```

### 1.4 故障检测与恢复流程

```
1. PFAIL：节点发现另一节点超时（> cluster-node-timeout）
2. FAIL：多数主节点认为该节点 FAIL
3. 从节点发起选举（raft-like 投票）
4. 胜出从节点 → 提升为主节点（接管所有槽）
5. 其他节点更新配置（configEpoch + 槽指派）
6. 原主节点恢复后 → 自动变为新主的从节点
```

---

## 二、节点规划

### 2.1 硬件与拓扑

| 节点 | IP | 主端口 | 集群总线端口 | 角色 |
|------|-----|--------|-------------|------|
| node1 | 192.168.1.10 | 7001 | 17001 | Master |
| node2 | 192.168.1.11 | 7001 | 17001 | Master |
| node3 | 192.168.1.12 | 7001 | 17001 | Master |
| node4 | 192.168.1.10 | 7002 | 17002 | Replica |
| node5 | 192.168.1.11 | 7002 | 17002 | Replica |
| node6 | 192.168.1.12 | 7002 | 17002 | Replica |

> **集群总线端口 = 主端口 + 10000**，用于节点间内部通信（Gossip、故障检测、数据迁移）。

### 2.2 /etc/hosts 配置（所有节点）

```bash
192.168.1.10  node1
192.168.1.11  node2
192.168.1.12  node3
```

---

## 三、系统准备（所有节点）

```bash
# 关闭防火墙（集群节点间需全通）
systemctl stop firewalld
systemctl disable firewalld

# 调整内核参数
echo "vm.overcommit_memory = 1" >> /etc/sysctl.conf
echo "net.core.somaxconn = 1024" >> /etc/sysctl.conf
sysctl -p

# 关闭 THP（Transparent Huge Pages）
echo never > /sys/kernel/mm/transparent_hugepage/enabled
echo never > /sys/kernel/mm/transparent_hugepage/defrag

# 开机持久化
cat >> /etc/rc.local << 'EOF'
echo never > /sys/kernel/mm/transparent_hugepage/enabled
echo never > /sys/kernel/mm/transparent_hugepage/defrag
EOF
chmod +x /etc/rc.d/rc.local

# 创建 Redis 用户和目录
useradd -M -s /sbin/nologin redis || true
mkdir -p /data/redis/cluster/{7001,7002}
mkdir -p /var/log/redis
chown -R redis:redis /data/redis /var/log/redis
chmod 755 /data/redis/cluster
```

---

## 四、配置文件模板

### 4.1 主节点配置（端口 7001）

```ini
# /data/redis/cluster/7001/redis.conf
bind 0.0.0.0
port 7001
daemonize yes
pidfile /var/run/redis_7001.pid
logfile /var/log/redis/cluster-7001.log
dir /data/redis/cluster/7001

# 内存与持久化
maxmemory 4gb
maxmemory-policy allkeys-lru
appendonly yes
appendfilename "appendonly-7001.aof"
appendfsync everysec
rdbcompression yes
rdbchecksum yes

# Cluster 核心配置
cluster-enabled yes
cluster-config-file nodes-7001.conf
cluster-node-timeout 15000
cluster-replica-validity-factor 10
cluster-migration-barrier 1          # 从节点最少1个
cluster-require-full-coverage no      # 部分槽不可用时仍可服务

# 认证
requirepass Cluster@Pass123
masterauth Cluster@Pass123

# TCP 优化
tcp-backlog 511
tcp-keepalive 300
```

### 4.2 从节点配置（端口 7002）

```ini
# /data/redis/cluster/7002/redis.conf
# 与 7001 相同，只需改端口和文件名
bind 0.0.0.0
port 7002
daemonize yes
pidfile /var/run/redis_7002.pid
logfile /var/log/redis/cluster-7002.log
dir /data/redis/cluster/7002
maxmemory 4gb
maxmemory-policy allkeys-lru
appendonly yes
appendfilename "appendonly-7002.aof"
cluster-enabled yes
cluster-config-file nodes-7002.conf
cluster-node-timeout 15000
requirepass Cluster@Pass123
masterauth Cluster@Pass123
tcp-backlog 511
tcp-keepalive 300
```

---

## 五、启动所有节点

### 5.1 启动脚本（所有节点）

```bash
# /opt/redis-start-all.sh
#!/bin/bash
for port in 7001 7002; do
    redis-server /data/redis/cluster/$port/redis.conf
done

# 验证
sleep 2
ps aux | grep redis-server | grep -v grep
```

```bash
chmod +x /opt/redis-start-all.sh
/opt/redis-start-all.sh
```

### 5.2 验证单节点启动成功

```bash
# 各节点测试本地连接
redis-cli -h node1 -p 7001 -a Cluster@Pass123 PING
redis-cli -h node1 -p 7002 -a Cluster@Pass123 PING

# 检查集群总线端口
netstat -tlnp | grep -E "7001|17001|7002|17002"
```

---

## 六、创建集群

### 6.1 一键创建（Redis 5.0+ 推荐）

```bash
# 在任意一个节点执行一次即可
redis-cli --cluster create \
  192.168.1.10:7001 \
  192.168.1.11:7001 \
  192.168.1.12:7001 \
  192.168.1.10:7002 \
  192.168.1.11:7002 \
  192.168.1.12:7002 \
  --cluster-replicas 1 \
  -a Cluster@Pass123

# 交互式确认（输入 yes）：
# >>> Performing hash slots allocation on 6 nodes...
# >>> Nodes configuration details
# >>> [192.168.1.10:7001] 槽 0-5460
# >>> [192.168.1.11:7001] 槽 5461-10922
# >>> [192.168.1.12:7001] 槽 10923-16383
# >>> [192.168.1.10:7002] 作为 192.168.1.10:7001 的副本
# >>> ...输入 yes
```

### 6.2 非交互式创建（自动化脚本）

```bash
redis-cli --cluster create \
  192.168.1.10:7001 192.168.1.11:7001 192.168.1.12:7001 \
  192.168.1.10:7002 192.168.1.11:7002 192.168.1.12:7002 \
  --cluster-replicas 1 \
  --cluster-yes \
  -a Cluster@Pass123
```

### 6.3 手动指定槽分配

```bash
# 先创建集群（不分配槽）
redis-cli --cluster create \
  192.168.1.10:7001 192.168.1.11:7001 192.168.1.12:7001 \
  192.168.1.10:7002 192.168.1.11:7002 192.168.1.12:7002 \
  --cluster-yes -a Cluster@Pass123

# 再手动分配槽
redis-cli --cluster add-node \
  192.168.1.10:7001 192.168.1.10:7001 \
  --cluster-slave \
  --cluster-master-id $(redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
    CLUSTER NODES | grep myself | awk '{print $1}')
  -a Cluster@Pass123
```

---

## 七、集群验证

### 7.1 基本状态检查

```bash
# 查看集群信息（任一节点）
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER INFO

# 期望输出：
# cluster_state:ok
# cluster_slots_assigned:16384
# cluster_slots_ok:16384
# cluster_known_nodes:6
# cluster_size:3
# cluster_current_epoch:6
# cluster_my_epoch:1
# cluster_stats_messages_ping_sent:1234
# cluster_stats_messages_pong_sent:1234

# 查看所有节点
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER NODES

# 查看槽分布
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER SLOTS
```

### 7.2 功能测试

```bash
# 写入测试（自动路由到正确节点）
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 SET user:1 "Alice"
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 SET user:2 "Bob"
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 SET user:3 "Charlie"

# 读取测试
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 GET user:1
redis-cli -h 192.168.1.11 -p 7001 -a Cluster@Pass123 GET user:2

# 跨 Key 批量操作（必须用 Hash Tag）
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
  MSET user:{100}:name "Alice" user:{100}:age "25"

# 跨节点 MGET（无 Hash Tag，会报错）
# redis-cli -h 192.168.1.10 -p 7001 MGET user:1 user:2
# -> (error) CROSSSLOT Keys in request don't hash to the same slot
```

### 7.3 性能基准测试

```bash
# 集群压测
redis-benchmark -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
  -c 100 -n 200000 -t SET,GET --cluster

# 对比单节点
redis-benchmark -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
  -c 100 -n 200000 -t SET,GET
```

---

## 八、客户端连接

### 8.1 Python

```python
from redis.cluster import RedisCluster

rc = RedisCluster(
    host='192.168.1.10',
    port=7001,
    password='Cluster@Pass123',
    decode_responses=True,
    skip_full_coverage_check=True,
    max_connections_per_node=32,
)

# 写入（自动路由）
rc.set('name', 'Alice')
rc.set('user:1', 'Bob')

# 读取（自动路由）
print(rc.get('name'))
print(rc.get('user:1'))

# Hash Tag 批量操作
rc.mset({f'user:{uid}:profile': f'Profile_{uid}' for uid in range(1, 101)})
```

### 8.2 Java (Jedis)

```java
Set<HostAndPort> nodes = new HashSet<>();
nodes.add(new HostAndPort("192.168.1.10", 7001));
nodes.add(new HostAndPort("192.168.1.11", 7001));
nodes.add(new HostAndPort("192.168.1.12", 7001));

JedisCluster jedisCluster = new JedisCluster(
    nodes,
    3000,        // timeout
    3,           // max redirects
    3000,        // pool config
    "Cluster@Pass123",
    "Cluster@Pass123"   // client name
);

jedisCluster.set("key", "value");
System.out.println(jedisCluster.get("key"));
```

### 8.3 Go (go-redis)

```go
import "github.com/redis/go-redis/v9"

rdb := redis.NewClusterClient(&redis.ClusterOptions{
    Addrs:    []string{"192.168.1.10:7001", "192.168.1.11:7001", "192.168.1.12:7001"},
    Password: "Cluster@Pass123",
    PoolSize: 32,
})

ctx := context.Background()
rdb.Set(ctx, "key", "value", 0)
val, _ := rdb.Get(ctx, "key").Result()
```

---

## 九、Docker Compose 快速验证

```bash
# docker-compose.yml
version: '3.8'
services:
  redis-node1:
    image: redis:7.0-alpine
    container_name: redis-node1
    ports: ["7001:7001", "17001:17001"]
    command: >
      redis-server
      --port 7001
      --cluster-enabled yes
      --cluster-config-file nodes.conf
      --cluster-node-timeout 5000
      --appendonly yes
      --requirepass Cluster@Pass123
      --masterauth Cluster@Pass123
      --daemonize no
    volumes: [redis1:/data]

  redis-node2:
    image: redis:7.0-alpine
    container_name: redis-node2
    ports: ["7002:7001", "17002:17001"]
    command: >
      redis-server
      --port 7001
      --cluster-enabled yes
      --cluster-config-file nodes.conf
      --cluster-node-timeout 5000
      --appendonly yes
      --requirepass Cluster@Pass123
      --masterauth Cluster@Pass123
      --daemonize no
    volumes: [redis2:/data]

  redis-node3:
    image: redis:7.0-alpine
    container_name: redis-node3
    ports: ["7003:7001", "17003:17001"]
    command: >
      redis-server
      --port 7001
      --cluster-enabled yes
      --cluster-config-file nodes.conf
      --cluster-node-timeout 5000
      --appendonly yes
      --requirepass Cluster@Pass123
      --masterauth Cluster@Pass123
    volumes: [redis3:/data]

  redis-node4:
    image: redis:7.0-alpine
    container_name: redis-node4
    ports: ["7004:7001", "17004:17001"]
    command: >
      redis-server --port 7001 --cluster-enabled yes
      --cluster-config-file nodes.conf --cluster-node-timeout 5000
      --appendonly yes --requirepass Cluster@Pass123
      --masterauth Cluster@Pass123
    volumes: [redis4:/data]

  redis-node5:
    image: redis:7.0-alpine
    container_name: redis-node5
    ports: ["7005:7001", "17005:17001"]
    command: >
      redis-server --port 7001 --cluster-enabled yes
      --cluster-config-file nodes.conf --cluster-node-timeout 5000
      --appendonly yes --requirepass Cluster@Pass123
      --masterauth Cluster@Pass123
    volumes: [redis5:/data]

  redis-node6:
    image: redis:7.0-alpine
    container_name: redis-node6
    ports: ["7006:7001", "17006:17001"]
    command: >
      redis-server --port 7001 --cluster-enabled yes
      --cluster-config-file nodes.conf --cluster-node-timeout 5000
      --appendonly yes --requirepass Cluster@Pass123
      --masterauth Cluster@Pass123
    volumes: [redis6:/data]

volumes:
  redis1: redis2: redis3: redis4: redis5: redis6:
```

```bash
docker compose up -d
sleep 3

# 创建集群
docker exec redis-node1 redis-cli --cluster create \
  redis-node1:7001 redis-node2:7001 redis-node3:7001 \
  redis-node4:7001 redis-node5:7001 redis-node6:7001 \
  --cluster-replicas 1 --cluster-yes \
  -a Cluster@Pass123

# 验证
docker exec redis-node1 redis-cli -c -a Cluster@Pass123 \
  -h redis-node1 CLUSTER INFO
```
""",
    },
    {
        "section_slug": "admin",
        "title": "Redis 哨兵与集群运维",
        "summary": "Redis Sentinel 与 Cluster 的日常运维、故障切换、槽迁移操作",
        "tags": "运维,哨兵,集群,故障切换,槽迁移",
        "content": """# Redis 哨兵与集群运维

## Sentinel 运维

### 监控主节点状态

```bash
# 查看所有主节点
redis-cli -p 26379 SENTINEL masters

# 查看指定主节点详情
redis-cli -p 26379 SENTINEL master mymaster

# 查看所有从节点
redis-cli -p 26379 SENTINEL slaves mymaster

# 查看 Sentinel 列表
redis-cli -p 26379 SENTINEL sentinels mymaster
```

### 手动故障转移

```bash
# 触发故障转移
redis-cli -p 26379 SENTINEL failover mymaster

# 故障转移后的变化：
# 1. 原主节点变为从节点
# 2. 优先级最高的从节点升级为主节点
# 3. 其他从节点指向新主节点
# 4. Sentinel 集群更新配置
```

### Sentinel 配置动态调整

```bash
# 动态修改监控参数
redis-cli -p 26379 SENTINEL set mymaster down-after-milliseconds 10000
redis-cli -p 26379 SENTINEL set mymaster failover-timeout 120000

# 修改后所有 Sentinel 自动同步
```

### Sentinel 日志分析

```bash
# Sentinel 日志位置
tail -f /var/log/redis/sentinel.log

# 关键事件
# +sdown: 主观下线
# +odown: 客观下线
# +failover-triggered: 触发故障转移
# +failover-state-reconf-slaves: 重新配置从节点
# +slave-reconf-in-progress: 从节点重新配置中
# +slave-reconf-done: 从节点配置完成
# +failover-end: 故障转移完成
# +switch-master: 切换主节点
```

## Cluster 运维

### 集群状态检查

```bash
# 查看集群信息
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER INFO

# 关键状态：
# cluster_state: ok (正常) / fail (不可用)
# cluster_slots_assigned: 16384 (已分配槽数)
# cluster_slots_ok: 16384 (正常槽数)
# cluster_size: 3 (主节点数)
# cluster_known_nodes: 6 (已知节点数)

# 查看节点列表
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER NODES

# 输出格式：
# <node_id> <ip:port> <flags> <master> <ping-sent> <pong-recv> <config-epoch> <link-state> <slot> <slot> ...
# 标志：m=master, s=slave, myself, fail, ...
```

### 槽操作

```bash
# 查看槽分配
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER SLOTS

# 查看指定槽的键
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER GETKEYSINSLOT 1000 10

# 给节点分配槽
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER ADDSLOTS 5000 5001 5002

# 迁移槽（在线迁移）
redis-cli -p 7001 -a Cluster@Pass123 \
  --cluster import <source_node> \
  --cluster from <source_node>:7001 \
  --cluster to <target_node>:7001 \
  --cluster slots 5000-6000
```

### 节点管理

```bash
# 添加主节点
redis-cli --cluster add-node \
  192.168.1.13:7001 \
  192.168.1.10:7001 \
  -a Cluster@Pass123

# 添加从节点
redis-cli --cluster add-node \
  192.168.1.13:7002 \
  192.168.1.10:7001 \
  --cluster-slave \
  --cluster-master-id <master_node_id> \
  -a Cluster@Pass123

# 删除节点（需先迁移走槽）
redis-cli --cluster del-node \
  192.168.1.10:7001 \
  <node_id> \
  -a Cluster@Pass123

# 设置节点为另一个主节点的从节点
redis-cli -h <node_ip> -p <port> -a Cluster@Pass123 \
  CLUSTER REPLICATE <master_node_id>
```

### 槽迁移流程

```bash
# 1. 确认源节点槽
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
  CLUSTER NODES | grep master

# 2. 使用 redis-cli 迁移（交互式）
redis-cli --cluster reshard 192.168.1.10:7001 -a Cluster@Pass123

# How many slots do you want to move (from 1 to 16384)? 1000
# What is the receiving node ID? <target_node_id>
# Source node #1: <source_node_id>
# Source node #2: done

# 3. 自动迁移并重平衡
redis-cli --cluster rebalance \
  192.168.1.10:7001 \
  -a Cluster@Pass123 \
  --cluster-weight node1=1.0 \
  --cluster-weight node2=1.0 \
  --cluster-weight node3=0.8
```

## 故障处理

### 节点故障

```bash
# 1. 检查故障节点
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER NODES
# 标记 fail 的节点

# 2. 如果是从节点故障
# - 等待自动恢复（如果能恢复）
# - 或添加新的从节点

# 3. 如果是主节点故障
# - Sentinel/Cluster 自动选举从节点升级
# - 故障转移完成后，故障节点标记为 fail
# - 修复后重新加入集群

# 4. 重新加入节点
# a) 清理节点数据
redis-cli -h 192.168.1.10 -p 7001 FLUSHALL
redis-cli -h 192.168.1.10 -p 7001 CLUSTER RESET

# b) 重启 Redis
sudo systemctl restart redis

# c) 确认节点加入集群
redis-cli -h 192.168.1.10 -p 7001 CLUSTER NODES
```

### 集群不可用（分片失效）

```bash
# 如果多数主节点 down，集群不可用

# 1. 检查所有节点状态
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER INFO

# 2. 如果少数节点正常，可强制修复
# 使用 redis-cli --cluster fix
redis-cli --cluster fix 192.168.1.10:7001 -a Cluster@Pass123

# 3. 紧急恢复：手动分配槽
redis-cli -h <working_node> -p 7001 -a Cluster@Pass123 \
  CLUSTER ADDSLOTS 0 1 2 3 ... 16383
```

### 数据不一致

```bash
# 检查从节点复制状态
redis-cli -h 192.168.1.11 -p 7001 -a Cluster@Pass123 INFO replication

# 查看主从复制偏移量差
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 INFO replication
# master_repl_offset
# 查看从节点的 slave_read_repl_offset

# 如果差距太大，可能是网络问题或从节点过慢
# 可以考虑重新同步从节点
redis-cli -h <slave_ip> -p <port> -a Cluster@Pass123 \
  CLUSTER RESET soft
# 然后重启
```

## 性能调优

### 内存优化

```bash
# 查看内存使用
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 INFO memory

# 设置最大内存
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
  CONFIG SET maxmemory 8gb

# 设置内存淘汰策略
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
  CONFIG SET maxmemory-policy allkeys-lru
```

### 连接优化

```bash
# 查看连接数
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 INFO clients

# 设置最大连接数
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
  CONFIG SET maxclients 10000
```

### 持久化优化

```bash
# 查看持久化状态
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 INFO persistence

# AOF 重写
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 BGREWRITEAOF

# RDB 快照
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 BGSAVE
```
""",
    },
    {
        "section_slug": "sql",
        "title": "Redis 性能优化指南",
        "summary": "Redis 内存优化、命令优化、客户端优化及性能监控",
        "tags": "性能优化,内存,命令,客户端,监控",
        "content": """# Redis 性能优化指南

## 内存优化

### 内存使用分析

```bash
# 查看内存详情
redis-cli INFO memory

# 关键指标：
# used_memory: Redis 内部内存使用
# used_memory_rss: OS 分配的内存（含碎片）
# mem_fragmentation_ratio: 碎片率
# maxmemory: 最大内存限制
# mem_clients_normal: 客户端占用

# 内存诊断
redis-cli MEMORY DOCTOR

# 查看单个键内存
redis-cli DEBUG OBJECT mykey
# 或者使用 MEMORY USAGE
redis-cli MEMORY USAGE mykey

# 查看大键
redis-cli --bigkeys
redis-cli --scan --pattern '*' | head -100 | xargs -L1 redis-cli DEBUG OBJECT
```

### 内存碎片处理

```bash
# 查看碎片率
redis-cli INFO memory | grep mem_fragmentation_ratio
# > 1.5 需要处理

# 主动整理内存（4.0+）
redis-cli MEMORY PURGE

# 如果碎片率持续过高，考虑：
# 1. 重启 Redis（最有效）
# 2. 调整 active-defrag 配置
redis-cli CONFIG SET activedefrag yes
redis-cli CONFIG SET active-defrag-ignore-bytes 100mb
redis-cli CONFIG SET active-defrag-threshold-lower 10
redis-cli CONFIG SET active-defrag-threshold-upper 100
```

### 键过期策略

```bash
# 设置过期时间
SET key value EX 3600        # 1小时
SET key value PX 3600000    # 毫秒
SETEX key 3600 value

# 随机过期（避免同时过期）
# 给过期时间加随机偏移
TTL key
EXPIREAT key $(($(date +%s) + 3600 + RANDOM % 600))

# 查看过期键统计
redis-cli INFO keyspace
```

## 命令优化

### 高耗时命令

```bash
# 开启慢查询日志
redis-cli CONFIG SET slowlog-log-slower-than 1000
redis-cli CONFIG SET slowlog-max-len 128

# 查看慢查询
redis-cli SLOWLOG GET 10

# 结果格式：
# 1) 1) (integer) 10
#    2) (integer) 1704067200  # 时间戳
#    3) (integer) 5000         # 耗时（微秒）
#    4) 1) "SMEMBERS"
#       2) "mybigset"
```

### 避免大键操作

```bash
# 禁止在生产环境使用
KEYS *                    # 禁止！阻塞服务器
FLUSHDB / FLUSHALL        # 禁止！删除所有数据
BGREWRITEAOF (频繁)       # 谨慎使用

# 使用 SCAN 替代 KEYS
redis-cli --scan --pattern 'user:*' | head -100

# 使用 SSCAN/HSCAN/ZSCAN 遍历大集合
redis-cli SSCAN bigset 0 COUNT 100
```

### 批量操作

```bash
# 使用 Pipeline
redis-cli --pipe << EOF
SET key1 val1
SET key2 val2
GET key1
MGET key1 key2 key3
EOF

# 或使用原生 Pipeline
# Python
pipe = r.pipeline()
pipe.set('key1', 'value1')
pipe.set('key2', 'value2')
pipe.get('key1')
pipe.execute()

# Lua 脚本（原子操作）
redis-cli EVAL "
  local key = KEYS[1]
  local val = redis.call('GET', key)
  redis.call('DEL', key)
  return val
" 1 mykey
```

### 最佳实践

```bash
# 1. 使用短键名
# 不推荐：user:123:profile:name
# 推荐：u:123:pn

# 2. 合理选择数据结构
# 计数器 → String (INCR)
# 用户信息 → Hash
# 关注列表 → Set
# 排行榜 → Sorted Set

# 3. 使用连接池
# Python
pool = redis.ConnectionPool(host='localhost', port=6379, max_connections=10)
r = redis.Redis(connection_pool=pool)

# 4. 读多写少场景使用从节点
# Python
from redis import Redis
master = Redis(host='master')
slaves = [Redis(host='slave1'), Redis(host='slave2')]
read_from_slave = random.choice(slaves)
```

## 数据结构选择

### String vs Hash

```bash
# 用户对象 - String 方式
MSET user:1:name "张三" user:1:age "25" user:1:city "北京"
MGET user:1:name user:1:age user:1:city

# 用户对象 - Hash 方式（更节省内存）
HSET user:1 name "张三" age "25" city "北京"
HGETALL user:1
HGET user:1 name

# 测试内存占用
redis-cli DEBUG STRLEN user:1:name
redis-cli DEBUG OBJECT ENCODING user:1
```

### List vs Set

```bash
# 标签 - Set（自动去重）
SADD tags:article:1 redis mongodb mysql
SISMEMBER tags:article:1 redis
SINTER tags:article:1 tags:article:2  # 交集

# 队列 - List（FIFO）
LPUSH queue task1
RPUSH queue task2
BRPOP queue 0  # 阻塞弹出
```

### Sorted Set 排行榜

```bash
# 创建排行榜
ZADD leaderboard 100 "player1"
ZADD leaderboard 200 "player2"
ZADD leaderboard 150 "player3"

# 获取排名
ZREVRANK leaderboard "player1"  # 0 = 第一名

# 获取 Top N
ZREVRANGE leaderboard 0 9 WITHSCORES

# 增加分数
ZINCRBY leaderboard 50 "player1"

# 按分数范围查询
ZRANGEBYSCORE leaderboard 100 200
```

## 客户端优化

### 连接池配置

```python
# Python redis-py
pool = redis.ConnectionPool(
    host='192.168.1.10',
    port=6379,
    password='Pass@123',
    max_connections=50,      # 最大连接数
    socket_timeout=5,        # 超时
    socket_connect_timeout=5,
    decode_responses=True,   # 自动解码
    retry_on_timeout=True,  # 超时重试
)
r = redis.Redis(connection_pool=pool)
```

```java
// Jedis
JedisPoolConfig config = new JedisPoolConfig();
config.setMaxTotal(50);
config.setMaxIdle(20);
config.setMinIdle(5);
config.setTestOnBorrow(true);
config.setTestOnReturn(true);
config.setTestWhileIdle(true);
config.setBlockWhenExhausted(true);
config.setMaxWaitMillis(5000);

JedisPool pool = new JedisPool(
    config,
    "192.168.1.10",
    6379,
    3000,
    "Pass@123"
);
```

### Pipeline vs Transaction

```python
# Pipeline（提高吞吐量）
pipe = r.pipeline(transaction=False)
for i in range(1000):
    pipe.set(f'key:{i}', f'value:{i}')
pipe.execute()  # 一次发送，一次返回

# Transaction（保证原子性）
pipe = r.pipeline(transaction=True)
pipe.set('key1', 'value1')
pipe.set('key2', 'value2')
pipe.execute()  # 保证所有命令在一个事务中执行

# Watch（乐观锁）
with r.pipeline() as pipe:
    while True:
        try:
            pipe.watch('balance')
            balance = int(pipe.get('balance'))
            if balance >= amount:
                pipe.multi()
                pipe.decrby('balance', amount)
                pipe.incrby('balance_received', amount)
                pipe.execute()
                break
            else:
                pipe.unwatch()
                break
        except redis.WatchError:
            continue  # 键被修改，重试
```

## 性能监控

### 关键指标

```bash
# 1. QPS
redis-cli INFO stats | grep instantaneous
# instantaneous_ops_per_sec: 每秒操作数

# 2. 内存
redis-cli INFO memory | grep -E 'used_memory|maxmemory|mem_fragmentation'

# 3. 连接
redis-cli INFO clients
# connected_clients: 当前连接数
# blocked_clients: 阻塞客户端数

# 4. 持久化
redis-cli INFO persistence
# aof_last_write_status: AOF 写入状态
# rdb_last_bgsave_status: RDB 保存状态

# 5. 复制
redis-cli INFO replication
# role: master/slave
# connected_slaves: 从节点数
# master_repl_offset: 主节点复制偏移
```

### 持续监控

```bash
# 使用 MONITOR（临时抓包）
redis-cli MONITOR | head -100

# 使用 redis-cron 监控
# * * * * * redis-cli INFO | grep ops >> /var/log/redis-ops.log

# 使用 Prometheus + redis_exporter
# docker run -d --name redis-exporter -p 9121:9121 \
#   -v /etc/redis-exporter/redis.conf:/redis-exporter/redis.conf \
#   oliver006/redis_exporter --redis.addr=redis://192.168.1.10:6379 \
#   --redis.password=Pass@123
```

### 基准测试

```bash
# 基础性能测试
redis-benchmark -h 192.168.1.10 -p 6379 -a Pass@123

# 指定命令测试
redis-benchmark -h 192.168.1.10 -p 6379 -a Pass@123 \
  -c 50 -n 100000 -t SET,GET

# Pipeline 测试
redis-benchmark -h 192.168.1.10 -p 6379 -a Pass@123 \
  -c 50 -n 100000 -P 10  # 10个命令打包

# 延迟测试
redis-benchmark -h 192.168.1.10 -p 6379 -a Pass@123 \
  --latency
```
""",
    },
    {
        "section_slug": "admin",
        "title": "Redis Cluster 集群运维",
        "summary": "Redis Cluster 故障检测、自动故障转移、槽迁移、在线扩缩容及常见故障排查",
        "tags": "运维,集群,故障转移,槽迁移,扩容,缩容,Gossip",
        "content": """# Redis Cluster 集群运维

---

## 一、节点管理

### 1.1 查看集群状态

```bash
# 集群总览
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER INFO

# 关键状态字段
# cluster_state: ok                    # 正常 / fail
# cluster_slots_assigned: 16384        # 已分配槽
# cluster_slots_ok: 16384              # 正常槽数
# cluster_known_nodes: 6               # 已知节点数
# cluster_size: 3                      # 主节点数
# cluster_current_epoch: 6             # 集群版本号
# cluster_stats_messages_ping_sent: xxx # 心跳包数

# 所有节点详情
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER NODES

# 输出格式：
# node_id role(myself/master/slave)  ip:port  flags  master_id  ping-sent pong-recv config-epoch link-state slot...
# 例：
# abc123  master  192.168.1.10:7001  connected  -  0  12345  67890  5  connected  0-5460
# def456  slave  192.168.1.10:7002  connected  abc123  ...  ...
```

### 1.2 添加新主节点

```bash
# Step 1: 先启动新节点
redis-server /data/redis/cluster/7003/redis.conf

# Step 2: 添加为新主节点
redis-cli --cluster add-node \
  192.168.1.13:7001 \
  192.168.1.10:7001 \
  -a Cluster@Pass123

# 验证
redis-cli -h 192.168.1.13 -p 7001 -a Cluster@Pass123 CLUSTER NODES
```

### 1.3 添加新从节点

```bash
# 先获取主节点 ID
MASTER_ID=$(redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
  CLUSTER NODES | grep 192.168.1.10:7001 | grep master | awk '{print $1}')
echo "主节点ID: $MASTER_ID"

# 添加从节点
redis-cli --cluster add-node \
  192.168.1.13:7002 \
  192.168.1.10:7001 \
  --cluster-slave \
  --cluster-master-id $MASTER_ID \
  -a Cluster@Pass123
```

### 1.4 删除节点

```bash
# 先获取节点 ID
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER NODES

# 如果要删除的是主节点，先将其槽迁出
# 参考「槽迁移」章节

# 删除节点
redis-cli --cluster del-node \
  192.168.1.10:7001 \
  <node_id> \
  -a Cluster@Pass123

# 验证
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER NODES
```

---

## 二、槽（Slot）迁移

### 2.1 迁移原理

```
迁出节点（source）     迁入节点（target）
    槽 5000      →       槽 5000
    [正在迁出]            [正在迁入]

步骤：
1. target 声明接管槽 5000
2. source 将槽5000标记为 MIGRATING（拒绝本节点键请求）
3. source 将键逐个迁移到 target
4. source 将槽5000标记为 IMPORTING（重定向到 target）
5. 通知所有节点更新路由表
6. 槽完全属于 target
```

### 2.2 在线迁移槽（--cluster reshard）

```bash
# 从一个主节点迁移部分槽到另一个主节点
redis-cli --cluster reshard \
  192.168.1.10:7001 \
  -a Cluster@Pass123

# 交互式：
# How many slots do you want to move (from 1 to 16384)? 1000
# What is the receiving node ID? <target_node_id>
# Source node #1: <source_node_id>
# Source node #2: done

# 非交互式迁移
redis-cli --cluster reshard \
  192.168.1.10:7001 \
  --cluster-from <source_node_id> \
  --cluster-to <target_node_id> \
  --cluster-slots 1000 \
  --cluster-yes \
  -a Cluster@Pass123
```

### 2.3 批量迁移多个节点

```bash
# 将 node1 的 5461-10922 全部迁移到 node2
SOURCE_ID=$(redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
  CLUSTER NODES | grep "192.168.1.11:7001" | grep master | awk '{print $1}')
TARGET_ID=$(redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
  CLUSTER NODES | grep "192.168.1.12:7001" | grep master | awk '{print $1}')

redis-cli --cluster reshard \
  192.168.1.10:7001 \
  --cluster-from $SOURCE_ID \
  --cluster-to $TARGET_ID \
  --cluster-slots 5461 \
  --cluster-yes \
  -a Cluster@Pass123
```

### 2.4 自动平衡（rebalance）

```bash
# 重新均衡所有主节点的槽数
redis-cli --cluster rebalance \
  192.168.1.10:7001 \
  --cluster-weight node1=1.0 \
  --cluster-weight node2=1.0 \
  --cluster-weight node3=1.0 \
  --cluster-yes \
  -a Cluster@Pass123
```

---

## 三、故障检测与自动故障转移

### 3.1 故障检测流程

```
节点 A                    节点 B
  │                         │
  │──── PING (15s未响应) ───▶│
  │                         │
  │         ┌───────────────┘
  │         ▼
  │    标记 B 为 PFAIL
  │    (可能失败)
  │         │
  │    广播 PFAIL
  │    给所有节点
  │         │
  │    超过半数主节点
  │    认为 B FAIL
  │         │
  │    标记 B 为 FAIL
  │    广播 FAIL 消息
  │         │
  │    从节点发起选举
  │    (raft-like)
  │         │
  │    从节点胜出
  │    接管 B 的槽
  │    成为新主
```

### 3.2 手动故障转移（主从互换）

```bash
# 场景：主节点需要维护，先将流量切到从节点

# 在从节点执行
redis-cli -h 192.168.1.10 -p 7002 -a Cluster@Pass123 \
  CLUSTER FAILOVER TAKEOVER

# 或平滑切换
redis-cli -h 192.168.1.10 -p 7002 -a Cluster@Pass123 \
  CLUSTER FAILOVER

# 验证
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
  CLUSTER NODES | grep "192.168.1.10"
# 原从节点 7002 应变为 master
```

### 3.3 故障节点重新加入

```bash
# 如果原主节点恢复后想重新加入

# 1. 清理原主节点数据
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 FLUSHALL
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER RESET

# 2. 重启 Redis
sudo systemctl restart redis

# 3. 它会自动作为新主的从节点加入
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
  CLUSTER NODES
```

---

## 四、在线扩容

### 4.1 扩容流程

```
扩容前（3主3从）          扩容后（4主4从）

node1(M)─┬─node4(S)       node1(M)─┬─node4(S)
node2(M)─┼─node5(S)       node2(M)─┼─node5(S)
node3(M)─┴─node6(S)       node3(M)─┴─node6(S)
                               │
                          node7(M)─┬─node8(S)
                          (新增)    (新增)

步骤：
1. 启动新节点（node7:7001, node8:7002）
2. node7 加入集群
3. 槽迁移：node1/node2/node3 各迁出 ~1365 槽给 node7
4. node8 作为 node7 的从节点加入
5. 集群平衡
```

### 4.2 完整扩容示例

```bash
# 1. 启动新节点（192.168.1.14）
redis-server /data/redis/cluster/7001/redis.conf
redis-server /data/redis/cluster/7002/redis.conf

# 2. 添加新主节点
redis-cli --cluster add-node \
  192.168.1.14:7001 \
  192.168.1.10:7001 \
  -a Cluster@Pass123

# 3. 确认当前槽分布
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER SLOTS

# 4. 迁移槽（从现有3个主节点各迁 ~1365 槽到新主节点）
# 1365 = 16384 / 12 = 5461/4 ≈ 1365
# 但实际用 --cluster rebalance 更简单：
redis-cli --cluster rebalance \
  192.168.1.10:7001 \
  --cluster-add-node 192.168.1.14:7001 \
  --cluster-yes \
  -a Cluster@Pass123

# 5. 添加新从节点
redis-cli --cluster add-node \
  192.168.1.14:7002 \
  192.168.1.14:7001 \
  --cluster-slave \
  -a Cluster@Pass123

# 6. 验证
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER INFO
# cluster_size: 4
# cluster_slots_assigned: 16384
```

---

## 五、在线缩容

### 5.1 缩容流程

```
缩容前（4主4从）          缩容后（3主3从）

node1(M)─┬─node4(S)       node1(M)─┬─node4(S)
node2(M)─┼─node5(S)       node2(M)─┼─node5(S)
node3(M)─┴─node6(S)       node3(M)─┴─node6(S)
node7(M)─┴─node8(S)
(待删除)

步骤：
1. 先将 node7 的所有槽迁出（给 node1/node2/node3）
2. 删除 node8 从节点
3. 删除 node7 主节点
```

### 5.2 完整缩容示例

```bash
# 1. 获取 node7 的 node_id
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER NODES
# node7_id  master  192.168.1.14:7001 ...

# 2. 将 node7 的槽全部迁移到 node1
redis-cli --cluster reshard \
  192.168.1.10:7001 \
  --cluster-from node7_id \
  --cluster-to $(redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
    CLUSTER NODES | grep "192.168.1.10:7001" | grep master | awk '{print $1}') \
  --cluster-slots 5461 \
  --cluster-yes \
  -a Cluster@Pass123

# 3. 删除从节点 node8
redis-cli --cluster del-node \
  192.168.1.10:7001 \
  $(redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
    CLUSTER NODES | grep "192.168.1.14:7002" | awk '{print $1}') \
  -a Cluster@Pass123

# 4. 删除主节点 node7
redis-cli --cluster del-node \
  192.168.1.10:7001 \
  node7_id \
  -a Cluster@Pass123

# 5. 停止 Redis 进程
redis-cli -h 192.168.1.14 -p 7001 -a Cluster@Pass123 SHUTDOWN NOSAVE

# 6. 验证
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CLUSTER INFO
# cluster_size: 3
```

---

## 六、配置参数动态调整

```bash
# 动态调整超时时间
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
  CONFIG SET cluster-node-timeout 30000

# 动态调整槽迁移超时
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
  CONFIG SET cluster-migration-barrier 2

# 查看当前配置
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 \
  CONFIG GET cluster-*

# 持久化配置（写入 nodes.conf）
redis-cli -h 192.168.1.10 -p 7001 -a Cluster@Pass123 CONFIG REWRITE
```

---

## 七、监控指标

### 7.1 关键监控指标

| 指标 | 查看方式 | 告警阈值 |
|------|----------|----------|
| cluster_state | CLUSTER INFO | != ok |
| cluster_slots_fail | CLUSTER INFO | > 0 |
| cluster_known_nodes | CLUSTER INFO | 异常减少 |
| cluster_size | CLUSTER INFO | < 预期数 |
| 复制延迟 | INFO replication | > 5s |
| 内存使用 | INFO memory | > maxmemory 80% |
| 节点间延迟 | CLUSTER PING | > 100ms |

### 7.2 Prometheus 监控脚本

```bash
#!/bin/bash
# cluster_monitor.sh — 用 redis_exporter 或原生方式采集

for port in 7001 7002; do
  node="192.168.1.10"
  info=$(redis-cli -h $node -p $port -a Cluster@Pass123 CLUSTER INFO)
  state=$(echo "$info" | grep cluster_state | cut -d: -f2)
  slots_fail=$(echo "$info" | grep cluster_slots_fail | cut -d: -f2)

  echo "redis_cluster_state{node=\"$node:$port\"} $state"
  echo "redis_cluster_slots_fail{node=\"$node:$port\"} $slots_fail"
done
```

---

## 八、常见故障排查

### 8.1 故障排查流程图

```
集群状态异常？
    │
    ├─→ cluster_state:fail
    │       │
    │       ├─→ 多数主节点 down？
    │       │       │ → 检查网络/进程/内存
    │       │       └─→ 恢复主节点
    │       │
    │       └─→ 槽分配不完整？
    │               │ → 运行 redis-cli --cluster fix
    │               └─→ 手动分配槽
    │
    └─→ 单节点 down
            │
            ├─→ 进程挂了？
            │       │ → 重启 Redis
            │       └─→ 检查 OOM
            │
            ├─→ 网络不通？
            │       │ → 检查防火墙/安全组
            │       └─→ 检查路由
            │
            └─→ 从节点未同步？
                    │ → 检查复制延迟
                    └─→ 重同步
```

### 8.2 常见问题与解决方案

| 问题 | 原因 | 解决方案 |
|------|------|----------|
| `CLUSTERDOWN The cluster is down` | 多数主节点不可用 | 恢复主节点或强制修复 |
| 槽分配失败 | 目标节点已有该槽 | 清理目标节点槽 |
| 从节点一直 FAIL | 复制超时 | `replica-read-only yes` + 网络调优 |
| 键迁移卡住 | MIGRATING 状态残留 | `redis-cli --cluster fix` |
| 节点无法加入 | cluster-enabled 未开 | 检查配置文件 |
| 所有写请求报错 MOVED | 槽路由未更新 | 客户端需刷新路由表 |
| `[ERR] Not all 16384 slots are covered` | 有节点未分配槽 | `--cluster check` 并修复 |

### 8.3 修复工具

```bash
# 自动检查并修复集群
redis-cli --cluster check 192.168.1.10:7001 -a Cluster@Pass123

# 自动修复槽分配
redis-cli --cluster fix 192.168.1.10:7001 -a Cluster@Pass123

# 手动分配槽
redis-cli -h <node> -p 7001 -a Cluster@Pass123 \
  CLUSTER ADDSLOTS 0 1 2 3 4

# 手动删除槽（迁出前）
redis-cli -h <node> -p 7001 -a Cluster@Pass123 \
  CLUSTER DELSLOTS 0 1 2 3 4
```

### 8.4 强制集群恢复（紧急）

```bash
# 如果集群彻底崩溃，无法正常恢复
# 1. 收集所有节点的 nodes.conf
# 2. 停止所有节点
for port in 7001 7002; do
  redis-cli -h 192.168.1.10 -p $port -a Cluster@Pass123 SHUTDOWN NOSAVE
done

# 3. 删除所有节点的 nodes.conf
find /data/redis/cluster -name "nodes*.conf" -exec rm -f {} \\;

# 4. 重启所有节点
/opt/redis-start-all.sh

# 5. 重建集群
redis-cli --cluster create \
  192.168.1.10:7001 192.168.1.11:7001 192.168.1.12:7001 \
  192.168.1.10:7002 192.168.1.11:7002 192.168.1.12:7002 \
  --cluster-replicas 1 --cluster-yes -a Cluster@Pass123

# ⚠️ 注意：此操作会丢失未持久化的数据
```

---

## 九、运维命令速查

```bash
# === 集群信息 ===
CLUSTER INFO                    # 集群状态总览
CLUSTER NODES                   # 所有节点详情
CLUSTER SLOTS                   # 槽分布
CLUSTER KEYSLOT <key>           # 查看 key 属于哪个槽

# === 节点操作 ===
CLUSTER MEET <ip> <port>        # 让当前节点认识另一节点
CLUSTER FORGET <node_id>         # 从集群中移除节点
CLUSTER REPLICATE <node_id>      # 将当前节点设为某主节点的从节点
CLUSTER RESET                    # 重置当前节点（慎用）

# === 槽操作 ===
CLUSTER ADDSLOTS <slot> [...]    # 添加槽
CLUSTER DELSLOTS <slot> [...]    # 删除槽
CLUSTER SETSLOT <slot> <state>   # 状态： importing / migrating / stable

# === 故障转移 ===
CLUSTER FAILOVER                 # 从节点发起故障转移
CLUSTER FAILOVER TAKEOVER        # 强制接管（不通知主节点）

# === 批量工具 ===
redis-cli --cluster check <host:port>
redis-cli --cluster fix <host:port>
redis-cli --cluster rebalance <host:port>
redis-cli --cluster reshard <host:port>
redis-cli --cluster add-node <new_host:port> <existing_host:port>
redis-cli --cluster del-node <host:port> <node_id>
```
""",
    },
]

CLICKHOUSE_ARTICLES = [
    {
        "section_slug": "install",
        "title": "ClickHouse 安装与集群部署",
        "summary": "单节点安装与分布式集群配置",
        "tags": "安装,Linux,集群,分布式",
        "content": """# ClickHouse 安装与集群部署

## 单节点安装

```bash
# 添加官方仓库
sudo apt-get install -y apt-transport-https ca-certificates dirmngr
sudo apt-key adv --keyserver hkp://keyserver.ubuntu.com:80 --recv 8919F6BD2B48D754

echo "deb https://packages.clickhouse.com/deb stable main" | sudo tee /etc/apt/sources.list.d/clickhouse.list
sudo apt-get update

# 安装服务端和客户端
sudo apt-get install -y clickhouse-server clickhouse-client

# 启动
sudo systemctl start clickhouse-server
sudo systemctl enable clickhouse-server
```

## 关键文件路径

| 文件 | 路径 |
|------|------|
| 配置文件 | `/etc/clickhouse-server/config.xml` |
| 用户配置 | `/etc/clickhouse-server/users.xml` |
| 数据目录 | `/var/lib/clickhouse/` |
| 日志 | `/var/log/clickhouse-server/` |

## 基本连接

```bash
clickhouse-client --password
# 或
clickhouse-client -u default --password
```

## 分布式集群配置

```xml
<!-- /etc/clickhouse-server/config.d/cluster.xml -->
<yandex>
  <remote_servers>
    <my_cluster>
      <shard>
        <replica>
          <host>node1</host>
          <port>9000</port>
        </replica>
      </shard>
      <shard>
        <replica>
          <host>node2</host>
          <port>9000</port>
        </replica>
      </shard>
    </my_cluster>
  </remote_servers>
</yandex>
```

## 分布式表创建

```sql
-- 本地表
CREATE TABLE orders_local ON CLUSTER my_cluster (
  id UInt64,
  user_id UInt32,
  amount Decimal(18,2),
  created_at DateTime
) ENGINE = MergeTree()
ORDER BY id;

-- 分布式表
CREATE TABLE orders_distributed ON CLUSTER my_cluster AS orders_local
ENGINE = Distributed(my_cluster, default, orders_local, rand());
```

## Docker 快速部署

```bash
docker run -d \
  --name clickhouse \
  -p 8123:8123 -p 9000:9000 \
  -e CLICKHOUSE_PASSWORD=Click@123 \
  -v /data/clickhouse:/var/lib/clickhouse \
  --restart unless-stopped \
  clickhouse/clickhouse-server:latest
```
""",
    },
    {
        "section_slug": "admin",
        "title": "ClickHouse 用户与权限管理",
        "summary": "RBAC 权限模型、用户创建、配额管理",
        "tags": "用户管理,RBAC,配额,权限",
        "content": """# ClickHouse 用户与权限管理

## 创建用户

```sql
-- 创建用户
CREATE USER appuser IDENTIFIED BY 'App@123456';

-- 创建只读用户
CREATE USER readonly IDENTIFIED BY 'Read@123';

-- 创建带配额的查询用户
CREATE USER analyst IDENTIFIED BY 'Analyst@123'
  SETTINGS max_execution_time = 60;
```

## 授权

```sql
-- 授予库级权限
GRANT ALL ON mydb.* TO appuser;

-- 授予只读权限
GRANT SELECT ON mydb.* TO readonly;

-- 授予特定表权限
GRANT SELECT, INSERT ON mydb.orders TO appuser;

-- 授予集群级权限
GRANT ALL ON *.* TO dba;
```

## 查看权限

```sql
SHOW USERS;
SHOW GRANTS FOR appuser;
```

## 撤销权限

```sql
REVOKE INSERT ON mydb.* FROM readonly;
DROP USER olduser;
```

## 配额管理

```sql
-- 创建配额
CREATE QUOTA analyst_quota
  FOR INTERVAL 1 HOUR MAX queries = 100, result_rows = 1000000
  TO analyst;

-- 查看配额使用情况
SHOW QUOTA;
```
""",
    },
    {
        "section_slug": "sql",
        "title": "ClickHouse 常用运维 SQL",
        "summary": "系统表查询、性能分析、数据导入导出",
        "tags": "运维SQL,系统表,性能,导入导出",
        "content": """# ClickHouse 常用运维 SQL

## 系统信息

```sql
-- 版本
SELECT version();

-- 查看所有数据库
SHOW DATABASES;

-- 查看表
SHOW TABLES FROM mydb;

-- 查看表结构
DESCRIBE TABLE mydb.orders;
SHOW CREATE TABLE mydb.orders;

-- 查看表大小
SELECT
  database,
  table,
  formatReadableSize(sum(bytes)) AS size,
  sum(rows) AS rows,
  max(modification_time) AS latest_modification
FROM system.parts
WHERE active AND database = 'mydb'
GROUP BY database, table
ORDER BY sum(bytes) DESC;
```

## 进程与查询

```sql
-- 查看当前查询
SELECT * FROM system.processes;

-- 杀掉查询
KILL QUERY WHERE query_id = 'xxx';

-- 查看查询日志
SELECT * FROM system.query_log
ORDER BY event_time DESC
LIMIT 20;

-- 查看慢查询（> 1秒）
SELECT query, event_time, query_duration_ms / 1000 AS sec
FROM system.query_log
WHERE query_duration_ms > 1000
ORDER BY query_duration_ms DESC
LIMIT 20;
```

## 集群状态

```sql
-- 查看集群配置
SELECT * FROM system.clusters;

-- 查看各节点状态
SELECT * FROM system.metrics;

-- 分布式查询性能
SELECT
  hostName() AS host,
  count() AS cnt
FROM clusterAllReplicas('my_cluster', system.one)
GROUP BY host;
```

## 数据导入导出

```sql
-- 导出 CSV
SELECT * FROM orders INTO OUTFILE '/tmp/orders.csv' FORMAT CSVWithNames;

-- 导入 CSV
INSERT INTO orders FROM INFILE '/tmp/orders.csv' FORMAT CSVWithNames;

-- 导出 Parquet
SELECT * FROM orders INTO OUTFILE '/tmp/orders.parquet' FORMAT Parquet;

-- 从 MySQL 导入（通过 MySQL 引擎）
CREATE TABLE mysql_orders (
  id UInt64, user_id UInt32, amount Float64
) ENGINE = MySQL('mysql_host:3306', 'mydb', 'orders', 'user', 'password');

INSERT INTO orders SELECT * FROM mysql_orders;
```
""",
    },
    {
        "section_slug": "monitor",
        "title": "ClickHouse 日常巡检手册",
        "summary": "ClickHouse 生产环境每日/每周巡检项目",
        "tags": "巡检,监控,集群,性能",
        "content": """# ClickHouse 日常巡检手册

## 每日巡检

### 1. 服务可用性

```bash
curl 'http://localhost:8123/ping'
# 应返回 "Ok."
```

### 2. 查询性能

```sql
-- 查看最近慢查询
SELECT query, query_duration_ms / 1000 AS sec, read_rows, read_bytes
FROM system.query_log
WHERE event_time > now() - INTERVAL 1 HOUR
  AND query_duration_ms > 5000
ORDER BY query_duration_ms DESC;
```

### 3. 磁盘空间

```sql
-- 各表占用空间
SELECT
  database, table,
  formatReadableSize(sum(bytes)) AS size,
  formatReadableSize(sum(data_compressed_bytes)) AS compressed,
  round(sum(data_compressed_bytes) / sum(data_uncompressed_bytes) * 100, 1) AS compression_ratio
FROM system.parts
WHERE active
GROUP BY database, table
ORDER BY sum(bytes) DESC
LIMIT 20;
```

### 4. 复制状态（ReplicatedMergeTree）

```sql
-- 查看复制队列
SELECT * FROM system.replication_queue
WHERE is_currently_executing = 1;

-- 查看复制延迟
SELECT
  database, table,
  is_leader,
  total_replicas,
  active_replicas,
  zookeeper_path
FROM system.replicas
WHERE total_replicas != active_replicas;
```

### 5. 错误日志

```sql
-- 查看错误日志
SELECT * FROM system.text_log
WHERE level = 'Error' AND event_time > now() - INTERVAL 1 HOUR
ORDER BY event_time DESC;
```

## 告警阈值

| 指标 | 警告 | 严重 |
|------|------|------|
| 查询耗时 | > 5s | > 30s |
| 磁盘使用率 | > 75% | > 90% |
| 复制延迟 | > 10s | > 60s |
| 内存使用率 | > 75% | > 90% |
| 错误日志/小时 | > 10 | > 50 |
""",
    },
]

STARROCKS_ARTICLES = [
    {
        "section_slug": "install",
        "title": "StarRocks 集群部署",
        "summary": "FE（前端）和 BE（后端）节点部署，含 Docker 快速启动",
        "tags": "安装,集群,FE,BE,Docker",
        "content": """# StarRocks 集群部署

## 架构说明

StarRocks 采用 MPP 架构，由 FE（Frontend）和 BE（Backend）节点组成：
- **FE**：元数据管理、查询规划、负载均衡
- **BE**：数据存储、查询执行

## Docker 快速部署（单节点）

```bash
# 启动 FE
docker run -d \
  --name starrocks-fe \
  -p 9030:9030 -p 8030:8030 \
  -v /data/starrocks/fe:/opt/starrocks/fe/meta \
  starrocks/allin1-ubuntu:latest

# 或 all-in-one 镜像
docker run -d \
  --name starrocks \
  -p 9030:9030 -p 8030:8030 -p 8040:8040 \
  starrocks/allin1-ubuntu:latest
```

## 连接

```bash
mysql -P 9030 -h 127.0.0.1 -u root --prompt="StarRocks > "
```

## 添加 BE 节点

```sql
-- 在 FE 上执行
ALTER SYSTEM ADD BACKEND "192.168.1.11:9050";
ALTER SYSTEM ADD BACKEND "192.168.1.12:9050";

-- 查看 BE 状态
SHOW PROC '/backends';
-- Alive: true 表示正常
```

## 建表示例

```sql
-- 明细模型
CREATE TABLE orders (
  id BIGINT,
  user_id INT,
  amount DECIMAL(18,2),
  created_at DATETIME
) DUPLICATE KEY(id)
DISTRIBUTED BY HASH(user_id) BUCKETS 10
PROPERTIES ("replication_num" = "3");

-- 聚合模型（预聚合）
CREATE TABLE orders_agg (
  user_id INT,
  dt DATE,
  total_amount SUM(DECIMAL(18,2)),
  order_count BIGINT SUM
) AGGREGATE KEY(user_id, dt)
DISTRIBUTED BY HASH(user_id) BUCKETS 10;
```
""",
    },
    {
        "section_slug": "admin",
        "title": "StarRocks 用户与数据管理",
        "summary": "用户权限、数据导入、备份恢复",
        "tags": "用户管理,数据导入,备份,恢复",
        "content": """# StarRocks 用户与数据管理

## 用户管理

```sql
-- 创建用户
CREATE USER appuser IDENTIFIED BY 'App@123456';

-- 授权
GRANT SELECT ON mydb.* TO appuser;
GRANT ALL PRIVILEGES ON mydb.* TO dba;

-- 查看用户
SHOW USERS;

-- 修改密码
SET PASSWORD FOR appuser = PASSWORD('NewPass@789');

-- 删除用户
DROP USER olduser;
```

## 数据导入

```sql
-- Stream Load（HTTP）
curl --location-trusted -u root: \
  -H "label:load_$(date +%s)" \
  -H "column_separator:," \
  -T data.csv \
  http://localhost:8030/api/db_name/table_name/_stream_load

-- Broker Load（从 HDFS/S3 导入）
LOAD LABEL db1.label1 (
  DATA INFILE("hdfs://host:port/data/*")
  INTO TABLE orders
  FORMAT AS "csv"
)
WITH BROKER "hdfs_broker";

-- 查看导入任务
SHOW LOAD;
```

## 备份与恢复

```sql
-- 快照备份
CREATE REPOSITORY my_repo
WITH BROKER hdfs_broker
ON LOCATION '/backup/starrocks'
PROPERTIES("username" = "hdfs", "password" = "");

-- 创建快照
BACKUP SNAPSHOT mydb.snapshot1
TO my_repo;

-- 恢复快照
RESTORE SNAPSHOT mydb.snapshot1
FROM my_repo;
```
""",
    },
    {
        "section_slug": "sql",
        "title": "StarRocks 常用运维 SQL",
        "summary": "FE/BE 状态、表信息、查询性能分析",
        "tags": "运维SQL,FE,BE,性能",
        "content": """# StarRocks 常用运维 SQL

## 集群状态

```sql
-- 查看 FE 状态
SHOW PROC '/frontends';

-- 查看 BE 状态
SHOW PROC '/backends';
-- 关注：Alive, TabletNum, DataUsedCapacity, AvailCapacity

-- 查看 Broker
SHOW PROC '/brokers';
```

## 表信息

```sql
-- 查看所有表
SHOW TABLES;

-- 查看表结构
DESC orders;
SHOW CREATE TABLE orders;

-- 查看表分布信息
SHOW PARTITIONS FROM orders;

-- 查看 Tablet 分布
SHOW TABLET STATUS FROM orders;
```

## 查询性能

```sql
-- 查看当前查询
SHOW PROCESSLIST;

-- 查看查询 Profile（需要开启）
SET enable_profile = true;
-- 执行查询后
SHOW QUERY PROFILE '/query_id';

-- 查看慢查询
SELECT * FROM information_schema.loads
WHERE create_time > DATE_SUB(NOW(), INTERVAL 1 HOUR);
```

## 数据导入

```sql
-- Stream Load（通过 HTTP）
curl --location-trusted -u root: \
  -H "label:load_$(date +%s)" \
  -H "column_separator:," \
  -T data.csv \
  http://localhost:8030/api/test_db/orders/_stream_load

-- Broker Load（从 HDFS/S3 导入）
LOAD LABEL db1.label1 (
  DATA INFILE("hdfs://host:port/data/*")
  INTO TABLE orders
  FORMAT AS "csv"
)
WITH BROKER "hdfs_broker";
```
""",
    },
    {
        "section_slug": "monitor",
        "title": "StarRocks 日常巡检手册",
        "summary": "StarRocks 生产环境每日/每周巡检项目",
        "tags": "巡检,监控,FE,BE,Tablet",
        "content": """# StarRocks 日常巡检手册

## 每日巡检

### 1. 服务可用性

```bash
mysql -P 9030 -h 127.0.0.1 -u root -e "SHOW PROC '/frontends'"
```

### 2. FE 状态检查

```sql
SHOW PROC '/frontends';
-- IsMaster: true 的节点为 Leader
-- Alive: true 表示正常
```

### 3. BE 状态检查

```sql
SHOW PROC '/backends';
-- 关注字段：
-- Alive: true
-- TabletNum: 各节点应均衡
-- DataUsedCapacity: 磁盘使用
-- AvailCapacity: 剩余空间
```

### 4. 查询性能

```sql
-- 查看当前查询
SHOW PROCESSLIST;

-- 查看慢查询
SELECT * FROM information_schema.loads
WHERE create_time > DATE_SUB(NOW(), INTERVAL 1 HOUR)
ORDER BY load_finish_time DESC;
```

### 5. 数据导入状态

```sql
SHOW LOAD;
-- 关注 State: FINISHED 为成功
-- ErrorMsg: 为空则正常
```

## 每周巡检

### Tablet 均衡检查

```sql
-- 查看各 BE 的 Tablet 数量
SHOW PROC '/backends';
-- 各节点 TabletNum 差异应 < 20%
```

### 副本检查

```sql
-- 查看不健康 Tablet
SHOW PROC '/statistic';
-- 关注 unhealthy tablet 数量，应为 0
```

## 告警阈值

| 指标 | 警告 | 严重 |
|------|------|------|
| BE 离线 | 1个 | 2个+ |
| Tablet 不均衡 | > 20% | > 50% |
| 不健康 Tablet | > 0 | > 10 |
| 磁盘使用率 | > 75% | > 90% |
| 查询耗时 | > 5s | > 30s |
""",
    },
]

DORIS_ARTICLES = [
    {
        "section_slug": "install",
        "title": "Apache Doris 集群部署",
        "summary": "FE、BE 节点部署及 Broker 配置",
        "tags": "安装,集群,FE,BE,Broker",
        "content": """# Apache Doris 集群部署

## 架构说明

Apache Doris 采用 MPP 架构：
- **FE**：Frontend，负责元数据管理和查询规划
- **BE**：Backend，负责数据存储和查询执行
- **Broker**：用于访问外部存储（HDFS、S3 等）

## 二进制安装

```bash
# 下载
wget https://apache-doris-releases.oss-accelerate.aliyuncs.com/apache-doris-2.0.3-bin-x64.tar.gz
tar xzf apache-doris-2.0.3-bin-x64.tar.gz

# 配置 FE
vi fe/conf/fe.conf
# priority_networks = 192.168.1.0/24

# 启动 FE
fe/bin/start_fe.sh --daemon

# 配置 BE
vi be/conf/be.conf
# priority_networks = 192.168.1.0/24

# 启动 BE
be/bin/start_be.sh --daemon
```

## 添加 BE

```bash
mysql -h 127.0.0.1 -P 9030 -u root
```

```sql
ALTER SYSTEM ADD BACKEND "192.168.1.11:9050";
ALTER SYSTEM ADD BACKEND "192.168.1.12:9050";

SHOW PROC '/backends';
```

## 建表示例

```sql
-- 明细模型
CREATE TABLE orders (
  id BIGINT,
  user_id INT,
  amount DECIMAL(18,2),
  created_at DATETIME
)
DUPLICATE KEY(id)
DISTRIBUTED BY HASH(user_id) BUCKETS 10
PROPERTIES ("replication_num" = "3");

-- 聚合模型
CREATE TABLE orders_agg (
  user_id INT,
  dt DATE,
  total_amount SUM(DECIMAL(18,2))
)
AGGREGATE KEY(user_id, dt)
DISTRIBUTED BY HASH(user_id) BUCKETS 10;
```
""",
    },
    {
        "section_slug": "admin",
        "title": "Doris 用户管理与数据导入",
        "summary": "用户权限、数据导入、备份恢复",
        "tags": "用户管理,数据导入,备份,恢复",
        "content": """# Doris 用户管理与数据导入

## 用户管理

```sql
-- 创建用户
CREATE USER appuser IDENTIFIED BY 'App@123456';

-- 授权
GRANT SELECT ON mydb.* TO appuser;
GRANT LOAD_PRIV ON mydb.* TO appuser;
GRANT ALL PRIVILEGES ON *.* TO dba;

-- 查看用户
SHOW USERS;

-- 修改密码
SET PASSWORD FOR appuser = PASSWORD('NewPass@789');

-- 删除用户
DROP USER olduser;
```

## 数据导入

```sql
-- Stream Load（HTTP）
curl --location-trusted -u root: \
  -H "label:load_$(date +%s)" \
  -H "column_separator:," \
  -T data.csv \
  http://fe_host:8030/api/db_name/table_name/_stream_load

-- Broker Load
LOAD LABEL db1.label1 (
  DATA INFILE("hdfs://host:port/data/*")
  INTO TABLE orders
  FORMAT AS "csv"
)
WITH BROKER "hdfs_broker";

-- 查看导入任务
SHOW LOAD;
```

## 备份与恢复

```sql
-- 创建仓库
CREATE REPOSITORY my_repo
WITH BROKER hdfs_broker
ON LOCATION '/backup/doris'
PROPERTIES("username" = "hdfs", "password" = "");

-- 备份
BACKUP SNAPSHOT mydb.snapshot1
TO my_repo;

-- 恢复
RESTORE SNAPSHOT mydb.snapshot1
FROM my_repo;
```
""",
    },
    {
        "section_slug": "sql",
        "title": "Doris 常用运维 SQL",
        "summary": "FE/BE 状态、表信息、数据导入导出",
        "tags": "运维SQL,FE,BE,导入导出",
        "content": """# Doris 常用运维 SQL

## 集群状态

```sql
-- FE 状态
SHOW PROC '/frontends';

-- BE 状态
SHOW PROC '/backends';
-- 关注：Alive, TabletNum, DataUsedCapacity

-- 查看数据库
SHOW DATABASES;

-- 查看表
SHOW TABLES;
DESC orders;
```

## 数据导入

```sql
-- Stream Load（HTTP）
curl --location-trusted -u root: \
  -H "label:load_$(date +%s)" \
  -H "column_separator:," \
  -T data.csv \
  http://fe_host:8030/api/db_name/table_name/_stream_load

-- Broker Load
LOAD LABEL db1.label1 (
  DATA INFILE("hdfs://host:port/data/*")
  INTO TABLE orders
  FORMAT AS "csv"
)
WITH BROKER "hdfs_broker";

-- 查看导入任务
SHOW LOAD;
```

## 查询性能

```sql
-- 当前查询
SHOW PROCESSLIST;

-- 杀掉查询
KILL QUERY query_id;

-- 查看 Profile
SET enable_profile = true;
-- 执行查询后查看
SHOW QUERY PROFILE '/query_id';
```
""",
    },
    {
        "section_slug": "monitor",
        "title": "Doris 日常巡检手册",
        "summary": "Doris 生产环境每日/每周巡检项目",
        "tags": "巡检,监控,FE,BE,Tablet",
        "content": """# Doris 日常巡检手册

## 每日巡检

### 1. FE 状态

```sql
SHOW PROC '/frontends';
-- IsMaster: true 的节点为 Leader
-- Alive: true
```

### 2. BE 状态

```sql
SHOW PROC '/backends';
-- Alive: true
-- TabletNum: 均衡分布
-- DataUsedCapacity: 磁盘使用
```

### 3. 导入任务检查

```sql
SHOW LOAD ORDER BY CreateTime DESC LIMIT 20;
-- State: FINISHED 为成功
-- ErrorMsg: 为空
```

### 4. 当前查询

```sql
SHOW PROCESSLIST;
-- 关注长时间运行的查询
```

## 每周巡检

### Tablet 检查

```sql
-- 查看 Tablet 分布
SHOW TABLET STATUS;

-- 查看不健康 Tablet
SHOW PROC '/statistic';
```

## 告警阈值

| 指标 | 警告 | 严重 |
|------|------|------|
| BE 离线 | 1个 | 2个+ |
| 导入失败率 | > 5% | > 20% |
| 磁盘使用率 | > 75% | > 90% |
| 查询耗时 | > 5s | > 30s |
""",
    },
]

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
Client -> Master (主节点) -> Segment 1
                         -> Segment 2
                         -> ...
                         -> Segment N
```

## 单节点测试环境（Docker）

```bash
docker run -d \
  --name greenplum \
  -p 5432:5432 \
  -e PGPASSWORD=Admin@123 \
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
        "section_slug": "admin",
        "title": "Greenplum 用户与数据管理",
        "summary": "用户权限、VACUUM、ANALYZE、数据分布管理",
        "tags": "用户管理,VACUUM,ANALYZE,分布键",
        "content": """# Greenplum 用户与数据管理

## 用户管理

```sql
-- 创建用户
CREATE USER appuser WITH PASSWORD 'App@123456';

-- 授权
GRANT ALL PRIVILEGES ON DATABASE mydb TO appuser;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO readonly;

-- 查看用户
\\du

-- 修改密码
\\password appuser

-- 删除用户
DROP USER olduser;
```

## VACUUM 与 ANALYZE

```sql
-- 清理死元组
VACUUM my_table;

-- 清理并分析
VACUUM ANALYZE my_table;

-- 完全清理（会锁表）
VACUUM FULL my_table;

-- 仅分析统计信息
ANALYZE my_table;

-- 分析所有表
ANALYZE;
```

## 数据分布检查

```sql
-- 检查数据倾斜
SELECT gp_segment_id, COUNT(*) AS cnt
FROM my_table
GROUP BY gp_segment_id
ORDER BY cnt DESC;

-- 理想状态：各 segment 行数接近

-- 查看表分布策略
SELECT * FROM gp_distribution_policy
WHERE localoid = 'my_table'::regclass;
```

## 扩容与缩容

```bash
# 添加新节点到集群
gpexpand -i /tmp/gpexpand_inputfile

# 重新分布数据
gpexpand -d 60:00:00

# 查看扩容状态
SELECT * FROM gpexpand.status;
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
    {
        "section_slug": "monitor",
        "title": "Greenplum 日常巡检手册",
        "summary": "Greenplum 生产环境每日/每周巡检项目",
        "tags": "巡检,监控,Segment,倾斜,VACUUM",
        "content": """# Greenplum 日常巡检手册

## 每日巡检

### 1. 服务可用性

```bash
pg_isready -h master_host -p 5432
# 应返回 "master_host:5432 - accepting connections"
```

### 2. Segment 状态

```sql
SELECT * FROM gp_segment_configuration;
-- status: u (up) 为正常
-- mode: s (synchronized) 为正常
```

### 3. 数据倾斜检查

```sql
-- 对大表进行倾斜检查
SELECT gp_segment_id, COUNT(*) AS cnt
FROM large_table
GROUP BY gp_segment_id
ORDER BY cnt DESC;
-- 最大/最小比例应 < 1.5
```

### 4. 锁等待

```sql
SELECT * FROM pg_locks WHERE NOT granted;
-- 非空需立即排查
```

## 每周巡检

### VACUUM 检查

```sql
-- 查看需要 VACUUM 的表
SELECT relname, n_dead_tup, n_live_tup,
  ROUND(n_dead_tup * 100.0 / (n_live_tup + n_dead_tup + 1), 1) AS dead_pct
FROM pg_stat_user_tables
WHERE n_dead_tup > 10000
ORDER BY dead_pct DESC;
```

### 统计信息检查

```sql
-- 查看未分析的表
SELECT relname, last_analyze, last_autoanalyze
FROM pg_stat_user_tables
WHERE last_analyze IS NULL AND last_autoanalyze IS NULL
  AND n_live_tup > 1000;
```

## 告警阈值

| 指标 | 警告 | 严重 |
|------|------|------|
| Segment 离线 | 1个 | 2个+ |
| 数据倾斜比 | > 1.5 | > 3.0 |
| dead tuples 占比 | > 20% | > 40% |
| 磁盘使用率 | > 75% | > 90% |
| 锁等待数 | > 5 | > 20 |
""",
    },
]

TIDB_ARTICLES = [
    {
        "section_slug": "install",
        "title": "TiDB 集群部署（TiUP）",
        "summary": "使用 TiUP 工具快速部署 TiDB 集群",
        "tags": "安装,TiUP,集群,PD,TiKV",
        "content": """# TiDB 集群部署（TiUP）

## 架构说明

TiDB 分布式架构：
- **TiDB Server**：SQL 层，无状态，可水平扩展
- **PD（Placement Driver）**：元数据管理、调度
- **TiKV**：分布式 KV 存储
- **TiFlash**：列式存储（OLAP 加速）

## TiUP 安装

```bash
# 安装 TiUP
curl --proto '=https' --tlsv1.2 -sSf https://tiup-mirrors.pingcap.com/install.sh | sh
source ~/.bashrc

# 安装集群组件
tiup cluster
```

## 部署集群

```bash
# 创建拓扑文件
cat > topology.yaml << 'EOF'
global:
  user: "tidb"
  ssh_port: 22
  deploy_dir: "/tidb-deploy"
  data_dir: "/tidb-data"

server_configs:
  tidb:
    log.slow-threshold: 300

pd_servers:
  - host: 192.168.1.10

tikv_servers:
  - host: 192.168.1.11
  - host: 192.168.1.12
  - host: 192.168.1.13

tidb_servers:
  - host: 192.168.1.10

tiflash_servers:
  - host: 192.168.1.14
EOF

# 部署
tiup cluster deploy mycluster v7.5.0 topology.yaml --user root -p

# 启动
tiup cluster start mycluster

# 查看状态
tiup cluster display mycluster
```

## 连接

```bash
mysql -h 192.168.1.10 -P 4000 -u root
```
""",
    },
    {
        "section_slug": "admin",
        "title": "TiDB 用户管理与备份恢复",
        "summary": "用户权限、BR 备份、TiDB Lightning 导入",
        "tags": "用户管理,备份,BR,Lightning",
        "content": """# TiDB 用户管理与备份恢复

## 用户管理

```sql
-- 创建用户
CREATE USER 'appuser'@'%' IDENTIFIED BY 'App@123456';

-- 授权
GRANT SELECT ON mydb.* TO 'appuser'@'%';
GRANT ALL PRIVILEGES ON *.* TO 'dba'@'%';

-- 查看用户
SELECT * FROM mysql.user;

-- 修改密码
ALTER USER 'appuser'@'%' IDENTIFIED BY 'NewPass@789';

-- 删除用户
DROP USER 'olduser'@'%';
```

## BR 备份恢复

```bash
# 全量备份
tiup br backup full \
  --pd "192.168.1.10:2379" \
  --storage "local:///backup/tidb" \
  --ratelimit 128 \
  --log-file backup.log

# 全量恢复
tiup br restore full \
  --pd "192.168.1.10:2379" \
  --storage "local:///backup/tidb" \
  --ratelimit 128
```

## TiDB Lightning 导入

```bash
# 配置 lightning.toml
[lightning]
level = "info"
file = "tidb-lightning.log"

[mydumper]
data-source-dir = "/data/export"

[tikv-importer]
backend = "local"
sorted-kv-dir = "/tmp/sorted-kv"

[tidb]
host = "192.168.1.10"
port = 4000
user = "root"
password = ""

# 执行导入
tiup lightning -config lightning.toml
```
""",
    },
    {
        "section_slug": "sql",
        "title": "TiDB 常用运维 SQL",
        "summary": "集群状态、Region 分布、慢查询、统计信息",
        "tags": "运维SQL,Region,慢查询,统计信息",
        "content": """# TiDB 常用运维 SQL

## 集群信息

```sql
-- 查看 TiDB 版本
SELECT tidb_version();

-- 查看 Store（TiKV）状态
SELECT * FROM information_schema.tikv_store_status;

-- 查看 Region 分布
SELECT * FROM information_schema.tikv_region_status LIMIT 10;

-- 查看热点 Region
SELECT * FROM information_schema.tikv_region_peers
WHERE is_leader = 1
ORDER BY written_bytes DESC LIMIT 20;
```

## 慢查询

```sql
-- 查看慢查询日志
SELECT * FROM information_schema.slow_query
WHERE time > DATE_SUB(NOW(), INTERVAL 1 HOUR)
ORDER BY query_time DESC LIMIT 20;

-- 查看 SQL 执行计划
EXPLAIN ANALYZE SELECT * FROM orders WHERE user_id = 100;
```

## 统计信息

```sql
-- 查看表统计信息
SHOW STATS_META WHERE db_name = 'mydb';

-- 手动收集统计信息
ANALYZE TABLE orders;

-- 查看直方图
SHOW STATS_HISTOGRAMS WHERE table_name = 'orders';
```

## 事务与锁

```sql
-- 查看当前事务
SELECT * FROM information_schema.cluster_processlist;

-- 查看锁等待
SELECT * FROM information_schema.data_lock_waits;

-- 查看死锁
SELECT * FROM information_schema.deadlocks
ORDER BY occurrence_time DESC LIMIT 10;
```
""",
    },
    {
        "section_slug": "monitor",
        "title": "TiDB 日常巡检手册",
        "summary": "TiDB 生产环境每日/每周巡检项目",
        "tags": "巡检,监控,Region,Store,热点",
        "content": """# TiDB 日常巡检手册

## 每日巡检

### 1. 集群状态

```bash
tiup cluster display mycluster
# 所有节点 Status 应为 Up
```

### 2. Store 状态

```sql
SELECT * FROM information_schema.tikv_store_status;
-- state_name: Up 为正常
```

### 3. Region 健康

```sql
-- 查看 Region 分布
SELECT * FROM information_schema.tikv_region_status LIMIT 10;

-- 查看热点 Region
SELECT * FROM information_schema.tikv_region_peers
WHERE is_leader = 1
ORDER BY written_bytes DESC LIMIT 20;
```

### 4. 慢查询

```sql
SELECT * FROM information_schema.slow_query
WHERE time > DATE_SUB(NOW(), INTERVAL 1 HOUR)
ORDER BY query_time DESC LIMIT 20;
```

### 5. 死锁检查

```sql
SELECT * FROM information_schema.deadlocks
ORDER BY occurrence_time DESC LIMIT 10;
```

## 每周巡检

### 统计信息检查

```sql
-- 查看未分析的表
SHOW STATS_META WHERE db_name = 'mydb';
-- modify_count / row_count > 0.1 建议重新分析
```

## 告警阈值

| 指标 | 警告 | 严重 |
|------|------|------|
| TiKV 离线 | 1个 | 2个+ |
| Region 热点 | > 10个 | > 50个 |
| 慢查询/小时 | > 50 | > 200 |
| 死锁/天 | > 10 | > 50 |
| 磁盘使用率 | > 75% | > 90% |
""",
    },
]

OB_ARTICLES = [
    {
        "section_slug": "install",
        "title": "OceanBase 集群部署（OCP）",
        "summary": "通过 OCP 部署 OceanBase 集群的基本流程",
        "tags": "安装,OceanBase,OCP,集群",
        "content": """# OceanBase 集群部署（OCP）

## 架构说明

OceanBase 采用 Share-Nothing 架构：
- **RootService**：集群管理、负载均衡
- **OBServer**：数据存储和查询执行
- **OBProxy**：SQL 路由、连接管理

## OCP 部署（推荐）

```bash
# 1. 准备 OCP 元数据库（MySQL）
# 2. 下载 OCP 安装包
# 3. 配置 config.yaml

# 安装 OCP
./ocp_installer.sh -c config.yaml

# 通过 OCP Web 界面创建 OceanBase 集群
```

## Docker 快速体验

```bash
docker run -d \
  --name oceanbase \
  -p 2881:2881 \
  -e MODE=mini \
  -e OB_ROOT_PASSWORD=Ocean@123 \
  oceanbase/oceanbase-ce
```

## 连接

```bash
mysql -h 127.0.0.1 -P 2881 -u root@sys -pOcean@123 -A
```

## 租户管理

```sql
-- 创建租户
CREATE TENANT IF NOT EXISTS mytenant
  PRIMARY_ZONE='zone1',
  RESOURCE_POOL_LIST=('pool1')
  SET ob_tcp_invited_nodes='%';

-- 创建租户用户
CREATE USER 'appuser' IDENTIFIED BY 'App@123';
GRANT ALL PRIVILEGES ON *.* TO appuser;
```
""",
    },
    {
        "section_slug": "admin",
        "title": "OceanBase 租户与备份管理",
        "summary": "租户管理、数据备份、资源池配置",
        "tags": "租户管理,备份,资源池,OCP",
        "content": """# OceanBase 租户与备份管理

## 租户管理

```sql
-- 创建租户
CREATE TENANT IF NOT EXISTS mytenant
  PRIMARY_ZONE='zone1',
  RESOURCE_POOL_LIST=('pool1')
  SET ob_tcp_invited_nodes='%';

-- 查看租户
SELECT * FROM oceanbase.__all_tenant;

-- 修改租户资源
ALTER TENANT mytenant
  SET VARIABLES ob_tcp_invited_nodes='%',
  SET VARIABLES ob_query_timeout=10000000;

-- 删除租户
DROP TENANT mytenant FORCE;
```

## 资源池管理

```sql
-- 创建资源单元
CREATE RESOURCE UNIT unit1
  MAX_CPU 4, MAX_MEMORY '8G', MAX_IOPS 10000, MAX_DISK_SIZE '100G', MAX_SESSION_NUM 1000;

-- 创建资源池
CREATE RESOURCE POOL pool1
  UNIT = 'unit1',
  UNIT_NUM = 1,
  ZONE_LIST = ('zone1');

-- 查看资源池
SELECT * FROM oceanbase.__all_resource_pool;
```

## 数据备份

```bash
# 通过 OCP 进行全量/增量备份
# 或通过 ob_admin 工具

# 逻辑备份（mysqldump）
mysqldump -h 127.0.0.1 -P 2881 -u root@mytenant -p mydb > backup.sql

# 逻辑恢复
mysql -h 127.0.0.1 -P 2881 -u root@mytenant -p mydb < backup.sql
```
""",
    },
    {
        "section_slug": "sql",
        "title": "OceanBase 常用运维 SQL",
        "summary": "集群状态、租户信息、Zone 管理、性能诊断",
        "tags": "运维SQL,租户,Zone,性能",
        "content": """# OceanBase 常用运维 SQL

## 集群状态

```sql
-- 查看集群状态
SELECT * FROM oceanbase.__all_zone;

-- 查看 OBServer 状态
SELECT * FROM oceanbase.__all_server;
-- 关注：status（ACTIVE）、stop_time、usec_cpu

-- 查看租户列表
SELECT * FROM oceanbase.__all_tenant;

-- 查看 Unit 分布
SELECT * FROM oceanbase.__all_unit;
```

## 性能诊断

```sql
-- 查看 Top SQL
SELECT * FROM oceanbase.__all_virtual_sql_audit
WHERE request_time > date_sub(now(), interval 1 hour)
ORDER BY elapsed_time DESC LIMIT 20;

-- 查看等待事件
SELECT * FROM oceanbase.__all_virtual_session_event
WHERE event != 'idle';

-- 查看锁等待
SELECT * FROM oceanbase.__all_virtual_lock_wait_stat;
```

## 表与索引

```sql
-- 查看表大小
SELECT table_name, data_size, index_size
FROM oceanbase.__all_virtual_table
WHERE tenant_id = 1001;

-- 查看执行计划
EXPLAIN SELECT * FROM orders WHERE user_id = 100;
```
""",
    },
    {
        "section_slug": "monitor",
        "title": "OceanBase 日常巡检手册",
        "summary": "OceanBase 生产环境每日/每周巡检项目",
        "tags": "巡检,监控,租户,Zone,OBServer",
        "content": """# OceanBase 日常巡检手册

## 每日巡检

### 1. 集群状态

```sql
SELECT * FROM oceanbase.__all_zone;
-- status: ACTIVE 为正常
```

### 2. OBServer 状态

```sql
SELECT svr_ip, svr_port, status, usec_cpu, usec_memory
FROM oceanbase.__all_server;
-- status: ACTIVE
-- usec_cpu < 80%
-- usec_memory < 80%
```

### 3. 租户状态

```sql
SELECT tenant_name, locked, compatibility_mode
FROM oceanbase.__all_tenant;
-- locked: 0 为正常
```

### 4. Top SQL

```sql
SELECT sql_id, request_time, elapsed_time, queue_time
FROM oceanbase.__all_virtual_sql_audit
WHERE request_time > date_sub(now(), interval 1 hour)
ORDER BY elapsed_time DESC LIMIT 20;
```

## 每周巡检

### 资源使用

```sql
-- 查看资源池使用情况
SELECT * FROM oceanbase.__all_virtual_resource_pool;

-- 查看 Unit 配置
SELECT * FROM oceanbase.__all_unit_config;
```

## 告警阈值

| 指标 | 警告 | 严重 |
|------|------|------|
| OBServer 离线 | 1个 | 2个+ |
| CPU 使用率 | > 70% | > 90% |
| 内存使用率 | > 75% | > 90% |
| 慢查询/小时 | > 50 | > 200 |
| 磁盘使用率 | > 75% | > 90% |
""",
    },
]

OPENGAUSS_ARTICLES = [
    {
        "section_slug": "install",
        "title": "openGauss 安装与配置",
        "summary": "openGauss 企业级开源数据库的安装与初始化",
        "tags": "安装,openGauss,Linux,国产",
        "content": """# openGauss 安装与配置

## 系统要求

- CentOS 7.6+ / openEuler 20.03+
- 内存 >= 4GB
- 磁盘 >= 100GB

## 安装

```bash
# 创建用户
groupadd dbgroup
useradd -g dbgroup omm
passwd omm

# 下载安装包
wget https://opengauss.obs.cn-south-1.myhuaweicloud.com/5.0.0/x86/openGauss-5.0.0-CentOS-64bit-all.tar.gz

# 解压
mkdir -p /opt/software/openGauss
tar -zxvf openGauss-5.0.0-CentOS-64bit-all.tar.gz -C /opt/software/openGauss

# 安装（单节点）
cd /opt/software/openGauss
./simpleInstall/install.sh -w "Gauss@123" -p 5432
```

## 连接

```bash
su - omm
gsql -d postgres -p 5432
```

## 关键配置

```bash
# 配置文件
/opt/openGauss/data/single_node/postgresql.conf
/opt/openGauss/data/single_node/pg_hba.conf
```

## 创建用户

```sql
CREATE USER appuser WITH PASSWORD 'App@123456';
GRANT ALL PRIVILEGES TO appuser;
```
""",
    },
    {
        "section_slug": "admin",
        "title": "openGauss 用户与备份管理",
        "summary": "用户权限、WDR 报告、逻辑备份",
        "tags": "用户管理,备份,WDR,国产",
        "content": """# openGauss 用户与备份管理

## 用户管理

```sql
-- 创建用户
CREATE USER appuser WITH PASSWORD 'App@123456';

-- 授权
GRANT ALL PRIVILEGES TO appuser;
GRANT SELECT ON myschema.* TO readonly;

-- 查看用户
SELECT * FROM pg_user;

-- 修改密码
ALTER USER appuser WITH PASSWORD 'NewPass@789';

-- 删除用户
DROP USER olduser;
```

## 逻辑备份

```bash
# 全库备份
gs_dumpall -U omm -W Gauss@123 -f /backup/full.sql

# 单库备份
gs_dump -U omm -W Gauss@123 -d mydb -f /backup/mydb.sql

# 恢复
gsql -U omm -d mydb -f /backup/mydb.sql
```

## WDR 报告（Workload Diagnosis Report）

```sql
-- 创建快照
SELECT create_wdr_snapshot();

-- 查看快照列表
SELECT * FROM snapshot.snapshot;

-- 生成 WDR 报告
SELECT generate_wdr_report(begin_snap_id, end_snap_id, 'html');
```

## 参数调优

```sql
-- 查看参数
SHOW shared_buffers;
SHOW max_connections;

-- 修改参数
ALTER SYSTEM SET shared_buffers = '2GB';
ALTER SYSTEM SET max_connections = 500;

-- 重载配置
SELECT pg_reload_conf();
```
""",
    },
    {
        "section_slug": "sql",
        "title": "openGauss 常用运维 SQL",
        "summary": "集群状态、WDR 报告、性能诊断 SQL",
        "tags": "运维SQL,WDR,性能,国产",
        "content": """# openGauss 常用运维 SQL

## 系统信息

```sql
-- 版本
SELECT version();

-- 查看数据库列表
\\l

-- 查看连接
SELECT * FROM pg_stat_activity;

-- 查看锁
SELECT * FROM pg_locks WHERE NOT granted;
```

## WDR 报告（Workload Diagnosis Report）

```sql
-- 创建快照
SELECT create_wdr_snapshot();

-- 查看快照列表
SELECT * FROM snapshot.snapshot;

-- 生成 WDR 报告
SELECT generate_wdr_report(begin_snap_id, end_snap_id, 'html');
```

## 性能诊断

```sql
-- 查看 Top SQL
SELECT * FROM dbe_perf.statement
ORDER BY total_time DESC LIMIT 20;

-- 查看等待事件
SELECT * FROM dbe_perf.wait_events
WHERE wait_status = 'waiting'
ORDER BY total_wait_time DESC;

-- 查看表统计信息
SELECT * FROM pg_stats WHERE tablename = 'orders';
```
""",
    },
    {
        "section_slug": "monitor",
        "title": "openGauss 日常巡检手册",
        "summary": "openGauss 生产环境每日/每周巡检项目",
        "tags": "巡检,监控,WDR,性能,国产",
        "content": """# openGauss 日常巡检手册

## 每日巡检

### 1. 服务可用性

```bash
gs_om -t status
# 应显示 cluster_state: Normal
```

### 2. 连接数

```sql
SELECT COUNT(*) FROM pg_stat_activity;
-- < max_connections * 0.8
```

### 3. 锁等待

```sql
SELECT * FROM pg_locks WHERE NOT granted;
-- 非空需立即排查
```

### 4. 长事务

```sql
SELECT pid, usename, query_start, NOW() - query_start AS duration
FROM pg_stat_activity
WHERE state != 'idle'
  AND NOW() - query_start > INTERVAL '5 minutes';
```

### 5. 慢查询

```sql
SELECT * FROM dbe_perf.statement
WHERE mean_time > 1000
ORDER BY mean_time DESC LIMIT 20;
```

## 每周巡检

### WDR 报告

```sql
-- 创建快照
SELECT create_wdr_snapshot();

-- 生成对比报告（间隔1小时）
SELECT generate_wdr_report(
  (SELECT MAX(snapshot_id) FROM snapshot.snapshot) - 1,
  (SELECT MAX(snapshot_id) FROM snapshot.snapshot),
  'html'
);
```

### 统计信息

```sql
-- 查看未分析的表
SELECT schemaname, tablename, last_analyze, last_autoanalyze
FROM pg_stat_user_tables
WHERE (last_analyze IS NULL AND last_autoanalyze IS NULL)
  AND n_live_tup > 1000;
```

## 告警阈值

| 指标 | 警告 | 严重 |
|------|------|------|
| 连接数使用率 | > 70% | > 90% |
| 长事务 | > 5min | > 30min |
| 锁等待数 | > 5 | > 20 |
| 慢查询/小时 | > 50 | > 200 |
| 磁盘使用率 | > 75% | > 90% |
""",
    },
]

DM8_ARTICLES = [
    {
        "section_slug": "install",
        "title": "达梦 DM8 安装与配置",
        "summary": "达梦数据库 DM8 在 Linux 上的安装与初始化",
        "tags": "安装,达梦,DM8,国产,Linux",
        "content": """# 达梦 DM8 安装与配置

## 系统要求

- Linux 内核 2.6+ / Windows Server 2012+
- 内存 >= 2GB
- 磁盘 >= 50GB

## 安装

```bash
# 创建用户
groupadd dinstall
useradd -g dinstall -m -d /home/dmdba -s /bin/bash dmdba

# 挂载 ISO
mount -o loop dm8_20240116_x86_rh7_64.iso /mnt

# 图形化安装
su - dmdba
cd /mnt
./DMInstall.bin

# 或命令行安装
./DMInstall.bin -i
```

## 创建数据库实例

```bash
# 使用 dminit 创建实例
cd /home/dmdba/dmdbms/bin
./dminit PATH=/home/dmdba/dmdbms/data DB_NAME=DAMENG INSTANCE_NAME=DMSERVER PORT_NUM=5236

# 注册服务
sudo ./dm_service_installer.sh -t dmserver -dm_ini /home/dmdba/dmdbms/data/DAMENG/dm.ini -p DMSERVER

# 启动
systemctl start DmServiceDMSERVER
```

## 连接

```bash
# disql 连接
./disql SYSDBA/SYSDBA@localhost:5236

# 或指定密码
./disql SYSDBA/'"YourPass@123"'@localhost:5236
```

## 关键文件路径

| 文件 | 路径 |
|------|------|
| 配置文件 | `/home/dmdba/dmdbms/data/DAMENG/dm.ini` |
| 控制文件 | `/home/dmdba/dmdbms/data/DAMENG/dm.ctl` |
| 数据文件 | `/home/dmdba/dmdbms/data/DAMENG/*.DBF` |
| 日志 | `/home/dmdba/dmdbms/data/DAMENG/*.log` |
""",
    },
    {
        "section_slug": "admin",
        "title": "达梦 DM8 用户与备份管理",
        "summary": "用户权限、表空间管理、逻辑备份与恢复",
        "tags": "用户管理,备份,表空间,国产",
        "content": """# 达梦 DM8 用户与备份管理

## 用户管理

```sql
-- 创建用户
CREATE USER appuser IDENTIFIED BY 'App@123456';

-- 授权
GRANT DBA TO appuser;
GRANT RESOURCE TO appuser;

-- 查看用户
SELECT * FROM dba_users;

-- 修改密码
ALTER USER appuser IDENTIFIED BY 'NewPass@789';

-- 删除用户
DROP USER olduser;
```

## 表空间管理

```sql
-- 创建表空间
CREATE TABLESPACE ts_app DATAFILE 'ts_app.dbf' SIZE 100 AUTOEXTEND ON NEXT 10 MAXSIZE 1000;

-- 查看表空间
SELECT * FROM v$tablespace;

-- 查看数据文件
SELECT * FROM v$datafile;

-- 查看表空间使用率
SELECT
  t.name AS tablespace_name,
  d.total_size * d.page_size / 1024 / 1024 AS total_mb,
  d.free_size * d.page_size / 1024 / 1024 AS free_mb,
  ROUND((d.total_size - d.free_size) * 100.0 / d.total_size, 2) AS used_pct
FROM v$tablespace t
JOIN v$datafile d ON t.id = d.group_id;
```

## 备份与恢复

```bash
# 全库备份（disql 中执行）
BACKUP DATABASE FULL TO '/backup/full.bak';

# 增量备份
BACKUP DATABASE INCREMENT TO '/backup/incr.bak';

# 表空间备份
BACKUP TABLESPACE ts_app TO '/backup/ts_app.bak';

# 恢复
RESTORE DATABASE FROM '/backup/full.bak';
RECOVER DATABASE FROM '/backup/full.bak';
```

## 逻辑备份（dexp/dimp）

```bash
# 导出
./dexp USERID=SYSDBA/SYSDBA@localhost:5236 DIRECTORY=/backup FILE=exp.dmp FULL=Y

# 导入
./dimp USERID=SYSDBA/SYSDBA@localhost:5236 DIRECTORY=/backup FILE=exp.dmp FULL=Y
```
""",
    },
    {
        "section_slug": "sql",
        "title": "达梦 DM8 常用运维 SQL",
        "summary": "表空间、用户、锁、性能诊断等常用 SQL",
        "tags": "运维SQL,表空间,用户,锁,国产",
        "content": """# 达梦 DM8 常用运维 SQL

## 系统信息

```sql
-- 版本
SELECT * FROM v$version;

-- 数据库状态
SELECT * FROM v$instance;

-- 查看数据库信息
SELECT * FROM v$database;
```

## 表空间管理

```sql
-- 查看表空间
SELECT * FROM v$tablespace;

-- 查看数据文件
SELECT * FROM v$datafile;

-- 查看表空间使用率
SELECT
  t.name AS tablespace_name,
  d.total_size * d.page_size / 1024 / 1024 AS total_mb,
  d.free_size * d.page_size / 1024 / 1024 AS free_mb,
  ROUND((d.total_size - d.free_size) * 100.0 / d.total_size, 2) AS used_pct
FROM v$tablespace t
JOIN v$datafile d ON t.id = d.group_id;
```

## 用户与权限

```sql
-- 创建用户
CREATE USER appuser IDENTIFIED BY 'App@123456';

-- 授权
GRANT DBA TO appuser;
GRANT RESOURCE TO appuser;

-- 查看用户
SELECT * FROM dba_users;

-- 查看权限
SELECT * FROM dba_sys_privs WHERE grantee = 'APPUSER';
```

## 锁与等待

```sql
-- 查看锁
SELECT * FROM v$lock WHERE blocked = 1;

-- 查看等待事件
SELECT * FROM v$system_event ORDER BY total_waits DESC;

-- 查看当前 SQL
SELECT * FROM v$sessions WHERE state = 'ACTIVE';
```

## 性能诊断

```sql
-- 查看慢 SQL（需开启 SQL 日志）
SELECT * FROM v$sql_history ORDER BY exec_time DESC LIMIT 20;

-- 查看表统计信息
SELECT * FROM dba_tables WHERE owner = 'APPUSER';

-- 收集统计信息
DBMS_STATS.GATHER_TABLE_STATS('APPUSER', 'ORDERS');
```
""",
    },
    {
        "section_slug": "monitor",
        "title": "达梦 DM8 日常巡检手册",
        "summary": "达梦 DM8 生产环境每日/每周巡检项目",
        "tags": "巡检,监控,表空间,锁,国产",
        "content": """# 达梦 DM8 日常巡检手册

## 每日巡检

### 1. 服务可用性

```bash
# 检查服务状态
systemctl status DmServiceDMSERVER

# 或查询实例状态
echo "SELECT status FROM v\$instance;" | ./disql SYSDBA/SYSDBA@localhost:5236
```

### 2. 表空间使用率

```sql
SELECT
  t.name AS tablespace_name,
  ROUND((d.total_size - d.free_size) * 100.0 / d.total_size, 2) AS used_pct
FROM v$tablespace t
JOIN v$datafile d ON t.id = d.group_id
ORDER BY used_pct DESC;
-- used_pct > 80% 需关注
```

### 3. 锁等待

```sql
SELECT * FROM v$lock WHERE blocked = 1;
-- 非空需立即排查
```

### 4. 会话状态

```sql
SELECT COUNT(*) AS total_sessions,
  SUM(CASE WHEN state = 'ACTIVE' THEN 1 ELSE 0 END) AS active_sessions
FROM v$sessions;
```

### 5. 慢 SQL

```sql
SELECT * FROM v$sql_history
WHERE exec_time > 1000
ORDER BY exec_time DESC LIMIT 20;
```

## 每周巡检

### 备份检查

```bash
# 检查备份文件
ls -lh /backup/
# 确保最近7天内有备份
```

### 统计信息

```sql
-- 查看未收集统计信息的表
SELECT owner, table_name, last_analyzed
FROM dba_tables
WHERE last_analyzed IS NULL
  AND owner NOT IN ('SYS', 'SYSDBA', 'SYSTEM');
```

## 告警阈值

| 指标 | 警告 | 严重 |
|------|------|------|
| 表空间使用率 | > 80% | > 95% |
| 锁等待数 | > 5 | > 20 |
| 活跃会话数 | > 500 | > 800 |
| 慢查询/小时 | > 50 | > 200 |
| 磁盘使用率 | > 75% | > 90% |
""",
    },
]
