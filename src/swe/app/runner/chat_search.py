# -*- coding: utf-8 -*-
"""Scoped conversation search, paging, and deployment switch."""

from dataclasses import astuple
import base64
import hashlib
import json
import os

from swe.content.store import (
    ContentScope,
    ContentUnavailable,
    get_content_store,
)

from pydantic import BaseModel

from .chat_summary import ChatSummary


def chat_search_enabled():
    return os.environ.get(
        "SWE_CHAT_SEARCH_ENABLED", "false"
    ).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


class Highlight(BaseModel):
    start: int
    end: int


class SearchSnippet(BaseModel):
    text: str
    highlights: list[Highlight]


class ChatSearchItem(ChatSummary):
    snippet: SearchSnippet | None = None


class ChatSearchPage(BaseModel):
    items: list[ChatSummary | ChatSearchItem]
    next_cursor: str | None = None
    content_unavailable: bool = False


def title_pattern(query):
    escaped = (
        query.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_")
    )
    return "%" + escaped + "%"


def search_content_scope(workspace, source_id, agent_id):
    from ..conversation_storage.runtime import resolved_scope
    from ...observability.identity import service_unit_id

    try:
        scope = resolved_scope(workspace, service_unit_id=service_unit_id())
    except ValueError:
        return None
    if source_id not in (None, scope.source_id) or agent_id not in (
        None,
        scope.agent_id,
    ):
        return None
    return ContentScope(
        scope.service_unit_id, scope.source_id, scope.tenant_id, scope.agent_id
    )


async def search_page(
    manager, workspace, *, query, user_id, source_id, agent_id, limit, cursor
):
    if not query:
        return await manager.search_titles(
            query=query,
            user_id=user_id,
            source_id=source_id,
            agent_id=agent_id,
            limit=limit,
            cursor=cursor,
        )
    scope = search_content_scope(workspace, source_id, agent_id)
    binding = search_scope(
        query, user_id, source_id, agent_id, astuple(scope) if scope else None
    )
    content_page = bool(cursor and cursor.startswith("body."))
    offset = 0
    page = ChatSearchPage(items=[])
    if content_page:
        boundary, offset = decode_cursor(cursor[5:], binding)
        if boundary != "body":
            raise ValueError("Invalid chat search cursor")
    else:
        page = await manager.search_titles(
            query=query,
            user_id=user_id,
            source_id=source_id,
            agent_id=agent_id,
            limit=limit,
            cursor=cursor,
        )
        if page.next_cursor:
            return page

    store = get_content_store() if scope is not None else None
    if store is None:
        return page.model_copy(update={"content_unavailable": True})

    size = min(limit - len(page.items), MAX_SEARCH_RESULTS - offset)
    # Continue with body results after a full title page.
    if not size:
        if offset < MAX_SEARCH_RESULTS:
            page.next_cursor = "body." + encode_cursor(binding, "body", 0)
        return page
    try:
        candidates, consumed = await store.search_messages(
            scope, user_id, query, offset, size
        )
    except ContentUnavailable:
        return page.model_copy(
            update={
                "content_unavailable": True,
                "next_cursor": (
                    cursor
                    if content_page
                    else "body." + encode_cursor(binding, "body", 0)
                ),
            }
        )

    summaries = await manager.search_content_chats(
        [chat_id for chat_id, _ in candidates],
        query=query,
        user_id=user_id,
        source_id=scope.source_id,
        agent_id=scope.agent_id,
    )
    by_id = {summary.id: summary for summary in summaries}
    page.items.extend(
        ChatSearchItem(**by_id[chat_id].model_dump(), snippet=snippet)
        for chat_id, snippet in candidates
        if chat_id in by_id
    )
    offset += consumed
    if consumed == size and offset < MAX_SEARCH_RESULTS:
        page.next_cursor = "body." + encode_cursor(binding, "body", offset)
    return page


def search_scope(query, user_id, source_id, agent_id, scope):
    data = json.dumps(
        [query, user_id, source_id, agent_id, scope], ensure_ascii=False
    )
    return hashlib.sha256(data.encode()).hexdigest()


MAX_SEARCH_RESULTS = 1000


def encode_cursor(scope, boundary, consumed):
    payload = json.dumps([scope, boundary, consumed], separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode()).decode()


def decode_cursor(cursor, scope):
    try:
        payload = json.loads(
            base64.b64decode(cursor, altchars=b"-_", validate=True)
        )
        if (
            not isinstance(payload, list)
            or len(payload) != 3
            or payload[0] != scope
        ):
            raise ValueError
        if not isinstance(payload[1], str) or len(payload[1]) > 2048:
            raise ValueError
        if (
            type(payload[2]) is not int
            or not 0 <= payload[2] <= MAX_SEARCH_RESULTS
            or (payload[2] == 0 and payload[1] != "body")
        ):
            raise ValueError
        return payload[1], payload[2]
    except (ValueError, TypeError, UnicodeError) as exc:
        raise ValueError("Invalid chat search cursor") from exc
