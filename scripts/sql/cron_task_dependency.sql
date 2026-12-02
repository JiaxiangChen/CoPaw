-- 定时任务依赖：定义、探测记录、批次等待状态。
-- 在 Scheduler、SWE、Monitor 共库手工执行，应用启动前完成。
-- 时间字段统一 UTC naive（DATETIME(6)），与 swe_cron_execution_runs 保持一致。

CREATE TABLE IF NOT EXISTS swe_cron_dependencies (
  dependency_id     VARCHAR(64)   NOT NULL COMMENT '依赖定义标识',
  tenant_id         VARCHAR(128)  NOT NULL DEFAULT '' COMMENT '租户隔离',
  source_id         VARCHAR(128)  NOT NULL DEFAULT '' COMMENT '来源隔离',
  name              VARCHAR(128)  NOT NULL COMMENT '展示名称',
  method            VARCHAR(8)    NOT NULL DEFAULT 'GET' COMMENT '请求方法：GET/POST',
  url               VARCHAR(2048) NOT NULL COMMENT '绝对 http(s) 地址',
  headers_json      JSON          NULL COMMENT 'header 取值映射',
  query_json        JSON          NULL COMMENT 'query 取值映射',
  body_json         JSON          NULL COMMENT 'POST 请求体模板',
  success_json      JSON          NOT NULL COMMENT '就绪判定规则：{"path":[...],"equals":...}',
  timeout_ms        INT           NOT NULL DEFAULT 10000 COMMENT '单接口超时毫秒',
  enabled           TINYINT       NOT NULL DEFAULT 1 COMMENT '是否启用',
  version           INT           NOT NULL DEFAULT 1 COMMENT '配置版本，乐观锁',
  last_trial_at     DATETIME(6)   NULL COMMENT '最近调试时间',
  last_trial_ok     TINYINT       NULL COMMENT '最近调试结论',
  last_trial_text   VARCHAR(1024) NULL COMMENT '最近调试摘要',
  created_by        VARCHAR(128)  NOT NULL DEFAULT '' COMMENT '创建人',
  created_at        DATETIME(6)   NOT NULL COMMENT '创建时间',
  updated_by        VARCHAR(128)  NOT NULL DEFAULT '' COMMENT '修改人',
  updated_at        DATETIME(6)   NOT NULL COMMENT '修改时间',
  PRIMARY KEY (dependency_id),
  KEY idx_swe_cron_dependencies_scope (tenant_id, source_id, enabled)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='定时任务依赖定义';

CREATE TABLE IF NOT EXISTS swe_cron_dependency_checks (
  check_id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '探测记录主键',
  source_id           VARCHAR(128) NOT NULL DEFAULT '' COMMENT '来源隔离',
  tenant_id           VARCHAR(128) NOT NULL DEFAULT '' COMMENT '租户隔离',
  agent_id            VARCHAR(128) NOT NULL DEFAULT '' COMMENT 'Agent 标识',
  job_id              VARCHAR(128) NOT NULL DEFAULT '' COMMENT '任务标识',
  batch_id            VARCHAR(64)  NULL COMMENT '批次，调试时为空',
  execution_id        VARCHAR(64)  NULL COMMENT '执行标识，调试时为空',
  receipt_id          VARCHAR(64)  NULL COMMENT '触发回执',
  dependency_id       VARCHAR(64)  NOT NULL COMMENT '依赖定义标识',
  dependency_version  INT          NOT NULL COMMENT '依赖定义版本',
  source              VARCHAR(16)  NOT NULL DEFAULT 'schedule' COMMENT '记录来源：schedule调度/debug调试',
  checked_at          DATETIME(6)  NOT NULL COMMENT '检查时间',
  ready               TINYINT      NOT NULL COMMENT '是否就绪',
  http_status         INT          NULL COMMENT 'HTTP 状态码',
  latency_ms          INT          NULL COMMENT '请求耗时毫秒',
  reason              VARCHAR(64)  NULL COMMENT '失败原因：not_ready/timeout/http_error/invalid_json/missing_path/value_mismatch/unavailable',
  response_digest     VARCHAR(512) NULL COMMENT '响应摘要，按列宽截断',
  PRIMARY KEY (check_id),
  KEY idx_swe_cron_dependency_checks_batch (batch_id, checked_at),
  KEY idx_swe_cron_dependency_checks_job (tenant_id, source_id, agent_id, job_id, checked_at),
  KEY idx_swe_cron_dependency_checks_cleanup (checked_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='定时任务依赖探测记录';

CREATE TABLE IF NOT EXISTS swe_cron_batch_dependencies (
  batch_id          VARCHAR(64)  NOT NULL COMMENT '批次标识',
  tenant_id         VARCHAR(128) NOT NULL DEFAULT '' COMMENT '租户隔离',
  source_id         VARCHAR(128) NOT NULL DEFAULT '' COMMENT '来源隔离',
  parent_job_id     VARCHAR(128) NOT NULL DEFAULT '' COMMENT '父任务标识',
  status            VARCHAR(16)  NOT NULL COMMENT '状态：waiting等待/ready就绪/exhausted超时',
  snapshot_json     JSON         NOT NULL COMMENT '受理时冻结的依赖定义与业务日',
  ready_at          DATETIME(6)  NULL COMMENT '全部依赖就绪时间',
  next_check_at     DATETIME(6)  NULL COMMENT '下次检查时间，空表示不再检查',
  deadline_at       DATETIME(6)  NOT NULL COMMENT '等待截止时间',
  last_reason       VARCHAR(64)  NULL COMMENT '最近一次未就绪原因',
  version           INT          NOT NULL DEFAULT 1 COMMENT '条件更新版本',
  created_at        DATETIME(6)  NOT NULL COMMENT '创建时间',
  updated_at        DATETIME(6)  NOT NULL COMMENT '修改时间',
  PRIMARY KEY (batch_id),
  KEY idx_swe_cron_batch_dependencies_due (status, next_check_at),
  KEY idx_swe_cron_batch_dependencies_parent (tenant_id, source_id, parent_job_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='批次依赖等待状态';
