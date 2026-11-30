# 方案查看客户数

接口：POST `/api/monitor/cron/plan-customer-count`。
入参：`startTime`、`endTime`（北京时间 `YYYY-MM-DD HH:mm:ss`），`sapId`、`skillId`。
响应：回显四个入参，`customerCount` 为按 customer_id 去重的客户数。

定位：routers/plan_customer_count.py、models/plan_customer_count.py、services/cron/plan_customer_count.py。
排查入口：tests/test_plan_customer_count.py。

时间按 clicked_at 双闭区间过滤，不按任务创建时间过滤。按任务 ID 与 tenant_id=user_id 关联。
skill_ids 整字段等于 skillId，多技能字符串不会命中单个技能。事件是 plan 按钮或 preview_view + sub。
NULL 客户不计入；空字符串按 SQL 原义计入。无记录返回 0；查询失败返回 503。
接口沿用 monitor 普通统计路由，不新增身份解析；部署时继续由现有网关控制访问。
本地 SQL 测试使用 SQLite 验证统计行为，真实 MySQL 执行计划需在部署环境核验。
