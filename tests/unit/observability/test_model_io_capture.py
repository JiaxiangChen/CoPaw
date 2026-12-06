# -*- coding: utf-8 -*-
import io
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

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

    class Answer(BaseModel):
        value: str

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
            structured_model=Answer,
        )
    assert documents[0]["messages"][0]["content"] == "question"
    assert documents[0]["kwargs"]["tools"][0]["name"] == "tool"
    assert (
        documents[0]["kwargs"]["structured_model"]["properties"]["value"][
            "type"
        ]
        == "string"
    )
    assert documents[1]["result"]["content"][0]["text"] == "answer"
    assert documents[1]["completeness"] == "complete"


@pytest.mark.asyncio
async def test_failed_stream_retains_only_delivered_output(monkeypatch):
    from swe.observability import model_io
    from swe.observability.instrumentation import (
        record_model_response_observation,
    )

    documents = []

    class Reservation:
        def grow(self, size):
            return True

        def replace_size(self, size):
            return True

        def submit(self, payload):
            documents.append(payload)
            return True

        def discard(self, reason="capture"):
            pass

    class Store:
        def reserve(self, document):
            return Reservation()

    monkeypatch.setattr(model_io, "get_content_store", Store)
    monkeypatch.setattr(
        "swe.observability.instrumentation.default_emitter",
        lambda: JsonlEmitter(stream=io.StringIO()),
    )

    class Model:
        stream = True

        async def __call__(self, messages):
            async def chunks():
                yield SimpleNamespace(
                    content=[{"type": "text", "text": "partial"}]
                )
                record_model_response_observation(SimpleNamespace(content=[]))
                raise RuntimeError("failure")

            return chunks()

    context = ObservabilityContext.new_run(
        capture_enabled=True,
        model_io_enabled=True,
        scope=Scope("svc", "source", "tenant", "agent"),
        business_ref={"chat_id": "chat"},
    ).new_attempt()
    with bind_context(context):
        stream = await ObservabilityModelWrapper(
            Model(), provider_key="p", model_key="m"
        )([])
        with pytest.raises(RuntimeError):
            async for _ in stream:
                pass
    assert documents[1]["result"]["content"][0]["text"] == "partial"
    assert documents[1]["completeness"] == "partial"


@pytest.mark.parametrize(
    "observability,model_io,expected",
    [
        (False, False, False),
        (False, True, False),
        (True, False, False),
        (True, True, True),
    ],
)
def test_admission_freezes_both_switches(
    monkeypatch, observability, model_io, expected
):
    monkeypatch.setenv("SWE_AGENTOBS_ENABLED", str(observability))
    monkeypatch.setenv("SWE_AGENTOBS_MODEL_IO_ENABLED", str(model_io))
    context = Observability().prepare_run(
        scope=Scope("svc", "source", "tenant", "agent")
    )
    monkeypatch.setenv("SWE_AGENTOBS_MODEL_IO_ENABLED", "false")
    restored = ObservabilityContext.from_carrier(context.to_carrier())
    assert restored.new_attempt().model_io_enabled is expected
