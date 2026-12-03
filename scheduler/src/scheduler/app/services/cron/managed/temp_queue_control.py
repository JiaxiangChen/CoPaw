# -*- coding: utf-8 -*-
"""按渠道控制临时队列，清空代号由共库统一分配。"""

from .dispatch_events import append_run_event
from .operations import utc_now
from .storage import update

TEMP_ORIGIN = "temp_queue"
CONTROL = "swe_cron_temp_queue_control"
CLEAR_SEQUENCE_SCOPE = ""
GENERATION = "temp_queue_generation"
WATERMARK = "temp_queue_invalidation_version"
WAITING = {"queued", "dispatch_failed"}
WAITING_SQL = "r.status IN ('queued','dispatch_failed')"
CLAIMABLE_SQL = (
    f"(r.{GENERATION} IS NULL OR NOT ({WAITING_SQL}) OR EXISTS "
    f"(SELECT 1 FROM {CONTROL} tq WHERE tq.source_id=r.source_id AND tq.paused=0 "
    f"AND tq.generation<=r.{GENERATION}))"
)


class TempQueueConflict(ValueError):
    """临时队列状态已变化。"""


async def read_control(db, source_id, *, lock=False):
    row = await db.fetch_one(
        f"SELECT paused,generation FROM {CONTROL} WHERE source_id=%s"
        + (" FOR UPDATE" if lock else ""),
        (source_id,),
    )
    if row is None and lock:
        raise RuntimeError("cron_temp_queue_control_missing")
    return row or {"paused": False, "generation": 0}


async def lock_source_control(tx, source_id):
    await tx.execute(
        f"INSERT INTO {CONTROL} (source_id) VALUES (%s) "
        "ON DUPLICATE KEY UPDATE source_id=source_id",
        (source_id,),
    )
    return await read_control(tx, source_id, lock=True)


async def lock_clear_sequence(tx):
    state = await read_control(tx, CLEAR_SEQUENCE_SCOPE, lock=True)
    return state["generation"]


async def control_for_run(tx, row):
    if row.get(GENERATION) is not None:
        return await read_control(tx, row["source_id"], lock=True)
    return None


def claim_allowed(current, control):
    return (
        control is None
        or current["status"] not in WAITING
        or (
            not control["paused"]
            and current[GENERATION] >= control["generation"]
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
