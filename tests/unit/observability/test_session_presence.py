from contextlib import asynccontextmanager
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
