# 普通会话历史缺少用户输入，只看到模型执行过程

## 范围与结论

### 最新现场收敛

生产通过相同 call_id 确认：一次工具调用的输入与结果被显示成两个轮次，且有
单侧工具卡。这已经确认至少存在历史分组/配对问题，不能仅据孤立响应卡认定
真实用户提交缺失。另在本地执行真实代码确认：单 Msg 展开的多个 runtime 片段
共用 id，history 加载时按 id 去重会丢掉后续片段；思考 + 两次工具调用的 3 个
片段会只剩思考。工具合并函数还无法处理输出先于输入的顺序。
修复方案已实施，见[压缩历史组装方案](../../docs/superpowers/specs/2026-10-28-archived-history-assembly-design.md)。
下面早期的存储丢失讨论仍作为诊断背景；修复只影响历史展示组装和历史片段身份，不改生产数据。

2026-10-28，基于工作区 HEAD `c182788b2` 分析。现场补充：发生在生产，
缺少的是历史输入，不是输入提交后立即消失。尚无受影响 chat_id、生产镜像版本、
原始 API 响应或存储快照，因此以下是**本地已复现的机制，不是已经确认的生产根因**。
本地已完成后端历史片段 ID、前端跨页响应组装、压缩边界内联展示和工具输入输出配对修复。
本文结论来自代码与本地验证，尚未拿到生产受影响 chat_id 的原始快照，因此不能据此宣称物理缺失的用户原文已恢复。

后续现场补充：session 文件为 v2，turn_states 和 dialog 归档中认为有中间部分
提问缺失。新增前端对照已复现：**一次真实提问的执行过程可因分页或压缩边界被组装成
多个独立响应卡**。因此必须先区分“确切提交过的原文不存在”和“从响应卡数量推断
少了提问”，不能凭多个孤立模型过程卡就判定物理数据丢失。

已复现：**压缩可以把用户提问放入归档，同时把同一轮后续模型/工具过程留在在线
memory；历史 API 会过滤已经归档的用户准入记录，重载时因而只返回执行过程。**
用户原文仍可同时存在于归档和 turn_states，并不意味着物理丢失。

同一轮执行较长时，第一张归档页也可能全是模型过程。继续读取更早归档页才能找到
提问。普通短问题加 30 次工具调用也能复现，不要求用户输入特别长。

旧式 ReMe 摘要压缩和 checkpoint 提交均接受这种分界，问题不局限于摘要模型
生成质量。单纯调整摘要提示词不会改变历史 API 的可见集合。

## 完整链路与分离点

1. `query_execution/admission.py:stream_admission()` 调用
   `session_lifecycle.py:admit_user_turn()`，执行前持久化用户原文至 turn_states。
2. Agent 在请求独立 memory 中加入用户消息和模型/工具消息。
   `MemoryCompactionHook.__call__()` 是 pre-reasoning hook，同一轮长执行中也会触发。
3. `ReMeLightMemoryManager.check_context()` 委托 ReMe 的 `AsMsgHandler.context_check()`，
   按 token 预算从尾部保留消息，并检查工具依赖；它不以用户提问开始的完整 Answer Turn
   为不可拆单位。当前安装依赖为 `reme-ai=0.3.1.8`、`agentscope=1.0.18`。
4. `MemoryCompactionHook` 的候选修剪调用 `check_valid_messages()`；该函数只比较
   tool_use/tool_result ID 集合，不保证 user 和后续输出共同保留。
   无工具块的单条 user 前缀也被视为合法。
5. 旧式路径 `_persist_compaction_result()` 先调用
   `archive_compacted_messages()` 提交归档，再删除在线消息并安装摘要。
   checkpoint 路径 `schedule_precompaction()` / `commit_ready_precompaction()`
   校验候选消息身份、事件序列和 revision，同样不校验问答轮次边界。
6. 普通保存 `runner.py:_save_regular_session_state()` 更新 agent 状态并保留顶层
   turn_states。因此用户原文可能还在准入记录中。
7. `api.py:_build_chat_history()` 读取在线 memory，再尝试补回 turn_states 用户消息；
   `_filter_archived_turn_messages()` 按原消息 ID 找到归档后，将这些用户补回消息过滤掉。
   这个去重规则本身不丢数据，但与第 3～5 步组合，会留下没有对应提问的输出区。
8. 前端 `sessionApi/index.ts:convertMessages()` 为每条 user 创建输入卡，连续非 user
   合并为响应卡。后端没有返回 user 时，它不会主动取得同轮归档提问。
   `getSession()` / `applyChatSnapshot()` 都使用这一转换。
9. `MessageList` 在本地历史耗尽后，通过 `/chats/{chat_id}/history?limit=20`
   分页取归档。后端按消息数量分页，不保证一页覆盖完整问答；一条 Msg 还可能拆成多个
   runtime 消息。问题中的提问可能在第一张归档页之前。

关键定位：

| 环节 | 代码位置 |
| --- | --- |
| 压缩选取及工具配对校验 | `src/swe/agents/hooks/memory_compaction.py:390,534`；`src/swe/agents/utils/tool_message_utils.py:36` |
| 归档后移除在线消息 | `src/swe/agents/memory/conversation_archive.py:2532,2578,2647` |
| checkpoint 候选及安装 | `src/swe/agents/memory/reme_light_memory_manager.py:704,783` |
| 用户准入持久化 | `src/swe/app/runner/session_lifecycle.py:171` |
| 在线历史组装、归档用户去重 | `src/swe/app/runner/api.py:805,301` |
| 归档分页 API | `src/swe/app/runner/api.py:941,1339` |
| 输入/响应卡片转换 | `console/src/pages/Chat/sessionApi/index.ts:532,685,1991` |
| 历史窗口和归档分页 | `console/src/components/agentscope-chat/AgentScopeRuntimeWebUI/core/Chat/MessageList/index.tsx:247,371` |

## 可运行复现与对照

诊断 harness 保留在
当时的诊断 harness 未纳入仓库，现已不可用；复现时按下文判别表重建等价脚本。
它断言当前行为，**通过表示机制复现成功，不表示问题已修复**。
使用真实 memory、token 估算、ReMe 选取算法、归档写读、用户准入、session 持久化
和历史组装。整段 Hook 用例固定摘要模型返回值，未调用生产模型；checkpoint 用例
直接调用真实候选生成和安装方法。Trace SDK 使用仓库既有测试 fake。

| 场景 | 结果 |
| --- | --- |
| 不压缩，保存后读取普通会话 | user 与模型过程都可见，归档为空 |
| 真实 ReMe 选取：一条提问 + 工具调用/结果 + 回答 | 可选出只含 user 的压缩前缀，工具配对校验通过 |
| 真实 MemoryCompactionHook，80%/90% 阈值及 10% reserve 默认比例，5000 token 窗口 | 历史只剩模型/工具消息；user 仍在归档和 turn_states |
| 真实 checkpoint 候选生成并安装单条 user 前缀 | 同样得到输出独占的在线历史；归档保留 user |
| 归档包含 user 和 25 条输出，分页 20 | 第一页没有 user，更早页可取得 user |
| 短提问 + 30 组工具调用/结果，压缩阈值 4000、reserve 500 | 在线无 user，最近归档页也无 user，继续分页才能找到 |

最后验证：6 项诊断用例通过；4 个既有后端文件共 63 项通过；4 个既有前端文件
共 113 项通过。这些既有回归覆盖归档提交顺序、消息身份、checkpoint、冷 ledger、
前端转换和快照保护，但没有确立“展示任何历史响应时应能看到对应提问”的跨层契约。

```bash
cd <你的诊断目录>
PYTHONPATH=../../tests/fakes:../../src \
  ../../venv/bin/python -m pytest test_missing_user.py -q

# 从仓库根目录执行
venv/bin/python -m pytest \
  tests/unit/app/test_chat_compaction_history_api.py \
  tests/unit/agents/test_memory_compaction_archive.py \
  tests/unit/agents/test_memory_compaction_checkpoint.py \
  tests/unit/app/test_session_turn_ledger.py -q

cd console
pnpm test:run src/pages/Chat/sessionApi/index.test.ts \
  src/pages/Chat/sessionApi/messageIdentity.test.ts \
  src/components/agentscope-chat/AgentScopeRuntimeWebUI/core/Chat/MessageList/index.contentOnly.test.tsx \
  src/components/agentscope-chat/AgentScopeRuntimeWebUI/core/Chat/hooks/useChatRequest.test.tsx
```

## 其他路径的判断

### 已复现：同一轮在历史组装时变成多个响应卡

同一份输入为 user → reasoning → tool call → tool result → final answer：

- 整份调用 `convertMessages()`，得到 1 张用户卡、1 张响应卡。
- 分三段调用 `convertArchivedPage()` / `convertMessages()` 再拼接，得到 1 张用户卡、
  3 张响应卡，全部 4 条模型/工具消息仍在，没有丢掉真实 user。
- 单页内部给 reasoning 之后设置压缩边界，也会得到 1 张用户卡、2 张响应卡。

原因是 `convertMessages()` 只合并本次调用内的连续非 user 消息；
`convertArchivedPage()` 在边界位置分段转换；`MessageList.loadOlderHistory()`
对每张分页分别转换后，仅按卡片 ID 去重并前插，不重新合并同一轮的相邻响应。
每张响应卡又各自带模型名称、时间和独立的过程/最终内容布局，所以视觉上更像多个回合。
这属于展示组装层面，可以独立于存储丢失存在。

2026-10-28 新增 3 项临时前端对照全部通过，连同 sessionApi 与 MessageList 既有
回归共 89 项通过。诊断源保存在
当时的 `historyGrouping.diagnostic.test.ts` 未纳入仓库，现已不可用；
原运行位置为 `console/src/pages/Chat/sessionApi/`；验证后已移出业务源码目录。
这些测试证明卡片分裂机制，不等于已经在生产原始数据上确认同轮归属。

现场应先拿一个确切提交过的提问原文或请求 ID，与对应 trace/执行身份及工具调用 ID
对齐。若多个响应块确属同一次执行，其间本就没有新用户输入，turn_states 中也不应
有额外记录；若确有独立提交的原文，而 memory、turn_states 和全部归档均没有它，
则仍需追查准入和写入，单纯渲染不能解释这一事实。

确认同次执行时，应先固定同一租户、agent、chat/session，再从原始消息提取身份：
相同 `turn_id` 是直接的轮次证据；`trace_id` 可辅助关联，但显式续接外部 trace 时
可能跨执行，不能无条件当作唯一轮次键。原始 session Msg 的字段在 `metadata`，
历史 API 把原 Msg 元数据包装在 `metadata.metadata`；用户准入发生在 trace 创建之前，
所以用户准入消息没有 trace_id 不代表它不属于本轮。

`original_id` 相同表示同一源 Msg 的展示片段，不代表完整 Answer Turn；工具 use/result
的调用 ID 相同只证明它们是一对调用与结果。时间相近、同一 chat_id、前端卡片 ID
或“下一条 user 之前”均不能在正在排查缺失/错序时单独证明轮次归属。
v2 持久化消息未强制携带完整 TurnIdentity，必要时需对照 Monitor 的原始输入、
模型/工具 span 和容器日志；字段缺失时应保留“归属不明”，不能自动判定为新一轮。

早期现场确认 history 中没有 turn_id/trace_id；当前前端已使用 `metadata.turn_id` 组装响应卡。若仍无该字段，不能可靠还原全部真实执行边界，
但可以独立验证分页组装是否制造响应卡分裂：固定同一批原始 messages，按请求游标链将
更早页放前、较新页放后，保留页内顺序；分别进行逐页转换后拼接、合并数组后一次转换。
两种结果若原始消息一致而响应卡数不同，即证明组装分裂，不能据此断言每条独立提问
都已保存。不要按时间重新排序，也不要仅按 original_id 去重，因为同一 Msg 可产生
多个不同类型的 runtime 片段。

工具配对可作为更直接的局部证据：原始 JSONL 看 tool_use/tool_result 块的 id；
history API 看 content 内 data 的 call_id。若相同调用的两侧出现在不同卡片中，
可证明一次工具交互被拆开。归档 boundary.id 代表一次压缩批次，不是执行轮次 ID。

### 其余对照与条件风险

- **前端普通转换没有统一隐藏 user 的条件。** 正常 role=user 会独立产生输入卡。
  若 API 明确有有效 user 而页面没有，再查窗口、卡片内容及真实 DOM。
- **最近 10 张本地历史卡不是 10 条模型步骤。** 连续模型步骤通常合成一张响应卡。
  不能仅凭执行步骤多就断言 10 卡窗口隐藏了全部提问。窗口可能截断最早一轮或大量
  独立输出的场景，但不是当前已复现机制的必要条件。
- **快照保护主要保护本地尾部。** 压缩自动刷新检查末尾两张卡及压缩边界，已有测试
  防止不完整快照替换当前问答；它不保证全部旧问答的提问仍在当前区。刷新或重新进入
  后也没有原本的本地旧卡片可供保护，符合现场是历史输入缺失的补充。
- **排序可能改变对应关系，不能直接解释物理丢失。** 历史按 timestamp 全局排序；
  缺失/异常时间戳需另查，但本次复现使用正常时间戳，不依赖排序异常。
- **隐藏上下文脱敏会替换用户展示文本，不删除消息。** 若出现空用户气泡，需要核对
  hidden-context 的 visible_text；本次没有该元数据也可复现。
- **旧版本、身份错配、旧式归档路径及存储异常仍待现场排除。** 若所有归档页和
  turn_states 都没有 user，不能再用本次“跨区可见性”机制解释全部现象。需按生产版本
  核查写入、迁移和读取的 user/session/chat/agent 是否一致。
- ADR 0038～0040 描述 MySQL/NAS 会话重设计目标，并非已实现迁移；不能据这些文档
  推断生产已经使用新存储，或迁移就是本次原因。

## 生产只读判别

先固定受影响 chat_id、生产镜像 commit、user_id、agent_id、source_id 和观测时间，
在执行终态后取得同一身份下的原始响应，避免把不同阶段/不同身份的结果混在一起。

1. 保存 `GET /api/chats/{chat_id}`，统计 user/assistant/tool/system 数量、消息 ID、
   original_id、时间戳和 archive 元信息。
2. 从 `GET /api/chats/{chat_id}/history?limit=50` 继续沿 next_cursor 读到 has_more=false。
   不只看第一页，也不只依赖 archive 边界提示；按目标原文片段或稳定消息 ID 查找。
3. 对照相同 user/session 的持久化 memory、turn_states 和 chat-scoped archive manifest。
   v3 冷 ledger 应通过 `materialize_turn_states()` 获取完整记录，不以热窗口缺失判定删除。
   实际路径以 `SafeJSONSession._get_save_path()`、workspace 和归档 `path_for()` 为准。

| 证据 | 处理方向 |
| --- | --- |
| 在线无 user，归档存在对应 user | 本文机制成立：展示跨压缩/分页边界，数据仍可恢复 |
| 在线和前几页无 user，更早页有 | 长轮次跨分页，需修展示关联和历史加载体验 |
| API 有 user，DOM 没有 | 前端转换、窗口、内容类型、卡片或样式 |
| memory 有 user，API 无 user | 检查压缩标记、转换、角色、消息身份和读取路由 |
| memory 无 user，turn_states 有且不在归档，但 API 仍无 | 检查 chat_id 筛选、冷 ledger、已知 ID 去重和生产版本 |
| memory/完整 ledger/全部归档均无 user | 写入、旧版本、迁移、覆盖或身份定位；不是仅靠前端补卡可解决 |

## 修复方向与验收边界

优先修复**展示历史的轮次关联**：某轮输出留在在线区或进入分页时，应能同时取得
对应原始用户提问；以稳定 turn/message 身份关联，并在在线与归档合并时去重。
模型上下文仍可压缩，展示原文应从准入记录或归档取得。现有归档不可只靠相邻位置
或时间戳猜测轮次归属；兼容旧数据时需要明确关联证据和有界读取策略。

不建议直接取消 `_filter_archived_turn_messages()`：那会把所有旧用户输入补回在线区，
对应旧回答还在归档，制造另一种不完整历史和重复消息。也不建议无限扩大分页或关闭
全部压缩。仅强制整轮都留在模型上下文，会令超长单轮无法释放预算，必须单独处理。

后续最小验收应覆盖：压缩发生在一轮中间、普通短问题配长工具链、checkpoint/旧式路径、
冷 ledger、刷新/重新进入、跨多页归档、消息去重和停止/重连；每个可见响应都有可找到的
原始提问，且没有重复用户卡、无界拉取或模型上下文膨胀。

另见 [任务会话只剩用户消息](task-session-user-only-history.md) 和
[历史预加载与分页衔接](chat-history-preload-stall.md)。二者不能直接套作本次生产根因。
