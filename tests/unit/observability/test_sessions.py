# -*- coding: utf-8 -*-
"""会话列表与诊断时间线的授权查询与投影测试。"""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from swe.app.conversation_storage.identity import WorkspaceScope
from swe.app.runner.chat_summary import ChatSummary, ChatSummaryPage
from swe.app.runner.models import ChatSpec
from swe.observability import sessions
from swe.observability.store import ObservabilityStore

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
SCOPE = WorkspaceScope(
    "tenant-a",
    "source-a",
    "agent-a",
    service_unit_id="swe",
)


def _chat(**overrides):
    values = {
        "id": "11111111-1111-1111-1111-111111111111",
        "session_id": "session-a",
        "user_id": "user-a",
        "name": "会话 A",
        "status": "idle",
        "updated_at": NOW,
        "meta": {},
    }
    values.update(overrides)
    return ChatSpec(**values)


def _turn(order, *, status="completed", chat_id=None, capture=None):
    turn = {
        "chat_id": chat_id or _chat().id,
        "admission_order": order,
        "status": status,
        "created_at": (NOW + timedelta(minutes=order)).isoformat(),
        "message": {
            "role": "user",
            "content": [{"type": "text", "text": f"问题 {order}"}],
        },
    }
    if capture is not None:
        turn["agent_observability_context"] = {
            "schema_version": 1,
            "obs_run_id": "00000000-0000-0000-0000-000000000000",
            "run_started_at": NOW.isoformat(),
            "capture_enabled": capture,
            "scope": {
                "service_unit_id": "swe",
                "source_id": "source-a",
                "tenant_id": "tenant-a",
                "agent_id": "agent-a",
            },
            "business_ref": {},
        }
    return turn


def _run(question_id, **overrides):
    values = {
        "run_id": f"run-{question_id}",
        "root_question_key": question_id.encode(),
        "session_key": b"session-a",
        "status": "succeeded",
        "quality": "observed",
        "capture_enabled": 1,
        "started_at": NOW,
        "ended_at": NOW + timedelta(seconds=5),
        "error_span_count": 0,
    }
    values.update(overrides)
    return values


def _request(store=None, source="source-a", role="manager"):
    return SimpleNamespace(
        headers={"X-User-Role": role},
        state=SimpleNamespace(source_id=source),
        app=SimpleNamespace(
            state=SimpleNamespace(agent_observability_store=store),
        ),
    )


def _workspace(chat, state):
    manager = SimpleNamespace(get_chat=AsyncMock(return_value=chat))
    session = SimpleNamespace(
        get_persisted_session_state_dict=AsyncMock(return_value=state),
        materialize_turn_states=AsyncMock(return_value=state),
    )
    return SimpleNamespace(
        chat_manager=manager,
        runner=SimpleNamespace(session=session),
    )


def _store(runs, spans=None, *, truncated=False):
    store = ObservabilityStore(SimpleNamespace())

    async def session_runs(
        *,
        summarize=False,
        after=None,
        question_ids=None,
        session_key=None,
        limit=500,
        **scope,
    ):
        if summarize:
            return [
                {
                    **run,
                    "run_count": 1,
                    "pending_count": int(run["ended_at"] is None),
                    "captured_count": int(bool(run["capture_enabled"])),
                }
                for run in runs
            ]
        return [
            run
            for run in sorted(
                runs,
                key=lambda run: (run["started_at"], run["run_id"]),
            )
            if (question_ids is None or sessions._run_key(run) in question_ids)
            and (session_key is None or sessions._run_session(run) in ("", session_key))
            and (after is None or (run["started_at"], run["run_id"]) > after)
        ][: limit + 1]

    store.session_runs = AsyncMock(side_effect=session_runs)
    store.session_span_diagnostics = AsyncMock(
        return_value=(spans or [], truncated),
    )
    return store


@pytest.fixture(autouse=True)
def _patch_scope(monkeypatch):
    monkeypatch.setattr(sessions, "resolved_scope", lambda *args, **kw: SCOPE)


def _patch_workspace(monkeypatch, workspace):
    monkeypatch.setattr(
        "swe.app.runner.api.get_workspace",
        AsyncMock(return_value=workspace),
    )


def test_turn_records_order_by_admission_and_filter_chat():
    state = {
        "turn_states": {
            "q2": _turn(2),
            "q1": _turn(1),
            "other": _turn(0, chat_id="other-chat"),
            "bad": "ignored",
        },
    }
    records = sessions._turn_records(state, _chat().id)
    assert [item["question_id"] for item in records] == ["q1", "q2"]
    assert records[0]["question_preview"] == "问题 1"


def test_link_runs_requires_exact_chat_session_question_identity():
    turns = [
        {"question_id": "q1"},
        {"question_id": "q2"},
    ]
    runs = [
        _run("q1"),
        _run("q2", session_key=b"other-session"),
        _run("missing"),
        _run("", root_question_key=b""),
    ]
    linked, unlinked = sessions._link_runs(turns, runs, "session-a")
    assert [item["run_id"] for item in linked["q1"]] == ["run-q1"]
    assert linked["q2"] == []
    assert [item["_reason"] for item in unlinked] == [
        "session_mismatch",
        "unmatched_question",
        "missing_question_identity",
    ]


def test_classify_spans_separates_policy_from_technical_anomalies():
    spans = [
        {
            "span_type": "Guard",
            "status": "rejected",
            "reason_code": "hook_denied",
        },
        {
            "span_type": "Tool",
            "status": "failed",
            "error_type": "tool_timeout",
            "has_error": 1,
        },
        {
            "span_type": "LLM",
            "operation": "request_attempt",
            "status": "failed",
            "error_type": "model_retry",
            "has_error": 1,
        },
        {
            "span_type": "LLM",
            "operation": "request_attempt",
            "status": "failed",
            "error_type": "InternalServerError",
            "has_error": 1,
        },
    ]
    anomalies, policy_blocked = sessions._classify_spans(spans)
    assert policy_blocked is True
    assert anomalies == ["tool_timeout", "model_retry", "model_error"]


def test_classify_spans_hook_failure_is_anomaly():
    spans = [
        {
            "span_type": "Guard",
            "status": "rejected",
            "reason_code": "hook_denied",
            "hook_text": '{"failed":true}',
        },
    ]
    anomalies, policy_blocked = sessions._classify_spans(spans)
    assert policy_blocked is True
    assert anomalies == ["hook_failure"]


@pytest.mark.asyncio
async def test_session_turns_paginates_and_links_runs(monkeypatch):
    chat = _chat()
    state = {
        "schema_version": 2,
        "turn_states": {
            "q1": _turn(1),
            "q2": _turn(2, status="failed"),
            "q3": _turn(3),
        },
    }
    store = _store(
        [_run("q1"), _run("q2"), _run("q4", status="failed")],
        [
            {
                "run_id": "run-q2",
                "span_type": "LLM",
                "operation": "request_attempt",
                "status": "failed",
                "error_type": "TimeoutError",
                "has_error": 1,
            },
        ],
    )
    _patch_workspace(monkeypatch, _workspace(chat, state))

    page = await sessions.session_turns(
        _request(store),
        chat.id,
        cursor=None,
        limit=2,
        focus=None,
        anomaly=False,
    )

    assert page.total_turn_count == 3
    assert [item.question_id for item in page.items] == ["q1", "q2"]
    assert page.items[1].business_status == "failed"
    assert page.items[1].has_anomaly is True
    assert "business_failed" in page.items[1].anomalies
    assert page.items[0].next_question_id == "q2"
    assert page.items[1].previous_question_id == "q1"
    assert page.unlinked_run_count == 1
    assert page.next_cursor is not None
    store.session_span_diagnostics.assert_awaited_once()

    second = await sessions.session_turns(
        _request(store),
        chat.id,
        limit=2,
        cursor=page.next_cursor,
        focus=None,
        anomaly=False,
    )
    assert [item.question_id for item in second.items] == ["q3"]
    assert second.next_cursor is None


@pytest.mark.asyncio
async def test_long_timeline_loads_page_runs_and_finds_late_subagent_failure(
    monkeypatch,
):
    chat = _chat()
    count = 20_001
    turns = {f"q{index}": _turn(index) for index in range(count + 1)}
    runs = [
        _run(
            f"q{index}",
            started_at=NOW + timedelta(seconds=index),
            ended_at=NOW + timedelta(seconds=index + 1),
        )
        for index in range(count)
    ]
    last_run_id = runs[-1]["run_id"]
    store = _store(runs)

    async def diagnostics(*, run_ids, limit=20_000):
        spans = (
            [
                {
                    "run_id": last_run_id,
                    "span_type": "SubAgent",
                    "status": "failed",
                },
            ]
            if last_run_id in run_ids
            else []
        )
        return spans[:limit], len(spans) > limit

    store.session_span_diagnostics.side_effect = diagnostics
    _patch_workspace(monkeypatch, _workspace(chat, {"turn_states": turns}))

    first = await sessions.session_turns(
        _request(store),
        chat.id,
        cursor=None,
        limit=50,
        focus=None,
        anomaly=False,
    )
    assert first.total_turn_count == count + 1
    assert first.diagnostics_status == "partial"
    assert len(first.items) == 50
    assert first.next_cursor
    assert store.session_runs.await_count == 2
    assert store.session_runs.await_args.kwargs["question_ids"] == [
        f"q{index}" for index in range(50)
    ]

    next_page = await sessions.session_turns(
        _request(store),
        chat.id,
        cursor=first.next_cursor,
        limit=50,
        focus=None,
        anomaly=False,
    )
    assert next_page.items[0].question_id == "q50"
    assert next_page.items[0].previous_question_id == "q49"
    filtered = await sessions.session_turns(
        _request(store),
        chat.id,
        cursor=None,
        limit=50,
        focus=None,
        anomaly=True,
    )
    assert filtered.diagnostics_status == "partial"
    assert filtered.filtered_turn_count == 1
    assert filtered.items[0].business_status == "succeeded"
    assert filtered.items[0].anomalies == ["subagent_failure"]


@pytest.mark.asyncio
async def test_unlinked_run_cursor_resumes_after_last_returned_run(
    monkeypatch,
):
    from uuid import UUID

    chat = _chat()
    store = _store(
        [
            _run("q1", run_id=str(UUID(int=1))),
            _run("missing", run_id=str(UUID(int=2))),
            _run("q1", run_id=str(UUID(int=3)), session_key=b"other"),
        ],
    )
    _patch_workspace(
        monkeypatch,
        _workspace(chat, {"turn_states": {"q1": _turn(1)}}),
    )
    first = await sessions.session_unlinked_runs(
        _request(store),
        chat.id,
        limit=1,
    )
    assert first.items[0].reason == "unmatched_question"
    assert first.next_cursor
    second = await sessions.session_unlinked_runs(
        _request(store),
        chat.id,
        limit=1,
        cursor=first.next_cursor,
    )
    assert second.items[0].reason == "session_mismatch"
    assert second.next_cursor is None


@pytest.mark.asyncio
async def test_session_turns_marks_unavailable_diagnostics(monkeypatch):
    chat = _chat()
    state = {"turn_states": {"q1": _turn(1)}}
    store = _store([_run("q1")])
    store.session_span_diagnostics = AsyncMock(
        side_effect=RuntimeError("diagnostics down"),
    )
    _patch_workspace(monkeypatch, _workspace(chat, state))

    page = await sessions.session_turns(
        _request(store),
        chat.id,
        cursor=None,
        limit=50,
        focus=None,
        anomaly=False,
    )

    assert page.observation_status == "available"
    assert page.diagnostics_status == "unavailable"
    assert page.items[0].observation_status == "linked"


@pytest.mark.asyncio
async def test_session_turns_marks_truncated_diagnostics(monkeypatch):
    chat = _chat()
    state = {"turn_states": {"q1": _turn(1)}}
    store = _store([_run("q1")], truncated=True)
    _patch_workspace(monkeypatch, _workspace(chat, state))

    page = await sessions.session_turns(
        _request(store),
        chat.id,
        cursor=None,
        limit=50,
        focus=None,
        anomaly=False,
    )

    assert page.diagnostics_status == "truncated"


@pytest.mark.asyncio
async def test_session_turns_anomaly_filter_and_focus(monkeypatch):
    chat = _chat()
    state = {
        "turn_states": {
            "q1": _turn(1, status="failed"),
            "q2": _turn(2, status="failed"),
            "q3": _turn(3),
        },
    }
    _patch_workspace(monkeypatch, _workspace(chat, state))
    store = _store([])

    page = await sessions.session_turns(
        _request(store),
        chat.id,
        cursor=None,
        limit=1,
        focus=None,
        anomaly=True,
    )

    assert page.filtered_turn_count == 2
    assert [item.question_id for item in page.items] == ["q1"]
    assert page.items[0].previous_question_id is None
    assert page.items[0].next_question_id == "q2"
    assert page.items[0].observation_status == "unknown"


@pytest.mark.asyncio
async def test_anomaly_page_uses_projected_summary_and_page_span_queries(
    monkeypatch,
):
    chat = _chat()
    state = {"turn_states": {"q1": _turn(1), "q2": _turn(2), "q3": _turn(3)}}
    _patch_workspace(monkeypatch, _workspace(chat, state))
    store = _store(
        [
            _run("q1", diagnostic_flags=1),
            _run("q2", diagnostic_flags=65),
            _run("q3", diagnostic_flags=0, status="failed"),
        ],
    )

    page = await sessions.session_turns(
        _request(store),
        chat.id,
        cursor=None,
        limit=1,
        focus=None,
        anomaly=True,
        include_summary=False,
    )
    assert page.filtered_turn_count == 2
    assert page.items[0].question_id == "q2"
    assert page.items[0].anomalies == ["model_timeout"]
    assert page.items[0].policy_blocked
    assert page.items[0].next_question_id == "q3"
    second = await sessions.session_turns(
        _request(store),
        chat.id,
        cursor=page.next_cursor,
        limit=1,
        focus=None,
        anomaly=True,
        include_summary=False,
    )
    assert second.items[0].anomalies == ["run_failed"]
    assert second.unlinked_run_count is None
    assert second.total_turn_count is None
    assert store.session_span_diagnostics.await_count == 2
    assert all(
        not call.kwargs.get("summarize") for call in store.session_runs.await_args_list
    )


@pytest.mark.asyncio
async def test_session_turns_observation_unavailable_marks_unknown(
    monkeypatch,
):
    chat = _chat()
    state = {"turn_states": {"q1": _turn(1)}}
    _patch_workspace(monkeypatch, _workspace(chat, state))

    page = await sessions.session_turns(
        _request(None),
        chat.id,
        cursor=None,
        limit=50,
        focus=None,
        anomaly=False,
    )

    assert page.observation_status == "unavailable"
    assert page.items[0].observation_status == "unknown"
    assert page.items[0].has_anomaly is False


@pytest.mark.asyncio
async def test_session_turns_capture_disabled_is_explicit(monkeypatch):
    chat = _chat()
    state = {"turn_states": {"q1": _turn(1, capture=False)}}
    _patch_workspace(monkeypatch, _workspace(chat, state))

    page = await sessions.session_turns(
        _request(_store([])),
        chat.id,
        cursor=None,
        limit=50,
        focus=None,
        anomaly=False,
    )

    assert page.items[0].observation_status == "capture_disabled"


@pytest.mark.asyncio
async def test_list_sessions_uses_scoped_summaries(monkeypatch):
    chat = _chat()
    summaries = SimpleNamespace(
        list_summaries=AsyncMock(
            return_value=ChatSummaryPage(
                items=[
                    ChatSummary(
                        id=chat.id,
                        session_id=chat.session_id,
                        user_id=chat.user_id,
                        channel="console",
                        name=chat.name,
                        created_at=chat.created_at,
                        updated_at=chat.updated_at,
                        status=chat.status,
                    ),
                ],
                page_size=10,
                has_more=False,
                next_cursor=None,
                history_total=1,
            ),
        ),
    )
    _patch_workspace(
        monkeypatch,
        SimpleNamespace(chat_manager=summaries),
    )

    page = await sessions.list_sessions(
        _request(_store([])),
        session_id="session-a",
        cursor=None,
        limit=10,
    )

    assert page.items[0].chat_id == chat.id
    assert page.items[0].source_id == "source-a"
    assert page.items[0].agent_id == "agent-a"
    summaries.list_summaries.assert_awaited_once_with(
        page_size=10,
        cursor=None,
        session_id="session-a",
        include_history_total=True,
        history_only=True,
        source_id="source-a",
        agent_id="agent-a",
    )


@pytest.mark.asyncio
async def test_session_turns_resolves_explicit_agent(monkeypatch):
    chat = _chat()
    workspace = _workspace(chat, {"turn_states": {"q1": _turn(1)}})
    resolver = AsyncMock(return_value=workspace)
    monkeypatch.setattr("swe.app.runner.api.get_workspace", resolver)
    page = await sessions.session_turns(
        _request(),
        chat.id,
        cursor=None,
        limit=50,
        focus="q1",
        anomaly=False,
        agent_id="agent-a",
    )
    resolver.assert_awaited_once_with(ANY, agent_id="agent-a")
    assert page.chat.agent_id == "agent-a"
    assert page.items[0].question_id == "q1"


@pytest.mark.asyncio
async def test_session_scope_rejects_other_source(monkeypatch):
    _patch_workspace(monkeypatch, SimpleNamespace())
    with pytest.raises(HTTPException) as exc:
        await sessions.list_sessions(
            _request(None, source="source-other"),
            session_id=None,
            cursor=None,
            limit=50,
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_session_unlinked_runs_reports_reason(monkeypatch):
    chat = _chat()
    state = {"turn_states": {"q1": _turn(1)}}
    store = _store(
        [
            _run("q1"),
            _run("q9"),
            _run("q1", run_id="run-other", session_key=b"other"),
        ],
    )
    _patch_workspace(monkeypatch, _workspace(chat, state))

    page = await sessions.session_unlinked_runs(
        _request(store),
        chat.id,
        limit=100,
    )

    assert {item.reason for item in page.items} == {
        "unmatched_question",
        "session_mismatch",
    }
    assert len(page.items) == 2
    assert page.has_more is False


@pytest.mark.asyncio
async def test_session_turns_lists_all_runs_in_execution_order(monkeypatch):
    chat = _chat()
    state = {"turn_states": {"q1": _turn(1)}}
    store = _store(
        [
            _run(
                "q1",
                run_id="run-later",
                started_at=NOW + timedelta(minutes=1),
            ),
            _run(
                "q1",
                run_id="run-earlier",
                status="failed",
                started_at=NOW,
            ),
        ],
    )
    _patch_workspace(monkeypatch, _workspace(chat, state))

    page = await sessions.session_turns(
        _request(store),
        chat.id,
        cursor=None,
        limit=50,
        focus=None,
        anomaly=False,
    )

    assert [run.obs_run_id for run in page.items[0].runs] == [
        "run-earlier",
        "run-later",
    ]
    assert page.items[0].observation_status == "linked"
    assert [run.anomalies for run in page.items[0].runs] == [
        ["run_failed"],
        [],
    ]
    assert page.items[0].has_anomaly is True


@pytest.mark.asyncio
async def test_session_turns_focus_returns_the_containing_page(monkeypatch):
    chat = _chat()
    state = {
        "turn_states": {f"q{index}": _turn(index) for index in range(1, 6)},
    }
    _patch_workspace(monkeypatch, _workspace(chat, state))
    store = _store([])

    page = await sessions.session_turns(
        _request(store),
        chat.id,
        cursor=None,
        limit=2,
        focus="q4",
        anomaly=False,
    )

    assert [item.question_id for item in page.items] == ["q3", "q4"]
    assert page.items[1].previous_question_id == "q3"
    assert page.items[1].next_question_id == "q5"


@pytest.mark.asyncio
async def test_session_runs_sql_uses_chat_and_workspace_scope():
    class Session:
        query = ""
        params = ()

        async def fetch_all(self, query, params):
            self.query = query
            self.params = params
            return []

    session = Session()

    @asynccontextmanager
    async def acquire():
        yield session

    store = ObservabilityStore(SimpleNamespace(acquire=acquire))
    await store.session_runs(
        service_unit_id="swe",
        tenant_id="tenant-a",
        source_id="source-a",
        agent_id="agent-a",
        chat_key="chat-a",
        limit=100,
    )

    assert all(
        f"{field}=%s" in session.query
        for field in (
            "service_unit_key",
            "source_key",
            "agent_key",
            "chat_key",
        )
    )
    assert "MAX_EXECUTION_TIME(5000)" in session.query
    from swe.config.context import resolve_runtime_tenant_id

    runtime = resolve_runtime_tenant_id("tenant-a", "source-a")
    assert "tenant_key IN" in session.query
    assert set(session.params[1:4]) == {
        b"tenant-a",
        runtime.encode(),
        f"scope.v1.{runtime}".encode(),
    }
    assert session.params[4:7] == (b"source-a", b"agent-a", b"chat-a")
    assert session.params[-1] == 101


@pytest.mark.asyncio
async def test_session_span_diagnostics_chunks_run_ids_and_projects_fields():
    calls = []

    class Session:
        async def fetch_all(self, query, params):
            calls.append((query, params))
            return [{"run_id": "run-1"}]

    @asynccontextmanager
    async def acquire():
        yield Session()

    store = ObservabilityStore(SimpleNamespace(acquire=acquire))
    rows, truncated = await store.session_span_diagnostics(
        run_ids=[f"run-{index}" for index in range(700)],
        limit=10,
    )

    assert rows == [{"run_id": "run-1"}, {"run_id": "run-1"}]
    assert truncated is False
    # 700 个 Run 按 500 一批拆分，第二批带上剩余行数上限。
    assert len(calls) == 2
    query, params = calls[0]
    assert "JSON_EXTRACT(metadata_text,'$.reason_code')" in query
    assert "JSON_EXTRACT(metadata_text,'$.hook')" in query
    assert len(params) == 501
    assert len(calls[1][1]) == 201


@pytest.mark.asyncio
async def test_session_span_diagnostics_reports_truncation():
    class Session:
        async def fetch_all(self, query, params):
            return [{"run_id": "run-1"}] * params[-1]

    @asynccontextmanager
    async def acquire():
        yield Session()

    store = ObservabilityStore(SimpleNamespace(acquire=acquire))
    rows, truncated = await store.session_span_diagnostics(
        run_ids=["run-1"],
        limit=3,
    )

    assert len(rows) == 3
    assert truncated is True


def test_session_routes_serialize_timeline_responses(monkeypatch):
    chat = _chat()
    state = {"turn_states": {"q1": _turn(1)}}
    store = _store([_run("q1")])
    _patch_workspace(monkeypatch, _workspace(chat, state))
    app = FastAPI()
    app.state.agent_observability_store = store
    app.include_router(sessions.router)

    @app.middleware("http")
    async def _source(request: Request, call_next):
        request.state.source_id = "source-a"
        return await call_next(request)

    client = TestClient(app)
    headers = {"X-User-Role": "manager"}
    turns = client.get(
        f"/agent-observability/sessions/{chat.id}/turns",
        headers=headers,
    )
    assert turns.status_code == 200
    body = turns.json()
    assert body["chat"]["chat_id"] == chat.id
    assert body["diagnostics_status"] == "available"
    assert body["items"][0]["observation_status"] == "linked"
    assert body["items"][0]["runs"][0]["obs_run_id"] == "run-q1"
    unlinked = client.get(
        f"/agent-observability/sessions/{chat.id}/unlinked-runs",
        headers=headers,
    )
    assert unlinked.status_code == 200
    assert unlinked.json()["has_more"] is False


@pytest.mark.asyncio
async def test_turn_node_summaries_keep_run_attempt_and_span_identity(
    monkeypatch,
):
    chat = _chat()
    _patch_workspace(monkeypatch, _workspace(chat, {"turn_states": {"q1": _turn(1)}}))
    runs = [_run("q1", diagnostic_flags=80)]
    spans = [
        {
            "run_id": "run-q1",
            "attempt_id": "a1",
            "span_id": "s1",
            "span_type": "LLM",
            "name": "model",
            "status": "timed_out",
            "error_type": "model_timeout",
            "duration_us": 500,
        },
        {
            "run_id": "run-q1",
            "attempt_id": "a2",
            "span_id": "s2",
            "span_type": "Tool",
            "name": "tool",
            "status": "failed",
            "duration_us": 800,
        },
    ]
    store = _store(runs, spans)
    page = await sessions.session_turns(
        _request(store),
        chat.id,
        cursor=None,
        limit=50,
        focus=None,
        anomaly=False,
        include_summary=False,
    )
    assert [
        (node.kind, node.obs_run_id, node.attempt_id, node.span_id)
        for node in page.items[0].anomaly_nodes
    ] == [
        ("model_timeout", "run-q1", "a1", "s1"),
        ("tool_failure", "run-q1", "a2", "s2"),
    ]


@pytest.mark.asyncio
async def test_turn_node_summaries_are_bounded_and_exclude_policy_blocks(
    monkeypatch,
):
    chat = _chat()
    _patch_workspace(monkeypatch, _workspace(chat, {"turn_states": {"q1": _turn(1)}}))
    spans = [
        {
            "run_id": "run-q1",
            "attempt_id": "a1",
            "span_id": "policy",
            "span_type": "Tool",
            "status": "failed",
            "error_type": "policy_denied",
        },
        *[
            {
                "run_id": "run-q1",
                "attempt_id": "a2",
                "span_id": f"s{i}",
                "span_type": "Tool",
                "name": f"tool {i}",
                "status": "failed",
            }
            for i in range(15)
        ],
    ]
    page = await sessions.session_turns(
        _request(_store([_run("q1", diagnostic_flags=17)], spans)),
        chat.id,
        cursor=None,
        limit=50,
        focus=None,
        anomaly=False,
        include_summary=False,
    )
    assert page.items[0].policy_blocked
    assert len(page.items[0].anomaly_nodes) == 10
    assert [node.span_id for node in page.items[0].anomaly_nodes] == [
        f"s{i}" for i in range(10)
    ]


@pytest.mark.asyncio
async def test_list_sessions_reads_all_tenants_from_mysql_catalog(monkeypatch):
    from swe.app.conversation_storage import runtime

    now = datetime.now(timezone.utc)
    db = SimpleNamespace(
        fetch_all=AsyncMock(
            return_value=[
                {
                    "id": 3,
                    "tenant_key": b"other-tenant",
                    "agent_key": b"other-agent",
                    "external_chat_key": b"chat-other",
                    "external_session_key": b"session-other",
                    "title": "other",
                    "updated_at": now,
                    "status": "idle",
                },
            ],
        ),
    )
    monkeypatch.setattr(
        runtime,
        "storage_authority",
        lambda: runtime.METADATA_AUTHORITY,
    )
    monkeypatch.setattr(runtime, "_metadata_database", db)
    _patch_workspace(
        monkeypatch,
        SimpleNamespace(chat_manager=SimpleNamespace()),
    )

    page = await sessions.list_sessions(
        _request(_store([])),
        session_id=None,
        cursor=None,
        limit=10,
    )

    assert page.items[0].tenant_id == "other-tenant"
    assert page.items[0].agent_id == "other-agent"
    assert page.items[0].source_id == "source-a"
    sql, params = db.fetch_all.await_args.args
    assert "c.tenant_key=%s" not in sql
    assert b"source-a" in params


@pytest.mark.asyncio
async def test_session_turns_resolves_authorized_target_tenant(monkeypatch):
    from swe.config.context import encode_scope_id
    from swe.app.conversation_storage.identity import WorkspaceScope

    chat = _chat()
    workspace = _workspace(chat, {"turn_states": {"q1": _turn(1)}})
    workspace.conversation_scope = WorkspaceScope(
        "tenant-b",
        "source-a",
        "agent-a",
        service_unit_id="swe",
    )
    workspace.agent_id = "agent-a"
    monkeypatch.setattr(
        sessions,
        "resolved_scope",
        lambda *args, **kwargs: workspace.conversation_scope,
    )
    req = _request()
    req.app.state.multi_agent_manager = SimpleNamespace(
        get_agent=AsyncMock(return_value=workspace),
    )
    page = await sessions.session_turns(
        req,
        chat.id,
        cursor=None,
        limit=50,
        focus=None,
        anomaly=False,
        agent_id="agent-a",
        tenant_id="tenant-b",
    )
    assert page.chat.tenant_id == "tenant-b"
    req.app.state.multi_agent_manager.get_agent.assert_awaited_once_with(
        "agent-a",
        tenant_id=encode_scope_id("tenant-b", "source-a"),
    )


@pytest.mark.asyncio
async def test_session_scope_resolves_default_tenant_runtime_identity(monkeypatch):
    from swe.app.conversation_storage.identity import WorkspaceScope

    workspace = SimpleNamespace(
        agent_id="agent-a",
        conversation_scope=WorkspaceScope(
            "default", "source-a", "agent-a", service_unit_id="swe"
        ),
    )
    monkeypatch.setattr(
        sessions, "resolved_scope", lambda *args, **kwargs: workspace.conversation_scope
    )
    req = _request()
    req.app.state.multi_agent_manager = SimpleNamespace(
        get_agent=AsyncMock(return_value=workspace),
    )
    result, scope = await sessions._session_scope(req, "agent-a", "default")
    assert result is workspace
    assert scope.tenant_id == "default"
    req.app.state.multi_agent_manager.get_agent.assert_awaited_once_with(
        "agent-a", tenant_id="default_source-a"
    )


@pytest.mark.asyncio
async def test_session_filter_rejects_naive_and_reversed_times(monkeypatch):
    workspace = _workspace(_chat(), {})
    _patch_workspace(monkeypatch, workspace)
    for start, end in [
        (datetime(2026, 1, 1), None),
        (NOW, NOW - timedelta(seconds=1)),
    ]:
        with pytest.raises(HTTPException) as error:
            await sessions.list_sessions(
                _request(),
                session_id=None,
                tenant_id=None,
                agent_id=None,
                title=None,
                updated_from=start,
                updated_to=end,
                cursor=None,
                limit=50,
            )
        assert error.value.status_code == 400


@pytest.mark.asyncio
async def test_local_filtered_sessions_pages_without_skipping_matches(
    monkeypatch,
):
    chat = _chat()
    manager = SimpleNamespace(
        list_summaries=AsyncMock(
            side_effect=[
                ChatSummaryPage(
                    items=[ChatSummary.from_chat(chat)],
                    page_size=200,
                    has_more=False,
                    next_cursor=None,
                ),
            ]
        )
    )
    _patch_workspace(monkeypatch, SimpleNamespace(chat_manager=manager))
    page = await sessions.list_sessions(
        _request(),
        session_id=None,
        tenant_id="tenant-a",
        agent_id="agent-a",
        title="会话",
        updated_from=None,
        updated_to=None,
        cursor=None,
        limit=1,
    )
    assert [item.chat_id for item in page.items] == [chat.id]


@pytest.mark.asyncio
async def test_tenant_candidates_use_authorized_source(monkeypatch):
    from swe.app.conversation_storage import runtime
    from swe.app.conversation_storage import observability_catalog

    monkeypatch.setattr(
        runtime, "storage_authority", lambda: runtime.METADATA_AUTHORITY
    )
    monkeypatch.setattr(runtime, "_metadata_database", object())
    query = AsyncMock(return_value=["tenant-a", "tenant-b"])
    monkeypatch.setattr(observability_catalog, "list_source_tenants", query)
    assert await sessions.session_tenants(_request(source="source-a")) == {
        "items": ["tenant-a", "tenant-b"]
    }
    assert query.await_args.args[2] == "source-a"
    with pytest.raises(HTTPException) as error:
        await sessions.session_tenants(_request(role="user"))
    assert error.value.status_code == 403


@pytest.mark.parametrize(
    ("turn", "runs", "available", "expected"),
    [
        ({"capture_disabled": False, "status": "completed"}, [], True, "unknown"),
        ({"capture_disabled": True, "status": "completed"}, [], False, "capture_disabled"),
        ({"capture_disabled": False, "status": "completed"}, [{"capture_enabled": True, "ended_at": None}], True, "terminal_unobserved"),
        ({"capture_disabled": False, "status": "admitted"}, [{"capture_enabled": True, "ended_at": None}], True, "running"),
        ({"capture_disabled": False, "status": "completed"}, [{"capture_enabled": True, "ended_at": NOW}, {"capture_enabled": True, "ended_at": None}], True, "partial"),
        ({"capture_disabled": False, "status": "completed"}, [{"capture_enabled": True, "ended_at": NOW}, {"capture_enabled": False, "ended_at": NOW}], True, "partial"),
        ({"capture_disabled": False, "status": "completed"}, [{"capture_enabled": None, "ended_at": NOW}], True, "unknown"),
    ],
)
def test_observation_status_uses_only_recorded_facts(turn, runs, available, expected):
    assert sessions._observation_status(turn, runs, available) == expected


def test_projection_pending_requires_specific_run_fact():
    turn = {"capture_disabled": False, "status": "completed"}
    run = {"run_id": "run-a", "capture_enabled": True, "ended_at": None}
    assert sessions._observation_status(turn, [run], True, {"run-a"}) == "projection_pending"
    assert sessions._observation_status(turn, [run], True, {"run-b"}) == "terminal_unobserved"
    assert sessions._observation_status(turn, [run, {**run, "run_id": "run-b"}], True, {"run-a"}) == "partial"


@pytest.mark.asyncio
async def test_session_turns_uses_exact_pending_terminal_fact(monkeypatch):
    chat = _chat()
    state = {"turn_states": {"q1": _turn(1), "q2": _turn(2)}}
    store = _store([_run("q1", ended_at=None), _run("q2", ended_at=None)])
    store.pending_terminal_runs = AsyncMock(return_value={"run-q1"})
    _patch_workspace(monkeypatch, _workspace(chat, state))

    page = await sessions.session_turns(
        _request(store), chat.id, cursor=None, limit=50, focus=None, anomaly=False,
    )

    assert [item.observation_status for item in page.items] == [
        "projection_pending", "terminal_unobserved",
    ]
    store.pending_terminal_runs.assert_awaited_once()
