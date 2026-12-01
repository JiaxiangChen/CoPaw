# -*- coding: utf-8 -*-
"""批成员业务重试共用入队，运输恢复仍复用原执行身份。"""

import json
import logging
from dataclasses import replace
from datetime import datetime, timezone

from .batch_failures import (
    STOP_TYPES,
    failure_preview,
    is_failure,
    member_rows,
    read_batch,
    retry_block_reason,
)
from .batch_members import MEMBERS
from .batch_follow import read_batch_follow_level
from .batch_retry_contract import BatchRetryConflict, ManagedBatchRetryRequest
from .definition import canonical, request_hash
from .dispatch_events import EVENTS, append_run_event, failure_type
from .executions import (
    ExecutionConflict,
    ExecutionRequest,
    ExecutionStore,
    JOB_WHERE,
)
from .operations import utc_now
from .repository import IDENTITY_FIELDS, _SELECT
from .storage import insert, transaction, update
from .temp_queue_control import (
    GENERATION,
    TEMP_ORIGIN,
    WAITING,
    WATERMARK,
    read_control,
)

logger = logging.getLogger(__name__)


class BatchRetryGrant:
    """授权只来自已锁定批成员，不制造目标用户的管理员身份。"""

    def __init__(self, key, *, require_manager=True):
        self.key = key
        self.require_manager = require_manager

    async def authorize(self, db, caller, job_id):
        if (self.require_manager and not caller.is_manager) or caller.job_key(
            job_id,
        ) != self.key:
            raise PermissionError("cron_batch_retry_forbidden")
        where = " AND ".join(
            f"d.{name}=%s AND d.{name} COLLATE utf8mb4_bin=%s"
            for name in IDENTITY_FIELDS
        )
        row = await db.fetch_one(
            f"{_SELECT} WHERE {where} FOR UPDATE",
            tuple(value for part in self.key for value in (part, part)),
        )
        if row is None or row["management_owner"] != "scheduler":
            raise ExecutionConflict("cron_job_not_ready")
        return row


def _stale(row, candidate):
    pairs = (
        (row["execution_id"], candidate.execution_id),
        (row["member_version"], candidate.member_version),
        (row["version"], candidate.execution_version),
        (row["business_attempt"], candidate.business_attempt),
        (row["current_definition_version"], candidate.definition_version),
    )
    return any(left != right for left, right in pairs)


def _utc(value):
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    if parsed is None:
        raise ValueError("cron_batch_logical_time_missing")
    return (
        parsed.replace(tzinfo=timezone.utc)
        if parsed.tzinfo is None
        else parsed.astimezone(timezone.utc)
    )


class BatchRetryService:
    def __init__(self, db, *, retry_overrides=None):
        self.db = db
        self.retry_overrides = retry_overrides

    async def preview(self, caller, batch_id, types=(), *, offset=0):
        return await failure_preview(
            self.db,
            caller,
            batch_id,
            types,
            offset=offset,
        )

    async def retry(
        self,
        caller,
        batch_id,
        command: ManagedBatchRetryRequest,
        *,
        b3_trace_id=None,
    ):
        from .batch_retry_policy import (
            BatchRetryPolicyUnavailable,
            max_batch_attempts,
        )
        from .retry_priority import lane_for_batch

        receipt = await read_batch(self.db, caller, batch_id)
        key = tuple(receipt[name] for name in IDENTITY_FIELDS)
        digest = request_hash(
            [caller.source_id, caller.actor_id, batch_id, command.request_id],
        )
        fingerprint = request_hash(command.model_dump())
        try:
            overrides = (
                await self.retry_overrides() if self.retry_overrides else {}
            )
        except BatchRetryPolicyUnavailable:
            # 在线配置仅影响重试优先级，人工受理仍可继续。
            overrides = {}
        async with transaction(self.db) as tx:
            control = (
                await read_control(tx, receipt["source_id"], lock=True)
                if receipt.get("origin") == TEMP_ORIGIN
                else None
            )
            await tx.fetch_one(
                f"SELECT job_id FROM swe_cron_jobs_v2 WHERE {JOB_WHERE} FOR UPDATE",
                key,
            )
            receipt = await read_batch(tx, caller, batch_id, lock=True)
            previous = await self._previous(tx, digest, fingerprint)
            if previous is not None:
                return previous
            if receipt["batch_paused"]:
                raise BatchRetryConflict("cron_batch_paused")
            rows = await member_rows(tx, receipt)
            by_id = {row["member_id"]: row for row in rows}
            if any(item.member_id not in by_id for item in command.candidates):
                raise LookupError("cron_batch_member_not_found")
            await self._lock_candidates(tx, by_id, command.candidates)
            # 等待行锁时执行状态可能变化，必须重读，不用预览快照执行。
            by_id = {
                row["member_id"]: row
                for row in await member_rows(
                    tx,
                    receipt,
                    lock=True,
                    member_ids=tuple(
                        item.member_id for item in command.candidates
                    ),
                )
            }
            retry_lane = (
                "normal"
                if control is not None
                else await lane_for_batch(
                    tx,
                    batch_id,
                    max_batch_attempts(overrides, caller.source_id),
                )
            )
            result = await self._apply(
                tx,
                caller,
                receipt,
                command,
                by_id,
                digest,
                retry_lane,
                b3_trace_id,
                temp_generation=(
                    control["generation"] if control is not None else None
                ),
            )
            await self._audit(tx, receipt, caller, digest, fingerprint, result)
        logger.info(
            "人工批重试已提交 batch_id=%s request_id=%s queued=%s skipped=%s",
            batch_id,
            command.request_id,
            result["queued"],
            result["skipped"],
        )
        return result

    @staticmethod
    async def _previous(tx, digest, fingerprint):
        previous = await tx.fetch_one(
            f"SELECT details_json FROM {EVENTS} WHERE event_key=%s",
            (digest,),
        )
        if previous is None:
            return None
        payload = json.loads(previous["details_json"])
        if payload["request_hash"] != fingerprint:
            raise BatchRetryConflict("cron_retry_request_content_conflict")
        return {**payload["response"], "reused": True}

    @staticmethod
    async def _lock_candidates(tx, rows, candidates):
        selected = sorted(
            (rows[item.member_id] for item in candidates),
            key=lambda row: tuple(row[name] for name in IDENTITY_FIELDS),
        )
        for row in selected:
            key = tuple(row[name] for name in IDENTITY_FIELDS)
            await tx.fetch_one(
                f"SELECT job_id FROM swe_cron_jobs_v2 WHERE {JOB_WHERE} FOR UPDATE",
                key,
            )
            await tx.fetch_one(
                "SELECT execution_id FROM swe_cron_execution_runs WHERE execution_id=%s FOR UPDATE",
                (row["execution_id"],),
            )

    async def _apply(
        self,
        tx,
        caller,
        receipt,
        command,
        rows,
        digest,
        retry_lane,
        b3_trace_id,
        *,
        temp_generation=None,
    ):
        batch_id = receipt["batch_id"]
        follow_level = (
            await read_batch_follow_level(tx, receipt)
            if temp_generation is None
            else 0
        )
        results = []
        audit = {
            "batch_id": batch_id,
            "actor_id": caller.actor_id,
            "request_key": digest,
        }
        for candidate in command.candidates:
            row = rows[candidate.member_id]
            reason = self._skip_reason(row, candidate, command.confirm_stopped)
            if temp_generation is not None and row["status"] in WAITING:
                if row[GENERATION] < temp_generation:
                    reason = "cancelled_by_clear"
                elif row["enqueued_state_version"] < (
                    row.get(f"current_{WATERMARK}") or 0
                ):
                    reason = "cron_temp_execution_invalidated"
            if reason:
                results.append(
                    {
                        "member_id": row["member_id"],
                        "status": "skipped",
                        "reason": reason,
                    },
                )
                await self._decision(
                    tx,
                    row,
                    audit,
                    "retry_skipped",
                    reason,
                )
                continue
            try:
                new_run = await self._enqueue(
                    tx,
                    caller,
                    {
                        **row,
                        "retry_dispatch_lane": retry_lane,
                        "retry_b3_trace_id": b3_trace_id,
                    },
                    batch_id,
                    digest,
                    follow_level=follow_level,
                    temp_generation=temp_generation,
                )
            except ExecutionConflict as exc:
                reason = str(exc)
                results.append(
                    {
                        "member_id": row["member_id"],
                        "status": "skipped",
                        "reason": reason,
                    },
                )
                await self._decision(
                    tx,
                    row,
                    audit,
                    "retry_skipped",
                    reason,
                )
                continue
            await self._decision(
                tx,
                new_run,
                audit,
                "retry_accepted",
                "cron_retry_queued",
                member_id=row["member_id"],
            )
            results.append(
                {
                    "member_id": row["member_id"],
                    "execution_id": new_run["execution_id"],
                    "status": "queued",
                    "transport_only": new_run["execution_id"]
                    == row["execution_id"],
                },
            )
        queued = sum(item["status"] == "queued" for item in results)
        return {
            "batch_id": batch_id,
            "request_id": command.request_id,
            "queued": queued,
            "skipped": len(results) - queued,
            "results": results,
            "reused": False,
        }

    @staticmethod
    def _skip_reason(row, candidate, confirmed):
        if _stale(row, candidate):
            return "cron_retry_preview_stale"
        if not is_failure(row):
            return "cron_retry_not_failed"
        blocked = retry_block_reason(row)
        if blocked:
            return blocked
        if row["status"] == "dispatch_failed" and row.get("accepted_at"):
            return "cron_retry_acceptance_inconsistent"
        if failure_type(row) in STOP_TYPES and not confirmed:
            raise ValueError("cron_retry_confirmation_required")
        return None

    @staticmethod
    async def _enqueue(
        tx,
        caller,
        row,
        batch_id,
        digest,
        *,
        follow_level,
        grant=None,
        retry_at=None,
        temp_generation=None,
    ):
        key = tuple(row[name] for name in IDENTITY_FIELDS)
        target = replace(
            caller,
            tenant_id=row["tenant_id"],
            agent_id=row["agent_id"],
        )
        store = ExecutionStore(tx, grant=grant or BatchRetryGrant(key))
        current = await store.grant.authorize(tx, target, row["job_id"])
        from .executions import _ready, valid_b3_trace_id

        original_meta = json.loads(row.get("dispatch_meta_json") or "{}")
        if temp_generation is not None:
            follow_level = original_meta.get("batch_follow_level", 0)
        # 人工请求的空 B3 同样替换旧值，系统重试沿用当前执行的元数据。
        if "retry_b3_trace_id" in row:
            original_meta.pop("b3_trace_id", None)
            if b3_trace_id := valid_b3_trace_id(row["retry_b3_trace_id"]):
                original_meta["b3_trace_id"] = b3_trace_id
        command = ExecutionRequest(
            "batch",
            request_hash([digest, row["member_id"]]),
            scheduled_at=_utc(row["scheduled_fire_at"]),
            expected_definition_version=row["current_definition_version"],
            temp_queue_generation=temp_generation,
            not_before_at=retry_at or datetime.now(timezone.utc),
            dispatch_meta={
                **{
                    name: original_meta[name]
                    for name in (
                        "batch_created_at",
                        "batch_queue_order",
                        "b3_trace_id",
                    )
                    if name in original_meta
                },
                "batch_follow_level": follow_level,
                "dispatch_lane": (
                    "normal"
                    if temp_generation is not None
                    else row.get("retry_dispatch_lane")
                    or row.get("dispatch_lane")
                    or "normal"
                ),
                "batch_id": batch_id,
                "batch_member_id": row["member_id"],
                "business_attempt": row["business_attempt"] + 1,
                "previous_execution_id": row["execution_id"],
                "dispatch_order": row["member_order"],
            },
        )
        _ready(current, command)
        if row["status"] == "dispatch_failed" and not row.get("accepted_at"):
            values = {
                "status": "queued",
                "dispatch_owner": "",
                "dispatch_lease_until": None,
                "error_code": None,
                "dispatch_meta_json": canonical(
                    {**original_meta, "batch_follow_level": follow_level},
                ),
                "version": row["version"] + 1,
                "updated_at": utc_now(),
            }
            if temp_generation is not None:
                values.update(
                    {GENERATION: temp_generation, "dispatch_lane": "normal"},
                )
            await update(
                tx,
                "swe_cron_execution_runs",
                values,
                "execution_id=%s AND version=%s",
                (row["execution_id"], row["version"]),
            )
            result = {**row, **values}
            await append_run_event(tx, result, "transport_requeued")
            return result
        run, _ = await store.enqueue_in_transaction(
            tx,
            target,
            row["job_id"],
            command,
            resolved_model=(
                {"provider_id": row["provider_id"], "model": row["model_id"]}
                if temp_generation is not None
                else None
            ),
        )
        await update(
            tx,
            MEMBERS,
            {
                "current_execution_id": run["execution_id"],
                "business_attempt": row["business_attempt"] + 1,
                "version": row["member_version"] + 1,
                "updated_at": utc_now(),
            },
            "batch_id=%s AND member_id=%s AND version=%s",
            (batch_id, row["member_id"], row["member_version"]),
        )
        return run

    @staticmethod
    async def _decision(
        tx,
        run,
        audit,
        kind,
        reason,
        *,
        member_id=None,
    ):
        selected = member_id or run["member_id"]
        key = request_hash([audit["request_key"], selected, kind])
        await insert(
            tx,
            EVENTS,
            {
                "event_id": key,
                "event_key": key,
                **{name: run[name] for name in IDENTITY_FIELDS},
                "execution_id": run["execution_id"],
                "batch_id": audit["batch_id"],
                "member_id": selected,
                "event_type": kind,
                "execution_version": run["version"],
                "actor_id": audit["actor_id"],
                "occurred_at": utc_now(),
                "details_json": canonical({"reason": reason}),
            },
        )

    @staticmethod
    async def _audit(tx, receipt, caller, digest, fingerprint, result):
        await insert(
            tx,
            EVENTS,
            {
                "event_id": digest,
                "event_key": digest,
                **{name: receipt[name] for name in IDENTITY_FIELDS},
                "execution_id": None,
                "batch_id": receipt["batch_id"],
                "member_id": None,
                "event_type": "retry_request",
                "execution_version": None,
                "actor_id": caller.actor_id,
                "occurred_at": utc_now(),
                "details_json": canonical(
                    {"request_hash": fingerprint, "response": result},
                ),
            },
        )
