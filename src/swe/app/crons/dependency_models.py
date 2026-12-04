# -*- coding: utf-8 -*-
"""定时任务依赖定义：取值、判定与输入校验模型。"""

from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

DEFAULT_TIMEOUT_MS = 10000
MIN_TIMEOUT_MS = 100
MAX_TIMEOUT_MS = 300000
MAX_URL_LENGTH = 2048
MAX_NAME_LENGTH = 128
DATE_FORMAT = "yyyy-mm-dd"
CREDENTIAL_HEADERS = frozenset(
    {"authorization", "cookie", "x-header-cookie", "x-api-key"},
)
HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")


class DependencyValueMapping(BaseModel):
    """依赖入参取值：字面量、租户环境、密钥、业务日。"""

    model_config = ConfigDict(extra="forbid")

    source: Literal["literal", "env", "secret", "date"] = "literal"
    key: str = ""
    value: Any = None
    prefix: str = ""

    @model_validator(mode="after")
    def _validate_source(self) -> "DependencyValueMapping":
        if self.source in {"env", "secret"} and not self.key.strip():
            raise ValueError("dependency value requires key")
        if self.source == "date" and self.key not in {"", DATE_FORMAT}:
            raise ValueError("dependency date supports yyyy-mm-dd only")
        return self


class DependencySuccessRule(BaseModel):
    """从响应中取一个路径，与期望值比较后判定就绪。"""

    model_config = ConfigDict(extra="forbid")

    path: list[str | int] = Field(min_length=1)
    equals: Any


class DependencySpec(BaseModel):
    """一条可复用的就绪探测接口定义。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)
    method: Literal["GET", "POST"] = "GET"
    url: str = Field(min_length=1, max_length=MAX_URL_LENGTH)
    headers: dict[str, DependencyValueMapping] = Field(default_factory=dict)
    query: dict[str, DependencyValueMapping] = Field(default_factory=dict)
    body: dict[str, Any] | list[Any] | None = None
    success: DependencySuccessRule
    timeout_ms: int = Field(
        default=DEFAULT_TIMEOUT_MS,
        ge=MIN_TIMEOUT_MS,
        le=MAX_TIMEOUT_MS,
    )
    enabled: bool = True

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("dependency url must be an absolute HTTP URL")
        if parsed.username or parsed.password or parsed.fragment:
            raise ValueError(
                "dependency url cannot contain credentials or fragment",
            )
        return value

    @model_validator(mode="after")
    def _validate_request(self) -> "DependencySpec":
        if self.method == "GET" and self.body is not None:
            raise ValueError("GET dependency cannot have a JSON body")
        for name, mapping in self.headers.items():
            if not HEADER_NAME.match(name):
                raise ValueError(f"invalid dependency header name: {name}")
            if (
                name.casefold() in CREDENTIAL_HEADERS
                and mapping.source != "secret"
            ):
                raise ValueError(
                    "dependency credential header must use secret source",
                )
        return self


class DependencyRecord(DependencySpec):
    """落库后的依赖定义，带隔离范围、版本与审计字段。"""

    dependency_id: str
    tenant_id: str = ""
    source_id: str = ""
    version: int = 1
    created_by: str = ""
    created_at: Any = None
    updated_by: str = ""
    updated_at: Any = None
    last_trial_at: Any = None
    last_trial_ok: bool | None = None
    last_trial_text: str = ""


class DependencyCreateRequest(DependencySpec):
    """新建依赖定义。"""


class DependencyUpdateRequest(DependencySpec):
    """更新依赖定义，带乐观锁版本。"""

    expected_version: int = Field(ge=1)


class DependencyDebugRequest(BaseModel):
    """以覆盖值调试依赖定义，不产生批次或执行。"""

    model_config = ConfigDict(extra="forbid")

    overrides: dict[str, str] = Field(default_factory=dict)
    business_date: str | None = None


class DependencyIdentity(BaseModel):
    """探测身份：决定租户环境与展示归属。"""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str = ""
    source_id: str = ""
    agent_id: str = ""
    job_id: str = ""
    user_id: str = ""
    scope_id: str | None = None
    batch_id: str | None = None
    execution_id: str | None = None
    receipt_id: str | None = None


class DependencyCheckRef(BaseModel):
    """调度探测只能请求已登记的定义版本。"""

    model_config = ConfigDict(extra="forbid")

    dependency_id: str = Field(min_length=1, max_length=64)
    version: int = Field(default=1, ge=1)


class DependencyCheckItem(DependencyCheckRef):
    """SWE 从已登记定义或批次快照装配的探测项。"""

    definition: DependencySpec


class DependencyCheckRequest(BaseModel):
    """Scheduler 调用的内部探测请求。"""

    model_config = ConfigDict(extra="forbid")

    identity: DependencyIdentity
    business_date: str | None = None
    dependencies: list[DependencyCheckRef] = Field(min_length=1, max_length=20)


class DependencyCheckResult(BaseModel):
    """单条依赖的探测结论。"""

    dependency_id: str
    ready: bool
    http_status: int | None = None
    latency_ms: int | None = None
    reason: str | None = None
    path_value: Any = None
    response_digest: str = ""


class DependencyCheckResponse(BaseModel):
    results: list[DependencyCheckResult]


class DependencyListResponse(BaseModel):
    items: list[DependencyRecord]
    total: int
    limit: int
    offset: int


def row_to_record(row: Any) -> DependencyRecord:
    """把数据库行转换为依赖定义，JSON 列按文本解析。"""
    import json

    def _json(name: str, default: Any) -> Any:
        raw = row.get(name)
        if raw is None:
            return default
        if isinstance(raw, (dict, list)):
            return raw
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return default

    return DependencyRecord(
        dependency_id=str(row["dependency_id"]),
        tenant_id=str(row.get("tenant_id") or ""),
        source_id=str(row.get("source_id") or ""),
        name=str(row.get("name") or ""),
        method=str(row.get("method") or "GET"),
        url=str(row.get("url") or ""),
        headers=_json("headers_json", {}),
        query=_json("query_json", {}),
        body=_json("body_json", None),
        success=_json("success_json", {}),
        timeout_ms=int(row.get("timeout_ms") or DEFAULT_TIMEOUT_MS),
        enabled=bool(row.get("enabled")),
        version=int(row.get("version") or 1),
        created_by=str(row.get("created_by") or ""),
        created_at=row.get("created_at"),
        updated_by=str(row.get("updated_by") or ""),
        updated_at=row.get("updated_at"),
        last_trial_at=row.get("last_trial_at"),
        last_trial_ok=(
            None
            if row.get("last_trial_ok") is None
            else bool(row.get("last_trial_ok"))
        ),
        last_trial_text=str(row.get("last_trial_text") or ""),
    )
