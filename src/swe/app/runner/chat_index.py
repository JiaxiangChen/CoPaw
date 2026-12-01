# -*- coding: utf-8 -*-
"""Best-effort indexing of newly committed visible chat text."""

from datetime import datetime, timezone
import logging

from swe.content.store import ChatDocument, ContentScope, get_content_store
from .chat_search import chat_search_enabled
from .hidden_context_injection import HIDDEN_CONTEXT_METADATA_KEY

logger = logging.getLogger(__name__)


def memory_messages(state):
    agent = state.get("agent", {}) if isinstance(state, dict) else {}
    memory = agent.get("memory", {}) if isinstance(agent, dict) else {}
    entries = memory.get("content", []) if isinstance(memory, dict) else []
    if not isinstance(entries, list):
        return []
    return [
        entry[0] if isinstance(entry, (list, tuple)) and entry else entry
        for entry in entries
    ]


def begin_capture(execution, request):
    if (
        not chat_search_enabled()
        or getattr(request, "channel", None) != "console"
        or getattr(request, "skip_history", False)
    ):
        return
    try:
        execution.chat_index_existing = {
            message.get("id")
            for message in memory_messages(execution.state)
            if isinstance(message, dict) and message.get("id")
        }
    except Exception:
        logger.warning("Failed to initialize chat indexing", exc_info=True)


def admitted(execution, turn_id, is_new):
    try:
        if is_new and hasattr(execution, "chat_index_existing"):
            turn = execution.state.get("turn_states", {}).get(turn_id, {})
            execution.chat_index_user = (
                turn_id,
                turn.get("message"),
                _turn_timestamp(turn.get("created_at"))
                or datetime.now(timezone.utc),
                _turn_timestamp(turn.get("search_index_at")),
                turn.get("search_revision", 1),
            )
    except Exception:
        logger.warning(
            "Failed to capture admitted chat message", exc_info=True
        )


def _turn_timestamp(value):
    if isinstance(value, str):
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result if result.tzinfo else result.replace(tzinfo=timezone.utc)
    return None


def index_message(
    owner,
    chat,
    message,
    message_key,
    occurred_at,
    index_at=None,
    revision=1,
):
    reservation = None
    try:
        if not chat_search_enabled():
            return
        if not isinstance(message, dict):
            message = message.to_dict()
        if not isinstance(message, dict):
            return
        scope = getattr(
            getattr(getattr(owner, "_chat_manager", None), "_repo", None),
            "scope",
            None,
        )
        if (
            scope is None
            or chat is None
            or getattr(chat, "channel", None) != "console"
        ):
            return
        role = message.get("role")
        if role not in {"user", "assistant"} or not message_key:
            return
        store = get_content_store()
        if store is None:
            return
        document = ChatDocument(
            ContentScope(
                scope.service_unit_id,
                scope.source_id,
                scope.tenant_id,
                scope.agent_id,
            ),
            str(chat.id),
            str(chat.user_id),
            str(message_key),
            role,
            occurred_at,
            index_at,
            revision,
        )
        reservation = store.reserve(document)
        if reservation is None:
            return
        content = message.get("content")
        metadata = message.get("metadata")
        marker = (
            metadata.get(HIDDEN_CONTEXT_METADATA_KEY)
            if isinstance(metadata, dict)
            else None
        )
        if (
            role == "user"
            and isinstance(marker, dict)
            and isinstance(marker.get("visible_text"), str)
            and isinstance(marker.get("suffix"), str)
        ):
            content = marker["visible_text"]
        blocks = (
            [content]
            if isinstance(content, str)
            else (
                [
                    block.get("text")
                    for block in content
                    if isinstance(block, dict)
                    and block.get("type", "text") == "text"
                ]
                if isinstance(content, list)
                else []
            )
        )
        parts = []
        for block in blocks:
            if not isinstance(block, str) or not block:
                continue
            # JSON escaping can expand a character to six ASCII bytes.
            if not reservation.grow(len(block) * 6 + 6):
                return
            parts.append(block)
        if parts or revision > 1:
            reservation.submit({"text": "\n".join(parts)})
        else:
            reservation.discard()
    except Exception:
        if reservation is not None:
            reservation.discard()
        logger.warning("Failed to index committed chat message", exc_info=True)


def index_admitted(owner, execution, chat):
    try:
        pending = getattr(execution, "chat_index_user", None)
        if pending:
            execution.chat_index_user = None
            message_key, message, occurred_at, index_at, revision = pending
            index_message(
                owner,
                chat,
                message,
                message_key,
                occurred_at,
                index_at,
                revision,
            )
    except Exception:
        logger.warning("Failed to index admitted chat message", exc_info=True)


def index_committed(owner, execution, chat):
    try:
        existing = getattr(execution, "chat_index_existing", None)
        if existing is None:
            return
        now = datetime.now(timezone.utc)
        for message in memory_messages(execution.state):
            if (
                not isinstance(message, dict)
                or message.get("role") != "assistant"
            ):
                continue
            message_id = message.get("id")
            if message_id and message_id not in existing:
                existing.add(message_id)
                index_message(owner, chat, message, message_id, now)
    except Exception:
        logger.warning(
            "Failed to index committed assistant messages", exc_info=True
        )


def index_stop_append(owner, runtime, message):
    try:
        index_message(
            owner,
            runtime.chat,
            message,
            message.id,
            datetime.now(timezone.utc),
        )
    except Exception:
        logger.warning("Failed to index stop append", exc_info=True)


async def index_existing_chat(owner, execution, request, session_id, user_id):
    """Index an admitted turn even if runtime setup later exits early."""
    try:
        if not getattr(execution, "chat_index_user", None):
            return
        manager = getattr(owner, "_chat_manager", None)
        if manager is None:
            return
        meta = getattr(request, "channel_meta", None) or {}
        chat_id = meta.get("chat_id")
        if chat_id:
            chat = await manager.get_chat(chat_id)
        else:
            chat = await manager.get_chat_by_session(
                session_id,
                "console",
                user_id,
            )
        if (
            chat is not None
            and chat.session_id == session_id
            and chat.user_id == user_id
            and chat.channel == "console"
        ):
            index_admitted(owner, execution, chat)
    except Exception:
        logger.warning("Failed to resolve chat for indexing", exc_info=True)
