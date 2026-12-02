# -*- coding: utf-8 -*-
"""会话列表与会话诊断时间线的授权只读查询。

会话列表来自当前工作区已授权的 Chat Record；时间线以实际启用的会话存储中
已留存的 Answer Turn 为业务基准，按 Chat、Session 与用户问题消息 ID 精确关联
独立观测 Run。业务结果、观测状态与异常标记分开投影，观测存储不可用时明确返回
``unavailable``，不把缺失日志推断成业务失败。
"""

from __future__ import annotations

import base64
import json
from bisect import bisect_right
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from ..app.conversation_storage.runtime import resolved_scope
from ..app.runner.chat_summary import validate_summary_page
from .identity import service_unit_id
from .query import (
    _authorized_sources,
    _require_observability_reader,
)
from .store import ObservabilityStore

router = APIRouter(
    prefix="/agent-observability/sessions",
    tags=["agent-observability"],
)
_MAX_PAGE_SIZE = 200
_RUN_BATCH_SIZE = 500
_MAX_ANOMALY_DIAGNOSTICS = 20_000
_POLICY_ERROR_TYPES = frozenset(
    {
        "approval_required",
        "hook_denied",
        "hook_stopped",
        "policy_denied",
        "shell_policy_denied",
        "tool_guard_denied",
    },
)
_POLICY_REASON_CODES = frozenset(
    {
        "approval_required",
        "hook_denied",
        "hook_stop",
        "hook_waiting_approval",
        "policy_denied",
        "shell_policy_denied",
        "tool_guard_denied",
    },
)
_TIMEOUT_ERROR_TYPES = frozenset(
    {
        "APITimeoutError",
        "ReadTimeout",
        "TimeoutError",
        "ConnectTimeout",
        "model_timeout",
    },
)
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
    agent_id: str
    source_id: str
    updated_at: datetime
    status: str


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
    total_turn_count: int
    filtered_turn_count: int
    has_anomaly_filter: bool
    unlinked_run_count: int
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
        agent_id=str(scope.agent_id),
        source_id=str(scope.source_id),
        updated_at=chat.updated_at,
        status=str(chat.status or ""),
    )


async def _session_scope(
    request: Request,
    agent_id: str | None = None,
) -> tuple[Any, Any]:
    """解析并校验当前工作区，返回工作区与受信会话作用域。"""
    _require_observability_reader(request)
    sources = _authorized_sources(request, None)
    from ..app.runner.api import get_workspace

    workspace = (
        await get_workspace(request, agent_id=agent_id)
        if agent_id is not None
        else await get_workspace(request)
    )
    try:
        scope = resolved_scope(workspace, service_unit_id=service_unit_id())
    except ValueError as exc:
        raise HTTPException(
            status_code=503,
            detail="Conversation storage scope unavailable",
        ) from exc
    if scope.source_id not in sources:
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
    cursor: str | None = Query(None, max_length=2048),
    limit: int = Query(50, ge=1, le=_MAX_PAGE_SIZE),
) -> SessionListResponse:
    """按最近更新时间倒序列出当前授权范围内的 Chat Record。"""
    workspace, scope = await _session_scope(request)
    manager = _chat_manager(workspace)
    try:
        validate_summary_page(limit, cursor)
        page = await manager.list_summaries(
            page_size=limit,
            cursor=cursor,
            session_id=session_id,
            include_history_total=True,
            history_only=True,
            source_id=scope.source_id,
            agent_id=scope.agent_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="Conversation storage unavailable",
        ) from exc
    return SessionListResponse(
        items=[_session_item(item, scope) for item in page.items],
        next_cursor=page.next_cursor,
        history_total=page.history_total,
        generated_at=datetime.now(timezone.utc),
    )


def _message_text_preview(message: Any, limit: int = 160) -> str | None:
    """从用户消息中提取短文本预览，忽略非文本内容块。"""
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    text = ""
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                value = block.get("text")
                if isinstance(value, str):
                    parts.append(value)
        text = " ".join(parts)
    text = " ".join(text.split())
    if not text:
        return None
    return text[:limit]


def _capture_disabled(turn: dict[str, Any]) -> bool:
    carrier = turn.get("agent_observability_context")
    if not isinstance(carrier, dict):
        return False
    return carrier.get("capture_enabled") is False


def _turn_status(turn: dict[str, Any]) -> str:
    status = turn.get("status")
    return status if isinstance(status, str) and status else "unknown"


def _turn_records(state: dict[str, Any], chat_id: str) -> list[dict[str, Any]]:
    turn_states = state.get("turn_states") if isinstance(state, dict) else None
    if not isinstance(turn_states, dict):
        return []
    records = []
    for turn_id, turn in turn_states.items():
        if not isinstance(turn, dict) or not isinstance(turn_id, str):
            continue
        if turn.get("chat_id") not in (None, chat_id):
            continue
        order = turn.get("admission_order")
        records.append(
            {
                "question_id": turn_id,
                "order": order if type(order) is int and order >= 0 else 0,
                "created_at": (
                    turn.get("created_at")
                    if isinstance(turn.get("created_at"), str)
                    else None
                ),
                "status": _turn_status(turn),
                "capture_disabled": _capture_disabled(turn),
                "question_preview": _message_text_preview(turn.get("message")),
            },
        )
    records.sort(
        key=lambda item: (
            item["order"],
            item["created_at"] or "",
            item["question_id"],
        ),
    )
    return records


async def _load_turns(workspace: Any, chat: Any) -> list[dict[str, Any]]:
    session = getattr(getattr(workspace, "runner", None), "session", None)
    if session is None:
        raise HTTPException(
            status_code=503,
            detail="Conversation storage unavailable",
        )
    reader = getattr(session, "get_persisted_session_state_dict", None)
    try:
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
        if not linked:
            continue
        spans, truncated = await store.session_span_diagnostics(
            run_ids=list(linked),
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


def _hook_metadata(row: dict[str, Any]) -> dict[str, Any]:
    raw = row.get("hook_text")
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    if not isinstance(raw, str):
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _classify_spans(
    span_rows: list[dict[str, Any]],
) -> tuple[list[str], bool]:
    """把 Span 诊断折叠为异常类别，并标记预期策略拦截。"""
    anomalies: list[str] = []
    policy_blocked = False
    for row in span_rows:
        span_type = row.get("span_type")
        status = row.get("status")
        error_type = row.get("error_type")
        reason_code = row.get("reason_code")
        hook = _hook_metadata(row)
        if span_type == "Guard":
            if status == "failed":
                anomalies.append("guard_failure")
            if (
                isinstance(reason_code, str)
                and reason_code in _POLICY_REASON_CODES
            ):
                policy_blocked = True
            if isinstance(hook, dict) and hook.get("failed") is True:
                anomalies.append("hook_failure")
            continue
        if span_type == "Tool":
            if (
                status not in {"failed", "timed_out"}
                and row.get("has_error") != 1
            ):
                continue
            if (
                isinstance(error_type, str)
                and error_type in _POLICY_ERROR_TYPES
            ):
                policy_blocked = True
                continue
            if error_type == "tool_timeout":
                anomalies.append("tool_timeout")
            else:
                anomalies.append("tool_failure")
            continue
        if span_type == "SubAgent":
            if status in {"cancelled", "interrupted", "stopped"}:
                continue
            if (
                error_type in _POLICY_ERROR_TYPES
                or reason_code in _POLICY_REASON_CODES
            ):
                policy_blocked = True
            elif (
                status in {"failed", "timed_out"} or row.get("has_error") == 1
            ):
                anomalies.append("subagent_failure")
            continue
        if span_type == "LLM":
            if (
                isinstance(error_type, str)
                and error_type in _TIMEOUT_ERROR_TYPES
            ):
                anomalies.append("model_timeout")
            elif error_type == "model_retry":
                anomalies.append("model_retry")
            elif (
                status in {"failed", "timed_out"} or row.get("has_error") == 1
            ):
                anomalies.append("model_error")
    return list(dict.fromkeys(anomalies)), policy_blocked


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
) -> str:
    if not observation_available:
        return "unknown"
    if turn["capture_disabled"]:
        return "capture_disabled"
    if not linked:
        return "not_collected"
    if all(run.get("capture_enabled") in (False, 0) for run in linked):
        return "capture_disabled"
    if any(run.get("ended_at") is None for run in linked):
        return "pending"
    return "linked"


def _turn_projection(
    turn: dict[str, Any],
    linked: list[dict[str, Any]],
    spans_by_run: dict[str, list[dict[str, Any]]],
    observation_available: bool,
    *,
    previous_id: str | None,
    next_id: str | None,
) -> dict[str, Any]:
    business_status = _BUSINESS_STATUS.get(turn["status"], "unknown")
    anomalies: list[str] = []
    policy_blocked = False
    if business_status in {"failed", "timed_out"}:
        anomalies.append("business_failed")
    run_items = []
    for run in linked:
        run_anomalies, run_policy = _classify_spans(
            spans_by_run.get(str(run.get("run_id")), []),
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
        ),
        "question_preview": turn["question_preview"],
        "created_at": turn["created_at"],
        "runs": run_items,
        "anomalies": anomalies,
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


@router.get("/{chat_id}/turns", response_model=TurnPageResponse)
async def session_turns(
    request: Request,
    chat_id: str,
    cursor: str | None = Query(None, max_length=8192),
    limit: int = Query(50, ge=1, le=_MAX_PAGE_SIZE),
    focus: str | None = Query(None, max_length=1024),
    anomaly: bool = Query(False),
    agent_id: str | None = Query(None, min_length=1, max_length=256),
) -> TurnPageResponse:
    """返回一个 Chat 按业务顺序排列的已留存轮次及其观测 Run。"""
    workspace, scope = await _session_scope(
        request,
        agent_id if isinstance(agent_id, str) else None,
    )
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
    diagnostics_status = "unavailable"
    unlinked_count = 0
    matched: set[str] = set()
    if store is not None:
        try:
            unlinked_count, diagnostics_status = await _session_coverage(
                store,
                run_scope,
                chat,
                turns,
            )
        except Exception:
            observation_available = False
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
    if store is not None:
        try:
            linked = await _page_runs(store, run_scope, chat, page)
        except Exception:
            observation_available = False
            diagnostics_status = "unavailable"
        run_ids = [run["run_id"] for runs in linked.values() for run in runs]
        if run_ids:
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
        total_turn_count=len(turns),
        filtered_turn_count=len(filtered),
        has_anomaly_filter=anomaly,
        unlinked_run_count=unlinked_count,
        generated_at=datetime.now(timezone.utc),
    )


@router.get("/{chat_id}/unlinked-runs", response_model=UnlinkedRunsResponse)
async def session_unlinked_runs(
    request: Request,
    chat_id: str,
    limit: int = Query(100, ge=1, le=_MAX_PAGE_SIZE),
    agent_id: str | None = Query(None, min_length=1, max_length=256),
    cursor: str | None = Query(None, max_length=4096),
) -> UnlinkedRunsResponse:
    """列出能确认属于当前 Chat、但无法关联到已留存轮次的 Run。"""
    workspace, scope = await _session_scope(
        request,
        agent_id if isinstance(agent_id, str) else None,
    )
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
