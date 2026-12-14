# -*- coding: utf-8 -*-
"""模型池优先派发较早批次，但不等待其已运行任务完成。"""

from datetime import datetime, timedelta, timezone

import pytest

from scheduler.app.services.cron.managed.work_query import ManagedWorkQuery
from tests.unit.scheduler.test_managed_cron_callbacks import (
    callback_setup,
    body,
)
from tests.unit.scheduler.test_managed_cron_distribution import payload
from tests.unit.scheduler.test_managed_cron_executions import (
    stub_execution_models,
)

SCOPE = {
    "source_id": "bank",
    "provider_id": "tenant-provider",
    "model_id": "tenant-model",
}


@pytest.fixture(autouse=True)
def agent_models(monkeypatch):
    stub_execution_models(monkeypatch)


async def batch(setup, name, second):
    from scheduler.app.services.cron.managed.distribution import BroadcastStore
    from scheduler.app.services.cron.managed.distribution_worker import (
        BroadcastProcessor,
    )
    from scheduler.app.services.cron.managed.scheduling import (
        ManagedSchedulingService,
    )

    db, caller, management = setup
    created = await management.create(
        caller,
        {
            "request_id": name,
            "dispatch_state": "batch_enabled",
            "spec": {
                "name": name,
                "task_type": "agent",
                "request": {"input": "body"},
                "schedule": {"cron": "0 9 * * *", "timezone": "Asia/Shanghai"},
            },
        },
    )
    task = await BroadcastStore(db).submit(
        caller,
        created["job_id"],
        payload(),
    )
    await BroadcastProcessor(
        db,
        management.resources,
        management.platform,
    ).process(task["task_id"])
    accepted = await ManagedSchedulingService(
        db,
        clock=lambda: datetime(
            2026,
            10,
            16,
            1,
            0,
            second,
            tzinfo=timezone.utc,
        ),
    ).accept(caller, body(db, created, kind="batch", trigger=name), "batch")
    return [
        row[0]
        for row in db.conn.execute(
            "SELECT current_execution_id FROM swe_cron_managed_batch_members WHERE batch_id=? ORDER BY dispatch_order",
            (accepted["batch_id"],),
        )
    ]


@pytest.mark.asyncio
async def test_earlier_batch_members_precede_later_batch_first_member(
    callback_setup,
    monkeypatch,
):
    db = callback_setup[0]
    first = await batch(callback_setup, "A", 0)
    second = await batch(callback_setup, "B", 1)
    assert len(first) > 1
    assert (
        db.conn.execute(
            "SELECT dispatch_sort_complete FROM swe_cron_execution_runs WHERE execution_id=?",
            (first[0],),
        ).fetchone()[0]
        == 1
    )
    original_fetch = db.fetch_all
    queries = []

    async def tracked(sql, params=None):
        queries.append(sql)
        return await original_fetch(sql, params)

    monkeypatch.setattr(db, "fetch_all", tracked)
    work = ManagedWorkQuery(db, 2)
    rows = await work.rows(running=False, scope=SCOPE)
    assert [row["execution_id"] for row in rows] == first[:2]
    assert (
        "JOIN_PREFIX(r) INDEX(r idx_managed_execution_waiting_sort)"
        in queries[0]
    )
    assert "r.dispatch_sort_complete=1" in queries[0]
    assert "r.dispatch_waiting=1" in queries[0]
    assert "r.dispatch_sort_complete=0" not in queries[0]
    assert "fallback_page" not in queries[0]
    rows = await work.rows(running=False, scope=SCOPE, attempted=first[:2])
    assert [row["execution_id"] for row in rows] == (first + second)[2:4]


@pytest.mark.asyncio
async def test_pool_scan_ignores_runs_missing_sort_keys(callback_setup):
    db = callback_setup[0]
    executions = await batch(callback_setup, "missing-sort", 0)
    work = ManagedWorkQuery(db, 2)
    assert await work.scopes() == [SCOPE]
    assert [row["execution_id"] for row in await work.rows(running=False)][
        :1
    ] == executions[:1]

    db.conn.execute(
        "UPDATE swe_cron_execution_runs SET dispatch_meta_json="
        "JSON_REMOVE(dispatch_meta_json,'$.batch_queue_order')",
    )
    assert await work.scopes() == []
    assert await work.rows(running=False, scope=SCOPE) == []


@pytest.mark.asyncio
async def test_running_earlier_batch_does_not_block_later_candidates(
    callback_setup,
):
    db = callback_setup[0]
    first = await batch(callback_setup, "A", 0)
    second = await batch(callback_setup, "B", 1)
    for identifier in first:
        db.conn.execute(
            "UPDATE swe_cron_execution_runs SET status='running' WHERE execution_id=?",
            (identifier,),
        )
    rows = await ManagedWorkQuery(db, 200).rows(running=False, scope=SCOPE)
    assert [row["execution_id"] for row in rows] == second


@pytest.mark.asyncio
async def test_retry_not_yet_due_does_not_reserve_candidate_page(
    callback_setup,
):
    db = callback_setup[0]
    first = await batch(callback_setup, "A", 0)
    second = await batch(callback_setup, "B", 1)
    due = (
        (datetime.now(timezone.utc) + timedelta(minutes=5))
        .replace(tzinfo=None)
        .isoformat(" ")
    )
    for identifier in first:
        db.conn.execute(
            "UPDATE swe_cron_execution_runs SET not_before_at=? WHERE execution_id=?",
            (due, identifier),
        )
    rows = await ManagedWorkQuery(db, 200).rows(running=False, scope=SCOPE)
    assert [row["execution_id"] for row in rows] == second


@pytest.mark.asyncio
async def test_urgent_candidate_precedes_normal_batch_order(callback_setup):
    db = callback_setup[0]
    first = await batch(callback_setup, "A", 0)
    second = await batch(callback_setup, "B", 1)
    db.conn.execute(
        "UPDATE swe_cron_execution_runs SET dispatch_lane='urgent' WHERE execution_id=?",
        (second[-1],),
    )
    rows = await ManagedWorkQuery(db, 200).rows(running=False, scope=SCOPE)
    assert rows[0]["execution_id"] == second[-1]
