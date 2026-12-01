# 行级数据过滤

日期：2026-12-01
状态：已交付（回归 228 项全绿，其中新增 47 项；HTTP 冒烟 25 项）

---

## 一、问题

上一轮把粒度做到了表和列：能限制「只读 orders 表的 id、amount」。
但同一张表里**哪些行**仍然不受限 —— `orders` 里别的租户、别的区域、
别人的工单照样全看得见。列控管的是字段，行控管的是归属，两者缺一不可。

---

## 二、为什么是「改写」而不是「要求」

最省事的做法是提示用户「请自己带上 `tenant_id = 7`」。那不是控制，是建议：

```sql
SELECT * FROM orders WHERE 1 = 1 OR tenant_id = 2   -- 全表带走
SELECT * FROM orders WHERE tenant_id = 7 OR 1 = 1   -- 同上
```

平台还会以为自己防住了。所以这里做的是**服务端改写**：把授权里的谓词
强行拼到语句的 WHERE 上，用户写什么条件都在此基础上再叠加。

---

## 三、注入规则

`services/sql_scope.apply_row_filters()`，注入形态固定为：

```sql
-- 原语句无 WHERE
SELECT id FROM orders              →  SELECT id FROM orders WHERE (tenant_id = 7)

-- 原语句有 WHERE
SELECT id FROM orders WHERE a = 1  →  SELECT id FROM orders WHERE (a = 1) AND (tenant_id = 7)
```

**原条件必须整体加括号**，这是最容易写错的一处：

```sql
WHERE a = 1 OR b = 2 AND (tenant_id = 7)
-- 按优先级等价于 a = 1 OR (b = 2 AND 过滤) —— a = 1 的行全漏了
```

插入位置取顶层（括号深度 0）的 `GROUP BY / HAVING / ORDER BY / LIMIT /
WINDOW / FOR UPDATE / UNION / RETURNING / ;` 之前，用**保长度掩码**定位
（把注释和字符串字面量内容换成空格、引号保留），这样字符偏移与原文一一对应，
`sql[:pos]` 切出来不会错位。

---

## 四、拒绝面（无法安全注入的一律拒绝）

这些情况下「注不进去但不报错」是最坏的结果——过滤形同虚设且无人察觉，
所以宁可挡住：

| 语句形态 | 原因 |
|---|---|
| 多表 `FROM a JOIN b` | 谓词归属不明；不限定列的 `tenant_id` 还会撞 `Column is ambiguous` |
| `FROM (子查询)` 派生表 | 注在外层引用不到列 |
| 同一张表出现在子查询里 | 外层注入管不住内层，`SELECT (SELECT count(*) FROM orders) FROM orders` 会把全量聚合值带出来 |
| `INSERT` / `REPLACE` | WHERE 约束不了写入哪一行 |
| DDL / 管理命令 | 不受行过滤约束 |
| 多语句 `;` | 只改写了第一条 |
| `WHERE` 后面为空 | 无法安全拼接 |

---

## 五、授权模型

`user_instance_access.row_filter`（Text/JSON），与 `table_scope` 独立：

| 取值 | 含义 |
|---|---|
| `NULL` | 不限行（老数据全部这一档，语义与改造前一致） |
| `{"orders": "tenant_id = 7"}` | 仅 orders 表 |
| `{"*": "tenant_id = 7"}` | 所有被授权的表（租户隔离常用） |

**合并口径取并集**，与表/列授权一致：两条授权各有过滤条件时是 `OR`，
不是 `AND`（`AND` 会让权限越加越少）。同理，只要有一条授权对某表不限行，
该表就不该被过滤。

---

## 六、配置校验（防止手滑把语句拆坏）

`validate_filter_expr()` 拒：空串、`;`、`--`、`/* */`、`#`、括号不配平、
引号未闭合、非字符串、超 500 字符。

`parse_row_filter()` 与 `parse_scope()` 的**失败方向相反**：

- scope 存坏 → `{}`（表越少越安全）
- 行过滤存坏 → **抛错**，不能返回 `{}`（那等于「不过滤」，一个乱码字段就放开了行限制）

---

## 七、可观测性

结果里带 `row_filters` 与 `row_filter_note`，查询页顶部显示一条黄色提示条。
静默过滤的危险在于有人拿这份结果去做汇总，还以为自己拿到的是全量——
宁可多一行提示，不要一次错口径。

---

## 八、验证

### 回归（`access_control_regression.py` F 段，47 项）

| 分组 | 覆盖 |
|---|---|
| F1 注入 | 无/有 WHERE、OR 优先级、ORDER BY·LIMIT·GROUP BY、UPDATE 两种、DELETE+LIMIT、别名限定跟随、通配 `*`、掩码保长度、8 类拒绝 |
| F2 校验 | 合法条件、函数调用、10 类非法输入、`None`/`*`/小写归一化 |
| F3 落库 | 单条、未授权表、同表不限行覆盖、两条 OR 合并、库级范围+通配、坏 JSON 抛错、service 端到端 |

### HTTP 链路冒烟（`tests/scope_http_smoke.py` 阶段二，13 项）

授 `users(*)` + `users: id = 1`（表里共 5 行）：

| 语句 | 期望 |
|---|---|
| `SELECT id FROM users` | 1 行，且是 id=1 |
| `SELECT id FROM users WHERE 1=1` | 1 行 |
| `SELECT id FROM users WHERE id = 2` | 0 行 |
| `SELECT id FROM users WHERE 1=1 OR 1=1` | **1 行**（OR 优先级绕不过去） |
| `SELECT * FROM users` | 1 行（全列授权 + 行过滤并存） |
| `SELECT count(*) FROM users` | 1，不是 5 |
| 响应 `row_filters` | 存在且指向 users |
| 多表 / 派生表 / 标量子查询 / INSERT | 403 `ROW_FILTER_BLOCKED` |
| `POST /query/export` | CSV 只有 表头 + 1 行 |

---

## 九、已知缺口

1. **`EXPLAIN` 不受行过滤约束** —— 能看到执行计划（含行数估算），但拿不到行数据
2. **`WHERE` / `ORDER BY` 里的列已纳入列判定** —— 见 `IMPLICIT-COLUMN-2026-12-01.md`：
   `WHERE secret LIKE 'a%'` 这条侧信道已堵，条件/排序列与投影列同等校验
3. **多表 JOIN 直接拒绝而不是逐表注入** —— 已知取舍：限定写法依赖用户，注入不可靠
4. **不做下推优化** —— 用户条件与过滤谓词之间没有等价改写，大表上可能扫更多行
5. **脱敏与行过滤未联动** —— 两套规则各管一段，没有统一的「数据访问策略」对象
6. **审批界面还不支持在审批时修改行过滤** —— 接口已支持（`PermissionUpdate.row_filter`），界面只透传
