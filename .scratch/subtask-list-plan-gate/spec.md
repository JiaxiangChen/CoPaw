Status: resolved

# 同步异步状态时过滤无成功方案的名单

/executions/sync-async-status 的批量结果索引仅收录成功 plan，
以及同一 trace_id 存在 SUC plan 的成功 list。
复用原查询返回的成功子任务，按 trace_id 在内存中判断是否包含 plan。
plan 仍须通过原查询的 template_id/result_id 筛选；不添加 EXISTS 或额外查询。

验证：项目 .venv 执行 test_subtask_result_index.py、test_subtask_result_push.py、
test_subtask_standalone_result_index.py，15 passed。真实 MySQL 执行计划未验证。
