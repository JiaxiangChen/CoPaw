# 实施任务

## 1. 数据与存储

- [x] 1.1 新增 `scripts/sql/cron_task_dependency.sql`，包含 `swe_cron_dependencies`、`swe_cron_dependency_checks`、`swe_cron_batch_dependencies` 三张表与索引，并补充人工执行说明。
- [x] 1.2 在 `scheduler/src/scheduler/app/services/cron/managed/schema.py` 与 Monitor 的结构校验中加入三张表的就绪检查，缺失时按现有方式告警或拒绝启动。
- [x] 1.3 定义探测记录的保留策略与清理入口（建议 30 天），接入现有清理任务或新增独立清理循环。

## 2. SWE 依赖定义与探测

- [x] 2.1 在 `src/swe/app/crons/models.py` 新增 `CronDependencySpec` 与 `CronDependencyRef`，复用或抽取 workflow 的 `WorkflowValueMapping`、`WorkflowSuccessRule`，新增 `date` 取值来源。
- [x] 2.2 实现依赖定义仓储与校验：方法/URL/超时/GET 无 body/凭据 header 必须来自 secret/路径格式，保存时校验，运行与保存共用同一校验器。
- [x] 2.3 新增 `/api/cron/dependencies` 增删改查、`/api/cron/dependencies/{id}/debug` 调试接口，挂到现有 crons 路由，沿用现有身份与权限约定。
- [x] 2.4 实现删除保护的引用反查：对 `swe_cron_jobs_v2.spec_json` 做 JSON 反查，命中则拒绝删除。
- [x] 2.5 新增内部探测入口 `/api/internal/cron/dependencies/check`：按身份解析 `env`/`secret`/日期，并发发起请求，按判定规则返回结构化结果，单依赖超时使用定义自带 `timeout_ms`（默认 10000）。
- [x] 2.6 探测失败与未就绪分类：`timeout`、`http_error`、`invalid_json`、`missing_path`、`value_mismatch`、`unavailable`，并生成截断后的响应摘要。
- [x] 2.7 调试与调度探测统一写 `swe_cron_dependency_checks`，以 `source` 区分，调试记录不写批次与执行字段。

## 3. Scheduler 判定与等待

- [x] 3.1 在 `managed/definition.py` 的 `ALLOWED_SPEC_KEYS` 增加 `dependencies`、`dependency_poll_interval_seconds`、`dependency_max_wait_seconds`，补校验：普通任务不接受周期与上限。
- [x] 3.2 在 `managed/scheduling.py` 的 `accept()` 事务外增加依赖判定步骤，结论写入 `TriggerObservation`，并对同一任务的多依赖并发探测。
- [x] 3.3 普通任务未就绪：在 `_accept_locked` 内建执行行并直接置终态 `skipped`（`error_code=cron_dependency_not_ready`），保留触发回执，跳过原因含具体依赖。
- [x] 3.4 批任务未就绪：建批次与成员后写 `swe_cron_batch_dependencies`（`waiting`），成员 `not_before_at` 推至下一周期；就绪时写 `ready` 与 `ready_at`。
- [x] 3.5 依赖重查使用独立恢复通道，按批次版本抢占探测。派发扫描和事务内领取都排除仍被依赖阻拦的执行。
- [x] 3.6 批次 CAS：以 `next_check_at` 与 `version` 条件更新抢占本次探测，影响行数为 0 时跳过，保证多实例只探测一次。
- [x] 3.7 就绪放行：把该批次成员 `not_before_at` 置为当前时间，保持原 `dispatch_order`，不重排。
- [x] 3.8 等待上限：超过 `deadline_at` 时批次置 `exhausted`，成员执行记录置 `skipped`（依赖等待超时），不受容量与重试影响。
- [x] 3.9 停用、删除、自动暂停与定义变更：沿用现有失效水位，等待批次立即失效且不得在恢复后重新具备执行资格。
- [x] 3.10 父任务依赖继承：批受理只读父任务定义，成员不判定；快照写入 `snapshot_json`，业务日一并冻结。

## 4. 手动运行与每日补跑

- [x] 4.1 手动批运行入口支持 `ignore_dependencies`，服务端校验管理权限，无权限拒绝。
- [x] 4.2 强制运行写入 `dependency_forced_by`、`dependency_forced_at` 审计字段，并在看板/详情可查。
- [x] 4.3 每日补跑入队前执行依赖判定，未就绪的任务不补跑、不创建补跑执行行。
- [x] 4.4 手动运行普通任务同样默认受约束，强制运行走同一权限与审计规则。

## 5. Monitor 读模型与看板

- [x] 5.1 `monitor/.../cron/managed_board_sql.py` 关联 `swe_cron_batch_dependencies`，投影 `dependency_status` 与 `dependency_ready_at`，避免逐批查询探测明细。
- [x] 5.2 看板查询新增依赖状态筛选参数，列表与概览统计使用同一过滤范围。
- [x] 5.3 新增批次依赖明细分页查询：按 `batch_id` 分页读 `swe_cron_dependency_checks`，返回依赖名、检查时间、结论、HTTP 状态、耗时、原因。
- [x] 5.4 确认无依赖批次返回「无依赖」，不因新增关联而漏行或重复行。

## 6. Console

- [x] 6.1 侧边栏 `run-center` 新增「任务依赖管理」入口与路由 `/task-dependencies`，按现有 manager/admin 可见性控制。
- [x] 6.2 依赖管理页：列表展示名称、URL、方法、启用、创建人、创建时间、修改时间、最近调试摘要；支持按名称与启用筛选、分页。
- [x] 6.3 依赖编辑抽屉：header、query/body 入参、判定路径与期望值、超时（默认 10000 毫秒），含调试面板（状态码、耗时、摘要、判定结果）。
- [x] 6.4 `ManagedJobEditor` 新增【依赖配置】标签：选择 0..n 依赖；批调度显示检查周期（默认 300 秒）与等待上限（默认 28800 秒）；普通任务隐藏这两项；子任务只读展示继承。
- [x] 6.5 批看板新增依赖状态、依赖就绪时间两列与依赖状态筛选，兼容旧响应缺少字段。
- [x] 6.6 `BatchDetail` 新增「依赖」标签，分页展示明细；区分未就绪、超时、HTTP 错误；无依赖时不展示。
- [x] 6.7 手动运行弹窗在管理权限下提供「忽略依赖强制运行」选项，默认不勾选，提交时带参数并展示审计结果。
- [x] 6.8 更新 `console/src/api` 类型与请求封装，覆盖依赖 CRUD、调试、看板筛选、批次明细；补对应单测。
- [x] 6.9 使用模拟接口在 Chromium 108 和 Chrome 142 打开任务设置，覆盖 1280×720、1440×900、1920×1080，验证嵌入模式、清空依赖保存和键盘勾选强制运行。

## 7. 文档

- [x] 7.1 更新 `scheduler/CONTEXT.md` 与 `monitor` 相关术语，补充依赖、等待、就绪、探测失败的定义。
- [x] 7.2 新增 `docs/deployment/cron_task_dependency.md`：DDL、上线顺序、回退步骤、环境变量与默认值。
- [x] 7.3 更新 `docs/brainstorms/2026-12-02-cron-task-dependency-requirements.md` 与实现差异（如有）。

## 8. 验收

- [x] 8.1 单元测试：定义校验、占位符取值、判定规则、普通跳过建执行行、批等待转移、CAS 幂等、超限 exhausted、父继承。
- [x] 8.2 本地隔离 MySQL 8.1 已验证依赖等待过滤、双 Worker 竞争只探测一次、就绪后放行和看板筛选。模型解析使用本地接口桩。
- [ ] 8.3 端到端（需完整服务栈，待预发布环境执行）：普通就绪/未就绪、批就绪直派、批未就绪经一个周期放行、等待期其他批次照常、手动强制运行、每日补跑受约束。
- [x] 8.4 兼容回归：无依赖的旧任务与新任务在列表、详情、触发、通知、统计上行为不变。
- [x] 8.5 失败场景：依赖接口超时、5xx、非 JSON、路径缺失、内部接口不可用，确认执行记录与看板文案可区分。
