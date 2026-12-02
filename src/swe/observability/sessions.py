# -*- coding: utf-8 -*-
"""会话列表与会话诊断时间线的授权只读查询。

会话列表来自当前工作区已授权的 Chat Record；时间线以实际启用的会话存储中
已留存的 Answer Turn 为业务基准，按 Chat、Session 与用户问题消息 ID 精确关联
独立观测 Run。业务结果、观测状态与异常标记分开投影，观测存储不可用时明确返回
``unavailable``，不把缺失日志推断成业务失败。
"""

from __future__ import annotations

import base64
import hashlib
import json
from bisect import bisect_right
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from ..app.conversation_storage.runtime import resolved_scope
from ..app.runner.chat_summary import validate_summary_page
from ..app.runner.repo.base import BaseChatRepository
from ..app.runner.turn_ledger import turn_summaries as _turn_records
from .diagnostics import POLICY_FLAG, _classify_spans, decode_diagnostics
from .identity import service_unit_id
from .query import (
    _authorized_sources,
    _require_observability_reader,
)
from .store import ObservabilityStore
from .session_presence import (
    batch_run_presence,
    collect_observed_page,
    decode_presence_cursor,
    encode_presence_cursor,
    session_identity,
)

router = APIRouter(
    prefix="/agent-observability/sessions",
    tags=["agent-observability"],
)
_MAX_PAGE_SIZE = 200
_RUN_BATCH_SIZE = 500
_MAX_ANOMALY_DIAGNOSTICS = 20_000
_MAX_TURN_ANOMALY_NODES = 10
_USER_STOP_TURN_STATUSES = frozenset(
    {"cancelled", "interrupted", "stopped"},
)
_BUSINESS_STATUS = {
    "completed": "succeeded",
    "failed": "failed",
    "timed_out": "timed_out",
    "rejected": "rejected",
    "stopped": "cancelled",
    "cancelled": "cancelled",
    "interrupted": "cancelled",
    "admitted": "running",
}


class SessionItem(BaseModel):
    chat_id: str
    session_id: str
    title: str
    tenant_id: str = ""
    agent_id: str
    source_id: str
    updated_at: datetime
    status: str
    observation_status: str = "unknown"


class SessionListResponse(BaseModel):
    items: list[SessionItem]
    next_cursor: str | None
    history_total: int | None
    generated_at: datetime


class TurnRun(BaseModel):
    obs_run_id: str
    status: str | None
    quality: str | None
    capture_enabled: bool
    started_at: datetime | None
    ended_at: datetime | None
    error_span_count: int | None
    anomalies: list[str]


class AnomalyNode(BaseModel):
    kind: str
    name: str
    duration_us: int | None
    obs_run_id: str
    attempt_id: str
    span_id: str


class TurnItem(BaseModel):
    question_id: str
    order: int
    business_status: str
    turn_status: str
    observation_status: str
    question_preview: str | None
    created_at: str | None
    runs: list[TurnRun]
    anomalies: list[str]
    anomaly_nodes: list[AnomalyNode]
    policy_blocked: bool
    user_stopped: bool
    has_anomaly: bool
    previous_question_id: str | None
    next_question_id: str | None


class TurnPageResponse(BaseModel):
    chat: SessionItem
    observation_status: str
    diagnostics_status: str
    items: list[TurnItem]
    next_cursor: str | None
    total_turn_count: int | None
    filtered_turn_count: int | None
    has_anomaly_filter: bool
    unlinked_run_count: int | None
    coverage_status: str | None = None
    generated_at: datetime


class UnlinkedRun(BaseModel):
    obs_run_id: str
    status: str | None
    quality: str | None
    capture_enabled: bool
    started_at: datetime | None
    ended_at: datetime | None
    session_id: str | None
    question_id: str | None
    reason: str


class UnlinkedRunsResponse(BaseModel):
    next_cursor: str | None = None
    chat: SessionItem
    observation_status: str
    items: list[UnlinkedRun]
    has_more: bool
    generated_at: datetime


def _session_item(chat: Any, scope: Any) -> SessionItem:
    return SessionItem(
        chat_id=str(chat.id),
        session_id=str(chat.session_id),
        title=str(chat.name or ""),
        tenant_id=str(scope.tenant_id),
        agent_id=str(scope.agent_id),
        source_id=str(scope.source_id),
        updated_at=chat.updated_at,
        status=str(chat.status or ""),
    )


async def _session_scope(
    request: Request,
    agent_id: str | None = None,
    tenant_id: str | None = None,
) -> tuple[Any, Any]:
    """解析并校验当前工作区，返回工作区与受信会话作用域。"""
    _require_observability_reader(request)
    sources = _authorized_sources(request, None)
    from ..app.runner.api import get_workspace

    if tenant_id is not None:
        from ..config.context import (
            resolve_runtime_tenant_id,
            is_valid_identity_value,
            tenant_context,
        )

        if not is_valid_identity_value(tenant_id) or not agent_id:
            raise HTTPException(status_code=400, detail="Invalid target scope")
        try:
            with tenant_context(tenant_id=tenant_id, source_id=sources[0]):
                workspace = (
                    await request.app.state.multi_agent_manager.get_agent(
                        agent_id,
                        tenant_id=resolve_runtime_tenant_id(tenant_id, sources[0]),
                    )
                )
        except Exception as exc:
            raise HTTPException(
                status_code=404,
                detail="Chat not found",
            ) from exc
    else:
        workspace = await get_workspace(
            request,
            agent_id=agent_id or "default",
        )
    try:
        scope = resolved_scope(workspace, service_unit_id=service_unit_id())
    except ValueError as exc:
        raise HTTPException(
            status_code=503,
            detail="Conversation storage scope unavailable",
        ) from exc
    if (
        scope.source_id not in sources
        or (tenant_id is not None and scope.tenant_id != tenant_id)
        or (agent_id is not None and scope.agent_id != agent_id)
    ):
        raise HTTPException(status_code=403, detail="Source scope denied")
    return workspace, scope


def _chat_manager(workspace: Any) -> Any:
    manager = getattr(workspace, "chat_manager", None)
    if manager is None:
        raise HTTPException(
            status_code=503,
            detail="Conversation storage unavailable",
        )
    return manager


async def _authorized_chat(workspace: Any, scope: Any, chat_id: str) -> Any:
    manager = _chat_manager(workspace)
    try:
        chat = await manager.get_chat(chat_id)
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="Conversation storage unavailable",
        ) from exc
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    meta = chat.meta if isinstance(chat.meta, dict) else {}
    chat_source = meta.get("source_id")
    if (
        isinstance(chat_source, str)
        and chat_source
        and chat_source != scope.source_id
    ):
        raise HTTPException(status_code=404, detail="Chat not found")
    chat_agent = meta.get("agent_id")
    if (
        isinstance(chat_agent, str)
        and chat_agent
        and chat_agent != scope.agent_id
    ):
        raise HTTPException(status_code=404, detail="Chat not found")
    return chat


@router.get("", response_model=SessionListResponse)
async def list_sessions(
    request: Request,
    session_id: str | None = Query(None, max_length=1024),
    tenant_id: str | None = Query(None, min_length=1, max_length=256),
    agent_id: str | None = Query(None, min_length=1, max_length=256),
    title: str | None = Query(None, max_length=1024),
    updated_from: datetime | None = Query(None),
    updated_to: datetime | None = Query(None),
    cursor: str | None = Query(None, max_length=4096),
    limit: int = Query(50, ge=1, le=_MAX_PAGE_SIZE),
    only_observed: bool = Query(False),
) -> SessionListResponse:
    """List Chats and report whether each has a queryable projected Run."""
    from ..app.conversation_storage import runtime
    from ..app.conversation_storage.metadata_catalog import _text, _utc
    from ..app.conversation_storage.observability_catalog import (
        _cursor_scope,
        encode_source_cursor,
        list_source_chats,
    )

    tenant_id = tenant_id if isinstance(tenant_id, str) else None
    agent_id = agent_id if isinstance(agent_id, str) else None
    title = title if isinstance(title, str) and title else None
    updated_from = updated_from if isinstance(updated_from, datetime) else None
    updated_to = updated_to if isinstance(updated_to, datetime) else None
    if any(
        value is not None and value.utcoffset() is None
        for value in (updated_from, updated_to)
    ) or (updated_from and updated_to and updated_from > updated_to):
        raise HTTPException(
            status_code=400, detail="Invalid update time range"
        )
    only_observed = only_observed is True
    _require_observability_reader(request)
    store = _run_store(request)
    sources = _authorized_sources(request, None)
    filter_binding = hashlib.sha256(
        json.dumps(
            [
                service_unit_id(),
                sources[0],
                getattr(request.state, "effective_tenant_id", None),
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
            ],
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
    ).hexdigest()
    try:
        directory_cursor = decode_presence_cursor(
            cursor, only_observed, filter_binding
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if only_observed and store is None:
        raise HTTPException(
            status_code=503, detail="Observation filter unavailable"
        )

    if runtime.storage_authority() == runtime.METADATA_AUTHORITY:
        source = sources[0]
        unit = service_unit_id()
        if runtime._metadata_database is None:
            raise HTTPException(
                status_code=503, detail="Conversation storage unavailable"
            )

        def item_for(row):
            return SessionItem(
                chat_id=_text(row["external_chat_key"]),
                session_id=_text(row["external_session_key"]),
                title=row["title"] or "",
                tenant_id=_text(row["tenant_key"]),
                agent_id=_text(row["agent_key"]),
                source_id=source,
                updated_at=_utc(row["updated_at"]),
                status=row["status"] or "",
            )

        async def fetch(at):
            return await list_source_chats(
                runtime._metadata_database,
                unit,
                source,
                limit=200 if only_observed else limit,
                cursor=at,
                session_id=session_id,
                tenant_id=tenant_id,
                agent_id=agent_id,
                title=title,
                updated_from=updated_from,
                updated_to=updated_to,
            )

        async def present(rows):
            return await batch_run_presence(
                store, unit, source, [item_for(row) for row in rows]
            )

        def anchor(row):
            return encode_source_cursor(
                _cursor_scope(
                    unit,
                    source,
                    session_id,
                    tenant_id,
                    agent_id,
                    title,
                    updated_from,
                    updated_to,
                ),
                row,
            )

        def key(row):
            return session_identity(item_for(row))
        try:
            if only_observed:
                rows, next_cursor = await collect_observed_page(
                    fetch,
                    present,
                    anchor,
                    directory_cursor,
                    limit,
                    key,
                )
                items = [
                    item_for(row).model_copy(
                        update={"observation_status": "available"}
                    )
                    for row in rows
                ]
            else:
                rows, next_cursor = await fetch(directory_cursor)
                items = [item_for(row) for row in rows]
                await _apply_presence(items, store, unit, source)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            detail = (
                "Observation filter unavailable"
                if only_observed
                else "Conversation storage unavailable"
            )
            raise HTTPException(status_code=503, detail=detail) from exc
        return SessionListResponse(
            items=items,
            next_cursor=(
                encode_presence_cursor(
                    next_cursor, only_observed, filter_binding
                )
                if next_cursor
                else None
            ),
            history_total=None,
            generated_at=datetime.now(timezone.utc),
        )
    workspace, scope = await _session_scope(request)
    manager = _chat_manager(workspace)
    try:
        validate_summary_page(limit, directory_cursor)

        has_filters = any((tenant_id, agent_id, title, updated_from, updated_to))

        async def fetch_legacy(at):
            return await _legacy_observed_candidates(
                manager,
                scope,
                session_id,
                tenant_id,
                agent_id,
                title,
                updated_from,
                updated_to,
                at,
            )

        async def present_legacy(rows):
            return await batch_run_presence(
                store,
                scope.service_unit_id,
                scope.source_id,
                [item for item, _ in rows],
            )

        if only_observed:
            rows, next_cursor = await collect_observed_page(
                fetch_legacy,
                present_legacy,
                lambda row: row[1],
                directory_cursor,
                limit,
                lambda row: session_identity(row[0]),
            )
            items = [
                item.model_copy(update={"observation_status": "available"})
                for item, _ in rows
            ]
            history_total = None
        elif has_filters:
            page = await _filtered_local_sessions(
                manager,
                scope,
                session_id,
                tenant_id,
                agent_id,
                title,
                updated_from,
                updated_to,
                directory_cursor,
                limit,
            )
            items = page.items
            await _apply_presence(
                items, store, scope.service_unit_id, scope.source_id
            )
            next_cursor, history_total = page.next_cursor, page.history_total
        else:
            page = await manager.list_summaries(
                page_size=limit,
                cursor=directory_cursor,
                session_id=session_id,
                include_history_total=True,
                history_only=True,
                source_id=scope.source_id,
                agent_id=scope.agent_id,
            )
            items = [_session_item(item, scope) for item in page.items]
            await _apply_presence(
                items, store, scope.service_unit_id, scope.source_id
            )
            next_cursor, history_total = page.next_cursor, page.history_total
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        detail = (
            "Observation filter unavailable"
            if only_observed
            else "Conversation storage unavailable"
        )
        raise HTTPException(status_code=503, detail=detail) from exc
    return SessionListResponse(
        items=items,
        next_cursor=(
            encode_presence_cursor(next_cursor, only_observed, filter_binding)
            if next_cursor
            else None
        ),
        history_total=history_total,
        generated_at=datetime.now(timezone.utc),
    )


async def _apply_presence(items, store, unit, source):
    if store is None:
        return
    try:
        found = await batch_run_presence(store, unit, source, items)
    except Exception:
        return
    for item in items:
        item.observation_status = (
            "available" if session_identity(item) in found else "absent"
        )


async def _legacy_observed_candidates(
    manager,
    scope,
    session_id,
    tenant_id,
    agent_id,
    title,
    updated_from,
    updated_to,
    cursor,
):
    page = await manager.list_summaries(
        page_size=200,
        cursor=cursor,
        session_id=session_id,
        history_only=True,
        source_id=scope.source_id,
        agent_id=scope.agent_id,
    )
    rows = []
    for chat in page.items:
        stamp, chat_id = BaseChatRepository._recency_sort_key(chat)
        if (tenant_id and tenant_id != scope.tenant_id) or (
            agent_id and agent_id != scope.agent_id
        ):
            continue
        if title and title.lower() not in (chat.name or "").lower():
            continue
        if (updated_from and stamp < updated_from) or (
            updated_to and stamp > updated_to
        ):
            continue
        rows.append(
            (
                _session_item(chat, scope),
                BaseChatRepository._encode_cursor((stamp, chat_id)),
            )
        )
    return rows, page.next_cursor


async def _filtered_local_sessions(
    manager,
    scope,
    session_id,
    tenant_id,
    agent_id,
    title,
    updated_from,
    updated_to,
    cursor,
    limit,
):
    filters = [
        scope.service_unit_id,
        scope.source_id,
        scope.tenant_id,
        scope.agent_id,
        session_id,
        tenant_id,
        agent_id,
        title,
        updated_from.isoformat() if updated_from else None,
        updated_to.isoformat() if updated_to else None,
    ]
    filters = hashlib.sha256(
        json.dumps(filters, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    boundary = None
    if cursor:
        try:
            payload = json.loads(
                base64.urlsafe_b64decode(cursor.encode()).decode()
            )
            if payload["scope"] != filters:
                raise ValueError
            boundary = (datetime.fromisoformat(payload["time"]), payload["id"])
            if boundary[0].utcoffset() is None or not isinstance(
                boundary[1], str
            ):
                raise ValueError
        except Exception as exc:
            raise HTTPException(
                status_code=400, detail="Invalid session cursor"
            ) from exc
    items = []
    next_page = None
    try:
        while True:
            page = await manager.list_summaries(
                page_size=200,
                cursor=next_page,
                session_id=session_id,
                history_only=True,
                source_id=scope.source_id,
                agent_id=scope.agent_id,
            )
            for chat in page.items:
                stamp = chat.updated_at
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                if (tenant_id and tenant_id != scope.tenant_id) or (
                    agent_id and agent_id != scope.agent_id
                ):
                    continue
                if title and title.lower() not in (chat.name or "").lower():
                    continue
                if (updated_from and stamp < updated_from) or (
                    updated_to and stamp > updated_to
                ):
                    continue
                if boundary and (stamp, str(chat.id)) >= boundary:
                    continue
                items.append(_session_item(chat, scope))
                if len(items) > limit:
                    break
            if len(items) > limit or not page.next_cursor:
                break
            next_page = page.next_cursor
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="Conversation storage unavailable"
        ) from exc
    next_cursor = None
    if len(items) > limit:
        last = items[limit - 1]
        next_cursor = base64.urlsafe_b64encode(
            json.dumps(
                {
                    "scope": filters,
                    "time": last.updated_at.isoformat(),
                    "id": last.chat_id,
                },
                separators=(",", ":"),
            ).encode()
        ).decode()
    return SessionListResponse(
        items=items[:limit],
        next_cursor=next_cursor,
        history_total=None,
        generated_at=datetime.now(timezone.utc),
    )


@router.get("/tenants")
async def session_tenants(request: Request) -> dict[str, list[str]]:
    from ..app.conversation_storage import runtime
    from ..app.conversation_storage.observability_catalog import (
        list_source_tenants,
    )

    _require_observability_reader(request)
    source = _authorized_sources(request, None)[0]
    if runtime.storage_authority() != runtime.METADATA_AUTHORITY:
        _, scope = await _session_scope(request)
        return {"items": [scope.tenant_id]}
    try:
        if runtime._metadata_database is None:
            raise RuntimeError("Conversation metadata unavailable")
        return {
            "items": await list_source_tenants(
                runtime._metadata_database, service_unit_id(), source
            )
        }
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail="Conversation storage unavailable"
        ) from exc


async def _load_turns(workspace: Any, chat: Any) -> list[dict[str, Any]]:
    session = getattr(getattr(workspace, "runner", None), "session", None)
    if session is None:
        raise HTTPException(
            status_code=503,
            detail="Conversation storage unavailable",
        )
    reader = getattr(session, "get_persisted_session_state_dict", None)
    try:
        summaries = getattr(session, "get_turn_summaries", None)
        if summaries is not None:
            return await summaries(chat.session_id, chat.user_id, chat.id)
        state = (
            await reader(chat.session_id, chat.user_id)
            if reader is not None
            else await session.get_session_state_dict(
                chat.session_id,
                chat.user_id,
            )
        )
        if isinstance(state, dict) and state.get("schema_version") == 3:
            state = await session.materialize_turn_states(
                chat.session_id,
                chat.user_id,
                state,
                chat.id,
            )
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="Conversation storage unavailable",
        ) from exc
    return _turn_records(state, chat.id)


def _run_key(run: dict[str, Any]) -> str:
    value = run.get("root_question_key")
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value if isinstance(value, str) else ""


def _run_session(run: dict[str, Any]) -> str:
    value = run.get("session_key")
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value if isinstance(value, str) else ""


def _run_store(request: Request) -> ObservabilityStore | None:
    store = getattr(request.app.state, "agent_observability_store", None)
    return store if isinstance(store, ObservabilityStore) else None


def _run_scope(scope: Any, chat: Any) -> dict[str, str]:
    return {
        "service_unit_id": scope.service_unit_id,
        "tenant_id": scope.tenant_id,
        "source_id": scope.source_id,
        "agent_id": scope.agent_id,
        "chat_key": str(chat.id),
    }


async def _run_batches(store, run_scope, *, after=None, **filters):
    while True:
        rows = await store.session_runs(
            **run_scope,
            **filters,
            after=after,
            limit=_RUN_BATCH_SIZE,
        )
        yield rows[:_RUN_BATCH_SIZE]
        if len(rows) <= _RUN_BATCH_SIZE:
            return
        last = rows[_RUN_BATCH_SIZE - 1]
        after = last["started_at"], last["run_id"]


async def _session_coverage(store, run_scope, chat, turns):
    totals = {turn["question_id"]: [0, 0] for turn in turns}
    unlinked = 0
    for row in await store.session_runs(**run_scope, summarize=True):
        question_id = _run_key(row)
        if (
            not question_id
            or question_id not in totals
            or _run_session(row) not in ("", chat.session_id)
        ):
            unlinked += int(row["run_count"])
        else:
            coverage = totals[question_id]
            coverage[0] += int(row["captured_count"] or 0)
            coverage[1] += int(row["pending_count"] or 0)
    partial = any(
        turn["capture_disabled"]
        or not totals[turn["question_id"]][0]
        or totals[turn["question_id"]][1] > 0
        for turn in turns
    )
    return unlinked, "partial" if partial else "available"


async def _anomalous_questions(store, run_scope, chat, turns):
    questions = {turn["question_id"] for turn in turns}
    matched = set()
    remaining = _MAX_ANOMALY_DIAGNOSTICS
    incomplete = False
    async for batch in _run_batches(
        store,
        run_scope,
        session_key=chat.session_id,
        diagnostics_only=True,
    ):
        linked = {
            row["run_id"]: _run_key(row)
            for row in batch
            if _run_key(row) in questions
        }
        matched.update(
            linked[row["run_id"]]
            for row in batch
            if row["run_id"] in linked
            and row.get("status") in {"failed", "timed_out"}
        )
        matched.update(
            linked[row["run_id"]]
            for row in batch
            if row["run_id"] in linked
            and (row.get("diagnostic_flags") or 0) > POLICY_FLAG
        )
        pending = [
            row["run_id"]
            for row in batch
            if row["run_id"] in linked
            and row.get("diagnostic_flags") is None
            and _run_key(row) not in matched
        ]
        if not pending:
            continue
        spans, truncated = await store.session_span_diagnostics(
            run_ids=pending,
            limit=remaining,
        )
        incomplete |= truncated
        remaining -= len(spans)
        matched.update(
            linked[row["run_id"]]
            for row in spans
            if row["run_id"] in linked and _classify_spans([row])[0]
        )
    return matched, incomplete


async def _page_runs(store, run_scope, chat, turns):
    runs = []
    if turns:
        async for batch in _run_batches(
            store,
            run_scope,
            session_key=chat.session_id,
            question_ids=[turn["question_id"] for turn in turns],
        ):
            runs.extend(batch)
    return _link_runs(turns, runs, chat.session_id)[0]


def _unlinked_reason(run, questions, session_id):
    question_id = _run_key(run)
    if not question_id:
        return "missing_question_identity"
    if question_id not in questions:
        return "unmatched_question"
    if _run_session(run) not in ("", session_id):
        return "session_mismatch"
    return None


def _link_runs(
    turns: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    session_id: str,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    by_question = {turn["question_id"]: [] for turn in turns}
    unlinked = []
    for run in runs:
        question_id = _run_key(run)
        reason = _unlinked_reason(run, by_question, session_id)
        if reason is not None:
            unlinked.append({**run, "_reason": reason})
            continue
        by_question[question_id].append(run)
    for items in by_question.values():
        items.sort(
            key=lambda item: (
                item.get("started_at") or datetime.min,
                item["run_id"],
            ),
        )
    return by_question, unlinked


def _observation_status(
    turn: dict[str, Any],
    linked: list[dict[str, Any]],
    observation_available: bool,
    pending_runs: set[str] | None = None,
) -> str:
    if turn["capture_disabled"] and not linked:
        return "capture_disabled"
    if not observation_available or not linked:
        return "unknown"
    states = set()
    for run in linked:
        capture = run.get("capture_enabled")
        if capture in (False, 0):
            states.add("capture_disabled")
        elif capture not in (True, 1):
            states.add("unknown")
        elif run.get("ended_at") is not None:
            states.add("linked")
        elif _BUSINESS_STATUS.get(turn["status"]) == "running":
            states.add("running")
        elif _BUSINESS_STATUS.get(turn["status"]) in {
            "succeeded", "failed", "timed_out", "rejected", "cancelled",
        }:
            states.add(
                "projection_pending"
                if pending_runs and run.get("run_id") in pending_runs
                else "terminal_unobserved"
            )
        else:
            states.add("unknown")
    if turn["capture_disabled"]:
        states.add("capture_disabled")
    return states.pop() if len(states) == 1 else "partial"


def _turn_projection(
    turn: dict[str, Any],
    linked: list[dict[str, Any]],
    spans_by_run: dict[str, list[dict[str, Any]]],
    observation_available: bool,
    *,
    pending_runs: set[str] | None = None,
    previous_id: str | None,
    next_id: str | None,
) -> dict[str, Any]:
    business_status = _BUSINESS_STATUS.get(turn["status"], "unknown")
    anomalies: list[str] = []
    policy_blocked = False
    if business_status in {"failed", "timed_out"}:
        anomalies.append("business_failed")
    run_items = []
    anomaly_nodes = []
    for run in linked:
        for span in spans_by_run.get(str(run.get("run_id")), []):
            kinds, _ = _classify_spans([span])
            if kinds and span.get("attempt_id") and span.get("span_id"):
                anomaly_nodes.append(
                    {
                        "kind": kinds[0],
                        "name": span.get("name")
                        or span.get("operation")
                        or span.get("span_type")
                        or "Span",
                        "duration_us": span.get("duration_us"),
                        "obs_run_id": run["run_id"],
                        "attempt_id": span["attempt_id"],
                        "span_id": span["span_id"],
                    }
                )
        flags = run.get("diagnostic_flags")
        run_anomalies, run_policy = (
            _classify_spans(spans_by_run.get(str(run.get("run_id")), []))
            if flags is None
            else decode_diagnostics(flags)
        )
        policy_blocked = policy_blocked or run_policy
        if run.get("status") in {"failed", "timed_out"}:
            run_anomalies.append("run_failed")
        run_anomalies = list(dict.fromkeys(run_anomalies))
        anomalies.extend(run_anomalies)
        run_items.append(
            {
                "obs_run_id": run["run_id"],
                "status": run.get("status"),
                "quality": run.get("quality"),
                "capture_enabled": run.get("capture_enabled") in (True, 1),
                "started_at": run.get("started_at"),
                "ended_at": run.get("ended_at"),
                "error_span_count": run.get("error_span_count"),
                "anomalies": run_anomalies,
            },
        )
    anomalies = list(dict.fromkeys(anomalies))
    user_stopped = turn["status"] in _USER_STOP_TURN_STATUSES
    return {
        "question_id": turn["question_id"],
        "order": turn["order"],
        "business_status": business_status,
        "turn_status": turn["status"],
        "observation_status": _observation_status(
            turn,
            linked,
            observation_available,
            pending_runs,
        ),
        "question_preview": turn["question_preview"],
        "created_at": turn["created_at"],
        "runs": run_items,
        "anomalies": anomalies,
        "anomaly_nodes": anomaly_nodes[:_MAX_TURN_ANOMALY_NODES],
        "policy_blocked": policy_blocked,
        "user_stopped": user_stopped,
        "has_anomaly": bool(
            anomalies or business_status in {"failed", "timed_out"},
        ),
        "previous_question_id": previous_id,
        "next_question_id": next_id,
    }


def _turn_position(turn: dict[str, Any]) -> tuple[int, str, str]:
    return turn["order"], turn["created_at"] or "", turn["question_id"]


def _encode_session_cursor(kind, run_scope, position, *, anomaly=False):
    body = json.dumps(
        {
            "v": 2,
            "kind": kind,
            "scope": run_scope,
            "anomaly": anomaly,
            "position": position,
        },
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(body).decode().rstrip("=")


def _decode_session_cursor(cursor, kind, run_scope, *, anomaly=False):
    try:
        body = base64.b64decode(
            cursor + "=" * (-len(cursor) % 4),
            altchars=b"-_",
            validate=True,
        )
        payload = json.loads(body)
        if (
            payload.get("v") != 2
            or payload.get("kind") != kind
            or payload.get("scope") != run_scope
            or payload.get("anomaly") is not anomaly
        ):
            raise ValueError("cursor scope changed")
        position = payload["position"]
        if kind == "turns":
            order, created_at, question_id = position
            if (
                type(order) is int
                and order >= 0
                and isinstance(created_at, str)
                and isinstance(question_id, str)
            ):
                return order, created_at, question_id
        else:
            started_at, run_id = position
            if isinstance(run_id, str) and str(UUID(run_id)) == run_id:
                return datetime.fromisoformat(started_at), run_id
        raise ValueError("invalid position")
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid session cursor",
        ) from exc


async def _turn_page_coverage(store, scope, chat, turns, include_summary):
    if include_summary is False:
        return None, None
    if store is not None:
        try:
            return await _session_coverage(store, scope, chat, turns)
        except Exception:
            return 0, "unavailable"
    return 0, None


@router.get("/{chat_id}/turns", response_model=TurnPageResponse)
async def session_turns(
    request: Request,
    chat_id: str,
    cursor: str | None = Query(None, max_length=8192),
    limit: int = Query(50, ge=1, le=_MAX_PAGE_SIZE),
    focus: str | None = Query(None, max_length=1024),
    anomaly: bool = Query(False),
    include_summary: bool = Query(True),
    agent_id: str | None = Query(None, min_length=1, max_length=256),
    tenant_id: str | None = Query(None, min_length=1, max_length=256),
) -> TurnPageResponse:
    """返回一个 Chat 按业务顺序排列的已留存轮次及其观测 Run。"""
    workspace, scope = await _session_scope(
        request,
        agent_id if isinstance(agent_id, str) else None,
        tenant_id if isinstance(tenant_id, str) else None,
    )
    from ..config.context import tenant_context

    with tenant_context(
        tenant_id=scope.tenant_id,
        source_id=scope.source_id,
        workspace_dir=getattr(workspace, "workspace_dir", None),
    ):
        chat = await _authorized_chat(workspace, scope, chat_id)
        turns = await _load_turns(workspace, chat)
    run_scope = _run_scope(scope, chat)
    position = (
        _decode_session_cursor(cursor, "turns", run_scope, anomaly=anomaly)
        if cursor
        else None
    )
    store = _run_store(request)
    observation_available = store is not None
    unlinked_count, coverage_status = await _turn_page_coverage(
        store,
        run_scope,
        chat,
        turns,
        include_summary,
    )
    diagnostics_status = coverage_status or (
        "available" if observation_available else "unavailable"
    )
    matched: set[str] = set()
    if store is not None:
        if anomaly:
            try:
                matched, truncated = await _anomalous_questions(
                    store,
                    run_scope,
                    chat,
                    turns,
                )
                if truncated and diagnostics_status != "unavailable":
                    diagnostics_status = "truncated"
            except Exception:
                diagnostics_status = "unavailable"

    filtered = [
        turn
        for turn in turns
        if not anomaly
        or turn["status"] in {"failed", "timed_out"}
        or turn["question_id"] in matched
    ]
    offset = (
        bisect_right(filtered, position, key=_turn_position) if position else 0
    )
    if focus and position is None:
        offset = next(
            (
                index
                for index, turn in enumerate(filtered)
                if turn["question_id"] == focus
            ),
            0,
        )
        offset -= offset % limit
    page = filtered[offset : offset + limit]
    linked = {turn["question_id"]: [] for turn in page}
    spans_by_run: dict[str, list[dict[str, Any]]] = {}
    pending_runs: set[str] = set()
    if store is not None:
        try:
            linked = await _page_runs(store, run_scope, chat, page)
        except Exception:
            observation_available = False
            diagnostics_status = "unavailable"
        run_ids = [run["run_id"] for runs in linked.values() for run in runs]
        if run_ids:
            try:
                pending_runs = await store.pending_terminal_runs(
                    run_scope=run_scope,
                    chat=chat,
                    runs=[run for group in linked.values() for run in group],
                )
            except Exception:
                # Older installations can serve the timeline without this optional index.
                pass
            try:
                rows, truncated = await store.session_span_diagnostics(
                    run_ids=run_ids,
                )
                if truncated and diagnostics_status != "unavailable":
                    diagnostics_status = "truncated"
                for row in rows:
                    spans_by_run.setdefault(str(row["run_id"]), []).append(row)
            except Exception:
                diagnostics_status = "unavailable"
    items = [
        TurnItem(
            **_turn_projection(
                turn,
                linked[turn["question_id"]],
                spans_by_run,
                observation_available,
                pending_runs=pending_runs,
                previous_id=(
                    filtered[index - 1]["question_id"] if index else None
                ),
                next_id=(
                    filtered[index + 1]["question_id"]
                    if index + 1 < len(filtered)
                    else None
                ),
            ),
        )
        for index, turn in enumerate(page, start=offset)
    ]
    next_cursor = (
        _encode_session_cursor(
            "turns",
            run_scope,
            _turn_position(page[-1]),
            anomaly=anomaly,
        )
        if page and offset + len(page) < len(filtered)
        else None
    )
    return TurnPageResponse(
        chat=_session_item(chat, scope),
        observation_status=(
            "available" if observation_available else "unavailable"
        ),
        diagnostics_status=diagnostics_status,
        items=items,
        next_cursor=next_cursor,
        total_turn_count=len(turns) if include_summary is not False else None,
        filtered_turn_count=(
            len(filtered) if include_summary is not False or anomaly else None
        ),
        has_anomaly_filter=anomaly,
        unlinked_run_count=unlinked_count,
        coverage_status=coverage_status,
        generated_at=datetime.now(timezone.utc),
    )


@router.get("/{chat_id}/unlinked-runs", response_model=UnlinkedRunsResponse)
async def session_unlinked_runs(
    request: Request,
    chat_id: str,
    limit: int = Query(100, ge=1, le=_MAX_PAGE_SIZE),
    agent_id: str | None = Query(None, min_length=1, max_length=256),
    tenant_id: str | None = Query(None, min_length=1, max_length=256),
    cursor: str | None = Query(None, max_length=4096),
) -> UnlinkedRunsResponse:
    """列出能确认属于当前 Chat、但无法关联到已留存轮次的 Run。"""
    workspace, scope = await _session_scope(
        request,
        agent_id if isinstance(agent_id, str) else None,
        tenant_id if isinstance(tenant_id, str) else None,
    )
    from ..config.context import tenant_context

    with tenant_context(
        tenant_id=scope.tenant_id,
        source_id=scope.source_id,
        workspace_dir=getattr(workspace, "workspace_dir", None),
    ):
        chat = await _authorized_chat(workspace, scope, chat_id)
        turns = await _load_turns(workspace, chat)
    run_scope = _run_scope(scope, chat)
    after = (
        _decode_session_cursor(cursor, "unlinked", run_scope)
        if isinstance(cursor, str)
        else None
    )
    store = _run_store(request)
    observation_available = store is not None
    questions = {turn["question_id"] for turn in turns}
    unlinked = []
    if store is not None:
        try:
            async for batch in _run_batches(store, run_scope, after=after):
                for run in batch:
                    reason = _unlinked_reason(run, questions, chat.session_id)
                    if reason is not None:
                        unlinked.append({**run, "_reason": reason})
                if len(unlinked) > limit:
                    break
        except Exception:
            observation_available = False
    next_cursor = None
    if len(unlinked) > limit:
        last = unlinked[limit - 1]
        next_cursor = _encode_session_cursor(
            "unlinked",
            run_scope,
            (last["started_at"].isoformat(), last["run_id"]),
        )
    items = [
        UnlinkedRun(
            obs_run_id=run["run_id"],
            status=run.get("status"),
            quality=run.get("quality"),
            capture_enabled=run.get("capture_enabled") in (True, 1),
            started_at=run.get("started_at"),
            ended_at=run.get("ended_at"),
            session_id=_run_session(run) or None,
            question_id=_run_key(run) or None,
            reason=run["_reason"],
        )
        for run in unlinked[:limit]
    ]
    return UnlinkedRunsResponse(
        chat=_session_item(chat, scope),
        observation_status=(
            "available" if observation_available else "unavailable"
        ),
        items=items,
        has_more=next_cursor is not None,
        next_cursor=next_cursor,
        generated_at=datetime.now(timezone.utc),
    )
