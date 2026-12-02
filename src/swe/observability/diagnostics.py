# -*- coding: utf-8 -*-
"""Shared classification of persisted Span diagnostics."""

import json
from typing import Any

_POLICY_ERROR_TYPES = frozenset(
    {
        "approval_required",
        "hook_denied",
        "hook_stopped",
        "policy_denied",
        "shell_policy_denied",
        "tool_guard_denied",
    },
)
_POLICY_REASON_CODES = frozenset(
    {
        "approval_required",
        "hook_denied",
        "hook_stop",
        "hook_waiting_approval",
        "policy_denied",
        "shell_policy_denied",
        "tool_guard_denied",
    },
)
_TIMEOUT_ERROR_TYPES = frozenset(
    {
        "APITimeoutError",
        "ReadTimeout",
        "TimeoutError",
        "ConnectTimeout",
        "model_timeout",
    },
)


def _hook_metadata(row: dict[str, Any]) -> dict[str, Any]:
    raw = row.get("hook_text")
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    if not isinstance(raw, str):
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _classify_spans(
    span_rows: list[dict[str, Any]],
) -> tuple[list[str], bool]:
    """把 Span 诊断折叠为异常类别，并标记预期策略拦截。"""
    anomalies: list[str] = []
    policy_blocked = False
    for row in span_rows:
        span_type = row.get("span_type")
        status = row.get("status")
        error_type = row.get("error_type")
        reason_code = row.get("reason_code")
        hook = _hook_metadata(row)
        if span_type == "Guard":
            if status == "failed":
                anomalies.append("guard_failure")
            if (
                isinstance(reason_code, str)
                and reason_code in _POLICY_REASON_CODES
            ):
                policy_blocked = True
            if isinstance(hook, dict) and hook.get("failed") is True:
                anomalies.append("hook_failure")
            continue
        if span_type == "Tool":
            if (
                status not in {"failed", "timed_out"}
                and row.get("has_error") != 1
            ):
                continue
            if (
                isinstance(error_type, str)
                and error_type in _POLICY_ERROR_TYPES
            ):
                policy_blocked = True
                continue
            if error_type == "tool_timeout":
                anomalies.append("tool_timeout")
            else:
                anomalies.append("tool_failure")
            continue
        if span_type == "SubAgent":
            if status in {"cancelled", "interrupted", "stopped"}:
                continue
            if (
                error_type in _POLICY_ERROR_TYPES
                or reason_code in _POLICY_REASON_CODES
            ):
                policy_blocked = True
            elif (
                status in {"failed", "timed_out"} or row.get("has_error") == 1
            ):
                anomalies.append("subagent_failure")
            continue
        if span_type == "LLM":
            if (
                isinstance(error_type, str)
                and error_type in _TIMEOUT_ERROR_TYPES
            ):
                anomalies.append("model_timeout")
            elif error_type == "model_retry":
                anomalies.append("model_retry")
            elif (
                status in {"failed", "timed_out"} or row.get("has_error") == 1
            ):
                anomalies.append("model_error")
    return list(dict.fromkeys(anomalies)), policy_blocked


POLICY_FLAG = 1
_ANOMALY_FLAGS = {
    "guard_failure": 2,
    "hook_failure": 4,
    "tool_timeout": 8,
    "tool_failure": 16,
    "subagent_failure": 32,
    "model_timeout": 64,
    "model_retry": 128,
    "model_error": 256,
}


def diagnostic_flags(rows: list[dict[str, Any]]) -> int:
    anomalies, blocked = _classify_spans(rows)
    return (POLICY_FLAG if blocked else 0) + sum(
        _ANOMALY_FLAGS[name] for name in anomalies
    )


def decode_diagnostics(flags: int) -> tuple[list[str], bool]:
    return (
        [name for name, bit in _ANOMALY_FLAGS.items() if flags & bit],
        bool(flags & POLICY_FLAG),
    )
