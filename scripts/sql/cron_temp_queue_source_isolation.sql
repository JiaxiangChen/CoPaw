-- 仅用于已经安装单例控制表的存量临时队列。执行前停止旧版临时队列写入。
ALTER TABLE swe_cron_temp_queue_control
  ADD COLUMN source_id VARCHAR(128) NOT NULL DEFAULT '' COMMENT '渠道标识，空值保留给清空代号发号行',
  DROP PRIMARY KEY,
  DROP COLUMN id,
  ADD PRIMARY KEY (source_id);

-- 旧版已生效的暂停和清空边界转入各已有渠道，原行保留为发号行。
INSERT INTO swe_cron_temp_queue_control (source_id, paused, generation, cleared_by, cleared_at)
SELECT sources.source_id, legacy.paused, legacy.generation, legacy.cleared_by, legacy.cleared_at
FROM (
  SELECT source_id FROM swe_cron_jobs_v2 WHERE management_owner='scheduler'
  UNION SELECT source_id FROM swe_cron_temp_queue_request_items
  UNION SELECT source_id FROM swe_cron_execution_runs WHERE temp_queue_generation IS NOT NULL
) AS sources
CROSS JOIN swe_cron_temp_queue_control AS legacy
WHERE legacy.source_id='' AND sources.source_id<>'';

ALTER TABLE swe_cron_execution_runs
  DROP INDEX idx_managed_run_temp_clear,
  ADD KEY idx_managed_run_temp_clear (source_id, status, temp_queue_generation, queue_order);
