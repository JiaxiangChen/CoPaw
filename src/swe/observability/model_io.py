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
        # Account for the retained descriptor even when the binary is empty.
        if not reservation.grow(256):
            raise _BudgetExceeded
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
        public_only = not isinstance(value, dict)
        fields = getattr(value, "__dict__", None) if public_only else value
        return (
            _copy_fields(fields, reservation, seen, public_only=public_only)
            if isinstance(fields, dict)
            else None
        )
    finally:
        seen.remove(identity)


def _copy_fields(fields, reservation, seen, *, public_only):
    if not reservation.grow(len(fields) * 64 + 64):
        raise _BudgetExceeded
    result = {}
    for key, item in fields.items():
        if not isinstance(key, str) or (public_only and key.startswith("_")):
            continue
        if not reservation.grow(len(key) * 4 + 16):
            raise _BudgetExceeded
        if key == "audio" and isinstance(item, dict) and "data" in item:
            # This SDK output contains encoded sound with no stable local reference.
            item = {"type": "audio", "media_reference": None}
        result[key] = _copy(item, reservation, seen)
    return result


class ModelCapture:
    """有界捕获一次逻辑模型调用的输入与输出快照。

    ``state`` 记录最终写入结果，供查询侧区分采集关闭、适配器不支持、
    队列/预算丢弃、部分输出与已保存，避免把缺失原因笼统标成未知。
    """

    def __init__(self, span):
        self.span = span
        self.output = None
        self.result = None
        self.finished = False
        self.state = None
        context = span._context
        try:
            self.store = (
                get_content_store() if context.model_io_enabled else None
            )
        except Exception:
            self.store = None

    def _reserve(self, direction):
        context = self.span._context
        if not context.model_io_enabled:
            self.state = "disabled"
            return None
        chat_id = context.business_ref.get("chat_id")
        if not self.store or not chat_id or not context.obs_attempt_id:
            self.state = "unavailable"
            return None
        scope = context.scope
        try:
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
        except Exception:
            self.state = "dropped"
            return None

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
                    self.state = "dropped"
            self.output = self._reserve("output")
        except Exception:
            self.output = None
            self.state = "dropped"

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
            self.state = "dropped"

    def finish(self, complete):
        if self.finished:
            return self.state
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
                self.state = "saved" if complete else "partial"
            except Exception:
                self.output.discard()
                self.state = "dropped"
            self.output = None
        elif self.state is None:
            self.state = "unknown"
        return self.state


def _merge_delta(target, delta):
    """Merge OpenAI delta fields, retaining indexed tool calls in order."""
    for key, value in delta.items():
        if value is None:
            continue
        if key == "tool_calls" and isinstance(value, list):
            calls = target.setdefault(key, [])
            for item in value:
                index = item.get("index", 0)
                existing = next(
                    (call for call in calls if call.get("index") == index),
                    None,
                )
                if existing is None:
                    existing = {"index": index}
                    calls.append(existing)
                _merge_delta(existing, item)
        elif isinstance(value, dict):
            _merge_delta(target.setdefault(key, {}), value)
        elif key in {
            "content",
            "reasoning",
            "reasoning_content",
            "refusal",
            "arguments",
            "name",
        } and isinstance(value, str):
            target[key] = target.get(key, "") + value
        else:
            target[key] = value


class RequestCapture(ModelCapture):
    """Capture one actual OpenAI-compatible SDK request and response."""

    def __init__(self, span):
        super().__init__(span)
        self.response_complete = False
        self.streaming = bool(span._base["streaming"])

    def input_request(self, kwargs):
        try:
            reservation = self._reserve("input")
            if reservation:
                try:
                    reservation.submit(
                        _copy(
                            {
                                "version": 1,
                                "boundary": "model.request_attempt",
                                "kwargs": kwargs,
                            },
                            reservation,
                        ),
                    )
                except Exception:
                    reservation.discard()
                    self.state = "dropped"
            self.output = self._reserve("output")
        except Exception:
            self.output = None
            self.state = "dropped"

    def observe(self, value):
        if not self.output:
            return
        try:
            frame = _copy(value, self.output)
            if not isinstance(frame, dict):
                return
            if not self.streaming:
                self.result = frame
                self.response_complete = True
                return
            if self.result is None:
                self.result = {"choices": []}
            choices = self.result["choices"]
            for choice in frame.get("choices") or []:
                index = choice.get("index", 0)
                current = next(
                    (item for item in choices if item["index"] == index),
                    None,
                )
                if current is None:
                    current = {"index": index, "message": {}}
                    choices.append(current)
                _merge_delta(current["message"], choice.get("delta") or {})
                if choice.get("finish_reason") is not None:
                    current["finish_reason"] = choice["finish_reason"]
            self.response_complete = bool(choices) and all(
                item.get("finish_reason") is not None for item in choices
            )
        except Exception:
            self.output.discard()
            self.output = None
            self.result = None
            self.state = "dropped"

    def finish(self, complete):
        if self.finished:
            return self.state
        self.finished = True
        complete_result = complete or self.response_complete
        if self.output:
            try:
                self.output.submit(
                    {
                        "version": 1,
                        "boundary": "model.request_attempt",
                        "completeness": (
                            "complete" if complete_result else "partial"
                        ),
                        "result": self.result,
                    },
                )
                self.state = "saved" if complete_result else "partial"
            except Exception:
                self.output.discard()
                self.state = "dropped"
            self.output = None
        elif self.state is None:
            self.state = "unknown"
        return self.state
