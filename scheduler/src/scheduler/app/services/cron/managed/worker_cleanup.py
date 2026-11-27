# -*- coding: utf-8 -*-
"""清理已确认的共享 Worker 占位，保留执行及审计记录。"""

import json
from datetime import timezone
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from ..batch_operations import _refresh_batch
from .batch_failures import require_manager
from .capacity import TransactionCursor
from .date_policy import BEIJING
from .dispatch_events import (
    WORKER_CLEARED,
    WORKER_CLEARED_MESSAGE,
    append_run_event,
)
from .operations import utc_now
from .repository import IDENTITY_FIELDS
from .run_accounting import direct_dispatch_sql, occupied_run_sql
from .settlement import PROTOCOL
from .storage import transaction, update

RUNS = "swe_cron_execution_runs"
INTENTS = "swe_cron_dispatch_intents"
LEGACY_ACTIVE = "status IN ('claimed','acknowledged','dispatched')"
JOB_KEY = " AND ".join(
    f"{name}=%s AND {name} COLLATE utf8mb4_bin=%s" for name in IDENTITY_FIELDS
)
MANAGED_ACTIVE = f"{PROTOCOL} AND {occupied_run_sql('r')} AND NOT {direct_dispatch_sql('r')}"


class LegacyWorkerTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int = Field(gt=0)
    attempt_count: int = Field(ge=0)
    batch_id: str = Field(min_length=1, max_length=128)


class WorkerCleanupTargets(BaseModel):
    model_config = ConfigDict(extra="forbid")
    managed: list[Annotated[str, Field(min_length=1, max_length=128)]]
    legacy: list[LegacyWorkerTarget]


def _pool_filter(provider_id, model_id, *, legacy=False):
    columns = ("provider_id", "model_id")
    if legacy:
        columns = tuple(
            f"COALESCE(NULLIF({name},''),'default')" for name in columns
        )
    clauses = [
        f" AND {name} COLLATE utf8mb4_bin=%s"
        for name, value in zip(columns, (provider_id, model_id))
        if value is not None
    ]
    return "".join(clauses), tuple(
        value for value in (provider_id, model_id) if value is not None
    )


async def worker_cleanup_targets(db, caller, provider_id, model_id):
    require_manager(caller)
    scope = (caller.source_id, caller.source_id)
    pool, params = _pool_filter(provider_id, model_id)
    legacy_pool, legacy_params = _pool_filter(
        provider_id,
        model_id,
        legacy=True,
    )
    async with transaction(db) as tx:
        managed = await tx.fetch_all(
            f"SELECT r.execution_id FROM {RUNS} r "
            "WHERE r.source_id=%s AND r.source_id COLLATE utf8mb4_bin=%s "
            f"AND {MANAGED_ACTIVE}{pool} ORDER BY r.execution_id",
            (*scope, *params),
        )
        legacy = await tx.fetch_all(
            f"SELECT id,attempt_count,batch_id FROM {INTENTS} "
            "WHERE source_id=%s AND source_id COLLATE utf8mb4_bin=%s "
            f"AND {LEGACY_ACTIVE}{legacy_pool} ORDER BY batch_id,id",
            (*scope, *legacy_params),
        )
    return {
        "managed": [row["execution_id"] for row in managed],
        "legacy": [{**row, "id": str(row["id"])} for row in legacy],
    }


async def cleanup_workers(db, caller, targets):
    require_manager(caller)
    managed = sorted(set(targets.managed))
    legacy = {
        (row.batch_id, row.id, row.attempt_count) for row in targets.legacy
    }
    now = utc_now()
    legacy_now = (
        now.replace(tzinfo=timezone.utc)
        .astimezone(BEIJING)
        .replace(
            tzinfo=None,
        )
    )
    async with transaction(db) as tx:
        cleared = 0
        for execution_id in managed:
            cleared += await _clear_managed(tx, caller, execution_id, now)
        batches = set()
        for batch_id, intent_id, attempt in sorted(legacy):
            changed = await _clear_legacy(
                tx,
                caller,
                batch_id,
                intent_id,
                attempt,
                legacy_now,
            )
            if changed:
                batches.add(batch_id)
                cleared += 1
        for batch_id in sorted(batches):
            await _refresh_batch(
                TransactionCursor(tx),
                caller.source_id,
                batch_id,
                legacy_now,
                current_read=True,
            )
    return {
        "cleared": cleared,
        "skipped": len(managed) + len(legacy) - cleared,
    }


async def _clear_managed(tx, caller, execution_id, now):
    scope = (execution_id, caller.source_id, caller.source_id)
    registered = await tx.fetch_one(
        f"SELECT {','.join(IDENTITY_FIELDS)} FROM {RUNS} "
        "WHERE execution_id=%s AND source_id=%s AND source_id COLLATE utf8mb4_bin=%s",
        scope,
    )
    if registered is None:
        return False
    key = tuple(registered[name] for name in IDENTITY_FIELDS for _ in range(2))
    # SWE 开始或提交结果时也先锁定义，再锁执行和任务状态。
    await tx.fetch_one(
        f"SELECT job_id FROM swe_cron_jobs_v2 WHERE {JOB_KEY} FOR UPDATE",
        key,
    )
    row = await tx.fetch_one(
        f"SELECT r.* FROM {RUNS} r WHERE r.execution_id=%s "
        "AND r.source_id=%s AND r.source_id COLLATE utf8mb4_bin=%s "
        f"AND {MANAGED_ACTIVE} FOR UPDATE",
        scope,
    )
    if row is None:
        return False
    values = {
        "settled_status": "error",
        "settled_error_code": WORKER_CLEARED,
        "settled_at": now,
        "dispatch_owner": "",
        "dispatch_lease_until": None,
        "run_owner": "",
        "run_lease_until": None,
        "worker_feedback_used": 1,
        "updated_at": now,
        "version": row["version"] + 1,
    }
    main_failed = row["status"] != "success"
    if main_failed:
        values.update(
            status="error",
            error_code=WORKER_CLEARED,
            finished_at=now,
            result_json=json.dumps(
                {
                    "failure_type": "other",
                    "error_detail": WORKER_CLEARED_MESSAGE,
                },
                ensure_ascii=False,
            ),
        )
    await update(tx, RUNS, values, "execution_id=%s", (execution_id,))
    if row["status"] == "running":
        await _refresh_managed_runtime(tx, key, now)
    event_row = {**row, **values, "actor_id": caller.actor_id}
    if main_failed:
        await append_run_event(tx, event_row, "error")
    await append_run_event(tx, event_row, "settled")
    return True


async def _refresh_managed_runtime(tx, key, now):
    latest = await tx.fetch_one(
        f"SELECT status,error_code,result_json FROM {RUNS} WHERE {JOB_KEY} "
        "AND (started_at IS NOT NULL OR status='running') "
        "ORDER BY (status='running') DESC,started_order DESC,execution_id DESC LIMIT 1 FOR UPDATE",
        key,
    )
    if latest and latest["status"] == "running":
        return
    last_status = latest["status"] if latest else "error"
    last_error = WORKER_CLEARED_MESSAGE
    if latest:
        last_error = latest["error_code"]
        try:
            result = json.loads(latest.get("result_json") or "{}")
        except (TypeError, ValueError):
            result = {}
        detail = (
            result.get("error_detail") if isinstance(result, dict) else None
        )
        if last_error and isinstance(detail, str) and detail.strip():
            last_error = detail[:2048]
    await tx.execute(
        "UPDATE swe_cron_job_states SET last_status=%s,last_error=%s,"
        "state_version=state_version+1,updated_at=%s "
        f"WHERE {JOB_KEY} AND last_status='running'",
        (last_status, last_error, now, *key),
    )


async def _clear_legacy(tx, caller, batch_id, intent_id, attempt, now):
    source = caller.source_id
    batch = await tx.fetch_one(
        "SELECT batch_id FROM swe_cron_dispatch_batches WHERE batch_id=%s "
        "AND source_id=%s AND source_id COLLATE utf8mb4_bin=%s FOR UPDATE",
        (batch_id, source, source),
    )
    if batch is None:
        return False
    intent = await tx.fetch_one(
        f"SELECT job_id,tenant_id FROM {INTENTS} WHERE id=%s "
        "AND attempt_count=%s AND batch_id=%s "
        "AND source_id=%s AND source_id COLLATE utf8mb4_bin=%s "
        f"AND {LEGACY_ACTIVE} FOR UPDATE",
        (intent_id, attempt, batch_id, source, source),
    )
    if intent is None:
        return False
    await tx.execute(
        f"UPDATE {INTENTS} SET status='failed',completed_at=%s,"
        "locked_at=NULL,lock_owner='',claim_token='',error_message=%s,"
        "updated_at=%s,worker_feedback_attempt=attempt_count WHERE id=%s",
        (now, WORKER_CLEARED_MESSAGE, now, intent_id),
    )
    await tx.execute(
        "UPDATE swe_cron_executions SET status='error',async_status='error',"
        "error_message=%s,end_time=COALESCE(end_time,%s) "
        "WHERE dispatch_intent_id=%s AND dispatch_batch_id=%s "
        "AND dispatch_attempt=%s AND job_id COLLATE utf8mb4_bin=%s "
        "AND tenant_id COLLATE utf8mb4_bin=%s AND status<>'error' "
        "AND NOT (status='success' AND COALESCE(async_status,'') IN ('success','error'))",
        (
            WORKER_CLEARED_MESSAGE,
            now,
            intent_id,
            batch_id,
            attempt,
            intent["job_id"],
            intent["tenant_id"],
        ),
    )
    await tx.execute(
        "INSERT INTO swe_cron_dispatch_events "
        "(batch_id,intent_id,source_id,event_type,details,created_at) "
        "VALUES (%s,%s,%s,'intent_failed',%s,%s)",
        (
            batch_id,
            intent_id,
            source,
            json.dumps(
                {
                    "actor": caller.actor_id,
                    "error": WORKER_CLEARED_MESSAGE,
                    "model_failure": 0,
                },
                ensure_ascii=False,
            ),
            now,
        ),
    )
    return True
