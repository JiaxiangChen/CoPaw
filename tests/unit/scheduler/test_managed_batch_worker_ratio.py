# -*- coding: utf-8 -*-
from datetime import timedelta
from types import SimpleNamespace

import pytest

from tests.unit.scheduler.test_managed_batch_follow_level import (
    database,  # noqa: F401
    manager,
    seed_batch,
)


def test_worker_ratio_request_accepts_only_in_range_json_integers():
    from pydantic import ValidationError
    from scheduler.app.services.cron.managed.contracts import (
        BatchWorkerRatioRequest,
    )

    for ratio in (1, 37, 100):
        assert BatchWorkerRatioRequest(ratio=ratio).ratio == ratio
    for ratio in (0, 101, "37", 37.0, True):
        with pytest.raises(ValidationError):
            BatchWorkerRatioRequest.model_validate({"ratio": ratio})


@pytest.mark.asyncio
async def test_worker_ratio_is_shared_and_kept_in_ordinary_mode(database):
    from monitor.app.services.cron.managed_board import ManagedBoardQuery
    from scheduler.app.services.cron.managed.batch_worker_ratio import (
        set_worker_ratio,
    )
    from scheduler.app.services.cron.managed.contracts import (
        ManagedCronNotFound,
    )

    parent, _ = seed_batch(database, "ratio", 0)
    caller = manager()
    database.conn.execute(
        "UPDATE swe_cron_job_states SET dispatch_state='batch_enabled' WHERE job_id=?",
        (parent,),
    )
    assert await set_worker_ratio(database, caller, 37, batch_id="ratio") == 37
    await set_worker_ratio(database, manager("second"), 37, job_id=parent)
    state = database.conn.execute(
        "SELECT batch_worker_ratio, batch_worker_ratio_updated_by "
        "FROM swe_cron_job_states WHERE job_id=?",
        (parent,),
    ).fetchone()
    assert tuple(state) == (37, caller.actor_id)

    database.conn.execute(
        "UPDATE swe_cron_job_states SET dispatch_state='ordinary' WHERE job_id=?",
        (parent,),
    )
    with pytest.raises(ManagedCronNotFound):
        await set_worker_ratio(database, caller, 50, batch_id="ratio")
    board = await ManagedBoardQuery(database).batches("bank")
    assert board["items"][0]["batch_worker_ratio"] == 37
    assert board["items"][0]["batch_worker_ratio_editable"] is False


@pytest.mark.asyncio
async def test_saturated_parent_is_skipped_before_page_limit(database):
    from scheduler.app.services.cron.managed.work_query import ManagedWorkQuery

    parent, _ = seed_batch(database, "a", 5, members=4)
    _, eligible = seed_batch(database, "b", 0)
    scope = {
        "source_id": "bank",
        "provider_id": "provider",
        "model_id": "model",
    }
    database.conn.execute(
        "UPDATE swe_cron_execution_runs SET provider_id='provider',model_id='model'",
    )
    rows = await ManagedWorkQuery(database, 1).rows(
        running=False,
        scope=scope,
        full_parents={("alice", "bank", "default", parent)},
    )
    assert [row["execution_id"] for row in rows] == eligible


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("parents", "members", "pages", "configured"),
    [(8, 24, 1, True), (8, 24, 2, False), (2, 201, 3, True)],
)
async def test_recovery_uses_page_before_refilling(
    database,
    monkeypatch,
    parents,
    members,
    pages,
    configured,
):
    from scheduler.app.services.cron.managed.capacity import (
        BatchWorkerQuotaReached,
    )
    from scheduler.app.services.cron.managed import recovery
    from scheduler.app.services.cron.managed.work_query import ManagedWorkQuery

    owners, first_members = {}, []
    for index in range(parents):
        parent, identifiers = seed_batch(
            database,
            f"batch-{index}",
            5,
            members=members,
            batch_order=index,
        )
        key = ("alice", "bank", "default", parent)
        owners.update((identifier, key) for identifier in identifiers)
        first_members.append(identifiers[0])
    scope = {
        "source_id": "bank",
        "provider_id": "provider",
        "model_id": "model",
    }
    database.conn.execute(
        "UPDATE swe_cron_execution_runs SET provider_id='provider',model_id='model'",
    )
    claimed, full = [], set()
    calls = 0
    work = ManagedWorkQuery(database, parents)

    async def rows(*, running, **kwargs):
        nonlocal calls
        calls += 1
        return await work.rows(running=running, **kwargs)

    async def dispatch(identifier, **options):
        assert options["report_capacity"]
        parent = owners[identifier]
        if parent in full:
            raise BatchWorkerQuotaReached(parent)
        full.add(parent)
        claimed.append(identifier)

    async def prepare(_scope):
        return object()

    async def quota_slots(_db, _permit):
        return dict.fromkeys(owners.values(), 1) if configured else {}

    worker = SimpleNamespace(
        db=database,
        limit=parents,
        dispatch_budget_seconds=5,
        work=SimpleNamespace(rows=rows),
        dispatcher=SimpleNamespace(
            dispatch_registered=dispatch,
            capacity=SimpleNamespace(
                prepare=prepare,
                quota_slots=quota_slots,
            ),
        ),
    )
    monkeypatch.setattr(recovery, "monotonic", lambda: 0)
    checked = await recovery.ManagedRecoveryWorker._dispatch_scope(
        worker,
        scope,
    )
    assert checked == parents
    assert claimed == first_members
    assert calls == pages


@pytest.mark.asyncio
async def test_legacy_only_reserves_remaining_parent_quota(
    database,
    monkeypatch,
):
    from scheduler.app.services.cron import capacity_claim
    from scheduler.app.services.cron.managed.operations import utc_now
    from tests.unit.scheduler.test_managed_cron_capacity import (
        Cursor,
        configure_pool,
    )

    now = utc_now() + timedelta(hours=8)
    configure_pool(database, now)
    monkeypatch.setattr(capacity_claim, "MANAGED_CAPACITY_ACCOUNTING", True)
    monkeypatch.setattr(capacity_claim, "MANAGED_PRIORITY_ENABLED", True)
    parent, _ = seed_batch(
        database,
        "historical-a",
        5,
        members=2,
        status="running",
    )
    seed_batch(database, "new-a", 5, members=4)
    other, _ = seed_batch(database, "new-b", 0, members=4)
    database.conn.execute(
        "UPDATE swe_cron_managed_trigger_receipts SET job_id=? WHERE batch_id='new-a'",
        (parent,),
    )
    database.conn.execute(
        "UPDATE swe_cron_job_states SET batch_worker_ratio=20 WHERE job_id=?",
        (parent,),
    )
    database.conn.execute(
        "UPDATE swe_cron_job_states SET batch_worker_ratio=10 WHERE job_id=?",
        (other,),
    )
    database.conn.execute(
        "UPDATE swe_cron_execution_runs SET provider_id='tenant-provider',model_id='tenant-model'",
    )
    database.conn.execute(
        "UPDATE swe_cron_execution_runs SET kind='ordinary' WHERE execution_id='historical-a-e0'",
    )
    database.conn.execute(
        "UPDATE swe_cron_execution_runs SET status='success' WHERE execution_id='historical-a-e1'",
    )
    database.conn.execute(
        "UPDATE swe_cron_dispatch_worker_capacity SET effective_workers=10",
    )
    policy = {
        "strategy_id": "default",
        "effective_workers": 10,
        "min_workers": 1,
        "max_workers": 10,
    }
    assert (
        await capacity_claim.legacy_available_capacity(
            Cursor(database),
            ("bank", "tenant-provider", "tenant-model"),
            "worker",
            now,
            policy,
        )
        == 7
    )
