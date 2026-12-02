# swe_cron_jobs 下线改造清单

> 2026-11-30 · 基于仓库 HEAD `eadf95e8c` 的代码梳理
>
> 范围：旧任务定义表 `swe_cron_jobs`。**不包含** `swe_cron_jobs_v2`、迁移功能、旧批调度。
>
> 定位：本文是「把 `swe_cron_jobs` 从读写链路中摘掉」的施工单，按人分派、按顺序验收。
>
> **状态**：初版。已确定先下线旧版任务相关功能（旧任务 CRUD、旧批调度、迁移功能），届时本文范围与分派需要重算，见 §10。

## 1. 目标与范围

### 1.1 目标

1. 把仍读 `swe_cron_jobs` 的功能切到 `swe_cron_jobs_v2` + `swe_cron_job_states`。
2. 停止 `swe_cron_jobs` 的写入（Monitor 同步 + Scheduler 兼容投影）。
3. 全部完成后删除兼容投影代码，旧表退出业务链路。

### 1.2 不在本次范围

| 对象 | 处理方式 |
|---|---|
| 迁移功能（渠道迁移清单、选择式迁移快照） | 后续整体下掉，不投入改造 |
| 旧批调度（批量/广播分发链路） | 随旧调度平台下线，不投入改造 |
| 建表/DDL/造数脚本 | 不列入功能改造范围 |

### 1.3 为什么不能直接删兼容写

Scheduler 的 `write_projection`（[projection.py](../../scheduler/src/scheduler/app/services/cron/managed/projection.py#L59)）在新建/更新/暂停任务时，把 v2 任务的约 25 个字段写进旧表，目的是让**仍读旧表的 Monitor 功能**看到新任务。它写的是推导值：

- `status`：`deleted` → `paused` → `active` 三态推导；
- `pause_reason`：人工暂停、日期区间暂停都折算进来，但不改 `enabled`；
- `meta`：超 4096 字节截断为预览，并打 `compat_meta_truncated`。

因此顺序只能是：**先改读方 → 再停写方 → 最后删代码**。反过来做，看板会出现「旧任务在、新任务没了」的假缺失，比没有数据更难判断。

## 2. 现状：旧表的剩余使用者

### 2.1 随旧批调度一起下线（无需改造）

| 项 | 位置 | 说明 |
|---|---|---|
| Scheduler 旧表读点 | `batch_admission.py`、`batch_run_state.py`、`dispatch_gate.py`、`dispatch_intent_service.py`、`scheduling_service.py`、`batch_operations.py` | 仅服务旧批分发 |
| Monitor 分发批次看板 | [query_service.py](../../monitor/src/monitor/app/services/cron/query_service.py#L1233) `:1233/1276/1322` | 数据源是 `swe_cron_dispatch_batches`，LEFT JOIN 旧表只为取租户/任务名 |
| 新版看板的旧批占用分支 | [managed_board_occupancy.py](../../monitor/src/monitor/app/services/cron/managed_board_occupancy.py#L71) `_LEGACY` 段 | 只在「旧批在途占位」时用到 |

> 若分发批次看板还要保留历史查询，需单独评估，它不属于「随调度下线」。

### 2.2 需要改造的读方（阻塞项）

| 功能 | 服务 | 实际读的旧表列 | 负责人 |
|---|---|---|---|
| 定时任务同步（SWE→Monitor） | Monitor | 写全列（新任务由投影代写，legacy 任务由它写） | cjx |
| 任务列表/详情/执行记录/按源查询 | Monitor | `id, source_id, tenant_id, bbk_id, status, deleted_at, enabled, name, tenant_name, creator_user_id, created_at` | cjx |
| 筛选项 | Monitor | `bbk_id, tenant_name, skill_ids, source_id` | cjx |
| 数据导出 | Monitor | 同列表列面 | cjx |
| 异步子任务追踪/重跑 | Monitor | `id, tenant_id, source_id, bbk_id, skill_ids` | cjx |
| 客户经理/技能明细报表 | Monitor | `id, tenant_id, source_id, bbk_id, status, deleted_at, tenant_name` | cjx |
| 概览看板 | Monitor | `id, status, deleted_at, enabled, source_id, tenant_id, bbk_id, created_at` | Sheryl |
| 分行分布/错误类统计 | Monitor | `id, status, deleted_at, source_id, tenant_id, bbk_id` | Sheryl |
| 订阅任务概览与明细 | Monitor | `job_origin, subscription_key, creator_user_id, status` | Sheryl |
| SWE 冷启动预热 | Monitor | `tenant_id, creator_user_id, source_id, bbk_id, enabled, deleted_at, updated_at` | Sheryl |
| 技能维度统计 | Monitor | `id, bbk_id, source_id, tenant_id, status, deleted_at` | zzk-0627 |
| 概览中的新任务/报表行为计数 | Monitor | `id, status, deleted_at, created_at` | zzk-0627 |
| Tracing 定时任务维度（任务数/趋势） | Monitor | `id, status, deleted_at` | zzk-0627 |
| Tracing 用户/排行/任务状态 | Monitor | `id, bbk_id, tenant_id, source_id, status, deleted_at, tenant_name` | deng.qb |
| 分行综合排行聚合 | Monitor | `id, status, deleted_at, bbk_id, source_id` | Fuqi77 |
| 任务类型报表 | Monitor | `id, skill_ids, source_id, tenant_id, status, deleted_at` | zhouh |
| 执行完成通知投递 | Monitor | `id, source_id, creator_user_id, task_chat_id, task_session_id, meta` | zhaoyunmuyu |
| 技能绑定任务查询 | SWE | `id, bbk_id, skill_ids, status, deleted_at` | tzg-99 |

### 2.3 引用规模

排除 DDL、迁移、旧批调度后，代码中仍需改造的引用约 **110 行**：

| 服务 | 行数 | 主要文件 |
|---|---|---|
| Monitor | 100 | `query_service.py`(77)、`tracing/query_service.py`(11)、`sync_service.py`(5)、`task_type_report_sql.py`(3)、`notification_service.py`(2)、`subtask/*`(2) |
| Scheduler | 6 | `projection.py`(3，待删)、`operations.py`/`storage.py`/`schema.py`(3) |
| SWE | 4 | `skill_job_lookup.py` |

列依赖上，`query_service.py` 中 `j.bbk_id` 出现 43 次、`j.source_id` 31 次、`j.status` 24 次、`j.deleted_at` 21 次——**绝大多数读方只是用这几列做过滤和归属**，V2 都有对应列；真正需要额外设计的是 `status` 判定和 `subscription_key`。

## 3. 前置任务（跨人，必须先完成）

| 编号 | 内容 | 负责人 | 阻塞范围 |
|---|---|---|---|
| P0-1 | 统一 V2 判定口径：给出公共查询片段，`status` 由 `deleted_at` + `enabled` + `job_states.pause_reason`/`date_window_paused` 推导，并给出列映射 | zhaoyunmuyu | 全部 Monitor 读方 |
| P0-2 | 补齐订阅口径：V2 无 `subscription_key`，需落列或改由 `spec_json` 承载后定聚合规则 | zhaoyunmuyu 定模型 / Sheryl 改读 | 订阅任务功能 |
| P0-3 | 拆除兼容写（`write_projection` + 6 个调用点），必须在 P0-1 与所有读方完成后执行 | zhaoyunmuyu | 收尾 |

### 3.1 P0-1 建议的列映射

| 旧表列 | V2 来源 | 说明 |
|---|---|---|
| `id` | `swe_cron_jobs_v2.job_id` | 需同时带 `tenant_id/source_id/agent_id` 定位 |
| `name` / `tenant_id` / `source_id` / `bbk_id` / `tenant_name` / `creator_user_id` / `created_at` | `swe_cron_jobs_v2` 同名列 | 直接替换 |
| `skill_ids` | `swe_cron_jobs_v2.skill_ids` | 仍是逗号分隔，`FIND_IN_SET` 匹配方式不变 |
| `job_origin` / `plan_id` / `workflow_binding_id` | `swe_cron_jobs_v2` 同名列 | 需确认同步写入一致 |
| `enabled` / `deleted_at` | `swe_cron_jobs_v2` 同名列 | 保留 |
| `status`（active/paused/deleted） | 推导 | `deleted_at` 非空 → deleted；`enabled=0` 或 `pause_reason` 非空或 `date_window_paused=1` → paused；否则 active |
| `pause_reason` | `swe_cron_job_states.pause_reason` | 日期暂停另看 `date_window_paused` |
| `task_chat_id` / `task_session_id` | `swe_cron_job_states` | 需要多一次 join |
| `meta` | `swe_cron_jobs_v2.spec_json` | 旧表存的是截断预览 |
| `subscription_key` | **无对应列** | P0-2 待定 |

### 3.2 P0-3 拆除清单

- 删除 [projection.py](../../scheduler/src/scheduler/app/services/cron/managed/projection.py#L59) 全文。
- 移除 6 个调用点：[controls.py](../../scheduler/src/scheduler/app/services/cron/managed/controls.py#L335)、[date_ranges.py](../../scheduler/src/scheduler/app/services/cron/managed/date_ranges.py#L90)（`:90`、`:238`）、[dispatch_state.py](../../scheduler/src/scheduler/app/services/cron/managed/dispatch_state.py#L421)、[operations.py](../../scheduler/src/scheduler/app/services/cron/managed/operations.py#L452)（`:452`、`:695`）。
- 保留 `imported_binding` 的语义判断（迁移导入任务本就不写投影），删除时确认无其它分支依赖。
- 同步删除 `swe_cron_jobs` 在 [schema.py](../../scheduler/src/scheduler/app/services/cron/managed/schema.py#L72) / [storage.py](../../scheduler/src/scheduler/app/services/cron/managed/storage.py#L55) 的表名白名单项，以及 `operations.py` 的行锁语句。

## 4. 按人分派

### 4.1 cjx（= JiaxiangChen）：6 项

| # | 任务 | 位置 | 改什么 | 验收 |
|---|---|---|---|---|
| 1 | 任务同步停写 | [sync_service.py](../../monitor/src/monitor/app/services/cron/sync_service.py#L335) `:335/356/434/507/523` | legacy 任务定义清空后停止写旧表；SWE 侧全部触发点见 §9.2，停之前必须保留 | 停止后旧表无新增行，且 Monitor 列表不丢历史任务 |
| 2 | 列表/详情/执行记录/按源查询 | [query_service.py](../../monitor/src/monitor/app/services/cron/query_service.py#L1485) `list_jobs :1485/1493`、`query_jobs_by_broadcast_source :1568`、`get_job :1604`、`list_executions :1744/1760`、`get_execution :1826` | `SELECT *` 改按 V2 列面；`status` 用 P0-1 口径 | 同一 source 下任务数、执行数、状态分布与旧表一致 |
| 3 | 筛选项 | `get_filter_options :2109/2129/2145/2161/2177/2193` | 6 段 DISTINCT 查询替换表名与状态条件 | 下拉选项集合与旧口径一致（含空值处理） |
| 4 | 导出 | `get_jobs_for_export :2050`、`get_executions_for_export :1901`、`get_skill_usage_details_for_export :1961` | 列面与列表同步 | 导出文件行数/列与列表查询互相对账 |
| 5 | 异步子任务追踪/重跑（含候选执行查询） | [subtask/query_service.py](../../monitor/src/monitor/app/services/subtask/query_service.py#L721)、[rerun_service.py](../../monitor/src/monitor/app/services/subtask/rerun_service.py#L121) | join 键（`id/tenant_id/source_id`）换 V2 | 子任务同步状态、失败重跑流程可用；重跑不产生重复执行 |
| 6 | 客户经理/技能明细报表 | `_fetch_manager_base_info :5373`、`_fetch_manager_skill_count :5408`、`_fetch_manager_recommended_customers :5443`、`_fetch_manager_skill_stats :5932`、`_fetch_manager_user_name :5888`、`get_manager_customers :6047/6069`、`_fetch_branch_skill_* :3670/3730/3787/4261/4324/4391`、`_fetch_branch_execution_stats :3813`、`_fetch_branch_involved_managers :4290`、`_fetch_branch_recommended_customers :4227`、`_fetch_branch_result_view_managers :4356` | 与 P0-1 公共片段统一，避免第 2 项与第 6 项出现两套 join | 分行排行/经理明细数字与旧口径逐项对比 |

> 6 项中第 2、3、6 项在同一文件、同一套 join 上，建议一并改造、分别验收。

### 4.2 zhaoyunmuyu：4 项 + 3 项前置

| # | 任务 | 位置 | 改什么 | 验收 |
|---|---|---|---|---|
| 1 | P0-1 口径 | V2 定义/状态表 | 输出公共查询片段与列映射 | 各读方统一引用，代码中不再各自拼 `status` 条件 |
| 2 | P0-2 订阅口径 | `swe_cron_jobs_v2` | 定 `subscription_key` 落列或替代方案 | 订阅分组结果与旧表一致 |
| 3 | 通知投递改读 V2 | [notification_service.py](../../monitor/src/monitor/app/services/cron/notification_service.py#L74) `:74/158` | `task_chat_id/task_session_id` 走 `swe_cron_job_states`，`meta` 走 `spec_json` | 通知仍能按会话/渠道正确投递，不重发不漏发 |
| 4 | 旧批看板下线 | `get_dispatch_batches/get_dispatch_batch_detail :1233/1276/1322`、`managed_board_occupancy.py:71` | 随旧批调度删除；如需保留历史另议 | 接口/看板随调度一起移除，无残留调用 |
| 5 | P0-3 拆兼容写 | `projection.py` + 6 调用点 + 白名单 | 全部读方完成后再删 | 新建/更新/暂停/删除任务均不再写旧表，看板无缺失 |

### 4.3 Sheryl：4 项

| # | 任务 | 位置 | 改什么 | 验收 |
|---|---|---|---|---|
| 1 | 概览看板 | `_fetch_overview_job_summary :2366`、`_fetch_previous_job_summary :2404`、`_fetch_overview_execution_summary :2441`、`_fetch_overview_task_count :3301`、`_fetch_overview_branch_tenant_counts :3326`、`_fetch_overview_execution_counts :3375`、`_fetch_overview_read_tasks :3407`、`get_unread_count :3255` | 状态口径换 P0-1；「本月新增任务」按 `created_at` 保持语义 | 概览各卡片数值与旧口径逐项一致，环比不跳变 |
| 2 | 分行分布/错误类统计 | `_fetch_branch_task_distribution :2732`、`_fetch_branch_execution_distribution :2778`、`_fetch_branch_read_distribution :2809`、`_fetch_branch_behavior_ids :3634`、`_fetch_execution_result_distribution :2636`、`_fetch_read_status_distribution :2665`、`_fetch_failure_reason_distribution :2701`、`get_branch_error :4852`、`_fetch_cron_error_reasons :5002`、`_build_overview_job_conditions :3107` | 与 zzk-0627 的分行总任务数保持同一口径 | 分行维度合计与概览合计可对账 |
| 3 | 订阅任务 | `get_subscription_overview :2870/2929`、`get_subscription_details :2998/3027` | 依赖 P0-2 | 订阅分组、明细数量与旧表一致 |
| 4 | SWE 预热 | [warmup_service.py](../../monitor/src/monitor/app/services/cron/warmup_service.py#L204)、表名常量 [constant.py](../../monitor/src/monitor/config/constant.py#L279) | 切 V2 表名并同步调整 `MONITOR_SWE_WARMUP_CRON_TABLE` 默认值/环境配置 | 冷启动后租户定时任务被正常恢复，无遗漏租户 |

### 4.4 zzk-0627：3 项

| # | 任务 | 位置 | 改什么 | 验收 |
|---|---|---|---|---|
| 1 | 技能维度统计 | `_fetch_branch_skill_count :3950`、`_fetch_branch_skill_manager_click_counts :4023`、`_fetch_branch_skill_customer_click_counts :4106`、`_fetch_branch_contact_stats :4180`、`_fetch_manager_click_stats :5480`、`_fetch_manager_contact_stats :5553`、`get_branch_skills :5306`、`get_branch_skill_manager_customers :5834`、`get_branch_skill_managers :5719/5748` | `skill_ids` 匹配方式不变，确认同步写入与 V2 一致 | 技能维度任务数/点击数/接触数与旧表一致 |
| 2 | 概览中的新任务/报表行为 | `_fetch_overview_new_cron_tasks :3436`、`_fetch_overview_report_behavior_counts :3603` | 与 Sheryl 概览口径对齐 | 与概览卡片对得上，不出现重复计入 |
| 3 | Tracing 定时任务维度 | [tracing/query_service.py](../../monitor/src/monitor/app/services/tracing/query_service.py#L438) `cron_count :438`、`_build_daily_trend_read_tasks_query :985`、`get_hourly_trend :1187` | `status/deleted_at` 过滤换 P0-1 | 任务数、小时趋势曲线与旧口径一致 |

### 4.5 deng.qb：1 项

| # | 任务 | 位置 | 改什么 | 验收 |
|---|---|---|---|---|
| 1 | Tracing 用户/排行/任务状态 | `_build_users_query :1649/1703`、`_get_users_cron_reads :1815/1831`、`_get_branch_breakdown :776/799`、`get_task_status_summary :2908/2927` | 与 zzk-0627 共用 P0-1 片段，避免同一文件两套 join | 用户排行、任务状态汇总与旧口径一致 |

### 4.6 Fuqi77：1 项

| # | 任务 | 位置 | 改什么 | 验收 |
|---|---|---|---|---|
| 1 | 分行综合排行聚合 | `_fetch_branch_job_ids :3757`、`_fetch_branch_manager_count :3871`、`_fetch_branch_skills_raw_data :5182`、`get_branch_skill_managers` 取数行 | 依赖 cjx/zzk-0627 先完成底层统计，再做排行聚合 | 排行排序前 N 与旧口径一致 |

### 4.7 zhouh：1 项

| # | 任务 | 位置 | 改什么 | 验收 |
|---|---|---|---|---|
| 1 | 任务类型报表 | [task_type_report_sql.py](../../monitor/src/monitor/app/services/cron/task_type_report_sql.py#L138) `:138/154/241` + 接口/导出 | `skill_ids` 匹配与 `deleted_at` 过滤换 V2 | 报表为对外口径，需单独出一版对账数据 |

### 4.8 tzg-99：1 项

| # | 任务 | 位置 | 改什么 | 验收 |
|---|---|---|---|---|
| 1 | 技能绑定任务查询 | [skill_job_lookup.py](../../src/swe/app/crons/skill_job_lookup.py#L23) `:23/119` | 文件中已有 V2 查询入口，把 legacy 分支降级为兜底，确认无调用后删除 | 招乎场景按技能查任务结果不变 |

## 5. 执行顺序与验收门

| 阶段 | 内容 | 负责人 | 验收门 |
|---|---|---|---|
| S1 | P0-1 口径落地 | zhaoyunmuyu | 公共片段合入，读方可以引用 |
| S2 | 查询/统计类切 V2 | cjx、zzk-0627、deng.qb、Fuqi77 | 各功能双读对账一致 |
| S3 | 概览/分行/订阅/预热切 V2 | Sheryl | 概览与分行报表整体对账一致 |
| S4 | 报表与 SWE 查询切 V2 | zhouh、tzg-99 | 对外报表、招乎查询结果一致 |
| S5 | 停 Monitor 同步写 | cjx | 旧表无新增任务行，历史数据仍可查 |
| S6 | 删除兼容写与旧表代码 | zhaoyunmuyu | 新建/更新/暂停任务不再写旧表，看板无缺失 |

> S5 与 S6 的前后关系不能颠倒：只要还有 legacy 任务定义从 SWE 同步过来，旧表就仍是它们的展示源；先停投影会让看板出现「新任务缺失」的假数据。

## 6. 对账与验收方法

### 6.1 双读对账

同一 `source_id`、同一时间窗，分别用旧表口径和 V2 口径统计，比较任务数、执行数、技能命中数。示意 SQL（**执行前需按最终 P0-1 口径确认**）：

```sql
-- 旧表口径
SELECT COUNT(*) AS active_jobs
FROM swe_cron_jobs
WHERE source_id = %s
  AND deleted_at IS NULL
  AND status = 'active';

-- V2 口径
SELECT COUNT(*) AS active_jobs
FROM swe_cron_jobs_v2 d
LEFT JOIN swe_cron_job_states s
  ON d.tenant_id = s.tenant_id
 AND d.source_id = s.source_id
 AND d.agent_id  = s.agent_id
 AND d.job_id    = s.job_id
WHERE d.source_id = %s
  AND d.deleted_at IS NULL
  AND d.enabled = 1
  AND (s.pause_reason IS NULL OR s.pause_reason = '')
  AND (s.date_window_paused IS NULL OR s.date_window_paused = 0);
```

### 6.2 用迁移导入任务做对照样本

`write_projection` 对迁移导入的任务直接跳过（命中 `imported_binding` 即返回），这类任务本身就是「纯 V2 身份」。切换后它们的展示结果应当不变，可作为读方改造的黄金样本。

### 6.3 测试

- `monitor/tests/`、`tests/unit/monitor/`：断言旧表查询结果的用例需同步改为 V2 断言。
- `tests/integrated/scheduler/`：大量用例直接用 `INSERT INTO swe_cron_jobs` 造数，需改为 `swe_cron_jobs_v2` + `swe_cron_job_states` 双写造数。
- 建议每个改造项至少补一条「旧口径 = V2 口径」的对账测试，防止后续回归。

### 6.4 灰度

先按 `source_id` 逐来源切读，观察一个业务日后再放大；旧表数据在切换期间保留只读，不做清理。

## 7. 风险与注意事项

| 风险 | 影响 | 处理 |
|---|---|---|
| `status` 口径不一致 | 概览、报表、排行数字整体漂移 | P0-1 统一推导，禁止各功能自行拼条件 |
| `meta` 是截断预览 | 依赖完整 meta 的逻辑（如旧批子任务关系）失效 | 改读 `spec_json`；旧批部分随调度下线 |
| `subscription_key` 缺列 | 订阅功能无法切 | P0-2 先定模型再改读 |
| 预热表名由环境变量覆盖 | 切表后部分环境仍读旧表 | 同步更新 `MONITOR_SWE_WARMUP_CRON_TABLE` 默认值与部署配置 |
| 停写顺序错误 | 看板出现新任务缺失的假数据 | 严格按 S5 → S6 |
| 测试造数仍写旧表 | 改造后用例误通过或失效 | 造数改 V2 + states 双写 |

## 8. 耦合关系与协作分组

耦合分三类：**代码调用**（同文件内有人调用别人的函数）、**同文件**（多人改同一文件）、**表与口径**（共享字段语义）。不需要全部打散，但要知道谁必须和谁一起改。

### 8.1 代码调用级耦合

依据：`query_service.py` 中编排函数实际调用的 helper；helper 负责人按表引用行 blame 统计，编排函数负责人按 `def` 行 blame 统计。

| 调用方（负责人） | 被调用 helper（负责人） | 耦合 |
|---|---|---|
| `get_overview_stats`（Sheryl，`:3449`） | `_fetch_overview_new_cron_tasks`（`:3436`，zzk-0627）、`_fetch_overview_report_behavior_counts`（`:3603`，zzk-0627） | **Sheryl ↔ zzk-0627** |
| `get_branch_behavior`（cjx，`:4535`） | `_fetch_branch_skill_count`（`:3950`）、`_fetch_branch_skill_manager_click_counts`（`:4023`）、`_fetch_branch_skill_customer_click_counts`（`:4106`）、`_fetch_branch_contact_stats`（`:4180`），均为 zzk-0627 | **cjx ↔ zzk-0627** |
| `get_branch_task_behavior`（cjx，`:4712`） | `_fetch_branch_job_ids`（`:3757`）、`_fetch_branch_manager_count`（`:3871`）（Fuqi77）；`_fetch_branch_behavior_ids`（`:3634`）、`_fetch_branch_total_tasks`（`:3700`）（Sheryl） | **cjx ↔ Fuqi77**、**cjx ↔ Sheryl** |
| `get_branch_skills`（cjx，`:5297`） | `_fetch_branch_skills_raw_data`（`:5182`，Fuqi77） | **cjx ↔ Fuqi77** |
| `get_branch_manager_summary`（cjx，`:5618`） | `_fetch_manager_click_stats`（`:5480`）、`_fetch_manager_contact_stats`（`:5553`）（zzk-0627） | **cjx ↔ zzk-0627** |
| `get_manager_skills`（cjx，`:5970`） | `_fetch_manager_skill_stats`（`:5932`）、`_fetch_manager_user_name`（`:5888`） | 无跨人 |
| `get_branch_error`（Sheryl，`:4812`） | `_fetch_cron_error_reasons`（`:5002`） | 无跨人 |
| `get_overview`（Sheryl，`:2213`） | 10 个 `_fetch_*` helper，表引用行全部归 Sheryl（含二级调用 `_fetch_previous_execution_summary` → `_fetch_overview_execution_summary`） | 无跨人 |

结论：**zzk-0627 与 Fuqi77 是被调用方（叶子），Sheryl 与 cjx 是编排方（根）**。叶子函数只要入参出参不变、内部换 V2，编排方就不受影响；但验收必须由编排方按整条链对账。

### 8.2 同文件耦合

| 文件 | 涉及的人 | 风险 |
|---|---|---|
| [query_service.py](../../monitor/src/monitor/app/services/cron/query_service.py)（约 6000 行） | cjx、Sheryl、zzk-0627、Fuqi77（4 人） | 多人同时编辑，冲突率最高 |
| [tracing/query_service.py](../../monitor/src/monitor/app/services/tracing/query_service.py) | zzk-0627、deng.qb | 函数互相独立，但同文件编辑要串行 |
| 其余文件 | 各自独占 | 无 |

### 8.3 表与口径级耦合

| 耦合对 | 内容 | 性质 |
|---|---|---|
| zhaoyunmuyu ↔ 全部 8 人 | P0-1 的 `status` 判定片段（`deleted_at` + `enabled` + `states.pause_reason`/`date_window_paused`） | 硬前置 |
| zhaoyunmuyu ↔ Sheryl | P0-2：V2 无 `subscription_key`，需先定落列或替代方案 | 硬前置（单点） |
| cjx ↔ zhaoyunmuyu | 同表双写：sync 写 legacy 任务、projection 写新任务，靠 `_owned` 与 `imported_binding` 互斥 | 写写时序 |
| cjx ↔ zhaoyunmuyu | 共用 `swe_cron_executions` 与 `e.job_id = j.id` 连接键：列表/导出/子任务与通知投递都依赖它 | 数据契约 |
| Sheryl ↔ cjx | 预热读租户清单、同步负责写清单；预热须先切 V2 | 时序 |
| tzg-99 ↔ cjx/zzk-0627 | SWE 技能查询与技能统计都依赖 `skill_ids` 写入一致 | 数据口径 |
| zhouh ↔ cjx/zzk-0627 | 任务类型报表按 `skill_ids` 聚合 | 数据口径 |
| Fuqi77 ↔ cjx/zzk-0627 | 排行聚合依赖上游统计结果 | 结果依赖 |

### 8.4 无耦合、可完全并行

- **zhouh**：任务类型报表独立文件，只需等 P0-1 口径。
- **tzg-99**：SWE 独立文件，不碰 Monitor/Scheduler。
- **zhaoyunmuyu 的 P0-3**：与所有改造 PR 无代码交集，但必须最后执行。
- **deng.qb**：与 zzk-0627 仅共享文件，函数不互相调用。

### 8.5 建议的协作分组

| 组 | 成员 | 改法 | 组内顺序 |
|---|---|---|---|
| G1 查询与报表 | cjx、zzk-0627、Sheryl、Fuqi77 | 共用 P0-1 片段；按「链」切成多个 PR，每人只改自己负责的函数体 | 叶子先改（zzk-0627、Fuqi77）→ 编排后改（Sheryl、cjx）→ 按链对账 |
| G2 写入与投递 | zhaoyunmuyu、Sheryl、cjx | P0-1 片段 → P0-2 订阅模型 → Sheryl 订阅改读 → cjx 停同步 → zhaoyunmuyu 删投影 | 严格串行 |
| G3 独立项 | zhouh、tzg-99、deng.qb | 各自改，只等 P0-1 | 无 |

真正绕不开的跨人依赖只有 P0-1 与 P0-2；其余都是「同文件、同口径」的协作成本，用「叶子先行 + 按链验收」即可拆开。

## 9. 「停同步」专项说明

### 9.1 它停的是什么

旧版任务的权威态在 SWE（`jobs.json`）。SWE 的 cron manager 在任务生命周期中把定义副本推进 Monitor，落进 `swe_cron_jobs`：

```text
SWE manager.py（jobs.json 为权威态）
  ├─ 创建/更新/暂停/恢复/自动暂停 → MonitorSyncClient.sync_job()
  └─ 删除                          → MonitorSyncClient.delete_job()
        → POST /monitor/sync/job
          DELETE /monitor/sync/job/{id}
            → Monitor sync_service.sync_job()  :335/356/434（INSERT/UPDATE）
              sync_service.delete_job()         :507/523（软删除 deleted_at）
```

- Monitor 侧接口：[sync.py](../../monitor/src/monitor/app/routers/sync.py#L56) `:56`（job）、`:83`（delete）。
- 特性：异步非阻塞，失败只写日志、不告警（[monitor_sync_client.py](../../src/swe/app/crons/monitor_sync_client.py) 模块说明）。
- 因此「停同步」= **不再把任务定义写进旧表**，旧表从此只保留历史行。

### 9.2 SWE 侧全部写入触发点

**创建只是其中一条**。下表是 [manager.py](../../src/swe/app/crons/manager.py) 中所有 Monitor 调用点：

| # | 触发场景 | 函数 | 写入 |
|---|---|---|---|
| 1 | 创建/更新任务定义 | `_persist_job_definition` `:597` | `sync_job` |
| 2 | 开启批调度 | `enable_batch_dispatch_for_parent` `:867` | `sync_job`（旧批下线后自然消失） |
| 3 | 删除任务 | `delete_job` `:1305` | `delete_job` |
| 4 | 暂停任务 | `pause_job` `:1343` | `sync_job` |
| 5 | 恢复任务 | `resume_job` `:1389` | `sync_job` + 标记已读 |
| 6 | **连续失败自动暂停** | `_sync_auto_paused_task` `:2057` | `sync_job`（非用户操作，最易漏） |
| 7 | 标记已读 | `mark_task_read` `:1527` | 调 `/monitor/cron/jobs/{id}/mark-read`，写执行已读，不动 job 表 |
| 8 | 执行记录上报 | `_sync_execution_to_monitor` `:2350` | `record_execution`，写 `swe_cron_executions`，不动 job 表 |

只要旧任务还能被暂停/恢复/删除，或因子任务/模型连续失败被自动暂停，旧表就会继续被写。**「前端新建切到 Scheduler」只去掉了第 1 条。**

### 9.3 不能一起停的接口

| 接口 | 写入 | 能否停 |
|---|---|---|
| `POST /monitor/sync/job`、`DELETE /monitor/sync/job/{id}` | `swe_cron_jobs` | **要停的就是它** |
| `POST /monitor/sync/execution`（`:112`） | `swe_cron_executions` | **不能停**：执行记录、子任务、通知的数据源 |
| `POST /monitor/sync/notifications/{id}/sent`、`/failed`（`:190/208`） | 通知回执 | **不能停**：通知投递状态靠它回写 |

所以停同步要精确到 job 两个接口，而不是关掉整个 `/monitor/sync` 路由。

### 9.4 前置条件与验收

前置（同时成立才可停）：

1. 读方已全部切到 V2（S2–S4 完成），否则旧表冻结后会显示过期状态。
2. `jobs.json` 无 enabled 的业务任务（系统任务走 Scheduler，不经 Monitor：`system_bridge.py` 只引用 Scheduler URL，可排除）。
3. 线上 `/monitor/sync/job`、`/monitor/sync/job/{id}` 请求量为 0。**不能只看代码路径**，写入分散在 6 个函数里。

两种错误顺序的后果：

| 做法 | 后果 |
|---|---|
| 读方未切完就停 | 新任务不再出现、旧任务状态不再更新，看板静默过期 |
| 一直不停 | 双源漂移，旧表始终无法冻结，下线目标未达成 |

验收：

- 两个接口请求量归零；旧表 `updated_at` 不再产生新值（除历史行）。
- 看板任务数、状态分布与 V2 视图一致，无「任务消失」或「状态停在旧值」。

### 9.5 当前没有关闭开关

`MonitorSyncClient._enabled = bool(base_url)`，而 `get_monitor_api_url()` 在环境变量为空时会回落到默认值 `http://localhost:9090/api`：

```python
url = os.environ.get("SWE_MONITOR_API_URL")
if url:                    # 空字符串是 falsy
    return url.rstrip("/")
return DEFAULT_MONITOR_API_URL   # 于是仍然启用
```

即**目前没有任何配置能关掉同步**，只能改代码：给工厂加显式关闭参数，或直接删调用。若要「先软停观察」，必须先把开关做出来。

### 9.6 前端切到 Scheduler 后的判断

「创建切走」不等于「同步可以不管」。逐项核对，只有全绿才算停掉：

| 前端操作 | 当前后端 | 切 Scheduler 后 |
|---|---|---|
| 创建任务 | SWE `manager` → `sync_job` | 不再写旧表 |
| 编辑任务 | SWE `_persist_job_definition` → `sync_job` | 需确认 |
| 暂停 / 恢复 | SWE `pause_job` / `resume_job` → `sync_job` | 需确认 |
| 删除任务 | SWE `delete_job` → `delete_job` | 需确认 |
| 列表 / 详情 | SWE `/cron/jobs` 或 Scheduler `/scheduler/cron/jobs` | 决定读方是否还要 V2 改造 |
| 标记已读 | `mark-task-read`（写执行表） | 不影响 job 表 |
| 自动暂停（失败） | `_sync_auto_paused_task` → `sync_job` | 只要旧任务还被执行就仍会发生 |

存量任务才是决定因素：

| 旧任务处置 | 对同步的影响 |
|---|---|
| 全部禁用/删除 | 触发点 3–6 都不再发生，同步自然静默 |
| 保留继续跑 | 每次暂停/恢复/删除/自动暂停都会写，关不掉 |
| 自然到期 | 期间仍会写，到期前不能删同步代码 |

### 9.7 建议

1. 先按 §9.6 逐操作核对前端 → 后端映射，而不是只确认「创建」。
2. 明确旧任务处置方案（禁用/删除/到期）。
3. 线上观察 sync/job 请求量，归零后把「停同步」并入删除调用，不再单独立项。

## 10. 后续：旧版任务功能下线后需重新评估

**已确定的决策（2026-11-30）**：先下线旧版任务相关功能——旧任务 CRUD、旧批调度、迁移功能；`swe_cron_jobs` 的下线改造等这轮下线完成后再重新分析。届时本文的结论可能部分失效，需按下表重算。

| 需重算的项 | 原因 |
|---|---|
| §2.2 读方清单 | 旧任务 CRUD 下线后，列表/详情/编辑相关读方可能整块消失 |
| §4 分派表 | 功能被删则对应任务直接作废，不再是「改造项」 |
| §8 耦合关系 | 编排链随功能删除而解体，可能不再需要分组协作 |
| §9.2 触发点 | 旧任务不再被执行后，3–6 号触发点自然消失，「停同步」退化为删死代码 |
| §9.4 前置条件 | 若 `jobs.json` 整体作废，「是否有 enabled 业务任务」的判据不适用 |
| P0-1 / P0-2 | 若保留的读方极少，可能不需要统一口径或补 `subscription_key` |
| §3.2 兼容投影拆除 | 若读方全部消失，可直接删投影，不必先切读 |

建议保留的判据（届时仍需验证，不能靠推断）：

- 线上 `/monitor/sync/job*` 请求量是否真的为 0；
- `swe_cron_jobs` 是否还有非历史的读写（按 `updated_at` 与代码引用双向确认）；
- V2 侧是否已覆盖所有保留功能的字段需求（尤其 `subscription_key`、`status` 推导）。

## 11. 附：本次梳理的方法与口径

- 匹配规则：`swe_cron_jobs\b`，显式排除 `swe_cron_jobs_v2`。
- 作者归属：对引用行执行 `git blame HEAD`，按所在函数聚合，再用功能首个提交交叉验证；列表中的负责人即「最近修改该取数行的人」。
- 注意：Windows 工作区文件为 CRLF、仓库 blob 为 LF，直接对工作区 `git blame` 会把所有行判为 `Not Committed Yet`，必须显式指定 `HEAD`。
- 工作区当前有 39 个未提交文件（均为 V2 批调度重试相关），不影响上述归属。
