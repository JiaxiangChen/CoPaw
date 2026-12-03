# -*- coding: utf-8 -*-
"""模型请求诊断字段与正文快照缺失原因测试。"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from swe.observability import Scope, ObservabilityContext
from swe.observability import model_io
from swe.observability.instrumentation import (
    _ModelCall,
    _ModelRequest,
    _provider_diagnostics,
    record_model_request_failure,
    record_model_retry,
)
from swe.observability.model_io import ModelCapture, RequestCapture
from swe.observability.emitter import _project
from swe.observability.query import _model_io_missing_reason
from swe.observability.store import _span_for_api

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


class Reservation:
    def __init__(self):
        self.payload = None
        self.discarded = False

    def grow(self, _size):
        return True

    def submit(self, payload):
        self.payload = payload
        return True

    def discard(self):
        self.discarded = True

    def replace_size(self, _size):
        return None


class Store:
    def __init__(self, reservation=None, error=None, reserve_none=False):
        self.reservation = reservation or Reservation()
        self.error = error
        self.reserve_none = reserve_none

    def reserve(self, _document):
        if self.error is not None:
            raise self.error
        if self.reserve_none:
            return None
        return self.reservation


def _span(*, model_io_enabled=True, streaming=False):
    context = ObservabilityContext.new_run(
        capture_enabled=True,
        scope=Scope("swe", "source", "tenant", "agent"),
        model_io_enabled=model_io_enabled,
        business_ref={"chat_id": "chat"},
    ).new_attempt()
    return SimpleNamespace(
        span_id="span",
        _context=context,
        _started_at=NOW.isoformat().replace("+00:00", "Z"),
        _base={"streaming": streaming},
    )


def test_model_capture_marks_disabled_without_store(monkeypatch):
    monkeypatch.setattr(model_io, "get_content_store", lambda: Store())
    capture = ModelCapture(_span(model_io_enabled=False))
    capture.input([], (), {})
    assert capture.finish(True) == "disabled"


def test_model_capture_marks_unavailable_without_content_store(monkeypatch):
    monkeypatch.setattr(model_io, "get_content_store", lambda: None)
    capture = ModelCapture(_span())
    capture.input([], (), {})
    assert capture.finish(True) == "unavailable"


def test_model_capture_marks_dropped_reservation(monkeypatch):
    monkeypatch.setattr(
        model_io,
        "get_content_store",
        lambda: Store(error=RuntimeError("busy")),
    )
    capture = ModelCapture(_span())
    capture.input([], (), {})
    assert capture.finish(True) == "dropped"


def test_model_capture_reports_saved_and_partial(monkeypatch):
    reservation = Reservation()
    monkeypatch.setattr(
        model_io,
        "get_content_store",
        lambda: Store(reservation=reservation),
    )
    capture = ModelCapture(_span())
    capture.input([], (), {})
    capture.observe({"content": "answer"})
    assert capture.finish(True) == "saved"
    assert reservation.payload["completeness"] == "complete"

    reservation = Reservation()
    monkeypatch.setattr(
        model_io,
        "get_content_store",
        lambda: Store(reservation=reservation),
    )
    capture = ModelCapture(_span())
    capture.input([], (), {})
    capture.observe({"content": "partial"})
    assert capture.finish(False) == "partial"
    assert reservation.payload["completeness"] == "partial"


def test_model_capture_marks_dropped_when_reserve_returns_none(monkeypatch):
    monkeypatch.setattr(
        model_io,
        "get_content_store",
        lambda: Store(reserve_none=True),
    )
    capture = ModelCapture(_span())
    capture.input([], (), {})

    assert capture.states == {"input": "dropped", "output": "dropped"}
    assert capture.finish(True) == "dropped"


def test_model_capture_records_input_and_output_states_separately(monkeypatch):
    class RejectingReservation(Reservation):
        def submit(self, payload):
            self.discarded = True
            return False

    class DirectionStore:
        def __init__(self):
            self.items = {
                "input": RejectingReservation(),
                "output": Reservation(),
            }

        def reserve(self, document):
            return self.items[document.direction]

    monkeypatch.setattr(
        model_io,
        "get_content_store",
        lambda: DirectionStore(),
    )
    capture = ModelCapture(_span())
    capture.input([], (), {})
    capture.observe({"content": "answer"})

    # 输入方向提交失败不应被输出方向的成功状态覆盖。
    assert capture.finish(True) == "saved"
    assert capture.direction_states() == {
        "model_io_input_state": "dropped",
        "model_io_output_state": "saved",
    }


def test_request_capture_marks_stream_concat_partial(monkeypatch):
    reservation = Reservation()
    monkeypatch.setattr(
        model_io,
        "get_content_store",
        lambda: Store(reservation=reservation),
    )
    capture = RequestCapture(_span(streaming=True))
    capture.input_request({})
    capture.observe(
        {"choices": [{"index": 0, "delta": {"content": "hel"}}]},
    )
    assert capture.finish(False) == "partial"
    assert reservation.payload["completeness"] == "partial"
    merged = reservation.payload["result"]["choices"][0]["message"]
    assert merged["content"] == "hel"


def test_provider_diagnostics_extracts_safe_fields():
    error = RuntimeError("api_key=supersecret upstream failed")
    error.status_code = 429
    error.request_id = "req-abc_123"
    error.body = {"error": {"type": "rate_limit_error", "code": "429"}}
    fields = _provider_diagnostics(error)
    assert fields["provider_http_status"] == 429
    assert fields["provider_request_id"] == "req-abc_123"
    assert fields["provider_error_summary"] == (
        "RuntimeError: rate_limit_error: 429"
    )
    # 原始异常文本可能回显请求正文，不得进入观测元数据。
    assert "supersecret" not in fields["provider_error_summary"]


def test_provider_diagnostics_reads_headers_and_bounds_summary():
    error = RuntimeError("x" * 500)
    error.response = SimpleNamespace(
        status_code=502,
        headers={"x-request-id": "gateway-1"},
    )
    fields = _provider_diagnostics(error)
    assert fields["provider_http_status"] == 502
    assert fields["provider_request_id"] == "gateway-1"
    assert fields["provider_error_summary"] == "RuntimeError"
    assert len(fields["provider_error_summary"]) <= 256


def test_request_end_attaches_capture_state():
    handle = SimpleNamespace(_base={"streaming": False})
    ended = {}

    def end(**attributes):
        ended.update(attributes)
        return True

    handle.end = end
    request = _ModelRequest(handle)
    request.capture = SimpleNamespace(
        finish=lambda _complete: "partial",
        direction_states=lambda: {
            "model_io_input_state": "saved",
            "model_io_output_state": "partial",
        },
    )
    request.end(status="failed")
    assert ended["model_io_state"] == "partial"
    assert ended["model_io_input_state"] == "saved"
    assert ended["model_io_output_state"] == "partial"


def test_model_io_missing_reason_distinguishes_known_states():
    assert _model_io_missing_reason("unsupported", None, NOW) == {
        "status": "not_saved",
        "capture": "unsupported",
        "reason": "adapter_unsupported",
    }
    assert _model_io_missing_reason("disabled", None, NOW)["reason"] == (
        "capture_disabled"
    )
    assert _model_io_missing_reason("enabled", "dropped", NOW)["reason"] == (
        "capture_dropped"
    )
    assert _model_io_missing_reason("enabled", None, NOW, now=NOW) == {
        "status": "pending",
        "reason": "write_pending",
    }
    assert (
        _model_io_missing_reason(
            "enabled",
            None,
            NOW - timedelta(minutes=10),
            now=NOW,
        )["reason"]
        == "unknown"
    )
    assert (
        _model_io_missing_reason(
            "enabled",
            "saved",
            NOW - timedelta(minutes=10),
            now=NOW,
        )["reason"]
        == "snapshot_missing"
    )


def test_emitter_keeps_bounded_hook_decision_metadata():
    projected = _project(
        {
            "hook": {
                "hook_event": "PreToolUse",
                "decision": "deny",
                "failed": True,
                "failure_reason": "policy",
                "handlers": [
                    {
                        "handler_id": "handler-1",
                        "order": 0,
                        "decision": "block",
                        "failed": True,
                        "failure_type": "timeout",
                    },
                ],
                "ignored": "drop",
            },
        },
    )
    hook = projected["hook"]
    assert hook["decision"] == "deny"
    assert hook["failed"] is True
    assert hook["handlers"][0]["handler_id"] == "handler-1"
    assert "ignored" not in hook


def test_span_api_projects_model_io_direction_states():
    import json

    row = {
        "span_id": "span",
        "span_type": "LLM",
        "operation": "request_attempt",
        "metadata_text": json.dumps(
            {
                "model_io_capture": "enabled",
                "model_io_state": "saved",
                "model_io_input_state": "dropped",
                "model_io_output_state": "saved",
            },
        ),
    }
    result = _span_for_api(row)

    assert result["model_io_input_state"] == "dropped"
    assert result["model_io_output_state"] == "saved"


def test_span_api_projects_hook_decision_for_guard_spans():
    import json

    row = {
        "span_id": "span",
        "span_type": "Guard",
        "operation": "tool",
        "status": "rejected",
        "metadata_text": json.dumps(
            {
                "tool": {"tool_key": "tool", "tool_call_id": "call-1"},
                "reason_code": "hook_denied",
                "hook": {
                    "hook_event": "PreToolUse",
                    "decision": "deny",
                    "failed": True,
                    "failure_reason": "handler timed out",
                    "handlers": [
                        {
                            "handler_id": "handler-1",
                            "order": 0,
                            "decision": "block",
                            "failed": True,
                            "failure_type": "timeout",
                        },
                    ],
                },
            },
        ),
    }
    result = _span_for_api(row)
    assert result["hook"]["hook_event"] == "PreToolUse"
    assert result["hook"]["handlers"][0]["failure_type"] == "timeout"


class _FakeSpan:
    def __init__(self):
        self._base = {"streaming": False}
        self._ended = False
        self.span_id = "span"
        self.ended = None

    def end(self, **attributes):
        self._ended = True
        self.ended = attributes
        return True


class _FakeHandle:
    def __init__(self, context):
        self._context = context

    def event(self, *_args, **_kwargs):
        return True


def _current_call_context():
    return ObservabilityContext.new_run(
        capture_enabled=True,
        scope=Scope("swe", "source", "tenant", "agent"),
        model_io_enabled=False,
        business_ref={"chat_id": "chat"},
    ).new_attempt()


def test_record_model_retry_attaches_provider_diagnostics():
    scope = _current_call_context()
    span = _FakeSpan()
    call = _ModelCall(_FakeHandle(scope), count_requests=True)
    call.request = _ModelRequest(span)
    error = RuntimeError("upstream failed api_key=supersecret")
    error.status_code = 503
    error.request_id = "req-1"

    with call.bind():
        record_model_retry(1, "APIStatusError", 0.2, error=error)

    assert span.ended["provider_http_status"] == 503
    assert span.ended["provider_request_id"] == "req-1"
    assert "supersecret" not in span.ended["provider_error_summary"]


def test_record_model_request_failure_closes_the_last_attempt():
    scope = _current_call_context()
    span = _FakeSpan()
    call = _ModelCall(_FakeHandle(scope), count_requests=True)
    call.request = _ModelRequest(span)
    error = RuntimeError("final failure")
    error.status_code = 500

    with call.bind():
        record_model_request_failure(error)
        record_model_request_failure(error)

    assert span._ended is True
    assert span.ended["error_type"] == "RuntimeError"
    assert span.ended["provider_http_status"] == 500
    assert span.ended["phase"] == "model_request"


def test_record_model_request_failure_accepts_explicit_call():
    scope = _current_call_context()
    span = _FakeSpan()
    call = _ModelCall(_FakeHandle(scope), count_requests=True)
    call.request = _ModelRequest(span)
    error = RuntimeError("final failure")
    error.status_code = 500

    # 模拟在 call.bind() 作用域之外捕获异常。
    record_model_request_failure(error, call=call)

    assert span.ended["provider_http_status"] == 500


def test_request_end_prefers_its_own_capture_state():
    handle = SimpleNamespace(_base={"streaming": False})
    ended = {}

    def end(**attributes):
        ended.update(attributes)
        return True

    handle.end = end
    request = _ModelRequest(handle)
    request.capture = SimpleNamespace(
        finish=lambda _complete: "dropped",
        direction_states=lambda: {
            "model_io_input_state": "dropped",
            "model_io_output_state": "dropped",
        },
    )
    request.end(status="failed", model_io_state="saved")

    assert ended["model_io_state"] == "dropped"
    assert ended["model_io_input_state"] == "dropped"
    assert ended["model_io_output_state"] == "dropped"
