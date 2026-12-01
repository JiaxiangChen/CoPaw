# -*- coding: utf-8 -*-
"""全局临时队列控制和待领执行的清空边界。"""

from .dispatch_events import append_run_event
from .operations import utc_now
from .storage import update

TEMP_ORIGIN = "temp_queue"
CONTROL = "swe_cron_temp_queue_control"
GENERATION = "temp_queue_generation"
WATERMARK = "temp_queue_invalidation_version"
WAITING = {"queued", "dispatch_failed"}
WAITING_SQL = "r.status IN ('queued','dispatch_failed')"
CLAIMABLE_SQL = (
    f"(r.{GENERATION} IS NULL OR NOT ({WAITING_SQL}) OR EXISTS "
    f"(SELECT 1 FROM {CONTROL} tq WHERE tq.id=1 AND tq.paused=0 "
    f"AND tq.generation=r.{GENERATION}))"
)


class TempQueueConflict(ValueError):
    """临时队列状态已变化。"""


async def read_control(db, *, lock=False):
    row = await db.fetch_one(
        f"SELECT paused,generation FROM {CONTROL} WHERE id=1"
        + (" FOR UPDATE" if lock else ""),
    )
    if row is None:
        raise RuntimeError("cron_temp_queue_control_missing")
    return row


async def control_for_run(tx, row):
    if row.get(GENERATION) is not None:
        return await read_control(tx, lock=True)
    return None


def claim_allowed(current, control):
    return (
        control is None
        or current["status"] not in WAITING
        or (
            not control["paused"]
            and current[GENERATION] == control["generation"]
        )
    )


def can_cancel(row):
    return row["status"] in WAITING and not row["dispatch_owner"]


async def cancel_waiting(tx, row, reason):
    if row["status"] == "cancelled":
        return row
    if not can_cancel(row):
        raise TempQueueConflict("cron_temp_item_already_claimed")
    now = utc_now()
    values = {
        "status": "cancelled",
        "dispatch_lease_until": None,
        "finished_at": now,
        "updated_at": now,
        "error_code": None,
        "version": row["version"] + 1,
    }
    await update(
        tx,
        "swe_cron_execution_runs",
        values,
        "execution_id=%s AND version=%s",
        (row["execution_id"], row["version"]),
    )
    result = {**row, **values}
    await append_run_event(tx, result, "cancelled", {"reason": reason})
    return result
