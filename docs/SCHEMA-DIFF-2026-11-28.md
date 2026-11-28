# 表结构对比 / 数据字典（2026-11-28）

补齐 DMS 类产品最核心的一块空白：跨实例、跨库的**结构差异对比**，以及一键**数据字典导出**。
两者共用同一个结构快照层，所以放在一起交付。

## 1. 交付内容

| 能力 | 入口 | 说明 |
| --- | --- | --- |
| 结构对比 | `更多 → 表结构对比` (`/schema-diff`) | 双实例 / 双库，按列 + 索引 + 表属性比对，输出对齐 DDL |
| 数据字典 | `更多 → 数据字典` (`/data-dictionary`) | 整库导出 HTML / CSV / Markdown，含表清单、字段明细、索引明细 |
| API | `/api/v1/schema/*` | capabilities / databases / snapshot / compare / dictionary |

后端 3 个新服务 + 1 组端点（5 条路由）：

```
services/schema_snapshot.py    结构快照（4 个数据库家族）
services/schema_diff.py        差异判定 + 对齐 DDL 生成
services/schema_dictionary.py  HTML / CSV / Markdown 渲染
api/v1/endpoints/schema_diff.py 端点与权限
```

前端 2 个页面 + 1 个 API 模块，并修掉 `tablespaceApi` 多解一层 `data` 的老 bug
（表空间分析页因此一直是空白）。

## 2. 三个设计选择，以及为什么不那么做

### 2.1 不用 `SHOW CREATE TABLE` 直接比字符串

看起来最省事，实际不可用：`int(11)` 与 `int`（MySQL 8.0.19 起不再输出显示宽度）、
`character varying(64)` 与 `varchar(64)`、`numeric(10,2)` 与 `decimal(10,2)` 会被
全判成"不同"，一个几百张表的库能刷出上千条假差异；索引顺序不稳定；跨方言完全不可比。

所以拆成结构化快照（表 → 列 → 索引）在结构上比对，`raw_ddl` 只作展示。

### 2.2 类型归一化只用于判定，不用于生成 DDL

`normalize_type()` 产出 `(family, args)` 语义标签，让 MySQL 的 `varchar(64)` 与
PG 的 `character varying(64)` 认成同一件事。生成 DDL 一律回落到 `data_type`（原库原文），
否则会往 MySQL 里写 `character varying`。

关键分歧点单独处理：**ClickHouse 的 `Int8` 是 8 位整数，PG 的 `int8` 是 64 位（bigint）**。
两者拼在同一张映射表里必然有一个是错的，所以 CH 走独立的 `_CH_TYPES`。

默认值归一同理：`CURRENT_TIMESTAMP` / `current_timestamp()` / `now()` 视为相同，
但 `0` 与 `'0'`、`'ACTIVE'` 与 `'active'` 必须判为不同 —— 前者类型不同，后者真的改了数据。

### 2.3 风险分级按"能否回滚"来定

把"新增一列"和"删一列"标成同一严重度，等于让操作员闭眼点执行。

- `danger`：删表、删列、窄化类型、删主键/唯一索引、`NULL → NOT NULL` 且无默认值
- `warning`：删普通索引、改默认值、改排序规则、补主键
- `info`：加列、加索引、改注释、改列顺序

## 3. 数据源与降级

| 家族 | 数据源 | 备注 |
| --- | --- | --- |
| MySQL / TiDB / OceanBase / StarRocks / Doris | `information_schema` + 列探测 | 兼容层缺列时自动收窄 SELECT |
| PostgreSQL / openGauss / Greenplum | `pg_class` / `pg_attribute` / `pg_index` | `attgenerated` 是 PG12+，分两路兜底 |
| Oracle / DM8 | `all_tables` / `all_tab_columns` / `all_indexes` | `IDENTITY_COLUMN` 是 12c+，用 `SELECT *` 探列 |
| ClickHouse | `system.tables` / `system.columns` / `system.data_skipping_indices` | 排序键与主键作为"隐式索引"参与对比 |
| MongoDB / Redis | —— | 明确标记为不支持（没有表/列/索引结构） |

**Doris 的第二条通路**：内存紧张时 `information_schema.TABLES` 与 `SHOW TABLE STATUS`
都会抛 `MEM_ALLOC_FAILED`（两者底层都走 SchemaScan），但 `SHOW TABLES` /
`SHOW FULL COLUMNS` / `SHOW INDEX` 仍然可用。采集器在 `information_schema` 失败时
自动回落到 SHOW 语句，并在告警里说明"引擎 / 字符集 / 排序规则 / 表注释无法获取，
本次对比不含这些维度" —— 拿不到的东西不编造。

## 4. 真机验证（阿里云 ECS `101.132.100.253`）

造了两套漂移库 `labdiff_src` / `labdiff_tgt`（3 表，故意改 4 处），
外加主从一致性、跨家族、字典导出。

### 4.1 漂移对比：7 项差异全部命中

```
[changed] logs   (1)  warning table_engine      InnoDB -> MyISAM
[changed] orders (1)  warning column_collation  utf8mb4_bin -> utf8mb4_general_ci
[changed] users  (5)
    danger  column_removed    users.legacy_flag       多出列（目标库独有）
    info    column_type       users.email   varchar(128) -> varchar(64)   （放宽方向）
    danger  column_nullable   users.email   NOT NULL -> NULL   （改回 NOT NULL 会失败）
    info    column_comment    users.email   邮箱 -> 空
    info    index_added       users.idx_nick_prefix  BTREE(nick(8))
```

`nick(8)` 的前缀长度被正确解析，说明 `SUB_PART` 没丢。

### 4.2 主从一致：零假阳性

MySQL 主库(3306) vs 从库(3307) 同库 `labdb`：`total_changes = 0`，1 张表判为 `same`。
这一步比"能找出差异"更重要 —— 假阳性会让这个功能没人敢用。

### 4.3 跨家族：MySQL 8.0 vs PostgreSQL 18

```
integer                        vs int                  → 不报
character varying(50)          vs varchar(50)          → 不报
timestamp without time zone    vs datetime             → 报 1 条 warning
lab_user_pkey (primary)        vs PRIMARY (primary)    → 按 primary 标志配对，不报
```

主键按 `primary` 标志而非名字配对，跨库时不会因为 `t_pkey` / `PRIMARY` / `PK_t`
把主键判成"一增一删"。

### 4.4 各家族采集器实测

| 库 | 版本 | 结果 |
| --- | --- | --- |
| MySQL | 8.0.42 主/从 | ✅ 3 表 / 列 / 索引 / 生成列 / 前缀索引 |
| PostgreSQL | 18 | ✅ `character varying(50)`、`lab_user_pkey` |
| Oracle | 19c | ✅ SYSTEM schema 131 表，`VARCHAR2(512)`、`SYS_C002346` |
| ClickHouse | 26.x | ✅ `UInt32` / `String`、`sorting_key` + `primary_key` |
| TiDB | 8.5.8 | ✅ METRICS_SCHEMA 637 表一次采完 |
| StarRocks | latest | ✅ `int(11)` / `varchar(64)`、engine=StarRocks |
| Doris | 4.1.3 | ✅ 走 SHOW 降级通路（`information_schema` 内存不足） |
| DM8 | 8 | ⚠️ SQL 契约在容器内用 disql 验证（见 §5.3），驱动不在本机 |

### 4.5 数据字典

真实库 `labdiff_src` 导出：

- HTML 9.2 KB，**零外部请求**（可离线打开、可打印成 PDF）
- CSV 1.8 KB，带 BOM（Excel 双击中文不乱码），16 列含"所属索引"
- Markdown 2.3 KB，可直接进仓库文档

索引展示已验证包含 `nick(8)`、`status, created_at`、`uk_email UNIQUE`。

## 5. 真机验证发现并修掉的 5 个缺陷

离线回归测不出来的那类，都在这。

### 5.1 `_mysql_available_columns` 永远返回空集

用 `r[0]` 取列名，但游标是 `DictCursor`，行是 dict → `KeyError` 被 except 吞掉 →
函数返回空集 → 调用方认为"探测失败"，把全部列塞进 SELECT。在列确实缺失的库
（Doris / StarRocks）上直接 `Unknown column`。改为兼容 dict 与 tuple。

**这个问题是回归测试抓出来的**（假 DictCursor 精确构造了缺列场景）。

### 5.2 Oracle 把 schema 当成了 service name

Oracle 的"库"有两个概念：连接串里的 service name（来自实例的 `database` 字段）和
数据字典里的 OWNER（来自调用参数）。早先两者混用，选 `SYSTEM` schema 时报
`DPY-6001 Service "SYSTEM" is not registered with the listener`。拆开。

### 5.3 查询阶段异常漏成 500

`collect_snapshot` 只把连接阶段异常包装成 `CollectorUnavailable`，查询阶段异常
（如 Doris 的 `MEM_ALLOC_FAILED`，带几 KB 的 C++ 堆栈）会直接漏到 FastAPI 变成
`Internal Server Error`。改为统一包装 + 截断到 300 字符。

### 5.4 同一列的多项差异重复生成 `MODIFY COLUMN`

MySQL 的 `MODIFY COLUMN` 自带完整列定义，一列改类型 + 可空 + 注释会生成三条完全
相同的语句。汇总 DDL 按文本去重，界面明细只渲染第一次出现、其余标"DDL 同上"。

### 5.5 `TableDiff` 的计数只在 `to_dict()` 里算

对象上访问 `td.change_count` 会 `AttributeError`（前端拿 JSON 所以没暴露）。
改成 `@property`，让对象与 JSON 字段名一致。

## 6. 已知缺口

1. **外键 / 约束不参与对比**。目前只比列和索引，`FOREIGN KEY`、`CHECK`、
   `PARTITION` 定义没有采集。
2. **Oracle / DM8 的 DDL 生成不完整**。改类型、改可空性、改默认值可以生成，
   但去默认值在 Oracle 上需要重建列（`MODIFY ... DEFAULT NULL` 不等于去掉默认值），
   这类只给注释提示。
3. **ClickHouse 的索引差异无法生成 DDL**。跳数索引与排序键必须随建表定义，
   差异项带 `manual_reason` 由人工处理。
4. **DM8 未跑通端到端**。`dmPython` 不在 PyPI，本机无驱动；SQL 契约（`all_tables` /
   `all_tab_columns` / `all_indexes` / `all_ind_columns` 的列名与 `rownum`）已在容器内
   用 disql 逐条验证，驱动层在上轮 metrics 验证中已跑通（18/19 指标）。
5. **列顺序调整不生成 DDL**。MySQL 可用 `AFTER` 子句逐列移动，但多列移动的
   正确顺序需要求解，目前只提示差异。
6. **对比不做行数校验**。`est_rows` 只作展示，不参与判定 —— InnoDB 的
   `TABLE_ROWS` 是估算值，拿它判"数据不一致"会产生大量误报。

## 7. 验证方式

```bash
cd backend && source venv/bin/activate
python tests/schema_diff_regression.py    # 125 项，不需要任何真库
python tests/run_all.py                   # 全量 19 套件
```

回归覆盖：类型归一化 21 项、默认值归一 9 项、差异判定与分级 21 项、
DDL 生成 18 项、跨家族 5 项、字典导出 19 项、解析辅助 5 项、
采集降级 13 项（假 aiomysql 精确构造缺列与查询失败）、DDL 可执行性 5 项。

## 8. 界面

```
docs/screenshots/schema-diff.png        结构对比（DDL 面板折叠后的首屏）
docs/screenshots/data-dictionary.png    数据字典扫描预览 + 三种格式下载
docs/screenshots/dictionary-html.png    导出的 HTML 字典实际渲染效果
```
