# agent.json 手工修改后被覆盖

## 分析范围与结论

基于主工作区 `CoPaw` 的 `ddb68363426757632f9e8558c53c5b8a0bebddde` 分析，GitNexus 主工作区索引与该 HEAD 一致。未使用其他 worktree 的索引。

`agent.json` 既保存用户配置，又保存运行时 `last_dispatch`。普通对话也会触发整文件保存；此外，默认 Agent 文件还是租户引导自愈的管理对象。因此，“手工改完，稍后恢复”至少有两类不同机制，不能仅凭现象断言是内存缓存定时刷盘：

- 字段丢失、默认字段重新出现或值被规范化：优先看模型解析后整文件写回。
- 多个合法配置同时恢复成 source/default 模板值：优先看严格引导校验失败后的整文件重建。
- 合法字段回到某次旧值：再检查并发读改写、旧 Console 表单、配置分发及失败回滚。

没有现场修改前后文件、运行版本及日志时，能够确认代码机制和复现条件，不能唯一归因生产事件。

## 1. 普通回复引发的整文件重写

调用链：

```text
BaseChannel / ConsoleChannel 回复完成
  -> create_channel_service.on_last_dispatch
  -> update_last_dispatch
  -> load_agent_config
  -> AgentProfileConfig / 子模型解析与规范化
  -> 修改 last_dispatch
  -> save_agent_config
  -> model_dump(exclude_none=True) + open("w") + json.dump
```

代码入口：

- `src/swe/app/channels/base.py`、`src/swe/app/channels/console/channel.py`：回复完成回调。
- `src/swe/app/workspace/service_factories.py:create_channel_service`：传入 Agent 和租户作用域。
- `src/swe/config/utils.py:update_last_dispatch`：每次重新读取文件，然后保存整份模型。
- `src/swe/config/config.py:load_agent_config`、`save_agent_config`：模型解析和完整序列化。

影响：

- `AgentProfileConfig` 使用 Pydantic 默认的未知字段忽略行为；`AgentsRunningConfig` 等子模型显式使用 `extra="ignore"`。拼错、层级放错或当前版本不支持的字段不会进入模型，下一次写回时消失。旧 Agent 级 `active_model` 就不在当前模型中。
- 缺失字段会由默认值补齐；`None` 通常不输出。`running.llm_chat_max_concurrent=null` 等字段会被 validator 转为默认值。
- `ToolsConfig._merge_default_tools` 会补回从字典中删除的内置工具，并移除已退役工具。禁用应设置 `enabled=false`，删除定义不会稳定禁用。
- 历史默认 `system_prompt_files`、旧工作目录路径、MCP 字段别名也存在规范化逻辑。

边界：在读取前已经落盘的、当前模型支持且合法的 `name`、`running.max_iters` 等修改，会被普通回复写回保留。`update_last_dispatch` 不是直接把 `Workspace.config` 的旧快照保存回去。

## 2. 严格引导校验失败后的整文件重建

调用链：

```text
租户 HTTP 请求
  -> TenantWorkspaceMiddleware
  -> TenantWorkspacePool.ensure_bootstrap
  -> 缓存过期后 inspect_bootstrap_readiness
  -> 校验失败
  -> recover_seeded_bootstrap
  -> 无效 agent.json 移为 agent.json.<uuid>.bak
  -> ensure_seeded_bootstrap / ensure_default_workspace_scaffold
  -> 从 default_<source> 或 default 模板重建 agent.json
  -> 最终校验成功后删除本次备份
```

代码入口：

- `src/swe/app/workspace/tenant_pool.py`：默认校验缓存 TTL 为 300 秒；缓存失效后由后续请求触发检查，并不是每 300 秒主动还原文件。其他进程首次检查、缓存失效或进程重启也可能更早触发。
- `src/swe/app/workspace/bootstrap_state.py:inspect_bootstrap_readiness`：严格 JSON 解析和 `AgentProfileConfig.model_validate`；要求默认 Agent 的 `id == "default"`，`workspace_dir` 必须与租户下的规范目录一致。
- `src/swe/app/workspace/tenant_initializer.py:recover_seeded_bootstrap`：移走无效 JSON、重建、成功后删除备份。
- `ensure_default_workspace_scaffold`：目标文件存在时不会主动覆盖；自愈先把它移走，因此随后会进入“文件缺失”的模板创建分支。

触发例子：

- JSON 语法错误，包括手工编辑保存期间暂时出现的半文件。
- 当前模型不接受的值，如 `running.max_iters=0`、不支持的枚举或不合法的字段组合。
- 删除 `workspace_dir`：模型本身默认允许空字符串，但引导额外要求该路径与规范目录一致，所以仍会判为无效。
- 把默认 Agent 的 `id` 改为其他名字，或把 `workspace_dir` 改到其他目录。

这是整份用户配置恢复成模板的直接代码路径。有效 JSON 不等于通过引导校验；`invalid_json` 这个诊断原因还包含模型及身份/路径约束失败。该引导检查针对 `workspaces/default/agent.json`，不能直接套用于所有自定义 Agent。

## 3. 并发、管理操作与显式回滚

- `save_agent_config` 和路由中的 `_save_agent_config_for_request` 都用 `open("w")` 覆盖整文件，没有统一的跨进程事务锁、版本比较或原子替换。
- `agent_config_update_scope` 的锁按事件循环、租户和 Agent 建立，只协调使用它的当前进程 API 路径。回复回调、手工编辑、其他 Pod 不受这把锁保护。
- 若操作 A 读到旧文件，操作 B 手工保存新文件，A 再保存整模型，B 的合法修改也会丢失。Kubernetes 多 Pod 共享同一文件时同样存在此问题；Pod 使用独立存储时则先排查修改的是否为实际请求命中的那份文件。
- 非原子写入还会给引导校验暴露空文件或半文件，存在将正常写入误判为损坏并触发重建的窗口。这是源码推导的并发风险，本次未做实际多进程压力复现。
- `PUT /agent/running-config` 以请求体替换整个 `running` 分组；Console 先加载表单，用户稍后保存，可能把手改后的值覆盖为表单旧值。当前 `useAgentConfig.tsx` 是显式保存，未发现该页面定时自动保存。
- MCP、channels、tools、heartbeat、language、prompt files、Agent 更新等管理操作也会触发整文件保存。
- MCP / running / channel 配置分发会写目标 Agent；部分分发路径失败后直接保存 `original_target_config` 回滚。这是显式恢复旧快照的另一条入口，需要结合分发操作及异常日志判断。
- Hook 管理使用原始字典、原子写和自身的锁/版本检查，但这些约束不覆盖其他所有写入者；Hook 分发也有备份回滚。

## 4. 排除与区分

- `AgentConfigWatcher` 默认 10 秒轮询，只读磁盘、比较 mtime 并处理 channels / heartbeat / memory job 的局部运行时更新，没有保存旧配置到磁盘的代码。它不会周期性还原 `agent.json`。
- 监听器捕获解析错误后记录日志并返回；它没有“解析失败就恢复旧文件”的分支。上述自愈重建发生在租户 bootstrap 链路。
- `Workspace.config` 是缓存，文件监听器并不会把整份新配置同步回该属性。运行时或界面显示旧值与磁盘文件实际被覆盖，是两个不同问题。
- 常规启动迁移在既有 `agent.json` 存在时跳过；普通模板 scaffold 只在文件缺失时创建。不能把“启动必定覆盖”作为一般结论。

## 5. 现场排查顺序

1. 确认具体 Pod、部署版本、effective tenant/source/Agent、根 `config.json` 的 workspace 引用及实际文件路径。保存修改前后原始文件和时间。
2. 区分整份恢复模板、合法字段回旧值、未知字段消失、仅格式/默认项变化、仅界面显示旧值。
3. 整份恢复时，搜索 `tenant_bootstrap_recovery_started`、`tenant_bootstrap_recovery_succeeded`、`recovered_paths` 和 `Running self-heal bootstrap`。成功恢复后 `.bak` 会被删除，找不到备份不代表没有执行过恢复。
4. 字段消失或被规范化时，对照当前版本模型，检查是否恰好发生在一次回复完成后，`last_dispatch` 是否一起变化。
5. 合法字段回旧值时，核查管理 API 写请求、旧表单提交、配置分发失败与多个写入进程。当前普通保存函数没有记录逐次写入的 actor/PID/版本，已有日志未必足以追溯具体写入者。

建议的修复方向（本次未实施）：将 `last_dispatch` 等运行状态移出用户配置；引导面对既有无效用户文件应保留证据并明确报错，避免自动用模板替换整份配置；配置写入统一原子替换，并使用所有写入者共同遵守的跨进程锁或版本冲突检测。原子替换只能解决半文件，不能单独解决丢失更新；也不能单独阻止模型丢弃未知字段。

## 验证记录

2026-10-15 使用项目 `venv/bin/python` 在隔离临时目录运行诊断用例，9 项通过：合法字段保留及未知字段丢失/null 规范化、删除内置工具后被补回、读写间手工修改被覆盖、四种无效编辑触发真实重建并删除备份、合法编辑不触发恢复、监听器不改写文件。重建用例保留真实校验/备份/文件创建链，仅替换无关的技能及 Provider 种子方法。

同时运行现有 `test_bootstrap_state.py`、`test_tenant_recovery.py`、`test_agent_config_watcher.py`、`test_system_prompt_defaults.py`、`test_agents_running_config_llm_workloads.py`，41 项通过。未连接生产环境，未复现生产现场的具体触发事件，未修改运行实现。
