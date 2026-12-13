# Playbook

本目录只沉淀跨问题可复用的排查和验证流程。遇到相似故障时从当前实现重新定位，不把单次问题记录当作权威案例库。

## 工作流

- [排查顺序](troubleshooting-order.md)：从可复现现象到根因和闭环验证。
- [单元测试失败排查](unit-test-failure-triage.md)：区分产品回归、测试污染和环境问题。
- [AI Coding 会话工作流](ai-coding-session-retrospective.md)：需求契约、实施、审查、验证和交接。
- [事件循环与 Worker 边界](event-loop-worker-boundaries.md)：阻塞工作、取消、所有权和 Context 传播。
- [Tracing 有界写入](tracing-bounded-writer.md)：确认、背压、关闭和失败恢复的判断方法。

## 专题方法

- 配置并发写入：[Agent 配置一致性](agent-config-read-consistency.md)、[配置文件覆盖](agent-config-file-overwrite.md)。
- 数据迁移与并发：[迁移回归](conversation-concurrency-validation.md)、[历史迁移记录](conversation-metadata-migration.md)。迁移命令和发布条件须回到当前部署文档确认。
- 性能调查：[性能测量原则](ai-coding-session-retrospective.md#性能实验)、[性能方案记录](performance-optimization-plan.md)。历史基准不代表当前性能。
- 权限和身份：[MyMCP 手工验证](my-mcp-manual-validation.md)。执行前确认当前身份、scope、数据和清理方式。

## 调查入口

- [故障阶段判别](common-errors.md)
- [代码定位方法](location-paths.md)
- [日志与诊断入口](log-entrypoints.md)

## 收录标准

保留可复用的判别条件、取证顺序、失败边界和验证方式。删除单次调查经过、旧源码清单、历史测试数字、已完成操作和失效案例链接。当前实现细节优先维护在源码、测试、ADR、部署手册或功能契约中。
