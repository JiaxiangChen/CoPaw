# -*- coding: utf-8 -*-
"""OpenAI request snapshots follow actual SDK attempts."""

import asyncio
import io
from types import SimpleNamespace as Obj

import pytest
from pydantic import BaseModel

from swe.observability.context import bind_context
from swe.observability.emitter import JsonlEmitter
from swe.observability.instrumentation import (
    ObservabilityModelWrapper,
    observe_openai_response,
    record_model_retry,
)
from swe.observability.models import ObservabilityContext, Scope
from swe.providers.openai_chat_model_compat import _ObservableOpenAICompletions


@pytest.fixture
def snapshots(monkeypatch):
    from swe.observability import model_io

    documents = []

    class Reservation:
        def __init__(self, document):
            self.document = document

        def grow(self, size):
            return True

        def replace_size(self, size):
            return True

        def submit(self, payload):
            documents.append((self.document, payload))
            return True

        def discard(self, reason="capture"):
            pass

    class Store:
        def reserve(self, document):
            return Reservation(document)

    monkeypatch.setattr(model_io, "get_content_store", Store)
    monkeypatch.setattr(
        "swe.observability.instrumentation.default_emitter",
        lambda: JsonlEmitter(stream=io.StringIO()),
    )
    return documents


def context():
    return ObservabilityContext.new_run(
        capture_enabled=True,
        model_io_enabled=True,
        scope=Scope("svc", "source", "tenant", "agent"),
        business_ref={"chat_id": "chat"},
    ).new_attempt()


class Answer(BaseModel):
    value: str


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["create", "parse", "stream"])
async def test_actual_openai_boundary_captures_kwargs_and_response(
    snapshots,
    method,
):
    class Manager:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    class SDK:
        async def create(self, **kwargs):
            return Obj(
                choices=[
                    Obj(message=Obj(content="answer"), finish_reason="stop"),
                ],
            )

        async def parse(self, **kwargs):
            return Obj(
                choices=[
                    Obj(
                        message=Obj(
                            content="answer",
                            parsed=Answer(value="yes"),
                        ),
                        finish_reason="stop",
                    ),
                ],
            )

        def stream(self, **kwargs):
            return Manager()

    completion = _ObservableOpenAICompletions(SDK())

    class Model:
        stream = False

        async def __call__(self, messages):
            kwargs = {
                "model": "model",
                "messages": messages,
                "temperature": 0.2,
                "response_format": Answer,
            }
            if method == "stream":
                async with completion.stream(**kwargs):
                    observe_openai_response(
                        Obj(
                            choices=[
                                Obj(
                                    index=0,
                                    delta=Obj(content="answer"),
                                    finish_reason="stop",
                                ),
                            ],
                        ),
                    )
            else:
                await getattr(completion, method)(**kwargs)
            return Obj(content=[{"type": "text", "text": "answer"}])

    with bind_context(context()):
        await ObservabilityModelWrapper(
            Model(),
            provider_key="p",
            model_key="m",
            count_requests=True,
        )([{"role": "user", "content": "question"}])
    request_docs = [
        (d, p)
        for d, p in snapshots
        if p["boundary"] == "model.request_attempt"
    ]
    assert len(request_docs) == 2
    assert request_docs[0][1]["kwargs"]["temperature"] == 0.2
    assert (
        request_docs[0][1]["kwargs"]["response_format"]["properties"]["value"][
            "type"
        ]
        == "string"
    )
    assert (
        request_docs[1][1]["result"]["choices"][0]["message"]["content"]
        == "answer"
    )
    assert request_docs[0][0].span_id == request_docs[1][0].span_id


@pytest.mark.asyncio
async def test_retry_and_partial_tool_deltas_are_isolated(snapshots):
    class SDK:
        async def create(self, **kwargs):
            return Obj(choices=[])

    completion = _ObservableOpenAICompletions(SDK())

    class Model:
        stream = False

        async def __call__(self, messages):
            await completion.create(
                model="m",
                messages=messages,
                temperature=0,
            )
            record_model_retry(1, "empty", 0)
            await completion.create(
                model="m",
                messages=messages,
                temperature=1,
                stream=True,
            )
            for fragment in ('{"x":', "1}"):
                observe_openai_response(
                    Obj(
                        choices=[
                            Obj(
                                index=0,
                                delta=Obj(
                                    tool_calls=[
                                        Obj(
                                            index=0,
                                            id=(
                                                "call"
                                                if fragment.startswith("{")
                                                else None
                                            ),
                                            function=Obj(
                                                name=(
                                                    "tool"
                                                    if fragment.startswith("{")
                                                    else None
                                                ),
                                                arguments=fragment,
                                            ),
                                        ),
                                    ],
                                ),
                                finish_reason=None,
                            ),
                        ],
                    ),
                )
            raise asyncio.CancelledError()

    with bind_context(context()):
        with pytest.raises(asyncio.CancelledError):
            await ObservabilityModelWrapper(
                Model(),
                provider_key="p",
                model_key="m",
                count_requests=True,
            )([])
    attempts = [
        (d, p)
        for d, p in snapshots
        if p["boundary"] == "model.request_attempt"
    ]
    assert len(attempts) == 4
    assert attempts[0][0].span_id != attempts[2][0].span_id
    assert attempts[0][1]["kwargs"]["temperature"] == 0
    assert attempts[2][1]["kwargs"]["temperature"] == 1
    assert attempts[1][1]["result"]["choices"] == []
    assert attempts[1][1]["completeness"] == "complete"
    assert (
        attempts[3][1]["result"]["choices"][0]["message"]["tool_calls"][0][
            "function"
        ]["arguments"]
        == '{"x":1}'
    )
    assert attempts[3][1]["completeness"] == "partial"


@pytest.mark.asyncio
async def test_parallel_requests_keep_their_own_documents(snapshots):
    class SDK:
        async def create(self, **kwargs):
            await asyncio.sleep(0)
            return Obj(
                choices=[
                    Obj(
                        message=Obj(content=kwargs["model"]),
                        finish_reason="stop",
                    ),
                ],
            )

    completion = _ObservableOpenAICompletions(SDK())

    class Model:
        stream = False

        async def __call__(self, messages):
            await completion.create(
                model=messages[0]["content"],
                messages=messages,
            )
            return Obj(
                content=[{"type": "text", "text": messages[0]["content"]}],
            )

    async def invoke(name):
        with bind_context(context()):
            await ObservabilityModelWrapper(
                Model(),
                provider_key="p",
                model_key="m",
                count_requests=True,
            )([{"role": "user", "content": name}])

    await asyncio.gather(invoke("one"), invoke("two"))
    attempts = [
        (d, p)
        for d, p in snapshots
        if p["boundary"] == "model.request_attempt"
    ]
    inputs = {
        d.span_id: p["kwargs"]["model"]
        for d, p in attempts
        if d.direction == "input"
    }
    outputs = {
        d.span_id: p["result"]["choices"][0]["message"]["content"]
        for d, p in attempts
        if d.direction == "output"
    }
    assert len(inputs) == 2
    assert inputs == outputs


@pytest.mark.asyncio
async def test_successful_retry_keeps_empty_and_successful_outputs(snapshots):
    class SDK:
        async def create(self, **kwargs):
            return Obj(
                choices=(
                    []
                    if kwargs["temperature"] == 0
                    else [
                        Obj(
                            message=Obj(content="success"),
                            finish_reason="stop",
                        ),
                    ]
                ),
            )

    completion = _ObservableOpenAICompletions(SDK())

    class Model:
        stream = False

        async def __call__(self, messages):
            await completion.create(
                model="m",
                messages=messages,
                temperature=0,
            )
            record_model_retry(1, "empty", 0)
            await completion.create(
                model="m",
                messages=messages,
                temperature=1,
            )
            return Obj(content=[{"type": "text", "text": "success"}])

    with bind_context(context()):
        await ObservabilityModelWrapper(
            Model(),
            provider_key="p",
            model_key="m",
            count_requests=True,
        )([])
    outputs = [p for d, p in snapshots if d.direction == "output"]
    attempts = [p for p in outputs if p["boundary"] == "model.request_attempt"]
    assert attempts[0]["result"]["choices"] == []
    assert (
        attempts[1]["result"]["choices"][0]["message"]["content"] == "success"
    )
    assert (
        next(p for p in outputs if p["boundary"] == "model.call")["result"][
            "content"
        ][0]["text"]
        == "success"
    )


@pytest.mark.asyncio
async def test_real_compat_model_records_request_before_normalization(
    snapshots,
):
    from openai.types.chat import ChatCompletion
    from swe.providers.openai_chat_model_compat import OpenAIChatModelCompat

    response = ChatCompletion.model_validate(
        {
            "id": "response",
            "object": "chat.completion",
            "created": 1,
            "model": "actual",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "raw answer"},
                },
            ],
        },
    )

    class SDK:
        async def create(self, **kwargs):
            return response

    model = OpenAIChatModelCompat("model", api_key="test", stream=False)
    model.client = Obj(chat=Obj(completions=SDK()))
    with bind_context(context()):
        result = await ObservabilityModelWrapper(
            model,
            provider_key="p",
            model_key="m",
            count_requests=True,
        )([{"role": "user", "content": "question"}], temperature=0.3)
    assert result.content[0]["text"] == "raw answer"
    requests = [
        (d, p)
        for d, p in snapshots
        if p["boundary"] == "model.request_attempt"
    ]
    assert requests[0][1]["kwargs"]["temperature"] == 0.3
    assert (
        requests[1][1]["result"]["choices"][0]["message"]["content"]
        == "raw answer"
    )


@pytest.mark.asyncio
async def test_real_compat_stream_merges_chunks(snapshots):
    from openai.types.chat import ChatCompletionChunk
    from swe.providers.openai_chat_model_compat import OpenAIChatModelCompat

    chunks = [
        ChatCompletionChunk.model_validate(
            {
                "id": "resp",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "m",
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": text, "refusal": text},
                        "finish_reason": reason,
                    }
                ],
            }
        )
        for text, reason in [("hello", None), (" world", "stop")]
    ]

    class Stream:
        async def __aenter__(self):
            self.iterator = iter(chunks)
            return self

        async def __aexit__(self, *args):
            return None

        def __aiter__(self):
            return self

        async def __anext__(self):
            try:
                return next(self.iterator)
            except StopIteration as exc:
                raise StopAsyncIteration from exc

    class SDK:
        async def create(self, **kwargs):
            return Stream()

    model = OpenAIChatModelCompat("model", api_key="test", stream=True)
    model.client = Obj(chat=Obj(completions=SDK()))
    with bind_context(context()):
        stream = await ObservabilityModelWrapper(
            model, provider_key="p", model_key="m", count_requests=True
        )([{"role": "user", "content": "question"}])
        results = [result async for result in stream]
    assert results[-1].content[0]["text"] == "hello world"
    output = next(
        p
        for d, p in snapshots
        if d.direction == "output" and p["boundary"] == "model.request_attempt"
    )
    assert (
        output["result"]["choices"][0]["message"]["content"] == "hello world"
    )
    assert (
        output["result"]["choices"][0]["message"]["refusal"] == "hello world"
    )
    assert output["completeness"] == "complete"


@pytest.mark.asyncio
async def test_openai_media_payloads_are_sanitized(snapshots):
    class SDK:
        async def create(self, **kwargs):
            return Obj(
                choices=[Obj(message=Obj(audio={"data": "output-secret"}))],
            )

    completion = _ObservableOpenAICompletions(SDK())

    class Model:
        stream = False

        async def __call__(self, messages):
            return await completion.create(model="model", messages=messages)

    messages = [
        {
            "role": "user",
            "content": [
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,input-secret"},
                },
                {
                    "type": "input_audio",
                    "input_audio": {"data": "audio-secret", "format": "wav"},
                },
            ],
        }
    ]
    with bind_context(context()):
        await ObservabilityModelWrapper(
            Model(),
            provider_key="p",
            model_key="m",
            count_requests=True,
        )(messages)

    request_payloads = [
        p for _, p in snapshots if p["boundary"] == "model.request_attempt"
    ]
    assert len(request_payloads) == 2
    assert "secret" not in repr(request_payloads)
    blocks = request_payloads[0]["kwargs"]["messages"][0]["content"]
    assert blocks == [
        {"type": "image", "media_reference": None},
        {"type": "audio", "media_reference": None},
    ]
    assert request_payloads[1]["result"]["choices"][0]["message"]["audio"] == {
        "type": "audio",
        "media_reference": None,
    }


def test_streamed_refusal_fragments_are_combined():
    from swe.observability.model_io import _merge_delta

    message = {}
    _merge_delta(message, {"refusal": "I cannot "})
    _merge_delta(message, {"refusal": "help with that."})
    assert message["refusal"] == "I cannot help with that."
