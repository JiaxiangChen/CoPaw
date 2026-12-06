# -*- coding: utf-8 -*-
"""Best-effort content writes and exact, scoped Elasticsearch 6.6 reads."""

import asyncio
import hashlib
from collections import deque
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
import os
import re
from time import monotonic
from typing import Any, ClassVar

import httpx

from swe.performance_metrics import METRICS

DEFAULT_INDEX_TEMPLATE = "swe-content-v1"
_MIB = 1024 * 1024
_BASE_RESERVATION = 1024
# Account for the retained snapshot, JSON string and HTTP request bytes.
_BUFFER_FACTOR = 3
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ContentScope:
    service_unit_id: str
    source_id: str
    tenant_id: str
    agent_id: str


@dataclass(frozen=True)
class _Document:
    scope: ContentScope
    chat_id: str
    kind: ClassVar[str]

    @property
    def document_id(self) -> str:
        digest = sha256()
        for value in self.key:
            encoded = value.encode("utf-8")
            digest.update(len(encoded).to_bytes(4, "big"))
            digest.update(encoded)
        return digest.hexdigest()

    @property
    def partition_at(self) -> datetime:
        return self.occurred_at

    @property
    def write_params(self) -> dict[str, str]:
        return {"op_type": "create"}

    @property
    def identity(self) -> dict:
        return {
            "doc_kind": self.kind,
            **asdict(self.scope),
            "chat_id": self.chat_id,
        }

    @property
    def key(self) -> tuple[str, ...]:
        return (self.kind, *asdict(self.scope).values(), self.chat_id)


@dataclass(frozen=True)
class ModelDocument(_Document):
    run_id: str
    attempt_id: str
    span_id: str
    direction: str
    occurred_at: datetime
    kind: ClassVar[str] = "model_io"

    @property
    def key(self) -> tuple[str, ...]:
        return (*super().key, self.run_id, self.span_id, self.direction)

    @property
    def identity(self) -> dict:
        return {
            **super().identity,
            "run_id": self.run_id,
            "attempt_id": self.attempt_id,
            "span_id": self.span_id,
            "direction": self.direction,
        }

    @property
    def body_limit(self) -> int:
        return 16 * _MIB if self.direction == "input" else 4 * _MIB


@dataclass(frozen=True)
class ChatDocument(_Document):
    user_id: str
    message_key: str
    role: str
    occurred_at: datetime
    initial_occurred_at: datetime | None = None
    revision: int = 1
    kind: ClassVar[str] = "chat_message"
    body_limit: ClassVar[int] = 1 * _MIB

    @property
    def partition_at(self) -> datetime:
        return self.initial_occurred_at or self.occurred_at

    @property
    def write_params(self) -> dict[str, str]:
        if self.revision > 1:
            return {"version_type": "external", "version": str(self.revision)}
        return super().write_params

    @property
    def key(self) -> tuple[str, ...]:
        return (*super().key, self.user_id, self.message_key)

    @property
    def identity(self) -> dict:
        return {
            **super().identity,
            "user_id": self.user_id,
            "message_key": self.message_key,
            "role": self.role,
        }


Document = ModelDocument | ChatDocument


class ContentUnavailable(RuntimeError):
    """Storage could not answer the requested read."""


class ContentIdentityMismatch(RuntimeError):
    """Stored content did not match its expected immutable identity."""


class Reservation:
    """Own capacity from capture until the writer finishes or drops the item."""

    def __init__(self, store: "ContentStore", document: Document):
        self._store = store
        self.document = document
        self._size = 0
        self._charge = 0
        self._state = "capture"

    def grow(self, size: int) -> bool:
        return self.replace_size(self._size + size)

    def replace_size(self, size: int) -> bool:
        if self._state != "capture":
            return False
        charge = _BASE_RESERVATION + _BUFFER_FACTOR * size
        delta = charge - self._charge
        if (
            not 0 <= size <= self.document.body_limit
            or not self._store._charge(
                self.document.kind,
                delta,
            )
        ):
            self.discard("budget")
            return False
        self._size = size
        self._charge = charge
        return True

    def submit(self, payload: dict[str, Any]) -> bool:
        if self._state != "capture":
            return False
        if not self._store._accepting:
            self.discard("shutdown")
            return False
        self._state = "queued"
        self._store._enqueue(self, payload)
        return True

    def discard(self, reason: str = "capture") -> None:
        if self._state == "capture":
            self._finish(reason)

    def _finish(self, reason: str | None = None) -> None:
        if reason is not None:
            METRICS.record_content_drop(self.document.kind, reason)
        self._store._charge(self.document.kind, -self._charge)
        self._state = "finished"


class _BodyTooLarge(ValueError):
    pass


_JSON = json.JSONEncoder(ensure_ascii=False, allow_nan=False)


def _json_parts(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield '"'
        for offset in range(0, len(value), 4096):
            yield _JSON.encode(value[offset : offset + 4096])[1:-1]
        yield '"'
    elif isinstance(value, dict):
        yield "{"
        for index, (key, item) in enumerate(value.items()):
            if not isinstance(key, str):
                raise TypeError("JSON object keys must be strings")
            if index:
                yield ","
            yield from _json_parts(key)
            yield ":"
            yield from _json_parts(item)
        yield "}"
    elif isinstance(value, (tuple, list)):
        yield "["
        for index, item in enumerate(value):
            if index:
                yield ","
            yield from _json_parts(item)
        yield "]"
    else:
        yield _JSON.encode(value)


@dataclass(frozen=True)
class _Write:
    reservation: Reservation
    payload: dict[str, Any]
    queued_at: float

    def encode(self, deadline: float) -> bytes:
        document = self.reservation.document
        if isinstance(document, ChatDocument):
            return self._encode_fields(
                {"text": self.payload["text"]},
                deadline,
            )
        from ..observability.model_media import iter_media_references

        fields = {"payload": self.payload}
        manifest = _JSON.encode(
            {
                "identity": _model_identity_digest(document),
                "references": sorted(set(iter_media_references(self.payload))),
            },
        )
        try:
            return self._encode_fields(
                {**fields, "model_media_manifest": manifest},
                deadline,
            )
        except _BodyTooLarge:
            # Preserve snapshots near the existing byte limit.
            return self._encode_fields(fields, deadline)

    def _encode_fields(self, fields, deadline: float) -> bytes:
        document = self.reservation.document
        body = bytearray()
        limit = min(
            document.body_limit,
            self.reservation._size + _BASE_RESERVATION // _BUFFER_FACTOR,
        )
        for part in _json_parts(
            {
                **document.identity,
                "partition_at": document.partition_at.astimezone(
                    timezone.utc,
                ).isoformat(),
                "occurred_at": document.occurred_at.astimezone(
                    timezone.utc,
                ).isoformat(),
                **fields,
            },
        ):
            if monotonic() >= deadline:
                raise TimeoutError
            data = part.encode("utf-8")
            if len(body) + len(data) > limit:
                raise _BodyTooLarge
            body.extend(data)
        return bytes(body)


class ContentStore:
    """Single-event-loop writer with chat priority and shared byte accounting."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        index_template: str = DEFAULT_INDEX_TEMPLATE,
        budget_bytes: int = 64 * _MIB,
        chat_reserve_bytes: int = 8 * _MIB,
        timeout: float = 2.0,
    ):
        self._client = client
        self._document_endpoint = f"/{index_template}/_doc"
        self._budget = budget_bytes
        self._model_budget = budget_bytes - chat_reserve_bytes
        self._timeout = timeout
        self._used = {"chat_message": 0, "model_io": 0}
        self._queues: dict[str, deque[_Write]] = {
            kind: deque() for kind in self._used
        }
        self._ready = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._accepting = False
        self._visibility_probe = None
        self._next_visibility_probe = 0.0

    def _document_path(self, document: Document) -> str:
        return f"{self._document_endpoint}/{document.document_id}"

    async def __aenter__(self) -> "ContentStore":
        self._accepting = True
        self._worker = asyncio.create_task(self._run(), name="content-writer")
        return self

    async def __aexit__(self, *_exc) -> None:
        self._accepting = False
        self._ready.set()
        try:
            await asyncio.wait_for(self._worker, self._timeout)
        except asyncio.TimeoutError:
            pass
        finally:
            for queue in self._queues.values():
                while queue:
                    queue.popleft().reservation._finish("shutdown")
            if self._visibility_probe is not None:
                self._visibility_probe.cancel()
                await asyncio.gather(
                    self._visibility_probe,
                    return_exceptions=True,
                )
            self._idle.set()

    @property
    def reserved_bytes(self) -> int:
        return sum(self._used.values())

    def _charge(self, kind: str, delta: int) -> bool:
        if delta > 0 and (
            self.reserved_bytes + delta > self._budget
            or (
                kind == "model_io"
                and self._used[kind] + delta > self._model_budget
            )
        ):
            return False
        self._used[kind] += delta
        return True

    def reserve(self, document: Document) -> Reservation | None:
        if not self._accepting:
            METRICS.record_content_drop(document.kind, "shutdown")
            return None
        reservation = Reservation(self, document)
        return reservation if reservation.grow(0) else None

    def _enqueue(
        self,
        reservation: Reservation,
        payload: dict[str, Any],
    ) -> None:
        self._queues[reservation.document.kind].append(
            _Write(reservation, payload, monotonic()),
        )
        self._idle.clear()
        self._ready.set()

    async def join(self) -> None:
        await self._idle.wait()

    async def _run(self) -> None:
        while True:
            await self._ready.wait()
            self._ready.clear()
            while (
                queue := self._queues["chat_message"]
                or self._queues["model_io"]
            ):
                await self._write(queue.popleft())
            self._idle.set()
            if not self._accepting:
                return

    async def _write(self, item: _Write) -> None:
        document = item.reservation.document
        reason = "shutdown"
        try:
            deadline = monotonic() + self._timeout
            body = await asyncio.to_thread(item.encode, deadline)
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise asyncio.TimeoutError
            response = await asyncio.wait_for(
                self._client.put(
                    self._document_path(document),
                    params=document.write_params,
                    content=body,
                    headers={"Content-Type": "application/json"},
                ),
                remaining,
            )
            reason = (
                None
                if response.is_success or response.status_code == 409
                else "http"
            )
            if reason is None:
                METRICS.increment(f"content_{document.kind}_written")
            if response.is_success and isinstance(document, ChatDocument):
                self._sample_visibility(document)
        except _BodyTooLarge:
            reason = "budget"
        except (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException):
            reason = "timeout"
        except httpx.HTTPError:
            reason = "connection"
        except (TypeError, ValueError, RecursionError, KeyError):
            reason = "encoding"
        except Exception:
            reason = "unexpected"
            logger.warning("Unexpected content writer failure")
        finally:
            item.reservation._finish(reason)
            METRICS.record_content_timing(
                document.kind,
                "write",
                monotonic() - item.queued_at,
            )

    def _sample_visibility(self, document: ChatDocument) -> None:
        now = monotonic()
        if not self._accepting or now < self._next_visibility_probe:
            return
        self._next_visibility_probe = now + 30
        self._visibility_probe = asyncio.create_task(
            self._measure_visibility(document),
            name="content-visibility-probe",
        )

    async def _measure_visibility(self, document: ChatDocument) -> None:
        # A non-realtime GET checks the refreshed shard without waiting in the writer.
        deadline = monotonic() + 5
        try:
            while deadline - monotonic() > 0.25:
                await asyncio.sleep(0.25)
                response = await asyncio.wait_for(
                    self._client.get(
                        self._document_path(document),
                        params={"realtime": "false", "_source": "false"},
                    ),
                    max(0, deadline - monotonic()),
                )
                if response.status_code == 404:
                    continue
                response.raise_for_status()
                METRICS.record_content_timing(
                    document.kind,
                    "search_visible",
                    (
                        datetime.now(timezone.utc) - document.occurred_at
                    ).total_seconds(),
                )
                return
        except (asyncio.TimeoutError, httpx.HTTPError):
            pass

    async def search_messages(self, scope, user_id, query, offset, size):
        from .search import search_messages

        return await search_messages(
            self._client,
            self._timeout,
            f"{self._document_endpoint}/_search",
            scope,
            user_id,
            query,
            offset,
            size,
        )

    async def model_contains_media(
        self,
        document: ModelDocument,
        reference: str,
    ) -> bool:
        try:
            response = await asyncio.wait_for(
                self._client.get(
                    self._document_path(document),
                    params={
                        "stored_fields": "model_media_manifest",
                        "_source": "false",
                    },
                ),
                self._timeout,
            )
            body = response.json()
            if response.status_code == 404 and _is_missing(body):
                return False
            response.raise_for_status()
            values = body.get("fields", {}).get("model_media_manifest")
            if values is not None:
                manifest = json.loads(values[0])
                if manifest["identity"] != _model_identity_digest(document):
                    raise ContentIdentityMismatch
                references = manifest["references"]
                if not isinstance(references, list):
                    raise ContentUnavailable
                return reference in references
        except (
            asyncio.TimeoutError,
            httpx.HTTPError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
        ) as exc:
            raise ContentUnavailable from exc

        from ..observability.model_media import contains_media_reference

        return contains_media_reference(
            await self.read_model(document),
            reference,
        )

    async def read_model(self, document: ModelDocument) -> dict | None:
        try:
            response = await asyncio.wait_for(
                self._client.get(self._document_path(document)),
                self._timeout,
            )
            body = response.json()
            if response.status_code == 404 and _is_missing(body):
                return None
            response.raise_for_status()
            source = body["_source"]
            if not isinstance(source, dict) or any(
                source.get(key) != value
                for key, value in document.identity.items()
            ):
                raise ContentIdentityMismatch
            payload = source["payload"]
            if not isinstance(payload, dict):
                raise ContentUnavailable
            return payload
        except (
            asyncio.TimeoutError,
            httpx.HTTPError,
            ValueError,
            TypeError,
            KeyError,
        ) as exc:
            raise ContentUnavailable from exc


def _model_identity_digest(document: ModelDocument) -> str:
    encoded = json.dumps(document.identity, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _is_missing(body: Any) -> bool:
    return isinstance(body, dict) and body.get("found") is False


_content_store: ContentStore | None = None


def get_content_store() -> ContentStore | None:
    return _content_store


async def start_content_store() -> ContentStore | None:
    """Set up the process client even when both content capture flags are off."""
    global _content_store
    url = os.getenv("SWE_CONTENT_ELASTICSEARCH_URL", "").strip()
    if not url:
        return None
    try:
        parsed_url = httpx.URL(url)
    except httpx.InvalidURL:
        logger.warning("Invalid SWE_CONTENT_ELASTICSEARCH_URL")
        return None
    if parsed_url.scheme not in ("http", "https") or not parsed_url.host:
        logger.warning("Invalid SWE_CONTENT_ELASTICSEARCH_URL")
        return None
    index_template = os.getenv(
        "SWE_CONTENT_ELASTICSEARCH_INDEX_TEMPLATE",
        DEFAULT_INDEX_TEMPLATE,
    )
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+", index_template) or (
        index_template in {".", "..", "_all"}
    ):
        logger.warning("Invalid SWE_CONTENT_ELASTICSEARCH_INDEX_TEMPLATE")
        return None
    username = os.getenv("SWE_CONTENT_ELASTICSEARCH_USERNAME")
    auth = (
        None
        if username is None
        else (
            username,
            os.getenv("SWE_CONTENT_ELASTICSEARCH_PASSWORD", ""),
        )
    )
    client = httpx.AsyncClient(
        base_url=parsed_url,
        auth=auth,
        transport=httpx.AsyncHTTPTransport(retries=0),
        follow_redirects=False,
        trust_env=False,
    )
    _content_store = await ContentStore(
        client,
        index_template=index_template,
    ).__aenter__()
    return _content_store


async def stop_content_store(store: ContentStore | None) -> None:
    global _content_store
    if store is None:
        return
    if _content_store is store:
        _content_store = None
    try:
        await store.__aexit__(None, None, None)
    finally:
        await store._client.aclose()
