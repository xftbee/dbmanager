# 表级 / 列级数据权限

日期：2026-12-01
状态：已交付（回归 181 项全绿，其中新增 56 项）

---

## 一、问题

此前权限只到「实例 + 库 + read/write/admin」。授权 `db1` 的只读，
就等于 `db1` 下所有表所有列都能读 —— 包括 `users.phone`、`orders.card_no`。

这不是"粒度不够"，而是把风险决策推给了申请人：他要么不敢申请，
要么被迫多拿权限。DMS / Bytebase 的分水岭就在这一层。

---

## 二、授权模型

`user_instance_access.table_scope`（Text，存 JSON）：

| 取值 | 含义 |
|---|---|
| `NULL` | 库级授权 —— 全表全列（**老数据全部是这一档**，语义与改造前完全一致） |
| `{"*": "*"}` | 显式全表全列，等价于上一行 |
| `{"orders": "*"}` | 仅 `orders` 表，全列 |
| `{"orders": ["id","amount"]}` | 仅 `orders` 的这两列 |
| `{}` | 一张表都不许（比 `NULL` 严） |

选 Text 而不是 JSON 列：SQLite（测试库）与 MySQL 行为一致，不用分支。

**多条授权取并集**：一条只给 a 表、另一条只给 b 列，合起来就是两张表的并集；
只要存在一条库级授权，整体退化为不限。

---

## 三、判定链路

```
SQL → sql_scope.extract() → SqlRefs(tables, columns, has_star, unparsed)
                              ↓
                    permission_service.get_effective_scope()
                              ↓
                    sql_scope.check_scope(scope, refs)
```

拦截点两处，**必须一致**：

- `POST /query/execute`
- `POST /query/export`

导出如果不判，就会出现"查询被拦、导出能拿"的绕过通道 —— 那样列级授权等于没有。

---

## 四、核心设计：认不出来就拒绝

手写提取器而不是引 `sqlglot`，理由有两条：

1. 它是可选依赖，缺了平台起不来；而权限判定属于基线能力。
2. **更关键的是失败语义**。解析器遇到不认识的语法通常返回 `None`，
   调用方很容易写成「解析失败就放行」—— 那等于没有权限控制。

所以契约反过来：**不确定就 `unparsed=True`，受限用户一律拒绝**，
并在文案里说明"如需执行请申请库级权限"。

明确不处理、直接进 `unparsed` 的：

- CTE（`WITH`）、`UNION` / `INTERSECT` / `EXCEPT`
- 子查询别名再外层引用
- 三段式列名 `db.table.column`
- 存储过程调用、动态 SQL

### 其他判定口径

| 情形 | 结论 | 理由 |
|---|---|---|
| `SELECT *` 且该表限了列 | 拒绝 | 无法证明不涉及受限列。文案要求显式列出列名 |
| 多表联查且任一张表限了列 | 拒绝 | 列归属无法静态确定；请拆单表或申请库级 |
| DDL | 拒绝 | 表级授权只管数据，DDL 需要库级权限 |
| `SELECT 1` 等不碰表 | 放行 | 不涉及数据 |
| 注释 / 字符串里的 `from x` | 不当作表 | 先去注释与字面量再匹配，否则会凭空造表 |

`count(*)` 单独记 `star`；`count(id)` 抽出 `id` 而不把 `count` 当列 ——
否则 `SELECT count(*) FROM orders` 在列级授权下会被误拒，让人以为功能是坏的。

---

## 五、审批可以把范围收紧

`POST /permissions/{id}/approve` 接受可选 `table_scope`：

- 传了 → 用审批人的范围（典型场景：申请人要整库，只批两张表）
- 不传 → 沿用申请单

申请时提交的范围会先 `normalize_scope` 归一化，非法输入当场报错 ——
不能等审批通过再发现，那时申请人已经等了一轮。

---

## 六、坏数据的处理方向

`table_scope` 解析失败时返回 `{}`（拒绝一切表），而不是 `None`（全放行）。

一个乱码字段不应该等于超级权限。这条与「健康分缺数据不给 100 分」
是同一个原则：**不确定时，宁可给出更保守的结论**。

---

## 七、验证

### 回归（`access_control_regression.py` E 段，56 项）

| 分组 | 覆盖 |
|---|---|
| E1 引用提取 | 表/列/star/别名、JOIN、逗号连表、INSERT 两种形态、UPDATE SET、注释与字符串造表、CTE/UNION 判不可解析 |
| E2 范围判定 | 库级放行、空授权拒绝、列内放行、越权列、`SELECT *`、多表联查、DDL、CTE、拒绝文案点名 |
| E3 归一化 | 数组/对象/`*`/None、四类非法输入必须报错 |
| E4 落库与合并 | 单条、并集、库级覆盖、坏数据收紧、审批收紧、service 层端到端 |

### 端到端实测（用户只授 `lab_user(id, user_name)`）

| 语句 | 结果 |
|---|---|
| `SELECT id, user_name FROM lab_user` | 放行，返回 1 行 |
| `SELECT id, age FROM lab_user` | 拒 `SCOPE_DENIED`：没有列 age 的授权 |
| `SELECT * FROM lab_user` | 拒：`SELECT *` 无法证明不涉及受限列 |
| `SELECT id FROM labdb2.secret` | 拒：没有表 secret 的授权 |
| `export ... SELECT * FROM lab_user` | 拒 `SCOPE_DENIED`（与查询同一判定） |

### HTTP 链路冒烟（`tests/scope_http_smoke.py`）

上面 E 段与端到端都证明「判定逻辑对」，但仍证明不了「拦截接在真实路径上」。
本轮主线就是「有配置、没效果」，所以补一个真造用户、真登录、真打
`/query/execute` 与 `/query/export` 的冒烟脚本（授 `dbmanager.users(id, username)`，11 项）：

```
cd backend && source venv/bin/activate && python tests/scope_http_smoke.py
```

| 语句 | 期望 |
|---|---|
| `SELECT * FROM users` | 403（列级授权下 star 拒绝） |
| `SELECT id, username FROM users` | 200 |
| `SELECT id, hashed_password FROM users` | 403 |
| `SELECT * FROM db_instances` | 403（未授权表） |
| `SELECT count(*) FROM users` | 403（`count(*)` 也算 star） |
| `WITH t AS (...) SELECT * FROM t` | 403（CTE 不可静态判定） |
| `SELECT 1` | 200（不碰表） |
| `SELECT u.id FROM users u JOIN db_instances d` | 403（多表） |
| `UPDATE users SET username=username` | 403（read 不能写） |
| 拒绝响应体 | `detail.code == "SCOPE_DENIED"`，前端可展示原因 |
| `POST /query/export` + `SELECT *` | 403（导出与查询同口径） |

脚本自带建用户 / 授权 / 清理（含 `audit_logs` 外键），可重复执行；
不并入 `run_all.py`，因为它依赖「实例 1 = 本机 MySQL」这一具体环境。

---

## 八、已知缺口

1. **行级过滤已支持** —— 见 `ROW-LEVEL-FILTER-2026-12-01.md`
2. **别名解析不完整** —— 多表 JOIN 在列级授权下直接拒绝，而不是精确核对
3. **`WHERE` / `ORDER BY` 里的列已纳入判定** —— 见 `IMPLICIT-COLUMN-2026-12-01.md`：
   条件与排序能反推取值，与投影列同等校验；剩余盲区是子查询与动态 SQL
4. **无授权模板 / 批量继承** —— 每个用户每张表单独配
5. **前端审批弹窗暂不支持收紧范围** —— 接口已支持，界面只用"批准/拒绝"
