# Swe Playbook

`analysis/playbook/` 用于沉淀重复问题的处理经验，重点记录报错样式、定位入口、日志入口和排查顺序。
当前会话迁移与回退步骤见 [会话元数据迁移](conversation-metadata-migration.md)。bundle 时代的命令与设计已删除，相关文档已标为历史。

## 文档索引

| 文档 | 摘要 |
|------|------|
| [独立 Agent 可观测正文证据运维](../../docs/deployment/agent-observability-operations.md) | outbox 部署、密钥轮换、恢复降级与工作区离线 rebind |
| [HTML 批注入口隐藏与报告意见空壳](location-paths.md#html-批注入口隐藏与报告意见空壳) | 聊天批注开关、后端发布链路、报告意见占位代码与验证入口 |
| [智拓入口 JS 加载隔离](location-paths.md#智拓入口-js-加载隔离) | 智拓与 Console 的加载边界、首屏 JS 统计口径与构建复核方式 |
| [ai-coding-session-retrospective.md](ai-coding-session-retrospective.md) | 近一周 AI Coding 会话复盘：返工原因、异步验收矩阵、测试选择与跨会话交接 |
| [agent-config-read-consistency.md](agent-config-read-consistency.md) | agent 控制面读写一致性边界、排查入口和与 console agent switching 的职责分界 |
| [agent-config-file-overwrite.md](agent-config-file-overwrite.md) | agent.json 手改后覆盖：回复整文件写回、模型规范化、引导自愈重建与并发丢失更新 |
| [chat-history-preload-stall.md](chat-history-preload-stall.md) | 聊天历史触顶不继续加载：修复前区域锁分析、当前推进规则与验收标准 |
| [cron-auth-database-mirror.md](cron-auth-database-mirror.md) | 凭据镜像、四种运维任务、安全诊断和中断重跑 |
| [common-errors.md](common-errors.md) | 常见报错模式、典型触发点和第一落点 |
| [财富工作台运维模式](location-paths.md#财富工作台运维模式) | 运维白名单、跨分行代建上下文、状态隔离和 Java 联调边界 |
| [control-path-complexity.md](control-path-complexity.md) | 策略、审批、专家准入及 Stop append 的复杂度拆分边界、计数口径和回归入口 |
| [expert-binding-new-chat-identity.md](expert-binding-new-chat-identity.md) | 新草稿专家绑定的固定逻辑 ID、重复 ID 定位漂移、独立接口职责与复现边界 |
| [subagent-monitor-refresh.md](subagent-monitor-refresh.md) | SubAgent 会话展示、事件刷新、轮询中断与跨会话竞态的复现和验收条件 |
| [cron-execution-final-marker.md](cron-execution-final-marker.md) | 执行记录最终标记、历史兼容、重试替换与 MySQL 验证入口 |
| [database-pool-disposal.md](database-pool-disposal.md) | MySQL 故障连接强制关闭、健康空闲关闭、容量隔离及反复修复的测试盲区 |
| [event-loop-worker-boundaries.md](event-loop-worker-boundaries.md) | 五项事件循环热点的 worker 入口、取消与并发规则、回归及性能测量边界 |
| [managed-execution-model-identity.md](managed-execution-model-identity.md) | 新版批调度的任务 ID、默认模型解析与实际模型落库 |
| [新版批调度看板查询缓慢](location-paths.md#新版批调度看板查询缓慢) | 大清单重复解析、单次聚合、MySQL 执行计划及规模验证 |
| [新任务工作日与通知](location-paths.md#新任务工作日与通知) | 年份及日期区间适配、SWE 来源配置绑定、通知状态过滤与系统排程边界 |
| [external-job-list.md](external-job-list.md) | 外部 jobs 列表的无初始化接口、原接口契约及任务绑定的只读边界 |
| [hook-distribution-activation.md](hook-distribution-activation.md) | Hook 分发成功但目标未启用的根因、复现证据与事务内启用方案 |
| [location-paths.md](location-paths.md) | 按问题类型给出代码、配置与命令入口，包含财富任务动态指标与经营分组 |
| [log-entrypoints.md](log-entrypoints.md) | 运行日志、RUNTIME_DIAGNOSTIC、AGENTOBS、query error dump 的实际入口 |
| [my-mcp-manual-validation.md](my-mcp-manual-validation.md) | MyMCP 在本地环境下按用户、来源、应用和管理员身份进行手工验证的方法 |
| [performance-optimization-plan.md](performance-optimization-plan.md) | freshness 扫描与 MySQL 驱动迁移方案表；S1/S2/S4 已落地，F1/F3 未实施 |
| [长会话与轻量列表分析方案](../../docs/superpowers/reports/2026-11-03-long-conversation-and-list-design-review.md) | checkpoint 截断与 pin 边界、compact 容量、严格快照分页和 HTTP 兼容设计；含证据与验收矩阵 |
| [长会话与列表合并后复核](../../docs/superpowers/reports/2026-11-04-long-conversation-and-list-reanalysis.md) | checkpoint 实际边界、compact plan 写读不对称、迁移/备份调用方、Tracing 兼容及共享列表快照约束 |
| [运营看板历史读取修复设计](../../docs/superpowers/specs/2026-11-04-tracing-history-parity-design.md) | 目标用户对象校验、SQL current/archive 分派及错误映射已实施；专用 MySQL/页面验收待完成 |
| [NAS 数据与 CRUD 迁移方案](../../docs/superpowers/specs/2026-10-30-nas-conversation-migration-plan.md) | 多格式离线导入、统一读写适配、一次连续停机整体切换及固定镜像回退 |
| [会话数据库迁移实施计划](../../docs/superpowers/plans/2026-10-30-conversation-mysql-nas-implementation.md) | 15 项代码/工具任务、文件职责、故障回归、七表安装及目标环境验收 |
| [会话CLI清单版本冲突诊断](../../docs/superpowers/reports/2026-11-11-conversation-cli-contract-failure-analysis.md) | 旧工厂与direct-v3版本冲突已用workflow修复；含兼容路由、故障注入纠错及1087项回归 |
| [会话迁移手册子代理代码核对](../../docs/superpowers/reports/2026-11-11-conversation-runbook-code-audit.md) | 三路代码复核、文档纠错、验证证据与未关闭的生产放行条件 |
| [会话元数据入库并沿用原 NAS](../../docs/superpowers/plans/2026-11-23-conversation-mysql-metadata-legacy-nas.md) | 纯 SQL 目录迁移、原 NAS 读写、来源发布与回退的实施方案 |
| [已有 NAS 迁移操作单（历史）](../../docs/superpowers/plans/2026-11-02-conversation-migration-operation-guide.md) | 881ab1764 的 v2 staging 操作记录，已由 v3 方案替代 |
| [conversation-concurrency-validation.md](conversation-concurrency-validation.md) | 批量授权快照与自动标题条件写入的根因和回归入口（共享历史部分已归档） |
| [python-memory-hotspots.md](python-memory-hotspots.md) | Python 后端前五内存热点、引用持有链、运行时验证与第一阶段生命周期及临时缓存设计入口 |
| [python-installation-denial.md](python-installation-denial.md) | Shell pip 安装平台拒绝、语法识别边界、Hook 改写与前后台执行入口 |
| [skill-freshness-and-span-write-performance.md](skill-freshness-and-span-write-performance.md) | 技能递归 freshness 检查与 Tracing 批量写入的 CPU 成本、隔离基准及优化边界 |
| [skill-freshness-optimization-detail.md](skill-freshness-optimization-detail.md) | freshness 调用窗口、token 兼容性、锁优化、manifest 一致性及分阶段验收方案 |
| [stop-appended-message.md](stop-appended-message.md) | Stop 附加消息资格、人工测试脱敏、UTF-8 配额、停止/持久化和重连诊断入口 |
| [subagent-intent-and-expert-discovery.md](subagent-intent-and-expert-discovery.md) | 子代理意图、昵称协议与等待、Source 专家发现、Chat 管理归属、依赖并发与 Goal 授权排查 |
| [tool-result-truncation.md](tool-result-truncation.md) | MCP / read_file 工具返回出现 `<<<TRUNCATED>>>` 时的截断点和临时调大配置 |
| [tracing-bounded-writer.md](tracing-bounded-writer.md) | Tracing 写入确认、背压、分块、关闭超时及取消回滚异常的排查边界 |
| [agent-trace-sdk-capture.md](agent-trace-sdk-capture.md) | AgentTraceSDK chat I/O 缺口、operation 必填、测试替身盲区与 0.2.2 升级设计入口 |
| [独立 Agent 可观测设计](../../docs/superpowers/specs/2026-11-15-independent-agent-observability-design.md) | 双轨追踪、模型/工具计数、身份/权限与 Span 增强设计 |
| [troubleshooting-order.md](troubleshooting-order.md) | 从现象边界、取证、收敛到验证的推荐顺序 |
| [conversation-metadata-migration.md](conversation-metadata-migration.md) | 会话元数据入库的现行迁移、校验、回退与排错入口 |
| [console-upload-500.md](console-upload-500.md) | Console 附件上传 500 的响应正文映射、写盘边界与证据 |
| [cron-notification-source-scope.md](cron-notification-source-scope.md) | 定时任务通知按 source 限定领取、锁过期与积压判断 |
| [mysql-startup-cipher-none.md](mysql-startup-cipher-none.md) | MySQL 非 TLS 连接初始化失败的根因与显式 `ssl_disabled` 修复 |
| [normal-chat-missing-user-history.md](normal-chat-missing-user-history.md) | 普通聊天用户消息缺失的归档/分页/身份对齐判别表 |
| [performance-upgrade-data-migration.md](performance-upgrade-data-migration.md) | NAS session/journal 格式升级的停写、备份、迁移与回退步骤 |
| [subagent-runtime.md](subagent-runtime.md) | SubAgent 运行链路、Run 目录/诊断码、取消、配额与社区分发 |
| [subagent-skill-tool-capabilities.md](subagent-skill-tool-capabilities.md) | 子 Agent 的 Skill/MCP/工具能力边界、bounded Shell 与诊断顺序 |
| [task-session-user-only-history.md](task-session-user-only-history.md) | 定时任务会话只剩用户消息的准入、清理与终态判别 |
| [tracing-loop-cpu-and-writer-design.md](tracing-loop-cpu-and-writer-design.md) | Tracing CPU 热点的隔离实验方法与有界 writer 设计依据（驱动前提已被取代） |
| [unit-test-failure-triage.md](unit-test-failure-triage.md) | 单元测试失败的隔离复跑、共享状态污染与断言修正顺序 |

## 历史设计/操作记录

以下文档描述已移除的 bundle 存储协议，仅用于理解历史迁移；不要按其中的命令或表结构执行。

| 文档 |
|------|
| [conversation-storage-cutover.md](conversation-storage-cutover.md) |
| [conversation-storage-design-audit.md](conversation-storage-design-audit.md) |
| [conversation-storage-entry-inventory.md](conversation-storage-entry-inventory.md) |

## 使用建议

1. 先看 [troubleshooting-order.md](troubleshooting-order.md)，确定排查顺序。
2. 遇到明确错误消息时，再查 [common-errors.md](common-errors.md)。
3. 遇到 agent 控制面读写不一致时，先看 [agent-config-read-consistency.md](agent-config-read-consistency.md)。
4. 需要做 MyMCP 手工联调时，看 [my-mcp-manual-validation.md](my-mcp-manual-validation.md)。
5. 工具返回出现 `<<<TRUNCATED>>>` 时，看 [tool-result-truncation.md](tool-result-truncation.md)。
6. 需要找入口时，看 [location-paths.md](location-paths.md) 和 [log-entrypoints.md](log-entrypoints.md)。
