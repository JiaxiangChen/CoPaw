# -*- coding: utf-8 -*-
"""独立挂载新增路由，验证契约和 SQL 的去重、隔离及边界语义。"""

import importlib.util
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from fastapi import FastAPI

# Load only this router: the router package imports unrelated optional DB drivers.
router_path = (
    Path(__file__).parents[1]
    / "src/monitor/app/routers/plan_customer_count.py"
)
spec = importlib.util.spec_from_file_location(
    "monitor.app.routers.plan_customer_count",
    router_path,
)
assert spec is not None
assert spec.loader is not None
endpoint = importlib.util.module_from_spec(spec)
spec.loader.exec_module(endpoint)

app = FastAPI()
app.include_router(endpoint.router, prefix="/api")

URL = "/api/monitor/cron/plan-customer-count"
BODY = {
    "startTime": "2026-11-01 00:00:00",
    "endTime": "2026-11-02 23:59:59",
    "sapId": "001",
    "skillId": "skill-a",
}


async def post(body):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        return await client.post(URL, json=body)


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 3])
async def test_response_and_parameter_binding(monkeypatch, count):
    db = AsyncMock()
    db.fetch_one.return_value = {"customer_count": count}
    monkeypatch.setattr(endpoint, "get_db_connection", lambda: db)
    response = await post(BODY)
    assert response.status_code == 200
    assert response.json() == {**BODY, "customerCount": count}
    sql, params = db.fetch_one.call_args.args
    assert params == tuple(
        BODY[k] for k in ("sapId", "skillId", "startTime", "endTime")
    )
    assert "skill-a" not in sql


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "patch",
    [
        {"startTime": "2026-11-01"},
        {"endTime": "2026-11-02"},
        {"startTime": "2026-11-01 00:00"},
        {"startTime": "2026-11-01T00:00:00Z"},
        {"startTime": "2026-11-1 00:00:00"},
        {"startTime": "2026-02-30 00:00:00"},
        {"startTime": 1793462400},
        {"endTime": "2026-10-31 23:59:59"},
        {"sapId": " "},
        {"skillId": ""},
    ],
)
async def test_invalid_input_does_not_query(monkeypatch, patch):
    db = AsyncMock()
    monkeypatch.setattr(endpoint, "get_db_connection", lambda: db)
    assert (await post({**BODY, **patch})).status_code == 422
    db.fetch_one.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("key", list(BODY))
async def test_all_fields_required(key):
    assert (
        await post({k: v for k, v in BODY.items() if k != key})
    ).status_code == 422


@pytest.mark.asyncio
async def test_database_failure_is_not_zero(monkeypatch):
    db = AsyncMock()
    db.fetch_one.side_effect = RuntimeError("private password / SQL")
    monkeypatch.setattr(endpoint, "get_db_connection", lambda: db)
    response = await post(BODY)
    assert response.status_code == 503
    assert "private" not in response.text
    assert "customerCount" not in response.json()


class SqliteDb:
    def __init__(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript("""
            CREATE TABLE swe_cron_jobs (id TEXT, tenant_id TEXT, skill_ids TEXT);
            CREATE TABLE swe_html_preview_click_events (
                cron_task_id TEXT, user_id TEXT, customer_id TEXT,
                clicked_at TEXT, button_type TEXT, event_type TEXT, template_type TEXT
            );
        """)

    async def fetch_one(self, sql, params):
        return self.connection.execute(
            sql.replace("%s", "?"),
            params,
        ).fetchone()


@pytest.mark.asyncio
async def test_real_sql_deduplication_filters_and_inclusive_boundaries(
    monkeypatch,
):
    db = SqliteDb()
    try:
        db.connection.executemany(
            "INSERT INTO swe_cron_jobs VALUES (?, ?, ?)",
            [
                ("a", "001", "skill-a"),
                ("b", "001", "skill-a"),
                ("multi", "001", "skill-a,skill-b"),
                ("other", "002", "skill-a"),
            ],
        )
        start, end = BODY["startTime"], BODY["endTime"]
        rows = [
            ("a", "001", "c1", start, "plan", "click", None),
            ("b", "001", "c1", end, "plan", "click", None),
            ("a", "001", "c2", end, None, "preview_view", "sub"),
            ("a", "001", None, start, "plan", None, None),
            ("a", "001", "before", "2026-10-31 23:59:59", "plan", None, None),
            (
                "a",
                "001",
                "after",
                "2026-11-03 00:00:00",
                None,
                "preview_view",
                "sub",
            ),
            ("a", "002", "wrong-user", start, "plan", None, None),
            ("other", "002", "other-tenant", start, "plan", None, None),
            ("multi", "001", "multi-skill", start, "plan", None, None),
            ("missing", "001", "no-job", start, "plan", None, None),
            ("a", "001", "main", start, None, "preview_view", "main"),
            ("a", "001", "sub-click", start, None, "click", "sub"),
            ("a", "001", "phone", start, "phone", "click", None),
        ]
        db.connection.executemany(
            "INSERT INTO swe_html_preview_click_events VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        monkeypatch.setattr(endpoint, "get_db_connection", lambda: db)
        assert (await post(BODY)).json() == {**BODY, "customerCount": 2}
        response = await post({**BODY, "endTime": start})
        assert response.status_code == 200
        assert response.json()["customerCount"] == 1
        assert (await post({**BODY, "skillId": "absent"})).json()[
            "customerCount"
        ] == 0
    finally:
        db.connection.close()


def test_post_is_registered_in_openapi():
    operation = app.openapi()["paths"][URL]["post"]
    assert operation["requestBody"]["required"]
