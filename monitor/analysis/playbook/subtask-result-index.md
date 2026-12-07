# 子任务同步结果索引

入口：POST /api/monitor/subtasks/executions/sync-async-status。
实现：services/subtask/query_service.py 的 _index_success_execution_results，
通过 _get_success_subtasks_for_traces 批量读取成功子任务。

创建子任务可上报可选的 skill_id（最长 64 字符）。写入索引时，优先使用
子任务非空的 skill_id，否则使用 swe_cron_jobs.skill_ids；主任务未配置技能
不影响已上报 skill_id 的子任务写入。独立子任务优先使用该字段，否则沿用
info.skill_id。上线已有数据库需执行 scripts/sql/cron_subtasks_skill_id.sql。

成功 plan 按原索引校验与去重规则处理。成功 list 的 has_plan_task=0 时直接纳入；
has_plan_task=1（含旧调用方省略字段时的默认值）时，须同 trace_id 存在
status=SUC 的 plan。判断在内存中复用按 trace_id 分组的查询结果，不增加 SQL 子查询。
成功 plan 仍须通过原查询的 template_id/result_id 筛选。
字段由子任务创建请求的 has_plan_task 写入，数据库默认值为 1；上线前需执行
scripts/sql/cron_subtasks_has_plan_task.sql，状态更新规则不受此结果筛选影响。

回归测试：tests/unit/monitor/test_subtask_result_index.py（仓库根目录）。
其中 SQLite 测试执行原查询，并验证内存分组筛选；真实 MySQL 尚未验证。
