# -*- coding: utf-8 -*-
"""临时任务持久受理及逐项恢复，执行事实仍归托管批次。"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from httpx import HTTPError

from .auto_retry import AutoBatchRetry
from .batch_failures import read_batch, require_manager
from .batch_members import MEMBERS, RECEIPTS, record_batch_members
from .batch_retry_policy import BatchRetryPolicyUnavailable, max_batch_attempts
from .contracts import ManagedCronNotFound
from .definition import canonical, request_hash
from .dependency_gate import REFERENCE_UNAVAILABLE, check_job_dependencies
from .executions import (
    JOB_WHERE,
    RUN_TABLE,
    ExecutionConflict,
    ExecutionRequest,
    ExecutionStore,
    _ready,
)
from .identity import CallerIdentity
from .model_resolution import resolve_agent_model
from .operations import IDENTITY_FIELDS, utc_now
from .repository import ManagedCronRepository
from .run_accounting import occupied_run_sql
from .storage import insert, transaction, update
from .temp_queue_control import (
    CLEAR_SEQUENCE_SCOPE,
    CONTROL,
    GENERATION,
    TEMP_ORIGIN,
    WATERMARK,
    TempQueueConflict,
    cancel_waiting,
    lock_clear_sequence,
    lock_source_control,
    read_control,
)

REQUESTS = "swe_cron_temp_queue_requests"
ITEMS = "swe_cron_temp_queue_request_items"
BULK = "push"
SINGLE = "single"
PUSH_RETRY_DELAY = timedelta(seconds=30)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class JobPushOptions:
    expected_definition_version: int
    ignore_dependencies: bool
    b3_trace_id: str | None


@dataclass(frozen=True)
class _PreparedTarget:
    version: int | None = None
    model: dict | Exception | None = None
    dependency_error: str | None = None


class _RetryPolicyRequired(Exception):
    """可能存在自动重试，需要在事务外获取配置。"""


async def _apply_with_retry_policy(db, apply, read_retry_overrides):
    try:
        async with transaction(db) as tx:
            return await apply(
                tx,
                None if read_retry_overrides is not None else {},
            )
    except _RetryPolicyRequired:
        overrides = await read_retry_overrides()
    async with transaction(db) as tx:
        return await apply(tx, overrides)


def _identity(row):
    return tuple(row[name] for name in IDENTITY_FIELDS)


class _TargetGrant:
    async def authorize(self, db, caller, job_id):
        return await _target(db, caller.job_key(job_id))


async def _target(db, key, caller=None):
    repository = ManagedCronRepository(db)
    if caller is not None:
        if key != caller.job_key(key[-1]):
            raise ManagedCronNotFound("cron_temp_task_not_found")
        return await repository._authorized_row(caller, key[-1], True)
    row = await repository._get_row(key, include_deleted=True)
    if row["management_owner"] != "scheduler":
        raise ManagedCronNotFound("cron_temp_task_not_found")
    return row


def _request_record(request_id, targets, entry, caller, remote_ip):
    scope = request_hash(
        (
            [entry]
            if caller is None
            else [
                entry,
                caller.tenant_id,
                caller.source_id,
                caller.agent_id,
                caller.actor_id,
            ]
        ),
    )
    return {
        "request_pk": request_hash([scope, request_id]),
        "request_scope": scope,
        "request_id": request_id,
        "request_hash": request_hash(targets),
        "entry_point": entry,
        "actor_id": caller.actor_id if caller else TEMP_ORIGIN,
        "remote_ip": remote_ip,
        "accepted_at": utc_now(),
        "item_count": len(targets),
        "accepted_generation": 0,
        "status": "pending",
    }


async def _existing(db, record, *, lock=False):
    saved = await db.fetch_one(
        f"SELECT * FROM {REQUESTS} WHERE request_pk=%s"
        + (" FOR UPDATE" if lock else ""),
        (record["request_pk"],),
    )
    if saved and saved["request_hash"] != record["request_hash"]:
        raise TempQueueConflict("cron_temp_request_content_conflict")
    return saved


def _receipt(record):
    accepted = record["accepted_at"]
    if isinstance(accepted, str):
        accepted = datetime.fromisoformat(accepted)
    return {
        "request_id": record["request_id"],
        "accepted_at": accepted.replace(tzinfo=timezone.utc).isoformat(),
        "item_count": record["item_count"],
    }


async def accept_bulk(db, request_id, targets, remote_ip=None):
    record = _request_record(request_id, targets, BULK, None, remote_ip)
    saved = await _existing(db, record)
    if saved:
        return _receipt(saved)
    try:
        async with transaction(db) as tx:
            await insert(tx, REQUESTS, record)
            await _insert_items(tx, record["request_pk"], targets)
            record["accepted_generation"] = await lock_clear_sequence(tx)
            record["accepted_at"] = utc_now()
            await update(
                tx,
                REQUESTS,
                {
                    "accepted_generation": record["accepted_generation"],
                    "accepted_at": record["accepted_at"],
                },
                "request_pk=%s",
                (record["request_pk"],),
            )
    except Exception as exc:
        if not exc.args or exc.args[0] != 1062:
            raise
        saved = await _existing(db, record)
        if not saved:
            raise
        return _receipt(saved)
    logger.info(
        "临时批量推送已受理 request_id=%s item_count=%s remote_ip=%s",
        request_id,
        len(targets),
        remote_ip,
    )
    return _receipt(record)


async def _insert_items(tx, request_pk, targets):
    for start in range(0, len(targets), 200):
        chunk = targets[start : start + 200]
        values = ",".join("(%s,%s,%s,%s,%s,%s)" for _ in chunk)
        params = tuple(
            value
            for index, key in enumerate(chunk, start)
            for value in (request_pk, index, *key)
        )
        await tx.execute(
            f"INSERT INTO {ITEMS} (request_pk,item_index,{','.join(IDENTITY_FIELDS)}) VALUES {values}",
            params,
        )


async def _item(db, request_pk, index):
    return await db.fetch_one(
        f"SELECT * FROM {ITEMS} WHERE request_pk=%s AND item_index=%s",
        (request_pk, index),
    )


async def _prepare(db, target, run=None):
    try:
        row = await _target(db, target)
        _ready(
            row,
            ExecutionRequest(
                "batch",
                TEMP_ORIGIN,
                expected_definition_version=(
                    run.expected_definition_version if run else None
                ),
                temp_queue_generation=0,
            ),
        )
    except (ManagedCronNotFound, ExecutionConflict):
        return _PreparedTarget()
    version = row["definition_version"]
    if run is not None and not run.ignore_dependencies:
        admission = await check_job_dependencies(db, row)
        if not admission.ready:
            error = (
                REFERENCE_UNAVAILABLE
                if admission.reason == REFERENCE_UNAVAILABLE
                else "cron_dependency_not_ready"
            )
            return _PreparedTarget(version, dependency_error=error)
    spec = json.loads(row["spec_json"])
    try:
        model = (
            await resolve_agent_model(row, spec)
            if spec["task_type"] == "agent"
            else None
        )
    except (HTTPError, ValueError) as exc:
        # 模型服务不可用时仍可判定丢弃，经去重后才要求解析成功。
        model = exc
    return _PreparedTarget(version, model)


def _outcome(outcome, reason=None, row=None, batch_id=None):
    return {
        "outcome": outcome,
        "reason": reason,
        "batch_id": batch_id,
        "execution_id": row["execution_id"] if row else None,
        "execution_status": row["status"] if row else None,
        "attempt": (
            row.get("business_attempt", row.get("dispatch_attempt"))
            if row
            else None
        ),
    }


async def _in_flight(tx, key, definition, generation, overrides):
    identity = " AND ".join(
        f"r.{name}=%s AND r.{name} COLLATE utf8mb4_bin=%s"
        for name in IDENTITY_FIELDS
    )
    params = tuple(part for value in key for part in (value, value))
    active = await tx.fetch_one(
        f"SELECT r.* FROM {RUN_TABLE} r WHERE {identity} "
        f"AND (r.status IN ('queued','dispatch_failed') OR {occupied_run_sql('r')}) "
        f"AND (r.{GENERATION} IS NULL OR r.{GENERATION}>=%s OR r.dispatch_owner<>'' "
        "OR r.status NOT IN ('queued','dispatch_failed')) "
        "LIMIT 1",
        (*params, generation),
    )
    if active:
        batch = await tx.fetch_one(
            f"SELECT batch_id,business_attempt FROM {MEMBERS} WHERE current_execution_id=%s AND source_id=%s LIMIT 1",
            (active["execution_id"], key[1]),
        )
        return _outcome(
            "dropped",
            "in_flight",
            {**active, **(batch or {})},
            batch["batch_id"] if batch else None,
        )
    failed = await tx.fetch_all(
        f"SELECT r.*,m.batch_id,m.business_attempt FROM {RUN_TABLE} r "
        f"JOIN {MEMBERS} m ON m.current_execution_id=r.execution_id AND m.source_id=r.source_id "
        f"JOIN {RECEIPTS} c ON c.batch_id=m.batch_id AND c.source_id=m.source_id "
        f"WHERE {identity} AND c.kind='batch' AND c.status='accepted' AND c.batch_paused=0 "
        "AND r.definition_version=%s AND (r.status='error' OR r.settled_status='error')",
        (*params, definition["definition_version"]),
    )
    attempt_limit = (
        max_batch_attempts(overrides, key[1])
        if overrides is not None
        else None
    )
    for row in failed:
        temp = row.get(GENERATION) is not None
        watermark = WATERMARK if temp else "queue_invalidation_version"
        if row["enqueued_state_version"] < (
            definition.get(f"state_{watermark}") or 0
        ):
            continue
        try:
            _ready(
                definition,
                ExecutionRequest(
                    "batch",
                    TEMP_ORIGIN,
                    temp_queue_generation=row.get(GENERATION),
                ),
            )
        except ExecutionConflict:
            continue
        if await AutoBatchRetry._eligible(tx, row, attempt_limit):
            if overrides is None:
                raise _RetryPolicyRequired
            return _outcome("dropped", "in_flight", row, row["batch_id"])
    return None


async def _enqueue(tx, definition, item, request, state, prepared, run):
    key = _identity(item)
    actor = (
        definition["creator_user_id"]
        if request["entry_point"] == BULK
        else request["actor_id"]
    )
    caller = CallerIdentity(*key[:3], actor)
    now = utc_now()
    batch_id = request_hash(
        [TEMP_ORIGIN, item["request_pk"], item["item_index"]],
    )
    parent = tuple(
        definition.get(f"parent_{name}") for name in IDENTITY_FIELDS
    )
    follow_key = parent if all(parent) else key
    follow = await tx.fetch_one(
        f"SELECT batch_follow_level FROM swe_cron_job_states WHERE {JOB_WHERE}",
        follow_key,
    )
    dispatch_meta = {
        "batch_id": batch_id,
        "batch_created_at": now.isoformat(" "),
        "batch_follow_level": follow["batch_follow_level"] if follow else 0,
    }
    if run is not None:
        dispatch_meta["b3_trace_id"] = run.b3_trace_id
        if run.ignore_dependencies:
            forced_at = now.replace(tzinfo=timezone.utc).isoformat()
            dispatch_meta.update(
                dependency_forced_by=actor,
                dependency_forced_at=forced_at,
            )
    command = ExecutionRequest(
        "batch",
        batch_id,
        scheduled_at=now.replace(tzinfo=timezone.utc),
        expected_definition_version=prepared.version,
        temp_queue_generation=state["generation"],
        dispatch_meta=dispatch_meta,
    )
    execution, _ = await ExecutionStore(
        tx,
        grant=_TargetGrant(),
    ).enqueue_in_transaction(
        tx,
        caller,
        key[-1],
        command,
        resolved_model=prepared.model,
    )
    await insert(
        tx,
        RECEIPTS,
        {
            **dict(zip(IDENTITY_FIELDS, key)),
            "receipt_id": batch_id,
            "batch_id": batch_id,
            "origin": TEMP_ORIGIN,
            "kind": "batch",
            "status": "accepted",
            "trigger_id": batch_id,
            "external_job_id": "",
            "operation_id": "",
            "logical_fire_at": now,
            "physical_fire_at": now,
            "created_at": now,
            "response_json": "{}",
            "members_json": canonical(
                [
                    {
                        "identity": list(key),
                        "execution_id": execution["execution_id"],
                    },
                ],
            ),
        },
    )
    await record_batch_members(tx, batch_id, now=now)
    return _outcome(
        "enqueued",
        row={**execution, "business_attempt": 1},
        batch_id=batch_id,
    )


async def _decide(
    tx,
    record,
    item,
    state,
    prepared,
    overrides,
    *,
    run=None,
    caller=None,
):
    if record["accepted_generation"] < state["generation"]:
        return _outcome("cancelled", "cancelled_by_clear")
    key = _identity(item)
    await tx.fetch_one(
        f"SELECT job_id FROM swe_cron_jobs_v2 WHERE {JOB_WHERE} FOR UPDATE",
        key,
    )
    try:
        definition = await _target(tx, key, caller)
        _ready(
            definition,
            ExecutionRequest(
                "batch",
                TEMP_ORIGIN,
                expected_definition_version=(
                    run.expected_definition_version if run else None
                ),
                temp_queue_generation=state["generation"],
            ),
        )
    except (ManagedCronNotFound, ExecutionConflict) as exc:
        return _outcome("rejected", str(exc))
    active = await _in_flight(
        tx,
        key,
        definition,
        state["generation"],
        overrides,
    )
    if active:
        return active
    if prepared.version != definition["definition_version"]:
        raise TempQueueConflict("cron_temp_definition_changed")
    if prepared.dependency_error:
        return _outcome("rejected", prepared.dependency_error)
    if isinstance(prepared.model, Exception):
        raise prepared.model
    return await _enqueue(tx, definition, item, record, state, prepared, run)


async def _finish(tx, record, item, result):
    await update(
        tx,
        ITEMS,
        {**result, "processed_at": utc_now()},
        "request_pk=%s AND item_index=%s",
        (item["request_pk"], item["item_index"]),
    )
    next_index = item["item_index"] + 1
    complete = next_index == record["item_count"]
    values = {"next_item_index": next_index}
    if complete:
        values.update(status="complete", lease_owner="", lease_until=None)
    elif record["lease_owner"]:
        values["lease_until"] = utc_now() + timedelta(seconds=60)
    await update(
        tx,
        REQUESTS,
        values,
        "request_pk=%s",
        (record["request_pk"],),
    )


def _log(record, item, result):
    logger.info(
        "临时推送完成入口=%s request_id=%s remote_ip=%s identity=%s outcome=%s reason=%s execution_id=%s batch_id=%s status=%s attempt=%s",
        record["entry_point"],
        record["request_id"],
        record["remote_ip"],
        _identity(item),
        result["outcome"],
        result["reason"],
        result["execution_id"],
        result["batch_id"],
        result["execution_status"],
        result["attempt"],
    )


async def accept_single(
    db,
    caller,
    request_id,
    target,
    remote_ip=None,
    *,
    read_retry_overrides=None,
    run: JobPushOptions | None = None,
):
    if run is None or run.ignore_dependencies:
        require_manager(caller)
    if target[1] != caller.source_id:
        raise ManagedCronNotFound("cron_temp_task_not_found")
    target_caller = caller if run is not None else None
    if target_caller is not None:
        await _target(db, target, target_caller)
    record = _request_record(request_id, [target], SINGLE, caller, remote_ip)
    if run is not None:
        record["request_hash"] = request_hash(
            [
                target,
                run.expected_definition_version,
                run.ignore_dependencies,
            ],
        )
    if await _existing(db, record):
        saved = await _item(db, record["request_pk"], 0)
        return {name: saved[name] for name in _outcome("pending")}
    prepared = await _prepare(db, target, run)
    item = {
        **dict(zip(IDENTITY_FIELDS, target)),
        "request_pk": record["request_pk"],
        "item_index": 0,
    }

    async def apply(tx, overrides):
        state = await lock_source_control(tx, caller.source_id)
        if await _existing(tx, record, lock=True):
            saved = await _item(tx, record["request_pk"], 0)
            return {name: saved[name] for name in _outcome("pending")}, True
        record["accepted_generation"] = state["generation"]
        await insert(tx, REQUESTS, record)
        await _insert_items(tx, record["request_pk"], [target])
        result = await _decide(
            tx,
            record,
            item,
            state,
            prepared,
            overrides,
            run=run,
            caller=target_caller,
        )
        await _finish(tx, record, item, result)
        return result, False

    result, reused = await _apply_with_retry_policy(
        db,
        apply,
        read_retry_overrides,
    )
    if not reused:
        _log(record, item, result)
    return result


async def _lease(db, pk, owner):
    now = utc_now()
    return await db.execute(
        f"UPDATE {REQUESTS} SET lease_owner=%s,lease_until=%s WHERE request_pk=%s "
        "AND status='pending' AND (lease_until IS NULL OR lease_until<=%s)",
        (owner, now + timedelta(seconds=60), pk, now),
    )


async def _process_item(db, record, owner, read_retry_overrides):
    item = await _item(db, record["request_pk"], record["next_item_index"])
    state = await read_control(db, item["source_id"])
    prepared = _PreparedTarget()
    if record["accepted_generation"] >= state["generation"]:
        prepared = await _prepare(db, _identity(item))

    async def apply(tx, overrides):
        state = await lock_source_control(tx, item["source_id"])
        current = await tx.fetch_one(
            f"SELECT * FROM {REQUESTS} WHERE request_pk=%s FOR UPDATE",
            (record["request_pk"],),
        )
        lease = current["lease_until"]
        if isinstance(lease, str):
            lease = datetime.fromisoformat(lease)
        if (
            current["lease_owner"] != owner
            or current["next_item_index"] != item["item_index"]
            or lease is None
            or lease <= utc_now()
        ):
            return None
        result = await _decide(tx, current, item, state, prepared, overrides)
        await _finish(tx, current, item, result)
        return result

    result = await _apply_with_retry_policy(db, apply, read_retry_overrides)
    if result is None:
        return False
    _log(record, item, result)
    record["next_item_index"] += 1
    return True


async def recover_pushes(db, limit, *, read_retry_overrides=None):
    candidates = await db.fetch_all(
        f"SELECT * FROM {REQUESTS} WHERE entry_point='push' AND status='pending' "
        "AND (lease_until IS NULL OR lease_until<=%s) "
        "ORDER BY COALESCE(lease_until,accepted_at),request_pk LIMIT %s",
        (utc_now(), limit),
    )
    policy = None

    # 单轮复用配置结果，避免每个依赖配置的请求各等一次网络超时。
    async def read_once():
        nonlocal policy
        if policy is None:
            try:
                policy = await read_retry_overrides()
            except BatchRetryPolicyUnavailable as exc:
                policy = exc
        if isinstance(policy, BatchRetryPolicyUnavailable):
            raise BatchRetryPolicyUnavailable(str(policy)) from policy
        return policy

    read_policy = read_once if read_retry_overrides is not None else None
    count = 0
    for record in candidates:
        owner, pk = str(uuid4()), record["request_pk"]
        if not await _lease(db, pk, owner):
            continue
        retry_at = None
        try:
            while (
                count < limit
                and record["next_item_index"] < record["item_count"]
            ):
                if not await _process_item(db, record, owner, read_policy):
                    break
                count += 1
        except Exception as exc:
            retry_at = utc_now() + PUSH_RETRY_DELAY
            logger.warning(
                "临时批量处理延后 request_id=%s retry_at=%s error_type=%s",
                record["request_id"],
                retry_at,
                type(exc).__name__,
            )
        finally:
            # 无持有者时，保留的 lease_until 表示请求最早可重试时间。
            await db.execute(
                f"UPDATE {REQUESTS} SET lease_owner='',lease_until=%s WHERE request_pk=%s AND lease_owner=%s",
                (retry_at, pk, owner),
            )
        if count >= limit:
            break
    return count


async def set_paused(db, source_id, paused):
    async with transaction(db) as tx:
        state = await lock_source_control(tx, source_id)
        if bool(state["paused"]) != paused:
            await tx.execute(
                f"UPDATE {CONTROL} SET paused=%s WHERE source_id=%s",
                (int(paused), source_id),
            )
        return {**state, "paused": paused}


async def clear(db, source_id, actor):
    async with transaction(db) as tx:
        await lock_source_control(tx, source_id)
        generation = (await lock_clear_sequence(tx)) + 1
        await tx.execute(
            f"UPDATE {CONTROL} SET generation=%s WHERE source_id=%s",
            (generation, CLEAR_SEQUENCE_SCOPE),
        )
        await tx.execute(
            f"UPDATE {CONTROL} SET generation=%s,cleared_by=%s,cleared_at=%s WHERE source_id=%s",
            (generation, actor, utc_now(), source_id),
        )
    logger.info(
        "临时队列清空已受理 source_id=%s generation=%s actor=%s",
        source_id,
        generation,
        actor,
    )
    return {"clear_generation": generation}


async def cancel(db, caller, batch_id):
    receipt = await read_batch(db, caller, batch_id)
    if receipt.get("origin") != TEMP_ORIGIN:
        raise ManagedCronNotFound("cron_temp_item_not_found")
    async with transaction(db) as tx:
        await read_control(tx, caller.source_id, lock=True)
        row = await tx.fetch_one(
            f"SELECT r.* FROM {MEMBERS} m JOIN {RUN_TABLE} r ON r.execution_id=m.current_execution_id "
            "WHERE m.batch_id=%s AND m.source_id=%s FOR UPDATE",
            (batch_id, caller.source_id),
        )
        if not row or row.get(GENERATION) is None:
            raise ManagedCronNotFound("cron_temp_item_not_found")
        result = await cancel_waiting(tx, row, "cancelled_by_manager")
    return {
        "batch_id": batch_id,
        "execution_id": result["execution_id"],
        "status": result["status"],
    }


async def sweep_cleared(db, limit):
    sources = await db.fetch_all(
        f"SELECT source_id,generation FROM {CONTROL} WHERE source_id<>%s AND generation>0 "
        "ORDER BY generation,source_id",
        (CLEAR_SEQUENCE_SCOPE,),
    )
    count = 0
    for state in sources:
        count += await _sweep_source(db, state, limit - count)
        if count >= limit:
            break
    return count


async def _sweep_source(db, state, limit):
    async with transaction(db) as tx:
        rows = await tx.fetch_all(
            f"SELECT * FROM {RUN_TABLE} WHERE source_id=%s AND status IN ('queued','dispatch_failed') "
            f"AND {GENERATION}<%s AND dispatch_owner='' "
            f"ORDER BY status,{GENERATION},queue_order LIMIT %s FOR UPDATE SKIP LOCKED",
            (state["source_id"], state["generation"], limit),
        )
        for row in rows:
            await cancel_waiting(tx, row, "cancelled_by_clear")
        return len(rows)
