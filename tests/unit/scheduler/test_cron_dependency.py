# -*- coding: utf-8 -*-
"""Scheduler 依赖配置校验与等待批次重查的单元测试。"""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from scheduler.app.services.cron.managed.definition import normalize_spec
from scheduler.app.services.cron.managed.dependency_worker import (
    DependencyWorker,
)
from scheduler.app.services.cron.managed.identity import CallerIdentity
from scheduler.app.services.cron.managed.recovery import ManagedRecoveryWorker
from scheduler.app.services.cron.managed.storage import insert
from tests.unit.scheduler.test_managed_cron_callbacks import (
    body,
    callback_setup,
    create_source,
)


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _caller():
    return CallerIdentity("t1", "s1", "default", "u1")


def _raw(**overrides):
    payload = {
        "name": "依赖任务",
        "schedule": {"cron": "0 9 * * *", "timezone": "Asia/Shanghai"},
        "task_type": "agent",
        "request": {"input": "hi"},
        "dispatch": {
            "type": "channel",
            "target": {"user_id": "u1", "session_id": "s"},
        },
    }
    payload.update(overrides)
    return payload


def test_dependencies_default_wait_parameters():
    spec = normalize_spec(
        _raw(dependencies=[{"dependency_id": "dep_1"}]),
        _caller(),
        "job-1",
        dispatch_state="batch_enabled",
    )
    assert spec["dependencies"] == [
        {"dependency_id": "dep_1", "version": 1},
    ]
    assert spec["dependency_poll_interval_seconds"] == 300
    assert spec["dependency_max_wait_seconds"] == 28800


def test_dependencies_cleared_removes_wait_parameters():
    spec = normalize_spec(
        _raw(
            dependencies=[],
            dependency_poll_interval_seconds=600,
        ),
        _caller(),
        "job-1",
    )
    assert spec["dependencies"] == []
    assert "dependency_poll_interval_seconds" not in spec


def test_dependencies_reject_duplicate_ids():
    with pytest.raises(ValueError):
        normalize_spec(
            _raw(
                dependencies=[
                    {"dependency_id": "dep_1"},
                    {"dependency_id": "dep_1"},
                ],
            ),
            _caller(),
            "job-1",
        )


def test_dependencies_reject_invalid_wait():
    with pytest.raises(ValueError):
        normalize_spec(
            _raw(
                dependencies=[{"dependency_id": "dep_1"}],
                dependency_poll_interval_seconds=900,
                dependency_max_wait_seconds=600,
            ),
            _caller(),
            "job-1",
        )


class _FakeDB:
    def __init__(self, rows, job=None):
        self.rows = rows
        self.job = job or {
            "agent_id": "default",
            "enabled": 1,
            "deleted_at": None,
            "definition_version": 1,
            "pause_reason": None,
            "queue_invalidation_version": 0,
        }
        self.calls = []

    async def fetch_all(self, sql, params=None):
        self.calls.append(("fetch_all", sql, params))
        return list(self.rows)

    async def fetch_one(self, sql, params=None):
        self.calls.append(("fetch_one", sql, params))
        return dict(self.job)

    async def execute(self, sql, params=None):
        self.calls.append(("execute", sql, params))
        return 1

    @asynccontextmanager
    async def transaction(self):
        yield


def _waiting_row(**overrides):
    now = _utcnow()
    row = {
        "batch_id": "batch-1",
        "tenant_id": "t1",
        "source_id": "s1",
        "parent_job_id": "job-1",
        "status": "waiting",
        "snapshot_json": json.dumps(
            {
                "poll_seconds": 300,
                "business_date": "2026-10-16",
                "agent_id": "default",
                "actor_id": "u1",
                "parent_definition_version": 1,
                "parent_invalidation_version": 0,
                "dependencies": [{"dependency_id": "dep_1", "version": 2}],
            },
        ),
        "ready_at": None,
        "next_check_at": now - timedelta(minutes=1),
        "deadline_at": now + timedelta(hours=1),
        "last_reason": None,
        "version": 1,
        "created_at": now,
        "updated_at": now,
    }
    row.update(overrides)
    return row


async def test_worker_exhausts_after_deadline():
    row = _waiting_row(deadline_at=_utcnow() - timedelta(minutes=1))
    db = _FakeDB([row])
    worker = DependencyWorker(db)
    assert await worker.expire_due() == 1
    sqls = [call[1] for call in db.calls if call[0] == "execute"]
    assert any("status='skipped'" in sql for sql in sqls)
    assert any("UPDATE swe_cron_batch_dependencies" in sql for sql in sqls)
    assert any(
        "UPDATE swe_cron_execution_runs" in sql and "status='skipped'" in sql
        for sql in sqls
    )


async def test_slow_probe_does_not_delay_batch_expiry(
    callback_setup,
    monkeypatch,
):
    from scheduler.app.services.cron.managed import dependency_worker

    db, caller, management = callback_setup
    parent = await create_source(callback_setup, "batch_enabled")
    now = _utcnow()
    deadline = now + timedelta(minutes=1)
    for batch_id, next_check in (("slow", now), ("other", deadline)):
        await insert(
            db,
            "swe_cron_batch_dependencies",
            _waiting_row(
                batch_id=batch_id,
                tenant_id=caller.tenant_id,
                source_id=caller.source_id,
                parent_job_id=parent["job_id"],
                next_check_at=next_check,
                deadline_at=deadline,
            ),
        )

    entered, release, stop = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def slow_probe(*_args, batch_id, **_kwargs):
        assert batch_id == "slow"
        entered.set()
        await release.wait()
        return [{"dependency_id": "dep_1", "ready": True}]

    monkeypatch.setattr(
        dependency_worker,
        "probe_frozen_dependencies",
        slow_probe,
    )
    runtime = ManagedRecoveryWorker(
        db,
        management.resources,
        management.platform,
        AsyncMock(),
    )
    runtime.dependencies.clock = lambda: now

    async def batch_states():
        return await db.fetch_all(
            "SELECT batch_id,status,last_reason,version "
            "FROM swe_cron_batch_dependencies ORDER BY batch_id",
        )

    async def wait_for_expiry():
        while True:
            states = await batch_states()
            if all(row["status"] != "waiting" for row in states):
                return states
            await asyncio.sleep(0.01)

    task = asyncio.create_task(
        runtime.run_loop(stop_event=stop, interval_seconds=0.01),
    )
    try:
        await asyncio.wait_for(entered.wait(), 2)
        now = deadline
        expired = await asyncio.wait_for(wait_for_expiry(), 2)
        assert [row["status"] for row in expired] == ["exhausted", "exhausted"]
        assert {row["last_reason"] for row in expired} == {
            "cron_dependency_wait_timeout",
        }
    finally:
        stop.set()
        release.set()
        await asyncio.wait_for(task, 2)

    assert await batch_states() == expired


async def test_worker_cancels_disabled_job():
    row = _waiting_row()
    db = _FakeDB([row], job={"agent_id": "default", "enabled": 0})
    worker = DependencyWorker(db)
    assert await worker.tick() == 1
    reasons = [
        value
        for call in db.calls
        if call[0] == "execute" and call[2]
        for value in call[2]
    ]
    assert "job_disabled" in reasons


async def test_worker_cas_skips_when_not_due():
    row = _waiting_row()
    db = _FakeDB([row])
    db.execute = _zero_execute  # type: ignore[assignment]
    worker = DependencyWorker(db)
    assert await worker.tick() == 0


async def _zero_execute(sql, params=None):
    return 0


async def test_dependency_probe_calls_the_swe_gateway_without_a_service_token(
    monkeypatch,
):
    import httpx

    from scheduler.app.services.cron.managed import dependency_gate

    monkeypatch.setenv(
        "SCHEDULER_SWE_API_BASE_URL",
        "https://gateway.example/api",
    )
    monkeypatch.setenv(
        "SCHEDULER_SWE_INTERNAL_API_BASE_URL",
        "https://internal.example",
    )
    monkeypatch.setenv("SCHEDULER_SWE_SOURCE_ROUTES", "[]")
    monkeypatch.setenv("SWE_INTERNAL_TOKEN", "unused")
    requests = []

    def check_request(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={"results": [{"dependency_id": "dep_1", "ready": True}]},
        )

    client = httpx.AsyncClient
    monkeypatch.setattr(
        dependency_gate.httpx,
        "AsyncClient",
        lambda **options: client(
            transport=httpx.MockTransport(check_request),
            **options,
        ),
    )
    results = await dependency_gate.probe_frozen_dependencies(
        [
            {
                "dependency_id": "dep_1",
                "version": 2,
                "definition": {"timeout_ms": 100},
            },
        ],
        caller=_caller(),
        job_id="job-1",
        business_date="2026-10-16",
    )
    assert results == [{"dependency_id": "dep_1", "ready": True}]
    (request,) = requests
    assert (
        str(request.url)
        == "https://gateway.example/api/internal/cron/dependencies/check"
    )
    assert request.headers["X-Tenant-Id"] == "t1"
    assert request.headers["X-Source-Id"] == "s1"
    assert "X-Internal-Token" not in request.headers


async def test_waiting_batch_stays_blocked_until_frozen_probe_succeeds(
    callback_setup,
    monkeypatch,
):
    from scheduler.app.services.cron.managed import (
        dependency_gate,
        dependency_worker,
    )
    from scheduler.app.services.cron.managed.dispatcher import (
        ExecutionDispatcher,
    )
    from scheduler.app.services.cron.managed.scheduling import (
        ManagedSchedulingService,
    )
    from scheduler.app.services.cron.managed.work_query import ManagedWorkQuery

    db, caller, _ = callback_setup
    parent = await create_source(callback_setup, "batch_enabled")
    db.conn.execute(
        "UPDATE swe_cron_jobs_v2 SET spec_json=JSON_SET(spec_json,'$.dependencies',JSON(?))",
        ('[{"dependency_id":"dep_1"}]',),
    )
    db.conn.execute(
        "INSERT INTO swe_cron_dependencies "
        "(dependency_id,tenant_id,source_id,name,url,enabled,version) VALUES (?,?,?,?,?,?,?)",
        (
            "dep_1",
            caller.tenant_id,
            caller.source_id,
            "input",
            "https://status.example",
            1,
            2,
        ),
    )
    probe = AsyncMock(
        return_value=[{"dependency_id": "dep_1", "ready": False}],
    )
    monkeypatch.setattr(dependency_gate, "probe_frozen_dependencies", probe)
    when = datetime(2026, 10, 16, 1, tzinfo=timezone.utc)
    result = await ManagedSchedulingService(db, clock=lambda: when).accept(
        caller,
        body(db, parent, kind="batch"),
        "batch",
    )
    batch_id = result["batch_id"]
    assert result["accepted"]

    db.conn.execute("UPDATE swe_cron_dependencies SET version=3,enabled=0")
    later = when.replace(tzinfo=None) + timedelta(days=1)
    db.conn.execute(
        "UPDATE swe_cron_batch_dependencies SET deadline_at=? WHERE batch_id=?",
        (later + timedelta(hours=1), batch_id),
    )
    work = ManagedWorkQuery(db, 10)
    assert await work.rows(running=False, direct=True) == []
    client = AsyncMock()
    execution = await db.fetch_one("SELECT * FROM swe_cron_execution_runs")
    dispatcher = ExecutionDispatcher(db, client, clock=lambda: later)
    await dispatcher.dispatch_registered(execution["execution_id"])
    client.execute.assert_not_awaited()

    recheck = AsyncMock(
        side_effect=[
            [{"dependency_id": "dep_1", "ready": False}],
            [{"dependency_id": "dep_1", "ready": True}],
        ],
    )
    monkeypatch.setattr(
        dependency_worker,
        "probe_frozen_dependencies",
        recheck,
    )
    worker = DependencyWorker(db, clock=lambda: later)
    assert await worker.tick() == 1
    assert recheck.call_args.args[0][0]["version"] == 2
    assert recheck.call_args.kwargs["business_date"] == "2026-10-16"
    assert await work.rows(running=False, direct=True) == []

    later += timedelta(minutes=5)
    assert await worker.tick() == 1
    row = await db.fetch_one(
        "SELECT status FROM swe_cron_batch_dependencies WHERE batch_id=%s",
        (batch_id,),
    )
    assert row["status"] == "ready"
    assert await work.rows(running=False, direct=True)


@pytest.mark.parametrize(
    "mode,resume",
    [
        ("ordinary", False),
        ("batch_enabled", False),
        ("batch_enabled", True),
    ],
)
async def test_save_retains_dependencies_after_swe_preparation(
    callback_setup,
    monkeypatch,
    mode,
    resume,
):
    from scheduler.app.services.cron.managed.views import job_view
    from swe.app.crons.managed_resources import ResourcePreparer
    from tests.unit.app.test_managed_cron_resources import Chats

    db, caller, service = callback_setup
    created = await create_source(callback_setup, mode)
    job_id = created["job_id"]
    query = "SELECT * FROM swe_cron_jobs_v2 WHERE job_id=%s"
    job = await db.fetch_one(query, (job_id,))
    db.conn.execute(
        "INSERT INTO swe_cron_dependencies "
        "(dependency_id,tenant_id,source_id,enabled) VALUES (?,?,?,?)",
        ("dep_1", caller.tenant_id, caller.source_id, 1),
    )
    dependency_config = {
        "dependencies": [{"dependency_id": "dep_1", "version": 1}],
    }
    if mode == "batch_enabled":
        dependency_config.update(
            dependency_poll_interval_seconds=600,
            dependency_max_wait_seconds=1800,
        )
    payload = {
        "request_id": "save-dependencies",
        "expected_definition_version": job["definition_version"],
        "spec": {**json.loads(job["spec_json"]), **dependency_config},
    }
    preparer = ResourcePreparer(Chats(), agent_id=caller.agent_id)

    async def prepare(operation, _caller):
        return await preparer.prepare(
            json.loads(operation["payload_json"])["spec"],
            {},
        )

    prepare_resource = AsyncMock(side_effect=prepare)
    monkeypatch.setattr(service.resources, "prepare", prepare_resource)
    if resume:
        operation, _ = await service.store.begin(
            caller,
            "update",
            payload,
            job_id,
        )
        operation_id = operation["operation_id"]
        operation = await service.store.claim(caller, job_id, operation_id)
        prepared = await prepare(operation, caller)
        await service.store.checkpoint(
            operation,
            "platform",
            {"prepared": prepared},
            status="failed",
        )
        result = await service.retry(caller, job_id, operation_id)
        prepare_resource.assert_not_awaited()
    else:
        result = await service.update(caller, job_id, payload)
        prepare_resource.assert_awaited_once()

    assert result["status"] == "completed"
    saved = await db.fetch_one(query, (job_id,))
    detail = job_view(saved, caller.actor_id, next_times=[])["spec"]
    saved_dependency_config = {
        key: detail.get(key) for key in dependency_config
    }
    assert saved_dependency_config == dependency_config


@pytest.mark.parametrize("tenant,enabled", [("ALICE", 1), ("alice", 0)])
async def test_save_rejects_dependency_outside_scope_or_disabled(
    callback_setup,
    tenant,
    enabled,
):
    db, caller, service = callback_setup
    db.conn.execute(
        "INSERT INTO swe_cron_dependencies "
        "(dependency_id,tenant_id,source_id,enabled) VALUES (?,?,?,?)",
        ("dep_1", tenant, caller.source_id, enabled),
    )
    with pytest.raises(
        ValueError,
        match="cron_dependency_reference_unavailable",
    ):
        await service.create(
            caller,
            {
                "request_id": "bad-dependency",
                "spec": _raw(dependencies=[{"dependency_id": "dep_1"}]),
            },
        )
    assert await db.fetch_one("SELECT * FROM swe_cron_jobs_v2") is None
