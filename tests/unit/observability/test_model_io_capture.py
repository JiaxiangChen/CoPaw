# -*- coding: utf-8 -*-
import io
from types import SimpleNamespace

import pytest

from swe.observability.context import bind_context
from swe.observability.emitter import JsonlEmitter
from swe.observability.instrumentation import (
    Observability,
    ObservabilityModelWrapper,
)
from swe.observability.models import Scope, ObservabilityContext


@pytest.mark.asyncio
async def test_model_io_capture_preserves_input_and_result(monkeypatch):
    from swe.observability import model_io

    documents = []

    class Reservation:
        def grow(self, size):
            return True

        def submit(self, payload):
            documents.append(payload)
            return True

        def discard(self, reason="capture"):
            pass

    class Store:
        def reserve(self, document):
            return Reservation()

    monkeypatch.setenv("SWE_AGENTOBS_MODEL_IO_ENABLED", "true")
    monkeypatch.setattr(model_io, "get_content_store", Store)
    monkeypatch.setattr(
        "swe.observability.instrumentation.default_emitter",
        lambda: JsonlEmitter(stream=io.StringIO()),
    )

    class Model:
        stream = False

        async def __call__(self, messages, **kwargs):
            return SimpleNamespace(
                content=[{"type": "text", "text": "answer"}],
            )

    context = (
        Observability()
        .admit_run(
            scope=Scope("svc", "source", "tenant", "agent"),
            business_ref={"chat_id": "chat"},
            enabled=True,
        )
        .new_attempt()
    )
    assert ObservabilityContext.from_carrier(
        context.to_carrier(),
    ).model_io_enabled
    with bind_context(context):
        await ObservabilityModelWrapper(
            Model(),
            provider_key="p",
            model_key="m",
        )(
            [{"role": "user", "content": "question"}],
            tools=[{"name": "tool"}],
        )
    assert documents[0]["messages"][0]["content"] == "question"
    assert documents[0]["kwargs"]["tools"][0]["name"] == "tool"
    assert documents[1]["result"]["content"][0]["text"] == "answer"
    assert documents[1]["completeness"] == "complete"
