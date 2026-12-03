> 会话 bundle 相关旧排查记录仅供历史参考；现行迁移步骤见 [会话元数据迁移](conversation-metadata-migration.md)。

# 常见报错

## SQL 会话已 completed 但 answer_turn 只有问题

- 先比较同一 scope/Session 的完整恢复根、current history 与 answer_turn；如果前两者
  都含回答，且 Turn 为 completed，应检查 `conversation_storage/history.py` 的
  `_turn_snapshot()`，不要重新执行模型或修改已提交的终态。
- admission anchor 和 recovery memory 可能各有同一 question 的 occurrence。
  已关联持久 Turn 的问题应在原 Session/Chat 可见性约束下按 Turn 取消息；
  若仍按下一条 user occurrence 截断，会把重复问题当作下一轮并漏掉回答。
  legacy／未关联问题继续使用原区间，不能移除 scope、归档可见性或读取后重验。
- 回归入口：`tests/integrated/conversation_storage/test_execution_mysql.py` 的
  `test_answer_turn_includes_response_after_admission_projects_question`，覆盖无后续
  Turn、同 Chat 后续 Turn 和另一 Chat 后续 Turn；使用完整 `Msg.to_dict()` 夹具。

## 新会话切换多智能体模式后出现 409

- 检查 `PUT /chats/{chat_id}/multi-agent-mode` 的 `expected_revision` 和 409 响应中的 `expert_binding.revision`。专家绑定与模式切换共享版本号，成功切换会递增版本；旧版本请求会返回 `expert_binding_changed`。
- 新会话临时 ID 解析为真实 chat ID 时，前端必须将成功响应应用到同一会话的新身份。若首次 PUT 成功但开关未更新、再次点击使用旧版本，检查 `console/src/pages/Chat/index.tsx` 的 `changeMultiAgentMode` 和会话身份映射。
- 从其他页面进入空白聊天时，`window.currentSessionId` 可能仍是旧会话。模式设置和反馈查询不应使用该全局值作为当前会话；空白草稿应创建并切换到新 chat。
- 空白聊天开启计划模式会预先创建 chat；首条消息创建临时会话时须绑定该 chat 的 ID 和逻辑 session ID，避免计划状态留在另一个会话。计划模式保存期间应保留待发送内容，等待保存完成后再发送。
- 回归入口：`console/src/pages/Chat/index.test.tsx` 的新会话模式切换测试，以及 `tests/unit/app/test_multi_agent_mode.py`。

## Tracing 错误字段过长与会话静默

- 旧版本的 `Tracing write failed; retaining batch` 配合 MySQL 1406 时，失败批次会反复重试；队列达到容量后，新的 span 提交可能等待，进而阻塞模型调用。当前版本批量 INSERT 失败后隔离为单项，UPDATE 逐项确认；每项最多单独尝试三次（不包含无法归因的批量诊断尝试），耗尽后只丢弃该 span 并释放队列容量，但对应 trace 的 flush 仍报告未确认，不能标记完成。应按 Pod 和时间核实，不应仅凭 watchdog 日志断定原因。
- 失败状态按 trace 生命周期隔离，不保留全局历史黑名单或“超限后所有 flush 失败”标志。队列项及已开始的 flush 持有原状态引用；旧失败不影响新 trace。失败生命周期从注册表移除后，单 trace flush 仍因状态缺失报错；新的全局 flush 只检查当前目标，不追溯已回收的历史失败。MySQL 恢复后新 trace 无需重启即可正常完成。
- 生命周期注册表数量上限复用 `max_queue_spans`；容量不足时先淘汰待重试快照，仍不足则快速拒绝新 tracing 接收，释放名额后自动恢复。活动业务请求不被无限阻塞。`end_trace()` 无论成功、异常还是取消都清理活动 trace 和当前上下文；可恢复失败保留有界快照，不将数据不完整的 trace 更新为完成。附加请求的外部生命周期注册须等到所有上下文释放、所有已接收 entry 处理完才回收；待写期间重新 attach 共享原状态，失败不会被新注册覆盖。
- 父任务 attach 后创建子任务时，ContextVar 会共享同一个 TraceContext。子任务清理或替换继承上下文只能改变自身绑定，不能释放父任务的生产者引用；显式 attach 取得的引用按任务归属释放。排查 `Trace write state is unavailable or unconfirmed` 时同时检查任务上下文切换，回归入口为 `test_child_context_switch_preserves_parent_attachment`。
- `Cannot attach to an unconfirmed trace lifecycle` 表示本地 owner 或待重试快照仍存在，但 writer 确认状态已失败/缺失；不能通过重新 attach 为该 owner 建立健康状态，否则会掩盖已丢失的 span。正常 attachment 只共享该 owner 已有的健康状态。
- flush 超时或最终 UPDATE 失败/取消时，完整聚合保留到有数量和字节预算的待完成快照，供显式 `end_trace()` 重试；永久 span 丢失则无需保留快照。快照淘汰或超预算时必须同时标记 trace 不可确认，不能回退 MySQL 初始行完成。数据库仅有 running 行且本地聚合已不存在时也拒绝完成；数据库已是终态时重复结束不覆盖数据。完整方案与恢复边界见 [Tracing 生命周期设计](../../docs/superpowers/specs/2026-11-12-tracing-finalization-lifecycle.md)。
- trace 的新增和更新，以及 span 的单条新增、批量新增和更新，在落库前将 error 限制为 4096 UTF-8 字节，包含截断标记。该限制不解决其他永久性写入错误或已运行进程中的旧队列积压。
- 排查入口：`src/swe/tracing/store.py`、`src/swe/tracing/writer.py`；回归入口：`tests/unit/tracing/test_store.py`。

## 选择专家后提示无法启动

- **现象**：提示 `The selected expert could not be started`，但这条兜底提示本身不能区分启动拒绝与结果解析失败。
- **排查**：检查 `start_subagent` 的工具结果及 `src/swe/agents/tool_guard_mixin.py` 的 `_selected_expert_tool_response`。AgentScope 将工具输出保存为文本块列表；其中 JSON 里的 `accepted`、`run_id` 和失败原因才能反映启动结果。等待和查询工具也使用相同格式。
- **等待语义**：selected expert 只等待本次启动返回的 run ID；旧 run 的终态不会结束本次等待。只有读取到当前 run 的可信终态才汇总结果；身份或状态无法确认时不会改由 Main Agent 执行。等待触发 Hook 审批时，审批记录绑定原 run 和 session/chat，批准后恢复等待，不重新启动。
- **状态无法确认**：检查当前 tenant/agent 的 `subagent_runs/<run_id>.json`、session/chat 归属、专家 worker 进程与对应 `swe.log`。若超时或停止后仍无法取得终态，先按 run ID 核实 worker 状态；不要把“未确认”当成已取消或已完成。
- **大结果被误判或中断流**：`wait_selected_expert` 的完整控制响应须在输出预算压缩前单独缓存，并按 tool call ID 解析终态；展示和 memory 仍遵循输出预算，原文通过 artifact 恢复。不要跳过压缩：超过 1 MiB 的单个 SSE 事件会触发 `Stream frame exceeds replay capacity`，使后续回答无法提交。回归入口为 `tests/unit/agents/test_tool_output_budget_mixin.py`，覆盖 1,000 与 50,000 字节预算、完整终态解析及大结果后的 Console/replay 回答事件。
- **迭代耗尽后汇总遗漏证据或超限**：`ReActAgent._summarizing()` 不提供工具，不能依赖 `read_file` 提示，也不能直接注入无界原文。校验 run ID 和终态后，复用主会话的 `get_swe_token_counter()`，按 UTF-8 字节数除以配置的 `token_count_estimate_divisor` 并四舍五入估算 token，结构化内容使用 `ensure_ascii=False`；按 `max_input_length` 扣除当前上下文及预留空间，超预算证据分块滚动归纳，再注入有界摘要。归纳调用不进入展示或 memory，预算不足时明确报告未完整汇总。`memory.add()` 须在清理 `finally` 内，覆盖 archive 写入异常和取消。回归入口为 `test_tool_free_summary_receives_complete_selected_expert_evidence` 与 `tests/unit/agents/utils/test_selected_expert_summary.py`。
- **回归入口**：`tests/unit/subagents/test_react_agent_and_guard_integration.py` 的 `test_selected_expert_reads_actual_tool_result_blocks`。

本文档只收录仓库中已经出现过、且有明确入口可追的高频报错。

## 移除财富规划时提示 plan not found

- 规划已被删除但看板仍保留旧数据时，删除请求可能返回 HTTP 404 与 `detail: "plan not found"`，或业务响应 `code: 404, message: "plan not found"`。
- 前端 `console/src/pages/WealthWorkbench/api.ts` 的 `removePlan()` 仅按错误文案精确匹配 `plan not found`，不限制 HTTP 状态码或业务码，并翻译为「该规划已被删除，请刷新页面后重试」，看板显示「移除失败：该规划已被删除，请刷新页面后重试」。其他错误保留原文，不自动刷新或移除本地规划。
- 回归入口：`console/src/pages/WealthWorkbench/api.http-errors.test.ts`；后端接口无需调整。

## SSE 客户端断连后订阅未释放

- 症状：协商式 SSE 响应返回后，`TaskTracker._runs[chat_id].queues`
  仍保留已断连客户端的订阅，且 `subscriber.detached` 为 `False`。
- 触发条件：ASGI 2.0 客户端在 body send 阻塞时断连，同时 tracker 锁被占用。
  Starlette 的 AnyIO 取消作用域会中断 close callback 获取锁，继而跳过迭代器关闭。
- 处理：`ReplayStreamingResponse.stream_response()` 的 callback 和
  `body_iterator.aclose()` 都应位于 `anyio.CancelScope(shield=True)` 内；
  用 `try/finally` 保证 callback 抛错时仍执行迭代器关闭。
- 回归入口：`tests/unit/routers/test_console_stream_replay.py` 的断连测试必须
  同时覆盖阻塞 body send 和锁竞争，并断言释放订阅后 producer 继续运行；
  `tests/unit/routers/test_sse_response.py` 覆盖 callback 抛错时关闭 source。

## 聊天在 360 Chromium 108 中能滚动但不显示滚动条

- **原因**：聊天 Layout 与 Runtime Chat 样式对 `::-webkit-scrollbar` 设置了 `display: none`。`Chat/index.module.less` 原先只给外层 `.chatMessagesArea` 设置滚动条，实际滚动的是内部 `.swe-bubble-list-scroll`。Chromium 108 不支持 `scrollbar-width`、`scrollbar-color`（Chrome 121 起支持），因此不能依赖现代浏览器的标准属性覆盖效果。兼容说明见 [Chrome 官方文档](https://developer.chrome.com/docs/css-ui/scrollbar-styling)。
- **处理**：页面内使用 `.chatMessagesArea .swe-chat-anywhere-message-list .swe-bubble-list-scroll`，以高于 Runtime 隐藏规则的选择器优先级显式设置 `display: block`，并复用已有宽度、滑块颜色和悬停样式。不要只设置 `width`，也不要依赖动态样式注入顺序。
- **侧栏同类问题**：“历史记录／我的任务”展开时共用 `.chat-sidebar-content-record-list`，收起后的弹出列表实际滚动容器为 `.expandable-panel-content`。WebKit 伪元素样式不会从外层继承；这两个实际容器必须同时具有 4px WebKit 样式与标准 `thin` 样式，不能只给 `.chat-sidebar-content`、`.expandable-panel` 设置。
- **财富工作台复用**：聊天页面和工作台通过 `console/src/styles/scrollbar.less` 的 `.thin-scrollbar()` 复用浅灰圆角滚动条。工作台在 `.root` 及其后代应用，覆盖页面、表格、筛选列表和原生 dialog 内部的实际滚动容器；横向与纵向 WebKit 滚动条均为 4px。iframe 内部文档与挂载到工作台子树之外的第三方弹层需各自处理。
- **验证**：在实际溢出的消息容器上检查 `getComputedStyle(element, '::-webkit-scrollbar').display` 和宽度，覆盖样式延迟注入、长消息滚动与键盘翻页。当前 Chrome 的标准属性禁用实验只能验证 WebKit 回退分支，不能替代真实 360 / Chromium 108 验收。

## 聊天回答中的 KaTeX 内容撑出消息列表

- **现象**：回答段落的高亮区域宽度正常，但其中一行越出段落右边界，消息区底部出现横向滚动条。若该段落含有 `span.inline-katex`，检查其中的 `.katex-display > .katex` 是否为 `white-space: nowrap`。
- **原因**：共享 Markdown 组件启用了 XMarkdown 的 `Latex()` 插件。插件可把成对的公式定界符之间的说明文字当成公式，且行内 token 也使用 `displayMode: true`。段落的 `overflow-wrap: anywhere` 无法使这一公式子节点换行。超出段落的内容进入 `.swe-bubble-list-scroll` 的滚动范围，该容器使用 `overflow: auto`。
- **排查入口**：`console/src/components/agentscope-chat/Markdown/Markdown.tsx` 和 `Markdown/styles.ts` 控制解析与段落样式，`Bubble/style/list.ts` 定义列表滚动。对照历史消息原始 Markdown 与公式 DOM 确认具体定界符，同时比较问题段落及消息列表的 `scrollWidth` 与 `clientWidth`。
- **处理**：给 Markdown 内部的 `.katex-display` 设置 `max-width: 100%` 和 `overflow-x: auto`。独立 `$$` 公式直接生成 `.katex-display`，行内公式的该节点位于 `.inline-katex` 内。两种结构共用宽度限制和内部滚动，Markdown 解析和公式定界符规则保持原样。
- **验证**：在 Chrome 158 用真实消息列表、响应卡片和 Markdown 组件渲染模拟历史消息。独立多行公式的桌面列表从 850/5248 px（可见/滚动）恢复为 850/850 px，超宽独立公式和行内公式均可在内部滚到右端。短行内公式尺寸及普通文本、粗体、行内代码和链接输出一致。覆盖普通和模拟 `hideMenu=true` 布局。现场原始消息与 Chromium 108 未验证。

## 财富规划看板在旧内核浏览器点击刷新不发请求

- 排查入口：`Board/index.tsx` → `useBoardRefresh.ts` → `requestTimeout.ts` 的 `withBoardRequestTimeout()` → `store.ts` 的 `refreshPlans()`。
- 已验证的兼容性缺陷：`requestTimeout.ts` 在调用请求回调前执行 `signal?.throwIfAborted()`；可选链只判断 signal 是否存在，不检查方法是否存在。缺少该方法时抛出 `TypeError: signal?.throwIfAborted is not a function`，请求回调调用次数为 0。该方法从 Chromium 100 开始支持，`vite.config.ts` 的 `target: "chrome80"` 不会为原生 Web API 补 polyfill。
- 页面没有明显提示的原因：`useBoardRefresh()` 捕获异常并返回失败状态，但 Board 未使用其 `failed` 状态；刷新失败也不会触发后续统计强制更新。
- 现场确认：在问题浏览器控制台执行 `typeof AbortSignal.prototype.throwIfAborted`，若为 `"undefined"` 则符合此缺陷；仍需核实现场版本与部署代码，不能仅凭 360 品牌认定内核版本。
- 修复：`abortSignal.ts` 的 `throwIfRequestAborted()` 使用 `signal.aborted` 检查并抛出 `signal.reason ?? new DOMException("请求已取消", "AbortError")`，统一替换 `requestTimeout.ts`、`api.ts` 的 `requestPlan()` 请求前后及 `store.ts` 请求完成后的四处原生方法调用。回归覆盖方法缺失时正常刷新、已取消不发请求、缺少 reason 时的 AbortError 兜底及取消后的晚响应不覆盖规划。

## 财富规划看板“全部”混入不适用岗位的关注来源

- 可见范围：行长（含 RB0108 理财主管）查看本行“分行关注”和自己创建的“行长关注”；中台只查看本行“分行关注”。客户经理仍按本行创建/分发关系查看规划。
- 后端：Java 规划服务负责列表和详情的来源校验。仅隐藏前端分类无法阻止“全部”混入其他来源，也无法限制直接访问详情。
- 前端：`permissions.ts` 的 `BOARD_SOURCES_BY_ROLE` 控制看板分类、概览数量、日历、列表和图例。前后端来源规则需同步；这是按规划来源过滤，不是按场景名称删除或合并不同规划。
- 排查入口：Java 规划列表/详情接口及 `console/src/pages/WealthWorkbench/Board/`。验证同分行、跨分行、创建人/目标用户，以及管理岗位别名。

## 财富工作台在旧内核浏览器报 hidePopover is not a function

- 原因：Toast 直接调用原生 Popover API；不支持该 API 的浏览器在组件初始化隐藏提示时就会报错，显示提示时也可能报 `showPopover is not a function`。
- 处理：同时检测 `showPopover`、`hidePopover` 是否为函数，仅在完整支持时设置 `popover="manual"` 并调用原生方法；否则由 `hidden` 属性及现有 `.toast.visible` 样式控制提示。保留弹窗内 Portal，确保提示位于原生弹窗遮罩之上，关闭弹窗时保留自动消失计时。
- 排查入口：`console/src/pages/WealthWorkbench/components/Toast.tsx`、`DialogHost.test.tsx`。回归覆盖两个方法均缺失、任一方法缺失、页面初始化、弹窗提示、重复提示及关闭弹窗后的计时。

## 财富工作台确认发布后提示被弹窗遮住

- 原因：`DialogHost` 使用原生 `dialog.showModal()` 进入浏览器顶层；普通页面 Toast 会被弹窗遮罩覆盖，提高页面 `z-index` 无法解决。发布失败时弹窗保留，因此失败信息容易被遮住。
- 处理：`DialogHost` 承载单个 `Toast` 实例，弹窗打开时通过 React Portal 保持提示位于弹窗 DOM 内，再使用原生 `popover="manual"`、`showPopover()` 将悬浮提示提升到弹窗上方的浏览器顶层；关闭弹窗后恢复页面挂载，保留同一次提示的自动消失计时。弹窗使用 layout effect 打开，保证提示随后进入顶层。
- 排查入口：`console/src/pages/WealthWorkbench/components/DialogHost.tsx`、`Toast.tsx` 及 `index.module.less` 的 `.toast`。浏览器验证需覆盖接口返回 409 后悬浮反馈、成功关闭弹窗后的页面反馈、`:popover-open` 状态和较小嵌入视口。

## 财富工作台发布提示“以下经营场景已被选用”

- 触发条件：所选场景 ID（外部 `skillId`，落库为 `scene_id`）与本分行已有规划重复，且已有规划符合当前发布人的角色占用规则、分发接收人员有交集。中台检查“分行关注”；行长检查“分行关注”和“行长关注”；客户经理检查这两类及本人创建的规划，不受其他客户经理个人规划限制。
- 日期与状态规则：同一场景仅在任务起止日期区间重叠时占用，起止日期包含当天。例如 9 月 1 日至 9 月 30 日与 10 月 1 日至 10 月 31 日可分别建规划；9 月 30 日开始的新区间仍与九月规划重叠。缺失的日期边界按无界处理。发布失败不占用，发布中和已发布会占用；分发目标按 `swe_wealth_plan_targets.sap_id` 的交集判断，排程和经营方向不参与判断。中台仅给 A、B 支行人员发布时，不阻挡 C 支行向其他人员发布同场景规划。
- 编辑规则：排除正在编辑的规划自身；检查新增场景及日期发生变化的原场景，日期未变的原场景不重新检查冲突。
- 排查入口：前端 `console/src/pages/WealthWorkbench/utils.ts` 的 `filterSceneConflictPlans()`、`findSceneConflicts()`，以及 Java 规划写入接口的冲突校验。
- 排查方式：按提示中的规划名核对 `swe_wealth_plans` 的 `bbk_id`、`source_label`、`sap_id`、`status`，关联 `swe_wealth_plan_scenes.scene_id`。前端使用已加载的可见规划预判并禁用确认按钮；后端检查本行符合角色规则的完整数据；遇到冲突时，查看 Java 响应的业务码 409。前端无提示而后端拒绝时，应检查可见范围与列表是否已刷新。
- 处理方式：不同月份可使用相同场景分别建规划，但各场景的任务日期区间不能重叠；需要调整已有任务时从规划看板编辑。排查时同时核对场景子表的 `start_date`、`end_date`，不要仅看规划名称或创建月份。

## Cron callback 报 Job not found

- 症状：外部调度调用 `/api/internal/cron/callback`，收到 HTTP 500 和
  `"detail":"'Job not found: <job_id>'"`。
- 原因：`CronManager.run_job()` 从当前租户工作区读取不到任务时抛出
  `KeyError`，原回调入口将它作为通用异常返回 500。任务可能已经被删除，
  也可能是回调携带的租户、来源或 Agent 与任务归属不一致。
- 处理：回调只对当前 `job_id` 的这类异常返回 HTTP 200，响应为
  `{"status":"ok","skipped":"job_not_found","job_id":"<job_id>"}`。
  这表示本次未执行；包括查询后、执行前任务被删除的情况。其他执行错误仍然
  返回 500，缺少必填参数仍然返回 400。
- Scheduler 识别该标记为明确未接受执行，沿用既有失败/重试处理；不会将其
  标记为已接受或结果未知。发布时应同步更新 SWE 与 Scheduler。
- 排查入口：[回调路由](../../src/swe/app/routers/internal.py)、
  [CronManager](../../src/swe/app/crons/manager.py)、
  [Scheduler 回调客户端](../../scheduler/src/scheduler/app/services/cron/scheduling_service.py)。
  对照日志中的 `tenant/source/agent/job` 检查任务归属和外部平台残留的调度记录。

## 定时任务显示成功但聊天窗口没有模型结果

### 症状

- 定时任务 Monitor 或任务列表显示 `success`，但关联聊天只有用户输入
- 任务可能只收到 `response/completed`，没有可展示的 assistant 消息
- 完成事件后任务被取消，或 session 提交发生超时/失败

### 第一落点

- [src/swe/app/crons/executor.py](../../src/swe/app/crons/executor.py)
- [src/swe/app/runner/query_attempt.py](../../src/swe/app/runner/query_attempt.py)
- [src/swe/app/crons/manager.py](../../src/swe/app/crons/manager.py)

### 排查顺序

1. 按 `job_id` 或 `trace_id` 查找唯一的 `cron final decision` 日志。普通
   `success` 必须同时满足：`response_terminal_status=completed`、
   `assistant_message_count>0`、`session_state_committed=true`。
2. 检查 `final_error_code`：`empty_model_output` 表示 Runtime 完成但没有
   assistant 内容；`session_state_commit_failed` 表示内容未可靠落盘；
   `execution_key_conflict` 表示同一个执行 key 携带了不同输入。
3. 比较日志中的 `task_session_id`、`request_session_id`、
   `chat_session_id` 和 `creator_user_id`。任何不一致都应同时检查
   `cron_session_route_mismatch_total`，任务会创建新 chat 而不会复用错误路由。
4. 以日志中的 `task_session_id` 与 `creator_user_id` 定位 session JSON，确认
   本次 assistant 消息和 `task_runs` 记录存在。示例命令：

   ```bash
   jq '.agent.memory.content, .task_runs' \
     "$SWE_WORKING_DIR/sessions/<user_id>/<session_id>.json"
   ```

   实际路径由 `SafeJSONSession._get_save_path()` 决定；生产环境应先在容器内
   执行该函数或查看同一请求的 session 保存日志，不能假定文件名编码规则。

5. 查看以下计数器：
   `cron_empty_model_output_total`、`cron_success_without_assistant_total`、
   `cron_session_commit_failure_total`、`cron_cancel_after_completed_total`、
   `cron_session_route_mismatch_total`、`cron_execution_key_conflict_total`。
   `cron_success_without_assistant_total` 必须保持为零。

### 历史数据与上线

- 切换前备份任务定义、执行记录和受影响 session JSON；不得修改或伪造历史
  assistant 内容。
- 扫描历史 `success` 记录时，若关联 session 没有 assistant 消息，应标记为
  `historical_incomplete`，不要继续视为普通成功。
- 部署后立即覆盖成功、空输出、最终失败、取消、路由不一致和重复 execution
  key 六类端到端场景，确认任务状态、Monitor 和聊天历史一致。

## 后端启动报 ModuleNotFoundError: No module named 'trace_sdk'

### 症状

- 开发环境启动 `swe app` 或导入 `swe.app._app` 时，在 AgentTraceSDK
  导入阶段报 `ModuleNotFoundError: No module named 'trace_sdk'`
- 环境无法安装私有分发包 `LR34.05-AgentTraceSDK`

### 第一落点

- [src/swe/tracing/agent_trace_sdk.py](../../src/swe/tracing/agent_trace_sdk.py)
- 私有依赖仍由 [pyproject.toml](../../pyproject.toml) 声明，生产环境默认
  保持缺包即失败

### 开发环境处理

- 仅在本地无法安装私有包时，显式启动：
  `SWE_ALLOW_MISSING_TRACE_SDK=true swe app`
- 该开关只把 AgentTraceSDK 替换为 no-op 实现，不会关闭 Swe 自身的
  tracing manager
- 不要将该变量加入部署环境。变量未设置或不是 `true` 时，会重新抛出
  原始导入错误，防止生产环境静默失去 Agent Trace

## MCP 报 mcp_transport_error

### 症状

- Agent 工具调用返回 `mcp_transport_error`
- 高并发时间段更容易出现连接中断、服务端关闭连接或连接建立超时

### 第一落点

- [src/swe/app/mcp/lazy_client.py](../../src/swe/app/mcp/lazy_client.py)
- [src/swe/app/runner/runner.py](../../src/swe/app/runner/runner.py)
- [src/swe/app/mcp/stateful_client.py](../../src/swe/app/mcp/stateful_client.py)

### 排查与处理

- 区分 schema discovery 和真实工具调用：schema cache 只缓存工具定义，不能作为活跃 session 的证据
- 核对同一时间段的 MCP 服务端连接上限、反向代理超时、连接池耗尽和实例重启
- 核对调用期的 `session_id`、`chat_id`、`trace_id` 与认证 header 是否符合上游要求
- 首期按需连接会减少未被调用 MCP 的握手和空闲连接；它不替代 endpoint 限流或后续 session pool

## submit_proposed_plan 报 items must not be empty

### 症状

- 模型调用 `submit_proposed_plan` 时工具执行失败
- 常见报错为：
  - `1 validation error for ProposedPlanCreate`
  - `steps Value error, items must not be empty`
- 入参中的 `steps`、`risks` 或 `verification` 使用空字符串分隔段落，例如 `["阶段一", "...", "", "阶段二"]`

### 典型原因

- 模型把 Markdown/文本计划里的空行保留成列表中的 `""` 或空白字符串
- `ProposedPlanCreate` 会校验计划列表字段，历史实现曾把任意空白列表项视为硬错误
- 这类空项通常只是展示分隔符，不代表一条真实计划步骤

### 第一落点

- [src/swe/app/plans/models.py](../../src/swe/app/plans/models.py)
- 重点看 `ProposedPlanCreate._non_empty_text_list()` 是否先清理空白项，再校验剩余有效项
- 对应回归测试：
  - [tests/unit/app/plans/test_models.py](../../tests/unit/app/plans/test_models.py)

### 第一阶段处理

- 工具调用侧不要主动传入空字符串作为分隔符，阶段标题可以作为普通步骤保留
- 后端模型层可以清理空白列表项，但清理后列表为空时仍必须报 `must not be empty`
- 不要放宽 `title`、`summary` 或未知字段校验，避免前端/模型注入未声明语义

## submit_proposed_plan 报 Input should be a valid list

### 症状

- 模型调用 `submit_proposed_plan` 时工具执行失败
- 常见报错为：
  - `1 validation error for ProposedPlanCreate`
  - `steps Input should be a valid list`
- 入参中的 `steps`、`risks` 或 `verification` 是 JSON 字符串数组，例如 `"\n[\"阶段一\", \"阶段二\"]\n"`

### 典型原因

- 模型把工具参数里的数组再次序列化为 JSON 字符串
- 工具 schema 如果只声明 `array`，部分模型仍可能把数组作为文本传入
- `ProposedPlanCreate` 的领域字段仍是 `list[str]`，未做入口归一化时会在 Pydantic 列表类型校验处失败

### 第一落点

- [src/swe/agents/tools/planning.py](../../src/swe/agents/tools/planning.py)
- 重点看 `submit_proposed_plan()` 的 `steps`、`risks`、`verification` 工具签名是否接受数组或 JSON 字符串数组
- [src/swe/app/plans/models.py](../../src/swe/app/plans/models.py)
- 重点看 `ProposedPlanCreate` 是否先把 JSON 字符串数组解码，再执行空白项清理和非空校验
- 对应回归测试：
  - [tests/unit/agents/tools/test_planning.py](../../tests/unit/agents/tools/test_planning.py)
  - [tests/unit/app/plans/test_models.py](../../tests/unit/app/plans/test_models.py)

### 第一阶段处理

- 只兼容可解析为数组的 JSON 字符串，不把普通段落或 Markdown 文本自动拆成步骤
- 解码后继续复用 `ProposedPlanCreate._non_empty_text_list()` 清理空白项，清理后为空仍报错
- 不要把 `PlanReviewCard` 或持久化模型字段改成字符串，前端和存储协议仍统一使用 `list[str]`

## ask_plan_clarification 报 str object has no attribute get

### 症状

- 模型调用 `ask_plan_clarification` 的表单模式时工具执行失败
- 工具入参中的 `fields` 是 JSON 字符串，而不是原生数组
- 常见报错为：`Error: 'str' object has no attribute 'get'`
- 模型调用选择模式时把 `options` 作为 JSON 字符串传入，前端表现为每个字符都渲染成一个选项
- 模型把 `kind` 传成 `clarification`、`choice` 等宽泛描述，后端报 `PlanClarificationCard.kind` 枚举校验失败
- 模型把表单字段写成 `{"name": "机构类型", "description": "...", "options": [...]}`，没有提供 `label`，后端报 `clarification field label is required`

### 典型原因

- 模型把表单字段数组再次序列化成 JSON 字符串
- 模型把选择项数组再次序列化成 JSON 字符串
- 计划澄清工具直接遍历字符串，导致单个字符进入字段或选项归一化逻辑
- 部分模型还会使用 `key` 代替 `id`，省略可从 `options` 推断的字段类型，或只给选项提供 `label`/`description`
- 工具 schema 如果把 `kind` 暴露为任意字符串，模型容易把工具用途描述误传成卡片协议枚举
- 部分模型会把 `name` 同时当字段标识和展示标签使用，而工具入口只把 `name` 当 `id` 兜底
- 字段内部的 `options` 也可能被再次序列化为 JSON 字符串

### 第一落点

- [src/swe/agents/tools/planning.py](../../src/swe/agents/tools/planning.py)
- 重点看 `_normalize_form_fields()` 是否在字段归一化前解析 JSON 字符串并验证对象数组结构
- 重点看 `_coerce_json_array()` 是否同时兼容 `fields` 和 `options` 的 JSON 字符串数组
- 重点看 `_normalize_form_field()` 是否兼容 `key`，以及缺失 `type` 时是否按候选项推断类型
- 重点看 `_normalize_choice_option()` 是否兼容 label-only 选项并保留 `description`
- 重点看 `ask_plan_clarification()` 的 `kind` 注解是否向工具 schema 暴露受控枚举
- 对应回归测试：
  - [tests/unit/agents/tools/test_planning.py](../../tests/unit/agents/tools/test_planning.py)

### 第一阶段处理

- 先记录工具实际入参，确认 `fields` 和 `options` 是原生数组还是 JSON 字符串
- JSON 字符串只允许解析为数组，非法 JSON 或非对象字段应返回明确参数错误
- 无候选项的缺省字段归一为 `text`，有候选项的缺省字段归一为 `single_choice`
- `kind` 必须使用 `single_choice`、`multi_choice`、`text` 或 `form`，不要放宽 `PlanClarificationCard` 领域模型
- 表单字段展示名按 `label/title/name/key/id` 顺序兜底，字段标识按 `id/key/name/label/title` 顺序兜底
- 只有工具入口做宽松归一化，`PlanClarificationCard` 和 `PlanClarificationField` 继续保持严格协议
- 错误信息需要带 `fields[index]`，便于从工具调用日志直接定位失败字段

## Shell 中运行 swe 时被 Python runtime guard 拦截 `/opt/.swe`

### 症状

- Agent shell 工具里执行 `swe ...` 命令失败
- stderr 先出现导入期 warning：
  - `swe: failed to load persisted envs on init`
- 随后 CLI 启动阶段抛出：
  - `TenantPathGuardError: Python runtime guard denied pathlib.is_file path outside the allowed workspace: /opt/.swe/config.json`
- 同一栈里也可能先看到 `/opt/.swe.secret/envs.json` 被拒绝

### 典型原因

- shell 工具会向 Python 子进程注入 `sitecustomize` runtime guard，用于限制租户路径逃逸
- shell 子进程环境如果丢失后端已确定的 `SWE_WORKING_DIR` / `SWE_SECRET_DIR`，`swe` CLI 会回退到默认 `~/.swe`
- 容器内 `~` 可能解析为 `/opt`，于是 CLI 读取 `/opt/.swe/config.json` 和 `/opt/.swe.secret/envs.json`
- 这些路径不属于当前租户 workspace，也不是普通 Python runtime 路径，因此被 guard 拦截

### 第一落点

- [src/swe/agents/tools/shell.py](../../src/swe/agents/tools/shell.py)
- 重点看 `_prepare_subprocess_env()` 是否通过 `build_runtime_env(preserve_boundary_env_keys=...)` 保留后端边界变量
- [src/swe/envs/runtime.py](../../src/swe/envs/runtime.py)
- 重点看 `PROTECTED_RUNTIME_ENV_KEYS`、`_scrub_user_tool_subprocess_env()` 和 `preserve_boundary_env_keys`
- [src/swe/security/python_runtime_path_guard.py](../../src/swe/security/python_runtime_path_guard.py)
- 重点看 `prepare_python_runtime_path_guard_env()` 注入的 trusted paths / entrypoint roots

### 第一阶段处理

- shell 子进程应保留后端进程环境中的 `SWE_WORKING_DIR` 和 `SWE_SECRET_DIR`
- 仍然不能允许租户持久化 env 或 call env 覆盖这两个变量
- 回归测试应同时断言：
  - shell 子进程 env 里存在后端 `SWE_WORKING_DIR` / `SWE_SECRET_DIR`
  - 租户 `.secret/envs.json` 中同名 key 不会覆盖
  - `PYTHONPATH` 等解释器边界变量仍被过滤

## Shell 脚本结束后报 _wrap_path_function missing specs

### 症状

- `execute_shell_command` 执行的 Python 脚本本身成功完成
- 工具输出的 stderr 额外出现：
  - `Error in sitecustomize; set PYTHONVERBOSE for traceback:`
  - `TypeError: _wrap_path_function() missing 1 required positional argument: 'specs'`

### 典型原因

- Shell 工具为 Python 子进程生成并注入 `sitecustomize.py`；它在解释器启动时安装租户路径守卫
- 运行中的服务仍使用旧 guard 源码，其中 `_wrap_path_function(module, name, specs)` 的调用遗漏了第三个参数
- Python 将 `sitecustomize` 导入失败作为 stderr warning 处理并继续执行，因此错误会和脚本输出一起在工具返回时出现

### 第一落点与处理

- [src/swe/security/python_runtime_path_guard.py](../../src/swe/security/python_runtime_path_guard.py)
- [tests/unit/test_python_runtime_path_guard.py](../../tests/unit/test_python_runtime_path_guard.py)
- 现行源码必须保证每个 `_wrap_path_function()` 调用传入 `specs`，并运行 `test_runtime_guard_starts_python_without_sitecustomize_error`
- 该 guard 被生成到子进程临时目录，修复源码后必须重新安装应用并重启 `swe app`；容器部署则需要重建镜像并滚动更新实例

## MCP 注册时报 App not Subscribe This MCP Server

### 症状

- MCP 客户端连接日志正常，但 Agent 注册工具时失败
- 堆栈停在 `register_mcp_clients()` 调用 `client.list_tools()` 的阶段
- 服务端返回 `App not Subscribe This MCP Server`
- 同一份 MCP 配置在回滚应用版本后恢复正常

### 典型原因

- Runner 构建 MCP 客户端时正确合并了静态 Header、透传 Header 和 cookie
- 但实际 `connect()` 使用了另一套 transport context，导致构建阶段的鉴权 Header 没有进入真实请求
- 基础 MCP initialize 可能允许无鉴权完成，直到 `tools/list` 才执行应用订阅校验，因此容易误判为服务端订阅或配置问题

### 第一落点

- [src/swe/app/runner/runner.py](../../src/swe/app/runner/runner.py)
- 重点看 `_create_mcp_client_with_headers()` 是否把 `merged_headers` 直接传给负责 transport 生命周期的 `HttpStatefulClient`
- [src/swe/app/mcp/stateful_client.py](../../src/swe/app/mcp/stateful_client.py)
- 重点看 `HttpStatefulClient._run_lifecycle()` 实际创建 HTTP / SSE transport 时使用的 `self.headers`
- [tests/unit/app/test_runner_mcp_http_timeouts.py](../../tests/unit/app/test_runner_mcp_http_timeouts.py)
- 回归测试必须真实调用 `connect()`，不能只断言构建阶段生成了带 Header 的临时 context

### 第一阶段处理

- transport 生命周期只由一层负责，避免 Runner 和 `HttpStatefulClient` 同时创建 context
- Runner 将合并后的 Header 和超时参数直接传给 `HttpStatefulClient`
- 用 Streamable HTTP 和 SSE 两种 transport 的 `connect()` 测试确认真实请求参数包含订阅身份 Header

## Console 复制工具输入时触发 Clipboard 权限策略报错

### 症状

- 聊天回答里的工具调用卡片点击“复制输入”或“复制输出”
- 浏览器控制台出现：
  - `[Violation] Permissions policy violation: The Clipboard API has been blocked because of a permissions policy applied to the current document`
- 常见于 Console 被嵌入 iframe，且父页面未授予 `clipboard-write` 权限的场景

### 典型原因

- 前端直接调用 `navigator.clipboard.writeText()`
- 当前文档的 `Permissions-Policy` 或 iframe `allow` 未允许 Clipboard API
- 浏览器会在调用被拦截 API 时输出 violation，即使后续业务代码捕获异常也可能留下控制台报错

### 第一落点

- [console/src/utils/clipboard.ts](../../console/src/utils/clipboard.ts)
- 重点看是否通过 `document.permissionsPolicy` / `document.featurePolicy` 先判断 `clipboard-write`
- [console/src/components/agentscope-chat/Util/copy.ts](../../console/src/components/agentscope-chat/Util/copy.ts)
- 重点看聊天内复制入口是否复用通用复制工具

### 第一阶段处理

- 权限策略明确禁止 `clipboard-write` 时，不要调用 `navigator.clipboard.writeText()`
- 直接降级到 textarea + `document.execCommand("copy")`
- Clipboard API 运行时失败时，也要降级复制；所有方式失败时返回失败状态，由调用方提示“复制失败”

## 长 MCP 调用期间 console SSE 被静默断开

### 症状

- MCP 工具调用耗时 10 秒以上时，前端 console 会话中断
- `streamable_http` MCP 本身还在执行，但 `/console/chat` 长时间没有任何 SSE 输出
- 日志可见运行被取消，例如：
  - `query_handler: <session_id> cancelled!`
  - `Runner finally block executing for session <session_id>`

### 典型原因

- 外层 `/console/chat` SSE 在长时间无事件期间没有发送心跳帧
- 代理、Ingress 或客户端对 10 到 15 秒静默连接执行 idle timeout
- 即使后端任务未失败，HTTP 流也会先被外层网络链路掐断
- `streamable_http` MCP 如果走到默认 `httpx` timeout，可能在读阶段约 5 秒无新字节时先超时或触发中断链路

### 第一落点

- [src/swe/app/routers/console.py](/Users/shixiangyi/code/Swe/src/swe/app/routers/console.py)
- 重点看 `post_console_chat()` 和 `_stream_with_keepalive()`
- [src/swe/app/runner/runner.py](/Users/shixiangyi/code/Swe/src/swe/app/runner/runner.py)
- 重点看 `_create_mcp_client_with_headers()` 是否给 `streamable_http` MCP 显式配置 `httpx.Timeout`

### 第一阶段处理

- 在 `/console/chat` 的 SSE 输出层补 comment 心跳，例如 `: keep-alive\n\n`
- 心跳周期要小于最短代理 idle timeout，当前实现默认 5 秒
- 响应头显式加 `X-Accel-Buffering: no`，避免代理缓冲导致心跳帧无法及时刷出

### 边界说明

- 这一阶段只解决“外层 SSE 静默断连”
- 不包含 MCP 内部执行进度透传；如果希望前端看到“工具执行中”，需要后续把 MCP progress/event 映射进 `TaskTracker` 或 SSE 事件流

## Console SSE 只返回 keep-alive 没有 data

### 症状

- `/api/console/chat` 返回 `200 text/event-stream`
- 响应头包含 `X-Accel-Buffering: no`，且首帧能收到 `: keep-alive`
- 随后连接结束或长期没有任何 `data:` 模型事件

### 典型原因

- Console 请求经 `_resolve_raw_console_request_data()` 回读原始 JSON 后，`content_parts` 仍是 dict
- `BaseChannel._apply_no_text_debounce()` 如果只按对象属性读取 `type/text`，会把 `{"type":"text","text":"..."}` 误判为无文本消息
- 误判后消息被缓存到 `_pending_content_by_session`，`ConsoleChannel.stream_one()` 直接返回，`TaskTracker` producer 不会调用模型

### 第一落点

- [src/swe/app/routers/console.py](/Users/shixiangyi/code/Swe/src/swe/app/routers/console.py)
- 重点看 `_extract_session_and_payload()` 是否把前端 JSON content 传入 `native_payload["content_parts"]`
- [src/swe/app/channels/base.py](/Users/shixiangyi/code/Swe/src/swe/app/channels/base.py)
- 重点看 `_content_has_text()`、`_content_has_audio()` 和 `_apply_no_text_debounce()` 是否同时兼容 runtime Content 对象与 dict
- [src/swe/app/channels/console/channel.py](/Users/shixiangyi/code/Swe/src/swe/app/channels/console/channel.py)
- 重点看 `stream_one()` 是否在 debounce 后继续构造 `AgentRequest`

### 第一阶段处理

- 用 `curl --no-buffer -N` 先确认是否至少收到首个 `: keep-alive`
- 如果只有 keep-alive，没有 `data:`，检查 `content_parts` 的实际类型
- dict 文本块应被识别为完整用户输入，再交给 `AgentRequest` 做 runtime content 类型转换
- 若已能收到 `response created/in_progress/failed`，说明 SSE 和 producer 已通，后续错误应转向模型 Provider、工具或 Runner 配置

## Console 第二轮提问报 System message must be at the beginning

### 症状

- `/api/console/chat` 首轮请求正常，沿用同一个 `session_id` 第二轮提问失败
- SSE 返回 `Unknown agent error: BadRequestError: Error code: 400`
- 模型后端错误内容包含：
  - `System message must be at the beginning.`
  - `Unexpected message role.`
  - `{'code': 20015, 'message': 'Unexpected message role.'}`
- query error dump 栈一般落在 `agentscope/model/_openai_model.py` 调用 OpenAI-compatible `chat.completions.create`

### 典型原因

- 首轮结束后的 hook additionalContext 被追加进 `agent.memory`
- 如果追加消息使用 `role=system`，第二轮历史会变成 `system/user/assistant/system/user`
- 严格 OpenAI-compatible 后端只允许第一条消息是 `system`，会拒绝非首位 system
- hook 附加上下文现在会保留 `system` 角色；formatter 只允许 hook 前缀消息继续保持非首位 `system`
- accepted plan 执行上下文现在通过内部 `assistant` tool-call 与 `tool` result 成对注入，而不是拼进主 system prompt
- 已经落盘的旧 session 即使源头修复，也可能继续携带 legacy `developer` 历史；加载时需要先迁移成 `system`

### 第一落点

- [src/swe/app/runner/runner.py](/Users/shixiangyi/code/Swe/src/swe/app/runner/runner.py)
- 重点看 `_emit_stop_hook_if_needed()` 写入 STOP hook additionalContext 时是否继续保留 `role="system"`
- [src/swe/agents/model_factory.py](/Users/shixiangyi/code/Swe/src/swe/agents/model_factory.py)
- 重点看 OpenAI / Anthropic formatter 是否保留 hook 前缀 `system`，并保持 accepted plan tool exchange 配对
- [src/swe/providers/openai_chat_model_compat.py](/Users/shixiangyi/code/Swe/src/swe/providers/openai_chat_model_compat.py)
- 重点看 Provider 层是否还保留 `developer -> user` 降级重试
- [src/swe/agents/tool_guard_mixin.py](/Users/shixiangyi/code/Swe/src/swe/agents/tool_guard_mixin.py)
- 重点看 `_record_tool_hook_result()` 是否同样写入 `role="system"` 的 hook additionalContext
- [src/swe/agents/react_agent.py](/Users/shixiangyi/code/Swe/src/swe/agents/react_agent.py)
- 重点看 `_build_accepted_plan_tool_exchange()` 和 `_reasoning()` 是否把 accepted plan 作为内部 tool exchange 注入当前轮次
- 对应测试：
  - [tests/unit/app/test_runner_hook_runtime.py](/Users/shixiangyi/code/Swe/tests/unit/app/test_runner_hook_runtime.py)
  - [tests/unit/agents/test_model_factory_tenant.py](/Users/shixiangyi/code/Swe/tests/unit/agents/test_model_factory_tenant.py)
  - [tests/unit/providers/test_openai_stream_toolcall_compat.py](/Users/shixiangyi/code/Swe/tests/unit/providers/test_openai_stream_toolcall_compat.py)

### 第一阶段处理

- 新增 hook 附加上下文统一写成带 hook 前缀的 `system` 消息，不再改写为 `developer` 或 `user`
- formatter 侧保留兜底：只有 hook 前缀消息允许继续保持非首位 `system`，其他非首位 system 仍降级为 `user`
- provider 兼容层不再做 `developer -> user` 自动重试；如果后端拒绝请求，应直接暴露失败
- accepted plan 相关问题先确认 `assistant tool_use` 与后续 `tool_result` 是否成对、`tool_call_id` / `tool_use_id` 是否一致
- 如果仍报错，检查当前 session 落盘 JSON 中 `agent.memory.content` 的 role 顺序，确认是否还有非首位 system 绕过了 formatter

## 会话恢复时报 Msg.from_dict 断言失败

### 症状

- 发起已有 `session_id` 的会话时，Runner 在加载 session state 阶段直接报错
- 常见堆栈包含：
  - `SafeJSONSession.load_session_state()`
  - `ReMeInMemoryMemory.load_state_dict()`
  - `Msg.from_dict(...)`
  - `assert role in ["user", "assistant", "system"]`
- 落盘的 session JSON 里可以看到 hook additionalContext 消息使用 `role="developer"`

### 典型原因

- 旧版本保存的 hook additionalContext 可能仍带 `role="developer"`
- `Msg.from_dict()` 反序列化仍只接受 `user/assistant/system`
- 会话恢复如果直接把落盘 JSON 交给底层 memory `load_state_dict()`，就会在反序列化阶段触发断言

### 第一落点

- [src/swe/app/runner/session.py](/Users/shixiangyi/code/Swe/src/swe/app/runner/session.py)
- 重点看 `load_session_state()` 是否在调用底层 `load_state_dict()` 前把 legacy `developer` 单向迁移成 `system`
- [src/swe/agents/hook_runtime/messages.py](/Users/shixiangyi/code/Swe/src/swe/agents/hook_runtime/messages.py)
- 重点看 hook 附加上下文是否仍通过 helper 生成标准 `system` 消息
- 对应回归测试：
  - [tests/unit/app/test_session.py](/Users/shixiangyi/code/Swe/tests/unit/app/test_session.py)
  - [tests/unit/app/test_runner_hook_runtime.py](/Users/shixiangyi/code/Swe/tests/unit/app/test_runner_hook_runtime.py)

### 第一阶段处理

- 不要把落盘里的 legacy `developer` 直接改成普通 `user`
- 在 session 加载边界先把 `developer` 迁移成 `system`，后续保存继续保持 `system`
- 如果用户已经产生坏 session 文件，修复代码后重新发起同一 `session_id` 即可触发兼容恢复，不需要先手工删历史

## 聊天详情接口读取 legacy developer 历史时报 500

### 症状

- 请求 `GET /api/chats/{chat_id}` 或 `GET /api/tracing/chats/{chat_id}` 返回 `500`
- 常见堆栈包含：
  - `src/swe/app/runner/api.py:_messages_from_memory_state()`
  - `memory.load_state_dict(...)`
  - `assert role in ["user", "assistant", "system"]`
- 如果先绕过 `load_state_dict()`，下一层还可能继续报：
  - `Input should be 'assistant', 'system', 'user' or 'tool'`

### 典型原因

- 落盘 session 的旧 hook additionalContext 消息仍可能保留 `role="developer"`
- 聊天详情接口直接读取原始 `memory_state` 时，如果没有复用 session 加载边界的 role 兼容逻辑，会先在 AgentScope 反序列化阶段失败
- 即使 AgentScope 内存已恢复成功，详情接口组装 `ChatMessage` 时也必须只暴露标准角色

### 第一落点

- [src/swe/app/runner/api.py](/Users/shixiangyi/code/Swe/src/swe/app/runner/api.py)
- 重点看 `_messages_from_memory_state()` 是否在 `load_state_dict()` 前调用 session 的 role 兼容逻辑
- [src/swe/app/runner/utils.py](/Users/shixiangyi/code/Swe/src/swe/app/runner/utils.py)
- 重点看 `agentscope_msg_to_message()` 是否最终只暴露 `system/user/assistant/tool`
- 对应回归测试：
  - [tests/unit/app/test_chat_api_message_timestamp.py](/Users/shixiangyi/code/Swe/tests/unit/app/test_chat_api_message_timestamp.py)
  - [tests/unit/routers/test_tracing_chats_api.py](/Users/shixiangyi/code/Swe/tests/unit/routers/test_tracing_chats_api.py)

### 第一阶段处理

- 详情接口读取 memory 时，先复用 `session.py` 的 role 兼容逻辑，把 legacy `developer` 迁移为 `system`
- 进入 API 响应层后，只返回标准角色，不再恢复或暴露 `developer`

## accepted plan 注入后模型拒绝 tool 消息配对

### 症状

- 执行 accepted plan 时模型请求直接失败
- 常见错误包含：
  - `tool_call_id` 缺失
  - `tool_use_id` 不匹配
  - `tool message must follow a tool call`
- 同一轮 prompt 里看不到成对的 `assistant tool_use` 和 `tool_result`

### 典型原因

- accepted plan 被重新拼回了主 system prompt
- 内部 tool exchange 只有 `tool_result`，没有前置 `assistant` tool call
- tool call id / tool result id 不一致
- accepted plan 在 Plan Mode 或非服务端来源场景下被误注入

### 第一落点

- [src/swe/agents/react_agent.py](/Users/shixiangyi/code/Swe/src/swe/agents/react_agent.py)
- 重点看 `_build_accepted_plan_tool_exchange()` 是否校验 `accepted_plan_source`、`plan_mode_enabled` 并生成稳定 call id
- [src/swe/agents/model_factory.py](/Users/shixiangyi/code/Swe/src/swe/agents/model_factory.py)
- 重点看 OpenAI / Anthropic formatter 是否保留该内部 exchange 的顺序和关联 id
- 对应回归测试：
  - [tests/unit/app/test_task_progress_switch.py](/Users/shixiangyi/code/Swe/tests/unit/app/test_task_progress_switch.py)
  - [tests/unit/agents/test_model_factory_tenant.py](/Users/shixiangyi/code/Swe/tests/unit/agents/test_model_factory_tenant.py)

### 第一阶段处理

- accepted plan 只能通过内部 `assistant` tool-call + `tool` result 注入
- `tool_call_id` / `tool_use_id` 必须复用同一个 call id
- Plan Mode 或缺少 `accepted_plan_source=server_plan_store` 时直接跳过注入

## Console 切换运行中会话时 reconnect 返回 404

### 症状

- 两个 console 会话同时流式输出，前端在会话间快速切换
- 前端发起 `/api/console/chat` reconnect 请求，body 里 `session_id` 可能是本地时间戳格式
- 后端返回 404，detail 为 `No running chat for this session`

### 典型原因

- Console 前端先创建本地时间戳 session，再等待后端创建真实 `chat.id`
- 切换会话会断开当前 SSE，并用 `reconnect=true` 重新附着到后端 `TaskTracker`
- reconnect 请求可能早于后端完成 `session_id -> chat.id -> run_key` 注册，第一次查询映射或 active run 时会查不到

### 第一落点

- [src/swe/app/routers/console.py](/Users/shixiangyi/code/Swe/src/swe/app/routers/console.py)
- 重点看 `_attach_reconnect_queue()` 对 `session_id`、`chat.id` 和 `TaskTracker.attach()` 的处理
- [src/swe/app/runner/task_tracker.py](/Users/shixiangyi/code/Swe/src/swe/app/runner/task_tracker.py)
- 重点看 run_key 是否使用 `ChatSpec.id`
- [console/src/pages/Chat/sessionApi/index.ts](/Users/shixiangyi/code/Swe/console/src/pages/Chat/sessionApi/index.ts)
- 重点看本地时间戳 session 与真实 `chat.id` 的映射

### 第一阶段处理

- reconnect 不要只查一次；在短窗口内重试解析 `session_id -> chat.id` 并附着 active run
- 保持 run_key 统一为 `ChatSpec.id`，不要把前端本地时间戳直接当作 `TaskTracker` key
- 如果问题仍出现，抓取同一请求的 `session_id`、解析出的 `chat_id`、`TaskTracker.list_active_tasks()` 三项证据

## 长 Tool 执行后会话出现用户中断且 Chat 状态卡在 running

### 症状

- Tool 执行时间较长时，前端会话出现类似 `The tool call has been interrupted by the user` 的中断提示
- 查询 `GET /api/chats/{chat_id}` 或 `/api/chats/{chat_id}` 时，返回 `status=running`
- 实际上用户未主动点击停止，或停止已经发出但后端仍在清理资源

### 典型原因

- 前端流式请求存在客户端侧绝对超时，超时后 abort fetch，外层 agent 可能把它解释为用户中断
- 前端 abort 没有区分 `detach`、`stop` 和 `timeout`，切换会话等纯断流动作可能与停止任务混淆
- `TaskTracker.get_status()` 只看 producer task 是否 `done()`，当 stop/timeout 已发出但 producer 仍在 `finally` 清理时会继续返回 `running`
- 旧 producer 的 `finally` 如果无条件删除 `_runs[chat_id]`，可能误删同一 chat 后续新 run 的状态

### 第一落点

- [console/src/pages/Chat/index.tsx](/Users/shixiangyi/code/Swe/console/src/pages/Chat/index.tsx)
- 重点看 `/console/chat` fetch、`createTimedAbortSignal()` 和 stop 调用
- [console/src/components/agentscope-chat/AgentScopeRuntimeWebUI/core/Chat/hooks/useChatRequest.tsx](/Users/shixiangyi/code/Swe/console/src/components/agentscope-chat/AgentScopeRuntimeWebUI/core/Chat/hooks/useChatRequest.tsx)
- 重点看 `cancelActiveRequest()` 是否传递真实 `chat_id`
- [src/swe/app/runner/task_tracker.py](/Users/shixiangyi/code/Swe/src/swe/app/runner/task_tracker.py)
- 重点看 `request_stop()`、`mark_stopping()`、`get_status()` 和 producer `finally`
- [src/swe/app/runner/runner.py](/Users/shixiangyi/code/Swe/src/swe/app/runner/runner.py)
- 重点看 `_enforce_query_timeout()` 是否在 interrupt 前把 run 标为 `stopping`

### 第一阶段处理

- 默认不要给 chat stream 设置前端绝对超时；只在用户显式 stop 时调用 `/console/chat/stop`
- 用 abort reason 区分：
  - `detach`：切换会话或断开 SSE，只断前端流，不停止后端任务
  - `stop`：用户主动停止，调用后端 stop
  - `timeout`：显式配置的客户端超时，按配置决定是否 stop
- 后端状态使用 `idle/running/stopping`；stop 或 query timeout 发出后先返回 `stopping`，清理完成后再变 `idle`
- producer 清理 `_runs` 时必须确认当前 `_runs[chat_id]` 仍是自己，避免旧 run 清理误删新 run

### 边界说明

- 这只能避免“前端默认超时或断流误杀任务”
- 后端仍可能被配置型超时中止，例如 `SWE_QUERY_TIMEOUT_SECONDS`、`SWE_MCP_PER_NOTIFICATION_TIMEOUT`、`SWE_LOCAL_TOOL_EXECUTION_HARD_TIMEOUT` 或 shell tool 的 `timeout` 参数
- 若要允许超长 MCP tool，MCP server 应定期发送 progress notification，或调大 per-notification timeout

## Stop 预算耗尽提示流出但历史缺失

### 症状

- `Stop` 持续返回 `block` 后，前端能看到“任务未完成”提示
- 刷新或重新加载会话后，历史最后一条仍是上一轮模型回复，看不到预算耗尽提示
- Trace 或 Monitor 里最终输出也可能只记录模型回复，缺少用户实际看到的未完成状态

### 典型原因

- Runner 手动构造并 `yield` 预算耗尽提示，但没有写入 `agent.memory`
- `finally` 阶段保存 session state 时只保存 memory 内容，stream-only 消息会丢失

### 第一落点

- [src/swe/app/runner/runner.py](/Users/shixiangyi/code/Swe/src/swe/app/runner/runner.py)
- 重点看 `_stream_completion_lifecycle()` 的 Stop 预算耗尽分支，以及 `_save_regular_session_state()` 保存前 memory 中是否包含同一条提示

### 第一阶段处理

- 对用户可见、需要进入历史的 runner 合成消息，先写入 `runtime.agent.memory`，再 `yield`
- 测试同时断言 stream 输出和 session state 末尾内容，避免只验证前端当次可见

## 当前 Source 系统配置页返回 403 或保存后步骤条行为未变化

### 症状

- 打开 `system-config-page` 直接显示 403，或页面入口在菜单中不可见
- 页面能打开，但保存 `任务进度步骤条` 开关后，聊天页仍继续展示步骤条
- 后端 current-source API 返回 `Manager role required`

### 典型原因

- iframe 上下文没有透传 `isSuperManager` / `manager`，导致前端未发送 `X-User-Role`
- 前端误以为只隐藏 UI 就够了，但没有刷新 effective source config store
- 后端 raw current-source 配置虽然写入成功，但仍被旧的 effective config 缓存命中，或者下一轮请求前没有重新读取

### 第一落点

- [console/src/api/authHeaders.ts](/Users/shixiangyi/code/Swe/console/src/api/authHeaders.ts)
- 重点看 `isSuperManager -> admin`、`manager -> manager` 的头映射是否存在
- [console/src/pages/SystemConfigPage/index.tsx](/Users/shixiangyi/code/Swe/console/src/pages/SystemConfigPage/index.tsx)
- 重点看保存/删除成功后是否调用 `loadEffectiveConfig(activeSourceId)`
- [src/swe/app/source_system_config/router.py](/Users/shixiangyi/code/Swe/src/swe/app/source_system_config/router.py)
- 重点看 `/api/source-system-config/current` 是否只从 `request.state.source_id` 取目标 source，且仍要求 manager/admin
- [src/swe/agents/react_agent.py](/Users/shixiangyi/code/Swe/src/swe/agents/react_agent.py)
- [src/swe/agents/tools/update_task_progress.py](/Users/shixiangyi/code/Swe/src/swe/agents/tools/update_task_progress.py)
- [src/swe/app/runner/runner.py](/Users/shixiangyi/code/Swe/src/swe/app/runner/runner.py)
- 重点看 prompt、tool、stream 三段是否都走了 `chat_task_progress_enabled` 判定

### 第一阶段处理

- 先确认请求头里已经带上 `X-User-Role: admin|manager`
- 再确认保存或删除后，前端已经刷新 effective config store，而不是只刷新当前页面表单
- 如果聊天页行为没变化，抓下一轮请求的 effective config，再核对 prompt、tool、stream 三处是否都已关闭

## Tenant bootstrap 时报 default workspace 缺少 agent.json

### 症状

- 首次访问租户、`ensure_bootstrap()` 自愈，或 `TenantInitializer.initialize()` 期间直接失败
- 常见异常为：
  - `FileNotFoundError: Agent config not found: <tenant>/workspaces/default/agent.json`
- 伴随日志里可能先看到：
  - `Config file not found, copying from md_files templates...`
  - `Source file not found: .../src/swe/agents/md_files/config.json`

### 典型原因

- `ensure_default_agent_exists()` 只保证 root `config.json`、`chats.json` 和 `jobs.json`，不会直接生成 default workspace 的 `agent.json`
- `ensure_default_workspace_scaffold()` 在没有模板 `agent.json` 时，如果先 `load_agent_config()`，就会在 fallback 生成之前触发异常
- cached tenant 自愈场景下，`config.json` 或 `agent.json` 被删除后再次 bootstrap，也会走到同一条缺口

### 第一落点

- [src/swe/app/workspace/tenant_initializer.py](/Users/shixiangyi/code/Swe/src/swe/app/workspace/tenant_initializer.py)
- 重点看 `ensure_default_workspace_scaffold()` 是否遵循“优先复制模板，没有模板再按 tenant root config 合成 fallback agent.json”
- [src/swe/app/migration.py](/Users/shixiangyi/code/Swe/src/swe/app/migration.py)
- 重点看 `ensure_default_agent_exists()` / `_do_ensure_default_agent()` 只负责最小 bootstrap，不要误以为它会补齐 workspace 级 `agent.json`

### 第一阶段处理

- 先确认 default 模板租户是否存在 `workspaces/default/agent.json`
- 有模板时，优先检查模板复制路径和 `workspace_dir` 重写是否正确
- 没模板时，检查 fallback `AgentProfileConfig` 是否从 tenant root `config.json` 正确构造并落盘
- 回归至少覆盖三类路径：
  - 首次初始化
  - 从 default 模板复制 agent 配置
  - cached tenant 删除 `agent.json` 后再次 `ensure_bootstrap()` 自愈

## Cron 结果索引出现同一 trace 的重复子任务

### 症状

- `swe_cron_subtasks` 在同一 `trace_id` 下存在多条成功的 `list` 子任务，或同一客户存在多条成功的 `plan` 子任务
- `/monitor/subtasks/executions/sync-async-status` 写入 `swe_cron_result_index` 时产生重复结果

### 典型原因

- 重试或历史写入留下脏子任务；索引流程若直接消费全部成功子任务，会把重复数据继续写入结果索引

### 第一落点

- [monitor/src/monitor/app/services/subtask/query_service.py](/Users/shixiangyi/code/Swe/monitor/src/monitor/app/services/subtask/query_service.py)
- 重点看成功子任务查询是否按 `trace_id + task_type`（`list`）及 `trace_id + custuid`（`plan`）去重，并优先保留最新子任务

## Cron 模型失败但执行记录显示成功

- 症状：Runtime 报 `model_call_failed`，随后 Cron 日志却出现 `completed_seen=True failed_seen=False` 和 `exec_status=success`。
- 原因：Runtime 将模型异常转换为 `response/Failed`；仅检测 `message/Failed` 会漏判，并将此前的消息完成误作执行成功。
- 排查入口：`src/swe/app/crons/executor.py` 的 `_is_failed_message_event()` 必须同时识别消息与整轮响应失败；失败优先于此前的 Completed。
- 回归：`tests/unit/app/test_cron_manager_completed_cancellation.py` 覆盖先收到 `message/Completed`、再收到 `response/Failed`，验证任务与执行记录均为 `error` 且保留错误详情。


## 聊天语音输入不可用或识别失败

- 入口：`console/src/components/agentscope-chat/DictationControl/` 与 `Sender/useSpeech.ts`。新会话和会话内输入框共用短听写能力；加号菜单的白名单「语音录制」仍走原独立链路。
- 浏览器需同时支持 `SpeechRecognition`（或 `webkitSpeechRecognition`）、麦克风采集和安全上下文（HTTPS / localhost）。嵌入页面还需要宿主允许麦克风权限。浏览器提供 API 不代表其语音服务在当前网络可达。
- `not-allowed`：检查浏览器站点麦克风权限及宿主 Permissions Policy；`audio-capture`：检查麦克风连接/占用；`network`：检查浏览器识别服务网络，不要修改录音白名单或录音服务配置来修复短听写。
- 语音识别跟随界面语言，不能使用当前仍为 `en` 的 HTML 根语言推断中文识别参数。实时结果只作预览，停止后追加草稿且不发送；取消或识别失败保留原草稿。
- 本地回归：`cd console && npm run test:run -- src/components/agentscope-chat/Sender/useSpeech.test.tsx`。浏览器 QA 的合成音频/模拟识别验证 UI 与生命周期，不能替代目标浏览器和部署网络上的真实语音服务联调。
## 分享工具栏空状态错位

- 入口：`console/src/pages/Chat/components/ChatActionGroup/index.tsx` 和同目录 `index.module.less`。
- 空状态提示作为独立 Grid 子项会触发自动排布，把关闭按钮挤到下一行。提示文字应归入选择状态区域；选择、分享操作、关闭按钮使用明确的网格区域。
- 分享栏通过 Portal 挂到 `document.body`，宽度取自 `[data-chat-messages-area]`。响应式排布应按分享栏自身容器宽度切换，不能只按浏览器视口判断嵌入区域的可用空间；固定宽度包含 padding，需使用 `box-sizing: border-box`。
- 回归覆盖：无可分享内容、全选、部分选择、取消全选、退出分享模式、键盘焦点，以及 375px 窄容器与 768/1024/1440px 布局。禁用按钮的图标应跟随禁用文字颜色，半选框保留白底与蓝色短横。
- 分享模式需要隐藏输入框时，保留 Input 挂载以维持草稿和附件状态；整体隐藏还要覆盖编辑器子层显式声明的可见性。输入框提交入口在异步 `beforeSubmit` 前后检查当前分享状态，防止校验期间进入分享仍发出消息。回归位于 Runtime `core/Chat/Input/index.test.tsx`，覆盖隐藏、恢复草稿与延迟提交拦截。

## 新会话粘贴图片后继续输入，图片消失

- **现象**：新会话先粘贴图片，再输入文字，图片从编辑区消失。历史会话执行同样步骤时，图片留在附件列表。
- **典型来源**：欢迎页未拦截图片粘贴，浏览器将图片插入富文本编辑区。继续输入触发编辑器按文本同步，内联图片随之消失。
- **第一落点**：检查 `WelcomeCenterLayout` 和历史会话使用的 `Sender` 是否从剪贴板读取文件并交给附件上传。回归时检查缩略图在输入后仍可见，以及发送数据同时包含文字和附件 URL。

## 聊天附件在切换会话后消失

- **现象**：文字和附件一起发送时首屏正常，切换到其他会话再返回后只剩文字。
- **典型来源**：持久化的 AgentScope 消息使用 `file_url`、`image_url`、`audio_url` 或 `video_url` 等扁平字段，而聊天历史转换只读取 `source.url`，导致恢复出的附件 URL 为空。
- **第一落点**：检查 `src/swe/app/runner/utils.py` 的 `agentscope_msg_to_message` 是否同时兼容扁平字段和 `source` 结构，并验证 `/chats/{id}` 返回的用户消息仍包含附件 URL。

## 聊天图片发出后无法预览，历史消息只剩文件路径

- 附件区缩略图可以由浏览器读取剪贴板文件生成。发送后的气泡和放大预览从 `/api/files/preview/` 获取图片，排查时看该请求的状态、响应类型，以及接收请求的实例能否读取上传路径。
- 预览返回 401“鉴权请求头缺失”时，检查消息图片是否直接通过 `<img>` 请求受保护的接口。气泡应使用 Console 的请求头获取图片数据，缩略图与放大窗口共用浏览器生成的 Blob URL。
- 历史消息只剩“用户上传文件，已经下载到……”时，检查 Agent 的媒体降级日志。媒体预处理追加本地文件路径，模型配置不支持多模态或拒收媒体时，降级会从 Agent 记忆中移除图片块。历史接口优先采用同一消息 ID 的记忆记录，因而可能只返回正文和路径提示。

## 新版定时任务通知报 cron job not found

- 新版执行历史的 `meta.management_owner=scheduler`，同时携带新版执行 ID、source 和 Agent；归属不按 ID 格式、创建日期或“旧文件里查不到”判断。
- `notification_worker.py` 对新版读取共库中与数字历史 ID 绑定的冻结执行快照，核对完整 tenant/source/Agent/job 及定义归属后，复用既有通知发送；旧任务继续查询 jobs.json。
- 检查 `_app.py` 是否给 worker 注入共用数据库连接，以及 managed 元数据、执行快照和历史绑定是否完整。数据库不可用或身份不匹配不能回退旧文件通知同名任务。
- 本次修复不重置已经 failed 的通知、不补发历史，也不恢复写 jobs.json 或修改通知时间、渠道与重试配置。
- 回归入口：`tests/unit/app/test_managed_cron_notifications.py` 与原 `test_cron_notification_worker.py`。

## Scheduler 执行结果恢复响应未确认

- 看到 `error_type=ReadTimeout` 时，按 `execution_id` 查共库 `swe_cron_execution_runs`，并对照 SWE 的 `执行结果事务已提交` 和 `执行结果恢复核对结束` 日志。请求超时后，结果仍可能已经落库。
- 读取超时默认 20 秒，由 Scheduler 的 `SCHEDULER_MANAGED_SWE_READ_TIMEOUT_SECONDS` 控制。适用接口和租约注意事项见 [部署说明](../../docs/deployment/cron_phase2_deployment.md#部署前置核对)。

## 财富规划看板「已生成任务」数量不准确

- **口径**：前端直接 POST 同源 `/api/agent/workspace/skill-stats`，请求体的 `planIds` 为当前范围内去重的规划 ID 数组，不再传 `skills` 或日期区间。按返回项 `planId` 关联规划，`targetCustomerCount` 展示目标客户，`targetTaskCount` 映射为展示模型的 `generatedTaskCount`；规划概览累加当前周期内各规划的结果，不再按场景累加。
- **请求参数**：所有角色的统计请求体都只传 `planIds`，不传 `bbkId` 或 `sapId`；登录态与上下文仍通过统一请求头携带。
- **第一落点**：检查 `console/src/pages/WealthWorkbench/api.ts` 的 `fetchSkillStats()` 与 `Board/usePlanStats.ts`；该请求不经过 CoPaw 后端，需要 Nginx 将上述路径转发到外部服务。保留外部响应封装 `code: 200, data: { items: [...] }`，请求携带登录态及机构上下文。
- **不可用处理**：请求失败或该规划未返回统计时显示 `--`，真实零值显示 `0`；后台更新失败保留已有成功数据。不要回退为规划分发记录或本地估算值。

## 工作台信息播报关闭详情或点击继续后停止滚动

- **典型来源**：原生 `dialog` 关闭会将焦点还给「查看全部」按钮；`:focus-within` 会导致持续暂停。整个播报条的 `:hover` 也会覆盖「继续」操作：按钮状态已恢复，但鼠标停在按钮上时动画仍暂停。改成 `:has(:focus-visible)` 仍无法解决悬停冲突和键盘操作后继续的问题。
- **第一落点**：`console/src/pages/WealthWorkbench/index.module.less` 的播报暂停选择器。仅在 `.tickerWindow` 文字区域悬停或手动暂停时停止动画，不因操作按钮的悬停或焦点暂停；键盘用户通过同一暂停/继续按钮控制，减少动态效果偏好仍保持静态展示。
- **回归**：鼠标点击暂停再点击继续，鼠标留在按钮上也应滚动；键盘激活暂停/继续时保持焦点并验证动画状态；关闭按钮、Esc、遮罩关闭详情后均应恢复原播放状态；手动暂停不应被关闭弹窗重置。浏览器验证应读取实际 `animation-play-state` 和 `transform`，不能只检查按钮文案或点击外部区域后再判断。

## 360 浏览器中创建规划的已选场景表格错位

- **现象**：表头文字换行到不同列，推送客户数、排序和删除按钮掉到下一行，任务周期与执行频率重叠。
- **典型来源**：`console/src/pages/WealthWorkbench/index.module.less` 的表头和数据行曾使用 `grid-template-columns: subgrid`；Chromium 从 117 才支持该值，客户常用的 108 内核也不支持。忽略该声明后会暴露之前的六列布局。
- **处理**：移除 subgrid，表头和各行使用普通 Grid。当前布局为场景/方向、执行周期、督办策略、客户数、操作五列；组内各配置行的控件横向排列，任务周期的日期范围与按钮同排，执行频率的附加控件在按钮下一行，督办策略内控件保持横向排列；超宽时只滚动对应配置行，不撑宽整表；窄屏切换分组布局。拖动、上移和下移入口已移除；不要恢复旧的整表 nowrap 和固定最小表宽。新字段存储规则见 [监控配置维护记录](wealth-scene-monitoring.md)。
- **周期自定义后遮挡频率列**：App 的 ConfigProvider 使用 `prefixCls="swe"`，只匹配 `.ant-picker` 的日期框尺寸规则在正式页面不会生效，日期框会越过周期列边界。通过 `.taskDatePicker` 自有类名控制宽度、高度和输入字体，避免依赖组件前缀；验证同时覆盖 `swe` 与 `ant`，并使用正式 ConfigProvider、主题和全局样式。只挂裸页面的模拟验证不能代表正式尺寸。
- **其他检查**：顶栏和 Toast 的 inset 改用常规定位；焦点提示改用 :focus；min-inline-size 和 border-block-color 改用常规宽度及上下边框。`clamp()`、普通 Grid 已兼容 Chromium 80，保留；Flex gap 在 80–83 不支持，按用户确认暂不整改。Popover 和请求取消 API 已有能力检测或兼容处理。
- **验证**：普通/自定义周期、多条不同排程、长场景名、客户数、排序、删除、空状态，及 1280、1440、1920 宽度与头部隐藏场景。真实内核版本和极速/兼容模式仍需在目标环境确认；仅修改 User-Agent 不能模拟 CSS 支持能力。完整边界见 [财富工作台兼容性记录](../../console/src/pages/WealthWorkbench/COMPATIBILITY.md)。

## MySQL 会话 publication 结果未知后 Session 长时间 busy

- `UnknownCommit` 不代表事务回滚，也不能通过 lease 过期断言旧 Pod 已死亡。始终保留原 `operation_key`、publication 行和 NAS 正文。
- 本进程请求已结束且 source、续约任务和 NAS worker 已收敛时，Runner 用原 operation 对账：durable prepared 复用完整提交校验；已提交 admission/语义边界从完整恢复根提交 interrupted；未发布准入用原 key 的 aborted tombstone 拒绝并清理 reserved 槽。
- 预留行缺失时，仅当保留原 `PublicationRequest` 元数据或原准入参数，才参与同 key 的唯一键竞争。缺少原身份/CAS 基线、主库不可达、正文损坏或跨进程 owner 退出证据不足时保持 unavailable/busy，不猜 revision/epoch、不重跑模型或工具。
- 排查入口：`conversation_storage/runner_integration.py:IndexedQuery`、`execution.py`、`publications.py:reconcile`；回归入口：`tests/integrated/conversation_storage/test_runner_integration_mysql.py`。恢复根必须保留未知顶层模块与 managed cron receipts。

## 客户名单调整列顺序后，右侧固定列互相遮挡

- **现象**：表头和数据顺序已调整，但横向滚动时“最近接触时间”遮住“经营方案”，或经营方案按钮与执行按钮重叠。
- **原因**：Tasks 表格的右侧列使用 `position: sticky`，DOM 顺序变化后仍保留旧的 `right` 偏移。
- **处理**：当前非已完成名单右侧依次为最近接触时间、经营方案、执行。执行列 `right: 0`；经营方案列 `right: var(--execution-width)`，固定宽度为 `--scheme-width: 120px`；最近接触时间列的偏移为两个操作列宽度之和。表头与单元格同步移动，已完成名单的触达方式列不随经营方案移动。
- **验证**：检查今日任务经营/客户视角和待触达名单的表头、数据、按钮对应关系；在1920、1440、1280px下将表格横向滚动到两端，确认固定列边界不重叠，方案弹窗仍能打开。

## 客户指标取消百分比列宽后，指标挤成单列

- **原因**：`customerMetrics` 曾使用 `contain: inline-size`，阻止指标内容参与表格的自动列宽计算；单独把26%改为auto会让多指标和单指标使用相同的最小尺寸提示。
- **处理**：客户指标列使用auto列宽，保留84px的最低可读宽度；取消区域的inline-size隔离，内部改为可换行Flex，指标块保持125px，区域上限395px。内容数量参与表格的固有尺寸计算，长文字仍在指标块内省略并通过Tooltip显示。
- **验证**：检查空指标、1项、6项、超过6项、超长标签与数值；覆盖今日、待触达、已完成及1920/1440/1280宽度，确认展开收起可用、指标不超出单元格、经营方案与执行操作不重叠。


## 财富工作台洞察 / 电访没有文件地址时，点击上报返回 422

- **来源**：点击接口最初为 HTML 文件预览设计，历史版本要求 `file_url` 非空；工作台按钮没有关联文件。
- **当前契约**：`HtmlPreviewClickEventCreate.file_url` 可省略，默认 `""`；数据库仍保存非 NULL 的空字符串，不需要表结构迁移。不接受 JSON null，不应使用空格或虚构页面地址绕过校验。名单快照仍要求真实的非空文件地址。
- **统计边界**：无 `file_url` 且无 `list_key` 的点击保留在事件明细、按钮汇总和客户点击统计中；名单点击汇总和名单客户并集排除该类事件。已有 URL 或显式 `list_key` 的事件沿用原分组规则。
- **前端**：工作台只上报洞察 `insight`、电访 `phone`，不传 `file_url`；客户 ID 使用 `custUid`，来源为 `WP_AGENT_WORKSPACE_TASK_LIST` / `WP`，运行时 API 补齐操作者与机构信息。
- **回归入口**：`tests/unit/app/test_html_preview_clicks.py`、`console/src/pages/WealthWorkbench/Tasks/groupTables.test.tsx`、`console/src/api/modules/htmlPreviewEvents.test.ts`。先部署允许省略字段的后端，再部署工作台前端。

## 会话迁移全局审计发现的恢复与规模边界（尚未修复）

- `restore requires an empty metadata target`：当前 backup 按单 workspace scope 捕获，但 restore 要求七表整体为空；首个 scope 恢复后不能继续恢复第二个 scope。不要删除已恢复数据重试，也不要直接去掉空表保护；需要完整的多 scope 聚合恢复能力。
- `publication pins require bounded positive integer IDs`：先检查去重后的 publication 引用数是否超过 4096。`projection_publication._existing` 和 `projection_references.snapshot_projection` 当前没有对整个集合分批 pin，长期 Session/Cron 历史可能触发；不是数据库连接错误，不应删历史规避。
- `conversation-storage export --apply` 在旧冻结源路径报 ENOENT：当前 CLI 在导出前仍重扫原 inventory，即使一致性 backup 自足也会被阻断。保留备份和原源，不以空目录或修改成功标记绕过核验。
- 这三项是 `858fc4d65` 基线的已确认问题，本次仅记录审计，未修复。复现、修复方向及验收范围见[全局审计](../../docs/superpowers/reports/2026-11-01-conversation-global-review.md)。


## MySQL/NAS 会话有归档，但运营看板没有加载入口

- **原因**：旧 Tracing SQL 路由调用 `HistoryStore.tracing_view`，只取 memory/task，缺少 error/anchor、Chat metadata 和归档 boundary，导致详情 `archive.has_more=false`。
- **处理**：SQL 详情改为目标 workspace 的 `current`，归档显式调用 `archive_page`；两者共享 chat/user/source/agent 对象校验回调。首次 metadata hydrate 也经过存储错误包装，故障明确返回 503，不回退文件历史。
- **排查入口**：`src/swe/app/routers/tracing.py`，先检查详情的 `chat`、`archive.has_more/boundaries`，再检查 history 请求及其 cursor；页级 `has_more` 与详情归档可用性含义不同。
- **回归入口**：`tests/unit/routers/test_tracing_chat_history_parity.py`、`tests/integrated/conversation_storage/test_api_mysql.py` 和 `ReadOnlySessionChat.archive.test.tsx`。本地替身测试不能替代真实 SQL/NAS 验收，见[修复报告](../../docs/superpowers/reports/2026-11-04-tracing-history-parity-fix.md)。


### 共享 Session reset 与并发删除授权

历史正文 pin 只保护物理数据，在线历史返回前还须核对 Session.context_epoch；仅核对发起读取的 Chat 版本会漏掉另一 Chat 的 reset。删除授权时读取的归属必须传到持有 Chat 行锁的 tombstone 事务内重验，候选查询后的 Session 关联检查不能覆盖授权到候选查询之间的合法所有权转移。参见 `docs/superpowers/reports/2026-11-11-conversation-storage-fix-and-crud-review.md`。


## 会话迁移验证在合法 8MiB 源文件上报 multi-read exceeds byte budget

- 现象：原始保留文件正好 8MiB，inventory 与 publication 成功，验证合读 artifact metadata 和正文时失败。
- 原因：单 extent 的 8MiB 限制被误用为 metadata 加正文的合计限制。
- 处理：`migration/verify.py` 的 `_read_extents()` 最多合读两个 extent，预算取自当前 bundle reader 的单 extent 上限；共享 IO、单次打开/索引及文件状态复查仍有效。
- 回归：`test_migration_verify_extents.py` 覆盖直接、共享 IO 和预取证据路径的正文加 metadata，以及超过两个 extent 的数量限制。

## 会话迁移报 one message exceeds the message block byte limit

- 现象：旧 Session 或归档中存在超过 8MiB 的合法单条消息，`migrate --apply` 在消息分块阶段失败。
- 原因：8MiB 曾被同时用作常规打包目标、单消息硬上限和线上正文读取上限；一个消息没有可继续拆分的位置，因此不能被普通批次切分器拆开。
- 当前规则：8MiB 只作为批次目标。超限消息单独形成一个消息块，`sessions/` 与 `dialog/` 源文件按 bundle 容器上限 256MiB 读取；线上 bundle reader 和 fast verify 也按实际 extent 字节读取。旧 artifact 保留、原地身份证据、share 单文件和 bounded runtime prefetch 不再保留 8MiB 门禁；`chats.json` registry 仍使用独立 reader 限制。
- 回归：`test_message_bundle.py::test_single_message_larger_than_target_is_kept_as_a_singleton`、`test_bundle.py::test_online_store_reads_a_large_single_message_block`，以及使用 9MiB Session 消息跑通 import/resume/verify/finalize 的 `test_v3_migration_mysql.py`。

## 会话迁移输入范围与容量限制

- 输入范围采用明确包含规则：`chats.json`、`sessions/`、`dialog/`（或清单明确配置的对应入口），以及审核过的 `session_paths` 文件和对应 generation ledger。附件、代码、技能目录不递归枚举、不计入 `inventoried_source_bytes`；分享按记录指定路径读取。
- v3 扫描不再为每个 workspace 另设内存额度，也不再以 `memory allowance / 16` 预先拒绝大 workspace。`CS_RESOURCES` 仍提供全局解析与 IO 预算；文件类型、符号链接、bundle 大小和越界检查保持不变。
- `sessions/`、`dialog/` 中承载消息的文件使用 bundle 的 256MiB 容器上限；`chats.json` 等 registry 文件继续使用 8MiB reader 限制。单个超过 8MiB 的消息独占消息块，不会静默截断或要求人工拆 Session。
- share 的单文件 8MiB 门禁已删除。旧冻结模式仍对所有 share snapshot 的合计大小执行 `memory_bytes / 64` 的解析预算，并限制数量为 `memory_bytes / 16384`；`manifest-v1` 源隔离流程跳过这项聚合预检。
- 排查 `MigrationCapacityError` 时先看实际文件类型、累计字节、条目和 spool 限制，不应只提高 workers 或内存参数。
- 容量、文件清单、只读检查和源变化检查应使用同一范围；配置证据父目录仅浅检查。未映射的 Session/ledger/归档仍需阻断，不能通过删除数据或手改成功状态绕过。
- 正常 v3 迁移只解析 registered workspace 一次，不再生成或复核 whole-source fingerprint，也不在完成前重跑完整 inventory。已有 `freshness_protocol` 的 `chats.json` mtime 检查和明确 source 边界的正常解析校验仍保留。
- 入口：`migration/source_inputs.py`、`inventory_parallel.spool_workspaces`、`inventory._source_files`、`inventory_v3.inventory_discovery`；操作说明见[并行迁移补充](../../docs/superpowers/plans/2026-11-12-conversation-parallel-migration-operations.md)。

## MySQL 单次操作超过 30 秒会报错

- `tests/integrated/conversation_storage/conftest.py` 把集成 fixture 的 `read_timeout`、`write_timeout` 设为 30 秒；这不是生产默认值。
- 生产 `DatabaseConfig` 默认两者均为 600 秒，可分别用 `SWE_DB_READ_TIMEOUT`、`SWE_DB_WRITE_TIMEOUT` 调整。单次 database facade 操作超过期限会抛 `TimeoutError("Database operation timed out")`。
- 写事务超时只说明当前等待被客户端终止，最终提交结果可能未知。保留原 `operation_key` 和 prepared publication，先对账再续跑，不能把超时直接重试成新写入。
- 远端 MySQL 返回 `InterfaceError 2013` 或握手重置时属于连接中断，不等于 SQL timeout；先确认 `SELECT 1` 和连接池恢复，再评估是否在同一 manifest 重跑。

## Agent 报 session execution is not active

- 若堆栈指向 `stream_admission` 的 `terminal_turn_status`，检查会话提交后提前关闭、观测收尾再读取状态的顺序；会话内容可能已经保存，但定时任务会因收尾异常显示失败。
- 当前实现关闭事务时保留 turn 状态供收尾使用。核对实际业务操作与通知结果后再决定是否重跑，避免重复执行。

## 会话迁移 fast verify 报消息批次或正文证据不匹配

- fast verify 按 manifest 中的 Session 身份核对消息 publication 归属、连续范围、恢复目录、`history_high` 和恢复 publication 中的 `message_body_hashes`；artifact 或 Turn 路径中的 `/messages:` 不作为消息批次。
- 缺少尾批、跨 Session 引用、正文被替换或恢复证据缺失都会阻止 fast verify。保留原始 manifest 和 bundle，先检查 Session 归属、恢复 publication 与源快照，不能手改校验状态。
- 在引入正文摘要前生成的恢复 publication 不含该证据，无法通过新版 fast verify；应基于保留的源快照重新导入，或按现有完整验证及迁移操作流程处理。
