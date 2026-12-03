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

    ``states`` 分别记录输入与输出方向的写入结果，避免一侧丢弃被另一侧成功
    覆盖；``state`` 是用于列表展示的总体状态（优先反映输出方向）。
    """

    def __init__(self, span):
        self.span = span
        self.output = None
        self.result = None
        self.finished = False
        self.state = None
        self.states = {"input": None, "output": None}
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
            self.states[direction] = "disabled"
            return None
        chat_id = context.business_ref.get("chat_id")
        if not self.store or not chat_id or not context.obs_attempt_id:
            self.states[direction] = "unavailable"
            return None
        scope = context.scope
        try:
            reservation = self.store.reserve(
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
            self.states[direction] = "dropped"
            return None
        if reservation is None:
            self.states[direction] = "dropped"
        return reservation

    def _commit(self, direction, reservation, payload, state):
        """提交一个方向的快照；失败时只把该方向记为丢弃。"""
        try:
            if reservation.submit(payload):
                self.states[direction] = state
                return
        except Exception:
            pass
        reservation.discard()
        self.states[direction] = "dropped"

    def direction_states(self) -> dict[str, str]:
        """返回非空的按方向状态，供查询侧区分输入与输出的缺失原因。"""
        return {
            f"model_io_{direction}_state": value
            for direction, value in self.states.items()
            if value is not None
        }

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
                except Exception:
                    reservation.discard()
                    self.states["input"] = "dropped"
                else:
                    self._commit("input", reservation, payload, "saved")
            self.output = self._reserve("output")
        except Exception:
            self.output = None
            self.states["output"] = "dropped"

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
            self.states["output"] = "dropped"

    def finish(self, complete):
        if self.finished:
            return self.state
        self.finished = True
        if self.output:
            self._commit(
                "output",
                self.output,
                {
                    "version": 1,
                    "boundary": "model.call",
                    "completeness": "complete" if complete else "partial",
                    "result": self.result,
                },
                "saved" if complete else "partial",
            )
            self.output = None
        if self.states["output"] is None:
            self.states["output"] = "unknown"
        self.state = self.states["output"] or self.states["input"] or "unknown"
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
                    payload = _copy(
                        {
                            "version": 1,
                            "boundary": "model.request_attempt",
                            "kwargs": kwargs,
                        },
                        reservation,
                    )
                except Exception:
                    reservation.discard()
                    self.states["input"] = "dropped"
                else:
                    self._commit("input", reservation, payload, "saved")
            self.output = self._reserve("output")
        except Exception:
            self.output = None
            self.states["output"] = "dropped"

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
            self.states["output"] = "dropped"

    def finish(self, complete):
        if self.finished:
            return self.state
        self.finished = True
        complete_result = complete or self.response_complete
        if self.output:
            self._commit(
                "output",
                self.output,
                {
                    "version": 1,
                    "boundary": "model.request_attempt",
                    "completeness": (
                        "complete" if complete_result else "partial"
                    ),
                    "result": self.result,
                },
                "saved" if complete_result else "partial",
            )
            self.output = None
        if self.states["output"] is None:
            self.states["output"] = "unknown"
        self.state = self.states["output"] or self.states["input"] or "unknown"
        return self.state
