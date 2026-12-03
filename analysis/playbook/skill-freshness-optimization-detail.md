# Skill freshness 详细分析与优化方案

分析日期：2026-10-10；决策更新：2026-10-11。代码基线：`b3bcc2200cdbc9ac4f81e2b3fcea6268c6ccb4bf`。

状态：已实施并完成专项验证；业务代码已分步提交，待最终发布。本文细化 [性能优化方案表](performance-optimization-plan.md) 中 F1–F3；历史基准见 [原始性能分析](skill-freshness-and-span-write-performance.md)。

## 设计访谈决策记录（2026-10-11）

已确认：目标是减少技能 freshness 的磁盘检查；用户接受缓存有效期内判断陈旧，过期后才失效。首轮不包含基础 system prompt 文件缓存，不缓存整个技能包。

grill-with-docs 逐项决策已确认（Q9 以最后一次回答的 3 分钟为准）：

| 决策 | 当前建议 | 状态 |
|---|---|---|
| 固定有效期 | 10 分钟，命中不续期 | 已确认 |
| freshness 范围 | Workspace 装配、Session 已确认技能比较和确认记录三处统一复用缓存 token | 已确认 |
| 安全扫描 | 取消运行时扫描；保留安装、导入、修改时扫描 | 已确认 |
| 受管理写入 | 不新增当前进程主动失效机制；按过期判断 | 已确认 |
| 到期刷新失败 | 本轮不装配未能确认的 Workspace Skills；普通对话继续 | 已确认 |
| Query 跨过期点 | 固定使用启动时取得的快照；过期只影响后续 Query | 已确认 |
| 到期刷新 | 先检查 manifest/token，未变复用，变化重建 | 已确认 |
| 整体失败重试 | 冷却 30 秒；期间不服务过期旧技能 | 已确认 |
| 部分失败重试 | 保留本次确认成功的技能，排除失败技能；3 分钟后由下一 Query 重试 | 已确认 |

已同步 `CONTEXT.md` 与 ADR-0031 的观察窗口、Query 固定快照、完整/部分刷新失败契约。600/30/180 秒分别为成功有效期、整体失败冷却、部分失败重试周期，不能混用。用户已确认完整方案，后续可据此进入实施阶段。

## 1. 推荐决策

2026-10-11 用户明确接受一定的 freshness 判断失误，要求持续使用缓存直到过期失效。因此推荐改为 **固定 TTL 的 workspace 快照缓存**。下文第 2–7 节保留原有严格检查条件下的源码分析和候选方案；其中“保留三轮检查”“TTL 不作为首轮”的建议由本节替代，扫描算法优化降为到期路径的后续候选。

### 1.1 TTL 缓存契约

- 缓存记录快照和单调时钟截止时间 `expires_at`，时间信息属于进程缓存条目，不持久化到 Session。TTL 固定为 **10 分钟（600 秒）**，已获用户确认。
- TTL 从成功构建或成功完成一次完整 freshness 验证后开始计时。命中不得续期，否则高流量 workspace 可能永远不检查变化。
- 有效期内直接返回内存快照，不检查 manifest、不计算目录 token。Query 启动取得快照后固定使用；post-SESSION_START、final、Session 比较和确认记录均使用该快照，执行途中不因 TTL 到期重新获取。
- 缓存缺失或到期时，由该 workspace 的一个刷新任务完成检查，其余请求等待同一结果；扫描在事件循环外执行，不持有全局缓存锁。manifest/token 全部未变则复用快照并设置新的截止时间；失配则 reconcile、计算内容签名、解析并重建，不做运行时安全扫描。
- 整体刷新失败后普通对话继续、不装配未能确认技能；以失败完成时间设置 30 秒冷却，期间不重试、不服务过期旧技能。冷却后下一次新 Query 触发重试。合法的空技能集合与刷新失败必须区分，前者可正常缓存 600 秒。
- 部分刷新失败时发布只包含本次已确认技能的部分快照，记录失败技能集合；以刷新完成时间设置 180 秒重试截止。期间新 Query 使用这个部分快照，不用旧版本补齐失败技能；截止后下一 Query 重试。全部成功才恢复 600 秒有效期，持续部分失败则再次等待 180 秒。
- 不新增技能/manifest 写入主动失效机制；当前进程、其他 Pod 和人工修改均允许等待 TTL。现有 reconcile 中的 invalidate 须区分刷新内部与外部调用，避免普通管理读取意外绕过 TTL。
- 失效、刷新与发布需保留 workspace coordinator，并复核缓存身份/失效序号，防止刷新结果覆盖更新后的状态。

这是固定的陈旧窗口，不是随机错误概率：外部写入若恰好发生在验证之后，后续请求可能在接近一个 TTL 内继续使用旧解析结果。长时间运行的 Query 可能继续持有旧快照超过 TTL；TTL 限制的是后续获取/验证缓存的时间，不承诺立即替换运行中的 Agent。

### 1.2 范围与实际 IO

首轮处理 workspace snapshot 的缓存命中及 Query 装配中重复的元数据 freshness 检查。有效期内这些路径目标为 **零 manifest stat、零目录 freshness 扫描**。

Session 已确认技能比较与确认回调也复用缓存 token，已确认。“确认时刻实时扫描 token”的既有测试改为保存当前缓存观察到的 token；缺失、撤回和目录切换从统一快照判断，避免继续读取 manifest 或递归探测。

取消运行时快照构建的安全扫描；保留安装、导入、修改技能时的扫描。内容签名、hooks 加载、Subagent 复制校验另有职责，“安全扫描”不等同于所有 hash 检查。TTL 命中也不等于技能执行零磁盘 IO：正文、脚本与资源仍读磁盘，可能出现旧 metadata/profile 配合新内容；独立内容身份检查仍可能剔除或拒绝变化技能。

### 1.3 首轮验收

1. 固定时钟测试证明 TTL 内多次获取不调用 manifest stat/token，命中不续期，到期触发一次刷新。
2. 管理接口和外部修改在 TTL 内复用旧结果，到期后检测，不新增主动失效。
3. 同 workspace 并发到期只执行一次刷新；不同 workspace 不被全局锁上的扫描阻塞；刷新失败不无限服务旧缓存。
4. post-SESSION_START/final 检查遵循同一策略；manifest 改动和技能内容改动在到期刷新时正确处理，不能由内容相等掩盖 disabled/channel/config 变化。
5. 统计每分钟/每 Query freshness 调用数、到期刷新耗时、CPU、事件循环延迟。以实际扫描次数减少验收，而非只看 TTL 缓存命中率。
6. Query 跨过期点及刷新并发时仍固定原快照；刷新失败冷却期间零重试，30 秒边界允许下一 Query 重试；合法空快照不误判失败。
7. 冷启动、命中、过期重建均不调用安全扫描；安装、导入、修改入口仍调用。
8. A/B 成功、C 失败时，仅 A/B 可用；180 秒前无刷新，180 秒后下一 Query 能重新尝试 C。失败技能不被误当作确定撤回；合法 disabled/deleted 与暂时不可确认分别处理。

### 1.4 实施划分（方案，尚未执行）

**缓存层**：`skill_runtime_snapshot.py` 将 snapshot 与 TTL/冷却状态分开，使用 `time.monotonic()`。缓存条目记录快照、刷新结果类别、下次检查时间及未确认技能集合；不改 Session 持久化格式。热路径直接返回成功/部分成功条目或整体失败的无技能结果，截止前不提交线程任务；冷路径在 workspace coordinator 下二次检查，避免多个并发请求重复刷新。全局锁只保护读取和发布，不覆盖磁盘工作。等待请求取消不取消公共刷新，不让迟到的旧刷新覆盖新结果。

**Query 层**：`build_query_runtime_inputs()` 是一次新 Query 的获取入口。post-SESSION_START/final 不再执行递归 freshness 校验；技能选择、Agent 注册、Session 比较和确认记录使用同一快照和其中目录/token。保留现有 hooks/读取归属的独立内容签名校验；不把 TTL 加到低层 `get_skill_freshness_token()`，避免改变 Subagent 诊断和复制行为。

**Session 层**：给 Session freshness 比较与确认记录提供当前 Query 快照；移除这些分支的重新 resolve manifest、exists 和 token 扫描。持久化仍保持 Session Skill Snapshot 的原字段结构。目录切换、撤回和变化提示依据缓存观察；下一次刷新中确认的技能可以观察新状态。失败缺席不作为确定撤回：整体失败保留既有关联记录，部分失败保留失败技能记录；本次确认成功的技能照常比较、更新，已由可读取 manifest 确认禁用/删除的技能按撤回处理。

**刷新结果**：当前 builder 捕获单技能异常后仅返回字典，会丢失失败信息，必须额外返回未确认技能集合；manifest 读取失败不能发布为正常空快照。对部分成功条目的下一次刷新必须重新尝试未确认技能，不能只检查 A/B token 就误判整个 workspace 未变。本轮先保留 workspace 级刷新，不增加每技能独立 TTL 或复杂增量重建；收集成功项与失败项后统一发布部分结果。

捕获过程中持续变化的技能也属于未确认项：保留有界重试，重试后仍不稳定则排除并记录失败，不发布为 600 秒成功结果。能够读取的 manifest 所声明的禁用/删除是正常状态；读取或构建异常是暂时不可确认。到期无需后台计时任务，均由后续新 Query 懒触发。

**扫描与失效层**：从 runtime snapshot 构建移除 `_skill_scan_allows_snapshot()` 的调用，保留写入扫描入口。将异步刷新与 security scanner executor 解耦，采用现有通用工作线程能力。调整 reconcile 的缓存失效副作用，使普通管理操作不会打破固定有效期；不新增广播、数据库 revision、文件监听或主动热刷新。

**验证顺序**：先做固定时钟/IO 调用计数、并发刷新/冷却测试，再运行 snapshot、query boundaries、session freshness、hook、Subagent 相关回归。将既有“确认时刻实时 token”测试改为固定快照 token，并添加到期后变化被发现的测试。到期路径沿用原 token 协议，scandir 优化本轮不实施。

首轮保持固定常量 600/30/180 秒，不增加 Console 配置项或租户级策略。监控只记录成功/部分成功/失败、命中、刷新、冷却次数和耗时/技能数，不记录内容。本轮已实现并提交；发布仍按项目流程执行。

### 1.5 状态与实施任务

| 状态 | 新 Query 取得的技能 | 下一次检查 | 到期动作 |
|---|---|---|---|
| 完整成功 | 当前已确认快照，允许合法空集合 | 完成后 600 秒 | manifest/token 未变续期，变化重建 |
| 部分成功 | 本次已确认技能子集 | 完成后 180 秒 | 重新尝试未确认技能并刷新 workspace |
| 整体失败 | 不装配 Workspace Skills | 失败后 30 秒 | 重试 workspace 刷新 |
| 刷新中 | 等待同一 workspace 刷新结果 | 不另起刷新 | 按上述结果发布 |

实施顺序：

1. 改缓存条目和刷新结果契约，区分 600/180/30 秒状态，保留同 workspace 协调与跨 workspace 并发。
2. 移除运行时安全扫描并解耦扫描线程池；保留安装/导入/修改扫描。
3. Query 只在启动获取一次快照，后续装配复用；调整 reconcile 失效副作用。
4. Session 比较/确认记录复用 Query token，并区分确定撤回与刷新失败缺席。
5. 完成时钟边界、调用计数、并发、部分失败、Query 跨过期点测试和相关子系统回归，再按实际部署挂载采集性能。

成功标准是缓存有效期内三处不递归计算 freshness token、没有运行时安全扫描、到期正确更新 manifest/技能、600/180/30 秒边界及失败降级符合决策。业务实现前按仓库规定重新执行 GitNexus impact；历史 `get_skill_freshness_token` HIGH 风险结论不能代替新改动的影响分析。

### 1.6 原严格检查方案（历史备选）

建议拆分实施：

| 顺序 | 工作 | 范围与收益 | 前置条件 |
|---|---|---|---|
| 1 | F1：单次扫描优化 | scandir、普通有效文件单次 stat、路径段排序、减少 Path 分配及目录重复枚举；保持 v2 token | 静态树新旧 token 相等；错误与链接行为对照 |
| 2 | F2a：扫描移出全局锁 | 保留 workspace coordinator；全局锁只读取/复核缓存对象和发布 | 失效与并发缓存命中测试 |
| 3 | F2b：最终检查合并 | 合并最终 stat 探针与失配后的内容过滤，减少变更路径的二次探测 | 明确 manifest 变更的处理；保留最终 admission |
| 4 | F2c：会话分支移出事件循环 | 会话刷新和确认时 token 扫描在线程执行 | 保留确认时刻语义、上下文与取消行为 |
| 5 | 按数据决定进一步工作 | 每技能增量重建、减少检查边界、immutable revision | 先证明仍是热点，另行设计一致性契约 |

忽略目录提前剪枝具有较大收益，但它与“忽略路径上的所有异常也完全相同”存在冲突，见第 4 节。原表的“保留权限错误行为”应先明确适用范围，不能仅以静态树 token 一致宣布兼容。

## 2. 当前数据流与调用成本

### 2.1 三种身份不能混用

| 字段/对象 | 位置 | 用途 | 局限 |
|---|---|---|---|
| `freshness_token` | `skills_manager.py:335` | 对相对文件路径、mtime_ns、size 做 BLAKE2b 摘要，快速探测元数据变化 | 不读取内容；等长修改并恢复 mtime 可以不变 |
| `content_signature` | `skills_manager.py:589` | 对有效文件路径和完整内容计算 SHA-256，检查内容身份 | 读取完整树；token 相等不能代替此校验 |
| `WorkspaceSkillSnapshot.generation` | `skill_runtime_snapshot.py:36`、`:287` | 进程内快照发布序号 | 失效只 pop 缓存，不增加 generation；不是权威磁盘 revision |

manifest 的 `ManifestStat(mtime_ns, size, inode)` 只描述 `skill.json`；它不能发现未更新 manifest 的脚本、资源等修改。目录 mtime 也不能发现深层文件原地写入。

### 2.2 普通 Query 启动路径

```text
build_query_runtime_inputs
  -> get_workspace_skill_snapshot_async
       -> workspace coordinator
       -> _cached_workspace_skill_snapshot
            -> _fresh: manifest stat + 每个缓存技能 token       [第 1 轮]
select_runtime_context_directives
  -> 使用快照生成技能指令和上下文引用
complete_runtime_activation
  -> await SESSION_START
  -> validate_workspace_skill_snapshot
       -> _filter_changed_skills: 每个快照技能 token            [第 2 轮]
            -> 失配时 _build_signature；内容变化则剔除
  -> load_selected_skill_hooks
       -> 每个显式选择的技能 _build_signature                  [额外内容读取]
       -> 读取 hooks 配置
finalize_query_runtime
  -> _snapshot_stat_is_current: manifest stat + 全技能 token    [第 3 轮]
       -> 失配时 validate_workspace_skill_snapshot              [可能再扫描]
  -> 清理被剔除技能的 directives/hooks
  -> 创建 Agent
```

源码入口：`query_runtime.py:36/212/282/325/450`，`runner.py:5068`。

此计数针对启用 Workspace Skills、缓存命中、技能未变、SESSION_START 未阻断的路径。每轮包含 snapshot 内全部技能；通道筛选和显式选择一个技能不会缩小前述检查范围，Agent 仍可注册其他有效技能。

三个时间点分别覆盖缓存捕获、SESSION_START 执行、hooks 装配前后的不同窗口。`load_selected_skill_hooks()` 中的 `_build_signature()` 是完整内容检查，不属于“token 的一次廉价检查”，也不能仅凭 token 相等就取消。

会话已有确认技能时，`query_attempt.py:385 -> session_lifecycle.py:382 -> runner.py:2121` 还会重新计算对应技能 token。确认回调 `runner.py:4775` 会在确认时再次计算。Subagent 的 `launch_snapshot.py:29` 和 `session_dependencies.py:164` 也使用相同 token 函数，但前者另有源目录、目标复制目录的内容签名及拒绝符号链接机制，应继续保留。

### 2.3 缓存命中和失配路径

缓存避免的是 manifest reconcile、内容摘要、安全扫描、metadata/profile 重建，**没有避免全树元数据扫描**。

一项技能 token 失配，`get_workspace_skill_snapshot()` 会 reconcile 并重建全部 enabled skills，而非仅重建失配技能。构建每项技能时计算内容签名和 token、运行安全扫描并构造 runtime profile，发布前又校验 token。频繁变化的小技能可能放大全工作区重建成本。

`_filter_changed_skills()` 对 metadata-only touch 更新返回快照的 token，但没有直接替换 `_CACHE`；这一行为应与“缓存读命中失配后全量重建”区分。原有测试只保证对已经更新的返回快照再次验证不重复 hash，不能证明共享缓存也已更新。

## 3. 单次扫描为何昂贵

当前顺序是：根目录 exists → 全树 rglob → 所有路径 sorted → is_file → relative_to → 忽略过滤 → stat → 编码/hash。

若有效文件 F、忽略文件 I、目录 D，显式元数据访问约为 `1 + 2F + I + D`，另有 pathlib 递归入口检查。有效普通文件在 `is_file()` 和随后的 `stat()` 两次取元数据。

本地 Python 3.12 的 `rglob("*")` 同时使用递归目录 walk 和 wildcard selector，各自枚举目录。两个文件加一个子目录的隔离探针记录 **7 次 os.stat 调用、4 次 os.scandir 调用**；即两层目录各被枚举两次。该细节依赖 Python 实现，不能对所有支持版本直接套用。

成本包括 O(F+I+D) 枚举/元数据查询、O(N log N) 全路径排序、O(N) 路径物化，以及 Path 比较、relative_to、路径段集合构造、编码和 hash。仅把 stat 数减半不会使整个函数快一倍。

### 3.1 本轮复测

macOS、Python 3.12.12、临时普通文件树、热文件系统缓存。复用历史隔离脚本，每项预热后测 7 次中位数。两轮输出范围如下，候选算法未进入业务代码：

| 有效文件 | 忽略文件 | 原实现 os.stat 次数 | 原实现 wall ms | scandir + 路径段 wall ms |
|---:|---:|---:|---:|---:|
| 100 | 0 | 203 | 3.15–3.56 | 0.40–0.54 |
| 1,000 | 0 | 2,012 | 31.58–36.95 | 3.90–5.07 |
| 5,000 | 0 | 10,052 | 164.05–178.05 | 21.46–28.03 |
| 100 | 10,000 | 10,204 | 296.74–318.71 | 0.39–0.53 |

候选算法在这些无异常样本上 token 一致。单次 stat 或保留大量 Path 操作的 scandir 候选只有较小收益；路径段表示和忽略目录剪枝才带来显著差异。最后一行的收益主要来自不进入忽略目录。

这些数字没有覆盖真实 Linux/Kubernetes 挂载盘。`os.stat` monkeypatch 也不能统计 `DirEntry.stat()` 的底层系统调用；新算法 syscall 验收应使用部署环境系统跟踪工具，不能拿 Python wrapper 的零次调用当作零 syscall。

## 4. F1：推荐算法与兼容性约束

### 4.1 算法结构

1. 保留缺失根目录的 `v2:missing`。现有普通文件根目录返回空树 digest，不能变成异常；根目录本身为目录符号链接时继续扫描目标。
2. 使用 scandir 遍历普通目录；对内部目录判断使用 `follow_symlinks=False`，不递归内部目录链接。用显式待处理目录栈，并在处理子目录前关闭父目录 scandir，避免目录深度增加时持有大量文件描述符。
3. 相对路径以 `tuple[str, ...]` 保存。有效普通文件取一次 stat，同时以 `stat.S_ISREG(st_mode)` 判断类型并读取 mtime_ns/size。目录类型判断可用 DirEntry 的 d_type 缓存；特殊挂载盘是否额外 stat 由实测决定。
4. 文件链接应跟随目标读取普通文件类型及元数据；断链跳过，FIFO/socket 等不参与 token。
5. 保存 `(relative_parts, mtime_ns, size)`，只排序参与 digest 的有效文件。不要保留所有 DirEntry 到扫描末尾，也不要反复构造完整 Path。
6. 以路径段 tuple 排序；按 `/` 拼接，使用 `utf-8/surrogateescape`。保持 digest_size=16、前缀 `skill-freshness-v2\0`、每字段后的 NUL、十进制时间/大小及 `v2:` 返回前缀。

复杂度仍是全树探测加 O(F log F) 有效文件排序，不能称为 O(1) 缓存命中。

### 4.2 排序的具体陷阱

Linux/macOS 下同根 Path 比较按路径段进行。实测两个有效文件：

```text
sorted(Path):       a/z, a.txt
sorted("a/z", ...): a.txt, a/z
```

因此不能使用完整 POSIX 路径字符串排序。tuple 路径段排序可匹配目标 POSIX 平台规则；若未来支持 Windows，应另测大小写折叠和路径 flavor，不承诺跨平台同一个 digest。

### 4.3 异常行为不能用统一 except OSError 替代

当前 Python 3.12 实现的实际行为：

| 错误位置 | 现有行为 | 方案要求 |
|---|---|---|
| 根 exists 遇缺失/断链等可忽略错误 | `v2:missing` | 保持 |
| rglob 内目录 scandir 打开失败 | 通常跳过该目录 | 按部署 Python 版本核对，避免无意变成全 Query 失败 |
| `is_file()` stat 遇缺失、ENOTDIR、ELOOP 等 pathlib 可忽略错误 | 跳过 | 保持适用平台的 errno 分类 |
| `is_file()` stat 遇 PermissionError | 抛出 | 有效路径不能无条件吞掉错误、继续返回看似完整的 token |
| 通过 is_file 后第二次 stat 失败 | 捕获 OSError 后跳过 | 单次 stat 消除这个阶段，需明确并发删除/权限变化时的容忍策略 |

本轮注入探针确认：同一有效文件第一次类型检查 PermissionError 会抛出，第二次 stat PermissionError 会被跳过。

提前剪枝还会跳过忽略树原本执行的 `is_file()`，因此可能不再暴露其中的 PermissionError。严格保留所有路径上错误的观察序列，就不能同时完全避免进入忽略树。建议把 F1 分为两个可独立验收的部分：

- F1a：减少 Path 操作、重复目录枚举和有效文件重复 stat；按现有类别处理有效路径错误，暂保留忽略树的兼容遍历。
- F1b：按现有五项集合提前剪枝；明确“忽略内容及其访问错误不影响 token”的契约后实施。若要求错误可观察性也完全兼容，则保持 F1a，不把异常行为变化包装成纯性能优化。

F1b 不扩展忽略集合。`.git`、`node_modules` 和用户输出文件在当前协议中是有效内容。

### 4.4 并发扫描的边界

现有实现先枚举/排序、后读取元数据；候选扫描同时采集元数据再排序，观察时刻会改变。不能要求并发写树下每次 token 都与旧实现逐次一致。应保证稳定树完全一致、文件消失可处理、后续稳定扫描可发现修改，并保留上层捕获/最终验证边界。

两种实现都不是原子文件系统快照。内容等长修改并恢复 mtime 的不可见性，本轮已复现；新增 ctime/inode 会改变 v2 协议，只能另行设计版本，且仍不能替代内容检查。

## 5. F2：先优化锁与变更路径，谨慎减少校验轮数

### 5.1 F2a：全局锁仅保护缓存状态

当前 `skill_runtime_snapshot.py:138` 在 `_LOCK` 内调用 `_fresh()`，完整扫描期间不同 workspace 的缓存读取、失效、发布乃至获取 coordinator 都会等待。

最小改动只调整缓存命中入口：

```text
持有该 workspace coordinator
  -> 短持有 _LOCK，读取 previous
  -> 释放 _LOCK，执行 _fresh(previous, manifest_path)
  -> 短持有 _LOCK，确认 _CACHE[workspace] 仍是同一个 previous
  -> 仍一致且 fresh 才返回；已失效/替换则走未命中路径
```

保留同 workspace coordinator，不并行执行本地 reconcile 和受管理技能写入。不在持有 `_LOCK` 时等待 workspace coordinator，避免锁序反转。失败时不能把 previous 重新塞回缓存覆盖新状态。

如果后续进一步把构建移出 coordinator 或引入异步发布，才需要 workspace invalidation epoch：失效时增加 epoch，捕获与发布复核，避免缓存先空后空的 ABA。现有 generation 只在发布递增，不能承担这项职责。首轮缓存命中优化无需引入整套新版本系统。

这项改变主要降低跨 workspace 阻塞；扫描 CPU 和同 workspace 串行等待仍然存在，也仍受 GIL/文件系统影响。线程池扩大不是默认优化。

### 5.2 F2b：合并最终探针与 fallback

最终 `_snapshot_stat_is_current()` 在文件失配时返回布尔值，丢弃刚算出的 token；随后 `_filter_changed_skills()` 重新扫描。建议最终阶段一次遍历，未变保留、失配才计算签名；本阶段的 token 结果只在同一次连续校验内消费，不跨 SESSION_START 或 hooks 装配复用。

不默认全量缓存所有扫描结果：`all()` 在首个失配处短路，且处理多个技能时也存在时间差。应测量变更路径究竟减少多少访问，再决定记录已观察的部分结果或直接统一最终验证函数。

**manifest 处理必须独立。** 当前 `_snapshot_stat_is_current()` 检查 manifest，`_filter_changed_skills()` 却只检查文件内容。本轮最小探针中仅把 enabled 从 true 改成 false，文件未变，结果为：

```text
final_stat_current = false
fallback_keeps_disabled_skill = true
```

说明现有 fallback 不是“读取当前启用配置”。合并检查时应区分 `manifest_changed` 和 `skill_content_changed`，不能把内容相等当成 manifest 仍有效。建议作为独立一致性修复项：manifest 变化时重新核对 enabled/channel/config，与本轮原快照取交集；不要未经新的安全扫描和 hook 装配直接加入新技能。异常仍按最终阶段现有 fail-closed 策略处理。此项会改变并发配置修改下的行为，需独立回归，不混入 F1。

### 5.3 F2c：会话与确认分支

`refresh_session_skill_freshness()` 是 async，但内部 `_refresh_session_skill_snapshot_entries()` 是同步扫描；确认回调也直接调用同步 token。建议把批量刷新计算交给 `asyncio.to_thread()`，结果返回后由事件循环应用 next_snapshot；确认回调只把 token 计算移出事件循环，然后更新 pending map。

不要直接用 Query 初始快照的 token 填确认记录。已有 `test_declared_skill_start_persists_confirmation_time_token` 明确要求确认期间文件修改后保存新 token。线程任务取消后可能仍执行，线程内不应写共享 pending map；先计算后在循环内更新。

线程移动改善事件循环延迟，不直接降低总 CPU。F1 完成后应观察这些分支是否还需要改动。

### 5.4 暂不删除三轮边界

| 拟删除的检查 | 无法仅凭本地无写入排除的变化 | 当前建议 |
|---|---|---|
| 缓存命中检查 | 上一 Query 到本 Query 之间的外部文件修改 | 保留 |
| SESSION_START 后检查 | hook 命令/HTTP 服务执行期间写文件，其他 Pod 修改 | 保留；若未来将检查移到消费点，另行证明指令及 hook 清理行为 |
| Agent 构造前检查 | hooks 内容读取、装配和 await 期间变更 | 保留 |
| 确认时检查 | 初始捕获到实际确认技能之间的修改 | 保留确认时刻语义 |

选择技能的内容签名、read_file 技能归属校验、Subagent 复制校验是不同安全/一致性边界，本轮不取消。要减少普通路径完整轮数，优先设计检查位置或不可变技能消费方式，而非给任意阶段加“已检查”布尔标记。

## 6. F3：长期 O(1) 的可行路线

| 方案 | 优点 | 代价/适用边界 |
|---|---|---|
| 优化后递归探测 | 保留发现外部写入的现有模式；最小范围 | 仍随文件数增长，推荐首轮 |
| TTL / 文件监听 | 可以减少部分扫描 | TTL 引入陈旧窗口；监听须验证挂载盘、丢事件恢复和跨 Pod，不能保证纯无语义变化 |
| 权威 revision + 不可变技能版本 | 读 manifest/revision 后复用已验证内容；Query 消费固定版本 | 改造写入、发布、回收和执行路径；外部原地修改必须禁止或有权威检测 |

如实际挂载方式允许，长期更适合“新版本写暂存目录 → 完成签名/扫描 → 发布不可变版本 → 原子更新权威 manifest/revision → Query 固定版本路径”。跨 Pod 共享 revision 只是必要条件；目录可继续被外部原地改写时，revision 未变仍不能证明内容未变。

不因本任务引入数据库表、监听服务或全局 TTL。先测 F1/F2a 后热点剩余成本，再决定是否值得改变技能存储和执行模型。

## 7. 验收与交付拆分

### 7.1 F1 必需对照测试

- 固定/随机树：有效文件内容、时间、大小、新增/删除/重命名、空目录、五项忽略路径、用户 dotfiles、`.git/node_modules`、Unicode/空格/换行/无效 UTF-8 文件名。
- 排序：`a/z` 与 `a.txt`、嵌套路径、特殊字符；静态树全部 token 精确相等。
- 链接/类型：根目录链接、内部文件链接、内部目录链接、断链、链接循环、普通文件根、缺失根、FIFO/socket。
- 错误/竞争：scandir 打开/迭代失败、有效文件 PermissionError、扫描中删除/改名/替换；分别验证 F1a/F1b 的已确定异常契约。
- 项目支持 Python `>=3.10,<3.14`；至少覆盖实际部署版本，路径和异常行为有差异时补对应版本测试。

随机树对照只能验证静态输入，不能代替并发时序测试。不要在 pytest 中硬编码耗时阈值，避免文件系统噪声造成失败。

### 7.2 F2 时序测试

- workspace A 阻塞扫描时，B 的缓存读取/失效/发布不被全局锁阻塞；用线程 Event 验证锁时序。
- 同 workspace 受管理写入与扫描仍串行；扫描期间失效不得返回已被移除的缓存对象。
- SESSION_START 改脚本/hooks、hooks 装配期间修改、最终校验失配时移除指令与 hook。
- manifest disabled/channel/config 变化与文件内容变化分别验证；不能只测 content_signature。
- 确认时修改技能仍存新 token；已确认会话变化提示、撤回、目录切换保持行为。
- 租户/workspace 相同技能名不串用；主 Agent 和 Subagent 边界保持。

### 7.3 性能指标

按 `capture/post_session_start/final/session_refresh/confirmation/subagent` 区分阶段，记录 token 调用数、有效文件数、目录数、忽略项数、scan wall/CPU、signature bytes/time、cache hit/miss、coordinator/global lock wait、线程池等待。控制采样和日志量，避免逐文件日志以及原始内容记录。

同负载、相同技能树、相同挂载方式比较进程 CPU 秒、吞吐、Query P50/P95、事件循环延迟及锁等待。短期扫描轮数可以保持不变，以单轮耗时和跨 workspace 等待下降验收；不能只以火焰图节点比例下降或候选本机倍数验收。

### 7.4 本轮完成的验证与未完成项

已运行项目虚拟环境测试：

```text
tests/unit/agents/test_skill_freshness_token.py
tests/unit/agents/test_skill_manifest_runtime_cache.py
tests/unit/app/test_query_runtime_skill_diagnostics.py
tests/unit/app/test_runner_session_skill_freshness.py
tests/unit/app/test_runner_query_boundaries.py
64 passed in 2.27s
```

测试为当前实现基线，不是候选优化实现验收。token 文件目前只有 3 项测试；runtime cache 测试覆盖复用、内容变化、本地串行化、故障、metadata touch 和隔离，尚不能证明前述全部异常/链接/并发边界。

当时的隔离语义探针未纳入仓库，现已不可用；它曾用于验证实际函数的排序、链接、特殊文件、错误分类、mtime 恢复，以及 manifest fallback 行为。为避免独立脚本缺少测试环境提供的 `trace_sdk` 导入，最终 stat 检查函数采用源码 AST 提取，内部相对导入仍调用真实 skills/snapshot 模块。未模拟完整 Query 或线上部署。

GitNexus 绑定本工作区（仓库根）（CoPaw），索引提交与 HEAD 一致。`get_skill_freshness_token` upstream impact 为 **HIGH**，10 个直接调用方、3 层共 23 个受影响符号，覆盖 Agents/Runner/Subagents。该调用结果没有提供对应 execution processes；一个失效链路 context 虽给出 process 名称，其 resource 查询返回 not found，故上文 Query 顺序以源码核对为准，不把流程列表为空当作无影响。

首个业务改动建议限定 F1a；异常契约明确后加 F1b；F2a 单独提交；最终验证合并和 manifest 一致性修复独立评审。尚未运行 Linux 挂载盘基准、完整新旧算法随机对照或优化实现回归，本文不表示优化已交付。
