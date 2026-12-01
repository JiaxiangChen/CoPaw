# -*- coding: utf-8 -*-
"""Title-search paging and deployment switch."""

import base64
import hashlib
import json
import os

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


class ChatSearchPage(BaseModel):
    items: list[ChatSummary]
    next_cursor: str | None = None


def search_scope(query, user_id, source_id, agent_id, scope):
    data = json.dumps(
        [query, user_id, source_id, agent_id, scope], ensure_ascii=False
    )
    return hashlib.sha256(data.encode()).hexdigest()


def encode_cursor(scope, boundary):
    payload = json.dumps([scope, boundary], separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode()).decode()


def decode_cursor(cursor, scope):
    try:
        payload = json.loads(
            base64.b64decode(cursor, altchars=b"-_", validate=True)
        )
        if (
            not isinstance(payload, list)
            or len(payload) != 2
            or payload[0] != scope
        ):
            raise ValueError
        if not isinstance(payload[1], str) or len(payload[1]) > 2048:
            raise ValueError
        return payload[1]
    except (ValueError, TypeError, UnicodeError) as exc:
        raise ValueError("Invalid chat search cursor") from exc
