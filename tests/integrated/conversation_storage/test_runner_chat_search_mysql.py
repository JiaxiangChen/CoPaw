# -*- coding: utf-8 -*-
"""Search the messages committed by a real Runner with SQL Chat authority."""

import asyncio
from os import environ
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from agentscope.message import Msg
from agentscope.model import ChatResponse
from fastapi import FastAPI, Request

from swe.app.answer_turn.models import TurnIdentity, TurnStatus
from swe.app.conversation_storage import runtime
from swe.app.runner import api
from swe.app.runner.manager import ChatManager
from swe.app.runner.models import ChatSpec
from swe.app.runner.runner import AgentRunner
from swe.app.workspace.workspace import Workspace
from swe.content.store import start_content_store, stop_content_store
from tests.integrated.conversation_storage.conftest import (
    SQL_ROOT,
    apply_sql_script,
)
from tests.integrated.observability.test_runner_lifecycle_mysql import (
    _create_agent_workspace,
    _install_deterministic_provider,
)


class PersistingCoordinator:
    runner = None

    async def status(self, _identity):
        return TurnStatus.RUNNING

    async def settle(self, outcome):
        await self.runner.persist_outcome(outcome)


async def _assert_search_results(client, chat_id):
    for query in ("amber piano", "teal violin"):
        for _ in range(30):
            response = await client.post(
                "/chats/-/search",
                json={"query": query},
            )
            assert response.status_code == 200, response.text
            items = response.json()["items"]
            if items:
                break
            await asyncio.sleep(0.1)
        assert [item["id"] for item in items] == [
            chat_id,
        ], response.text
        assert query in items[0]["snippet"]["text"]
        denied = await client.post(
            "/chats/-/search",
            json={"query": query},
            headers={"X-Test-User": "bob"},
        )
        assert denied.status_code == 200, denied.text
        assert denied.json()["items"] == []


@pytest.mark.asyncio
@pytest.mark.skipif(
    not environ.get("SWE_TEST_CONTENT_ES_URL"),
    reason="requires an isolated ES platform with the shared template",
)
async def test_runner_visible_messages_reach_search_endpoint(
    conversation_test_database,
    tmp_path,
    monkeypatch,
):
    await apply_sql_script(
        conversation_test_database,
        SQL_ROOT / "conversation_mysql_metadata.sql",
    )
    monkeypatch.setenv(runtime.AUTHORITY_ENV, runtime.METADATA_AUTHORITY)
    monkeypatch.setenv(
        "CMB_CAAS_SERVICEUNITID",
        "runner-search-" + uuid4().hex,
    )
    monkeypatch.setenv("SWE_ALLOW_MISSING_TRACE_SDK", "true")
    monkeypatch.setenv("SWE_CHAT_SEARCH_ENABLED", "true")
    monkeypatch.setenv(
        "SWE_CONTENT_ELASTICSEARCH_URL",
        environ["SWE_TEST_CONTENT_ES_URL"],
    )
    if template := environ.get("SWE_TEST_CONTENT_ES_INDEX_TEMPLATE"):
        monkeypatch.setenv(
            "SWE_CONTENT_ELASTICSEARCH_INDEX_TEMPLATE",
            template,
        )
    root = _create_agent_workspace(tmp_path, monkeypatch)
    model = _install_deterministic_provider(monkeypatch, streaming=True)
    answer = "Committed teal violin"
    question = Msg("user", "Unique amber piano", "user")
    model.responses = [
        ChatResponse(content=[{"type": "text", "text": answer}]),
    ]
    workspace = Workspace("critical-agent", str(root))
    workspace.source_id = "runner-search"
    coordinator = PersistingCoordinator()
    runner = AgentRunner(
        agent_id=workspace.agent_id,
        workspace_dir=root,
        answer_turn_coordinator=coordinator,
    )
    coordinator.runner = runner
    content = await start_content_store()
    assert content is not None
    try:
        await runtime.configure_runtime(conversation_test_database)
        manager = ChatManager(
            repo=await runtime.workspace_metadata_repository(workspace),
        )
        workspace._service_manager.services.update(
            runner=runner,
            chat_manager=manager,
        )
        runner.set_chat_manager(manager)
        runner._workspace = workspace
        chat = ChatSpec(
            id=str(uuid4()),
            user_id="alice",
            session_id="search-session",
            channel="console",
            name="Current title",
        )
        await manager.create_chat(chat)
        request = SimpleNamespace(
            channel=chat.channel,
            session_id=chat.session_id,
            user_id=chat.user_id,
            source_id=workspace.source_id,
            execution_origin="interactive",
            channel_meta={
                "answer_turn_identity": TurnIdentity.create(
                    chat_id=chat.id,
                    msgid=question.id,
                ),
                "chat_id": chat.id,
                "source_id": workspace.source_id,
            },
        )
        await runner.start()
        async for _ in runner.query_handler([question], request=request):
            pass
        await asyncio.wait_for(content.join(), 10)

        app = FastAPI()
        app.include_router(api.router)
        app.dependency_overrides[api.get_workspace] = lambda: workspace
        app.dependency_overrides[api.get_chat_manager] = lambda: manager

        @app.middleware("http")
        async def bind_test_identity(req: Request, call_next):
            req.state.user_id = req.headers.get("X-Test-User", chat.user_id)
            req.state.source_id = workspace.source_id
            return await call_next(req)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://acceptance",
        ) as client:
            await _assert_search_results(client, chat.id)
    finally:
        await runner.stop()
        await stop_content_store(content)
        runtime.reset_runtime()
