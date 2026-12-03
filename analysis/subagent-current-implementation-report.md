# SubAgent 当前实现分析报告

> **状态：历史快照（2026-10-26）**。工具契约、强制等待与 run-scoped 定义等描述已过时；当前排查以 [playbook/subagent-runtime.md](playbook/subagent-runtime.md) 与 [playbook/subagent-intent-and-expert-discovery.md](playbook/subagent-intent-and-expert-discovery.md) 为准。


分析日期：2026-10-26。版本：`1.0.0.post3`，分支：`perf/event-loop-optimization`，代码基线：`7ca3874b7cc100cfffc2204e5a09c41cde3f3dc7`。

补充复核：同日后续检查已复现跨进程终态倒退、不同 source 共享句柄导致错误回收，以及取消 worker 后独立 Shell 进程组仍存活。上述三项和并发上限问题已按本地执行范围修复，直接相关 35 项测试通过；完整专项为 218 通过、67 失败。跨 Pod 取消按用户要求暂不处理，保持网关粘性分发。Shell 白名单组合参数绕过等其他发现不在本次修复范围。问题根因、证据边界与实施更新见 [SubAgent 运行可靠性优化方案](subagent-runtime-optimization-proposal.md)。

## 1. 结论与阅读范围

当前 SubAgent 可以概括为：**由用户选择专家触发、复用 SWEAgent 执行内核、以独立 Python 子进程运行、共享父工作区、通过文件交换状态和摘要的单层任务执行机制。**

它已经具备专家配置管理、启动依赖快照、独立模型选择、Skill/MCP 装配、权限约束、轮次与工具预算、取消和监控等能力。但当前公开请求链路主要开放“选定一个 Agent-owned 专家执行本轮任务”；底层保留的 Skill-owned、临时定义、Goal 唤醒等代码，不能直接等同于当前产品入口可用的完整多 Agent 编排能力。

本次对 `src/swe` 全目录做了文件、Python 语法结构与引用扫描：共 583 个 Python 文件，232,873 行，AST 解析无语法错误。进一步精读了 `app/subagents/` 全部 16 个文件、后台工具、专家与监控路由，以及主 Agent、Runner、模型工厂、租户上下文、停止协调等直接集成代码。其他子系统按功能域与入口核对，未对全部 23 万行逐行审计，也未做全后端安全审计。本文结论以当前源码为准，历史 ADR 仅用于解释演进。

GitNexus 绑定仓库根（登记名 CoPaw），索引 commit 与 HEAD 一致，索引时间为 2026-10-22。实际查询出现符号关联混入无关前端引用、查询返回的 process 无法通过资源读取等异常，因此图谱只用于发现入口；关键调用关系均以源码交叉核对，不把图谱缺少调用者解释为不存在调用者。

### 最重要的五点

1. **当前工具开放条件是 `selected_expert_id`，不是 `enable_subagents`。** 普通请求中仅打开后者，不会注册后台 SubAgent 工具。
2. **专家可以继承父 Agent 的文件写入能力。** 当前后台路径不再统一只读；Shell 仍执行只读命令白名单，MCP 按 server 授权并继续经过 Tool Guard。
3. **后台运行不等于分布式调度。** 进程句柄、并发计数和取消能力保存在当前 Python 进程内；即使 JSON 文件共享，也没有跨 Pod 的任务所有权和接管协议。
4. **并发上限竞态已修复。** 启动前同步预占名额，starting 和 active 按 run_id 去重计数；失败或启动协程取消均释放预占。
5. **测试基线仍有脱节。** 修复后专项测试 285 项中 218 通过、67 失败；新增 14 项回归全部通过，并修正了直接相关测试中的旧专家 fixture。

## 2. 在整个后端中的位置

> 更新说明：本文关于普通请求必须选择专家才能开放工具的结论已经过时。当前代码将用户输入中的固定关键词或请求的 `enable_subagents` 标志作为显式意图入口，另保留显式专家选择入口；权威决策见 [ADR 0041](../docs/adr/0041-subagent-intent-and-configurable-expert-discovery.md)。

| 后端区域 | 与 SubAgent 的关系 |
|---|---|
| `cli/`、`app/_app.py` | 启动应用、路由到租户和 Agent 工作区；worker 另有模块入口 |
| `app/multi_agent_manager.py`、`app/workspace/` | 管理长期存在的 Agent Profile 工作区；这与短生命周期 SubAgent 运行不是同一个层次 |
| `app/runner/` | 解析请求和专家选择、生成强制工具调用、协调主回合和停止 |
| `agents/react_agent.py` | 主 Agent 与子 Agent 共用的 ReAct 内核、工具与 Skill 装配；提供专用 research phase |
| `app/subagents/` | 定义管理、权限合成、子进程监督、快照、执行、结果落盘与监控 |
| `config/`、`constant.py`、`tenant_models/` | 提供租户、source、scope、工作区与配置隔离语义 |
| `providers/`、`local_models/` | 提供模型及 Provider；子任务通过启动时的私有快照装配模型 |
| `app/mcp/`、`agents/mcp_tool_registrar.py` | worker 独立建立 MCP 连接，不复用父进程中的客户端对象 |
| `security/`、`agents/tool_guard_mixin.py` | 文件路径边界、Shell 安装策略、SubAgent policy、Hook 和工具审批治理 |
| `agents/memory/` | 主会话记忆体系；子任务关闭 memory manager，使用独立的进程内研究上下文 |
| `tracing/`、`token_usage/` | 共用模型包装与记录基础设施；SubAgent 自身结果中的 token 指标未完整填充 |
| `app/goals/`、`app/plans/`、`app/answer_turn/` | Goal 关联与唤醒的底层桥接、模式选择、父回合停止时取消子任务 |
| `app/channels/`、其他业务 routers/services、`database/`、`envs/`、`tunnel/` | 提供请求入口及业务支撑；SubAgent 运行状态本身没有接入 Redis/MySQL 调度存储 |

术语上需要区分：**Agent Profile** 是拥有配置、工作区与服务的长期对象；**Definition/专家** 是可复用的执行配置；**Run** 是某次任务；**worker** 是承载该 Run 的操作系统进程。一个 Definition 可以产生多次互不继承研究上下文的 Run。

## 3. 当前真实请求链路

```mermaid
sequenceDiagram
    participant U as 用户/Console
    participant R as AgentRunner
    participant M as 主 SWEAgent
    participant S as BackgroundSubAgentSupervisor
    participant W as worker 子进程
    participant J as 每 Run JSON
    U->>R: 消息 + selected_expert_id
    R->>R: 解析启用的专家、绑定社区依赖视图
    R->>M: forced start_subagent(name, objective)
    M->>S: 工具治理通过后 start
    S->>S: 权限/预算合成、Skill/MCP/模型快照
    S->>J: pending + launch spec
    S->>W: python -m swe.app.subagents.worker
    S->>J: running + PID
    S-->>M: accepted + run_id
    W->>W: 绑定租户上下文、连接 MCP、创建新 SWEAgent
    loop 研究阶段
        W->>W: 推理 → 工具策略/Hook/Tool Guard → 工具
        W->>J: turns_used
    end
    W->>W: 单次无工具文本收尾
    W->>J: completed / partial / failed
    loop 强制等待选定的 Run
        M->>S: wait_subagent / get_subagent
        S-->>M: 状态与精简 summary
    end
    M-->>U: 基于专家结果继续组织回答
```

关键入口：`app/runner/runner.py:2337`、`:2347`、`:4295`，`agents/react_agent.py:866`，`agents/tool_guard_mixin.py:2492`。

### 3.1 工具可见性和模式限制

`SWEAgent._background_subagent_registration_blocked()` 要求：

- 当前角色不是 `subagent` 或 `completion_judge`；
- 存在 Agent ID；
- `selected_expert_id` 非空。

Runner 虽然把 `enable_subagents` 放入 request context，但当前注册判断不消费它。`has_explicit_subagent_run_id()` 仍保留在工具模块中，也不是当前注册条件。

Runner 在 Goal 或 Plan 模式下不读取专家选择；因此正常请求路径不能据底层的工具白名单或 Goal 回调，推断这些模式已经开放专家委派。底层若由其他调用者直接构造工具，可以访问更多能力，这属于另一层集成。

### 3.2 选择专家后的执行语义

Runner 以管理用 UUID 找到当前工作区下启用的专家，再生成以运行时 `name` 为参数的 `start_subagent`。用户文本成为 `objective`；强制调用默认没有父会话历史，也没有自动生成的背景摘要。

接受启动后，Tool Guard 的 replay 后续逻辑持续产生 `wait_subagent(timeout_ms=3000)`，必要时补 `get_subagent(run_id)`，直到指定 Run 终态，再让主 Agent 组织输出。启动不被接受时给出明确的专家启动失败信息。

这说明它在进程层面是后台执行，在当前交互层面通常仍是**主回合等待选定专家**。目前没有通用的拆任务、DAG、自动负载分配或专家之间消息路由。终态后主 Agent 恢复正常推理，代码也没有把它限制成只能逐字转发专家文本。

## 4. 专家定义与管理

| 来源 | 存放与命名 | 当前状态 |
|---|---|---|
| `agent_owned` | `<workspace>/agents/<UUID>.toml`；TOML `name` 是运行时精确名称 | 当前产品主入口；支持选择专家、配置管理和运行 |
| `skill_owned` | 有效 Skill 的 `agents/*.toml`；运行时名 `<skill>:<local-name>` | 加载器和底层目录支持；当前 selected-expert 目录分支会只保留选中的 Agent-owned 专家 |
| `run_scoped` | 未命中名称且提供 `instruction` 时临时构造 | 底层工具支持；选定专家模式中未知名称会被先行拒绝，不能走此 fallback |
| `builtin` | `builtin_definition_provider()` | 当前返回空列表；代码保留 `_builtin()` 工厂，不能把旧的四个内置研究专家列为现有能力 |

名称解析是精确匹配。`trigger_keywords` 用于目录描述，当前启动路径没有关键词评分、语义路由或自动最佳专家选择。`DefinitionMatchMetadata.score=1.0` 表示精确命中，不是模型或检索得分。

### 4.1 Agent-owned 专家管理

`AgentOwnedDefinitionRepository` 与 `/experts` 提供列表、详情、预览、创建、更新、启用、禁用和删除。创建时强制 `enabled=false`；保存和启用是独立动作。名称不允许 `:`、`/`、`\\`，启用时检查与其他启用专家及内置名称冲突。

管理身份是稳定 UUID，名称可以编辑。revision 为 TOML 内容的 SHA-256，修改操作要求 `If-Match`。持久化使用进程内 RLock、`fcntl.flock`、临时文件、`fsync` 和 `os.replace`。这比运行状态 JSON 的并发更新保护更完整。

损坏的 Agent-owned 包仍可作为 `valid=false` 显示，便于修复；Skill-owned 无效包被收集进 load errors，其他包继续加载。Skill-owned TOML 拒绝未知字段，Agent-owned 仓库会保留额外 TOML 字段，两者的兼容策略并不相同。工具构建目录时没有向主 Agent 返回 Skill load errors。

当前 Expert API 的主要路由如下，实际 `/api` 与 Agent scope 外层前缀由路由挂载决定：

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/experts`、`/experts/{definition_id}` | 列表、详情 |
| POST | `/experts/preview`、`/experts` | 预览、创建 |
| PUT | `/experts/{definition_id}` | 按 revision 更新 |
| POST | `/experts/{definition_id}/enable`、`.../disable` | 启停用 |
| DELETE | `/experts/{definition_id}` | 按 revision 删除 |

### 4.2 社区专家的依赖冻结

Agent-owned metadata 可带 `community` 身份，包含 item ID、版本及内容指纹。收到的依赖位于 `<UUID>.dependencies/`。首次选择时，`session_dependencies.py` 为 Chat 建立 `.expert_sessions/<chat-id>/<definition-id>/` 私有依赖视图，后续 Run 再从该视图复制启动依赖，避免同一 Chat 中途因管理员更新包而切换依赖。

会话视图复用匹配检查主要依据 definition ID 与 item ID，绑定文件保存原始依赖名单；这是主动保留旧 Chat 依赖的行为。它冻结的是依赖视图，不能理解为整个专家 Definition 在 Chat 内永久固定：Runner 和工具目录仍会读取当前专家包。Chat 删除路径接入了视图释放，模块也提供按专家释放视图的函数。

## 5. 主 Agent 工具契约

| 工具 | 输入 | 主要语义 |
|---|---|---|
| `start_subagent` | `name`、`objective`、可选 `instruction/background` | 解析定义并启动，返回 Run handle；不能直接传 budget、工具策略或任意 spec 字段 |
| `wait_subagent` | `timeout_ms=3000` | 等待当前 tenant+agent scope 的本进程 active handles，不按当前 Chat 或某个 Run 过滤 |
| `get_subagent` | `run_id`、`include_details=false` | 读取该 scope 的单个 Run，可补取历史终态 |
| `cancel_subagent` | `run_id` | 取消当前进程持有句柄的 Run；已终态返回现状，无句柄返回 `not_manageable` |

`SubAgentStartRequest` 拒绝额外字段；`objective` 上限 4096 UTF-8 bytes，`background` 上限 16384 bytes，`instruction` 上限 8192 bytes。已解析到 Definition 时，传入的 instruction 不会覆盖定义中的指令。

默认启动结果包含 `accepted/run_id/status/agent_name/nickname/objective`。并发拒绝时 `accepted=false,status=blocked`。已经创建 Run、但快照或进程启动失败时，工具可能返回 `accepted=true,status=failed`：**accepted 代表请求产生了 Run，不代表任务执行成功。**

默认结果只暴露 `result.summary`，文本收尾失败时额外给 `error_code=text_finalization_failed`。失败且没有 AgentResult 时，从记录 errors 合成最多 1024 字符的失败摘要。详细读取才包含 spec、effective policy、错误、PID/退出码、受控启动诊断与最多 4096 字符的 stderr tail，不直接返回 stderr 文件路径。

`wait_subagent.terminal_runs` 只返回本次 reap 新观察到的终态，不是持久化消息队列。其他 start/get/monitor 操作也可能先完成 reap；错过后应使用 `get_subagent(run_id)`，不能依赖下一次 wait 重播历史结果。

## 6. 进程、上下文和依赖装配

### 6.1 Supervisor 与 worker 的分工

Supervisor 负责并发检查、定义权限和预算、依赖快照、创建运行记录、写 launch JSON、用当前 `sys.executable` 启动 `python -m swe.app.subagents.worker`，并持有 Popen 对象。子进程 `start_new_session=True`，stdout/stdin 指向 DEVNULL，stderr 写入该 Run 的文件。

worker 读取 launch spec、恢复运行记录、绑定 tenant/user/source/scope/workspace ContextVar、消费模型和 MCP 私有快照、独立连接 MCP，再调用 `SubAgentRuntime.run()`。父进程中的 request context 对象、MCP 连接和主会话 memory 不会直接跨进程共享。

`WorkerLaunchSpec` 对 request context 采用白名单，只保留 session/chat/turn/msgid/user/channel/source/trace/tenant/scope/agent 等身份。它去掉父配置中的 MCP 字段并递归移除名称类似 secret 的字段。完整 MCP/Provider 数据通过另行创建的私有文件传递。

### 6.2 Skill、MCP 和模型规则

| 项目 | 当前规则 |
|---|---|
| Skill | 仅加载定义显式声明且父回合有效的 Skill；有父回合快照目录时以其为准，不回退到同名可变目录 |
| Skill 复制 | 为每 Run 创建独立副本，核对可用的内容签名；拒绝 symlink，逐项 no-follow 打开，防止检查后替换 |
| Skill 缺失 | 普通定义记录 skipped 并继续；社区依赖根缺失等路径失败闭合，详见快照函数的具体异常分支 |
| MCP 字段缺省 | 继承父配置中全部启用 MCP；这同样适用于底层 run-scoped 路径 |
| `mcps=[]` | 明确不加载 MCP |
| MCP 指定名单 | 限定父配置中启用的同名 client；社区专家使用自己的冻结 MCP 配置 |
| MCP 连接 | worker 独立连接，每个 connect 最多 30 秒；连接异常跳过该 client，最终关闭自己建立的连接 |
| 模型缺省 | 启动时读取该租户 ProviderManager 的 active model，保存 Provider 和模型配置 |
| 模型覆盖 | Agent/Skill metadata 可声明 `{provider,id}`；引用不可用时选 active model，实例化失败时可使用冻结的 fallback |
| 模型快照 | 保存 selected 与 parent 两套 slot/provider；Provider 内模型参数也随快照保存 |

“继承父模型”在这里具体指**启动时 ProviderManager 的 active model**。快照接口并没有接收当前主 Agent 已实例化的 model/provider，因此主 Agent 采用其他临时覆盖、或 active model 在其创建后发生变化时，两者未必一致。

私有 MCP/model 快照以 `0600` 创建，run store 目录设置为 `0700`，读取后立即删除，并有启动失败、取消和 reap 时的清理。普通 launch JSON、结果 JSON、stderr 与 Skill 副本没有同样的消费后删除流程。快照冻结的是选定配置和本地副本，不冻结远端 MCP 服务数据，也不代表所有运行时配置都已经不可变。

### 6.3 隔离强度

子任务使用独立 SWEAgent、独立 `InMemoryMemory`，关闭 memory manager、task tracker 与默认工作区 Skill 自动加载，只接收明确传入的快照目录。系统提示由 Definition instruction、固定运行约束、标记为不可信的 background、工作区和工具清单组成；objective 是结构化用户消息。

工作目录仍是父工作区，文件变更对父 Agent 和同工作区其他任务可见。当前没有为 SubAgent 创建 sandbox、容器、worktree、独立 OS 用户或独立持久记忆。进程隔离减少 Python 对象和事件循环互相影响，不能提供文件写入冲突隔离或操作系统权限隔离。

## 7. 权限与治理的真实边界

后台路径先由 `_parent_policy_from_config()` 从已知内置工具中挑选父配置启用项。Definition metadata 再通过 `inherit/allow/deny` 收窄，最后与 runtime/workspace policy 求交集，deny 优先，mutation 开关取 AND。

需特别注意以下实现差异：

- `build_definition_policy()` 对没有 agent/skill metadata 的 Definition 直接复制 parent policy；后台路径不会把顶层 `definition.permission/tools` 当作完整限制来源。同步 DelegationManager 则直接使用顶层 permission。这两条路径语义不同。
- 父工具允许 `write_file/edit_file` 且 mutation 开关满足时，后台专家可以写文件。`edit_file` 同时要求写入和 patch 开关。
- Shell 仍按只读命令 allowlist 校验，默认包括 `pwd/ls/rg/grep/sed/git status/diff/grep/log/show`，拒绝序列、管道、重定向、外部执行参数和 sed 写入/执行等操作。不能因为能够写文件就推断能够运行任意 Shell、测试或安装软件。
- MCP 首先按快照中成功连接的 server 身份授权；`validate_tool_call()` 的 MCP 分支不使用内置工具 allow/deny、mutation 开关来判断远端动作。随后仍有普通 Tool Guard。当前不是 MCP 方法级读写权限模型。
- `PermissionPolicy.network_enabled` 虽存在，当前未形成网络开关的执行闭环，不能把字段默认 false 解释成 worker 无法联网。
- SubAgent 工具策略在 PreToolUse Hook 之前检查并计数，Hook 改写后再次校验策略；之后还会经过安装策略与 Tool Guard。审批要求不是提示词约定。
- 子任务不能发起交互式审批等待：Hook ASK 或 Guard needs approval 会转为拒绝；已预批准或自动允许的路径仍可执行。
- 嵌套委派在正常工具注册、运行提示和同步管理器中被阻止。但 Supervisor.start 本身并没有统一验证调用角色，直接内部调用者仍应遵守此约束。

`DelegationSpec.scope/constraints/allowed_actions/forbidden_actions/evidence_requirements` 目前未转化为独立的路径授权或证据验收执行器。研究阶段的用户消息主要只有 objective，完整 spec 会进入最终收尾上下文。上述结构字段不能当作已经落实的安全边界。

## 8. 执行、预算和结果

### 8.1 两阶段执行

第一阶段 `SWEAgent.run_research_phase()` 在独立 memory 中运行 ReAct。每轮推理后更新轮数；没有 tool_use 时认为研究自然结束，有工具时按 parallel_tool_calls 配置执行；达到 max_iters 后明确返回 `turn_limit_reached`，不会进入 AgentScope 的自由总结 fallback。

第二阶段由 Runtime 直接调用 formatter/model，只携带完整 spec 与最多 32,000 字符、优先保留较新消息的研究记录。不传工具、不要求 JSON 或原生结构化输出，非空纯文本成为 summary。Runtime 不自行重试此阶段；共用的 RetryChatModel 仍可能在底层重试瞬态模型请求，不能把“单次收尾”理解为绝对一次 HTTP 请求。

| 情况 | Run 结果 |
|---|---|
| 研究自然结束，文本收尾成功 | `completed` |
| 研究触及轮次上限，收尾成功 | `partial`，错误码 `research_turn_limit_reached` |
| 收尾空白、异常或超时 | `partial`，错误码 `text_finalization_failed`，回退研究文本；无可用文本时为固定 fallback |
| 研究阶段超时 | `failed`，错误码 `timeout` |
| 研究/装配运行异常 | `failed`，`runtime_error` 或 worker 级错误 |
| 本进程取消运行进程组 | `cancelled`，若已经进入终态则保留原终态 |

AgentResult 的可信 identity、status、metrics 和 errors 由程序构造；模型只提供 summary。当前没有 findings、risks、recommendations、artifact 等结构化产出字段。`ReturnPolicy.max_summary_tokens` 未用于结果硬截断或模型 token 配额。

### 8.2 预算的实际含义

平台默认 `max_turns=50`、`max_tool_calls=30`、`timeout_ms=600000`。Agent/Skill TOML 只能配置 1 到这些默认上限之间的值；有效预算取 Definition 与 DelegationSpec 的逐项最小值。当前 start 工具不开放用户覆写预算。

研究轮次上限为 `min(parent.running.max_iters, max(1,max_turns-1))`，通常预留 1 轮收尾。`max_turns=1` 时仍允许至少 1 轮研究和 1 轮收尾，存在总轮次大于配置值的边界，需要在迭代中明确语义。

工具预算在策略通过后、Hook/Guard/真实执行之前计数，包含后续可能被治理拒绝的尝试；超额返回被阻止的工具结果，研究循环仍可继续到正常回复或轮次上限，因此工具超额不自动产生专门的 Run 终态。

Runtime 的总时间预算覆盖其初始化和研究/收尾剩余时间计算，但 worker 在进入 Runtime 前进行的 MCP 连接等准备不在该 deadline 内；Supervisor 也没有独立进程 watchdog。它不是从 start 请求到整个进程退出的严格十分钟上限。

结果填写轮次、工具计数和耗时；input/output tokens 仍默认 None。失败结果经部分分支会使用空 Metrics，不保证保留失败前已消费的全部用量。

## 9. 状态、存储、监控和停止

### 9.1 状态与存储布局

```text
<tenant-runtime-root>/workspaces/<agent-id>/subagent_runs/
  subagent-<id>.json           运行记录、结果、有效权限/预算、诊断
  subagent-<id>.launch.json    启动契约、Definition 和私有快照路径
  subagent-<id>.stderr.log     worker stderr
  subagent-<id>.skills/        本次加载的 Skill 副本
  .subagent-<id>.mcp.json      一次性私有 MCP 配置
  .subagent-<id>.model.json    一次性私有模型/Provider 配置
```

默认目录由 `get_tenant_working_dir()` 解析，受 source/scope 上下文影响，不应把逻辑 tenant 字符串自行拼接成最终目录。显式 `_subagent_run_store_dir` 可覆盖位置，主要用于集成或测试。

后台常见状态是 `pending → running → completed/partial/failed/cancelled`。模型还声明 `paused/expired`，当前没有对应的 pause/resume 或过期调度流程。`blocked` 用于启动拒绝/同步结果，不在 BackgroundRunStatus 中。

PerRunSubAgentRunStore 使用每 Run 一个 JSON 与临时文件替换，避免读到半份 JSON；已有记录的状态、进度、诊断和退出码更新使用稳定的 `<run-id>.lock` flock 保护完整读改写。终态判断在锁内读取最新记录，保留先提交的终态与结果。已用真实双进程 barrier 验证五种更新入口不会覆盖完成结果；此处不宣称多 Pod 文件系统的一致性保证。

同步 DelegationManager 另有 InMemory 和聚合式 LocalJson store，状态以 queued 开始，默认写 `subagent_runs.json`。在 `src/swe` 中，DelegationManager 主要为定义/导出与内部能力保留，未发现公开请求路径调用它；默认 registry 为空时也没有可解析的内置专家。

### 9.2 监控接口

- `GET /subagents/runs?chat_id=...`：确认 Chat 存在，按该 Chat 的 session ID 筛选运行记录。
- `POST /subagents/runs/{run_id}/cancel`，body 为 `{chat_id}`：只允许该 session 下 running 状态，找不到返回 404，非 running 或当前进程不可管理返回 409。

监控返回任务名、昵称、目标、状态、时间、轮数与时间预算比例、最多 160 字符的结果/错误预览；没有实时子 Agent token 流、完整工具时间线或研究日志流。当前 `stoppable` 仅依据 `status==running`，未检查 supervisor 是否持有句柄，因此可能显示可停止而实际取消返回 409。

每次 snapshot 会扫描该 Agent run 目录下的 JSON 并反序列化后筛选 session；读取工作已放入 runtime state worker，但没有分页或基于 session 的索引。历史 Run 和 Skill 副本积累后，扫描和存储成本会增长。

### 9.3 取消与生命周期

Supervisor 在终止前捕获 worker 的后代进程，对 worker 进程组发送 SIGTERM，默认等待 1 秒，未退出再 SIGKILL；随后独立对后代执行 TERM/KILL 并检查存活，覆盖 Shell 自建 session。进程清理成功后才移除 handle、写 cancelled。主回合停止通过 AnswerTurnCoordinator 的 SubAgent port，以 chat_id+msgid 取消本轮本进程管理的任务；SWEAgent.interrupt 也会尽力取消当前选中专家的 Run。

正常 worker 会关闭 MCP 连接、删除私有快照。进程被强制终止时依赖父进程取消/reap 的补充清理。未发现将默认 Supervisor 挂入应用 shutdown 的统一 drain/terminate 流程，也没有重启后重新绑定进程句柄、心跳续租、失联任务过期或断点恢复实现。

## 10. 能力与限制清单

| 能力 | 当前判断 |
|---|---|
| 用户显式选择 Agent-owned 专家执行本轮 | 已接入 |
| 专家 CRUD、版本冲突保护、启停用 | 已实现；revision 与业务版本是不同概念 |
| 单次独立上下文研究及纯文本结果汇总 | 已实现 |
| Skill/MCP/Provider 启动快照 | 已实现；有明确降级与失败分支 |
| 父权限范围内文件修改 | 已实现；共享工作区 |
| 任意 Shell、自动跑测试、任意安装软件 | 当前 SubAgent Shell 白名单不开放 |
| Skill-owned / run-scoped 专家 | 底层可构造；当前正常 selected-expert 入口不开放这两类目录 |
| 多个后台 Run 并行 | Supervisor 支持；默认每 tenant+agent+规范化 run store 目录本进程上限 2，启动阶段也占名额 |
| Goal 关联/成功后唤醒 | 底层桥接存在；当前 Runner 的 Goal 模式不选择专家，完整产品链路不能据此宣称可用 |
| 多层委派、子 Agent 对话、增量发消息 | 未实现公开协议 |
| 持久记忆、上下文 fork、恢复任务 | 未形成执行能力 |
| worktree/sandbox/容器隔离 | 未实现 |
| 分布式队列、跨 Pod 取消、重启接管 | 未实现 |
| pause/resume、expired 清理 | 仅部分枚举/字段保留，无执行闭环 |
| 结构化证据/产物验收、summary token 上限 | 仅部分 spec 字段，无完整执行闭环 |

## 11. 已确认问题与迭代风险

下表区分“已复现”“源码确认的限制”和“待补并发验证的风险”，不把静态推断伪装成线上事故。

| 优先级 | 问题与证据 | 影响及建议 |
|---|---|---|
| 已修复 | **并发限额竞态。** start 在首次异步准备前登记 reservation | barrier 三并发验证上限 2；快照/Popen 失败与启动取消均释放预占 |
| 已修复 | **source 句柄互相干扰。** `_active` 和 reservation 使用相同的完整目录 scope | 相同 tenant+agent、不同目录的配额、回收与取消均有回归 |
| 已修复 | **取消遗漏独立 Shell session。** 停止 worker 前捕获后代并补充清理 | 真实进程覆盖普通退出及忽略 SIGTERM；不等同于容器级隔离 |
| P1 | **多实例所有权缺失，源码确认。** `_active` 仍是进程内字典 | 用户当前使用网关粘性分发，本次不实现跨 Pod 取消与重启接管 |
| P1 | **专项测试基线仍有脱节。** 修复后 67/285 失败 | 本次修正两个直接相关文件的旧 fixture；其他文件继续按当前产品入口与底层能力的不同契约修正 |
| 已修复 | **终态倒退与结果丢失。** 每 Run 的完整更新使用跨进程 flock | 五种非终态/元数据更新与 finish 的真实进程竞争均保留 completed 和摘要 |
| P2 | **产品入口与底层能力不一致，源码确认** | enable_subagents、Skill-owned、run-scoped 和 Goal 桥接容易被误认为当前已开放；先确定后续要做“选专家”还是“主 Agent 自主编排” |
| P2 | **预算有边界缺口，源码确认** | max_turns=1、连接准备时间、工具超额只阻止工具、无硬进程 deadline；需要统一预算起止点与耗尽结果 |
| P2 | **共享工作区且可写，源码确认** | 并行任务可能覆盖同一文件；需要明示任务 ownership/文件冲突策略，再决定是否引入 worktree 或产物提交阶段 |
| P2 | **监控 stoppable 与可管理性不一致，源码确认** | 无本地 handle 时按钮仍可能可点，最终 409；需同步能力信息或把取消转发给 owner |
| P2 | **持久化文件无统一保留/清理策略，源码确认** | launch/result/stderr/Skill 副本长期增长，monitor 全量扫描；需要 session 索引、分页及明确保留周期 |
| P2 | **定义权限模型存在两套语义，源码确认** | legacy 顶层 permission 与 metadata.tools、同步和后台路径不完全一致；后续应先统一有效配置解释，避免只改 schema 而不改执行路径 |

修复前并发复现使用临时目录、fake Popen、mock 的依赖/模型快照，以 barrier 同步 3 次 `Supervisor.start()`；观察结果为上限 2 仍有 3 个 running。修复后同类回归为两个 running、一个 blocked。这验证的是 Supervisor 准入逻辑，不是生产吞吐或线上发生频率。第 12 节保留修复前审计与测试基线；本次验收更新见文首和运行手册。

工具可见性还有一处现有差异：`emit_wplus_sop_event` 在 `_tool_functions()` 中，而 `_subagent_tool_settings()` 没有为其设置 false；注册器使用缺省 true，导致它可见。正常 SubAgent policy 又会拒绝未允许工具，因此目前证据支持“多余工具暴露和无效调用风险”，不支持把它定性为已成功执行越权操作。

## 12. 本次验证基线

使用项目虚拟环境执行：

```bash
venv/bin/python -m pytest tests/unit/subagents/ tests/unit/agents/test_subagent_research_phase.py -q
```

结果：**186 passed，85 failed，共 271 项**。为归类失败，随后以 `--tb=no --junitxml=/private/tmp/subagent-baseline-20261026.xml` 重跑，同样为 186/85。

| 测试文件 | 通过 | 失败 |
|---|---:|---:|
| `test_agent_definitions` | 11 | 0 |
| `test_agent_owned_runtime_catalog` | 1 | 0 |
| `test_background_run_store` | 1 | 7 |
| `test_background_supervisor` | 2 | 11 |
| `test_background_tools` | 15 | 7 |
| `test_background_worker` | 9 | 26 |
| `test_model_runtime_config_snapshot` | 1 | 0 |
| `test_models_registry_policy` | 66 | 5 |
| `test_monitor_api` | 1 | 10 |
| `test_react_agent_and_guard_integration` | 60 | 1 |
| `test_runtime_and_delegation` | 3 | 18 |
| `test_skill_definitions` | 13 | 0 |
| `test_subagent_research_phase` | 3 | 0 |

失败归类：77 项 `KeyError: plan-researcher`；3 项对空 builtin 列表取首项；2 项断言旧内置集合/来源；2 项 DelegationManager 因空 registry 未进入预期执行或落盘；1 项工具可见集合含额外 `emit_wplus_sop_event`。因此不能把 85 项都当成 85 个独立运行缺陷，也不能声称当前 SubAgent 回归验证已通过。

验证范围不包括真实 LLM/MCP 集成、Linux/Kubernetes 多 Pod、网络/存储故障、真实跨进程取消与终态竞争；本次没有运行全后端 pytest 或全量 pre-commit，没有修改后端代码与测试。

## 13. 面向下一轮迭代的落点

建议先确定产品方向，再修改执行器：

1. **先恢复可用基线。** 对齐测试和当前 selected-expert 契约，补并发准入、max_turns=1、无本地 owner 的取消与状态竞争场景。
2. **明确执行所有权。** 在 Kubernetes 多实例条件下，先决定任务由哪个实例负责、取消如何路由、实例消失后如何终结，再扩大后台并行和自主委派。
3. **统一能力语义。** 明确 Definition 顶层 permission 与 metadata 的关系，区分提示字段与强制约束；让 budget、stoppable 和实际执行能力一致。
4. **再扩展编排。** 若目标是主 Agent 自主拆分，可在已有 Supervisor/Runtime 上增加入口和编排层；需同时解决任务依赖、结果归并、共享文件冲突与失败传播。若目标只是专家中心，优先改善配置诊断、依赖缺失提示、监控和存储生命周期。

| 后续改动 | 首要代码入口 |
|---|---|
| 改触发入口、支持自主选择 | `agents/react_agent.py::_background_subagent_registration_blocked`、`app/runner/runner.py::_apply_query_mode_context` |
| 改专家选择和强制执行 | `runner.py::_selected_expert_start_tool_call`、`tool_guard_mixin.py::_selected_expert_follow_up` |
| 增加/调整专家配置 | `subagents/agent_definitions.py`、`skill_definitions.py`、`models.py`、`routers/experts.py` |
| 修并发、取消、跨实例所有权 | `subagents/supervisor.py`、`run_store.py`、`worker.py` |
| 改权限与审批 | `subagents/permissions.py`、`subagent_background.py::_parent_policy_from_config`、`tool_guard_mixin.py::_acting_policy_denial` |
| 改上下文、研究、收尾与预算 | `subagents/runtime.py`、`react_agent.py::run_research_phase` |
| 改 Skill/MCP/模型冻结 | `subagents/launch_snapshot.py`、`session_dependencies.py`、`worker.py`、`agents/model_factory.py` |
| 改监控与停止体验 | `subagents/monitor.py`、`routers/subagents.py`、`answer_turn/coordinator.py`、`workspace/workspace.py` |

相关定位经验见 [SubAgent 排查手册](playbook/subagent-runtime.md)。早期的 [工具报错分析](subagent-tool-errors-design.md)、ADR 0010/0023/0024 中的入口或结果字段描述有历史语义，后续迭代应从本文标明的当前入口和源码重新校验。

## 14. 补充：专家社区发布与分发（独立 Market 服务）

专家分发代码位于 `market/src/market/`，超出前述 `src/swe` 的运行内核范围；当前仓库已有前后端入口，不能将“主运行服务只提供本地专家 CRUD”理解为整个产品没有分发能力。

- 管理员从 Agent Profile 发布专家到社区，保存版本和依赖包；支持历史版本恢复及下架。
- 用户可主动接收到指定 Agent Profile。管理员可按 `all/bbk_id/user_id` 分发，当前实现将副本安装到目标用户的 `default` Profile。
- 专家 TOML 和私有 Skill/MCP 依赖一起复制，写入 community item/version/fingerprint 身份。首次安装启用；分发更新覆盖已有接收副本，但保留其启用/禁用状态。同名本地专家可导致冲突。
- 支持查询实际持有者、按 community item 撤回；撤回会查找用户各 Profile 的接收副本并释放相关会话依赖视图。
- Console 专家社区已有分发和撤回入口，分发使用 `DistributeTargetModal(type="expert")`。

关键接口为 `POST /market/experts/{item_id}/distribute`、`POST .../install`、`GET .../distributions`、`POST .../recall`；实现入口是 `market/src/market/app/routers/experts_market.py` 与 `market/marketplace/service.py::distribute_expert`。

**已修复的阻断性字段不一致（2026-10-26）：** `ExpertDistributionRequest` 只有 `target_type/target_values`，此前路由日志读取不存在的 `req.target_tenant_ids/req.overwrite`（路由约 243 行），导致有效管理员请求在进入 service 前触发 AttributeError。经用户确认后，已将路由日志改为真实请求字段，保留既有 HTTP 契约，并通过三类目标的接口回归。

已通过现有用例 `venv/bin/python -m pytest tests/unit/market/test_experts_market.py::test_distribution_and_recall_require_manager -q --tb=short` 复现：路由第 243 行抛出 `AttributeError: 'ExpertDistributionRequest' object has no attribute 'target_tenant_ids'`，请求尚未进入分发 service。

补充测试 `tests/unit/market/test_experts_market.py tests/unit/market/test_expert_service.py -q --tb=short` 为 33 通过、4 失败：1 项是上述字段错误，另 3 项在撤回时因 Agent reload 依赖连续返回 502 而得到 pending retry，不能据此判定撤回端到端已通过。

上述为修复前基线。修复后专家分发、依赖交付、会话依赖冻结与专家配置的相关测试共 58 项通过，改动文件 pre-commit 全部通过。新增用例验证专家 Skill/MCP 私有快照交付、普通资源隔离、源资源未发布变更不泄入分发、重新发布更新及失败保护。文件交付测试模拟远端 reload，并不代表真实远端 reload 连通性验证；旧全套 SubAgent 的内置专家测试脱节问题仍是独立事项。详见 [实施设计](../docs/superpowers/specs/2026-10-26-expert-distribution-dependencies-design.md)。
