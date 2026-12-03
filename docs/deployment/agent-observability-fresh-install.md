# Agent 可观测首次安装

适用于首次启用 Agent 可观测、采用 MySQL 会话目录和共享 NAS 的 SWE 部署。建表命令从待发布版本的仓库根目录执行。

## 1. 准备 MySQL 和 NAS

- 准备 SWE 应用库和独立观测库，确认目标会话目录表和观测表尚未创建。观测库基础 DDL 的目标版本为 MySQL 8.0.21+。
- 将共享 NAS 挂载到 SWE 实例一致的绝对路径，配置 `SWE_WORKING_DIR` 指向挂载上的工作目录。确认应用进程可以读写会话、归档和工作区文件。
- 为 DBA 准备两个 MySQL 客户端配置文件。下列变量指向现场配置和库名。

```bash
mysql --defaults-extra-file="$APP_DBA_CNF" --database="$SWE_DB_NAME" \
  < scripts/sql/conversation_mysql_metadata_install.sql
mysql --defaults-extra-file="$OBS_DBA_CNF" --database="$SWE_AGENTOBS_DB_NAME" \
  < .scratch/agent-observability/schema-draft.sql
mysql --defaults-extra-file="$OBS_DBA_CNF" --database="$SWE_AGENTOBS_DB_NAME" \
  < scripts/sql/agent_observability_outbox_recovery.sql
```

应用库完整安装脚本会建立会话目录的 Source 和 Session ID 查询索引。观测库基础 DDL 已包含 Run 诊断索引，以及 inbox 的 `pending_run_id` 生成列和 `ix_agentobs_inbox_pending_run` 索引。第三条命令建立证据恢复表和 inbox ACK 索引。

## 2. 配置应用与采集器

| 配置 | 设置 |
| --- | --- |
| 会话目录 | 配置应用库的 `SWE_DB_*`，并设置 `SWE_CONVERSATION_STORAGE_AUTHORITY=mysql-metadata` |
| 独立观测库 | 配置 `SWE_AGENTOBS_DB_HOST`、`SWE_AGENTOBS_DB_PORT`、`SWE_AGENTOBS_DB_USER`、`SWE_AGENTOBS_DB_PASSWORD` 和 `SWE_AGENTOBS_DB_NAME`，以及现场 TLS 参数 |
| 服务单元 | 为参与同一 scope 的实例设置一致的 `CMB_CAAS_SERVICEUNITID` |
| 正文证据恢复 | 通过部署 Secret 配置一致的 `SWE_AGENTOBS_OUTBOX_KEY_ID` 和 `SWE_AGENTOBS_OUTBOX_SECRET`。key ID 非空且最多 128 字符，secret 至少 32 个 UTF-8 字节 |
| 观测采集 | 设置 `SWE_AGENTOBS_ENABLED=true`，使新 Run 开始采集 |

采集器从应用 stdout 读取完整日志行。采用仓库的 Supervisor 模板时，入口为容器内 `/var/log/app.out.log`。匹配行首 `AGENTOBS `（包含末尾空格），移除一次前缀，将剩余单行 JSON 参数化插入独立观测库的 `swe_agentobs_inbox.payload_text`。投影器处理 inbox 并记录 `processing_state`。

## 3. 启用模型快照

1. 若启用模型输入输出正文，在目标 Elasticsearch 6.6 安装[共享索引模板](../superpowers/specs/elasticsearch-content-index-template.json)，确认覆盖 `swe-content-v1-*`，并配置索引保留策略。
2. 设置 `SWE_CONTENT_ELASTICSEARCH_URL`。需要认证时，通过部署 Secret 设置 `SWE_CONTENT_ELASTICSEARCH_USERNAME` 和 `SWE_CONTENT_ELASTICSEARCH_PASSWORD`。
3. 设置 `SWE_AGENTOBS_MODEL_IO_ENABLED=true`。会话正文搜索独立由 `SWE_CHAT_SEARCH_ENABLED=true` 启用。

## 4. 首次启动验收

1. 使用管理员身份检查观测健康接口 `/agent-observability/health`，确认 `capture_enabled`、`storage_ready` 和 `projector_running`。检查日志中的 scope 登记和恢复初始化。
2. 发起含模型和工具调用的受控会话。确认 collector 入库、inbox 处理状态变为 `1`、Console 可从 Source 会话列表打开时间线和节点详情，并读取已提交的正文证据。
3. 启用模型快照后，分别查验输入和输出。使用同 Source 的另一位管理者验证对目标用户已留存快照的读取，再验证其他 Source 的管理者无法读取。

日志协议、恢复与故障处理见[Agent 可观测运维手册](agent-observability-operations.md)。
