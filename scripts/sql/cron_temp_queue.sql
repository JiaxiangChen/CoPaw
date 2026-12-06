-- 存量库升级。新装库使用 cron_phase2_manual_create.sql。
ALTER TABLE swe_cron_job_states
  ADD COLUMN temp_queue_invalidation_version BIGINT NOT NULL DEFAULT 0 COMMENT '临时任务失效水位';
ALTER TABLE swe_cron_execution_runs
  ADD COLUMN temp_queue_generation BIGINT UNSIGNED DEFAULT NULL COMMENT '临时尝试进入待领时的清空代号',
  ADD KEY idx_managed_run_temp_clear (source_id, status, temp_queue_generation, queue_order);
ALTER TABLE swe_cron_managed_trigger_receipts
  ADD COLUMN origin VARCHAR(16) NOT NULL DEFAULT 'cron' COMMENT '正常批与临时队列来源',
  ADD KEY idx_managed_receipt_origin (source_id, origin, logical_fire_at);

CREATE TABLE IF NOT EXISTS swe_cron_temp_queue_control (
  source_id VARCHAR(128) NOT NULL PRIMARY KEY COMMENT '渠道标识，空值保留给清空代号发号行',
  paused TINYINT(1) NOT NULL DEFAULT 0 COMMENT '是否暂停临时领取',
  generation BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '已提交的清空代号',
  cleared_by VARCHAR(128) DEFAULT NULL COMMENT '清空操作者',
  cleared_at DATETIME(6) DEFAULT NULL COMMENT '清空提交时间'
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin
COMMENT='Scheduler新版临时队列渠道开关与清空边界';

INSERT IGNORE INTO swe_cron_temp_queue_control (source_id) VALUES ('');

CREATE TABLE IF NOT EXISTS swe_cron_temp_queue_requests (
  request_pk CHAR(64) NOT NULL PRIMARY KEY COMMENT '请求内部幂等键',
  request_id VARCHAR(128) NOT NULL COMMENT '调用方请求号',
  request_scope CHAR(64) NOT NULL COMMENT '调用入口及身份范围',
  request_hash CHAR(64) NOT NULL COMMENT '有序请求内容摘要',
  entry_point VARCHAR(16) NOT NULL COMMENT '外部批量或内部单条入口',
  actor_id VARCHAR(128) NOT NULL COMMENT '原请求操作者',
  remote_ip VARCHAR(64) DEFAULT NULL COMMENT '调用来源地址',
  accepted_generation BIGINT UNSIGNED NOT NULL COMMENT '受理时的清空代号',
  accepted_at DATETIME(6) NOT NULL COMMENT '持久受理时间',
  item_count INT UNSIGNED NOT NULL COMMENT '输入项数',
  next_item_index INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '下一待处理项',
  status VARCHAR(16) NOT NULL COMMENT '处理状态',
  lease_owner VARCHAR(64) NOT NULL DEFAULT '' COMMENT '当前处理租约持有者',
  lease_until DATETIME(6) DEFAULT NULL COMMENT '处理租约到期时间',
  UNIQUE KEY uk_temp_request (request_scope, request_id),
  KEY idx_temp_recovery (entry_point, status, lease_until, accepted_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin
COMMENT='Scheduler新版临时队列请求受理与租约表';

CREATE TABLE IF NOT EXISTS swe_cron_temp_queue_request_items (
  request_pk CHAR(64) NOT NULL COMMENT '请求内部幂等键',
  item_index INT UNSIGNED NOT NULL COMMENT '输入项顺位',
  tenant_id VARCHAR(128) NOT NULL COMMENT '目标租户',
  source_id VARCHAR(128) NOT NULL COMMENT '目标来源',
  agent_id VARCHAR(128) NOT NULL COMMENT '目标智能体',
  job_id VARCHAR(128) NOT NULL COMMENT '目标任务',
  outcome VARCHAR(16) NOT NULL DEFAULT 'pending' COMMENT '处理结果',
  reason VARCHAR(64) DEFAULT NULL COMMENT '结果原因',
  batch_id VARCHAR(64) DEFAULT NULL COMMENT '关联批次',
  execution_id VARCHAR(64) DEFAULT NULL COMMENT '关联执行',
  execution_status VARCHAR(32) DEFAULT NULL COMMENT '处理时的执行状态',
  attempt INT UNSIGNED DEFAULT NULL COMMENT '处理时的尝试次数',
  processed_at DATETIME(6) DEFAULT NULL COMMENT '结果提交时间',
  PRIMARY KEY (request_pk, item_index)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin
COMMENT='Scheduler新版临时队列逐项处理结果表';
