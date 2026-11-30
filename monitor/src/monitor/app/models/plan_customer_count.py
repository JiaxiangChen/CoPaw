# -*- coding: utf-8 -*-
"""客户方案查看人数的请求和响应。"""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field, field_validator, model_validator


class PlanCustomerCountRequest(BaseModel):
    startTime: str = Field(
        description="开始时间，北京时间 YYYY-MM-DD HH:mm:ss",
    )
    endTime: str = Field(
        description="结束时间，北京时间 YYYY-MM-DD HH:mm:ss，包含边界",
    )
    sapId: Annotated[str, Field(min_length=1, max_length=128)]
    skillId: Annotated[str, Field(min_length=1, max_length=200)]

    @field_validator("startTime", "endTime")
    @classmethod
    def validate_time(cls, value: str) -> str:
        try:
            parsed = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
        except ValueError as exc:
            raise ValueError("时间须为有效的 YYYY-MM-DD HH:mm:ss") from exc
        if parsed.strftime("%Y-%m-%d %H:%M:%S") != value:
            raise ValueError("时间须为有效的 YYYY-MM-DD HH:mm:ss")
        return value

    @field_validator("sapId", "skillId")
    @classmethod
    def validate_identifier(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("标识不能为空白")
        return value

    @model_validator(mode="after")
    def validate_window(self):
        if self.startTime > self.endTime:
            raise ValueError("开始时间不得晚于结束时间")
        return self


class PlanCustomerCountResponse(PlanCustomerCountRequest):
    customerCount: int = Field(
        ge=0,
        description="按 customer_id 去重的查看客户数量",
    )
