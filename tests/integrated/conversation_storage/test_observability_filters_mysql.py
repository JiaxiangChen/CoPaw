# -*- coding: utf-8 -*-
"""Combined observability filters against a dedicated MySQL schema."""

import os
from datetime import datetime, timezone, timedelta
from uuid import uuid4

import pytest

from swe.app.conversation_storage.observability_catalog import (
    list_source_chats,
    list_source_tenants,
)
from swe.database import DatabaseConfig, DatabaseConnection

pytestmark = pytest.mark.skipif(
    not os.getenv("SWE_TEST_DB_HOST"),
    reason="requires dedicated MySQL *_test schema",
)


@pytest.mark.asyncio
async def test_combined_source_filters_and_cursor_mysql():
    database = os.getenv("SWE_TEST_DB_NAME", "")
    if not database.endswith("_test"):
        raise RuntimeError("dedicated test schema required")
    db = DatabaseConnection(
        DatabaseConfig(
            host=os.environ["SWE_TEST_DB_HOST"],
            port=int(os.getenv("SWE_TEST_DB_PORT", "3306")),
            user=os.getenv("SWE_TEST_DB_USER", "root"),
            password=os.getenv("SWE_TEST_DB_PASSWORD", ""),
            database=database,
            min_connections=1,
            max_connections=2,
            time_zone="+00:00",
            ssl_disabled=True,
        )
    )
    await db.connect()
    unit = "test-" + uuid4().hex
    stamp = datetime(2026, 12, 1, 2, tzinfo=timezone.utc)
    try:
        rows = []
        for i, (tenant, source, agent, title, channel, session) in enumerate(
            [
                ("a", "s", "expert", "Price 100%_!", "console", "same"),
                ("a", "s", "expert", "Price 100%_!", "feishu", "same"),
                ("a", "s", "expert", "Price 100%_!", "dingtalk", "same"),
                ("b", "s", "expert", "Price 100%_!", "console", "same"),
                ("a", "other", "expert", "Price 100%_!", "console", "same"),
                ("a", "s", "default", "Price 100%_!", "console", "same"),
                ("a", "s", "expert", "Price 100xx", "console", "same"),
                ("task-only", "s", "expert", "task", "console", "same"),
            ],
            1,
        ):
            rows.append(
                (
                    unit,
                    i,
                    f"chat-{i}",
                    session,
                    i,
                    tenant,
                    source,
                    agent,
                    "user",
                    channel,
                    title,
                    (
                        '{"session_kind":"task"}'
                        if tenant == "task-only"
                        else "{}"
                    ),
                    stamp.replace(tzinfo=None),
                    stamp.replace(tzinfo=None),
                )
            )
        await db.execute_many(
            "INSERT INTO swe_conversation_chats (service_unit_key,session_id,external_chat_key,external_session_key,registry_order,tenant_key,source_key,agent_key,user_key,channel_key,title,metadata_text,created_at,updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            rows,
        )
        assert await list_source_tenants(db, unit, "s") == ["a", "b"]
        filters = dict(
            tenant_id="a",
            agent_id="expert",
            session_id="same",
            title="100%_!",
            updated_from=stamp.astimezone(timezone(timedelta(hours=8))),
            updated_to=stamp,
        )
        result = []
        cursor = None
        while True:
            page, cursor = await list_source_chats(
                db, unit, "s", limit=1, cursor=cursor, **filters
            )
            result.extend(row["external_chat_key"].decode() for row in page)
            if cursor is None:
                break
            with pytest.raises(ValueError):
                await list_source_chats(
                    db,
                    unit,
                    "s",
                    limit=1,
                    cursor=cursor,
                    **{**filters, "tenant_id": "b"},
                )
        assert result == ["chat-3", "chat-2", "chat-1"]
        empty, _ = await list_source_chats(
            db, unit, "s", limit=10, **{**filters, "session_id": "missing"}
        )
        assert empty == []
    finally:
        await db.execute(
            "DELETE FROM swe_conversation_chats WHERE service_unit_key=%s",
            (unit,),
        )
        await db.close()
