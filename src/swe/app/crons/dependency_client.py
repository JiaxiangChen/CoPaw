# -*- coding: utf-8 -*-
"""依赖探测客户端：解析占位符、发起请求并按判定规则给出结论。"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

import httpx

from .dependency_models import (
    DependencySpec,
    DependencyValueMapping,
)

logger = logging.getLogger(__name__)

BEIJING = timezone(timedelta(hours=8))
DIGEST_LIMIT = 512
MAPPING_KEYS = {"source", "key", "value", "prefix"}


class DependencyValueMissing(RuntimeError):
    """占位符引用的环境值或密钥缺失。"""


@dataclass(frozen=True)
class DependencyProbeResult:
    dependency_id: str
    ready: bool
    http_status: int | None = None
    latency_ms: int | None = None
    reason: str | None = None
    path_value: Any = None
    response_digest: str = ""


def beijing_today() -> str:
    return datetime.now(BEIJING).strftime("%Y-%m-%d")


def _resolve(
    mapping: DependencyValueMapping,
    env: Mapping[str, str],
    overrides: Mapping[str, str],
    business_date: str,
) -> Any:
    if mapping.source == "literal":
        value: Any = mapping.value
    elif mapping.source == "date":
        value = business_date
    elif mapping.source == "env":
        key = mapping.key
        value = overrides.get(key, env.get(key))
    else:
        key = mapping.key
        secret_key = f"secret.{key}"
        value = overrides.get(secret_key)
        if value is None:
            value = env.get(secret_key, env.get(key))
    if value is None or value == "":
        raise DependencyValueMissing(mapping.key)
    return f"{mapping.prefix}{value}" if mapping.prefix else value


def _resolve_template(
    value: Any,
    env: Mapping[str, str],
    overrides: Mapping[str, str],
    business_date: str,
) -> Any:
    if isinstance(value, dict):
        if "source" in value and set(value) <= MAPPING_KEYS:
            return _resolve(
                DependencyValueMapping.model_validate(value),
                env,
                overrides,
                business_date,
            )
        return {
            key: _resolve_template(item, env, overrides, business_date)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [
            _resolve_template(item, env, overrides, business_date)
            for item in value
        ]
    return value


def read_path(document: Any, path: list[str | int]) -> Any:
    current = document
    for part in path:
        if isinstance(part, int):
            if not isinstance(current, list) or not 0 <= part < len(current):
                raise KeyError(part)
            current = current[part]
        else:
            if not isinstance(current, dict) or part not in current:
                raise KeyError(part)
            current = current[part]
    return current


def _digest(text: str) -> str:
    return (text or "")[:DIGEST_LIMIT]


def _result(
    spec: DependencySpec,
    dependency_id: str,
    *,
    ready: bool,
    reason: str | None = None,
    http_status: int | None = None,
    latency_ms: int | None = None,
    path_value: Any = None,
    digest: str = "",
) -> DependencyProbeResult:
    return DependencyProbeResult(
        dependency_id=dependency_id,
        ready=ready,
        http_status=http_status,
        latency_ms=latency_ms,
        reason=reason,
        path_value=path_value,
        response_digest=digest,
    )


async def probe(
    spec: DependencySpec,
    *,
    dependency_id: str,
    env: Mapping[str, str] | None = None,
    overrides: Mapping[str, str] | None = None,
    business_date: str | None = None,
    client_factory=None,
) -> DependencyProbeResult:
    """发起一次探测；任何异常都转成可记录的失败原因，不向上抛业务错误。"""
    env_values = env or {}
    override_values = overrides or {}
    date_value = business_date or beijing_today()
    try:
        headers = {
            name: str(
                _resolve(
                    mapping,
                    env_values,
                    override_values,
                    date_value,
                ),
            )
            for name, mapping in spec.headers.items()
        }
        query = {
            name: _resolve(mapping, env_values, override_values, date_value)
            for name, mapping in spec.query.items()
        }
        body = (
            _resolve_template(
                spec.body,
                env_values,
                override_values,
                date_value,
            )
            if spec.body is not None
            else None
        )
    except DependencyValueMissing as exc:
        logger.info(
            "依赖占位符缺失 dependency_id=%s key=%s",
            dependency_id,
            str(exc),
        )
        return _result(spec, dependency_id, ready=False, reason="unavailable")
    except Exception:
        return _result(spec, dependency_id, ready=False, reason="unavailable")

    timeout = spec.timeout_ms / 1000
    factory = client_factory or (
        lambda seconds: httpx.AsyncClient(
            timeout=seconds,
            follow_redirects=False,
        )
    )
    started = time.monotonic()
    try:
        async with factory(timeout) as client:
            response = await client.request(
                spec.method,
                spec.url,
                params=query or None,
                headers=headers or None,
                json=body if spec.method != "GET" else None,
            )
    except httpx.TimeoutException:
        return _result(
            spec,
            dependency_id,
            ready=False,
            reason="timeout",
            latency_ms=int((time.monotonic() - started) * 1000),
        )
    except Exception:
        return _result(
            spec,
            dependency_id,
            ready=False,
            reason="unavailable",
            latency_ms=int((time.monotonic() - started) * 1000),
        )

    latency = int((time.monotonic() - started) * 1000)
    digest = _digest(response.text)
    if not 200 <= response.status_code < 300:
        return _result(
            spec,
            dependency_id,
            ready=False,
            reason="http_error",
            http_status=response.status_code,
            latency_ms=latency,
            digest=digest,
        )
    try:
        document = response.json()
    except Exception:
        return _result(
            spec,
            dependency_id,
            ready=False,
            reason="invalid_json",
            http_status=response.status_code,
            latency_ms=latency,
            digest=digest,
        )
    try:
        value = read_path(document, spec.success.path)
    except KeyError:
        return _result(
            spec,
            dependency_id,
            ready=False,
            reason="missing_path",
            http_status=response.status_code,
            latency_ms=latency,
            digest=digest,
        )
    if value != spec.success.equals:
        return _result(
            spec,
            dependency_id,
            ready=False,
            reason="value_mismatch",
            http_status=response.status_code,
            latency_ms=latency,
            path_value=value,
            digest=digest,
        )
    return _result(
        spec,
        dependency_id,
        ready=True,
        http_status=response.status_code,
        latency_ms=latency,
        path_value=value,
        digest=digest,
    )
