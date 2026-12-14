ALTER TABLE swe_cron_subtasks
ADD COLUMN business_id VARCHAR(64) DEFAULT NULL COMMENT '外部业务ID',
ADD INDEX idx_business_id (business_id);
