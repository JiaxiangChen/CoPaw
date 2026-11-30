Status: confirmed

# 客户方案查看客户数

POST /api/monitor/cron/plan-customer-count，JSON 入参 startTime、endTime、sapId、skillId。
时间必须为北京时间 YYYY-MM-DD HH:mm:ss，开始和结束均包含，开始不得晚于结束。
skill_ids 严格整字段相等；不拆分技能、不追加来源或任务状态过滤。
按任务 ID 和租户关联点击事件，仅 plan 按钮或 preview_view + sub 事件计入。
COUNT(DISTINCT customer_id)，无记录返回 0，NULL 不计，空字符串沿用 SQL 语义。
响应回显四个入参并增加 customerCount。数据库失败返回 503，不伪装为零。

## Comments

用户已确认 POST、完整时间、双闭区间、技能整字段匹配。
