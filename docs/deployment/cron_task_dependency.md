# 定时任务依赖部署说明

## 变更内容

新增三张表、SWE 依赖管理接口与内部探测接口、Scheduler 受理判定与周期重查、Monitor 看板字段与依赖明细查询、Console 依赖管理页与任务【依赖配置】标签。

## 数据库

在 SWE、Scheduler、Monitor 共库手工执行：

```bash
mysql -h <host> -u <user> -p <database> < scripts/sql/cron_task_dependency.sql
```

结构只读核对：

```bash
mysql -h <host> -u <user> -p <database> < docs/deployment/cron_phase2_schema_audit.sql
```

三张表：

| 表 | 用途 |
| --- | --- |
| `swe_cron_dependencies` | 依赖定义、版本、审计字段 |
| `swe_cron_dependency_checks` | 每次探测明细，按 `batch_id` 与检查时间建索引 |
| `swe_cron_batch_dependencies` | 批次依赖状态、就绪时间、下次检查与截止时间 |

Scheduler 与 Monitor 启动时会做只读结构校验：表或列缺失时直接拒绝启动，不会隐式建表或修复。

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SCHEDULER_DEPENDENCY_CHECK_RETENTION_DAYS` | `30` | 探测记录保留天数，取值 1–365，非法回退默认值 |
| `SCHEDULER_SWE_INTERNAL_API_BASE_URL` | 空 | Scheduler 调用 SWE 依赖探测接口的地址。为空时探测返回不可用 |
| `SWE_INTERNAL_TOKEN` | 空 | SWE 与 Scheduler 必须配置相同的非空服务凭据。内部探测校验 `X-Internal-Token: Bearer <token>`，缺少凭据时返回 401 |
| `SWE_SOURCE_ROUTES` | 空 | 沿用现有来源路由，依赖探测与 Cron 回调使用同一地址解析 |

## 默认值

| 配置 | 默认值 | 位置 |
| --- | --- | --- |
| 单依赖超时 | 10000 毫秒 | 依赖定义，逐接口可配 |
| 批检查周期 | 300 秒 | 任务【依赖配置】 |
| 批等待上限 | 28800 秒（8 小时） | 任务【依赖配置】 |
| 探测记录保留 | 30 天 | 环境变量 |

普通任务不提供检查周期与等待上限：受理时只判定一次，未就绪即建一条 `skipped` 执行记录并跳过，不发送通知、不增加未读。

## 上线顺序

1. 执行 DDL。
2. 发布 SWE（依赖 CRUD、调试、内部探测接口、执行记录写入）。
3. 发布 Scheduler（受理判定、批次等待、周期重查、手动强制运行、补跑约束）。
4. 发布 Monitor（看板依赖字段、筛选、依赖明细查询）。
5. 发布 Console（依赖管理页、任务依赖配置标签、批看板与详情）。

顺序错误会出现「能配置但判定不生效」或「判定生效但看板不显示」。旧版文件任务不受影响，未配置依赖的任务行为与升级前一致。

启用依赖任务前，确认 Scheduler 到 SWE 的内部路由能透传服务凭据及租户、来源、Agent 和用户身份头，并验证同一批次跨日重查仍使用受理时的定义版本和业务日。

## 回退

1. 先停用依赖配置入口（Console 回退或隐藏标签）。
2. 清理仍处于 `waiting` 的批次：后续重查会把它们推进到 `exhausted` 并标记成员跳过；也可以直接停用相关任务，等待批次按失效水位取消。
3. 再回退 Scheduler、Monitor、SWE、Console 代码。
4. 三张新表可保留，回退后的代码不读它们，不影响既有表。

`skipped` 执行记录保留，语义与现有跳过一致：不计失败、不进每日补跑、不影响自动暂停与容量统计。

## 验收要点

- 普通任务：未就绪时不派发，执行记录出现跳过与具体依赖原因。
- 批任务：未就绪时批次在看板显示「等待依赖」，其他批次照常派发；就绪后按原顺序放行；超限后成员跳过。
- 手动运行：默认受约束，管理权限可忽略依赖强制运行并留下审计。
- 每日补跑：依赖未就绪的任务不被补跑。
- 并发：多实例下同一批次同一周期只产生一条探测记录。
