# 定时任务依赖设计

## Context

### 现有触发与派发链路

```
平台普通触发器 ──POST /scheduler/cron/ordinary/callback──┐
平台批触发器   ──POST /scheduler/cron/batch/callback─────┤
                                                         ▼
                                   ManagedSchedulingService.accept
                                     ├ 事务外：日历准入 admission（外部 HTTP）
                                     └ 事务内：_accept_locked
                                          ├ 命中跳过原因 -> 只写触发回执
                                          └ 命中 -> ExecutionStore 建执行行（queued）
                                                    ├ 普通：dispatch_registered 直派
                                                    └ 批：由 ManagedRecoveryWorker 按模型池容量领取
```

关键事实：

- 统一执行队列是 `swe_cron_execution_runs`，`not_before_at` 表示最早可派发时间，`status` 从 `queued` 开始。`work_query.rows()` 的 SQL 已包含 `AND (r.not_before_at<=%s OR r.not_before_at IS NULL OR {INVALIDATED})`，未来时间的行不会被扫描。
- 派发循环 `ManagedRecoveryWorker._dispatch_scope` 先 `capacity.prepare(scope)` 拿 scope lease，拿不到就跳过整个 scope；拿到后按页遍历可派发行。
- scope lease 在 `swe_cron_dispatch_scope_leases`，主键 `(source_id, provider_id, model_id)`，条件更新抢占、带过期时间，是「模型池作用域级互斥」。
- 触发回执 `swe_cron_managed_trigger_receipts` 已经是批看板的批次行来源（Monitor `managed_board_sql.py` 的 `board_receipts`）。
- 通知与未读只在 `status='success'` 时触发（`managed_results._success_values`、`managed_notifications`）。`skipped` 不计失败、不进每日补跑、不影响容量。
- workflow 占位符：`WorkflowValueMapping(source=literal/env/runtime/secret, key, value, prefix)`，`WorkflowSuccessRule(path, equals)`；`env` 来自 `load_tenant_runtime_env`，`sapId` 是 SWE 侧租户环境变量。Scheduler 没有这份环境。

### 关键约束

1. 依赖探测要用 `env.sapId` 等 SWE 侧取值，所以判定执行方只能是 SWE，Scheduler 只负责调用与状态管理。
2. 上游 HTTP 不能占用用户任务事务或批次行锁，必须在事务外完成，结论冻结后在事务内使用。
3. 等待中的批次不能进入可派发扫描，否则会占队头或占容量。
4. 不能新增执行状态枚举值，现有大量 SQL 按 `status IN (...)` 白名单，新增值会到处漏判。

## Decisions

1. **探测落在 SWE，Scheduler 只做编排。** 新增内部接口 `POST /api/internal/cron/dependencies/check`。Scheduler 传依赖定义快照与身份上下文，SWE 解析 `env`/`secret`/日期占位符、发请求、按 `success` 规则返回结构化结论。理由：`env.sapId` 与凭据只在 SWE 侧可得，复制到 Scheduler 会形成第二套凭据与占位符语义。
2. **判定在受理事务外。** 与现有日历 `admission` 同层：先取结论，再进 `_accept_locked` 事务。结论写入执行快照（`dispatch_meta_json.dependency_admission`）与批次依赖行。
3. **等待不新增 status，只用 `not_before_at` + 批次依赖行。** 等待成员保持 `queued`、`not_before_at` 在未来，`work_query.rows()` 自然过滤；批次依赖状态放独立表，执行状态机不动。
4. **首次使用文档中的「第二次探测」是滚动重查，不是新调度周期。** 周期内不新建执行行，只更新 `next_check_at`；就绪后把已有成员的 `not_before_at` 置为当前时间，回到原 `dispatch_order` 排队。
5. **普通任务跳过要落执行行。** 现有 `_accept_locked` 的跳过分支只写回执，不建执行行，用户在执行记录里看不到。依赖跳过必须建一条终态 `skipped` 的执行行（`error_code=cron_dependency_not_ready`），否则「只进执行历史」无法成立。已确认 `skipped` 不触发通知、不加未读、不计失败。**每日补跑是例外**：它是后台扫描而非用户触发的业务执行，未就绪时直接跳过，不建执行行，避免每天产生一条无意义记录。
6. **并发控制两层。** 第一层复用 scope lease：在 `_dispatch_scope` 拿到 permit 之后、遍历待派发行之前处理本 scope 到期的等待批次，保证同一模型池只有一个实例在重查。第二层对批次做条件更新：`UPDATE swe_cron_batch_dependencies SET next_check_at=?, version=version+1 WHERE batch_id=? AND status='waiting' AND next_check_at<=? AND version=?`，影响行数为 0 表示已被其他执行者处理，直接跳过。理由：scope lease 粒度是模型池，不保证批次唯一。
7. **依赖定义引用 + 受理时冻结快照。** 任务只存 `dependency_id + version`；受理时把解析后的完整定义写入批次依赖行的 `snapshot_json`。运行中改定义不影响已受理批次，新触发用新版本。
8. **父依赖继承、只查父。** 成员（广播子任务）不写依赖配置，前端只读展示「继承自父任务」。批受理时只对父任务定义做一次判定，批次内所有成员共用同一结论。
9. **日期占位符冻结为批次业务日。** `date` 来源在受理时取一次北京时间业务日，写入快照；跨日重查沿用快照值，避免 22:00 受理、00:10 重查取到次日。
10. **删除保护用任务定义反查，不新增引用表。** 删除前对 `swe_cron_jobs_v2.spec_json` 做 JSON 反查（低频操作），命中则拒绝。保持三张新表。
11. **手动强制运行需要管理权限。** 复用现有 manager/admin 判定；请求体加 `ignore_dependencies=true`，服务端校验权限后跳过判定，并在批次/执行 meta 写 `dependency_forced_by`、`dependency_forced_at`。
12. **调试与调度探测记录同表。** `source` 字段区分 `debug` / `schedule`，调试记录的 `batch_id`、`execution_id` 为空。

## Data model

时间字段统一北京时间 naive，与现有表一致。

```sql
CREATE TABLE swe_cron_dependencies (
  dependency_id     VARCHAR(64)  NOT NULL,
  tenant_id         VARCHAR(128) NOT NULL DEFAULT '',
  source_id         VARCHAR(128) NOT NULL DEFAULT '',
  name              VARCHAR(128) NOT NULL,
  method            VARCHAR(8)   NOT NULL DEFAULT 'GET',
  url               VARCHAR(2048) NOT NULL,
  headers_json      JSON NULL,
  query_json        JSON NULL,
  body_json         JSON NULL,
  success_json      JSON NOT NULL COMMENT '{"path":[...],"equals":...}',
  timeout_ms        INT NOT NULL DEFAULT 10000,
  enabled           TINYINT NOT NULL DEFAULT 1,
  version           INT NOT NULL DEFAULT 1,
  last_trial_at     DATETIME(6) NULL,
  last_trial_ok     TINYINT NULL,
  last_trial_text   VARCHAR(1024) NULL,
  created_by        VARCHAR(128) NOT NULL DEFAULT '',
  created_at        DATETIME(6) NOT NULL,
  updated_by        VARCHAR(128) NOT NULL DEFAULT '',
  updated_at        DATETIME(6) NOT NULL,
  PRIMARY KEY (dependency_id),
  KEY idx_scope (tenant_id, source_id, enabled)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE swe_cron_dependency_checks (
  check_id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  source_id         VARCHAR(128) NOT NULL DEFAULT '',
  tenant_id         VARCHAR(128) NOT NULL DEFAULT '',
  agent_id          VARCHAR(128) NOT NULL DEFAULT '',
  job_id            VARCHAR(128) NOT NULL DEFAULT '',
  batch_id          VARCHAR(64) NULL,
  execution_id      VARCHAR(64) NULL,
  receipt_id        VARCHAR(64) NULL,
  dependency_id     VARCHAR(64) NOT NULL,
  dependency_version INT NOT NULL,
  source            VARCHAR(16) NOT NULL DEFAULT 'schedule',
  checked_at        DATETIME(6) NOT NULL,
  ready             TINYINT NOT NULL,
  http_status       INT NULL,
  latency_ms        INT NULL,
  reason            VARCHAR(64) NULL,
  response_digest   VARCHAR(512) NULL,
  PRIMARY KEY (check_id),
  KEY idx_batch (batch_id, checked_at),
  KEY idx_job (tenant_id, source_id, agent_id, job_id, checked_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE swe_cron_batch_dependencies (
  batch_id          VARCHAR(64) NOT NULL,
  tenant_id         VARCHAR(128) NOT NULL DEFAULT '',
  source_id         VARCHAR(128) NOT NULL DEFAULT '',
  parent_job_id     VARCHAR(128) NOT NULL DEFAULT '',
  status            VARCHAR(16) NOT NULL COMMENT 'waiting|ready|exhausted',
  snapshot_json     JSON NOT NULL,
  ready_at          DATETIME(6) NULL,
  next_check_at     DATETIME(6) NULL,
  deadline_at       DATETIME(6) NOT NULL,
  last_reason       VARCHAR(64) NULL,
  version           INT NOT NULL DEFAULT 1,
  created_at        DATETIME(6) NOT NULL,
  updated_at        DATETIME(6) NOT NULL,
  PRIMARY KEY (batch_id),
  KEY idx_due (status, next_check_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

任务定义新增字段（`CronJobSpec` / `ManagedCronJobSpec`）：

```json
{
  "dependencies": [{ "dependency_id": "DEP_X", "version": 3 }],
  "dependency_poll_interval_seconds": 300,
  "dependency_max_wait_seconds": 28800
}
```

`dependency_*` 字段对普通任务无意义，保存时忽略或拒绝；读取时普通任务不展示。

## Interfaces

| 方法 | 路径 | 归属 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/cron/dependencies` | SWE | 分页查询，按 tenant/source 隔离，支持名称/启用筛选 |
| POST | `/api/cron/dependencies` | SWE | 新建，返回 `dependency_id` 与 `version` |
| PUT | `/api/cron/dependencies/{id}` | SWE | 更新，`version` 乐观锁 |
| DELETE | `/api/cron/dependencies/{id}` | SWE | 被任务引用时拒绝 |
| POST | `/api/cron/dependencies/{id}/debug` | SWE | 示例参数试跑，返回状态码/耗时/摘要/判定结论 |
| POST | `/api/internal/cron/dependencies/check` | SWE | Scheduler 调用的探测入口 |

内部探测请求体：

```json
{
  "identity": {
    "tenant_id": "t1", "source_id": "s1", "agent_id": "default",
    "job_id": "job-1", "user_id": "sap_xxx",
    "batch_id": "b-1", "execution_id": "e-1", "receipt_id": "r-1"
  },
  "business_date": "2026-12-02",
  "dependencies": [ { "dependency_id": "DEP_X", "version": 3, "definition": { } } ]
}
```

响应体：

```json
{
  "results": [
    {
      "dependency_id": "DEP_X",
      "ready": false,
      "http_status": 200,
      "latency_ms": 123,
      "reason": "not_ready",
      "path_value": "0",
      "response_digest": "..."
    }
  ]
}
```

`ready` 为 `false` 时 `reason` 取 `not_ready` / `timeout` / `http_error` / `invalid_json` / `missing_path` / `value_mismatch` / `unavailable`。

## Scheduler flow

### 普通触发

```
accept()
  ├ 日历 admission（已有）
  ├ 若 spec.dependencies 非空：
  │   ├ 组装身份 + business_date + 快照
  │   ├ 调 SWE check（并发，总耗时 = 最慢单依赖超时）
  │   └ decision.dependency = { ready: bool, failing: [...], forced: false }
  └ _accept_locked()
      ├ decision 全就绪 -> ExecutionStore 建执行行 -> 返回 accepted
      └ 否则 -> 建执行行，status 直接置 skipped，
                 error_code=cron_dependency_not_ready，
                 写回执（status=skipped, reason=cron_dependency_not_ready），
                 落 dependency_checks 记录
```

### 批触发

```
accept()
  ├ 日历 admission
  ├ 父依赖判定（同普通）
  └ _accept_locked()
      ├ 建批次与成员执行行（queued）
      ├ 就绪：batch_dependencies.status=ready, ready_at=now
      └ 未就绪：status=waiting,
                next_check_at=now+poll_interval,
                deadline_at=now+max_wait,
                成员 not_before_at=next_check_at,
                落 dependency_checks 记录（父任务身份）
```

### 重查（每轮 recovery）

```
ManagedRecoveryWorker.tick()
  └ _dispatch_scope(scope)
      ├ permit = capacity.prepare(scope)；拿不到则跳过本 scope（复用现有 lease）
      ├ 【新增】dependency_lane(scope, permit)
      │   ├ 取 status='waiting' AND next_check_at<=now AND scope 匹配的批次（limit）
      │   ├ CAS 推进 next_check_at -> 抢到者才探测
      │   ├ 调 SWE check
      │   ├ 全就绪：status=ready, ready_at=now,
      │   │         成员 not_before_at=now（保持 dispatch_order）
      │   ├ 未就绪：next_check_at=now+interval
      │   └ now>deadline_at：status=exhausted,
      │         成员置 skipped（reason=依赖等待超时）
      └ 继续原有 rows 遍历派发
```

### 手动运行与补跑

- 手动批运行入口 `run_batch` 增加 `ignore_dependencies` 参数；有管理权限且为真时跳过判定，写审计。
- 每日补跑在入队前做同样判定；未就绪直接按跳过处理，不创建补跑执行行。

## Failure handling

| 情形 | 处理 |
| --- | --- |
| 单依赖超时 | `reason=timeout`，动作视为未就绪；普通跳过、批继续等待 |
| 非 2xx | `reason=http_error`，记录 `http_status` |
| 响应非 JSON / 路径不存在 | `reason=invalid_json` / `missing_path` |
| 判定值不匹配 | `reason=value_mismatch`，记录实际取值摘要 |
| 内部探测接口不可用 | `reason=unavailable`；普通跳过，批保持 `waiting` 下轮重试 |
| 依赖定义停用/删除 | 保存与触发拒绝；已受理批次按快照继续 |
| 等待超时 | 批次 `exhausted`，成员 `skipped`，不计失败 |
| 任务停用/删除 | 沿用现有失效水位，等待批次立即失效 |

## Compatibility & rollout

- 旧任务无 `dependencies` 字段，读取为未配置，行为不变。
- `ALLOWED_SPEC_KEYS` 增加 `dependencies`、`dependency_poll_interval_seconds`、`dependency_max_wait_seconds`；`request_hash` 随定义变化，定义版本递增。
- 上线顺序：SWE（表 + 依赖 CRUD + 内部探测）→ Scheduler（判定 + 等待 + 重查）→ Monitor（看板字段）→ Console（页面）。反向部署会出现能配置但不生效。
- 回退：先停用依赖配置入口，清空等待批次，再回退代码；`skipped` 执行行保留，不影响历史语义。

## Testing

- 单元：依赖定义校验（方法/URL/超时/占位符/凭据 header）、判定规则（路径/值/非 JSON）、普通跳过建 skipped 行、批 waiting 转移、CAS 幂等、超限 exhausted。
- 集成：MySQL 下 `not_before_at` 过滤、scope lease 竞争、批次 CAS 并发、分页查询索引。
- 端到端：普通就绪/未就绪、批就绪直接派发、批未就绪等 1 个周期后放行、等待期其他批次照常、手动强制运行、补跑受约束。
- 兼容：无依赖旧任务回归列表/详情/触发/通知。
