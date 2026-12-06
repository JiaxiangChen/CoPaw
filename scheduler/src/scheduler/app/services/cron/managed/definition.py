# -*- coding: utf-8 -*-
"""校验 Scheduler 任务定义，不依赖 SWE 运行时包。"""

import copy
import hashlib
import json
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..calendar_schedule import validate_cron
from .date_policy import normalize_range


from .identity import encode_scope, identity_value
from .views import public_value

MAX_DEPENDENCIES = 20
DEFAULT_DEPENDENCY_POLL_SECONDS = 300
DEFAULT_DEPENDENCY_MAX_WAIT_SECONDS = 28800
MIN_DEPENDENCY_POLL_SECONDS = 30
MAX_DEPENDENCY_POLL_SECONDS = 86400
MIN_DEPENDENCY_MAX_WAIT_SECONDS = 60
MAX_DEPENDENCY_MAX_WAIT_SECONDS = 604800

ALLOWED_SPEC_KEYS = {
    "id",
    "name",
    "enabled",
    "plan_id",
    "tenant_id",
    "bbk_id",
    "source_id",
    "tenant_name",
    "scope_id",
    "schedule",
    "task_type",
    "text",
    "request",
    "model_slot",
    "skill_ids",
    "workflow_binding_id",
    "dispatch",
    "runtime",
    "meta",
    "run_date_range",
    "recheck",
    "dependencies",
    "dependency_poll_interval_seconds",
    "dependency_max_wait_seconds",
}

# 关联由服务端分发写入，公开编辑只能保留既有值，不能从请求伪造。
BROADCAST_RELATION_META_FIELDS = (
    "broadcast_source_job_id",
    "broadcast_source_tenant_id",
    "broadcast_source_source_id",
    "broadcast_source_agent_id",
    "broadcast_source_job_name",
    "broadcast_original_cron",
    "broadcast_original_timezone",
    "broadcast_offset_minutes",
    "broadcast_notification_policy",
)


def canonical(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def profile_columns(spec):
    """从同一份定义提取查询副本，完整定义仍保留在 JSON 中。"""
    skills = spec.get("skill_ids") or ""
    if isinstance(skills, list):
        skills = ",".join(str(item) for item in skills)
    return {
        "tenant_name": spec.get("tenant_name") or "",
        "bbk_id": spec.get("bbk_id") or "",
        "skill_ids": skills,
        "workflow_binding_id": spec.get("workflow_binding_id") or None,
    }


def request_hash(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def stable_id(caller, request_id, action):
    identity_value(request_id)
    parts = [
        caller.tenant_id,
        caller.source_id,
        caller.agent_id,
        caller.actor_id,
        request_id,
        action,
    ]
    return str(uuid5(NAMESPACE_URL, "scheduler-cron:" + canonical(parts)))


def _schedule(raw):
    if not isinstance(raw, dict) or raw.get("type", "cron") != "cron":
        raise ValueError("invalid_cron_schedule")
    expression = raw.get("cron", "")
    try:
        expression = validate_cron(expression)
    except (ValueError, TypeError) as exc:
        raise ValueError("invalid_cron_schedule") from exc
    run_on_non_workday = raw.get("run_on_non_workday", False)
    if type(run_on_non_workday) is not bool:
        raise ValueError("invalid_cron_schedule")

    zone = raw.get("timezone", "UTC")
    if not isinstance(zone, str):
        raise ValueError("invalid_cron_timezone")
    try:
        ZoneInfo(zone)
    except ZoneInfoNotFoundError as exc:
        raise ValueError("invalid_cron_timezone") from exc
    return {
        "type": "cron",
        "cron": expression,
        "timezone": zone,
        "run_on_non_workday": run_on_non_workday,
    }


def _runtime(raw):
    if not isinstance(raw, dict):
        raise ValueError("invalid_cron_runtime")
    values = {
        "max_concurrency": 1,
        "timeout_seconds": 7200,
        "misfire_grace_seconds": 300,
    }
    for key, default in values.items():
        value = raw.get(key, default)
        minimum = 0 if key == "misfire_grace_seconds" else 1
        if type(value) is not int or value < minimum:
            raise ValueError("invalid_cron_runtime")
        values[key] = value
    return values


def _content(spec):
    kind = spec.get("task_type", "agent")
    if kind not in {"agent", "text", "workflow"}:
        raise ValueError("invalid_cron_task_type")
    if kind == "agent" and not isinstance(spec.get("request"), dict):
        raise ValueError("cron_agent_request_required")
    if kind == "text" and not (
        isinstance(spec.get("text"), str) and spec["text"].strip()
    ):
        raise ValueError("cron_text_required")
    if kind == "workflow" and not (
        spec.get("skill_ids") or spec.get("workflow_binding_id")
    ):
        raise ValueError("cron_workflow_binding_required")
    return kind


def _recheck(raw, current, task_type):
    if "recheck" in raw:
        rule = raw["recheck"]
    else:
        rule = (
            json.loads(current["spec_json"]).get("recheck")
            if current
            else None
        )
    if rule is None:
        return None
    if (
        task_type != "agent"
        or not isinstance(rule, dict)
        or set(rule)
        != {
            "delay_seconds",
            "instruction",
        }
    ):
        raise ValueError("invalid_cron_recheck")
    delay = rule["delay_seconds"]
    instruction = rule["instruction"]
    if (
        type(delay) is not int
        or not 60 <= delay <= 604800
        or not isinstance(instruction, str)
        or not 1 <= len(instruction.strip()) <= 4000
    ):
        raise ValueError("invalid_cron_recheck")
    return {"delay_seconds": delay, "instruction": instruction.strip()}


def _dependency_refs(value):
    if value is None:
        value = []
    if not isinstance(value, list) or len(value) > MAX_DEPENDENCIES:
        raise ValueError("invalid_cron_dependencies")
    result = []
    seen = set()
    for item in value:
        if not isinstance(item, dict) or set(item) - {
            "dependency_id",
            "version",
        }:
            raise ValueError("invalid_cron_dependencies")
        dependency_id = item.get("dependency_id")
        version = item.get("version", 1)
        if (
            not isinstance(dependency_id, str)
            or not dependency_id.strip()
            or len(dependency_id) > 64
            or dependency_id in seen
        ):
            raise ValueError("invalid_cron_dependencies")
        if type(version) is not int or version < 1:
            raise ValueError("invalid_cron_dependencies")
        seen.add(dependency_id)
        result.append({"dependency_id": dependency_id, "version": version})
    return result


def _dependencies(raw, current, dispatch_state):
    """校验依赖引用与批调度等待参数；未配置时清空等待参数。"""
    previous = json.loads(current["spec_json"]) if current else {}
    result = _dependency_refs(
        raw.get("dependencies", previous.get("dependencies")),
    )
    if not result:
        return [], None, None
    if dispatch_state == "ordinary":
        if {
            "dependency_poll_interval_seconds",
            "dependency_max_wait_seconds",
        } & raw.keys():
            raise ValueError("invalid_cron_dependency_wait")
        return result, None, None

    def _wait(key, default, minimum, maximum):
        candidate = raw.get(key, previous.get(key, default))
        if type(candidate) is not int or not minimum <= candidate <= maximum:
            raise ValueError("invalid_cron_dependency_wait")
        return candidate

    poll = _wait(
        "dependency_poll_interval_seconds",
        DEFAULT_DEPENDENCY_POLL_SECONDS,
        MIN_DEPENDENCY_POLL_SECONDS,
        MAX_DEPENDENCY_POLL_SECONDS,
    )
    max_wait = _wait(
        "dependency_max_wait_seconds",
        DEFAULT_DEPENDENCY_MAX_WAIT_SECONDS,
        MIN_DEPENDENCY_MAX_WAIT_SECONDS,
        MAX_DEPENDENCY_MAX_WAIT_SECONDS,
    )
    if max_wait < poll:
        raise ValueError("invalid_cron_dependency_wait")
    return result, poll, max_wait


def normalize_spec(
    raw,
    caller,
    job_id,
    current=None,
    *,
    dispatch_state="ordinary",
):
    if not isinstance(raw, dict) or set(raw) - ALLOWED_SPEC_KEYS:
        raise ValueError("invalid_cron_spec")
    if len(canonical(raw).encode()) > 524288:
        raise ValueError("cron_spec_too_large")
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 255:
        raise ValueError("invalid_cron_name")
    expected = {
        "id": job_id,
        "tenant_id": caller.tenant_id,
        "source_id": caller.source_id,
    }
    if any(
        raw.get(key) not in (None, "", value)
        for key, value in expected.items()
    ):
        raise ValueError("conflicting_cron_identity")
    spec = copy.deepcopy(raw)
    _model_slot(spec.get("model_slot"))
    spec.update(expected)
    spec["scope_id"] = encode_scope(caller.tenant_id, caller.source_id)
    spec["schedule"] = _schedule(raw.get("schedule"))
    spec["run_date_range"] = _run_date_range(raw, current)
    spec["runtime"] = _runtime(raw.get("runtime", {}))
    spec["task_type"] = _content(spec)
    dependencies, poll, max_wait = _dependencies(raw, current, dispatch_state)
    spec["dependencies"] = dependencies
    if poll is not None:
        spec["dependency_poll_interval_seconds"] = poll
        spec["dependency_max_wait_seconds"] = max_wait
    else:
        spec.pop("dependency_poll_interval_seconds", None)
        spec.pop("dependency_max_wait_seconds", None)
    recheck = _recheck(raw, current, spec["task_type"])
    if recheck is not None or "recheck" in raw:
        spec["recheck"] = recheck
    spec["enabled"] = _enabled(raw, current)
    _profile(spec, caller, current)
    spec["meta"] = _metadata(spec.get("meta", {}), caller, current)
    owner = spec["meta"]["creator_user_id"]
    session = f"cron-task:{job_id}"
    dispatch = spec.setdefault(
        "dispatch",
        {"type": "channel", "channel": "console", "mode": "final"},
    )
    if (
        not isinstance(dispatch, dict)
        or dispatch.get("type", "channel") != "channel"
    ):
        raise ValueError("invalid_cron_dispatch")
    dispatch["target"] = {"user_id": owner, "session_id": session}
    if "meta" in dispatch:
        dispatch["meta"] = public_value(dispatch["meta"])
    if spec.get("request") is not None:
        spec["request"].update(user_id=owner, session_id=session)
    return spec


def _profile(spec, caller, current):
    previous = json.loads(current["spec_json"]) if current else {}
    preserve = (
        current is not None and current["creator_user_id"] != caller.actor_id
    )
    for field, incoming in (
        ("bbk_id", caller.bbk_id),
        ("tenant_name", caller.user_name),
    ):
        spec[field] = (
            previous.get(field) if preserve or incoming is None else incoming
        )


def _run_date_range(raw, current):
    """子任务正文更新也不能绕过继承，缺省时保留父组配置副本。"""
    period = normalize_range(raw.get("run_date_range"))
    if current is None or not current.get("parent_job_id"):
        return period
    inherited = normalize_range(
        json.loads(current["spec_json"]).get("run_date_range"),
    )
    if "run_date_range" in raw and period != inherited:
        raise ValueError("cron_date_range_inherited")
    return inherited


def _model_slot(slot):
    if slot is None:
        return
    if not isinstance(slot, dict) or set(slot) - {"provider_id", "model"}:
        raise ValueError("invalid_cron_model_slot")


def _enabled(raw, current):
    if current is not None:
        return bool(current["enabled"])
    value = raw.get("enabled", True)
    if type(value) is not bool:
        raise ValueError("invalid_cron_enabled")
    return value


def _metadata(raw, caller, current):
    if not isinstance(raw, dict):
        raise ValueError("invalid_cron_metadata")
    raw = public_value(raw)
    reserved = (
        "task_",
        "broadcast_",
        "batch_dispatch_",
        "_scheduler",
        "_cron_migration",
    )
    result = {
        key: value
        for key, value in raw.items()
        if not key.startswith(reserved)
        and key
        not in {
            "external_job_id",
            "creator_user_id",
            "pause_reason",
            "auto_paused_at",
        }
    }
    result["creator_user_id"] = (
        current["creator_user_id"] if current else caller.actor_id
    )
    result["job_origin"] = (
        current.get("job_origin", "manual") if current else "manual"
    )
    if current:
        previous = json.loads(current["spec_json"]).get("meta", {})
        for key in BROADCAST_RELATION_META_FIELDS:
            if key in previous:
                result[key] = copy.deepcopy(previous[key])
        if "batch_dispatch_priority" in previous:
            result["batch_dispatch_priority"] = copy.deepcopy(
                previous["batch_dispatch_priority"],
            )
    return result
