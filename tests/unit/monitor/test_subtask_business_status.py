# -*- coding: utf-8 -*-
"""Business callbacks preserve terminal states and defer indexing."""

import asyncio
from unittest.mock import AsyncMock

from monitor.app.services.subtask.query_service import QueryService


def test_business_callback_updates_only_pending_main_subtasks():
    db = AsyncMock()
    db.execute.return_value = 2
    updated = asyncio.run(
        QueryService(db).update_business_status(
            "biz",
            "SUC",
            "factory-trace",
        ),
    )
    assert updated == 2
    update_sql, params = db.execute.call_args.args
    assert "business_id = %s AND has_main_task = 1" in update_sql
    assert "(status IS NULL OR status = '')" in update_sql
    assert params[0:2] == ("SUC", "factory-trace")
    db.fetch_count.assert_not_awaited()


def test_polling_update_is_conditional_on_pending_state():
    db = AsyncMock()
    db.execute.return_value = 0
    asyncio.run(
        QueryService(db).update_subtask_status(
            "task",
            "trace",
            "FAIL",
            "",
        ),
    )
    sql = db.execute.call_args.args[0]
    assert "AND (status IS NULL OR status = '')" in sql
