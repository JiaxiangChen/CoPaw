# -*- coding: utf-8 -*-
"""清理操作只终结确认快照中仍在占用的执行。"""

import pytest

from tests.unit.scheduler.test_managed_batch_retry import failed_batch
from tests.unit.scheduler.test_managed_cron_callbacks import callback_setup


@pytest.mark.asyncio
@pytest.mark.parametrize("main_status", ["running", "success"])
async def test_cleanup_preserves_main_success_and_blocks_retries(
    callback_setup,
    main_status,
):
    from scheduler.app.services.cron.managed.batch_retry import (
        BatchRetryService,
    )
    from scheduler.app.services.cron.managed.failure_policy import (
        is_model_failure,
    )
    from scheduler.app.services.cron.managed.worker_cleanup import (
        WorkerCleanupTargets,
        cleanup_workers,
        worker_cleanup_targets,
    )
    from tests.unit.scheduler.test_managed_batch_retry import retry_body
    from swe.app.crons.managed_results import ExecutionOutcome, ExecutionWriter

    db, _, _ = callback_setup
    caller, batch = await failed_batch(callback_setup)
    await db.execute(
        "UPDATE swe_cron_execution_runs SET status=%s,settled_status=NULL,"
        "settled_error_code=NULL,error_code=NULL,kind='batch',"
        "run_owner='swe',spec_json=JSON_SET(spec_json,'$.task_type','agent')",
        (main_status,),
    )
    await db.execute(
        "UPDATE swe_cron_job_states SET last_status=%s",
        (main_status,),
    )
    db.conn.executescript("""
        CREATE TABLE swe_cron_dispatch_intents (
            id INT, attempt_count INT, source_id TEXT COLLATE NOCASE,
            provider_id TEXT, model_id TEXT, status TEXT, batch_id TEXT
        );
        INSERT INTO swe_cron_dispatch_intents VALUES
            (1,2,'bank','legacy','model','pending','old-batch'),
            (2,2,'Bank','legacy','model','claimed','old-batch');
    """)
    targets = await worker_cleanup_targets(db, caller, None, None)
    assert len(targets["managed"]) == 1
    assert targets["legacy"] == []
    body = WorkerCleanupTargets.model_validate(targets)
    assert await cleanup_workers(db, caller, body) == {
        "cleared": 1,
        "skipped": 0,
    }
    row = await db.fetch_one("SELECT * FROM swe_cron_execution_runs")
    assert row["status"] == (
        "success" if main_status == "success" else "error"
    )
    assert row["settled_status"] == "error"
    assert row["settled_error_code"] == "cron_worker_cleared"
    assert not is_model_failure(row)
    if main_status == "running":
        state = await db.fetch_one(
            "SELECT last_status,last_error FROM swe_cron_job_states",
        )
        assert state == {"last_status": "error", "last_error": "worker清理"}
        assert not await ExecutionWriter(db).complete(
            row["execution_id"],
            caller.job_key(row["job_id"]),
            "swe",
            ExecutionOutcome("error"),
        )
    assert await cleanup_workers(db, caller, body) == {
        "cleared": 0,
        "skipped": 1,
    }
    retry = BatchRetryService(db)
    preview = await retry.preview(caller, batch)
    assert preview["items"][0]["error_message"] == "worker清理"
    assert preview["items"][0]["retryable"] is False
    result = await retry.retry(
        caller,
        batch,
        retry_body(preview, stopped=True),
    )
    assert result["queued"] == 0


@pytest.mark.asyncio
async def test_clean_legacy_occupants_is_scoped_and_fences_attempts(
    callback_setup,
):
    from dataclasses import replace

    from scheduler.app.services.cron.managed.worker_cleanup import (
        WorkerCleanupTargets,
        cleanup_workers,
        worker_cleanup_targets,
    )

    db, caller, _ = callback_setup
    db.conn.executescript("""
        CREATE TABLE swe_cron_dispatch_intents (
            id INTEGER PRIMARY KEY, attempt_count INT, source_id TEXT COLLATE NOCASE,
            provider_id TEXT, model_id TEXT, status TEXT, batch_id TEXT,
            job_id TEXT, tenant_id TEXT, completed_at TEXT, locked_at TEXT,
            lock_owner TEXT, claim_token TEXT, error_message TEXT, updated_at TEXT,
            worker_feedback_attempt INT
        );
        INSERT INTO swe_cron_dispatch_intents
            (id,attempt_count,source_id,provider_id,model_id,status,batch_id,job_id,tenant_id)
        VALUES
            (1,2,'bank','','','dispatched','old','job','alice'),
            (2,2,'bank','','','claimed','old','job','alice'),
            (3,2,'Bank','','','claimed','foreign','job','alice'),
            (4,2,'bank','','','pending','old','job','alice');
        CREATE TABLE swe_cron_dispatch_batches (
            batch_id TEXT, source_id TEXT, total_count INT, completed_count INT,
            failed_count INT, skipped_count INT, status TEXT, completed_at TEXT,
            updated_at TEXT, lock_owner TEXT, locked_at TEXT
        );
        INSERT INTO swe_cron_dispatch_batches (batch_id,source_id)
        VALUES ('old','bank'),('foreign','Bank');
        CREATE TABLE swe_cron_dispatch_events (
            batch_id TEXT,intent_id INT,source_id TEXT,event_type TEXT,details TEXT,created_at TEXT
        );
        ALTER TABLE swe_cron_executions ADD COLUMN dispatch_intent_id INTEGER;
        ALTER TABLE swe_cron_executions ADD COLUMN dispatch_batch_id TEXT;
        ALTER TABLE swe_cron_executions ADD COLUMN dispatch_attempt INTEGER;
        INSERT INTO swe_cron_executions
            (job_id,tenant_id,status,dispatch_intent_id,dispatch_batch_id,dispatch_attempt)
        VALUES ('job','alice','success',1,'old',2);
    """)
    with pytest.raises(PermissionError):
        await worker_cleanup_targets(db, caller, "default", "default")
    manager = replace(caller, is_manager=True)
    assert (await worker_cleanup_targets(db, manager, "different", None))[
        "legacy"
    ] == []
    snapshot = await worker_cleanup_targets(db, manager, "default", "default")
    assert [row["id"] for row in snapshot["legacy"]] == ["1", "2"]
    await db.execute(
        "UPDATE swe_cron_dispatch_intents SET attempt_count=3 WHERE id=2",
    )
    snapshot["legacy"].append(
        {"id": "3", "attempt_count": 2, "batch_id": "foreign"},
    )
    targets = WorkerCleanupTargets.model_validate(snapshot)
    assert await cleanup_workers(db, manager, targets) == {
        "cleared": 1,
        "skipped": 2,
    }
    states = await db.fetch_all(
        "SELECT status,error_message FROM swe_cron_dispatch_intents ORDER BY id",
    )
    assert [row["status"] for row in states] == [
        "failed",
        "claimed",
        "claimed",
        "pending",
    ]
    assert states[0]["error_message"] == "worker清理"
    history = await db.fetch_one(
        "SELECT status,error_message FROM swe_cron_executions",
    )
    assert history == {"status": "error", "error_message": "worker清理"}
    batch = await db.fetch_one(
        "SELECT failed_count,status FROM swe_cron_dispatch_batches WHERE batch_id='old'",
    )
    assert batch == {"failed_count": 1, "status": "running"}
