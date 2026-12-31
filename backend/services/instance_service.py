from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete, or_
from typing import Optional, List
import json
from datetime import datetime

from models.instance import DbInstance, InstanceDatabase, InstanceTable
from schemas.instance import InstanceCreate, InstanceUpdate
from core.encryption import encrypt_password, decrypt_password


class InstanceService:
    @staticmethod
    async def create_instance(db: AsyncSession, data: InstanceCreate, user_id: int) -> DbInstance:
        encrypted_pwd = None
        if data.password:
            encrypted_pwd = encrypt_password(data.password)
        
        extra_opts = None
        if data.extra_options:
            extra_opts = json.dumps(data.extra_options)

        # 非法的环境值直接报错，不静默纠正。
        # `access_policy.normalize_env` 会把未知值当作 prod 用于**判定**，
        # 那是为了「拿不准就从严」；但写入时若也这么做，用户填了个 `prd` 会被
        # 悄悄改成 prod，他以为自己标的是预发，实际每次变更都要三级审批 ——
        # 这类「静默改写」比报错难查得多。
        env = (getattr(data, "env", None) or "dev").strip().lower()
        from core import access_policy as policy
        if env not in policy.ENVS:
            raise ValueError(f"env 必须是 {list(policy.ENVS)} 之一，收到 {env!r}")

        instance = DbInstance(
            name=data.name,
            db_type=data.db_type,
            host=data.host,
            port=data.port,
            database=data.database,
            username=data.username,
            password_encrypted=encrypted_pwd,
            description=data.description,
            color=data.color,
            group_name=data.group_name,
            limit=data.limit or 200,
            env=env,
            created_by=user_id,
            extra_options=extra_opts,
        )
        db.add(instance)
        await db.flush()
        await db.refresh(instance)
        return instance

    @staticmethod
    async def get_instance(db: AsyncSession, instance_id: int) -> Optional[DbInstance]:
        result = await db.execute(select(DbInstance).where(DbInstance.id == instance_id))
        return result.scalar_one_or_none()

    @staticmethod
    async def get_instances(db: AsyncSession, user_id: int, role: str) -> List[DbInstance]:
        if role == "admin":
            result = await db.execute(
                select(DbInstance).order_by(DbInstance.group_name, DbInstance.name)
            )
        else:
            result = await db.execute(
                select(DbInstance).where(DbInstance.created_by == user_id)
                .order_by(DbInstance.group_name, DbInstance.name)
            )
        return list(result.scalars().all())

    @staticmethod
    async def update_instance(db: AsyncSession, instance_id: int, data: InstanceUpdate) -> Optional[DbInstance]:
        instance = await InstanceService.get_instance(db, instance_id)
        if not instance:
            return None
        
        update_data = data.model_dump(exclude_none=True)
        if "password" in update_data:
            update_data["password_encrypted"] = encrypt_password(update_data.pop("password"))
        if "extra_options" in update_data:
            update_data["extra_options"] = json.dumps(update_data["extra_options"])
        if "env" in update_data:
            env = str(update_data["env"]).strip().lower()
            from core import access_policy as policy
            if env not in policy.ENVS:
                raise ValueError(f"env 必须是 {list(policy.ENVS)} 之一，收到 {env!r}")
            update_data["env"] = env
        
        for key, value in update_data.items():
            setattr(instance, key, value)
        
        await db.flush()
        await db.refresh(instance)
        return instance

    @staticmethod
    async def delete_instance(db: AsyncSession, instance_id: int) -> bool:
        instance = await InstanceService.get_instance(db, instance_id)
        if not instance:
            return False
        
        # 删除关联的元数据
        await db.execute(delete(InstanceTable).where(
            InstanceTable.database_id.in_(
                select(InstanceDatabase.id).where(InstanceDatabase.instance_id == instance_id)
            )
        ))
        await db.execute(delete(InstanceDatabase).where(InstanceDatabase.instance_id == instance_id))
        await db.delete(instance)
        return True

    @staticmethod
    def get_decrypted_password(instance: DbInstance) -> Optional[str]:
        if instance.password_encrypted:
            return decrypt_password(instance.password_encrypted)
        return None

    @staticmethod
    async def load_metadata(db: AsyncSession, instance_id: int) -> dict:
        """加载实例元数据（数据库和表）"""
        instance = await InstanceService.get_instance(db, instance_id)
        if not instance:
            return {"success": False, "message": "实例不存在"}
        
        password = InstanceService.get_decrypted_password(instance)
        
        try:
            # 根据数据库类型加载元数据
            if instance.db_type in ("mysql", "tidb", "oceanbase", "starrocks", "doris"):
                result = await InstanceService._load_mysql_metadata(instance, password)
            elif instance.db_type in ("postgresql", "opengauss", "greenplum"):
                result = await InstanceService._load_pg_metadata(instance, password)
            elif instance.db_type == "clickhouse":
                result = await InstanceService._load_clickhouse_metadata(instance, password)
            elif instance.db_type == "dm8":
                result = await InstanceService._load_dm8_metadata(instance, password)
            elif instance.db_type == "oracle":
                result = await InstanceService._load_oracle_metadata(instance, password)
            elif instance.db_type == "mongodb":
                result = await InstanceService._load_mongo_metadata(instance, password)
            elif instance.db_type == "redis":
                result = await InstanceService._load_redis_metadata(instance, password)
            else:
                return {"success": False, "message": f"不支持的数据库类型: {instance.db_type}"}
            
            if result.get("success"):
                # 更新实例元数据状态
                instance.metadata_loaded = True
                instance.metadata_loaded_at = datetime.utcnow()
                await db.flush()
            
            return result
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning(
                "加载实例 #%s 元数据失败: %s", instance_id, e)
            from core.net_guard import describe_connection_error
            return {"success": False, "message": describe_connection_error(e)}

    @staticmethod
    async def _load_oracle_metadata(instance: DbInstance, password: Optional[str]) -> dict:
        """加载 Oracle 元数据。

        Oracle 没有「数据库列表」这一层：一个实例下是 **schema（user）**。
        平台前端把下拉的第一级当「库」用（与 DM8 一致），所以这里返回的就是
        可访问的 schema 列表。

        不再在这里逐个 schema 抓表：`ALL_TABLES` 跨 schema 查一次可能几千行，
        且用户真正要看的是某个 schema 的表。表的按需加载走
        `OracleExecutor.get_tables(owner)`，与查询页的下拉一致。

        过滤掉 Oracle 自己维护的账户（SYS/SYSTEM/XDB/…）：它们会淹没业务 schema。
        11g 没有 `ORACLE_MAINTAINED` 列，此时退回不过滤（宁可多，不可空）。
        """
        from services.db_executor import OracleExecutor

        try:
            databases = await OracleExecutor.get_databases(instance, password)
        except Exception as e:  # noqa: BLE001
            return {"success": False, "message": f"获取 schema 失败: {str(e)}"}

        if not databases:
            return {"success": False,
                    "message": "未读到任何 schema：请确认账号有权限，且实例配置里填了 "
                               "service_name（thin 模式不支持 SID）"}

        # 系统账户兜底过滤（get_databases 已优先用 oracle_maintained='N' 过滤过）
        system_schemas = {
            "SYS", "SYSTEM", "OUTLN", "XDB", "MDSYS", "CTXSYS", "OLAPSYS",
            "WMSYS", "ORDDATA", "ORDSYS", "LBACSYS", "DVSYS", "AUDSYS",
            "OJVMSYS", "APPQOSSYS", "GSMADMIN_INTERNAL", "DBSNMP", "ANONYMOUS",
        }
        business = [d for d in databases if d.upper() not in system_schemas]
        # 只剩下系统账户时不要返回空列表 —— 那会让用户以为「连上了但没库」
        return {"success": True, "databases": business or databases, "tables": {}}

    @staticmethod
    async def _load_mysql_metadata(instance: DbInstance, password: Optional[str]) -> dict:
        """加载 MySQL 元数据"""
        from services.db_executor import MySQLExecutor
        
        # 获取所有数据库
        try:
            result = await MySQLExecutor.execute_query(
                instance, password, None, 
                "SHOW DATABASES", 1000
            )
        except Exception as e:
            return {"success": False, "message": f"获取数据库失败: {str(e)}"}
        
        databases = []
        for row in result.get("rows", []):
            db_name = row[0]
            # 过滤系统数据库
            if db_name in ("information_schema", "performance_schema", "mysql", "sys", "information_schema_columns"):
                continue
            databases.append(db_name)
        
        return {"success": True, "databases": databases, "tables": {}}

    @staticmethod
    async def _load_pg_metadata(instance: DbInstance, password: Optional[str]) -> dict:
        """加载 PostgreSQL 元数据"""
        from services.db_executor import PostgreSQLExecutor
        
        try:
            result = await PostgreSQLExecutor.execute_query(
                instance, password, "postgres",
                "SELECT datname FROM pg_database WHERE datistemplate = false", 1000
            )
        except Exception as e:
            return {"success": False, "message": f"获取数据库失败: {str(e)}"}
        
        databases = [row[0] for row in result.get("rows", [])]
        return {"success": True, "databases": databases, "tables": {}}

    @staticmethod
    async def _load_mongo_metadata(instance: DbInstance, password: Optional[str]) -> dict:
        """加载 MongoDB 元数据"""
        # MongoDB 使用 admin 作为默认认证库
        return {"success": True, "databases": ["admin", "local", "config"], "tables": {}}

    @staticmethod
    async def _load_redis_metadata(instance: DbInstance, password: Optional[str]) -> dict:
        """Redis 没有数据库概念"""
        return {"success": True, "databases": ["0"], "tables": {}}

    @staticmethod
    async def _load_clickhouse_metadata(instance: DbInstance, password: Optional[str]) -> dict:
        """加载 ClickHouse 元数据"""
        from services.db_executor import ClickHouseExecutor
        try:
            databases = await ClickHouseExecutor.get_databases(instance, password or "")
            # 过滤系统库
            user_dbs = [db for db in databases if db not in ("system", "information_schema", "INFORMATION_SCHEMA")]
            return {"success": True, "databases": user_dbs or databases, "tables": {}}
        except Exception as e:
            return {"success": False, "message": f"获取 ClickHouse 数据库失败: {str(e)}"}

    @staticmethod
    async def _load_dm8_metadata(instance: DbInstance, password: Optional[str]) -> dict:
        """加载 达梦 DM8 元数据"""
        from services.db_executor import DM8Executor
        try:
            databases = await DM8Executor.get_databases(instance, password or "")
            return {"success": True, "databases": databases, "tables": {}}
        except Exception as e:
            return {"success": False, "message": f"获取达梦数据库失败: {str(e)}"}

    @staticmethod
    async def get_instance_databases(db: AsyncSession, instance_id: int) -> List[InstanceDatabase]:
        """获取实例的数据库列表"""
        result = await db.execute(
            select(InstanceDatabase).where(InstanceDatabase.instance_id == instance_id)
            .order_by(InstanceDatabase.name)
        )
        return list(result.scalars().all())

    @staticmethod
    async def save_instance_databases(db: AsyncSession, instance_id: int, databases: List[dict]) -> None:
        """保存实例的数据库列表"""
        # 先删除旧的
        await db.execute(delete(InstanceDatabase).where(InstanceDatabase.instance_id == instance_id))
        
        # 添加新的
        for db_info in databases:
            db_obj = InstanceDatabase(
                instance_id=instance_id,
                name=db_info["name"],
                charset=db_info.get("charset"),
                row_count=db_info.get("table_count", 0)
            )
            db.add(db_obj)
        
        await db.flush()

    @staticmethod
    async def get_instances_with_databases(
        db: AsyncSession, user_id: int, role: str
    ) -> List[dict]:
        """获取当前用户可见的实例及其数据库（管理员看全部，其余仅本人创建或已授权实例）。

        之前固定以 admin 身份拉全量，普通用户可枚举全公司实例名与库名 ——
        与实例权限体系（UserInstanceAccess）的目标直接冲突。
        """
        if role == "admin":
            instances = await InstanceService.get_instances(db, user_id, role)
        else:
            from models.permission import UserInstanceAccess
            granted_ids = list((await db.execute(
                select(UserInstanceAccess.instance_id).where(
                    UserInstanceAccess.user_id == user_id
                )
            )).scalars().all())
            cond = [DbInstance.created_by == user_id]
            if granted_ids:
                cond.append(DbInstance.id.in_(granted_ids))
            rows = await db.execute(
                select(DbInstance).where(or_(*cond))
                .order_by(DbInstance.group_name, DbInstance.name)
            )
            instances = list(rows.scalars().all())

        result = []
        for instance in instances:
            databases = await InstanceService.get_instance_databases(db, instance.id)
            result.append({
                "id": instance.id,
                "name": instance.name,
                "db_type": instance.db_type,
                "databases": [db.name for db in databases],
            })
        return result
