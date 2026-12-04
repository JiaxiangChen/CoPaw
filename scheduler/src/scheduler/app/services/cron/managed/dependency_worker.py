# -*- coding: utf-8 -*-
"""按检查周期重查等待中的批次依赖，就绪后放回正常队列。"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

from .dependency_gate import MAX_TIMEOUT_SECONDS, probe_frozen_dependencies
from .identity import CallerIdentity
from .operations import utc_now
from .storage import transaction

logger = logging.getLogger(__name__)

BATCHES = "swe_cron_batch_dependencies"
RUNS = "swe_cron_execution_runs"
MEMBERS = "swe_cron_managed_batch_members"
WAITING = "waiting"
READY = "ready"
EXHAUSTED = "exhausted"
WAIT_TIMEOUT_REASON = "cron_dependency_wait_timeout"


def _time(value):
    return datetime.fromisoformat(value) if isinstance(value, str) else value


class DependencyWorker:
    """扫描到期批次，以版本围栏保证过期探测不能更新状态。"""

    def __init__(self, db, *, limit=32, clock=utc_now) -> None:
        self.db = db
        self.limit = limit
        self.clock = clock

    async def expire_due(self) -> int:
        """收尾已到截止时间的批次，包括仍有探测在途的批次。"""
        now = self.clock()
        rows = await self.db.fetch_all(
            f"SELECT batch_id,source_id,version FROM {BATCHES} WHERE status=%s "
            "AND deadline_at<=%s ORDER BY deadline_at,batch_id LIMIT %s",
            (WAITING, now, self.limit),
        )
        expired = 0
        for row in rows:
            try:
                expired += await self._finish(
                    row,
                    row["version"],
                    now,
                    reason=WAIT_TIMEOUT_REASON,
                )
            except Exception as exc:
                logger.warning(
                    "依赖等待超时收尾失败 batch_id=%s error_type=%s",
                    row["batch_id"],
                    type(exc).__name__,
                )
        return expired

    async def tick(self) -> int:
        now = self.clock()
        rows = await self.db.fetch_all(
            f"SELECT * FROM {BATCHES} WHERE status=%s "
            "AND deadline_at>%s AND next_check_at<=%s "
            "ORDER BY next_check_at,batch_id LIMIT %s",
            (WAITING, now, now, self.limit),
        )
        checked = 0
        for row in rows:
            try:
                checked += await self._check(row, self.clock())
            except Exception as exc:
                logger.warning(
                    "依赖重查失败 batch_id=%s error_type=%s",
                    row["batch_id"],
                    type(exc).__name__,
                )
        return checked

    async def _check(self, row, now) -> int:
        deadline = _time(row["deadline_at"])
        version = row["version"]
        if now >= deadline:
            return await self._finish(
                row,
                version,
                now,
                reason=WAIT_TIMEOUT_REASON,
            )

        snapshot = json.loads(row["snapshot_json"])
        # 探测中用 next_check_at 保留崩溃恢复时间，完成后再设置正常检查周期。
        claimed = await self.db.execute(
            f"UPDATE {BATCHES} SET next_check_at=%s,updated_at=%s,version=version+1 "
            "WHERE batch_id=%s AND status=%s AND next_check_at<=%s AND version=%s",
            (
                now + timedelta(seconds=MAX_TIMEOUT_SECONDS + 10),
                now,
                row["batch_id"],
                WAITING,
                now,
                version,
            ),
        )
        if not claimed:
            return 0

        version += 1
        if not await self._parent_valid(self.db, row, snapshot):
            return await self._finish(row, version, now, reason="job_disabled")
        results = await probe_frozen_dependencies(
            snapshot["dependencies"],
            caller=CallerIdentity(
                row["tenant_id"],
                row["source_id"],
                snapshot["agent_id"],
                snapshot["actor_id"],
            ),
            job_id=row["parent_job_id"],
            business_date=snapshot["business_date"],
            batch_id=row["batch_id"],
        )
        now = self.clock()
        if now >= deadline:
            return await self._finish(
                row,
                version,
                now,
                reason=WAIT_TIMEOUT_REASON,
            )
        failed = next(
            (result for result in results if not result["ready"]),
            None,
        )
        if results and failed is None:
            return await self._finish(row, version, now, snapshot=snapshot)
        updated = await self.db.execute(
            f"UPDATE {BATCHES} SET next_check_at=%s,last_reason=%s,updated_at=%s,"
            "version=version+1 WHERE batch_id=%s AND status=%s AND version=%s",
            (
                min(
                    now + timedelta(seconds=snapshot["poll_seconds"]),
                    deadline,
                ),
                (failed or {}).get("reason") or "unavailable",
                now,
                row["batch_id"],
                WAITING,
                version,
            ),
        )
        return int(bool(updated))

    @staticmethod
    async def _parent_valid(db, row, snapshot, *, lock=False):
        job = await db.fetch_one(
            "SELECT j.enabled,j.deleted_at,j.definition_version,"
            "s.pause_reason,s.queue_invalidation_version "
            "FROM swe_cron_jobs_v2 j JOIN swe_cron_job_states s ON "
            "j.tenant_id=s.tenant_id AND j.source_id=s.source_id "
            "AND j.agent_id=s.agent_id AND j.job_id=s.job_id "
            "WHERE j.tenant_id COLLATE utf8mb4_bin=%s "
            "AND j.source_id COLLATE utf8mb4_bin=%s "
            "AND j.agent_id COLLATE utf8mb4_bin=%s "
            "AND j.job_id COLLATE utf8mb4_bin=%s"
            + (" FOR UPDATE" if lock else ""),
            (
                row["tenant_id"],
                row["source_id"],
                snapshot["agent_id"],
                row["parent_job_id"],
            ),
        )
        return bool(
            job
            and job["enabled"]
            and not job["deleted_at"]
            and not job["pause_reason"]
            and job["definition_version"]
            == snapshot["parent_definition_version"]
            and job["queue_invalidation_version"]
            == snapshot["parent_invalidation_version"],
        )

    async def _finish(self, row, version, now, *, reason=None, snapshot=None):
        batch_id = row["batch_id"]
        async with transaction(self.db) as tx:
            if reason is None and not await self._parent_valid(
                tx,
                row,
                snapshot,
                lock=True,
            ):
                reason = "job_disabled"
            updated = await tx.execute(
                f"UPDATE {BATCHES} SET status=%s,next_check_at=NULL,"
                "ready_at=%s,last_reason=%s,updated_at=%s,version=version+1 "
                "WHERE batch_id=%s AND status=%s AND version=%s",
                (
                    EXHAUSTED if reason else READY,
                    None if reason else now,
                    reason,
                    now,
                    batch_id,
                    WAITING,
                    version,
                ),
            )
            if not updated:
                return 0
            assignments = (
                "status='skipped',error_code=%s,finished_at=%s,"
                if reason
                else "not_before_at=%s,"
            )
            params = (reason, now) if reason else (now,)
            await tx.execute(
                f"UPDATE {RUNS} SET {assignments}updated_at=%s,version=version+1 "
                "WHERE status IN ('queued','dispatch_failed') AND execution_id IN "
                f"(SELECT current_execution_id FROM {MEMBERS} "
                "WHERE batch_id=%s AND source_id=%s)",
                (*params, now, batch_id, row["source_id"]),
            )
        logger.info("批次依赖等待结束 batch_id=%s reason=%s", batch_id, reason)
        return 1
