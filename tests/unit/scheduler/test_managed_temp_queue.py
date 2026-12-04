# -*- coding: utf-8 -*-
"""真实执行记录、清空边界与看板投影的临时队列回归。"""

import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

from httpx import ConnectError
import pytest

from tests.unit.scheduler.test_managed_cron_executions import (
    execution_setup,
)  # noqa: F401
from tests.unit.scheduler.test_managed_cron_management import create_payload


@pytest.mark.asyncio
async def test_bulk_api_publishes_recoverable_receipt(target):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from scheduler.app.routers import temp_queue as api
    from scheduler.app.services.cron.managed import temp_queue as queue
    from scheduler.app.services.cron.managed.operations import IDENTITY_FIELDS

    db, _, key = target
    app = FastAPI()
    app.state.managed_cron_worker = SimpleNamespace(retry_overrides=None)
    app.dependency_overrides[api.management_database] = lambda: db
    app.include_router(api.router)
    url = "/scheduler/cron/temp-queue/push"
    body = {"request_id": "batch", "items": [dict(zip(IDENTITY_FIELDS, key))]}
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        assert (
            await client.post(url, json={**body, "items": []})
        ).status_code == 422
        response = await client.post(url, json=body)
        assert response.status_code == 202
        assert (await client.post(url, json=body)).json() == response.json()
        assert (
            await client.post(url, json={**body, "items": body["items"] * 2})
        ).status_code == 409
    assert await queue.recover_pushes(db, 2) == 1
    assert (
        await db.fetch_one(
            "SELECT outcome FROM swe_cron_temp_queue_request_items",
        )
    )["outcome"] == "enqueued"


@pytest.mark.asyncio
async def test_single_push_of_fresh_task_does_not_read_retry_policy(target):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from scheduler.app.routers import temp_queue as api
    from scheduler.app.services.cron.managed.batch_retry_policy import (
        BatchRetryPolicyUnavailable,
    )
    from scheduler.app.services.cron.managed.operations import IDENTITY_FIELDS

    async def unavailable():
        raise BatchRetryPolicyUnavailable("retry policy offline")

    db, caller, key = target
    app = FastAPI()
    app.state.managed_cron_worker = SimpleNamespace(
        retry_overrides=unavailable,
    )
    app.dependency_overrides[api.management_database] = lambda: db
    app.dependency_overrides[api.caller_identity] = lambda: caller
    app.include_router(api.router)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/scheduler/cron/temp-queue/items",
            json={
                "request_id": "single-without-policy",
                **dict(zip(IDENTITY_FIELDS, key)),
            },
        )
    assert response.status_code == 200
    assert response.json()["outcome"] == "enqueued"


@pytest.mark.asyncio
async def test_push_job_allows_owner_and_checks_task_access(target):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from scheduler.app.routers import temp_queue as api

    db, caller, key = target
    app = FastAPI()
    app.state.managed_cron_worker = SimpleNamespace(retry_overrides=None)
    app.dependency_overrides[api.management_database] = lambda: db
    app.include_router(api.router, prefix="/api")
    url = f"/api/scheduler/cron/temp-queue/jobs/{key[-1]}/push"
    headers = {
        "X-User-Id": caller.actor_id,
        "X-Source-Id": caller.source_id,
    }
    body = {"request_id": "owner-push", "expected_definition_version": 1}
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        owner = await client.post(url, headers=headers, json=body)
        assert owner.status_code == 200
        assert owner.json()["outcome"] == "enqueued"
        unauthorized = await client.post(
            url,
            headers={
                **headers,
                "X-User-Id": "other-user",
                "X-Tenant-Id": caller.tenant_id,
            },
            json=body,
        )
        assert unauthorized.status_code == 404


@pytest.mark.asyncio
async def test_push_job_uses_run_request_and_child_identity(
    target,
    execution_setup,
    monkeypatch,
):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from scheduler.app.routers import temp_queue as api
    from scheduler.app.services.cron.managed import temp_queue as queue
    from scheduler.app.services.cron.managed.dependency_gate import (
        DependencyAdmission,
    )

    db, _, parent = target
    _, caller, management = execution_setup
    child_owner = replace(
        caller,
        tenant_id="child-owner",
        actor_id="child-owner",
    )
    child = await management.create(child_owner, create_payload("child"))
    db.conn.execute(
        "UPDATE swe_cron_jobs_v2 SET parent_tenant_id=?, parent_source_id=?, "
        "parent_agent_id=?, parent_job_id=? WHERE job_id=?",
        (*parent, child["job_id"]),
    )

    async def blocked(_db, definition):
        assert definition["job_id"] == child["job_id"]
        return DependencyAdmission(configured=True, ready=False)

    monkeypatch.setattr(queue, "check_job_dependencies", blocked)
    app = FastAPI()
    app.state.managed_cron_worker = SimpleNamespace(retry_overrides=None)
    app.dependency_overrides[api.management_database] = lambda: db
    app.include_router(api.router, prefix="/api")
    url = f"/api/scheduler/cron/temp-queue/jobs/{child['job_id']}/push"
    headers = {
        "X-User-Id": caller.actor_id,
        "X-Tenant-Id": child_owner.tenant_id,
        "X-Source-Id": caller.source_id,
        "X-Agent-Id": caller.agent_id,
        "X-User-Role": "manager",
        "X-B3-Traceid": "child-push-trace",
    }
    body = {"request_id": "child-push", "expected_definition_version": 1}
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            url,
            headers={**headers, "X-User-Role": "user"},
            json=body,
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "cron_dependency_not_ready"
        response = await client.post(
            url,
            headers=headers,
            json={"request_id": "stale", "expected_definition_version": 2},
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "cron_definition_version_conflict"
        forced = {
            **body,
            "request_id": "child-push-forced",
            "ignore_dependencies": True,
        }
        response = await client.post(
            url,
            headers={**headers, "X-User-Role": "user"},
            json=forced,
        )
        assert response.status_code == 403
        response = await client.post(url, headers=headers, json=forced)
        assert response.status_code == 200
        result = response.json()
        assert result["outcome"] == "enqueued"
        replay = await client.post(url, headers=headers, json=forced)
        assert replay.json() == result
        conflict = await client.post(
            url,
            headers=headers,
            json={**forced, "expected_definition_version": 2},
        )
        assert conflict.status_code == 409
        assert (
            conflict.json()["detail"] == "cron_temp_request_content_conflict"
        )
        duplicate = await client.post(
            url,
            headers=headers,
            json={**forced, "request_id": "child-push-duplicate"},
        )
        assert duplicate.status_code == 200
        assert duplicate.json()["outcome"] == "dropped"
        assert duplicate.json()["execution_id"] == result["execution_id"]

    rows = await db.fetch_all(
        "SELECT tenant_id,job_id,dispatch_meta_json FROM swe_cron_execution_runs",
    )
    assert [(row["tenant_id"], row["job_id"]) for row in rows] == [
        (child_owner.tenant_id, child["job_id"]),
    ]
    meta = json.loads(rows[0]["dispatch_meta_json"])
    assert meta["b3_trace_id"] == "child-push-trace"
    assert meta["dependency_forced_by"] == caller.actor_id


async def _failed_temp_execution(db, caller, key):
    from scheduler.app.services.cron.managed import temp_queue as queue
    from swe.app.crons.managed_results import ExecutionOutcome, ExecutionWriter

    item = await queue.accept_single(db, caller, "initial", key)
    identifier = item["execution_id"]
    writer = ExecutionWriter(db)
    await writer.accept(identifier, key)
    assert await writer.start(identifier, key, "temp-test")
    await writer.complete(
        identifier,
        key,
        "temp-test",
        ExecutionOutcome(
            "error",
            error_code="cron_execution_failed",
            execution_meta={"failure_type": "model_rate_limit"},
        ),
    )
    return item


@pytest.mark.asyncio
async def test_bulk_policy_failure_defers_only_requests_that_need_policy(
    target,
    execution_setup,
):
    from scheduler.app.services.cron.managed import temp_queue as queue
    from scheduler.app.services.cron.managed.batch_retry_policy import (
        BatchRetryPolicyUnavailable,
    )
    from scheduler.app.services.cron.managed.recovery import (
        ManagedRecoveryWorker,
    )

    db, caller, failed_key = target
    await _failed_temp_execution(db, caller, failed_key)
    other = replace(caller, source_id="branch-b")
    created = await execution_setup[2].create(
        other,
        create_payload("new-text", task_type="text", text="send"),
    )
    policy_calls = 0

    async def unavailable():
        nonlocal policy_calls
        assert not db.conn.in_transaction
        policy_calls += 1
        raise BatchRetryPolicyUnavailable("retry policy offline")

    for request_id in ("failed-one", "failed-two"):
        await queue.accept_bulk(db, request_id, [failed_key])
    await queue.accept_bulk(db, "fresh", [other.job_key(created["job_id"])])
    worker = SimpleNamespace(db=db, limit=3, retry_overrides=unavailable)

    assert await ManagedRecoveryWorker._temp_queue(worker) == 1
    assert policy_calls == 1
    rows = await db.fetch_all(
        "SELECT request_id,status,lease_until FROM swe_cron_temp_queue_requests "
        "WHERE entry_point='push' ORDER BY request_id",
    )
    assert [row["status"] for row in rows] == [
        "pending",
        "pending",
        "complete",
    ]
    assert all(row["lease_until"] for row in rows[:2])


@pytest.mark.asyncio
@pytest.mark.parametrize("automatic", [True, False])
async def test_temp_retry_keeps_batch_level_and_normal_lane(target, automatic):
    from scheduler.app.services.cron.managed import temp_queue as queue
    from scheduler.app.services.cron.managed.auto_retry import AutoBatchRetry
    from scheduler.app.services.cron.managed.batch_retry import (
        BatchRetryService,
    )
    from tests.unit.scheduler.test_managed_batch_retry import retry_body

    db, caller, key = target
    db.conn.execute("UPDATE swe_cron_job_states SET batch_follow_level=4")
    item = await _failed_temp_execution(db, caller, key)
    identifier = item["execution_id"]
    db.conn.execute("UPDATE swe_cron_job_states SET batch_follow_level=1")
    policy_calls = 0

    async def read_policy():
        nonlocal policy_calls
        assert not db.conn.in_transaction
        policy_calls += 1
        return {}

    duplicate = await queue.accept_single(
        db,
        caller,
        "before-retry",
        key,
        read_retry_overrides=read_policy,
    )
    assert policy_calls == 1
    assert (
        duplicate["outcome"] == "dropped"
        and duplicate["reason"] == "in_flight"
    )
    if automatic:
        assert await AutoBatchRetry(db).tick() == 1
    else:
        service = BatchRetryService(db)
        preview = await service.preview(caller, item["batch_id"])
        result = await service.retry(
            caller,
            item["batch_id"],
            retry_body(preview),
        )
        assert result["queued"] == 1
    attempt = await db.fetch_one(
        "SELECT * FROM swe_cron_execution_runs WHERE execution_id<>%s",
        (identifier,),
    )
    assert (
        attempt["temp_queue_generation"] == 0
        and attempt["dispatch_lane"] == "normal"
    )
    meta = json.loads(attempt["dispatch_meta_json"])
    assert (
        meta["batch_follow_level"] == 4
        and meta["batch_id"] == item["batch_id"]
    )


@pytest.fixture
async def target(execution_setup, monkeypatch):
    from scheduler.app.services.cron.managed import temp_queue

    db, caller, manager = execution_setup

    async def model(_row, _spec):
        return {"provider_id": "tenant-provider", "model": "tenant-model"}

    monkeypatch.setattr(temp_queue, "resolve_agent_model", model)
    created = await manager.create(caller, create_payload())
    return (
        db,
        replace(caller, is_manager=True),
        caller.job_key(created["job_id"]),
    )


@pytest.mark.asyncio
async def test_bulk_recovery_replay_and_clear_boundary(target):
    from scheduler.app.services.cron.managed import temp_queue as queue
    from scheduler.app.services.cron.managed.temp_queue_control import (
        TempQueueConflict,
    )

    db, caller, key = target
    await queue.accept_bulk(db, "bulk", [key, key, key])
    assert await queue.recover_pushes(db, 1) == 1
    old = db.conn.execute(
        "SELECT execution_id FROM swe_cron_execution_runs",
    ).fetchone()[0]
    assert (await queue.accept_bulk(db, "bulk", [key, key, key]))[
        "item_count"
    ] == 3
    with pytest.raises(TempQueueConflict):
        await queue.accept_bulk(db, "bulk", [key])

    assert await queue.clear(db, caller.source_id, caller.actor_id) == {
        "clear_generation": 1,
    }
    new = await queue.accept_single(db, caller, "new-after-clear", key)
    assert new["outcome"] == "enqueued"
    assert await queue.recover_pushes(db, 8) == 2
    assert await queue.sweep_cleared(db, 8) == 1
    status = dict(
        db.conn.execute(
            "SELECT execution_id,status FROM swe_cron_execution_runs",
        ),
    )
    assert status == {old: "cancelled", new["execution_id"]: "queued"}
    item_results = db.conn.execute(
        "SELECT outcome FROM swe_cron_temp_queue_request_items WHERE reason='cancelled_by_clear'",
    ).fetchall()
    assert [row[0] for row in item_results] == ["cancelled", "cancelled"]


@pytest.mark.asyncio
@pytest.mark.parametrize("next_poll_seconds", [1, 60])
async def test_bulk_failure_defers_request_and_other_source_continues(
    target,
    execution_setup,
    monkeypatch,
    next_poll_seconds,
):
    from scheduler.app.services.cron.managed import temp_queue as queue

    db, caller, broken_key = target
    other = replace(caller, source_id="branch-b")
    manager = execution_setup[2]
    healthy = await manager.create(
        other,
        create_payload("healthy-text", task_type="text", text="send"),
    )
    now = datetime(2026, 12, 1, 1)
    monkeypatch.setattr(queue, "utc_now", lambda: now)
    model_calls = 0
    resolve = queue.resolve_agent_model

    async def model(row, spec):
        nonlocal model_calls
        model_calls += 1
        if model_calls == 1:
            raise ConnectError("temporary model lookup failure")
        return await resolve(row, spec)

    monkeypatch.setattr(queue, "resolve_agent_model", model)
    await queue.accept_bulk(db, "older-broken", [broken_key])
    now += timedelta(seconds=1)
    await queue.accept_bulk(
        db,
        "newer-healthy",
        [other.job_key(healthy["job_id"])],
    )
    assert await queue.recover_pushes(db, 1) == 0
    pending = await db.fetch_one(
        "SELECT lease_owner,lease_until,next_item_index "
        "FROM swe_cron_temp_queue_requests WHERE request_id='older-broken'",
    )
    assert pending["lease_owner"] == ""
    assert pending["next_item_index"] == 0
    assert datetime.fromisoformat(pending["lease_until"]) == now + timedelta(
        seconds=30,
    )

    now += timedelta(seconds=next_poll_seconds)
    assert await queue.recover_pushes(db, 1) == 1
    assert model_calls == 1
    rows = await db.fetch_all("SELECT source_id FROM swe_cron_execution_runs")
    assert rows == [{"source_id": other.source_id}]
    now += timedelta(seconds=30)
    assert await queue.recover_pushes(db, 1) == 1
    assert model_calls == 2
    assert await queue.recover_pushes(db, 1) == 0


@pytest.mark.asyncio
async def test_clear_pause_and_mixed_push_stay_in_their_source(
    target,
    execution_setup,
):
    from scheduler.app.services.cron.managed import temp_queue as queue
    from scheduler.app.services.cron.managed.temp_queue_control import (
        read_control,
    )
    from scheduler.app.services.cron.managed.work_query import ManagedWorkQuery

    db, caller, key = target
    other = replace(caller, source_id="branch-b")
    manager = execution_setup[2]
    created = await manager.create(other, create_payload("other-source"))
    other_key = other.job_key(created["job_id"])
    later = await manager.create(other, create_payload("other-source-later"))
    later_key = other.job_key(later["job_id"])
    await queue.accept_bulk(db, "mixed", [key, other_key, key, later_key])
    assert await queue.recover_pushes(db, 2) == 2
    first, second = await db.fetch_all(
        "SELECT * FROM swe_cron_execution_runs ORDER BY queue_order",
    )
    work = ManagedWorkQuery(db, 8)

    await queue.set_paused(db, caller.source_id, True)
    assert not (await read_control(db, other.source_id))["paused"]
    remaining = await work.rows(running=False)
    assert remaining == [{"execution_id": second["execution_id"]}]
    other_item = await db.fetch_one(
        "SELECT batch_id FROM swe_cron_temp_queue_request_items WHERE item_index=1",
    )
    with pytest.raises(LookupError, match="cron_batch_not_found"):
        await queue.cancel(db, caller, other_item["batch_id"])
    await queue.clear(db, caller.source_id, caller.actor_id)
    assert (await read_control(db, other.source_id))["generation"] == 0
    assert await queue.recover_pushes(db, 8) == 2
    outcomes = await db.fetch_all(
        "SELECT outcome,reason FROM swe_cron_temp_queue_request_items WHERE item_index>=2 ORDER BY item_index",
    )
    assert outcomes == [
        {"outcome": "cancelled", "reason": "cancelled_by_clear"},
        {"outcome": "enqueued", "reason": None},
    ]
    assert await queue.sweep_cleared(db, 8) == 1
    rows = await db.fetch_all(
        "SELECT source_id,status FROM swe_cron_execution_runs ORDER BY queue_order",
    )
    assert rows == [
        {"source_id": first["source_id"], "status": "cancelled"},
        {"source_id": other.source_id, "status": "queued"},
        {"source_id": other.source_id, "status": "queued"},
    ]


@pytest.mark.asyncio
async def test_exact_task_dedup_and_cancelled_exec_cannot_accept(target):
    from scheduler.app.services.cron.managed import temp_queue as queue
    from swe.app.crons.managed_results import ExecutionWriter

    db, caller, key = target
    first, second = await asyncio.gather(
        queue.accept_single(db, caller, "first", key),
        queue.accept_single(db, caller, "second", key),
    )
    assert sorted((first["outcome"], second["outcome"])) == [
        "dropped",
        "enqueued",
    ]
    item = next(
        result for result in (first, second) if result["outcome"] == "enqueued"
    )
    identifier = item["execution_id"]
    db.conn.execute(
        "UPDATE swe_cron_execution_runs SET status='dispatch_failed',dispatch_attempt=3 WHERE execution_id=?",
        (identifier,),
    )
    cancelled = await queue.cancel(db, caller, item["batch_id"])
    assert cancelled["status"] == "cancelled"
    accepted = await ExecutionWriter(db).accept(
        identifier,
        key,
        dispatch_token="stale",
    )
    assert accepted["status"] == "cancelled"
    assert await ExecutionWriter(db).start(identifier, key, "owner") is None


@pytest.mark.asyncio
async def test_model_claim_respects_temp_control_and_bypasses_normal_ratio(
    target,
    monkeypatch,
):
    from scheduler.app.services.cron.managed import temp_queue as queue
    from scheduler.app.services.cron.managed.operations import utc_now
    from scheduler.app.services.cron.managed.work_query import ManagedWorkQuery
    from tests.unit.scheduler.test_managed_cron_capacity_dispatch import (
        dispatcher,
    )

    db, caller, key = target
    db.conn.execute(
        "UPDATE swe_cron_jobs_v2 SET run_start_date='2099-01-01',run_end_date='2099-02-01'",
    )
    db.conn.execute(
        "UPDATE swe_cron_job_states SET batch_worker_ratio=1,batch_follow_level=4",
    )
    item = await queue.accept_single(db, caller, "model", key)
    row = dict(
        db.conn.execute("SELECT * FROM swe_cron_execution_runs").fetchone(),
    )
    assert item["outcome"] == "enqueued"
    service = dispatcher(db, [utc_now()], monkeypatch)
    await queue.set_paused(db, caller.source_id, True)
    assert await ManagedWorkQuery(db, 8).rows(running=False) == []
    assert await service._claim(row, True) is None
    await queue.set_paused(db, caller.source_id, False)
    db.conn.execute(
        "UPDATE swe_cron_job_states SET queue_invalidation_version=99",
    )
    claim = await service._claim(row, True)
    assert claim["status"] == "dispatching"
    await queue.clear(db, caller.source_id, caller.actor_id)
    assert await queue.sweep_cleared(db, 8) == 0
    assert (
        db.conn.execute(
            "SELECT status FROM swe_cron_execution_runs",
        ).fetchone()[0]
        == "dispatching"
    )


@pytest.mark.asyncio
async def test_monitor_separates_temp_list_and_shows_frozen_level(target):
    from monitor.app.services.cron.managed_board import ManagedBoardQuery
    from scheduler.app.services.cron.managed import temp_queue as queue

    db, caller, key = target
    db.conn.execute("UPDATE swe_cron_job_states SET batch_follow_level=4")
    item = await queue.accept_single(db, caller, "projection", key)
    db.conn.execute("UPDATE swe_cron_job_states SET batch_follow_level=5")

    class BoardDatabase:
        async def fetch_all(self, query, params=None):
            return await db.fetch_all(
                query.replace(
                    "CAST(c.members_json AS JSON)",
                    "c.members_json",
                ),
                params,
            )

    board = ManagedBoardQuery(BoardDatabase())
    normal = await board.batches(caller.source_id)
    temp = await board.batches(
        caller.source_id,
        temporary=True,
        follow_min=4,
        follow_max=4,
    )
    assert normal["total"] == 0 and normal["stats"]["total_batches"] == 1
    assert temp["total"] == 1
    row = temp["items"][0]
    assert row["batch_id"] == item["batch_id"]
    assert row["origin"] == "temp_queue" and row["cancelable"]
    assert row["batch_follow_level"] == 4 and row["batch_worker_ratio"] is None


@pytest.mark.asyncio
async def test_shared_sort_keeps_temp_out_of_normal_parent_quota():
    from contextlib import closing
    from scheduler.app.services.cron.managed.work_query import ManagedWorkQuery
    from tests.unit.scheduler.test_managed_batch_follow_level import (
        FollowLevelDatabase,
        seed_batch,
    )

    db = FollowLevelDatabase()
    with closing(db.conn):
        _, regular = seed_batch(db, "cron-low", 2, batch_order=1)
        parent, temporary = seed_batch(db, "temp-high", 4, batch_order=2)
        _, urgent = seed_batch(
            db,
            "cron-urgent",
            0,
            lane="urgent",
            batch_order=3,
        )
        db.conn.execute(
            "UPDATE swe_cron_managed_trigger_receipts SET origin='temp_queue' WHERE batch_id='temp-high'",
        )
        db.conn.execute(
            "UPDATE swe_cron_execution_runs SET temp_queue_generation=0 WHERE execution_id=?",
            temporary,
        )
        db.conn.execute(
            "INSERT INTO swe_cron_temp_queue_control (source_id) VALUES ('bank')",
        )
        work = ManagedWorkQuery(db, 8)
        rows = await work.rows(
            running=False,
            full_parents={("alice", "bank", "default", parent)},
        )
        assert [row["execution_id"] for row in rows] == [
            *urgent,
            *temporary,
            *regular,
        ]
        db.conn.execute(
            "UPDATE swe_cron_execution_runs SET spec_json=JSON_SET(spec_json,'$.task_type','text') WHERE execution_id=?",
            temporary,
        )
        assert await work.rows(running=False, direct=True) == [
            {"execution_id": temporary[0]},
        ]
        db.conn.execute(
            "UPDATE swe_cron_temp_queue_control SET paused=1 WHERE source_id='bank'",
        )
        assert await work.rows(running=False, direct=True) == []
