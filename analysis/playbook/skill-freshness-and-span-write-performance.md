# 技能 freshness 与 Tracing Span 写入性能分析

分析日期：2026-10-09。代码基线：`b3bcc2200`，仓库根目录。

后续方案已汇总到 [后端性能优化方案表](performance-optimization-plan.md)，以该表的范围和状态为准。MySQL 驱动迁移与 prepared 写入已落地；本文的 aiomysql / `_escape_args` 测量属于迁移前基线，不能用于描述当前写入路径。

## 结论与证据边界

`get_skill_freshness_token()` 的瓶颈可以由代码和隔离实验直接复现：每次递归遍历整个技能树、对有效文件重复 stat、对忽略目录先遍历后过滤，并重复构造/比较 Path 对象。上层快照缓存命中仍然需要全树检查，正常 Query 启动还有多次相同检查。优化应同时降低单次遍历成本与遍历次数。

`batch_create_spans()` 自身的字段组装通常很便宜；它包含的 JSON 编码、aiomysql/PyMySQL 字符串转义和 SQL 拼接会随 payload 字节数增长。现有 500 字符限制不是整个输入的大小限制。隔离实验表明大输入能使驱动编码在没有数据库网络等待的情况下消耗数百毫秒到秒级 CPU。线上是否由这一因素主导，需要读取火焰图子树和真实 payload 大小分布。

用户采样命令：

```bash
py-spy record --pid 1 --duration 30 --rate 50 --format flamegraph --output swe-cpu.svg
py-spy record --pid 1 --duration 60 --rate 30 --format flamegraph --output swe-cpu-2.svg
```

用户估计热点占比约 10% 多、20% 多，尚未提供 SVG、准确 self/total、流量与并发量。默认 py-spy 排除被识别为 idle 的线程；这些是栈样本占比，不是 Pod CPU 百分比，也不能据此取得调用次数。父节点宽度含子调用。没有 `--native` 时看不到完整的原生/内核执行细节，没有 `--gil` 时采样不只覆盖持有 GIL 的线程。30 秒 × 50 Hz 和 60 秒 × 30 Hz 是约 1,500 / 1,800 个采样时点，实际栈样本数还受线程数和过滤影响；两次采样应使用一致负载进行比较。

GitNexus 已执行 `node .gitnexus/run.cjs analyze --index-only` 刷新。MCP 仍返回目标不存在，转用本仓库 CLI context/query；确认 freshness 的 Runner、Subagent 调用以及 Span 的 `_flush_spans -> batch_create_spans -> execute_many` 链路。部分匿名调用返回空对象，snapshot/query_runtime 某些符号仍未被解析，execution-flow 索引也报告截断，因此使用源码补充确认，未把空调用集当作不存在调用。

## 一、get_skill_freshness_token

### 1. 实际算法与复杂度

入口：`src/swe/agents/skills_manager.py:335`。

当前步骤：

1. `skill_dir.exists()` 检查根目录。
2. `skill_dir.rglob("*")` 递归枚举全部目录项。
3. `sorted(...)` 将所有路径物化并排序。
4. 对每个路径执行 `is_file()`。
5. 对文件计算相对路径，检查是否包含忽略路径段。
6. 对未忽略文件再次执行 `stat()`。
7. 把相对路径、`mtime_ns`、大小送入 BLAKE2b。

Python 3.12 的 `Path.is_file()` 内部调用 `self.stat()`，与随后的 `path.stat()` 不共享结果。若有效文件数为 F，忽略文件数为 I，目录项中的目录数为 D，则显式元数据读取大致为 `1 + 2F + I + D`，递归实现还可能产生额外根目录检查或文件系统相关开销。

总成本包含目录枚举、metadata syscall、路径对象构造、排序、相对路径计算、编码和哈希。枚举与元数据读取近似 O(F+I+D)，排序为 O(N log N)，物化路径内存为 O(N)。因此“没有读取文件内容”只说明它比全内容哈希轻，并不表示检查为 O(1)。

忽略项定义于 `skills_manager.py:576`：`__pycache__`、`__MACOSX`、`.DS_Store`、`Thumbs.db`、`desktop.ini`。当前实现先遍历、排序并检查文件类型，随后才忽略。忽略目录下的全部文件仍然进入热路径。`.git`、`node_modules`、虚拟环境和业务输出目录不在忽略集合；若它们进入技能包，当前语义会将其作为有效内容处理，不能在优化中擅自新增忽略规则。

### 2. 调用次数放大与锁

普通、未修改技能、快照已缓存且 SESSION_START 未阻断的 Query 启动，源码可见三轮检查：

| 阶段 | 位置 | 工作 |
|---|---|---|
| 获取缓存快照 | `skill_runtime_snapshot.py:105` 的 `_fresh()` | 校验 manifest，再遍历缓存内全部技能树 |
| SESSION_START 后 | `query_runtime.py:248` 调用 `validate_workspace_skill_snapshot()` | `_filter_changed_skills()` 再检查全部快照技能 |
| Agent 构造前 | `query_runtime.py:478` 调用 `_snapshot_stat_is_current()` | 再遍历全部快照技能 |

这里只计算普通路径的下限，未计 session 中已确认技能的 freshness 刷新、技能确认回调、Subagent 捕获和快照缺失时的构建。首次构建会在每个 skill runtime snapshot 构建时计算 token，再在发布前计算一次 token；同时还做内容签名、安全扫描和 runtime profile 装配。变更、重试或最终检查不匹配会增加成本。`all()` 可在首次失配处短路；完全未变化的常见路径反而需要走完全部技能。

这些检查覆盖 snapshot 中全部 enabled skills，发生在后续按通道/选择技能过滤之前，因此一个请求只选用一个技能，并不等于只扫描一个技能。

`_cached_workspace_skill_snapshot()` 在模块级 `_LOCK` 内执行 `_fresh()`，整个全目录扫描期间持有这把全局 RLock。不同 workspace 的缓存读取、失效和发布也要用同一把锁；这会在并发下形成额外队头阻塞。workspace coordinator 另外提供同 workspace 的串行化，二者职责不同。调整全局锁时必须保留对缓存版本和发布竞态的复核。

`get_workspace_skill_snapshot_async()` 使用安全扫描线程池，后续 validation 使用 `asyncio.to_thread()`，能避免直接占用事件循环执行文件遍历，但不会减少总 CPU。Python 路径处理仍受 GIL 影响；盲目增加线程可能增加竞争。同样，`session_lifecycle.refresh_session_skill_freshness()` 中的 session entry 检查和 Runner 的确认技能回调会直接调用同步 token 方法，这些分支仍可在事件循环线程执行。

### 3. 本地隔离测量

环境为本机 Darwin、Python 3.12.12，热文件系统缓存、临时普通文件树，每项预热后取 7 次中位数；计数 `os.stat` 的一轮与计时分开，避免计数 wrapper 影响时间。数据不是 Linux 3.15 / Kubernetes 挂载盘压测。

| 有效文件 | 忽略文件 | 原实现 stat 次数 | 原实现 wall ms | 复用单次 stat ms | scandir + 剪枝，保留 Path ms | scandir + 剪枝 + 相对路径段 ms |
|---:|---:|---:|---:|---:|---:|---:|
| 100 | 0 | 203 | 3.27 | 3.03 | 3.06 | 0.43 |
| 1,000 | 0 | 2,012 | 33.49 | 30.26 | 31.48 | 4.22 |
| 5,000 | 0 | 10,052 | 163.33 | 147.70 | 151.19 | 22.83 |
| 100 | 10,000 | 10,204 | 297.50 | 283.52 | 3.59 | 0.42 |

CPU 时间与 wall 时间接近。当时的对照实现未纳入仓库，现已不可用，也未替换生产函数；上述四组树的 token 完全相同。实验说明：

- 复用 stat 单独带来约 8%–10% 的收益；不能预设把 syscall 数减半就会让整个方法快一倍。
- 只换为 scandir、仍然大量使用 Path，不足以消除 Python 路径计算成本。
- 递归剪枝对忽略项特别多的目录最有效。
- 基于相对路径段排序并编码、避免反复构造 Path，在有效文件多时也有明显收益。本机 5,000 文件约减少 86% 的检查耗时；这不是线上收益承诺。

测量没有覆盖符号链接、权限错误、并发修改和所有 Unicode 文件名情况；候选生产实现必须补充这些语义测试。

### 4. 优化顺序与一致性边界

优先做不改变检查时机的遍历优化：使用 `os.scandir()`，在递归前按现有忽略集合剪枝；复用 `DirEntry.stat()` 结果判断普通文件和生成元数据；避免无必要的 Path 对象与 `relative_to()`；只对参与 digest 的文件排序，保持现有相对路径的排序规则、分隔符、`surrogateescape` 与 `v2:` token 协议。

需要保留的语义包括：目录 mtime 不参与 token、忽略 artifact 不影响 token、任意有效文件删除/重命名能被发现、mtime/大小变化会改变 token、文件符号链接与目录符号链接的现有处理方式、文件消失和权限错误的处理。当前 token 仅是元数据变更探针；若内容被修改但大小和 mtime 被恢复，token 可能不变，不能把它当作内容密码学身份。

然后减少调用次数：让同一 Query 的检查结果在明确没有技能 mutation 的阶段复用，同时保留必要的 SESSION_START 后和最终 admission 校验。三轮检查对应不同变更窗口，不能只按“重复”把后两次删掉；需要验证 hooks 是否可改文件、装配阶段的读写边界和外部写入。目标可设为普通路径 1–2 轮完整检查，但这是待实现和验证的目标。

长期如果需要 O(1) 命中，应建立可信的 skill revision：受管理的写入主动增加版本，各 Pod / worker 能读取权威版本，外部文件变化另有检测机制。仅缓存 `skill_dir.stat()` 或只看 `SKILL.md` 无法发现深层文件原地修改；仅依赖 manifest 也漏掉未更新 manifest 的文件变更。TTL 可以降频，但会明确增加陈旧窗口，不能作为默认无语义变化的性能优化。文件监听需验证 Linux/挂载盘的事件支持、事件丢失恢复与跨 Pod 行为。

## 二、batch_create_spans

> 本节是驱动迁移前的 aiomysql 基线。当前 `src/swe/database/driver.py` 使用 `mysql.connector.aio`，`src/swe/tracing/store.py` 使用 prepared 多行写入，`_escape_args / escape_string` 不再位于该路径；本节只保留测量方法与结论边界。

### 1. CPU 分层

入口：`src/swe/tracing/store.py:451`。

```text
TraceManager._flush_spans
  -> TraceStore.batch_create_spans
       -> 构造每条 Span 的 23 字段 tuple
       -> json.dumps(tool_input)
       -> normalize_bbk_id_to_primary
       -> DatabaseConnection.execute_many
            -> aiomysql.Cursor.executemany
                 -> _do_execute_many
                      -> _escape_args / Connection.escape
                      -> PyMySQL converters.escape_string / str.translate
                      -> 格式化、UTF-8 编码、bytearray 拼接
                      -> execute（网络交互 / MySQL 写入）
```

普通属性读取、枚举转换、list append、tuple 构造均为每 Span 的固定成本；JSON 与 SQL 转义则随字符串和嵌套输入的总规模增长。Span 的 Pydantic 构造发生在 `emit_span()`，不应把它归为 `batch_create_spans()` 的自身成本。

本地安装的 aiomysql 0.3.2 会识别当前 INSERT 模板并走多行 INSERT 优化，已验证正则命中，因此不能预设 `executemany()` 正常情况下等于每行一条 SQL。驱动 `max_stmt_length` 为 1,024,000 字节；达到限制后会拆多条语句。生产依赖版本和实际 SQL 仍需对齐。

`async def` 不能使这些 CPU 工作自动并行或让出事件循环。参数准备阶段没有 await；驱动在发送一批之前同步完成字符串转义/SQL 拼接。当批次很大时，这段 CPU 会阻塞同一事件循环上的 SSE、其他请求和定时器。

### 2. payload 放大

`TracingConfig.max_output_length` 默认 500。`emit_span()` 调用的 `sanitize_dict()` 会对各字符串分别截断、递归处理字典和部分列表元素，却没有限制字段数、列表长度、嵌套深度或整个 JSON 的字节数。因此 200 个字段 × 每字段 500 字符完全可能保留为一个很大的输入。`sanitize_output=False` 时这项逐字符串截断也不发生；error 字段在此链路没有统一总长度限制。

`json.dumps()` 默认 `ensure_ascii=True`。中文字符如 `中` 变成六字符的 `\u4e2d`，后续 SQL 转义又处理反斜线。JSON、转义后的字符串、UTF-8 行数据和拼接后的整段 SQL 会形成多个表示，同时增加 CPU、内存峰值和传输字节。把 JSON 已编码一次不意味着 MySQL 驱动不再做第二层字符串转义。

### 3. 没有数据库等待的隔离实验

直接执行生产 `TraceStore.batch_create_spans()`，sink DB 只收集参数；随后调用真实 aiomysql cursor `executemany()`，仅替换最终网络 `execute()` 为计数 sink。Span 构建在计时外，BBK 使用有效值 110，各行输出固定 500 个 ASCII 字符。每项计时 7 次取中位数。该实验包含驱动编码/拼接，不包含连接池、网络、MySQL 执行或索引维护。

| Span 数 | 单条输入 | JSON 字符/Span | 参数准备 ms | 驱动编码 ms | SQL 总字节 | SQL 语句数 |
|---:|---|---:|---:|---:|---:|---:|
| 100 | 一个 500 字符 ASCII 字段 | 515 | 0.225 | 1.419 | 120,180 | 1 |
| 1,000 | 同上 | 515 | 2.508 | 14.644 | 1,199,670 | 2 |
| 100 | 200 × 500 ASCII 字符 | 102,690 | 20.863 | 128.298 | 10,421,570 | 12 |
| 100 | 200 × 500 中文字符 | 602,690 | 36.209 | 1,024.562 | 70,455,890 | 100 |

大中文输入中，cProfile 指向 `_escape_args -> escape_string -> str.translate` 为主要 CPU 子树。该构造负载用于验证成本机制，不能据此断定线上都有 200 个字段。

额外单次对照使用 `ensure_ascii=False, separators=(',', ':')`，同一中文数据仍能 JSON round-trip，SQL 总字节从约 70.46 MB 降到 30.39 MB，语句数从 100 降到 34，驱动编码约 703 ms。由于这是单次对照而非七次中位数，时间仅供趋势参考。即使减少 Unicode 转义，巨量输入仍然很贵；总 payload 控制通常比替换 JSON 库更直接。

### 4. 批次与请求耦合

`TraceManager._flush_spans()` 的触发源：

- `_flush_loop()`：默认每 5 秒。
- `emit_span()`：队列长度达到默认 batch_size=100 后直接 await flush。
- `end_trace()`：每次 trace 结束主动 flush，最多进行 3 次重试。
- `close()`：关闭时 flush。

`batch_size=100` 是触发阈值，不是单次上限；`_flush_spans()` 会复制并清空整个当前队列。积压或重试后可远大于 100。反过来，trace 结束可能提前发送远小于 100 的批次；单纯把 batch_size 调大不能消除这条路径。

队列属于 manager，`end_trace()` 排空的是整个 manager 队列而非只排当前 trace。因此一个请求结束也可能提前写入其他请求未结束的 Span，之后再 UPDATE。写入期间 `_pending_spans` 被保留，结束时间变化需要 `_update_spans_modified_during_flush()` 补 UPDATE，这是已有数据一致性机制，不能为性能直接删除。

队列锁只保护取队列和收尾，没有覆盖整个 flush；多个 flush 可在数据库 await 期间交错处理不同批次。没有必要仅凭这一点认定重复写入或数据损坏，但它表明当前并非唯一 writer 串行消费，连接池压力和小批次增多需要观察。

失败时逐条 `list.insert(0, span)` 重新入队，复杂度约为 O(B×Q+B²)，并会在下一次重试重复 JSON/SQL 编码。在数据库故障和队列积压同时发生时可能恶化。正常成功流量下这不是主因，应结合失败日志判断。

### 5. 优化顺序

先记录每批 Span 数、tool_input 编码后总字节及最大单条字节、按事件类型分布、实际 SQL 子批次数、flush 原因和次数；这些指标不要记录原始敏感 payload。

第一优先级是让用于观测的输入摘要具有总大小上限：同时限制容器规模与编码后总字节，保留可解析 JSON 和明确的截断标记；保持先脱敏再生成摘要。不能直接截断 JSON 字符串造成非法 JSON，也不能为提速绕过脱敏。这会改变追踪详情契约，需要明确摘要所需信息与测试。

在此基础上比较 `ensure_ascii=False` 和紧凑 JSON；验证 utf8mb4 连接、中文读写、查询端兼容和异常数据。缓存一次已脱敏序列化输入可减少重试编码，但需要保证 payload 不再变更；只优化 json.dumps 不能消除驱动的每字段转义。

按行数和字节数双重限制单批，在批次之间合理让出事件循环；这可控制延迟尖峰和内存，但不会凭空减少每字节编码成本。不要把“driver 自动拆 SQL”当作应用层的队列背压。

更大改造是唯一受控 writer + 有界队列 + flush barrier：普通 emit 入队，由 writer 合批；trace end 等待属于自己的确认点；保留 pending Span、写入时更新、失败重试、shutdown 排空和 source_id 隔离。它主要改善请求耦合与连接竞争，总 CPU 仍取决于 payload 和编码。仅把方法改为 create_task 或 to_thread 不是完整方案，aiomysql 的连接/协程也不能随意搬到其他线程。

`normalize_bbk_id_to_primary()` 正常为字符串清理和常数时间查表，不应优先微优化。但未知 BBK 会对每条 Span 输出 warning；若生产此日志大量重复，应单独确认来源和日志成本。

MySQL 的多个索引和大字段能增加数据库服务端写放大、连接持有时间与积压，但它们不是 py-spy 采集 SWE Python 进程时能直接测到的服务端 CPU。应另查实际表结构、执行/等待时间和连接池指标，不能仅凭 Python 火焰图要求删索引。

## 三、验证与验收

2026-10-16 补充：[Tracing 事件循环 CPU 与写入生命周期分析](tracing-loop-cpu-and-writer-design.md) 记录当前代码上的复测、in-flight 完成检查与取消缺口，以及数据库迁移暂停期间的单 writer、批次/队列预算和完成确认方案。累计驱动 CPU 时间不能直接视为一次连续 loop 阻塞；紧凑 JSON 的总 CPU 和最大连续占用应分别测量。本补充不恢复暂停的驱动迁移。

### 用户补充：主要热点为 _escape_args / escape_string

用户已确认火焰图的主要 Tracing 子节点是 `_escape_args / escape_string`。因此主优化目标应收敛到客户端参数转换与字符串转义；JSON 序列化属于上游输入放大因素，数据库等待不应作为这一 CPU 子树的解释。

本地 aiomysql 对 INSERT 使用文本协议：参数通过 `values % escape(arg, conn)` 插入 SQL，再经 `COM_QUERY` 发送。`%s` 是客户端参数化接口，不等于服务端 prepared statement / 二进制参数绑定。每行 23 个字段都经过 `_escape_args()`，字符串分支最终调用 PyMySQL `value.translate(_escape_table)`，对双引号、单引号、反斜线、换行等字符转义；合法 JSON 仍需作为 SQL 字符串继续转义。

进一步对真实 `escape_string()` 做独立基准，每组 9 轮、每轮 10 次，取单次 CPU 中位数：

| 输入 | 输入字符 | 转义后字符 | CPU ms |
|---|---:|---:|---:|
| 100,000 个普通 ASCII 字符 | 100,000 | 100,000 | 0.053 |
| 同长度，但首尾包含双引号 | 100,000 | 100,002 | 1.190 |
| 100,000 ASCII 字符的单字段 JSON | 100,012 | 100,016 | 1.080 |
| 100,000 中文字符，默认 JSON 编码 | 600,012 | 700,016 | 9.724 |
| 同一中文输入，UTF-8 紧凑 JSON | 100,011 | 100,015 | 6.472 |

字符数和字符组成都会影响转义成本；不能用纯 ASCII 无特殊字符的字符串基准估计 JSON 转义速度。`ensure_ascii=False` 对这个中文样本减少约三分之一转义 CPU，但没有消除 Unicode 字符处理，不能预期与表示长度同比例加速。

优先按字段统计转义前字符数和 UTF-8 字节数的累计值、最大值及分位数，重点比较 `tool_input`、`tool_output`、`error`；同时统计 spans/s，区分少数超大输入与大量正常小输入。当前 `emit_llm_input()` 只记录模型名和 token 等元数据，并未把完整 messages 填入 Span 的 tool_input，因此不能直接推断这是完整 LLM prompt 被转义。

针对这个已确认热点，优先级调整为：

1. 控制需要入库转义的总 payload，随后比较 UTF-8 紧凑 JSON；均保持脱敏和可解析摘要。
2. 如果 payload 已经很小且热点仍显著，基于相同参数集评估更快的转义实现/驱动；需要验证引号、反斜线、NUL、中文、SQL mode、行数和数据库错误语义。
3. 服务端 prepared statement 的二进制绑定可以避开 SQL 文本字符串转义，但会改变驱动/协议及批量策略；aiomysql 当前这条路径不支持通过简单开关获得这个效果，必须单独评估总吞吐。

增大 batch_size、扩大连接池、只替换 JSON 库或只缓存 JSON 结果，都不会直接消除每行每字段的 SQL 转义。独立 writer 可以改善请求延迟耦合，线程移动可以改变执行位置，但转义总 CPU 不会因此自动下降。不要手工绕过驱动 escape 或把用户输入直接拼成 SQL。

### 服务端 prepared statement 可行性补充

MySQL 服务端支持二进制 prepared statement，限制在当前 aiomysql 0.3.2 驱动：其 cursor 无 `prepared=True` 模式，连接查询使用 `COM_QUERY`，没有当前可用的 `COM_STMT_PREPARE / COM_STMT_EXECUTE` 实现。可以通过更换/增加支持该协议的驱动获得能力，无需改变 Span 表结构；不建议自行在 aiomysql 上实现完整二进制协议。

已核对 Oracle 官方 Connector/Python 仓库的异步代码：`mysql.connector.aio` 的连接支持 prepared cursor，`MySQLCursorPrepared.execute()` 调用 `cmd_stmt_prepare()` 和 `cmd_stmt_execute()`。这是可行候选，具体依赖版本应固定后验证。

重要批量差异：该 prepared cursor 的 `executemany()` 是循环调用 `execute()`，直接替换当前多行 INSERT 的 executemany 可能把一次批量请求变成逐行执行，且当前官方实现每次 execute 还有 statement reset。建议使用多行占位符 INSERT，例如 100 行构造 2,300 个占位符，把原来的 100 组参数展平，一次 prepared execute。只拼接可信固定列名和占位符，数据继续二进制绑定。

Prepared handle 属于具体数据库连接，不能跨池中不同连接复用；关闭 prepared cursor 会释放 statement。方案需要在连接上复用 statement，并按批次行数管理 SQL 形状及剩余批次，控制字节和参数数量。二进制绑定省去 SQL 字符串转义，但仍有 JSON 编码、UTF-8 编码、类型编码和网络成本，应与当前驱动在相同 payload 下测客户端 CPU、批次往返数与吞吐。

针对已确认的 `_escape_args / escape_string` 热点，这条路线值得作为直接优化候选进行 A/B，不要求先改变输入摘要契约。建议先限定在 tracing Span writer，避免一开始替换所有共享 DatabaseConnection 的事务、锁和查询行为。

核对来源：

- https://github.com/mysql/mysql-connector-python/blob/trunk/mysql-connector-python/lib/mysql/connector/aio/cursor.py
- https://github.com/mysql/mysql-connector-python/blob/trunk/mysql-connector-python/lib/mysql/connector/aio/connection.py

初始分析阶段未修改生产代码，未连接/写入 MySQL。后续独立 worktree 曾进行部分驱动迁移和离线协议验证，未完成真实数据库验收、未合并；当前按用户要求暂停。初始分析阶段的目标测试：

```text
tests/unit/agents/test_skill_freshness_token.py
tests/unit/tracing/test_store.py
tests/unit/tracing/test_data_isolation.py
60 passed

tests/unit/app/test_query_runtime_skill_diagnostics.py
tests/unit/app/test_runner_session_skill_freshness.py
23 passed
```

下一轮同负载采样建议分别获取：

```bash
py-spy record --pid 1 --duration 120 --rate 99 --native --format flamegraph --output swe-native.svg
py-spy record --pid 1 --duration 120 --rate 99 --gil --format flamegraph --output swe-gil.svg
```

分别看 freshness 下的 `rglob/sorted/relative_to/is_file/stat`，和 Span 下的 `json.dumps/encoder/execute_many/_escape_args/escape_string/translate`；同时取请求 P95、SSE/事件循环延迟、进程 CPU 秒和吞吐。不能只以某节点火焰图比例下降验收，因为其他路径变快/变慢也会改变分母。

Freshness 验收应覆盖修改、删除、重命名、被忽略文件变动、符号链接、权限错误、不同租户/工作区、hooks 装配期间变更、多个 Pod 外部写入，记录每 Query 的扫描次数、stat 次数、文件数和锁等待。

Tracing 验收应覆盖 source_id 隔离、中文与嵌套输入、摘要截断、部分写入、重试/唯一键幂等、INSERT 期间结束 Span、并发 end_trace、shutdown，记录 spans/s、bytes/s、平均/P95 批次大小、队列峰值和 DB 等待。

如需估算收益，应使用同一 CPU 口径下不重叠的独立热点比例。例：热点分别占 15% 和 25%，假定全部消除，对相同 CPU 工作量的理论加速上限为 `1 / (1 - 0.15 - 0.25) ≈ 1.67`，并不代表包含 LLM 网络等待的端到端耗时也有这一提升。
