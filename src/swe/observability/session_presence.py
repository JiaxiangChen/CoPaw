# -*- coding: utf-8 -*-
"""Batch Run presence checks and stable pagination for session discovery."""

from __future__ import annotations

import base64
import binascii
import json
from typing import Any

from ..config.context import resolve_runtime_tenant_id
from .identity import same_tenant_scope


def session_identity(item: Any) -> tuple[str, str, str, str]:
    return item.tenant_id, item.agent_id, item.chat_id, item.session_id


def _text(value: Any) -> str:
    return (
        bytes(value).decode("utf-8") if isinstance(value, (bytes, bytearray)) else value
    )


async def batch_run_presence(store, service_unit: str, source: str, items):
    """Match projected Runs against the full Chat and Session ownership."""
    if not items:
        return set()
    keys = set()
    for item in items:
        tenant, agent, chat, session = session_identity(item)
        runtime_tenant = resolve_runtime_tenant_id(tenant, source)
        tenants = {tenant, runtime_tenant}
        if runtime_tenant and runtime_tenant != f"default_{source}":
            tenants.add(f"scope.v1.{runtime_tenant}")
        keys.update((t, agent, chat, session) for t in tenants if t)
    placeholders = ",".join(["(%s,%s,%s,%s)"] * len(keys))
    query = (
        "SELECT /*+ MAX_EXECUTION_TIME(5000) */ DISTINCT "
        "tenant_key,agent_key,chat_key,session_key "
        "FROM swe_agentobs_runs WHERE service_unit_key=%s AND source_key=%s "
        "AND (tenant_key,agent_key,chat_key,session_key) IN (" + placeholders + ")"
    )
    params = [service_unit.encode(), source.encode()]
    for key in sorted(keys):
        params.extend(value.encode() for value in key)
    async with store.connection.acquire() as session:
        rows = await session.fetch_all(query, tuple(params))
    found = set()
    for item in items:
        identity = session_identity(item)
        for row in rows:
            if same_tenant_scope(
                identity[0], _text(row["tenant_key"]), source
            ) and identity[1:] == tuple(
                _text(row[k]) for k in ("agent_key", "chat_key", "session_key")
            ):
                found.add(identity)
                break
    return found


async def collect_observed_page(
    fetch, present, anchor, cursor, limit, key=lambda item: item
):
    """Read candidates until a full page and one additional match are found."""
    matched = []
    while True:
        items, next_cursor = await fetch(cursor)
        available = await present(items)
        for item in items:
            if key(item) in available:
                matched.append(item)
                if len(matched) > limit:
                    return matched[:limit], anchor(matched[limit - 1])
        if next_cursor is None:
            return matched, None
        cursor = next_cursor


def encode_presence_cursor(cursor: str, only_observed: bool, binding: str) -> str:
    payload = {
        "v": 1,
        "only_observed": only_observed,
        "binding": binding,
        "cursor": cursor,
    }
    return base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode()
    ).decode()


def decode_presence_cursor(
    cursor: str | None, only_observed: bool, binding: str
) -> str | None:
    if cursor is None:
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        if not only_observed and (
            isinstance(payload, list)
            or (isinstance(payload, dict) and "scope" in payload)
        ):
            return cursor
        if (
            payload.get("v") != 1
            or payload.get("only_observed") is not only_observed
            or payload.get("binding") != binding
        ):
            raise ValueError
        value = payload["cursor"]
        if not isinstance(value, str) or len(value) > 2048:
            raise ValueError
        return value
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        UnicodeError,
        binascii.Error,
    ) as exc:
        raise ValueError("Invalid observation session cursor") from exc
