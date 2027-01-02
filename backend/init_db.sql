-- DBManager 数据库初始化脚本（全量 65 张表）
-- 生成时间: 2027-01-02
-- 口径: 当前 dbmanager 元数据库实际结构（mysqldump --no-data，已排除测试遗留表 t1）
-- 使用前请先创建数据库: CREATE DATABASE dbmanager DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
-- 使用方式: mysql -u root -p dbmanager < init_db.sql
-- 说明: 应用启动时 db/database.py::init_db() 会自行 create_all + 补列；本脚本用于离线初始化/参考

SET NAMES utf8mb4;
SET FOREIGN_KEY_CHECKS = 0;

-- ----------------------------
-- Table: ai_action_verifications
-- ----------------------------
DROP TABLE IF EXISTS `ai_action_verifications`;
CREATE TABLE `ai_action_verifications` (
  `id` int NOT NULL AUTO_INCREMENT,
  `action_id` int NOT NULL,
  `instance_id` int NOT NULL,
  `instance_name` varchar(100) DEFAULT NULL,
  `action_type` varchar(40) DEFAULT NULL,
  `action_title` varchar(200) DEFAULT NULL,
  `metric` varchar(50) DEFAULT NULL,
  `metric_title` varchar(100) DEFAULT NULL,
  `direction` varchar(16) DEFAULT NULL,
  `threshold` float DEFAULT NULL,
  `baseline_value` float DEFAULT NULL,
  `baseline_from` datetime DEFAULT NULL,
  `baseline_to` datetime DEFAULT NULL,
  `after_value` float DEFAULT NULL,
  `after_from` datetime DEFAULT NULL,
  `after_to` datetime DEFAULT NULL,
  `delta_pct` float DEFAULT NULL,
  `status` varchar(16) NOT NULL,
  `verdict` varchar(16) DEFAULT NULL,
  `rollback_suggested` tinyint(1) NOT NULL,
  `note` text,
  `check_after_minutes` int DEFAULT NULL,
  `due_at` datetime DEFAULT NULL,
  `attempts` int NOT NULL,
  `sampled_at` datetime DEFAULT NULL,
  `case_id` int DEFAULT NULL,
  `case_feedback_at` datetime DEFAULT NULL,
  `error` text,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `finished_at` datetime DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `action_id` (`action_id`),
  KEY `case_id` (`case_id`),
  KEY `ix_ai_action_verifications_id` (`id`),
  KEY `ix_verify_verdict_created` (`verdict`,`created_at`),
  KEY `ix_ai_action_verifications_status` (`status`),
  KEY `ix_ai_action_verifications_due_at` (`due_at`),
  KEY `ix_ai_action_verifications_created_at` (`created_at`),
  KEY `ix_ai_action_verifications_instance_id` (`instance_id`),
  KEY `ix_ai_action_verifications_verdict` (`verdict`),
  KEY `ix_verify_instance_created` (`instance_id`,`created_at`),
  KEY `ix_verify_status_due` (`status`,`due_at`),
  CONSTRAINT `ai_action_verifications_ibfk_1` FOREIGN KEY (`action_id`) REFERENCES `ai_remediation_actions` (`id`) ON DELETE CASCADE,
  CONSTRAINT `ai_action_verifications_ibfk_2` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `ai_action_verifications_ibfk_3` FOREIGN KEY (`case_id`) REFERENCES `incident_cases` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB AUTO_INCREMENT=647 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: ai_conversations
-- ----------------------------
DROP TABLE IF EXISTS `ai_conversations`;
CREATE TABLE `ai_conversations` (
  `id` int NOT NULL AUTO_INCREMENT,
  `title` varchar(200) NOT NULL,
  `scene` varchar(20) NOT NULL,
  `instance_id` int DEFAULT NULL,
  `created_by` int DEFAULT NULL,
  `message_count` int NOT NULL,
  `summary` text,
  `pinned` tinyint(1) NOT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `ix_ai_conv_user_scene` (`created_by`,`scene`),
  KEY `ix_ai_conversations_scene` (`scene`),
  KEY `ix_ai_conversations_created_by` (`created_by`),
  KEY `ix_ai_conversations_id` (`id`),
  CONSTRAINT `ai_conversations_ibfk_1` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=168 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: ai_diagnosis_reports
-- ----------------------------
DROP TABLE IF EXISTS `ai_diagnosis_reports`;
CREATE TABLE `ai_diagnosis_reports` (
  `id` int NOT NULL AUTO_INCREMENT,
  `instance_id` int DEFAULT NULL,
  `conversation_id` int DEFAULT NULL,
  `question` text NOT NULL,
  `summary` text,
  `root_causes` text,
  `evidence` text,
  `actions` text,
  `timeline` text,
  `level` varchar(20) DEFAULT NULL,
  `confidence` float DEFAULT NULL,
  `model` varchar(80) DEFAULT NULL,
  `steps` int DEFAULT NULL,
  `tool_calls_count` int DEFAULT NULL,
  `duration_ms` int DEFAULT NULL,
  `status` varchar(20) NOT NULL,
  `error` varchar(500) DEFAULT NULL,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `ix_ai_diagnosis_reports_created_at` (`created_at`),
  KEY `ix_ai_diagnosis_reports_id` (`id`),
  KEY `ix_ai_diagnosis_reports_instance_id` (`instance_id`),
  KEY `ix_ai_diag_instance_time` (`instance_id`,`created_at`)
) ENGINE=InnoDB AUTO_INCREMENT=174 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: ai_inspection_reports
-- ----------------------------
DROP TABLE IF EXISTS `ai_inspection_reports`;
CREATE TABLE `ai_inspection_reports` (
  `id` int NOT NULL AUTO_INCREMENT,
  `title` varchar(200) NOT NULL,
  `trigger_type` varchar(20) NOT NULL,
  `scope` varchar(100) DEFAULT NULL,
  `instance_id` int DEFAULT NULL,
  `period_start` datetime DEFAULT NULL,
  `period_end` datetime DEFAULT NULL,
  `score` float DEFAULT NULL,
  `level` varchar(20) DEFAULT NULL,
  `stats` text,
  `content` text,
  `status` varchar(20) NOT NULL,
  `error` varchar(500) DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `ix_ai_inspection_reports_id` (`id`),
  KEY `ix_ai_inspection_reports_created_at` (`created_at`),
  KEY `ix_ai_inspection_reports_instance_id` (`instance_id`)
) ENGINE=InnoDB AUTO_INCREMENT=201 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: ai_messages
-- ----------------------------
DROP TABLE IF EXISTS `ai_messages`;
CREATE TABLE `ai_messages` (
  `id` int NOT NULL AUTO_INCREMENT,
  `conversation_id` int NOT NULL,
  `role` varchar(20) NOT NULL,
  `content` text,
  `tool_calls` text,
  `tool_name` varchar(80) DEFAULT NULL,
  `tool_args` text,
  `tool_result` text,
  `tokens` int DEFAULT NULL,
  `latency_ms` int DEFAULT NULL,
  `model` varchar(80) DEFAULT NULL,
  `error` varchar(500) DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `ix_ai_messages_created_at` (`created_at`),
  KEY `ix_ai_messages_id` (`id`),
  KEY `ix_ai_messages_conversation_id` (`conversation_id`),
  CONSTRAINT `ai_messages_ibfk_1` FOREIGN KEY (`conversation_id`) REFERENCES `ai_conversations` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB AUTO_INCREMENT=13 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: ai_remediation_actions
-- ----------------------------
DROP TABLE IF EXISTS `ai_remediation_actions`;
CREATE TABLE `ai_remediation_actions` (
  `id` int NOT NULL AUTO_INCREMENT,
  `report_id` int DEFAULT NULL,
  `instance_id` int NOT NULL,
  `title` varchar(200) NOT NULL,
  `action_type` varchar(40) NOT NULL,
  `risk_level` varchar(20) NOT NULL,
  `command` text,
  `params` text,
  `rationale` text,
  `status` varchar(30) NOT NULL,
  `workflow_id` int DEFAULT NULL,
  `approved_by` int DEFAULT NULL,
  `approved_at` datetime DEFAULT NULL,
  `executed_at` datetime DEFAULT NULL,
  `result` text,
  `error` varchar(500) DEFAULT NULL,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `ix_ai_remediation_actions_status` (`status`),
  KEY `ix_ai_remediation_actions_instance_id` (`instance_id`),
  KEY `ix_ai_remediation_actions_created_at` (`created_at`),
  KEY `ix_ai_remediation_actions_workflow_id` (`workflow_id`),
  KEY `ix_ai_remediation_actions_action_type` (`action_type`),
  KEY `ix_ai_remediation_actions_id` (`id`),
  KEY `ix_ai_remediation_actions_report_id` (`report_id`)
) ENGINE=InnoDB AUTO_INCREMENT=1212 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: alert_channels
-- ----------------------------
DROP TABLE IF EXISTS `alert_channels`;
CREATE TABLE `alert_channels` (
  `id` int NOT NULL AUTO_INCREMENT,
  `name` varchar(50) NOT NULL,
  `channel_type` varchar(20) NOT NULL,
  `url_encrypted` text NOT NULL,
  `headers_encrypted` text,
  `enabled` tinyint(1) NOT NULL,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `created_by` (`created_by`),
  KEY `ix_alert_channels_id` (`id`),
  CONSTRAINT `alert_channels_ibfk_1` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=5 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: alert_escalation_logs
-- ----------------------------
DROP TABLE IF EXISTS `alert_escalation_logs`;
CREATE TABLE `alert_escalation_logs` (
  `id` int NOT NULL AUTO_INCREMENT,
  `event_id` int NOT NULL,
  `policy_id` int DEFAULT NULL,
  `step_index` int NOT NULL,
  `target_type` varchar(20) DEFAULT NULL,
  `target_label` varchar(255) DEFAULT NULL,
  `outcome` varchar(30) NOT NULL,
  `notified_channels` int NOT NULL,
  `note` varchar(255) DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `policy_id` (`policy_id`),
  KEY `ix_alert_escalation_logs_event_id` (`event_id`),
  KEY `ix_alert_escalation_logs_id` (`id`),
  KEY `ix_alert_escalation_logs_created_at` (`created_at`),
  CONSTRAINT `alert_escalation_logs_ibfk_1` FOREIGN KEY (`event_id`) REFERENCES `alert_events` (`id`) ON DELETE CASCADE,
  CONSTRAINT `alert_escalation_logs_ibfk_2` FOREIGN KEY (`policy_id`) REFERENCES `escalation_policies` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB AUTO_INCREMENT=145 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: alert_events
-- ----------------------------
DROP TABLE IF EXISTS `alert_events`;
CREATE TABLE `alert_events` (
  `id` int NOT NULL AUTO_INCREMENT,
  `rule_id` int DEFAULT NULL,
  `rule_name` varchar(100) DEFAULT NULL,
  `instance_id` int NOT NULL,
  `instance_name` varchar(100) DEFAULT NULL,
  `metric` varchar(50) NOT NULL,
  `metric_value` float DEFAULT NULL,
  `threshold` float DEFAULT NULL,
  `level` varchar(20) NOT NULL,
  `message` text,
  `status` varchar(20) NOT NULL,
  `source` varchar(20) NOT NULL,
  `dedup_key` varchar(120) NOT NULL,
  `fired_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `first_hit_at` datetime DEFAULT NULL,
  `acked_by` int DEFAULT NULL,
  `acked_at` datetime DEFAULT NULL,
  `resolved_at` datetime DEFAULT NULL,
  `notified` tinyint(1) NOT NULL,
  `false_positive` tinyint(1) DEFAULT NULL,
  `feedback_note` text,
  `feedback_by` int DEFAULT NULL,
  `feedback_at` datetime DEFAULT NULL,
  `silenced` tinyint(1) NOT NULL DEFAULT '0',
  `silence_window_id` int DEFAULT NULL,
  `silence_reason` varchar(255) DEFAULT NULL,
  `escalation_policy_id` int DEFAULT NULL,
  `escalation_step` int NOT NULL DEFAULT '0',
  `escalation_due_at` datetime DEFAULT NULL,
  `escalation_started_at` datetime DEFAULT NULL,
  `escalation_state` varchar(20) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `rule_id` (`rule_id`),
  KEY `instance_id` (`instance_id`),
  KEY `acked_by` (`acked_by`),
  KEY `ix_alert_events_status` (`status`),
  KEY `ix_alert_events_fired_at` (`fired_at`),
  KEY `ix_alert_events_id` (`id`),
  KEY `ix_alert_events_dedup_status` (`dedup_key`,`status`),
  KEY `ix_alert_events_silenced` (`silenced`),
  KEY `ix_alert_events_escalation_due_at` (`escalation_due_at`),
  KEY `ix_alert_events_escalation_state` (`escalation_state`),
  CONSTRAINT `alert_events_ibfk_1` FOREIGN KEY (`rule_id`) REFERENCES `alert_rules` (`id`) ON DELETE SET NULL,
  CONSTRAINT `alert_events_ibfk_2` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `alert_events_ibfk_3` FOREIGN KEY (`acked_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=4675 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: alert_rule_templates
-- ----------------------------
DROP TABLE IF EXISTS `alert_rule_templates`;
CREATE TABLE `alert_rule_templates` (
  `id` int NOT NULL AUTO_INCREMENT,
  `db_type` varchar(20) NOT NULL,
  `name` varchar(100) NOT NULL,
  `metric` varchar(50) NOT NULL,
  `operator` varchar(5) NOT NULL,
  `threshold` float NOT NULL,
  `for_seconds` int NOT NULL,
  `level` varchar(20) NOT NULL,
  `description` varchar(255) DEFAULT NULL,
  `enabled` tinyint(1) NOT NULL,
  `sort_order` int NOT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_alert_tpl_db_name` (`db_type`,`name`),
  KEY `ix_alert_rule_templates_db_type` (`db_type`),
  KEY `ix_alert_rule_templates_id` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=204 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: alert_rules
-- ----------------------------
DROP TABLE IF EXISTS `alert_rules`;
CREATE TABLE `alert_rules` (
  `id` int NOT NULL AUTO_INCREMENT,
  `name` varchar(100) NOT NULL,
  `instance_id` int NOT NULL,
  `metric` varchar(50) NOT NULL,
  `operator` varchar(5) NOT NULL,
  `threshold` float NOT NULL,
  `for_seconds` int NOT NULL,
  `level` varchar(20) NOT NULL,
  `enabled` tinyint(1) NOT NULL,
  `channel_ids` text,
  `cooldown_minutes` int NOT NULL,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  `escalation_policy_id` int DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `instance_id` (`instance_id`),
  KEY `created_by` (`created_by`),
  KEY `ix_alert_rules_id` (`id`),
  CONSTRAINT `alert_rules_ibfk_1` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `alert_rules_ibfk_2` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=4395 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: alert_triage_reports
-- ----------------------------
DROP TABLE IF EXISTS `alert_triage_reports`;
CREATE TABLE `alert_triage_reports` (
  `id` int NOT NULL AUTO_INCREMENT,
  `event_id` int NOT NULL,
  `instance_id` int NOT NULL,
  `instance_name` varchar(100) DEFAULT NULL,
  `rule_name` varchar(100) DEFAULT NULL,
  `metric` varchar(50) NOT NULL,
  `level` varchar(20) NOT NULL,
  `event_source` varchar(20) DEFAULT NULL,
  `trigger` varchar(10) NOT NULL,
  `status` varchar(16) NOT NULL,
  `headline` varchar(200) DEFAULT NULL,
  `conclusion` text,
  `confidence` float DEFAULT NULL,
  `suspects` json DEFAULT NULL,
  `evidence` json DEFAULT NULL,
  `similar_cases` json DEFAULT NULL,
  `suggestions` json DEFAULT NULL,
  `window_minutes` int DEFAULT NULL,
  `elapsed_ms` int DEFAULT NULL,
  `error` text,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `started_at` datetime DEFAULT NULL,
  `finished_at` datetime DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `event_id` (`event_id`),
  KEY `ix_alert_triage_reports_id` (`id`),
  KEY `ix_alert_triage_reports_created_at` (`created_at`),
  KEY `ix_triage_instance_created` (`instance_id`,`created_at`),
  KEY `ix_triage_status_created` (`status`,`created_at`),
  KEY `ix_alert_triage_reports_status` (`status`),
  KEY `ix_alert_triage_reports_instance_id` (`instance_id`),
  CONSTRAINT `alert_triage_reports_ibfk_1` FOREIGN KEY (`event_id`) REFERENCES `alert_events` (`id`) ON DELETE CASCADE,
  CONSTRAINT `alert_triage_reports_ibfk_2` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB AUTO_INCREMENT=964 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: api_tokens
-- ----------------------------
DROP TABLE IF EXISTS `api_tokens`;
CREATE TABLE `api_tokens` (
  `id` int NOT NULL AUTO_INCREMENT,
  `user_id` int NOT NULL,
  `name` varchar(100) NOT NULL,
  `token_hash` varchar(64) NOT NULL,
  `prefix` varchar(16) NOT NULL,
  `scopes` text,
  `expires_at` datetime DEFAULT NULL,
  `last_used_at` datetime DEFAULT NULL,
  `revoked_at` datetime DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `ix_api_tokens_token_hash` (`token_hash`),
  KEY `ix_api_tokens_id` (`id`),
  KEY `ix_api_tokens_user_id` (`user_id`),
  CONSTRAINT `api_tokens_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=526 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: approval_templates
-- ----------------------------
DROP TABLE IF EXISTS `approval_templates`;
CREATE TABLE `approval_templates` (
  `id` int NOT NULL AUTO_INCREMENT,
  `name` varchar(100) NOT NULL,
  `env` varchar(20) DEFAULT NULL,
  `risk_level` varchar(20) DEFAULT NULL,
  `levels` text NOT NULL,
  `is_default` tinyint(1) DEFAULT NULL,
  `priority` int DEFAULT NULL,
  `enabled` tinyint(1) DEFAULT NULL,
  `description` text,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `created_by` (`created_by`),
  KEY `ix_approval_templates_id` (`id`),
  CONSTRAINT `approval_templates_ibfk_1` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=671 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: audit_logs
-- ----------------------------
DROP TABLE IF EXISTS `audit_logs`;
CREATE TABLE `audit_logs` (
  `id` int NOT NULL AUTO_INCREMENT,
  `user_id` int DEFAULT NULL,
  `username` varchar(50) NOT NULL,
  `action_type` varchar(30) NOT NULL DEFAULT 'query',
  `connection_id` int DEFAULT NULL,
  `connection_name` varchar(100) DEFAULT NULL,
  `db_type` varchar(20) DEFAULT NULL,
  `database_name` varchar(100) DEFAULT NULL,
  `sql_text` text,
  `sql_type` varchar(20) DEFAULT NULL,
  `execution_time_ms` float DEFAULT NULL,
  `affected_rows` int DEFAULT NULL,
  `rows_exported` int DEFAULT NULL,
  `export_format` varchar(10) DEFAULT NULL,
  `status` varchar(20) DEFAULT NULL,
  `error_message` text,
  `detail` text,
  `client_ip` varchar(50) DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `user_id` (`user_id`),
  KEY `connection_id` (`connection_id`),
  KEY `ix_audit_logs_id` (`id`),
  KEY `idx_audit_action_type` (`action_type`),
  CONSTRAINT `audit_logs_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=5079 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: backup_tasks
-- ----------------------------
DROP TABLE IF EXISTS `backup_tasks`;
CREATE TABLE `backup_tasks` (
  `id` int NOT NULL AUTO_INCREMENT,
  `instance_id` int NOT NULL,
  `database_name` varchar(100) DEFAULT NULL,
  `backup_type` varchar(20) NOT NULL,
  `file_path` varchar(500) DEFAULT NULL,
  `file_size` int DEFAULT NULL,
  `status` varchar(20) DEFAULT NULL,
  `error_message` text,
  `created_by` int DEFAULT NULL,
  `executed_at` datetime DEFAULT NULL,
  `completed_at` datetime DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `instance_id` (`instance_id`),
  KEY `created_by` (`created_by`),
  KEY `ix_backup_tasks_id` (`id`),
  CONSTRAINT `backup_tasks_ibfk_1` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`),
  CONSTRAINT `backup_tasks_ibfk_2` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=2 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: change_events
-- ----------------------------
DROP TABLE IF EXISTS `change_events`;
CREATE TABLE `change_events` (
  `id` int NOT NULL AUTO_INCREMENT,
  `instance_id` int DEFAULT NULL,
  `instance_name` varchar(100) DEFAULT NULL,
  `source` varchar(20) NOT NULL,
  `title` varchar(200) NOT NULL,
  `detail` text,
  `trace_id` varchar(64) DEFAULT NULL,
  `operator_id` int DEFAULT NULL,
  `operator_name` varchar(50) DEFAULT NULL,
  `occurred_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `operator_id` (`operator_id`),
  KEY `ix_change_events_instance_time` (`instance_id`,`occurred_at`),
  KEY `ix_change_events_id` (`id`),
  KEY `ix_change_events_instance_id` (`instance_id`),
  KEY `ix_change_events_source` (`source`),
  KEY `ix_change_events_source_time` (`source`,`occurred_at`),
  CONSTRAINT `change_events_ibfk_1` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE SET NULL,
  CONSTRAINT `change_events_ibfk_2` FOREIGN KEY (`operator_id`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB AUTO_INCREMENT=996 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: chatops_confirmations
-- ----------------------------
DROP TABLE IF EXISTS `chatops_confirmations`;
CREATE TABLE `chatops_confirmations` (
  `id` int NOT NULL AUTO_INCREMENT,
  `platform` varchar(20) NOT NULL,
  `open_id` varchar(120) NOT NULL,
  `user_id` int NOT NULL,
  `action` varchar(20) NOT NULL,
  `workflow_id` int NOT NULL,
  `comment` text,
  `status` varchar(20) NOT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `expires_at` datetime NOT NULL,
  `consumed_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `user_id` (`user_id`),
  KEY `ix_chatops_confirmations_id` (`id`),
  KEY `ix_chatops_confirmations_status` (`status`),
  KEY `ix_chatops_confirmations_open_id` (`open_id`),
  KEY `ix_chatops_confirmations_workflow_id` (`workflow_id`),
  CONSTRAINT `chatops_confirmations_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=41 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: chatops_users
-- ----------------------------
DROP TABLE IF EXISTS `chatops_users`;
CREATE TABLE `chatops_users` (
  `id` int NOT NULL AUTO_INCREMENT,
  `platform` varchar(20) NOT NULL,
  `open_id` varchar(120) NOT NULL,
  `display_name` varchar(120) DEFAULT NULL,
  `user_id` int NOT NULL,
  `enabled` tinyint(1) NOT NULL,
  `last_active_at` datetime DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `ix_chatops_platform_openid` (`platform`,`open_id`),
  KEY `user_id` (`user_id`),
  KEY `ix_chatops_users_open_id` (`open_id`),
  KEY `ix_chatops_users_id` (`id`),
  CONSTRAINT `chatops_users_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=26 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: data_classifications
-- ----------------------------
DROP TABLE IF EXISTS `data_classifications`;
CREATE TABLE `data_classifications` (
  `id` int NOT NULL AUTO_INCREMENT,
  `instance_id` int NOT NULL,
  `database_name` varchar(100) NOT NULL,
  `table_name` varchar(100) NOT NULL,
  `column_name` varchar(100) NOT NULL,
  `sensitive_type` varchar(50) DEFAULT NULL,
  `level` varchar(4) DEFAULT NULL,
  `source` varchar(10) NOT NULL,
  `reason` text,
  `updated_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_data_classification_col` (`instance_id`,`database_name`,`table_name`,`column_name`),
  KEY `ix_data_classification_inst_db` (`instance_id`,`database_name`),
  KEY `ix_data_classifications_instance_id` (`instance_id`),
  KEY `ix_data_classifications_id` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=36 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: db_connections
-- ----------------------------
DROP TABLE IF EXISTS `db_connections`;
CREATE TABLE `db_connections` (
  `id` int NOT NULL AUTO_INCREMENT,
  `name` varchar(100) NOT NULL,
  `db_type` varchar(20) NOT NULL,
  `host` varchar(255) NOT NULL,
  `port` int NOT NULL,
  `database` varchar(100) DEFAULT NULL,
  `username` varchar(100) DEFAULT NULL,
  `password_encrypted` text,
  `description` text,
  `color` varchar(20) DEFAULT NULL,
  `group_name` varchar(50) DEFAULT NULL,
  `limit` int DEFAULT NULL,
  `is_favorite` tinyint(1) DEFAULT NULL,
  `created_by` int NOT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  `extra_options` text,
  PRIMARY KEY (`id`),
  KEY `created_by` (`created_by`),
  KEY `ix_db_connections_id` (`id`),
  CONSTRAINT `db_connections_ibfk_1` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=206 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: db_instances
-- ----------------------------
DROP TABLE IF EXISTS `db_instances`;
CREATE TABLE `db_instances` (
  `id` int NOT NULL AUTO_INCREMENT,
  `name` varchar(100) NOT NULL,
  `db_type` varchar(20) NOT NULL,
  `host` varchar(255) NOT NULL,
  `port` int NOT NULL,
  `database` varchar(100) DEFAULT NULL,
  `username` varchar(100) DEFAULT NULL,
  `password_encrypted` text,
  `description` text,
  `color` varchar(20) DEFAULT NULL,
  `group_name` varchar(50) DEFAULT NULL,
  `limit` int DEFAULT NULL,
  `is_favorite` tinyint(1) DEFAULT NULL,
  `metadata_loaded` tinyint(1) DEFAULT NULL,
  `metadata_loaded_at` datetime DEFAULT NULL,
  `created_by` int NOT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  `extra_options` text,
  `env` varchar(20) NOT NULL DEFAULT 'dev',
  PRIMARY KEY (`id`),
  KEY `created_by` (`created_by`),
  KEY `ix_db_instances_id` (`id`),
  KEY `ix_db_instances_env` (`env`),
  CONSTRAINT `db_instances_ibfk_1` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=1468 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: escalation_policies
-- ----------------------------
DROP TABLE IF EXISTS `escalation_policies`;
CREATE TABLE `escalation_policies` (
  `id` int NOT NULL AUTO_INCREMENT,
  `name` varchar(100) NOT NULL,
  `description` text,
  `steps` text NOT NULL,
  `enabled` tinyint(1) NOT NULL,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `name` (`name`),
  KEY `created_by` (`created_by`),
  KEY `ix_escalation_policies_id` (`id`),
  CONSTRAINT `escalation_policies_ibfk_1` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=80 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: incident_cases
-- ----------------------------
DROP TABLE IF EXISTS `incident_cases`;
CREATE TABLE `incident_cases` (
  `id` int NOT NULL AUTO_INCREMENT,
  `instance_id` int NOT NULL,
  `db_type` varchar(32) DEFAULT NULL,
  `title` varchar(200) NOT NULL,
  `symptom` text,
  `root_cause` text,
  `resolution` text,
  `signature` json DEFAULT NULL,
  `fingerprint` varchar(64) DEFAULT NULL,
  `tags` json DEFAULT NULL,
  `source` varchar(16) NOT NULL,
  `status` varchar(16) NOT NULL,
  `hit_count` int NOT NULL,
  `effective_count` int NOT NULL,
  `ineffective_count` int NOT NULL,
  `last_hit_at` datetime DEFAULT NULL,
  `verified_at` datetime DEFAULT NULL,
  `source_alert_id` int DEFAULT NULL,
  `window_minutes` int DEFAULT NULL,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_case_instance_fp` (`instance_id`,`fingerprint`),
  KEY `created_by` (`created_by`),
  KEY `ix_incident_cases_status` (`status`),
  KEY `ix_incident_cases_id` (`id`),
  KEY `ix_incident_cases_instance_id` (`instance_id`),
  KEY `ix_incident_cases_fingerprint` (`fingerprint`),
  KEY `ix_incident_cases_db_type` (`db_type`),
  CONSTRAINT `incident_cases_ibfk_1` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `incident_cases_ibfk_2` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=530 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: instance_databases
-- ----------------------------
DROP TABLE IF EXISTS `instance_databases`;
CREATE TABLE `instance_databases` (
  `id` int NOT NULL AUTO_INCREMENT,
  `instance_id` int NOT NULL,
  `name` varchar(100) NOT NULL,
  `charset` varchar(50) DEFAULT NULL,
  `row_count` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `instance_id` (`instance_id`),
  KEY `ix_instance_databases_id` (`id`),
  CONSTRAINT `instance_databases_ibfk_1` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=81 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: instance_execution_leases
-- ----------------------------
DROP TABLE IF EXISTS `instance_execution_leases`;
CREATE TABLE `instance_execution_leases` (
  `instance_id` int NOT NULL AUTO_INCREMENT,
  `lease_token` varchar(64) NOT NULL,
  `workflow_id` int NOT NULL,
  `owner_user_id` int NOT NULL,
  `acquired_at` datetime NOT NULL,
  `expires_at` datetime NOT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`instance_id`)
) ENGINE=InnoDB AUTO_INCREMENT=1462 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: instance_permissions
-- ----------------------------
DROP TABLE IF EXISTS `instance_permissions`;
CREATE TABLE `instance_permissions` (
  `id` int NOT NULL AUTO_INCREMENT,
  `user_id` int NOT NULL,
  `instance_id` int NOT NULL,
  `databases` text NOT NULL,
  `permission_type` varchar(20) DEFAULT NULL,
  `reason` text,
  `status` varchar(20) DEFAULT NULL,
  `approved_by` int DEFAULT NULL,
  `approved_at` datetime DEFAULT NULL,
  `reject_reason` text,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  `table_scope` text,
  `row_filter` text,
  PRIMARY KEY (`id`),
  KEY `user_id` (`user_id`),
  KEY `instance_id` (`instance_id`),
  KEY `approved_by` (`approved_by`),
  KEY `ix_instance_permissions_id` (`id`),
  CONSTRAINT `instance_permissions_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`),
  CONSTRAINT `instance_permissions_ibfk_2` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`),
  CONSTRAINT `instance_permissions_ibfk_3` FOREIGN KEY (`approved_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=90 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: instance_tables
-- ----------------------------
DROP TABLE IF EXISTS `instance_tables`;
CREATE TABLE `instance_tables` (
  `id` int NOT NULL AUTO_INCREMENT,
  `database_id` int NOT NULL,
  `name` varchar(100) NOT NULL,
  `engine` varchar(50) DEFAULT NULL,
  `row_count` int DEFAULT NULL,
  `data_length` int DEFAULT NULL,
  `index_length` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `database_id` (`database_id`),
  KEY `ix_instance_tables_id` (`id`),
  CONSTRAINT `instance_tables_ibfk_1` FOREIGN KEY (`database_id`) REFERENCES `instance_databases` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: instance_topology
-- ----------------------------
DROP TABLE IF EXISTS `instance_topology`;
CREATE TABLE `instance_topology` (
  `id` int NOT NULL AUTO_INCREMENT,
  `instance_id` int NOT NULL,
  `parent_instance_id` int NOT NULL,
  `relation_type` varchar(30) NOT NULL,
  `app_name` varchar(100) DEFAULT NULL,
  `note` text,
  `enabled` tinyint(1) NOT NULL,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `instance_id` (`instance_id`),
  KEY `created_by` (`created_by`),
  KEY `ix_instance_topology_id` (`id`),
  KEY `ix_instance_topology_parent_instance_id` (`parent_instance_id`),
  KEY `ix_topology_parent` (`parent_instance_id`,`relation_type`),
  CONSTRAINT `instance_topology_ibfk_1` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `instance_topology_ibfk_2` FOREIGN KEY (`parent_instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `instance_topology_ibfk_3` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=468 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: kb_articles
-- ----------------------------
DROP TABLE IF EXISTS `kb_articles`;
CREATE TABLE `kb_articles` (
  `id` int NOT NULL AUTO_INCREMENT,
  `section_id` int NOT NULL,
  `category_id` int NOT NULL,
  `title` varchar(200) NOT NULL,
  `content` text NOT NULL,
  `summary` varchar(500) DEFAULT NULL,
  `tags` varchar(200) DEFAULT NULL,
  `sort_order` int DEFAULT NULL,
  `view_count` int DEFAULT NULL,
  `is_builtin` tinyint(1) DEFAULT NULL,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `section_id` (`section_id`),
  KEY `category_id` (`category_id`),
  KEY `created_by` (`created_by`),
  KEY `ix_kb_articles_id` (`id`),
  CONSTRAINT `kb_articles_ibfk_1` FOREIGN KEY (`section_id`) REFERENCES `kb_sections` (`id`),
  CONSTRAINT `kb_articles_ibfk_2` FOREIGN KEY (`category_id`) REFERENCES `kb_categories` (`id`),
  CONSTRAINT `kb_articles_ibfk_3` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=224 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: kb_categories
-- ----------------------------
DROP TABLE IF EXISTS `kb_categories`;
CREATE TABLE `kb_categories` (
  `id` int NOT NULL AUTO_INCREMENT,
  `db_type` varchar(30) NOT NULL,
  `display_name` varchar(50) NOT NULL,
  `icon` varchar(10) DEFAULT NULL,
  `color` varchar(20) DEFAULT NULL,
  `sort_order` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `db_type` (`db_type`),
  KEY `ix_kb_categories_id` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=55 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: kb_embeddings
-- ----------------------------
DROP TABLE IF EXISTS `kb_embeddings`;
CREATE TABLE `kb_embeddings` (
  `id` int NOT NULL AUTO_INCREMENT,
  `article_id` int NOT NULL,
  `category_id` int DEFAULT NULL,
  `db_type` varchar(30) DEFAULT NULL,
  `chunk_index` int NOT NULL,
  `title` varchar(200) DEFAULT NULL,
  `content` text NOT NULL,
  `embedding` text NOT NULL,
  `dim` int NOT NULL,
  `model` varchar(80) DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `ix_kb_embeddings_category_id` (`category_id`),
  KEY `ix_kb_emb_article_chunk` (`article_id`,`chunk_index`),
  KEY `ix_kb_embeddings_db_type` (`db_type`),
  KEY `ix_kb_embeddings_id` (`id`),
  KEY `ix_kb_emb_model` (`model`),
  KEY `ix_kb_embeddings_article_id` (`article_id`),
  CONSTRAINT `kb_embeddings_ibfk_1` FOREIGN KEY (`article_id`) REFERENCES `kb_articles` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB AUTO_INCREMENT=529 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: kb_sections
-- ----------------------------
DROP TABLE IF EXISTS `kb_sections`;
CREATE TABLE `kb_sections` (
  `id` int NOT NULL AUTO_INCREMENT,
  `category_id` int NOT NULL,
  `title` varchar(100) NOT NULL,
  `slug` varchar(50) NOT NULL,
  `sort_order` int DEFAULT NULL,
  `icon` varchar(20) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `category_id` (`category_id`),
  KEY `ix_kb_sections_id` (`id`),
  CONSTRAINT `kb_sections_ibfk_1` FOREIGN KEY (`category_id`) REFERENCES `kb_categories` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=182 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: login_attempts
-- ----------------------------
DROP TABLE IF EXISTS `login_attempts`;
CREATE TABLE `login_attempts` (
  `attempt_key` varchar(255) NOT NULL,
  `count` int NOT NULL,
  `first_at` datetime NOT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`attempt_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: maintenance_windows
-- ----------------------------
DROP TABLE IF EXISTS `maintenance_windows`;
CREATE TABLE `maintenance_windows` (
  `id` int NOT NULL AUTO_INCREMENT,
  `name` varchar(100) NOT NULL,
  `reason` text,
  `instance_ids` text,
  `metrics` text,
  `levels` text,
  `start_at` datetime NOT NULL,
  `end_at` datetime NOT NULL,
  `recurrence` varchar(10) NOT NULL,
  `recur_weekday` int DEFAULT NULL,
  `recur_until` date DEFAULT NULL,
  `enabled` tinyint(1) NOT NULL,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `created_by` (`created_by`),
  KEY `ix_maintenance_windows_start_end` (`start_at`,`end_at`),
  KEY `ix_maintenance_windows_id` (`id`),
  KEY `ix_maintenance_windows_start_at` (`start_at`),
  CONSTRAINT `maintenance_windows_ibfk_1` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=95 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: masking_rules
-- ----------------------------
DROP TABLE IF EXISTS `masking_rules`;
CREATE TABLE `masking_rules` (
  `id` int NOT NULL AUTO_INCREMENT,
  `name` varchar(100) NOT NULL,
  `instance_id` int DEFAULT NULL,
  `database_name` varchar(100) DEFAULT NULL,
  `table_name` varchar(100) NOT NULL,
  `column_name` varchar(100) NOT NULL,
  `mask_type` varchar(20) NOT NULL,
  `custom_pattern` varchar(255) DEFAULT NULL,
  `custom_replacement` varchar(100) DEFAULT NULL,
  `plaintext_roles` varchar(200) DEFAULT NULL,
  `enabled` int DEFAULT NULL,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `instance_id` (`instance_id`),
  KEY `created_by` (`created_by`),
  KEY `ix_masking_rules_id` (`id`),
  CONSTRAINT `masking_rules_ibfk_1` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`),
  CONSTRAINT `masking_rules_ibfk_2` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=794 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: metric_targets
-- ----------------------------
DROP TABLE IF EXISTS `metric_targets`;
CREATE TABLE `metric_targets` (
  `id` int NOT NULL AUTO_INCREMENT,
  `instance_id` int NOT NULL,
  `enabled` tinyint(1) NOT NULL,
  `interval_seconds` int NOT NULL,
  `last_scrape_at` datetime DEFAULT NULL,
  `last_error` text,
  `consecutive_failures` int NOT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `instance_id` (`instance_id`),
  KEY `ix_metric_targets_id` (`id`),
  CONSTRAINT `metric_targets_ibfk_1` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB AUTO_INCREMENT=2 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: oncall_overrides
-- ----------------------------
DROP TABLE IF EXISTS `oncall_overrides`;
CREATE TABLE `oncall_overrides` (
  `id` int NOT NULL AUTO_INCREMENT,
  `schedule_id` int NOT NULL,
  `user_id` int NOT NULL,
  `start_at` datetime NOT NULL,
  `end_at` datetime NOT NULL,
  `reason` varchar(255) DEFAULT NULL,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `user_id` (`user_id`),
  KEY `created_by` (`created_by`),
  KEY `ix_oncall_overrides_schedule_id` (`schedule_id`),
  KEY `ix_oncall_overrides_window` (`schedule_id`,`start_at`,`end_at`),
  KEY `ix_oncall_overrides_id` (`id`),
  CONSTRAINT `oncall_overrides_ibfk_1` FOREIGN KEY (`schedule_id`) REFERENCES `oncall_schedules` (`id`) ON DELETE CASCADE,
  CONSTRAINT `oncall_overrides_ibfk_2` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE,
  CONSTRAINT `oncall_overrides_ibfk_3` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=2 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: oncall_schedules
-- ----------------------------
DROP TABLE IF EXISTS `oncall_schedules`;
CREATE TABLE `oncall_schedules` (
  `id` int NOT NULL AUTO_INCREMENT,
  `name` varchar(100) NOT NULL,
  `description` text,
  `instance_ids` text,
  `rotation` varchar(10) NOT NULL,
  `anchor_at` datetime NOT NULL,
  `members` text NOT NULL,
  `enabled` tinyint(1) NOT NULL,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `name` (`name`),
  KEY `created_by` (`created_by`),
  KEY `ix_oncall_schedules_enabled` (`enabled`),
  KEY `ix_oncall_schedules_id` (`id`),
  CONSTRAINT `oncall_schedules_ibfk_1` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=3 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: ops_tasks
-- ----------------------------
DROP TABLE IF EXISTS `ops_tasks`;
CREATE TABLE `ops_tasks` (
  `id` int NOT NULL AUTO_INCREMENT,
  `task_id` varchar(48) NOT NULL,
  `kind` varchar(16) NOT NULL,
  `instance_id` int NOT NULL,
  `instance_name` varchar(100) DEFAULT NULL,
  `started_by` int DEFAULT NULL,
  `started_by_name` varchar(64) DEFAULT NULL,
  `database_name` varchar(128) DEFAULT NULL,
  `table_name` varchar(128) DEFAULT NULL,
  `status` varchar(24) NOT NULL,
  `phase` varchar(32) DEFAULT NULL,
  `progress_pct` float NOT NULL,
  `total_rows` int DEFAULT NULL,
  `processed_rows` int DEFAULT NULL,
  `deleted_rows` int DEFAULT NULL,
  `current_batch` int DEFAULT NULL,
  `total_batches` int DEFAULT NULL,
  `pid` int DEFAULT NULL,
  `params` text,
  `state` text,
  `error_message` text,
  `heartbeat_at` datetime DEFAULT NULL,
  `started_at` datetime DEFAULT NULL,
  `completed_at` datetime DEFAULT NULL,
  `created_at` datetime DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `ix_ops_tasks_task_id` (`task_id`),
  KEY `ix_ops_tasks_status` (`status`),
  KEY `ix_ops_tasks_kind` (`kind`),
  KEY `ix_ops_tasks_instance_id` (`instance_id`),
  KEY `ix_ops_tasks_id` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=38 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: playbook_runs
-- ----------------------------
DROP TABLE IF EXISTS `playbook_runs`;
CREATE TABLE `playbook_runs` (
  `id` int NOT NULL AUTO_INCREMENT,
  `playbook_id` int DEFAULT NULL,
  `playbook_name` varchar(100) DEFAULT NULL,
  `event_id` int DEFAULT NULL,
  `instance_id` int DEFAULT NULL,
  `status` varchar(20) NOT NULL,
  `current_step` int NOT NULL,
  `total_steps` int NOT NULL,
  `next_due_at` datetime DEFAULT NULL,
  `context` text,
  `started_at` datetime DEFAULT NULL,
  `finished_at` datetime DEFAULT NULL,
  `triggered_by` int DEFAULT NULL,
  `error` text,
  PRIMARY KEY (`id`),
  KEY `triggered_by` (`triggered_by`),
  KEY `ix_playbook_runs_status_due` (`status`,`next_due_at`),
  KEY `ix_playbook_runs_playbook_id` (`playbook_id`),
  KEY `ix_playbook_runs_status` (`status`),
  KEY `ix_playbook_runs_event_id` (`event_id`),
  KEY `ix_playbook_runs_id` (`id`),
  KEY `ix_playbook_runs_next_due_at` (`next_due_at`),
  KEY `ix_playbook_runs_instance_id` (`instance_id`),
  CONSTRAINT `playbook_runs_ibfk_1` FOREIGN KEY (`playbook_id`) REFERENCES `playbooks` (`id`) ON DELETE SET NULL,
  CONSTRAINT `playbook_runs_ibfk_2` FOREIGN KEY (`event_id`) REFERENCES `alert_events` (`id`) ON DELETE SET NULL,
  CONSTRAINT `playbook_runs_ibfk_3` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE SET NULL,
  CONSTRAINT `playbook_runs_ibfk_4` FOREIGN KEY (`triggered_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=373 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: playbook_step_runs
-- ----------------------------
DROP TABLE IF EXISTS `playbook_step_runs`;
CREATE TABLE `playbook_step_runs` (
  `id` int NOT NULL AUTO_INCREMENT,
  `run_id` int NOT NULL,
  `step_index` int NOT NULL,
  `step_type` varchar(20) NOT NULL,
  `title` varchar(200) DEFAULT NULL,
  `status` varchar(20) NOT NULL,
  `started_at` datetime DEFAULT NULL,
  `finished_at` datetime DEFAULT NULL,
  `detail` text,
  `error` text,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `ix_playbook_step_runs_created_at` (`created_at`),
  KEY `ix_playbook_step_runs_run_id` (`run_id`),
  KEY `ix_playbook_step_runs_run_step` (`run_id`,`step_index`),
  KEY `ix_playbook_step_runs_id` (`id`),
  CONSTRAINT `playbook_step_runs_ibfk_1` FOREIGN KEY (`run_id`) REFERENCES `playbook_runs` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB AUTO_INCREMENT=528 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: playbooks
-- ----------------------------
DROP TABLE IF EXISTS `playbooks`;
CREATE TABLE `playbooks` (
  `id` int NOT NULL AUTO_INCREMENT,
  `name` varchar(100) NOT NULL,
  `description` text,
  `steps` text NOT NULL,
  `instance_ids` text,
  `enabled` tinyint(1) NOT NULL,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `name` (`name`),
  KEY `created_by` (`created_by`),
  KEY `ix_playbooks_id` (`id`),
  CONSTRAINT `playbooks_ibfk_1` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=405 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: query_favorites
-- ----------------------------
DROP TABLE IF EXISTS `query_favorites`;
CREATE TABLE `query_favorites` (
  `id` int NOT NULL AUTO_INCREMENT,
  `user_id` int NOT NULL,
  `connection_id` int DEFAULT NULL,
  `title` varchar(200) NOT NULL,
  `description` text,
  `sql_text` text NOT NULL,
  `db_type` varchar(20) DEFAULT NULL,
  `database_name` varchar(100) DEFAULT NULL,
  `tags` varchar(500) DEFAULT NULL,
  `is_public` tinyint(1) DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `user_id` (`user_id`),
  KEY `ix_query_favorites_id` (`id`),
  KEY `query_favorites_ibfk_2_new` (`connection_id`),
  CONSTRAINT `query_favorites_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`),
  CONSTRAINT `query_favorites_ibfk_2_new` FOREIGN KEY (`connection_id`) REFERENCES `db_instances` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=5 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: scheduled_backups
-- ----------------------------
DROP TABLE IF EXISTS `scheduled_backups`;
CREATE TABLE `scheduled_backups` (
  `id` int NOT NULL AUTO_INCREMENT,
  `instance_id` int NOT NULL,
  `database_name` varchar(100) DEFAULT NULL,
  `backup_type` varchar(20) DEFAULT NULL,
  `schedule_cron` varchar(50) NOT NULL,
  `enabled` int DEFAULT NULL,
  `retention_days` int DEFAULT NULL,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `instance_id` (`instance_id`),
  KEY `created_by` (`created_by`),
  KEY `ix_scheduled_backups_id` (`id`),
  CONSTRAINT `scheduled_backups_ibfk_1` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`),
  CONSTRAINT `scheduled_backups_ibfk_2` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: scheduled_tasks
-- ----------------------------
DROP TABLE IF EXISTS `scheduled_tasks`;
CREATE TABLE `scheduled_tasks` (
  `id` int NOT NULL AUTO_INCREMENT,
  `name` varchar(255) NOT NULL,
  `description` text,
  `sql_content` text NOT NULL,
  `instance_id` int NOT NULL,
  `database_name` varchar(100) NOT NULL,
  `cron_expression` varchar(100) NOT NULL,
  `enabled` tinyint(1) DEFAULT NULL,
  `created_by` int NOT NULL,
  `last_run_at` datetime DEFAULT NULL,
  `next_run_at` datetime DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=2 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: scheduler_leases
-- ----------------------------
DROP TABLE IF EXISTS `scheduler_leases`;
CREATE TABLE `scheduler_leases` (
  `name` varchar(64) NOT NULL,
  `owner_token` varchar(64) NOT NULL,
  `acquired_at` datetime NOT NULL,
  `expires_at` datetime NOT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: slo_definitions
-- ----------------------------
DROP TABLE IF EXISTS `slo_definitions`;
CREATE TABLE `slo_definitions` (
  `id` int NOT NULL AUTO_INCREMENT,
  `instance_id` int NOT NULL,
  `sli_type` varchar(32) NOT NULL,
  `name` varchar(100) DEFAULT NULL,
  `target` float NOT NULL,
  `window_days` int NOT NULL,
  `enabled` tinyint(1) NOT NULL,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_slo_instance_sli` (`instance_id`,`sli_type`),
  KEY `created_by` (`created_by`),
  KEY `ix_slo_definitions_id` (`id`),
  KEY `ix_slo_definitions_instance_id` (`instance_id`),
  CONSTRAINT `slo_definitions_ibfk_1` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`) ON DELETE CASCADE,
  CONSTRAINT `slo_definitions_ibfk_2` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=186 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: slow_log_imports
-- ----------------------------
DROP TABLE IF EXISTS `slow_log_imports`;
CREATE TABLE `slow_log_imports` (
  `id` int NOT NULL AUTO_INCREMENT,
  `instance_id` int NOT NULL,
  `format` varchar(20) NOT NULL,
  `filename` varchar(255) DEFAULT NULL,
  `content_sha256` varchar(64) NOT NULL,
  `file_size` int NOT NULL,
  `line_count` int NOT NULL,
  `total_entries` int NOT NULL,
  `bad_lines` int NOT NULL,
  `bad_samples` text,
  `result_json` text,
  `imported_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_slow_log_import_inst_sha` (`instance_id`,`content_sha256`),
  KEY `imported_by` (`imported_by`),
  KEY `ix_slow_log_imports_instance_id` (`instance_id`),
  KEY `ix_slow_log_imports_id` (`id`),
  KEY `ix_slow_log_import_inst_created` (`instance_id`,`created_at`),
  CONSTRAINT `slow_log_imports_ibfk_1` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`),
  CONSTRAINT `slow_log_imports_ibfk_2` FOREIGN KEY (`imported_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=36 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: slow_queries
-- ----------------------------
DROP TABLE IF EXISTS `slow_queries`;
CREATE TABLE `slow_queries` (
  `id` int NOT NULL AUTO_INCREMENT,
  `connection_id` int DEFAULT NULL,
  `connection_name` varchar(100) DEFAULT NULL,
  `user_id` int DEFAULT NULL,
  `username` varchar(50) DEFAULT NULL,
  `sql_text` text NOT NULL,
  `execution_time_ms` float NOT NULL,
  `threshold_ms` float DEFAULT NULL,
  `database_name` varchar(100) DEFAULT NULL,
  `rows_examined` int DEFAULT NULL,
  `rows_returned` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `connection_id` (`connection_id`),
  KEY `user_id` (`user_id`),
  KEY `ix_slow_queries_id` (`id`),
  CONSTRAINT `slow_queries_ibfk_1` FOREIGN KEY (`connection_id`) REFERENCES `db_connections` (`id`),
  CONSTRAINT `slow_queries_ibfk_2` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: sql_audit_rules
-- ----------------------------
DROP TABLE IF EXISTS `sql_audit_rules`;
CREATE TABLE `sql_audit_rules` (
  `id` int NOT NULL AUTO_INCREMENT,
  `name` varchar(100) NOT NULL,
  `code` varchar(64) DEFAULT NULL,
  `enabled` int NOT NULL,
  `match_type` varchar(20) NOT NULL,
  `pattern` text,
  `applies_to_type` varchar(100) DEFAULT NULL,
  `action` varchar(20) NOT NULL,
  `severity` varchar(10) NOT NULL,
  `statement_type` varchar(20) DEFAULT NULL,
  `scope_type` varchar(20) NOT NULL,
  `scope_value` varchar(100) DEFAULT NULL,
  `description` text,
  `suggestion` text,
  `priority` int NOT NULL,
  `is_builtin` int NOT NULL,
  `hit_count` int NOT NULL,
  `last_hit_at` datetime DEFAULT NULL,
  `created_by` int DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `code` (`code`),
  KEY `created_by` (`created_by`),
  KEY `ix_sql_audit_rules_enabled_priority` (`enabled`,`priority`),
  KEY `ix_sql_audit_rules_id` (`id`),
  CONSTRAINT `sql_audit_rules_ibfk_1` FOREIGN KEY (`created_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=137 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: sql_workflows
-- ----------------------------
DROP TABLE IF EXISTS `sql_workflows`;
CREATE TABLE `sql_workflows` (
  `id` int NOT NULL AUTO_INCREMENT,
  `title` varchar(255) NOT NULL,
  `sql_content` text NOT NULL,
  `sql_type` varchar(20) DEFAULT NULL,
  `risk_level` varchar(20) DEFAULT NULL,
  `instance_id` int NOT NULL,
  `database_name` varchar(100) NOT NULL,
  `estimated_affected_rows` int DEFAULT NULL,
  `status` varchar(20) DEFAULT NULL,
  `applicant_id` int NOT NULL,
  `approver_id` int DEFAULT NULL,
  `approve_comment` text,
  `executed_at` datetime DEFAULT NULL,
  `execution_result` text,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  `approval_plan` text,
  `current_level` int DEFAULT '1',
  `total_levels` int DEFAULT '0',
  `template_id` int DEFAULT NULL,
  `env` varchar(20) DEFAULT NULL,
  `sql_hash` varchar(64) DEFAULT NULL,
  `kind` varchar(20) NOT NULL DEFAULT 'change',
  `parent_id` int DEFAULT NULL,
  `rollback_workflow_id` int DEFAULT NULL,
  `rollback_override` tinyint(1) NOT NULL DEFAULT '0',
  `review_snapshot` text,
  PRIMARY KEY (`id`),
  KEY `instance_id` (`instance_id`),
  KEY `applicant_id` (`applicant_id`),
  KEY `approver_id` (`approver_id`),
  KEY `ix_sql_workflows_id` (`id`),
  CONSTRAINT `sql_workflows_ibfk_1` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`),
  CONSTRAINT `sql_workflows_ibfk_2` FOREIGN KEY (`applicant_id`) REFERENCES `users` (`id`),
  CONSTRAINT `sql_workflows_ibfk_3` FOREIGN KEY (`approver_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=1104 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: sso_auth_states
-- ----------------------------
DROP TABLE IF EXISTS `sso_auth_states`;
CREATE TABLE `sso_auth_states` (
  `state_hash` varchar(64) NOT NULL,
  `provider_id` int NOT NULL,
  `payload` text NOT NULL,
  `binding_hash` varchar(64) NOT NULL,
  `expires_at` datetime NOT NULL,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`state_hash`),
  KEY `ix_sso_auth_states_expires_at` (`expires_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: sso_login_codes
-- ----------------------------
DROP TABLE IF EXISTS `sso_login_codes`;
CREATE TABLE `sso_login_codes` (
  `code_hash` varchar(64) NOT NULL,
  `user_id` int NOT NULL,
  `expires_at` datetime NOT NULL,
  `consumed_at` datetime DEFAULT NULL,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`code_hash`),
  KEY `user_id` (`user_id`),
  KEY `ix_sso_login_codes_expires_at` (`expires_at`),
  CONSTRAINT `sso_login_codes_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: sso_providers
-- ----------------------------
DROP TABLE IF EXISTS `sso_providers`;
CREATE TABLE `sso_providers` (
  `id` int NOT NULL AUTO_INCREMENT,
  `name` varchar(100) NOT NULL,
  `type` varchar(20) NOT NULL,
  `config` text NOT NULL,
  `enabled` tinyint(1) DEFAULT NULL,
  `auto_create_user` tinyint(1) DEFAULT NULL,
  `default_role` varchar(20) DEFAULT NULL,
  `group_role_map` text,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `name` (`name`),
  KEY `ix_sso_providers_id` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=101 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: switchover_tasks
-- ----------------------------
DROP TABLE IF EXISTS `switchover_tasks`;
CREATE TABLE `switchover_tasks` (
  `id` int NOT NULL AUTO_INCREMENT,
  `task_no` varchar(32) NOT NULL,
  `action` varchar(40) NOT NULL,
  `source_instance_id` int DEFAULT NULL,
  `source_instance_name` varchar(100) DEFAULT NULL,
  `target_instance_id` int DEFAULT NULL,
  `target_instance_name` varchar(100) DEFAULT NULL,
  `status` varchar(24) NOT NULL,
  `phase` varchar(40) DEFAULT NULL,
  `precheck` text,
  `plan` text,
  `steps` text,
  `verify` text,
  `options` text,
  `error` text,
  `operator_id` int DEFAULT NULL,
  `operator_name` varchar(50) DEFAULT NULL,
  `started_at` datetime DEFAULT NULL,
  `finished_at` datetime DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `ix_switchover_tasks_task_no` (`task_no`),
  KEY `operator_id` (`operator_id`),
  KEY `ix_switchover_tasks_source_instance_id` (`source_instance_id`),
  KEY `ix_switchover_status_time` (`status`,`created_at`),
  KEY `ix_switchover_tasks_id` (`id`),
  KEY `ix_switchover_pair` (`source_instance_id`,`target_instance_id`),
  KEY `ix_switchover_tasks_target_instance_id` (`target_instance_id`),
  KEY `ix_switchover_tasks_status` (`status`),
  CONSTRAINT `switchover_tasks_ibfk_1` FOREIGN KEY (`source_instance_id`) REFERENCES `db_instances` (`id`) ON DELETE SET NULL,
  CONSTRAINT `switchover_tasks_ibfk_2` FOREIGN KEY (`target_instance_id`) REFERENCES `db_instances` (`id`) ON DELETE SET NULL,
  CONSTRAINT `switchover_tasks_ibfk_3` FOREIGN KEY (`operator_id`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB AUTO_INCREMENT=102 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: tablespace_snapshots
-- ----------------------------
DROP TABLE IF EXISTS `tablespace_snapshots`;
CREATE TABLE `tablespace_snapshots` (
  `id` int NOT NULL AUTO_INCREMENT,
  `instance_id` int NOT NULL,
  `db_type` varchar(20) DEFAULT NULL,
  `schema_name` varchar(128) NOT NULL,
  `table_name` varchar(128) NOT NULL,
  `data_bytes` bigint DEFAULT NULL,
  `index_bytes` bigint DEFAULT NULL,
  `total_bytes` bigint DEFAULT NULL,
  `data_free_bytes` bigint DEFAULT NULL,
  `row_count` bigint DEFAULT NULL,
  `captured_on` date NOT NULL,
  `captured_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_tablespace_snapshot_day` (`instance_id`,`schema_name`,`table_name`,`captured_on`),
  KEY `ix_tablespace_snapshot_inst_day` (`instance_id`,`captured_on`),
  KEY `ix_tablespace_snapshots_instance_id` (`instance_id`),
  KEY `ix_tablespace_snapshots_id` (`id`),
  KEY `ix_tablespace_snapshots_captured_on` (`captured_on`)
) ENGINE=InnoDB AUTO_INCREMENT=2700 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: task_executions
-- ----------------------------
DROP TABLE IF EXISTS `task_executions`;
CREATE TABLE `task_executions` (
  `id` int NOT NULL AUTO_INCREMENT,
  `task_id` int NOT NULL,
  `status` enum('RUNNING','SUCCESS','FAILED','TIMEOUT') NOT NULL,
  `started_at` datetime NOT NULL,
  `finished_at` datetime DEFAULT NULL,
  `duration_ms` int DEFAULT NULL,
  `error_message` text,
  `result_summary` text,
  PRIMARY KEY (`id`),
  KEY `ix_task_executions_task_id` (`task_id`)
) ENGINE=InnoDB AUTO_INCREMENT=120 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: token_revocations
-- ----------------------------
DROP TABLE IF EXISTS `token_revocations`;
CREATE TABLE `token_revocations` (
  `token_hash` varchar(64) NOT NULL,
  `expires_at` datetime NOT NULL,
  `revoked_at` datetime NOT NULL,
  `reason` varchar(30) NOT NULL,
  PRIMARY KEY (`token_hash`),
  KEY `ix_token_revocations_expires_at` (`expires_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: user_instance_access
-- ----------------------------
DROP TABLE IF EXISTS `user_instance_access`;
CREATE TABLE `user_instance_access` (
  `id` int NOT NULL AUTO_INCREMENT,
  `user_id` int NOT NULL,
  `instance_id` int NOT NULL,
  `databases` text NOT NULL,
  `permission_type` varchar(20) DEFAULT NULL,
  `from_permission_id` int DEFAULT NULL,
  `granted_by` int NOT NULL,
  `granted_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `expires_at` datetime DEFAULT NULL,
  `table_scope` text,
  `row_filter` text,
  PRIMARY KEY (`id`),
  KEY `user_id` (`user_id`),
  KEY `instance_id` (`instance_id`),
  KEY `granted_by` (`granted_by`),
  KEY `ix_user_instance_access_id` (`id`),
  CONSTRAINT `user_instance_access_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`),
  CONSTRAINT `user_instance_access_ibfk_2` FOREIGN KEY (`instance_id`) REFERENCES `db_instances` (`id`),
  CONSTRAINT `user_instance_access_ibfk_3` FOREIGN KEY (`granted_by`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=1151 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: user_totp
-- ----------------------------
DROP TABLE IF EXISTS `user_totp`;
CREATE TABLE `user_totp` (
  `user_id` int NOT NULL,
  `secret_encrypted` varchar(500) NOT NULL,
  `enabled` tinyint(1) NOT NULL DEFAULT '0',
  `backup_codes` text,
  `backup_codes_used` int NOT NULL DEFAULT '0',
  `last_used_step` bigint DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `enabled_at` datetime DEFAULT NULL,
  `last_verified_at` datetime DEFAULT NULL,
  PRIMARY KEY (`user_id`),
  CONSTRAINT `user_totp_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: users
-- ----------------------------
DROP TABLE IF EXISTS `users`;
CREATE TABLE `users` (
  `id` int NOT NULL AUTO_INCREMENT,
  `username` varchar(50) NOT NULL,
  `email` varchar(100) NOT NULL,
  `hashed_password` varchar(200) DEFAULT NULL,
  `full_name` varchar(100) DEFAULT NULL,
  `role` varchar(20) DEFAULT NULL,
  `is_active` tinyint(1) DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime DEFAULT NULL,
  `last_login` datetime DEFAULT NULL,
  `auth_source` varchar(20) NOT NULL DEFAULT 'local',
  `external_id` varchar(200) DEFAULT NULL,
  `sso_provider_id` int DEFAULT NULL,
  `token_version` int NOT NULL DEFAULT '0',
  PRIMARY KEY (`id`),
  UNIQUE KEY `ix_users_email` (`email`),
  UNIQUE KEY `ix_users_username` (`username`),
  KEY `ix_users_id` (`id`),
  KEY `ix_users_external_id` (`external_id`)
) ENGINE=InnoDB AUTO_INCREMENT=1582 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: workflow_approvals
-- ----------------------------
DROP TABLE IF EXISTS `workflow_approvals`;
CREATE TABLE `workflow_approvals` (
  `id` int NOT NULL AUTO_INCREMENT,
  `workflow_id` int NOT NULL,
  `level` int NOT NULL,
  `mode` varchar(10) DEFAULT NULL,
  `approver_id` int NOT NULL,
  `status` varchar(20) DEFAULT NULL,
  `comment` text,
  `acted_at` datetime DEFAULT NULL,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `ix_workflow_approvals_workflow_id` (`workflow_id`),
  KEY `ix_workflow_approvals_status` (`status`),
  KEY `ix_workflow_approvals_id` (`id`),
  KEY `ix_workflow_approvals_approver_id` (`approver_id`),
  CONSTRAINT `workflow_approvals_ibfk_1` FOREIGN KEY (`workflow_id`) REFERENCES `sql_workflows` (`id`),
  CONSTRAINT `workflow_approvals_ibfk_2` FOREIGN KEY (`approver_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=3501 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: workflow_execution_attempts
-- ----------------------------
DROP TABLE IF EXISTS `workflow_execution_attempts`;
CREATE TABLE `workflow_execution_attempts` (
  `id` int NOT NULL AUTO_INCREMENT,
  `workflow_id` int NOT NULL,
  `attempt_no` int NOT NULL,
  `executor_id` int NOT NULL,
  `sql_hash` varchar(64) NOT NULL,
  `started_at` datetime NOT NULL,
  `finished_at` datetime DEFAULT NULL,
  `outcome` varchar(20) NOT NULL,
  `affected_rows` int DEFAULT NULL,
  `error_message` text,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_workflow_attempt_no` (`workflow_id`,`attempt_no`),
  KEY `ix_workflow_execution_attempts_id` (`id`),
  KEY `ix_workflow_attempts_outcome_started` (`outcome`,`started_at`),
  KEY `ix_workflow_execution_attempts_workflow_id` (`workflow_id`),
  CONSTRAINT `workflow_execution_attempts_ibfk_1` FOREIGN KEY (`workflow_id`) REFERENCES `sql_workflows` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=462 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ----------------------------
-- Table: workflow_rollback_plans
-- ----------------------------
DROP TABLE IF EXISTS `workflow_rollback_plans`;
CREATE TABLE `workflow_rollback_plans` (
  `id` int NOT NULL AUTO_INCREMENT,
  `workflow_id` int NOT NULL,
  `state` varchar(20) NOT NULL,
  `reason` varchar(255) DEFAULT NULL,
  `sql_content` text,
  `sql_hash` varchar(64) DEFAULT NULL,
  `evidence` text,
  `created_at` datetime DEFAULT CURRENT_TIMESTAMP,
  `consumed_by_workflow_id` int DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `workflow_id` (`workflow_id`),
  KEY `ix_workflow_rollback_plans_id` (`id`),
  CONSTRAINT `workflow_rollback_plans_ibfk_1` FOREIGN KEY (`workflow_id`) REFERENCES `sql_workflows` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=259 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ----------------------------
-- 默认管理员账号（用户名 admin / 密码 Admin@123456）
-- 哈希取自当前库 users 表实际值，PBKDF2-SHA256
-- ----------------------------
INSERT INTO `users` (`username`, `email`, `hashed_password`, `full_name`, `role`, `is_active`) VALUES
('admin', 'admin@dbmanager.com', 'pbkdf2:sha256:260000$66094524ce4158f72bdce1cd9006a6d4$02adf84c16bd3289f770929149e15162e2e3736cf727814125a6c25f6919d1de', '系统管理员', 'admin', 1);

SET FOREIGN_KEY_CHECKS = 1;
