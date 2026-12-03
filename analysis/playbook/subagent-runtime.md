# SubAgent 当前运行链路排查

核对基线：2026-10-26，`7ca3874b7cc100cfffc2204e5a09c41cde3f3dc7`；2026-12-03 按当前代码复核。历史快照见 [SubAgent 早期分析报告](../subagent-current-implementation-report.md)，其中工具契约已过时，不要作为现状引用。

后续复核及修复验收条件见 [SubAgent 运行可靠性优化方案](../subagent-runtime-optimization-proposal.md)。同日已实施本地运行的四项修复：启动预占名额、source 句柄隔离、独立 Shell 后代清理和状态更新文件锁；网关保持粘性分发，跨 Pod 取消不在本次范围。

## 工具没有出现或专家未执行

1. 检查请求是否有 `selected_expert_id`，或用户文本是否命中子代理意图（`has_subagent_intent(text, enable_subagents)`）。仅设置 `enable_subagents=true` 不会无条件开放工具；命中任一条件才开放。
2. 在当前 Agent workspace 的 `agents/<UUID>.toml` 确认定义有效且启用。UUID 是管理 ID，`name` 是 start 工具使用的精确运行名称。
3. 查 `runner.py::_apply_selected_expert_context`、`react_agent.py::_background_subagent_registration_blocked`。`_selected_expert_start_tool_call` 已删除：选中专家只缩小目录，是否启动由 Main 决定。
4. 当前 `builtin_definition_provider()` 是空列表。不要拿 `plan-researcher` 等历史内置名称作为可用性探针。

## 启动、执行或依赖失败

- `start_subagent.accepted=true` 只代表创建了 Run，仍需看 status。`status=failed` 可能是快照/进程启动阶段失败。
- 默认位置为 `get_tenant_working_dir()/workspaces/<agent-id>/subagent_runs/`，具体 tenant root 受 source/scope 解析影响；不要手写逻辑 tenant 拼目录。
- 读取 `<run-id>.json` 的 errors、effective policy、effective budget、launch diagnostics；`get_subagent(nickname, include_details=False)` 的第一个参数是运行昵称，不是 run_id，当前 `include_details` 不进入该工具返回路径。需要诊断字段时直接读 run JSON 或 `_compact_record()`。
- `<run-id>.stderr.log` 是 worker stderr，`<run-id>.launch.json` 可核对启动定义和路径。`.mcp.json/.model.json` 是包含凭据的消费即删私有文件，不应贴到普通问题记录中。
- `worker_snapshot_failed` 先查依赖/模型快照；`worker_launch_spec_failed` 查 launch 写入；`worker_start_failed` 查 Python 启动；`worker_exited_without_result` 查 stderr 与 worker import/退出；`worker_runtime_error` 查 worker 装配。
- 无 Skill 或 MCP 时先区分“配置未声明”“声明后不可用被 skipped”“MCP 快照存在但连接失败”。`mcps` 缺省继承，`mcps=[]` 不继承。
- 模型继承来自启动时 active model；worker 绑定身份入口是 `bind_tenant_context()`，不可仅在 request dict 中传 tenant 而忽略 ContextVar。

## 等待没有结果或无法停止

- 只有省略 `nicknames` 的 Chat 级 wait 才返回 `terminal_runs`；具名等待返回 `subagents` 列表。其他 start/get/monitor 可以先 reap，之后用 get 按昵称补取。
- wait 范围是 tenant+agent+规范化 run store 目录的本地句柄，Monitor 则按 session 筛选，二者范围不同。
- 取消返回 `not_manageable` 或 HTTP 409 时核对是否落到原 supervisor 进程；共享 JSON 不会恢复 Popen 句柄。
- Monitor `stoppable=true` 当前仅表示记录为 running，不保证本进程持有句柄。
- 主回合 Stop 按 chat_id+msgid 取消本地持有的任务；重启、跨 Pod 与失联回收当前没有完整协议。
- 句柄和启动名额均以 `(tenant_id, agent_id, resolved_run_store_dir)` 隔离。不同 source 应解析到不同目录；不要给不同 source 显式配置同一个 `_subagent_run_store_dir`。
- 取消前捕获 worker 的后代进程，先按原有 TERM/KILL 流程停止 worker，再对独立 session 的后代执行 TERM/KILL 和存活检查。整个阻塞清理在 `asyncio.to_thread` 中执行，不占用共享事件循环。取消任务由 handle 持有并由重复取消请求共享；调用方取消不会打断清理，reap 跳过清理中的句柄，完成前不释放配额。
- 后代枚举遇到 `OSError/psutil.Error` 时，仍尝试终止 worker，日志记录 `background_subagent_descendant_discovery_failed` 和 `descendant_cleanup=incomplete`；此时 cancelled 表示 worker 取消完成，不保证不可枚举的后代已清理。已发现后代的清理失败则保留 handle，不写 cancelled，可重试取消。此行为不等同于容器/cgroup 级执行隔离。
- 清理失败时，显式 cancel 仍报告错误，`wait_for_run` 则返回当前持久化记录而不传播普通清理异常，防止 Goal 唤醒后台任务出现未处理异常。记录仍可能为 running，表示清理未确认；handle 继续占用名额，可重试 cancel。调用方自身取消不会被 waiter 吞掉。
- macOS/受限主机的真实进程测试应检测枚举是否实际成功：成功才验证后代全部退出；拒绝时验证 incomplete 日志和 worker 退出，并在 finally 按测试已知 PID 清理。另用主动注入的拒绝用例确保该分支始终被执行。
- 每个已有 Run 的状态、进度、诊断和退出码更新均在 `<run-id>.lock` 的 flock 内重新读取并写回。锁文件 inode 必须保持稳定，运行时不可单独删除；JSON 仍用临时文件 replace。等锁采用非阻塞重试，取消等待会释放文件句柄。

## 工具被拒绝、结果为 partial

- 子 Agent 可以继承父 Agent 文件写入工具，但 Shell 仍按只读白名单。写文件能力不代表可以运行 pytest、安装软件或部署。
- 白名单存在 sed 组合参数解析绕过，已在文件写入权限关闭时复现文件落盘；当前不可将白名单视为严格只读保证。
- 交互式审批要求在后台会转为拒绝，检查 Tool Guard/Hook 结论，不能通过提示词要求其绕过。
- `research_turn_limit_reached` 表示研究轮次耗尽；`text_finalization_failed` 表示最后无工具文本收尾失败，通常保留研究摘要作为 partial。
- 工具预算耗尽返回工具级拒绝，并不会立即终止整个研究阶段。

## 回归验证基线

```bash
venv/bin/python -m pytest tests/unit/subagents/ tests/unit/agents/test_subagent_research_phase.py -q
```

以下数字均为 2026-10-26 的历史基线，不是当前测试状态；当前应以实际运行结果为准。修复前为 186 通过、85 失败，修复后为 218 通过、67 失败：新增 14 项回归全部通过，并修正 Supervisor/run store 旧 fixture，使原有 18 项失败恢复通过；其他测试的旧内置专家假设和 `emit_wplus_sop_event` 工具集合断言当时仍待处理。

本次直接相关验收为 **35 项通过**，修改文件的 pre-commit 全部通过：

同日评审补充修复（历史记录）：`test_cancellation_regressions.py` 新增 5 项通过，覆盖两种枚举拒绝、真实独立子进程的事件循环 heartbeat、调用方取消/重复取消/查询并发与清理失败重试；连同原有范围共 40 项通过。完整专项为 223/67，失败集合与上一轮 218/67 完全一致，无新增失败。

第二轮评审后（历史记录），取消专项为 10 项通过，完整专项为 228/67，失败集合未变。新增受限主机枚举拒绝分支，以及 PermissionError/TimeoutExpired 在取消前、取消后和晚到 waiter、Goal 唤醒中的持久化状态回退验证。

```bash
venv/bin/python -m pytest tests/unit/subagents/test_local_runtime_regressions.py tests/unit/subagents/test_background_run_store.py tests/unit/subagents/test_background_supervisor.py -q
```

并发回归用 barrier 同步三次 start，限额 2 时只有两个 running、一个 blocked；快照失败、Popen 失败和启动协程取消后均能释放 reservation。不同 source 的配额、回收和取消互不影响。状态竞争覆盖 mark_running、turns、MCP、model 和 worker exit 五个写入口与 finish 竞争；取消回归使用独立 Shell session，并覆盖忽略 SIGTERM 的 worker。

## 社区专家分发失败

专家社区发布、分发、接收和撤回由独立 `market/` 服务实现。先查 `market/src/market/app/routers/experts_market.py`，再查 `marketplace/service.py::distribute_expert`。

分发请求 schema 为 `target_type/target_values`。曾因路由日志读取 `target_tenant_ids/overwrite` 而在 service 调用前触发 AttributeError；2026-10-26 已修正，三类目标均有 HTTP 回归。不要仅验证 service 测试通过就判断 HTTP 入口正常。管理员分发目标固定为用户的 default Profile；用户主动接收接口可选择其他 Profile。

Skill/MCP 随已发布专家版本进入专家私有依赖目录，不安装为普通 Profile 资源。源依赖改动后需要重新发布才能分发新内容。回归入口为 `tests/unit/market/test_experts_market.py`、`test_expert_service.py`；后者模拟远端 Agent reload，避免把文件交付验证与远端服务可用性混在一起。设计与验证见 [分发修复设计](../../docs/superpowers/specs/2026-10-26-expert-distribution-dependencies-design.md)。
