# -*- coding: utf-8 -*-
"""Session presence uses independent directory and observability connections."""

from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, Request

from swe.app.conversation_storage import runtime
from swe.database import DatabaseConnection
from swe.observability.sessions import router
from swe.observability.store import ObservabilityStore
from tests.integrated.observability.test_mysql_pipeline import _test_db_config


@pytest.mark.asyncio
async def test_source_session_presence_and_filtered_pages(monkeypatch):
    directory = DatabaseConnection(_test_db_config())
    observations = DatabaseConnection(_test_db_config())
    await directory.connect()
    await observations.connect()
    source = f"presence-{uuid4().hex}"
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        for index in range(9):
            await directory.execute(
                "INSERT INTO swe_conversation_chats "
                "(service_unit_key,session_id,external_chat_key,external_session_key,"
                "registry_order,tenant_key,source_key,agent_key,user_key,channel_key,"
                "title,metadata_text,created_at,updated_at) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    "swe",
                    index + 1,
                    f"chat-{index}",
                    f"session-{index}",
                    index,
                    "tenant-a",
                    source,
                    "agent-a",
                    "user",
                    "console",
                    f"title-{index}",
                    "{}",
                    now,
                    now,
                ),
            )
            if index % 2 == 1:
                await observations.execute(
                    "INSERT INTO swe_agentobs_runs "
                    "(run_id,service_unit_key,source_key,tenant_key,agent_key,"
                    "chat_key,session_key,root_question_key,capture_enabled,started_at,metadata_text) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        str(uuid4()),
                        "swe",
                        source,
                        "tenant-a",
                        "agent-a",
                        f"chat-{index}",
                        f"session-{index}",
                        "one-turn",
                        1,
                        now,
                        "{}",
                    ),
                )
        # A Run with the right Chat but a different Session does not count.
        await observations.execute(
            "INSERT INTO swe_agentobs_runs "
            "(run_id,service_unit_key,source_key,tenant_key,agent_key,"
            "chat_key,session_key,root_question_key,capture_enabled,started_at,metadata_text) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                str(uuid4()),
                "swe",
                source,
                "tenant-a",
                "agent-a",
                "chat-8",
                "different-session",
                "turn",
                1,
                now,
                "{}",
            ),
        )
        monkeypatch.setattr(
            runtime, "storage_authority", lambda: runtime.METADATA_AUTHORITY
        )
        monkeypatch.setattr(runtime, "_metadata_database", directory)
        app = FastAPI()
        app.state.agent_observability_store = ObservabilityStore(observations)

        @app.middleware("http")
        async def bind_source(request: Request, call_next):
            request.state.source_id = source
            return await call_next(request)

        app.include_router(router)
        headers = {"X-User-Role": "manager"}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            default = await client.get(
                "/agent-observability/sessions", params={"limit": 3}, headers=headers
            )
            assert default.status_code == 200, default.text
            assert [
                (item["chat_id"], item["observation_status"])
                for item in default.json()["items"]
            ] == [
                ("chat-8", "absent"),
                ("chat-7", "available"),
                ("chat-6", "absent"),
            ]
            cursor = None
            pages = []
            for _ in range(2):
                params = {"limit": 2, "only_observed": "true"}
                if cursor:
                    params["cursor"] = cursor
                response = await client.get(
                    "/agent-observability/sessions", params=params, headers=headers
                )
                assert response.status_code == 200, response.text
                pages.extend(item["chat_id"] for item in response.json()["items"])
                cursor = response.json()["next_cursor"]
            assert pages == ["chat-7", "chat-5", "chat-3", "chat-1"]
            assert cursor is None
            bad_cursor = await client.get(
                "/agent-observability/sessions",
                params={
                    "limit": 2,
                    "cursor": default.json()["next_cursor"],
                    "only_observed": "true",
                },
                headers=headers,
            )
            assert bad_cursor.status_code == 400
            filters = {
                "limit": 2,
                "only_observed": "true",
                "tenant_id": "tenant-a",
                "agent_id": "agent-a",
                "title": "title",
                "updated_from": "2020-01-01T00:00:00Z",
                "updated_to": "2030-01-01T00:00:00Z",
            }
            filtered = await client.get(
                "/agent-observability/sessions",
                params=filters,
                headers=headers,
            )
            assert [item["chat_id"] for item in filtered.json()["items"]] == [
                "chat-7",
                "chat-5",
            ]
            filtered_cursor = filtered.json()["next_cursor"]
            continuation = await client.get(
                "/agent-observability/sessions",
                params={**filters, "cursor": filtered_cursor},
                headers=headers,
            )
            assert [item["chat_id"] for item in continuation.json()["items"]] == [
                "chat-3",
                "chat-1",
            ]
            changed_filter = await client.get(
                "/agent-observability/sessions",
                params={**filters, "title": "other", "cursor": filtered_cursor},
                headers=headers,
            )
            assert changed_filter.status_code == 400
            class UnavailableConnection:
                def acquire(self):
                    raise OSError("observability unavailable")

            app.state.agent_observability_store = ObservabilityStore(UnavailableConnection())
            unknown = await client.get(
                "/agent-observability/sessions", params={"limit": 3}, headers=headers
            )
            assert {item["observation_status"] for item in unknown.json()["items"]} == {
                "unknown"
            }
            unavailable = await client.get(
                "/agent-observability/sessions",
                params={"only_observed": "true"},
                headers=headers,
            )
            assert unavailable.status_code == 503
    finally:
        await directory.close()
        await observations.close()
