# -*- coding: utf-8 -*-
"""在专用空闲 MySQL 库验证临时队列的领取与清空竞争。"""

import asyncio
import os
from dataclasses import replace
from datetime import timedelta
from time import perf_counter
from types import SimpleNamespace

import pytest

from tests.integrated.scheduler.test_managed_cron_mysql import (
    mysql_pair,
)  # noqa: F401
from tests.unit.scheduler.test_managed_cron_management import (
    PlatformClient,
    ResourceClient,
    create_payload,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("CRON_TEMP_QUEUE_PRIVATE_CONTROL") != "1",
    reason="清空涉及全局控制行，需要显式指定独占隔离库",
)


async def _race_with_clear(
    mysql_pair,
    caller,
    service,
    dispatcher,
    permit,
    race_id,
):
    from scheduler.app.services.cron.managed import temp_queue as queue
    from swe.app.crons.managed_results import ExecutionWriter

    db = mysql_pair.scheduler
    another = await service.create(caller, create_payload("temp-race"))
    race_key = caller.job_key(another["job_id"])
    racing = await queue.accept_single(db, caller, race_id, race_key)
    candidate = await db.fetch_one(
        "SELECT * FROM swe_cron_execution_runs WHERE execution_id=%s",
        (racing["execution_id"],),
    )
    _, won_lease = await asyncio.gather(
        queue.clear(db, caller.source_id, caller.actor_id),
        dispatcher._claim(candidate, True, capacity_permit=permit),
    )
    assert await queue.recover_pushes(db, 2) == 1
    assert await queue.sweep_cleared(db, 2) == (0 if won_lease else 1)
    if not won_lease:
        late = await ExecutionWriter(mysql_pair.swe).accept(
            racing["execution_id"],
            race_key,
            dispatch_token="expired",
        )
        assert late["status"] == "cancelled"


@pytest.mark.asyncio
async def test_mysql_persisted_push_and_clear_claim_order(
    mysql_pair,
    monkeypatch,
):
    from scheduler.app.services.cron import capacity_claim
    from scheduler.app.services.cron.managed import temp_queue as queue
    from scheduler.app.services.cron.managed.capacity import (
        CapacityPermit,
        ManagedCapacityGate,
    )
    from scheduler.app.services.cron.managed.dispatcher import (
        ExecutionDispatcher,
    )
    from scheduler.app.services.cron.managed.management import (
        ManagementService,
    )
    from scheduler.app.services.cron.managed.operations import utc_now
    from scheduler.app.services.cron.managed.temp_queue_control import (
        read_control,
    )
    from scheduler.app.services.cron.managed.work_query import ManagedWorkQuery
    from swe.app.crons.managed_results import ExecutionWriter

    db = mysql_pair.scheduler
    caller = replace(mysql_pair.caller, is_manager=True)
    service = ManagementService(db, ResourceClient(), PlatformClient())
    created = await service.create(caller, create_payload())
    key = caller.job_key(created["job_id"])
    scope = (caller.source_id, caller.tenant_id, "model")

    async def resolve_model(_row, _spec):
        return {"provider_id": scope[1], "model": scope[2]}

    monkeypatch.setattr(queue, "resolve_agent_model", resolve_model)
    monkeypatch.setattr(capacity_claim, "MANAGED_CAPACITY_ACCOUNTING", True)
    original = await read_control(db, caller.source_id)
    race_id = caller.tenant_id + "-race"
    start = utc_now()
    await db.execute(
        "INSERT INTO swe_cron_dispatch_scope_leases (source_id,provider_id,model_id,lock_owner,lease_expires_at) VALUES (%s,%s,%s,%s,%s)",
        (*scope, caller.tenant_id, start + timedelta(hours=8, minutes=5)),
    )
    try:
        await queue.set_paused(db, caller.source_id, False)
        first, duplicate = await asyncio.gather(
            *(
                queue.accept_bulk(db, caller.tenant_id, [key, key])
                for _ in range(2)
            ),
        )
        assert first == duplicate
        assert await queue.recover_pushes(db, 1) == 1
        row = await db.fetch_one(
            "SELECT * FROM swe_cron_execution_runs WHERE tenant_id=%s",
            (caller.tenant_id,),
        )
        stats = await ManagedWorkQuery(db, 2).rows(
            running=False,
            scope=dict(zip(("source_id", "provider_id", "model_id"), scope)),
        )
        assert stats == [{"execution_id": row["execution_id"]}]
        permit = CapacityPermit(
            scope,
            caller.tenant_id,
            {
                "strategy_id": "temp-test",
                "effective_workers": 2,
                "min_workers": 1,
                "max_workers": 2,
            },
        )
        gate = ManagedCapacityGate(
            SimpleNamespace(_worker_id=caller.tenant_id),
        )
        dispatcher = ExecutionDispatcher(db, None, capacity=gate)
        locked_at = []
        original_lock = gate.lock

        async def measure(tx, candidate):
            locked = await original_lock(tx, candidate)
            locked_at.append(perf_counter())
            return locked

        monkeypatch.setattr(gate, "lock", measure)
        claimed = await dispatcher._claim(row, True, capacity_permit=permit)
        print(
            f"临时领取从池锁到事务结束 {1000 * (perf_counter() - locked_at[0]):.2f} ms",
        )
        assert claimed["status"] == "dispatching"
        await _race_with_clear(
            mysql_pair,
            caller,
            service,
            dispatcher,
            permit,
            race_id,
        )
        accepted = await ExecutionWriter(mysql_pair.swe).accept(
            row["execution_id"],
            key,
            dispatch_token=claimed["dispatch_owner"],
        )
        assert accepted["status"] == "accepted"
        request_pk = queue._request_record(
            caller.tenant_id,
            [key, key],
            queue.BULK,
            None,
            None,
        )["request_pk"]
        assert (await queue._item(db, request_pk, 1))[
            "reason"
        ] == "cancelled_by_clear"
    finally:
        await db.execute(
            "DELETE i FROM swe_cron_temp_queue_request_items i JOIN swe_cron_temp_queue_requests q ON q.request_pk=i.request_pk WHERE q.request_id IN (%s,%s)",
            (caller.tenant_id, race_id),
        )
        await db.execute(
            "DELETE FROM swe_cron_temp_queue_requests WHERE request_id IN (%s,%s)",
            (caller.tenant_id, race_id),
        )
        await db.execute(
            "UPDATE swe_cron_temp_queue_control SET paused=%s,generation=%s,cleared_by=NULL,cleared_at=NULL WHERE source_id=%s",
            (original["paused"], original["generation"], caller.source_id),
        )
        await db.execute(
            "DELETE FROM swe_cron_dispatch_scope_leases WHERE source_id=%s AND provider_id=%s AND model_id=%s AND lock_owner=%s",
            (*scope, caller.tenant_id),
        )
