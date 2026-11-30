## Context

Scheduler 负责共享模型池容量、领取和派发，SWE 负责执行，Monitor 从共库读批次。当前新版派发在 `ManagedRecoveryWorker._dispatch_scope()` 取固定大小的候选页，再逐条调用 `ExecutionDispatcher`。旧队列通过 `legacy_available_capacity()` 先给可派发的新版候选让位。若只在领取时拒绝超额请求，同一父任务的积压可以占满候选页，两条队列都可能错过池内空位。

沿用 [Worker 占用定义](../../../scheduler/CONTEXT.md) 和 [ADR 0010 的派发职责](../../../docs/adr/0010-independent-cron-scheduling-service-owns-batch-dispatch.md)。[总体设计](../../../docs/superpowers/specs/2026-11-30-cron-batch-worker-ratio-design.md)提供背景。本次确认两个 UI 入口均支持任意整数，并补充同轮跳过满额父任务的行为。

## Goals / Non-Goals

- **目标**　同一父任务的批次在各自模型池内共享上限。新版选取和旧队列预留都识别满额父任务。已有占位的执行按原生命周期继续投递和结算。
- **范围**　Scheduler、Monitor 的批次读模型、Console 两个配置入口及共库字段。优先级和加急顺序、任务级并发、动态伸缩策略、触发与重试规则沿用现有行为。范围外的能力包括抢占、保底配额、跨池总额度、按单个批次覆盖和临时队列。

## Decisions

### 1. 配额归属与持久化

父任务键为 `(tenant_id, source_id, agent_id, job_id)`，取自已受理的批次回执。池键为执行行上的 `(source_id, provider_id, model_id)`，沿用现有池规则。同一父任务的全部批次及历史补跑按池合计。关联以 `swe_cron_managed_batch_members.current_execution_id` 和匹配来源的 `swe_cron_managed_trigger_receipts` 为准，校验成员与执行的完整身份。现有代码允许批次复用普通回调已登记的执行，因此只按执行入口 `kind` 或 `dispatch_meta_json.batch_id` 推定归属会漏算。

从池内已有占用执行出发，沿成员、回执和父任务状态关联。父任务占用按 `execution_id` 去重，覆盖 `dispatching`、`accepted`、`running` 及 `success` 且 `settled_status IS NULL`。共享与直派的划分沿用 `run_accounting.py`。普通执行在登记为批成员后若已在途，按现有池统计纳入占用，不触发抢占。手工重跑、自动重试、失败补跑继续使用既有批次成员关系，新尝试按领取时的当前占用判断。

| `swe_cron_job_states` 字段 | 类型 | 用途 |
| --- | --- | --- |
| `batch_worker_ratio` | `TINYINT UNSIGNED NOT NULL DEFAULT 100` | `1–100` 的整数百分比 |
| `batch_worker_ratio_updated_at` | `DATETIME(6) NULL` | 最近一次实际变更的 UTC 时间 |
| `batch_worker_ratio_updated_by` | `VARCHAR(128) NULL` | 最近一次实际变更的操作人 |

按 `source_id` 和 `batch_worker_ratio < 100` 探测存在限制的父任务。现有主键以 `tenant_id` 开头，隔离 MySQL 的 `EXPLAIN` 显示探测需要全表扫描，因此迁移增加 `(source_id, batch_worker_ratio)` 索引。占用查询复用模型池、成员执行和回执索引，并以执行 ID 去重。比例只存在父任务状态行，入队及改值均无需刷新派发元数据或重排等待队列。

### 2. 写入与读模型

| 操作 | 契约 |
| --- | --- |
| `PUT /scheduler/cron/jobs/{job_id}/batch-dispatch/worker-ratio` | 请求 `{"ratio":37}`，返回 `{"batch_worker_ratio":37}` |
| `PUT /scheduler/cron/managed-dispatch/batches/{batch_id}/worker-ratio` | 请求同上，返回 `batch_id` 和已保存的 `batch_worker_ratio` |
| `GET /scheduler/cron/jobs/{job_id}/dispatch-state` | 父任务为 `batch_enabled` 或 `batch_paused` 时返回整数，其余模式返回 `null` |
| `GET /monitor/cron/managed-dispatch/batches` | 返回每行的 `batch_worker_ratio` 及 `batch_worker_ratio_editable`，供展示与入口可用性判断 |

用现有关注等级路由的身份解析、错误映射和授权边界。任务入口使用 `caller.job_key(job_id)`，批次入口按现有来源管理员授权查找已受理回执，再取回执的完整父任务键。两个入口要求父任务存在、未删除、由 Scheduler 管理且为 `batch_enabled` 或 `batch_paused`。请求体严格限制 JSON 整数 `1–100`，与关注等级一样拒绝字符串、布尔值及小数。无权写入按既有路径返回 `403`，不可定位或当前模式不适用走既有未找到映射，存储异常走既有存储错误映射。

写事务依次锁父任务定义、批次入口对应回执、父任务状态行。复核归属与模式后比较当前值，仅在变化时更新三列。状态行缺失按存储错误处理。配置字段与任务定义、队列失效水位、优先级及暂停状态独立。Monitor 复用现有回执、父任务及状态关联，编辑资格反映父任务的实际模式，Console 同时使用现有管理员权限控制。旧响应缺少新字段时保留原界面行为。

父任务切回 `ordinary` 时保留比例。对符合既有准入条件的历史批次和补跑，三个调度校验点仍按回执归属读取并应用该值。普通独立执行沿用直派规则。`dispatch-state` 在普通模式下返回 `null`，同时 Monitor 批次行继续投影已保存的比例，`batch_worker_ratio_editable` 为 `false`。父任务重新切回批模式后，两个设置入口读取原值。

### 3. 新增占用与已占位执行

`CapacityPermit` 保留现有租约身份及策略信息。提取事务内有效容量的公共读取路径，让池总容量与配额使用同一份最新持久值，保留现有策略上下界和回退值。`100` 时只需知道配置值，跳过该父任务的配额计数。

1. 用池租约行锁串行化同池的容量发布及新增领取，再按现有顺序锁父任务定义、回执、目标任务和执行。锁定回执后复核父任务键与当前成员关系，并读取当前父任务比例。保持池先加锁，避免在等锁前建立占用的一致性读快照。
2. 待派发的 `queued`、`dispatch_failed` 如果此次会新增共享 Worker，沿用池总容量和任务并发判断，同时比较 `used < max(1, floor(effective_workers * ratio / 100))`。池已无空位、父任务满额等结果在调度内部区分，供本轮续取。满额不改执行状态、版本、重试计数或事件。
3. 在同一事务登记成功领取，提交后继续现有 SWE 投递。比例修改与领取在父任务锁处串行，池容量变更与领取在池锁处串行。降低配置或缩容造成的已有超额等自然释放。
4. 已占共享 Worker 的 `dispatching` 租约到期重投沿用原名额，跳过池总容量、父任务比例和任务级并发的新占用检查，继续校验池租约、批次暂停和执行状态。`accepted` 重投、`running` 结果恢复及失效队列清理沿用既有分支。若原按直派识别的执行在领取前已加入批次，退出本次领取，交由带池锁的路径按新版身份处理，避免在持有目标任务锁时逆序获取池锁。

### 4. 候选选取与旧队列预留

准入统一使用同一套父任务归属、占用定义和配额公式。候选快照用于缩小查询范围，事务检查给出最终决定。

- **新版候选选取**　同池先查限额父任务及当前占用。在 `ManagedWorkQuery.rows()` 的原排序和 `LIMIT` 之前排除已满额父任务会新增占用的候选。已有占位重投与失效清理保留在原有候选范围。无受限父任务时沿用原候选查询，跳过比例占用统计。
- **同轮续取**　有比例限制时每页最多读取 200 条有序候选。`_dispatch_scope()` 收到事务返回的满额结果后，记录父任务，并在当前页跳过它的其余新增占用候选，继续处理同页其他候选。需要续取时排除已尝试的执行和本轮已确认满额的父任务。`SCHEDULER_MANAGED_RECOVERY_LIMIT` 限制本轮实际检查的候选量，配额跳过不计入。排除集合只在本池本轮有效，候选沿用原有排序。
- **旧队列预留**　`legacy_available_capacity()` 在持有同一池锁的事务内，用当前有效容量和已有占用得到剩余池容量。新版 `priority_candidates()` 继续只返回有机会新增用量的候选，并带上父任务键。按原排序模拟逐条预留，候选须同时满足任务并发余量和父任务池内余量，预留成功才分别递增两类本轮计数，再扣池余量。比例 `100` 的候选只参加原有任务并发预留。旧队列可消费剩余名额。
- **例子**　池有 10 个 Worker，A 比例 `30`，已有 2 个占位，且前 32 条候选都是 A。本轮 A 可以再领 1 个，之后跳过 A 的其他待派发成员，B 如符合条件则在同轮继续领取。如果 B 只有 1 个配额，旧队列最多为 A 和 B 各让 1 个名额。

### 5. Console 交互

- 任务配置弹窗在「批调度优先级」旁放置有标签的整数输入框和单独的保存操作，紧邻说明「适用于该父任务下的所有批次」。看板右键增加「最大占用 Worker 比例…」，打开现有 Console 样式的编辑弹窗并预填该行的已保存值。优先级菜单的行为沿用现有规则。
- 输入范围 `1–100`，步长 `1`，键盘和粘贴可输入任意整数。空值、小数、科学计数或超范围值显示就近校验，禁用保存。只有保存时提交，取消不发请求。保存中禁止重复提交，失败保留草稿和上次已保存值，成功采用响应值并刷新当前数据。看板保存后刷新同页其他批次。
- 任务名下方显示星星后接 ` | 37%`。无星星时显示 `37%`，`100` 时省略比例。编辑器说明 `100%` 的含义。比例为 `null` 或字段缺失时省略比例。验证键盘焦点、保存失败反馈、Chromium 108 或对应 360 内核、当前浏览器和适用的 `hideMenu=true` 场景。

## Risks / Trade-offs

- **热点池查询成本**　比例受限的池增加候选预筛和在途计数。验证全默认、少数受限及长队头积压下的查询计划、模型池锁持有时间和单轮 SQL 次数。避免在逐个候选上重复扫描整个池。
- **候选状态变化**　读快照到领取之间可能发生缩容、调低或任务暂停。领取事务重新检查，旧队列在自己的池锁事务内计算。每轮从实际在途状态重新构造占用和余量。
- **历史归属数据**　存量普通执行可能已被批次复用。验证普通记录关联前后分类一致、同一父任务下重复关联只计一次，以及重跑切换 `current_execution_id` 后继续使用原父任务键。

## Migration Plan

更新新装建表脚本和既有库的增量 SQL，通过启动和看板结构校验确认字段就绪。按总体设计的既有顺序执行 `DDL → Scheduler → Monitor → Console`。回退时保留列，旧版本沿用原派发行为。组件升级与应用发布沿用现有流程。

## Verification

- 隔离 MySQL 8.1.0 的 `EXPLAIN` 显示探测由 `ALL` 变为使用 `idx_managed_state_worker_ratio` 的 `range`。同池两个候选的旧队列预留样例中，默认配置执行 6 条 SQL（无配额占用统计），混用配置执行 7 条。从获取池锁到最后一次读取分别约为 3.6–5.0 ms 和 4.2–4.9 ms。这些数据来自本机集成用例，实际热点池耗时取决于积压和并发规模。
