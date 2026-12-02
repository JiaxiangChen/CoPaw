# -*- coding: utf-8 -*-
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from swe.app.conversation_storage.observability_catalog import (
    list_source_chats,
)


@pytest.mark.asyncio
async def test_source_catalog_uses_directory_id_for_equal_timestamp_pages():
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    row = {
        "id": 9,
        "tenant_key": b"tenant-a",
        "agent_key": b"agent-a",
        "external_chat_key": b"chat",
        "external_session_key": b"session",
        "title": "title",
        "updated_at": now,
        "status": "idle",
    }
    db = SimpleNamespace(
        fetch_all=AsyncMock(side_effect=[[row, {**row, "id": 8}], []]),
    )
    items, cursor = await list_source_chats(db, "svc", "source", limit=1)
    assert items == [row]
    assert cursor
    await list_source_chats(db, "svc", "source", limit=1, cursor=cursor)
    sql, params = db.fetch_all.await_args.args
    assert "c.id<%s" in sql
    assert params[-2:] == (9, 2)
    with pytest.raises(ValueError):
        await list_source_chats(db, "svc", "other", limit=1, cursor=cursor)


@pytest.mark.asyncio
async def test_source_catalog_binds_session_filter_to_cursor():
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    row = {"id": 1, "updated_at": now}
    db = SimpleNamespace(fetch_all=AsyncMock(return_value=[row, row]))
    _, cursor = await list_source_chats(
        db,
        "svc",
        "source",
        limit=1,
        session_id="x",
    )
    with pytest.raises(ValueError):
        await list_source_chats(
            db,
            "svc",
            "source",
            limit=1,
            session_id="y",
            cursor=cursor,
        )
    sql, params = db.fetch_all.await_args.args
    assert "c.external_session_key=%s" in sql
    assert b"x" in params


@pytest.mark.asyncio
async def test_source_catalog_rejects_malformed_cursor():
    db = SimpleNamespace(fetch_all=AsyncMock())
    for cursor in ("!", "eyJzY29wZSI6W119", "e30="):
        with pytest.raises(ValueError):
            await list_source_chats(
                db,
                "svc",
                "source",
                limit=1,
                cursor=cursor,
            )
    db.fetch_all.assert_not_awaited()


@pytest.mark.asyncio
async def test_source_catalog_combines_filters_and_binds_cursor():
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    row = {"id": 1, "updated_at": now}
    db = SimpleNamespace(fetch_all=AsyncMock(return_value=[row, row]))
    options = dict(
        tenant_id="t",
        agent_id="a",
        session_id="s",
        title="100%_!",
        updated_from=now,
        updated_to=now,
    )
    _, cursor = await list_source_chats(
        db, "svc", "source", limit=1, **options
    )
    sql, params = db.fetch_all.await_args.args
    assert "c.tenant_key=%s" in sql and "c.agent_key=%s" in sql
    assert "LOWER(c.title) LIKE %s ESCAPE '!'" in sql
    assert "%100!%!_!!%" in params
    assert "c.updated_at>=%s" in sql and "c.updated_at<=%s" in sql
    for key in options:
        changed = {**options, key: None}
        with pytest.raises(ValueError):
            await list_source_chats(
                db, "svc", "source", limit=1, cursor=cursor, **changed
            )


@pytest.mark.asyncio
async def test_source_tenant_candidates_are_scoped():
    from swe.app.conversation_storage.observability_catalog import (
        list_source_tenants,
    )

    db = SimpleNamespace(
        fetch_all=AsyncMock(return_value=[{"tenant_key": b"tenant"}])
    )
    assert await list_source_tenants(db, "svc", "source") == ["tenant"]
    sql, params = db.fetch_all.await_args.args
    assert "service_unit_key=%s" in sql and "source_key=%s" in sql
    assert params == (b"svc", b"source")


@pytest.mark.asyncio
async def test_cursor_fits_api_limit_for_long_multilingual_filters():
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    db = SimpleNamespace(
        fetch_all=AsyncMock(
            return_value=[
                {"id": 1, "updated_at": now},
                {"id": 2, "updated_at": now},
            ]
        )
    )
    filters = dict(
        session_id="中" * 341,
        tenant_id="租" * 85,
        agent_id="代" * 85,
        title="查" * 1024,
    )
    _, cursor = await list_source_chats(
        db, "s" * 256, "x" * 256, limit=1, **filters
    )
    assert len(cursor) <= 2048
    await list_source_chats(
        db, "s" * 256, "x" * 256, limit=1, cursor=cursor, **filters
    )


@pytest.mark.asyncio
async def test_ticket01_cursor_remains_valid_only_without_added_filters():
    import base64
    import json

    payload = {
        "scope": ["svc", "source", "session"],
        "updated_at": "2026-12-01T00:00:00+00:00",
        "id": 1,
    }
    cursor = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    db = SimpleNamespace(fetch_all=AsyncMock(return_value=[]))
    await list_source_chats(
        db, "svc", "source", limit=1, cursor=cursor, session_id="session"
    )
    with pytest.raises(ValueError):
        await list_source_chats(
            db,
            "svc",
            "source",
            limit=1,
            cursor=cursor,
            session_id="session",
            title="different",
        )
