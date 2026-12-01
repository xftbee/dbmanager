from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete
from typing import Dict, Optional, List
import json
from datetime import datetime

from models.permission import InstancePermission, UserInstanceAccess
from models.user import User
from schemas.permission import PermissionCreate, PermissionUpdate
from services import sql_scope


class PermissionService:
    @staticmethod
    async def create_permission(db: AsyncSession, data: PermissionCreate, user_id: int) -> InstancePermission:
        """创建权限申请"""
        # 表级/列级范围在这里就归一化：非法输入直接 ValueError，
        # 不能等到审批通过再发现 —— 那时申请人已经等了一轮。
        scope = sql_scope.normalize_scope(getattr(data, "table_scope", None))
        # 行过滤同样在入口校验：条件里带 `;` 或注释符会把语句拆坏，
        # 必须在提交时就拒，不能等到查询时才炸。
        # 允许与库级范围共存：`{"*": "tenant_id = 7"}` 是租户隔离的常见写法。
        row_filter = sql_scope.normalize_row_filter(getattr(data, "row_filter", None))
        permission = InstancePermission(
            user_id=user_id,
            instance_id=data.instance_id,
            databases=json.dumps(data.databases),
            permission_type=data.permission_type,
            table_scope=json.dumps(scope) if scope is not None else None,
            row_filter=json.dumps(row_filter) if row_filter is not None else None,
            reason=data.reason,
            status="pending"
        )
        db.add(permission)
        await db.flush()
        await db.refresh(permission)
        return permission

    @staticmethod
    async def get_pending_permissions(db: AsyncSession) -> List[InstancePermission]:
        """获取待审批的权限申请"""
        result = await db.execute(
            select(InstancePermission)
            .where(InstancePermission.status == "pending")
            .order_by(InstancePermission.created_at.desc())
        )
        return list(result.scalars().all())

    @staticmethod
    async def get_user_permissions(db: AsyncSession, user_id: int) -> List[InstancePermission]:
        """获取用户自己的权限申请"""
        result = await db.execute(
            select(InstancePermission)
            .where(InstancePermission.user_id == user_id)
            .order_by(InstancePermission.created_at.desc())
        )
        return list(result.scalars().all())

    @staticmethod
    async def approve_permission(
        db: AsyncSession, 
        permission_id: int, 
        approver_id: int,
        update_data: PermissionUpdate
    ) -> Optional[InstancePermission]:
        """审批权限申请"""
        result = await db.execute(
            select(InstancePermission).where(InstancePermission.id == permission_id)
        )
        permission = result.scalar_one_or_none()
        
        if not permission:
            return None
        
        permission.status = update_data.status
        permission.approved_by = approver_id
        permission.approved_at = datetime.utcnow()
        
        if update_data.status == "rejected" and update_data.reject_reason:
            permission.reject_reason = update_data.reject_reason
        elif update_data.status == "approved":
            # 创建用户访问权限
            access = UserInstanceAccess(
                user_id=permission.user_id,
                instance_id=permission.instance_id,
                databases=permission.databases,
                permission_type=permission.permission_type,
                # 审批可以把范围收紧：审批时传了 table_scope 就用审批人的，
                # 否则沿用申请单。只允许收紧不允许放宽的语义在 endpoint 里校验。
                table_scope=(json.dumps(sql_scope.normalize_scope(update_data.table_scope))
                             if getattr(update_data, "table_scope", None) is not None
                             else permission.table_scope),
                # 行过滤同理：审批人可以替申请人加/改条件（只能更严），
                # 不传就沿用申请单。
                row_filter=(json.dumps(sql_scope.normalize_row_filter(update_data.row_filter))
                            if getattr(update_data, "row_filter", None) is not None
                            else permission.row_filter),
                from_permission_id=permission.id,
                granted_by=approver_id
            )
            db.add(access)
        
        await db.flush()
        await db.refresh(permission)
        return permission

    @staticmethod
    async def get_user_access_list(db: AsyncSession, user_id: int) -> List[UserInstanceAccess]:
        """获取用户已获得的权限列表"""
        result = await db.execute(
            select(UserInstanceAccess)
            .where(UserInstanceAccess.user_id == user_id)
            .order_by(UserInstanceAccess.granted_at.desc())
        )
        return list(result.scalars().all())

    @staticmethod
    async def get_all_access(db: AsyncSession) -> List[UserInstanceAccess]:
        """获取所有用户权限（管理员用）"""
        result = await db.execute(
            select(UserInstanceAccess).order_by(UserInstanceAccess.granted_at.desc())
        )
        return list(result.scalars().all())

    @staticmethod
    async def revoke_access(db: AsyncSession, access_id: int, revoker_id: int) -> bool:
        """撤销用户访问权限"""
        result = await db.execute(
            select(UserInstanceAccess).where(UserInstanceAccess.id == access_id)
        )
        access = result.scalar_one_or_none()
        
        if not access:
            return False
        
        await db.delete(access)
        return True

    @staticmethod
    async def check_user_access(db: AsyncSession, user_id: int, instance_id: int, database: Optional[str] = None) -> bool:
        """
        检查用户是否有访问某个数据库的权限。

        `database` 省略时退化为实例级校验（该实例下任一库有权限即通过），
        用于 RCA / 容量 / 告警等只到实例粒度的场景。
        """
        result = await db.execute(
            select(UserInstanceAccess).where(
                UserInstanceAccess.user_id == user_id,
                UserInstanceAccess.instance_id == instance_id
            )
        )
        accesses = result.scalars().all()

        for access in accesses:
            dbs = json.loads(access.databases)
            if database is None or database in dbs:
                return True

        return False

    @staticmethod
    async def check_instance_access(db: AsyncSession, user_id: int, instance_id: int) -> bool:
        """检查用户对某实例是否有任意库的访问权限（不限定 database）"""
        result = await db.execute(
            select(UserInstanceAccess.id).where(
                UserInstanceAccess.user_id == user_id,
                UserInstanceAccess.instance_id == instance_id,
            ).limit(1)
        )
        return result.first() is not None

    @staticmethod
    async def get_accessible_instance_ids(db: AsyncSession, user_id: int) -> List[int]:
        """获取用户有权限的全部实例 ID（用于列表过滤）"""
        result = await db.execute(
            select(UserInstanceAccess.instance_id).where(UserInstanceAccess.user_id == user_id)
        )
        return sorted({int(r) for r in result.scalars().all()})

    @staticmethod
    async def check_user_write_access(db: AsyncSession, user_id: int, instance_id: int, database: str) -> bool:
        """
        检查用户是否有对某个数据库的**写**权限。

        read 权限只能读，write 权限才能执行 INSERT/UPDATE/DELETE/DDL。
        """
        result = await db.execute(
            select(UserInstanceAccess).where(
                UserInstanceAccess.user_id == user_id,
                UserInstanceAccess.instance_id == instance_id
            )
        )
        accesses = result.scalars().all()

        for access in accesses:
            dbs = json.loads(access.databases)
            if database in dbs and str(access.permission_type or "read").lower() == "write":
                return True

        return False

    @staticmethod
    def parse_scope(raw) -> Optional[Dict[str, object]]:
        """解析库里存的 scope。`None` = 库级授权（全表全列）。

        存坏了返回 `{}`（一张表都不给）而不是 `None`（全放行）：
        数据损坏时权限必须往紧了收，否则一个乱码字段就等于超级权限。
        """
        if raw is None:
            return None
        if isinstance(raw, dict):
            return raw
        try:
            val = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        if val is None:
            return None
        return val if isinstance(val, dict) else {}

    @staticmethod
    async def get_effective_scope(
        db: AsyncSession, user_id: int, instance_id: int, database: Optional[str] = None
    ) -> Optional[Dict[str, object]]:
        """该用户在该库上的合并授权范围。

        返回 `None` 表示存在库级授权（全表全列），不必做表/列判定；
        返回 `{}` 表示没有可用授权（拒绝一切表）；否则是逐表列清单。
        多条授权取**并集**：权限是累加的，一条只给了 a 表、另一条只给了 b 表，
        合起来就是两张表都能碰。
        """
        result = await db.execute(
            select(UserInstanceAccess).where(
                UserInstanceAccess.user_id == user_id,
                UserInstanceAccess.instance_id == instance_id,
            )
        )
        accesses = result.scalars().all()

        merged: Dict[str, object] = {}
        matched = False
        for access in accesses:
            try:
                dbs = json.loads(access.databases)
            except (TypeError, ValueError):
                continue
            if database is not None and database not in dbs:
                continue
            matched = True
            scope = PermissionService.parse_scope(access.table_scope)
            if scope is None:
                # 有一条库级授权就是全放行，后续不必再看
                return None
            for table, cols in scope.items():
                if not isinstance(cols, list):
                    merged[table] = "*"          # 全列，覆盖更细的列授权
                elif merged.get(table) == "*":
                    continue                      # 已被全列覆盖
                elif table in merged:
                    merged[table] = sorted(set(merged[table]) | set(cols))
                else:
                    merged[table] = cols
        return merged if matched else {}

    @staticmethod
    async def check_sql_scope(
        db: AsyncSession, user_id: int, instance_id: int,
        database: Optional[str], sql: str,
    ) -> "sql_scope.ScopeDecision":
        """按表级/列级授权判定这条 SQL 能不能跑。"""
        scope = await PermissionService.get_effective_scope(
            db, user_id, instance_id, database
        )
        if scope is None:
            return sql_scope.ScopeDecision(True)
        return sql_scope.check_scope(scope, sql_scope.extract(sql))

    @staticmethod
    def parse_row_filter(raw) -> Optional[Dict[str, str]]:
        """解析库里存的行过滤配置。

        与 `parse_scope` 的失败方向**相反**：scope 存坏了返回 `{}`（表越少越安全），
        行过滤存坏了不能返回 `{}` —— 那等于「不过滤」，一个乱码字段就把行限制放开了。
        所以这里直接抛 `RowFilterError`，由调用点转成 403，宁可挡住也不静默放行。
        """
        if raw is None:
            return None
        if isinstance(raw, dict):
            return sql_scope.normalize_row_filter(raw)
        try:
            val = json.loads(raw)
        except (TypeError, ValueError):
            raise sql_scope.RowFilterError("行过滤配置不是合法 JSON，权限已失效，请联系管理员")
        return sql_scope.normalize_row_filter(val)

    @staticmethod
    async def get_effective_row_filters(
        db: AsyncSession, user_id: int, instance_id: int,
        database: Optional[str], tables,
    ) -> Dict[str, str]:
        """这些表各自的合并行过滤谓词；不在返回值里的表 = 不限行。

        合并口径跟表/列授权一致 —— **取并集**。并集放到行过滤上就是
        「只要有一条授权允许看全部行，这张表就不该被过滤」：把两条授权的
        过滤条件 AND 起来会让权限越加越少，那是错的。
        """
        result = await db.execute(
            select(UserInstanceAccess).where(
                UserInstanceAccess.user_id == user_id,
                UserInstanceAccess.instance_id == instance_id,
            )
        )
        accesses = result.scalars().all()

        merged: Dict[str, str] = {}
        for t in tables:
            exprs: List[str] = []
            unrestricted = False
            for access in accesses:
                try:
                    dbs = json.loads(access.databases)
                except (TypeError, ValueError):
                    continue
                if database is not None and database not in dbs:
                    continue
                scope = PermissionService.parse_scope(access.table_scope)
                if scope is not None and "*" not in scope and t not in scope:
                    continue          # 这条授权根本不含该表
                rf = PermissionService.parse_row_filter(access.row_filter)
                if rf is None:
                    unrestricted = True       # 该表有一条不限行的授权
                    break
                expr = rf.get(t) or rf.get("*")
                if not expr:
                    unrestricted = True       # 覆盖了该表却没给谓词 = 不限行
                    break
                exprs.append(expr)
            if unrestricted or not exprs:
                continue
            merged[t] = (" OR ".join(f"({e})" for e in exprs)
                         if len(exprs) > 1 else exprs[0])
        return merged

    @staticmethod
    async def check_and_rewrite(
        db: AsyncSession, user_id: int, instance_id: int,
        database: Optional[str], sql: str,
    ) -> "sql_scope.ScopeDecision":
        """表/列判定 + 行过滤注入，返回**实际要执行的 SQL**。

        调用方必须执行 `decision.sql`，不能用原始 SQL —— 否则行过滤形同虚设，
        而且这种失误不会报错，只会静默漏数据。
        """
        scope = await PermissionService.get_effective_scope(
            db, user_id, instance_id, database
        )
        refs = sql_scope.extract(sql)

        # scope 为 None（库级授权）只说明「表不用判」，不代表「行不用过滤」：
        # 租户隔离场景就是全表 + `tenant_id = 7`。所以这里不能直接 return。
        if scope is not None:
            decision = sql_scope.check_scope(scope, refs)
            if not decision.allowed:
                return decision

        filters = await PermissionService.get_effective_row_filters(
            db, user_id, instance_id, database, refs.tables
        )
        if not filters:
            return sql_scope.ScopeDecision(True, sql=sql)

        rewritten = sql_scope.apply_row_filters(sql, refs, filters)
        if rewritten.blocked:
            return sql_scope.ScopeDecision(
                False, rewritten.blocked, tables=set(refs.tables),
                code="ROW_FILTER_BLOCKED",
            )
        return sql_scope.ScopeDecision(
            True, sql=rewritten.sql, applied=rewritten.applied
        )

    @staticmethod
    async def delete_user_access(db: AsyncSession, user_id: int, instance_id: int) -> bool:
        """删除用户对某个实例的所有权限"""
        await db.execute(
            delete(UserInstanceAccess).where(
                UserInstanceAccess.user_id == user_id,
                UserInstanceAccess.instance_id == instance_id
            )
        )
        return True
