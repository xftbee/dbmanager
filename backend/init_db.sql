-- DBManager 数据库初始化脚本
-- 生成时间: 2026-05-10
-- 基于 SQLAlchemy ORM 模型定义
-- 使用前请先创建数据库: CREATE DATABASE dbmanager DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
-- 使用方式: mysql -u root -p dbmanager < init_db.sql

SET NAMES utf8mb4;
SET FOREIGN_KEY_CHECKS = 0;

-- ----------------------------
-- Table: users (用户表)
-- ----------------------------
DROP TABLE IF EXISTS `users`;
CREATE TABLE `users` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `username` VARCHAR(50) NOT NULL UNIQUE COMMENT '用户名',
  `email` VARCHAR(100) NOT NULL UNIQUE COMMENT '邮箱',
  `hashed_password` VARCHAR(200) NOT NULL COMMENT '密码哈希',
  `full_name` VARCHAR(100) COMMENT '姓名',
  `role` VARCHAR(20) DEFAULT 'user' COMMENT '角色: admin/user/readonly',
  `is_active` TINYINT(1) DEFAULT 1 COMMENT '是否激活',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` DATETIME DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  `last_login` DATETIME DEFAULT NULL COMMENT '最后登录时间',
  INDEX `idx_username` (`username`),
  INDEX `idx_email` (`email`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='用户表';

-- 插入默认管理员账号 (密码: Admin@123456)
-- 密码使用 PBKDF2-SHA256 计算
INSERT INTO `users` (`username`, `email`, `hashed_password`, `full_name`, `role`, `is_active`) VALUES
('admin', 'admin@dbmanager.com', 'pbkdf2_sha256$600000$SHA256$e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855', '系统管理员', 'admin', 1);

-- ----------------------------
-- Table: db_instances (数据库实例主表)
-- ----------------------------
DROP TABLE IF EXISTS `db_instances`;
CREATE TABLE `db_instances` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `name` VARCHAR(100) NOT NULL COMMENT '实例名称',
  `db_type` VARCHAR(20) NOT NULL COMMENT '数据库类型: mysql/postgresql/mongodb/redis/clickhouse/starrocks/tidb/oceanbase/opengauss/greenplum/dm8/oracle',
  `host` VARCHAR(255) NOT NULL COMMENT '主机地址',
  `port` INT NOT NULL COMMENT '端口',
  `database` VARCHAR(100) COMMENT '默认连接数据库',
  `username` VARCHAR(100) COMMENT '用户名',
  `password_encrypted` TEXT COMMENT '加密密码',
  `description` TEXT COMMENT '描述',
  `color` VARCHAR(20) DEFAULT '#1E90FF' COMMENT '颜色标记',
  `group_name` VARCHAR(50) COMMENT '分组名称',
  `limit` INT DEFAULT 200 COMMENT '默认返回记录数',
  `is_favorite` TINYINT(1) DEFAULT 0 COMMENT '是否收藏',
  `metadata_loaded` TINYINT(1) DEFAULT 0 COMMENT '元数据是否已加载',
  `metadata_loaded_at` DATETIME DEFAULT NULL COMMENT '元数据加载时间',
  `created_by` INT NOT NULL COMMENT '创建人ID',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` DATETIME DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  `extra_options` TEXT COMMENT '额外配置(JSON)',
  INDEX `idx_name` (`name`),
  INDEX `idx_db_type` (`db_type`),
  INDEX `idx_created_by` (`created_by`),
  CONSTRAINT `fk_db_instances_created_by` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='数据库实例';

-- ----------------------------
-- Table: instance_databases (实例中的数据库)
-- ----------------------------
DROP TABLE IF EXISTS `instance_databases`;
CREATE TABLE `instance_databases` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `instance_id` INT NOT NULL COMMENT '实例ID',
  `name` VARCHAR(100) NOT NULL COMMENT '数据库名称',
  `charset` VARCHAR(50) COMMENT '字符集',
  `row_count` INT COMMENT '表数量',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  INDEX `idx_instance_id` (`instance_id`),
  CONSTRAINT `fk_instance_databases_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='实例中的数据库';

-- ----------------------------
-- Table: instance_tables (数据库中的表)
-- ----------------------------
DROP TABLE IF EXISTS `instance_tables`;
CREATE TABLE `instance_tables` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `database_id` INT NOT NULL COMMENT '数据库ID',
  `name` VARCHAR(100) NOT NULL COMMENT '表名称',
  `engine` VARCHAR(50) COMMENT '存储引擎',
  `row_count` INT COMMENT '行数',
  `data_length` BIGINT COMMENT '数据大小(字节)',
  `index_length` BIGINT COMMENT '索引大小(字节)',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  INDEX `idx_database_id` (`database_id`),
  CONSTRAINT `fk_instance_tables_database` FOREIGN KEY (`database_id`) REFERENCES `instance_databases` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='数据库中的表';

-- ----------------------------
-- Table: db_connections (连接管理-旧版兼容)
-- ----------------------------
DROP TABLE IF EXISTS `db_connections`;
CREATE TABLE `db_connections` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `name` VARCHAR(100) NOT NULL COMMENT '连接名称',
  `db_type` VARCHAR(20) NOT NULL COMMENT '数据库类型',
  `host` VARCHAR(255) NOT NULL COMMENT '主机地址',
  `port` INT NOT NULL COMMENT '端口',
  `database` VARCHAR(100) COMMENT '默认数据库',
  `username` VARCHAR(100) COMMENT '用户名',
  `password_encrypted` TEXT COMMENT '加密密码',
  `description` TEXT COMMENT '描述',
  `color` VARCHAR(20) DEFAULT '#1E90FF' COMMENT '颜色标记',
  `group_name` VARCHAR(50) COMMENT '分组名称',
  `limit` INT DEFAULT 200 COMMENT '默认返回记录数',
  `is_favorite` TINYINT(1) DEFAULT 0 COMMENT '是否收藏',
  `created_by` INT NOT NULL COMMENT '创建人ID',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` DATETIME DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  `extra_options` TEXT COMMENT '额外配置(JSON)',
  INDEX `idx_name` (`name`),
  INDEX `idx_db_type` (`db_type`),
  INDEX `idx_created_by` (`created_by`),
  CONSTRAINT `fk_db_connections_created_by` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='连接管理(旧版)';

-- ----------------------------
-- Table: audit_logs (审计日志)
-- ----------------------------
DROP TABLE IF EXISTS `audit_logs`;
CREATE TABLE `audit_logs` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `user_id` INT NOT NULL COMMENT '用户ID',
  `username` VARCHAR(50) NOT NULL COMMENT '用户名',
  `action_type` VARCHAR(30) NOT NULL DEFAULT 'query' COMMENT '操作类型: login/logout/query/export/import/schema_view',
  `connection_id` INT COMMENT '连接ID',
  `connection_name` VARCHAR(100) COMMENT '连接名称',
  `db_type` VARCHAR(20) COMMENT '数据库类型',
  `database_name` VARCHAR(100) COMMENT '数据库名称',
  `sql_text` TEXT COMMENT 'SQL语句',
  `sql_type` VARCHAR(20) COMMENT 'SQL类型: SELECT/INSERT/UPDATE/DELETE',
  `execution_time_ms` FLOAT COMMENT '执行时间(毫秒)',
  `affected_rows` INT COMMENT '影响行数',
  `rows_exported` INT COMMENT '导出行数',
  `export_format` VARCHAR(10) COMMENT '导出格式: csv/json',
  `status` VARCHAR(20) DEFAULT 'success' COMMENT '状态: success/error',
  `error_message` TEXT COMMENT '错误信息',
  `client_ip` VARCHAR(50) COMMENT '客户端IP',
  `detail` TEXT COMMENT '附加说明',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  INDEX `idx_user_id` (`user_id`),
  INDEX `idx_action_type` (`action_type`),
  INDEX `idx_connection_id` (`connection_id`),
  INDEX `idx_created_at` (`created_at`),
  CONSTRAINT `fk_audit_logs_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='审计日志';

-- ----------------------------
-- Table: query_favorites (SQL收藏夹)
-- ----------------------------
DROP TABLE IF EXISTS `query_favorites`;
CREATE TABLE `query_favorites` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `user_id` INT NOT NULL COMMENT '用户ID',
  `connection_id` INT COMMENT '连接ID',
  `title` VARCHAR(200) NOT NULL COMMENT '标题',
  `description` TEXT COMMENT '描述',
  `sql_text` TEXT NOT NULL COMMENT 'SQL语句',
  `db_type` VARCHAR(20) COMMENT '数据库类型',
  `database_name` VARCHAR(100) COMMENT '数据库名称',
  `tags` VARCHAR(500) COMMENT '标签(逗号分隔)',
  `is_public` TINYINT(1) DEFAULT 0 COMMENT '是否公开',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` DATETIME DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  INDEX `idx_user_id` (`user_id`),
  INDEX `idx_connection_id` (`connection_id`),
  CONSTRAINT `fk_query_favorites_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`),
  CONSTRAINT `fk_query_favorites_connection` FOREIGN KEY (`connection_id`) REFERENCES `db_instances` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='SQL收藏夹';

-- ----------------------------
-- Table: slow_queries (慢查询记录)
-- ----------------------------
DROP TABLE IF EXISTS `slow_queries`;
CREATE TABLE `slow_queries` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `connection_id` INT COMMENT '连接ID',
  `connection_name` VARCHAR(100) COMMENT '连接名称',
  `user_id` INT COMMENT '用户ID',
  `username` VARCHAR(50) COMMENT '用户名',
  `sql_text` TEXT NOT NULL COMMENT 'SQL语句',
  `execution_time_ms` FLOAT NOT NULL COMMENT '执行时间(毫秒)',
  `threshold_ms` FLOAT DEFAULT 1000.0 COMMENT '阈值(毫秒)',
  `database_name` VARCHAR(100) COMMENT '数据库名称',
  `rows_examined` INT COMMENT '扫描行数',
  `rows_returned` INT COMMENT '返回行数',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  INDEX `idx_connection_id` (`connection_id`),
  INDEX `idx_user_id` (`user_id`),
  INDEX `idx_created_at` (`created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='慢查询记录';

-- ----------------------------
-- Table: sql_workflows (SQL工单审批流)
-- ----------------------------
DROP TABLE IF EXISTS `sql_workflows`;
CREATE TABLE `sql_workflows` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `title` VARCHAR(255) NOT NULL COMMENT '工单标题',
  `sql_content` TEXT NOT NULL COMMENT 'SQL内容',
  `sql_type` VARCHAR(20) COMMENT 'SQL类型',
  `risk_level` VARCHAR(20) DEFAULT 'LOW' COMMENT '风险等级: LOW/MEDIUM/HIGH/CRITICAL',
  `instance_id` INT NOT NULL COMMENT '目标实例ID',
  `database_name` VARCHAR(100) NOT NULL COMMENT '目标数据库',
  `estimated_affected_rows` INT DEFAULT 0 COMMENT '预估影响行数',
  `status` VARCHAR(20) DEFAULT 'DRAFT' COMMENT '状态: DRAFT/PENDING/APPROVED/REJECTED/EXECUTING/SUCCESS/FAILED',
  `applicant_id` INT NOT NULL COMMENT '申请人ID',
  `approver_id` INT COMMENT '审批人ID',
  `approve_comment` TEXT COMMENT '审批意见',
  `executed_at` DATETIME COMMENT '执行时间',
  `execution_result` TEXT COMMENT '执行结果',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` DATETIME DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  INDEX `idx_status` (`status`),
  INDEX `idx_instance_id` (`instance_id`),
  INDEX `idx_applicant_id` (`applicant_id`),
  INDEX `idx_approver_id` (`approver_id`),
  CONSTRAINT `fk_sql_workflows_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`),
  CONSTRAINT `fk_sql_workflows_applicant` FOREIGN KEY (`applicant_id`) REFERENCES `users` (`id`),
  CONSTRAINT `fk_sql_workflows_approver` FOREIGN KEY (`approver_id`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='SQL工单审批流';

-- ----------------------------
-- Table: masking_rules (数据脱敏规则)
-- ----------------------------
DROP TABLE IF EXISTS `masking_rules`;
CREATE TABLE `masking_rules` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `name` VARCHAR(100) NOT NULL COMMENT '规则名称',
  `instance_id` INT COMMENT '实例ID(NULL=全局规则)',
  `database_name` VARCHAR(100) COMMENT '数据库名称',
  `table_name` VARCHAR(100) NOT NULL COMMENT '表名称',
  `column_name` VARCHAR(100) NOT NULL COMMENT '列名称',
  `mask_type` VARCHAR(20) NOT NULL COMMENT '脱敏类型: PHONE/EMAIL/IDCARD/BANKCARD/NAME/CUSTOM',
  `custom_pattern` VARCHAR(255) COMMENT '自定义正则表达式',
  `custom_replacement` VARCHAR(100) COMMENT '自定义替换字符串',
  `plaintext_roles` VARCHAR(200) DEFAULT 'admin' COMMENT '允许查看明文的角色(逗号分隔)',
  `enabled` INT DEFAULT 1 COMMENT '是否启用: 0=禁用, 1=启用',
  `created_by` INT COMMENT '创建人ID',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` DATETIME DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  INDEX `idx_instance_id` (`instance_id`),
  INDEX `idx_table_name` (`table_name`),
  INDEX `idx_column_name` (`column_name`),
  CONSTRAINT `fk_masking_rules_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_masking_rules_user` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='数据脱敏规则';

-- ----------------------------
-- Table: scheduled_tasks (定时任务)
-- ----------------------------
DROP TABLE IF EXISTS `scheduled_tasks`;
CREATE TABLE `scheduled_tasks` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `name` VARCHAR(255) NOT NULL COMMENT '任务名称',
  `description` TEXT COMMENT '任务描述',
  `sql_content` TEXT NOT NULL COMMENT 'SQL语句',
  `instance_id` INT NOT NULL COMMENT '目标实例ID',
  `database_name` VARCHAR(100) NOT NULL COMMENT '目标数据库',
  `cron_expression` VARCHAR(100) NOT NULL COMMENT 'Cron表达式',
  `enabled` TINYINT(1) DEFAULT 1 COMMENT '是否启用',
  `created_by` INT NOT NULL COMMENT '创建人ID',
  `last_run_at` DATETIME COMMENT '上次运行时间',
  `next_run_at` DATETIME COMMENT '下次运行时间',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  INDEX `idx_enabled` (`enabled`),
  INDEX `idx_instance_id` (`instance_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='定时任务';

-- ----------------------------
-- Table: task_executions (任务执行记录)
-- ----------------------------
DROP TABLE IF EXISTS `task_executions`;
CREATE TABLE `task_executions` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `task_id` INT NOT NULL COMMENT '任务ID',
  `status` ENUM('RUNNING', 'SUCCESS', 'FAILED', 'TIMEOUT') NOT NULL COMMENT '执行状态',
  `started_at` DATETIME NOT NULL COMMENT '开始时间',
  `finished_at` DATETIME COMMENT '结束时间',
  `duration_ms` INT COMMENT '执行时长(毫秒)',
  `error_message` TEXT COMMENT '错误信息',
  `result_summary` TEXT COMMENT '结果摘要',
  INDEX `idx_task_id` (`task_id`),
  INDEX `idx_status` (`status`),
  INDEX `idx_started_at` (`started_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='任务执行记录';

-- ----------------------------
-- Table: backup_tasks (备份任务)
-- ----------------------------
DROP TABLE IF EXISTS `backup_tasks`;
CREATE TABLE `backup_tasks` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `instance_id` INT NOT NULL COMMENT '实例ID',
  `database_name` VARCHAR(100) COMMENT '数据库名称',
  `backup_type` VARCHAR(20) NOT NULL COMMENT '备份类型: full/incremental',
  `file_path` VARCHAR(500) COMMENT '备份文件路径',
  `file_size` BIGINT COMMENT '文件大小(字节)',
  `status` VARCHAR(20) DEFAULT 'pending' COMMENT '状态: pending/running/success/failed',
  `error_message` TEXT COMMENT '错误信息',
  `created_by` INT COMMENT '创建人ID',
  `executed_at` DATETIME COMMENT '执行时间',
  `completed_at` DATETIME COMMENT '完成时间',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  INDEX `idx_instance_id` (`instance_id`),
  INDEX `idx_status` (`status`),
  CONSTRAINT `fk_backup_tasks_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_backup_tasks_user` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='备份任务';

-- ----------------------------
-- Table: scheduled_backups (定时备份计划)
-- ----------------------------
DROP TABLE IF EXISTS `scheduled_backups`;
CREATE TABLE `scheduled_backups` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `instance_id` INT NOT NULL COMMENT '实例ID',
  `database_name` VARCHAR(100) COMMENT '数据库名称',
  `backup_type` VARCHAR(20) DEFAULT 'full' COMMENT '备份类型: full/incremental',
  `schedule_cron` VARCHAR(50) NOT NULL COMMENT 'Cron表达式',
  `enabled` INT DEFAULT 1 COMMENT '是否启用: 0=禁用, 1=启用',
  `retention_days` INT DEFAULT 7 COMMENT '保留天数',
  `created_by` INT COMMENT '创建人ID',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` DATETIME DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  INDEX `idx_instance_id` (`instance_id`),
  INDEX `idx_enabled` (`enabled`),
  CONSTRAINT `fk_scheduled_backups_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_scheduled_backups_user` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='定时备份计划';

-- ----------------------------
-- Table: kb_categories (知识库分类)
-- ----------------------------
DROP TABLE IF EXISTS `kb_categories`;
CREATE TABLE `kb_categories` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `db_type` VARCHAR(30) NOT NULL UNIQUE COMMENT '数据库类型: mysql/postgresql/mongodb/redis...',
  `display_name` VARCHAR(50) NOT NULL COMMENT '显示名称',
  `icon` VARCHAR(10) COMMENT '图标(emoji)',
  `color` VARCHAR(20) COMMENT '颜色(hex)',
  `sort_order` INT DEFAULT 0 COMMENT '排序',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  INDEX `idx_db_type` (`db_type`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='知识库分类';

-- ----------------------------
-- Table: kb_sections (知识库章节)
-- ----------------------------
DROP TABLE IF EXISTS `kb_sections`;
CREATE TABLE `kb_sections` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `category_id` INT NOT NULL COMMENT '分类ID',
  `title` VARCHAR(100) NOT NULL COMMENT '章节标题',
  `slug` VARCHAR(50) NOT NULL COMMENT '标识: install/admin/sql/monitor',
  `sort_order` INT DEFAULT 0 COMMENT '排序',
  `icon` VARCHAR(20) COMMENT '图标',
  INDEX `idx_category_id` (`category_id`),
  CONSTRAINT `fk_kb_sections_category` FOREIGN KEY (`category_id`) REFERENCES `kb_categories` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='知识库章节';

-- ----------------------------
-- Table: kb_articles (知识库文章)
-- ----------------------------
DROP TABLE IF EXISTS `kb_articles`;
CREATE TABLE `kb_articles` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `section_id` INT NOT NULL COMMENT '章节ID',
  `category_id` INT NOT NULL COMMENT '分类ID',
  `title` VARCHAR(200) NOT NULL COMMENT '文章标题',
  `content` TEXT NOT NULL COMMENT '文章内容(Markdown)',
  `summary` VARCHAR(500) COMMENT '摘要',
  `tags` VARCHAR(200) COMMENT '标签(逗号分隔)',
  `sort_order` INT DEFAULT 0 COMMENT '排序',
  `view_count` INT DEFAULT 0 COMMENT '浏览次数',
  `is_builtin` TINYINT(1) DEFAULT 1 COMMENT '是否内置(不可删除)',
  `created_by` INT COMMENT '创建人ID',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` DATETIME DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  INDEX `idx_section_id` (`section_id`),
  INDEX `idx_category_id` (`category_id`),
  INDEX `idx_is_builtin` (`is_builtin`),
  CONSTRAINT `fk_kb_articles_section` FOREIGN KEY (`section_id`) REFERENCES `kb_sections` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_kb_articles_category` FOREIGN KEY (`category_id`) REFERENCES `kb_categories` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_kb_articles_user` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='知识库文章';

-- ----------------------------
-- Table: instance_permissions (实例权限申请)
-- ----------------------------
DROP TABLE IF EXISTS `instance_permissions`;
CREATE TABLE `instance_permissions` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `user_id` INT NOT NULL COMMENT '用户ID',
  `instance_id` INT NOT NULL COMMENT '实例ID',
  `databases` TEXT NOT NULL COMMENT '申请的数据库列表(JSON数组)',
  `permission_type` VARCHAR(20) DEFAULT 'read' COMMENT '权限类型: read/write/admin',
  `reason` TEXT COMMENT '申请理由',
  `status` VARCHAR(20) DEFAULT 'pending' COMMENT '状态: pending/approved/rejected',
  `approved_by` INT COMMENT '审批人ID',
  `approved_at` DATETIME COMMENT '审批时间',
  `reject_reason` TEXT COMMENT '拒绝理由',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` DATETIME DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  INDEX `idx_user_id` (`user_id`),
  INDEX `idx_instance_id` (`instance_id`),
  INDEX `idx_status` (`status`),
  CONSTRAINT `fk_instance_permissions_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`),
  CONSTRAINT `fk_instance_permissions_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_instance_permissions_approver` FOREIGN KEY (`approved_by`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='实例权限申请';

-- ----------------------------
-- Table: user_instance_access (用户实例访问权限-审批后)
-- ----------------------------
DROP TABLE IF EXISTS `user_instance_access`;
CREATE TABLE `user_instance_access` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `user_id` INT NOT NULL COMMENT '用户ID',
  `instance_id` INT NOT NULL COMMENT '实例ID',
  `databases` TEXT NOT NULL COMMENT '授权的数据库列表(JSON数组)',
  `permission_type` VARCHAR(20) DEFAULT 'read' COMMENT '权限类型: read/write/admin',
  `from_permission_id` INT COMMENT '来自哪个权限申请',
  `granted_by` INT NOT NULL COMMENT '授权人ID',
  `granted_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '授权时间',
  `expires_at` DATETIME COMMENT '过期时间',
  INDEX `idx_user_id` (`user_id`),
  INDEX `idx_instance_id` (`instance_id`),
  UNIQUE KEY `uk_user_instance` (`user_id`, `instance_id`),
  CONSTRAINT `fk_user_instance_access_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`),
  CONSTRAINT `fk_user_instance_access_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_user_instance_access_granter` FOREIGN KEY (`granted_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='用户实例访问权限';

-- ============================================
-- 告警中心（AIOps，2026-11 新增）
-- ============================================

DROP TABLE IF EXISTS `alert_events`;
DROP TABLE IF EXISTS `alert_rules`;
DROP TABLE IF EXISTS `alert_rule_templates`;
DROP TABLE IF EXISTS `alert_channels`;
DROP TABLE IF EXISTS `metric_targets`;

CREATE TABLE `alert_rule_templates` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `db_type` VARCHAR(20) NOT NULL COMMENT '库类型：mysql/postgresql/oceanbase/oracle',
  `name` VARCHAR(100) NOT NULL COMMENT '规则名称（同库类型内唯一）',
  `metric` VARCHAR(50) NOT NULL COMMENT '趋势指标语义名，如 connection_usage_pct',
  `operator` VARCHAR(5) NOT NULL DEFAULT 'gt' COMMENT 'gt/gte/lt/lte/eq',
  `threshold` FLOAT NOT NULL COMMENT '阈值',
  `for_seconds` INT NOT NULL DEFAULT 0 COMMENT '持续满足N秒才触发，0=立即',
  `level` VARCHAR(20) NOT NULL DEFAULT 'warning' COMMENT 'critical/warning/info',
  `description` VARCHAR(255) COMMENT '规则意图说明',
  `enabled` TINYINT(1) NOT NULL DEFAULT 1 COMMENT '模板是否参与应用',
  `sort_order` INT NOT NULL DEFAULT 0 COMMENT '展示顺序',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME,
  UNIQUE KEY `uq_alert_tpl_db_name` (`db_type`, `name`),
  INDEX `idx_alert_tpl_db` (`db_type`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='告警规则模板（按库类型的默认规则集）';

CREATE TABLE `alert_rules` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `name` VARCHAR(100) NOT NULL COMMENT '规则名称',
  `instance_id` INT NOT NULL COMMENT '实例ID',
  `metric` VARCHAR(50) NOT NULL COMMENT '指标语义名，如 connection_usage_pct',
  `operator` VARCHAR(5) NOT NULL DEFAULT 'gt' COMMENT 'gt/gte/lt/lte/eq',
  `threshold` FLOAT NOT NULL COMMENT '阈值',
  `for_seconds` INT NOT NULL DEFAULT 0 COMMENT '持续满足N秒才触发，0=立即',
  `level` VARCHAR(20) NOT NULL DEFAULT 'warning' COMMENT 'critical/warning/info',
  `enabled` TINYINT(1) NOT NULL DEFAULT 1 COMMENT '是否启用',
  `channel_ids` TEXT COMMENT '通知渠道ID列表(JSON数组)',
  `cooldown_minutes` INT NOT NULL DEFAULT 30 COMMENT '冷却时间(分钟)，同key不重复触发',
  `created_by` INT COMMENT '创建人',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME,
  INDEX `idx_rule_instance` (`instance_id`),
  INDEX `idx_rule_enabled` (`enabled`),
  CONSTRAINT `fk_alert_rule_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_alert_rule_user` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='告警规则';

CREATE TABLE `alert_events` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `rule_id` INT COMMENT '规则ID（基线告警为NULL）',
  `rule_name` VARCHAR(100) COMMENT '规则名冗余，规则删除后仍可读',
  `instance_id` INT NOT NULL COMMENT '实例ID',
  `instance_name` VARCHAR(100) COMMENT '实例名冗余',
  `metric` VARCHAR(50) NOT NULL COMMENT '指标语义名',
  `metric_value` FLOAT COMMENT '触发时的指标值',
  `threshold` FLOAT COMMENT '阈值',
  `level` VARCHAR(20) NOT NULL DEFAULT 'warning' COMMENT 'critical/warning/info',
  `message` TEXT COMMENT '说明',
  `status` VARCHAR(20) NOT NULL DEFAULT 'pending' COMMENT 'pending/firing/ack/resolved',
  `source` VARCHAR(20) NOT NULL DEFAULT 'rule' COMMENT 'rule=阈值告警 baseline=基线异常',
  `dedup_key` VARCHAR(120) NOT NULL COMMENT '抑制键 rule_id:instance_id:metric',
  `fired_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '触发时间',
  `first_hit_at` DATETIME COMMENT '首次满足条件时间(for_seconds判定)',
  `acked_by` INT COMMENT '确认人',
  `acked_at` DATETIME COMMENT '确认时间',
  `resolved_at` DATETIME COMMENT '恢复时间',
  `notified` TINYINT(1) NOT NULL DEFAULT 0 COMMENT '是否已通知',
  INDEX `idx_event_status` (`status`),
  INDEX `idx_event_fired` (`fired_at`),
  INDEX `idx_event_dedup_status` (`dedup_key`, `status`),
  CONSTRAINT `fk_alert_event_rule` FOREIGN KEY (`rule_id`) REFERENCES `alert_rules` (`id`) ON DELETE SET NULL,
  CONSTRAINT `fk_alert_event_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_alert_event_user` FOREIGN KEY (`acked_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='告警事件';

CREATE TABLE `alert_channels` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `name` VARCHAR(50) NOT NULL COMMENT '渠道名称',
  `channel_type` VARCHAR(20) NOT NULL DEFAULT 'generic' COMMENT 'feishu/wecom/dingtalk/generic',
  `url_encrypted` TEXT NOT NULL COMMENT 'Webhook地址(Fernet加密)',
  `headers_encrypted` TEXT COMMENT '自定义请求头(JSON, 加密)',
  `enabled` TINYINT(1) NOT NULL DEFAULT 1,
  `created_by` INT,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME,
  CONSTRAINT `fk_alert_channel_user` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='告警通知渠道';

CREATE TABLE `metric_targets` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `instance_id` INT NOT NULL COMMENT '实例ID',
  `enabled` TINYINT(1) NOT NULL DEFAULT 1 COMMENT '是否采集',
  `interval_seconds` INT NOT NULL DEFAULT 15 COMMENT '采集间隔(秒)',
  `last_scrape_at` DATETIME COMMENT '上次采集时间',
  `last_error` TEXT COMMENT '上次错误',
  `consecutive_failures` INT NOT NULL DEFAULT 0 COMMENT '连续失败次数，达阈值自动禁用',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY `uk_target_instance` (`instance_id`),
  CONSTRAINT `fk_metric_target_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='指标采集清单';

-- ============================================================
-- AIOps 扩展表（2026-11）
-- 告警中心：alert_rules / alert_events / alert_channels / metric_targets
-- AI 层：kb_embeddings / ai_conversations / ai_messages /
--        ai_diagnosis_reports / ai_remediation_actions /
--        ai_inspection_reports / chatops_users
-- ============================================================

-- ----------------------------
-- Table: kb_embeddings (知识库分块向量，RAG 检索)
-- ----------------------------
DROP TABLE IF EXISTS `kb_embeddings`;
CREATE TABLE `kb_embeddings` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `article_id` INT NOT NULL COMMENT '所属文章ID',
  `category_id` INT COMMENT '分类ID(冗余)',
  `db_type` VARCHAR(30) COMMENT '数据库类型(冗余，便于过滤)',
  `chunk_index` INT NOT NULL DEFAULT 0 COMMENT '分块序号',
  `title` VARCHAR(200) COMMENT '所属文章标题',
  `content` TEXT NOT NULL COMMENT '分块原文',
  `embedding` TEXT NOT NULL COMMENT '向量(JSON 浮点数组)',
  `dim` INT NOT NULL DEFAULT 0 COMMENT '向量维度',
  `model` VARCHAR(80) COMMENT 'embedding 模型名',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  INDEX `idx_kb_emb_article` (`article_id`),
  INDEX `idx_kb_emb_dbt` (`db_type`),
  INDEX `idx_kb_emb_art_chunk` (`article_id`, `chunk_index`),
  INDEX `idx_kb_emb_model` (`model`),
  CONSTRAINT `fk_kb_emb_article` FOREIGN KEY (`article_id`) REFERENCES `kb_articles` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='知识库分块向量';

-- ----------------------------
-- Table: ai_conversations (AI 会话)
-- ----------------------------
DROP TABLE IF EXISTS `ai_messages`;
DROP TABLE IF EXISTS `ai_conversations`;
CREATE TABLE `ai_conversations` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `title` VARCHAR(200) NOT NULL DEFAULT '新会话',
  `scene` VARCHAR(20) NOT NULL DEFAULT 'sql' COMMENT 'sql/diagnose/chatops/nlsql',
  `instance_id` INT COMMENT '绑定实例',
  `created_by` INT COMMENT '创建人',
  `message_count` INT NOT NULL DEFAULT 0,
  `summary` TEXT COMMENT '长会话蒸馏摘要',
  `pinned` TINYINT(1) NOT NULL DEFAULT 0,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  INDEX `idx_ai_conv_scene` (`scene`),
  INDEX `idx_ai_conv_user` (`created_by`),
  INDEX `ix_ai_conv_user_scene` (`created_by`, `scene`),
  CONSTRAINT `fk_ai_conv_user` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='AI 会话';

CREATE TABLE `ai_messages` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `conversation_id` INT NOT NULL,
  `role` VARCHAR(20) NOT NULL COMMENT 'user/assistant/tool/system',
  `content` TEXT,
  `tool_calls` TEXT COMMENT 'JSON: [{name, arguments}]',
  `tool_name` VARCHAR(80),
  `tool_args` TEXT,
  `tool_result` TEXT,
  `tokens` INT DEFAULT 0,
  `latency_ms` INT DEFAULT 0,
  `model` VARCHAR(80),
  `error` VARCHAR(500),
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  INDEX `idx_ai_msg_conv` (`conversation_id`),
  INDEX `idx_ai_msg_created` (`created_at`),
  CONSTRAINT `fk_ai_msg_conv` FOREIGN KEY (`conversation_id`) REFERENCES `ai_conversations` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='AI 会话消息';

-- ----------------------------
-- Table: ai_diagnosis_reports (诊断报告)
-- ----------------------------
DROP TABLE IF EXISTS `ai_diagnosis_reports`;
CREATE TABLE `ai_diagnosis_reports` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `instance_id` INT COMMENT '实例ID',
  `conversation_id` INT COMMENT '来源会话',
  `question` TEXT NOT NULL COMMENT '用户原始问题',
  `summary` TEXT COMMENT '一句话结论',
  `root_causes` TEXT COMMENT 'JSON: [{cause, confidence, evidence[]}]',
  `evidence` TEXT COMMENT 'JSON: [{source, detail}]',
  `actions` TEXT COMMENT 'JSON: [{title, action_type, command, risk}]',
  `timeline` TEXT COMMENT 'JSON: [{ts, event}]',
  `level` VARCHAR(20) DEFAULT 'info' COMMENT 'critical/warning/info',
  `confidence` FLOAT DEFAULT 0,
  `model` VARCHAR(80),
  `steps` INT DEFAULT 0 COMMENT '工具调用轮数',
  `tool_calls_count` INT DEFAULT 0,
  `duration_ms` INT DEFAULT 0,
  `status` VARCHAR(20) NOT NULL DEFAULT 'completed' COMMENT 'completed/partial/failed',
  `error` VARCHAR(500),
  `created_by` INT,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  INDEX `idx_ai_diag_instance` (`instance_id`),
  INDEX `idx_ai_diag_created` (`created_at`),
  INDEX `ix_ai_diag_instance_time` (`instance_id`, `created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='AI 诊断报告';

-- ----------------------------
-- Table: ai_remediation_actions (处置动作状态机)
-- ----------------------------
DROP TABLE IF EXISTS `ai_remediation_actions`;
CREATE TABLE `ai_remediation_actions` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `report_id` INT COMMENT '来源诊断报告',
  `instance_id` INT NOT NULL,
  `title` VARCHAR(200) NOT NULL,
  `action_type` VARCHAR(40) NOT NULL COMMENT 'kill_session/create_index/analyze_table/update_param/custom_sql/collect_stats',
  `risk_level` VARCHAR(20) NOT NULL DEFAULT 'medium' COMMENT 'low/medium/high/critical',
  `command` TEXT COMMENT '待执行 SQL 或参数片段',
  `params` TEXT COMMENT 'JSON 结构化参数',
  `rationale` TEXT COMMENT '执行理由',
  `status` VARCHAR(30) NOT NULL DEFAULT 'suggested' COMMENT 'suggested/pending_approval/approved/executing/succeeded/failed/rejected/skipped',
  `workflow_id` INT COMMENT '关联审批工单',
  `approved_by` INT,
  `approved_at` DATETIME,
  `executed_at` DATETIME,
  `result` TEXT,
  `error` VARCHAR(500),
  `created_by` INT,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  INDEX `idx_ai_rem_report` (`report_id`),
  INDEX `idx_ai_rem_instance` (`instance_id`),
  INDEX `idx_ai_rem_type` (`action_type`),
  INDEX `idx_ai_rem_status` (`status`),
  INDEX `idx_ai_rem_wf` (`workflow_id`),
  INDEX `idx_ai_rem_created` (`created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='AI 处置动作';

-- ----------------------------
-- Table: ai_inspection_reports (AI 巡检报告)
-- ----------------------------
DROP TABLE IF EXISTS `ai_inspection_reports`;
CREATE TABLE `ai_inspection_reports` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `title` VARCHAR(200) NOT NULL,
  `trigger_type` VARCHAR(20) NOT NULL DEFAULT 'daily' COMMENT 'daily/manual',
  `scope` VARCHAR(100) DEFAULT 'all' COMMENT 'all 或 instance:<id>',
  `instance_id` INT,
  `period_start` DATETIME,
  `period_end` DATETIME,
  `score` FLOAT COMMENT '整体健康分',
  `level` VARCHAR(20) DEFAULT 'good' COMMENT 'good/warn/critical',
  `stats` TEXT COMMENT 'JSON 汇总数字',
  `content` TEXT COMMENT 'Markdown 正文',
  `status` VARCHAR(20) NOT NULL DEFAULT 'completed',
  `error` VARCHAR(500),
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  INDEX `idx_ai_insp_instance` (`instance_id`),
  INDEX `idx_ai_insp_created` (`created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='AI 巡检报告';

-- ----------------------------
-- Table: chatops_users (ChatOps 身份绑定)
-- ----------------------------
DROP TABLE IF EXISTS `chatops_users`;
CREATE TABLE `chatops_users` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `platform` VARCHAR(20) NOT NULL DEFAULT 'feishu' COMMENT 'feishu/wecom/dingtalk',
  `open_id` VARCHAR(120) NOT NULL COMMENT '平台用户 open_id',
  `display_name` VARCHAR(120),
  `user_id` INT NOT NULL COMMENT '映射的平台用户',
  `enabled` TINYINT(1) NOT NULL DEFAULT 1,
  `last_active_at` DATETIME,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  INDEX `idx_chatops_openid` (`open_id`),
  UNIQUE KEY `ix_chatops_platform_openid` (`platform`, `open_id`),
  CONSTRAINT `fk_chatops_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='ChatOps 身份绑定';

-- ----------------------------
-- Table: change_events (统一变更时间轴)
-- ----------------------------
DROP TABLE IF EXISTS `change_events`;
CREATE TABLE `change_events` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `instance_id` INT NULL COMMENT '可空=平台级变更；实例删除后置空以保留历史',
  `instance_name` VARCHAR(100) COMMENT '冗余，实例改名/删除后仍可读',
  `source` VARCHAR(20) NOT NULL COMMENT 'workflow/remediation/backup/config/scale/replication/manual',
  `title` VARCHAR(200) NOT NULL,
  `detail` TEXT COMMENT 'JSON：sql / diff / 影响行数 / 文件等',
  `trace_id` VARCHAR(64) COMMENT '来源主键，如 workflow#12',
  `operator_id` INT NULL,
  `operator_name` VARCHAR(50),
  `occurred_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '业务发生时间',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  INDEX `ix_change_events_instance_id` (`instance_id`),
  INDEX `ix_change_events_source` (`source`),
  INDEX `ix_change_events_instance_time` (`instance_id`, `occurred_at`),
  INDEX `ix_change_events_source_time` (`source`, `occurred_at`),
  CONSTRAINT `fk_change_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE SET NULL,
  CONSTRAINT `fk_change_operator` FOREIGN KEY (`operator_id`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='统一变更时间轴（RCA 事实源）';

-- ----------------------------
-- Table: instance_topology (轻量 CMDB / 实例拓扑)
-- ----------------------------
DROP TABLE IF EXISTS `instance_topology`;
CREATE TABLE `instance_topology` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `instance_id` INT NOT NULL COMMENT '子节点；唯一，保证拓扑是树而不是图',
  `parent_instance_id` INT NOT NULL COMMENT '父节点（主库 / 集群代表节点）',
  `relation_type` VARCHAR(30) NOT NULL DEFAULT 'replica_of' COMMENT 'replica_of / cluster_member_of',
  `app_name` VARCHAR(100) COMMENT '业务标签：该实例服务的应用名，不参与树结构',
  `note` TEXT,
  `enabled` TINYINT(1) NOT NULL DEFAULT 1 COMMENT '0=从拓扑摘除（告警不再按子树合并）',
  `created_by` INT NULL,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY `uq_topology_instance` (`instance_id`),
  INDEX `ix_topology_parent` (`parent_instance_id`, `relation_type`),
  CONSTRAINT `fk_topology_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_topology_parent` FOREIGN KEY (`parent_instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_topology_creator` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='实例拓扑（告警收敛 / 爆炸半径）';

-- ----------------------------
-- Table: slo_definitions (SLO 目标 / 错误预算)
-- ----------------------------
DROP TABLE IF EXISTS `slo_definitions`;
CREATE TABLE `slo_definitions` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `instance_id` INT NOT NULL,
  `sli_type` VARCHAR(32) NOT NULL DEFAULT 'availability' COMMENT 'availability / slow_query_ratio',
  `name` VARCHAR(100) COMMENT '展示名，默认取 SLI 类型标题',
  `target` DOUBLE NOT NULL DEFAULT 99.9 COMMENT '目标百分比（99.9 表示 99.9%）',
  `window_days` INT NOT NULL DEFAULT 30 COMMENT '错误预算统计窗口（天）',
  `enabled` TINYINT(1) NOT NULL DEFAULT 1,
  `created_by` INT NULL,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY `uq_slo_instance_sli` (`instance_id`, `sli_type`),
  INDEX `ix_slo_instance` (`instance_id`),
  CONSTRAINT `fk_slo_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_slo_creator` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='SLO 目标（错误预算 / 燃烧率告警）';

-- ----------------------------
-- Table: incident_cases (故障案例库)
-- ----------------------------
DROP TABLE IF EXISTS `incident_cases`;
CREATE TABLE `incident_cases` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `instance_id` INT NOT NULL,
  `db_type` VARCHAR(32) COMMENT '冗余库类型，跨实例召回用',
  `title` VARCHAR(200) NOT NULL,
  `symptom` TEXT COMMENT '现象：监控上看到了什么',
  `root_cause` TEXT COMMENT '根因：为什么发生',
  `resolution` TEXT COMMENT '处置：怎么修好的',
  `signature` JSON COMMENT '特征签名 {metrics,alerts,roles,text}',
  `fingerprint` VARCHAR(64) COMMENT '仅由三集合算出的 sha1，不含叙述',
  `tags` JSON,
  `source` VARCHAR(16) NOT NULL DEFAULT 'manual' COMMENT 'manual / rca',
  `status` VARCHAR(16) NOT NULL DEFAULT 'active' COMMENT 'active / archived',
  `hit_count` INT NOT NULL DEFAULT 0,
  `effective_count` INT NOT NULL DEFAULT 0,
  `ineffective_count` INT NOT NULL DEFAULT 0,
  `last_hit_at` DATETIME NULL,
  `verified_at` DATETIME NULL,
  `source_alert_id` INT NULL,
  `window_minutes` INT NULL,
  `created_by` INT NULL,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY `uq_case_instance_fp` (`instance_id`, `fingerprint`),
  INDEX `ix_case_instance` (`instance_id`),
  INDEX `ix_case_dbtype` (`db_type`),
  INDEX `ix_case_status` (`status`),
  CONSTRAINT `fk_case_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_case_creator` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='故障案例库（现象/根因/处置/验证）';

-- ----------------------------
-- Table: alert_triage_reports (告警自动初诊)
-- ----------------------------
DROP TABLE IF EXISTS `alert_triage_reports`;
CREATE TABLE `alert_triage_reports` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `event_id` INT NOT NULL COMMENT 'alert_events.id，一张告警只允许一份初诊',
  `instance_id` INT NOT NULL,
  `instance_name` VARCHAR(100),
  `rule_name` VARCHAR(100),
  `metric` VARCHAR(50) NOT NULL,
  `level` VARCHAR(20) NOT NULL DEFAULT 'warning',
  `event_source` VARCHAR(20) COMMENT 'rule / anomaly / slo / topology',
  `trigger` VARCHAR(10) NOT NULL DEFAULT 'auto' COMMENT 'auto / manual',
  `status` VARCHAR(16) NOT NULL DEFAULT 'pending',
  `headline` VARCHAR(200) COMMENT '一句话初诊结论',
  `conclusion` TEXT,
  `confidence` FLOAT DEFAULT 0,
  `suspects` JSON,
  `evidence` JSON,
  `similar_cases` JSON,
  `suggestions` JSON COMMENT '建议动作，仅建议不自动执行',
  `window_minutes` INT DEFAULT 30,
  `elapsed_ms` INT,
  `error` TEXT,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  `started_at` DATETIME NULL,
  `finished_at` DATETIME NULL,
  `updated_at` DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY `uq_triage_event` (`event_id`),
  INDEX `ix_triage_instance_created` (`instance_id`, `created_at`),
  INDEX `ix_triage_status_created` (`status`, `created_at`),
  CONSTRAINT `fk_triage_event` FOREIGN KEY (`event_id`) REFERENCES `alert_events` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_triage_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='告警自动初诊报告';

-- ----------------------------
-- Table: ai_action_verifications (处置后验证)
-- ----------------------------
DROP TABLE IF EXISTS `ai_action_verifications`;
CREATE TABLE `ai_action_verifications` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `action_id` INT NOT NULL COMMENT 'ai_remediation_actions.id，一条动作一条验证',
  `instance_id` INT NOT NULL,
  `instance_name` VARCHAR(100),
  `action_type` VARCHAR(40),
  `action_title` VARCHAR(200),
  `metric` VARCHAR(50) COMMENT '语义指标名（TREND_METRICS key）',
  `metric_title` VARCHAR(100),
  `direction` VARCHAR(16) DEFAULT 'lower_better' COMMENT 'lower_better / higher_better',
  `threshold` FLOAT NULL COMMENT '告警阈值，空则只做相对判定',
  `baseline_value` FLOAT COMMENT '执行前窗口均值',
  `baseline_from` DATETIME NULL,
  `baseline_to` DATETIME NULL,
  `after_value` FLOAT COMMENT '执行后窗口均值',
  `after_from` DATETIME NULL,
  `after_to` DATETIME NULL,
  `delta_pct` FLOAT COMMENT '(after-before)/|before|*100',
  `status` VARCHAR(16) NOT NULL DEFAULT 'pending' COMMENT 'pending/done/failed/skipped',
  `verdict` VARCHAR(16) NULL COMMENT 'effective/ineffective/worsened/inconclusive',
  `rollback_suggested` TINYINT(1) NOT NULL DEFAULT 0,
  `note` TEXT COMMENT '人话解释：为什么判成这个结论',
  `check_after_minutes` INT DEFAULT 5,
  `due_at` DATETIME NULL,
  `attempts` INT NOT NULL DEFAULT 0,
  `sampled_at` DATETIME NULL,
  `case_id` INT NULL COMMENT '回写到哪条案例',
  `case_feedback_at` DATETIME NULL,
  `error` TEXT,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  `finished_at` DATETIME NULL,
  `updated_at` DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY `uq_verify_action` (`action_id`),
  INDEX `ix_verify_instance_created` (`instance_id`, `created_at`),
  INDEX `ix_verify_status_due` (`status`, `due_at`),
  INDEX `ix_verify_verdict_created` (`verdict`, `created_at`),
  CONSTRAINT `fk_verify_action` FOREIGN KEY (`action_id`) REFERENCES `ai_remediation_actions` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_verify_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_verify_case` FOREIGN KEY (`case_id`) REFERENCES `incident_cases` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='处置后验证（执行后回采同一指标判定效果）';

-- ----------------------------
-- Table: sql_audit_rules (SQL 审核规则)
-- ----------------------------
DROP TABLE IF EXISTS `sql_audit_rules`;
CREATE TABLE `sql_audit_rules` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `name` VARCHAR(100) NOT NULL COMMENT '规则名称',
  `code` VARCHAR(64) DEFAULT NULL COMMENT '内置规则标识(builtin.xxx)，自定义规则为空',
  `enabled` INT NOT NULL DEFAULT 1 COMMENT '是否启用: 0=禁用, 1=启用',
  `match_type` VARCHAR(20) NOT NULL DEFAULT 'regex' COMMENT '匹配方式: regex/keyword/no_where/any',
  `pattern` TEXT COMMENT '正则表达式或关键词（no_where/any 可为空）',
  `applies_to_type` VARCHAR(100) DEFAULT NULL COMMENT '限定语句类型(逗号分隔，空=不限)',
  `action` VARCHAR(20) NOT NULL DEFAULT 'pass' COMMENT '处置动作: block/require_approval/warn/pass',
  `severity` VARCHAR(10) NOT NULL DEFAULT 'LOW' COMMENT '严重度: CRITICAL/HIGH/MEDIUM/LOW',
  `statement_type` VARCHAR(20) DEFAULT NULL COMMENT '命中时归给的语句类型，空则沿用代码分类',
  `scope_type` VARCHAR(20) NOT NULL DEFAULT 'global' COMMENT '作用域: global/db_type/instance',
  `scope_value` VARCHAR(100) DEFAULT NULL COMMENT '作用域取值：库类型(逗号分隔)或实例ID',
  `description` TEXT COMMENT '违反了什么',
  `suggestion` TEXT COMMENT '整改建议',
  `priority` INT NOT NULL DEFAULT 100 COMMENT '评估优先级(越小越先)',
  `is_builtin` INT NOT NULL DEFAULT 0 COMMENT '是否内置规则: 1=内置(禁删)',
  `hit_count` INT NOT NULL DEFAULT 0 COMMENT '累计命中次数',
  `last_hit_at` DATETIME DEFAULT NULL COMMENT '最近命中时间',
  `created_by` INT COMMENT '创建人ID',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` DATETIME DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  UNIQUE KEY `uq_sql_audit_rule_code` (`code`),
  INDEX `ix_sql_audit_rules_enabled_priority` (`enabled`, `priority`),
  CONSTRAINT `fk_sql_audit_rules_user` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='SQL 审核规则（执行前拦截/工单/警告）';

SET FOREIGN_KEY_CHECKS = 1;
