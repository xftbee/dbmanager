"""知识库专题：行业分片键选型与设计案例（分片键设计分类）"""

SHARDING_ARTICLES = [
    # ── 选型方法论 ──────────────────────────────────────────────────────────
    {
        "section_slug": "method",
        "title": "分片键选型方法论：五维评估与决策清单",
        "summary": "从分布均匀性、路由命中率、不可变性、业务局部性、演进运维五个维度评估分片键，附按业务主体选键的决策表与上线验收清单。",
        "tags": "分片键,选型,方法论,基因法,复合键,决策清单",
        "content": """# 分片键选型方法论：五维评估与决策清单

> 分片键决定两件事：**一行数据落在哪个分片**，以及**一条 SQL 要去哪几个分片**。
> 它一旦写入数据分布就几乎不可回退——改分片键等于全量搬迁 + 改所有路由代码。
> 所以「建表前想清楚」比任何参数调优都重要。

## 1. 先回答三个问题

1. **数据以谁为主体？** 一个用户、一个租户、一个设备、一个会话、一个城市？
2. **Top 20 SQL 的 WHERE 里都带了谁？** 写路由与读路由是不是同一个维度？
3. **有没有第二个访问维度？** 例如买家 + 卖家、用户 + 订单号、设备 + 时间区间。

如果第 2 问的答案是「多个互不相干的维度」，不要硬选一个，准备「基因法 + 异构索引表」。
如果第 3 问的时间区间是范围查询，通常它只配做**分区键/排序键**，不做分片键。

## 2. 五维评估模型

| 维度 | 要回答的问题 | 量化指标 | 红线 |
|------|--------------|----------|------|
| 分布均匀性 | 最大分片会不会是平均的 10 倍？ | 最大/平均分片行数、Top1 实体占比 | 单分片 > 2× 平均，或存在持续增长的头部实体 |
| 路由命中率 | 多少查询能带分片键等值条件？ | 带键 SQL 占比、平均目标分片数 | 核心查询带键率 < 95%，或平均目标片 > 1 |
| 不可变性 | 分片键会不会被 UPDATE？ | 分片键更新频率 | 任何高频更新分片键的设计 |
| 业务局部性 | 一个事务/一次查询涉及的实体是否同片？ | 跨片事务占比 | 核心交易链路常态跨片 |
| 演进与运维 | 3 年后数据翻 10 倍怎么办？ | 扩容迁移量、停机窗口 | 按当前数据量取模定死分片数 |

### 2.1 分布均匀性

- 用户数均匀 **不等于** 活跃均匀：要看近 30 日写入量或行数的 Top1 占比，而不是注册数。
- 倾斜有三种来源：天生低频（地区/类目）、头部大客户（大租户/大商家/大 V）、时间增长（新数据全进最新分片）。
- 倾斜的解法不是换哈希函数（哈希不改变实体的权重），而是**拆大实体**（子账户、分段库存、大租户独立库）。

### 2.2 路由命中率

- 只有**等值或 IN** 能精确落到少量分片；范围、模糊、`OR`、函数包裹（`DATE(created_at)=...`）通常会广播。
- 指标要落到数字：`平均目标分片数 = Σ 每次查询命中分片数 / 查询次数`。核心接口必须等于 1。
- 规范要写进 DAO 层与 SQL 审计：无分片键的查询要么拒绝，要么走明确的离线/搜索通道，不能悄悄广播。

### 2.3 不可变性

- 主流中间件/分布式库都不允许原地更新分片键（跨片搬行 + 唯一键冲突）；MongoDB 4.4 之前分片键不可改，5.0 才支持 reshard（重写全量数据）。
- 所以分片键要由服务端生成（雪花号、基因号）或选业务上天然不变的字段（user_id、tenant_id、account_id），不要选手机号、状态这类会变的。

### 2.4 业务局部性

- 单分片本地事务是成本最低的 ACID；跨片要么 TCC/Saga，要么依赖对账兜底，复杂度和故障面都上一个量级。
- 「同主体的子表用同一个分片键 + 同一个路由算法」才有意义：订单与订单明细都按 user_id 基因路由，才能在一张分片里做本地 JOIN 与事务。

### 2.5 演进与运维

- 取模分片数翻倍（N→2N）会 rehash 一半数据；逻辑分片数一次定足（如 1024），物理库/表只是逻辑片的承载，扩容时按逻辑片搬迁。
- 路由采用 `分片号 -> 物理库表` 的**配置映射**，不要在代码里写死 `shardId % 库数`。

## 3. 按访问主体选键：决策表

| 业务形态 | 典型表 | 首选分片键 | 第二访问维度 | 补救手段 |
|----------|--------|------------|--------------|----------|
| C 端单主体 | 我的订单、账单 | user_id | order_id、流水号 | 主键内嵌 user_id 基因 |
| 平台双边 | 订单、商品 | 主键基因法 | 卖家/商家维度 | 异构索引表 / 同步 ES |
| 金融账户 | 账户、流水 | account_id | 流水号、时间 | 流水号编码分片位 + 时间分区 |
| 多租户 B2B | 几乎所有业务表 | tenant_id | 业务主键 | 大租户独立实例 + 路由表 |
| 社交 Feed | 帖子、收件箱、评论 | user_id / 主体 id | 帖子作者维度 | 推拉结合 + 游标分页 |
| IM 消息 | 消息、会话 | 会话 id | 发送者/接收者 | conv_id 规范化 + 冷热分层 |
| IoT 遥测 | 设备指标 | device_id | 时间范围 | 时间只做分区/排序键 |
| 日志/埋点 | log、event | 不强制按实体路由 | 时间窗口 + 关键字 | 时间分区 + 高频列排序索引 |
| 物流/出行 | 运单、调度 | city_id（路由表） | 单号、用户 | 城市内子分片 + 单号内嵌城市槽 |
| 游戏 | 角色、背包、排行榜 | 玩家 id / 区服 | 公会、交易行 | 区服隔离 + 玩家维度聚合 |

## 4. 单键、复合键、基因法与映射表

| 方案 | 做法 | 优点 | 代价 | 适用 |
|------|------|------|------|------|
| 单键哈希 | `hash(key) % N` | 简单、均匀 | 只能按一个维度精确路由 | 单一访问主体（用户、设备、租户） |
| 复合键 | 分区键 + 子分区/前缀列 | 天然两级裁剪 | 必须带全前缀才精确；前缀分布不均 | 租户 + 用户、城市 + 用户 |
| 范围/路由表 | 按 ID 区间或显式映射 | 扩容只迁少量、可手工挪大客户 | 要维护映射，可能倾斜 | 租户、城市、国家 |
| 基因法 | 把路由键若干低位嵌进全局主键 | 主键与业务键都能单分片路由 | 主键生成器要定制；分片数受基因位数限制 | 订单号、流水号、运单号 |
| 一致性哈希 | 环 + 虚拟节点 | 节点增减影响小 | 仍只按一个键哈希；局部性靠虚拟节点调 | 缓存、无状态路由层 |

**基因法公式**（分片数必须是 2 的幂）：

```text
基因位数 b = log2(最大分片数)
主键 = [全局唯一部分，高位][基因，低 b 位]
基因 = 路由键 & (2^b - 1)

按主键路由：分片号 = 主键 % N   （等价于主键 & (N-1)）
按路由键路由：分片号 = 路由键 % N
因为主键低 b 位 == 路由键低 b 位，两条路径命中同一分片。
```

## 5. 分片数怎么定

- **取 2 的幂**：便于 `% N` / 位掩码路由，也是基因法成立的前提。
- **算容量**：单表控制在 2000 万行或 50GB 以内（InnoDB 经验值，以自身压测为准）。
  例：日增 300 万订单 × 3 年 = 33 亿行，按单片 2000 万需要 165 片 → 取 256；预留增长与大促取 1024。
- **逻辑片与物理节点解耦**：逻辑片一次建足（如 1024），物理上先放 4 库 × 16 表，以后加库只是搬逻辑片。路由函数接受 `shardId -> (ds, table)` 的映射配置。
- **别把分片数当无限**：逻辑片太多（如 4096 张物理表）会拖慢 DDL、备份、连接和元数据；物理表数通常控制在千级以内，靠分库承载。

## 6. 选型验收清单

- [ ] Top 20 SQL 都带分片键（等值/IN），路由日志或 EXPLAIN 显示目标分片数 = 1
- [ ] 写路径 100% 带分片键，且分片键由服务端生成/校验，不接受客户端传空
- [ ] 分片键不可变：更新接口显式拒绝修改分片键
- [ ] 倾斜可观测：分片行数/容量 max/avg > 1.5 告警；按实体统计 TopN 写入
- [ ] 全局唯一性不依赖跨片自增：用基因号/雪花号；唯一约束尽量以分片键为前缀
- [ ] 跨片查询有兜底：报表/导出走离线数仓或异步任务，不在 OLTP 广播扫全片
- [ ] 扩容预案：逻辑片数、路由映射、双写回填与校验脚本都写进设计文档
- [ ] 热点预案：单 key 写入压测；超过阈值走分段/缓存/队列，而不是换分片键
- [ ] 已验证「不带分片键的查询」会被审计标记或拒绝
- [ ] 老数据迁移路径明确（基因法只对新主键成立，老主键怎么办要提前定）
""",
    },
    {
        "section_slug": "method",
        "title": "分片能力速查：六种数据库的分片声明与无键查询代价",
        "summary": "MySQL+ShardingSphere、TiDB、OceanBase、MongoDB、Redis Cluster、ClickHouse/Doris 的分片键声明方式、路由写法与无分片键查询的代价对比。",
        "tags": "ShardingSphere,TiDB,OceanBase,MongoDB,Redis,ClickHouse,Doris,分片键",
        "content": """# 分片能力速查：六种数据库的分片声明与无键查询代价

选键方法论之外，还要知道**每种库到底怎么声明分片、怎么验证路由**。
同样是「分片键」，在 MySQL 中间件是规则列，在 TiDB 是主键/索引前缀，在 MongoDB 是 shard key，在 Redis 是 key 的槽位。

## 0. 总览

| 数据库 | 分片单位 | 分片键怎么声明 | 无分片键查询的代价 | 改分片键成本 |
|--------|----------|----------------|--------------------|--------------|
| MySQL + ShardingSphere | 逻辑表 → 实际库表 | 规则表 `shardingColumn` + 算法 | 广播到所有实际表 | 迁数据 + 改规则 |
| TiDB | Region（key 区间） | 聚簇主键 / 索引前缀 | 走二级索引或全表扫 | 改主键重写表 |
| OceanBase | 分区 Partition | 一级/二级分区键 | 全分区扫描 | 重建分区 |
| MongoDB | Chunk | `shardCollection` 的 shard key | scatter-gather 到所有分片 | 4.4 可精化，5.0 可 reshard |
| Redis Cluster | 16384 个槽 | key 的 CRC16（可用 hash tag） | 客户端不对槽会 MOVED / 多键失败 | 改 key 命名 |
| ClickHouse / Doris | Shard / Bucket | `Distributed` 的 sharding key / `DISTRIBUTED BY HASH` | 扫全部分片/分桶 | 重建表迁移 |

## 1. MySQL + ShardingSphere

```yaml
# 5.x 单数据源 16 张表示例（分库分表时 databaseStrategy/tableStrategy 用同一列）
rules:
  - !SHARDING
    tables:
      t_order:
        actualDataNodes: ds_0.t_order_${0..15}
        tableStrategy:
          standard:
            shardingColumn: order_id
            shardingAlgorithmName: order_inline
    shardingAlgorithms:
      order_inline:
        type: INLINE
        props:
          algorithm-expression: t_order_${order_id % 16}
          allow-range-query-with-inline-sharding: false
```

要点：

- **配了 `shardingColumn` 不等于按它路由**，实际路由由算法表达式/算法类决定。基因法场景下表达式写 `order_id % 16`，由订单号低 4 位等于 user_id 低 4 位来保证与 `user_id % 16` 同片。
- 范围查询在 INLINE 算法下默认会全路由；`allow-range-query-with-inline-sharding: false` 直接报错，逼开发补条件。
- 跨片唯一性要自己保证：分片表自增 ID 互不冲突的前提是**不带全局唯一语义**，对外主键用雪花号/基因号。
- 分片键值更新会被中间件拒绝；应用层也要挡住，不能等到执行时报错。
- 复杂位运算（基因取模、分库/分表分别取不同位段）建议写自定义 `StandardShardingAlgorithm` 类，不要依赖内联表达式的 Groovy 方言差异。

## 2. TiDB

TiDB 没有独立的「分片键」DDL，**主键/唯一键的前缀就是数据的分布键**：key 按范围切成 Region，自动分裂与调度。

```sql
-- 自增主键会连续写到最后一个 Region，形成尾热点
CREATE TABLE t_order (
  id      BIGINT PRIMARY KEY AUTO_RANDOM,   -- 随机化主键高位，打散写入
  user_id BIGINT NOT NULL,
  amount  DECIMAL(12,2) NOT NULL,
  created_at DATETIME(3) NOT NULL,
  KEY idx_user_time (user_id, created_at)
);
```

- `AUTO_RANDOM`（或 `SHARD_ROW_ID_BITS` 用于非聚簇表）制造隐式分片位，解决连续写入热点，但**不改变索引分布**。
- 想让「同用户的数据物理相邻」，用 `PRIMARY KEY (user_id, id)` 的联合聚簇主键；按 `user_id` 范围扫描只读相邻的 Region 区间。代价是按 `id` 全局查要走二级索引/回表。
- 时间范围大、需要定期删历史：可加 `PARTITION BY RANGE (created_at)`，分区裁剪减少扫描；分区是逻辑组织，Region 均衡仍由 TiKV 负责。
- 验证：`EXPLAIN` 看 `Task`/`access object`，以及 Grafana 的 Region 热点面板；`AUTO_INCREMENT` 每节点缓存不连续，不要拿它当业务单号。

## 3. OceanBase（MySQL 模式）

```sql
CREATE TABLE t_order (
  order_id BIGINT NOT NULL,
  user_id  BIGINT NOT NULL,
  created_at DATETIME NOT NULL,
  PRIMARY KEY (order_id, created_at)
)
PARTITION BY HASH (user_id) PARTITIONS 16;
```

- 分区键必须是主键/唯一键的子集（MySQL 模式），否则建表报错；所以主键要带上分片/分区列。
- 常用两级分区：一级 `HASH(user_id)` 打散，二级 `RANGE(created_at)` 按月滚动清理；二级分区还能做冷数据迁移。
- 分区裁剪靠 `EXPLAIN` 验证目标分区数；没有分区键条件就是全分区扫描。
- OceanBase 的副本/Leader 分布由 Paxos 组决定，分区数也影响 Leader 均衡；小表不要过度分区。

## 4. MongoDB

```javascript
// 单一哈希分片键：按 user_id 等值查询可定位单分片
sh.shardCollection("app.orders", { user_id: "hashed" })

// 范围复合分片键：必须带全两个字段才能精确定位
sh.shardCollection("app.orders", { tenant_id: 1, user_id: 1 })
```

- `hashed` 分布均匀、适合等值路由；范围键（`1`）支持范围查询与区域分片（Zone），但容易因单调键（时间、自增）产生尾热点。
- 复合分片键最多有一个 `hashed` 字段；查询只带前缀、不带完整分片键时，只能裁剪到部分 chunk，通常仍是多分片扫描。
- 唯一索引必须以分片键为前缀，否则无法建唯一约束（跨分片唯一要另建校验表）。
- 4.4 起支持 `refineCollectionShardKey`（只能追加后缀字段）；5.0 起 `reshardCollection` 可改分片键，但会重写数据、期间有额外负载，当作迁移工具而不是日常操作。

## 5. Redis Cluster

Cluster 把 key 的 CRC16 映射到 16384 个槽，**分片键就是 key 本身**；多键命令（MGET、事务、Lua）要求 key 同槽，用 hash tag 强制同槽：

```text
{wx:1001}:seq         ← 只对花括号里的 wx:1001 计算槽位
{wx:1001}:last_read
{wx:1001}:inbox
```

- 同一个用户/会话的多个 key 挂同一 tag 可以同槽原子操作；但**大客户/大 V 的所有 key 挂同一 tag 会形成单槽热点**，槽不能拆。
- 大量 key 带相同 tag 时注意倾斜：热门 tag 可加子号 `{wx:1001:3}` 手动拆散，读时归并。
- 没有 tag 的 key 各自算槽；`MGET` 跨槽会报 CROSSSLOT，别指望客户端帮你拆。
- 大 key（大 hash/list）是内存与迁槽的瓶颈，该拆字段拆字段，不要靠集群规模解决。

## 6. ClickHouse 与 Doris / StarRocks

```sql
-- ClickHouse：分布式表按 device_id 哈希分片，本地表按天分区、按 (device_id, ts) 排序
CREATE TABLE telemetry_local ON CLUSTER ck (
  device_id UInt64, ts DateTime, value Float64
) ENGINE = ReplicatedMergeTree
PARTITION BY toYYYYMMDD(ts)
ORDER BY (device_id, ts);

CREATE TABLE telemetry ON CLUSTER ck AS telemetry_local
ENGINE = Distributed('ck', 'db', 'telemetry_local', cityHash64(device_id));
```

```sql
-- Doris：分桶键 device_id（高基数、等值查询），分区键 ts（时间裁剪）
CREATE TABLE telemetry (
  device_id BIGINT, ts DATETIME, value DOUBLE
) DUPLICATE KEY(device_id, ts)
PARTITION BY RANGE(ts) ()
DISTRIBUTED BY HASH(device_id) BUCKETS 32
PROPERTIES (
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "DAY",
  "dynamic_partition.start" = "-30",
  "dynamic_partition.end" = "3",
  "dynamic_partition.prefix" = "p"
);
```

- **分片键（分桶键）与分区键/排序键是三个角色**：分片键决定数据去哪个节点，分区键负责裁剪与生命周期，排序键（前缀索引）决定单节点内扫描效率。
- ClickHouse 的 Distributed 表带 `device_id = ?` 等值过滤可下推裁剪分片；只带时间范围会并发扫所有分片。
- Doris 分桶键要高基数、分布均匀且是高频等值条件；分桶数 = 数据量 / 单桶 1GB 左右的经验值，过少单桶太大，过多小文件。
- 没有分片键的聚合/报表：走物化视图/预聚合表，或按业务允许的维度（天、区域）再建一张宽表，不要直查原始表。

## 7. 一分钟选型结论

- **需要跨分片事务/强一致，数据量在亿级** → MySQL + ShardingSphere 或 TiDB / OceanBase（按分片键本地事务，不可避免时接受最终一致）。
- **文档模型、灵活 schema、多地域** → MongoDB，等值路由优先 `hashed`，范围查询优先复合范围键，注意唯一索引限制。
- **纯缓存/会话态** → Redis Cluster，用 hash tag 保局部性，同时防热门 tag 倾斜。
- **分析型、写多读多、时间裁剪** → ClickHouse / Doris / StarRocks，分片键选实体键，时间一律做分区。
""",
    },
    # ── 电商交易 ────────────────────────────────────────────────────────────
    {
        "section_slug": "ecommerce",
        "title": "电商订单表：把 user_id 基因写进 order_id",
        "summary": "C 端按 user_id 查订单、支付回调按 order_id 查单，两个维度都要单分片：用 10 位基因法让订单号自带用户分片位，商家维度另建异构索引表。",
        "tags": "电商,订单,基因法,order_id,异构索引表,分片键",
        "content": """# 电商订单表：把 user_id 基因写进 order_id

## 1. 场景与访问模式

- 规模假设：日订单 300 万，留存 5 年约 55 亿行；单行约 1KB（含索引约 1.5KB）→ 原始数据 8TB 级别。
- 方案：16 库 × 64 表 = 1024 个逻辑分片，每片约 540 万行，单表 8GB 左右。

| 调用方 | 查询条件 | 占比 | 路由要求 |
|--------|----------|------|----------|
| C 端「我的订单」 | `user_id = ? ORDER BY created_at DESC LIMIT 20` | ~70% | 单分片，禁止跨片排序 |
| 订单详情 / 支付回调 | `order_id = ?` | ~25% | **单分片**（回调方只有订单号，没有 user_id） |
| 客服 / 风控 | `order_id = ?`、手机号 | ~4% | 单分片，手机号走检索 |
| 商家后台 | `merchant_id = ?` + 时间范围 | ~1% | 可接受秒级延迟 |
| 运营对账 / 报表 | 时间范围 + 聚合 | 离线批 | 走数仓，不在 OLTP 广播 |

核心矛盾：**C 端最热的查询按 user_id，支付回调只有 order_id**，两边都要求单分片，
而订单号全局唯一、生成时又不想依赖 user 路由表。这正是基因法的典型场景。

## 2. 候选分片键对比

| 分片键 | 我的订单 | order_id 回调 | 商家后台 | 分布 | 结论 |
|--------|----------|---------------|----------|------|------|
| 仅 user_id | 单分片 | 无键 → 1024 片广播 | 广播 | 好 | 回调被打爆，否 |
| 仅 order_id | 跨片聚合/全局索引 | 单分片 | 广播 | 好 | C 端最热查询不可接受 |
| merchant_id | 广播 | 广播 | 单分片 | 大商家倾斜 | 否 |
| **user_id 基因嵌入 order_id** | 单分片 | 单分片 | 广播（异构表兜底） | 好 | ✅ 选定 |

## 3. 订单号生成规则（基因法）

订单号 63 位有符号正整数（符号位 0），低 10 位是基因：

```text
[41 bit 毫秒时间][8 bit 机器号][4 bit 序列][10 bit 基因]
基因   = user_id & 1023        # 低 10 位
分片号 = order_id & 1023 = user_id & 1023
```

- 分片数必须是 2 的幂且 ≤ 1024（基因位 10 位 = 1024 个逻辑片）。
- 物理 16 库 × 64 表时：`库号 = 基因 >> 6`（0~15），`表号 = 基因 & 63`（0~63）。
- 序列 4 bit = 每毫秒每机器 16 个（约 1.6 万 TPS/机）；不够就压缩机器位换序列位，**基因位的位置和长度不能动**。
- 同一毫秒序列用尽时自旋等下一毫秒；机器号由配置/注册中心分配，别用 IP 末位拍脑袋（容器 IP 会变）。

```java
public long nextOrderId(long userId) {
    long gene = userId & 0x3FFL;                    // 10 bit 基因
    long ts   = System.currentTimeMillis() - EPOCH; // 41 bit
    return (ts << 22)
         | ((workerId & 0xFFL) << 14)               // 8 bit 机器
         | ((seq.getAndIncrement() & 0x0FL) << 10)  // 4 bit 序列
         | gene;                                    // 10 bit 基因在最低位
}
```

## 4. 表结构与路由

```sql
-- 每个逻辑分片结构相同，这里以 t_order_0 示意
CREATE TABLE t_order_0 (
  order_id    BIGINT PRIMARY KEY,
  user_id     BIGINT NOT NULL,
  merchant_id BIGINT NOT NULL,
  amount      DECIMAL(12,2) NOT NULL,
  status      TINYINT NOT NULL,
  created_at  DATETIME(3) NOT NULL,
  KEY idx_user_time (user_id, created_at)
);
```

- 主键就是 `order_id`，同用户的所有订单落在同一分片；本地索引 `(user_id, created_at)` 支撑列表分页。
- 路由（分片算法类内实现）：

```python
def route(order_id: int):
    g = order_id & 0x3FF      # 低 10 位基因
    return g >> 6, g & 0x3F   # (ds_idx 0..15, table_idx 0..63)
```

- ShardingSphere 中配置 `shardingColumn: order_id`，算法用自定义 `StandardShardingAlgorithm`（不要在 INLINE Groovy 里写位运算）。
  按 `user_id` 查时业务层先用 `user_id & 1023` 算分片再下推，或者中间件同时支持 `user_id` 作为 hint。
- 典型 SQL 路由验证目标分片数必须为 1：

```sql
-- 我的订单：order_id 没有出现在 WHERE，但路由 hint 由 user_id 计算
SELECT order_id, amount, status, created_at
FROM t_order
WHERE user_id = ? AND created_at >= ?
ORDER BY created_at DESC
LIMIT 20;

-- 支付回调：只有 order_id
SELECT order_id, status, amount FROM t_order WHERE order_id = ?;
```

## 5. 商家维度：异构索引表，而不是在主表广播

- 商家后台的查询模式是 `merchant_id + 时间`，占比低但大商家单条 SQL 扫 1024 片会拖垮集群。
- 正确做法：另建 `t_merchant_order`，**分片键 merchant_id**，只存商家后台需要的字段（订单号、金额、状态、时间），由 binlog → MQ 异步同步。
  - 幂等：以 `order_id` 做 upsert；索引表只追加/更新状态，不做资金逻辑。
  - 延迟：秒级；商家点「实时校验」时按 `order_id` 回主表查真实状态。
  - 超大商家（月单 > 500 万）单独分区或独立分片组，避免一个商家占满一片。
- 不要「在主表加 merchant_id 索引然后广播查询」——1024 片 × 索引范围扫描 = 一次后台查询打满全库。
- 手机号/运单号/商品名等非分片维度查询统一走 ES/检索服务，只回查主表主键。

## 6. 热点、倾斜与边界

- **分布**：user_id 由发号器分配，活跃用户天然分散；要防的是刷单号/测试号（单用户百万订单）——风控识别 + 业务限流，分片层解决不了单实体倾斜。
- **大促写峰值**：总 TPS 被 1024 片摊薄，线性加库；真正的瓶颈变成全局发号（雪花号本地生成，无中心）、支付回调重试和数据库连接数。
- **无分片键的查询**（手机号、对账、按时间导出）走数仓/异步任务；禁止 `ORDER BY created_at LIMIT` 跨片。
- **历史包袱**：基因法只对**新生成**的订单号成立。如果历史订单号没有基因位，要么保持旧路由并存（按订单号查不到时回退旧分片/路由表），要么迁移时重写订单号（外部引用要同步改）。上线前必须先确认历史数据策略。

## 7. 验收清单

- [ ] 5 类典型 SQL 路由验证目标分片数均为 1（我的订单、订单详情、支付回调、客服查询、商家列表）
- [ ] 抽样百万订单校验 `order_id & 1023 == user_id & 1023`，不一致数为 0
- [ ] 16 库分片行数 max/avg < 1.3；Top10 用户订单量占比在预期内
- [ ] 商家异步入库延迟 P99 < 3s，订单号唯一约束只在主表保证
- [ ] 无分片键查询被审计规则标记，运营报表全部走离线通道
- [ ] 历史订单路由方案（路由表/双写/不改号）已在设计文档中定稿
""",
    },
    {
        "section_slug": "ecommerce",
        "title": "电商商品与库存：sku_id 分片 + 卖家基因，秒杀热点另治",
        "summary": "商品/库存按 sku_id 分片并把 seller_id 低位嵌入 sku_id 基因，C 端与商家后台都单分片；秒杀单 SKU 热点用分段库存与缓存预扣，不靠换分片键。",
        "tags": "电商,商品,库存,秒杀,基因法,热点,分段库存",
        "content": """# 电商商品与库存：sku_id 分片 + 卖家基因，秒杀热点另治

## 1. 场景与访问模式

- 规模假设：在售 SKU 8000 万，库存行同量级；库存扣减峰值 20 万 TPS，秒杀单 SKU 可达 5 万 QPS。
- 读远多于写：商品详情 50 万 QPS 主要走缓存；真正落到数据库的是扣减、商家改价/补货、对账。

| 调用方 | 条件 | 占比 | 路由要求 |
|--------|------|------|----------|
| 商品详情 | `sku_id = ?` | 绝大多数读 | 单分片（缓存未命中回源） |
| 下单扣减库存 | `sku_id = ?`（单 SKU 或批量） | 写峰值 | 单 SKU 单分片；批量尽量同片 |
| 商家后台 | `seller_id = ?` 列表 / 批量改价 / 补货 | 中 | 单分片，商家下商品尽量同片 |
| 搜索/类目筛选 | keyword / category / 排序 | 读 | 走 ES，不在分片库 LIKE |
| 财务/商家报表 | seller_id + 时间 | 离线 | 数仓 |

## 2. 选键：sku_id 基因法

| 候选分片键 | 商品详情 | 商家后台 | 分布 | 结论 |
|------------|----------|----------|------|------|
| sku_id 直接哈希 | 单分片 | 全库广播 | 均匀 | 商家后台不可接受 |
| seller_id | 全库广播 | 单分片 | 大商家倾斜 | 否 |
| category_id | 单（需带类目） | 广播 | 服饰类目可占 40%+ | 严重倾斜，否 |
| **sku_id 内嵌 seller_id 基因** | 单分片 | 单分片 | 均匀（卖家分散） | ✅ |

- 分片数 256 = 16 库 × 16 表（2^8），基因 8 位。
- `sku_id` 由平台发号器生成：高位为雪花/序列保证全局唯一，**低 8 位 = `seller_id & 0xFF`**。
- 路由：`分片号 = sku_id & 0xFF`。按 `seller_id` 查询时，`shard = seller_id & 0xFF`，同样单分片。
- 副作用：**一个卖家的所有 SKU 落在同一分片**，便于商家级批量事务；头部卖家单分片数据量大，可按卖家分级把超大卖家路由到独立库（显式倾斜，比打散后批量事务跨片更好）。

## 3. 表结构与扣减

```sql
CREATE TABLE t_sku_0 (
  sku_id     BIGINT PRIMARY KEY,
  seller_id  BIGINT NOT NULL,
  title      VARCHAR(200) NOT NULL,
  price      DECIMAL(12,2) NOT NULL,
  status     TINYINT NOT NULL,
  updated_at DATETIME(3) NOT NULL,
  KEY idx_seller (seller_id, updated_at)
);

CREATE TABLE t_stock_0 (
  sku_id     BIGINT PRIMARY KEY,
  available  INT NOT NULL,
  locked     INT NOT NULL DEFAULT 0,
  version    INT NOT NULL DEFAULT 0,
  updated_at DATETIME(3) NOT NULL
);
```

单 SKU 扣减（检查与扣减同语句，原子）：

```sql
UPDATE t_stock_0
SET available = available - ?, version = version + 1, updated_at = NOW(3)
WHERE sku_id = ? AND available >= ?;
-- 影响行数 = 1 才算成功；0 表示库存不足或并发被抢先
```

## 4. 跨 SKU 下单的事务边界

- **利用业务拆分消除跨片**：电商天然按店铺拆单，而店铺 = seller；同店铺的 SKU 经基因法在同一分片，
  子单内「订单 + 明细 + 库存」可以是一个**本地事务**，没有分布式事务。
- 跨店铺合并支付不改库存路由：支付是资金域，库存按子单分别扣；各子单独立本地事务，失败整单回滚用业务补偿。
- 购物车同时勾选跨店铺商品时：按卖家生成子单 → 每个子单本地事务；任一子单失败，其余子单取消并释放库存（Saga，幂等键 `(order_id, sku_id)`）。
- 不要常态引入 XA/2PC：性能与故障面都不划算。

## 5. 秒杀热点 SKU：这是热 key，不是倾斜

同一个 `sku_id` 的所有并发写落在同一行，**换分片键、加机器都躲不掉行锁串行化**。分层治理：

1. **前置拦截**：库存预热到 Redis，Lua 脚本原子预扣 + 限购令牌；卖完的请求在缓存层就返回，不打 DB。
2. **异步落库**：预扣成功后写 MQ（按 sku_id 分区保序），消费端批量合并扣减 DB；失败回补 Redis。
3. **分段库存**（DB 层进一步拆行）：
   ```sql
   -- 同一逻辑 SKU 拆 64 段库存，仍在同一分片内，不改变分片键
   CREATE TABLE t_stock_bucket_0 (
     sku_id     BIGINT NOT NULL,
     bucket     SMALLINT NOT NULL,   -- 0..63
     available  INT NOT NULL,
     PRIMARY KEY (sku_id, bucket)
   );
   -- 扣减按用户 hash / 随机选桶，某桶售罄换下一个
   UPDATE t_stock_bucket_0 SET available = available - 1
   WHERE sku_id = ? AND bucket = ? AND available > 0;
   ```
   总库存 = `SUM(available)`（读多写少，可缓存汇总值）；这是把单行锁竞争分散到 64 行。
4. **热点隔离**：秒杀活动 SKU 路由到独立活动库/实例（路由映射），避免打满日常交易库；活动结束回迁库存。
5. **兜底**：售罄后请求挡在网关/缓存；DB 只处理真实有效的少量扣减。

## 6. 商品搜索与报表

- 搜索、类目筛选、销量/价格排序走 ES（文档主键 sku_id，全量同步）；分片库不做 `LIKE '%xx%'` 与多条件动态排序。
- 商家后台列表按 `seller_id` 单分片查本地索引；商家经营报表离线到数仓按 seller_id 聚合，在线只查小范围明细。
- 价格/上下架变更：按 sku_id 路由更新 + 删缓存（先更库后删缓存，防脏读）；批量改价用同分片批量 SQL。

## 7. 验收清单

- [ ] 按 sku_id、按 seller_id 两类查询路由日志目标分片数 = 1
- [ ] 抽样校验 `sku_id & 0xFF == seller_id & 0xFF`
- [ ] 单分片行数 max/avg < 1.5；头部卖家里单分片占比有清单
- [ ] 单 SKU 扣减并发压测：不超卖（最终 `available >= 0`，成功次数 = 初始库存）
- [ ] 秒杀场景压测 Redis 预扣与 DB 实际更新比例 < 5%，证明流量被前置拦截
- [ ] 跨店铺子单失败补偿用例：部分扣减后回滚无残留、重复请求幂等
""",
    },
    # ── 金融支付 ────────────────────────────────────────────────────────────
    {
        "section_slug": "finance",
        "title": "支付账户与流水：account_id 路由，流水号带分片位，热点大账户拆子户",
        "summary": "账户/流水按 account_id 分 1024 片，时间只做账期分区；流水号内嵌分片位支持按号查单，大商户热点靠母子账户拆分，同分片本地事务保证借贷一致。",
        "tags": "金融,支付,账户,流水,热点账户,account_id,分片位",
        "content": """# 支付账户与流水：account_id 路由，流水号带分片位，热点大账户拆子户

## 1. 场景与硬约束

- 规模假设：账户 6 亿，日流水 2 亿笔；只保留最近 90 天在 OLTP（约 180 亿行，1024 片 → 每片约 1760 万行），更早数据按月归档到冷库/数仓。
- 硬约束：
  1. **同账户借贷必须原子**（余额与流水一致，不能借钱）；
  2. **幂等**：同一 `request_no` 重试只生效一次；
  3. **可追溯**：按账户查流水、按流水号查单、监管按时间范围核查；
  4. 不可篡改：流水只追加，冲正写反向流水而非 UPDATE。

| 访问场景 | 条件 | 特征 |
|----------|------|------|
| 记账/余额查询 | `account_id = ?`、`request_no = ?` | 强一致，单分片本地事务 |
| 客户查流水 | `account_id = ?` + 时间范围，游标分页 | 单分片 + 时间倒序 |
| 支付回调 / 查单 | `flow_id = ?`、`request_no = ?` | 需单分片 |
| 日终对账 / 监管 | 时间范围 + 商户/渠道聚合 | 全量，离线 |
| 热点商户 | 平台归集户日百万笔 | 单账户并发 |

## 2. 选键

- **分片键 `account_id`**，1024 个逻辑片（`account_id % 1024`），物理 16 库 × 64 表；逻辑片固定，扩容只搬物理承载。
- **流水号 `flow_id` 内嵌分片位**，让「只有流水号的查单/对账」也能单分片路由：

```text
flow_id 63 位 = [38 bit 毫秒时间][8 bit 机器][7 bit 序列][10 bit 分片位]
分片位 = account_id & 1023
分片号 = flow_id & 1023 = account_id & 1023
```

  38 位毫秒约可用 8.7 年（以发号起点计算，到期换纪元即可）；7 位序列 = 每毫秒每机器 128 个。
- **时间不做分片键，只做表内分区**：按 `created_at` 月度 RANGE 分区。
  - 按账户查只落单分片，再裁剪到 1~3 个月分区；
  - 按月 `DROP PARTITION` 归档，删除不影响主表；
  - 如果按时间做 hash 分片，客户查 90 天流水会散落到所有分片。
- **幂等键** `request_no` 由商户生成、不含分片信息：把它放进 `(account_id, request_no)` 的唯一约束，随账户一起路由到单分片，不需要全局幂等表。

## 3. 表结构：幂等、余额、流水同分片

```sql
-- 所有表结构在 1024 个分片内相同，以下为分片 0 示意

-- 1) 幂等受理表：本地唯一键挡重复请求
CREATE TABLE t_payment_request_0 (
  account_id  BIGINT NOT NULL,
  request_no  VARCHAR(64) NOT NULL,
  flow_id     BIGINT NOT NULL,
  status      TINYINT NOT NULL,          -- 1 处理中 2 成功 3 失败
  created_at  DATETIME(3) NOT NULL,
  PRIMARY KEY (account_id, request_no)
);

-- 2) 账户余额表
CREATE TABLE t_account_0 (
  account_id  BIGINT PRIMARY KEY,
  balance     DECIMAL(20,4) NOT NULL,    -- 可用余额
  frozen      DECIMAL(20,4) NOT NULL DEFAULT 0,
  status      TINYINT NOT NULL,
  updated_at  DATETIME(3) NOT NULL,
  CHECK (balance >= 0)                   -- 8.0.16+ 生效
);

-- 3) 流水表：按月分区
CREATE TABLE t_account_flow_0 (
  flow_id     BIGINT NOT NULL,
  account_id  BIGINT NOT NULL,
  amount      DECIMAL(20,4) NOT NULL,
  direction   TINYINT NOT NULL,          -- 1 入账 -1 出账
  balance_after DECIMAL(20,4) NOT NULL,
  biz_type    VARCHAR(32) NOT NULL,
  created_at  DATETIME(3) NOT NULL,
  PRIMARY KEY (flow_id, created_at),
  KEY idx_account_time (account_id, created_at)
) PARTITION BY RANGE COLUMNS (created_at) (
  PARTITION p202612 VALUES LESS THAN ('2027-01-01'),
  PARTITION p202701 VALUES LESS THAN ('2027-02-01')
);
```

**MySQL 分区表陷阱**：分区表的唯一键必须包含分区列。所以幂等约束不能直接建在流水表上
（`UNIQUE(account_id, request_no)` 不带 `created_at` 会被拒绝；带上 `created_at` 又挡不住隔天重试）。
正确做法就是上面的 `t_payment_request`：不分区的幂等表 + 分区流水表，同一个分片内同一本地事务。

单笔记账事务（单分片本地 ACID）：

```sql
START TRANSACTION;
INSERT INTO t_payment_request_0 (account_id, request_no, flow_id, status, created_at)
VALUES (?, ?, ?, 1, NOW(3));                 -- 主键冲突 = 重复请求，回滚后返回原结果
UPDATE t_account_0
SET balance = balance + ?, updated_at = NOW(3)
WHERE account_id = ? AND balance + ? >= 0;    -- 出账时防透支，影响行数必须为 1
INSERT INTO t_account_flow_0 (flow_id, account_id, amount, direction, balance_after, biz_type, created_at)
VALUES (?, ?, ?, ?, ?, ?, NOW(3));
UPDATE t_payment_request_0 SET status = 2 WHERE account_id = ? AND request_no = ?;
COMMIT;
```

## 4. 跨账户转账：同步不跨片，异步靠幂等与对账

- 同账户操作（充值、消费、冻结/解冻、提现）全部单分片本地事务。
- A → B 转账大多跨分片（随机两账户同片概率 1/1024），**不要用 XA/2PC 作为常态**：
  1. A 所在分片本地事务：扣 A、写 `TRANSFER_OUT` 流水、写全局凭证 `transfer_id`；
  2. 发可靠消息（事务消息/MQ 表）；
  3. B 所在分片消费：以 `(account_id=B, transfer_id)` 幂等入账、写 `TRANSFER_IN`；
  4. 定时任务扫「出账成功、入账未完成」超过阈值的凭证做重试/冲正；
  5. 日终对账：借贷不平、单边账自动告警并由人工/自动冲正。
- 业务允许时把互转频繁的账户（平台商户与结算子户）设计成同分片，把跨片比例降下来。
- 流水只追加：冲正写反向流水并引用原 `flow_id`，不 UPDATE 原记录；资金表的更新都带条件与影响行数校验。

## 5. 热点账户：大商户/平台归集户

单账户日百万笔、并发写同一行余额 → 行锁排队。**这不是倾斜，换分片键无效**，治法是把一个逻辑账户拆成多个可独立加锁的物理实体：

1. **母子账户（推荐）**
   - 为热点商户开 N 个子户，各自有独立 `account_id`（独立基因、分散到不同分片）；
   - 收款按门店/渠道/用户等业务键路由到子户，记账并发被摊到 N 个分片；
   - 主户余额 = 子户余额汇总（读多写少，用余额快照表 + 定时/异步汇总，主户展示容忍秒级延迟）；
   - 提现/扣费按需要从子户划拨，或维护主户可用额度。
   - 元数据表 `t_sub_account(parent_id, sub_id, bucket_rule)` 全局广播或缓存。
2. **分段余额**：单账户余额拆 `balance_seg` 多行（如 64 段），每段独立行扣减，余额 = SUM；适合红包池、积分池。
3. **异步内存记账**：非实时场景（返现、利息、分润）按账户在内存队列串行合并，批量落库；实时支付仍需数据库行锁保证不透支。
4. **独立实例**：头部商户整体迁移到独立库/独立实例，把热点关进小笼子。

反例：给同一 `account_id` 加盐分片（`account_id + 随机数`）——查余额要跨 N 片求和、行锁冲突仍在，只是把问题变复杂。

## 6. 查询、归档与合规

- 客户查流水：`account_id = ? AND created_at >= ? ORDER BY created_at DESC LIMIT 50`，单分片 + 分区裁剪 + 本地 `(account_id, created_at)` 索引；深翻页用 `(created_at, flow_id)` 游标，不用大 OFFSET。
- 按流水号查：`WHERE flow_id = ?` 低 10 位算分片，单分片主键点查。
- 90 天以外：热表 `DROP PARTITION` 前导出到对象存储/ClickHouse；历史查询走归档库（按 account_id 哈希 + 月分区）。
- 对账/监管按时间范围的批量查询走离线数仓（从 binlog/归档同步），不在 OLTP 1024 片广播。
- 结合平台权限体系：账户与流水表配置列级授权与脱敏（卡号、手机号、金额按角色可见），所有查账操作落审计日志。

## 7. 验收清单

- [ ] 余额/记账/查流水/按流水号查单四类 SQL 路由验证目标分片数 = 1
- [ ] 并发扣减压测（同账户 500 并发）：无透支、余额 + 流水一致、无死锁堆积
- [ ] 同一 `request_no` 并发/隔天重试：只产生一笔流水，返回原结果
- [ ] 跨账户转账故障注入（B 分片宕机）：不丢单、不双记，补偿任务能收敛
- [ ] 80 个分片分区自动创建、按月 DROP 归档演练通过
- [ ] 热点商户拆子户后单分片 TPS 与行锁等待下降 ≥ 80%
- [ ] 无关角色查账被列权限/脱敏拦截，查账操作审计可检索
""",
    },
    # ── 社交与 IM ───────────────────────────────────────────────────────────
    {
        "section_slug": "social",
        "title": "社交 Feed 与评论：user_id 管归属、post_id 带作者基因、大 V 走拉模式",
        "summary": "帖子按 post_id（内嵌 author_id 基因）单分片，收件箱按 user_id 写扩散，大 V 内容走 outbox 读扩散；评论跟随帖子分片，爆款帖靠缓存与分桶治理。",
        "tags": "社交,Feed,评论,写扩散,读扩散,大V,基因法",
        "content": """# 社交 Feed 与评论：user_id 管归属、post_id 带作者基因、大 V 走拉模式

## 1. 场景与核心矛盾

- 规模假设：5 亿用户，DAU 2 亿；日发帖 2000 万，日评论 5 亿；读:写 ≈ 100:1。
- 关注关系平均 200，头部账号粉丝千万级。
- 两个访问方向互相拉扯：
  - 读 Feed：按 **user_id** 取「我关注的人发的帖子」，要求单分片 + 有序；
  - 看帖子/评论：按 **post_id** 取详情与评论列表。
- 大 V 一条帖要写千万粉丝的收件箱 → 纯写扩散不可行，必须推拉结合。

## 2. 分片键总览

| 表 | 分片键 | 读路由 |
|----|--------|--------|
| `t_post` | `post_id`（低 8 位 = `author_id & 0xFF`） | 详情按 post_id、作者主页按 author_id，都单分片 |
| `t_post_inbox` | `user_id` | 读个人 Feed 单分片 + 本地有序 |
| `t_post_outbox` | `author_id` | 拉模式读取大 V 最近内容单分片 |
| `t_comment` | `post_id` | 某帖评论列表与计数单分片 |
| `t_follow` | `follower_id` | 取关注列表单分片 |
| `t_post_count` | `post_id` | 计数写放大缓冲（Redis + 异步落库） |

- `post_id` 生成：雪花号低 8 位替换为 `author_id & 0xFF`，分片号 = `post_id & 0xFF`；
  效果是**同一作者的内容落同一分片**（作者发文量有限，不会形成热点），按 post_id 查也能直接定位。
- 帖子分片数 256（16 库 × 16 表），作者基因 8 位；用户维度表同样 256 片，保证两套路由独立且均匀。

## 3. 推拉结合：普通作者写扩散，大 V 读扩散

```text
阈值：粉丝数 < 10 万 → 写扩散；粉丝 ≥ 10 万 → 读扩散（阈值按活跃粉丝数动态调整）

发帖：
  post 落 author 分片
  ├─ 普通作者：异步 fan-out 写粉丝 inbox（按 user_id 分片批量写，只存 post_id+作者+时间+分数）
  └─ 大 V：只写 outbox，不写粉丝 inbox

读 Feed(user_id)：
  1) 读 user 的 inbox（单分片，最近 500 条）
  2) 查 t_follow 拿到关注的大 V 列表 → 分别拉各 outbox 最近 N 条（多个单分片点查）
  3) 按 (score, post_id) 归并排序，游标分页返回
```

- 写扩散的容量控制：inbox 只保留最近 500~1000 条（超出异步裁剪），普通用户关注多时读放大 = 关注数，故 inbox 是主路径。
- 拉模式大 V 数量有限（关注列表里通常 < 50 个），第 2 步是有限个单分片查询，可并发与本地缓存。
- 阈值切换（某作者从普通变大 V）需双写过渡：先同时写 outbox、继续写 inbox，读取侧按新标记切换，避免丢内容或重复。

## 4. Feed 游标分页与索引

- 用 `(score, post_id)` 做游标，禁止 `OFFSET` 深翻页（越翻越慢且数据漂移）：

```sql
-- inbox / outbox 结构相同，分片内本地有序
CREATE TABLE t_post_inbox_0 (
  user_id   BIGINT NOT NULL,
  score     BIGINT NOT NULL,           -- 排序分（发布时间 + 权重），不依赖实时计算
  post_id   BIGINT NOT NULL,
  author_id BIGINT NOT NULL,
  created_at DATETIME(3) NOT NULL,
  PRIMARY KEY (user_id, score, post_id),
  KEY idx_user_created (user_id, created_at)
);

SELECT post_id, author_id, score
FROM t_post_inbox_0
WHERE user_id = ? AND (score, post_id) < (?, ?)
ORDER BY score DESC, post_id DESC
LIMIT 20;
```

- `score` 写入时算好并落库（若后续要做重排/多样性，可在应用层对一页内少量候选做二次排序，别让数据库跨片排序）。

## 5. 评论表与爆款帖热点

- 评论的读永远是「某帖子下的评论列表/楼中楼」→ 按 `post_id` 分片，帖子与评论同片，列表 + 计数一次拿到。
- 爆款帖（明星离婚/热点事件）所有评论集中在一个 `post_id`：**这是单实体写热点，分片键无能为力**。分级处理：
  1. 计数（评论数/点赞数）走 Redis `HINCRBY`，异步批量回写 DB，读走缓存；
  2. 热门帖评论写入走 MQ 削峰，消费端批量插入；展示层读缓存/读副本；
  3. 极端热帖开「评论分桶」：`t_comment_hot` 以 `(post_id, bucket)` 分 8~16 桶（bucket = comment_id % 8），读时并发查 8~16 个桶归并；只对白名单热帖启用，普通帖仍是单分片；
  4. 读副本 / 本地缓存兜底。

## 6. 候选键对比

| 分片键 | 读 Feed | 查详情/评论 | 作者主页 | 分布 | 结论 |
|--------|---------|-------------|----------|------|------|
| user_id（全部表） | inbox 好 | 评论/详情跨片 | 跨片聚合 | 好 | 详情与评论不可接受 |
| post_id 直接哈希 | 无关 | 单分片 | 作者所有帖散落 | 好 | 作者主页跨片 |
| author_id（全部表） | Feed 跨片 | 单分片 | 好 | 大 V 倾斜 | 否 |
| **分表定制：post 基因 / inbox user / comment 跟 post** | 单分片 | 单分片 | 单分片 | 好 | ✅ |

## 7. 验收清单

- [ ] 读个人 Feed 路由验证目标分片数 ≤ 1 + 大 V outbox 数量（有上限）
- [ ] 发帖后普通粉丝收件箱延迟 P99 < 2s；大 V 发帖不触发 fan-out
- [ ] 游标翻页正确性：翻 100 页不重不漏，无 OFFSET
- [ ] 0 个普通帖评论跨片；热帖分桶归并排序与单分片一致
- [ ] 计数最终一致：Redis 与 DB 偏差收敛 < 1 分钟
- [ ] 校验 `post_id & 0xFF == author_id & 0xFF` 抽样 100% 成立
""",
    },
    {
        "section_slug": "social",
        "title": "IM 消息：会话 id 做分片键，seq 保序，大群单独治",
        "summary": "消息按会话 conv_id 分片，双方与群成员消息落在同一分片；会话内 seq 严格递增（Redis hash tag + DB 兜底），客户端按 seq 增量拉取；大群用分桶与读扩散。",
        "tags": "IM,消息,会话,conv_id,seq,Redis hash tag,大群",
        "content": """# IM 消息：会话 id 做分片键，seq 保序，大群单独治

## 1. 场景与访问模式

- 规模假设：DAU 1.5 亿，日增消息 100 亿条（约 2TB/天）；峰值 50 万条/秒；热数据保留 7~30 天，历史归档。
- 所有查询都围绕「一个会话」展开：
  - 客户端拉新消息：`conv_id + seq > last_seq LIMIT 100`
  - 翻历史：`conv_id + seq < min_seq ORDER BY seq DESC LIMIT 50`
  - 重试/幂等：`conv_id + client_msg_id`
  - 同步会话列表：按 `user_id` 查会话摘要与未读数

## 2. 为什么分片键必须是会话，而不是发送者/接收者

| 分片键 | 双人会话 | 群聊 | 多端同步 | 结论 |
|--------|----------|------|----------|------|
| sender_id | 收件人拉消息跨所有分片 | 成员拉取跨片 | 同发送者多端同片 | 否 |
| receiver_id | 发送方自己同步跨片 | 群成员每人一份分散 | 各端需按接收者汇总 | 否 |
| msg_id 哈希 | 拉会话消息跨片 | 跨片 | 跨片 | 否 |
| **conv_id** | 双方同片 | 整群同片 | 会话同片 | ✅ |

**会话 id 规范化**是前提：双人会话由 `min(uidA, uidB)` 与 `max(uidA, uidB)` 拼接（或哈希）得到，
保证 A 发起与 B 发起是同一个 `conv_id`；群聊用 `group_id` 映射；迁移/扩容时 `conv_id` 永不变。

## 3. 表结构与有序性

```sql
CREATE TABLE t_message_0 (
  conv_id        BIGINT NOT NULL,
  seq            BIGINT NOT NULL,            -- 会话内严格递增
  msg_id         BIGINT NOT NULL,            -- 对外全局唯一 ID（雪花号）
  sender_id      BIGINT NOT NULL,
  msg_type       TINYINT NOT NULL,
  payload        VARBINARY(4096) NOT NULL,   -- 加密/压缩后的内容
  client_msg_id  VARCHAR(64) NOT NULL,       -- 客户端幂等 ID
  created_at     DATETIME(3) NOT NULL,
  PRIMARY KEY (conv_id, seq),
  UNIQUE KEY uk_conv_client (conv_id, client_msg_id),
  KEY idx_conv_time (conv_id, created_at)
);
```

- 路由：`hash(conv_id) % 1024`（或 `conv_id % 1024`），同一会话的所有消息同分片。
- 主键 `(conv_id, seq)` 让同一会话内按 seq 范围扫描是主键顺序读；`uk_conv_client` 处理重试幂等。
- **seq 不能用时间戳替代**：多端并发、同毫秒多条、时钟回拨都会乱序；seq 必须是会话内单增整数。
- seq 生成：
  - 正常：`Redis INCR {conv:123}:seq`，hash tag 让同一会话 key 落同一槽；返回给客户端与消息一起写库；
  - Redis 不可用：降级到同分片 `t_conv_seq(conv_id PK, seq)` 行锁 `UPDATE ... SET seq = seq + 1` 后回读，或分片内序列表；保证不重不漏；
  - seq 允许有空洞（预取后失败），客户端按 seq 判重/补洞，不可假设连续无洞。
- 写入：先取 seq → 插入消息（冲突 `client_msg_id` 则返回已存在的那条）→ 更新发送者/成员会话摘要（异步）。

## 4. 会话列表与未读：另一张按 user_id 分片的表

```sql
CREATE TABLE t_user_conv_0 (
  user_id      BIGINT NOT NULL,
  conv_id      BIGINT NOT NULL,
  last_read_seq BIGINT NOT NULL DEFAULT 0,
  last_msg_seq  BIGINT NOT NULL DEFAULT 0,
  unread       INT NOT NULL DEFAULT 0,
  updated_at   DATETIME(3) NOT NULL,
  PRIMARY KEY (user_id, conv_id),
  KEY idx_user_time (user_id, updated_at)
);
```

- 分片键 `user_id`：打开 App 拉会话列表只查一个分片，本地按 `updated_at` 排序。
- 与消息表不同分片 → 冗余最终一致：发消息后通过 MQ 更新成员摘要；未读优先用 Redis 计数或差值 `last_msg_seq - last_read_seq`。
- 单用户会话数有上限（通常几百），单分片放得下；不要把它塞进消息分片按 conv 查（那要拉 N 个分片聚合）。

## 5. 大群：单会话热点

万人群所有消息落同一分片，写入串行 + 成员拉取都打同一片。分层治理：

1. **读写分离**：读走从库/缓存，分摊读放大；
2. **大群消息分桶**：仅对白名单大群启用 `(conv_id, bucket)` 分桶（`bucket` 由网关连接号/发送者 hash 取 0..7），写入分散到 8 个桶；按 seq 增量拉取时并发查 8 桶并按 seq 归并；桶数固定，代价是读放大 8 倍；
3. **读扩散（成员收件箱）**：对在线成员的活跃大群，将消息写进成员 inbox（按 user_id 分片），成员从 inbox 拉；离线成员登录时回源拉历史——推拉结合；
4. **独立集群/降级**：超大群（如万人直播互动）走独立消息通道或降级为「只读/抽样」，不占用主 IM 分片；
5. 总原则：大群是热实体，任何单分片承载能力有上限，必须靠分桶/复制/隔离把单点压力拆开，不能靠换分片键。

## 6. 冷热分层

- 热表按天/周分区，最近 7~30 天在 MySQL 热库；过期为归档表（对象存储 / ClickHouse / HBase），主键仍是 `(conv_id, seq)` 可直接定位。
- 客户端翻很久以前的历史走归档接口（延迟略高但可接受），不占在线写库 IO。
- 全链路加密与合规：消息内容密文存储，密钥与鉴权独立；运营/客服查看走审批与审计（可结合本项目脱敏与审计能力）。

## 7. 验收清单

- [ ] 双人会话 A/B 互发、群聊多人发送，抽样验证全部落同一 `conv_id` 分片
- [ ] seq 压测：单会话高并发发送无重复 seq、无回退；Redis 故障降级仍保序
- [ ] 同 `client_msg_id` 重发 N 次只落一条，返回同一 seq/msg_id
- [ ] 增量拉取（`seq > last_seq`）与历史翻页（`seq < min_seq`）无漏无重
- [ ] 大群分桶后读归并顺序与单分片一致；分桶开关可灰度回退
- [ ] 会话列表只查 1 个分片，消息热表按月归档演练通过
""",
    },
    # ── SaaS 多租户 ─────────────────────────────────────────────────────────
    {
        "section_slug": "saas",
        "title": "SaaS 多租户：tenant_id 必须落键，大租户用路由表隔离",
        "summary": "多租户系统的分片键默认 tenant_id，同租户数据同片换取本地事务；大租户不拆片而是路由到独立库/实例；重点防 SQL 漏租户条件。",
        "tags": "SaaS,多租户,tenant_id,大租户,路由表,隔离",
        "content": """# SaaS 多租户：tenant_id 必须落键，大租户用路由表隔离

## 1. 场景

- 规模假设：4000 家企业租户；95% 中小租户（< 50 人），Top 1% 大租户占 35% 的数据与流量。
- 合同约束：租户数据逻辑隔离，金融/医疗类大客户要求物理隔离与数据驻留。
- 所有查询天然带租户上下文（登录后 token 里的 `tenant_id`），这是多租户相对其他场景最大的优势。

## 2. 分片键：tenant_id

| 候选 | 租户内查询 | 租户内报表/JOIN | 隔离性 | 结论 |
|------|------------|------------------|--------|------|
| 自增业务 id | 广播 | 广播 | 差（易漏租户） | 否 |
| user_id | 租户级列表广播 | 跨片聚合 | 中 | 否，租户内用户间也要聚合 |
| **tenant_id** | 单分片 | 单分片本地 JOIN/事务 | 强 | ✅ 默认选择 |
| (tenant_id, user_id) 复合 | 单用户单分片 | 租户级跨片 | 强 | 仅在单租户内需再拆时用 |

- 分片数 64（2^6，4 库 × 16 表），默认 `shard = tenant_id % 64`；逻辑片一次定足，物理承载可扩。
- 不直接在 ShardingSphere 里硬写取模，而是**自定义算法 + 路由表**：默认取模，大租户覆盖为独立实例/独立 schema（见第 4 节）。
- 同租户的所有业务表用同一路由函数 → 同片，订单、客户、发票等可在本地事务/本地 JOIN 完成。

## 3. 表结构与主键陷阱

```sql
-- 每个分片表结构相同；主键必须带 tenant_id
CREATE TABLE t_invoice_0 (
  tenant_id   BIGINT NOT NULL,
  id          BIGINT NOT NULL,             -- 租户内唯一编号，由号段/雪花号生成
  amount      DECIMAL(14,2) NOT NULL,
  status      TINYINT NOT NULL,
  created_at  DATETIME(3) NOT NULL,
  PRIMARY KEY (tenant_id, id),
  KEY idx_tenant_time (tenant_id, created_at)
);
```

- **不要用全局 `AUTO_INCREMENT` 做主键**：分表后每张表独立自增会重复；InnoDB 也要求自增列是索引首列，
  `(tenant_id, id)` 复合主键里 `id` 无法自增。用号段/雪花号，或者租户内自增号（按 tenant 分号段）。
- 主键 `(tenant_id, id)` 保证的是「租户内唯一」；对外暴露的公开 ID 用雪花号或带租户前缀，避免被枚举与撞号。
- 所有二级索引以 `tenant_id` 打头（`(tenant_id, ...)`），否则查询会绕开分片前缀；同时天然服务租户内范围查询。
- 若某租户数据量需要再拆一层，才升级为 `(tenant_id, user_id)` 复合分片：第一层 hash(tenant_id) → 租户分片组，组内按 user_id 拆；**大多数 SaaS 不需要走到这一步**。

## 4. 大租户隔离：路由表而不是拆片键

大租户的请求如果都落一个分片，会打满该片（吵闹邻居），且备份/升级窗口受制于人。处理方式：

```text
t_tenant_route（全局配置表，缓存 + 版本号）
| tenant_id | tier | target          | shard |
|-----------|------|-----------------|-------|
| 10xxx     | S    | ds_big_01       | -     |  ← 独立实例/schema
| 20xxx     | A    | ds_0            | 5     |
| 30xxx     | B    | ds_1            | 37    |  ← 默认 hash(tenant_id) % 64
```

- 默认租户：`shard = tenant_id % 64`。
- S 级大租户（按数据量/流量/SLA 判定）：整租户映射到独立 schema 或独立实例，表结构一致，连接与池单独管理。
- 迁移是**租户级**的：单租户数据量可控，可停写窗口或双写迁移、校验后切路由表，影响面只限一个租户。
- 反对做法：把大租户拆成多个哈希片（tenant_id 加盐）——台账、计费、跨用户报表、事务全部要跨片汇总，
  违背「租户 = 局部性边界」；物理隔离还能顺便满足合规。
- 路由表更新要有版本号，服务本地缓存 + 推送失效；切换期间旧版本读到的租户数据仍在旧库，需双写或短暂只读。

## 5. 最危险的事：SQL 漏了 tenant_id

多租户系统最大的事故不是性能，是**越权**与**广播**：漏掉 `tenant_id` 条件，轻则扫全部分片，重则返回其他租户数据。
必须多层防线：

1. **DAO 层强制上下文**：`TenantContext` 从登录态取 tenant_id，查询构造器自动注入 `tenant_id = ?`；禁止直接拼裸 SQL。
2. **SQL 审计/网关**：解析 SQL，涉及租户表但 WHERE 没有 `tenant_id` 等值条件 → 拒绝执行并告警；
   解析不确定时按「不通过」处理（与项目 `sql_scope` 的 `unparsed` 策略一致：宁可拒绝，不猜）。
3. **数据库层兜底**：MySQL 行级权限/视图按租户过滤，或每租户独立 schema（大租户）。
4. **非 SQL 侧同样带租户**：缓存 key 前缀 `t:{tenant_id}:...`、对象存储路径 `/tenant/{id}/`、
   MQ 消息体与消费幂等键、定时任务循环租户——任何一处漏掉都可能串数据。
5. **测试**：跨租户访问用例（A 租户 token 查 B 租户主键返回 404 而非 403）必须进回归套件。

## 6. 全局表、报表与计费

- 字典表（国家、币种、税率）用**广播表**（每个分片一份全量）或应用本地缓存；不要每次跨片 JOIN。
- 租户内报表：单租户 = 单分片 + 本地聚合，快；跨租户平台运营报表（租户数、收入汇总）走离线数仓，不在 OLTP 跨 64 片。
- 计费/配额：按租户计量（QPS、存储、行数）归属到租户分片或独立计量库；限流按租户维度，防吵闹邻居。
- 审计日志：带 tenant_id，按租户分片或按时间分区，满足合规导出。

## 7. 验收清单

- [ ] 抽样所有业务表 SQL：租户上下文注入覆盖率 100%，无 tenant_id 的租户表查询被审计拦截
- [ ] 跨租户越权用例（读/改/删/导出/缓存）全部被拒
- [ ] 租户数据均衡：64 片行数 max/avg < 1.5；S 级租户统一在独立实例
- [ ] 大租户迁移演练：双写 → 校验 → 切路由 → 回滚全流程可执行
- [ ] 广播表清单明确，无「偷偷跨片 JOIN」
- [ ] 缓存 key、文件路径、MQ 消息均带 tenant_id，抽查无泄漏
""",
    },
    # ── 物联网与日志 ────────────────────────────────────────────────────────
    {
        "section_slug": "iot",
        "title": "IoT 设备遥测与日志：device_id 做分片、时间只做分区",
        "summary": "设备时序数据按 device_id 分片（ClickHouse/Doris 示例），时间只做分区与排序键；单设备查询毫秒级，不带设备键的聚合走预聚合表，日志场景另行讨论。",
        "tags": "IoT,时序,device_id,分区,ClickHouse,Doris,日志,预聚合",
        "content": """# IoT 设备遥测与日志：device_id 做分片、时间只做分区

## 1. 场景与访问模式

- 规模假设：1000 万台设备，每 10 秒上报一次 → 平均 100 万点/秒，日 864 亿条，约 1.5TB/天（压缩前）。
- 查询分布：
  - 单设备最近 24 小时曲线（95%）：按 `device_id + 时间范围`；
  - 单设备历史某一天（4%）；
  - 大屏/区域/型号聚合（<1%）：按时间 + 维度，读预聚合表；
  - 写入永远在追最新时间。

## 2. 关键结论：时间不能当分片键

| 若按时间做分片键 | 后果 |
|------------------|------|
| 写入 | 新数据全部落到最新分片 → 持续热分片，历史分片永久冷 |
| 单设备查 24h | 时间被 hash 后散落多个分片，要并发扫全部再合并 |
| 单设备查某天 | 同上，且分片数越多越慢 |
| 按时间清理 | 看似方便，但分区键本来就能做 TTL/DROP PARTITION |

正确分工：

- **分片键 = device_id**（实体维度，分布均匀，贯穿全部查询）；
- **分区键 = 时间**（按天/月 RANGE），负责裁剪、TTL 清理、冷热搬迁；
- **排序键/前缀索引 = (device_id, ts)**，负责单分片内的高效范围扫描。

若设备归属租户且存在大量「按租户看全部设备」的查询，可考虑 `(tenant_id, device_id)` 复合，
但设备查询是绝对主流时，用 device_id 单键 + 租户维度走预聚合表更简单。

## 3. ClickHouse 实现

```sql
-- 本地表：按天分区，按 (device_id, ts) 排序
CREATE TABLE telemetry_local ON CLUSTER ck (
  tenant_id UInt32,
  device_id UInt64,
  ts        DateTime,
  metric    String,
  value     Float64
) ENGINE = ReplicatedMergeTree
PARTITION BY toYYYYMMDD(ts)
ORDER BY (device_id, ts)
TTL ts + INTERVAL 30 DAY DELETE;

-- 分布式表：分片键 = cityHash64(device_id)
CREATE TABLE telemetry ON CLUSTER ck AS telemetry_local
ENGINE = Distributed('ck', 'db', 'telemetry_local', cityHash64(device_id));
```

- 写入走分布式表或直写本地表分片；**批量写**（每批 1 万~10 万行）避免产生大量小 part。
  上游 Kafka 的 partition key 也用 device_id，保证同设备数据有序到达。
- 查询：

```sql
-- ✅ 单分片 + 少量天分区 + 排序键范围扫描
SELECT ts, value FROM telemetry
WHERE device_id = 123456 AND ts >= now() - INTERVAL 1 DAY;

-- ❌ 不带 device_id：并发扫所有分片的所有相关分区（大屏绝不能这么查）
SELECT avg(value) FROM telemetry WHERE ts >= now() - INTERVAL 1 HOUR;
```

- 大屏/报表用**物化视图预聚合**（1 分钟/1 小时粒度按区域、型号、指标的聚合表），查询走预聚合表，
  不要直查原始明细表。
- 倾斜：单设备高频（摄像头/网关）只影响该设备自身行数；若少数设备贡献大部分数据量，
  监控 Top 实体数据量，必要时对高热设备类走独立表/独立分片键加盐，但会引入查询扇出，需谨慎评估。

## 4. Doris / StarRocks 实现

```sql
CREATE TABLE telemetry (
  tenant_id INT,
  device_id BIGINT,
  ts        DATETIME,
  metric    VARCHAR(32),
  value     DOUBLE
) DUPLICATE KEY(tenant_id, device_id, ts)
PARTITION BY RANGE(ts) ()
DISTRIBUTED BY HASH(device_id) BUCKETS 32
PROPERTIES (
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "DAY",
  "dynamic_partition.start" = "-30",
  "dynamic_partition.end" = "3",
  "dynamic_partition.prefix" = "p"
);
```

- 分桶键 `device_id`：高基数、查询等值条件、分布均匀；分桶数按单桶 1GB 左右估算。
- 分区键 `ts`：动态分区自动建删，查询带时间条件触发分区裁剪；
  只带 `device_id` 不带时间 → 裁剪不动（扫所有分区），接口层必须强制时间范围（如默认最近 24h，最大 31 天）。
- `DUPLICATE KEY(tenant_id, device_id, ts)` 是前缀索引，服务 `tenant_id + device_id + 时间` 的查询；
  如果把低基数的 `metric` 放最前会降低索引选择性。
- 单设备多指标查询（`metric IN (...)`）仍是单分片内排序键范围扫描；跨设备聚合走物化视图或定时 rollup 表。

## 5. 日志与事件数据：没有唯一实体键怎么办

日志的特征与遥测不同：查询是「时间窗口 + 服务/级别/关键字」，写入纯追加，没有必须绑定的单一实体。方案：

| 做法 | 适用 | 注意 |
|------|------|------|
| 时间分区 + 高频过滤列排序键 | 列存库（CH/Doris），按 service/level 过滤 | 大服务日志占比高时单节点压力大，可加盐 `cityHash64(service, host)` 打散 |
| 分片键 = service_id + 副本 | 服务数有限、查询总带 service | 大服务倾斜，需拆 service 子维度或独立表 |
| 全文检索 ES / Loki | 关键字、trace_id 检索 | 存储成本高，设置保留期与冷热分层 |
| 归档对象存储（Parquet） | 合规留存、低频查询 | 按天分区 + 按小时/服务分文件，查询走外部表 |

- 日志场景「不带分片键」是常态，不要硬套实体分片；要把**时间范围裁剪**与**高频列排序索引**做好，并设置 TTL。
- trace_id 固定长度可把 trace 入口表按 `hash(trace_id)` 分片（链路追踪详情），与业务主存储分开。

## 6. 冷热与保留策略

- 明细保留 30 天（TTL 或 DROP PARTITION），1 小时聚合保留 1 年，天级聚合长期保存；
- 冷数据可搬迁到对象存储（Parquet 分区目录 `dt=YYYY-MM-DD/`），需要时用外部表查询；
- 过期用 `DROP PARTITION` / TTL，绝不用 `DELETE WHERE ts < ...` 大事务删（会产生大量小文件和 IO 放大）。

## 7. 验收清单

- [ ] 写入吞吐压测达到目标点/秒，P99 写入延迟达标，无小 part 堆积告警
- [ ] 单设备 24h 查询：扫描分片数 = 1、扫描行数/耗时符合预期
- [ ] 所有设备查询接口强制时间范围，无时间条件被拒绝
- [ ] 不带 device_id 的查询被审计标记为广播，仅允许预聚合表/离线任务使用
- [ ] 分片数据量与行数 max/avg < 1.3；Top 设备数据量有监控
- [ ] 动态分区自动创建、TTL/归档演练通过
""",
    },
    # ── 物流与出行 ──────────────────────────────────────────────────────────
    {
        "section_slug": "logistics",
        "title": "物流与出行调度：城市做自然分片，订单号内嵌城市槽",
        "summary": "同城调度、计费、结算天然局部，城市（路由表映射）是首选分片键；运单号低位嵌城市槽支持按单号路由，大城市组内再分子片，用户跨城历史订单用异构表。",
        "tags": "物流,出行,调度,城市分片,city_id,路由表,运单号,geohash",
        "content": """# 物流与出行调度：城市做自然分片，订单号内嵌城市槽

## 1. 场景

- 规模假设：全国 300 城，日单 8000 万，骑手/司机 600 万。
- 业务特征：定价、运力调度、补贴、结算、合规都按城市独立运营；跨城订单占比 < 0.5%。
- 访问模式：

| 场景 | 条件 | 路由特征 |
|------|------|----------|
| 单号查单/客服 | `waybill_no = ?` | 单分片 |
| 城市调度/运营列表 | `city_id = ? AND status = ?` 时间范围 | 单城市组（受限扇出） |
| 骑手当前单/今日单 | `rider_id = ? AND status = ?` | 单城市组内检索 |
| 用户历史订单 | `user_id = ?` 时间倒序 | 跨城（用户会出差/旅行） |
| 财务日结 | `city_id + 日` 聚合 | 单城市组 |

## 2. 为什么是城市（city_id）而不是 geohash 或 rider_id

| 候选键 | 单号查 | 城市调度 | 用户历史单 | 同城事务 | 分布 | 结论 |
|--------|--------|----------|------------|----------|------|------|
| waybill_no 哈希 | 单分片 | 广播 | 广播 | 跨片 | 均匀 | 调度/结算不可接受 |
| user_id | 跨片 | 广播 | 单分片 | 跨片 | 均匀 | 否 |
| rider_id | 跨片 | 跨片 | 跨片 | 跨片 | 骑手流动、倾斜 | 否 |
| geohash 6 位网格 | 单分片 | 相邻格跨片 | 跨片 | 跨格跨片 | 商圈不均 | 粒度过细，否 |
| **city_id（路由表）** | 单城市组 | 单城市组 | 异构表 | ✅ 同城本地事务 | 靠映射表调平 | ✅ |

- 同城订单的派单 → 接单 → 改价 → 计费 → 补贴可在一个本地事务内完成；跨城订单单独走 T+1 对账通道，不纳入在线事务。
- city_id 不直接用 `% N`（300 城规模差异大），而用**路由映射表**：`city_id → (city_slot, shard_group)`；
  大小城市按历史单量组合进同一个逻辑片，一线城市独占分片组。

## 3. 运单号基因与两级路由

- 单号查单要能路由：运单号低位嵌入**城市槽**（10 bit = 1024 槽），槽到分片组的映射由路由表决定。
- 大城市（单城日单量超过单片容量）在组内再分子片，用运单号高一位段取模：

```text
waybill_no 63 位 = [高位雪花/序列][low10: city_slot]
city_slot = murmur3_32(city_id) & 1023
group     = city_route[city_slot]            # 路由表: 槽 -> 分片组
sub       = (waybill_no >> 10) % group.size  # 组内子片（小城市 size=1）
table     = group.tables[sub]
```

- 按 `waybill_no` 查询：直接算 slot → group → sub，**单表**定位。
- 按 `city_id` 查询：`city_id` → slot → group，若组内有多张子表需并发查 k 张（k 控制 ≤ 8）归并；
  这是大城市扩容的有限代价，换来单城可持续增长。
- 城市槽与 city_id 映射、组内子片数写入路由表，带版本号下发；槽位一旦分配不再改（改了老单号就路由不到）。

## 4. 表结构与索引

```sql
CREATE TABLE t_waybill_0 (
  waybill_no  BIGINT PRIMARY KEY,
  city_id     INT NOT NULL,
  user_id     BIGINT NOT NULL,
  rider_id    BIGINT NULL,
  status      TINYINT NOT NULL,
  amount      DECIMAL(10,2) NOT NULL,
  is_cross_city TINYINT NOT NULL DEFAULT 0,
  created_at  DATETIME(3) NOT NULL,
  KEY idx_city_status (city_id, status, created_at),
  KEY idx_rider (rider_id, status)
);
```

- 主键 `waybill_no`；`city_id` 冗余在行内供城市维度本地索引（路由仍由 waybill 槽决定）。
- 用户历史订单：另建 `t_user_waybill`，分片键 `user_id`，只存摘要（单号、城市、状态、金额、时间），
  由 binlog/MQ 异步写入（秒级延迟）；App「我的订单」读它，详情按单号回 `t_waybill`。
- 骑手当前单：可按 `rider_id` 建辅助表/ES，或城市组内 `idx_rider` 查询；实时派单池在内存/Redis GEO，不落库扫描。

## 5. 实时调度与热区

- 派单匹配需要「附近骑手」，用 **Redis GEO / 内存网格（geohash 索引）**做实时检索，结果与状态写回城市分片；
  geohash 只做内存索引，**不做存储分片键**（同商圈跨格会让一次派单跨片）。
- 爆单城市：用独立限流、独立实例/分片组；状态变更消息按 `city_id` 分区，消费端批量落库，削峰。
- 城市内子片扩容：新增 `sub` 子片后，按 `(waybill_no >> 10) % new_size` 双写迁移；路由表版本切换前校验。
- 跨城订单（异地取送/顺风车）：标记 `is_cross_city=1`，归属发起城市记账，对账离线处理，在线不跨片事务。

## 6. 迁移与扩容：城市规划是路由表演进

- **新增城市**：路由表加入 city_id → slot → group，无数据搬迁。
- **城市拆组**：从拥挤组挪一个城市到新组 → 单城市级迁移（该城数据量可控），双写 + 校验 + 切路由。
- **大城市扩子片**：只迁该城部分 sub（按运单号 hash 均匀），影响面限定在城市组内。
- **城市独立实例**：整城迁移到独立库，适合超大城市或合规要求。
- 所有路由表更新带版本号，服务端缓存并订阅变更；切换期间双写覆盖过渡窗口；旧版本路由保留只读回退路径。

## 7. 验收清单

- [ ] 单号查询、城市调度、骑手查单、用户历史单四类 SQL 路由目标分片数符合设计（调度/城市查询 ≤ 8 子片）
- [ ] 抽样校验 `waybill_no & 1023 == murmur3_32(city_id) & 1023`
- [ ] 同城交易全链路（派单→计费→结算）无跨片事务；跨城订单走独立通道
- [ ] 城市组数据量 max/avg < 1.5；大城市子片扩容演练通过且可回退
- [ ] 用户历史单同步延迟 P99 < 2s；调度实时查询不落库全扫
- [ ] 路由表版本下发覆盖率 100%，无实例使用过期映射
""",
    },
    # ── 反模式与迁移 ────────────────────────────────────────────────────────
    {
        "section_slug": "migration",
        "title": "分片键反模式、在线扩容与跨片迁移六步法",
        "summary": "汇总十个高频分片键反模式，对比四类扩容路线，给出双写→回填→校验→灰度切读→切写→下线的在线迁移流程与监控信号。",
        "tags": "分片键,反模式,扩容,数据迁移,双写,校验,灰度",
        "content": """# 分片键反模式、在线扩容与跨片迁移六步法

## 1. 十个高频反模式

| # | 反模式 | 后果 | 正确做法 |
|---|--------|------|----------|
| 1 | 自增 ID / 时间戳做分片键 | 写入集中最后一个分片，历史分片变冷 | 雪花号 + 基因/哈希；时间只做分区 |
| 2 | 低基数字段做分片键（status、type、省份） | 严重倾斜，部分分片空转 | 高基数主体键，或「前缀 + 高基数」复合 |
| 3 | 按当前数据量取模定分片数 | 半年后扩容全量 rehash | 取 2 的幂并预留 3~5 年；逻辑片与物理库解耦 |
| 4 | 分片键可被 UPDATE | 行跨片搬移、中间件报错、唯一键错乱 | 分片键不可变，由服务端生成 |
| 5 | 双主体场景只选一个分片键 | 另一个维度查询全广播 | 基因法 + 异构索引表 / 搜索服务 |
| 6 | 把分片键和分区键、排序键混为一谈 | 按时间分片全挤最新片；查询无法裁剪 | 分片键=实体、分区键=时间、排序键=查询前缀 |
| 7 | 依赖跨片 JOIN / COUNT(*) / 跨片 ORDER BY 分页 | 广播、内存爆、结果不稳定 | 冗余宽表、异构表、离线数仓、游标分页 |
| 8 | 全局唯一约束只建在分片内（手机号/邮箱） | 同一手机号在不同分片重复注册 | 唯一键以分片键为前缀；全局唯一走小表/Redis/独立路由 |
| 9 | 把热 key 当倾斜治（加盐、换分片键） | 同一实体仍串行，查询变广播 | 拆实体（子账户/分段库存）+ 缓存/队列 |
| 10 | 没有任何路由观测 | 不知道慢查询是广播还是单分片 | 路由日志 + 目标分片数指标 + SQL 审计 |

再加一条最常见的「隐形反模式」：**为了 V1 简单选了 user_id，上线后商家端/对账全在广播**——
选键前先把所有调用方的访问模式列全（第 3 节评审模板）。

## 2. 扩容路线对比

| 路线 | 做法 | 迁移量 | 复杂度 | 适用 |
|------|------|--------|--------|------|
| 分片翻倍 rehash（N→2N） | 分片数翻倍，约一半数据搬走 | ~50% | 中：需处理路由新旧映射 | 分片少、可短窗口维护 |
| 逻辑片固定 + 物理扩库 | 逻辑片 1024 不变，物理库 4→8 只是搬逻辑片 | 50% 但可按片分批 | 低-中：路由表 `shard→ds` | **推荐**，长期演进 |
| 一致性哈希 / 映射表 | 虚拟节点或显式映射 | ~1/N | 高：要维护映射与迁移工具 | 缓存、城市/租户映射 |
| 实体独立实例 | 大租户/大城市整实体迁移 | 单实体量 | 中：实体级切换 | 头部倾斜 |
| 重选分片键（reshard） | 新建表 + 双写 + 回灌 | 100% | 高 | 分片键选错了，别无选择 |

## 3. 在线迁移六步法（改路由，不丢不重）

前提：明确迁移**单位**（逻辑片 / 实体 / 单表分片键）与目标路由版本。

1. **路由版本化**：路由表带 `version`，服务本地缓存并订阅变更；新旧路由可并行解析。
2. **双写**：同一请求按顺序写旧片与新片，幂等键 = 主键；新片失败不阻断主流程，写入补偿队列（MQ/本地日志）重试。
   - 注意双写的保留期覆盖整个迁移窗口；更新/删除操作也要双写，且带版本/时间戳防乱序（旧写覆盖新写）。
3. **历史回填**：按主键游标分批（每批 1000~5000 行），限速并记录断点；用从库读 + 不锁表的大表分页
   （`WHERE pk > last_pk ORDER BY pk LIMIT N`），避免深分页与大事务造成主从延迟、undo 膨胀。
4. **校验**：行数比对 + 聚合 checksum（如 `COUNT(*), SUM(CRC32(CONCAT_WS('#', col1, col2...)))`）+ 抽样字段级比对；
   增量用 binlog/CDC 追平，直到延迟持续低于阈值。
5. **灰度切读**：按 user_id/租户/城市白名单 1% → 10% → 100% 切读新片；双读比对，有差异立即回滚读旧片；
   监控新旧返回差异率与新片延迟。
6. **切写与下线**：确认旧片无写入（连接数、binlog、写入指标归零）后停双写；旧表改为只读保留 ≥ 7 天再下线；
   旧路由映射在版本中保留，支持一键回切。

回滚原则：**任何一步都能退**。双写期间旧片完整可读；切读用配置开关；切写后回退需要保留反向双写或快照。

## 4. 迁移期必须盯的信号

| 信号 | 含义 | 告警 |
|------|------|------|
| 新旧行数差、checksum 差 | 漏迁/错迁 | 非 0 即查 |
| 双写失败队列长度 | 新片异常或路由错 | 持续增长告警 |
| 回填进度与延迟 | 回填是否跟得上 | 进度停滞/从库延迟 > 阈值 |
| 双读差异率 | 新片数据不对或代码不兼容 | > 0.01% 回滚 |
| 路由版本分布 | 有实例用旧版本 | 切换后残留告警 |
| 目标分片数分布 | 广播查询突增（代码漏带分片键） | 均值 > 预期即查 |
| 分片容量 max/avg | 倾斜是否恶化 | > 1.5 评审 |

## 5. 分片键评审模板（可直接抄进设计文档）

```text
1. 业务与规模假设：日增行数、行宽、3 年总量、读写比、峰值 QPS
2. 访问模式 Top10：调用方 / SQL 特征 / 占比 / 目标分片数要求
3. 候选分片键对比：分布均匀性、路由命中率、不可变性、局部性、演进
4. 选定键与路由算法：单键/复合/基因/映射表；分片数；分片号 → 物理库表映射
5. 表结构与索引：主键是否含分片键；唯一约束怎么保证全局唯一
6. 跨片事务与热点预案：哪些走本地事务、哪些补偿/异步、单 key 热点怎么拆
7. 扩容与迁移：逻辑片预留、路由版本、扩容时迁移单位与步骤
8. 监控指标：分片容量/行数方差、带键率、目标分片数、跨片事务占比、热点 TopN
9. 验收用例：路由验证、并发正确性、幂等、故障注入、倾斜压测
10. 历史数据与回退：老数据迁移方案、回滚路径、责任人
```

## 6. 结语

分片键没有「最优解」，只有「匹配访问模式且可演进」的取舍：
- 单主体选主体键；双主体用基因法 + 异构表；多租户/多城市用实体键 + 路由表；
- 有时间的场景一律「实体分片、时间分区」；
- 热点靠拆实体与缓存，不靠换分片键；
- 把「无分片键查询」当故障对待，把「路由目标分片数」当 SLI 监控。
""",
    },
]
