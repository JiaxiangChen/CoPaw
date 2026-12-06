-- Run before deploying the monitor version that reads has_plan_task.
ALTER TABLE swe_cron_subtasks
    ADD COLUMN has_plan_task TINYINT(1) NOT NULL DEFAULT 1
    COMMENT 'list是否含plan子任务: 0-否, 1-是'
    AFTER has_main_task;
