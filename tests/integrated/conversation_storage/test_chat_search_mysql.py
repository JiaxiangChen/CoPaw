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
