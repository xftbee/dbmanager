# 变更单 · SQL 工单执行链路加固

| 项 | 内容 |
|---|---|
| 变更编号 | CHG-2026-12-18-01 |
| 状态 | 部分实施（2026-12-21）：**4.1 执行闭环**、**4.2 回滚单**、**4.4 实例租约** 已落地（commit 见 git log），并补了多 worker 调度选主；**4.3 审核快照** 待实施 |
| 提出日期 | 2026-12-18 |
| 变更类型 | 数据库结构（只增列 / 只增表）+ 后端服务 + 前端页面 |
| 关联分析 | 2026-12-18 对标 Yearning v4（`3e5304e`）差距清单第 1–4 项 |
| 影响模块 | `services/workflow_service.py`、`services/remediation_service.py`、`services/sql_rule_service.py`、`services/binlog_service.py`、`db/database.py`、`core/config.py`、`api/v1/endpoints/workflow.py`、`schemas/workflow.py`、`frontend/src/views/workflow/*`、`frontend/src/api/workflow.ts` |
| 不在范围 | 多阶段多数据源（stage 串行）、内嵌 gh-ost、AI 预检、查询会话实时吊销、语句级断点续跑 |
| 需要停机窗口 | 否（新增列可空 / 新表，`init_db` 自动迁移） |

---

## 一、背景与问题

当前 SQL 工单链路（`sql_workflows` + `workflow_approvals` + `approval_service`）已具备多级审批、会签/或签、`approval_plan` 快照、环境×风险定级。但执行段和留痕段有 4 类缺口：

| # | 问题 | 现状证据 |
|---|---|---|
| P1 | 执行入口只看 `status == "APPROVED"` 就往下跑，并发/双击可双执行；执行中的工单没有任何执行记录，进程中断后状态永久停在 `EXECUTING` | `services/workflow_service.py` `execute_workflow()`：判状态 → 改 `EXECUTING` → `flush` → 调执行器；无原子状态跃迁、无 attempt 表 |
| P2 | 变更无法回退成流程：`binlog_service.generate_rollback_sql()` 与工单体系未打通，DDL 无回滚路径 | 回滚 SQL 只在 Binlog 解析页手工使用 |
| P3 | 审核结论不可复现：建单只落 `sql_type` + `risk_level` 两个字符串，规则命中 `hits`（规则编码/级别/动作/命中语句位置）被丢弃 | `services/workflow_service.py` `create_workflow()`：`analysis["hits"]` 未落库 |
| P4 | 同实例无执行互斥：两张已批准的工单可同时执行，DDL 相互锁表 | `execute_workflow()` 无实例级锁 |

> 附带发现：`services/remediation_service.py` 的 `SQL_ACTIONS` 分支在手工校验 `wf.status == "APPROVED"` 后**直接调用执行器**，不经过 `execute_workflow()`。本次必须一并收口，否则加固可被处置动作绕过。

## 二、变更目标

1. 任意时刻同一张工单、同一个实例都只有一条执行路径在跑；执行过程可追溯；进程中断后能被发现并**人工核对**，不自动重放。
2. 变更成功后，可基于留存的证据生成**回滚工单**，回滚同样走规则评估与多级审批。
3. 建单时把规则命中的完整依据快照进工单，规则后续修改不影响对历史工单的解释。
4. 审核结论与执行动作可解释、不补造：缺失就显示缺失。

---

## 三、状态机变更

`sql_workflows.status` 新增两个状态值（`String(20)` 无需 DDL）：

```
DRAFT ──提交──▶ PENDING ──全部通过──▶ APPROVED ──execute──▶ EXECUTING ──▶ SUCCESS
                  │                      │                      │
                  └─驳回──▶ REJECTED      │                      ├─超时无收尾─▶ RESULT_UNKNOWN ──人工核对──▶ SUCCESS / FAILED
                                         │                      └─异常──▶ FAILED
                                         └─（租约占用时回退，状态不变）   SUCCESS ──回滚单执行成功──▶ ROLLED_BACK
```

非法迁移一律 409 / 400，不静默改状态。`RESULT_UNKNOWN` 只有 `reconcile` 接口能离开。

---

## 四、详细设计

### 4.1 执行闭环：原子抢单 + 内容哈希 + 执行尝试（对应 P1）

**新增列（`sql_workflows`）**

```sql
ALTER TABLE sql_workflows ADD COLUMN sql_hash VARCHAR(64) NULL;  -- 建单时计算
```

`sql_hash = sha256(sql_content + "\x00" + str(instance_id) + "\x00" + database_name)`。覆盖「内容 + 目标实例 + 目标库」三要素，任意一项与审批时不一致即拒绝。

**新增表 `workflow_execution_attempts`**

| 列 | 类型 | 说明 |
|---|---|---|
| id | INT PK AI | |
| workflow_id | INT NOT NULL, INDEX | |
| attempt_no | INT NOT NULL | 第几次执行，`UNIQUE(workflow_id, attempt_no)` |
| executor_id | INT NOT NULL | 发起执行的人 |
| sql_hash | VARCHAR(64) NOT NULL | 本次执行的哈希，与工单 `sql_hash` 比对 |
| started_at | DATETIME NOT NULL | |
| finished_at | DATETIME NULL | |
| outcome | VARCHAR(20) NOT NULL | `running` / `succeeded` / `failed` / `result_unknown` |
| affected_rows | INT DEFAULT 0 | |
| error_message | TEXT NULL | |
| created_at | DATETIME | |

**执行时序（事务边界写死）**

1. 读工单，要求 `status == "APPROVED"`；不满足 → 400 带当前状态（已 `EXECUTING` 时返回 409）。
2. **CAS 抢单**：`UPDATE sql_workflows SET status='EXECUTING' WHERE id=:id AND status='APPROVED'`，`rowcount != 1` → 409「工单已被其他请求接管」。
3. 抢实例租约（见 4.4），失败 → 状态回退 `APPROVED`，返回 409 带占用工单号；**尚未执行任何 SQL**。
4. 校验 `sql_hash`：新列与工单内计算值不一致 → 直接 `FAILED`，`execution_result='内容哈希与审批时不一致，禁止执行'`，不重试，需新建工单。
5. 落 `attempt(outcome='running', attempt_no=1)` 并 **`commit()`**（在调用执行器之前提交，保证进程崩溃时 DB 里已有「这次执行开始了」的记录）。
6. 调用执行器（正常/异常走原有 `MySQLExecutor` 逻辑），同时后台心跳续租（4.4）。
7. 终态回写（独立事务）：`SUCCESS` / `FAILED`、`execution_result`、`executed_at`；attempt 置 `succeeded` / `failed` 并写 `affected_rows` / `error_message`；释放租约；写变更时间轴。

**中断与未知态**

- 后台扫描器（复用 `scheduler_service`，每 60s）：`attempt.outcome='running'` 且 `started_at < now - EXECUTION_STALE_SECONDS`（默认 900s）→ attempt 置 `result_unknown`，工单置 `RESULT_UNKNOWN`。**不自动重试、不重放 SQL**。
- 心跳由执行过程中的后台协程每 `LEASE_HEARTBEAT_SECONDS`（默认 60s）续租一次；心跳也停了才说明进程确实没了。
- 人工核对：`POST /workflows/{id}/reconcile`，body `{outcome: "succeeded" | "failed", note: "..."}`。仅当 `status == "RESULT_UNKNOWN"`；仅执行人或 admin；重复调用仅首次生效（幂等）；写审计日志与 `workflow_execution_attempts`。核对只改工单结论，不执行任何 SQL。

**接口**

| 方法 | 路径 | 变化 |
|---|---|---|
| POST | `/workflows/{id}/execute` | 返回 `{status, result, attempt}`；新增 409（已在执行 / 租约被占） |
| POST | `/workflows/{id}/reconcile` | 新增，仅 `RESULT_UNKNOWN` 可用 |
| GET | `/workflows/{id}` | 响应新增 `sql_hash`、`attempts[]`（最近 10 条）、`review_snapshot`、回滚摘要 |

**兼容**

- 老工单 `sql_hash` 为 NULL：一次性回填脚本只处理 `status IN ('PENDING','APPROVED')` 的未决单（内容不可改，当前值即审批值）；已终态老单不回填，不校验。
- 历史遗留 `EXECUTING` 且无 attempt 记录的工单：部署脚本统一置 `RESULT_UNKNOWN`，进人工核对。
- `remediation_service` 的 `SQL_ACTIONS` 分支改为调用统一执行入口（即本单的 `execute_workflow`），不再自行 `_exec_sql` 后改状态。

---

### 4.2 回滚单：反向 SQL 留证 + 回滚也走审批（对应 P2）

**新增列（`sql_workflows`）**

```sql
ALTER TABLE sql_workflows ADD COLUMN kind VARCHAR(20) NOT NULL DEFAULT 'change';  -- change | rollback
ALTER TABLE sql_workflows ADD COLUMN parent_id INT NULL;                          -- 回滚单指向原工单
ALTER TABLE sql_workflows ADD COLUMN rollback_workflow_id INT NULL;               -- 原单指向最近一张回滚单
```

**新增表 `workflow_rollback_plans`**

| 列 | 类型 | 说明 |
|---|---|---|
| id | INT PK AI | |
| workflow_id | INT NOT NULL, UNIQUE | 一张原单一份预案，重新生成时覆盖 |
| state | VARCHAR(20) NOT NULL | `available` / `unavailable` / `consumed` |
| reason | VARCHAR(255) NULL | `unavailable` 原因（binlog 未开 / 无权限 / 不支持的 DDL 等） |
| sql_content | TEXT NULL | 反向 SQL（原样保存，不可人工改） |
| sql_hash | VARCHAR(64) NULL | 反向 SQL 哈希 |
| evidence | TEXT NULL | JSON：DDL 存 before/after `SHOW CREATE TABLE`；DML 存 binlog 起止位点与事件数 |
| created_at | DATETIME | |
| consumed_by_workflow_id | INT NULL | 由哪张回滚单消费 |

**预案生成（执行成功时自动采集）**

- **DDL**（`ALTER/CREATE/DROP/RENAME/INDEX/CONSTRAINT`）：执行**前**取相关表 `SHOW CREATE TABLE`，执行成功后取 `SHOW CREATE TABLE` 对比；可逆时生成反向 DDL。
- **DML**（`INSERT/UPDATE/DELETE`）：执行**前**记 `SHOW MASTER STATUS`（binlog 位点），成功后通过 `binlog_service` 解析区间内本会话的事件，按 `generate_rollback_sql()` 生成反向 SQL。需要 binlog 开启且账号有 `REPLICATION SLAVE` 权限。
- 上述任一不可得（非 MySQL 系、binlog 未开、无权限、无法匹配事件）→ 写 `state='unavailable'` + `reason`，**不阻断主执行**，但工单上明确显示「无可回滚预案」。
- **回滚单自身不生成 rollback plan**（避免无限递归）；回滚失败按普通失败工单处理，需人工。

**回滚单**

- `POST /workflows/{id}/rollback`：要求原单 `status == "SUCCESS"` 且有 `available` 预案；原单已有在途回滚单（`PENDING/APPROVED/EXECUTING`）→ 409。
- 新单字段：`kind='rollback'`、`parent_id=原单.id`、`sql_content=plan.sql_content`、`instance_id/database_name` 同原单；照常 `evaluate_rules` 与 `build_approval_plan`（风险按反向 SQL 重新判定，环境取原单 `env`）；`sql_hash` 按 4.1 规则生成。
- 回滚单的审批/执行链路与普通工单完全一致（含 4.1 全部校验与 4.4 租约）；**不得直接执行**。
- 回滚单执行成功后：原单 `status='ROLLED_BACK'`，`rollback_workflow_id` 指向回滚单；plan 置 `consumed`。
- 接口：`GET /workflows/{id}` 增 `rollback_plan`（state / reason / sql_content / evidence 摘要）、`kind`、`parent_id`、`rollback_workflow_id`；新增 `POST /workflows/{id}/rollback`。

**规则命中处理（需评审确认，见第九节 A）**

回滚单照常评估并落 `review_snapshot`。若评估结果 `action == "block"`：

- 方案 B（推荐）：仅记录、不阻断提交，写 `rollback_override=true`，审批人可见「规则阻断了该回滚语句，本次按回滚特例提交」，风险级数按 `HIGH` 起算。
- 方案 A：同人工提交一致直接拒绝。风险是事故恢复时被规则卡死。

---

### 4.3 审核证据快照（对应 P3）

**新增列**

```sql
ALTER TABLE sql_workflows ADD COLUMN review_snapshot TEXT NULL;
```

**结构（`review_snapshot` 内的 JSON）**

```json
{
  "version": 1,
  "evaluated_at": "2026-12-18T22:00:00",
  "db_type": "mysql",
  "instance_id": 3,
  "ruleset_digest": "sha256:...",   // 按命中规则（code+severity+action+statement_type+scope）排序后哈希
  "action": "require_approval",
  "risk_level": "HIGH",
  "statement_count": 3,
  "fallback_used": false,
  "hit_total": 5,
  "hits_truncated": false,
  "hits": [
    {"rule_id": 12, "code": "NO_WHERE_UPDATE", "name": "...", "action": "block",
     "severity": "CRITICAL", "statement_index": 0, "matched_type": "UPDATE",
     "scope_type": "global", "description": "...", "suggestion": "..."}
  ]
}
```

- `hits` 最多存 `REVIEW_SNAPSHOT_MAX_HITS`（默认 200）条，超出置 `hits_truncated=true` 并保留 `hit_total`；不因截断改变 `risk_level` / `action`（那两值来自完整评估）。
- 字符串截断上限单字段 500 字符（name/description/suggestion），不存 SQL 原文（原文已在 `sql_content`）。
- **语句上限**：建单时 `statement_count > SQL_MAX_STATEMENTS`（默认 1000）→ 拒绝提交（400），并说明上限；避免超大脚本拖垮评估、撑爆快照。
- `ruleset_digest` 让评审可以回答「当时用的是哪套规则」，无需存整张规则表。

**接口与前端**

- `create_workflow` 落库；`GET /workflows/{id}` 返回 `review_snapshot`（无则 `null`）。
- `WorkflowDetail.vue` 新增「风险判定依据」区：风险级 / 动作 / 规则数 / 命中列表（规则编码、级别、命中第几条语句）、截断提示。
- 老工单 `review_snapshot` 为 NULL → 显示「无留痕（2026-12-18 前创建）」，**不补造**。

---

### 4.4 单实例执行租约（对应 P4）

**新增表 `instance_execution_leases`**

| 列 | 类型 | 说明 |
|---|---|---|
| instance_id | INT PK | 一实例一行 |
| lease_token | VARCHAR(64) NOT NULL | 本次持锁 UUID |
| workflow_id | INT NOT NULL | 持有者 |
| owner_user_id | INT NOT NULL | |
| acquired_at | DATETIME NOT NULL | |
| expires_at | DATETIME NOT NULL | |
| updated_at | DATETIME | |

**获取（原子，不依赖先查后改）**

```sql
INSERT IGNORE INTO instance_execution_leases
  (instance_id, lease_token, workflow_id, owner_user_id, acquired_at, expires_at)
VALUES (:iid, :tok, :wid, :uid, :now, :exp);

UPDATE instance_execution_leases
   SET lease_token=:tok, workflow_id=:wid, owner_user_id=:uid,
       acquired_at=:now, expires_at=:exp
 WHERE instance_id=:iid
   AND (expires_at <= :now OR workflow_id=:wid);
-- rowcount == 1 → 拿到；否则被占：回滚上面的 INSERT（若由本次插入则 DELETE WHERE lease_token=:tok）
```

- 竞争失败：409，报错文案带占用工单 `#id`、到期时间；**不做排队**（v1）。
- 作用范围：仅写工单执行（普通 / 回滚）串行，按**实例**粒度；只读查询、导出不受租约影响。
- 释放：执行终态事务里 `DELETE FROM instance_execution_leases WHERE instance_id=:iid AND lease_token=:tok`（只能释放自己的锁）；异常路径同样释放。
- 心跳：执行期间每 60s 把 `expires_at` 续到 `now + LEASE_TTL_SECONDS`（默认 1800s）。心跳协程随执行任务取消。
- **`RESULT_UNKNOWN` 时保留租约**，直到人工 `reconcile` 完成才释放（核对确认数据库侧确实没在执行）；TTL 仍为最终兜底。

**配置项（`core/config.py`）**

| 配置 | 默认 | 说明 |
|---|---|---|
| `EXECUTION_STALE_SECONDS` | 900 | running attempt 判定超时阈值 |
| `EXECUTION_LEASE_TTL_SECONDS` | 1800 | 租约 TTL |
| `EXECUTION_LEASE_HEARTBEAT_SECONDS` | 60 | 续租间隔 |
| `SQL_MAX_STATEMENTS` | 1000 | 单工单最大语句数 |
| `REVIEW_SNAPSHOT_MAX_HITS` | 200 | 快照命中上限 |

---

## 五、数据库变更清单（汇总）

| 对象 | 变更 | 是否可空/默认 | 老数据语义 |
|---|---|---|---|
| `sql_workflows.sql_hash` | 加列 | NULL | 已终态老单为 NULL = 不校验；未决单脚本回填 |
| `sql_workflows.review_snapshot` | 加列 | NULL | NULL = 无留痕，不补造 |
| `sql_workflows.kind` | 加列 | NOT NULL DEFAULT 'change' | 'change' |
| `sql_workflows.parent_id` | 加列 | NULL | 无 |
| `sql_workflows.rollback_workflow_id` | 加列 | NULL | 无 |
| `workflow_execution_attempts` | 新表 | — | — |
| `workflow_rollback_plans` | 新表 | — | — |
| `instance_execution_leases` | 新表 | — | — |

- 新列全部登记到 `db/database.py` 的 `_ADD_COLUMNS`，新表通过 `models/workflow.py`（或新 `models/workflow_execution.py`）注册进 `init_db()`；启动自动迁移，只增不删。
- 一次性回填脚本（部署时执行，幂等）：① `PENDING/APPROVED` 且 `sql_hash IS NULL` 的工单计算并写入；② `status='EXECUTING'` 且无 attempt 记录的置 `RESULT_UNKNOWN`。

## 六、兼容、回滚与发布

- **回滚代码**：新列可空、新表独立，回退代码后旧版本仍可运行；已写入的 `RESULT_UNKNOWN` / `ROLLED_BACK` 状态在旧前端会原样显示字符串，建议**前后端同批回退**。新表/新列保留，不需要删列。
- **发布顺序**：① 跑 `init_db` 迁移 → ② 跑回填脚本 → ③ 发布后端（含 60s 扫描器）→ ④ 发布前端。可单机灰发，无需停机。
- **回滚方案的边界**：v1 只对 MySQL 协议实例采集（与当前 `execute_workflow` 的 `MySQLExecutor` 范围一致）；其余实例仅记录 `unavailable`。

## 七、测试与验收

新增 `backend/tests/workflow_hardening_regression.py`（预计 45+ 项）+ 注册进 `run_all.py`。核心用例：

| 组 | 用例 |
|---|---|
| 执行闭环 | 并发两次 execute 仅一次成功；非 APPROVED 拒绝；hash 不一致拒绝且终态 FAILED；崩溃模拟（running attempt 超期）→ RESULT_UNKNOWN；reconcile 仅执行人/admin、仅未知态、幂等；老单 NULL 兼容 |
| 回滚单 | DDL 反向 SQL 生成；binlog 不可用 → unavailable 不阻断；回滚单必须走审批（不审批无法执行）；在途回滚单重复申请拒绝；回滚成功原单 ROLLED_BACK；回滚单无 rollback plan |
| 审核快照 | 命中落库字段完整；超过 200 条截断且 hit_total 保留；超过语句上限拒绝；ruleset_digest 随规则改动变化；老单 NULL 不补造 |
| 租约 | 同实例第二个执行 409；TTL 过期可抢占；只能释放自己的 token；RESULT_UNKNOWN 期间保留；心跳续期；执行结束释放 |

验收：新套件全过；既有 `workflow` 相关用例不回归；全量 31 套 0 失败；`vue-tsc -b`、`vite build` 通过；在测试环境实跑一单 DDL + 一单 DML 的「执行 → 回滚 → 再审批」全链路。

## 八、风险与对策

| 风险 | 对策 |
|---|---|
| 回滚 SQL 生成错误（binlog 区间错、缺 WHERE） | 反向 SQL 展示给审批人、照常过规则与多级审批；`evidence` 留位点与事件数；执行前落 `review_snapshot` |
| 租约被长期占用 | 心跳 + TTL 兜底；`RESULT_UNKNOWN` 有明确解除路径（reconcile） |
| 人工核对误判成功/失败 | 仅执行人 + admin；需填说明；审计留痕；不影响已执行事实，只改结论标签 |
| 大 SQL 拖慢评估 / 快照过大 | 语句上限 1000 + 快照 hits 截断 + 单字段截断 |
| 多语句部分成功无法逐句回滚 | 明确为已知边界：失败工单不自动回滚，由人决定是否申请回滚单 |

## 九、评审待决项

| # | 决策 | 选项 | 建议 |
|---|---|---|---|
| A | 回滚单被规则 `block` 时怎么办 | A1 直接拒绝；A2 仅记录 + 审批兜底（`rollback_override`） | **A2**：回滚是事故恢复路径，规则不应把恢复卡死 |
| B | 租约粒度 | B1 实例级；B2 库级 | **B1**：DDL 锁表影响整实例，实例级最简单且不会漏 |
| C | 谁可以 reconcile、未知态是否保留租约 | C1 执行人 + admin，保留租约；C2 仅 admin，TTL 自动释放 | **C1**：恢复时效重要，但数据库侧仍在跑时不能被并发 DDL 打断 |

## 十、实施顺序与工作量（估算）

| 批次 | 内容 | 估算 |
|---|---|---|
| ① | 4.3 审核快照（独立、不碰执行路径）+ 回归用例 | 1 人日 |
| ② | 4.1 执行闭环 + 4.4 租约（同属执行入口，一起改一起测） | 2.5 人日 |
| ③ | 4.2 回滚单（依赖 4.1 的哈希/执行入口与 4.4 租约） | 3 人日 |
| ④ | 前端三处展示（判定依据 / 尝试与未知态 / 回滚入口）+ 端到端验证 | 1.5 人日 |
| | **合计** | **约 8 人日** |

## 十一、评审签署

| 角色 | 意见 | 签字 | 日期 |
|---|---|---|---|
| 平台负责人 | | | |
| DBA | | | |
| 安全 / 审计 | | | |
| 结论 | □ 通过　□ 修改后通过　□ 退回 | | |
