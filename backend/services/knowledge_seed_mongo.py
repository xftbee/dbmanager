"""MongoDB 知识库内置文档"""

MONGO_ARTICLES = [
    {
        "section_slug": "install",
        "title": "MongoDB 6.0 安装（Linux）",
        "summary": "通过官方仓库安装 MongoDB 6.0 社区版",
        "tags": "安装,Linux,yum,apt",
        "content": """# MongoDB 6.0 安装（Linux）

## CentOS / RHEL

```bash
# 添加 MongoDB 仓库
cat > /etc/yum.repos.d/mongodb-org-6.0.repo << 'EOF'
[mongodb-org-6.0]
name=MongoDB Repository
baseurl=https://repo.mongodb.org/yum/redhat/$releasever/mongodb-org/6.0/x86_64/
gpgcheck=1
enabled=1
gpgkey=https://www.mongodb.org/static/pgp/server-6.0.asc
EOF

# 安装
sudo yum install -y mongodb-org

# 启动
sudo systemctl start mongod
sudo systemctl enable mongod
```

## Ubuntu / Debian

```bash
# 添加 GPG 密钥和仓库
wget -qO - https://www.mongodb.org/static/pgp/server-6.0.asc | sudo apt-key add -
echo "deb [ arch=amd64,arm64 ] https://repo.mongodb.org/apt/ubuntu focal/mongodb-org/6.0 multiverse" | sudo tee /etc/apt/sources.list.d/mongodb-org-6.0.list
sudo apt update
sudo apt install -y mongodb-org

# 启动
sudo systemctl start mongod
sudo systemctl enable mongod
```

## 关键文件路径

| 文件 | 路径 |
|------|------|
| 配置文件 | `/etc/mongod.conf` |
| 数据目录 | `/var/lib/mongodb` |
| 日志文件 | `/var/log/mongodb/mongod.log` |

## 基本安全配置

```bash
# 1. 启用认证（mongod.conf）
security:
  authorization: enabled

# 2. 创建管理员用户
mongosh
```

```javascript
use admin
db.createUser({
  user: "admin",
  pwd: "Admin@123456",
  roles: [
    { role: "userAdminAnyDatabase", db: "admin" },
    { role: "dbAdminAnyDatabase", db: "admin" },
    { role: "readWriteAnyDatabase", db: "admin" }
  ]
})

// 3. 重启后使用认证连接
mongosh -u admin -p --authenticationDatabase admin
```

## Docker 快速部署

```bash
docker run -d \\
  --name mongo6 \\
  -p 27017:27017 \\
  -e MONGO_INITDB_ROOT_USERNAME=admin \\
  -e MONGO_INITDB_ROOT_PASSWORD=Admin@123456 \\
  -v /data/mongo:/data/db \\
  --restart unless-stopped \\
  mongo:6.0
```
""",
    },
    {
        "section_slug": "admin",
        "title": "MongoDB 用户与权限管理",
        "summary": "基于角色的访问控制（RBAC）配置与管理",
        "tags": "用户管理,RBAC,角色,认证",
        "content": """# MongoDB 用户与权限管理

## 创建数据库用户

```javascript
use mydb

db.createUser({
  user: "appuser",
  pwd: "App@123456",
  roles: [
    { role: "readWrite", db: "mydb" }
  ]
})

// 只读用户
db.createUser({
  user: "reader",
  pwd: "Read@123",
  roles: [
    { role: "read", db: "mydb" }
  ]
})
```

## 内置角色

| 角色 | 说明 |
|------|------|
| `read` | 读权限 |
| `readWrite` | 读写权限 |
| `dbAdmin` | 数据库管理（索引、统计等） |
| `dbOwner` | 数据库所有者（包含所有权限） |
| `userAdmin` | 用户管理 |
| `clusterAdmin` | 集群管理 |
| `backup` | 备份权限 |
| `restore` | 恢复权限 |

## 查看用户

```javascript
use admin
db.system.users.find().pretty()

// 查看当前数据库用户
use mydb
db.getUsers()
```

## 修改密码

```javascript
db.changeUserPassword("appuser", "NewPass@789")
```

## 删除用户

```javascript
db.dropUser("olduser")
```

## 连接字符串

```
mongodb://appuser:App@123456@localhost:27017/mydb

// 带副本集
mongodb://user:pass@host1:27017,host2:27017,host3:27017/mydb?replicaSet=rs0

// SSL 连接
mongodb://user:pass@host:27017/mydb?ssl=true&sslCAFile=/path/ca.pem
```
""",
    },
    {
        "section_slug": "admin",
        "title": "MongoDB 备份与恢复",
        "summary": "mongodump / mongorestore 逻辑备份，文件系统快照",
        "tags": "备份,恢复,mongodump,mongorestore",
        "content": """# MongoDB 备份与恢复

## mongodump 逻辑备份

```bash
# 备份整个实例
mongodump --uri="mongodb://admin:Admin@123456@localhost:27017" --out=/backup/mongo_$(date +%Y%m%d)

# 备份指定数据库
mongodump --uri="mongodb://admin:Admin@123456@localhost:27017/mydb" --out=/backup/

# 备份指定集合
mongodump --uri="mongodb://admin:Admin@123456@localhost:27017/mydb" --collection=orders --out=/backup/

# 压缩备份
mongodump --uri="mongodb://admin:Admin@123456@localhost:27017" --gzip --archive=/backup/full.gz
```

## mongorestore 恢复

```bash
# 恢复整个实例
mongorestore --uri="mongodb://admin:Admin@123456@localhost:27017" /backup/mongo_20240101/

# 从压缩文件恢复
mongorestore --uri="mongodb://admin:Admin@123456@localhost:27017" --gzip --archive=/backup/full.gz

# 恢复指定集合
mongorestore --uri="mongodb://admin:Admin@123456@localhost:27017" --collection=orders /backup/mydb/orders.bson
```

## 定时备份脚本

```bash
#!/bin/bash
BACKUP_DIR="/data/mongo_backup"
DATE=$(date +%Y%m%d_%H%M%S)
mkdir -p $BACKUP_DIR

mongodump --uri="mongodb://admin:Admin@123456@localhost:27017" \\
  --gzip --archive=$BACKUP_DIR/full_$DATE.gz

find $BACKUP_DIR -name "*.gz" -mtime +7 -delete
echo "[$DATE] MongoDB 备份完成" >> /var/log/mongo_backup.log
```

## 文件系统快照（LVM / EBS）

```bash
# 1. 锁定写入
mongosh --eval "db.fsyncLock()"

# 2. 创建 LVM 快照
sudo lvcreate --size 10G --snapshot --name mongo_snap /dev/vg0/mongo

# 3. 解锁
mongosh --eval "db.fsyncUnlock()"

# 4. 挂载快照并复制数据
sudo mkdir -p /mnt/snap
sudo mount /dev/vg0/mongo_snap /mnt/snap
sudo cp -a /mnt/snap/* /backup/mongo/
sudo umount /mnt/snap
sudo lvremove -y /dev/vg0/mongo_snap
```
""",
    },
    {
        "section_slug": "sql",
        "title": "MongoDB 常用运维命令",
        "summary": "连接、CRUD、聚合、索引、复制集状态查询",
        "tags": "运维,CRUD,聚合,索引,复制集",
        "content": """# MongoDB 常用运维命令

## 连接与基本操作

```javascript
// 连接
mongosh "mongodb://admin:Admin@123456@localhost:27017/admin"

// 切换数据库
use mydb

// 查看数据库列表
show dbs

// 查看集合列表
show collections

// 查看当前数据库统计
db.stats()
```

## CRUD 操作

```javascript
// 插入
db.orders.insertOne({ user_id: 1, amount: 100, status: "paid", created_at: new Date() })
db.orders.insertMany([
  { user_id: 2, amount: 200, status: "pending" },
  { user_id: 3, amount: 150, status: "paid" }
])

// 查询
db.orders.find({ status: "paid" }).limit(10)
db.orders.find({ amount: { $gte: 100 } }).sort({ created_at: -1 })
db.orders.findOne({ _id: ObjectId("...") })

// 更新
db.orders.updateOne(
  { _id: ObjectId("...") },
  { $set: { status: "shipped" } }
)

// 删除
db.orders.deleteOne({ _id: ObjectId("...") })
db.orders.deleteMany({ status: "cancelled" })
```

## 聚合管道

```javascript
// 按状态统计金额
db.orders.aggregate([
  { $match: { created_at: { $gte: new Date("2024-01-01") } } },
  { $group: {
      _id: "$status",
      total: { $sum: "$amount" },
      count: { $sum: 1 }
  }},
  { $sort: { total: -1 } }
])

// 关联查询（$lookup）
db.orders.aggregate([
  { $lookup: {
      from: "users",
      localField: "user_id",
      foreignField: "_id",
      as: "user"
  }}
])
```

## 索引管理

```javascript
// 创建索引
db.orders.createIndex({ user_id: 1 })
db.orders.createIndex({ status: 1, created_at: -1 })
db.orders.createIndex({ email: 1 }, { unique: true })

// 复合索引
db.orders.createIndex({ user_id: 1, status: 1, created_at: -1 })

// 文本索引
db.articles.createIndex({ title: "text", content: "text" })

// 查看索引
db.orders.getIndexes()

// 删除索引
db.orders.dropIndex("user_id_1")

// 查看查询是否走索引
db.orders.find({ user_id: 1 }).explain("executionStats")
```

## 复制集状态

```javascript
// 查看复制集状态
rs.status()

// 查看主节点信息
rs.isMaster()

// 查看复制延迟
rs.printSecondaryReplicationInfo()

// 查看操作日志大小
rs.printReplicationInfo()
```

## 性能诊断

```javascript
// 当前操作
db.currentOp()

// 杀掉慢操作
db.killOp(12345)

// 查看 profiler（需开启）
db.system.profile.find().sort({ ts: -1 }).limit(10)

// 开启 profiler
db.setProfilingLevel(1, { slowms: 100 })
```
""",
    },
    {
        "section_slug": "monitor",
        "title": "MongoDB 日常巡检手册",
        "summary": "MongoDB 生产环境每日/每周巡检项目",
        "tags": "巡检,监控,复制集,性能",
        "content": """# MongoDB 日常巡检手册

## 每日巡检

### 1. 服务可用性

```bash
mongosh --eval "db.adminCommand('ping')"
# 应返回 { ok: 1 }
```

### 2. 复制集健康（复制集架构）

```javascript
rs.status()
// 检查：
// - 所有成员 stateStr 应为 PRIMARY / SECONDARY / ARBITER
// - 无成员 stateStr 为 RECOVERING / STARTUP / UNKNOWN
// - 主节点 health: 1
```

### 3. 复制延迟

```javascript
rs.printSecondaryReplicationInfo()
// 延迟应 < 10 秒，> 30 秒需关注
```

### 4. 连接数

```javascript
db.serverStatus().connections
// current < available * 0.8 为正常
```

### 5. 内存使用

```javascript
db.serverStatus().mem
// resident 应 < 系统内存的 80%
```

### 6. 慢查询

```javascript
db.system.profile.find().sort({ ts: -1 }).limit(20)
// 关注 millis > 100 的查询
```

## 每周巡检

### 索引健康

```javascript
// 查看未使用索引（需运行一段时间）
db.orders.aggregate([
  { $indexStats: {} },
  { $match: { accesses.ops: { $lt: 10 } } }
])

// 查看集合大小
db.orders.stats()
// 关注 size / storageSize 比例，过大说明碎片多
```

### Oplog 检查

```javascript
rs.printReplicationInfo()
// oplog 应能覆盖至少 24 小时的写入
```

## 告警阈值

| 指标 | 警告 | 严重 |
|------|------|------|
| 复制延迟 | > 10s | > 60s |
| 连接数使用率 | > 70% | > 90% |
| 内存使用率 | > 75% | > 90% |
| 慢查询/小时 | > 50 | > 200 |
| 磁盘使用率 | > 75% | > 90% |
""",
    },
]

MONGO_CLUSTER_ARTICLES = [
    {
        "section_slug": "install",
        "title": "MongoDB 副本集部署",
        "summary": "MongoDB Replica Set 架构说明与三节点副本集部署配置",
        "tags": "副本集,复制,高可用,ReplicaSet",
        "content": """# MongoDB 副本集部署

## 副本集架构

MongoDB 副本集（Replica Set）提供数据冗余和自动故障转移，是生产环境的标准部署方式。

```
┌─────────┐
│ Primary │  ← 接受所有写操作
└────┬────┘
     │ 复制
┌────▼────┐    ┌──────────┐
│Secondary│◄───│ Arbiter  │  (可选，不存储数据，仅投票)
└─────────┘    └──────────┘
     │ 复制
┌────▼────┐
│Secondary│
└─────────┘
```

## 三节点副本集部署

### 节点规划

| 节点 | IP | 端口 | 角色 |
|------|-----|------|------|
| node1 | 192.168.1.10 | 27017 | Primary |
| node2 | 192.168.1.11 | 27017 | Secondary |
| node3 | 192.168.1.12 | 27017 | Secondary |

### 配置示例（mongod.conf）

```yaml
# /etc/mongod.conf
net:
  port: 27017
  bindIp: 0.0.0.0

storage:
  dbPath: /var/lib/mongodb
  journal:
    enabled: true

replication:
  replSetName: "rs0"

security:
  authorization: enabled
```

### 初始化副本集

```javascript
// 连接到任意节点
mongosh --host 192.168.1.10 -u admin -p --authenticationDatabase admin

// 初始化副本集
rs.initiate({
  _id: "rs0",
  members: [
    { _id: 0, host: "192.168.1.10:27017", priority: 2 },
    { _id: 1, host: "192.168.1.11:27017", priority: 1 },
    { _id: 2, host: "192.168.1.12:27017", priority: 1 }
  ]
})
```

### 副本集配置参数

```javascript
// 查看配置
rs.conf()

// 成员优先级（priority 越高越可能成为主节点）
cfg = rs.conf()
cfg.members[0].priority = 3
rs.reconfig(cfg)

// 隐藏成员（不参与主节点选举，但可读）
cfg.members[2].hidden = true
cfg.members[2].priority = 0
rs.reconfig(cfg)

// 延迟成员（用于灾难恢复）
cfg.members[2].slaveDelay = 3600  // 延迟1小时
rs.reconfig(cfg)
```

## 连接字符串

```
# 标准连接
mongodb://admin:Admin@123@192.168.1.10:27017,192.168.1.11:27017,192.168.1.12:27017/?replicaSet=rs0

# 优先从 secondary 读取（读写分离）
mongodb://admin:Admin@123@192.168.1.10:27017,192.168.1.11:27017,192.168.1.12:27017/?replicaSet=rs0&readPreference=secondaryPreferred

# 标签路由
mongodb://admin:Admin@123@192.168.1.10:27017,192.168.1.11:27017,192.168.1.12:27017/?replicaSet=rs0
```

## 常见操作

```javascript
// 添加新成员
rs.add("192.168.1.13:27017")

// 移除成员
rs.remove("192.168.1.12:27017")

// 查看副本集状态
rs.status()

// 查看主节点
rs.isMaster()

// 强制重新选举（测试用）
rs.freeze(30)  // 冻结当前节点30秒
rs.stepDown()  // 当前主节点降级
```

## Docker Compose 快速部署

```yaml
# docker-compose.yml
version: '3.8'
services:
  mongo1:
    image: mongo:6.0
    container_name: mongo1
    ports:
      - "27017:27017"
    volumes:
      - mongo1:/data/db
    command: mongod --replSet rs0 --keyFile /data/db/keyfile
    environment:
      MONGO_INITDB_ROOT_USERNAME: admin
      MONGO_INITDB_ROOT_PASSWORD: Admin@123

  mongo2:
    image: mongo:6.0
    container_name: mongo2
    ports:
      - "27018:27017"
    volumes:
      - mongo2:/data/db
    command: mongod --replSet rs0 --keyFile /data/db/keyfile

  mongo3:
    image: mongo:6.0
    container_name: mongo3
    ports:
      - "27019:27017"
    volumes:
      - mongo3:/data/db
    command: mongod --replSet rs0 --keyFile /data/db/keyfile

volumes:
  mongo1:
  mongo2:
  mongo3:
```
""",
    },
    {
        "section_slug": "install",
        "title": "MongoDB 分片集群部署",
        "summary": "MongoDB Sharded Cluster 架构与生产环境部署指南",
        "tags": "分片,集群,Sharding,水平扩展",
        "content": """# MongoDB 分片集群部署

## 分片集群架构

MongoDB 分片集群（Sharded Cluster）实现数据的水平扩展，支持海量数据存储。

```
                    ┌─────────────┐
                    │    Router   │  (mongos)
                    │   (路由节点) │
                    └──────┬──────┘
                           │
        ┌──────────────────┼──────────────────┐
        │                  │                  │
   ┌────▼────┐        ┌────▼────┐        ┌────▼────┐
   │Config   │        │Config   │        │Config   │
   │Server   │        │Server   │        │Server   │
   │(配置节点)│◄───────│(配置节点)│◄───────│(配置节点)│
   └─────────┘        └─────────┘        └─────────┘
        │                                     │
   ┌────▼────────────────────────────────────▼────┐
   │                   Shard 1                    │
   │  ┌─────────┐  ┌─────────┐  ┌─────────┐    │
   │  │Primary  │  │Secondary│  │Secondary│    │
   │  └─────────┘  └─────────┘  └─────────┘    │
   └─────────────────────────────────────────────┘
        │                                             │
   ┌────▼────────────────────────────────────▼────┐
   │                   Shard 2                    │
   │  ┌─────────┐  ┌─────────┐  ┌─────────┐    │
   │  │Primary  │  │Secondary│  │Secondary│    │
   │  └─────────┘  └─────────┘  └─────────┘    │
   └─────────────────────────────────────────────┘
```

## 组件说明

| 组件 | 数量 | 说明 |
|------|------|------|
| mongos | >= 2 | 路由节点，不存储数据 |
| config server | 3 | 存储集群元数据 |
| shard | >= 2 | 分片，每个 shard 建议 3 节点副本集 |

## 部署步骤

### 1. 部署 Config Server 副本集

```javascript
// config1.conf
net:
  port: 27019
  bindIp: 0.0.0.0
storage:
  dbPath: /var/lib/mongo-config
systemLog:
  destination: file
  path: /var/log/mongo-config.log
replication:
  replSetName: "configReplSet"
processManagement:
  fork: true

// 初始化配置副本集
rs.initiate({
  _id: "configReplSet",
  configsvr: true,
  members: [
    { _id: 0, host: "config1:27019" },
    { _id: 1, host: "config2:27019" },
    { _id: 2, host: "config3:27019" }
  ]
})
```

### 2. 部署 Shard 副本集

```javascript
// shard1.conf
net:
  port: 27018
  bindIp: 0.0.0.0
storage:
  dbPath: /var/lib/mongo-shard1
replication:
  replSetName: "shard1"
sharding:
  clusterRole: shardsvr

// 初始化 shard1 副本集
rs.initiate({
  _id: "shard1",
  members: [
    { _id: 0, host: "shard1-node1:27018" },
    { _id: 1, host: "shard1-node2:27018" },
    { _id: 2, host: "shard1-node3:27018" }
  ]
})

// shard2、shard3 同理
```

### 3. 部署 mongos 路由节点

```javascript
// mongos.conf
net:
  port: 27017
  bindIp: 0.0.0.0
sharding:
  configDB: configReplSet/config1:27019,config2:27019,config3:27019
systemLog:
  destination: file
  path: /var/log/mongos.log
processManagement:
  fork: true
```

### 4. 添加分片到集群

```javascript
// 连接到 mongos
mongosh --host mongos1 --port 27017 -u admin -p

// 添加分片
sh.addShard("shard1/shard1-node1:27018,shard1-node2:27018,shard1-node3:27018")
sh.addShard("shard2/shard2-node1:27018,shard2-node2:27018,shard2-node3:27018")
sh.addShard("shard3/shard3-node1:27018,shard3-node2:27018,shard3-node3:27018")

// 查看集群状态
sh.status()
```

## 分片策略

### 1. 哈希分片（推荐用于写入分散）

```javascript
// 哈希分片
sh.enableSharding("mydb")

sh.shardCollection("mydb.orders", { _id: "hashed" })

// 或对其他字段哈希分片
sh.shardCollection("mydb.events", { user_id: "hashed" })
```

### 2. 范围分片（适合范围查询）

```javascript
// 范围分片
sh.enableSharding("mydb")

sh.shardCollection("mydb.logs", { created_at: 1 })

// 自定义分片片键
sh.shardCollection("mydb.analytics", { user_id: 1, created_at: 1 })
```

### 3. 分片巴尔棒（Chunk Migration）

```javascript
// 查看分片分布
sh.status()

// 手动移动分片（均衡器）
sh.moveChunk("mydb.orders", { _id: 0 }, "shard2")

// 开启/关闭均衡器
sh.setBalancerState(true)   // 开启
sh.setBalancerState(false)  // 关闭
```

## 分片集合管理

```javascript
// 查看分片信息
db.adminCommand({ listShards: 1 })

// 查看各分片数据量
db.adminCommand({ balancerStatus: 1 })

// 查看分片键使用情况
db.orders.getShardDistribution()

// 优化分片键建议
// 1. 分片键基数要大（避免热点）
// 2. 避免单调递增/递减字段（如 _id, timestamps）
// 3. 考虑读/写模式平衡
```

## Docker Compose 快速体验

```yaml
# 最小分片集群（测试用）
version: '3.8'
services:
  # Config Server
  config1:
    image: mongo:6.0
    container_name: config1
    command: mongod --configsvr --replSet configReplSet --port 27019
    volumes:
      - config1:/data/configdb
  
  # Shard1
  shard1:
    image: mongo:6.0
    container_name: shard1
    command: mongod --shardsvr --replSet shard1 --port 27018
    volumes:
      - shard1:/data/db
  
  # mongos
  mongos:
    image: mongo:6.0
    container_name: mongos
    ports:
      - "27017:27017"
    command: mongos --configdb configReplSet/config1:27019
    depends_on:
      - config1
      - shard1

volumes:
  config1:
  shard1:
```

## 分片集群巡检

```javascript
// 查看分片状态
sh.status()

// 查看均衡器状态
sh.getBalancerState()
sh.isBalancerRunning()

// 查看分片间迁移
db.adminCommand({ balancerStatus: 1 })

// 查看 chunk 分布
db.adminCommand({ flushRouterConfig: 1 })
db.collections.getShardDistribution()
```
""",
    },
    {
        "section_slug": "admin",
        "title": "MongoDB 副本集运维管理",
        "summary": "副本集的故障切换、主从切换、成员管理及安全运维",
        "tags": "运维,副本集,故障切换,选举,arbiter",
        "content": """# MongoDB 副本集运维管理

## 副本集状态监控

```javascript
// 详细状态
rs.status()

// 简明状态
rs.isMaster()

// 复制延迟信息
rs.printSecondaryReplicationInfo()

// Oplog 大小和范围
rs.printReplicationInfo()

// 成员健康详情
rs.status().members.forEach(m => {
  print(m.name + ": " + m.stateStr + ", health: " + m.health)
})
```

## 故障切换与选举

### 触发手动选举

```javascript
// 降级当前主节点（触发选举）
rs.freeze(300)      // 冻结当前节点5分钟，不参与选举
rs.stepDown(60)     // 当前主节点降级，等待60秒后可选为主

// 手动触发选举（需要多数成员可用）
rs.reconfig({
  _id: "rs0",
  members: rs.conf().members
}, { force: true })
```

### 选举优先级调整

```javascript
// 查看当前配置
cfg = rs.conf()

// 调整优先级
cfg.members[0].priority = 3   // 希望优先成为主节点
cfg.members[1].priority = 2
cfg.members[2].priority = 1

// 应用配置
rs.reconfig(cfg)

// 验证
rs.conf().members.map(m => ({ name: m.host, priority: m.priority }))
```

## 成员管理

### 添加新成员

```javascript
// 添加新节点
rs.add("192.168.1.14:27017")

// 添加带优先级的成员
rs.add({ host: "192.168.1.15:27017", priority: 0, votes: 0 })

// 添加 arbiter（仅投票，不存储数据）
rs.addArb("192.168.1.16:27017")
```

### 移除成员

```javascript
// 移除指定成员
rs.remove("192.168.1.12:27017")

// 移除后清理旧节点（需在旧节点执行）
db.adminCommand({ shutdown: 1, force: true })
```

### 替换节点（滚动升级/更换硬件）

```javascript
// 1. 添加新节点
rs.add({ host: "192.168.1.14:27017", priority: 0 })

// 2. 等待同步完成
sleep(60000)  // 等待1分钟
rs.status()  // 确认新节点 stateStr = SECONDARY

// 3. 调整配置移除旧节点
cfg = rs.conf()
cfg.members = cfg.members.filter(m => m.host !== "192.168.1.12:27017")
rs.reconfig(cfg)

// 4. 旧节点下线
```

## Oplog 管理

### 查看 Oplog 大小

```javascript
use local
db.oplog.rs.find().sort({ts: -1}).limit(1)

// 查看 oplog 统计
db.oplog.rs.stats()

// 计算 oplog 覆盖时间
rs.printReplicationInfo()
// 计算 lastApplied - firstApplied 能覆盖多长时间
```

### 修改 Oplog 大小（4.4+ 支持在线修改）

```javascript
// 查看当前大小（需要副本集配置才能修改）
use admin
db.adminCommand({ replSetResizeOplog: 1, size: 5120 })  // 5GB
```

### Oplog 不够的处理

```javascript
// 如果 oplog 太小导致从库无法追赶
// 1. 重新初始化从库（耗时）
// 2. 从主库重新全量同步

// 重新同步从库步骤
// 1. 停止从库 mongod
// 2. 删除数据目录 rm -rf /var/lib/mongodb
// 3. 重新启动，会自动同步
```

## 成员状态异常处理

### RECOVERING 状态

```javascript
// 原因：同步延迟或正在进行初始化同步
// 解决：等待自动恢复或检查网络

// 检查同步状态
rs.status().members.forEach(m => {
  if (m.stateStr === "RECOVERING") {
    print(m.name + ": " + m.health)
    print("optime: " + tojson(m.optime))
    print("lastHeartbeat: " + m.lastHeartbeat)
  }
})
```

### STARTUP 状态（卡住）

```javascript
// 检查网络和配置
// 1. 确认节点间网络互通
// 2. 检查端口可访问
// 3. 查看日志 /var/log/mongodb/mongod.log
```

### 副本集不可用（大多数成员 down）

```javascript
// 紧急情况：强制使用少数节点恢复
cfg = {
  _id: "rs0",
  version: 1,
  members: [
    { _id: 0, host: "192.168.1.10:27017" },
    { _id: 1, host: "192.168.1.11:27017" }
  ]
}
rs.reconfig(cfg, { force: true })

// 警告：可能导致回滚数据丢失
```

## 滚动重启与升级

```javascript
// 滚动重启（不影响服务）步骤：
// 1. 从优先级最低的节点开始

// 逐个节点执行：
// a) 冻结节点
cfg = rs.conf()
cfg.members[2].priority = 0
rs.reconfig(cfg)

// b) 重启 mongod
sudo systemctl restart mongod

// c) 等待恢复同步
sleep(30000)
rs.status()  // 确认 stateStr = SECONDARY

// d) 恢复优先级
cfg.members[2].priority = 1
rs.reconfig(cfg)
```

## 安全运维

### 修改副本集密钥

```javascript
// 1. 在所有节点创建 keyFile
openssl rand -base64 756 > /data/mongodb/keyfile
chmod 400 /data/mongodb/keyfile

// 2. 滚动更新（逐个节点）
// 编辑 mongod.conf 添加 keyFile 配置
// 重启节点
sudo systemctl restart mongod

// 3. 验证
rs.status()
```
""",
    },
    {
        "section_slug": "admin",
        "title": "MongoDB 分片集群运维",
        "summary": "分片集群的均衡器管理、片键优化、迁移操作及故障处理",
        "tags": "运维,分片,均衡器,片键,迁移",
        "content": """# MongoDB 分片集群运维

## 分片集群状态

```javascript
// 查看集群状态
sh.status()

// 详细分片信息
db.adminCommand({ listShards: 1 })

// 查看配置服务器状态
db.adminCommand({ replSetGetStatus: 1 })

// 查看 mongos 信息
db.adminCommand({ serverStatus: 1 })
```

## 均衡器管理

### 查看均衡器状态

```javascript
// 均衡器是否运行
sh.getBalancerState()        // true/false
sh.isBalancerRunning()       // 是否正在运行
sh.getBalancerWindow()       // 均衡时间窗口

// 查看迁移状态
db.adminCommand({ balancerStatus: 1 })

// 查看迁移历史
db.adminCommand({ configRef: 1, moveChunk: "mydb.orders" })
```

### 均衡器调优

```javascript
// 开启/关闭均衡器
sh.setBalancerState(true)
sh.setBalancerState(false)

// 设置均衡时间窗口（只在该时间段内均衡）
sh.setBalancerWindow({
  start: "23:00",
  stop: "06:00",
  strict: true
})

// 调整 chunk 大小（默认 64MB，可调整 1-1024MB）
db.adminCommand({ flushRouterConfig: 1 })

// 临时修改 chunk 大小（不影响已有数据）
use config
db.settings.updateOne(
  { _id: "chunksize" },
  { $set: { value: 128 } },
  { upsert: true }
)
```

### 手动迁移

```javascript
// 查看 chunk 分布
sh.status()
db.adminCommand({ flushRouterConfig: 1 })
db.adminCommand({ chunksdistribution: "mydb.orders" })

// 手动移动 chunk
sh.moveChunk("mydb.orders", { _id: 50000 }, "shard2")

// 迁移整个集合到另一个分片
db.adminCommand({
  moveCollection: "mydb.archived_orders",
  toShard: "shard2"
})
```

## 片键优化

### 分析片键效率

```javascript
// 查看 chunk 分布（检测热点）
db.adminCommand({ chunksdistribution: "mydb.orders" })

// 查看写入分布
db.orders.aggregate([
  { $group: { _id: "$user_id", count: { $sum: 1 } } },
  { $sort: { count: -1 } },
  { $limit: 10 }
])

// 分析读模式
// 1. 范围查询多 → 考虑范围片键
// 2. 写入分散 → 考虑哈希片键
// 3. 地理查询 → 考虑地理空间片键
```

### 片键变更

```javascript
// 片键一旦创建无法修改，只能：
// 1. 导出自定义片键集合
// 2. 删除原集合
// 3. 使用新片键重新创建
// 4. 导入数据

// 示例流程
mongodump --uri="mongodb://admin:pass@localhost:27017/mydb" --collection=orders --out=/backup/

db.orders.drop()

sh.shardCollection("mydb.orders", { new_field: "hashed" })

mongorestore --uri="mongodb://admin:pass@localhost:27017/mydb" --collection=orders /backup/mydb/orders.bson
```

## 分片管理操作

### 添加分片

```javascript
// 添加副本集作为分片
sh.addShard("shard4/shard4-node1:27018,shard4-node2:27018,shard4-node3:27018")

// 添加单节点作为分片（不推荐生产环境）
sh.addShard("192.168.1.20:27018")
```

### 移除分片

```javascript
// 1. 关闭均衡器
sh.setBalancerState(false)

// 2. 移除分片前先迁移数据
db.adminCommand({
  removeShard: "shard3"
})

// 3. 查看迁移进度
db.adminCommand({ removeShard: "shard3" })

// 4. 确认迁移完成后再执行一次
db.adminCommand({ removeShard: "shard3" })
// 最终返回 "state: "completed""

```

### 分片集合管理

```javascript
// 查看数据库是否启用分片
use config
db.databases.find()

// 启用数据库分片
sh.enableSharding("mydb")

// 查看集合分片状态
sh.status({ verbose: true })

// 查看未分片的集合（建议分片）
db.adminCommand({ listDatabases: 1 }).databases.forEach(d => {
  print("Database: " + d.name)
})
```

## 常见故障处理

### 分片节点 down

```javascript
// 1. 检查 mongos 连接
mongosh --host mongos1 -u admin -p

// 2. 查看分片状态
sh.status()

// 3. 如果某分片 down：
// - 写入会失败（除非使用副本集写入）
// - 读取会返回部分数据

// 4. 恢复后数据自动同步
// 查看同步状态
rs.status()
```

### Config Server 问题

```javascript
// Config Server 副本集故障
// 1. 检查 config server 副本集状态
rs.status()

// 2. 多数 config server down 会导致集群不可用

// 3. 紧急恢复（强制使用剩余节点）
cfg = {
  _id: "configReplSet",
  configsvr: true,
  members: [
    { _id: 0, host: "config1:27019" },
    { _id: 1, host: "config2:27019" }
  ]
}
rs.reconfig(cfg, { force: true })
```

### Chunk 过多/分布不均

```javascript
// 1. 检查 chunk 数量
db.adminCommand({ chunksdistribution: "mydb.orders" })

// 2. 如果某个分片 chunk 过多
// 使用均衡器自动平衡或手动迁移
sh.moveChunk("mydb.orders", { _id: MaxKey }, "shard2")

// 3. 分裂过大的 chunk（防止 jumbo chunk）
sh.splitAt("mydb.orders", { _id: 100000 })
```

### Jumbo Chunk（无法迁移）

```javascript
// Jumbo chunk 原因：单个 chunk 超过指定大小，无法迁移
// 1. 检查是否为 jumbo
db.adminCommand({ chunksdistribution: "mydb.orders" })
// 查看 chunk 是否有 jumbo 标记

// 2. 手动分裂
sh.splitAt("mydb.orders", { _id: 100000 })

// 3. 或者临时调大 chunk 大小
use config
db.settings.updateOne(
  { _id: "chunksize" },
  { $set: { value: 256 } }
)
```

## 性能优化

### 预分裂数据

```javascript
// 批量写入前预分裂 chunk，避免写入热点
sh.enableSharding("mydb")
sh.shardCollection("mydb.events", { timestamp: 1 })

// 预分裂
for (var i = 0; i <= 1000; i += 10) {
  sh.splitAt("mydb.events", { timestamp: new Date("2024-" + i + "-01") })
}
```

### Tag-Based Routing

```javascript
// 为不同分片添加标签
sh.addShardTag("shard1", "hot")
sh.addShardTag("shard2", "cold")

// 设置片键范围与标签关联
sh.addTagRange(
  "mydb.orders",
  { priority: "high" },
  { priority: MaxKey },
  "hot"
)
```
""",
    },
    {
        "section_slug": "sql",
        "title": "MongoDB 性能优化指南",
        "summary": "索引优化、查询优化、内存管理及写入性能调优",
        "tags": "性能优化,索引,查询,内存,调优",
        "content": """# MongoDB 性能优化指南

## 索引优化

### 创建高效索引

```javascript
// 1. 覆盖查询索引
db.orders.createIndex({ user_id: 1, status: 1 }, { name: "idx_user_status" })

// 2. 多字段索引（注意字段顺序）
// 等值查询字段在前，排序字段在后
db.events.createIndex({ type: 1, created_at: -1 })

// 3. 部分索引（只索引满足条件的文档）
db.orders.createIndex(
  { status: 1, created_at: -1 },
  { partialFilterExpression: { status: "pending" } }
)

// 4. TTL 索引（自动过期删除）
db.sessions.createIndex(
  { last_access: 1 },
  { expireAfterSeconds: 3600 }
)

// 5. 文本索引（全文搜索）
db.articles.createIndex(
  { title: "text", content: "text" },
  { weights: { title: 10, content: 1 } }
)
```

### 索引分析

```javascript
// 查看查询计划
db.orders.find({ user_id: 100, status: "paid" }).explain("executionStats")

// 关键指标：
// - winningPlan.stage: COLLSCAN（全表扫描）需优化
// - totalDocsExamined: 扫描文档数
// - nReturned: 返回文档数
// - executionTimeMillis: 执行时间

// 索引使用统计
db.orders.aggregate([
  { $indexStats: {} },
  { $match: { "accesses.ops": { $gt: 0 } } },
  { $sort: { "accesses.ops": -1 } }
])
```

### 索引维护

```javascript
// 查看集合所有索引
db.orders.getIndexes()

// 删除未使用索引
db.orders.dropIndex("unused_index_name")

// 查看索引大小
db.orders.aggregate([
  { $indexStats: {} },
  { $group: {
      _id: null,
      totalIndexSize: { $sum: "$accesses.ops" }
    }
  }
])

// 重建索引（减少碎片）
db.orders.reIndex()
```

## 查询优化

### 常见查询优化

```javascript
// 1. 限制返回字段
db.orders.find(
  { user_id: 100 },
  { _id: 0, order_id: 1, amount: 1, status: 1 }
)

// 2. 分页查询（避免 skip 跳过大量数据）
// 低效：db.orders.find().skip(10000).limit(20)
// 高效：使用上一页最后一条记录的 _id
db.orders.find({ _id: { $gt: lastId } }).limit(20)

// 3. 使用投影排除大字段
db.orders.find(
  { user_id: 100 },
  { items: 0 }  // 排除大字段 items
)

// 4. 聚合管道优化
db.orders.aggregate([
  // 先过滤
  { $match: { status: "paid", created_at: { $gte: ISODate("2024-01-01") } } },
  // 再排序
  { $sort: { created_at: -1 } },
  // 最后分组
  { $group: { _id: "$user_id", total: { $sum: "$amount" } } },
  // 限制输出
  { $limit: 100 }
])
```

### 避免全表扫描

```javascript
// 检查是否走索引
db.orders.find({ status: "paid" }).explain()

// 常见导致全表扫描的操作
// $ne, $not, $nin, $exists: false
// 正则表达式前缀不是 ^ 开头的
// $where, $function

// 替代方案
// 1. 使用范围查询替代 $ne
// 2. 使用文档结构替代 $exists 检查
```

## 内存与 WiredTiger

### 缓存配置

```javascript
// 查看当前内存使用
db.serverStatus().wiredTiger.cache

// 输出示例：
// - bytes currently in the cache: 当前使用
// - maximum bytes configured: 配置的最大值
// - tracking dirty blocks in the cache: 脏块

// 调整缓存大小（需重启）
// mongod.conf
storage:
  wiredTiger:
    engineConfig:
      cacheSizeGB: 8  // 建议系统内存的 50-60%
```

### 内存使用分析

```javascript
// 工作集大小估算
db.serverStatus().wiredTiger["cache.js thread-manager"]?.page evicted by threads

// 查看连接内存
db.serverStatus().connections

// 查看操作内存
db.adminCommand({ top: 1 })

// 内存使用告警阈值
// resident: 接近 cacheSizeGB
// mapped: 接近数据文件大小
```

## 写入性能优化

### 批量写入

```javascript
// 批量插入（比单条插入快）
db.orders.insertMany([
  { item: "A", amount: 100 },
  { item: "B", amount: 200 },
  // ...
], { ordered: false })  // unordered 更快

// 大量数据导入使用 mongodump/mongorestore
// 或 MongoDB Compass Import
```

### Write Concern 配置

```javascript
// 1. 确认写入到主节点（默认）
db.orders.insertOne({ item: "A" }, { writeConcern: { w: 1 } })

// 2. 确认写入到多数节点（持久性高）
db.orders.insertOne(
  { item: "A" },
  { writeConcern: { w: "majority", wtimeout: 5000 } }
)

// 3. 写入后日志确认
db.orders.insertOne(
  { item: "A" },
  { writeConcern: { w: "majority", j: true } }
)

// 性能权衡
// w: 0 (fire-and-forach) 最快，不保证持久化
// w: 1 确认写入主节点
// w: majority 确认写入多数节点，最安全但最慢
```

### 避免写入热点

```javascript
// 1. 使用哈希片键避免单调递增热点
sh.shardCollection("mydb.events", { _id: "hashed" })

// 2. 使用预分裂避免新 chunk 写入单个分片
for (i = 0; i < 100; i++) {
  sh.splitAt("mydb.events", { ts: i * 10000 })
}

// 3. 反范式设计减少更新冲突
// 将频繁更新的计数器嵌入文档
```

## 分片集群特殊优化

```javascript
// 1. 读偏好设置
// 优先读取本地分片
db.orders.find({ user_id: 123 }).readPref("nearest")
db.orders.find({ user_id: 123 }).readPref("secondaryPreferred")

// 2. 写关注
// 分片集群中 w: majority 确保所有分片确认
db.orders.insertOne(
  { item: "A" },
  { writeConcern: { w: "majority" } }
)

// 3. 分散写入
// 使用哈希片键分散写入到多个分片
sh.shardCollection("mydb.events", { _id: "hashed" })

// 4. 使用 $sample 代替 random()
db.orders.aggregate([{ $sample: { size: 10 } }])
```

## Profiling 与诊断

```javascript
// 开启 profiler
db.setProfilingLevel(1, { slowms: 100 })

// 0 = off, 1 = slow, 2 = all

// 查看 profiler 数据
db.system.profile.find().sort({ ts: -1 }).limit(10)

// 查看当前操作
db.currentOp({ active: true })

// 查看慢查询
db.adminCommand({
  aggregate: 1,
  pipeline: [
    { $currentOp: { allUsers: true, idleConnections: false } },
    { $match: { secs_running: { $gt: 5 } } }
  ]
})

// 杀掉慢查询
db.killOp(opid)
```
""",
    },
    {
        "section_slug": "admin",
        "title": "MongoDB 副本集高级特性与原理",
        "summary": "深入理解副本集选举机制、回滚数据处理、跨地域部署及高级配置",
        "tags": "副本集,选举,回滚,跨地域,Priority0,读写分离",
        "content": """# MongoDB 副本集高级特性与原理

## 副本集选举机制深度解析

### 选举触发条件

```
触发时机：
├── 主节点不可达（网络中断、硬件故障）
├── 主节点主动降级（rs.stepDown）
├── 现有主节点被移除
└── 副本集初始化（首次启动）
```

### 选举算法（Priority-based）

```javascript
// 优先级投票权重
// priority 越高的节点越容易成为主节点
// 默认 priority = 1，范围 0-1000

cfg = rs.conf()
cfg.members[0].priority = 5   // 最高优先级，优先成为主节点
cfg.members[1].priority = 3   // 中等优先级
cfg.members[2].priority = 1   // 默认优先级
rs.reconfig(cfg)

// priority = 0 的节点永远不会成为主节点
cfg.members[2].priority = 0
rs.reconfig(cfg)
```

### 投票成员与副本集协议

```javascript
// 副本集协议版本（默认 1）
// 版本 1：支持更快的故障检测
// 版本 0：遗留版本，不推荐

cfg = rs.conf()
cfg.protocolVersion = 1
rs.reconfig(cfg)

// 查看当前协议版本
rs.conf().protocolVersion

// 成员投票数（votes）
// votes: 1 = 有投票权，votes: 0 = 无投票权
// 用于调整副本集可用节点数量

cfg.members[2].votes = 0    // 无投票权，不参与选举
cfg.members[2].priority = 0 // 通常配合 priority=0 使用
rs.reconfig(cfg)
```

## 回滚数据处理

### 什么情况下会发生回滚

当主节点写入数据后，在同步到从节点之前宕机，新的主节点被选举产生，原主节点恢复后需要同步新主节点的数据。此时如果原主节点上有未同步的写入操作，这些操作会被回滚。

### 回滚机制详解

```javascript
// 查看回滚信息
// 回滚的数据会被写入 rollback/ 目录下的 BSON 文件

// 查看当前操作日志
use local
db.oplog.rs.find().sort({ts: -1}).limit(10)

// 查看复制状态
rs.printReplicationInfo()

// 查看从节点同步状态
rs.status().members.forEach(m => {
  print(m.name + ": " + m.stateStr)
  print("  optime: " + tojson(m.optime))
  print("  lag: " + m.optimeDate.getTime() - rs.status().date.getTime() + "ms")
})
```

### 回滚数据恢复流程

```bash
# 1. 找到回滚文件
ls -la /var/lib/mongodb/rollback/

# 2. 查看回滚内容（需要使用 bsondump）
bsondump /var/lib/mongodb/rollback/<rollback_file>.bson

# 3. 评估是否需要手动恢复
# 如果数据重要，需要手动合并到当前数据库

# 4. 预防回滚的措施
# - 使用 w: majority 写关注
# - 确保 oplog 大小足够
# - 监控复制延迟
```

## 跨数据中心部署

### 两地三中心架构

```
                    ┌─────────────────────────────────────┐
                    │              主数据中心               │
                    │  ┌─────────┐  ┌─────────┐  ┌─────┐ │
                    │  │Primary  │  │Secondary│  │Arb  │ │
                    │  │ Node1   │──│ Node2   │──│iter │ │
                    │  └─────────┘  └─────────┘  └─────┘ │
                    └─────────────────────────────────────┘
                              │          同步
                    ┌─────────▼─────────────────────────────────────┐
                    │              灾备数据中心                       │
                    │  ┌─────────┐  ┌─────────┐                      │
                    │  │Secondary│──│Secondary│ (Priority=0)         │
                    │  │ Node3   │  │ Node4   │                      │
                    │  └─────────┘  └─────────┘                      │
                    └─────────────────────────────────────────────────┘
```

### 配置示例

```javascript
// 两地三中心配置
rs.initiate({
  _id: "geo-replicaset",
  members: [
    // 主数据中心（高优先级）
    { _id: 0, host: "node1-dc1:27017", priority: 3, tags: { datacenter: "dc1" } },
    { _id: 1, host: "node2-dc1:27017", priority: 3, tags: { datacenter: "dc1" } },
    { _id: 2, host: "node3-dc1:27017", priority: 1, tags: { datacenter: "dc1" } },
    
    // 灾备数据中心（低优先级，不自动升主）
    { _id: 3, host: "node4-dc2:27017", priority: 0, tags: { datacenter: "dc2" } },
    { _id: 4, host: "node5-dc2:27017", priority: 0, tags: { datacenter: "dc2" } }
  ]
})

// 使用标签进行读写分离
// 优先在 dc1 读取
db.orders.find().readPref("secondary", [{ datacenter: "dc1" }])

// 强制写入 dc1
db.orders.insertOne(
  { item: "A", amount: 100 },
  { writeConcern: { w: "majority", wtimeout: 5000 } }
)
```

### 延迟副本集（灾备恢复）

```javascript
// 配置延迟副本集（延迟 1 小时）
// 用于误删除等人为错误的快速恢复

cfg = rs.conf()
cfg.members[3].priority = 0
cfg.members[3].hidden = true
cfg.members[3].slaveDelay = 3600  // 延迟 1 小时
rs.reconfig(cfg)

// 查看延迟状态
rs.printSecondaryReplicationInfo()

// 延迟副本集注意事项
// 1. 延迟节点不能成为主节点（priority=0）
// 2. 建议配合 hidden 使用，不参与客户端读写
// 3. 延迟时间要大于最大业务回溯时间
// 4. oplog 大小要能覆盖延迟时间
```

## Priority 0 成员的高级用法

### 使用场景

```javascript
// 场景 1：地理分布式节点（不希望该节点成为主节点）
cfg = rs.conf()
cfg.members[2].priority = 0   // 不参与主节点选举
cfg.members[2].tags = { region: "west" }
rs.reconfig(cfg)

// 场景 2：冷备节点（仅用于数据备份，不提供读取）
cfg = rs.conf()
cfg.members[2].priority = 0
cfg.members[2].hidden = true
rs.reconfig(cfg)

// 场景 3：仲裁节点替代（保存数据但无投票权）
cfg = rs.conf()
cfg.members[2].priority = 0
cfg.members[2].votes = 0      // 无投票权
cfg.members[2].arbiterOnly = false  // 不是仲裁节点，可以存储数据
rs.reconfig(cfg)
```

## 读写分离深入配置

### Read Preference 选项

| 模式 | 说明 | 适用场景 |
|------|------|----------|
| `primary` | 仅主节点读取（默认） | 强一致性要求 |
| `primaryPreferred` | 主节点优先，挂了读从节点 | 多数读可用性 |
| `secondary` | 仅从节点读取 | 分散主节点压力 |
| `secondaryPreferred` | 从节点优先，挂了读主节点 | 读多写少 |
| `nearest` | 延迟最低的节点 | 低延迟访问 |

### 应用层配置示例

```javascript
// MongoDB 驱动配置示例（Node.js）
const { MongoClient } = require('mongodb')

// 读写分离连接
const client = new MongoClient('mongodb://node1,node2,node3:27017/?replicaSet=rs0', {
  readPreference: 'secondaryPreferred',
  // 或使用标签
  readPreference: {
    mode: 'secondary',
    tags: [{ datacenter: 'dc1' }]
  }
})

// 特定查询使用特定读偏好
const col = client.db('mydb').collection('orders')

// 报表查询走从节点
const reports = await col.find({}).readPref('secondary').toArray()

// 实时数据走主节点
const realTime = await col.findOne({ _id: 1 }, { readPreference: 'primary' })
```

## 副本集监控关键指标

```javascript
// 1. 复制延迟（关键）
// 延迟应 < 10 秒，超过 30 秒需要关注
rs.printSecondaryReplicationInfo()

// 2. Oplog 窗口
// Oplog 应能覆盖至少 24 小时的写入
rs.printReplicationInfo()

// 3. 成员健康状态
rs.status().members.forEach(m => {
  print(m.name + ": " + m.stateStr + 
        ", health: " + m.health + 
        ", optime: " + m.optimeDate)
})

// 4. 网络延迟
rs.status().members.forEach(m => {
  if (m.name !== rs.status().members[0].name) {
    print(m.name + " ping: " + m.pingTimeMs + "ms")
  }
})

// 5. 复制窗口状态
db.adminCommand({
  replicateSetLog: "rs0",
  slowms: 100
})
```
""",
    },
    {
        "section_slug": "admin",
        "title": "MongoDB 分片集群深度解析",
        "summary": "深入理解分片集群架构原理、片键选择策略、块迁移机制及高可用设计",
        "tags": "分片,片键,块迁移,哈希分片,范围分片,地理位置",
        "content": """# MongoDB 分片集群深度解析

## 分片集群架构原理

### 核心组件详解

```
┌──────────────────────────────────────────────────────────────────────┐
│                           分片集群架构                                │
├──────────────────────────────────────────────────────────────────────┤
│                                                                      │
│   Client                                                             │
│     │                                                               │
│     ▼                                                               │
│  ┌─────────┐    ┌─────────┐    ┌─────────┐                         │
│  │ mongos  │───▶│ mongos  │───▶│ mongos  │   (路由节点)            │
│  │ Router1 │    │ Router2 │    │ Router3 │   2+ 个提供高可用       │
│  └────┬────┘    └────┬────┘    └────┬────┘                         │
│       │              │              │                               │
│       └──────────────┼──────────────┘                               │
│                      ▼                                               │
│         ┌─────────────────────────────┐                             │
│         │     Config Server 副本集     │                             │
│         │  ┌─────┐ ┌─────┐ ┌─────┐   │                             │
│         │  │Conf1│ │Conf2│ │Conf3│   │  存储所有元数据              │
│         │  └──┬──┘ └──┬──┘ └──┬──┘   │  片键范围映射               │
│         │     └───────┼───────┘      │  chunk 信息                  │
│         └──────────────┼──────────────┘                             │
│                        ▼                                             │
│  ┌──────────────────────────────────────────────────────────────┐   │
│  │                      Shard 1 副本集                          │   │
│  │  [Primary] ──── [Secondary] ──── [Secondary]                 │   │
│  │    Chunk 0-100      Chunk 200-300    Chunk 150-200            │   │
│  └──────────────────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────────────────┐   │
│  │                      Shard 2 副本集                          │   │
│  │  [Primary] ──── [Secondary] ──── [Secondary]                 │   │
│  │    Chunk 500-600    Chunk 800-900    Chunk 400-500           │   │
│  └──────────────────────────────────────────────────────────────┘   │
└──────────────────────────────────────────────────────────────────────┘
```

### Config Server 的关键作用

```javascript
// Config Server 存储的核心数据
use config

// 集群中所有分片信息
db.shards.find()

// 所有数据库信息
db.databases.find()

// 所有集合的分片配置
db.collections.find()

// 所有 chunk 的分布信息
db.chunks.find().sort({ ns: 1, min: 1 })

// 均衡器状态
db.locks.find()

// 查看迁移历史
db.migrations.find()
```

## 片键选择策略

### 片键选择原则

```
片键选择黄金法则：
├── 1. 高基数字段（ cardinality ）：片键取值范围要大
├── 2. 避免单调递增/递减：不要用 _id、时间戳作为片键
├── 3. 读写模式匹配：读取范围要集中，写入要分散
└── 4. 考虑数据局部性：相关数据放同一分片减少跨分片查询
```

### 片键类型对比

| 片键类型 | 适用场景 | 优点 | 缺点 |
|---------|---------|------|------|
| 哈希分片 | 写入分散、随机读取 | 写入均匀分布 | 无法范围查询 |
| 范围分片 | 范围查询、地理位置 | 支持范围操作 | 可能产生热点 |
| 复合片键 | 平衡读写 | 灵活组合 | 设计复杂 |

### 最佳实践示例

```javascript
// 案例 1：用户数据表（写多读多）
// 选择用户 ID 的哈希分片
sh.shardCollection("app.users", { _id: "hashed" })

// 或复合片键（更好）
sh.shardCollection("app.users", { region: 1, user_id: "hashed" })
// 优势：同区域用户可能在同一分片，减少跨分片 JOIN

// 案例 2：订单表（按时间范围查询）
// 使用订单时间范围分片
sh.shardCollection("app.orders", { created_at: 1, order_id: "hashed" })
// 优势：支持按时间范围查询，热数据在同一分片

// 案例 3：日志表（海量写入）
// 使用哈希分片确保写入分散
sh.shardCollection("app.logs", { _id: "hashed" })

// 预分裂避免初始写入热点
for (var i = 0; i <= 1000; i++) {
  sh.splitAt("app.logs", { created_at: new Date("2024-" + String(i).padStart(2, '0') + "-01") })
}

// 案例 4：地理位置应用
// 使用 2dsphere 索引
db.places.createIndex({ location: "2dsphere" })
sh.shardCollection("app.places", { location: "geo-hashed" })
```

## 块（Chunk）管理机制

### Chunk 的生命周期

```
Chunk 操作流程：
├── 分裂（Split）：
│   ├── 当 chunk 超过指定大小（默认 64MB）
│   ├── mongos 自动触发分裂
│   └── 按中间值分割成两个 chunk
│
├── 迁移（Migration）：
│   ├── 均衡器检测到 chunk 分布不均
│   ├── 将 chunk 从一个分片移动到另一个
│   ├── 源分片 → 目标分片（复制 + 删除）
│   └── 期间仍然提供读写服务
│
└── Jumbo Chunk：
    ├── 单个 chunk 超过 chunk 大小限制
    ├── 无法迁移
    └── 需要手动分裂
```

### 块迁移详细过程

```javascript
// 1. 查看 chunk 分布
sh.status()

// 2. 查看具体 chunk 信息
use config
db.chunks.findOne({ ns: "mydb.orders" })

// 3. 手动触发迁移
sh.moveChunk("mydb.orders", { _id: 50000 }, "shard2")

// 4. 查看迁移状态
db.adminCommand({ balancerStatus: 1 })

// 5. 迁移过程中的元数据更新
// - config.chunks 更新 min/max 范围
// - config.locks 记录迁移锁
// - config.migrations 记录迁移历史
```

### Jumbo Chunk 处理

```javascript
// 1. 检查 jumbo 标记
use config
db.chunks.findOne({ 
  ns: "mydb.orders", 
  jumbo: true 
})

// 2. 手动分裂（最佳方案）
sh.splitAt("mydb.orders", { _id: 100000 })
sh.splitAt("mydb.orders", { _id: 200000 })

// 3. 如果分裂后仍然是 jumbo，可能数据分布不均
// 查看 chunk 大小分布
db.chunks.aggregate([
  { $match: { ns: "mydb.orders" } },
  { $group: {
      _id: null,
      avgSize: { $avg: "$size" },
      maxSize: { $max: "$size" },
      count: { $sum: 1 }
  }}
])

// 4. 临时调整 chunk 大小（不推荐）
use config
db.settings.updateOne(
  { _id: "chunksize" },
  { $set: { value: 128 } }
)
```

## 地理位置分片（Geo-Sharding）

### 地理位置片键

```javascript
// 创建地理位置索引
db.places.createIndex({ location: "2dsphere" })

// 使用地理位置分片
sh.shardCollection("app.places", { location: "geo-hashed" })

// 查询附近的地点
db.places.find({
  location: {
    $nearSphere: {
      $geometry: {
        type: "Point",
        coordinates: [经度, 纬度]
      },
      $maxDistance: 5000  // 5公里内
    }
  }
})
```

### Tag-Based Routing（分片标签）

```javascript
// 为不同分片添加标签
sh.addShardTag("shard1", "hot")      // 热数据分片
sh.addShardTag("shard2", "warm")     // 温数据分片
sh.addShardTag("shard3", "cold")     // 冷数据分片

// 设置标签范围
// 热数据（高优先级订单）
sh.addTagRange(
  "app.orders",
  { priority: "high", _id: MinKey },
  { priority: "high", _id: MaxKey },
  "hot"
)

// 温数据（普通订单）
sh.addTagRange(
  "app.orders",
  { priority: "normal", _id: MinKey },
  { priority: "normal", _id: MaxKey },
  "warm"
)

// 冷数据（历史订单）
sh.addTagRange(
  "app.orders",
  { created_at: MinKey },
  { created_at: new Date("2023-01-01") },
  "cold"
)

// 查看标签配置
sh.status({ verbose: true })
```

## 分片集群高可用设计

### 架构设计建议

```
生产环境最小分片集群：
├── Config Server：3 节点副本集（配置服务器必须高可用）
├── 每个 Shard：3 节点副本集（数据分片必须高可用）
├── Mongos：2+ 个路由节点（无状态，可水平扩展）
└── 整体集群：至少 3 个分片
```

### Mongos 高可用配置

```javascript
// 客户端连接多个 mongos
// mongodb://mongos1:27017,mongos2:27017,mongos3:27017/?replicaSet=rs0

// MongoDB 驱动自动重试和故障转移
const client = new MongoClient([
  { host: 'mongos1', port: 27017 },
  { host: 'mongos2', port: 27017 },
  { host: 'mongos3', port: 27017 }
], {
  // 自动重试写入
  retryWrites: true,
  // 连接超时
  serverSelectionTimeoutMS: 5000,
  // socket 超时
  socketTimeoutMS: 45000
})
```

### 分片故障处理

```javascript
// 场景 1：单个 Shard 副本集主节点 down
// 1. 副本集自动选举新主
// 2. mongos 自动路由到新主节点
// 3. 查看状态
sh.status()

// 场景 2：整个 Shard 不可用
// 1. 该分片上的数据不可访问
// 2. 写入会失败（除非使用未分片集合）
// 3. 恢复后自动同步

// 场景 3：Config Server 副本集问题
// 1. Config Server 副本集不可用会阻塞所有操作
// 2. 必须优先恢复 Config Server
// 3. 紧急处理
cfg = {
  _id: "configReplSet",
  configsvr: true,
  members: [
    { _id: 0, host: "config1:27019" },
    { _id: 1, host: "config2:27019" }
  ]
}
rs.reconfig(cfg, { force: true })

// 场景 4：Mongos 故障转移
// 1. 部署多个 Mongos 实例
// 2. 客户端连接串使用多个地址
// 3. DNS 负载均衡
```

## 分片集群监控命令

```javascript
// 1. 集群总体状态
sh.status()
sh.status({ verbose: true })

// 2. 分片信息
db.adminCommand({ listShards: 1 })

// 3. 数据库分片状态
use config
db.databases.find()

// 4. 集合分片状态
db.collections.find()
db.collections.findOne({ _id: "mydb.orders" })

// 5. Chunk 分布
db.chunks.find({ ns: "mydb.orders" }).sort({ min: 1 })

// 6. 均衡器状态
sh.getBalancerState()
sh.isBalancerRunning()
sh.getBalancerWindow()

// 7. 迁移状态
db.adminCommand({ balancerStatus: 1 })
db.adminCommand({ configRef: 1, moveChunk: "mydb.orders" })

// 8. 各分片数据量
db.adminCommand({ aggregate: 1, 
  pipeline: [
    { $listShards: 1 },
    { $unwind: "$shards" },
    { $group: {
        _id: "$shards.host",
        count: { $sum: 1 }
    }}
  ]
})

// 9. 慢查询分析
db.adminCommand({
  aggregate: 1,
  pipeline: [
    { $currentOp: { allUsers: true, idleConnections: false } },
    { $match: { secs_running: { $gt: 5 } } }
  ]
})
```
""",
    },
]
