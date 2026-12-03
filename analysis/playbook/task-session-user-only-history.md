# 我的任务会话只显示用户消息

## 适用范围与结论边界

2026-10-27 基于 `9873823c42d83e0e68304cba965bba6edcc13664` 排查。
现场信息是“我的任务”、未开启定时任务历史清理、界面没有异常消息；
进一步确认 memory 与归档均没有 assistant，只有用户准入记录。
尚无生产版本、chat_id、trace_id 或执行日志，不能认定具体失败触发点。
本次只分析和复现，没有修改业务代码，也没有修复或删除生产历史。

已确认：**不启用历史清理，也能生成大量无失败标记的孤立用户消息。**
可复现路径是用户输入准入提交后、预检或执行完成前失败。正常压缩归档、
正常 Cron 追加的对照没有复现“只剩用户”。清理缺陷另有复现，但不适用于
已明确未开启清理的现场。

结合新增现场证据，单纯前端隐藏/折叠不能解释 assistant 在 memory 与归档
两处均不存在。当前应区分：本轮没有完成 assistant 持久化，或者成功后发生
状态覆盖/清空；仍需核对同一 user/session 的执行终态、提交回执和后续写入。
若执行结果写到其他路由，该会话同样可能只保留准入记录，不能漏查身份匹配。

## 当前数据链路

1. `CronExecutor._build_base_agent_request()` 设置 `skip_history=True`、
   `execution_origin=scheduled` 和独立 persistence key。跳过的是历史加载，
   不是历史保存；每次任务从本次请求的独立 memory 执行。
2. `query_execution/admission.py:stream_admission()` 在预检前调用
   `session_lifecycle.py:admit_user_turn()`，把完整用户消息写入
   `turn_states` 并立即提交，初始状态为 `admitted`。
3. `runner.py:_save_cron_session_state()` 通过 `_build_cron_append_state()`
   追加本轮 memory，旧 content 不覆盖；`task_runs` 记录本轮索引范围和执行键。
   Executor 的成功检查还要求提交回执和本次持久化 assistant 数量大于零。
4. `api.py:_build_chat_history()` 从已提交快照加载 memory，再合并
   `task_messages`、模型失败详情和 `turn_states` 中尚未出现的用户消息；
   已在当前 chat 压缩归档中的用户 ID 会被过滤，最后按时间全局排序。
5. 前端 `sessionApi/index.ts` 将普通 user 消息逐条转换为输入卡，
   将带 task_run 元数据的一轮任务转换为任务结果卡。旧结果默认折叠，
   仍有任务分隔条和“展开历史”入口。

## 已复现的问题

### 准入记录与任务结果没有统一的终态展示

真实 `stream_admission()` 连续接收六次 scheduled 请求，注入预检异常，
不启用清理也不做压缩：历史接口返回六条 user，零条 assistant，
会话 `status=idle`、`turn_status=null`，消息没有失败标记。

原因是用户准入先独立提交，后续失败不保证产生持久化的 assistant 错误消息；
`_turn_state_to_message()` 只还原用户内容，不传播 turn 状态。
`_raise_console_model_call_failed_if_needed()` 只处理指定 channel 的可识别
模型异常，不能覆盖预检失败、任意工具异常、进程中断等所有路径。
任务执行记录的失败也不会由历史接口自动合成为每轮失败结果卡。
因此“聊天没有异常提示”不能单独证明每次任务成功。

此外，成功保存六轮问答的对照仍保留六条 `admitted` 准入记录。
Cron 请求通常没有 Console AnswerTurn identity，而终态结算依赖该 identity。
**不能直接把任务会话里所有 `admitted` 当成失败或据此清除。**
应联合 execution key、task_run、assistant 和执行终态判断。

### 清空 memory 后，旧用户记录会重新出现在历史里

真实 `/clear` 命令清空 `agent.memory`，但保留 `turn_states`；
历史重载后六轮问答变成六条 user，命令的即时 assistant 回复也未保存。
定时任务历史清理同样存在 content/task_runs 与 turn_states 生命周期不一致：
六轮问答清理后剩六条 user；v3 冷 ledger 的八十轮对照也剩八十条 user。

该缺陷需要清空/清理等前提。现场未开启历史清理，不能将清理分支列为
生产根因；是否使用过 `/clear`、`/new` 或经历过其他 memory 重建仍需证据。

### task_runs 与压缩归档的展示一致性不足

`task_runs` 保存 memory 数字下标；普通会话保存替换 agent memory 时保留
旧 task_runs。压缩改变 content 后，下标可能失效。`_annotate_task_run_messages()`
遇到越界或重叠会退回普通消息转换。对照中 user、assistant 均保留，
但任务分组元数据丢失，所以它本身不能解释 assistant 全部消失。

归档 API `_archive_page()` 没有恢复 task_run 标注，前端 `convertArchivedPage()`
也只用普通转换。因此同一任务在在线历史与归档历史中的分组、折叠表现不同。
全局时间排序还可能打断依赖连续 task_run_id 的分组；目前没有证据证明
生产存在该时间戳条件，不能把这一风险当作已复现的生产原因。

## 压缩机制的排除证据

默认上下文占用 65% 开始准备 checkpoint 候选，每增加 5% 可准备新候选，
80% 进入主动压缩，90% 进入紧急压缩；这些是上下文预算阈值，
与定时任务历史清理开关不同。见 `config.py:ContextCompactConfig` 和
`agents/hooks/memory_compaction.py`。

带 chat archive 的常规路径先提交原消息到 `working_dir/dialog` 下的归档，
再移除对应在线消息并安装摘要/checkpoint。历史接口用
`get_memory(prepend_summary=False)`，不会把内部压缩摘要合成一条用户消息展示。

归档一轮旧问答、保留一轮新问答的实测结果：在线为 user+assistant，
归档也为 user+assistant，没有把旧 turn_states 用户消息单独补回在线区。
正常 Cron 保存六轮的对照返回六条 user、六条 assistant、六个 task_run。
这些只能证明已覆盖的正常链路，不能排除生产旧版本、归档缺失、
路由错配或异常写入。

## 生产最小判别步骤

先取一个受影响 chat 的**同一时间点只读快照**，避免把生成中的准入快照
与最终结果混为一谈。需要 chat 元信息、`GET /chats/{chat_id}` 原始响应、
同一 user/session 的持久化状态、chat archive 元信息，以及对应执行记录。
实际路径按 `SafeJSONSession._get_save_path()` 和保存日志定位，
不要套用固定文件名；v3 冷 ledger 应通过 `materialize_turn_states()` 读取。

| 观测 | 判断方向 |
| --- | --- |
| API 有 assistant，界面没有 | 查 task_run 分组、折叠、消息排序及 Console 版本 |
| memory 有 assistant，API 没有 | 查消息转换、隐藏上下文过滤、读取的 user/session/chat 是否一致 |
| 在线无 assistant，归档有对应问答 | 查归档分页与任务分组，不能认定数据已删除 |
| **生产现场：memory/归档均无响应，只有用户准入记录** | 排除单纯前端隐藏/折叠；核对 assistant 提交回执、执行终态、user/session 路由及后续状态写入 |
| 任务记录 success，但本轮无落盘 assistant | 先核对版本及成功不变量、路由、后续覆盖，不能直接归因于前端 |

按 `job_id`、`trace_id`、execution key 对齐 `cron final decision`：
`response_terminal_status`、`assistant_message_count`、
`session_state_committed`、`final_status`、`final_error_code`。
还要比较 `task_session_id`、`request_session_id`、`chat_session_id`、
`creator_user_id`。只有 UI 无错误不足以排除后台失败；
若 Monitor 也全部 success，则优先检查版本、路由和成功后数据变化。

## 修复边界与验证

建议优先让 scheduled execution 的结果、准入记录和公开历史共享可关联的
执行身份与终态；失败/中断应有明确任务结果，而不是静默 user 卡。
清空与清理需同步处理关联准入/冷 ledger；task_run 长期应使用稳定消息身份
或在 memory 变化时维护范围，归档加载需恢复同等分组。
展示层 `_turn_state_to_message` 仍未修复；执行身份、清理和归档分组的其余方向属于建议。不要通过隐藏全部 user 消息来掩盖证据。

当时的诊断 harness 未纳入仓库，现已不可用；其断言的是当前缺陷和排除对照，**通过不等于缺陷已修复**。包含九个场景：
清理（热/冷 ledger）、正常归档、memory 清空、task_run 越界、真实 `/clear`、
准入后中断、真实 scheduled 预检失败、正常 scheduled 保存。
2026-10-27 最终验证为 35 项现有后端回归与 9 项诊断用例通过，
三个前端文件共 64 项测试通过。诊断预检错误为注入条件，并非生产错误证据。

相关现有回归入口：

```bash
venv/bin/python -m pytest tests/unit/app/test_chat_compaction_history_api.py tests/unit/app/test_cron_task_session_cleanup.py tests/unit/app/test_cron_session_append.py tests/unit/agents/test_memory_compaction_archive.py -q
cd console
pnpm test:run src/pages/Chat/sessionApi/index.test.ts src/pages/Chat/sessionApi/taskSessions.test.ts src/pages/Chat/components/TaskRunGroupCard/index.test.tsx
```

另见 [成功但没有模型结果](common-errors.md#定时任务显示成功但聊天窗口没有模型结果)
及 [历史分页停滞](chat-history-preload-stall.md)。
