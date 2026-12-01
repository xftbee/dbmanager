"""容量预测与 Doris/StarRocks 监控回归

守两件本轮新增、且都属于「算错了也不会报错」的能力：

A. 表空间增长预测（`services/tablespace_trend.py`）
   - 斜率用最小二乘，不是首尾相减
   - 样本不足 / 同一天多次采样 / 没有磁盘余量 —— 三种情况都必须**不给天数**
     并说明原因。编一个分母算出的「还有 12 天」比不给结论危险得多，
     而且线上没人会去核对这个数字是怎么来的。
   - 负增长不报「永不写满」，只陈述事实

B. Doris / StarRocks 的单位解析（`services/doris_sr_monitor.py`）
   同一个 `ExecTime` 列，Doris 给数字毫秒（实测 2 秒查询读到 1902），
   StarRocks 给带单位字符串（`2.015 s`）。按空格切分的朴素实现会把
   「2.015 秒」读成 2.015 毫秒 —— 差三个数量级，而排序看起来"正常"。

C. 快照写入幂等（同日重复采集覆盖而非新增）
   这条用真实元数据库跑：唯一键冲突是并发下才会暴露的问题，
   纯函数测不出来。

运行：
  cd backend && source venv/bin/activate && python tests/capacity_regression.py
"""
import asyncio
import os
import sys
from datetime import date, timedelta

os.environ["DEBUG"] = "false"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
logging.disable(logging.INFO)

from sqlalchemy import text

from services import tablespace_trend as trend
from services.doris_sr_monitor import (
    _int, parse_duration_ms, parse_size_bytes,
)

PASS, FAIL = [], []
GB = 1024 ** 3
MB = 1024 ** 2
D0 = date(2026, 11, 1)


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'}  {name:60s} {str(detail)[:70]}")


def pts(values, start=0, gap=1):
    return [
        trend.TrendPoint(day=D0 + timedelta(days=start + i * gap), total_bytes=v)
        for i, v in enumerate(values)
    ]


# ── A. 增长预测 ──────────────────────────────────────────────────


def test_slope():
    print("\nA1. 斜率（最小二乘，不是首尾相减）")
    p = pts([10 * GB, 20 * GB, 30 * GB, 40 * GB])
    slope = trend.linear_slope(p)
    check("线性序列斜率 = 10GB/天", slope is not None and abs(slope - 10 * GB) < 1,
          f"{slope/GB:.3f} GB/天")

    # 末端尖刺：首尾法 = (200-10)/4 = 47.5GB/天，最小二乘应明显小于它。
    # 用中间点抬高的例子做对照会失败（那反而会拉高斜率），所以这里挑的正是
    # 最小二乘真正占优的形态 —— 端点异常。
    spiky = pts([10 * GB, 20 * GB, 30 * GB, 40 * GB, 200 * GB])
    s2 = trend.linear_slope(spiky)
    check("末端尖刺不主导斜率（< 首尾法的 47.5GB/天）",
          s2 is not None and s2 < 47.5 * GB,
          f"{s2/GB:.3f} GB/天")

    check("单点返回 None", trend.linear_slope(pts([GB])) is None)
    same_day = [trend.TrendPoint(day=D0, total_bytes=GB) for _ in range(3)]
    check("同一天多点返回 None", trend.linear_slope(same_day) is None)


def test_forecast_branches():
    print("\nA2. 预测分支：该拒绝的必须拒绝")
    p = pts([10 * GB, 20 * GB, 30 * GB, 40 * GB])

    f = trend.forecast(p, 100 * GB)
    check("正常场景给天数", f["days_to_full"] == 10.0, f"{f['days_to_full']} 天")
    check("增速按天给出", abs((f["growth_bytes_per_day"] or 0) - 10 * GB) < 2,
          f"{f['growth_bytes_per_day']/GB:.2f} GB/天")
    check("10 天 → warning 档", f["level"] == "warning", f["level_label"])
    check("日增速百分比已算", f["growth_pct_per_day"] is not None,
          f"{f['growth_pct_per_day']}%/天")

    two = trend.forecast(pts([GB, 2 * GB]), 100 * GB)
    check("样本不足不给天数", two["days_to_full"] is None and "采样不足" in two["note"],
          two["note"][:40])

    gap = trend.forecast(
        [trend.TrendPoint(day=D0, total_bytes=GB),
         trend.TrendPoint(day=D0, total_bytes=2 * GB),
         trend.TrendPoint(day=D0, total_bytes=3 * GB)],
        100 * GB,
    )
    check("全在同一天：跨 0 天不给天数",
          gap["days_to_full"] is None and gap["span_days"] == 0,
          gap["note"][:44])

    no_free = trend.forecast(p, None)
    check("无磁盘余量：给增速、不给天数",
          no_free["days_to_full"] is None and no_free["growth_bytes_per_day"],
          no_free["note"][:48])

    zero_free = trend.forecast(p, 0)
    check("磁盘已满 → critical + 0 天",
          zero_free["level"] == "critical" and zero_free["days_to_full"] == 0.0)

    shrink = trend.forecast(pts([40 * GB, 30 * GB, 20 * GB]), 100 * GB)
    check("负增长不报写满时间",
          shrink["days_to_full"] is None and shrink["level"] == "ok",
          shrink["note"][:40])

    far = trend.forecast(pts([1, 2, 3]), 10 * 3650 * GB)
    check("超过 10 年不给具体天数",
          far["days_to_full"] is None and "10 年" in far["note"], far["note"][:40])


def test_levels():
    print("\nA3. 分档边界")
    cases = [(3, "critical"), (7, "critical"), (8, "warning"), (30, "warning"),
             (31, "notice"), (90, "notice"), (91, "ok"), (None, "unknown")]
    ok = all(trend.classify_days(d) == lv for d, lv in cases)
    check("7/30/90 天分档正确", ok,
          ",".join(f"{d}:{trend.classify_days(d)}" for d, _ in cases))


def test_build_series():
    print("\nA4. 分组与排序")

    class Row:
        def __init__(self, schema, table, day, total):
            self.schema_name = schema
            self.table_name = table
            self.captured_on = day
            self.total_bytes = total
            self.data_bytes = total
            self.index_bytes = 0
            self.data_free_bytes = 0
            self.row_count = 0

    rows = [
        Row("a", "t", D0 + timedelta(days=2), 3 * GB),
        Row("a", "t", D0, 1 * GB),
        Row("a.b", "t", D0, 5 * GB),          # 库名里带点：不能被拼串串组
        Row("a", "b.t", D0, 6 * GB),
    ]
    grouped = trend.build_series(rows)
    check("按 (库, 表) 元组分组，不拼字符串", len(grouped) == 3, f"{len(grouped)} 组")
    check("同组按日期升序",
          [p.day for p in grouped[("a", "t")]] == [D0, D0 + timedelta(days=2)])


# ── B. 单位解析 ──────────────────────────────────────────────────


def test_duration_parse():
    print("\nB1. 时长解析（Doris 数字毫秒 / StarRocks 带单位）")
    check("Doris 数字按毫秒", parse_duration_ms(1902) == 1902.0)
    check("Doris 数字字符串按毫秒", parse_duration_ms("1902") == 1902.0)
    check("'2.015 s' → 2015ms",
          abs((parse_duration_ms("2.015 s") or 0) - 2015) < 0.01,
          parse_duration_ms("2.015 s"))
    check("'123ms' → 123", parse_duration_ms("123ms") == 123.0)
    check("'1s 200ms' → 1200", parse_duration_ms("1s 200ms") == 1200.0)
    check("'1.5h' → 5400000", parse_duration_ms("1.5h") == 5_400_000.0)
    check("空值 → None", parse_duration_ms("") is None and parse_duration_ms(None) is None)
    check("不认识的行数文本 → None", parse_duration_ms("700 rows") is None,
          parse_duration_ms("700 rows"))


def test_size_parse():
    print("\nB2. 容量解析")
    check("'3.418 KB'", parse_size_bytes("3.418 KB") == 3500, parse_size_bytes("3.418 KB"))
    check("'9.304 MB' 在 MB 量级",
          9 * MB <= (parse_size_bytes("9.304 MB") or 0) <= 10 * MB,
          parse_size_bytes("9.304 MB"))
    check("'0.000 B' → 0", parse_size_bytes("0.000 B") == 0)
    check("'1.2GB'", parse_size_bytes("1.2GB") == int(1.2 * GB))
    check("纯数字原样", parse_size_bytes(12345) == 12345)
    check("'700 rows' → None", parse_size_bytes("700 rows") is None)


def test_int_parse():
    print("\nB3. 行数解析")
    check("'700 rows' → 700", _int("700 rows") == 700)
    check("'0' → 0（不是 None）", _int("0") == 0)
    check("None → None", _int(None) is None)


# ── C. 快照写入幂等（真实元数据库）──────────────────────────────


async def test_snapshot_idempotent():
    print("\nC1. 同日重复采集（唯一键与覆盖语义）")
    from db.database import AsyncSessionLocal
    from models.tablespace import TablespaceSnapshot

    inst = 987654   # 不存在的实例号，避免污染真实实例
    async with AsyncSessionLocal() as db:
        await db.execute(
            text("delete from tablespace_snapshots where instance_id = :i"), {"i": inst}
        )
        await db.commit()

        rows1 = [{
            "schema_name": "s1", "table_name": "t1",
            "data_bytes": 100, "index_bytes": 10, "total_bytes": 110,
            "data_free_bytes": 0, "row_count": 5,
        }]
        r1 = await trend.record_snapshot(db, inst, "mysql", rows1, captured_on=D0)
        await db.commit()
        check("首次写入 1 行", r1["saved"] == 1, r1)

        rows2 = [{**rows1[0], "total_bytes": 220, "data_bytes": 200}]
        r2 = await trend.record_snapshot(db, inst, "mysql", rows2, captured_on=D0)
        await db.commit()
        check("同日再写不报错", r2["saved"] == 1, r2)

        cnt = (await db.execute(
            text("select count(*) from tablespace_snapshots where instance_id = :i"),
            {"i": inst},
        )).scalar_one()
        check("同日只有一行（覆盖而非新增）", cnt == 1, f"{cnt} 行")

        total = (await db.execute(
            text("select total_bytes from tablespace_snapshots where instance_id = :i"),
            {"i": inst},
        )).scalar_one()
        check("覆盖为最新值", int(total) == 220, total)

        # 不同日期应新增
        await trend.record_snapshot(db, inst, "mysql", rows2, captured_on=D0 + timedelta(days=1))
        await db.commit()
        cnt2 = (await db.execute(
            text("select count(*) from tablespace_snapshots where instance_id = :i"),
            {"i": inst},
        )).scalar_one()
        check("不同日期新增一行", cnt2 == 2, f"{cnt2} 行")

        # load_history + build_series 端到端
        hist = await trend.load_history(db, inst, "s1", "t1", days=30)
        check("历史查询返回 2 个采样点", len(hist) == 2, len(hist))

        await db.execute(
            text("delete from tablespace_snapshots where instance_id = :i"), {"i": inst}
        )
        await db.commit()
        left = (await db.execute(
            text("select count(*) from tablespace_snapshots where instance_id = :i"),
            {"i": inst},
        )).scalar_one()
        check("清理干净", left == 0, left)


async def main_async():
    print("=" * 78)
    print("容量预测（表空间增长）与 Doris/StarRocks 监控回归")
    print("=" * 78)

    test_slope()
    test_forecast_branches()
    test_levels()
    test_build_series()
    test_duration_parse()
    test_size_parse()
    test_int_parse()

    try:
        await test_snapshot_idempotent()
    except Exception as e:  # noqa: BLE001
        check("快照幂等（元数据库不可用）", False, f"{type(e).__name__}: {e}")

    from db.database import engine
    await engine.dispose()

    print("\n" + "═" * 78)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("\n失败明细：")
        for f in FAIL:
            print(f"  ✗ {f}")
    print("═" * 78)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main_async()))
