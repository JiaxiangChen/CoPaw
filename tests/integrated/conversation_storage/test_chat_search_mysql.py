# -*- coding: utf-8 -*-
"""Exercise title search against the production MySQL repository."""

from types import SimpleNamespace

import pytest

from swe.app.conversation_storage import runtime
from swe.app.runner.models import ChatSpec
from swe.config.context import encode_scope_id
from tests.integrated.conversation_storage.conftest import (
    SQL_ROOT,
    apply_sql_script,
)


@pytest.mark.asyncio
async def test_title_search_scopes_paginates_and_tracks_mutations(
    conversation_test_database,
    tmp_path,
    monkeypatch,
):
    db = conversation_test_database
    await apply_sql_script(db, SQL_ROOT / "conversation_mysql_metadata.sql")
    monkeypatch.setenv(runtime.AUTHORITY_ENV, runtime.METADATA_AUTHORITY)
    monkeypatch.setenv("CMB_CAAS_SERVICEUNITID", "service")
    await runtime.configure_runtime(db)
    try:

        async def repository(source, agent):
            root = tmp_path / source / agent
            root.mkdir(parents=True, exist_ok=True)
            return await runtime.workspace_metadata_repository(
                SimpleNamespace(
                    workspace_dir=root,
                    tenant_id=encode_scope_id("tenant", source),
                    agent_id=agent,
                ),
            )

        repo = await repository("source", "agent")
        other = await repository("other", "agent")
        chats = [
            ChatSpec(
                session_id=str(i),
                user_id="alice",
                channel="console",
                name=f"Title {i}",
            )
            for i in range(3)
        ]
        for chat in chats:
            await repo.upsert_chat(chat)
        await repo.upsert_chat(
            ChatSpec(
                session_id="bob",
                user_id="bob",
                channel="console",
                name="Title secret",
            ),
        )
        await other.upsert_chat(
            ChatSpec(
                session_id="foreign",
                user_id="alice",
                channel="console",
                name="Title foreign",
            ),
        )
        args = {
            "query": "Title",
            "user_id": "alice",
            "source_id": "source",
            "agent_id": "agent",
            "limit": 2,
        }
        first = await repo.search_titles(**args)
        second = await repo.search_titles(**args, cursor=first.next_cursor)
        assert {item.id for item in first.items + second.items} == {
            chat.id for chat in chats
        }
        recent = await repo.search_titles(**{**args, "query": ""})
        assert len(recent.items) == 2
        renamed = await repo.get_chat(chats[0].id)
        renamed.name = "Renamed"
        await repo.update_chat_if_exists(renamed)
        await repo.delete_chats([chats[1].id])
        assert [
            item.id
            for item in (
                await repo.search_titles(**{**args, "query": "Renamed"})
            ).items
        ] == [chats[0].id]
        assert [
            item.id for item in (await repo.search_titles(**args)).items
        ] == [
            chats[2].id,
        ]
    finally:
        runtime.reset_runtime()


@pytest.mark.asyncio
async def test_search_combines_live_mysql_and_elasticsearch(  # pylint: disable=too-many-statements
    conversation_test_database,
    tmp_path,
    monkeypatch,
):
    import asyncio
    from datetime import datetime, timezone
    from os import environ
    from uuid import uuid4

    import httpx
    from swe.app.runner.api import ChatSearchRequest, search_chats
    from swe.app.runner.manager import ChatManager
    from swe.content import store
    from swe.content.store import ChatDocument, ContentScope, ContentStore

    url = environ.get("SWE_TEST_CONTENT_ES_URL")
    if not url:
        pytest.skip(
            "Set SWE_TEST_CONTENT_ES_URL to an isolated ES platform endpoint",
        )
    await apply_sql_script(
        conversation_test_database,
        SQL_ROOT / "conversation_mysql_metadata.sql",
    )
    service = "search-" + uuid4().hex
    monkeypatch.setenv(runtime.AUTHORITY_ENV, runtime.METADATA_AUTHORITY)
    monkeypatch.setenv("CMB_CAAS_SERVICEUNITID", service)
    monkeypatch.setenv("SWE_CHAT_SEARCH_ENABLED", "true")
    await runtime.configure_runtime(conversation_test_database)
    workspace = SimpleNamespace(
        workspace_dir=tmp_path,
        tenant_id=encode_scope_id("tenant", "source"),
        agent_id="agent",
    )
    request = SimpleNamespace(
        state=SimpleNamespace(
            user_id="alice",
            source_id="source",
            agent_id="agent",
        ),
    )
    scope = ContentScope(service, "source", "tenant", "agent")
    try:
        repo = await runtime.workspace_metadata_repository(workspace)
        mgr = ChatManager(repo=repo)
        title = ChatSpec(
            user_id="alice",
            channel="console",
            session_id="title",
            name="alpha beta",
        )
        body = ChatSpec(
            user_id="alice",
            channel="console",
            session_id="body",
            name="current title",
        )
        bob = ChatSpec(
            user_id="bob",
            channel="console",
            session_id="bob",
            name="private title",
        )
        for chat in (title, body, bob):
            await repo.upsert_chat(chat)
        now = datetime.now(timezone.utc)
        template = environ.get(
            "SWE_TEST_CONTENT_ES_INDEX_TEMPLATE",
            store.DEFAULT_INDEX_TEMPLATE,
        )
        async with httpx.AsyncClient(base_url=url) as client:
            async with ContentStore(
                client,
                index_template=template,
            ) as content:
                monkeypatch.setattr(store, "_content_store", content)

                async def wait_for_search(query, expected_ids):
                    for _ in range(50):
                        hits, _ = await content.search_messages(
                            scope,
                            "alice",
                            query,
                            0,
                            10,
                        )
                        ids = {chat_id for chat_id, _ in hits}
                        if ids == expected_ids:
                            return
                        await asyncio.sleep(0.1)
                    assert ids == expected_ids

                for chat in (title, body, bob):
                    doc = ChatDocument(
                        scope,
                        chat.id,
                        chat.user_id,
                        "message",
                        "user",
                        now,
                    )
                    reservation = content.reserve(doc)
                    assert reservation.submit(
                        {"text": "😀 alpha beta & <example>"},
                    )
                await asyncio.wait_for(content.join(), 3)
                await wait_for_search("alpha beta", {title.id, body.id})
                first = await search_chats(
                    request,
                    ChatSearchRequest(query="alpha beta", limit=1),
                    mgr,
                    workspace,
                )
                assert [item.id for item in first.items] == [title.id]
                second = await search_chats(
                    request,
                    ChatSearchRequest(
                        query="alpha beta",
                        cursor=first.next_cursor,
                    ),
                    mgr,
                    workspace,
                )
                assert [item.id for item in second.items] == [body.id]
                item = second.model_dump()["items"][0]
                assert item["name"] == "current title"
                assert item["snippet"]["text"] == "😀 alpha beta & <example>"
                assert item["snippet"]["highlights"] == [
                    {"start": 3, "end": 8},
                    {"start": 9, "end": 13},
                ]
                from dataclasses import replace
                from datetime import timedelta

                original = ChatDocument(
                    scope,
                    body.id,
                    body.user_id,
                    "message",
                    "user",
                    now,
                )
                revision = replace(
                    original,
                    occurred_at=now + timedelta(days=1),
                    initial_occurred_at=now,
                    revision=3,
                )
                assert revision.document_id == original.document_id
                for document, text in (
                    (revision, "replacement phrase"),
                    (replace(revision, revision=2), "stale revision"),
                    (original, "alpha beta"),
                ):
                    assert content.reserve(document).submit({"text": text})
                await asyncio.wait_for(content.join(), 3)
                await wait_for_search("replacement phrase", {body.id})
                result = await client.post(
                    f"/{template}/_doc/_search",
                    json={
                        "query": {"ids": {"values": [original.document_id]}},
                    },
                )
                hits = result.raise_for_status().json()["hits"]["hits"]
                assert [hit["_source"]["text"] for hit in hits] == [
                    "replacement phrase",
                ]
                updated = await search_chats(
                    request,
                    ChatSearchRequest(query="replacement phrase"),
                    mgr,
                    workspace,
                )
                assert [item.id for item in updated.items] == [body.id]
                stale = await search_chats(
                    request,
                    ChatSearchRequest(query="alpha beta"),
                    mgr,
                    workspace,
                )
                assert [item.id for item in stale.items] == [title.id]
                await repo.delete_chats([body.id])
                deleted = await search_chats(
                    request,
                    ChatSearchRequest(query="alpha beta"),
                    mgr,
                    workspace,
                )
                assert [item.id for item in deleted.items] == [title.id]
                deleted_body = await search_chats(
                    request,
                    ChatSearchRequest(query="replacement phrase"),
                    mgr,
                    workspace,
                )
                assert deleted_body.items == []

                async def unavailable(*args):
                    raise store.ContentUnavailable

                monkeypatch.setattr(content, "search_messages", unavailable)
                degraded = await search_chats(
                    request,
                    ChatSearchRequest(query="alpha beta"),
                    mgr,
                    workspace,
                )
                assert [item.id for item in degraded.items] == [title.id]
                assert degraded.content_unavailable
    finally:
        runtime.reset_runtime()
