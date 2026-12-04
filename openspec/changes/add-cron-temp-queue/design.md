## Context

当前 Scheduler 已有任务定义行锁、托管触发回执、批成员、执行记录以及模型池领取事务。SWE 持久受理和运行，Monitor 从共库投影看板。临时条目沿用这套执行事实，新增可恢复的批量受理与队列控制。正常批配额以 `0c110ce31` 为实现基线。 [总体设计](../../../docs/superpowers/specs/2026-11-30-cron-temp-queue-design.md) · [派发职责](../../../docs/adr/0010-independent-cron-scheduling-service-owns-batch-dispatch.md) · [使用规范](./specs/cron-temp-queue/spec.md)

## Goals / Non-Goals

- **目标**　持久受理、逐项幂等、单向去重、暂停和清空具有明确的事务边界。兼容现有排序、执行回传与统计，让临时条目可独立运营。
- **范围**　单任务的推送、管理和二次尝试。临时批次沿用正常批次的渠道边界。同一渠道内共享模型池、执行和结算。可信外部入口可在一个请求内提交多个渠道的任务，manager 按当前渠道管理队列。
- **范围外**　分发整组子任务、临时专用 Worker 池、临时专用配额、加急临时重试、跨入口强制去重和逐项结果公开查询。

## Decisions

### 1. 表结构和身份

| 对象 | 关键字段与约束 | 职责 |
| --- | --- | --- |
| `swe_cron_temp_queue_requests` | 内部 ID，`request_scope, request_id` 唯一，入口类型、内容摘要、原始调用方审计信息、`accepted_generation`、`accepted_at`、项数、进度游标、状态、处理租约 | 持久受理及请求级恢复。外部批量使用固定入口范围，内部单条按调用身份确定范围。 |
| `swe_cron_temp_queue_request_items` | `(request_pk, item_index)` 主键，任务完整身份、结果、原因、相关批次和执行标识及审计字段 | 输入按原顺序持久化，逐项记录 `pending`、`enqueued`、`dropped`、`rejected` 或 `cancelled`。 |
| `swe_cron_temp_queue_control` | 以 `source_id` 为主键，记录渠道的 `paused`、最近清空代号、操作者和时间。空 `source_id` 保留为共库发号行。 | 暂停与清空按渠道判定。发号行给批量受理和各渠道清空提供共同的时间顺序。 |
| `swe_cron_managed_trigger_receipts` | 增加 `origin`，`NOT NULL DEFAULT 'cron'` | 每个入队项一张 `kind=batch, origin=temp_queue` 回执，与唯一成员使用相同的目标四元组。 |
| `swe_cron_execution_runs` | 增加可空 `temp_queue_generation` | 由 Scheduler 写入。值为空表示现有执行来源，非空属于临时队列并记录当前尝试进入待领状态时的代号。SWE 从持久执行行识别临时来源。 |
| `swe_cron_job_states` | 增加 `temp_queue_invalidation_version`，`NOT NULL DEFAULT 0` | 任务级临时队列失效水位，与执行上已有 `enqueued_state_version` 比较。 |

Scheduler 根据请求记录和项序号派生稳定的回执 ID、批次 ID、触发键，使用临时命名空间与现有正常触发隔离。回执的 `logical_fire_at` 与目标执行 `scheduled_fire_at` 使用相同的首次入队时间，保证当前 Monitor 清单校验成立。成员表的 `current_execution_id` 继续指向当前尝试，原执行留作历史。正常入队不创建请求或临时控制记录。

以现有索引起步，补充请求的恢复扫描索引、按渠道清扫的 `(source_id, status, temp_queue_generation, queue_order)` 及列表的来源和时间查询所需索引。清扫、逐项处理和查询分页都使用有界批次。

### 2. 受理契约与恢复

| 操作 | 请求与响应 |
| --- | --- |
| `POST /scheduler/cron/temp-queue/push` | 唯一可信外部入口，沿用既定无业务凭证的接入方式。`{request_id, items:[{tenant_id,source_id,agent_id,job_id}]}`。持久受理后返回 `202 {request_id, accepted_at, item_count}`。 |
| `POST /scheduler/cron/temp-queue/items` | 平台内 manager。`request_id` 加目标四元组，返回单项结果。业务拒绝按现有错误映射返回 `404` 或 `409`，身份字段非法返回 `422`。 |
| `POST /scheduler/cron/temp-queue/jobs/{job_id}/push` | JSON 请求体、可信网关 Header 和任务权限沿用 Scheduler 的 `POST /scheduler/cron/jobs/{job_id}/run`。从 Header 和 `job_id` 定位目标，校验定义版本及依赖。返回 `200` 和单项入队或丢弃结果，业务拒绝返回 `404` 或 `409`。 |
| `GET /scheduler/cron/temp-queue/control` | 返回当前渠道的暂停状态与最近清空代号。 |
| `PUT /scheduler/cron/temp-queue/control` | `{paused: boolean}`，返回已提交的状态。重复设同值幂等。 |
| `POST /scheduler/cron/temp-queue/clear` | 返回 `202 {clear_generation}`。响应前清空边界已经生效，状态和事件可由后续清扫补齐。 |
| `POST /scheduler/cron/temp-queue/items/{item_id}/cancel` | `item_id` 使用临时批次 ID。返回已取消结果，已被领取或受理则返回状态冲突。同一取消重放返回现有取消结果。 |
| `GET /monitor/cron/managed-dispatch/temp-queue` | 沿用管理身份、来源和时间范围过滤，返回临时列表分页。详情使用既有批次详情路由。 |

对保序的规范化任务身份数组计算内容摘要。已有同号同内容请求返回原受理信息，内容不同返回 `409`。批量请求的输入和受理标记同一事务提交。插入输入时分块发 SQL，发布受理时才短暂锁发号行，读取当前代号并写入受理记录。后台只读取已持久受理的请求，各请求项按目标渠道复核清空边界。同步入口的单项判定、落库和结果一并提交，同号重放返回上次结果。批量受理保留可信入口的审计身份，执行沿用目标任务创建者身份。同步入口按现有管理调用者记录执行身份。

在 `ManagedRecoveryWorker` 中增加独立的临时受理巡检。按请求租约获取一批已受理请求，一个请求同一时刻只有一个有效处理者。处理者按输入顺序推进可恢复游标。逐项事务复核租约和当前代号，完成业务判定、执行登记、项结果与游标更新后一起提交。崩溃时，已经提交的项直接跳过，未提交的项重新处理。逐项处理遇到暂时失败时，保留游标并释放租约，将 `lease_until` 留作 30 秒后的最早重试时间。巡检按可处理时间排序，首次处理的请求使用受理时间，失败请求使用最早重试时间。其他已就绪的请求可继续处理。确定的业务拒绝也记录结果和推进游标。请求摘要、项序号和提交后的结果作为审计依据，日志关联请求、目标、已有执行、原因和调用来源。

只有目标任务存在可能自动重试的历史失败时，才在事务外读取来源重试配置，再在新事务内复核是否仍在途。配置读取失败时，依赖该判定的批量请求按请求级退避，单条同步推送返回暂不可用。单轮巡检共享配置读取结果。

### 3. 入队去重和执行准入

使用 `ExecutionStore.enqueue_in_transaction()` 复用定义快照和冻结模型。模型解析按被推送任务的租户与模型配置。外部解析在持锁前完成，事务复核用于解析的任务版本，变更时重新获取快照。临时授权使用可信入口和经校验的完整身份，复用任务已归 Scheduler 管理、状态就绪、非删除的检查。

入队事务锁定目标任务定义后，再建立用于在途检查的一致性读。检查同一四元组的所有托管执行来源。根据共享执行表判断在途状态和未结算成功，根据相关批次的当前成员尝试判断模型错误是否仍可自动重试。自动重试资格复用现有失败分类、最大尝试次数、任务状态及当前成员校验。旧失败已经被新尝试替换时，以当前尝试为准。该事务在 MySQL REPEATABLE READ 下覆盖「等待任务锁期间另一入口刚提交」以及「自动重试即将登记」两种竞争。

现有 `queue_invalidation_version` 会因日期窗口推进。Scheduler 的登记、候选、领取和重试，以及 SWE 的启动检查都需要识别临时语义。临时执行改比较 `temp_queue_invalidation_version`。任务停用、人工暂停（包括已落实到成员的人工暂停）、未读阈值自动暂停推进该水位，日期窗口维护只推进原水位。删除按当前定义拒绝。重新启用后，排队期间已经被作废的临时执行仍按旧尝试状态收敛。队列模式和正常批入口暂停使用原有配置，临时执行采用上述任务自身准入。 [日期窗口水位](../../../scheduler/src/scheduler/app/services/cron/managed/date_ranges.py) · [任务控制](../../../scheduler/src/scheduler/app/services/cron/managed/controls.py) · [SWE 启动与未读写入](../../../src/swe/app/crons/managed_results.py)

临时结果使用现有成功与未读写入分支。自动暂停生效时在同次状态写入更新两套水位，平台停用同步沿用现有流程。手动发起正常整批的 `active_batch_id()` 只看 `origin=cron`，正常入口仍允许自身规则受理与同任务临时执行并存。 [执行登记](../../../scheduler/src/scheduler/app/services/cron/managed/executions.py) · [手动整批守卫](../../../scheduler/src/scheduler/app/services/cron/managed/batch_members.py) · [自动重试检查](../../../scheduler/src/scheduler/app/services/cron/managed/auto_retry.py)

### 4. 排序、容量和重试继承

- `ManagedWorkQuery` 保留现有排序键，依次为 `urgent`、关注等级降序、批次首次入队时间及入队顺位、成员顺位、执行入队顺位。临时条目写入 `normal`、目标的冻结关注等级（子任务首次取分发父任务，其他取自身，缺省为 `0`）、条目首次入队时间和批次入队顺位，单成员顺位为 `0`。
- 临时条目自动重试、人工重试和传输重投都保留原 `normal` 通道、关注等级和条目顺位。更新正常批关注等级时只刷新 `origin=cron` 的待派发成员。现有查询里的 `lane_for_batch()` 和传输未确认时的关注等级刷新按来源分支，避免临时任务被改成 `urgent` 或因回执使用子任务身份丢失冻结等级。临时看板展示此冻结等级。
- `capacity_claim.py` 的模型池总占用继续统计正常批、临时模型任务与现有旧队列占用。父任务比例的分子与候选过滤只处理 `origin=cron`，在同池预筛、领取事务及旧队列预留处采用同一规则。旧队列预留纳入符合条件的临时模型候选，按既有总容量及任务自身并发扣减。
- 临时文本通过 `_dispatch_direct()`，与现有文本批成员遵守任务自身并发，受临时暂停与清空控制。文字执行使用现有的 Worker 排除口径。同池内用户和分行配置只通过正常批的成员顺位发挥作用。

保留一个候选排序器即可覆盖正常批和临时任务。临时专用池或新的临时排序优先级会引入新的容量语义。 [候选查询](../../../scheduler/src/scheduler/app/services/cron/managed/work_query.py) · [领取](../../../scheduler/src/scheduler/app/services/cron/managed/dispatcher.py) · [正常批额度统计](../../../scheduler/src/scheduler/app/services/cron/managed/batch_worker_ratio.py) · [旧队列预留](../../../scheduler/src/scheduler/app/services/cron/capacity_claim.py)

### 5. 暂停、清空与领取的事务边界

**暂停。** 按当前渠道保存状态。仍可受理、逐项入队和登记重试。待领的临时模型和文本执行在领取事务内检查自己的渠道是否暂停，已经取得执行名额的重投、受理与恢复沿用既有流程。候选查询在分页前排除暂停渠道的临时待领候选，同时保留可提交已有结果的路径和正常候选。

**清空。** 事务锁定当前渠道控制行，从发号行取下一个代号，写为该渠道的新清空边界。提交后，仅该渠道代号低于新边界的待处理请求项和可取消执行失效。批量待处理项用请求首次受理的代号与各自渠道边界比较，后台逐项写入 `cancelled_by_clear` 并推进进度。新执行用目标渠道当前边界登记。已成功入队项的原受理结果保留，执行状态在清扫时记录取消。同一请求含 A、B 渠道时，清空 A 后 B 的待处理项仍可继续入队。

**可取消状态。** 当前尝试为 `queued` 或 `dispatch_failed` 且派发归属为空时可取消。派发重投的等待时间本身无需结束即可清空。后台有界清扫，只将仍符合条件的执行记为 `cancelled` 并记录事件。人工重试或重投如果读取到已过清空边界的待领记录，就沿用取消结果。`dispatching`、`accepted`、`running` 继续按原路径完成，后续新登记的重试用登记时的代号。适用于「先领取、后清空、派发未确认再退回待领」的情形，退回待领事务也写入当前代号。

```mermaid
stateDiagram-v2
    queued --> dispatching: 领取先提交
    dispatch_failed --> dispatching: 重投先提交
    queued --> cancelled: 取消先提交
    dispatch_failed --> cancelled: 取消先提交
    dispatching --> accepted: SWE 受理
    dispatching --> queued: 退回待领并登记当前代号
    dispatching --> dispatch_failed: 等待重投并登记当前代号
```

**锁顺序。** 临时模型领取先取模型池锁，再锁渠道控制行，其后沿现有定义、回执、执行顺序获取业务锁。其他进入待领状态的临时路径也先锁各自渠道控制行，再加其现有业务锁。清空先锁渠道控制行，再锁发号行，只更新这两行。清扫业务行在后续短事务按渠道进行。单条取消和清扫使用相同的执行行状态与版本判定。SWE 受理沿用现有定义、执行锁和派发令牌校验。已释放派发归属的记录在物理取消前也无法凭旧令牌获得受理。取消先提交时，后续领取和受理读取 `cancelled`。领取或受理先提交时，取消读取新的状态并跳过。目标模型解析和对 SWE 的派发请求都在数据库事务之外。 [现有领取事务](../../../scheduler/src/scheduler/app/services/cron/managed/dispatcher.py) · [SWE 持久受理](../../../src/swe/app/crons/managed_results.py)

### 6. Monitor 读模型和 Console

Monitor 沿用批次行、成员和事件查询。对于临时条目，用实际推送任务、唯一成员的模型冻结值和当前尝试投影状态。列表按首次入队时间分页并使用同一顶部时间范围。单成员取消可投影为取消状态，既有批次失败汇总保持使用失败判定，取消条目进入完成口径而不计失败。服务端提供当前 `cancelable` 字段供前端控制入口，服务端在每次操作时复核该条件。

| 读面 | 来源口径 |
| --- | --- |
| 正常批次列表与分页 `total` | `origin=cron` |
| 临时任务列表及分页 `total` | `origin=temp_queue` |
| 看板共享批次、成员、终态数及失败分析 | 两种来源使用同一时间和既有其他筛选口径 |
| 关注批次补跑及简报 | 排除 `temp_queue` |
| Worker 实时与趋势、任务历史、技能统计、未读 | 按实际执行与占用事实，临时模型纳入占位，临时文本沿用直派统计 |

在托管批调度看板增加「临时任务」页签，通过现有详情组件查看事件、尝试历史、失败和人工重试。临时页签提供队列暂停、清空和状态可取消时的单条取消。全量汇总与当前页签的分页数口径分别显示，临时行展示冻结星级，正常批保留 Worker 比例展示及编辑。正常批关注和比例写入接口仅接受正常批 ID。任务级配置入口沿用现有规则。 [看板页面](../../../console/src/pages/Monitor/ManagedBatchDispatch/index.tsx) · [Monitor 批次查询](../../../monitor/src/monitor/app/services/cron/managed_board.py) · [关注补跑](../../../scheduler/src/scheduler/app/services/cron/managed/daily_retry_scan.py) · [批调度简报](../../../monitor/src/monitor/app/services/cron/batch_status_report.py)

## Risks / Trade-offs

- **大量输入及读取成本**　批量受理的输入必须一次持久提交，分块 SQL 仍在一次受理事务内。发号行只在发布批量受理或更新清空边界时短暂加锁。上线前验证典型请求规模、锁持有时间和索引命中。
- **旧代码识别临时条目**　旧版本无法理解暂停、清空代号和临时失效水位。多实例全部升级后才开启推送，回退前需要物理清扫已完成且没有残留临时待领工作。
- **跨服务策略漂移**　同一条目可能在 Scheduler 领取或在 SWE 启动被拦截。使用现有状态和新增持久字段，在多实例及隔离 MySQL 中同时验证两边。

## Migration Plan

1. 新装建表与增量 DDL 添加字段和持久记录，正常历史通过 `origin=cron` 默认值保留，临时水位初始为 `0`。已安装单例控制表的环境先停旧版 Scheduler 临时队列写入，再执行渠道隔离迁移，已有渠道继承原暂停状态和清空边界。 [渠道隔离迁移](../../../scripts/sql/cron_temp_queue_source_isolation.sql)
2. 共库 DDL 完成后升级 Scheduler、SWE，再升级 Monitor、Console。所有 Scheduler 和 SWE 实例具备临时执行语义后，开启可信入口推送。
3. 回退时先停推送，再按渠道暂停和清空临时队列，确认取消状态与事件都已落库。已有尝试的完成和后续重试由新版承接收敛。依赖单例控制表的 Scheduler 旧版还需在回切前恢复兼容表结构。旧 Monitor 可能重新显示临时历史。

## Verification

- 隔离 MySQL 8.1 对 4,096 条合成记录执行 `EXPLAIN ANALYZE`，完整任务身份去重使用 `idx_managed_execution_job` 范围扫描，单次样例约 0.032 ms。渠道隔离迁移后，清扫索引以 `source_id` 为首列，巡检批大小默认 32。
- 隔离事务验证同号并发受理、跨巡检恢复、清空与领取竞争以及迟到 SWE 受理。临时模型执行的样例从获得池锁到领取事务结束约 7–11 ms。以上为本地样例，生产积压和锁竞争量需要结合实际负载观察。
