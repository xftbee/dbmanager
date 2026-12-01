# 统一数据访问策略（2026-12-01）

列权限管字段、行过滤管归属、脱敏管呈现 —— 三件事此前是**三套互不知情的实现**。
本文记录把它们收进一个对象之后的边界与取舍。

---

## 一、为什么要收

在此之前回答「财务小王在订单库上到底能看到什么」，需要同时读三处并对齐口径：

| 问题 | 原来在哪回答 | 查几次库 |
|---|---|---|
| 有没有这个库的访问权 | `PermissionService.check_user_access` | 1 |
| 能碰哪些表、哪些列 | `get_effective_scope` | 1 |
| 同一张表里能碰哪些行 | `get_effective_row_filters` | 1 |
| 哪些列要打码 | `MaskingService.get_rules` + `apply_masking_to_result` | 1 |

四条 SQL 打同一条查询，四个判定各写各的。由此产生两个具体故障：

1. **口径分叉**：脱敏按列名全局匹配，`users.phone` 的规则会把 `orders.phone`
   一起改掉；而列级授权又可能压根没给 `phone` 这一列。同一次请求里，
   两套规则互相不知道对方存在。
2. **说不清**：没有一处能回答「这个人能看到什么」。要回答只能翻三张表加读代码，
   而且每个人的合并结果都可能不一样。

现在：`services/data_access_policy.py` 的 `DataAccessPolicy`，
`resolve()` **一次查库**得出只读快照，之后判定纯内存完成。

---

## 二、对象长什么样

```python
policy = await dap.resolve(db, instance_id, database,
                           user_id=u.id, role=u.role, username=u.username)

policy.can_read      # 能不能读
policy.can_write     # 能不能写
policy.scope         # None=库级；{}=一张表都不许；{"orders":["id"]}=列级
policy.row_filters_for(["orders"])   # {"orders": "tenant_id = 7"}
policy.mask(result, tables=...)      # 按策略打码，失败即抛错
policy.check(sql)                    # 返回实际要执行的 SQL（行过滤已注入）
policy.describe()                    # 一句话，写进审计日志
policy.summary()                     # 给前端/API 的结构化版本
```

`GET /api/v1/permissions/effective?instance_id=&database=&user_id=` 返回
`summary()`；默认查自己，查他人需要管理员。

---

## 三、三条不变量

### 1. 并集，不是交集

多条授权叠加时权限**变大**：范围取并集，行过滤之间是 `OR`。
把它们 `AND` 起来会让「多申请一次」反而少看数据 —— 用户会以为系统坏了。

```python
scope: {"orders": ["id"]} + {"orders": ["amount"]}  →  {"orders": ["amount","id"]}
row_filter: tenant_id=7  +  tenant_id=9  →  (tenant_id = 7) OR (tenant_id = 9)
```

特例：其中任意一条对某表**不限行**，该表就不过滤（否则就是交集语义）。

### 2. 脱敏在列判定之后

先证明这一列被授权，再决定要不要打码。顺序反了的话「脱敏」会掩盖越权：
查询成功、用户以为只是看不到明文，实际是平台默许了越权读取。

现在 `policy.check()` 先跑表/列判定，`policy.mask()` 只处理判定通过的列。
`SELECT hashed_password` 在未授权时返回 `SCOPE_DENIED`，不是「返回一串星号」。

### 3. 失败闭合

原实现：

```python
try:
    result = MaskingService.apply_masking_to_result(...)
except Exception:
    pass          # 脱敏失败不影响正常返回
```

`pass` 的含义是「脱敏出错就把明文给出去」，而调用方看到的是一次成功查询。
现在 `policy.mask()` 失败抛 `MaskingUnavailable` → 接口返回 500 并说明原因，
**不返回任何行**。

失败还会被主动核对出来，而不是等它静默发生：

```python
plan = masking_plan(rules, columns, ...)      # 哪几个列位该打码
masked = apply_plan(result, plan)             # 实际打码
missing = expected - applied
if missing: raise MaskingUnavailable(...)     # 该打的没打 → 整次失败
```

`apply_plan` 里有一处刻意的严格：**结果行比待脱敏列位短就报错**。
按列位写值时，短行会被静默跳过 —— 返回值是明文，而 `masked_columns`
里照样列着这一列，比不脱敏更危险。

---

## 四、脱敏改成表感知

`apply_masking_to_result` 新增 `tables` 参数（本次语句涉及的表）：

| 情形 | 行为 | 理由 |
|---|---|---|
| `tables={"users"}`，规则是 `users.phone` | 命中 | 正常 |
| `tables={"orders"}`，规则是 `users.phone` | 不命中 | 同名列不该被别的表的规则牵连 |
| `tables=None`（表未识别） | 命中 | 放宽到按列名匹配 = 过度脱敏，方向安全 |
| 规则本身没写表名（历史数据） | 一律命中 | 兼容旧数据 |

同名列被多条规则覆盖时取第一条（`setdefault`）：脱敏结果本身是安全的，
但反复覆盖会让「这列为什么变成这样」说不清。

角色白名单（`plaintext_roles`，默认 `admin`）不变：管理员看明文，
且不出现在 `masked_columns` 里。

---

## 五、接进了哪些链路

| 入口 | 改动 |
|---|---|
| `POST /query/execute` | 一次 resolve；`policy.check` 得改写后 SQL；`policy.mask` 得结果 |
| `POST /query/export` | 同策略同对象，导出与查询不可能分叉 |
| `POST /query/explain` | 原来只判「有没有这个库」，任何授权用户都能 EXPLAIN 任意表 |
| `GET /permissions/effective` | 新增，返回生效策略 |

`/query/explain` 一并收进来：执行计划里的表名、索引、行数估算本身就是信息，
而原来它连表级范围都不判。

审计日志的 `detail` 现在写入 `policy.describe()`：
事后追查「他当时到底能看到什么」不能靠**现在**的配置推 —— 权限是会变的。

---

## 六、顺带修掉的三个真实缺陷

1. **`permission_type='admin'` 写不了**
   界面上的「管理」是可选项，但 `check_user_write_access` 只认 `write`，
   选了「管理」的用户反而写不了。现统一为 `WRITE_TYPES = {"write","admin"}`。

2. **`except Exception: pass` 把脱敏失败变成明文外泄**
   见上「失败闭合」。

3. **环境门禁的局部导入把策略对象覆盖了**
   `execute_query` 里 `from core import access_policy as policy` 遮蔽了同名局部变量，
   症状是 `AttributeError: module 'core.access_policy' has no attribute 'mask'`，
   而返回给用户的是「查询执行失败，请检查 SQL 语法」。
   别名改为 `env_policy`，同时给兜底分支加了 `logger.exception` ——
   只回一句「请检查 SQL 语法」而不留日志，等于把故障现场抹掉。

---

## 七、验证

| 项 | 结果 |
|---|---|
| `access_control_regression.py` | **270/270**（新增 G 段 42 项） |
| `scope_http_smoke.py` | **39 项全绿**（新增阶段三 14 项） |
| 全量 24 套件 | 0 失败 0 跳过 |
| 前端 `vue-tsc -b --force` | 退出码 0 |

阶段三实测（`users(id,email)` + `users.email` 脱敏规则）：

| 检查 | 结果 |
|---|---|
| `SELECT id, email` | 200，email 为 `a***@…` |
| `SELECT id, username` | 403 `SCOPE_DENIED`（脱敏不掩盖越权） |
| 导出同语句 | CSV 无明文邮箱 |
| 管理员同语句 | 明文（角色白名单） |
| 普通用户查他人策略 | 403 |

---

## 八、仍然没有的

- **`WHERE` / `ORDER BY` 列已纳入列判定**（`IMPLICIT-COLUMN-2026-12-01.md`）：
  `WHERE secret LIKE 'a%'` 这条侧信道已堵。剩余盲区是子查询与存储过程里的动态 SQL。
- **多表 JOIN 直接拒绝**，不是逐表注入行过滤 —— 谓词归属在没有 schema 的情况下
  无法静态判定，宁严不松。
- **脱敏匹配按列名**，不看库名（历史行为）：同名不同库的列会一起被打码。
  这是过严方向，不会漏。
- **行过滤与列权限都只作用于 SQL 文本**：`EXPLAIN` 已收进策略判定，
  但存储过程内部的动态 SQL 看不到。
- **`permission_type='admin'` 只是"可写"**，不代表能管别人权限 —— 那是角色（`users.role`）。
