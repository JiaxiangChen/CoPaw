# AI Coding 会话复盘：减少返工与重复验证

复盘日期：2026-10-16。范围：2026-10-09 至 2026-10-16 的本项目本地 Codex 会话，重点为 freshness、事件循环、内存、SSE、Tracing、数据库迁移与 Token 诊断。会话元数据按项目 cwd 筛选，读取用户请求、完成说明及独立审查结果，再与提交、源码、测试及现有 playbook 交叉核对。包含审查镜像和子代理记录，不能按会话条数推算独立任务数或返工率；未统计工时、Token 成本，也未读取其他项目会话。

当前核对基线：`7a70c78a3`，分支 `perf/event-loop-optimization`。Token 诊断报告从 `token_optimize` 分支读取，不在当前工作树，不能据此判断文件遗失。下述历史通过数来自对应会话/报告，本轮没有重跑业务测试。

## 1. 优先级与可沉淀内容

最主要的效率损失来自：行为契约没有在实现前固定，测试未区分相邻错误分支，审查后逐点修补，再通过更多测试确认。增加测试总量不能单独解决这些问题。

| 优先级 | 改进 | 直接证据 | 建议沉淀位置 |
| --- | --- | --- | --- |
| P0 | 先固定状态矩阵，再修改生命周期分支 | 数据库连续三次修正关闭路径；健康、pending、租约状态混用 | 复用 database-pool-disposal，增加通用生命周期验收表 |
| P0 | 新增 await/worker/后台 Task 必查语义变化 | 工具结果取消丢失、配置读改写丢失、summary workload/source 丢失 | 本文第 3 节；链接到 worker playbook |
| P0 | 回归测试从生产入口进入，并证明旧实现失败 | 私有 `_destroy` 测试命中生产不可达分支；fake 抹平 close/shutdown 差异 | 测试设计规范与审查模板 |
| P1 | 建立按变更类型选择测试的入口 | 多次大量定向测试通过后仍被独立探针证伪 | 本文第 4 节；后续可做薄测试入口 |
| P1 | 固化真实依赖、故障和迁移分层验收 | MySQL/NAS 未验证；历史样本冷 turn 为 0 | 发布验收清单，不与本地完成状态混写 |
| P1 | 跨会话绑定源码基线并更新设计状态 | 第三阶段内存草案仍将已改造的 Tracing 列为无界 | 文档头部与任务交接模板 |
| P1 | 先定义性能测量口径和护栏 | SSE 完成时间下降但事件延迟上升；Shell 候选实测后撤回 | 复用已有 benchmark 报告模板 |
| P2 | 减少重复调研、工具重试和零散决策 | GitNexus UNKNOWN/错误图关联；Token 设计多轮短答；已有可复用关键路径脚本 | 有上限的工具降级流程、简短任务卡 |

## 2. 最需要推广的测试原则

### 2.1 测试必须区分正确和相邻错误策略

数据库迁移提交 `94fcc1326` 后，`3fb4328ca` 增加 close 失败 fallback，但新增测试直接调用内部销毁路径；审查指出实际调用方早已将连接标为不可用，无法进入该分支。`5d6cdacea` 改看 pending，修正健康空闲退出，却让已失败且任务结束的坏连接走 graceful close；最终 `7a70c78a3` 同时修正健康状态与池关闭时的租约处理。

原 fake 的 close/shutdown 都只是设置 closed，未区分协议行为。有效测试应同时观察：选择了哪个关闭方法、是否阻塞、槽位是否仍被占用、原异常是否保留、下一次 acquire 是否成功。不能为让测试通过，额外注入 close 异常，绕过“坏连接根本不应先 close”的契约。

建议每条 bug 回归保留三项证据：真实入口/触发顺序、旧实现的失败、修复后的通过。涉及更早版本时使用独立 checkout，避免对当前脏工作区做 reset。详细案例见 [数据库销毁复盘](database-pool-disposal.md)。

不要求所有低风险改动都增加测试。优先覆盖能区分错误行为的场景，避免仅断言内部调用次数或复制实现条件。

### 2.2 用确定的事件顺序复现并发

优先用 `asyncio.Event` / `threading.Event` 标记“已经进入危险窗口”，再取消、关闭、更新或放行；timeout 用来防止测试挂死，不用长 sleep 猜时机。

- 配置：两个调用完成同一旧快照读取后，再放行不同字段的保存；验证两个修改均保留。
- Shell：writer 已开始但未完成时取消 reader；验证已收到的输出、尾批次及 artifact 完整性。
- Tracing：进入 rollback/取消清理后保持阻塞；验证 close 在预算内返回，迟到异常被消费，资源所有权保留。
- SSE：阻塞 ASGI body send 并持有 tracker lock 后断开；验证订阅释放，后台 producer 继续。
- freshness：一个刷新被阻塞，多等待者加入并取消 owner；验证不重复占满 worker、不遗留永久 pending Future。

测试卡死循环或不合作的工作时优先使用可超时终止的子进程，避免残留线程污染后续测试。现有 `test_writer_budget.py` 的循环输入探针可参考。

### 2.3 Mock 留在外部边界，关键路径保留真实装配

已有 [critical_paths 规范](../../tests/integrated/critical_paths/README.md) 明确允许替换底层模型/外部服务，禁止替换 Runner、Agent、RetryChatModel 和实际 MCP 连接链路。这种测试方法应推广到数据库、summary 和配置：

- 数据库用真实 `DatabaseConnection.close()` / acquire / query 进入；driver fake 表现出协议差异。
- summary 从自动触发、`/new`、`/compact` 等入口验证最终 workload 和来源配置，而非只断言传入了一份字典。
- 配置使用临时目录里的真实配置读写，不能只 mock save 并检查调用。
- 只读维护命令执行前后比较目录内容/哈希，验证 legacy export 不会生成 quarantine、阻断后续写入。

## 3. await、线程和后台任务的通用验收矩阵

| 维度 | 必须回答的问题 | 最小验证 |
| --- | --- | --- |
| 提交点 | 数据已收到、接纳、写入还是确认？ | 在新增 await 前后分别取消，已完成事实不能丢失 |
| 原子性 | 读改写之间出现 await 后谁协调所有写入者？ | 同 key 不同字段并发；说明覆盖进程、Pod 还是手工编辑 |
| 上下文 | 哪些值必须传播，哪些重对象必须解除引用？ | tenant/source/agent/workload/模型配置保留；事务与大状态不滞留 |
| 所有权 | caller 取消后谁持有 Task、线程、文件和连接？ | worker 真正结束前不释放许可或关闭文件；迟到结果不改在线状态 |
| 结束边界 | 业务完成、传输结束、流尾元数据是否分离？ | SSE 终态后的 title 仍送达；响应头失败也释放订阅 |
| 超时 | 限制调用者等待，还是限制实际工作结束？ | 清理不响应取消、宽限期内/后异常、重复取消/close |
| 内存 | 队列、在途、重试、等待者、副本是否都计入？ | 持续失败后占用有界；不能只测空闲队列长度 |

历史审查中的三个例子说明为何这张表比单纯检查“已 offload”有效：183 项定向测试未发现工具结果在压缩 await 期间取消丢失；66 项通过未发现 heartbeat=None 和配置并发覆盖；70 项通过、9 项跳过未发现 detached summary 丢失 cron workload 与 source settings。这些数字属于历史版本，不是当前缺陷或当前测试结论。

现有入口：[worker 边界](event-loop-worker-boundaries.md)、[Tracing writer](tracing-bounded-writer.md)、[配置覆盖](agent-config-file-overwrite.md)。无需为每个子系统重新发明同一套生命周期规则。

## 4. 按风险选择验证，不反复全量运行

以下是当前分支可用的起点；按实际影响扩展，不作为每次变更的固定全跑列表。

| 变更类型 | 首选入口 | 补充验证 |
| --- | --- | --- |
| 数据库池、事务、prepared | `tests/unit/database/`、`tests/unit/tracing/` | 固定依赖版本的真实 driver 方法探针；隔离 MySQL/TDSQL |
| worker / Context / summary | `tests/unit/test_runtime_workers.py`、`tests/unit/agents/test_memory_manager_async_summary.py` | Context 保留/释放、owner 取消、线程结束前的资源归属 |
| Shell 输出与取消 | `tests/unit/agents/tools/test_shell_output_spool.py` 及受影响 Shell 测试 | 慢写、尾批次、短写、fsync/rename 失败、目录被替换 |
| SSE/断连/恢复 | `tests/unit/app/test_sse_replay.py`、`tests/unit/routers/test_console_stream_replay.py` | 对应 Console 行为测试；真实 ASGI 断连及流尾事件 |
| freshness | `tests/unit/agents/test_skill_freshness_token.py`、`tests/unit/app/test_runner_session_skill_freshness.py` | 固定时钟、跨 TTL Query、失败冷却、跨 loop 取消与饥饿 |
| 存储格式/维护 CLI | `tests/integrated/test_memory_storage_rehearsal.py` | 真历史脱敏副本、旧源码读回并追加、源文件不变、崩溃恢复 |
| Runner/定时任务/MCP/模型链 | `scripts/run_critical_path_tests.py` | 复用分阶段 fail-fast 入口；外部联调另记 |

统一使用 `venv/bin/python -m pytest`。建议顺序：复现用例 → 子系统契约 → 直接消费者 → 修改文件静态检查 → 确有共享链路风险时扩大。新修改、失败或未决风险出现才重复/扩大测试。

遇到疑似既有失败，在同依赖环境下对基线运行相同命令，记录基线 SHA、失败用例与原因。不能只把失败标为“无关”；也不能因本次修改无关而顺手修掉。提交前仍按项目要求做 GitNexus detect_changes 和必要检查。

后续值得补一个简短测试索引，列出目录、环境变量、外部依赖、典型耗时、可否并行；耗时需要实测后填写。先用文档维护，不急于开发自动影响分析测试平台。

## 5. 实库、部署存储与历史数据分开验收

本地集成测试通过不证明共享 NAS 锁、MySQL 事务隔离或两 Pod 协调正确。建议报告固定区分：已提供用例、已执行通过、环境不足跳过、发布前待验收。

- `tests/integrated/test_database_mysql.py` 已提供 `SWE_TEST_DB_HOST/NAME` 等环境变量入口；它创建并清理随机表。只在专用隔离库运行，且 smoke 不覆盖全部故障恢复或两实例竞争。
- Token B 报告（`token_optimize:docs/reports/2026-10-13-token-diagnostics-b-test-report.md`）明确真实 MySQL 竞争用例未运行；SQLite 和受控 driver 的结果不能升级成实库结论。
- [历史副本演练](../../docs/superpowers/specs/2026-10-16-memory-history-rehearsal-report.md) 已形成很好的模板：脱敏副本、原文件哈希不变、显式迁移、迁移后新增写入、旧 checkout 读回和再次追加。
- 该演练 21 个样本均通过，但冷 turn 全为 0、journal 未跨分段阈值。因此后续需补跨阈值长历史、完整 archive/多 epoch 的代表性样本；“真实数据”与“覆盖目标机制”要分别证明。
- 没有 Pod 时，继续完成本地可验证项，保留两 Pod/RWX NAS 条目待环境具备；不能用本机多进程替代分布式存储语义。

## 6. 性能实验应复用已有好方法

已有 [SSE batching 报告](../../docs/superpowers/benchmarks/2026-10-15-sse-batching.md) 记录全部运行、配对交换顺序、源码摘要和边界；Shell finalization 曾在坏 UTF-8 场景性能退化后撤回候选。这两种做法值得固定为模板。

最小模板：基线/候选 SHA 或脏文件 hash、完整命令、Python/OS/依赖、负载规模及内容形态、冷热态、重复次数、正确性校验、原始 JSON、改善项、退化项、未覆盖项。

验收至少同时看总耗时/吞吐、事件交付延迟、loop lag、RSS/容器内存、worker 排队和数据完整性。SSE 本地突发 worker 数下降约 96%，但稀疏场景交付中位数增加约 5–6ms；不能用任务数或总耗时一个数字宣布整体提速。短窗口 p99、不同样本数和多 Pod 分位数不能随意相加或平均。

测量前先做脚本 smoke 和输入路径检查，再独立顺序运行正式基准，避免与测试/索引争抢机器。当前 `scripts/benchmark_shell_finalization.py` 仍硬编码 `/private/tmp`，是已被审查提出、值得单独修复的 Linux 可移植性缺口；本轮未改脚本。

## 7. 跨会话交接与文档时效

每次恢复任务或合并其他工作后，先核对分支/HEAD、工作树修改、已合入提交和未完成验收。简短交接卡只保留：目标、已确认决定、基线、完成提交、待办、精确验证命令、已知失败、环境限制和用户文件；避免重复复制整段分析。

一个已确认的过时结论：内存第三阶段草案基于 `15710fb19`，将 Tracing 列为无界积压；之后 `6d1616139` 引入有界 writer，`1193db7a4` / `a13bbfa88` 修正关闭边界，`94fcc1326` 迁移核心驱动。因此应复用现有实现，单独评估超大单条、等待者、副本和故障背压；不能再次按旧草案建设一套 writer。草案提出的磁盘 spool/拒收策略也不能当成当前已确认行为，它与现有背压和写入确认语义需要另行决策。

本轮为旧设计与热点文档增加现状说明，保留历史实验，不将旧结果改写成新版本验证。以后每次任务结束同步标明“历史分析/已实现/待环境验收/被后续设计取代”，比只追加下一篇文档更有效。

## 8. 工具使用与决策成本

- GitNexus 的 impact/detect_changes 仍按 AGENTS.md 执行。过期先刷新；UNKNOWN、截断、transport 或明显错误的跨域关系需显式标记，不等于低风险。用直接调用方、入口路径和可执行探针补证，不能拿异常图结果冒充可靠影响范围。环境未变化时避免重复全量索引；工具故障记录一次后转到有证据的定位方式，恢复后再补图验证。
- 方案中互相关联的默认值可放在同一张决策表，说明建议和影响，请用户集中确认；会改变范围、数据语义或发布行为的决定仍保留明确确认。已确认决定写入任务卡，避免后续阶段重问。Token 设计会话中的多轮单字母选择可作为精简交互的候选，不能仅凭轮数认定这些讨论无价值。
- 已授权持续实施时，完成必要检查后推进下一项；阶段更新同时说明剩余项，减少用户反复追问“接下来还有什么”。只有确需输入或超出授权范围才停下。
- 用户授权使用子代理时，将契约审查、故障测试、质量审查分清范围；交接带 SHA 和 diff，避免多个代理重复扫描全仓或同时修改共享文件。未经授权不默认增加代理。

## 9. 建议落实顺序

1. 立即采用第 3 节验收矩阵和“真实入口、旧错新对”的测试规则，直接减少下一次异步/生命周期改动返工。
2. 将第 4 节发展为测试选择索引，复用已有 critical-path、迁移演练和 benchmark 脚本；修正跨平台临时目录。
3. 固定任务交接和文档状态更新，设计实施前核对已合入能力，防止重复优化。
4. 环境具备后补 MySQL/TDSQL 和两 Pod/NAS 验收，补跨阈值长历史样本；将结果绑定对应发布候选。

后续若要评估效果，可先人工记录每项任务的首次审查缺陷、同类返工轮数、测试执行时间与环境跳过项，再决定是否自动化。本轮没有基线数据，不能承诺效率提升百分比。

## 证据定位

本地会话 ID（可在 Codex 历史中定位；不在仓库复制会话正文）：

- 数据库连续修复：`01a143ba-5fff-7681-b7f4-0429845c85f8`、`01a143de-39f4-7e43-a636-65bfd8c7692a`。
- Tracing writer 与关闭：`01a1426f-b7a5-7bf3-95bb-3edecbb6c2fe`。
- worker/工具结果：`01a12b97-4e19-7670-80ae-8313cc8b8dc4`、`01a13d0c-de9d-73f0-abde-3087fce5d0d1`。
- 配置覆盖：`01a13f76-5091-7a70-a9f5-a1913f55f488`。
- 内存与历史演练：`01a12ba9-cce9-77a1-b80b-ee55707e768a`。
- freshness：`01a1204d-2ec2-75f0-bd41-516b0b58c631`。
- Token B 设计与交付：`01a12f18-8d9c-7fb3-a12c-bff8edba4793`。
