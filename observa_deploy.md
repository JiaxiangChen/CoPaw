# SWE Agent 可观测生产部署手册

适用环境为 **Kubernetes 多副本、共享 NAS、MySQL 会话目录与观测表、Elasticsearch 6.6**。下文使用 `swe` 作为应用库示例名。执行前替换为现场库名、服务地址、NAS 路径、Service Unit 和 Secret 名。ES 保留期、分片数和告警阈值按现场数据量及 SLO 确定。

**发布顺序**为 MySQL 建表或升级 → ES 平台注册模板并配置分区 → 部署采集器和 SWE 配置 → 灰度元数据 → 分别灰度会话搜索与模型快照 → 放量。

## 1. 部署拓扑

| 数据 | 写入链路 | 查询入口 |
| --- | --- | --- |
| Run、Attempt、Span、诊断事件 | SWE 应用日志 → 外部采集器 → 应用 MySQL inbox → SWE 内置投影器 | Console Agent 可观测 |
| Chat、Session 及归属 | SWE → 应用 MySQL | 会话列表、标题搜索和访问授权 |
| 会话正文、工具结果、回答与归档 | SWE → 共享 NAS | Console 时间线与节点详情 |
| 模型输入输出、会话搜索正文 | SWE 内置异步写入器 → ES 平台模板入口 | LLM 节点详情、侧栏正文搜索 |

DBA 负责 MySQL 结构，ES 平台负责模板和过期清理，日志平台负责采集与位点，SWE 部署负责应用配置和灰度。投影器在 SWE 进程内运行。

## 2. MySQL 建库与建表

观测 DDL 的目标是 **MySQL 8.0.21+、InnoDB、DYNAMIC 行格式、16 KiB 或更大的页、严格 SQL 模式**。使用 TDSQL 或其他兼容库时，先在同规格环境验证采集 INSERT、索引长度及 `FOR UPDATE SKIP LOCKED`。应用和采集器使用 UTF-8，观测库连接使用 UTC 会话时区。采集器检查 JSON 的 UTF-8 字节上限，投影器再次校验事件大小、结构和状态字段。直接写库会绕过这些检查，SWE 负责维护投影和处理状态。

首次部署按 **2.1 → 2.2** 执行。已使用 MySQL 会话目录的应用库按 **2.3** 检查缺失项。会话目录目前在 NAS `chats.json` 的现网，建表后还需执行 **2.4** 再切换存储模式。

### 2.1 应用库会话目录

在四张会话目录表均不存在时执行。

```sql
USE swe;

CREATE TABLE swe_conversation_sessions (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    service_unit_key VARBINARY(256) NOT NULL,
    tenant_key VARBINARY(256) NOT NULL,
    source_key VARBINARY(256) NOT NULL,
    agent_key VARBINARY(256) NOT NULL,
    user_key VARBINARY(256) NOT NULL,
    channel_key VARBINARY(64) NOT NULL,
    external_session_key VARBINARY(1024) NOT NULL,
    nas_filename VARBINARY(255) NULL,
    draft_chat_id BIGINT UNSIGNED NULL,
    created_at DATETIME(6) NOT NULL,
    updated_at DATETIME(6) NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_conv_session_identity
        (service_unit_key, tenant_key, source_key, agent_key,
         user_key, channel_key, external_session_key),
    UNIQUE KEY uq_conv_nas_filename
        (service_unit_key, tenant_key, source_key, agent_key, nas_filename),
    KEY ix_conv_session_lookup
        (service_unit_key, tenant_key, source_key, agent_key,
         channel_key, external_session_key, user_key)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARSET=utf8mb4;

CREATE TABLE swe_conversation_chats (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    service_unit_key VARBINARY(256) NOT NULL,
    session_id BIGINT UNSIGNED NOT NULL,
    external_chat_key VARBINARY(128) NOT NULL,
    external_session_key VARBINARY(1024) NOT NULL,
    registry_order BIGINT UNSIGNED NOT NULL,
    tenant_key VARBINARY(256) NOT NULL,
    source_key VARBINARY(256) NOT NULL,
    agent_key VARBINARY(256) NOT NULL,
    user_key VARBINARY(256) NOT NULL,
    channel_key VARBINARY(64) NOT NULL,
    title TEXT NOT NULL,
    metadata_text MEDIUMTEXT NOT NULL,
    extended_metadata_text MEDIUMTEXT NULL,
    resources_cleaned_at DATETIME(6) NULL,
    metadata_revision BIGINT UNSIGNED NOT NULL DEFAULT 0,
    expert_binding_revision BIGINT UNSIGNED NOT NULL DEFAULT 0,
    expert_id VARBINARY(256) NULL,
    status VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'idle',
    created_at DATETIME(6) NOT NULL,
    updated_at DATETIME(6) NOT NULL,
    deleted_at DATETIME(6) NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_conv_chat_external
        (service_unit_key, tenant_key, source_key, agent_key, external_chat_key),
    KEY ix_conv_chat_recent
        (service_unit_key, tenant_key, source_key, agent_key,
         user_key, deleted_at, updated_at, external_chat_key),
    KEY ix_conv_chat_channel_recent
        (service_unit_key, tenant_key, source_key, agent_key,
         user_key, channel_key, deleted_at, updated_at, external_chat_key),
    KEY ix_conv_chat_session (session_id, updated_at, registry_order),
    KEY ix_conv_chat_registry
        (service_unit_key, tenant_key, source_key, agent_key, registry_order),
    KEY ix_conv_chat_session_first (session_id, deleted_at, registry_order),
    KEY ix_conv_chat_obs_source
        (service_unit_key, source_key, deleted_at, updated_at, id),
    KEY ix_conv_chat_obs_session
        (service_unit_key, source_key, external_session_key, deleted_at, updated_at, id)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARSET=utf8mb4;

CREATE TABLE swe_conversation_metadata_sources (
    service_unit_key VARBINARY(256) NOT NULL,
    tenant_key VARBINARY(256) NOT NULL,
    source_key VARBINARY(256) NOT NULL,
    migration_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    manifest_digest BINARY(32) NOT NULL,
    published TINYINT UNSIGNED NOT NULL DEFAULT 0,
    PRIMARY KEY (service_unit_key, tenant_key, source_key)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC;

CREATE TABLE swe_conversation_metadata_workspaces (
    service_unit_key VARBINARY(256) NOT NULL,
    tenant_key VARBINARY(256) NOT NULL,
    source_key VARBINARY(256) NOT NULL,
    agent_key VARBINARY(256) NOT NULL,
    workspace_root VARBINARY(1024) NOT NULL,
    imported_count BIGINT UNSIGNED NOT NULL DEFAULT 0,
    registry_digest BINARY(32) NOT NULL,
    PRIMARY KEY (service_unit_key, tenant_key, source_key, agent_key),
    UNIQUE KEY uq_conv_metadata_root (service_unit_key, workspace_root)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC;
```

### 2.2 应用库观测表

在 `SWE_DB_NAME` 指定的应用库执行五张观测表。

```sql
USE swe;

CREATE TABLE swe_agentobs_inbox (
    ingest_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    payload_text MEDIUMTEXT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NULL,
    received_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    processing_state TINYINT UNSIGNED NOT NULL DEFAULT 0
        COMMENT '0 pending,1 processed,2 rejected,3 conflict',
    processed_at DATETIME(6) NULL,
    reason_code VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
    event_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
    pending_run_id VARCHAR(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NULL,
    PRIMARY KEY (ingest_id),
    KEY ix_agentobs_inbox_pending (processing_state, ingest_id),
    KEY ix_agentobs_inbox_pending_run (processing_state, pending_run_id)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC;

CREATE TABLE swe_agentobs_runs (
    run_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    service_unit_key VARBINARY(256) NOT NULL,
    source_key VARBINARY(256) NOT NULL,
    tenant_key VARBINARY(256) NOT NULL,
    agent_key VARBINARY(256) NOT NULL,
    chat_key VARBINARY(128) NOT NULL,
    root_question_key VARBINARY(256) NOT NULL,
    user_key VARBINARY(256) NULL,
    channel_key VARBINARY(64) NULL,
    session_key VARBINARY(1024) NULL,
    predecessor_run_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
    capture_enabled TINYINT UNSIGNED NOT NULL,
    started_at DATETIME(6) NOT NULL,
    ended_at DATETIME(6) NULL,
    status VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL,
    quality VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'unknown',
    terminal_fact_source VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL,
    duration_us BIGINT UNSIGNED NULL,
    active_duration_us BIGINT UNSIGNED NULL,
    llm_calls BIGINT UNSIGNED NULL,
    tool_calls BIGINT UNSIGNED NULL,
    agent_loops BIGINT UNSIGNED NULL,
    input_tokens BIGINT UNSIGNED NULL,
    output_tokens BIGINT UNSIGNED NULL,
    span_count BIGINT UNSIGNED NULL,
    error_span_count BIGINT UNSIGNED NULL,
    diagnostic_flags INT UNSIGNED DEFAULT NULL,
    metadata_text MEDIUMTEXT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    projected_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (run_id),
    KEY ix_agentobs_runs_diagnostic_flags (diagnostic_flags, run_id),
    KEY ix_agentobs_runs_source_time (service_unit_key, source_key, started_at, run_id),
    KEY ix_agentobs_runs_scope_time
        (service_unit_key, source_key, tenant_key, agent_key, started_at, run_id),
    KEY ix_agentobs_runs_question
        (service_unit_key, source_key, tenant_key, agent_key, chat_key, root_question_key),
    KEY ix_agentobs_runs_status (service_unit_key, source_key, status, started_at, run_id),
    KEY ix_agentobs_runs_session (service_unit_key, source_key, session_key, started_at, run_id),
    KEY ix_agentobs_runs_agent_time (service_unit_key, source_key, agent_key, started_at, run_id),
    KEY ix_agentobs_runs_duration (service_unit_key, source_key, duration_us, run_id),
    KEY ix_agentobs_runs_predecessor (predecessor_run_id)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC;

CREATE TABLE swe_agentobs_events (
    event_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    schema_version SMALLINT UNSIGNED NOT NULL,
    event_name VARCHAR(48) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    entity_kind VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    entity_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    phase_key VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    local_seq INT UNSIGNED NOT NULL,
    run_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
    attempt_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
    span_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
    service_unit_key VARBINARY(256) NULL,
    source_key VARBINARY(256) NULL,
    tenant_key VARBINARY(256) NULL,
    agent_key VARBINARY(256) NULL,
    occurred_at DATETIME(6) NOT NULL,
    first_ingest_id BIGINT UNSIGNED NOT NULL,
    producer_id VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    metadata_text MEDIUMTEXT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    PRIMARY KEY (event_id),
    UNIQUE KEY uq_agentobs_event_slot (entity_kind, entity_id, phase_key, local_seq),
    KEY ix_agentobs_events_run (run_id, occurred_at, event_id),
    KEY ix_agentobs_events_entity (entity_kind, entity_id, occurred_at, event_id),
    KEY ix_agentobs_events_span (run_id, span_id, occurred_at, event_id),
    KEY ix_agentobs_events_scope_time (service_unit_key, source_key, occurred_at, event_id)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC;

CREATE TABLE swe_agentobs_attempts (
    attempt_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    run_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    attempt_index INT UNSIGNED NOT NULL,
    predecessor_attempt_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
    approval_request_key VARBINARY(256) NULL,
    started_at DATETIME(6) NOT NULL,
    ended_at DATETIME(6) NULL,
    status VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL,
    quality VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'unknown',
    duration_us BIGINT UNSIGNED NULL,
    metadata_text MEDIUMTEXT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    PRIMARY KEY (attempt_id),
    UNIQUE KEY uq_agentobs_attempt_order (run_id, attempt_index)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC;

CREATE TABLE swe_agentobs_spans (
    span_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    run_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    attempt_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
    parent_span_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
    business_subagent_key VARBINARY(256) NULL,
    span_type VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    operation VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    kind VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    name VARCHAR(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    step_index INT UNSIGNED NULL,
    model_key VARBINARY(256) NULL,
    provider_key VARBINARY(256) NULL,
    request_model_key VARBINARY(256) NULL,
    response_model_key VARBINARY(256) NULL,
    model_key_source VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NULL,
    streaming TINYINT UNSIGNED NULL,
    finish_reason VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
    tool_key VARBINARY(256) NULL,
    started_at DATETIME(6) NOT NULL,
    ended_at DATETIME(6) NULL,
    status VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL,
    technical_status VARCHAR(8) CHARACTER SET ascii COLLATE ascii_bin NULL,
    has_error TINYINT UNSIGNED NULL,
    error_type VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NULL,
    quality VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'unknown',
    duration_us BIGINT UNSIGNED NULL,
    time_to_first_chunk_us BIGINT UNSIGNED NULL,
    time_to_first_visible_text_us BIGINT UNSIGNED NULL,
    input_tokens BIGINT UNSIGNED NULL,
    output_tokens BIGINT UNSIGNED NULL,
    metadata_text MEDIUMTEXT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    PRIMARY KEY (span_id),
    KEY ix_agentobs_spans_run_time (run_id, started_at, span_id),
    KEY ix_agentobs_spans_parent (run_id, parent_span_id, started_at, span_id),
    KEY ix_agentobs_spans_type (run_id, span_type, started_at, span_id),
    KEY ix_agentobs_spans_attempt (run_id, attempt_id, started_at, span_id),
    KEY ix_agentobs_spans_error (run_id, attempt_id, has_error, started_at, span_id),
    KEY ix_agentobs_spans_model (model_key, started_at, run_id),
    KEY ix_agentobs_spans_tool (tool_key, started_at, run_id)
) ENGINE=InnoDB ROW_FORMAT=DYNAMIC;

```

账号分为 DBA、SWE 运行账号和日志采集账号。现有 SWE 应用库账号需要查询和投影所用的 DML 权限。采集账号只需插入 inbox 的 `payload_text` 和 `pending_run_id`。DDL 使用 DBA 账号执行。观测表的保留期和清理由 DBA 配置，清理时保护待处理行。

### 2.3 存量库增量

若此前已使用单独的观测库，切换前备份并暂停旧采集器和投影器，将五张观测表及数据迁到 `SWE_DB_NAME`。切换采集目的库并核对与 SWE 使用同一 schema，再恢复采集。

已部署旧版时，可在全部副本升级完成后由 DBA 清理旧的 `swe_agentobs_outbox_scopes`、`swe_agentobs_outbox_recovery` 和 `ix_agentobs_inbox_event_ack`。

先读取现网结构并核对索引列顺序。以下增量只执行缺失的子句。

```sql
SHOW CREATE TABLE swe.swe_conversation_chats;
SHOW INDEX FROM swe.swe_conversation_chats;
SHOW CREATE TABLE swe.swe_agentobs_inbox;
SHOW INDEX FROM swe.swe_agentobs_inbox;
SHOW CREATE TABLE swe.swe_agentobs_runs;
SHOW INDEX FROM swe.swe_agentobs_runs;
```

```sql
ALTER TABLE swe.swe_conversation_chats
    ADD KEY ix_conv_chat_obs_source
        (service_unit_key, source_key, deleted_at, updated_at, id),
    ADD KEY ix_conv_chat_obs_session
        (service_unit_key, source_key, external_session_key, deleted_at, updated_at, id);

ALTER TABLE swe.swe_agentobs_inbox
    ADD COLUMN pending_run_id VARCHAR(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NULL,
    ADD KEY ix_agentobs_inbox_pending_run (processing_state, pending_run_id);

ALTER TABLE swe.swe_agentobs_runs
    ADD COLUMN diagnostic_flags INT UNSIGNED DEFAULT NULL,
    ADD KEY ix_agentobs_runs_diagnostic_flags (diagnostic_flags, run_id);

```

存量升级时暂停采集和投影写入。旧版生成列已存在时，用 `ALTER TABLE swe.swe_agentobs_inbox MODIFY COLUMN pending_run_id VARCHAR(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NULL` 转换为普通列并保留索引。如曾安装旧方案，由 DBA 移除 `swe_agentobs_inbox_pending_run_insert` 和 `swe_agentobs_inbox_pending_run_update` 后再回填。大表按 `ingest_id` 范围分批。

```sql
USE swe;
UPDATE swe_agentobs_inbox
SET pending_run_id = CASE
    WHEN processing_state = 0 AND JSON_VALID(payload_text) THEN
        CASE WHEN JSON_UNQUOTE(JSON_EXTRACT(payload_text, '$.event_name')) = 'run.ended'
            AND JSON_TYPE(JSON_EXTRACT(payload_text, '$.obs_run_id')) = 'STRING'
            THEN LEFT(JSON_UNQUOTE(JSON_EXTRACT(payload_text, '$.obs_run_id')), 36)
            ELSE NULL
        END
    ELSE NULL
END
WHERE (processing_state = 0 AND payload_text IS NOT NULL)
   OR pending_run_id IS NOT NULL;
```

同步发布新采集 SQL 和新 SWE 投影器，验证字段可写入与清空后恢复写入。

如果现网 schema 还缺其他字段或索引，按 **2.1、2.2** 对照生成补丁。业务大表执行前先测锁表和执行时间。

### 2.4 从 NAS `chats.json` 切换到 MySQL 会话目录

仅在现网使用 `legacy` 且本次计划切换时执行。迁移进程和线上副本应看到相同的 workspace 绝对路径，并使用同一个 `CMB_CAAS_SERVICEUNITID`。正式迁移期间停止旧服务、定时任务及其他会话写入口，等待在途写入结束，为应用 MySQL 和 NAS 保存同一恢复点。

在具备目标 MySQL 连接配置和 NAS 访问权限的迁移环境运行。审计目录应可写并位于业务 workspace 之外。

```bash
NAS_ROOT='/nas/swe'
AUDIT_DIR='/audit/conversation-migration'
MANIFEST="$AUDIT_DIR/workspace-scan.json"

swe conversation-storage prepare \
  --workspace-root "$NAS_ROOT" \
  --manifest "$MANIFEST" \
  --workers 4

swe conversation-storage migrate \
  --manifest "$MANIFEST" \
  --full-audit

swe conversation-storage migrate \
  --manifest "$MANIFEST" \
  --apply \
  --full-audit
```

核对清单覆盖全部待迁移 workspace，处理报告中的失败项，并确认目标来源已发布。保持停写，将受控实例切到 `SWE_CONVERSATION_STORAGE_AUTHORITY=mysql-metadata`。验收旧 Chat 列表、历史读取、续聊、新用户首轮和重启读回。确认新消息写入原 NAS 路径，再统一切换副本并恢复流量。

## 3. Elasticsearch 索引

### 3.1 安装模板

在 Elasticsearch 6.6 管理控制台执行下列请求。SWE 按 UTC 日写入 `swe-content-v1-YYYY.MM.DD`。由 DBA 注册模板，并配置该前缀的留存。允许 SWE 自动创建匹配的日索引，或由平台预建。应用账号需要写文档、Get 和搜索权限。

```http
PUT /_template/swe-content-v1
{
  "index_patterns": ["swe-content-v1-*"],
  "mappings": {
    "_doc": {
      "dynamic": "strict",
      "properties": {
        "doc_kind": {"type": "keyword"},
        "service_unit_id": {"type": "keyword"},
        "source_id": {"type": "keyword"},
        "tenant_id": {"type": "keyword"},
        "agent_id": {"type": "keyword"},
        "chat_id": {"type": "keyword"},
        "user_id": {"type": "keyword"},
        "message_key": {"type": "keyword"},
        "role": {"type": "keyword"},
        "text": {
          "type": "text",
          "analyzer": "standard",
          "index_options": "offsets"
        },
        "run_id": {"type": "keyword"},
        "span_id": {"type": "keyword"},
        "direction": {"type": "keyword"},
        "model_media_manifest": {
          "type": "keyword",
          "index": false,
          "doc_values": false,
          "store": true
        },
        "payload": {
          "type": "object",
          "enabled": false
        },
        "attempt_id": {"type": "keyword"},
        "occurred_at": {"type": "date"}
      }
    }
  }
}
```

```http
GET /_template/swe-content-v1
```

SWE 通过模板名执行 `PUT /{template}/_doc/{id}`、`GET /{template}/_doc/{id}` 和 `POST /{template}/_doc/_search`。运行账号只需要这些文档操作权限。模型快照的分区日期取 Span 开始时间，会话消息取首次提交时间。修订使用同一文档 ID 和分区日期，并使用外部版本。

### 3.2 存量日索引升级

模板更新应用于新建索引。仍会收到写入且尚无附件清单映射的旧日索引，应按实际日索引名逐个补映射。

```http
PUT /swe-content-v1-2026.12.03/_mapping/_doc
{
  "properties": {
    "model_media_manifest": {
      "type": "keyword",
      "index": false,
      "doc_values": false,
      "store": true
    }
  }
}
```

### 3.3 留存、容量和访问

- `chat_message` 保存已提交的可见提问与助手回复，`text` 可搜索。`model_io` 按 Span 和方向保存快照，从 `_source` 读取 `payload`。模型快照包含采集字段的原值，ES 数据面仅供 SWE 和受控运维身份访问。
- 会话正文搜索覆盖 UTC 当天及之前 29 个日索引。模型快照与会话正文共用保留期，平台按 UTC 日索引管理过期。验收晚到的消息修订不会延长过期索引的留存。
- ES 磁盘容量以“日均主分片数据量 × 留存天数 ×（1 + 副本数）”估算，再计入峰值和恢复余量。模型输入可在一轮中的多个逻辑调用和 Provider 尝试重复留存，使用灰度实测数据估算。由 ES 平台按实际写入量和查询压力确定分片数、副本数。
- 验证 ES 接入层能承载模型输入 **16 MiB**、输出 **4 MiB**、会话消息 **1 MiB** 的应用上限。当前异步写入器每进程预算 **64 MiB**，其中 **8 MiB** 为会话消息保留额度，单写入并发，写入超时 **2 秒**。超时、写入失败或超预算会丢弃对应文档，聊天继续执行。正文搜索在索引刷新后可见。
- 会话删除后，应用依据当前 Chat 状态隐藏相关内容。索引中的物理副本由 ES 平台按统一保留策略清理。备份和恢复也采用现场定义的保留期。

## 4. Kubernetes 服务配置

在现有 SWE Deployment 上合并下列 Pod 配置。`swe-runtime-secrets` 由现场 Secret 管理流程生成。`swe-shared-nas` 指向现有共享 NAS PVC。所有参与同一作用域的副本使用一致的工作区路径和 Service Unit。

```yaml
# 合并到现有 Deployment 的 spec.template.spec
containers:
  - name: swe
    env:
      - name: SWE_ENV
        value: "prd"
      - name: CMB_CAAS_SERVICEUNITID
        value: "your-production-service-unit"
      - name: SWE_WORKING_DIR
        value: "/nas/swe"
      - name: SWE_CONVERSATION_ARCHIVE_CURSOR_SECRET
        valueFrom:
          secretKeyRef:
            name: swe-runtime-secrets
            key: conversation-archive-cursor-secret
      - name: SWE_CONVERSATION_STORAGE_AUTHORITY
        value: "mysql-metadata"  # 首装或完成目录迁移后使用

      - name: SWE_DB_HOST
        value: "app-mysql.internal"
      - name: SWE_DB_PORT
        value: "3306"
      - name: SWE_DB_NAME
        value: "swe"
      - name: SWE_DB_USER
        value: "swe_app"
      - name: SWE_DB_ACCESS
        valueFrom:
          secretKeyRef:
            name: swe-runtime-secrets
            key: app-mysql-password

      - name: SWE_CONTENT_ELASTICSEARCH_URL
        value: "https://content-es.internal:9200"
      - name: SWE_CONTENT_ELASTICSEARCH_USERNAME
        valueFrom:
          secretKeyRef:
            name: swe-runtime-secrets
            key: elasticsearch-username
      - name: SWE_CONTENT_ELASTICSEARCH_PASSWORD
        valueFrom:
          secretKeyRef:
            name: swe-runtime-secrets
            key: elasticsearch-password

      - name: SWE_AGENTOBS_ENABLED
        value: "false"
      - name: SWE_AGENTOBS_MODEL_IO_ENABLED
        value: "false"
      - name: SWE_CHAT_SEARCH_ENABLED
        value: "false"

    volumeMounts:
      - name: swe-shared-nas
        mountPath: /nas/swe
volumes:
  - name: swe-shared-nas
    persistentVolumeClaim:
      claimName: swe-shared-nas
```

- 观测池复用 `SWE_DB_*` 的地址、端口、库名、凭据、TLS、超时与连接池大小，观测会话固定为 UTC。每进程的两个连接池分别计数，连接预算纳入滚动发布新增副本。
- YAML 示例使用 ES Basic Auth。若现场 ES 接入层采用其他已验证的访问方式，按现场方式设置，Basic Auth 变量只在使用该认证方式时注入。通过目标 SWE 镜像验证 ES 证书信任与连接。
- 本方案保留现有业务 Service 和存活探针。管理员健康接口用于验收观测链路。

NAS 正文查询依赖已投影的事件引用，并复核 Chat、Session 以及在线与归档中的唯一消息。结果以 NAS 保存的内容为准，观测查询无法检测对已保存正文的篡改。若证据事件未成功投影，NAS 中保留的正文不会单独补投关联。

新上传的附件使用已有会话归档密钥认证上传者。多副本通过同一 Secret 注入现有 `SWE_CONVERSATION_ARCHIVE_CURSOR_SECRET`，或共享持久化的 `SWE_SECRET_DIR`。升级时沿用已部署的归档密钥。灰度时在一个 Pod 上传并由另一 Pod 读取附件预览，随后重启读取 Pod 再验证。使用旧证据恢复密钥签名的上传记录在模型快照中无法预览，附件文件仍保存在原路径。

## 5. 日志采集与投影

1. 收集每个 SWE 副本的应用 stdout。使用仓库默认 Supervisor 模板时，应用 stdout 位于容器内 `/var/log/app.out.log`。采集器可作为同 Pod 容器共挂日志卷，也可通过能还原应用原始行的日志平台接入。
2. 从日志封装中取出完整原始行。按 `^AGENTOBS ` 匹配，删除一次前缀和末尾换行。余下为单行 UTF-8 JSON，最大 **24,576 字节**。采集器可做 JSON 语法检查，投影器完成字段校验、去重和乱序归并。
3. 把原始 JSON 作为绑定参数写进应用 MySQL。采集器绑定一个 JSON 参数，INSERT 同时写入 `payload_text` 和待投影索引键 `pending_run_id`。所有采集器需更新为以下 SQL。

```sql
SET time_zone = '+00:00';

-- 由采集器使用驱动的参数绑定接口执行
INSERT INTO swe_agentobs_inbox (payload_text, pending_run_id)
SELECT incoming.payload_text,
    CASE WHEN JSON_VALID(incoming.payload_text) THEN
        CASE WHEN JSON_UNQUOTE(JSON_EXTRACT(incoming.payload_text, '$.event_name')) = 'run.ended'
            AND JSON_TYPE(JSON_EXTRACT(incoming.payload_text, '$.obs_run_id')) = 'STRING'
            THEN LEFT(JSON_UNQUOTE(JSON_EXTRACT(incoming.payload_text, '$.obs_run_id')), 36)
            ELSE NULL
        END
        ELSE NULL
    END
FROM (SELECT %s AS payload_text) AS incoming;
```

4. 在 MySQL 事务提交成功后推进采集位点。位点须覆盖日志轮转和采集器重启。提交结果未知时重试原始事件，保留原 `event_id` 和事件槽位。
5. 观察 `processing_state`。`0` 为待处理，`1` 为已处理，`2` 为拒绝，`3` 为冲突。通过 `reason_code` 定位异常。投影完成后会清空原始 `payload_text` 和 `pending_run_id`。

## 6. 灰度、验收与告警

### 6.1 灰度顺序

| 阶段 | 变更 | 验收 |
| --- | --- | --- |
| 基础设施 | 三个开关均为 `false`，准备 MySQL、ES、NAS 和采集器 | 从目标 Pod 验证数据库和 ES 连通、凭据及 TLS，验证共享 NAS 可读写，确认采集器覆盖灰度 Pod |
| 元数据 | `SWE_AGENTOBS_ENABLED=true` | 使用管理员账号请求 `GET /api/agent-observability/health`，确认 `capture_enabled`、`storage_ready`、`projector_running` 均为 `true` |
| 会话搜索 | `SWE_CHAT_SEARCH_ENABLED=true` | 验证标题命中、新提交的正文命中、片段显示和正确跳转。模拟 ES 超时，确认标题仍能返回并显示正文搜索降级 |
| 模型快照 | `SWE_AGENTOBS_MODEL_IO_ENABLED=true`，保持元数据开关开启 | 同一 LLM Span 分别读取输入和输出，验收已留存附件、当前 Source 内授权及跨 Source 拒绝 |
| 放量 | 按阶段提高流量 | 对比首 Token、整轮 P95/P99、RSS、队列丢弃率、投影延迟、ES 写入和搜索可见延迟，达到现场 SLO 后扩至全量 |

新会话正文从启用后提交的可见消息开始建立索引。历史会话标题仍由 MySQL 查询。Console 验收覆盖当前浏览器、真实 Chromium 108 或对应 360 内核，以及适用的 `hideMenu=true` 场景。

### 6.2 端到端验收

1. 发起一个包含模型调用和实际工具调用的会话，再在同一 Session 发起第二轮。记录日志中的 `event_id`、`obs_run_id` 和 Session ID。
2. 按事件 ID 确认 inbox 已处理。在 Console 按 Session 打开两个 Run，核对 Attempt、Span 层级、模型与工具节点、工具结果和回答证据。
3. 重启一个灰度副本和采集进程，核对日志位点续读和已投影证据读取。向测试环境原样重放一条事件，确认只有一份事件投影。
4. 通过模板名按 `doc_kind` 验证两类文档。用运行账号通过模板名按 ID 读取前一日写入的快照和附件清单，并验证会话消息跨天先写高版本再写低版本时只保留最高版本。用同 Source 的授权管理员和其他 Source 账号验证访问范围。通过平台演练测试分区过期，确认该日正文不可用、相邻留存日可读且会话标题仍可搜索。
5. 对照关闭采集的基线压测。覆盖正常并发、接近上限的输入与输出、ES 超时、MySQL 中断及恢复、NAS 读取异常。生产放量阈值采用业务 SLO 与现场基线。

```sql
-- 当前投影积压
SELECT COUNT(*) AS pending, MIN(received_at) AS oldest_pending_utc
FROM swe.swe_agentobs_inbox
WHERE processing_state = 0;

-- 最近一小时投影结果
SELECT processing_state, reason_code, COUNT(*) AS event_count
FROM swe.swe_agentobs_inbox
WHERE processed_at >= UTC_TIMESTAMP(6) - INTERVAL 1 HOUR
GROUP BY processing_state, reason_code;

-- 用测试会话的事件 ID 替换示例值
SELECT ingest_id, event_id, processing_state, reason_code, received_at, processed_at
FROM swe.swe_agentobs_inbox
WHERE event_id = '<event-id>'
ORDER BY ingest_id DESC
LIMIT 20;

-- 用测试会话的 Run ID 替换示例值
SELECT span_id, attempt_id, parent_span_id, span_type, name, status,
       duration_us, input_tokens, output_tokens
FROM swe.swe_agentobs_spans
WHERE run_id = '<run-id>'
ORDER BY started_at, span_id;
```

```http
GET /swe-content-v1-2026.12.03/_count
{
  "query": {"term": {"doc_kind": "model_io"}}
}

GET /swe-content-v1-2026.12.03/_count
{
  "query": {"term": {"doc_kind": "chat_message"}}
}
```

将示例日期替换为测试会话对应的 UTC 日期。

### 6.3 生产监控

| 监控项 | 关注信号 |
| --- | --- |
| 日志采集 | 采集位点停滞、日志轮转后断流、MySQL 提交失败 |
| 应用 MySQL 观测表 | inbox 最老待处理时间、拒绝与冲突增量、连接池耗尽、磁盘增长 |
| 投影 | `storage_ready`、`projector_running` 和 inbox 积压 |
| 元数据写出 | `observer.health` 的 `metrics.dropped_events`。按 `producer_id` 和 `entity_id` 取最新 `local_seq`，用累计值的增量统计丢弃 |
| ES 正文 | `content_*_written`、`content_*_dropped_<reason>`、ES 请求超时、搜索可见延迟、分区大小和过期任务结果 |
| 业务影响 | 首 Token 和整轮 P95/P99、进程 RSS、会话正文搜索降级率 |

## 7. 回退

### 7.1 开关回退

- **模型正文采集异常**时关闭 `SWE_AGENTOBS_MODEL_IO_ENABLED`，保留 ES 连接以供授权用户读取已留存的快照。
- **正文搜索异常**时，ES 查询失败会降级为标题结果。需要停止搜索功能时关闭 `SWE_CHAT_SEARCH_ENABLED`，标题和正文搜索入口会同时关闭。
- **元数据链路异常**时关闭 `SWE_AGENTOBS_ENABLED`，滚动发布并跟踪已准入的 Run 与 inbox 积压。保留 schema、采集位点、NAS及已写入 ES 数据，按保留期处理存量。
- **镜像回退**前核对旧镜像与现有 schema、会话存储模式的兼容性。已有观测数据和备份保留到故障定位及回退验收完成。

### 7.2 会话目录模式回退

若新模式已接收业务写入，先停止新旧写入口并记录当前 NAS 恢复点，再用当前应用库导出旧版目录。导出目标路径应尚不存在。执行前确认该 Service Unit 没有尚未发布的迁移来源。

```bash
swe conversation-storage export-metadata \
  --destination "$AUDIT_DIR/rollback-export"
```

按导出报告将各 workspace 对应的 `chats.json` 与同一恢复点的 NAS 配套。先由受控旧实例验收会话列表、历史读取和续聊写入，再恢复流量。若新模式尚未接收业务写入，可使用切换前保留的原目录和 NAS 恢复点。

---

本文按仓库当前表结构、ES 映射和服务配置编写。实际 MySQL/TDSQL DDL、ES 6.6 写入、NAS 证据读取和 Kubernetes 灰度仍需在目标环境预演。
