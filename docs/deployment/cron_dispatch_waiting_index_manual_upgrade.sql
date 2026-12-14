-- 新版模型池 REFILL 候选索引：用生成列把两种待派发状态归为一个等值前缀。
-- 部署顺序：先执行本升级，再发布包含查询条件与索引提示改动的 Scheduler。
-- 旧索引 idx_managed_execution_candidate_sort 保留，供回滚与 REDELIVERY/direct 路径使用。
-- 生成列由既有 status 计算，不需要回填；DDL 只新增列和索引，不修改现有数据。

ALTER TABLE swe_cron_execution_runs
  ADD COLUMN dispatch_waiting TINYINT GENERATED ALWAYS AS (
    CASE WHEN status IN ('queued', 'dispatch_failed') THEN 1 ELSE 0 END
  ) VIRTUAL COMMENT '待派发状态排序键：queued/dispatch_failed 为 1';

ALTER TABLE swe_cron_execution_runs
  ADD INDEX idx_managed_execution_waiting_sort (
    source_id, provider_id, model_id,
    dispatch_waiting, dispatch_sort_complete,
    dispatch_sort_lane, dispatch_sort_follow DESC,
    dispatch_sort_batch_at, dispatch_sort_batch_order,
    dispatch_order, queue_order
  );

ALTER TABLE swe_cron_execution_runs
  ADD INDEX idx_managed_execution_waiting_pool (
    dispatch_waiting, dispatch_sort_complete,
    source_id, provider_id, model_id
  );
