# 子任务同步结果索引

入口：POST /api/monitor/subtasks/executions/sync-async-status。
实现：services/subtask/query_service.py 的 _index_success_execution_results，
通过 _get_success_subtasks_for_traces 批量读取成功子任务。

成功 plan 按原索引校验与去重规则处理；成功 list 还须同 trace_id 存在
status=SUC 的 plan。只有 list、plan 失败或待完成、其他 trace 的成功 plan
均不能放行 list。判断在内存中复用按 trace_id 分组的查询结果，
不增加 SQL 子查询。成功 plan 仍须通过原查询的 template_id/result_id 筛选。
状态更新规则不受此结果筛选影响。

回归测试：tests/unit/monitor/test_subtask_result_index.py（仓库根目录）。
其中 SQLite 测试执行原查询，并验证内存分组筛选；真实 MySQL 尚未验证。
