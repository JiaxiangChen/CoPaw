# -*- coding: utf-8 -*-
"""受理阶段加载依赖定义并调用 SWE 内部探测接口。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .....config.constant import SWE_INTERNAL_API_BASE_URL_ENV
from ..swe_routing import swe_base_for_source
from .identity import CallerIdentity

logger = logging.getLogger(__name__)

DEPENDENCIES = "swe_cron_dependencies"
BEIJING = timezone(timedelta(hours=8))
MIN_TIMEOUT_SECONDS = 10.0
MAX_TIMEOUT_SECONDS = 305.0
MAX_DEPENDENCIES = 20
REASON_UNAVAILABLE = "unavailable"
REASON_NOT_READY = "not_ready"
REFERENCE_UNAVAILABLE = "cron_dependency_reference_unavailable"
DEPENDENCY_BLOCKED_SQL = (
    "EXISTS (SELECT 1 FROM swe_cron_managed_batch_members dm "
    "JOIN swe_cron_batch_dependencies bd "
    "ON bd.batch_id COLLATE utf8mb4_bin=dm.batch_id "
    "AND bd.source_id COLLATE utf8mb4_bin=dm.source_id "
    "WHERE dm.current_execution_id=r.execution_id "
    "AND dm.source_id=r.source_id AND bd.status<>'ready')"
)

DEFINITION_COLUMNS = (
    "dependency_id",
    "name",
    "method",
    "url",
    "headers_json",
    "query_json",
    "body_json",
    "success_json",
    "timeout_ms",
    "enabled",
    "version",
)
SELECT_COLUMNS = ", ".join(f"`{name}`" for name in DEFINITION_COLUMNS)


@dataclass(frozen=True)
class DependencyAdmission:
    """一次受理使用的依赖判定结论与冻结快照。"""

    configured: bool = False
    ready: bool = True
    reason: str | None = None
    snapshot: list[dict[str, Any]] = field(default_factory=list)
    results: list[dict[str, Any]] = field(default_factory=list)
    business_date: str = ""
    poll_seconds: int = 300
    max_wait_seconds: int = 28800

    @property
    def failing(self) -> list[dict[str, Any]]:
        return [item for item in self.results if not item.get("ready")]


def business_today(now: datetime | None = None) -> str:
    value = (now or datetime.now(timezone.utc)).astimezone(BEIJING)
    return value.strftime("%Y-%m-%d")


def _json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _definition(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": str(row.get("name") or ""),
        "method": str(row.get("method") or "GET"),
        "url": str(row.get("url") or ""),
        "headers": _json(row.get("headers_json"), {}),
        "query": _json(row.get("query_json"), {}),
        "body": _json(row.get("body_json"), None),
        "success": _json(
            row.get("success_json"),
            {"path": [], "equals": None},
        ),
        "timeout_ms": int(row.get("timeout_ms") or 10000),
        "enabled": bool(row.get("enabled")),
    }


async def _load_rows(
    db,
    dependency_ids: list[str],
    tenant_id: str,
    source_id: str,
    *,
    lock: bool = False,
) -> dict[str, dict[str, Any]]:
    if not dependency_ids:
        return {}
    placeholders = ",".join(["%s"] * len(dependency_ids))
    rows = await db.fetch_all(
        f"SELECT {SELECT_COLUMNS} FROM {DEPENDENCIES} "
        f"WHERE `tenant_id` COLLATE utf8mb4_bin=%s "
        f"AND `source_id` COLLATE utf8mb4_bin=%s AND `enabled`=1 "
        f"AND `dependency_id` IN ({placeholders})"
        + (" FOR UPDATE" if lock else ""),
        tuple([tenant_id, source_id, *dependency_ids]),
    )
    return {str(row["dependency_id"]): row for row in rows}


async def validate_dependency_references(db, spec):
    refs = spec.get("dependencies") or []
    if not refs:
        return
    ids = [ref["dependency_id"] for ref in refs]
    rows = await _load_rows(
        db,
        ids,
        spec["tenant_id"],
        spec["source_id"],
        lock=True,
    )
    if any(dependency_id not in rows for dependency_id in ids):
        raise ValueError(REFERENCE_UNAVAILABLE)


def _payload(
    *,
    caller,
    job_id: str,
    business_date: str,
    items: list[dict[str, Any]],
    batch_id: str | None = None,
    receipt_id: str | None = None,
) -> dict[str, Any]:
    return {
        "identity": {
            "tenant_id": caller.tenant_id,
            "source_id": caller.source_id,
            "agent_id": caller.agent_id,
            "job_id": job_id,
            "user_id": caller.actor_id,
            "scope_id": None,
            "batch_id": batch_id,
            "execution_id": None,
            "receipt_id": receipt_id,
        },
        "business_date": business_date,
        "dependencies": [
            {
                "dependency_id": item["dependency_id"],
                "version": item["version"],
            }
            for item in items
        ],
    }


async def _post(
    swe_base: str,
    payload: dict[str, Any],
    caller,
    timeout: float,
):
    headers = {
        "X-User-Id": caller.actor_id,
        "X-Tenant-Id": caller.tenant_id,
        "X-Source-Id": caller.source_id,
        "X-Agent-Id": caller.agent_id,
    }
    token = os.environ.get("SWE_INTERNAL_TOKEN", "")
    if token:
        headers["X-Internal-Token"] = f"Bearer {token}"
    base = swe_base_for_source(
        caller.source_id,
        swe_base,
        internal=True,
    ).rstrip("/")
    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
    ) as client:
        response = await asyncio.wait_for(
            client.post(
                f"{base}/api/internal/cron/dependencies/check",
                headers=headers,
                json=payload,
            ),
            timeout=timeout,
        )
    response.raise_for_status()
    body = response.json()
    results = body.get("results")
    if (
        not isinstance(results, list)
        or len(results) != len(payload["dependencies"])
        or any(
            not isinstance(result, dict)
            or result.get("dependency_id") != item["dependency_id"]
            or type(result.get("ready")) is not bool
            for result, item in zip(results, payload["dependencies"])
        )
    ):
        raise ValueError("invalid_dependency_check_response")
    return results


async def probe_frozen_dependencies(
    items,
    *,
    caller,
    job_id,
    business_date,
    batch_id=None,
    receipt_id=None,
):
    swe_base = os.environ.get(SWE_INTERNAL_API_BASE_URL_ENV, "").strip()
    if swe_base and items:
        timeout = max(
            MIN_TIMEOUT_SECONDS,
            max(item["definition"]["timeout_ms"] for item in items) / 1000 + 5,
        )
        try:
            return await _post(
                swe_base,
                _payload(
                    caller=caller,
                    job_id=job_id,
                    business_date=business_date,
                    items=items,
                    batch_id=batch_id,
                    receipt_id=receipt_id,
                ),
                caller,
                min(timeout, MAX_TIMEOUT_SECONDS),
            )
        except Exception as exc:
            logger.warning(
                "依赖探测调用失败 job_id=%s error_type=%s",
                job_id,
                type(exc).__name__,
            )
    return [
        {
            "dependency_id": item["dependency_id"],
            "ready": False,
            "reason": REASON_UNAVAILABLE,
        }
        for item in items
    ]


def _dependency_snapshot(dependency_ids, rows):
    snapshot = []
    missing = []
    for dependency_id in dependency_ids:
        row = rows.get(dependency_id)
        if row is None or not bool(row.get("enabled")):
            missing.append(dependency_id)
            continue
        definition = _definition(row)
        snapshot.append(
            {
                "dependency_id": dependency_id,
                "version": int(row.get("version") or 1),
                "name": definition["name"],
                "definition": definition,
            },
        )
    return snapshot, missing


async def check_dependencies(
    db,
    spec: dict[str, Any],
    *,
    caller,
    job_id: str,
    now: datetime | None = None,
    batch_id: str | None = None,
    receipt_id: str | None = None,
) -> DependencyAdmission:
    """事务外判定依赖；任何异常都转成不可用结论，不阻断受理事务。"""
    refs = spec.get("dependencies")
    if not refs:
        return DependencyAdmission()
    poll_seconds = int(spec.get("dependency_poll_interval_seconds") or 300)
    max_wait_seconds = int(
        spec.get("dependency_max_wait_seconds") or 28800,
    )
    date_value = business_today(now)
    dependency_ids = [
        str(ref["dependency_id"])
        for ref in refs
        if isinstance(ref, dict) and ref.get("dependency_id")
    ]
    try:
        rows = await _load_rows(
            db,
            dependency_ids,
            str(spec.get("tenant_id") or ""),
            str(spec.get("source_id") or ""),
        )
    except Exception as exc:
        logger.warning(
            "依赖定义读取失败 job_id=%s error_type=%s",
            job_id,
            type(exc).__name__,
        )
        return DependencyAdmission(
            configured=True,
            ready=False,
            reason=REFERENCE_UNAVAILABLE,
            business_date=date_value,
            poll_seconds=poll_seconds,
            max_wait_seconds=max_wait_seconds,
        )

    snapshot, missing = _dependency_snapshot(dependency_ids, rows)
    if len(snapshot) != len(refs):
        return DependencyAdmission(
            configured=True,
            ready=False,
            reason=REFERENCE_UNAVAILABLE,
            results=[
                {
                    "dependency_id": item,
                    "ready": False,
                    "reason": REASON_UNAVAILABLE,
                }
                for item in missing
            ],
        )

    results = await probe_frozen_dependencies(
        snapshot,
        caller=replace(
            caller,
            actor_id=spec.get("dispatch", {}).get("target", {}).get("user_id")
            or caller.actor_id,
        ),
        job_id=job_id,
        business_date=date_value,
        batch_id=batch_id,
        receipt_id=receipt_id,
    )
    ready = bool(results) and all(bool(item.get("ready")) for item in results)
    reason = None
    if not ready:
        failing = next(
            (item for item in results if not item.get("ready")),
            None,
        )
        reason = (failing or {}).get("reason") or REASON_NOT_READY
    return DependencyAdmission(
        configured=True,
        ready=ready,
        reason=reason,
        snapshot=snapshot,
        results=results,
        business_date=date_value,
        poll_seconds=poll_seconds,
        max_wait_seconds=max_wait_seconds,
    )


async def check_job_dependencies(db, row):
    """单次执行与补跑按当前任务定义检查，分发子任务使用父定义。"""
    from .repository import ManagedCronRepository

    owner = await ManagedCronRepository(db).dependency_owner(row)
    return await check_dependencies(
        db,
        json.loads(owner["spec_json"]),
        caller=CallerIdentity(
            owner["tenant_id"],
            owner["source_id"],
            owner["agent_id"],
            owner.get("creator_user_id") or owner["tenant_id"],
        ),
        job_id=owner["job_id"],
    )
