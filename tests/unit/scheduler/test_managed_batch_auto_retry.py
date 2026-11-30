# -*- coding: utf-8 -*-
"""新版批次按旧规则重试，原历史、批成员和执行身份保持可追溯。"""

import asyncio
import json
import logging
from datetime import datetime, timedelta

import pytest

from tests.unit.scheduler.test_managed_batch_retry import (
    failed_batch,
    retry_body,
)
from tests.unit.scheduler.test_managed_cron_callbacks import callback_setup


async def failed_setup(setup, detail="model service unavailable"):
    from scheduler.app.services.cron.managed.auto_retry import AutoBatchRetry

    caller, batch = await failed_batch(setup)
    db = setup[0]
    run = await db.fetch_one("SELECT * FROM swe_cron_execution_runs")
    await db.execute(
        "UPDATE swe_cron_execution_runs SET result_json=%s",
        (json.dumps({"error_detail": detail}),),
    )
    await db.execute(
        "UPDATE swe_cron_executions SET error_message=%s",
        (detail,),
    )
    now = datetime.fromisoformat(run["finished_at"])
    worker = AutoBatchRetry(db, clock=lambda: now)
    return db, caller, batch, run, now, worker


async def complete_run(db, run, status="error"):
    from swe.app.crons.managed_results import ExecutionOutcome, ExecutionWriter

    writer = ExecutionWriter(db)
    key = tuple(
        run[name] for name in ("tenant_id", "source_id", "agent_id", "job_id")
    )
    due = datetime.fromisoformat(run["not_before_at"])
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("swe.app.crons.managed_results.utc_now", lambda: due)
        await writer.accept(run["execution_id"], key)
        assert await writer.start(run["execution_id"], key, "retry-owner")
        await writer.complete(
            run["execution_id"],
            key,
            "retry-owner",
            ExecutionOutcome(status),
        )


@pytest.mark.asyncio
async def test_auto_retry_waits_five_minutes_and_replaces_history_on_completion(
    callback_setup,
):
    from scheduler.app.services.cron.managed.batch_follow import (
        set_batch_follow_level,
    )
    from scheduler.app.services.cron.managed.dispatcher import (
        ExecutionDispatcher,
    )
    from tests.unit.scheduler.test_managed_cron_dispatcher import SweClient

    db, caller, batch, original, now, worker = await failed_setup(
        callback_setup,
    )
    upstream_b3 = "8267fd70bacf497704fec30eaa353979"
    await db.execute(
        "UPDATE swe_cron_execution_runs SET dispatch_meta_json=JSON_SET(dispatch_meta_json,'$.b3_trace_id',%s)",
        (upstream_b3,),
    )
    await set_batch_follow_level(db, caller, batch, 4)
    assert await worker.tick() == 1
    assert await worker.tick() == 0
    retry = await db.fetch_one(
        "SELECT * FROM swe_cron_execution_runs WHERE execution_id<>%s",
        (original["execution_id"],),
    )
    assert datetime.fromisoformat(retry["not_before_at"]) == now + timedelta(
        minutes=5,
    )
    assert retry["actor_id"] == original["actor_id"]
    meta = json.loads(retry["dispatch_meta_json"])
    assert meta["b3_trace_id"] == upstream_b3
    assert meta["previous_execution_id"] == original["execution_id"]
    assert meta["business_attempt"] == 2
    assert meta["batch_follow_level"] == 4
    dispatcher = ExecutionDispatcher(db, SweClient(db), clock=lambda: now)
    assert (await dispatcher.dispatch_registered(retry["execution_id"]))[
        "status"
    ] == "queued"
    assert (await db.fetch_one("SELECT is_final FROM swe_cron_executions"))[
        "is_final"
    ] == 1
    now += timedelta(minutes=5)
    assert (await dispatcher.dispatch_registered(retry["execution_id"]))[
        "status"
    ] == "accepted"
    await complete_run(db, retry, "success")
    rows = await db.fetch_all(
        "SELECT status,is_final FROM swe_cron_executions ORDER BY id",
    )
    assert [(row["status"], row["is_final"]) for row in rows] == [
        ("error", 0),
        ("success", 1),
    ]
    assert await worker.tick() == 0


@pytest.mark.asyncio
async def test_auto_retry_stops_after_three_business_attempts(callback_setup):
    db, _, _, _, _, worker = await failed_setup(callback_setup)
    for _ in range(2):
        assert await worker.tick() == 1
        run = await db.fetch_one(
            "SELECT * FROM swe_cron_execution_runs ORDER BY queue_order DESC LIMIT 1",
        )
        await complete_run(db, run)
    assert await worker.tick() == 0
    assert (
        await db.fetch_one("SELECT COUNT(*) AS n FROM swe_cron_execution_runs")
    )["n"] == 3


@pytest.mark.asyncio
async def test_auto_retry_reloads_source_limit_without_restarting(
    callback_setup,
):
    from scheduler.app.services.cron.managed.auto_retry import AutoBatchRetry

    db, caller, _, _, now, _ = await failed_setup(callback_setup)
    overrides = {caller.source_id: 1, caller.source_id.upper(): 4}

    async def read_overrides():
        return dict(overrides)

    worker = AutoBatchRetry(
        db,
        clock=lambda: now,
        retry_overrides=read_overrides,
    )
    assert await worker.tick() == 0
    overrides[caller.source_id] = 2
    assert await worker.tick() == 1
    run = await db.fetch_one(
        "SELECT * FROM swe_cron_execution_runs ORDER BY queue_order DESC LIMIT 1",
    )
    await complete_run(db, run)
    assert await worker.tick() == 0
    del overrides[caller.source_id]
    assert await worker.tick() == 1


@pytest.mark.asyncio
async def test_incomplete_batch_relation_is_quiet_and_can_retry_after_repair(
    callback_setup,
    caplog,
):
    db, _, batch, _, _, worker = await failed_setup(callback_setup)
    receipt = await db.fetch_one(
        "SELECT members_json FROM swe_cron_managed_trigger_receipts WHERE batch_id=%s",
        (batch,),
    )
    await db.execute(
        "UPDATE swe_cron_managed_trigger_receipts SET members_json=%s WHERE batch_id=%s",
        ("{}", batch),
    )
    caplog.set_level(logging.WARNING)
    assert await worker.tick() == 0
    assert await worker.tick() == 0
    assert not any(
        item.name == "scheduler.app.services.cron.managed.auto_retry"
        and item.levelno >= logging.WARNING
        for item in caplog.records
    )
    assert (
        await db.fetch_one("SELECT COUNT(*) AS n FROM swe_cron_execution_runs")
    )["n"] == 1
    await db.execute(
        "UPDATE swe_cron_managed_trigger_receipts SET members_json=%s WHERE batch_id=%s",
        (receipt["members_json"], batch),
    )
    assert await worker.tick() == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "detail",
    [
        "cron auth user_info is expired; please refresh cron auth configuration",
        "ValueError: workflow sapId does not match target user",
        "WorkflowCallError: 技能任务结果不可用",
    ],
)
async def test_terminal_errors_do_not_auto_retry(callback_setup, detail):
    db, _, _, _, _, worker = await failed_setup(callback_setup, detail)
    assert await worker.tick() == 0
    assert (
        await db.fetch_one("SELECT COUNT(*) AS n FROM swe_cron_execution_runs")
    )["n"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "UPDATE swe_cron_jobs_v2 SET enabled=0",
        "UPDATE swe_cron_jobs_v2 SET deleted_at='2026-10-22 00:00:00'",
        "UPDATE swe_cron_jobs_v2 SET definition_version=definition_version+1",
        "UPDATE swe_cron_job_states SET pause_reason='unread_limit'",
        "UPDATE swe_cron_job_states SET queue_invalidation_version=999",
    ],
)
async def test_auto_retry_does_not_revive_invalid_jobs(callback_setup, change):
    db, _, _, _, _, worker = await failed_setup(callback_setup)
    await db.execute(change)
    assert await worker.tick() == 0


@pytest.mark.asyncio
async def test_workers_and_manual_retry_cannot_add_duplicate_attempts(
    callback_setup,
):
    from scheduler.app.services.cron.managed.auto_retry import AutoBatchRetry
    from scheduler.app.services.cron.managed.batch_retry import (
        BatchRetryService,
    )

    db, caller, batch, _, _, worker = await failed_setup(callback_setup)
    manual = BatchRetryService(db)
    command = retry_body(await manual.preview(caller, batch))
    await asyncio.gather(
        worker.tick(),
        AutoBatchRetry(db).tick(),
        manual.retry(caller, batch, command),
    )
    assert (
        await db.fetch_one("SELECT COUNT(*) AS n FROM swe_cron_execution_runs")
    )["n"] == 2
    assert (
        await db.fetch_one(
            "SELECT business_attempt FROM swe_cron_managed_batch_members",
        )
    )["business_attempt"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "async_status,error_type,elapsed,expected",
    [
        ("error", "Prompt", 1, 1),
        ("error", "Business", 1, 0),
        ("error", "prompt", 1, 0),
        ("error", "Prompt ", 1, 1),
        ("error", "Business,Prompt", 1, 1),
        ("error", '["Network", "Prompt"]', 1, 1),
        ("error", None, 1, 0),
        ("pending", "Prompt", 7199, 0),
        ("pending", None, 7201, 0),
        ("success", "Prompt", 7201, 0),
    ],
)
async def test_async_failure_and_old_timeout_rule(
    callback_setup,
    async_status,
    error_type,
    elapsed,
    expected,
):
    from scheduler.app.services.cron.managed.settlement import (
        ExecutionSettlement,
    )

    db, _, _, _, now, worker = await failed_setup(callback_setup)
    await db.execute(
        "UPDATE swe_cron_execution_runs SET status='success',error_code=NULL,result_json=NULL,started_at=%s",
        (now - timedelta(seconds=elapsed),),
    )
    await db.execute(
        "UPDATE swe_cron_executions SET status='success',async_status=%s,error_type=%s",
        (async_status, error_type),
    )
    await ExecutionSettlement(db, clock=lambda: now).tick()
    assert await worker.tick() == expected
    history = await db.fetch_one(
        "SELECT status,async_status FROM swe_cron_executions",
    )
    assert (history["status"], history["async_status"]) == (
        "success",
        async_status,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("configured", "timeout"),
    [(None, 7200), ("600", 600), ("9000", 9000)],
)
async def test_subtask_settlement_uses_configured_stale_timeout(
    callback_setup,
    monkeypatch,
    configured,
    timeout,
):
    from scheduler.app.services.cron.managed.auto_retry import AutoBatchRetry

    if configured is None:
        monkeypatch.delenv(
            "SCHEDULER_CRON_DISPATCHED_STALE_SECONDS",
            raising=False,
        )
    else:
        monkeypatch.setenv(
            "SCHEDULER_CRON_DISPATCHED_STALE_SECONDS",
            configured,
        )
    db, _, _, _, now, _ = await failed_setup(callback_setup)
    worker = AutoBatchRetry(db, clock=lambda: now)
    await db.execute(
        "UPDATE swe_cron_execution_runs SET status='success',settled_status=NULL,"
        "error_code=NULL,result_json=NULL,started_at=%s",
        (now - timedelta(seconds=timeout - 1),),
    )
    await db.execute(
        "UPDATE swe_cron_executions SET status='success',async_status='pending'",
    )
    assert await worker.tick() == 0
    before = await db.fetch_one(
        "SELECT settled_status FROM swe_cron_execution_runs",
    )
    assert before["settled_status"] is None

    now += timedelta(seconds=1)
    assert await worker.tick() == 0
    after = await db.fetch_one(
        "SELECT settled_status,settled_error_code FROM swe_cron_execution_runs",
    )
    assert after == {
        "settled_status": "error",
        "settled_error_code": "cron_async_subtasks_timeout",
    }


@pytest.mark.parametrize("pause_reason", ["auto_unread_threshold", "manual"])
@pytest.mark.asyncio
async def test_task_pause_records_one_retry_block_event(
    callback_setup,
    pause_reason,
):
    from scheduler.app.services.cron.managed.settlement import (
        ExecutionSettlement,
    )

    db, _, batch_id, original, now, worker = await failed_setup(callback_setup)
    await db.execute(
        "UPDATE swe_cron_execution_runs SET status='success',settled_status=NULL,"
        "error_code=NULL,result_json=NULL",
    )
    await db.execute(
        "UPDATE swe_cron_executions SET status='success',async_status='error',error_type='Prompt'",
    )
    await db.execute(
        "UPDATE swe_cron_job_states SET pause_reason=%s,"
        "queue_invalidation_version=%s",
        (pause_reason, original["enqueued_state_version"] + 1),
    )
    assert await ExecutionSettlement(db, clock=lambda: now).tick() == 1
    assert await worker.tick() == 0
    assert await worker.tick() == 0
    events = await db.fetch_all(
        "SELECT * FROM swe_cron_managed_dispatch_events "
        "WHERE event_type='auto_retry_blocked'",
    )
    assert len(events) == 1
    assert events[0]["batch_id"] == batch_id
    assert events[0]["execution_id"] == original["execution_id"]
    assert json.loads(events[0]["details_json"])["reason"] == pause_reason
    assert (
        len(await db.fetch_all("SELECT * FROM swe_cron_execution_runs")) == 1
    )


@pytest.mark.asyncio
async def test_error_metadata_and_history_both_prevent_terminal_retry(
    callback_setup,
):
    db, _, _, _, _, worker = await failed_setup(
        callback_setup,
        "技能任务结果不可用",
    )
    await db.execute("UPDATE swe_cron_execution_runs SET result_json='{}'")
    assert await worker.tick() == 0
    await db.execute("UPDATE swe_cron_executions SET error_message='' ")
    await db.execute(
        "UPDATE swe_cron_execution_runs SET result_json=%s",
        (json.dumps({"failure_type": "auth_expired"}),),
    )
    assert await worker.tick() == 0


@pytest.mark.asyncio
async def test_enqueue_failure_rolls_back_member_pointer_and_new_execution(
    callback_setup,
    monkeypatch,
    caplog,
):
    from scheduler.app.services.cron.managed import auto_retry

    db, _, batch, _, _, worker = await failed_setup(callback_setup)

    async def fail_event(*args, **kwargs):
        raise RuntimeError("event storage unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(auto_retry, "append_run_event", fail_event)
        assert await worker.tick() == 0
    assert any(
        item.name == "scheduler.app.services.cron.managed.auto_retry"
        and item.levelno == logging.WARNING
        and "error_type=RuntimeError" in item.getMessage()
        and batch in item.getMessage()
        for item in caplog.records
    )
    assert (
        await db.fetch_one("SELECT COUNT(*) AS n FROM swe_cron_execution_runs")
    )["n"] == 1
    assert (
        await db.fetch_one(
            "SELECT business_attempt FROM swe_cron_managed_batch_members",
        )
    )["business_attempt"] == 1
    assert await worker.tick() == 1


@pytest.mark.asyncio
async def test_background_runtime_enqueues_automatic_retry(callback_setup):
    from tests.unit.scheduler.test_managed_cron_recovery import (
        RecoveryClient,
        worker as runtime_worker,
    )

    db, _, _, _, _, _ = await failed_setup(callback_setup)
    runtime = runtime_worker(db, callback_setup[2], RecoveryClient(db))
    assert (await runtime.tick())["retried"] == 1
    assert (
        await db.fetch_one(
            "SELECT business_attempt FROM swe_cron_managed_batch_members",
        )
    )["business_attempt"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("policy_available", [True, False])
async def test_last_attempt_subtask_timeout_settles_without_fourth_attempt(
    callback_setup,
    policy_available,
):
    from scheduler.app.services.cron.managed.batch_retry_policy import (
        BatchRetryPolicyUnavailable,
    )

    async def unavailable():
        raise BatchRetryPolicyUnavailable(
            "configuration temporarily unavailable",
        )

    db, _, _, original, now, worker = await failed_setup(callback_setup)
    if not policy_available:
        worker.retry_overrides = unavailable
    await db.execute(
        "UPDATE swe_cron_managed_batch_members SET business_attempt=%s",
        (3 if policy_available else 1,),
    )
    await db.execute(
        "UPDATE swe_cron_execution_runs SET status='success',error_code=NULL,result_json=NULL,started_at=%s",
        (now - timedelta(seconds=7201),),
    )
    await db.execute(
        "UPDATE swe_cron_executions SET status='success',async_status='pending'",
    )
    assert await worker.tick() == 0
    run = await db.fetch_one(
        "SELECT * FROM swe_cron_execution_runs WHERE execution_id=%s",
        (original["execution_id"],),
    )
    assert run["settled_status"] == "error"
    assert run["settled_error_code"] == "cron_async_subtasks_timeout"
    assert (
        await db.fetch_one("SELECT COUNT(*) AS n FROM swe_cron_execution_runs")
    )["n"] == 1
