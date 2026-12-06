# Swe 分析文档

主导航已合并到仓库根目录的 `AGENTS.md`。本目录保留功能域分册、专题分析与历史快照三类文档。

## 功能域分册

| 文档 | 说明 |
|------|------|
| [agent-and-orchestration.md](agent-and-orchestration.md) | Agent、工具、技能、内存与执行编排 |
| [channels-and-access.md](channels-and-access.md) | 通道接入、API 路由、中间件与 Console |
| [config-and-tenant-isolation.md](config-and-tenant-isolation.md) | 配置体系、多租户隔离、请求级目录与上下文 |
| [model-provider-and-local-runtime.md](model-provider-and-local-runtime.md) | Provider、本地模型、MCP、数据库与模型运行栈 |
| [security-and-governance.md](security-and-governance.md) | 工具审批、技能扫描、路径边界与认证治理 |
| [observability-and-supporting-systems.md](observability-and-supporting-systems.md) | Tracing、Token Usage、Cron、备份、运维支撑 |

独立服务的分析文档：

| 服务 | 文档 |
|------|------|
| Monitor | [monitor/analysis/README.md](../monitor/analysis/README.md) |

## 专题分析

| 文档 | 说明 |
|------|------|
| [provider-models-performance-diagnostics.md](provider-models-performance-diagnostics.md) | Provider/模型接口慢请求的分段计时与日志定位 |
| [subagent-runtime-optimization-proposal.md](subagent-runtime-optimization-proposal.md) | SubAgent 跨 Pod 运行可靠性设计（部分已落地） |
| [tenant-source-user-directory-analysis.md](tenant-source-user-directory-analysis.md) | 租户、来源、管理员与目录层级关系（部分过时，见文首状态） |

## 历史快照

以下文档描述的是当时实现，不能作为当前代码依据；保留用于理解历史故障与设计取舍。

| 文档 | 状态 |
|------|------|
| [agent-security-current-implementation-report.md](agent-security-current-implementation-report.md) | 安全边界多处已被后续实现推翻 |
| [agent-security-scan-28-remediation-plan.md](agent-security-scan-28-remediation-plan.md) | 覆盖结论需按当前规则文件重核 |
| [file-upload-card-display-issue.md](file-upload-card-display-issue.md) | 上传契约与组件路径已变化 |
| [task-hung-analysis.md](task-hung-analysis.md) | 超时默认值与行号已变化 |
| [subagent-current-implementation-report.md](subagent-current-implementation-report.md) | SubAgent 工具契约已过时 |
| [subagent-tool-errors-design.md](subagent-tool-errors-design.md) | 问题一失效，问题二/三已修复 |

当前可复用经验统一放在 [playbook/README.md](playbook/README.md)。
