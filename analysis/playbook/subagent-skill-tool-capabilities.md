# SubAgent / 专家 Skill 与 Tool 能力排查

2026-11-09 基于当前代码与本地确定性探针核实。本文区分装配事实与真实模型行为；未捕获具体问题会话，不能据此认定某次任务失败的唯一原因。

## 共用内核不等于能力等价

主 Agent、普通 SubAgent、专家 SubAgent 共用 `SWEAgent` 和 `AgentRuntimeBuilder`。Background SubAgent 在 `app/subagents/runtime.py::run` 中新建实例，而不是复用父 Agent 对象。

| 维度 | 普通主 Agent | Background SubAgent（含专家） |
| --- | --- | --- |
| Skill | 当前 workspace / channel 生效快照 | 仅启动时显式复制的依赖 |
| MCP | 主请求装配的连接 | 仅启动快照内且 worker 连接成功的服务 |
| Source 自定义工具 | runner 传入 `source_tool_versions` | runtime 未传入，使用默认空元组 |
| Prompt | 工作区提示文件、环境、多模态和模式要求 | 定义 instruction、安全要求、background、workspace、工具名等独立 override |
| 上下文 | 主会话上下文，可装配记忆管理器 | fresh context，关闭 memory manager / task tracker |
| 权限 | 主执行路径及其 guard | 父、定义、运行时和工作区策略收窄 |
| 再委派 | 按用户授权开放 | 禁止 |

`runtime.py::_request_context` 保留身份信息但移除父 skill detector / hook overlay，设置 `agent_role=subagent` 和 `channel=subagent`。worker 重新绑定租户上下文；不是切换到默认租户。

## Skill 发现与实际加载

- `launch_snapshot.py::_capture_declared_skill_snapshots` 没有 definition metadata 时不复制 Skill；不能假定普通定义自动继承全部父技能。
- 专家 `agent_owned.declared_skills` 来自定义 payload 的 `skills` 字段（`agent_definitions.py::_definition_from_payload`）。非社区依赖还须属于父 Agent 当前有效技能集合；不满足时记入 `skipped_skills`。社区专家使用其私有冻结依赖，不套用该集合交集的结论。
- `runtime.py::run` 仅在 `skill_snapshot_dirs` 非空时开启 workspace skills；`react_agent.py::_register_explicit_workspace_skills` 只注册这些快照目录。
- `system_prompt_override` 会提前返回并跳过主 Agent prompt 拼装，**不代表已注册 Skill 的目录提示消失**。当前安装的 AgentScope `ReActAgent.sys_prompt` 仍动态追加 `Toolkit.get_agent_skill_prompt()`，包含名称、description、快照路径和阅读 `SKILL.md` 的要求。
- Skill 注册本身不安装 Python 包、不新增 shell 权限，也不自动注册 `uses_tools` 中的工具。`SkillToolRegistry` 是工具归因映射。
- 快照型 Agent 的 `setup_skill_detector` 提前返回，避免读取可变父 workspace。不能单凭主会话 skill detector/span 缺失推断技能未加载。

## 已复现：分发成功但 Skill 未注册

社区专家发布和安装校验声明的 `SKILL.md` 是否存在。会话依赖快照在复制文件后便将 Skill 计入 `launch_diagnostics.loaded_skills`。SubAgent 随后调用 AgentScope Toolkit 注册 Skill，此时 `SKILL.md` 的 YAML front matter 必须包含非空的 `name` 和 `description`。注册失败时，`react_agent.py::_register_explicit_workspace_skills` 记录 `Failed to register explicit skill` 并继续运行，模型提示中没有该 Skill 的入口。

2026-12-01 使用临时工作区模拟专家发布、指定用户分发、会话依赖快照与真实 Toolkit 注册。两组均分发成功且 `loaded_skills` 包含 `skill_a`。仅含 Markdown 正文时，Toolkit 的技能列表为空。补齐 `name` 和 `description` 后，Toolkit 注册成功并生成对应技能提示。现场排查应核对受领版本的 `SKILL.md` 和对应 worker 日志。

## 已复现：bounded Shell 仍使用只读白名单

真实调用链：

```text
subagent_background._parent_policy_from_config
  -> PermissionPolicy.bounded
  -> build_definition_policy / compose_effective_policy
  -> ToolGuardMixin._subagent_policy_denial
  -> permissions.validate_tool_call
  -> permissions._validate_shell
```

`PermissionPolicy.bounded` 设置 tools 和 mutation，但没有改写默认 `ShellPolicy`。默认命令前缀只有 `pwd`、`ls`、`rg`、`grep`、`sed`、`git status/diff/grep/log/show`；命令串联、管道等也被限制。`validate_tool_call` 不因 `mode=bounded` 跳过 shell 校验。

使用默认 `AgentProfileConfig` 构造真实父策略，得到：

```text
mode=bounded; execute_shell_command 在工具白名单中
rg skill .               -> allowed=True
python scripts/check.py  -> allowed=False
node scripts/check.js    -> allowed=False
bash scripts/check.sh    -> allowed=False
cat SKILL.md             -> allowed=False
reason: shell command is not in the readonly allowlist
```

因此“工具可见”“Skill 已加载”“Skill 可完整执行”是三件不同的事。`read_file` 可用于读技能，但若专家 tools allow/deny 又排除了它，读取入口也可能受限。脚本型 Skill 即使加载正确，也可能被 shell 策略阻断。此处仅验证权限判断，不代表对这些命令的实际执行测试。

专家主执行也不等于普通主 Agent：`runner/expert_main.py::_expert_policy` 同样调用 `build_definition_policy` / `compose_effective_policy`；`expert_main_runtime.py::expert_main_policy_reason` 也使用 `validate_tool_call`。不能将切换为专家主执行视为解除 shell 限制的补救。

## 诊断顺序与可观测性边界

1. 核对实际 execution identity，区分普通 main、expert main、Background SubAgent。
2. 核对专家定义的 `skills` / `mcps` / `tools`，再看 run 记录中的 `launch_diagnostics.loaded_skills/skipped_skills/connected_mcps/skipped_mcps`。
3. 查看 `effective_policy` 的工具、shell 与 mutation；沿工具 guard 的拒绝 reason 判断是否被硬限制。
4. 确认模型实际收到的 Skill 快照目录，并核对有无读取 `SKILL.md`、调用脚本及其结果。依赖显式工具名的 Skill 还要检查是否使用父 Agent 的 Source 自定义工具。
5. 最后再评估 instruction、description、任务 background、预算及模型选择是否影响使用意愿。没有真实 trace 时，这些只能是待验证因素。

当前 `agents/tools/subagent_background.py::_create_get_subagent_tool` 虽声明 `include_details`，返回时仍固定使用 `_model_subagent_record`，该参数不影响响应。另一 `_compact_record` 详细投影包含 diagnostics/policy；不要误以为 `get_subagent(include_details=True)` 已提供同等诊断内容。

后续修复应先明确专家能力契约：保留 fresh context 和依赖快照，同时明确所需工具/脚本的有界执行方式；不要直接把 Python/Node 全部加入只读白名单。可观测性与 Skill 依赖预检可先独立改进，再验证真实模型的技能使用。

## 本次验证

- `test_runtime_and_delegation.py` 与 `test_react_agent_and_guard_integration.py`：83 passed。
- `test_background_worker.py`、`test_agent_owned_runtime_catalog.py`、`test_discovered_expert_dependency_views.py`、`test_expert_main_dependency_versions.py`：55 passed。
- 合计 138 项现有测试通过；通过表示符合当前契约，不能证明与普通主 Agent 能力等价。未运行真实模型端到端 Skill 任务，也未验证现场问题会话。
