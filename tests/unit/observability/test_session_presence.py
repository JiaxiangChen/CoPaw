from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from swe.observability.session_presence import batch_run_presence, collect_observed_page


@pytest.mark.asyncio
async def test_presence_matches_complete_identity_and_equivalent_runtime_tenant():
    class Connection:
        @asynccontextmanager
        async def acquire(self):
            yield self

        async def fetch_all(self, query, params):
            assert "service_unit_key=%s" in query
            assert "source_key=%s" in query
            return [
                {
                    "tenant_key": b"dGVuYW50LWE.c291cmNlLWE",
                    "agent_key": b"agent-a",
                    "chat_key": b"chat",
                    "session_key": b"session",
                },
                {
                    "tenant_key": b"tenant-b",
                    "agent_key": b"agent-a",
                    "chat_key": b"chat",
                    "session_key": b"other",
                },
            ]

    items = [
        SimpleNamespace(
            tenant_id="tenant-a",
            agent_id="agent-a",
            chat_id="chat",
            session_id="session",
        ),
        SimpleNamespace(
            tenant_id="tenant-b",
            agent_id="agent-a",
            chat_id="chat",
            session_id="session",
        ),
    ]
    found = await batch_run_presence(
        SimpleNamespace(connection=Connection()), "swe", "source-a", items
    )
    assert found == {("tenant-a", "agent-a", "chat", "session")}


@pytest.mark.asyncio
async def test_filtered_pages_scan_past_unobserved_and_resume_after_last_visible():
    items = list(range(9))
    calls = []

    async def fetch(cursor):
        start = int(cursor or 0)
        calls.append(start)
        return items[start : start + 3], (
            str(start + 3) if start + 3 < len(items) else None
        )

    async def present(batch):
        return {item for item in batch if item % 2 == 1}

    def anchor(item):
        return str(item + 1)

    first, cursor = await collect_observed_page(fetch, present, anchor, None, 2)
    second, end = await collect_observed_page(fetch, present, anchor, cursor, 2)
    assert first == [1, 3]
    assert second == [5, 7]
    assert end is None
    assert calls == [0, 3, 4, 7]


@pytest.mark.asyncio
async def test_presence_query_failure_does_not_claim_absence(monkeypatch):
    from swe.observability import sessions

    item = sessions.SessionItem(
        tenant_id="tenant-a",
        agent_id="agent-a",
        source_id="source-a",
        chat_id="chat",
        session_id="session",
        title="",
        status="idle",
        updated_at=datetime.now(timezone.utc),
    )

    async def fail(*args):
        raise OSError("observation storage unavailable")

    monkeypatch.setattr(sessions, "batch_run_presence", fail)
    await sessions._apply_presence([item], object(), "swe", "source-a")
    assert item.observation_status == "unknown"


@pytest.mark.asyncio
async def test_legacy_observed_scan_batches_sparse_filtered_candidates():
    from datetime import timedelta
    from swe.app.runner.repo.base import BaseChatRepository
    from swe.observability.sessions import _legacy_observed_candidates

    now = datetime.now(timezone.utc)
    chats = [
        SimpleNamespace(
            id=f"{i:04}",
            session_id="s",
            name="invoice",
            updated_at=now - timedelta(seconds=i),
            status="idle",
        )
        for i in range(1000)
    ]
    scope = SimpleNamespace(
        service_unit_id="svc", source_id="source", tenant_id="tenant", agent_id="agent"
    )
    calls = []

    class Manager:
        async def list_summaries(self, *, cursor, page_size, **kwargs):
            calls.append(cursor)
            boundary = BaseChatRepository._decode_cursor(cursor)[1] if cursor else None
            selected = [
                c
                for c in chats
                if boundary is None
                or BaseChatRepository._recency_sort_key(c) < boundary
            ]
            page = selected[:page_size]
            next_cursor = (
                BaseChatRepository._encode_cursor(
                    BaseChatRepository._recency_sort_key(page[-1])
                )
                if len(selected) > page_size
                else None
            )
            return SimpleNamespace(items=page, next_cursor=next_cursor)

    async def fetch(cursor):
        return await _legacy_observed_candidates(
            Manager(), scope, None, None, None, "invoice", None, None, cursor
        )

    queries = []

    async def present(rows):
        queries.append(len(rows))
        return set()

    items, cursor = await collect_observed_page(
        fetch, present, lambda row: row[1], None, 50, lambda row: row[0].chat_id
    )
    assert items == [] and cursor is None
    assert len(calls) == 5
    assert queries == [200] * 5

    async def sparse_present(rows):
        return {
            row[0].chat_id for row in rows if row[0].chat_id in {"0001", "0200", "0201"}
        }

    first, cursor = await collect_observed_page(
        fetch, sparse_present, lambda row: row[1], None, 2, lambda row: row[0].chat_id
    )
    second, cursor = await collect_observed_page(
        fetch, sparse_present, lambda row: row[1], cursor, 2, lambda row: row[0].chat_id
    )
    assert [row[0].chat_id for row in first] == ["0001", "0200"]
    assert [row[0].chat_id for row in second] == ["0201"]
    assert cursor is None


@pytest.mark.asyncio
@pytest.mark.parametrize("matches", [set(), {23, 24, 25, 48}])
async def test_observed_scan_budget_preserves_continuation(matches):
    calls = []

    async def fetch(cursor):
        position = int(cursor or 0)
        calls.append(position)
        return [position], str(position + 1) if position < 49 else None

    async def present(items):
        return matches.intersection(items)

    cursor, result = None, []
    while True:
        before = len(calls)
        page, cursor = await collect_observed_page(
            fetch, present, lambda item: str(item + 1), cursor, 2,
        )
        assert len(calls) - before <= 24
        result.extend(page)
        if before == 0:
            assert cursor == "24"
        if cursor is None:
            break
    assert result == sorted(matches)
