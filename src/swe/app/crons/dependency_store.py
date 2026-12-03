# -*- coding: utf-8 -*-
"""依赖定义与探测记录的 MySQL 仓储，不创建表也不吞掉数据库错误。"""

from __future__ import annotations

import builtins
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from .dependency_models import (
    DependencyDebugRequest,
    DependencyIdentity,
    DependencyRecord,
    DependencySpec,
    DependencyUpdateRequest,
    row_to_record,
)

TABLE = "swe_cron_dependencies"
CHECKS = "swe_cron_dependency_checks"
JOBS = "swe_cron_jobs_v2"
COLUMNS = (
    "dependency_id",
    "tenant_id",
    "source_id",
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
    "last_trial_at",
    "last_trial_ok",
    "last_trial_text",
    "created_by",
    "created_at",
    "updated_by",
    "updated_at",
)
SELECT_COLUMNS = ", ".join(f"`{name}`" for name in COLUMNS)
JSON_FIELDS = {
    "headers": "headers_json",
    "query": "query_json",
    "body": "body_json",
    "success": "success_json",
}
SCOPE = (
    "`tenant_id` COLLATE utf8mb4_bin=%s AND `source_id` COLLATE utf8mb4_bin=%s"
)


class DependencyStoreUnavailable(RuntimeError):
    """依赖表不可用，调用方应返回 503 而不是当成空数据。"""


class DependencyConflict(RuntimeError):
    """版本冲突或记录不存在，调用方应返回 409/404。"""


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _json_columns(spec: DependencySpec) -> dict[str, str | None]:
    payload: dict[str, str | None] = {
        name: None for name in JSON_FIELDS.values()
    }
    payload["headers_json"] = _dump(
        {k: v.model_dump(mode="json") for k, v in spec.headers.items()},
    )
    payload["query_json"] = _dump(
        {k: v.model_dump(mode="json") for k, v in spec.query.items()},
    )
    payload["body_json"] = None if spec.body is None else _dump(spec.body)
    payload["success_json"] = _dump(spec.success.model_dump(mode="json"))
    return payload


def _definition_values(spec: DependencySpec) -> dict[str, Any]:
    return {
        "name": spec.name,
        "method": spec.method,
        "url": spec.url,
        "timeout_ms": spec.timeout_ms,
        "enabled": 1 if spec.enabled else 0,
        **_json_columns(spec),
    }


class CronDependencyStore:
    """依赖定义的读写；所有查询都带 tenant/source 隔离条件。"""

    def __init__(self, db: Any) -> None:
        self.db = db

    async def list(
        self,
        *,
        tenant_id: str,
        source_id: str,
        keyword: str = "",
        enabled: bool | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[DependencyRecord], int]:
        where = [SCOPE]
        params: list[Any] = [tenant_id, source_id]
        if keyword:
            where.append("`name` LIKE %s")
            params.append(f"%{keyword}%")
        if enabled is not None:
            where.append("`enabled`=%s")
            params.append(1 if enabled else 0)
        condition = " AND ".join(where)
        try:
            total_row = await self.db.fetch_one(
                f"SELECT COUNT(*) AS total FROM {TABLE} WHERE {condition}",
                tuple(params),
            )
            rows = await self.db.fetch_all(
                f"SELECT {SELECT_COLUMNS} FROM {TABLE} WHERE {condition} "
                "ORDER BY `updated_at` DESC,`dependency_id` DESC LIMIT %s OFFSET %s",
                tuple([*params, limit, offset]),
            )
        except Exception as exc:
            raise DependencyStoreUnavailable() from exc
        return [row_to_record(row) for row in rows], int(
            (total_row or {}).get("total") or 0,
        )

    async def get(
        self,
        dependency_id: str,
        *,
        tenant_id: str,
        source_id: str,
        include_disabled: bool = True,
    ) -> DependencyRecord | None:
        try:
            rows = await self.db.fetch_all(
                f"SELECT {SELECT_COLUMNS} FROM {TABLE} "
                f"WHERE `dependency_id`=%s AND {SCOPE} LIMIT 1",
                (dependency_id, tenant_id, source_id),
            )
        except Exception as exc:
            raise DependencyStoreUnavailable() from exc
        if not rows:
            return None
        record = row_to_record(rows[0])
        if not include_disabled and not record.enabled:
            return None
        return record

    async def job_dependency_ids(
        self,
        identity: DependencyIdentity,
    ) -> builtins.list[str] | None:
        try:
            row = await self.db.fetch_one(
                f"SELECT spec_json FROM {JOBS} WHERE {SCOPE} "
                "AND agent_id COLLATE utf8mb4_bin=%s "
                "AND job_id COLLATE utf8mb4_bin=%s "
                "AND creator_user_id COLLATE utf8mb4_bin=%s "
                "AND management_owner='scheduler' AND deleted_at IS NULL",
                (
                    identity.tenant_id,
                    identity.source_id,
                    identity.agent_id,
                    identity.job_id,
                    identity.user_id,
                ),
            )
        except Exception as exc:
            raise DependencyStoreUnavailable() from exc
        if row is None:
            return None
        refs = json.loads(row["spec_json"]).get("dependencies") or []
        return [ref["dependency_id"] for ref in refs]

    async def batch_snapshot(self, identity: DependencyIdentity):
        try:
            row = await self.db.fetch_one(
                "SELECT d.snapshot_json FROM swe_cron_batch_dependencies d "
                "JOIN swe_cron_managed_trigger_receipts r ON r.batch_id=d.batch_id COLLATE utf8mb4_bin "
                "AND r.source_id=d.source_id COLLATE utf8mb4_bin "
                "AND r.tenant_id=d.tenant_id COLLATE utf8mb4_bin "
                "AND r.job_id=d.parent_job_id COLLATE utf8mb4_bin AND r.kind='batch' "
                "WHERE d.batch_id=%s AND d.tenant_id COLLATE utf8mb4_bin=%s "
                "AND d.source_id COLLATE utf8mb4_bin=%s "
                "AND r.agent_id COLLATE utf8mb4_bin=%s "
                "AND d.parent_job_id COLLATE utf8mb4_bin=%s AND d.status='waiting'",
                (
                    identity.batch_id,
                    identity.tenant_id,
                    identity.source_id,
                    identity.agent_id,
                    identity.job_id,
                ),
            )
        except Exception as exc:
            raise DependencyStoreUnavailable() from exc
        return json.loads(row["snapshot_json"]) if row else None

    async def create(
        self,
        spec: DependencySpec,
        *,
        tenant_id: str,
        source_id: str,
        actor: str,
    ) -> DependencyRecord:
        now = utc_now()
        dependency_id = f"dep_{uuid.uuid4().hex[:24]}"
        values = {
            "dependency_id": dependency_id,
            "tenant_id": tenant_id,
            "source_id": source_id,
            "version": 1,
            "created_by": actor,
            "created_at": now,
            "updated_by": actor,
            "updated_at": now,
            **_definition_values(spec),
        }
        columns = ", ".join(f"`{name}`" for name in values)
        placeholders = ", ".join(["%s"] * len(values))
        try:
            await self.db.execute(
                f"INSERT INTO {TABLE} ({columns}) VALUES ({placeholders})",
                tuple(values.values()),
            )
        except Exception as exc:
            raise DependencyStoreUnavailable() from exc
        return DependencyRecord(
            dependency_id=dependency_id,
            tenant_id=tenant_id,
            source_id=source_id,
            version=1,
            created_by=actor,
            created_at=now,
            updated_by=actor,
            updated_at=now,
            **spec.model_dump(),
        )

    async def update(
        self,
        dependency_id: str,
        request: DependencyUpdateRequest,
        *,
        tenant_id: str,
        source_id: str,
        actor: str,
    ) -> DependencyRecord:
        now = utc_now()
        values = {
            **_definition_values(request),
            "updated_by": actor,
            "updated_at": now,
            "version": request.expected_version + 1,
        }
        assignments = ", ".join(f"`{name}`=%s" for name in values)
        try:
            affected = await self.db.execute(
                f"UPDATE {TABLE} SET {assignments} "
                f"WHERE `dependency_id`=%s AND {SCOPE} AND `version`=%s",
                tuple(
                    [
                        *values.values(),
                        dependency_id,
                        tenant_id,
                        source_id,
                        request.expected_version,
                    ],
                ),
            )
        except Exception as exc:
            raise DependencyStoreUnavailable() from exc
        if not affected:
            raise DependencyConflict("dependency_version_conflict")
        record = await self.get(
            dependency_id,
            tenant_id=tenant_id,
            source_id=source_id,
        )
        if record is None:
            raise DependencyConflict("dependency_not_found")
        return record

    async def delete(
        self,
        dependency_id: str,
        *,
        tenant_id: str,
        source_id: str,
    ) -> None:
        try:
            async with self.db.transaction() as tx:
                params = (dependency_id, tenant_id, source_id)
                row = await tx.fetch_one(
                    f"SELECT dependency_id FROM {TABLE} "
                    f"WHERE dependency_id=%s AND {SCOPE} FOR UPDATE",
                    params,
                )
                if row is None:
                    return
                if await CronDependencyStore(tx).referencing_job(
                    dependency_id,
                    tenant_id=tenant_id,
                    source_id=source_id,
                ):
                    raise DependencyConflict("cron_dependency_in_use")
                await tx.execute(
                    f"DELETE FROM {TABLE} WHERE dependency_id=%s AND {SCOPE}",
                    params,
                )
        except DependencyConflict:
            raise
        except Exception as exc:
            raise DependencyStoreUnavailable() from exc

    async def referencing_job(
        self,
        dependency_id: str,
        *,
        tenant_id: str,
        source_id: str,
    ) -> dict[str, Any] | None:
        """反查仍在引用该依赖的任务定义，删除前用于保护。"""
        try:
            rows = await self.db.fetch_all(
                f"SELECT `tenant_id`,`source_id`,`agent_id`,`job_id` FROM {JOBS} "
                f"WHERE {SCOPE} AND `deleted_at` IS NULL "
                "AND JSON_CONTAINS("
                "JSON_EXTRACT(`spec_json`, '$.dependencies[*].dependency_id'),"
                " JSON_QUOTE(%s)) LIMIT 1",
                (tenant_id, source_id, dependency_id),
            )
            if not rows:
                rows = await self.db.fetch_all(
                    "SELECT job_id FROM swe_cron_registration_journal "
                    f"WHERE {SCOPE} AND action IN ('create','update') "
                    "AND status IN ('pending','running','failed') AND JSON_CONTAINS("
                    "JSON_EXTRACT(payload_json, '$.spec.dependencies[*].dependency_id'),"
                    " JSON_QUOTE(%s)) LIMIT 1",
                    (tenant_id, source_id, dependency_id),
                )
        except Exception as exc:
            raise DependencyStoreUnavailable() from exc
        return rows[0] if rows else None

    async def record_trial(
        self,
        dependency_id: str,
        *,
        tenant_id: str,
        source_id: str,
        ok: bool,
        text: str,
    ) -> None:
        await self.db.execute(
            f"UPDATE {TABLE} SET `last_trial_at`=%s,`last_trial_ok`=%s,"
            "`last_trial_text`=%s "
            f"WHERE `dependency_id`=%s AND {SCOPE}",
            (
                utc_now(),
                1 if ok else 0,
                text[:1024],
                dependency_id,
                tenant_id,
                source_id,
            ),
        )

    async def record_check(
        self,
        *,
        identity: DependencyIdentity,
        dependency_id: str,
        dependency_version: int,
        source: str,
        ready: bool,
        http_status: int | None,
        latency_ms: int | None,
        reason: str | None,
        response_digest: str,
    ) -> None:
        await self.db.execute(
            f"INSERT INTO {CHECKS} ("
            "source_id,tenant_id,agent_id,job_id,batch_id,execution_id,"
            "receipt_id,dependency_id,dependency_version,source,checked_at,"
            "ready,http_status,latency_ms,reason,response_digest"
            ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                identity.source_id,
                identity.tenant_id,
                identity.agent_id,
                identity.job_id,
                identity.batch_id,
                identity.execution_id,
                identity.receipt_id,
                dependency_id,
                dependency_version,
                source,
                utc_now(),
                1 if ready else 0,
                http_status,
                latency_ms,
                reason,
                response_digest[:512],
            ),
        )
