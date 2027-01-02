# 云 RDS 慢日志文本导入通道 —— issue #18

## 范围

- 新增慢日志导入通道（不逐家对接云厂商 OpenAPI）：
  - `POST /api/v1/aiops/slow-sql/import`：multipart 手工上传（`file` / `instance_id` / `format` / `limit`）；
  - `POST /api/v1/aiops/slow-sql/import-text`：接口拉取通道（JSON 提交文本，供外部采集器 POST）；
  - `POST /api/v1/aiops/slow-sql/import-dir`：目录拉取（读取 `SLOW_LOG_IMPORT_DIR` 之下目录的 `.log/.txt/.csv`）；
  - `GET /api/v1/aiops/slow-sql/imports`、`GET /api/v1/aiops/slow-sql/imports/{id}`：导入历史与详情。
- 解析器覆盖三种格式：`mysql_slow`（通用慢查询日志）、`aliyun_rds`（阿里云 RDS 慢日志明细导出）、
  `tencent_cdb`（腾讯云 CDB / TDSQL-C 导出，含其「原生格式」= MySQL slow log）。
- 解析结果复用 `SlowQueryAttributionService.build_attribution()` 出 digest 排名、表维度、
  建议与结论，不另建分析逻辑。
- 文件大小 / 行数上限、解析失败显式报错、字面量脱敏与审计留痕。

## 解析口径

### MySQL slow log（`mysql_slow`）

```
# Time: 2024-01-01T10:00:00.123456Z
# User@Host: app[app] @ 10.0.0.5 [10.0.0.5]  Id: 42
# Query_time: 1.234567  Lock_time: 0.000123 Rows_sent: 10  Rows_examined: 1000
SET timestamp=1704103200;
use shop;
SELECT * FROM orders WHERE id = 123 AND note = 'hello';
```

- 识别 `# Time:` / `# Query_time:` 头，`Query_time` 单位为秒（转毫秒）；
- `use db;` 影响后续条目的库名；`# administrator command:` 不是慢 SQL 直接跳过；
- SQL 可跨多行，以 `;` 结束或遇到下一条头信息收尾；
- 缺 `Query_time` 头 / 缺 SQL 计入坏行（`bad_lines` + `bad_samples` 行号与原因）。

### 阿里云 RDS / 腾讯云 CDB CSV（`aliyun_rds` / `tencent_cdb`）

带表头 CSV/TSV（自动识别 `,` / `\t` / `;` / `|`），列名中英文别名均可：
起始时间（`SQL开始时间` / `ExecutionStartTime` / `时间`…）、执行时长
（`执行时长(毫秒)` / `执行时长(秒)` / `QueryTime(ms)` / `耗时`…）、返回行数、扫描行数、
数据库、客户端 IP、用户名、SQL 语句（`SQL语句` / `SQLText` / `Query_SQL`…）。
耗时按表头单位换算（毫秒 / 秒 / 微秒；裸列名按毫秒）。腾讯云「原生格式」自动按 MySQL slow log 解析。

### 自动识别

`format=auto`：出现 `# Time:` / `# Query_time:` / `SET timestamp=` → `mysql_slow`；
否则按表头列名识别，含 `SQL开始时间` / `ExecutionStartTime` / `HostAddress` / `DBName` /
`Rows_Examined` 等阿里云特征列 → `aliyun_rds`，其余带 SQL+耗时表头 → `tencent_cdb`。

## 关键决策

- **归因复用**：`SlowQueryAttributionService.build_attribution()` 是唯一聚合入口（新增
  `digest` = 指纹 sha1 前 16 位）；导入聚合与实时采集的排序 / 建议 / 表维度 / 结论完全一致。
- **幂等与可识别**：`slow_log_imports` 表对 `(instance_id, content_sha256)` 建唯一键；
  重复导入返回历史 `result_json` 并标 `duplicate=true` / `duplicate_of`；并发重复导入由
  唯一键兜底，捕获 `IntegrityError` 后 `rollback()` 再查已存在记录（注意 rollback 后
  ORM 对象属性过期，标量需提前取出，否则 `MissingGreenlet`）。
- **脱敏**：`mask_sql_literals()` 把字符串（保留 `'?'` 占位）/ 数字 / 十六进制换为 `?`；
  结果 JSON、SQL 预览、指纹与审计 detail 全部使用脱敏文本，原始 SQL 与字面量不落库。
- **边界与失败闭合**：
  - 大小 > `SLOW_LOG_IMPORT_MAX_BYTES`（默认 5MB）→ 413 `FILE_TOO_LARGE`；
  - 行数 > `SLOW_LOG_IMPORT_MAX_LINES`（默认 50000）→ 413 `LINE_LIMIT_EXCEEDED`；
  - 表头缺 SQL/耗时列 → 400 `HEADER_INVALID`；无法识别内容 → 400 `FORMAT_NOT_RECOGNIZED`；
  - 全部坏行 / 无有效条目 → 400 `NO_VALID_ENTRIES`（带 `bad_lines` 与 `bad_samples`），
    失败不落 `slow_log_imports` 记录，只写 fail 审计；
  - 编码支持 UTF-8（含 BOM）与 GBK，其余 400 `ENCODING_UNSUPPORTED`。
- **目录拉取安全**：默认禁用（`SLOW_LOG_IMPORT_DIR` 为空返回 400
  `IMPORT_DIR_NOT_CONFIGURED`）；目录 `resolve()` 后必须位于配置根目录之下（防 `../` 与
  符号链接逃逸，否则 400 `PATH_OUTSIDE_ALLOWED_DIR`）；仅处理 `.log/.txt/.csv`；
  单次文件数上限 `SLOW_LOG_IMPORT_DIR_MAX_FILES`（默认 20，超出列入 `skipped_files`）。
- **审计**：`action_type=slow_log_import`，成功写（含导入 id / 格式 / 条数 / 坏行数 /
  Top digest / sha256 前 16 位），失败写（code + 原因），重复导入单独注明；detail 不含原始 SQL。
- **权限**：与 `/aiops/slow-sql` 同口径：登录后管理员可访问全部实例，普通用户需
  `UserInstanceAccess` 授权（IDOR 校验）。

## 配置

| 配置 | 默认 | 说明 |
|---|---|---|
| `SLOW_LOG_IMPORT_MAX_BYTES` | `5242880` | 单文件字节上限（5MB） |
| `SLOW_LOG_IMPORT_MAX_LINES` | `50000` | 单文件行数上限 |
| `SLOW_LOG_IMPORT_DIR` | `""` | 目录导入根目录，留空禁用 |
| `SLOW_LOG_IMPORT_DIR_MAX_FILES` | `20` | 单次目录导入最多处理文件数 |

## 回归

`backend/tests/slow_log_import_regression.py`（96 项）：三格式解析与自动识别、坏行统计、
脱敏掩码、归因复用（digest 排序/聚合/表维度/结论）、multipart 上传、接口拉取、目录拉取、
重复导入幂等（含并发）、超大小/行数上限、格式错误显式报错、路径穿越、权限与审计。
已注册 `tests/run_all.py`（套件名 `slow_log_import`）。
