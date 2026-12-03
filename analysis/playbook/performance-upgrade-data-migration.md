# 性能优化版本部署与历史数据迁移

适用范围：本文描述 NAS session/journal 格式升级的操作步骤。“会话元数据入
MySQL、内容保留 NAS”的方案已落地，当前默认仍为 `legacy`，可通过
`SWE_CONVERSATION_STORAGE_AUTHORITY=mysql-metadata` 启用；具体迁移与回退步骤见
[会话元数据迁移](conversation-metadata-migration.md)，不要再按本文第 12 节的历史设计阶段描述操作。此前窗口丢失许可已由 ADR 0045 替代；本文现行 NAS 格式升级仍有各自的停写、备份和完整校验要求。

核对日期：2026-10-19。分析范围为当前 `perf/event-loop-optimization` 分支可达、提交日期在 2026-10-12 至 2026-10-19 的记录，截止 `49de04011`，包含合入分支的提交。GitNexus 绑定仓库根（CoPaw），索引 commit 与该 HEAD 一致；结论另经源码核对。未将工作区未提交改动作为发布内容，也未执行生产部署或数据迁移。

## 1. 部署结论

建议分两次上线：

1. **先部署新版代码，保持新格式开关为空。** 历史 session 和 checkpoint 可以继续使用；事件循环、SSE、Shell、临时缓存和 MySQL 驱动优化不要求搬迁历史数据。部署前完成新驱动的真实数据库兼容验证。如果同时升级本周 Scheduler 代码，先添加 `is_final` 列。
2. **生产 NAS 验收通过后，再按租户转换存量数据。** session v3 与 checkpoint journal v2 可分别启用；全体旧 writer 退出、停写、备份、预览、显式迁移、完整校验和回退演练缺一不可。

两个开关只决定符合条件的新对象采用什么格式，不自动转换历史对象：

```text
SWE_SESSION_V3_TENANTS=
SWE_CHECKPOINT_V2_TENANTS=
```

已经存在 v3 session 或 v2 journal 时，清空开关仍会继续读写新格式。此时不能让不支持新格式的旧镜像重新访问数据目录。

截至本次核对，[OpenSpec 6.3](../../openspec/changes/bound-long-session-memory/tasks.md) 仍未完成：真实两 Pod、生产等价 StorageClass、旧 writer 全退出及生产灰度均无完成证据。当前可以准备部署和迁移，不能把本地验证解释为新格式已满足生产启用条件。

## 2. 本周提交与迁移影响

| 提交 | 变化 | 历史数据操作 |
| --- | --- | --- |
| `ed5c6c148`、`498f92764`、`2311b7506`、`cbd3238c9`、`0775ad821`、`27bd7c886`、`b07bd5c49` | 同步热点移到 worker、限制工具历史读取、异步准备与 TLS/schema 复用 | 保留原数据；无需批量转换 |
| `159cfb292`、`4a0d41b3e`、`77da6c76a`、`e88bbd6b3` | SSE 回放有界、慢订阅隔离、SSE/Shell 批量写盘 | 无需转换历史 session/checkpoint；上线前排空活动请求 |
| `f2ffc9100`、`ddb683634` | 临时缓存有界、完成任务释放、summary 上下文隔离 | 无需清理用户历史；不以删除 memory 文件作为升级步骤 |
| **`626db7df5`**、`c34b53852` | checkpoint 分段、终态 turn 冷存储、维护 CLI、备份适配及导出修复 | 唯一需要独立安排的性能优化存储格式迁移，见下文 |
| `c71ff6c3b` | 存储状态与操作指标 | 无需数据转换，供灰度观察 |
| `cd236c93c`、`15710fb19` | 本地存储原语验证、历史脱敏副本迁移与旧版回读 | 提供演练依据，不会自动迁移线上数据 |
| `6d1616139`、`1193db7a4`、`a13bbfa88` | Tracing 写入确认、背压和有界关闭 | 无需重建历史 trace；退出前排空并确认写入结果 |
| **`94fcc1326`**，及 `3fb4328ca`、`5d6cdacea`、`7a70c78a3` | 核心切换官方 MySQL 异步驱动并修复连接关闭 | 数据库地址/库/表沿用，无需导出导入或重建历史表；需更新镜像依赖和验证真实连接 |
| **`f4eb7d28e`** | 定时批执行被替代标记 `is_final` | 独立 DDL，必须在相关 Scheduler writer 升级前执行；不清洗历史记录 |

`49de04011` 的 Shell pip 安装拒绝属于安全行为变更，不是数据迁移。新镜像依赖应在构建阶段安装。

## 3. 第一阶段：保留旧格式发布

1. 固定目标镜像 digest 和旧镜像 digest，检查目标包含上表的存储导出修复与数据库关闭修复。不能仅凭分支名认定生产已包含提交。
2. 盘点现网是否已存在 `schema_version=3` 的 session、`state-v2.json`、`.turn-ledger`。若已有新格式，所有访问它的程序都必须支持新格式，不能按“全是旧数据”的方式混跑旧 writer。
3. 备份工作目录、密钥目录和数据库，记录 PVC、路径、租户/来源/Agent 对应关系及快照时间。镜像默认使用 `/app/working`、`/app/working.secret`，实际以挂载和环境变量为准。
4. 保持两个格式开关为空，替换全部相关 Pod/worker/CLI/cron/维护与备份工具。下线前停止接收新任务并排空活动请求、Shell、SSE producer 与 Tracing writer，检查关闭超时及未确认写入日志。
5. 验证旧会话打开、追加消息、Stop/恢复、分享、定时任务、数据库业务查询及 Tracing 新增记录；此阶段不需要执行 `memory-storage ... migrate --apply`。

核心镜像已通过 `.[ollama,mysql]` 安装依赖；自行打包时要包含 `mysql` extra，固定 `mysql-connector-python==26.7.0`。原 `SWE_DB_*` 配置沿用，密码仍走原有 `SWE_DB_ACCESS` 解析。独立 market/monitor/scheduler 未纳入核心驱动替换，不能顺带删除它们的旧驱动依赖。

在隔离 MySQL/TDSQL 验证认证、TLS、代理 prepared statement、事务、命名锁、中文/emoji 和关闭行为。现有 smoke test 为 `tests/integrated/test_database_mysql.py`，会建表删表，只能针对隔离测试库配置后运行；未配置时跳过不等于验收通过。配置和期限见 [database-access.md](../../docs/database-access.md)。

### 同步升级 Scheduler 时的 SQL

在执行记录所在数据库先检查：

```sql
SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME = 'swe_cron_executions'
  AND COLUMN_NAME = 'is_final';
```

不存在时执行 [cron_execution_is_final.sql](../../scripts/sql/cron_execution_is_final.sql)：

```sql
ALTER TABLE swe_cron_executions
    ADD COLUMN is_final TINYINT(1) NOT NULL DEFAULT 1
    COMMENT '是否为当前有效执行记录：1有效，0已被后续执行替代'
    AFTER dispatch_attempt;
```

该脚本不是可重复执行的幂等脚本；已存在时核对定义，不重复 ADD。评估实际大表 DDL 的锁与发布窗口。初始化程序不会自动补列，新库也需要该步骤。历史行按默认值视为 1，**不执行历史 UPDATE、推算最后一条或批量重置**。完成 Scheduler writer 切换，避免新旧写入规则混用。语义见 [cron-execution-final-marker.md](cron-execution-final-marker.md)。

## 4. 第二阶段前置：真实存储验收与盘点

在两个不同节点的 Pod 上挂载同一生产等价 RWX PVC，验证跨客户端 flock 互斥、持锁进程退出后接管、rename 可见性、文件/目录 fsync 和硬链接独占发布，再执行崩溃恢复与迁移后新增写入的回退演练。

模板为 [session-nas-lock-verification-job.yaml](../../deploy/session-nas-lock-verification-job.yaml)。必须替换不可变镜像、PVC 和本次专用共享测试子目录；不能把 `/mnt/sessions` 原样指向业务 sessions 根。核对两 Pod 实际落在不同节点，收集 imageID、PVC/PV/StorageClass、挂载参数、两份 JSON 与退出码。该原语 Job 通过后，还要在同一挂载上补做存储恢复与回退用例；单独通过 Job 不等于全部完成。

维护清单至少包含：物理 workspace、运行时租户 ID、来源、Agent、sessions 目录、session ID/user ID、dialog 目录、Chat UUID、原 schema/revision/epoch、记录数、文件数/字节数、校验结果和备份位置。

- session 目录由 Runner 的实际 workspace 决定：`<workspace>/sessions`。
- journal 目录由 MemoryManager 的实际 working_dir 决定：`<working_dir>/dialog/<chat UUID>`，不要假定为 `memory/dialog`。
- workspace 可能按来源和 Agent 分层，不要只处理 `~/.swe/<用户名>` 一层。
- CLI 的 `--user-id` 是 session 文件寻址参数，不是租户开关。文件名规则为 `sanitize(user_id)_sanitize(session_id).json`；user ID 为空时为 `sanitize(session_id).json`。应从原请求/会话身份核对，不按下划线盲拆文件名。
- allowlist 精确比较执行上下文中 `get_current_tenant_id()` 的原值；它与用于路径解析的 `resolve_runtime_tenant_id()` 结果不是同一个概念。HTTP 中间件绑定的是解析出的 tenant ID，cron 绑定的是任务执行上下文的 tenant ID。不要把编码后的 scope 目录名、source ID、Agent ID 或 session 的 user ID直接当成名单值。

完整保留 session JSON 与同目录 `.turn-ledger`、整个 dialog（含 batches、各 epoch、元数据和删除标记），以及租户配置、Provider 密钥、相关其他业务文件。不单独复制根 JSON 作为新格式备份，不提前删除旧 events/不可变版本。

新格式应使用已适配的 Python 备份 worker（`src/swe/app/backup/worker.py`）：它核对复制前后提交根，pending 或根变化会拒绝。旧 `scripts/backup/compress.sh` / `decompress.sh` 遇新格式会主动拒绝。恢复新格式要求空目标目录，禁止合并已有 generation；先在隔离空目录恢复并验证。生产迁移窗口仍应停写，不能只依赖备份前后比较替代排空。

## 5. 停写、备份和逐对象迁移

以下是操作模板，不是批量自动迁移脚本。路径、身份必须先从清单核对；在包含目标代码及真实依赖的维护容器内执行。示例采用仓库 `venv/bin/python`，镜像中对应 `/app/venv/bin/python`。

1. 暂停该租户所有入口及定时触发，排空执行，确认共享目录上旧 writer 为零；无法可靠隔离租户时安排整体停写窗口。停止后台备份/恢复/清理等并发维护。
2. 对最终停写状态做可恢复备份并记录数据计数、校验摘要与身份清单；预留旧数据、新分段/ledger、备份及导出所需空间和 inode。迁移保留旧数据，小文件数和占用可能上升。
3. 先处理一个租户的代表样本，再单并发逐对象执行。session 首次仍整体解析旧 JSON，维护进程需要容纳最大单文件，不能按常规点查内存预算设置迁移 Job。

### Session：旧 schema 1/2 → schema 3

```bash
# 替换为盘点确认的值；空 user ID 则设为 ''。
MIGRATION_SESSIONS_DIR='/actual/workspace/sessions'
MIGRATION_SESSION_ID='actual-session-id'
MIGRATION_USER_ID='actual-storage-user-id'

venv/bin/python -m swe memory-storage session \
  --sessions-dir "$MIGRATION_SESSIONS_DIR" \
  --session-id "$MIGRATION_SESSION_ID" --user-id "$MIGRATION_USER_ID" preview

# 核对预览后才执行发布；不加 --apply 的 migrate 仍只是预览。
venv/bin/python -m swe memory-storage session \
  --sessions-dir "$MIGRATION_SESSIONS_DIR" \
  --session-id "$MIGRATION_SESSION_ID" --user-id "$MIGRATION_USER_ID" migrate --apply

venv/bin/python -m swe memory-storage session \
  --sessions-dir "$MIGRATION_SESSIONS_DIR" \
  --session-id "$MIGRATION_SESSION_ID" --user-id "$MIGRATION_USER_ID" validate
```

预览/校验报告包含 `total`、`format`、`pending`；旧格式 validate 使用预览路径，新格式会遍历已提交冷记录。迁移完成后检查根 `schema_version=3`、完整校验 `pending=false`、总 turn 数与预览一致。迁移时 revision 可以增加，不能要求前后字节 hash 或 revision 完全相同。

热终态窗口按 64 条/256 KiB 控制；未结算、受保护状态不因迁移而丢弃，冷记录保留完整正文。短会话可能没有冷 turn，迁移后文件变多不代表错误。`agent.memory.content`、`task_runs` 等未纳入本次冷存储，不能承诺迁移后整体 RSS 显著下降。

### Checkpoint journal：旧 events → journal v2

```bash
MIGRATION_DIALOG_ROOT='/actual/workspace/dialog'
MIGRATION_CHAT_ID='11111111-1111-1111-1111-111111111111'

venv/bin/python -m swe memory-storage journal \
  --dialog-root "$MIGRATION_DIALOG_ROOT" --chat-id "$MIGRATION_CHAT_ID" preview

venv/bin/python -m swe memory-storage journal \
  --dialog-root "$MIGRATION_DIALOG_ROOT" --chat-id "$MIGRATION_CHAT_ID" migrate --apply

venv/bin/python -m swe memory-storage journal \
  --dialog-root "$MIGRATION_DIALOG_ROOT" --chat-id "$MIGRATION_CHAT_ID" validate
```

旧格式预览报告事件数、字节数、超大事件数和 epoch。迁移后 `state-v2.json` 为权威根，旧 `events.jsonl` 等遗留文件只作为旧副本保留，不再随新写入更新。完整核对所有 epoch 的事件、当前 checkpoint、水位、manifest、evidence 引用和归档消息；不要只比较当前 epoch 的计数。

CLI 一次只处理一个对象，没有自动扫描所有租户的批量入口。将实际返回 JSON 和退出码逐对象保存到受控维护记录；预览不代替完整清单盘点。损坏 JSON、未知 schema、缺段/坏 hash 等错误应阻止该对象继续上线，不能跳过损坏记录后计为成功。已迁移 journal 再次 migrate 可能只返回 `already_migrated`，仍需显式 validate。

预览会取得锁，可能新建锁文件；校验发现损坏的新 journal 可能写入持久 quarantine 标记。因此“预览不迁移”不应解释为目录内连锁/诊断文件都不会变化。pending 不手工删除，损坏隔离不自动解除；按协议恢复并重新完整验证后再开放写入。

## 6. 校验后按租户恢复流量

停写状态下先检查迁移前后完整 turn 内容、状态与顺序、Chat 绑定，以及 journal 的事件/epoch/checkpoint/归档引用。转换前后文件格式不同，使用导出后的语义逐字段比较与规范化摘要，不直接要求原始文件 SHA 相同。

通过后只恢复首个灰度租户，验证旧会话阅读、新消息追加、Stop、重启恢复、answer-turn、分享、cron 及归档分页。若还要让该租户的新对象使用新格式，在所有相关写入实例统一配置：

```text
SWE_SESSION_V3_TENANTS=<实际执行上下文tenant_id>
SWE_CHECKPOINT_V2_TENANTS=<实际执行上下文tenant_id>
```

多个租户用逗号分隔。两个格式可独立灰度；关闭任一开关仅停止相应的新对象采用新格式。所有能接触该租户数据的 Pod 都需支持已迁移格式，不能只升级接收灰度流量的一个 Pod。

观察迁移/恢复失败、pending、quarantine、热终态数量和字节、protected 状态、ledger 点查字节、journal 追加/读取字节及提交耗时，同时看容器内存、事件循环延迟、错误率和 NAS 延迟。异常先停止扩大灰度、暂停受影响对象写入，保留现场；不执行自动历史清理。本次实现不自动回收持久版本或孤儿 generation。

## 7. 回退路径

### 回退到仍理解 v2/v3 的代码

可以关闭新建格式 allowlist 并回退到确认支持该格式的镜像；已有对象保留新格式。检查备份工具和读写入口也保持兼容。

### 回退到不理解新格式的旧镜像

必须用新版维护工具对最新停写快照导出，包含迁移后的新增、修改和删除。直接恢复迁移前备份会丢失之后的新写入，直接启动旧 writer 访问遗留 events 文件也会漏数据。

```bash
# 目标文件/目录必须不存在；放在与业务源目录分离的回退准备区。
venv/bin/python -m swe memory-storage session \
  --sessions-dir "$MIGRATION_SESSIONS_DIR" \
  --session-id "$MIGRATION_SESSION_ID" --user-id "$MIGRATION_USER_ID" \
  export --destination /rollback-staging/sessions/actual-original-filename.json

venv/bin/python -m swe memory-storage journal \
  --dialog-root "$MIGRATION_DIALOG_ROOT" --chat-id "$MIGRATION_CHAT_ID" \
  export --destination "/rollback-staging/dialog/$MIGRATION_CHAT_ID"
```

session 导出为完整旧 schema 2；journal 导出包括旧 events 和 checkpoint/manifest/evidence/epochs/归档数据。只有 v2 journal 支持此导出；未迁移 journal 保留原目录。session 导出依赖同目录硬链接发布，所以 NAS 验收需覆盖该能力。

在全新恢复树中组合其他未变数据与这些导出，完整核对新增写入、删除 tombstone 效果和引用，再用目标旧镜像的隔离副本读回并继续写入。全部通过后，在停写窗口切换数据树及镜像；保留原新格式树，旧 writer 只访问旧格式树。不能靠删除 `state-v2.json` / `.turn-ledger` 实现降级。

数据库驱动回退本身不需要反向数据转换；只回退驱动可选确认兼容新存储的旧镜像。Scheduler 回退时保留新增 `is_final` 列及现有值，不为回退删列或重置历史。

## 8. 已有证据与本次核对边界

- [存储验证报告](../../docs/superpowers/specs/2026-10-16-memory-storage-verification-report.md)：本地两进程锁/崩溃恢复、合成迁移与回退，优化前 `ddb683634` 源码读取导出副本并继续写入；不等于旧生产镜像完整验收。
- [真实历史副本报告](../../docs/superpowers/specs/2026-10-16-memory-history-rehearsal-report.md)：17 个 session、4 份 journal 共 21/21 样本通过，380 个源文件字节不变；样本未产生冷 turn，也未跨 journal 分段，不能据此推断长会话收益或生产时长。
- [格式设计与操作说明](../../docs/superpowers/specs/2026-10-15-memory-phase2-design.md)：协议、写入方/读取方、恢复及增长边界。

本指引基于提交、源码、CLI 参数和既有验收材料，不包含现网数据盘点结果。最终停机时长、迁移资源和磁盘预算要在生产等价存储上用代表性大对象测量；本地毫秒级结果不能直接外推生产。

本次重新核对两个维护子命令的 `--help`；使用项目虚拟环境、`PYTHONPATH=src:tests/fakes` 运行 CLI、迁移/回退集成与新格式备份专项，共 **16 passed**。文档本地链接均存在。这些检查不涉及真实 MySQL、NAS 或生产数据。

## 9. 两个环境变量的准确含义

| 环境变量 | 命中名单时，新对象使用的格式 | 不负责的事情 |
| --- | --- | --- |
| `SWE_SESSION_V3_TENANTS` | 新建 session 使用 schema 3；热根 JSON 与 `.turn-ledger` 保存的冷 turn 配合读取 | 不自动转换已存在的 schema 1/2 session，不迁移整个 Agent memory |
| `SWE_CHECKPOINT_V2_TENANTS` | 尚无旧 checkpoint/events/epochs/manifest 的 Chat journal 初始化为分段 v2 | 不自动把既有 events.jsonl 转为分段，不控制 MySQL |

取值为逗号分隔、区分大小写、去掉每项首尾空格后的 tenant ID 精确匹配；空值或未配置表示没有新对象租户入选。`true`、`1`、`*` 都不是全局启用语法，只会当成普通 ID。

例如已确认执行上下文为 `tenant_id=alice`、`source_id=crm`，即使数据目录按 scope 编码，名单仍填上下文的 `alice`。该实现没有额外按 source/Agent 筛选，所以相同 tenant ID 的多个来源可能同时命中。若不同入口绑定了不同 tenant ID，需逐入口核对，不能用猜测补充名单。

```yaml
# 应用 Deployment 的 containers[].env 示例，不用于验证 Job。
- name: SWE_SESSION_V3_TENANTS
  value: "alice,bob"
- name: SWE_CHECKPOINT_V2_TENANTS
  value: "alice"
```

环境变量要通过应用 Deployment/ConfigMap 等部署配置统一更新并重启相关进程；仅在运维终端 export 不会改变已有应用 Pod。显式 `migrate --apply` 不受这两个名单限制：开关保持空也能转换指定旧对象，转换后的对象继续按新格式运行。

## 10. 第二步的具体执行与通过条件

### A. 生成一次性两 Pod 验证 Job

在仓库根、已有项目虚拟环境的运维机执行；这里仅生成和提交验证 Job，不触碰业务 session。先替换 namespace、目标镜像 digest、与业务相同的 RWX PVC。若使用等价测试 PVC，还须确认相同 StorageClass、挂载参数及节点环境。镜像内必须有 `/app/scripts/verify_session_nas_lock.py`。权限、服务账号和安全上下文按业务实际运行配置对齐。

```bash
export VERIFY_NAMESPACE='replace-namespace'
export VERIFY_IMAGE='replace-registry/swe@sha256:replace-digest'
export VERIFY_PVC='replace-rwx-pvc'
export VERIFY_RUN="swe-storage-verify-$(date +%Y%m%d%H%M%S)"

venv/bin/python - <<'PY' > /tmp/swe-storage-verify.json
import json
import os
from pathlib import Path
import yaml

job = yaml.safe_load(Path('deploy/session-nas-lock-verification-job.yaml').read_text())
name = os.environ['VERIFY_RUN']
labels = {'app': name}
job['metadata']['name'] = name
job['metadata']['labels'] = labels.copy()
template = job['spec']['template']
template['metadata']['labels'] = labels.copy()
pod = template['spec']
rule = pod['affinity']['podAntiAffinity']['requiredDuringSchedulingIgnoredDuringExecution'][0]
rule['labelSelector']['matchLabels'] = labels.copy()
container = pod['containers'][0]
container['image'] = os.environ['VERIFY_IMAGE']
container['command'] = [
    'python3', '/app/scripts/verify_session_nas_lock.py',
    '/mnt/storage/.storage-verification/' + name,
    '--mode', 'indexed', '--revisions', '1000',
]
container['volumeMounts'][0]['mountPath'] = '/mnt/storage'
pod['volumes'][0]['persistentVolumeClaim']['claimName'] = os.environ['VERIFY_PVC']
print(json.dumps(job, indent=2))
PY

# 先检查生成文件中的镜像、PVC、安全上下文和测试路径。
kubectl -n "$VERIFY_NAMESPACE" create -f /tmp/swe-storage-verify.json
kubectl -n "$VERIFY_NAMESPACE" get pods -l app="$VERIFY_RUN" -o wide
kubectl -n "$VERIFY_NAMESPACE" wait --for=condition=complete \
  job/"$VERIFY_RUN" --timeout=180s
kubectl -n "$VERIFY_NAMESPACE" logs -l app="$VERIFY_RUN" --prefix --tail=-1
```

每次使用新的 `VERIFY_RUN` 和新测试子目录，禁止并行复用同一验证路径。若已有其他进程正在修改临时 JSON 文件，也要为生成文件选择不同名字。

通过标准：

1. 两个 Pod 实际位于不同节点，均完成且退出码 0；仅在同一节点运行不算跨客户端验收。
2. 两份 JSON 都有 `passed=true`、`hard_links=true`、`mode=indexed`。
3. worker 1 报告 `read_samples>0`、`final_revision=1000`。
4. 无 `second Pod unexpectedly acquired lock`、无超时、无 JSON 解析/序号错误、无 fsync/link 错误。
5. 保存 Pod 的 nodeName、imageID、PVC/PV/StorageClass、挂载参数及两份完整报告。

脚本验证的退出场景是 **SIGKILL 持锁子进程**，不是删除整个 Pod，也不模拟 NAS 服务端断电。另用两个位于不同节点、挂载相同 PVC 的专用维护 Pod，按以下方式验证 Pod 退出接管；不删除业务 Pod：

- 在 A 的本次专用测试目录打开新锁文件，`flock(LOCK_EX)` 后保持进程运行。
- 在 B 对同一文件执行 `flock(LOCK_EX | LOCK_NB)`，必须先失败并返回 EACCES/EAGAIN。
- 删除专用 A Pod，确认它退出；B 用有截止时间的重试获取同一把锁，必须成功，记录用时及节点。

若要验证节点故障或存储服务端故障后的恢复，需要在获准的故障演练环境另做，不能由上述 Job 推断。

### B. 在实际挂载上跑存储协议演练

使用带目标源码、tests 与测试依赖的维护镜像/checkout；业务运行镜像只拷贝验证脚本，不保证包含 pytest 或测试文件。以下只创建合成 fixture；测试替身仅供离线演练，不配置到业务应用。

```bash
# 必须指向 NAS 上新建的测试目录，绝不能指向已有用户数据。
NAS_TEST_ROOT=$(mktemp -d /mnt/storage/.storage-rehearsal.XXXXXX)
PYTHONPATH=src:tests/fakes venv/bin/python -m pytest \
  tests/integrated/test_checkpoint_process_recovery.py \
  tests/integrated/test_memory_storage_rehearsal.py \
  tests/unit/app/test_session_turn_ledger.py \
  tests/unit/agents/test_checkpoint_journal_v2.py \
  tests/unit/cli/test_memory_storage_cmd.py \
  tests/unit/app/backup/test_memory_storage_backup.py \
  --basetemp="$NAS_TEST_ROOT/pytest" -q
```

验收需无失败，并检查保存的迁移/回退计数和摘要。pytest 会清空指定 basetemp，因此目录必须全新且专用于测试。再用真实历史的受控副本及目标旧镜像进行读回、追加验证；现有合成集成测试的 legacy reopen 仍由当前代码执行，不能替代旧镜像验收。生产全体旧 writer 退出和停写核对属于第三步，Job 通过不会自动完成它。

## 11. 第三步最小操作清单

1. **停写**：暂停入口、内部回调和定时调度，排空活动任务，停止所有会写该目录的应用/worker/维护进程；维护 Pod 保持运行并挂载原 PVC。不能仅停前端页面或只把某一个 Deployment 缩为 0；若有 HPA/Operator，要防止其自动拉起 writer。
2. **确认位置和身份**：在维护 Pod 按第 4 节定位真实 sessions/dialog，建立逐对象清单；先核对一个文件名与 `--session-id/--user-id` 的对应关系。
3. **停写快照**：对完整工作目录和密钥目录做同一维护窗口内的可恢复备份，优先用平台已验证的 PVC/存储快照或适配后的 Python 备份路径。把快照恢复到隔离空目录验证。没有可恢复备份就不执行 apply。
4. **先副本演练**：在代表样本的隔离副本上执行第 5 节两组 `preview → migrate --apply → validate`，导出回旧格式并核对内容；保留原副本和导出结果。
5. **正式逐对象执行**：在已停写的原路径单并发执行相同三条命令。session 校验 `format=3`、`pending=false`、total 与预览一致；journal 校验 `format=2`、`quarantined=false`，并核对所有 epoch 的事件总数与引用。每个命令退出码须为 0，异常即停止该对象的后续步骤。
6. **核对导出**：按第 7 节导出到全新路径，比较完整 turn 状态/正文/顺序和 journal checkpoint/epoch/manifest/evidence/归档消息。不能只用计数相等证明完整性。
7. **恢复首个租户**：全部 writer 都是兼容镜像后再恢复流量，验证阅读、追加、Stop、重启、分享及 cron。名单可继续为空；若要让之后的新对象也使用新格式，再统一设置两个变量并重启相关进程。

`migrate --apply` 本身就是格式转换动作，既不要求先填名单，也不依赖用户发起新请求。没有批量遍历租户的现成 CLI；不要把 `sessions/*.json` 全部都当成同一 user ID，也不要并发运行大量迁移命令。

2026-10-19 补充核对：本地 `verify_session_nas_lock.py --mode all --revisions 100` 返回 passed/hard_links 均 true；新建格式 opt-in/粘性及双进程 session 写入回归 **2 passed**。这些结果仅验证命令和本机实现，不代表实际两 Pod/NAS 已通过。

## 12. 与 MySQL 元数据方案的边界（已落地）

以上命令仅转换 NAS session schema 3 / checkpoint journal v2，不会将元数据迁入
MySQL；两个租户名单也不是数据库模式开关，不要用 `migrate --apply` 代替数据库迁移。

当前实现：`src/swe/app/conversation_storage/` 负责 Chat 目录与逻辑 Session 身份入库，
Session 正文与归档仍留在 NAS；`storage_authority()` 只接受 `legacy` 与 `mysql-metadata`。
迁移命令为 `swe conversation-storage prepare | migrate | export-metadata`，
操作与回退见 [conversation-metadata-migration.md](conversation-metadata-migration.md)。
旧 bundle/七表 staging 协议已删除，不要再引用相关命令或设计稿。
