# -*- coding: utf-8 -*-
"""Source-scoped, body-free Chat discovery for observability."""

import base64
import binascii
import json
import hashlib
from datetime import datetime, timezone

from .identity import identity_bytes


def _cursor_scope(
    service_unit_id,
    source_id,
    session_id,
    tenant_id,
    agent_id,
    title,
    updated_from,
    updated_to,
):
    values = [
        service_unit_id,
        source_id,
        session_id,
        tenant_id,
        agent_id,
        title,
        (
            updated_from.astimezone(timezone.utc).isoformat()
            if updated_from
            else None
        ),
        (
            updated_to.astimezone(timezone.utc).isoformat()
            if updated_to
            else None
        ),
    ]
    return hashlib.sha256(
        json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def _decode_cursor(cursor, scope, legacy_scope=None):
    try:
        value = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        if (
            value["scope"] != scope
            and (legacy_scope is None or value["scope"] != legacy_scope)
        ) or type(value["id"]) is not int:
            raise ValueError
        stamp = datetime.fromisoformat(value["updated_at"])
        if stamp.tzinfo is None or value["id"] < 1:
            raise ValueError
        return stamp.astimezone(timezone.utc).replace(tzinfo=None), value["id"]
    except (
        ValueError,
        TypeError,
        KeyError,
        UnicodeError,
        binascii.Error,
    ) as exc:
        raise ValueError("Invalid source session cursor") from exc


def encode_source_cursor(scope, row):
    """Create the directory cursor immediately after a specific Chat row."""
    stamp = row["updated_at"]
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    payload = {"scope": scope, "updated_at": stamp.isoformat(), "id": row["id"]}
    return base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode(),
    ).decode()


async def list_source_chats(
    db,
    service_unit_id,
    source_id,
    *,
    limit,
    cursor=None,
    session_id=None,
    tenant_id=None,
    agent_id=None,
    title=None,
    updated_from=None,
    updated_to=None,
):
    """Read one page using the directory's unique primary key as a tie-breaker."""
    if not 1 <= limit <= 200 or (cursor is not None and len(cursor) > 2048):
        raise ValueError("Invalid source session page")
    scope = _cursor_scope(
        service_unit_id,
        source_id,
        session_id,
        tenant_id,
        agent_id,
        title,
        updated_from,
        updated_to,
    )
    where = (
        "c.service_unit_key=%s AND c.source_key=%s AND c.deleted_at IS NULL"
        " AND COALESCE(CAST(JSON_UNQUOTE(JSON_EXTRACT(c.metadata_text, "
        "'$.session_kind')) AS BINARY), '') <> 'task'"
    )
    params = [
        identity_bytes(service_unit_id, 256),
        identity_bytes(source_id, 256),
    ]
    if session_id is not None:
        where += " AND c.external_session_key=%s"
        params.append(identity_bytes(session_id, 1024))
    if tenant_id is not None:
        where += " AND c.tenant_key=%s"
        params.append(identity_bytes(tenant_id, 256))
    if agent_id is not None:
        where += " AND c.agent_key=%s"
        params.append(identity_bytes(agent_id, 256))
    if title is not None:
        from ..runner.chat_search import title_pattern

        where += " AND LOWER(c.title) LIKE %s ESCAPE '!'"
        params.append(title_pattern(title))
    if updated_from is not None:
        where += " AND c.updated_at>=%s"
        params.append(
            updated_from.astimezone(timezone.utc).replace(tzinfo=None)
        )
    if updated_to is not None:
        where += " AND c.updated_at<=%s"
        params.append(updated_to.astimezone(timezone.utc).replace(tzinfo=None))
    if cursor:
        legacy = (
            [service_unit_id, source_id, session_id]
            if not any((tenant_id, agent_id, title, updated_from, updated_to))
            else None
        )
        stamp, key = _decode_cursor(cursor, scope, legacy)
        where += " AND (c.updated_at<%s OR (c.updated_at=%s AND c.id<%s))"
        params.extend([stamp, stamp, key])
    rows = await db.fetch_all(
        "SELECT c.id,c.tenant_key,c.agent_key,c.external_chat_key,"
        "c.external_session_key,c.title,c.updated_at,c.status "
        "FROM swe_conversation_chats c WHERE "
        + where
        + " ORDER BY c.updated_at DESC,c.id DESC LIMIT %s",
        (*params, limit + 1),
    )
    items = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        next_cursor = encode_source_cursor(scope, items[-1])
    return items, next_cursor


async def list_source_tenants(db, service_unit_id, source_id):
    from .metadata_catalog import ORDINARY_CHAT

    rows = await db.fetch_all(
        "SELECT DISTINCT c.tenant_key FROM swe_conversation_chats c "
        "WHERE c.service_unit_key=%s AND c.source_key=%s AND c.deleted_at IS NULL "
        f"AND {ORDINARY_CHAT} ORDER BY c.tenant_key",
        (identity_bytes(service_unit_id, 256), identity_bytes(source_id, 256)),
    )
    return [bytes(row["tenant_key"]).decode("utf-8") for row in rows]


