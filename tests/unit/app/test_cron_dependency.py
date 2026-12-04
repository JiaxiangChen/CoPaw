# -*- coding: utf-8 -*-
"""依赖定义校验与探测判定的单元测试。"""

import json

import pytest
from pydantic import ValidationError

from swe.app.crons.dependency_client import (
    DependencyValueMissing,
    _resolve,
    _resolve_template,
    probe,
    read_path,
)
from swe.app.crons.dependency_models import (
    DependencyCheckItem,
    DependencyIdentity,
    DependencySpec,
    DependencySuccessRule,
    DependencyValueMapping,
)
from swe.app.crons.dependency_service import all_ready, check_dependencies


def _spec(**overrides):
    payload = {
        "name": "上游数据",
        "method": "GET",
        "url": "http://upstream.local/ready",
        "success": {"path": ["ready"], "equals": True},
    }
    payload.update(overrides)
    return DependencySpec(**payload)


class _Response:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    @property
    def text(self):
        return (
            self._payload
            if isinstance(self._payload, str)
            else json.dumps(self._payload)
        )

    def json(self):
        if isinstance(self._payload, str):
            raise ValueError("not json")
        return self._payload


class _Client:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def request(self, *args, **kwargs):
        return self.response


def _factory(response):
    return lambda seconds: _Client(response)


def test_url_must_be_http():
    with pytest.raises(ValidationError):
        _spec(url="ftp://upstream.local/ready")


def test_url_cannot_contain_credentials():
    with pytest.raises(ValidationError):
        _spec(url="http://user:pass@upstream.local/ready")


def test_get_rejects_body():
    with pytest.raises(ValidationError):
        _spec(body={"a": 1})


def test_credential_header_requires_secret():
    with pytest.raises(ValidationError):
        _spec(headers={"Authorization": {"source": "literal", "value": "x"}})


def test_timeout_range():
    with pytest.raises(ValidationError):
        _spec(timeout_ms=10)
    with pytest.raises(ValidationError):
        _spec(timeout_ms=300001)


def test_date_source_only_supports_iso_placeholder():
    with pytest.raises(ValidationError):
        _spec(
            headers={
                "X-Date": {"source": "date", "key": "yyyy/MM/dd"},
            },
        )


def test_read_path_supports_dict_and_list():
    document = {"data": {"items": [{"ready": True}]}}
    assert read_path(document, ["data", "items", 0, "ready"]) is True
    with pytest.raises(KeyError):
        read_path(document, ["data", "missing"])


def test_resolve_date_source():
    mapping = DependencyValueMapping(source="date")
    assert _resolve(mapping, {}, {}, "2026-12-02") == "2026-12-02"


def test_resolve_missing_env_raises():
    mapping = DependencyValueMapping(source="env", key="sapId")
    with pytest.raises(DependencyValueMissing):
        _resolve(mapping, {}, {}, "2026-12-02")


def test_resolve_template_nested():
    template = {"a": {"source": "env", "key": "sapId"}, "b": [1, 2]}
    value = _resolve_template(template, {"sapId": "u1"}, {}, "2026-12-02")
    assert value == {"a": "u1", "b": [1, 2]}


async def test_probe_ready():
    result = await probe(
        _spec(),
        dependency_id="dep_1",
        client_factory=_factory(_Response(200, {"ready": True})),
    )
    assert result.ready is True
    assert result.http_status == 200
    assert result.reason is None


async def test_probe_value_mismatch():
    result = await probe(
        _spec(),
        dependency_id="dep_1",
        client_factory=_factory(_Response(200, {"ready": False})),
    )
    assert result.ready is False
    assert result.reason == "value_mismatch"
    assert result.path_value is False


async def test_probe_missing_path():
    result = await probe(
        _spec(),
        dependency_id="dep_1",
        client_factory=_factory(_Response(200, {"other": 1})),
    )
    assert result.ready is False
    assert result.reason == "missing_path"


async def test_probe_invalid_json():
    result = await probe(
        _spec(),
        dependency_id="dep_1",
        client_factory=_factory(_Response(200, "not-json")),
    )
    assert result.reason == "invalid_json"


async def test_probe_http_error():
    result = await probe(
        _spec(),
        dependency_id="dep_1",
        client_factory=_factory(_Response(503, {"ready": True})),
    )
    assert result.reason == "http_error"
    assert result.http_status == 503


async def test_check_dependencies_collects_results():
    items = [
        DependencyCheckItem(
            dependency_id="dep_1",
            definition=_spec(),
        ),
    ]
    identity = DependencyIdentity(tenant_id="t1", source_id="s1")
    results = await check_dependencies(
        items,
        identity=identity,
        client_factory=_factory(_Response(200, {"ready": True})),
    )
    assert len(results) == 1
    assert results[0].ready is True
    assert all_ready(results) is True


async def test_dependency_probe_records_batch_check_with_timestamp(
    monkeypatch,
):
    import sqlite3
    from contextlib import closing
    from datetime import datetime

    from swe.app.crons import dependency_store

    checked_at = datetime(2026, 12, 3, 8, 13)
    monkeypatch.setattr(dependency_store, "utc_now", lambda: checked_at)
    item = DependencyCheckItem(
        dependency_id="dep_1",
        definition=_spec(),
    )
    identity = DependencyIdentity(
        tenant_id="t1",
        source_id="s1",
        batch_id="batch-1",
    )
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.execute(
            "CREATE TABLE swe_cron_dependency_checks ("
            "source_id,tenant_id,agent_id,job_id,batch_id,execution_id,"
            "receipt_id,dependency_id,dependency_version,source,"
            "checked_at TEXT NOT NULL,ready,http_status,latency_ms,"
            "reason,response_digest)",
        )

        class Database:
            async def execute(self, query, values):
                connection.execute(
                    query.replace("%s", "?"),
                    tuple(
                        (
                            value.isoformat()
                            if isinstance(value, datetime)
                            else value
                        )
                        for value in values
                    ),
                )

        results = await check_dependencies(
            [item],
            identity=identity,
            store=dependency_store.CronDependencyStore(Database()),
            record=True,
            client_factory=_factory(_Response(200, {"ready": False})),
        )
        assert results[0].reason == "value_mismatch"
        row = connection.execute(
            "SELECT checked_at,ready,http_status,reason,batch_id "
            "FROM swe_cron_dependency_checks WHERE source_id=?",
            ("s1",),
        ).fetchone()
        assert row == (
            checked_at.isoformat(),
            0,
            200,
            "value_mismatch",
            "batch-1",
        )


async def test_check_dependencies_empty():
    assert (
        await check_dependencies(
            [],
            identity=DependencyIdentity(),
        )
        == []
    )
    assert all_ready([]) is False


async def test_internal_probe_uses_gateway_identity_and_registered_definition(
    monkeypatch,
):
    from unittest.mock import AsyncMock

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from swe.app import auth
    from swe.app.crons import dependency_api
    from swe.app.crons.dependency_models import (
        DependencyCheckResult,
        DependencyRecord,
    )

    app = FastAPI()
    app.add_middleware(auth.AuthMiddleware)
    app.state.db_connection = object()
    app.include_router(dependency_api.internal_router, prefix="/api")
    monkeypatch.setattr(auth, "is_auth_enabled", lambda: True)
    monkeypatch.setattr(auth, "has_registered_users", lambda: True)
    definition = _spec()
    store_get = AsyncMock(
        return_value=DependencyRecord(
            **definition.model_dump(),
            dependency_id="dep_1",
            tenant_id="tenant",
            source_id="source",
            version=2,
        ),
    )
    monkeypatch.setattr(dependency_api.CronDependencyStore, "get", store_get)
    job_dependencies = AsyncMock(return_value=["dep_1"])
    monkeypatch.setattr(
        dependency_api.CronDependencyStore,
        "job_dependency_ids",
        job_dependencies,
    )
    frozen = {
        "actor_id": "operator",
        "business_date": "2026-10-16",
        "dependencies": [
            {
                "dependency_id": "dep_1",
                "version": 2,
                "definition": definition.model_dump(),
            },
        ],
    }
    batch_snapshot = AsyncMock(return_value=frozen)
    monkeypatch.setattr(
        dependency_api.CronDependencyStore,
        "batch_snapshot",
        batch_snapshot,
    )
    probe = AsyncMock(
        return_value=[
            DependencyCheckResult(dependency_id="dep_1", ready=True),
        ],
    )
    monkeypatch.setattr(dependency_api, "check_dependencies", probe)
    headers = {
        "X-Tenant-Id": "tenant",
        "X-Source-Id": "source",
        "X-Agent-Id": "default",
        "X-User-Id": "operator",
    }
    request = {
        "identity": {
            "tenant_id": "tenant",
            "source_id": "source",
            "agent_id": "default",
            "user_id": "operator",
            "job_id": "job-1",
        },
        "dependencies": [{"dependency_id": "dep_1", "version": 2}],
    }
    async with AsyncClient(
        transport=ASGITransport(app=app, client=("192.0.2.1", 12345)),
        base_url="http://test",
        headers=headers,
    ) as client:
        url = "/api/internal/cron/dependencies/check"
        # The global login policy still applies when it is enabled.
        assert (await client.post(url, json=request)).status_code == 401
        probe.assert_not_awaited()

        monkeypatch.setattr(auth, "is_auth_enabled", lambda: False)
        assert (
            await client.post(
                url,
                json=request,
                headers={"X-Source-Id": "other"},
            )
        ).status_code == 403
        job_dependencies.return_value = None
        assert (await client.post(url, json=request)).status_code == 404
        job_dependencies.return_value = ["another_dependency"]
        assert (await client.post(url, json=request)).status_code == 409
        probe.assert_not_awaited()

        job_dependencies.return_value = ["dep_1"]
        response = await client.post(url, json=request)
        assert response.status_code == 200, response.text
        store_get.assert_awaited_once_with(
            "dep_1",
            tenant_id="tenant",
            source_id="source",
            include_disabled=False,
        )
        assert probe.call_args.args[0][0].definition == definition
        request["identity"]["batch_id"] = "batch-1"
        request["business_date"] = "2026-10-17"
        response = await client.post(url, json=request)
        assert response.status_code == 200, response.text
        assert batch_snapshot.call_args.args[0].batch_id == "batch-1"
        assert probe.call_args.kwargs["business_date"] == "2026-10-16"
