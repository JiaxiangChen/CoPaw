# 排查顺序

目标是先拿到最短闭环证据，再收敛范围，而不是一开始就全仓搜索。

## 推荐顺序

1. **确认现象边界**：单用户还是全租户、单接口还是全链路、新发生还是长期存在；先区分“功能失败”“超时”“数据缺失”三类。
2. **定位第一落点**：按 [common-errors.md](common-errors.md) 的错误文案或 [location-paths.md](location-paths.md) 的域入口，找到对应的模块与函数。
3. **取证**：按 [log-entrypoints.md](log-entrypoints.md) 拉取 `stdout/stderr` 关键日志、`RUNTIME_DIAGNOSTIC`、`AGENTOBS`、`HOOK_TELEMETRY` 或 query error dump；记录 `trace_id`、`session_id`、`tenant_id`、`source_id`。
4. **缩小范围**：用请求级字段（tenant/source/chat/run/turn）做过滤，确认问题发生在准入、执行、持久化还是展示层。
5. **复现与验证**：优先用现有测试入口复现；修复后同时验证成功路径、失败路径和回退路径，并确认没有把问题转移到其他租户或来源。
6. **沉淀**：把新的错误文案、判别方法和验证入口补进 `common-errors.md` 或对应的 playbook 文档。

## 注意

- 不要用进程内锁推断多 Pod 行为，跨实例一致性只能依赖数据库 CAS 或显式协调。
- 不要把“接口返回 200”当作链路成功；需要核对持久化结果与下游投影。
- 小型本地 fixture 不能替代真实 NAS、真实数据库或真实浏览器内核的验收。
