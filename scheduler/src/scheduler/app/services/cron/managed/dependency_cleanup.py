# -*- coding: utf-8 -*-
"""按天清理过期依赖探测记录，保留批次与执行审计。"""

import logging
import os
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

CHECKS = "swe_cron_dependency_checks"
RETENTION_DAYS_ENV = "SCHEDULER_DEPENDENCY_CHECK_RETENTION_DAYS"
DEFAULT_RETENTION_DAYS = 30
MIN_RETENTION_DAYS = 1
MAX_RETENTION_DAYS = 365
DEFAULT_DELETE_LIMIT = 5000


def dependency_retention_days() -> int:
    """保留天数：默认 30 天，取值 1-365，非法时回退并告警。"""
    raw = os.environ.get(RETENTION_DAYS_ENV, "").strip()
    if not raw:
        return DEFAULT_RETENTION_DAYS
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if not MIN_RETENTION_DAYS <= value <= MAX_RETENTION_DAYS:
        logger.warning(
            "依赖探测记录保留天数无效，回退默认值 env=%s default=%s",
            RETENTION_DAYS_ENV,
            DEFAULT_RETENTION_DAYS,
        )
        return DEFAULT_RETENTION_DAYS
    return value


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class DependencyCheckCleanup:
    """每天执行一次有界删除，避免长事务与记录无限增长。"""

    def __init__(
        self,
        db,
        *,
        retention_days: int | None = None,
        delete_limit: int = DEFAULT_DELETE_LIMIT,
        clock=None,
    ) -> None:
        self.db = db
        self.retention_days = retention_days or dependency_retention_days()
        self.delete_limit = max(1, int(delete_limit))
        self.clock = clock or _utc_now
        self._last_run_at = None

    async def tick(self) -> int:
        """距上次执行不足一天时跳过，单轮最多删除固定条数。"""
        now = self.clock()
        if (
            self._last_run_at is not None
            and now - self._last_run_at < timedelta(days=1)
        ):
            return 0
        self._last_run_at = now
        cutoff = now - timedelta(days=self.retention_days)
        deleted = await self.db.execute(
            f"DELETE FROM {CHECKS} WHERE checked_at < %s "
            f"LIMIT {int(self.delete_limit)}",
            (cutoff,),
        )
        if deleted:
            logger.info(
                "依赖探测记录清理完成 deleted=%s cutoff=%s",
                deleted,
                cutoff,
            )
        return int(deleted or 0)
