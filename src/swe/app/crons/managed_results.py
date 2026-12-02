# -*- coding: utf-8 -*-
"""SWE 直接写共库执行结果，通过持久运行身份隔离过期执行者。"""

import json
from .managed_dates import outside_date_range
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .managed_history import (
    history_values,
    safe_metadata,
    notification_calendar,
    notification_calendar_enabled,
)
from .managed_events import append_run_event
from .managed_failure import public_error_message
from .managed_daily_retry import finalize_daily_history, newer_success_exists
from .managed_recheck_store import register_recheck
from ..source_system_config.runtime import (
    get_current_source_system_config,
    read_cron_unread_auto_pause_branch,
    resolve_cron_unread_auto_pause_config,
)

KEYS = ("tenant_id", "source_id", "agent_id", "job_id")
WHERE = " AND ".join(f"`{name}`=%s" for name in KEYS)
TABLE = "swe_cron_execution_runs"
TERMINAL = frozenset({"success", "error", "skipped", "cancelled"})
logger = logging.getLogger(__name__)


def _start_block_reason(definition, state, run):
    """保留原停用错误码，新增日期限制则给出可追踪的明确原因。"""
    temporary = run.get("temp_queue_generation") is not None
    if temporary and "temp_queue_invalidation_version" not in state:
        raise RuntimeError("cron_temp_queue_schema_unavailable")
    watermark = (
        "temp_queue_invalidation_version"
        if temporary
        else "queue_invalidation_version"
    )
    if (
        definition["deleted_at"]
        or not definition["enabled"]
        or state.get("pause_reason")
        or int(run["enqueued_state_version"]) < int(state.get(watermark) or 0)
    ):
        return "cron_job_disabled_before_start"
    return (
        "cron_job_outside_date_range"
        if not temporary and outside_date_range(definition)
        else None
    )


class ExecutionNotFound(LookupError):
    """当前完整任务身份下不存在对应执行记录。"""


class ExecutionLeaseLost(RuntimeError):
    """过期执行者不能提交或覆盖执行结果。"""


def _validate_dispatch(run, token):
    """受理尚未开始的请求时，必须仍持有 Scheduler 当前有效派发占位。"""
    deadline = run.get("dispatch_lease_until")
    if isinstance(deadline, str):
        deadline = datetime.fromisoformat(deadline)
    if (
        run["status"] != "dispatching"
        or not token
        or run["dispatch_owner"] != token
        or deadline is None
        or deadline <= utc_now()
    ):
        raise ExecutionLeaseLost("cron_dispatch_lease_lost")


@dataclass(frozen=True)
class ExecutionOutcome:
    status: str
    preview: str = ""
    error_code: str | None = None
    trace_id: str = ""
    input_snapshot: dict | None = None
    execution_meta: dict | None = None
    executor_leader: str = ""
    recheck_output: str | None = None


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def run_lease_expired(run):
    deadline = run.get("run_lease_until")
    if isinstance(deadline, str):
        deadline = datetime.fromisoformat(deadline)
    return deadline is not None and deadline <= utc_now()


def effective_model_values(outcome):
    slot = (outcome.execution_meta or {}).get("effective_model_slot")
    if not isinstance(slot, dict):
        return {}
    provider, model = slot.get("provider_id"), slot.get("model")
    if not all(
        isinstance(value, str) and value.strip() not in {"", "default"}
        for value in (provider, model)
    ):
        return {}
    return {"provider_id": provider.strip(), "model_id": model.strip()}


async def _update(db, table, values, where, params):
    # 表名、字段名和条件均来自内部常量，禁止拼接 HTTP 输入。
    setters = ", ".join(f"`{name}`=%s" for name in values)
    return await db.execute(
        f"UPDATE {table} SET {setters} WHERE {where}",
        (*values.values(), *params),
    )


async def _insert_history(db, values):
    columns = ", ".join(f"`{name}`" for name in values)
    marks = ", ".join("%s" for _ in values)
    await db.execute(
        f"INSERT INTO swe_cron_executions ({columns}) VALUES ({marks})",
        tuple(values.values()),
    )
    result = await db.fetch_one("SELECT LAST_INSERT_ID() AS id")
    if result is None or not result["id"]:
        raise RuntimeError("cron_history_identity_missing")
    return int(result["id"])


class ExecutionWriter:
    def __init__(self, db):
        self.db = db

    async def get(self, execution_id, key):
        async with self.db.transaction():
            _, run = await self._locked(execution_id, key)
            return run

    async def _locked(self, execution_id, key):
        definition = await self.db.fetch_one(
            f"SELECT * FROM swe_cron_jobs_v2 WHERE {WHERE} FOR UPDATE",
            key,
        )
        if (
            definition is None
            or definition["management_owner"] != "scheduler"
            or tuple(definition[name] for name in KEYS) != key
        ):
            raise ExecutionNotFound("cron_execution_not_found")
        run = await self.db.fetch_one(
            f"SELECT * FROM {TABLE} WHERE execution_id=%s AND {WHERE} FOR UPDATE",
            (execution_id, *key),
        )
        if run is None or tuple(run[name] for name in KEYS) != key:
            raise ExecutionNotFound("cron_execution_not_found")
        return definition, run

    async def _change(self, run, values):
        values = {
            **values,
            "version": run["version"] + 1,
            "updated_at": utc_now(),
        }
        changed = await _update(
            self.db,
            TABLE,
            values,
            "execution_id=%s AND version=%s",
            (run["execution_id"], run["version"]),
        )
        if changed != 1:
            raise ExecutionLeaseLost("cron_execution_lease_lost")
        result = {**run, **values}
        if "status" in values and values["status"] != run["status"]:
            await append_run_event(self.db, result, values["status"])
        return result

    async def accept(self, execution_id, key, *, dispatch_token=None):
        async with self.db.transaction():
            _, run = await self._locked(execution_id, key)
            if run["status"] not in {
                "queued",
                "dispatching",
                "dispatch_failed",
            }:
                return run
            if dispatch_token is not None:
                _validate_dispatch(run, dispatch_token)
            return await self._change(
                run,
                {
                    "status": "accepted",
                    "accepted_at": utc_now(),
                    "error_code": None,
                },
            )

    async def start(self, execution_id, key, owner):
        async with self.db.transaction():
            definition, run = await self._locked(execution_id, key)
            if run["status"] != "accepted":
                return None
            state = await self._state(key)
            blocked = _start_block_reason(definition, state, run)
            if blocked:
                await self._complete(
                    definition,
                    run,
                    ExecutionOutcome(
                        "skipped",
                        error_code=blocked,
                    ),
                )
                return None
            due = run.get("not_before_at")
            if isinstance(due, str):
                due = datetime.fromisoformat(due)
            if due is not None and due > utc_now():
                return None
            if await newer_success_exists(self.db, run):
                await self._complete(
                    definition,
                    run,
                    ExecutionOutcome(
                        "skipped",
                        error_code="cron_daily_retry_superseded",
                    ),
                )
                return None
            spec = json.loads(run["spec_json"])
            active = await self.db.fetch_one(
                f"SELECT COUNT(*) AS count FROM {TABLE} WHERE {WHERE} AND status='running'",
                key,
            )
            if active["count"] and run["kind"] == "ordinary":
                batch = await self.db.fetch_one(
                    "SELECT 1 AS member FROM swe_cron_managed_batch_members "
                    "WHERE source_id=%s AND current_execution_id=%s LIMIT 1",
                    (run["source_id"], execution_id),
                )
                if batch is None:
                    # 未开始的冲突触发只记执行事件，避免替换已有业务结果。
                    await self._change(
                        run,
                        {
                            "status": "skipped",
                            "error_code": "cron_job_running",
                            "finished_at": utc_now(),
                        },
                    )
                    return None
            if active["count"] >= spec["runtime"]["max_concurrency"]:
                return None
            now = utc_now()
            run = await self._change(
                run,
                {
                    "status": "running",
                    "run_owner": owner,
                    "started_at": now,
                    "started_order": state["state_version"] + 1,
                    "run_lease_until": now
                    + timedelta(
                        seconds=spec["runtime"]["timeout_seconds"] + 120,
                    ),
                },
            )
            if not definition["deleted_at"]:
                await self._write_state(
                    key,
                    state,
                    {
                        "last_status": "running",
                        "last_run_at": now,
                        "last_error": None,
                    },
                )
            return run

    async def expire(self, execution_id, key):
        """将失联执行标为结果未确认的错误，不自动重跑业务任务。"""
        async with self.db.transaction():
            definition, run = await self._locked(execution_id, key)
            if run["status"] != "running" or not run_lease_expired(run):
                return False
            await self._complete(
                definition,
                run,
                ExecutionOutcome(
                    "error",
                    error_code="cron_execution_lease_expired",
                ),
            )
        logger.warning(
            "失联执行状态已收敛 execution_id=%s error_code=cron_execution_lease_expired",
            execution_id,
        )
        return True

    async def _state(self, key):
        state = await self.db.fetch_one(
            f"SELECT * FROM swe_cron_job_states WHERE {WHERE} FOR UPDATE",
            key,
        )
        if state is None or tuple(state[name] for name in KEYS) != key:
            raise RuntimeError("cron_state_record_missing")
        return state

    async def _write_state(self, key, current, values):
        await _update(
            self.db,
            "swe_cron_job_states",
            {
                **values,
                "state_version": current["state_version"] + 1,
                "updated_at": utc_now(),
            },
            WHERE,
            key,
        )

    async def complete(self, execution_id, key, owner, outcome):
        if outcome.status not in TERMINAL:
            raise ValueError("invalid_cron_execution_status")
        completed_at = utc_now()
        bbk_id = None
        if outcome.status == "success":
            bbk_id = await read_cron_unread_auto_pause_branch(
                get_current_source_system_config(),
                key[0],
                key[1],
            )
        calendar_result = None
        if notification_calendar_enabled(outcome):
            observed = await self.get(execution_id, key)
            if (
                observed["status"] == "running"
                and observed["run_owner"] == owner
            ):
                calendar_result = await notification_calendar(
                    observed,
                    completed_at,
                )
        async with self.db.transaction():
            definition, run = await self._locked(execution_id, key)
            if run["status"] in TERMINAL:
                return False
            if run["status"] != "running" or run["run_owner"] != owner:
                raise ExecutionLeaseLost("cron_execution_lease_lost")
            await self._complete(
                definition,
                run,
                outcome,
                completed_at=completed_at,
                calendar_result=calendar_result,
                bbk_id=bbk_id,
            )
        logger.info(
            "执行结果事务已提交 execution_id=%s status=%s",
            execution_id,
            outcome.status,
        )
        return True

    async def _complete(
        self,
        definition,
        run,
        outcome,
        *,
        completed_at=None,
        calendar_result=None,
        bbk_id=None,
    ):
        now = completed_at or utc_now()
        history_id = await _insert_history(
            self.db,
            history_values(
                run,
                outcome,
                now,
                deleted=bool(definition["deleted_at"]),
                calendar_result=calendar_result,
            ),
        )
        await self._finalize_previous_history(run)
        await self._change(
            run,
            {
                "status": outcome.status,
                "finished_at": now,
                "history_execution_id": history_id,
                "output_preview": outcome.preview[:512],
                "trace_id": outcome.trace_id[:64],
                "error_code": outcome.error_code,
                "result_json": json.dumps(
                    safe_metadata(outcome.execution_meta or {}),
                    ensure_ascii=False,
                    default=str,
                ),
                "run_lease_until": None,
                **effective_model_values(outcome),
            },
        )
        if not definition["deleted_at"]:
            await self._result_state(
                run,
                outcome,
                now,
                bool(definition["enabled"]),
                bbk_id or definition.get("bbk_id"),
            )
        else:
            await self._release_stale_running(run, outcome)
        if outcome.status == "success":
            await register_recheck(self.db, definition, run, outcome, now)

    async def _finalize_previous_history(self, run):
        """与新历史同事务替换业务重试结果，不影响其他任务或其他批次。"""
        if await finalize_daily_history(self.db, run):
            return
        meta = json.loads(run["dispatch_meta_json"])
        previous_id = meta.get("previous_execution_id")
        if run["kind"] != "batch" or not previous_id:
            return
        key = tuple(run[name] for name in KEYS)
        previous = await self.db.fetch_one(
            f"SELECT history_execution_id, dispatch_meta_json, kind FROM {TABLE} "
            f"WHERE execution_id=%s AND {WHERE} FOR UPDATE",
            (previous_id, *key),
        )
        if previous is None or previous["kind"] != "batch":
            raise ValueError("cron_retry_history_identity_invalid")
        prior_meta = json.loads(previous["dispatch_meta_json"])
        if not meta.get("batch_id") or meta["batch_id"] != prior_meta.get(
            "batch_id",
        ):
            raise ValueError("cron_retry_history_batch_invalid")
        if previous["history_execution_id"] is not None:
            await self.db.execute(
                "UPDATE swe_cron_executions SET is_final=0 "
                "WHERE id=%s AND job_id=%s AND tenant_id=%s",
                (
                    previous["history_execution_id"],
                    run["job_id"],
                    run["tenant_id"],
                ),
            )

    async def _runtime_values(self, key, outcome):
        active = await self.db.fetch_one(
            f"SELECT COUNT(*) AS count FROM {TABLE} WHERE {WHERE} AND status='running'",
            key,
        )
        if active["count"]:
            return {"last_status": "running"}
        latest = await self.db.fetch_one(
            f"SELECT status, error_code, result_json FROM {TABLE} WHERE {WHERE} AND started_at IS NOT NULL "
            "ORDER BY started_order DESC, execution_id DESC LIMIT 1",
            key,
        )
        return {
            "last_status": latest["status"] if latest else outcome.status,
            "last_error": (
                public_error_message(
                    latest["error_code"],
                    latest.get("result_json"),
                )
                if latest
                else public_error_message(
                    outcome.error_code,
                    outcome.execution_meta,
                )
            ),
        }

    async def _release_stale_running(self, run, outcome):
        key = tuple(run[name] for name in KEYS)
        state = await self._state(key)
        if state["last_status"] == "running":
            await self._write_state(
                key,
                state,
                await self._runtime_values(key, outcome),
            )

    async def _result_state(self, run, outcome, now, enabled, bbk_id):
        key = tuple(run[name] for name in KEYS)
        state = await self._state(key)
        latest = await self.db.fetch_one(
            f"SELECT execution_id FROM {TABLE} WHERE {WHERE} "
            "AND status='success' "
            "ORDER BY started_order DESC, execution_id DESC LIMIT 1",
            key,
        )
        values = await self._runtime_values(key, outcome)
        if outcome.status == "success":
            # 手动也产生展示和未读，但不直接触发自动未读暂停。
            values.update(
                self._success_values(
                    state,
                    outcome,
                    now,
                    enabled and run["kind"] != "manual",
                    bbk_id,
                ),
            )
            if latest and latest["execution_id"] != run["execution_id"]:
                values.pop("latest_scheduled_preview", None)
                values.pop("last_scheduled_run_at", None)
        await self._write_state(key, state, values)

    @staticmethod
    def _success_values(state, outcome, now, allow_auto_pause, bbk_id):
        unread = int(state.get("unread_execution_count") or 0) + 1
        values = {
            "has_scheduled_result": 1,
            "latest_scheduled_preview": outcome.preview[:10],
            "last_scheduled_run_at": now,
            "unread_execution_count": unread,
        }
        config = resolve_cron_unread_auto_pause_config(
            get_current_source_system_config(),
            bbk_id,
        )
        if (
            config.enabled
            and unread >= config.threshold
            and allow_auto_pause
            and not state.get("pause_reason")
        ):
            values.update(
                {
                    "pause_reason": "auto_unread_threshold",
                    "auto_paused_at": now,
                    "queue_invalidation_version": state["state_version"] + 1,
                    "temp_queue_invalidation_version": state["state_version"]
                    + 1,
                },
            )
        return values
