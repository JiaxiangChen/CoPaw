# -*- coding: utf-8 -*-
"""临时队列受理及管理接口。"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from .managed_cron import caller_identity
from .managed_cron_controls import RunRequest
from .managed_cron_management import (
    management_database,
    require_managed_runtime,
)
from ..services.cron.managed import temp_queue
from ..services.cron.managed.batch_failures import require_manager
from ..services.cron.managed.executions import incoming_b3_trace_id
from ..services.cron.managed.identity import CallerIdentity, identity_value
from ..services.cron.managed.temp_queue_control import (
    TempQueueConflict,
    read_control,
)

router = APIRouter(
    prefix="/scheduler/cron/temp-queue",
    tags=["cron-temp-queue"],
)
Identity = Annotated[str, AfterValidator(identity_value)]


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: Identity
    source_id: Identity
    agent_id: Identity
    job_id: Identity

    def key(self):
        return self.tenant_id, self.source_id, self.agent_id, self.job_id


class SinglePush(Target):
    request_id: Identity


class BulkPush(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: Identity
    items: list[Target] = Field(min_length=1)


class PauseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paused: bool = Field(strict=True)


def _error(exc):
    if isinstance(exc, PermissionError):
        return HTTPException(403, "cron_batch_manager_required")
    if isinstance(exc, LookupError):
        return HTTPException(404, "cron_temp_item_not_found")
    if isinstance(exc, TempQueueConflict):
        return HTTPException(409, str(exc))
    return HTTPException(503, "cron_temp_queue_unavailable")


def _remote(request):
    return request.client.host[:64] if request.client else None


@router.post("/push", status_code=202, summary="持久受理临时批量推送")
async def push(
    body: BulkPush,
    request: Request,
    db=Depends(management_database),
):
    """供既定可信入口调用，同请求号重放返回原受理回执。"""
    if getattr(request.app.state, "managed_cron_worker", None) is None:
        raise HTTPException(503, "cron_temp_queue_unavailable")
    try:
        return await temp_queue.accept_bulk(
            db,
            body.request_id,
            [item.key() for item in body.items],
            _remote(request),
        )
    except Exception as exc:
        raise _error(exc) from exc


@router.post(
    "/items",
    summary="同步推送单个临时任务",
    dependencies=[Depends(require_managed_runtime)],
)
async def push_single(
    body: SinglePush,
    request: Request,
    caller=Depends(caller_identity),
    db=Depends(management_database),
):
    """在来源内同步取得临时任务的入队、丢弃或拒绝结果。"""
    return await _push_one(request, db, caller, body.request_id, body.key())


@router.post(
    "/jobs/{job_id}/push",
    summary="按任务 ID 同步推送单个临时任务",
    dependencies=[Depends(require_managed_runtime)],
)
async def push_job(
    job_id: Identity,
    body: RunRequest,
    request: Request,
    caller: CallerIdentity = Depends(caller_identity),
    db=Depends(management_database),
):
    """将路径指定的任务提交到临时队列。

    请求体、可信网关 Header 和任务权限沿用 Scheduler 手动执行接口。
    返回单项入队或丢弃结果，后续派发由临时队列处理。
    """
    return await _push_one(
        request,
        db,
        caller,
        body.request_id,
        caller.job_key(job_id),
        run=temp_queue.JobPushOptions(
            expected_definition_version=body.expected_definition_version,
            ignore_dependencies=body.ignore_dependencies,
            b3_trace_id=incoming_b3_trace_id(request.headers),
        ),
    )


async def _push_one(request, db, caller, request_id, target, *, run=None):
    worker = getattr(request.app.state, "managed_cron_worker", None)
    try:
        result = await temp_queue.accept_single(
            db,
            caller,
            request_id,
            target,
            _remote(request),
            read_retry_overrides=getattr(worker, "retry_overrides", None),
            run=run,
        )
    except Exception as exc:
        raise _error(exc) from exc
    if result["outcome"] == "rejected":
        raise HTTPException(
            (
                404
                if result["reason"]
                in {
                    "cron_job_not_found",
                    "cron_temp_task_not_found",
                    "cron_job_deleted",
                }
                else 409
            ),
            result["reason"],
        )
    return result


@router.get("/control", summary="读取本渠道临时队列控制")
async def get_control(
    caller=Depends(caller_identity),
    db=Depends(management_database),
):
    """返回暂停状态与清空代号。"""
    try:
        require_manager(caller)
        state = await read_control(db, caller.source_id)
        return {**state, "paused": bool(state["paused"])}
    except Exception as exc:
        raise _error(exc) from exc


@router.put("/control", summary="暂停或恢复临时队列")
async def update_control(
    body: PauseRequest,
    caller=Depends(caller_identity),
    db=Depends(management_database),
):
    """切换待领工作是否允许派发。"""
    try:
        require_manager(caller)
        return await temp_queue.set_paused(db, caller.source_id, body.paused)
    except Exception as exc:
        raise _error(exc) from exc


@router.post("/clear", status_code=202, summary="清空临时队列未开始项")
async def clear(
    caller=Depends(caller_identity),
    db=Depends(management_database),
):
    """响应前提交新的清空代号，后台补齐取消结果。"""
    try:
        require_manager(caller)
        return await temp_queue.clear(db, caller.source_id, caller.actor_id)
    except Exception as exc:
        raise _error(exc) from exc


@router.post("/items/{item_id}/cancel", summary="取消一条尚未领取的临时任务")
async def cancel(
    item_id: Identity,
    caller=Depends(caller_identity),
    db=Depends(management_database),
):
    """按临时批次标识复核来源和当前尝试状态。"""
    try:
        return await temp_queue.cancel(db, caller, item_id)
    except Exception as exc:
        raise _error(exc) from exc
