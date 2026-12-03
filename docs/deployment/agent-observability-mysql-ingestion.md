# Agent 可观测 MySQL 建表与日志入库

独立观测的写入路径为 `应用 stdout → 外部日志采集器 → swe_agentobs_inbox → Swe 投影器 → 查询表 → Console`。Console 读取独立投影，正文证据经授权后从会话 NAS 读取。 [运维手册](agent-observability-operations.md)

LLM 节点输入输出快照由 SWE 异步写入 Elasticsearch。

## 建表与连接

1. 为独立观测配置 MySQL 库。基础 DDL 草案目标为 MySQL 8.0.21+、InnoDB DYNAMIC、16 KiB 及以上页大小及严格模式。由 DBA 在目标 MySQL 或兼容数据库预演 DDL，并验证采集 INSERT、索引长度和 `FOR UPDATE SKIP LOCKED`。应用运行时依赖已建表。 [基础五表 DDL](../../.scratch/agent-observability/schema-draft.sql)
2. SWE 复用 `SWE_DB_*`，观测池会话采用 UTC。采集器使用同一个 `SWE_DB_NAME` 指定的应用库、utf8mb4 和 UTC 会话时区。采集开启前准备共享 NAS 和 Service Unit。

| 表 | 写入者及用途 | 主键及关键索引 |
| --- | --- | --- |
| `swe_agentobs_inbox` | 采集器写原始 JSON，投影器更新处理状态 | `ingest_id`，待处理索引 `(processing_state, ingest_id)` |
| `swe_agentobs_events` | 投影器保存校验后的事件、关系及证据引用 | `event_id`，唯一事件槽位 `(entity_kind, entity_id, phase_key, local_seq)` |
| `swe_agentobs_runs` | 投影器保存作用域、业务引用、Run 状态及指标 | `run_id`，Source 时间和 Session 索引 |
| `swe_agentobs_attempts` | 投影器保存 Run 的执行尝试及终态 | `attempt_id`，唯一索引 `(run_id, attempt_index)` |
| `swe_agentobs_spans` | 投影器保存节点、父节点、模型和工具元数据 | `span_id`，按 Run、Attempt、父节点和时间查询 |

旧版 Analytics 的 `swe_tracing_traces` 和 `swe_tracing_spans` 由旧 TraceStore 直接写入，使用旧追踪数据库配置和独立 DDL。部署旧 Analytics 时按现场 schema 版本核对所需迁移。 [旧追踪 DDL](../../scripts/sql/tracing_tables.sql) · [旧 TraceStore](../../src/swe/tracing/store.py#L159)

## 采集器入库契约

1. 从实际部署的日志流读取完整应用 stdout 行。使用仓库的 Supervisor 模板时，应用 stdout 在容器内的 `/var/log/app.out.log`。若上游日志封装了时间戳或容器元数据，先取出应用原始行。 [日志来源](agent-observability-operations.md#日志采集)
2. 匹配 `^AGENTOBS `，移除一次前缀和行结束符。按 UTF-8 字节长度检查 JSON 最大 24,576 字节。基础 JSON 格式可在采集侧检查，结构、字段和值由投影器验证。
3. 将去前缀的 JSON 文本作为绑定参数写入。建议采集账号仅授予 inbox 的 `payload_text` 和 `pending_run_id` 的 INSERT 权限，并在数据库事务提交后推进采集位点。提交结果未知时可用原始事件重试，保留原 `event_id` 与槽位。

~~~sql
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
~~~

示例使用 MySQL Connector/Python 的占位符，绑定值为一条完整 JSON 文本。每条事件对应一行，可批量提交。 `received_at`、`ingest_id` 和初始状态由表默认值生成。采集 SQL 从 `run.ended` JSON 提取 `pending_run_id`。投影器在记录处理结果时清除该列和原始文本。

投影器以 READ COMMITTED 按 `ingest_id` 抓取待处理行，每批最多 32 条，并使用 `FOR UPDATE SKIP LOCKED` 协调多实例。它根据事件 ID 和槽位识别重放或冲突，按运行生命周期归并乱序事件，在事务内更新事件、实体投影和 inbox 状态。状态为 `0` 待处理、`1` 已处理（含等价重放）、`2` 拒绝、`3` 冲突。终态会清空 `payload_text` 和 `pending_run_id`，诊断可用 `reason_code` 和已解析的事件 ID。 [批处理](../../src/swe/observability/projector.py#L707) · [去重与投影](../../src/swe/observability/projector.py#L804)

## 联调验收

1. 在测试环境启用 `SWE_AGENTOBS_ENABLED=true`，发起一个调用模型和实际工具的会话，记录该会话的 Session ID 和日志中的 `obs_run_id`。纳入同一会话的第二轮请求，以核对 Session ID 与 Run 的对应关系。
2. 在隔离测试库中，用下列参数化查询核对 inbox 处理结果和 Span 层级。第一个参数绑定原事件 ID，第二条语句分别绑定 Run ID 和 Attempt ID。

   ~~~sql
   SELECT ingest_id, processing_state, reason_code, received_at, processed_at
   FROM swe_agentobs_inbox
   WHERE event_id = %s
   ORDER BY ingest_id DESC
   LIMIT 20;

   SELECT span_id, parent_span_id, span_type, name, status, duration_us,
          input_tokens, output_tokens
   FROM swe_agentobs_spans
   WHERE run_id = %s AND attempt_id = %s
   ORDER BY started_at, span_id;
   ~~~

3. 用当前 Source 的有权账号在 Console 查询 Session ID，分别打开两个 Run，检查 Attempt、模型和工具节点，以及已提交工具结果与最终可见回答的证据状态。用其他 Source 上下文复查隔离。
4. 测试原样重放、乱序、无效事件和采集器重启。预期等价重放只有一份事件投影，同槽位冲突记为状态 `3`。失败或缺失时分别核查日志链路、inbox 积压、拒绝原因及 emitter 的 `observer.health`。正文查询另外检查 NAS、Chat 授权和唯一消息引用。 [MySQL 集成用例](../../tests/integrated/observability/test_mysql_pipeline.py) · [故障与降级](agent-observability-operations.md#故障与降级)
