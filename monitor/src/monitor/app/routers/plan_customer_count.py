# -*- coding: utf-8 -*-
"""客户方案查看数量查询接口。"""

import logging

from fastapi import APIRouter, HTTPException

from ..database import get_db_connection
from ..models.plan_customer_count import (
    PlanCustomerCountRequest,
    PlanCustomerCountResponse,
)
from ..services.cron.plan_customer_count import count_plan_customers

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/monitor/cron", tags=["cron"])


@router.post("/plan-customer-count", response_model=PlanCustomerCountResponse)
async def plan_customer_count(
    body: PlanCustomerCountRequest,
) -> PlanCustomerCountResponse:
    try:
        count = await count_plan_customers(get_db_connection(), body)
    except Exception as exc:
        logger.warning(
            "方案查看客户数查询失败 error_type=%s",
            type(exc).__name__,
        )
        raise HTTPException(503, "plan_customer_count_unavailable") from exc
    return PlanCustomerCountResponse(**body.model_dump(), customerCount=count)
