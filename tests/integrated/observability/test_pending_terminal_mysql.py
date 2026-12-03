# -*- coding: utf-8 -*-
"""Indexed inbox lookup for exact scoped pending terminal events."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from swe.config.context import resolve_runtime_tenant_id
from swe.database import DatabaseConfig, DatabaseConnection
from swe.observability.models import MetadataEvent, ObservabilityContext, Scope
from swe.observability.projector import InboxProjector
from swe.observability.store import ObservabilityStore

pytestmark = pytest.mark.skipif(
    not os.getenv("SWE_AGENTOBS_TEST_DB_HOST"),
    reason="requires a disposable MySQL *_test database",
)


_INSERT_SQL = (
    Path(__file__).resolve().parents[3]
    / "scripts/sql/agent_observability_inbox_insert.sql"
).read_text()


@pytest.mark.asyncio
async def test_pending_terminal_lookup_checks_exact_identity():
    database = os.getenv("SWE_AGENTOBS_TEST_DB_NAME", "")
    assert database.endswith("_test")
    db = DatabaseConnection(
        DatabaseConfig(
            host=os.environ["SWE_AGENTOBS_TEST_DB_HOST"],
            port=int(os.getenv("SWE_AGENTOBS_TEST_DB_PORT", "3306")),
            user=os.getenv("SWE_AGENTOBS_TEST_DB_USER", "root"),
            password=os.getenv("SWE_AGENTOBS_TEST_DB_PASSWORD", ""),
            database=database,
            min_connections=1,
            max_connections=3,
        ),
    )
    await db.connect()
    run_id = str(uuid4())
    question = f"question-{run_id}"
    chat = SimpleNamespace(id=f"chat-{run_id}", session_id=f"session-{run_id}")
    scope = Scope("swe", "source-test", "tenant-test", "agent-test")
    context = ObservabilityContext.new_run(
        capture_enabled=True,
        scope=scope,
        business_ref={
            "chat_id": chat.id,
            "session_id": chat.session_id,
            "root_question_msgid": question,
        },
    ).with_updates(obs_run_id=run_id)
    event = MetadataEvent(
        event_name="run.ended",
        obs_context=context,
        entity_kind="run",
        entity_id=run_id,
        phase_key="ended",
        local_seq=0,
        attributes={
            "started_at": context.run_started_at,
            "ended_at": datetime.now(timezone.utc).isoformat(),
            "status": "succeeded",
            "terminal_fact_source": "business_settlement",
        },
    ).to_dict()
    run = {
        "run_id": run_id,
        "root_question_key": question.encode(),
        "tenant_key": scope.tenant_id.encode(),
        "capture_enabled": 1,
        "ended_at": None,
    }
    run_scope = {**scope.to_dict(), "chat_key": chat.id}
    inserted = []
    try:
        async with db.acquire() as session:
            for payload, state in [
                ("{invalid", 0),
                (
                    json.dumps(
                        {
                            **event,
                            "scope": {**scope.to_dict(), "tenant_id": "other"},
                        },
                    ),
                    0,
                ),
                (
                    json.dumps(
                        {
                            **event,
                            "business_ref": {
                                **event["business_ref"],
                                "session_id": "other",
                            },
                        },
                    ),
                    0,
                ),
                (json.dumps(event), 2),
            ]:
                if state == 0:
                    await session.execute(_INSERT_SQL, (payload,))
                else:
                    await session.execute(
                        "INSERT INTO swe_agentobs_inbox (payload_text,processing_state) VALUES (%s,%s)",
                        (payload, state),
                    )
                row = await session.fetch_one(
                    "SELECT LAST_INSERT_ID() AS id",
                    (),
                )
                inserted.append(row["id"])
        store = ObservabilityStore(db)
        assert (
            await store.pending_terminal_runs(
                run_scope=run_scope,
                chat=chat,
                runs=[run],
            )
            == set()
        )
        async with db.acquire() as session:
            await session.execute(_INSERT_SQL, (json.dumps(event),))
            row = await session.fetch_one("SELECT LAST_INSERT_ID() AS id", ())
            inserted.append(row["id"])
            plan = await session.fetch_all(
                "EXPLAIN SELECT payload_text FROM swe_agentobs_inbox FORCE INDEX (ix_agentobs_inbox_pending_run) WHERE processing_state=0 AND pending_run_id IN (%s) LIMIT 1000",
                (run_id,),
            )
        other_run_id = str(uuid4())
        other_run = {**run, "run_id": other_run_id}
        other_event = {
            **event,
            "event_id": str(uuid4()),
            "obs_run_id": other_run_id,
            "entity_id": other_run_id,
        }
        assert await store.pending_terminal_runs(
            run_scope=run_scope,
            chat=chat,
            runs=[run, other_run],
        ) == {run_id}
        async with db.acquire() as session:
            await session.execute(_INSERT_SQL, (json.dumps(other_event),))
            row = await session.fetch_one("SELECT LAST_INSERT_ID() AS id", ())
            inserted.append(row["id"])
        assert await store.pending_terminal_runs(
            run_scope=run_scope,
            chat=chat,
            runs=[run, other_run],
        ) == {run_id, other_run_id}
        assert plan[0]["key"] == "ix_agentobs_inbox_pending_run"
        assert await store.pending_terminal_runs(
            run_scope=run_scope,
            chat=chat,
            runs=[run],
        ) == {run_id}
        assert (
            await store.pending_terminal_runs(
                run_scope=run_scope,
                chat=chat,
                runs=[{**run, "tenant_key": b"other"}],
            )
            == set()
        )
        runtime_tenant = resolve_runtime_tenant_id(
            scope.tenant_id,
            scope.source_id,
        )
        assert await store.pending_terminal_runs(
            run_scope={**run_scope, "tenant_id": runtime_tenant},
            chat=chat,
            runs=[run],
        ) == {run_id}
        assert (
            await store.pending_terminal_runs(
                run_scope=run_scope,
                chat=chat,
                runs=[{**run, "tenant_key": runtime_tenant.encode()}],
            )
            == set()
        )
        assert (
            await store.pending_terminal_runs(
                run_scope={**run_scope, "source_id": "other"},
                chat=chat,
                runs=[run],
            )
            == set()
        )
        assert (
            await store.pending_terminal_runs(
                run_scope=run_scope,
                chat=chat,
                runs=[{**run, "ended_at": datetime.now()}],
            )
            == set()
        )
        await _assert_projector_clears_pending_key(
            db,
            store,
            event,
            other_run_id,
            inserted,
        )
    finally:
        async with db.acquire() as session:
            for ingest_id in inserted:
                await session.execute(
                    "DELETE FROM swe_agentobs_inbox WHERE ingest_id=%s",
                    (ingest_id,),
                )
        await db.close()


async def _assert_projector_clears_pending_key(
    db,
    store,
    event,
    other_run_id,
    inserted,
):
    run_id = event["obs_run_id"]
    projector = InboxProjector(store)
    # A mismatched entity ID fails protocol validation but still carries
    # the collector's pending index key.
    invalid = json.dumps({**event, "entity_id": other_run_id})
    async with db.transaction() as session:
        await session.execute(_INSERT_SQL, (invalid,))
        row = await session.fetch_one("SELECT LAST_INSERT_ID() AS id", ())
        ingest_id = row["id"]
        inserted.append(ingest_id)
        row = await session.fetch_one(
            "SELECT ingest_id, payload_text, pending_run_id "
            "FROM swe_agentobs_inbox WHERE ingest_id=%s",
            (ingest_id,),
        )
        assert row["pending_run_id"] == run_id
        await projector._project_one(session, row)
        result = await session.fetch_one(
            "SELECT processing_state, payload_text, pending_run_id "
            "FROM swe_agentobs_inbox WHERE ingest_id=%s",
            (ingest_id,),
        )
    assert result == {
        "processing_state": 2,
        "payload_text": None,
        "pending_run_id": None,
    }
