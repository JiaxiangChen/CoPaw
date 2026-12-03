# Agent 可观测运维

SWE 使用应用 MySQL 内的观测投影，以及 NAS 上的会话正文。读取正文前，SWE 复核当前 Chat 权限、Session 和消息引用，并检查在线与归档中的唯一性。结果以 NAS 中的正文为准，观测查询无法检测存储层对正文的篡改。

## 日志采集

SWE 写入应用进程的 stdout，每条观测事件以固定前缀 `AGENTOBS `（末尾一个空格）开头，后接 UTF-8 单行 JSON。前台直接启动时可在终端看到。使用仓库的 Supervisor 模板时，Supervisor 将应用进程的 stdout 重定向到容器内的 `/var/log/app.out.log`。采集入口由现场的进程启动和日志转发配置决定。

采集器还原完整日志行后，按 `^AGENTOBS ` 匹配并移除一次行首前缀，将 JSON 文本作为一个绑定参数执行[采集 SQL](../../scripts/sql/agent_observability_inbox_insert.sql)，同语句写入 `payload_text` 和 `pending_run_id`。24 KiB 的入库上限按 JSON 文本计算。采集器可以先解析 JSON 做格式检查。Swe 投影器负责完整的协议校验、事件去重与乱序归并，并将字段写入 `swe_agentobs_events`、`swe_agentobs_runs`、`swe_agentobs_attempts` 和 `swe_agentobs_spans`。处理结果记录在 inbox 的 `processing_state`，原始文本和待投影 Run 索引键在处理后清空。

## NAS 证据读取

工具结果和回答在事件完成投影且对应消息已提交后可读。若日志采集或投影丢失事件，NAS 存量消息不会补投证据事件。查询可能返回 `pending`、`unresolved`、`unavailable` 或 `truncated`，分别用于尚未证明提交、引用不匹配、当前无法读取或超限。

## 会话时间线与 Run 诊断

- 应用库首次建表时使用[基础五表 DDL](../../.scratch/agent-observability/schema-draft.sql)。其中 `swe_agentobs_runs` 已包含 `diagnostic_flags` 和对应索引，供投影器维护 Run 诊断摘要和时间线筛选异常使用。
- 已归档会话在首次打开时间线时生成轻量轮次索引，随后由会话写入流程随归档更新。Console 在首次进入和点击「刷新时间线」时计算会话覆盖率，展开「查看未关联执行」后加载独立列表。

## ES 模型正文与会话搜索

- 在目标 ES 6.6 安装共享模板，确保模板应用于 `swe-content-v1-*`。SWE 按 UTC 日期直接写入文档，日索引由生产 ES 集群在首次写入时自动创建。模型正文按身份精确读取，会话正文搜索覆盖最近 30 个 UTC 日索引。由 ES 平台对两类文档所在的共享索引配置统一的过期策略。[索引模板](../superpowers/specs/elasticsearch-content-index-template.json)
- 升级时先更新共享模板，再为仍在写入的现有日索引添加模板中的 `model_media_manifest` 字段映射。旧文档保留原样，附件请求在旧快照缺少清单时回读正文。
- 为 SWE 配置 `SWE_CONTENT_ELASTICSEARCH_URL`，需要基本认证时通过部署 Secret 注入 `SWE_CONTENT_ELASTICSEARCH_USERNAME` 和 `SWE_CONTENT_ELASTICSEARCH_PASSWORD`。模型正文采集依赖 `SWE_AGENTOBS_ENABLED=true` 和 `SWE_AGENTOBS_MODEL_IO_ENABLED=true`。会话搜索由 `SWE_CHAT_SEARCH_ENABLED=true` 独立开启，关闭该开关同时关闭标题与正文搜索。正文索引使用可信的 MySQL 会话工作区身份，仅采集启用后提交的可见消息。ES 刷新后正文才进入搜索结果。
- 正文通过有界队列异步写入。失败或超预算时丢弃该文档，聊天继续。运行诊断中的 `performance_metrics` 提供 `content_*_written`、`content_*_dropped_<reason>` 和搜索可见延迟抽样。
- 在目标部署发起真实会话，用授权账户分别读取模型输入和输出、回看新上传的媒体，并按标题和已提交的提问及回复搜索。验证同 Source 管理者可读取其他用户的已留存模型快照正文，并验证其他 Source 的管理者访问被拒绝。分别关闭两个开关验证采集独立性，关闭模型采集后也要验证授权账户仍可读取已留存的正文。
- 在目标环境观察过期策略删除受控测试日期的索引，确认该日模型快照和会话搜索片段不可用、相邻留存日期仍可读、当前 MySQL 会话标题仍可搜索。同一消息修订沿用首次提交日的索引，索引留存由 ES 平台管理。用当前浏览器及真实 Chromium 108 或对应 360 内核验收 Console，覆盖适用的 `hideMenu=true` 与键盘交互。
- 以关闭两项采集、仅启用会话搜索、两项均开启三组分别测量。至少记录首 Token、整轮、正文读写、搜索、RSS、事件循环延迟和分类丢弃率。使用目标网关及代表性并发，覆盖接近上限的输入和输出，以及单次 ES 写入失败、超预算丢弃、连接超时和标题降级。当前实现的默认值为模型输入 16 MiB、模型输出 4 MiB、会话正文 1 MiB、每进程队列预算 64 MiB（含 8 MiB 消息保留额度）、单写入并发、2 秒写入超时。若目标实测要求调整这些值，需修改代码并在发布前复测。
