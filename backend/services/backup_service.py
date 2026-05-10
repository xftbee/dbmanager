"""
备份与恢复服务
支持 MySQL mysqldump 逻辑备份
"""
import os
import asyncio
import subprocess
import hashlib
from datetime import datetime
from typing import Optional, List, Dict, Any
from sqlalchemy import select, desc
from sqlalchemy.ext.asyncio import AsyncSession

from models.backup import BackupTask, ScheduledBackup
from models.instance import DBInstance
from services.mysql_executor import MySQLExecutor
from api.v1.endpoints.login import get_password_from_instance


BACKUP_DIR = os.environ.get("DBMANAGER_BACKUP_DIR", "/tmp/dbmanager_backups")


def _ensure_backup_dir():
    os.makedirs(BACKUP_DIR, exist_ok=True)


class BackupService:

    @staticmethod
    async def create_backup(
        db: AsyncSession,
        instance_id: int,
        database_name: Optional[str],
        backup_type: str,
        user_id: int,
    ) -> BackupTask:
        task = BackupTask(
            instance_id=instance_id,
            database_name=database_name,
            backup_type=backup_type,
            status="pending",
            created_by=user_id,
        )
        db.add(task)
        await db.flush()
        return task

    @staticmethod
    async def execute_backup(
        instance_id: int,
        database_name: Optional[str],
        backup_type: str,
        task_id: int,
    ) -> Dict[str, Any]:
        _ensure_backup_dir()
        from database import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            instance = await db.get(DBInstance, instance_id)
            if not instance:
                return {"status": "failed", "error": "Instance not found"}
            password = get_password_from_instance(instance, db)
            if not password:
                return {"status": "failed", "error": "Cannot get password"}
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            db_name = database_name or "all_databases"
            safe_name = db_name.replace("/", "_").replace("\\", "_")
            filename = f"backup_{instance.name}_{safe_name}_{ts}.sql.gz"
            filepath = os.path.join(BACKUP_DIR, filename)
            try:
                dump_cmd = [
                    "mysqldump",
                    f"--host={instance.host}",
                    f"--port={instance.port}",
                    f"--user={instance.username}",
                    f"--password={password}",
                    "--single-transaction", "--quick",
                    "--routines", "--triggers", "--events",
                ]
                if database_name:
                    dump_cmd.append(f"--databases {database_name}")
                else:
                    dump_cmd.append("--all-databases")
                gzip_cmd = f"gzip > {filepath}"
                full_cmd = " ".join(dump_cmd) + " 2>/dev/null | " + gzip_cmd
                result = subprocess.run(full_cmd, shell=True, capture_output=True, timeout=3600)
                if result.returncode != 0:
                    raise Exception(result.stderr.decode() or "dump failed")
                if not os.path.exists(filepath):
                    raise Exception("backup file not created")
                file_size = os.path.getsize(filepath)
                checksum = hashlib.md5(open(filepath, "rb").read()).hexdigest()
                task = await db.get(BackupTask, task_id)
                if task:
                    task.status = "success"
                    task.file_path = filepath
                    task.file_size = file_size
                    task.executed_at = datetime.now()
                    task.completed_at = datetime.now()
                    await db.commit()
                return {"status": "success", "file_path": filepath, "file_size": file_size, "checksum": checksum}
            except Exception as e:
                task = await db.get(BackupTask, task_id)
                if task:
                    task.status = "failed"
                    task.error_message = str(e)
                    task.completed_at = datetime.now()
                    await db.commit()
                return {"status": "failed", "error": str(e)}

    @staticmethod
    async def restore_backup(
        instance_id: int,
        file_path: str,
        target_database: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not os.path.exists(file_path):
            return {"status": "failed", "error": "Backup file not found"}
        from database import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            instance = await db.get(DBInstance, instance_id)
            if not instance:
                return {"status": "failed", "error": "Instance not found"}
            password = get_password_from_instance(instance, db)
            try:
                decompress = f"gunzip -c {file_path}" if file_path.endswith(".gz") else f"cat {file_path}"
                mysql_cmd = [
                    "mysql",
                    f"--host={instance.host}",
                    f"--port={instance.port}",
                    f"--user={instance.username}",
                    f"--password={password}",
                ]
                full_cmd = decompress + " | " + " ".join(mysql_cmd)
                result = subprocess.run(full_cmd, shell=True, capture_output=True, timeout=3600)
                if result.returncode != 0:
                    raise Exception(result.stderr.decode() or "restore failed")
                return {"status": "success", "message": "Restore success"}
            except Exception as e:
                return {"status": "failed", "error": str(e)}

    @staticmethod
    async def list_backups(
        db: AsyncSession,
        instance_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        query = select(BackupTask).order_by(desc(BackupTask.created_at))
        if instance_id:
            query = query.where(BackupTask.instance_id == instance_id)
        offset = (page - 1) * page_size
        query = query.offset(offset).limit(page_size)
        result = await db.execute(query)
        items = list(result.scalars().all())
        count_result = await db.execute(select(BackupTask.id))
        total = len(list(count_result.scalars().all()))
        return {"items": items, "total": total, "page": page, "page_size": page_size}

    @staticmethod
    async def get_backup_files(instance_id: int) -> List[Dict[str, Any]]:
        _ensure_backup_dir()
        files = []
        try:
            for fn in os.listdir(BACKUP_DIR):
                fp = os.path.join(BACKUP_DIR, fn)
                if os.path.isfile(fp):
                    st = os.stat(fp)
                    files.append({"filename": fn, "path": fp, "size": st.st_size, "created_at": datetime.fromtimestamp(st.st_ctime).isoformat()})
        except Exception:
            pass
        return sorted(files, key=lambda x: x["created_at"], reverse=True)

    @staticmethod
    async def delete_backup_file(file_path: str) -> bool:
        try:
            if os.path.exists(file_path) and BACKUP_DIR in file_path:
                os.remove(file_path)
                return True
        except Exception:
            pass
        return False
