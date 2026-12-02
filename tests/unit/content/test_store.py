# -*- coding: utf-8 -*-
import asyncio
from datetime import datetime, timedelta, timezone
import json

import httpx
import pytest

from swe.content.store import (
    ChatDocument,
    ContentIdentityMismatch,
    ContentScope,
    ContentStore,
    ContentUnavailable,
    ModelDocument,
)

SCOPE = ContentScope("service", "source", "tenant", "agent")
NOW = datetime(2026, 12, 1, 1, tzinfo=timezone(timedelta(hours=8)))


def model(span="span"):
    return ModelDocument(SCOPE, "chat", "run", "attempt", span, "input", NOW)


def chat():
    return ChatDocument(SCOPE, "chat", "user", "message", "assistant", NOW)


@pytest.mark.asyncio
async def test_conditionally_writes_chat_before_model_and_reads_exact_day():
    writes = []
    stored = {}

    def handler(request):
        path = request.url.path
        if request.method == "PUT":
            assert dict(request.url.params) == {"op_type": "create"}
            document = json.loads(request.content)
            writes.append(document)
            if path in stored:
                return httpx.Response(409)
            stored[path] = document
            return httpx.Response(201)
        assert path.startswith("/swe-content-v1-2026.11.30/_doc/")
        return httpx.Response(200, json={"_source": stored[path]})

    async with httpx.AsyncClient(
        base_url="http://es",
        transport=httpx.MockTransport(handler),
    ) as client:
        async with ContentStore(client) as store:
            contents = {"messages": [{"content": "原值"}]}
            for document, payload in [
                (model(), contents),
                (chat(), {"text": "visible"}),
                (model(), contents),
            ]:
                lease = store.reserve(document)
                assert lease.grow(256)
                assert lease.submit(payload)
            await store.join()
            assert [item["doc_kind"] for item in writes] == [
                "chat_message",
                "model_io",
                "model_io",
            ]
            assert await store.read_model(model()) == contents
            stored[model().path]["tenant_id"] = "different"
            with pytest.raises(ContentIdentityMismatch):
                await store.read_model(model())


@pytest.mark.asyncio
async def test_model_media_manifest_avoids_body_and_falls_back_for_old_documents():
    document = model()
    stored = {}
    reads = []
    payload = {
        "messages": [
            {"type": "image", "media_reference": "/uploads/example.png"},
        ],
    }

    def handler(request):
        if request.method == "PUT":
            stored.update(json.loads(request.content))
            return httpx.Response(201)
        reads.append(dict(request.url.params))
        if request.url.params.get("_source") == "false":
            manifest = stored.get("model_media_manifest")
            fields = {"model_media_manifest": [manifest]} if manifest else {}
            return httpx.Response(200, json={"fields": fields})
        return httpx.Response(200, json={"_source": stored})

    async with httpx.AsyncClient(
        base_url="http://es",
        transport=httpx.MockTransport(handler),
    ) as client:
        async with ContentStore(client) as store:
            lease = store.reserve(document)
            assert lease.grow(512)
            assert lease.submit(payload)
            await store.join()

            assert await store.model_contains_media(
                document,
                "/uploads/example.png",
            )
            assert not await store.model_contains_media(
                document,
                "/uploads/other.png",
            )
            restricted = {
                "_source": "false",
                "stored_fields": "model_media_manifest",
            }
            assert reads == [restricted, restricted]

            manifest = json.loads(stored["model_media_manifest"])
            manifest["identity"] = "different"
            stored["model_media_manifest"] = json.dumps(manifest)
            with pytest.raises(ContentIdentityMismatch):
                await store.model_contains_media(
                    document,
                    "/uploads/example.png",
                )
            assert reads[-1] == restricted

            stored.pop("model_media_manifest")
            assert await store.model_contains_media(
                document,
                "/uploads/example.png",
            )
            assert reads[-2:] == [restricted, {}]


@pytest.mark.asyncio
async def test_releases_budget_after_timeout_and_reserves_capacity_for_chat():
    attempts = []

    async def handler(request):
        attempts.append(request.method)
        await asyncio.sleep(10)

    async with httpx.AsyncClient(
        base_url="http://es",
        transport=httpx.MockTransport(handler),
    ) as client:
        async with ContentStore(
            client,
            budget_bytes=8192,
            chat_reserve_bytes=4096,
            timeout=0.01,
        ) as store:
            too_large = store.reserve(model("large"))
            assert not too_large.grow(8192)
            capture = store.reserve(model())
            assert capture.grow(700)
            assert capture.submit({"messages": []})
            message = store.reserve(chat())
            assert message.grow(800)
            assert message.submit({"text": "visible"})
            await store.join()
            assert attempts == ["PUT", "PUT"]
            assert store.reserved_bytes == 0
            with pytest.raises(ContentUnavailable):
                await store.read_model(model())
            assert attempts == ["PUT", "PUT", "GET"]


@pytest.mark.asyncio
async def test_missing_document_is_distinct_from_missing_service_route():
    responses = iter(
        [
            httpx.Response(404, json={"found": False}),
            httpx.Response(
                404,
                json={"error": {"type": "index_not_found_exception"}},
            ),
            httpx.Response(404, text="unknown gateway route"),
        ],
    )
    async with httpx.AsyncClient(
        base_url="http://es",
        transport=httpx.MockTransport(lambda _: next(responses)),
    ) as client:
        async with ContentStore(client) as store:
            assert await store.read_model(model()) is None
            assert await store.read_model(model()) is None
            with pytest.raises(ContentUnavailable):
                await store.read_model(model())


@pytest.mark.asyncio
async def test_transfer_exception_and_encoded_overflow_do_not_stop_writer():
    attempted = []

    def handler(request):
        attempted.append(request.url.path)
        if len(attempted) == 1:
            raise RuntimeError("transport failure")
        return httpx.Response(201)

    async with httpx.AsyncClient(
        base_url="http://es",
        transport=httpx.MockTransport(handler),
    ) as client:
        async with ContentStore(client) as store:
            for span, text in [
                ("large", "\0" * 2048),
                ("failed", "first"),
                ("succeeded", "survives"),
            ]:
                lease = store.reserve(model(span))
                assert lease.grow(len(text) * 4 + 400)
                assert lease.submit({"text": text})
            await asyncio.wait_for(store.join(), 1)
            assert attempted == [model("failed").path, model("succeeded").path]
            assert store.reserved_bytes == 0
