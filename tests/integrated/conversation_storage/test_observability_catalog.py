# -*- coding: utf-8 -*-
"""Source-wide observability catalog against the installed MySQL schema."""

import pytest

from swe.app.conversation_storage.observability_catalog import (
    list_source_chats,
)


@pytest.mark.asyncio
async def test_source_catalog_pages_equal_times_across_tenants(
    conversation_test_database,
):
    db = conversation_test_database
    for index, (tenant, source, agent) in enumerate(
        [
            ("a", "s", "default"),
            ("b", "s", "agent"),
            ("c", "other", "default"),
            ("b", "s", "agent"),
        ],
        1,
    ):
        await db.execute(
            "INSERT INTO swe_conversation_chats "
            "(service_unit_key,session_id,external_chat_key,external_session_key,"
            "registry_order,tenant_key,source_key,agent_key,user_key,channel_key,"
            "title,metadata_text,created_at,updated_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                "svc",
                index,
                f"chat-{index}",
                "same-session",
                index,
                tenant,
                source,
                agent,
                "user",
                "console",
                f"title {index}",
                "{}",
                "2026-12-01 00:00:00",
                "2026-12-01 00:00:00",
            ),
        )
    first, cursor = await list_source_chats(db, "svc", "s", limit=2)
    second, next_cursor = await list_source_chats(
        db,
        "svc",
        "s",
        limit=2,
        cursor=cursor,
    )
    assert [row["id"] for row in first + second] == [4, 2, 1]
    assert next_cursor is None
    matching, _ = await list_source_chats(
        db,
        "svc",
        "s",
        limit=10,
        session_id="same-session",
    )
    assert len(matching) == 3
