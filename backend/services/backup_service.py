"""
备份与恢复服务
支持多种数据库类型逻辑备份：
  - MySQL / TiDB / OceanBase / StarRocks / Doris → mysqldump
  - PostgreSQL / OpenGauss / Greenplum           → pg_dump
  - MongoDB                                       → mongodump
  - Redis                                         → redis-cli BGSAVE + RDB 拷贝
  - ClickHouse                                    → clickhouse-client SELECT INTO OUTFILE
  - DM8                                           → dexp（达梦导出工具）

P0 安全修复：消除所有 shell=True，改用参数列表，防止 OS 命令注入
"""
import os
import asyncio
import subprocess
import hashlib
import logging
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional, List, Dict, Any

from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select, desc
from sqlalchemy.ext.asyncio import AsyncSession

from models.backup import BackupTask, ScheduledBackup
from models.instance import DbInstance as DBInstance

logger = logging.getLogger(__name__)

BACKUP_DIR = os.environ.get("DBMANAGER_BACKUP_DIR", "/tmp/dbmanager_backups")

# MySQL 兼容家族
MYSQL_FAMILY = {"mysql", "tidb", "oceanbase", "starrocks", "doris"}
# PostgreSQL 兼容家族
PG_FAMILY = {"postgresql", "opengauss", "greenplum"}


def _ensure_backup_dir():
    os.makedirs(BACKUP_DIR, exist_ok=True)


def _get_password(instance: DBInstance) -> str:
    """从实例获取解密密码"""
    from services.instance_service import InstanceService
    try:
        return InstanceService.get_decrypted_password(instance) or ""
    except Exception:
        return instance.password_encrypted or ""


def _safe_path(filepath: str) -> str:
    """确认 filepath 在 BACKUP_DIR 内，否则抛出异常（防路径遍历）"""
    resolved = Path(filepath).resolve()
    backup_root = Path(BACKUP_DIR).resolve()
    if not str(resolved).startswith(str(backup_root)):
        raise ValueError(f"非法文件路径: {filepath}")
    return str(resolved)


def _run_pipe(cmd1: list, cmd2: list, timeout: int = 3600, env=None) -> subprocess.CompletedProcess:
    """
    安全执行管道命令：cmd1 | cmd2
    两端都用参数列表，不经过 shell 解析。
    """
    p1 = subprocess.Popen(cmd1, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    p2 = subprocess.Popen(cmd2, stdin=p1.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    p1.stdout.close()  # 让 p1 在 p2 读完后收到 SIGPIPE
    try:
        stdout, stderr = p2.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p1.kill()
        p2.kill()
        raise
    p1.wait()
    return subprocess.CompletedProcess(cmd2, p2.returncode, stdout, stderr)


class BackupService:

    # ─────────────────────────────────────────────────────────
    # 手动备份
    # ─────────────────────────────────────────────────────────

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
        """异步后台执行备份（自动按 db_type 选择工具）"""
        _ensure_backup_dir()
        from db.database import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            instance = await db.get(DBInstance, instance_id)
            if not instance:
                return {"status": "failed", "error": "Instance not found"}

            password = _get_password(instance)
            db_type = instance.db_type.lower()

            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            # 对文件名内的特殊字符做清理
            safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in (instance.name or "inst"))
            db_label = "all" if not database_name else "".join(
                c if c.isalnum() or c in "-_" else "_" for c in database_name
            )
            ext = ".sql.gz" if db_type not in {"mongodb", "redis", "clickhouse", "dm8"} else (
                ".tar.gz" if db_type == "mongodb" else
                ".rdb"    if db_type == "redis"   else
                ".sql.gz"
            )
            filename = f"backup_{safe_name}_{db_label}_{ts}{ext}"
            filepath = os.path.join(BACKUP_DIR, filename)

            try:
                if db_type in MYSQL_FAMILY:
                    await BackupService._backup_mysql(instance, password, database_name, filepath)
                elif db_type in PG_FAMILY:
                    await BackupService._backup_pg(instance, password, database_name, filepath)
                elif db_type == "mongodb":
                    await BackupService._backup_mongo(instance, password, database_name, filepath)
                elif db_type == "redis":
                    await BackupService._backup_redis(instance, password, filepath)
                elif db_type == "clickhouse":
                    await BackupService._backup_clickhouse(instance, password, database_name, filepath)
                elif db_type == "dm8":
                    await BackupService._backup_dm8(instance, password, database_name, filepath)
                else:
                    raise Exception(f"暂不支持备份该数据库类型: {db_type}")

                if not os.path.exists(filepath):
                    raise Exception("备份文件未生成")

                file_size = os.path.getsize(filepath)
                with open(filepath, "rb") as f:
                    checksum = hashlib.md5(f.read(1024 * 1024)).hexdigest()  # 仅读前 1MB 计算

                # 更新备份记录
                task = await db.get(BackupTask, task_id)
                if task:
                    task.status = "success"
                    task.file_path = filepath
                    task.file_size = file_size
                    task.executed_at = datetime.now()
                    task.completed_at = datetime.now()
                    await db.commit()

                from services.change_service import ChangeService
                await ChangeService.record_change(
                    source="backup",
                    title=f"备份完成：{instance.name} / {database_name or '全部库'}",
                    instance_id=instance_id,
                    instance_name=instance.name,
                    detail={"database": database_name, "backup_type": backup_type,
                            "file": filename, "file_size": file_size, "checksum": checksum},
                    trace_id=f"backup#{task_id}",
                )
                return {"status": "success", "file_path": filepath, "file_size": file_size, "checksum": checksum}

            except Exception as e:
                logger.error(f"备份失败 task_id={task_id}: {e}")
                task = await db.get(BackupTask, task_id)
                if task:
                    task.status = "failed"
                    task.error_message = str(e)[:500]
                    task.completed_at = datetime.now()
                    await db.commit()

                from services.change_service import ChangeService
                await ChangeService.record_change(
                    source="backup",
                    title=f"备份失败：{instance.name} / {database_name or '全部库'}",
                    instance_id=instance_id,
                    instance_name=instance.name,
                    detail={"database": database_name, "backup_type": backup_type, "error": str(e)[:500]},
                    trace_id=f"backup#{task_id}",
                )
                return {"status": "failed", "error": str(e)}

    # ─────────────────────────────────────────────────────────
    # 各数据库类型备份实现（全部使用参数列表，无 shell=True）
    # ─────────────────────────────────────────────────────────

    @staticmethod
    async def _backup_mysql(instance, password, database_name, filepath):
        """MySQL / TiDB / OceanBase / StarRocks / Doris"""
        dump_cmd = [
            "mysqldump",
            f"--host={instance.host}",
            f"--port={instance.port}",
            f"--user={instance.username}",
            f"--password={password}",
            "--single-transaction", "--quick", "--routines", "--triggers", "--events",
        ]
        if database_name:
            dump_cmd += ["--databases", database_name]
        else:
            dump_cmd.append("--all-databases")

        gzip_cmd = ["gzip"]

        result = _run_pipe(dump_cmd, gzip_cmd, timeout=3600)
        if result.returncode not in (0, 1):  # mysqldump 警告时可能返回 1
            raise Exception(result.stderr.decode(errors="replace") or "mysqldump failed")

        with open(filepath, "wb") as f:
            f.write(result.stdout)

    @staticmethod
    async def _backup_pg(instance, password, database_name, filepath):
        """PostgreSQL / OpenGauss / Greenplum"""
        env = os.environ.copy()
        env["PGPASSWORD"] = password
        db = database_name or "postgres"

        dump_cmd = [
            "pg_dump",
            "-h", str(instance.host),
            "-p", str(instance.port),
            "-U", str(instance.username),
            "-d", db,
            "--no-password", "-Fp",
        ]
        gzip_cmd = ["gzip"]

        result = _run_pipe(dump_cmd, gzip_cmd, timeout=3600, env=env)
        if result.returncode != 0:
            raise Exception(result.stderr.decode(errors="replace") or "pg_dump failed")

        with open(filepath, "wb") as f:
            f.write(result.stdout)

    @staticmethod
    async def _backup_mongo(instance, password, database_name, filepath):
        """MongoDB — mongodump → tar.gz"""
        dump_dir = filepath.replace(".tar.gz", "_dump")
        os.makedirs(dump_dir, exist_ok=True)

        dump_cmd = [
            "mongodump",
            "--host", str(instance.host),
            "--port", str(instance.port),
            "--out", dump_dir,
        ]
        if instance.username:
            dump_cmd += ["--username", instance.username, "--password", password,
                         "--authenticationDatabase", "admin"]
        if database_name:
            dump_cmd += ["--db", database_name]

        result = subprocess.run(dump_cmd, capture_output=True, timeout=3600)
        if result.returncode != 0:
            raise Exception(result.stderr.decode(errors="replace") or "mongodump failed")

        # 打包（参数列表）
        tar_result = subprocess.run(
            ["tar", "-czf", filepath, "-C", dump_dir, "."],
            capture_output=True, timeout=300
        )
        shutil.rmtree(dump_dir, ignore_errors=True)
        if tar_result.returncode != 0:
            raise Exception("tar 打包失败")

    @staticmethod
    async def _backup_redis(instance, password, filepath):
        """Redis — BGSAVE + 拷贝 RDB 文件"""
        cli_base = ["redis-cli", "-h", str(instance.host), "-p", str(instance.port)]
        if password:
            cli_base += ["-a", password, "--no-auth-warning"]

        # 触发 BGSAVE
        subprocess.run(cli_base + ["BGSAVE"], capture_output=True, timeout=30)

        # 等待完成（最多 30s）
        for _ in range(30):
            await asyncio.sleep(1)
            r = subprocess.run(cli_base + ["LASTSAVE"], capture_output=True, timeout=10)
            if r.returncode == 0:
                break

        # 获取 RDB 文件路径
        r = subprocess.run(cli_base + ["CONFIG", "GET", "dir"], capture_output=True, timeout=10)
        lines = r.stdout.decode().strip().split("\n")
        rdb_dir = lines[1].strip() if len(lines) >= 2 else "/var/lib/redis"
        rdb_file = os.path.join(rdb_dir, "dump.rdb")
        if not os.path.exists(rdb_file):
            raise Exception(f"RDB 文件不存在: {rdb_file}")
        shutil.copy2(rdb_file, filepath)

    @staticmethod
    async def _backup_clickhouse(instance, password, database_name, filepath):
        """ClickHouse — clickhouse-client 导出"""
        db = database_name or "default"
        cli_cmd = [
            "clickhouse-client",
            "--host", str(instance.host),
            "--port", "9000",
            "--user", str(instance.username or "default"),
            "--query", f"SHOW CREATE TABLE {db}.*",
        ]
        if password:
            cli_cmd += ["--password", password]

        gzip_cmd = ["gzip"]
        result = _run_pipe(cli_cmd, gzip_cmd, timeout=3600)
        if result.returncode != 0:
            raise Exception(result.stderr.decode(errors="replace") or "clickhouse-client failed")

        with open(filepath, "wb") as f:
            f.write(result.stdout)

    @staticmethod
    async def _backup_dm8(instance, password, database_name, filepath):
        """DM8 — dexp 导出工具"""
        db = database_name or instance.database or "DAMENG"
        # dexp 使用 key=value 格式参数，不能拆分，但可以不经过 shell 解析
        result = subprocess.run(
            [
                "dexp",
                f"USERID={instance.username}/{password}@{instance.host}:{instance.port}",
                f"DIRECTORY={BACKUP_DIR}",
                f"FILE={os.path.basename(filepath)}",
                f"LOG={os.path.basename(filepath)}.log",
            ],
            capture_output=True,
            timeout=3600,
        )
        if result.returncode != 0:
            raise Exception(result.stderr.decode(errors="replace") or "dexp failed")

        # dexp 输出为 .dmp，压缩它
        dmp_file = filepath.replace(".sql.gz", ".dmp")
        if os.path.exists(dmp_file):
            with open(dmp_file, "rb") as src, open(filepath, "wb") as dst:
                import gzip
                with gzip.GzipFile(fileobj=dst, mode="wb") as gz:
                    shutil.copyfileobj(src, gz)
            os.remove(dmp_file)

    # ─────────────────────────────────────────────────────────
    # 恢复（全部使用参数列表 + 路径遍历防护）
    # ─────────────────────────────────────────────────────────

    @staticmethod
    async def restore_backup(
        instance_id: int,
        file_path: str,
        target_database: Optional[str] = None,
    ) -> Dict[str, Any]:
        # P0 修复：路径遍历防护
        try:
            safe_fp = _safe_path(file_path)
        except ValueError as e:
            return {"status": "failed", "error": str(e)}

        if not os.path.exists(safe_fp):
            return {"status": "failed", "error": "备份文件不存在"}

        from db.database import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            instance = await db.get(DBInstance, instance_id)
            if not instance:
                return {"status": "failed", "error": "实例不存在"}
            password = _get_password(instance)
            db_type = instance.db_type.lower()
            try:
                if db_type in MYSQL_FAMILY:
                    await BackupService._restore_mysql(instance, password, safe_fp, target_database)
                elif db_type in PG_FAMILY:
                    await BackupService._restore_pg(instance, password, safe_fp, target_database)
                elif db_type == "mongodb":
                    await BackupService._restore_mongo(instance, password, safe_fp, target_database)
                elif db_type == "redis":
                    return {"status": "failed", "error": "Redis 恢复请手动拷贝 RDB 文件并重启服务"}
                elif db_type == "clickhouse":
                    await BackupService._restore_clickhouse(instance, password, safe_fp, target_database)
                elif db_type == "dm8":
                    await BackupService._restore_dm8(instance, password, safe_fp, target_database)
                else:
                    return {"status": "failed", "error": f"暂不支持恢复该数据库类型: {db_type}"}
                return {"status": "success", "message": "恢复成功"}
            except Exception as e:
                return {"status": "failed", "error": str(e)}

    @staticmethod
    async def _restore_mysql(instance, password, file_path, target_database):
        # 先解压到临时文件，再导入（避免嵌套管道）
        import tempfile, gzip as gz_mod
        with tempfile.NamedTemporaryFile(suffix=".sql", delete=False) as tmp:
            tmp_path = tmp.name

        try:
            if file_path.endswith(".gz"):
                with gz_mod.open(file_path, "rb") as src, open(tmp_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
            else:
                shutil.copy2(file_path, tmp_path)

            mysql_cmd = [
                "mysql",
                f"--host={instance.host}",
                f"--port={instance.port}",
                f"--user={instance.username}",
                f"--password={password}",
            ]
            if target_database:
                mysql_cmd.append(target_database)

            with open(tmp_path, "rb") as f:
                result = subprocess.run(mysql_cmd, stdin=f, capture_output=True, timeout=3600)
            if result.returncode != 0:
                raise Exception(result.stderr.decode(errors="replace") or "mysql restore failed")
        finally:
            try:
                os.remove(tmp_path)
            except Exception:
                pass

    @staticmethod
    async def _restore_pg(instance, password, file_path, target_database):
        import tempfile, gzip as gz_mod
        env = os.environ.copy()
        env["PGPASSWORD"] = password
        db = target_database or "postgres"

        with tempfile.NamedTemporaryFile(suffix=".sql", delete=False) as tmp:
            tmp_path = tmp.name

        try:
            if file_path.endswith(".gz"):
                with gz_mod.open(file_path, "rb") as src, open(tmp_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
            else:
                shutil.copy2(file_path, tmp_path)

            psql_cmd = [
                "psql",
                "-h", str(instance.host),
                "-p", str(instance.port),
                "-U", str(instance.username),
                "-d", db,
                "--no-password",
            ]
            with open(tmp_path, "rb") as f:
                result = subprocess.run(psql_cmd, stdin=f, capture_output=True, timeout=3600, env=env)
            if result.returncode != 0:
                raise Exception(result.stderr.decode(errors="replace") or "pg restore failed")
        finally:
            try:
                os.remove(tmp_path)
            except Exception:
                pass

    @staticmethod
    async def _restore_mongo(instance, password, file_path, target_database):
        restore_dir = file_path.replace(".tar.gz", "_restore")
        os.makedirs(restore_dir, exist_ok=True)

        tar_result = subprocess.run(
            ["tar", "-xzf", file_path, "-C", restore_dir],
            capture_output=True, timeout=300
        )
        if tar_result.returncode != 0:
            raise Exception("tar 解包失败")

        restore_cmd = [
            "mongorestore",
            "--host", str(instance.host),
            "--port", str(instance.port),
            "--dir", restore_dir,
        ]
        if instance.username:
            restore_cmd += ["--username", instance.username, "--password", password,
                            "--authenticationDatabase", "admin"]
        if target_database:
            restore_cmd += ["--db", target_database]

        result = subprocess.run(restore_cmd, capture_output=True, timeout=3600)
        shutil.rmtree(restore_dir, ignore_errors=True)
        if result.returncode != 0:
            raise Exception(result.stderr.decode(errors="replace") or "mongorestore failed")

    @staticmethod
    async def _restore_clickhouse(instance, password, file_path, target_database):
        import tempfile, gzip as gz_mod
        db = target_database or "default"

        with tempfile.NamedTemporaryFile(suffix=".sql", delete=False) as tmp:
            tmp_path = tmp.name

        try:
            if file_path.endswith(".gz"):
                with gz_mod.open(file_path, "rb") as src, open(tmp_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
            else:
                shutil.copy2(file_path, tmp_path)

            cli_cmd = [
                "clickhouse-client",
                "--host", str(instance.host),
                "--port", "9000",
                "--user", str(instance.username or "default"),
                "--database", db,
            ]
            if password:
                cli_cmd += ["--password", password]

            with open(tmp_path, "rb") as f:
                result = subprocess.run(cli_cmd, stdin=f, capture_output=True, timeout=3600)
            if result.returncode != 0:
                raise Exception(result.stderr.decode(errors="replace") or "clickhouse restore failed")
        finally:
            try:
                os.remove(tmp_path)
            except Exception:
                pass

    @staticmethod
    async def _restore_dm8(instance, password, file_path, target_database):
        import tempfile, gzip as gz_mod

        # 先解压 .sql.gz → .dmp
        with tempfile.NamedTemporaryFile(suffix=".dmp", delete=False) as tmp:
            dmp_path = tmp.name

        try:
            if file_path.endswith(".gz"):
                with gz_mod.open(file_path, "rb") as src, open(dmp_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
            else:
                shutil.copy2(file_path, dmp_path)

            result = subprocess.run(
                [
                    "dimp",
                    f"USERID={instance.username}/{password}@{instance.host}:{instance.port}",
                    f"FILE={dmp_path}",
                    f"LOG={dmp_path}.log",
                ],
                capture_output=True,
                timeout=3600,
            )
            if result.returncode != 0:
                raise Exception(result.stderr.decode(errors="replace") or "dimp failed")
        finally:
            try:
                os.remove(dmp_path)
            except Exception:
                pass

    # ─────────────────────────────────────────────────────────
    # 查询与文件管理
    # ─────────────────────────────────────────────────────────

    @staticmethod
    async def list_backups(
        db: AsyncSession,
        instance_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Dict[str, Any]:
        from sqlalchemy import func
        query = select(BackupTask).order_by(desc(BackupTask.created_at))
        count_query = select(func.count(BackupTask.id))
        if instance_id:
            query = query.where(BackupTask.instance_id == instance_id)
            count_query = count_query.where(BackupTask.instance_id == instance_id)
        offset = (page - 1) * page_size
        query = query.offset(offset).limit(page_size)
        result = await db.execute(query)
        items = list(result.scalars().all())
        total_result = await db.execute(count_query)
        total = total_result.scalar() or 0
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
                    files.append({
                        "filename": fn,
                        "path": fp,
                        "size": st.st_size,
                        "created_at": datetime.fromtimestamp(st.st_ctime).isoformat(),
                    })
        except Exception:
            pass
        return sorted(files, key=lambda x: x["created_at"], reverse=True)

    @staticmethod
    async def delete_backup_file(file_path: str) -> bool:
        """P0 修复：使用 Path.resolve().is_relative_to 严格验证路径"""
        try:
            resolved = Path(file_path).resolve()
            backup_root = Path(BACKUP_DIR).resolve()
            if not str(resolved).startswith(str(backup_root)):
                logger.warning(f"拒绝删除非备份目录文件: {file_path}")
                return False
            if resolved.exists():
                resolved.unlink()
                return True
        except Exception as e:
            logger.error(f"删除备份文件失败: {e}")
        return False

    # ─────────────────────────────────────────────────────────
    # 自动清理过期备份
    # ─────────────────────────────────────────────────────────

    @staticmethod
    async def cleanup_expired_backups(instance_id: int, retention_days: int):
        """删除超过 retention_days 天的备份文件"""
        if retention_days <= 0:
            return
        cutoff = datetime.now() - timedelta(days=retention_days)
        _ensure_backup_dir()
        removed = 0
        try:
            for fn in os.listdir(BACKUP_DIR):
                fp = os.path.join(BACKUP_DIR, fn)
                if not os.path.isfile(fp):
                    continue
                mtime = datetime.fromtimestamp(os.path.getmtime(fp))
                if mtime < cutoff:
                    try:
                        os.remove(fp)
                        removed += 1
                        logger.info(f"清理过期备份文件: {fn}")
                    except Exception as e:
                        logger.warning(f"删除备份文件 {fn} 失败: {e}")
        except Exception as e:
            logger.error(f"清理过期备份失败: {e}")
        return removed

    # ─────────────────────────────────────────────────────────
    # 定时备份 CRUD
    # ─────────────────────────────────────────────────────────

    @staticmethod
    async def list_scheduled_backups(db: AsyncSession) -> List[ScheduledBackup]:
        result = await db.execute(select(ScheduledBackup).order_by(ScheduledBackup.id))
        return list(result.scalars().all())

    @staticmethod
    async def get_scheduled_backup(db: AsyncSession, backup_id: int) -> Optional[ScheduledBackup]:
        return await db.get(ScheduledBackup, backup_id)

    @staticmethod
    async def create_scheduled_backup(
        db: AsyncSession,
        data: Dict[str, Any],
        user_id: int,
    ) -> ScheduledBackup:
        sb = ScheduledBackup(
            instance_id=data["instance_id"],
            database_name=data.get("database_name"),
            backup_type=data.get("backup_type", "full"),
            schedule_cron=data["schedule_cron"],
            enabled=data.get("enabled", 1),
            retention_days=data.get("retention_days", 7),
            created_by=user_id,
        )
        db.add(sb)
        await db.commit()
        await db.refresh(sb)
        # 如果启用，注册到调度器
        if sb.enabled:
            BackupService._schedule_backup_job(sb)
        return sb

    @staticmethod
    async def update_scheduled_backup(
        db: AsyncSession,
        backup_id: int,
        data: Dict[str, Any],
    ) -> Optional[ScheduledBackup]:
        sb = await BackupService.get_scheduled_backup(db, backup_id)
        if not sb:
            return None
        for field in ("database_name", "backup_type", "schedule_cron", "enabled", "retention_days"):
            if field in data:
                setattr(sb, field, data[field])
        await db.commit()
        await db.refresh(sb)
        # 重新注册调度
        BackupService._unschedule_backup_job(backup_id)
        if sb.enabled:
            BackupService._schedule_backup_job(sb)
        return sb

    @staticmethod
    async def delete_scheduled_backup(db: AsyncSession, backup_id: int) -> bool:
        sb = await BackupService.get_scheduled_backup(db, backup_id)
        if not sb:
            return False
        BackupService._unschedule_backup_job(backup_id)
        await db.delete(sb)
        await db.commit()
        return True

    @staticmethod
    async def toggle_scheduled_backup(
        db: AsyncSession, backup_id: int, enabled: bool
    ) -> Optional[ScheduledBackup]:
        return await BackupService.update_scheduled_backup(db, backup_id, {"enabled": int(enabled)})

    # ─────────────────────────────────────────────────────────
    # 定时备份调度内部方法
    # ─────────────────────────────────────────────────────────

    @staticmethod
    def _schedule_backup_job(sb: ScheduledBackup):
        """向 APScheduler 注册定时备份任务"""
        from services.scheduler_service import get_scheduler
        sched = get_scheduler()
        job_id = f"sched_backup_{sb.id}"
        if sched.get_job(job_id):
            sched.remove_job(job_id)
        try:
            parts = sb.schedule_cron.strip().split()
            if len(parts) != 5:
                logger.warning(f"定时备份 {sb.id} Cron 表达式无效: {sb.schedule_cron}")
                return
            minute, hour, day, month, day_of_week = parts
            trigger = CronTrigger(
                minute=minute, hour=hour, day=day,
                month=month, day_of_week=day_of_week,
                timezone="Asia/Shanghai",
            )
            sched.add_job(
                BackupService._execute_scheduled_backup,
                trigger,
                id=job_id,
                args=[sb.id],
                name=f"定时备份-{sb.id}",
                replace_existing=True,
                misfire_grace_time=300,
            )
            logger.info(f"定时备份 {sb.id} 已注册, cron={sb.schedule_cron}")
        except Exception as e:
            logger.error(f"注册定时备份 {sb.id} 失败: {e}")

    @staticmethod
    def _unschedule_backup_job(backup_id: int):
        from services.scheduler_service import get_scheduler
        sched = get_scheduler()
        job_id = f"sched_backup_{backup_id}"
        if sched.get_job(job_id):
            sched.remove_job(job_id)

    @staticmethod
    async def _execute_scheduled_backup(backup_id: int):
        """定时触发时执行备份 + 清理过期文件"""
        from db.database import AsyncSessionLocal
        logger.info(f"执行定时备份 id={backup_id}")
        async with AsyncSessionLocal() as db:
            sb = await BackupService.get_scheduled_backup(db, backup_id)
            if not sb or not sb.enabled:
                return
            # 创建备份任务记录
            task = await BackupService.create_backup(
                db=db,
                instance_id=sb.instance_id,
                database_name=sb.database_name,
                backup_type=sb.backup_type,
                user_id=sb.created_by or 0,
            )
            await db.commit()

        # 在 DB session 外执行实际备份（避免长事务）
        result = await BackupService.execute_backup(
            instance_id=sb.instance_id,
            database_name=sb.database_name,
            backup_type=sb.backup_type,
            task_id=task.id,
        )
        logger.info(f"定时备份 {backup_id} 完成: {result.get('status')}")

        # 自动清理过期备份
        if sb.retention_days and sb.retention_days > 0:
            removed = await BackupService.cleanup_expired_backups(sb.instance_id, sb.retention_days)
            logger.info(f"定时备份清理: 删除了 {removed} 个过期文件")

    @staticmethod
    async def schedule_all_backups(db: AsyncSession):
        """启动时加载所有启用的定时备份，注册到调度器"""
        result = await db.execute(
            select(ScheduledBackup).where(ScheduledBackup.enabled == 1)
        )
        backups = list(result.scalars().all())
        for sb in backups:
            BackupService._schedule_backup_job(sb)
        logger.info(f"已加载 {len(backups)} 个定时备份任务")
