# -*- coding: utf-8 -*-
"""Exercise the public model body route with scoped storage doubles."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, Request

from swe.observability.query import router
from swe.observability.store import ObservabilityStore


@pytest.fixture
async def api(monkeypatch):
    from swe.app.runner import api as runner_api
    from swe.config.context import tenant_context
    from swe.content import store as content
    from swe.observability import query

    run_id, span_id, attempt_id = (str(uuid4()) for _ in range(3))
    now = datetime.now(timezone.utc)
    run = {
        "service_unit_key": b"svc",
        "source_key": b"source",
        "tenant_key": b"tenant",
        "agent_key": b"agent",
        "chat_key": b"chat",
        "session_key": b"session",
    }
    span = {
        "span_id": span_id,
        "run_id": run_id,
        "attempt_id": attempt_id,
        "span_type": "LLM",
        "started_at": now,
        "model_io_capture": "enabled",
    }
    obs = ObservabilityStore.__new__(ObservabilityStore)

    async def get_run(**kwargs):
        if kwargs["source_ids"] != ["source"]:
            return None
        return run

    obs.get_run = get_run
    obs.list_span_ancestors = AsyncMock(return_value={"items": [span]})
    chat = SimpleNamespace(
        id="chat",
        session_id="session",
        user_id="user",
        meta={"source_id": "source", "agent_id": "agent"},
    )
    chat_manager = SimpleNamespace(get_chat=AsyncMock(return_value=chat))
    workspace = SimpleNamespace(
        agent_id="agent",
        tenant_id="tenant",
        source_id="source",
        chat_manager=chat_manager,
    )

    async def get_workspace(_request, agent_id=None):
        assert agent_id == "agent"
        return workspace

    monkeypatch.setattr(runner_api, "get_workspace", get_workspace)
    monkeypatch.setattr(query, "service_unit_id", lambda: "svc")
    content_store = SimpleNamespace(
        read_model=AsyncMock(return_value={"messages": ["secret"]}),
    )
    from swe.observability.model_media import contains_media_reference

    async def model_contains_media(_document, reference):
        return contains_media_reference(
            content_store.read_model.return_value,
            reference,
        )

    content_store.model_contains_media = AsyncMock(
        side_effect=model_contains_media,
    )
    monkeypatch.setattr(content, "get_content_store", lambda: content_store)
    app = FastAPI()
    app.state.agent_observability_store = obs
    app.state.multi_agent_manager = SimpleNamespace(
        get_agent=AsyncMock(return_value=workspace),
    )

    @app.middleware("http")
    async def identity(request: Request, call_next):
        request.state.source_id = request.headers.get("x-source", "source")
        request.state.effective_tenant_id = request.headers.get(
            "x-tenant",
            "tenant",
        )
        request.state.user_id = request.headers.get("x-user", "user")
        with tenant_context(
            tenant_id=request.state.effective_tenant_id,
            source_id=request.state.source_id,
        ):
            return await call_next(request)

    app.include_router(router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        yield SimpleNamespace(
            client=client,
            path=f"/agent-observability/runs/{run_id}/spans/{span_id}/model-io?direction=input",
            span=span,
            chat_manager=chat_manager,
            content_store=content_store,
            obs=obs,
            now=now,
            workspace=workspace,
            run=run,
            agent_manager=app.state.multi_agent_manager,
        )


@pytest.mark.asyncio
async def test_model_io_public_authorization_and_deleted_chat(api):
    get = api.client.get
    response = await get(api.path, headers={"X-User-Role": "manager"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["payload"]["messages"] == ["secret"]
    document = api.content_store.read_model.await_args.args[0]
    assert document.run_id == api.span["run_id"]
    assert document.attempt_id == api.span["attempt_id"]
    assert (await get(api.path)).status_code == 403
    for headers in ({"x-source": "other"},):
        assert (
            await get(api.path, headers={"X-User-Role": "manager", **headers})
        ).status_code == 404
    for headers in ({"x-tenant": "other"}, {"x-user": "other"}):
        allowed = await get(
            api.path,
            headers={"X-User-Role": "manager", **headers},
        )
        assert allowed.status_code == 200
        assert allowed.json()["payload"]["messages"] == ["secret"]
    chat = api.chat_manager.get_chat.return_value
    api.chat_manager.get_chat.side_effect = [chat, None]
    assert (
        await get(api.path, headers={"X-User-Role": "manager"})
    ).status_code == 404
    api.chat_manager.get_chat.side_effect = None
    api.chat_manager.get_chat.return_value = None
    assert (
        await get(api.path, headers={"X-User-Role": "manager"})
    ).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("direction", ["input", "output"])
async def test_model_io_allows_chat_updates_during_cross_agent_read(
    api,
    direction,
):
    chat = api.chat_manager.get_chat.return_value
    api.chat_manager.get_chat.side_effect = [
        chat,
        SimpleNamespace(**vars(chat), name="改名后的会话", updated_at=api.now),
    ]
    response = await api.client.get(
        api.path.replace("direction=input", f"direction={direction}"),
        headers={"X-User-Role": "manager", "X-Agent-Id": "other-agent"},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "available"


@pytest.mark.asyncio
async def test_model_io_rejects_session_change_after_snapshot_read(api):
    chat = api.chat_manager.get_chat.return_value
    api.chat_manager.get_chat.side_effect = [
        chat,
        SimpleNamespace(**{**vars(chat), "session_id": "another-session"}),
    ]
    response = await api.client.get(
        api.path,
        headers={"X-User-Role": "manager"},
    )
    assert response.status_code == 404
    api.content_store.read_model.assert_awaited_once()


@pytest.mark.asyncio
async def test_model_io_missing_and_backend_failure_states(api):
    from swe.content.store import ContentUnavailable

    headers = {"X-User-Role": "manager"}
    api.content_store.read_model.return_value = None
    pending = (await api.client.get(api.path, headers=headers)).json()
    assert pending["status"] == "pending"
    assert pending["reason"] == "write_pending"
    api.span["ended_at"] = api.now - timedelta(minutes=3)
    expired = (await api.client.get(api.path, headers=headers)).json()
    assert expired["status"] == "not_saved"
    assert expired["reason"] == "unknown"
    api.span["started_at"] = api.now
    api.span["model_io_capture"] = "disabled"
    disabled = (await api.client.get(api.path, headers=headers)).json()
    assert disabled == {
        "status": "not_saved",
        "reason": "capture_disabled",
    }
    api.span["model_io_capture"] = "unsupported"
    unsupported = (await api.client.get(api.path, headers=headers)).json()
    assert unsupported == {
        "status": "not_saved",
        "capture": "unsupported",
        "reason": "adapter_unsupported",
    }
    api.content_store.read_model.side_effect = ContentUnavailable()
    unavailable = (await api.client.get(api.path, headers=headers)).json()
    assert unavailable == {
        "status": "unavailable",
        "reason": "storage_unavailable",
    }


@pytest.mark.asyncio
async def test_media_read_rechecks_chat_and_limits_reference(
    api,
    tmp_path,
    monkeypatch,
):
    media_dir = tmp_path / "media" / "chat-uploads" / ("a" * 32)
    media_dir.mkdir(parents=True)
    image = media_dir / "image.png"
    image.write_bytes(b"image")
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"private")
    api.workspace.workspace_dir = str(tmp_path)
    api.content_store.read_model.return_value = {
        "messages": [{"type": "image", "media_reference": str(image)}],
    }
    path = api.path.replace("model-io?", "model-io/media?")
    headers = {"X-User-Role": "manager"}
    response = await api.client.get(
        path,
        params={"direction": "input", "reference": str(image)},
        headers=headers,
    )
    # Legacy snapshots do not establish attachment ownership.
    assert response.status_code == 404
    from swe.app.chat_uploads import sign_upload_owner
    from importlib import import_module

    monkeypatch.setattr(
        import_module("swe.agents.memory.conversation_archive"),
        "_load_or_create_cursor_secret",
        lambda: b"s" * 32,
    )

    sign_upload_owner(image, api.workspace, "user")
    chat = api.chat_manager.get_chat.return_value
    renamed = SimpleNamespace(**vars(chat), name="附件读取期间改名")
    api.chat_manager.get_chat.side_effect = [chat, chat, renamed]
    response = await api.client.get(
        path,
        params={"direction": "input", "reference": str(image)},
        headers=headers,
    )
    assert response.status_code == 200
    assert response.content == b"image"
    api.content_store.read_model.assert_not_awaited()
    api.chat_manager.get_chat.side_effect = None
    assert response.headers["cache-control"] == "no-store"
    api.chat_manager.get_chat.return_value.user_id = "other"
    assert (
        await api.client.get(
            path,
            params={"direction": "input", "reference": str(image)},
            headers={**headers, "x-user": "other"},
        )
    ).status_code == 404
    api.chat_manager.get_chat.return_value.user_id = "user"
    marker = media_dir / ".upload-owner" / "record.json"
    marker.write_text(marker.read_text().replace('"user"', '"other"'))
    assert (
        await api.client.get(
            path,
            params={"direction": "input", "reference": str(image)},
            headers=headers,
        )
    ).status_code == 404
    assert (
        await api.client.get(
            path,
            params={"direction": "input", "reference": str(image)},
            headers={**headers, "x-user": "other"},
        )
    ).status_code == 404
    api.content_store.read_model.return_value = {
        "type": "image",
        "media_reference": str(outside),
    }
    assert (
        await api.client.get(
            path,
            params={"direction": "input", "reference": str(outside)},
            headers=headers,
        )
    ).status_code == 404
    image.unlink()
    api.content_store.read_model.return_value = {
        "type": "image",
        "media_reference": str(image),
    }
    assert (
        await api.client.get(
            path,
            params={"direction": "input", "reference": str(image)},
            headers=headers,
        )
    ).status_code == 404


@pytest.mark.asyncio
async def test_model_io_direction_missing_does_not_inherit_other_direction_state(
    api,
):
    api.content_store.read_model.return_value = None
    api.span.update(
        {
            "ended_at": api.now - timedelta(minutes=3),
            "model_io_input_state": "dropped",
            "model_io_state": "dropped",
        },
    )
    response = await api.client.get(
        api.path.replace("direction=input", "direction=output"),
        headers={"X-User-Role": "manager"},
    )
    assert response.json() == {"status": "not_saved", "reason": "unknown"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored_kind",
    ["logical", "runtime", "legacy", "default", "foreign"],
)
@pytest.mark.parametrize("request_tenant", ["target", "operator"])
async def test_model_io_binds_logical_workspace_scope(
    api,
    stored_kind,
    request_tenant,
):
    from swe.config.context import (
        encode_scope_id,
        get_current_scope_id,
        get_current_tenant_id,
        resolve_runtime_tenant_id,
    )

    target = "default" if stored_kind == "default" else "target"
    runtime = resolve_runtime_tenant_id(target, "source")
    stored = {
        "logical": target,
        "runtime": runtime,
        "legacy": f"scope.v1.{runtime}",
        "default": runtime,
        "foreign": encode_scope_id(target, "other-source"),
    }[stored_kind]
    api.run["tenant_key"] = stored.encode()
    api.workspace.tenant_id = runtime
    original_chat = api.chat_manager.get_chat.return_value

    async def get_chat(_chat_id):
        assert get_current_tenant_id() == target
        assert get_current_scope_id() == encode_scope_id(target, "source")
        return original_chat

    api.chat_manager.get_chat.side_effect = get_chat
    response = await api.client.get(
        api.path,
        headers={
            "X-User-Role": "manager",
            "x-tenant": request_tenant,
            "x-user": "operator",
        },
    )
    if stored_kind == "foreign":
        assert response.status_code == 404
        api.content_store.read_model.assert_not_awaited()
        return
    assert response.status_code == 200, response.text
    if target != request_tenant:
        api.agent_manager.get_agent.assert_awaited_once_with(
            "agent",
            tenant_id=runtime,
        )
    else:
        api.agent_manager.get_agent.assert_not_awaited()
    assert (
        api.content_store.read_model.await_args.args[0].scope.tenant_id
        == stored
    )
