# -*- coding: utf-8 -*-
"""按客户经理和完整技能字段统计方案查看客户数。"""

from ...database import DatabaseConnection
from ...models.plan_customer_count import PlanCustomerCountRequest

PLAN_CUSTOMER_COUNT_SQL = """
SELECT COUNT(DISTINCT shpce.customer_id) AS customer_count
FROM swe_cron_jobs scj
INNER JOIN swe_html_preview_click_events shpce
    ON scj.id = shpce.cron_task_id AND scj.tenant_id = shpce.user_id
WHERE scj.tenant_id = %s
    AND scj.skill_ids = %s
    AND shpce.clicked_at BETWEEN %s AND %s
    AND (shpce.button_type = 'plan'
         OR (shpce.event_type = 'preview_view' AND shpce.template_type = 'sub'))
"""


async def count_plan_customers(
    db: DatabaseConnection,
    params: PlanCustomerCountRequest,
) -> int:
    row = await db.fetch_one(
        PLAN_CUSTOMER_COUNT_SQL,
        (params.sapId, params.skillId, params.startTime, params.endTime),
    )
    return int(row["customer_count"])
