# SubAgent 运行可靠性优化方案

> **状态：设计稿（部分已落地）**。本地四项修复、`supervisor.shutdown()` 已落地；MySQL/Redis 跨 Pod 协调尚未实施。当前行为见 [playbook/subagent-runtime.md](playbook/subagent-runtime.md)。


日期：2026-10-26。源码基线：`7ca3874b7cc100cfffc2204e5a09c41cde3f3dc7`。

本文保留初始优化方案，实施状态以下段为准。范围限定为现有 SubAgent 的启动限额、source 隔离、停止、状态一致性和多实例运行，保留用户选择专家、Python 子进程与共享工作区语义。

**2026-10-26 实施更新：** 按用户确认，仅修复四项本地运行问题，网关使用粘性分发，暂不实现跨 Pod 取消。Supervisor 使用启动 reservation，并以 tenant、agent、规范化 run store 目录统一隔离名额和句柄；取消前捕获后代进程，清理独立 Shell session；run store 对已有记录的完整读改写使用每 Run flock。实现集中在 `supervisor.py` 和 `run_store.py`。已引入 `supervisor.shutdown()` 并由应用生命周期调用；仍未引入 MySQL/Redis 协调、worker 信号协议和工具进程注册协议，这些仍属于下文的扩展方案。已有进程清理不应解释为 cgroup 级强隔离。

验收：新增 14 项回归全部通过，直接相关 35 项通过；完整专项从 186/85 变为 218/67，恢复了两个相关测试文件中的 18 项旧 fixture 失败。修改文件 pre-commit 全部通过。详细排查与命令见 [运行手册](playbook/subagent-runtime.md)。

## 1. 判断与选型

当前问题主要位于任务管理层：准入没有预占名额，任务身份与目录隔离维度不一致，父子进程同时修改整份状态，执行所有权只存在于内存。无需因此替换 SWEAgent 内核。

| 路线 | 优点 | 局限 | 建议 |
|---|---|---|---|
| 仅修本地 Supervisor，保留 JSON | 改动集中，容易验证 | 仍不能保证跨 Pod 限额、取消与故障收敛 | 作为第一阶段修复 |
| 保留子进程，MySQL 管状态与准入，Redis 加速通知 | 复用现有基础设施，能统一解决集群任务管理 | 增加状态表、后台协调与故障处理 | 推荐目标方案 |
| 独立任务队列或每任务 Kubernetes Job | 执行资源边界更明确，适合大规模调度 | 部署、工作区挂载、凭据传递和启动开销均增加 | 当前暂不引入；有强隔离需求时再评估 |

## 2. 并发上限失效

代码入口：`supervisor.py::start`，约 189–247、403–414 行。

根因：读取 active 数量后，需要 await 依赖快照，直到启动后才登记句柄。多个请求可以同时通过检查。简单把计数挪到 Popen 前仍有竞态。

本地修复：

- 按完整运行 scope 建立准入锁，在锁内完成“检查配额 + 建立启动 reservation”。
- 快照和 Popen 在锁外执行；`starting` reservation 与运行进程均占用配额。
- 成功后将 reservation 转为运行句柄；失败、取消均以幂等方式释放。进程启动后发生异常，先终止并确认退出，再释放名额。
- 启动期间的 reservation 也必须被 Stop 找到。`asyncio.to_thread()` 的调用方取消后，线程可能继续产出快照，需在产出结束后补清理，不能只在取消瞬间删目录。

集群方案：用数据库中的 scope 配额行串行化准入，在同一个短事务内锁定配额、核对占用、创建 pending run。事务提交后才做快照与启动，不能在数据库事务内等待模型或启动进程。失败释放、终结释放均幂等；数据库不可用时不降级成无限制本地启动。

验收：上限 2 时，三个 barrier 同步请求最多两个获准；分别注入快照失败、Popen 失败、启动取消后，名额能恢复。多实例测试也必须覆盖同一配额竞争。

## 3. source 之间任务互相干扰

代码入口：`subagent_background.py::build_background_subagent_scope`、`supervisor.py::_active_for_scope`、`_reap_scope`。

根因：目录通过现有路径解析器区分 source/runtime scope，内存键却只有 `(tenant_id, agent_id)`。同 tenant、同 agent、不同 source 共用句柄表。B scope 回收 A 的已退出任务时，在 B 目录找不到记录，却删除了 A 的句柄。

修复：

- 为 `BackgroundSubAgentScope` 增加规范化的 runtime scope 身份，使用项目已有 scope 解析函数，避免另行拼接 tenant/source 字符串。
- 句柄表、准入锁、数据库键、通知路由都统一使用 `(runtime_scope_id, agent_id)`。
- 每个 handle 保存自己的 store 归属；回收和清理使用 handle 的归属信息。归属不匹配应产生明确诊断，不能静默丢弃句柄。
- 会话访问另用 `session_id/chat_id` 检查；无需把会话加入配额键，否则会话数可以绕过 Agent 总限额。

验收：两个 source 使用相同 tenant/agent 时，启动、等待、取消、回收和配额互不干扰；缺失 source/scope 的兼容行为也需明确测试。

## 4. 取消后 Shell 继续运行

代码入口：`supervisor.py::_terminate_process_group`，`agents/tools/shell.py` 约 1590–1598 行，以及 `worker.py`。

根因：worker 自建 session，Shell 又自建 session；终止 worker 的进程组不会覆盖 Shell 的进程组。直接 SIGTERM 结束 Python 进程，也不会自动执行协程的 CancelledError 清理。当前父进程默认只等待 1 秒，还短于 Shell 自身可能经历的 TERM/KILL 清理窗口。

修复：

- worker 安装 SIGTERM 处理，把信号转为主执行任务取消；在有限时间内执行 Shell 进程组终止、MCP 关闭和私有快照清理。
- 父 Supervisor 使用独立的控制流程请求取消并等待清理确认；取消请求本身也应可重试。只有确认执行资源退出后，才能报告停止完成并释放执行名额。
- 宽限期覆盖既有 Shell 清理窗口，并为 MCP close 设置上限；父 Supervisor 的强制终止与等待应移出 HTTP 事件循环。
- 父进程维护已登记的工具进程组，强制清理前校验进程身份，避免 PID 重用误杀。若要求 worker 被 SIGKILL 后仍严格保证无遗留进程，应增加任务级容器或受控 cgroup；需先核对 Linux 3.15 与容器权限，不假定可用 cgroup v2 功能。
- 不宜只把 Shell 的 `start_new_session` 改成 false：当前 Shell 清理会 killpg，这可能连 worker 自身一起杀掉。执行与清理必须成套调整。
- 同时纳入应用 shutdown：停止准入、取消或排空任务、限时清理，再关闭存储连接。

验收：真实 Shell 阻塞任务收到取消后，worker 和工具进程组均退出；覆盖忽略 TERM、MCP close 卡住、应用关闭和取消重试。不能仅用 fake Popen 验证。

Kubernetes 的终止宽限期从 PreStop 前开始计时，应用清理预算需要放在 Pod 的总宽限期内，不能简单相加。参见 [Container Lifecycle Hooks](https://kubernetes.io/docs/concepts/containers/container-lifecycle-hooks/)。

## 5. 终态倒退和结果丢失

代码入口：`run_store.py::mark_running/finish/mark_worker_exited/cancel/_write`。

根因：`os.replace` 保证单份文件替换，未把“读取旧状态 → 判断能否迁移 → 写新状态”变成一个原子操作。父进程读取旧记录后，worker 可能已经完成；父进程随后写回旧快照，覆盖终态和结果。此竞争已用真实两个 Python 进程和 barrier 复现。

短期修复：对每个 run 的完整读改写使用跨进程锁，所有写入口均须遵守，包括进度和 worker exit 信息；只锁 `_write` 不够。本地锁用于单实例修复，多 Pod 共享 NAS 时不能未经验证就当作集群一致性方案。

目标方案：

- MySQL 作为生命周期和结果的唯一权威来源，JSON 保留启动材料与诊断用途，避免数据库与 JSON 双向同步状态。
- 状态更新携带 `version`、执行 owner 和执行代次，条件更新成功后才能推进；旧版本和旧 owner 写入必须失败。
- 启动确认仅允许 pending 进入 running；终态不得退回非终态。进度、退出码等更新只修改各自字段，不回写整份陈旧对象。
- 取消请求与取消完成分开。完成与取消竞争时采用明确规则：已经提交的终态保留；取消请求已先被接受时，不再提交新的成功终态。
- 区分业务结果终结和进程清理完成。任务已有结果时，若 Shell/MCP 尚未清理，不能立即释放执行名额。

数据库中的准入锁应使用短事务和索引定位 scope 行；InnoDB 锁定读取的事务规则参见 [MySQL Locking Reads](https://dev.mysql.com/doc/refman/8.4/en/innodb-locking-reads.html)。实际 SQL 需按部署版本验证。

验收：用真实父子进程控制“先读旧状态、后完成、再写旧状态”顺序，最终终态和结果必须保留；完成、取消、进度、退出码并发更新时也必须成立。

## 6. 跨 Pod 无法取消和失联任务不收敛

根因：Popen 句柄只在原应用进程的 `_active` 中；共享文件不能把 OS 进程句柄移交给另一 Pod。当前 `running` 记录没有可验证的执行所有者和存活协议。

推荐协议：

1. 每个 run 保存 runtime scope、agent、session/chat、owner 进程身份、执行代次、心跳/租约、deadline、状态版本和取消请求。owner 身份必须区分同一 Pod 内多个应用进程及进程重启。
2. 任意 Pod 的取消 API 先校验归属，再持久化取消意图，返回“取消已请求”；owner 轮询读取并执行。Redis 只用于及时唤醒 owner。
3. Redis 通知漏收时，数据库轮询仍能完成取消。Pub/Sub 不保证离线订阅者收到消息，因此不能作为唯一控制通道。参见 [Redis Pub/Sub](https://redis.io/docs/latest/develop/use-cases/pub-sub/)。
4. owner 定期续租；失联扫描将记录标为失联/失败原因，而不是永远 running。旧 owner 恢复后，旧代次不能继续写入任务状态。
5. 不自动接管原 Popen，也不自动重跑可能已修改共享文件或调用外部 MCP 的任务。需要重试时创建新 run，并保留旧 run 的失败原因。
6. 租约过期不等于旧进程已经退出。进程处置不明时保留占用/未知执行标记；确认旧 Pod 已退出或完成执行隔离后再复用名额。数据库 fencing 只能保护状态写入，不能撤销已经发生的文件或远端副作用。

已有 `app/crons/coordination.py` 可参考 Redis 连接和配置装配；`app/instance/` 可提供实例元数据。需单独补任务 owner 身份、原子续租和取消协议，不能直接把 Cron leadership 等同于 SubAgent 执行所有权。

验收：A Pod 启动、B Pod 取消；Redis 通知丢失仍可取消；owner 应用进程重启后旧任务可收敛；网络分区、旧 owner 恢复、Pod 消失均不得导致重复执行或旧状态覆盖。

## 7. 测试与实施顺序

当前专项基线仍是 186 passed / 85 failed。84 项依赖已移除内置专家的旧假设，另 1 项是工具集合差异；不是 85 个独立功能缺陷，但会妨碍验证。

建议按以下顺序交付：

1. **恢复测试基线并补失败复现**：使用测试专用专家定义，不恢复已退役的生产内置专家来迎合旧测试。工具集合差异需按当前产品契约修正。
2. **修复本地闭环**：完整 scope 身份、启动 reservation、跨进程状态更新、信号驱动的进程清理与 shutdown，验证单实例可交付。
3. **补集群闭环**：数据库权威状态与集群配额、owner/心跳、持久化取消、失联收敛，执行双实例与故障注入测试。

第一阶段不代表多实例问题已解决。上线集群版本前，应明确完成第三阶段验收。

补充验收还应覆盖总 deadline：从准入开始计时，覆盖快照、MCP 准备、研究、总结和有界清理；父 Supervisor 需有独立 watchdog，不能仅依赖研究阶段的 asyncio timeout。

## 8. 本次证据范围

本方案基于源码和上一轮最小复现：只读 Shell 写入绕过、跨会话工具读取、不同 source 共用句柄、双进程终态倒退、启动取消后快照残留，以及真实 worker/Shell 分组取消。并发限额复现使用 fake Popen；专项 pytest 为 186/85。

GitNexus 索引与本源码 commit 一致，但本轮 context/impact 仍混入无关前端依赖，不能使用其数量评估影响范围。改动范围以源码确认：Supervisor、run store、worker、后台工具、监控 API、Shell 生命周期、应用 shutdown；集群阶段再增加数据库持久化与协调。真实 Kubernetes、Redis/MySQL 故障测试尚未执行。

相关说明：[当前实现报告](subagent-current-implementation-report.md)、[排查手册](playbook/subagent-runtime.md)。
