# -*- coding: utf-8 -*-
"""Real JSON session storage contract for the diagnosis timeline."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from swe.app.conversation_storage.identity import WorkspaceScope
from swe.app.runner.models import ChatSpec
from swe.app.runner.session import SafeJSONSession, session_filename
from swe.observability import sessions
from swe.observability.store import ObservabilityStore

SCOPE = WorkspaceScope(
    "tenant-a",
    "source-a",
    "agent-a",
    service_unit_id="swe",
)
START = datetime(2026, 10, 20, tzinfo=timezone.utc)


def _chat() -> ChatSpec:
    return ChatSpec(
        id="11111111-1111-1111-1111-111111111111",
        session_id="session-a",
        user_id="user-a",
        name="跨月会话",
        updated_at=START,
    )


def _write_state(directory: Path) -> list[dict]:
    turns = {}
    runs = []
    for index in range(1, 121):
        turn_id = f"q{index}"
        created = START + timedelta(hours=index * 8)
        turns[turn_id] = {
            "chat_id": _chat().id,
            "admission_order": index,
            "status": "failed" if index == 120 else "completed",
            "created_at": created.isoformat(),
            "message": {
                "role": "user",
                "content": [{"type": "text", "text": f"问题 {index}"}],
            },
        }
        if index % 10 == 0:
            runs.append(
                {
                    "run_id": f"run-{index}",
                    "root_question_key": turn_id.encode(),
                    "session_key": b"session-a",
                    "status": "succeeded",
                    "quality": "observed",
                    "capture_enabled": 1,
                    "started_at": created,
                    "ended_at": created + timedelta(seconds=5),
                    "error_span_count": 0,
                },
            )
    path = directory / session_filename("session-a", "user-a")
    path.write_text(
        json.dumps({"schema_version": 2, "turn_states": turns}),
        encoding="utf-8",
    )
    return runs


def _request(store) -> SimpleNamespace:
    return SimpleNamespace(
        headers={"X-User-Role": "manager"},
        state=SimpleNamespace(source_id="source-a"),
        app=SimpleNamespace(
            state=SimpleNamespace(agent_observability_store=store),
        ),
    )


def _store(runs) -> ObservabilityStore:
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
            and (
                session_key is None
                or sessions._run_session(run) in ("", session_key)
            )
            and (after is None or (run["started_at"], run["run_id"]) > after)
        ][: limit + 1]

    store.session_runs = AsyncMock(side_effect=session_runs)
    store.session_span_diagnostics = AsyncMock(return_value=([], False))
    return store


@pytest.mark.asyncio
async def test_timeline_walks_a_40_day_session_beyond_one_page(
    tmp_path,
    monkeypatch,
):
    runs = _write_state(tmp_path)
    chat = _chat()
    workspace = SimpleNamespace(
        chat_manager=SimpleNamespace(get_chat=AsyncMock(return_value=chat)),
        runner=SimpleNamespace(session=SafeJSONSession(str(tmp_path))),
    )
    monkeypatch.setattr(
        "swe.app.runner.api.get_workspace",
        AsyncMock(return_value=workspace),
    )
    monkeypatch.setattr(sessions, "resolved_scope", lambda *a, **k: SCOPE)
    request = _request(_store(runs))

    first = await sessions.session_turns(
        request,
        chat.id,
        cursor=None,
        limit=50,
        focus=None,
        anomaly=False,
    )
    assert first.total_turn_count == 120
    assert [item.question_id for item in first.items[:2]] == ["q1", "q2"]
    assert first.items[0].observation_status == "not_collected"
    assert first.items[-1].question_id == "q50"

    second = await sessions.session_turns(
        request,
        chat.id,
        cursor=first.next_cursor,
        limit=50,
        focus=None,
        anomaly=False,
    )
    assert [item.question_id for item in second.items[:2]] == ["q51", "q52"]

    third = await sessions.session_turns(
        request,
        chat.id,
        cursor=second.next_cursor,
        limit=50,
        focus=None,
        anomaly=False,
    )
    assert len(third.items) == 20
    assert third.items[-1].question_id == "q120"
    assert third.items[-1].business_status == "failed"
    assert third.items[-1].has_anomaly is True
    linked = {item.question_id: item for item in second.items}
    assert [run.obs_run_id for run in linked["q100"].runs] == ["run-100"]
    assert linked["q100"].observation_status == "linked"


@pytest.mark.asyncio
async def test_focus_locates_a_turn_across_pages(tmp_path, monkeypatch):
    runs = _write_state(tmp_path)
    chat = _chat()
    workspace = SimpleNamespace(
        chat_manager=SimpleNamespace(get_chat=AsyncMock(return_value=chat)),
        runner=SimpleNamespace(session=SafeJSONSession(str(tmp_path))),
    )
    monkeypatch.setattr(
        "swe.app.runner.api.get_workspace",
        AsyncMock(return_value=workspace),
    )
    monkeypatch.setattr(sessions, "resolved_scope", lambda *a, **k: SCOPE)

    page = await sessions.session_turns(
        _request(_store(runs)),
        chat.id,
        cursor=None,
        limit=50,
        focus="q110",
        anomaly=False,
    )

    assert page.items[0].question_id == "q101"
    focused = next(item for item in page.items if item.question_id == "q110")
    assert focused.previous_question_id == "q109"
    assert focused.next_question_id == "q111"
