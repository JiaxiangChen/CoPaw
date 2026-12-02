# -*- coding: utf-8 -*-
"""MySQL-backed turn summaries and authorized deep links."""

import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, Request

from swe.database import DatabaseConfig, DatabaseConnection
from swe.observability import sessions
from swe.observability.query import router as query_router
from swe.observability.store import ObservabilityStore
from swe.config.context import resolve_runtime_tenant_id

_HOST = os.getenv("SWE_AGENTOBS_TEST_DB_HOST")
pytestmark = pytest.mark.skipif(
    not _HOST, reason="requires disposable MySQL *_test database"
)


@pytest.mark.asyncio
async def test_turn_anomalies_and_later_span_ancestor_path(monkeypatch):
    database = os.getenv("SWE_AGENTOBS_TEST_DB_NAME", "")
    if not database.endswith("_test"):
        raise RuntimeError("Agent observability integration DB must end in _test")
    connection = DatabaseConnection(
        DatabaseConfig(
            host=_HOST,
            port=int(os.getenv("SWE_AGENTOBS_TEST_DB_PORT", "3306")),
            user=os.getenv("SWE_AGENTOBS_TEST_DB_USER", "root"),
            password=os.getenv("SWE_AGENTOBS_TEST_DB_PASSWORD", ""),
            database=database,
            min_connections=1,
            max_connections=3,
            ssl_disabled=True,
            time_zone="+00:00",
            acquire_timeout=5,
            connect_timeout=5,
            read_timeout=10,
            write_timeout=10,
            cleanup_timeout=1,
        )
    )
    await connection.connect()
    run, first_attempt, second_attempt, model, parent, tool = (
        str(uuid4()) for _ in range(6)
    )
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    excluded = [str(uuid4()) for _ in range(3)]
    try:
        async with connection.transaction() as db:
            await db.execute(
                "INSERT INTO swe_agentobs_runs (run_id,service_unit_key,source_key,tenant_key,agent_key,chat_key,root_question_key,session_key,capture_enabled,started_at,ended_at,status,quality,diagnostic_flags,metadata_text) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,1,%s,%s,'succeeded','complete',80,'{}')",
                (
                    run,
                    "swe",
                    "agentobs-integration",
                    resolve_runtime_tenant_id(
                        "integration-user", "agentobs-integration"
                    ),
                    "default",
                    "chat",
                    "question",
                    "session",
                    now,
                    now + timedelta(seconds=300),
                ),
            )
            await db.execute_many(
                "INSERT INTO swe_agentobs_attempts (attempt_id,run_id,attempt_index,started_at,status,metadata_text) VALUES (%s,%s,%s,%s,%s,'{}')",
                [
                    (first_attempt, run, 1, now, "waiting_approval"),
                    (second_attempt, run, 2, now, "succeeded"),
                ],
            )
            rows = [
                (
                    model,
                    run,
                    first_attempt,
                    None,
                    "LLM",
                    "request_attempt",
                    "model timeout",
                    now,
                    "timed_out",
                    1,
                    "model_timeout",
                    500,
                )
            ]
            rows.append(
                (
                    parent,
                    run,
                    second_attempt,
                    None,
                    "Agent",
                    "run",
                    "parent",
                    now,
                    "succeeded",
                    0,
                    None,
                    100,
                )
            )
            rows.extend(
                (
                    str(uuid4()),
                    run,
                    second_attempt,
                    parent,
                    "Agent",
                    "step",
                    "ordinary",
                    now + timedelta(seconds=i + 1),
                    "succeeded",
                    0,
                    None,
                    100,
                )
                for i in range(200)
            )
            rows.append(
                (
                    tool,
                    run,
                    second_attempt,
                    parent,
                    "Tool",
                    "execute",
                    "tool failure",
                    now + timedelta(seconds=250),
                    "failed",
                    1,
                    "tool_failure",
                    800,
                )
            )
            await db.execute_many(
                "INSERT INTO swe_agentobs_spans (span_id,run_id,attempt_id,parent_span_id,span_type,operation,kind,name,started_at,status,has_error,error_type,duration_us,metadata_text) VALUES (%s,%s,%s,%s,%s,%s,'internal',%s,%s,%s,%s,%s,%s,'{}')",
                rows,
            )
        async with connection.transaction() as db:
            for run_id, source, agent, session in [
                (excluded[0], "other-source", "default", "session"),
                (excluded[1], "agentobs-integration", "other-agent", "session"),
                (excluded[2], "agentobs-integration", "default", "other-session"),
            ]:
                await db.execute(
                    "INSERT INTO swe_agentobs_runs (run_id,service_unit_key,source_key,tenant_key,agent_key,chat_key,root_question_key,session_key,capture_enabled,started_at,status,quality,diagnostic_flags,metadata_text) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,1,%s,'failed','complete',80,'{}')",
                    (
                        run_id,
                        "swe",
                        source,
                        resolve_runtime_tenant_id(
                            "integration-user", "agentobs-integration"
                        ),
                        agent,
                        "chat",
                        "question",
                        session,
                        now,
                    ),
                )
        store = ObservabilityStore(connection)
        for options in ({}, {"summarize": True}, {"diagnostics_only": True}):
            found = await store.session_runs(
                service_unit_id="swe",
                tenant_id="integration-user",
                source_id="agentobs-integration",
                agent_id="default",
                chat_key="chat",
                session_key="session",
                **options,
            )
            assert len(found) == 1
            if options.get("summarize"):
                assert found[0]["run_count"] == 1
            else:
                assert found[0]["run_id"] == run
        scope = SimpleNamespace(
            service_unit_id="swe",
            source_id="agentobs-integration",
            tenant_id="integration-user",
            agent_id="default",
        )
        chat = SimpleNamespace(
            id="chat",
            session_id="session",
            user_id="owner",
            name="Chat",
            updated_at=now,
            status="idle",
        )
        turns = [
            {
                "question_id": "question",
                "order": 0,
                "status": "completed",
                "capture_disabled": False,
                "question_preview": "question",
                "created_at": now.isoformat(),
            }
        ]
        monkeypatch.setattr(
            sessions,
            "_session_scope",
            AsyncMock(return_value=(object(), scope)),
        )
        monkeypatch.setattr(sessions, "_authorized_chat", AsyncMock(return_value=chat))
        monkeypatch.setattr(sessions, "_load_turns", AsyncMock(return_value=turns))
        api = FastAPI()
        api.state.agent_observability_store = store

        @api.middleware("http")
        async def bind_scope(request: Request, call_next):
            request.state.source_id = "agentobs-integration"
            request.state.effective_tenant_id = "integration-user"
            return await call_next(request)

        api.include_router(sessions.router)
        api.include_router(query_router)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api),
            base_url="http://agentobs.test",
            headers={"X-User-Role": "manager"},
        ) as client:
            timeline = await client.get(
                "/agent-observability/sessions/chat/turns",
                params={"include_summary": "false"},
            )
            assert timeline.status_code == 200, timeline.text
            nodes = timeline.json()["items"][0]["anomaly_nodes"]
            assert [(n["kind"], n["attempt_id"], n["span_id"]) for n in nodes] == [
                ("model_timeout", first_attempt, model),
                ("tool_failure", second_attempt, tool),
            ]
            first_page = await store.list_spans(
                run_id=run, attempt_id=second_attempt, limit=200
            )
            assert tool not in {item["span_id"] for item in first_page}
            for node, expected_path in [
                (nodes[0], [model]),
                (nodes[1], [tool, parent]),
            ]:
                response = await client.get(
                    f"/agent-observability/runs/{run}/spans/{node['span_id']}/ancestors"
                )
                assert response.status_code == 200, response.text
                assert [
                    item["span_id"] for item in response.json()["items"]
                ] == expected_path
                assert response.json()["items"][0]["attempt_id"] == node["attempt_id"]
    finally:
        async with connection.transaction() as db:
            for run_id in excluded:
                await db.execute(
                    "DELETE FROM swe_agentobs_runs WHERE run_id=%s", (run_id,)
                )
            for table in (
                "swe_agentobs_spans",
                "swe_agentobs_attempts",
                "swe_agentobs_runs",
            ):
                await db.execute(f"DELETE FROM {table} WHERE run_id=%s", (run,))
        await connection.close()
