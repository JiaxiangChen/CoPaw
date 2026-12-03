# SWE Agent 可观测生产部署

按 Kubernetes 多副本、共享 NAS、MySQL 会话目录和 Elasticsearch 6.6 编写。命令在待发布镜像对应的源码根目录执行。生产库名、连接地址、Secret 名、业务 SLO 和数据保留期由现场填写。

| 数据 | 写入链路 | 读取入口 |
| --- | --- | --- |
| Run、Attempt、Span、事件 | SWE stdout → 日志采集器 → 应用 MySQL inbox → SWE 内置投影器 | Console Agent 可观测 |
| 会话目录、归属与正文证据 | SWE 写应用 MySQL 会话目录和共享 NAS | Console 经 SWE 授权读取 |
| 模型输入、输出与会话搜索正文 | SWE 内置异步写入器 → ES 平台模板入口 | LLM 节点详情和侧栏会话搜索 |

## 1. MySQL 建表与升级

DBA 在应用库创建观测表，先在与生产同规格的 MySQL/TDSQL 上验证 DDL 和投影事务。脚本目标为 MySQL 8.0.21+、InnoDB、DYNAMIC 行格式、16 KiB 或更大的页、严格模式。重点验证 inbox 的采集 INSERT、索引长度和 `FOR UPDATE SKIP LOCKED`。SWE 使用 UTC 会话时区，采集器连接也设为 UTC 和 `utf8mb4`。[观测库建表与入库契约](agent-observability-mysql-ingestion.md)

首次安装按顺序执行。应用库已使用 MySQL 会话目录时，跳过第一条，按下方升级规则检查索引。如果现网 authority 为 `legacy`，会话目录切换涉及迁移及核验，按既有流程单独执行。[会话目录迁移](conversation_nas_mysql_migration.md)

```bash
mysql --defaults-extra-file="$APP_DBA_CNF" --database="$SWE_DB_NAME" \
  < scripts/sql/conversation_mysql_metadata_install.sql
mysql --defaults-extra-file="$APP_DBA_CNF" --database="$SWE_DB_NAME" \
  < .scratch/agent-observability/schema-draft.sql
```

| 库 | 检查项 |
| --- | --- |
| 应用库 | 四张 `swe_conversation_*` 目录表，`swe_conversation_chats` 含 `ix_conv_chat_obs_source`、`ix_conv_chat_obs_session` |
| 应用库 | `swe_agentobs_inbox`、`swe_agentobs_events`、`swe_agentobs_runs`、`swe_agentobs_attempts`、`swe_agentobs_spans` |

存量升级先对照 `SHOW CREATE TABLE` 和 `SHOW INDEX`，仅应用缺失项。两项应用库索引都缺失时执行 [会话观测索引 SQL](../../scripts/sql/conversation_metadata_observability_indexes.sql)。暂停采集器及投影器的 inbox 写入，按 [inbox 增量 SQL](../../.scratch/agent-observability/upgrade-inbox-pending-run.sql) 添加普通列及索引。已部署旧版生成列时，按脚本开头说明转换列并保留索引。应用脚本的存量回填，对大表可按 `ingest_id` 范围分批。同步发布新的采集 SQL 与投影器，验证字段写入和清空后恢复写入。若仅缺部分对象，或缺 `diagnostic_flags` 与索引，由 DBA 对照[基础 DDL](../../.scratch/agent-observability/schema-draft.sql)提取相应增量并预演。基础 DDL 的观测库保留期和清理任务由 DBA 另行配置，清理 inbox 时须保护待处理记录。

拆分 DBA、SWE 和采集账号。采集账号只需向 inbox 的 `payload_text` 和 `pending_run_id` 插入，SWE 账号承担投影和查询所需 DML。ES 模板、索引生命周期与 MySQL DDL 使用平台管理账号。当前模型正文走 ES，发布包采用以上两份安装 SQL。

## 2. Elasticsearch 索引

在 Elasticsearch 6.6 使用 `PUT /_template/swe-content-v1` 安装[仓库模板](../superpowers/specs/elasticsearch-content-index-template.json)。确认模板匹配 `swe-content-v1-*` 且保留 `_doc` 映射。SWE 按 UTC 日直接写入 `swe-content-v1-YYYY.MM.DD`，平台管理过期。允许应用账号自动创建该前缀日索引，或由平台预建。

- 模板使用 `dynamic: strict`。升级时先更新模板，再给仍会收到写入的存量日索引补 `model_media_manifest` 映射，旧快照缺清单时可回读正文。
- 模型快照和会话搜索共用保留期。需要覆盖完整的 30 个 UTC 日搜索窗时，保留当天及之前 29 个日索引。模型输入上限 16 MiB，输出上限 4 MiB，会话消息上限 1 MiB。

## 3. K8s 服务与采集器配置

沿用 SWE Deployment 和 Service。所有参与同一 scope 的副本挂载同一共享 NAS 路径并使用一致的 service unit 和工作区映射。以下为灰度起始配置，密钥由部署 Secret 注入。保留现网数据库 TLS 参数，并在目标镜像验证实际握手。

| 位置 | 环境变量与取值 |
| --- | --- |
| 普通配置 | `SWE_ENV=prd`、`CMB_CAAS_SERVICEUNITID=<固定服务单元>`、`SWE_WORKING_DIR=<共享 NAS 绝对路径>` |
| 应用 MySQL | `SWE_DB_HOST`、`SWE_DB_PORT`、`SWE_DB_NAME`、`SWE_DB_USER`，口令 `SWE_DB_ACCESS`，目录迁移验收后设置 `SWE_CONVERSATION_STORAGE_AUTHORITY=mysql-metadata` |
| 观测表连接 | 复用 `SWE_DB_*` 和 `SWE_DB_NAME`。观测池使用 UTC，会与应用池分别占用数据库连接 |
| 会话归档和附件 | 多副本使用同一个现有 `SWE_CONVERSATION_ARCHIVE_CURSOR_SECRET`，或共享持久化的 `SWE_SECRET_DIR`。验收跨副本及重启后的附件预览 |
| ES 客户端 | `SWE_CONTENT_ELASTICSEARCH_URL`，使用基本认证时配置 `SWE_CONTENT_ELASTICSEARCH_USERNAME`、`SWE_CONTENT_ELASTICSEARCH_PASSWORD` |
| 初始开关 | `SWE_AGENTOBS_ENABLED=false`、`SWE_AGENTOBS_MODEL_IO_ENABLED=false`、`SWE_CHAT_SEARCH_ENABLED=false` |

观测连接超时与池大小复用 `SWE_DB_*`，两个池分别计入每进程连接预算。NAS 证据读取见运维手册。[观测池配置](../../src/swe/observability/db_config.py) · [证据查询运维](agent-observability-operations.md)

每个 SWE 副本的实际应用日志都要被采集。Supervisor 部署默认读容器内 `/var/log/app.out.log`，可用同 Pod 采集容器共挂日志卷，或接入现有能还原完整应用行的日志平台。匹配 `^AGENTOBS `，移除一次前缀，按 UTF-8 核对 JSON 最大 24,576 字节，将剩余文本作为一个参数执行下方的采集 SQL。采集器须跨轮转保存位点，提交成功后推进，提交结果未知时原样重试。投影器内置于 SWE，按事件 ID 和槽位处理重放。采集 SQL 从 `run.ended` 事件提取索引键 `pending_run_id`，投影器在同一次状态更新中清空该列和原始文本。旧采集 SQL 仅写正文，升级时须统一替换。[采集器契约](agent-observability-mysql-ingestion.md#采集器入库契约)

```sql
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

## 4. 灰度、验收和回退

1. **基础设施。** 完成数据库结构和 ES 模板变更，验证 SWE Pod 到应用库、ES 和 NAS 的连通与权限，验证采集器能跟踪灰度 Pod 的实际日志位置。数据库结构变更先在同规格环境演练并记录恢复点。
2. **元数据。** 灰度设置 `SWE_AGENTOBS_ENABLED=true`。使用管理员账号访问应用侧 `GET /api/agent-observability/health`，检查 `capture_enabled`、`storage_ready`、`projector_running`，再发起一次含模型和工具的会话。从应用日志按事件 ID 核对 inbox 为 `1`，Console 中验证 Run、Attempt、Span、工具与回答证据，重启一个灰度副本验证采集续读与证据查询。该健康接口用于观测链路验收，业务存活探针沿用现有部署配置。[健康接口](../../src/swe/observability/query.py#L240) · [入库验收 SQL](agent-observability-mysql-ingestion.md#联调验收)
3. **ES 正文。** 分别启用 `SWE_CHAT_SEARCH_ENABLED=true` 和 `SWE_AGENTOBS_MODEL_IO_ENABLED=true`。搜索需要已完成会话目录配置以写入可信身份的消息正文。用新会话验证标题与正文命中、模型输入与输出、同 Source 授权管理员可读及跨 Source 拒绝。模拟 ES 超时验证聊天继续及标题降级。核对到期索引删除后旧正文不可读、相邻留存日仍可读。Console 验收覆盖当前浏览器、真实 Chromium 108 或对应 360 内核，以及适用的 `hideMenu=true`。[正文运维验收](agent-observability-operations.md#es-模型正文与会话搜索)
4. **放量。** 从关闭采集、仅元数据、启用搜索到全开逐步对比，记录首 Token 和整轮 P95/P99、进程 RSS、inbox 最老待处理时间、拒绝及冲突增量、ES 超时和正文丢弃率。观测实际流量下的 `observer.health` 与 `content_*_written`、`content_*_dropped_<reason>`。按现场业务 SLO 定灰度放量阈值。以代表性负载覆盖当前每进程 64 MiB ES 队列预算和 2 秒写入超时。[性能基线](agent-observability-operations.md#es-模型正文与会话搜索)
5. **回退。** 模型采集异常先关闭 `SWE_AGENTOBS_MODEL_IO_ENABLED`，保留 ES 连接供授权读取历史模型快照。搜索异常关闭 `SWE_CHAT_SEARCH_ENABLED`，标题和正文搜索入口同时关闭。元数据链路异常再关闭 `SWE_AGENTOBS_ENABLED`，滚动发布并跟踪已准入 Run 和 inbox 待处理项。保留采集位点、投影所需 schema、ES 及 NAS，依保留策略处理积压。应用镜像回退前核对旧版本与当前 schema、authority 的兼容性。

可用下列查询检查待处理年龄和最近一小时的终态。库较大时，按同一窗口从只读监控链路取指标，并由 DBA 核对查询计划。

```sql
SELECT COUNT(*) AS pending, MIN(received_at) AS oldest_pending_utc
FROM swe_agentobs_inbox
WHERE processing_state = 0;

SELECT processing_state, reason_code, COUNT(*) AS events
FROM swe_agentobs_inbox
WHERE processed_at >= UTC_TIMESTAMP(6) - INTERVAL 1 HOUR
GROUP BY processing_state, reason_code;
```
