# -*- coding: utf-8 -*-
"""依赖探测编排：加载租户环境、并发探测并落探测记录。"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Mapping

from ...envs.runtime import load_tenant_runtime_env
from .dependency_client import DependencyProbeResult, beijing_today, probe
from .dependency_models import (
    DependencyCheckItem,
    DependencyCheckResult,
    DependencyIdentity,
)
from .dependency_store import CronDependencyStore

logger = logging.getLogger(__name__)


def load_identity_env(identity: DependencyIdentity) -> dict[str, str]:
    """读取租户环境；缺上下文时返回空环境，由占位符判定给出失败原因。"""
    try:
        return load_tenant_runtime_env(
            runtime_scope_id=identity.scope_id,
            tenant_id=identity.tenant_id or None,
            source_id=identity.source_id or None,
            allow_missing_context=True,
        )
    except Exception as exc:
        logger.warning(
            "依赖探测环境加载失败 tenant=%s source=%s error_type=%s",
            identity.tenant_id,
            identity.source_id,
            type(exc).__name__,
        )
        return {}


async def check_dependencies(
    items: list[DependencyCheckItem],
    *,
    identity: DependencyIdentity,
    business_date: str | None = None,
    overrides: Mapping[str, str] | None = None,
    store: CronDependencyStore | None = None,
    record: bool = False,
    source: str = "schedule",
    client_factory=None,
) -> list[DependencyCheckResult]:
    """并发探测所有依赖；单条异常不阻断其余依赖。"""
    if not items:
        return []
    env = load_identity_env(identity)
    date_value = business_date or beijing_today()
    results = await asyncio.gather(
        *(
            probe(
                item.definition,
                dependency_id=item.dependency_id,
                env=env,
                overrides=overrides,
                business_date=date_value,
                client_factory=client_factory,
            )
            for item in items
        ),
        return_exceptions=True,
    )
    normalized: list[DependencyCheckResult] = []
    for item, outcome in zip(items, results):
        if isinstance(outcome, BaseException):
            logger.warning(
                "依赖探测异常 dependency_id=%s error_type=%s",
                item.dependency_id,
                type(outcome).__name__,
            )
            result = DependencyProbeResult(
                dependency_id=item.dependency_id,
                ready=False,
                reason="unavailable",
            )
        else:
            result = outcome
        normalized.append(DependencyCheckResult(**result.__dict__))

    if record and store is not None:
        for item, result in zip(items, normalized):
            try:
                await store.record_check(
                    identity=identity,
                    dependency_id=item.dependency_id,
                    dependency_version=item.version,
                    source=source,
                    ready=result.ready,
                    http_status=result.http_status,
                    latency_ms=result.latency_ms,
                    reason=result.reason,
                    response_digest=result.response_digest,
                )
            except Exception as exc:
                logger.warning(
                    "依赖探测记录写入失败 dependency_id=%s error_type=%s",
                    item.dependency_id,
                    type(exc).__name__,
                )
    return normalized


def all_ready(results: list[DependencyCheckResult]) -> bool:
    return bool(results) and all(item.ready for item in results)
