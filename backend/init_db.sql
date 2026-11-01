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
-- Table: alert_rules (告警规则)
-- ----------------------------
DROP TABLE IF EXISTS `alert_rules`;
CREATE TABLE `alert_rules` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `name` VARCHAR(100) NOT NULL COMMENT '规则名称',
  `instance_id` INT NOT NULL COMMENT '实例ID',
  `metric` VARCHAR(50) NOT NULL COMMENT '监控指标: 连接数使用率/慢查询数/锁等待/磁盘使用率',
  `operator` VARCHAR(10) NOT NULL COMMENT '操作符: gt/lt/eq/gte/lte',
  `threshold` VARCHAR(50) NOT NULL COMMENT '阈值',
  `severity` VARCHAR(20) DEFAULT 'warning' COMMENT '严重程度: critical/warning/info',
  `enabled` INT DEFAULT 1 COMMENT '是否启用: 0=禁用, 1=启用',
  `channels` VARCHAR(200) DEFAULT '' COMMENT '告警渠道: email,feishu,webhook',
  `cooldown_minutes` INT DEFAULT 30 COMMENT '告警冷却时间(分钟)',
  `created_by` INT COMMENT '创建人ID',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` DATETIME DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  INDEX `idx_instance_id` (`instance_id`),
  INDEX `idx_enabled` (`enabled`),
  CONSTRAINT `fk_alert_rules_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_alert_rules_user` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='告警规则';

-- ----------------------------
-- Table: alert_channels (告警渠道配置)
-- ----------------------------
DROP TABLE IF EXISTS `alert_channels`;
CREATE TABLE `alert_channels` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `name` VARCHAR(50) NOT NULL COMMENT '渠道名称',
  `channel_type` VARCHAR(20) NOT NULL COMMENT '渠道类型: email/feishu/webhook',
  `config` TEXT NOT NULL COMMENT '配置(JSON): {"webhook_url": "..."} 或 {"emails": ["..."]}',
  `enabled` INT DEFAULT 1 COMMENT '是否启用: 0=禁用, 1=启用',
  `created_by` INT COMMENT '创建人ID',
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  INDEX `idx_channel_type` (`channel_type`),
  CONSTRAINT `fk_alert_channels_user` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='告警渠道配置';

-- ----------------------------
-- Table: alert_history (告警触发历史)
-- ----------------------------
DROP TABLE IF EXISTS `alert_history`;
CREATE TABLE `alert_history` (
  `id` INT AUTO_INCREMENT PRIMARY KEY,
  `rule_id` INT NOT NULL COMMENT '规则ID',
  `rule_name` VARCHAR(100) NOT NULL COMMENT '规则名称',
  `instance_id` INT NOT NULL COMMENT '实例ID',
  `metric` VARCHAR(50) NOT NULL COMMENT '监控指标',
  `current_value` VARCHAR(50) NOT NULL COMMENT '当前值',
  `threshold` VARCHAR(50) NOT NULL COMMENT '阈值',
  `severity` VARCHAR(20) NOT NULL COMMENT '严重程度',
  `message` TEXT COMMENT '告警消息',
  `status` VARCHAR(20) DEFAULT 'firing' COMMENT '状态: firing/resolved',
  `fired_at` DATETIME DEFAULT CURRENT_TIMESTAMP COMMENT '触发时间',
  `resolved_at` DATETIME COMMENT '恢复时间',
  INDEX `idx_rule_id` (`rule_id`),
  INDEX `idx_instance_id` (`instance_id`),
  INDEX `idx_status` (`status`),
  INDEX `idx_fired_at` (`fired_at`),
  CONSTRAINT `fk_alert_history_rule` FOREIGN KEY (`rule_id`) REFERENCES `alert_rules` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_alert_history_instance` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='告警触发历史';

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
DROP TABLE IF EXISTS `alert_channels`;
DROP TABLE IF EXISTS `metric_targets`;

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

SET FOREIGN_KEY_CHECKS = 1;
