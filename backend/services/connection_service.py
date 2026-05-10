from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, union_all
from sqlalchemy.orm import aliased
from typing import Optional, List
import json
from models.connection import DbConnection
from models.instance import DbInstance
from schemas.connection import ConnectionCreate, ConnectionUpdate
from core.encryption import encrypt_password, decrypt_password


class ConnectionService:
    @staticmethod
    async def create_connection(db: AsyncSession, conn_data: ConnectionCreate, user_id: int) -> DbConnection:
        encrypted_pwd = None
        if conn_data.password:
            encrypted_pwd = encrypt_password(conn_data.password)
        
        extra_opts = None
        if conn_data.extra_options:
            extra_opts = json.dumps(conn_data.extra_options)

        conn = DbConnection(
            name=conn_data.name,
            db_type=conn_data.db_type,
            host=conn_data.host,
            port=conn_data.port,
            database=conn_data.database,
            username=conn_data.username,
            password_encrypted=encrypted_pwd,
            description=conn_data.description,
            color=conn_data.color,
            group_name=conn_data.group_name,
            limit=conn_data.limit or 200,
            created_by=user_id,
            extra_options=extra_opts,
        )
        db.add(conn)
        await db.flush()
        await db.refresh(conn)
        return conn

    @staticmethod
    async def get_connection(db: AsyncSession, conn_id: int) -> Optional[DbConnection]:
        # 同时从两张表查询
        result = await db.execute(select(DbConnection).where(DbConnection.id == conn_id))
        conn = result.scalar_one_or_none()
        if conn:
            return conn
        inst_result = await db.execute(select(DbInstance).where(DbInstance.id == conn_id))
        return inst_result.scalar_one_or_none()

    @staticmethod
    async def get_connections(db: AsyncSession, user_id: int, role: str) -> List[DbConnection]:
        # 合并 db_connections 和 db_instances 两张表的数据
        if role == "admin":
            conns = await db.execute(
                select(DbConnection).order_by(DbConnection.group_name, DbConnection.name)
            )
            instances = await db.execute(
                select(DbInstance).order_by(DbInstance.group_name, DbInstance.name)
            )
        else:
            conns = await db.execute(
                select(DbConnection).where(DbConnection.created_by == user_id)
                .order_by(DbConnection.group_name, DbConnection.name)
            )
            instances = await db.execute(
                select(DbInstance).where(DbInstance.created_by == user_id)
                .order_by(DbInstance.group_name, DbInstance.name)
            )
        # 去重：优先取 db_connections 的记录
        conn_map = {c.id: c for c in conns.scalars().all()}
        for inst in instances.scalars().all():
            if inst.id not in conn_map:
                conn_map[inst.id] = inst
        return list(conn_map.values())

    @staticmethod
    async def update_connection(db: AsyncSession, conn_id: int, conn_data: ConnectionUpdate) -> Optional[DbConnection]:
        conn = await ConnectionService.get_connection(db, conn_id)
        if not conn:
            return None
        update_data = conn_data.model_dump(exclude_none=True)
        if "password" in update_data:
            update_data["password_encrypted"] = encrypt_password(update_data.pop("password"))
        if "extra_options" in update_data:
            update_data["extra_options"] = json.dumps(update_data["extra_options"])
        for key, value in update_data.items():
            if hasattr(conn, key):
                setattr(conn, key, value)
        await db.flush()
        await db.refresh(conn)
        return conn

    @staticmethod
    async def delete_connection(db: AsyncSession, conn_id: int) -> bool:
        conn = await ConnectionService.get_connection(db, conn_id)
        if not conn:
            return False
        await db.delete(conn)
        return True

    @staticmethod
    def get_decrypted_password(conn: DbConnection) -> Optional[str]:
        if conn.password_encrypted:
            return decrypt_password(conn.password_encrypted)
        return None
