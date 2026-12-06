# -*- coding: utf-8 -*-
from datetime import datetime, timezone

import pytest

from swe.app.runner.models import ChatSpec, ChatsFile
from swe.app.runner.repo.base import BaseChatRepository


class MemoryRepository(BaseChatRepository):
    def __init__(self, chats):
        self.chats = chats

    async def load(self):
        return ChatsFile(chats=self.chats)

    async def save(self, chats_file):
        self.chats = chats_file.chats


def chat(key, name, user="alice", agent="agent", source="source"):
    return ChatSpec(
        id=key,
        session_id=key,
        user_id=user,
        channel="console",
        name=name,
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        meta={"agent_id": agent, "source_id": source},
    )


@pytest.mark.asyncio
async def test_title_search_scopes_pages_and_reflects_mutations():
    repo = MemoryRepository(
        [
            chat("a", "Old title"),
            chat("b", "Old second"),
            chat("c", "Old secret", user="bob"),
            chat("d", "Old other", agent="other"),
        ],
    )
    args = {
        "query": "Old",
        "user_id": "alice",
        "source_id": "source",
        "agent_id": "agent",
        "limit": 1,
    }
    first = await repo.search_titles(**args)
    assert [item.id for item in first.items] == ["b"]
    second = await repo.search_titles(**args, cursor=first.next_cursor)
    assert [item.id for item in second.items] == ["a"]
    with pytest.raises(ValueError):
        await repo.search_titles(
            **{**args, "query": "different"},
            cursor=first.next_cursor,
        )
    repo.chats[0].name = "Renamed"
    repo.chats = [item for item in repo.chats if item.id != "b"]
    assert [item.id for item in (await repo.search_titles(**args)).items] == []
    assert [
        item.id
        for item in (
            await repo.search_titles(**{**args, "query": "Renamed"})
        ).items
    ] == ["a"]


@pytest.mark.asyncio
async def test_search_api_requires_switch_and_user(monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from swe.app.runner.api import ChatSearchRequest, search_chats

    request = SimpleNamespace(
        state=SimpleNamespace(
            user_id="alice", source_id="source", agent_id="agent"
        ),
    )
    workspace = SimpleNamespace(agent_id="agent")
    repo = MemoryRepository([chat("a", "Title")])
    from swe.app.runner.manager import ChatManager

    manager = ChatManager(repo=repo)
    monkeypatch.delenv("SWE_CHAT_SEARCH_ENABLED", raising=False)
    with pytest.raises(HTTPException) as error:
        await search_chats(
            request,
            ChatSearchRequest(query="Title"),
            manager,
            workspace,
        )
    assert error.value.status_code == 404
    monkeypatch.setenv("SWE_CHAT_SEARCH_ENABLED", "true")
    result = await search_chats(
        request,
        ChatSearchRequest(query="Title"),
        manager,
        workspace,
    )
    assert [item.id for item in result.items] == ["a"]
    request.state.user_id = None
    with pytest.raises(HTTPException) as error:
        await search_chats(
            request,
            ChatSearchRequest(query="Title"),
            manager,
            workspace,
        )
    assert error.value.status_code == 401


def test_search_cursor_limits_consumed_candidates():
    from swe.app.runner.chat_search import decode_cursor, encode_cursor

    cursor = encode_cursor("scope", "boundary", 999)
    assert decode_cursor(cursor, "scope") == ("boundary", 999)
    with pytest.raises(ValueError):
        decode_cursor(encode_cursor("scope", "boundary", 1001), "scope")


@pytest.mark.asyncio
async def test_recent_search_uses_summary_paging_and_excludes_tasks():
    repo = MemoryRepository([chat("a", "Recent"), chat("b", "Task")])
    repo.chats[1].meta["session_kind"] = "task"
    result = await repo.search_titles(
        query="",
        user_id="alice",
        source_id="source",
        agent_id="agent",
        limit=1,
    )
    assert [item.id for item in result.items] == ["a"]
    assert result.next_cursor is None
