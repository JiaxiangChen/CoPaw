# 后端性能优化方案表

更新日期：2026-10-11。代码基线：`b3bcc2200`。

状态（2026-12-03 核对）：Freshness TTL（F2）已实施；数据库驱动迁移、prepared 多行写入（S1/S2）与有界 writer（S4）均已落地，`src/swe/database/driver.py` 使用 `mysql.connector.aio`，`src/swe/tracing/store.py` 使用 `PreparedInsert`。F1（scandir 扫描优化）与 F3 尚未实施，S3 未单独实施。本文保留为方案与验收依据，实施状态以本节为准。

分析依据见 [技能 freshness 与 Span 写入性能分析](skill-freshness-and-span-write-performance.md)。用户当时通过 py-spy 确认两个热点约占 10% 多、20% 多，Span 子树主要为 `_escape_args / escape_string`；这是迁移前的基线，prepared 写入落地后该热点已绕开。未取得准确 self/total 和同负载线上基线，以下不承诺线上收益比例。

Freshness 详细源码分析及最新方案见 [Skill freshness 详细分析与优化方案](skill-freshness-optimization-detail.md)。已确认固定 10 分钟 TTL、三处复用 token、不主动失效、Query 固定起始快照、到期先检查后按需重建；整体失败冷却 30 秒，部分失败只保留本次确认技能、3 分钟后重试，不使用过期技能补齐。取消运行时安全扫描，保留安装/导入/修改时扫描。完整方案已由用户确认并实施。

## 方案总表

| 编号 | 优化项 | 当前瓶颈 | 拟采用方案 | 改动范围 | 预期效果 | 实施顺序 / 状态 |
|---|---|---|---|---|---|---|
| F1 | `get_skill_freshness_token` 单次扫描 | `rglob` 全树枚举，`is_file` 与 `stat` 重复读取元数据，忽略目录先遍历后过滤，Path 构造与全量排序 | `os.scandir` 递归；明确忽略路径异常契约后剪枝；复用元数据；路径段排序 | `src/swe/agents/skills_manager.py` 及对应测试 | 降低到期检查的单轮成本，保持 token 协议 | TTL 后按剩余热点决定 |
| F2 | TTL 缓存与全局锁 | 同一普通 Query 至少三轮检查；命中仍扫描；全局锁内执行扫描 | 固定 10 分钟 TTL；三处复用 Query 起始快照；到期单次刷新；不主动失效；整体失败 30 秒、部分失败 3 分钟重试；取消运行时安全扫描 | `skill_runtime_snapshot.py`、`query_runtime.py` 及必要生命周期调用方 | 有效期内三处零递归 freshness 扫描，减少跨工作区等待 | 第一阶段，方案已确认并实施 |
| F3 | freshness 长期 O(1) 命中 | 元数据探针仍须遍历；外部写入与多 Pod 无统一 revision | 研究权威 skill revision、受管理写入失效及外部变更检测 | 技能写入、快照、跨实例版本管理 | 在可靠失效前提下减少全树扫描 | 后续候选，不纳入首轮 |
| S1 | `batch_create_spans` 参数转义 | aiomysql/PyMySQL 把值转义并嵌入 SQL，`escape_string` 随 payload 放大 | 核心数据库适配迁移到官方 `mysql.connector.aio`；Span 使用 prepared 多行 INSERT，一次展平参数并二进制绑定 | `src/swe/database/`、`src/swe/tracing/store.py`、必要调用方、依赖及部署配置 | 从 Span 写入路径移除 SQL 字符串转义，保持每块一次执行请求 | 已实施 |
| S2 | 分块与失败重试正确性 | 队列可能超过 batch_size；分块自动提交会留下部分成功，整批重试可能遇到主键冲突 | 行数和字节双重分块；整批一个事务；已有事务则复用，不额外提交 | prepared 批量写入入口及事务适配 | 控制内存和包大小，保证分块失败整体回滚 | 已实施 |
| S3 | 大 payload 与 JSON 成本 | prepared 仍需 JSON、UTF-8 与类型编码；逐字符串截断不限制总输入大小 | 单独评估 UTF-8 紧凑 JSON，以及保留可解析结构和脱敏的总大小摘要 | Tracing 序列化和脱敏入口 | 降低编码、传输和存储量 | 后续候选；摘要契约需单独确认 |
| S4 | flush 请求耦合与积压 | emit/end_trace 可直接等待全队列 flush；失败会重新编码 | 根据迁移后指标评估有界队列、受控 writer 和 trace 完成确认点 | `TraceManager` | 改善请求延迟、合批和背压 | 已实施（`src/swe/tracing/writer.py`） |

## Freshness 实施约束与验收

| 项目 | 方案 / 约束 | 验收标准 |
|---|---|---|
| token 协议 | 保留 `v2:`、相对路径表示、排序、编码及 hash 输入；目录 mtime 不进入 token | 固定及随机文件树对比新旧 token 完全一致 |
| 元数据读取 | 复用一次 stat 判断文件类型与读取 mtime/size；实际 syscall 数取决于平台、DirEntry 缓存及符号链接 | 记录文件/目录数量及 stat 次数；确认消除有效普通文件的重复 stat |
| 忽略规则 | 仅使用现有集合：`__pycache__`、`__MACOSX`、`.DS_Store`、`Thumbs.db`、`desktop.ini`；不自行忽略 `.git`、`node_modules` 等 | 忽略内容变化不改 token；已有有效内容仍参与检查 |
| 文件变化 | 保持有效文件修改、删除、重命名及新增检测 | 对应回归测试通过；文件大小或 mtime 变化能改变 token |
| 边界行为 | 保留文件/目录符号链接、根目录缺失、权限错误、扫描期间文件消失的现有行为；校验 Unicode 与特殊文件名 | 新旧实现对照及对应回归测试通过 |
| 重复检查 | 装配/Session/确认记录复用 Query 起始快照；取消运行时安全扫描；写入扫描和内容身份检查保留 | 三处不执行递归 token；到期检测修改；隔离和确认记录测试契约更新 |
| 锁调整 | 若移出全局锁，读取与发布必须复核版本；不能直接丢弃现有 workspace 串行化 | 并发读写、失效和重建不会发布旧快照；锁等待下降 |
| 缓存边界 | 单调时钟；成功 600 秒、部分失败 180 秒、整体失败 30 秒；命中不续期；不主动失效；Query 固定起始快照 | 到期检测修改；跨期限 Query 不重新获取；部分失败会重新尝试缺席项；合法空集区别于失败 |
| 性能 | 本机隔离样本中 5,000 个有效文件由约 163 ms 降至约 23 ms，属于候选扫描算法实验 | 在实际 Linux/Kubernetes 挂载方式下复测 CPU 秒、扫描耗时、stat 次数、请求 P95 和锁等待；不以火焰图比例单独验收 |

## MySQL 迁移实施约束与验收

| 项目 | 方案 / 约束 | 验收标准 |
|---|---|---|
| 驱动与范围 | 官方包 `mysql-connector-python`，使用 `mysql.connector.aio`；固定经过项目 Python 版本验证的依赖；限定核心 `src/swe` 共享数据库层，不迁移独立 market/monitor/scheduler 服务 | 核心调用方不再依赖 aiomysql 的游标类型和连接特性；包安装及容器构建通过 |
| 业务接口 | 保留查询、普通写入、事务、命名锁接口；必要时适配异步 cursor、`dictionary=True`、`start_transaction` | Store 回归通过；rowcount、lastrowid、NULL、日期、Decimal、Unicode 与异常行为核对 |
| prepared 写入 | Span 用 `prepared=True`；SQL 仅拼接固定列和多行占位符，值作为参数传入；不使用 prepared `executemany` 的逐行执行策略 | 使用真实官方协议编码确认 `COM_STMT_PREPARE / COM_STMT_EXECUTE`；数据不进入 SQL 文本，escape 不参与；每块一次执行 |
| statement 复用 | prepared 游标归属物理连接；有界缓存 SQL 模板；相同连接/模板复用；断线丢弃，关闭释放 | 重复同形批次不重复 prepare；换连接重新 prepare；关闭后资源释放 |
| 分块 | 初始建议最多 100 行、约 1 MiB 参数估算载荷，参数数不超过 65,535；超大单行单独执行，仍须符合 `max_allowed_packet` | 覆盖满块、尾块、超大行和参数上限；真实协议包校验；记录实际请求数和峰值内存 |
| 原子性 | 所有分块同一事务；无外层事务时统一提交/回滚；已有事务时复用连接，不自行提交 | 第二块失败时第一块也回滚；整批可重试；外层事务未被提前提交 |
| 连接池 | 先核对官方池容量、耗尽等待和归还行为；不满足现有语义时使用最小适配层 | 并发达到上限时行为与既有契约一致；slot、连接及事务无泄漏 |
| 失效连接 | 用官方异步健康检查确认空闲连接可用，失败后关闭重建；测量 ping 开销 | `wait_timeout` 后借出可恢复；健康检查异常/取消不会泄漏资源 |
| 建连取消 | 先持有 `MySQLConnection` 对象，再 await connect；握手异常及取消时关闭 | 取消握手后 socket 被关闭、池容量释放，后续借出成功 |
| 重试边界 | 不对所有断线业务 SQL 自动重放，避免提交状态未知时重复写入 | 断线、事务失败与 TraceManager 重试场景验证；明确错误传播 |
| 数据与生命周期 | 保持脱敏、source_id 隔离、pending Span 更新、flush 中结束 Span 和 shutdown 排空行为 | 引号、反斜线、换行、NUL、中文、大文本往返；并发结束、更新与关闭测试通过 |
| 性能 | prepared 消除 SQL 文本转义，仍有 JSON/UTF-8/类型编码；普通游标仍可能转义 | 相同 spans/s、payload 和并发下对比 CPU 秒、批次延迟 P50/P95、吞吐、事件循环延迟、DB 请求数和失败率；不出现逐行往返退化 |

## 执行与决策记录

| 顺序 | 工作 | 完成条件 | 当前状态 |
|---|---|---|---|
| 1 | 方案评审和基线采集 | Freshness 首轮改为 F2 TTL；MySQL 仍为 S1/S2；取得同负载指标 | TTL 陈旧性已接受，参数与细节为方案建议 |
| 2 | freshness TTL 缓存 | 固定过期、三处复用、并发刷新与隔离测试通过；扫描调用数下降 | 已实施 |
| 3 | MySQL 适配与 prepared 批量写入 | 修复事务原子性、失效连接、建连取消问题；核心回归及真实 MySQL 集成通过 | 已实施；真实环境验收以部署记录为准 |
| 4 | 小流量验证 | 相同负载下性能改善，错误率、隔离和生命周期行为无退化 | 未开始 |
| 5 | 决定第二阶段 | 用迁移后指标判断 F1、F3、S3 是否仍有必要 | 待评估 |

F1/F3/S3 仍为候选；如继续优化，应先采集当前 prepared + 有界 writer 下的同负载指标，再判断是否值得实施。
