# Hook 分发成功但未启用

状态：已实现，本地回归通过；真实部署待环境验收。问题分析的历史源码基线为 `perf/event-loop-optimization` / `7a70c78a3d36237dce0616dddb1394d8fda733ef`（2026-10-16）。下文“现象与根因”和首轮验证描述修复前行为，当前实现与新增验证见文末。

## 现象与根因

Hook 管理页分发选中的 Matcher Group 后，目标租户 Default Agent 能看到分组与脚本，但 Hook 开关仍关闭，匹配事件不执行这些 Handler。

分发链路：

```text
HookManagementPage.distribute
  -> POST /hook-management/distribute/default-agents
  -> prepare_distribution
  -> distribute_payload_to_target
  -> _apply_distribution_payload
  -> _merge_distribution_groups
  -> 写脚本、写 agent.json、await activate()
  -> manager.reload_agent("default", tenant_id=effective_target_tenant_id)
```

`src/swe/app/hook_management.py::_merge_distribution_groups()` 从目标 Hook 配置深拷贝，只调整 `events`，保留目标 `enabled`。`HookDistributionPayload` 只携带分组、脚本和版本，不携带启用策略。`HookConfig.enabled` 缺省为 `false`，所以原本关闭或缺少 hooks 的目标在分发后仍关闭。

`src/swe/agents/hook_runtime/resolver.py::_enabled_config_sources()` 只接纳 `enabled=true` 的配置来源。即使租户级 Hook 已启用，也不会代替关闭的 Agent 级来源执行其分组。这里管理的是目标 Default Agent 工作区 `agent.json` 的 `hooks.enabled`，不要误改租户顶层 `config.json` 的 Hook 配置。

历史基线的 `tests/unit/app/test_hook_management.py::test_distribution_merges_selected_groups_and_copies_scripts` 第 677 行明确断言目标 `enabled is False`。因此这是原有分发语义与“分发后立即启用”需求的差异，单纯刷新页面或重启无法改变落盘的关闭状态。修复已将该断言更新为开启。

## 验证证据

验证环境：macOS 15.8.1 arm64，项目虚拟环境 Python 3.12.12。在系统临时目录建立独立 source/target `agent.json`，调用真实 `HookManagementService.distribute_to_target()`，再用真实 `HookResolver` 解析 `PreToolUse`。重载回调仅记录落盘开关，不启动工作区；未执行 Handler 命令。每组均核对源文件字节不变。

| 场景 | 分发后目标 enabled | 重载回调读到的 enabled | 分发 Handler 进入计划数量 | 仅将目标 enabled 改为 true 后 |
|---|---|---|---|---|
| 源开启、目标关闭 | false | false | 0 | 1 |
| 源开启、目标无 hooks | false | false | 0 | 1 |
| 源开启、目标开启 | true | true | 1 | 1 |
| 源关闭、目标关闭 | false | false | 0 | 1 |

这证明无需依赖旧缓存或错误租户路径即可复现；现有路由也已提供重载回调。测试不能证明真实部署的其他租户作用域、重载和多 Pod 同步问题均不存在。

已执行的定位命令：

```bash
venv/bin/python -m pytest tests/unit/app/test_hook_management.py -k distribution -q
```

结果：`3 passed, 18 deselected`。这些测试验证现有行为，并不表示自动启用需求已满足。

子系统与直接消费者检查：

```bash
venv/bin/python -m pytest tests/unit/app/test_hook_management.py tests/unit/routers/test_hook_management.py tests/unit/agents/hook_runtime/test_models_resolver.py -q
```

结果：`53 passed in 1.17s`（修复前基线）。当时尚未实施候选修复，也未在真实部署中验收。

GitNexus 主仓库索引 SHA 与源码基线一致，但对 `_merge_distribution_groups` 的 context/impact 查询未找到符号，风险返回 `UNKNOWN`，不能声称图分析已证明影响范围。以上链路通过源码核实；修复前做影响分析时需先修复图定位。

## 推荐方案

采用“分发并启用目标 Default Agent Hook”的明确语义：

1. 在 `_merge_distribution_groups()` 的合并结果中设置 `enabled=true`；不要复制源开关，源端临时停用不应导致目标停用。
2. 保持现有脚本校验、备份、配置写入、目标重载和异常回滚流程；开启开关必须和分组落盘属于同一事务。重载抛异常时恢复目标原开关、原分组和脚本，再按现有策略重载恢复配置。
3. 分发弹窗说明：“分发后将开启目标 Default Agent 的 Hook 总开关，目标已有分组也会按规则参与执行。”按钮可改为“分发并启用”，避免操作含义不明确。当前模型没有分组级 enabled；仅启用新分发分组需要另外设计，不能靠一次总开关赋值实现。
4. 可在逐租户结果及审计中增加目标最终 `hooks_enabled`，让结果可核查。它表示配置已开启，不代表某个事件已发生或 Handler 已实际执行。

最小后端改动可表达为：

```python
merged_hooks = copy.deepcopy(target_hooks)
merged_hooks["enabled"] = True
```

不需要修改全局 `HookConfig` 缺省值，也不需要在前端逐租户再发一次保存请求。后者会割裂分发事务与启用事务。

影响范围是该分发接口更新的目标 Default Agent；未选择分组仍保留，但原本被总开关压住的旧分组也将恢复执行。这是主要行为变化，必须作为验收项。

## 实施验收

- 将现有“分发后仍关闭”断言改为“开启”，先确认旧实现失败；覆盖目标关闭、缺省、已开启和源关闭情况。
- 从路由进入，使用真实管理服务，只替换租户发现、bootstrap 和工作区重载等外部边界；断言正确来源下目标 `agent.json` 开启，真实 resolver 能选中分发的 Handler。
- 覆盖保留分组也恢复匹配、同 ID 替换、新分组追加、源文件不变、其他配置不变及重复分发幂等。
- 重载异常时验证原开关、分组和脚本恢复；未运行 Agent 的 `reload_agent=False` 表示下次请求加载，应与重载失败区分。
- 真实 Linux / Kubernetes 两 Pod 与共享存储验收另行执行；本地回调和 resolver 探针不代表跨 Pod 运行态即时同步。

历史临时处理：进入受影响租户的 Hook 管理页，开启总开关并保存，随后发起新的请求验证匹配事件及 `HOOK_TELEMETRY`。分发逻辑修复后不再需要人工补启用。

## 2026-10-16 实施记录

用户已确认按上述推荐方案处理并提交代码。实施步骤与验收：

- [x] 先更新旧断言，并从真实 HTTP 分发入口新增参数化回归；旧实现产生 5 项预期失败，均为目标总开关仍关闭。前端新增操作说明断言在旧界面失败。
- [x] `_merge_distribution_groups()` 设置 `enabled=true`，复用既有配置、脚本备份及重载回滚事务，不改变 API 请求字段和 Hook 默认值。
- [x] 弹窗增加已有分组也参与执行的说明，确认按钮改为“分发并启用”。
- [x] 路由用例覆盖目标关闭、缺省、已启用、源关闭，以及重载抛异常。成功后真实 resolver 选中分发和保留 Handler；重复分发文件内容不变；失败后原开关、原始配置字节及旧脚本恢复。回调返回 false 的闲置 Agent 也可在下次请求加载。

后端验证命令沿用上面的三文件子系统检查，结果为 `58 passed`。前端 `pnpm test:run src/pages/Control/HookManagement/index.test.tsx` 为 `25 passed`，jsdom 输出不支持伪元素 getComputedStyle 的提示，未导致失败。两项修改的前端文件 ESLint / Prettier 检查通过；五项代码文件的 pre-commit 检查（包含 TypeScript、mypy、Black、flake8、pylint）通过。

提交前 `gitnexus_detect_changes(scope="staged")` 返回五个变更文件、零个已识别变更符号。结合前述符号缺失，不能将其 low 评级解读为完整调用图验证；提交范围通过 staged diff 人工复核。分析文档按仓库 `/analysis/` 忽略规则保留本地，代码提交仅包含本次五项代码和测试文件，其他已有文档改动保持未提交。

本次不扩充分发响应和审计字段；这是推荐方案中的可选项，不影响事务内自动启用。多 Pod 运行态即时同步未在本机验证。

代码提交：`d244dcd34 fix(hooks): enable target hooks during distribution`。提交后尝试 `npx gitnexus analyze --index-only`，因 LadybugDB 3321 MiB buffer pool 耗尽而失败；本机为 16 KiB 页。未自动调大内存预算，索引刷新仍待处理。该失败发生于代码提交及检查全部通过后。

GitNexus 符号查询仍无法定位该方法；文件级 upstream 查询返回 HIGH（1 个直接依赖，124 个影响节点，181 个关联流程）。已在修改前提示风险，通过源码及真实服务回归核对实际修改范围。此文件级结果不能替代精确的符号调用图结论。
