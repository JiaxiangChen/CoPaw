# -*- coding: utf-8 -*-
"""依赖定义管理接口与 Scheduler 调用的内部探测接口。"""

from __future__ import annotations

import os
import re
from hmac import compare_digest
from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request

from ...config.context import resolve_scope_id
from .dependency_models import (
    DependencyCheckItem,
    DependencyCheckRequest,
    DependencyCheckResponse,
    DependencyCheckResult,
    DependencyCreateRequest,
    DependencyDebugRequest,
    DependencyIdentity,
    DependencyListResponse,
    DependencyRecord,
    DependencySpec,
    DependencyUpdateRequest,
)
from .dependency_service import check_dependencies
from .dependency_store import (
    CronDependencyStore,
    DependencyConflict,
    DependencyStoreUnavailable,
)

router = APIRouter(prefix="/cron/dependencies", tags=["cron-dependencies"])
internal_router = APIRouter(
    prefix="/internal/cron/dependencies",
    tags=["cron-dependencies"],
)

_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _store(request: Request) -> CronDependencyStore:
    db = getattr(request.app.state, "db_connection", None)
    if db is None:
        raise HTTPException(503, "cron_dependency_storage_unavailable")
    return CronDependencyStore(db)


def _scope(request: Request) -> tuple[str, str, str]:
    """身份来自中间件状态，缺省回退请求头，最后回退默认租户。"""
    tenant_id = (
        getattr(request.state, "tenant_id", None)
        or request.headers.get("X-Tenant-Id")
        or "default"
    ).strip()
    source_id = (
        getattr(request.state, "source_id", None)
        or request.headers.get("X-Source-Id")
        or ""
    ).strip()
    actor = (
        getattr(request.state, "user_id", None)
        or request.headers.get("X-User-Id")
        or ""
    ).strip()
    return tenant_id, source_id, actor


def _require_manager(request: Request) -> None:
    from ..source_system_config.router import _require_manager as require

    require(request)


def _verify_internal_token(token: Optional[str]) -> None:
    expected = os.environ.get("SWE_INTERNAL_TOKEN", "")
    if not expected or not compare_digest(
        (token or "").encode(),
        f"Bearer {expected}".encode(),
    ):
        raise HTTPException(401, "Unauthorized")


def _internal_identity(request: Request, identity: DependencyIdentity):
    for name, value in (
        ("X-Tenant-Id", identity.tenant_id),
        ("X-Source-Id", identity.source_id),
        ("X-Agent-Id", identity.agent_id),
        ("X-User-Id", identity.user_id),
    ):
        if not value or value != request.headers.get(name):
            raise HTTPException(403, "cron_dependency_scope_mismatch")
    if identity.scope_id is not None:
        raise HTTPException(403, "cron_dependency_scope_mismatch")
    return identity.model_copy(
        update={
            "scope_id": resolve_scope_id(
                identity.tenant_id,
                identity.source_id,
            ),
        },
    )


async def _registered_items(store, payload, identity):
    if identity.batch_id and not identity.receipt_id:
        snapshot = await store.batch_snapshot(identity)
        if not snapshot or snapshot["actor_id"] != identity.user_id:
            raise HTTPException(409, "cron_dependency_snapshot_unavailable")
        items = [
            DependencyCheckItem.model_validate(
                {
                    field: item[field]
                    for field in DependencyCheckItem.model_fields
                },
            )
            for item in snapshot["dependencies"]
        ]
        if [(item.dependency_id, item.version) for item in items] != [
            (ref.dependency_id, ref.version) for ref in payload.dependencies
        ]:
            raise HTTPException(409, "cron_dependency_snapshot_unavailable")
        return items, snapshot["business_date"]

    items = []
    for ref in payload.dependencies:
        record = await store.get(
            ref.dependency_id,
            tenant_id=identity.tenant_id,
            source_id=identity.source_id,
            include_disabled=False,
        )
        if record is None or record.version != ref.version:
            raise HTTPException(409, "cron_dependency_reference_unavailable")
        items.append(
            DependencyCheckItem(
                dependency_id=record.dependency_id,
                version=record.version,
                definition=DependencySpec.model_validate(
                    record.model_dump(
                        include=set(DependencySpec.model_fields),
                    ),
                ),
            ),
        )
    return items, payload.business_date


def _identity(request: Request) -> DependencyIdentity:
    tenant_id, source_id, actor = _scope(request)
    return DependencyIdentity(
        tenant_id=tenant_id,
        source_id=source_id,
        user_id=actor,
    )


@router.get("", response_model=DependencyListResponse)
async def list_dependencies(
    request: Request,
    keyword: str = Query(default="", max_length=128),
    enabled: Optional[bool] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> DependencyListResponse:
    """按租户与来源分页查询依赖定义。"""
    _require_manager(request)
    tenant_id, source_id, _ = _scope(request)
    try:
        items, total = await _store(request).list(
            tenant_id=tenant_id,
            source_id=source_id,
            keyword=keyword,
            enabled=enabled,
            limit=limit,
            offset=offset,
        )
    except DependencyStoreUnavailable as exc:
        raise HTTPException(
            503,
            "cron_dependency_storage_unavailable",
        ) from exc
    return DependencyListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("", response_model=DependencyRecord)
async def create_dependency(
    request: Request,
    payload: DependencyCreateRequest,
) -> DependencyRecord:
    """注册一条依赖定义。"""
    _require_manager(request)
    tenant_id, source_id, actor = _scope(request)
    try:
        return await _store(request).create(
            payload,
            tenant_id=tenant_id,
            source_id=source_id,
            actor=actor,
        )
    except DependencyStoreUnavailable as exc:
        raise HTTPException(
            503,
            "cron_dependency_storage_unavailable",
        ) from exc


@router.put("/{dependency_id}", response_model=DependencyRecord)
async def update_dependency(
    request: Request,
    dependency_id: str,
    payload: DependencyUpdateRequest,
) -> DependencyRecord:
    """更新依赖定义，版本不匹配返回 409。"""
    _require_manager(request)
    tenant_id, source_id, actor = _scope(request)
    try:
        return await _store(request).update(
            dependency_id,
            payload,
            tenant_id=tenant_id,
            source_id=source_id,
            actor=actor,
        )
    except DependencyConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except DependencyStoreUnavailable as exc:
        raise HTTPException(
            503,
            "cron_dependency_storage_unavailable",
        ) from exc


@router.delete("/{dependency_id}", status_code=204)
async def delete_dependency(
    request: Request,
    dependency_id: str,
) -> None:
    """删除依赖定义；仍被任务引用时拒绝。"""
    _require_manager(request)
    tenant_id, source_id, _ = _scope(request)
    store = _store(request)
    try:
        await store.delete(
            dependency_id,
            tenant_id=tenant_id,
            source_id=source_id,
        )
    except DependencyConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except DependencyStoreUnavailable as exc:
        raise HTTPException(
            503,
            "cron_dependency_storage_unavailable",
        ) from exc


@router.post("/{dependency_id}/debug", response_model=DependencyCheckResult)
async def debug_dependency(
    request: Request,
    dependency_id: str,
    payload: DependencyDebugRequest,
) -> DependencyCheckResult:
    """以示例值试跑一次依赖定义，不产生批次或执行。"""
    _require_manager(request)
    tenant_id, source_id, actor = _scope(request)
    store = _store(request)
    try:
        record = await store.get(
            dependency_id,
            tenant_id=tenant_id,
            source_id=source_id,
        )
    except DependencyStoreUnavailable as exc:
        raise HTTPException(
            503,
            "cron_dependency_storage_unavailable",
        ) from exc
    if record is None:
        raise HTTPException(404, "cron_dependency_not_found")
    if payload.business_date and not _DATE_PATTERN.match(
        payload.business_date,
    ):
        raise HTTPException(400, "invalid_business_date")
    identity = DependencyIdentity(
        tenant_id=tenant_id,
        source_id=source_id,
        user_id=actor,
    )
    definition = DependencySpec.model_validate(
        record.model_dump(include=set(DependencySpec.model_fields)),
    )
    results = await check_dependencies(
        [
            DependencyCheckItem(
                dependency_id=record.dependency_id,
                version=record.version,
                definition=definition,
            ),
        ],
        identity=identity,
        business_date=payload.business_date,
        overrides=payload.overrides,
        store=store,
        record=True,
        source="debug",
    )
    result = results[0]
    summary = (
        "就绪" if result.ready else f"未就绪（{result.reason or 'unknown'}）"
    )
    try:
        await store.record_trial(
            dependency_id,
            tenant_id=tenant_id,
            source_id=source_id,
            ok=result.ready,
            text=f"{summary} · {result.latency_ms or 0}ms",
        )
    except Exception:
        pass
    return result


@internal_router.post("/check", response_model=DependencyCheckResponse)
async def check_dependencies_internal(
    request: Request,
    payload: DependencyCheckRequest,
    x_internal_token: Optional[str] = Header(
        default=None,
        alias="X-Internal-Token",
    ),
) -> DependencyCheckResponse:
    """Scheduler 专用：按身份与冻结定义执行探测，返回结构化结论。"""
    _verify_internal_token(x_internal_token)
    identity = _internal_identity(request, payload.identity)
    store = _store(request)
    try:
        items, business_date = await _registered_items(
            store,
            payload,
            identity,
        )
    except DependencyStoreUnavailable as exc:
        raise HTTPException(
            503,
            "cron_dependency_storage_unavailable",
        ) from exc
    results = await check_dependencies(
        items,
        identity=identity,
        business_date=business_date,
        store=store,
        record=True,
        source="schedule",
    )
    return DependencyCheckResponse(results=results)
