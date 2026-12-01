# -*- coding: utf-8 -*-
"""父任务比例配置和共享模型池占用。"""

from .batch_failures import read_batch, require_manager
from .batch_follow import BATCH_MODES
from .contracts import ManagedCronNotFound
from .executions import JOB_WHERE
from .operations import IDENTITY_FIELDS, utc_now
from .run_accounting import occupied_run_sql, text_run_sql
from .storage import transaction

PARENT_FIELDS = ",".join(f"c.{name}" for name in IDENTITY_FIELDS)
BATCH_LINK = (
    "swe_cron_managed_batch_members m "
    "JOIN swe_cron_managed_trigger_receipts c ON c.batch_id=m.batch_id "
    "AND c.source_id=m.source_id AND c.kind='batch' AND c.status='accepted'"
)
EXECUTION_LINK = "m.current_execution_id=r.execution_id AND " + " AND ".join(
    f"m.{name}=r.{name} AND m.{name} COLLATE utf8mb4_bin=r.{name}"
    for name in IDENTITY_FIELDS
)


def worker_cap(effective, ratio):
    return max(1, effective * ratio // 100)


async def set_worker_ratio(db, caller, ratio, *, job_id=None, batch_id=None):
    require_manager(caller)
    if type(ratio) is not int or not 1 <= ratio <= 100:
        raise ValueError("invalid_cron_batch_worker_ratio")
    if batch_id is None:
        key = caller.job_key(job_id)
    else:
        receipt = await read_batch(db, caller, batch_id)
        if receipt.get("origin", "cron") != "cron":
            raise ManagedCronNotFound("cron_batch_parent_not_found")
        key = tuple(receipt[name] for name in IDENTITY_FIELDS)

    async with transaction(db) as tx:
        parent = await tx.fetch_one(
            f"SELECT {','.join(IDENTITY_FIELDS)},management_owner,deleted_at,"
            f"parent_job_id FROM swe_cron_jobs_v2 WHERE {JOB_WHERE} FOR UPDATE",
            key,
        )
        if (
            parent is None
            or tuple(parent[name] for name in IDENTITY_FIELDS) != key
            or parent["management_owner"] != "scheduler"
            or parent["deleted_at"] is not None
            or parent["parent_job_id"]
        ):
            raise ManagedCronNotFound("cron_batch_parent_not_found")
        if batch_id is not None:
            current = await read_batch(tx, caller, batch_id, lock=True)
            if tuple(current[name] for name in IDENTITY_FIELDS) != key:
                raise ManagedCronNotFound("cron_batch_parent_not_found")
        state = await read_ratio_state(tx, key)
        if state["dispatch_state"] not in BATCH_MODES:
            raise ManagedCronNotFound("cron_batch_parent_not_found")
        if state["batch_worker_ratio"] != ratio:
            await tx.execute(
                "UPDATE swe_cron_job_states SET batch_worker_ratio=%s,"
                "batch_worker_ratio_updated_at=%s,batch_worker_ratio_updated_by=%s "
                f"WHERE {JOB_WHERE}",
                (ratio, utc_now(), caller.actor_id, *key),
            )
    return ratio


async def read_ratio_state(tx, key):
    state = await tx.fetch_one(
        "SELECT batch_worker_ratio,dispatch_state FROM swe_cron_job_states "
        f"WHERE {JOB_WHERE} FOR UPDATE",
        key,
    )
    if state is None:
        raise RuntimeError("cron_state_record_missing")
    return state


async def occupied_by_parent(cur, scope, parent=None):
    # 批成员关联已排除独立直派，只需再排除文本成员。
    conditions = (
        "r.source_id=%s AND r.provider_id=%s AND r.model_id=%s "
        "AND c.origin='cron' "
        f"AND {occupied_run_sql('r')} AND NOT ({text_run_sql('r')}) "
        "AND JSON_UNQUOTE(JSON_EXTRACT(r.dispatch_meta_json,'$.protocol'))="
        "'scheduler_managed_v1'"
    )
    states = ""
    group = ""
    fields = ""
    params = scope
    if parent is None:
        state_link = " AND ".join(
            f"s.{name}=c.{name} AND s.{name} COLLATE utf8mb4_bin=c.{name}"
            for name in IDENTITY_FIELDS
        )
        states = f"JOIN swe_cron_job_states s ON {state_link} "
        conditions += " AND s.batch_worker_ratio<100"
        fields = (
            ",".join(f"c.{name} AS {name}" for name in IDENTITY_FIELDS) + ","
        )
        group = f" GROUP BY {PARENT_FIELDS}"
    else:
        conditions += " AND " + " AND ".join(
            f"c.{name}=%s AND c.{name} COLLATE utf8mb4_bin=%s"
            for name in IDENTITY_FIELDS
        )
        params += tuple(part for value in parent for part in (value, value))
    await cur.execute(
        f"SELECT {fields}COUNT(DISTINCT r.execution_id) AS occupied "
        "FROM swe_cron_execution_runs r "
        f"JOIN ({BATCH_LINK}) ON {EXECUTION_LINK} {states}"
        f"WHERE {conditions}{group}",
        params,
    )
    return await cur.fetchall()


async def restricted_parent_slots(cur, scope, effective):
    await cur.execute(
        f"SELECT {','.join(IDENTITY_FIELDS)},batch_worker_ratio "
        "FROM swe_cron_job_states WHERE source_id=%s AND batch_worker_ratio<100",
        (scope[0],),
    )
    from ..capacity_claim import row_values

    remaining = {}
    for row in await cur.fetchall():
        *parent, ratio = row_values(
            row,
            (*IDENTITY_FIELDS, "batch_worker_ratio"),
        )
        remaining[tuple(parent)] = worker_cap(effective, int(ratio))
    if remaining:
        for row in await occupied_by_parent(cur, scope):
            *parent, occupied = row_values(row, (*IDENTITY_FIELDS, "occupied"))
            key = tuple(parent)
            if key in remaining:
                remaining[key] -= int(occupied)
    return remaining
