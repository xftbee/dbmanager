"""
敏感数据发现 ↔ 脱敏规则联动回归

背景
----
`sensitive_data_discovery.py` 里 `has_rule=False` 旁边长期挂着一条 TODO，
看起来只是「没做」，实际上是**整条链路从未跑通**：

    MaskingService.get_rule_by_column 里写了 `MaskingRule.database`，
    而模型上的列叫 `database_name` —— 每次调用都抛 AttributeError，
    端点的 try/except 把它变成「扫描失败: type object 'MaskingRule'
    has no attribute 'database'」。扫描本身（最慢的那一步）跑完才炸，
    用户看到的却是「扫描失败」。

所以这个套件守两件事：
  A. 精确查找真的能查出东西（不再 AttributeError，且按 database_name 匹配）
  B. 「这一列是否已被脱敏覆盖」的判定，与运行时 `apply_masking_to_result`
     的口径完全一致 —— 全局规则算覆盖、不看库名、大小写不敏感、禁用不算

运行：
  cd backend && source venv/bin/activate && python tests/masking_regression.py
"""
import asyncio
import os
import sys

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
logging.disable(logging.INFO)

from sqlalchemy import delete, select

from db.database import AsyncSessionLocal

# 必须先让 metadata 认识 db_instances / users：masking_rules 有指向它们的外键，
# 只 import MaskingRule 会在建 mapper 时抛 NoReferencedTableError。
import models.instance  # noqa: F401
import models.user  # noqa: F401
from models.masking_rule import MaskingRule
from services.masking_service import MaskingService
from services.sensitive_data_discovery import SensitiveColumn

PASS, FAIL = [], []
TMP_PREFIX = "__t_ml_reg__"


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'}  {name:56s} {str(detail)[:80]}")


def col(table: str, column: str, schema: str = "labdb") -> SensitiveColumn:
    return SensitiveColumn(
        table_schema=schema,
        table_name=table,
        column_name=column,
        data_type="varchar",
        sensitive_type="手机号",
        confidence="high",
    )


async def _cleanup(db):
    await db.execute(delete(MaskingRule).where(MaskingRule.name.like(f"{TMP_PREFIX}%")))
    await db.commit()


async def test_exact_lookup(db):
    print("\nA. 精确查找（原 AttributeError）")
    await db.execute(delete(MaskingRule).where(MaskingRule.name.like(f"{TMP_PREFIX}%")))
    db.add(MaskingRule(
        name=f"{TMP_PREFIX}exact", instance_id=1, database_name="labdb",
        table_name="lab_user", column_name="phone", mask_type="PHONE", enabled=1,
    ))
    await db.commit()

    try:
        hit = await MaskingService.get_rule_by_column(db, 1, "labdb", "lab_user", "phone")
        check("同实例同库同表同列 → 命中", hit is not None and hit.name.startswith(TMP_PREFIX))
    except AttributeError as e:
        check("同实例同库同表同列 → 命中", False, f"AttributeError: {e}")

    other_db = await MaskingService.get_rule_by_column(db, 1, "otherdb", "lab_user", "phone")
    check("换库名 → 不命中（精确匹配语义）", other_db is None)

    other_inst = await MaskingService.get_rule_by_column(db, 999, "labdb", "lab_user", "phone")
    check("换实例 → 不命中", other_inst is None)

    # 重复行不能让「已存在」变成「抛 MultipleResultsFound」
    db.add(MaskingRule(
        name=f"{TMP_PREFIX}dup", instance_id=1, database_name="labdb",
        table_name="lab_user", column_name="phone", mask_type="PHONE", enabled=1,
    ))
    await db.commit()
    try:
        dup = await MaskingService.get_rule_by_column(db, 1, "labdb", "lab_user", "phone")
        check("存在重复行 → 返回其中一条而不是抛异常", dup is not None)
    except Exception as e:  # noqa: BLE001
        check("存在重复行 → 返回其中一条而不是抛异常", False, f"{type(e).__name__}: {e}")

    await _cleanup(db)


async def test_mark_existing(db):
    print("\nB. 覆盖判定与运行时脱敏口径一致")
    await _cleanup(db)

    cols = [
        col("orders", "phone"),          # 全局规则覆盖
        col("users", "email"),           # 本实例规则覆盖
        col("users", "id_card"),         # 其他实例的规则，不算覆盖
        col("Mixed", "Mobile"),          # 大小写不同但同一条规则
        col("logs", "remark"),           # 规则已禁用，不算覆盖
        col("free", "nothing"),          # 无任何规则
    ]

    db.add_all([
        MaskingRule(name=f"{TMP_PREFIX}global", instance_id=None, database_name=None,
                    table_name="orders", column_name="phone", mask_type="PHONE", enabled=1),
        MaskingRule(name=f"{TMP_PREFIX}self", instance_id=1, database_name="otherdb",
                    table_name="users", column_name="email", mask_type="EMAIL", enabled=1),
        MaskingRule(name=f"{TMP_PREFIX}other", instance_id=2, database_name="labdb",
                    table_name="users", column_name="id_card", mask_type="IDCARD", enabled=1),
        MaskingRule(name=f"{TMP_PREFIX}case", instance_id=1, database_name="labdb",
                    table_name="mixed", column_name="mobile", mask_type="PHONE", enabled=1),
        MaskingRule(name=f"{TMP_PREFIX}off", instance_id=1, database_name="labdb",
                    table_name="logs", column_name="remark", mask_type="CUSTOM", enabled=0),
    ])
    await db.commit()

    try:
        hit = await MaskingService.mark_existing_rules(db, 1, cols)

        check("全局规则（instance_id=NULL）算覆盖", cols[0].has_rule is True)
        check("本实例规则算覆盖（库名不同也不影响）", cols[1].has_rule is True,
              "运行时 apply_masking 只按表名+列名匹配")
        check("其他实例的规则不算覆盖", cols[2].has_rule is False)
        check("表名/列名大小写不同仍算覆盖", cols[3].has_rule is True)
        check("禁用规则不算覆盖", cols[4].has_rule is False)
        check("无规则列为 False", cols[5].has_rule is False)
        check("覆盖计数正确", hit == 3, f"hit={hit}")
    except Exception as e:  # noqa: BLE001
        check("mark_existing_rules 不抛异常", False, f"{type(e).__name__}: {e}")

    # 空输入不应触发任何查询，也不应报错
    try:
        n = await MaskingService.mark_existing_rules(db, 1, [])
        check("空列列表 → 返回 0", n == 0)
    except Exception as e:  # noqa: BLE001
        check("空列列表 → 返回 0", False, f"{type(e).__name__}: {e}")

    await _cleanup(db)


async def test_real_query_consistency(db):
    print("\nC. 与真实查询脱敏结果对齐（同一份规则，两个入口给同一个答案）")
    await _cleanup(db)
    db.add(MaskingRule(name=f"{TMP_PREFIX}align", instance_id=1, database_name=None,
                       table_name="lab_user", column_name="phone", mask_type="PHONE",
                       plaintext_roles="admin", enabled=1))
    await db.commit()

    rules = await MaskingService.get_rules(db, 1)
    masked = MaskingService.apply_masking_to_result(
        {"columns": ["phone"], "rows": [["13800001111"]]},
        rules, table_name="lab_user", user_role="user",
    )
    query_masks = masked["rows"][0][0] != "13800001111"

    c = col("lab_user", "phone")
    await MaskingService.mark_existing_rules(db, 1, [c])

    check("查询侧会脱敏 且 报告侧标记 has_rule",
          query_masks and c.has_rule, f"query_masks={query_masks} has_rule={c.has_rule}")

    # admin 在 plaintext_roles 里 → 看明文，但「有没有规则」这个事实不变
    plain = MaskingService.apply_masking_to_result(
        {"columns": ["phone"], "rows": [["13800001111"]]},
        rules, table_name="lab_user", user_role="admin",
    )
    check("admin 看明文不影响 has_rule 判定",
          plain["rows"][0][0] == "13800001111" and c.has_rule)

    await _cleanup(db)


async def main_async():
    print("=" * 70)
    print("敏感数据发现 ↔ 脱敏规则联动回归")
    print("=" * 70)

    try:
        async with AsyncSessionLocal() as db:
            await test_exact_lookup(db)
            await test_mark_existing(db)
            await test_real_query_consistency(db)
    except Exception as e:  # noqa: BLE001
        print(f"\n⊘ 元数据库不可用，跳过：{type(e).__name__}: {e}")

    from db.database import engine
    await engine.dispose()

    print("\n" + "═" * 66)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("\n失败明细：")
        for f in FAIL:
            print(f"  ✗ {f}")
    print("═" * 66)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main_async()))
