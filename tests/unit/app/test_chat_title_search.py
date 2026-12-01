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
    args = dict(
        query="Old",
        user_id="alice",
        source_id="source",
        agent_id="agent",
        limit=1,
    )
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
