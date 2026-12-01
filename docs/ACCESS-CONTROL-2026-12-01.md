# 访问控制：环境分级 + 多级审批 + SSO + API Token

日期：2026-12-01
状态：已交付（回归 125 项全绿）

---

## 一、为什么做这件事

平台此前是「本地账号 + JWT + 单级审批」的形态，能对内用，但不能对外交付：

| 缺口 | 后果 |
|---|---|
| 无 SSO / LDAP | 企业接不进来，只能手工建号，人走了号还在 |
| 无 API Token | CI、脚本、监控系统无法调用，平台成了孤立工具 |
| 审批只有一级 | 生产上一次 DROP 和一个 admin 点一下就是等价操作 |
| 无环境标签 | 开发库和核心库在界面上长得一样，危险操作无法按环境分级 |
| 审计只覆盖查询类 | 权限、规则、SSO、Token、审批动作全部无痕 |

本轮一次性补齐这五项。

---

## 二、环境分级（`db_instances.env`）

四级：`dev` / `test` / `staging` / `prod`。

**关键设计：环境不是标签，是门槛。** 界面上写「生产」两个字没人知道选了它意味着什么，所以实例表单的下拉里每个选项都带后果说明（如「写操作必须走工单，最低 2 级审批」）。列表页的环境徽章用红/黄/青/灰四色，生产红是风险提示而不是分类色。

门禁规则（`core/access_policy.py`）：

| 环境 | 写操作 / DDL |
|---|---|
| `dev` / `test` | 直接执行 |
| `staging` | 强制走工单 |
| `prod` | 强制走工单 |

拦截点在 `query.py` 的写语句分支，与既有的 `_guard_write_permission`（角色/实例授权）串联，语义不重叠：前者判「这个环境允不允许直接写」，后者判「这个人对这条连接有没有写权限」。

---

## 三、多级审批

### 3.1 级数算法

**风险等级与环境叠加，取两者较大值**：

| 风险 | 基础级数 |
|---|---|
| LOW | 1 |
| MEDIUM | 2 |
| HIGH | 3 |
| CRITICAL | 3 |

叠加规则：目标实例为 `prod` 时最低 2 级、`staging` 时最低 2 级。

效果：生产上一个 DROP 要 3 个人签，开发库上的 ALTER 只要 1 个。既不搞一刀切，也不会出现「dev 上 DROP 只需一人」的漏洞。

### 3.2 会签模式

每级可配 `all`（会签，全员通过）或 `any`（或签，任一通过）。默认 `all` —— 高危变更的复核意义在于「有人独立看过」，或签容易退化成走过场。

### 3.3 计划快照（最重要的一条）

工单落库时把审批计划**整体快照**进 `sql_workflows.approval_plan`（JSON），同时记 `template_id`、`env`、`current_level`、`total_levels`。

理由：改模板不能影响在途工单。否则一个管理员调整模板，昨天提交的、已经签了两级的工单会突然变成「还差一级」或者直接通过 —— 后者是安全事故。

### 3.4 流转语义

- 顺序会签：第 N 级完成后才进 N+1 级
- 任一级 `reject` → 工单 `REJECTED`，后续级不再要求
- 同一个人重复签被拒，且提示要说清「你已在本级处理过」，而不是含糊的「无权限」
- **申请人独占名单**：不自动通过，标 `self_locked=True` 并保持 `PENDING`。自动通过等于把审批作废

### 3.5 数据表

- `approval_templates`：`env` × `risk_level` × `levels`(JSON) × `priority`
- `workflow_approvals`：逐级逐人记录，`(workflow_id, level, approver_id)` 唯一

---

## 四、SSO

`sso_providers` 可插拔，`type` 支持 `ldap` / `oidc`。

### 4.1 LDAP

`ldap3` 实现：服务账号 bind → 按 `user_filter` 搜人 → 用用户 DN + 密码再 bind 校验 → 取 `memberOf` 按 `group_role_map` 映射角色。

### 4.2 OIDC

授权码流程，`httpx` 换 token，校验 `id_token`：
- 签名（JWKS 取公钥，校验 `kid`）
- **`alg=none` 必须拒绝**（否则任何人都能伪造身份）
- `aud` / `iss` / `exp` / `nonce` 全校验

### 4.3 账号关联

按 `(auth_source, external_id)` 关联本地账号，`external_id` 取目录里的唯一标识（LDAP 用 DN，OIDC 用 `sub`）。未匹配时按 `auto_create_user` 决定是否建号；建号时用户名为空则沿用目录名，撞名加后缀 —— 否则第二个人永远登不进来。

**SSO 用户无本地密码**（`hashed_password = NULL`），登录走目录。

### 4.4 凭据存储

provider 的 `config`（含 bind 密码、client_secret）整体加密存 `Text`，API 回显时打码为 `******`。已实测确认库里不含明文。

---

## 五、API Token

- 只存 `sha256` 哈希 + 前缀（用于界面辨识），明文只在创建时返回一次
- scope：`read` / `write` / `admin` + 可选的 `instance_ids` 白名单
- 过期时间、吊销、`last_used_at` 回写（带节流）
- `get_current_user` 支持 `Bearer dbm_...` 分支，与 JWT 并存

**scope 挂在哪里**：挂在 SQLAlchemy session 的 `info` 上，不挂 `user` 对象。原因是 ORM 对象在 session 内共享，把本次请求的 token scope 挂到 user 上会污染同一 session 里其他代码对该用户的判断 —— 实测出过这个问题（回归 C6 项）。

---

## 六、审计补齐

新增覆盖：权限授予/回收、SQL 规则变更、脱敏规则变更、SSO 配置变更、Token 签发/吊销、审批动作（approve/reject，含级次与意见）、切换执行。

---

## 七、验证

回归 `tests/access_control_regression.py`，**125 项全绿**，分四段：

| 段 | 覆盖 |
|---|---|
| A | 环境分级：四级门禁矩阵、prod 写拦截、prod 读放行 |
| B | 多级审批：级数算法、会签/或签、驳回终止、重复签拒绝、计划快照隔离、`self_locked` 不自动通过 |
| C | Token：哈希存储、scope 判定、实例白名单、非 token 请求不受限 |
| D | SSO：LDAP mock bind、组映射角色、OIDC 签名校验、`alg=none` 拒绝、`aud` 不符拒绝、自动建号与重名后缀 |

端到端实测（非 mock）：
- prod 实例上 `UPDATE` → 被拦，返回 `ENV_REQUIRES_WORKFLOW`
- 提交工单 → `total_levels=2`，审批链快照正确
- 逐级签发 → L1 通过后 `current_level=2`；L2 通过后 `APPROVED`
- 只读 Token 调 `/users/me` 正常，写操作被 `TOKEN_READONLY` 拦

---

## 八、已知缺口

1. **OIDC 仅单测级验证**：本地无真实 IdP，签名校验用自签密钥对跑通，未对接真实 Azure AD / Keycloak
2. **表级/列级/行级权限已补齐**（同一轮后续）：`table_scope` 收到列、`row_filter` 服务端改写 SQL，
   判定统一收进 `DataAccessPolicy`。见 `COLUMN-PERMISSION-2026-12-01.md`、
   `IMPLICIT-COLUMN-2026-12-01.md`、`ROW-LEVEL-FILTER-2026-12-01.md`、`DATA-ACCESS-POLICY-2026-12-01.md`
3. **无 MFA**：SSO 用户的二次验证依赖 IdP，本地账号无
4. **审批人粒度粗**：按角色（admin）或用户 ID 列表，未接入组织架构
5. **无变更窗口**：可配禁变更时段，未做
