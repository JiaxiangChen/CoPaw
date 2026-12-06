# Tracing 事件循环 CPU 与写入生命周期分析

> **状态：设计依据（前提已被取代）**。本文基于 aiomysql 分析；当前驱动已是 `mysql.connector.aio`，Span 走 prepared 写入，有界 writer 已落地。可复用部分是隔离实验方法与生命周期不变量，当前实现见 [tracing-bounded-writer.md](tracing-bounded-writer.md)。

日期：2026-10-16。源码基线：`15710fb1920faa4b2338c56c72af0e3b73d888d6`。

本轮是分析与方案，不修改生产代码、不连接 MySQL、不恢复或合并暂停的数据库驱动迁移。已有方案见 [性能优化方案表](performance-optimization-plan.md) 与 [初始性能分析](skill-freshness-and-span-write-performance.md)。

## 结论与决策边界

问题成立，但要分别治理三件事：

1. 总 CPU：JSON、SQL 文本转义、UTF-8 编码、拼接随 payload 增长。
2. 事件循环连续占用：参数准备整段没有 await；驱动在每次发送前同步准备 SQL。
3. 请求耦合与可靠性：emit/end 直接写库；队列与正在写入的数据没有统一完成确认。

建议在数据库迁移暂停期间，先落地有明确完成确认的单 writer、真正受限的批次和队列、失败与取消处理；比较紧凑 UTF-8 JSON。总 payload 摘要上限作为需确认数据保留契约的独立变更。上述措施不能承诺消除 SQL 转义 CPU；如果这些措施后转义仍是主要热点，必须恢复 prepared 路线或评估独立 writer 进程。

单独换成后台 task，只改变调度和等待关系；同一 loop 上的 CPU 工作仍然占用同一线程。

## 源码链路与开销

```text
emit_span / end_trace / 定时 flush / close
  -> TraceManager._flush_spans
       锁内：复制整个队列、清空队列、保存 end_time 快照
       锁外：TraceStore.batch_create_spans
              构建每行 23 个参数、json.dumps(tool_input)、BBK 规范化
              -> DatabaseConnection.execute_many
                   -> aiomysql.Cursor.executemany
                        -> _do_execute_many
                             参数 SQL 转义、格式化、UTF-8 编码、拼接
                             -> await execute：发送 SQL、等待结果
       成功：补充 UPDATE、删除 pending
       失败：逐条插回队列头
```

关键定位：

| 位置 | 当前行为与影响 |
|---|---|
| `src/swe/tracing/store.py:451` | 批量参数准备全部同步执行；`async def` 不会自动让出 CPU |
| `src/swe/database/connection.py:192` | 直接调用 aiomysql executemany；未提供 tracing 批次事务 |
| `src/swe/tracing/manager.py:782` | 达到 batch_size 后由 emit 直接 await flush |
| `src/swe/tracing/manager.py:616` | end_trace 最多尝试三次全队列 flush，并扫描队列判断完成 |
| `src/swe/tracing/manager.py:1257` | batch_size 是触发阈值，flush 实际取整个队列；没有唯一消费者 |
| `src/swe/tracing/manager.py:245` | close 先取消定时 writer，再进行最终 flush |
| `src/swe/tracing/sanitizer.py:206` | 对字符串分别截断，没有输入总字节、总节点或深度预算 |

本地 aiomysql 0.3.2 能识别当前 INSERT 模板，正常走多行 INSERT，不能把 executemany 解释为必然逐行往返。驱动默认按 `max_stmt_length=1,024,000` 拆 SQL；第一条超大行也不是由这个阈值严格约束。驱动拆 SQL 不能代替应用层背压。

`max_output_length=500` 不限制整个 tool_input。200 个字段各 500 字符仍可形成大输入；默认 `ensure_ascii=True` 又把中文编码为 `\uXXXX`，随后 SQL 转义处理这些反斜线。输入对象、JSON 文本、转义文本、UTF-8 字节与最终 SQL 会形成多个内存表示。

另有 `sanitize_trace_value(max_bytes=...)` helper，但不能直接把它当成总预算实现：它先通过 `_trace_json_bytes(value)` 完整序列化原始输入统计大小，且 max_bytes 主要约束单个文本值；返回结构整体并不保证小于 max_bytes。若复用，需要重新明确总预算，避免为统计 original_bytes 先做一次昂贵的全量编码。

## 本轮隔离实验

环境：macOS arm64，CPython 3.12.12，aiomysql 0.3.2。执行真实 `TraceStore.batch_create_spans`，DB sink 只接收参数；随后用真实 aiomysql executemany 执行转义与拼接，仅将最终网络 execute 替换为字节计数及一次 `asyncio.sleep(0)`。无数据库连接、连接池等待、服务端执行或索引维护。

Span 对象在计时外构造，BBK 为有效值 110，每行输出 500 个 ASCII 字符。每场景五次，耗时取中位数。紧凑 JSON 对照只替换序列化参数为 `ensure_ascii=False, separators=(',', ':')`，其余输入一致。

| 条数 | 单条输入 | 参数准备 ms | 驱动编码 ms | SQL 总字节 | SQL 条数 |
|---:|---|---:|---:|---:|---:|
| 100 | 1 × 500 ASCII 字符 | 0.220 | 1.391 | 119,880 | 1 |
| 1,000 | 1 × 500 ASCII 字符 | 2.403 | 14.001 | 1,196,670 | 2 |
| 100 | 200 × 500 ASCII 字符 | 19.535 | 121.033 | 10,381,470 | 12 |
| 100 | 200 × 500 中文字符 | 34.035 | 1,000.067 | 70,415,790 | 100 |
| 100 | 同一中文输入，紧凑 UTF-8 JSON | 23.300 | 686.415 | 30,350,150 | 34 |

这些是机制实验，不代表生产典型输入或线上收益。尤其不能把约 1 秒累计驱动时间说成一次连续阻塞：每条 SQL 的发送等待之间可能让出 loop。用 sleep(0) 心跳测得最后两组驱动阶段的最大调度间隔中位数约为 20.1 ms 与 27.8 ms；JSON 准备阶段另外连续占用约 34 ms 与 23 ms。紧凑 JSON 降低总 CPU 与传输量，但本样本中 SQL 更少、每次拼接更多，驱动单次占用反而更长。这说明吞吐和 loop 延迟必须分别验收。

## 本轮复现的生命周期边界

### end_trace 不是可靠的写入完成屏障

复现顺序：后台 flush 取出 Span 并进入阻塞的 batch_create_spans；此时队列为空、Span 仍在 pending；并发调用 end_trace。end_trace 的 flush 发现队列为空，随后只扫描 `_span_queue`，直接更新 Trace 为完成，而之前的 INSERT 尚未结束。

这个结果由真实 manager 方法和 Event 控制的存储替身确定性复现。说明“队列已空”和“写入已确认”必须分开；只在 emit 上移除 await 会扩大问题。

### 取消可能使批次离开可重试队列

复现顺序：flush 已清空队列，在 batch_create_spans 等待时取消任务。`CancelledError` 不被 `except Exception` 捕获，执行跳过重新入队的尾部。结果 `_span_queue=0`、`_pending_spans=1`。

close 正会取消 `_flush_task`，随后最终 flush 只看队列，不能恢复这个批次。不能直接宣称真实数据库已经丢行：取消可能发生在提交前，也可能发生在服务端写入后、确认前；已经确定的是客户端失去可重试的批次所有权及明确确认。

### 部分成功与更新失败不能等同整批完成

模拟两条写入返回 rowcount=1，manager 会清除两条的 pending，因为条件是 `rowcount > 0`。这是返回值契约探针，不表示当前普通 INSERT 正常会返回部分行数；真实风险更常见于驱动分多条 SQL、autocommit=True、后续 SQL 抛错，前面已提交但整批重试遇到重复主键。

此外 `_update_spans_modified_during_flush` 会吞掉补 UPDATE 失败，外层仍标记 flush 成功，最终字段可能未写入。当前只比较 end_time 从 None 到非 None，也不能作为后续引入跨线程快照后的完整变更检测。

## 分阶段解决方案

### 第一阶段：保留 aiomysql，建立受控写入

**1. 唯一 writer 与 trace 完成确认。** 普通 emit 更新内存状态、入队、唤醒唯一 writer；达到阈值不再自行调用数据库。writer 在达到行数、字节数或最大等待时间时 flush。优先保留当前 5 秒作为最长周期起点，trace 完成命令可提前触发；合批窗口依据生产指标再调。

end_trace 在 skill detector 完成清理和最后一次 emit 后，获取本 trace 已接收操作的确认点；等待对应 INSERT 及必要 UPDATE 成功，再更新 Trace 完成状态。确认按操作序号/版本，而不是只按 Span ID 或队列长度，因为同一 Span 还有结束更新。使用一份固定大小的 writer 状态和必要的 waiter，避免每个 span 创建一个后台 task。

单 FIFO writer 仍会等待排在前面的其他 trace，不承诺完全消除队头阻塞；收益在于不再由每个请求主动排空当时的全队列，也不必等待后来无关事件。保留 attached trace 的外部所有权约定。

严格完成语义意味着 end_trace 仍须 await 数据持久化；若要求它立即返回，则应由 writer 消费终结命令并最终更新状态，接受最终一致性。该行为改变不能隐藏在性能优化中。`trace.end_time` 建议取业务执行结束时刻，确认成功后持久化，避免把写库排队算入业务执行耗时；这也需核对 duration 的现有统计契约。

**2. 真正有上限的批次与队列。** 在 writer 侧限制每批最大行数及保守字节预算，所有字段均参与预算。起始可试 100 行、256 KiB 估算载荷，再按 loop 预算调低；这只是压测起点，不是协议包安全保证。文本转义膨胀及 SQL 固定开销需要留余量，实际还须受 max_allowed_packet 约束。

每批之间显式给其他 task 调度机会；单条超大输入仍可能阻塞，不能靠分行解决。队列需同时限制条数与字节，并将 queued、in-flight、retry、pending 及快照缓存纳入内存核算，不能只限制 list 长度。应用层预先编码的字节计数可复用，避免为统计重复 dumps。

容量耗尽默认采用可取消的等待背压，并单独统计等待；丢弃低价值事件、写磁盘暂存或 Redis Stream 都是另需约定的降级策略。有限内存、持续故障时完全不阻塞、数据永不丢失三者不能同时保证。当前分析不擅自选择丢弃策略。

**3. 正确维护批次所有权。** 生命周期至少区别 queued / in-flight / retry / acknowledged。失败以 deque 或批次对象整体回队，避免逐条 list.insert(0) 的二次复杂度；可重试故障使用退避和抖动，永久坏数据需明确失败或隔离，避免无限重试阻塞所有后续数据。

每个有界逻辑批次如果可能拆成多条 SQL，应共用一个事务，成功提交后确认；不把整个无限积压队列绑成一个大事务。不要在共享 execute_many 上全局改变事务语义。提交结果未知仍需按稳定 span_id 做幂等确认/重放，不能只靠事务解决；不可用 INSERT IGNORE 掩盖无关错误，也不可让旧快照覆盖较新的结束字段。

写入期间的结束更新用单调版本标记，INSERT 确认后若 dirty_version 更高，补 UPDATE；UPDATE 失败也保留待确认状态。若拆出序列化 worker，给 worker 的是受限、脱敏、不可变快照，主 loop 内的 Span 继续作为可变状态所有者。版本确认不能简单沿用 end_time 对比。

**4. 优雅关闭。** 停止接收、唤醒 writer、等待 queued/in-flight/retry 排空或明确超时、最后关闭连接。调用方取消等待不应默认取消共享 writer。强制超时需要标记结果未知并记录未确认数量；如无持久化暂存，Pod 被强杀时仍不能保证零丢失。Kubernetes terminationGracePeriodSeconds 须覆盖选择的 drain deadline。

writer 启动时避免继承某个请求的事务连接 ContextVar；source_id、trace_id、user_id 作为记录显式字段传递，不能在消费时依赖生产者的当前租户上下文。

**5. 紧凑 JSON 与总 payload 控制。** 先 A/B 紧凑 UTF-8 JSON，核对 utf8mb4、中文/emoji/引号/NUL/反斜线往返、JSON 查询与文本精确比较消费者。不要把更小 JSON 直接等价为更小 loop 尖峰。

如业务接受摘要，建议对 tool_input 设整个结构的 UTF-8 字节预算，例如先以 16 KiB 做候选，同时限制总节点数、字段数、列表项数、深度；tool_output/error 同样有独立预算。数字均需按生产分位数与详情用途选择。预算耗尽时输出合法 JSON 和明确的截断标记，优先保留诊断所需字段；不截断 JSON 字符串、不为提速绕过脱敏。避免遍历/编码完整原始数据后才截断，必要时仅报告已观察的大小下界。

### 第二阶段：按目标决定是否隔离 CPU

| 选项 | 总 CPU | 主 loop 连续占用 | 主要代价与适用条件 |
|---|---|---|---|
| 同 loop 单 writer + 有界分块 | 转义成本仍在，合批可能减少请求数 | 可限制多行占用，单大行仍危险 | 当前推荐的治理基础 |
| 有界线程池仅准备参数/JSON | 不保证下降 | 受 GIL 和单次 C 调用限制 | 只作为实测候选；不能把现有 aiomysql 连接移入线程 |
| 独立 writer 进程，自己的 loop/连接 | 同一文本转义成本仍在，另有 IPC 成本 | 可移出主 loop | 迁移长期暂停且 loop 延迟仍不合格时评估；需连接预算、消息确认、启动/关闭和崩溃恢复 |
| prepared 多行写入 | 消除 SQL 文本转义，编码仍在 | JSON、类型和二进制编码仍需控制 | 数据库驱动路线恢复后评估，需真实 DB A/B |

to_thread 不会自动让 CPython 的 Python CPU 代码并行；GIL 与不释放 GIL 的长调用仍可能影响主 loop，且默认线程池还承担其他任务。独立进程也不免费：生产者仍有脱敏、快照与 IPC 序列化，必须先控制 payload，并在相同 Pod CPU limit 下量测。不要跨进程传数据库连接或可变 TraceContext。

### prepared 路线保留的要求

这主要是客户端驱动/协议迁移，不要求改变当前 Span 表结构，也不等于必须迁移整个共享数据库层。恢复时可先评估只给 tracing writer 增加适配器，权衡额外连接数和维护两种驱动的成本；目前不恢复实施。

官方 mysql.connector.aio 有 prepared cursor，但 prepared executemany 循环调用 execute。应构造固定列的多行占位符 SQL，100 行共 2,300 个绑定值，一块调用一次 execute；值始终通过参数绑定。

prepared statement 归属物理连接，复用不能跨连接。SQL 模板和 statement 缓存需有界；每次 execute 可能仍有 reset 等协议命令，因此“一次 execute 调用”不代表严格一次网络往返。验收要计 prepare/reset/execute/commit 全部命令，并覆盖尾批、断线、连接池、事务、取消和未知提交状态。

## 不建议的单点改法

- 只增大 batch_size：可能放大连续 CPU 占用，且 end_trace 仍会提前 flush。
- 只改 create_task：同 loop 仍卡顿，还增加任务数量与关闭问题。
- 只把 json.dumps 放线程：剩余 SQL 转义仍在 loop，且线程不保证 CPU 并行。
- 只扩大连接池：不提高单 loop 的编码能力，还可能增加并发 in-flight 内存。
- 手动预转义或拼接输入 SQL：破坏安全、SQL mode 与编码边界。
- 失败无界重试：每次重复 JSON/转义，在数据库故障时形成 CPU 与内存放大。

## 验证与上线指标

本轮运行：

```text
venv/bin/python -m pytest \
  tests/unit/tracing/test_manager.py \
  tests/unit/tracing/test_store.py \
  tests/unit/tracing/test_data_isolation.py \
  tests/unit/tracing/test_sanitizer.py -q
142 passed in 1.26s
```

这些测试通过不代表上述并发缺口已有覆盖。本轮确定性存储替身探针另复现：end_trace 先于 INSERT 确认；flush 取消后 queue=0/pending=1；部分 rowcount 被当成全量确认。

实施回归应覆盖：并发 emit/end、trace barrier 等待 in-flight、INSERT 中结束 Span、补 UPDATE 失败、第二条 SQL 失败时原子回滚、提交成功但确认丢失、重复 span_id、坏数据、source_id 隔离、调用方取消、关闭排空、队列满背压、超大单行、中文和特殊字符。

同一 spans/s、payload 分布、并发数、Pod CPU limit 下比较：

- 进程 CPU 秒/千 Span、实际 SQL 字节、DB 命令数、吞吐与错误率。
- loop lag P95/P99/max、SSE 心跳延迟、emit 延迟、end_trace barrier 延迟。
- 参数准备/驱动编码/连接池等待/数据库等待分别计时。
- queue/in-flight/retry 字节、oldest pending age、内存峰值、背压等待及丢弃/未确认数量。

以生产 SLO 分配 tracing 的连续 loop 占用预算；例如先试单片 2–5 ms 是调优目标，并非本轮已验证能力。若纯 Python 单条编码仍超过预算，进一步限制输入或隔离进程。不能只凭火焰图某节点比例下降判断收益。

GitNexus 已绑定当前主工作区 CoPaw，索引与源码 HEAD 一致；impact 将 batch_create_spans 标记 CRITICAL，但返回空的直接调用节点及明显异常的跨模块关系，_flush_spans 查询也未解析成功。因此不将图返回的传播数量作为精确结论。源码确认直接生产调用方是 TraceManager._flush_spans，上游为 emit/end/定时写入/close，影响 Tracing 持久化与请求结束路径。

外部技术依据：

- [aiomysql cursor 实现](https://github.com/aio-libs/aiomysql/blob/main/aiomysql/cursors.py)：多行 INSERT、文本转义与分包。
- [Python 3.12 asyncio.to_thread](https://docs.python.org/3.12/library/asyncio-task.html#asyncio.to_thread)：GIL 与线程边界。
- [Oracle 官方异步 cursor](https://github.com/mysql/mysql-connector-python/blob/trunk/mysql-connector-python/lib/mysql/connector/aio/cursor.py)：prepared prepare/reset/execute 与 executemany 行为；本轮以 curl 获取的完整源码核对，在线文本抽取可能缺失类定义。
