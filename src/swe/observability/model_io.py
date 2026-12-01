# -*- coding: utf-8 -*-
"""Bounded snapshots at the logical model boundary."""

from datetime import datetime

from pydantic import BaseModel

from swe.content.store import ContentScope, ModelDocument, get_content_store

from .model_media import media_descriptor


class _BudgetExceeded(Exception):
    pass


def _copy(value, reservation, seen=None):
    """Copy supported values while charging before retaining each value."""
    descriptor = media_descriptor(value)
    if descriptor is not None:
        value = descriptor
    if seen is None:
        seen = set()
    if value is None or isinstance(value, (bool, int, float)):
        if not reservation.grow(32):
            raise _BudgetExceeded
        return value
    if isinstance(value, str):
        if not reservation.grow(len(value) * 4 + 16):
            raise _BudgetExceeded
        return value
    if isinstance(value, bytes):
        # Binary content is represented by its type, never copied into ES.
        return {"type": "binary", "available": False}
    if isinstance(value, type) and issubclass(value, BaseModel):
        return _copy(value.model_json_schema(), reservation, seen)
    identity = id(value)
    if identity in seen:
        return None
    seen.add(identity)
    try:
        if isinstance(value, (list, tuple)):
            if not reservation.grow(len(value) * 8 + 64):
                raise _BudgetExceeded
            return [_copy(item, reservation, seen) for item in value]
        if isinstance(value, dict):
            if not reservation.grow(len(value) * 64 + 64):
                raise _BudgetExceeded
            result = {}
            for key, item in value.items():
                if isinstance(key, str):
                    if not reservation.grow(len(key) * 4 + 16):
                        raise _BudgetExceeded
                    result[key] = _copy(item, reservation, seen)
            return result
        fields = getattr(value, "__dict__", None)
        if isinstance(fields, dict):
            return _copy(
                {
                    key: item
                    for key, item in fields.items()
                    if not key.startswith("_")
                },
                reservation,
                seen,
            )
        return None
    finally:
        seen.remove(identity)


class ModelCapture:
    def __init__(self, span):
        self.span = span
        self.output = None
        self.result = None
        self.finished = False
        context = span._context
        try:
            self.store = (
                get_content_store() if context.model_io_enabled else None
            )
        except Exception:
            self.store = None

    def _reserve(self, direction):
        context = self.span._context
        chat_id = context.business_ref.get("chat_id")
        if not self.store or not chat_id or not context.obs_attempt_id:
            return None
        scope = context.scope
        return self.store.reserve(
            ModelDocument(
                scope=ContentScope(
                    scope.service_unit_id,
                    scope.source_id,
                    scope.tenant_id,
                    scope.agent_id,
                ),
                chat_id=chat_id,
                run_id=context.obs_run_id,
                attempt_id=context.obs_attempt_id,
                span_id=self.span.span_id,
                direction=direction,
                occurred_at=datetime.fromisoformat(
                    self.span._started_at.replace("Z", "+00:00"),
                ),
            ),
        )

    def input(self, messages, args, kwargs):
        try:
            reservation = self._reserve("input")
            if reservation:
                try:
                    payload = _copy(
                        {
                            "version": 1,
                            "boundary": "model.call",
                            "messages": messages,
                            "args": args,
                            "kwargs": kwargs,
                        },
                        reservation,
                    )
                    reservation.submit(payload)
                except Exception:
                    reservation.discard()
            self.output = self._reserve("output")
        except Exception:
            self.output = None

    def observe(self, value):
        if not self.output:
            return
        try:
            # AgentScope streams expose cumulative model responses.
            if self.result is not None:
                self.result = None
                self.output.replace_size(0)
            self.result = _copy(value, self.output)
        except Exception:
            self.output.discard()
            self.output = None
            self.result = None

    def finish(self, complete):
        if self.finished:
            return
        self.finished = True
        if self.output:
            try:
                self.output.submit(
                    {
                        "version": 1,
                        "boundary": "model.call",
                        "completeness": "complete" if complete else "partial",
                        "result": self.result,
                    },
                )
            except Exception:
                self.output.discard()
            self.output = None
