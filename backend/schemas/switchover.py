"""切换编排的请求模型"""
from typing import Optional

from pydantic import BaseModel, Field


class PrecheckRequest(BaseModel):
    source_instance_id: int = Field(..., description="当前主库实例 ID")
    target_instance_id: int = Field(..., description="待提升的从库实例 ID")
    action: Optional[str] = Field(None, description="不传则按实时状态自动识别")
    # 数据面可达地址。容器 / 跨网 / 云上 NAT 场景里，实例登记的地址往往只是
    # 运维访问路径，数据库之间连不通；留空则由平台按「源端已观测到的从库 IP」推断。
    replication_host: Optional[str] = Field(None, description="源端改挂时连接的地址（可选覆盖）")
    replication_port: Optional[int] = Field(None, description="源端改挂时连接的端口（可选覆盖）")


class TaskCreateRequest(BaseModel):
    source_instance_id: int
    target_instance_id: int
    action: Optional[str] = Field(None, description="不传则自动识别")
    replication_host: Optional[str] = None
    replication_port: Optional[int] = None
    # 二次确认：必须是字面量 SWITCH。切换是不可逆动作，
    # 一个「确定」按钮挡不住误触，要求手输才能让人停下来看一眼。
    confirm: str = Field(..., description="必须为 SWITCH")


class RollbackRequest(BaseModel):
    confirm: str = Field(..., description="必须为 ROLLBACK")
