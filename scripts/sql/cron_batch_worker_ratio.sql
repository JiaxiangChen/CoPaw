-- Existing installations only. Fresh installations have these columns.
ALTER TABLE swe_cron_job_states
  ADD COLUMN batch_worker_ratio TINYINT UNSIGNED NOT NULL DEFAULT 100 COMMENT '父任务最大 Worker 占用比例',
  ADD COLUMN batch_worker_ratio_updated_at DATETIME(6) NULL COMMENT '比例实际变更时间，UTC',
  ADD COLUMN batch_worker_ratio_updated_by VARCHAR(128) NULL COMMENT '比例实际变更操作人',
  ADD KEY idx_managed_state_worker_ratio (source_id, batch_worker_ratio);
