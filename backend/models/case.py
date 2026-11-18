"""
诊断案例库（Step 26）

1 张表：incident_cases

定位
----
RCA 每次都是「现算」——读窗口内的指标、告警、变更、拓扑，然后加权打分。
算法本身是确定的，但**结论不会被记住**：同一个故障换个实例、隔一周再来一次，
Agent 仍然从零推理，而且不知道上次那个处置到底管不管用。

案例库补的就是这一环：把「现象签名 → 根因 → 处置 → 是否有效」固化下来，
下次遇到相似签名先召回历史结论，让 Agent 从「每次重新推理」变成「越用越准」。

设计要点
--------
1. **指纹不放正文**：`fingerprint` 只由 metric / alert / role 三个集合归一化后取
   sha1，**不含自由文本**。因为叙述里必然带实例名、时刻、数值，一旦参与指纹，
   同一个故障每次都算「新案例」，库会被重复行塞满。
2. **相似度不依赖向量库**：四维特征加权 Jaccard，纯本地可算、可解释、可单测。
   运维场景恰恰需要回答「为什么召回这条」，embedding 余弦相似度给不出理由。
3. **置信度是算出来的**：`effective_count` / `ineffective_count` 由处置验证回写，
   `confidence()` 做贝叶斯平滑，避免「1 次有效 = 100% 可信」。
4. **绑定实例但不锁死实例**：召回允许跨实例（同 db_type）。「连接数打满」「主从延迟」
   这类故障在同类数据库之间是通用知识，没必要每个实例各存一份。
"""
from sqlalchemy import (
    JSON, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.sql import func

from db.database import Base


class IncidentCase(Base):
    """一次已定性的故障：现象 → 根因 → 处置 → 验证结果"""
    __tablename__ = "incident_cases"

    id = Column(Integer, primary_key=True, index=True)
    instance_id = Column(
        Integer, ForeignKey("db_instances.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    # 冗余 db_type：跨实例召回时不必 join，也避免实例被删后案例失去类型语义
    db_type = Column(String(32), nullable=True, index=True)

    title = Column(String(200), nullable=False)
    symptom = Column(Text, nullable=True)      # 现象：看到了什么
    root_cause = Column(Text, nullable=True)   # 根因：为什么
    resolution = Column(Text, nullable=True)   # 处置：怎么修的

    # {"metrics": [...], "alerts": [...], "roles": [...], "text": "..."}
    signature = Column(JSON, nullable=True)
    # 仅 metrics/alerts/roles 的 sha1，不含 text
    fingerprint = Column(String(64), nullable=True, index=True)
    tags = Column(JSON, nullable=True)

    source = Column(String(16), nullable=False, default="manual")   # manual / rca
    status = Column(String(16), nullable=False, default="active", index=True)

    hit_count = Column(Integer, nullable=False, default=0)
    effective_count = Column(Integer, nullable=False, default=0)
    ineffective_count = Column(Integer, nullable=False, default=0)
    last_hit_at = Column(DateTime(timezone=True), nullable=True)
    verified_at = Column(DateTime(timezone=True), nullable=True)

    # 溯源：这条案例是从哪次分析沉淀出来的
    source_alert_id = Column(Integer, nullable=True)
    window_minutes = Column(Integer, nullable=True)

    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        # 同实例同指纹只允许一条：自动沉淀时走幂等更新，不堆重复
        UniqueConstraint("instance_id", "fingerprint", name="uq_case_instance_fp"),
    )
