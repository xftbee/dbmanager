# 条件与排序里的列也纳入判定（2026-12-01）

> 列权限原本只判「结果集里出现哪些列」。这一轮把 `WHERE` / `ORDER BY` /
> `GROUP BY` / `HAVING` / `JOIN ON` / `SET` 右值也收进来 —— 这些列不返回，
> 但**能反推取值**。

---

## 一、为什么这条必须补

只判投影列，等于「结果集里看不到明文，但你说什么它都答」：

```sql
-- 逐位试手机号：返回 1 行 / 0 行就是一位答案
SELECT id FROM users WHERE phone LIKE '1381234%'

-- 把敏感列按大小排出来，再配合 LIMIT 逐段逼近
SELECT id FROM users ORDER BY salary DESC LIMIT 5

-- 用分组数泄露出「这一列有几种取值」
SELECT id FROM users GROUP BY department

-- UPDATE 的右值同样在读：mail 改成 phone，等于把 phone 抄进自己看得见的列
UPDATE users SET mail = phone WHERE id = 1

-- DELETE 的 WHERE 拿「影响行数」当探针
DELETE FROM users WHERE phone LIKE '138%'
```

所以判定口径从「**读了并返回**」改成「**读了**」。

---

## 二、哪些子句纳入

| 子句 | 纳入 | 说明 |
|---|---|---|
| `WHERE` | 是 | 最直接的侧信道 |
| `HAVING` | 是 | 过滤聚合结果，能反推 |
| `ORDER BY` | 是 | 排序泄露相对大小 |
| `GROUP BY` | 是 | 分组数泄露基数 |
| `JOIN ON` | 是 | 多表联查已被拒（列归属不可静态判定），保留以备将来 |
| `UPDATE ... SET` 右值 | 是 | `SET a = b` 读了 `b` |
| `INSERT` 列清单 | 是 | 原本就在（写入目标） |
| 函数名（后面紧跟 `(`） | 否 | `count(*)` 的 `count` 不是列 |
| 字符串字面量 / 注释 | 否 | 保长度掩码已抹平，位置仍与原文一一对应 |
| `INTERVAL 7 DAY` 的单位 | 否 | 时间字面量。不专门处理的话 `DAY` 会被当成未授权列，把 `WHERE t > NOW() - INTERVAL 7 DAY` 误拒 |
| SQL 关键字（`NULL` / `BETWEEN` / `REGEXP` …） | 否 | 否则 `WHERE flag IS NOT NULL` 直接误拒 |

---

## 三、别名：ORDER BY 认、WHERE 不认

MySQL / PostgreSQL 允许 `ORDER BY` / `GROUP BY` / `HAVING` 引用 SELECT 别名，
但**不允许** `WHERE` 引用（会被解析成真实列）。判定跟着这个规则走：

| 子句 | 引用别名 | 判定 |
|---|---|---|
| `ORDER BY` / `GROUP BY` / `HAVING` | 合法 | 别名不算读列（背后的列已在投影里判过） |
| `WHERE` / `ON` | 不合法（按真实列解析） | 一律按真实列算 |

```sql
-- 放行：ORDER BY 用的是别名 m，真正读的 email 已授权
SELECT email AS m FROM users ORDER BY m

-- 拒绝：WHERE 里的 m 会被解析成真实列（除非真有 m 列），
-- 否则 `SELECT 1 AS phone ... WHERE phone = 'x'` 就成了绕过口
SELECT email AS m FROM users WHERE m LIKE 'a%'
```

裸别名（`SELECT upper(name) n`）以前会被当成列 `n` 去判定，这轮一并修掉：
别名记进 `refs.aliases`，同一列表项内不再计入 `columns`。

---

## 四、判定与提示

判定仍只在「授权限到列」时生效（`{"t": "*"}` 与库级授权不判），
取 `columns ∪ filter_columns` 与授权列求差。报错要把「哪一处越权」说清：

```
没有列 phone 的授权（users 仅授权 email、id）；
phone 在 WHERE，条件/排序里的列不进入结果集，但能反推取值，与投影列同等校验
```

投影与条件同时越权时并列点名（`phone、secret`）—— 只说一个，
用户改完 SELECT 列表依然跑不通。

---

## 五、代价（有意的误拒）

1. **「只想按某列筛选、不想看该列」申请不下来** —— 筛选本身就要读这一列，
   想筛就得先申请。这是口径变化，不是 bug。
2. **`SELECT count(*)` 在列级授权下仍被拒**（记 `has_star`），历史行为不变。
3. **不支持 `WHERE` 里的子查询归属** —— 子查询必然引入第二张表，
   在列级授权下已被「多表」拦下，不新增通路。

---

## 六、验证

| 项 | 结果 |
|---|---|
| 回归 E5（隐式读列，24 项） | 全绿 |
| HTTP 冒烟阶段一（新增 WHERE / ORDER BY / GROUP BY / 别名 4 例 + 原因断言） | 全绿 |
| 全量套件 | 0 失败 |

冒烟实测（授 `users(id, username)`）：

| 语句 | 结果 |
|---|---|
| `WHERE phone LIKE '138%'` | 403 `SCOPE_DENIED`，原因含 `phone` 与 `WHERE` |
| `ORDER BY phone` | 403 |
| `GROUP BY phone` | 403 |
| `WHERE id = 1` | 200 |
| `SELECT username AS u ... ORDER BY u` | 200（别名不误拒） |
| `POST /query/export` 同语句 | 403（导出与查询同口径） |

---

## 七、仍然没有的

- **子查询 / CTE / UNION 里的列归属** —— 归约到「多表或不可解析即拒」，不精确判定。
- **存储过程与动态 SQL** —— 平台看不到过程内部的语句。
- **列名恰好叫 `binary` / `mod` / `div` / `collate` / `escape` 时不判** ——
  这几个词在条件语句里通常是运算符，为保住 `WHERE a MOD 2 = 0` 不被误拒，
  把它们当关键字跳过了。属于**误放**方向，罕见但确实存在。
- **不做下推等价改写** —— 用户条件与行过滤谓词之间没有优化，大表上可能扫更多行。
