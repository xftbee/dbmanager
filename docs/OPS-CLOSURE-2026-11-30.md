# 功能闭环（2026-11-30）

承接 11-29 的缺口盘点，本轮把「已经写好的东西接上线」，并按顺序做了 4 项。
其中第 1 项因实验机整机不可达只完成注册，验证部分待环境恢复。

> **现状（2026-12-01）**：`101.132.100.253` 已恢复可达，452-456 五条实例（Doris /
> StarRocks / MGR×3）在 `db_instances` 中正常，本文记录的「整机不可达」阻塞已解除。

---

## 一、三套集群注册为实例（注册完成）

`db_instances` 原本只有 7 条（本机 + 阿里云主从 + PG），Doris / StarRocks / MGR
三节点的采集器全部写完却没有任何实例可采。已通过实例 API 注册：

| id | 名称 | db_type | 地址 |
|---|---|---|---|
| 452 | 实验-Doris-1FE2BE | doris | 101.132.100.253:9030 |
| 453 | 实验-StarRocks-1FE2BE | starrocks | 101.132.100.253:19030 |
| 454 | 实验-MGR-mgr1 | mysql | 101.132.100.253:3308 |
| 455 | 实验-MGR-mgr2 | mysql | 101.132.100.253:3309 |
| 456 | 实验-MGR-mgr3 | mysql | 101.132.100.253:3310 |

**阻塞**：`101.132.100.253` 整机不可达 —— ping 100% 丢包，22 / 3308-3310 / 9030 / 19030
全部拒绝连接，同一时刻 `github.com:22` 与公网 HTTPS 均正常，可排除本机网络限制。
因此 `POST /instances/{id}/test` 全部返回 `2003 Can't connect`，采集、大盘、
健康分、巡检报告的验证都做不了。环境恢复后需补：

```bash
# 1. 连通性
for p in 9030 19030 3308 3309 3310; do nc -z -G 3 101.132.100.253 $p; done
# 2. 采集一次，看四项数值是否与 SHOW PROC / replication_group_members 对得上
curl -s -XPOST localhost:8000/api/v1/metrics/collect -H "Authorization: Bearer $T"
# 3. 健康分（重点看 MGR 三节点的「复制」维度是否已从「未覆盖」变成具体文案）
curl -s localhost:8000/api/v1/instances/454/health -H "Authorization: Bearer $T"
```

拓扑树暂未建立：`instance_topology` 需要指定父节点，MGR 可按
`mgr2/mgr3 --cluster_member_of--> mgr1` 挂；Doris / StarRocks 只有 FE 一个 SQL 入口，
BE 不是可连接实例，树结构无从谈起（这台机器是否算一个「集群」目前用 `group_name`
表达，`group_name='实验集群'` / `'实验MGR'`）。

---

## 二、变更时间轴前端页（`/changes`）

后端 `GET/POST /changes` 早就完整，前端一个页面都没有 —— RCA 的事实源做了却没人能看，
等于没做。

新增 `frontend/src/api/changes.ts` + `frontend/src/views/ops/ChangeTimelineView.vue`，
路由 `/changes`，菜单挂在「SQL 工单」旁边（工单执行会写进时间轴，放一起符合心智）。

设计上几个刻意的取舍：

| 取舍 | 原因 |
|---|---|
| 默认 24 小时、档位固定 6h/24h/72h/7d | 后端 `hours` 是**滑动窗口**不是自然日，界面上直说「近 N 小时」，避免把「今天」理解成 0 点起算 |
| 「加载更多」而不是传统分页 | 时间轴是有序流，翻页会打断连续性；同时显示总数，不至于让人以为只有一页 |
| 顶部「最近一次变更」提示条 | 值班人第一反应是「刚才是不是有人动过」，这句话应当在第一屏 |
| 人工登记只开放 manual/config/scale/replication | 工单、处置、备份都有自动埋点，放开会造成同一次操作出现两条、operator 与 detail 还不一致 |
| 明细 JSON 折叠成 key-value | 直接 `JSON.stringify` 一大坨在时间轴上不可读 |
| 空态分两种文案 | 「这段没有变更」要引导去登记平台外动作；「筛选太窄」要引导放宽条件，两者动作不同 |

`occurred_at` 允许手工填历史时间 —— 变更常常发生在被发现之前，补录时不填真实时间
会把因果顺序排反，这一点写进了弹窗提示。

**未能截图验证**：本机截图脚本因敏感审批超时被中断，没有绕过。`vue-tsc -b` 与
`npm run build` 均通过（模板编译错误会让 build 失败），接口用真实 token 验过
list / sources / create 三条。首次打开 `/changes` 建议人工确认一次布局。

---

## 三、敏感数据发现 ↔ 脱敏规则联动

`services/sensitive_data_discovery.py:277` 的 `has_rule=False  # TODO` 长期被当成
「没做」，实际情况严重得多：

```python
# services/masking_service.py（修复前）
MaskingRule.database == database,     # 模型上的列叫 database_name
```

**模型上没有 `database` 这个属性**，所以 `get_rule_by_column` 每次调用都抛
`AttributeError`；调用方在 `try` 里捕获后统一变成 `500 扫描失败`。而扫描本身
（最慢的一步）已经跑完才炸 —— 用户看到的是「扫描失败」，实际是规则比对那几行
从未成功执行过。`/sensitive-data/generate-rules` 同样受影响。

修复分两件事，不合并成一个函数：

1. **`get_rule_by_column`** 改成 `database_name`，语义仍是「同一条规则是否已存在」
   （生成规则去重）。顺手把 `scalar_one_or_none()` 换成 `first()` —— 表上没有唯一
   约束，历史重复行会让「已存在」变成 `MultipleResultsFound` 异常。
2. **新增 `mark_existing_rules`** 负责「这一列是否已被脱敏覆盖」，口径与运行时
   `get_rules` + `apply_masking_to_result` 严格对齐：
   - 全局规则（`instance_id IS NULL`）算覆盖；
   - **不看库名** —— 运行时只按「表名 + 列名」匹配，数据库名不参与。若这里按库
     过滤，会出现「报告说没规则、查询却已脱敏」的自相矛盾；
   - 只认 `enabled=1`，表名/列名大小写不敏感（运行时用 `lower()` 比较）；
   - 一次查库、内存匹配：一库几十上百个敏感列，逐列发 SQL 会明显拖慢扫描。

新增 `tests/masking_regression.py`（14 项），并把「查询侧会脱敏」与「报告侧标
has_rule」放进同一条用例里对齐 —— 两边各写各的判定，迟早会漂。

---

## 四、健康分的 MGR 复制维度

`_score_replication` 原来只认 `dbm_replication_delay_seconds`。MGR 节点上
`SHOW REPLICA STATUS` 返回空集，这个指标永远不产出 → **复制维度在 MGR 上恒为
「未覆盖」**，等于把最该盯的一维从分母里摘掉了。

改成：只要出现任一 MGR 指标就走组复制口径，否则回落延迟口径（普通主从不受影响）。

| 现场状态 | 分数 | 文案要点 |
|---|---|---|
| 3/3 在线且有多数派 | 100 | 组内 3/3 成员在线 |
| 2/3 在线，仍有多数派 | 60 | 可写但冗余已失（缺 1 个） |
| 1/3 在线 | 30 | 只剩少数派冗余 |
| 多数派丢失 | 0 + 总分封顶 50 | 组已无法写入 |
| 未入组且仍可写 | 0 + 总分封顶 50 | 典型脑裂源 |
| 未入组且已只读 | 不计入 | 干净停机态，给 100 分反而比在线节点还健康 |
| 未入组、读写状态未知 | 40 | 存疑不判死 |

两个关键设计：

- **先判「在不在组内」再判多数派。** 游离节点的 `majority_ok` 也是 0（它根本没有
  组视图），顺序反了会把「这台掉队了」误报成「全组写不进去了」—— 同样 0 分，
  处置动作却相反（拉回节点 vs 全组止损）。
- **总分封顶 `MAX_SCORE_ON_WRITE_RISK=50`。** 复制维度只占 0.15 权重，若只把这一维
  记 0 分，其余四维满分时总分仍有 85，落在 `good` 区间、大盘显示绿色 —— 而实际
  业务已停。加权平均能表达「劣化」，表达不了「一票否决」，所以这类状态额外封顶。

测试：`m2_regression` 新增 C2 段 22 项（100 项全通过），覆盖上述七种状态 +
「普通主从不被 MGR 分支劫持」的回归防线。

---

## 五、验证与提交

```
python tests/run_all.py    # 22 套件，52.9s，全部通过
```

新增套件：`masking`（14 项）。修改套件：`m2`（78 → 100 项）。

未做：实验机恢复后的采集/大盘/健康分/巡检真机验证（第一项），以及此前提到的
跨实例迁移、切换编排、VictoriaMetrics 迁 `brew services`。
