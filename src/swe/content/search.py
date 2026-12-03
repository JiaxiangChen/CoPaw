# -*- coding: utf-8 -*-
"""Search scoped, committed messages through the shared template."""

import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from html import unescape
import re

import httpx

from .store import ContentUnavailable

_HIGHLIGHT = re.compile(r"(<em>|</em>)")
SEARCH_DAYS = 30


def snippet(fragment):
    text = []
    ranges = []
    position = 0
    start = None
    for part in _HIGHLIGHT.split(fragment):
        if part == "<em>":
            start = position
        elif part == "</em>":
            if start is not None and start < position:
                ranges.append({"start": start, "end": position})
            start = None
        else:
            decoded = unescape(part)
            text.append(decoded)
            position += len(decoded.encode("utf-16-le")) // 2
    return {"text": "".join(text), "highlights": ranges}


async def search_messages(
    client,
    timeout,
    path,
    scope,
    user_id,
    query,
    offset,
    size,
):
    today = datetime.now(timezone.utc).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )
    identity = {
        "doc_kind": "chat_message",
        **asdict(scope),
        "user_id": user_id,
    }
    body = {
        "from": offset,
        "size": size,
        "_source": [*identity, "chat_id"],
        "query": {
            "bool": {
                "filter": [
                    *(
                        {"term": {key: value}}
                        for key, value in identity.items()
                    ),
                    {
                        "range": {
                            "partition_at": {
                                "gte": (
                                    today - timedelta(days=SEARCH_DAYS - 1)
                                ).isoformat(),
                                "lt": (today + timedelta(days=1)).isoformat(),
                            },
                        },
                    },
                ],
                "must": {"match_phrase": {"text": query}},
            },
        },
        "collapse": {"field": "chat_id"},
        "sort": ["_score", {"occurred_at": "desc"}, "chat_id", "message_key"],
        "highlight": {
            "encoder": "html",
            "fields": {
                "text": {"fragment_size": 150, "number_of_fragments": 1},
            },
        },
    }
    try:
        response = await asyncio.wait_for(
            client.post(
                path,
                json=body,
            ),
            timeout,
        )
        payload = response.raise_for_status().json()
        if payload["timed_out"] or payload["_shards"]["failed"]:
            raise ContentUnavailable
        hits = payload["hits"]["hits"]
        results = []
        for hit in hits:
            source = hit["_source"]
            if any(
                source.get(key) != value for key, value in identity.items()
            ):
                continue
            fragments = hit.get("highlight", {}).get("text", [])
            results.append(
                (
                    source["chat_id"],
                    snippet(fragments[0]) if fragments else None,
                ),
            )
        return results, len(hits)
    except (
        asyncio.TimeoutError,
        httpx.HTTPError,
        KeyError,
        TypeError,
        ValueError,
    ) as exc:
        raise ContentUnavailable from exc
